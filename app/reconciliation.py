"""Reviewer replies and declaration reconciliation for a finished run.

A run ends when invitations are sent; replies arrive later. So reconciliation is its own action, not a
workflow node:

    record_reply()  the editor enters a reviewer's reply (editorial-mcp record_reviewer_response)
    reconcile_run() fetch replies (editorial-mcp list_reviewer_responses, also the demo inbox), re-check
                    each accepting reviewer on *current* data, compare with their declaration, store the
                    result, write the audit log and trace events
    view()          every invited reviewer with their reply state and latest reconciliation

Safety: if a re-check lookup fails, rules R1-R4 would be skipped and a hidden conflict could look
"consistent". In that case the declaration is compared with the report from invitation time instead,
and the result says so.
"""
from __future__ import annotations

import asyncio
import json
import time

from app import consent
from app.agents import candidate_finder, conflict_checker
from app.agents.base import RunContext
from app.conflict.reconcile import reconcile
from app.db import Store
from app.graph.workflow import ms_from_dict
from app.llm import LLMClient
from app.mcp_client import ServerSpec, ToolError, ToolUnavailable, Toolbox
from app.observability import Tracer
from app.schemas import (
    Candidate, ConflictReport, ManuscriptTopics, Policy, Reconciliation, RecordResponse, ReviewerResponse,
    ReviewerResponses,
)

FINISHED = ("completed", "completed_with_errors")
_locks: dict[str, asyncio.Lock] = {}


class ReplyError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _run(store: Store, run_id: str) -> tuple[dict, dict]:
    row = store.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not row:
        raise ReplyError(f"run {run_id} not found", 404)
    return row, (json.loads(row["state"]) if row["state"] else {})


def _invited(state: dict) -> dict[str, str]:
    """reviewer id -> invitation id, for invitations this run sent."""
    return {i["reviewer_id"]: i["invitation_id"] for i in state.get("invitations", [])}


def _tool_status(e: ToolError) -> int:
    if isinstance(e, ToolUnavailable) or e.transient:
        return 503
    return 404 if "NOT_FOUND" in e.message else 422


async def record_reply(store: Store, toolbox: Toolbox, run_id: str, req: RecordResponse) -> ReviewerResponse:
    _, state = _run(store, run_id)
    if req.invitation_id not in _invited(state).values():
        raise ReplyError(f"invitation {req.invitation_id} was not sent by run {run_id}", 404)
    try:
        res = await toolbox.call("record_reviewer_response",
                                 {"invitation_id": req.invitation_id, "accepted": req.accepted,
                                  "declaration": req.declaration}, ReviewerResponse, agent="editor")
    except ToolError as e:  # includes ToolUnavailable
        raise ReplyError(e.message, _tool_status(e)) from e
    if res.created:
        store.audit(req.editor, "reply_recorded", {"run_id": run_id, **res.model_dump(mode="json")})
    Tracer(store, run_id).emit("reply_recorded", "editor", reviewer=res.reviewer_id, accepted=res.accepted,
                               created=res.created)
    return res


async def reconcile_run(store: Store, settings, run_id: str, *, providers=None, servers: list[ServerSpec] | None = None,
                        server_env: dict[str, str] | None = None, editor: str = "editor") -> dict:
    row, state = _run(store, run_id)
    if row["status"] not in FINISHED:
        raise ReplyError(f"run is {row['status']}; replies can only be reconciled after invitations are sent", 409)
    lock = _locks.setdefault(run_id, asyncio.Lock())
    if lock.locked():
        raise ReplyError("a reconciliation of this run is already in progress", 409)
    async with lock:
        policy = Policy.model_validate_json(row["policy"])
        tracer = Tracer(store, run_id)
        invited = _invited(state)
        done: list[dict] = []
        async with Toolbox(tracer, settings, servers=servers, env=server_env or {},
                           concurrency=policy.vetting_concurrency) as tb:
            try:
                inbox = await tb.call("list_reviewer_responses", {"manuscript_id": row["manuscript_id"]},
                                      ReviewerResponses, agent="reconciler")
            except ToolError as e:  # includes ToolUnavailable
                raise ReplyError(e.message, _tool_status(e)) from e
            accepted = [r for r in inbox.responses if r.accepted and invited.get(r.reviewer_id) == r.invitation_id]
            if not accepted:
                return view(store, run_id)
            ctx = RunContext(run_id=run_id, store=store, tracer=tracer, toolbox=tb,
                             llm=LLMClient(tracer, providers, settings, policy.llm_privacy, consent=lambda: consent.current(
                                 store, row["manuscript_id"])), policy=policy,
                             settings=settings)
            warnings: list[str] = []
            try:  # manuscript authors on current data too (new co-authors, moves)
                ms, _ = await conflict_checker.resolve_manuscript_authors(ctx, state["manuscript"])
            except ToolError as e:  # includes ToolUnavailable
                ms = ms_from_dict(state["ms_context"])
                warnings.append(f"Manuscript authors could not be re-checked ({e.message}); used the run's data.")
            for resp in accepted:
                done.append(await _reconcile_one(ctx, state, ms, resp, warnings))
        store.audit(editor, "declarations_reconciled",
                    {"run_id": run_id, "results": [{"reviewer_id": d["reviewer_id"], "status": d["status"],
                                                    "compared_with": d["compared_with"]} for d in done]})
        return view(store, run_id)


async def _reconcile_one(ctx: RunContext, state: dict, ms, resp: ReviewerResponse, warnings: list[str]) -> dict:
    rid = resp.reviewer_id
    original = ConflictReport.model_validate(state["reports"][rid])
    query = (candidate_finder.manuscript_query(state["manuscript"], ManuscriptTopics.model_validate(state["topics"]))
             if state.get("topics") else None)
    fresh = await conflict_checker.recheck(ctx, ms, Candidate.model_validate(state["candidates"][rid]), query)
    notes = list(warnings)
    if conflict_checker.lookup_failed(fresh):
        report, compared_with = original, "invitation_report"
        notes.append("The re-check could not fetch all data, so the declaration was compared with the conflict "
                     "report from invitation time.")
    else:
        report, compared_with = fresh, "recheck"
    rec = reconcile(resp.declaration, report,
                    submitted_year=ms.submitted_year, policy=ctx.policy)
    if original.verdict != report.verdict:
        notes.append(f"Verdict changed since invitation: {original.verdict.value} -> {report.verdict.value}.")
    rec = rec.model_copy(update={"verdict_at_invitation": original.verdict, "compared_with": compared_with,
                                 "warnings": rec.warnings + notes})
    ctx.store.execute("INSERT OR REPLACE INTO reconciliations VALUES (?,?,?,?,?,?,?)",
                      (ctx.run_id, rid, resp.invitation_id, rec.status, rec.model_dump_json(),
                       report.model_dump_json(), time.time()))
    ctx.tracer.emit("reconciled", "reconciler", reviewer=rid, status=rec.status, counts=rec.counts,
                    verdict=report.verdict.value, verdict_at_invitation=original.verdict.value,
                    compared_with=compared_with)
    return {"reviewer_id": rid, "status": rec.status, "compared_with": compared_with}


def view(store: Store, run_id: str) -> dict:
    """Every invited reviewer: reply state (awaiting / declined / accepted) and the latest reconciliation."""
    _, state = _run(store, run_id)
    invited = _invited(state)
    replies = {r["invitation_id"]: r for r in store.query(
        "SELECT invitation_id, accepted, declaration, source, received_at FROM reviewer_responses "
        "WHERE invitation_id IN (%s)" % ",".join("?" * len(invited)), tuple(invited.values()))} if invited else {}
    recs = {r["reviewer_id"]: r for r in store.query(
        "SELECT reviewer_id, result, checked_at FROM reconciliations WHERE run_id=?", (run_id,))}
    # Answers given in the reviewer portal (Declaration Reconciliation 2.0) live on the invitation, not in
    # reviewer_responses; show them instead of "awaiting" (their declarations are handled under Declarations).
    portal = {r["id"]: r["status"] for r in store.query(
        "SELECT id, status FROM invitations WHERE id IN (%s)" % ",".join("?" * len(invited)),
        tuple(invited.values()))} if invited else {}
    names = {k: v.get("candidate_name") for k, v in state.get("reports", {}).items()}
    reviewers, summary = [], {"awaiting": 0, "declined": 0, "not_reconciled": 0,
                              "consistent": 0, "needs_attention": 0, "data_gap": 0}
    for rid, inv_id in invited.items():
        reply = replies.get(inv_id)
        rec = recs.get(rid)
        state_ = "awaiting" if reply is None else ("accepted" if reply["accepted"] else "declined")
        if reply is None and portal.get(inv_id) in ("accepted", "declined", "withdrawn"):
            state_ = f"portal_{portal[inv_id]}"
        result = Reconciliation.model_validate_json(rec["result"]).model_dump(mode="json") if rec else None
        key = state_ if state_ != "accepted" else (result["status"] if result else "not_reconciled")
        summary[key] = summary.get(key, 0) + 1
        reviewers.append({
            "reviewer_id": rid, "name": names.get(rid), "invitation_id": inv_id, "reply": state_,
            "reply_source": reply["source"] if reply else ("portal" if state_.startswith("portal_") else None), "received_at": reply["received_at"] if reply else None,
            "declaration": json.loads(reply["declaration"]) if reply and reply["declaration"] else None,
            "reconciliation": result, "checked_at": rec["checked_at"] if rec else None})
    return {"run_id": run_id, "reviewers": reviewers, "summary": summary}
