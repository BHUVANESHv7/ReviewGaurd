"""Follow-up on invitations: notice declines and unanswered invitations, and suggest the next reviewer.

Status of an invitation (derived each check from editorial-mcp data and the injectable clock):
    SENT         no answer yet, still inside policy.invitations.response_window_hours
    ACCEPTED     the reviewer accepted
    DECLINED     the reviewer declined
    NO_RESPONSE  still unanswered after the window

On DECLINED or NO_RESPONSE the editor gets one notice per invitation, naming the next ranked available reviewer:
not invited yet for this manuscript, verdict CLEAR (or a FLAG the editor already overrode with a written reason),
and under the review limit on a fresh get_reviewer_load (load changes after vetting). If nobody is left the
notice says so and offers "Widen search" (a new run with a larger candidate pool).

Nothing is ever sent automatically: "Invite next" is the editor's approval, re-validates the suggestion, and goes
through the same idempotent send_invitation as the workflow, so approving twice sends one invitation.
All data access goes through the MCP tools; this module only owns its notices and snapshots.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from pydantic import BaseModel

from app.db import Store
from app.graph.workflow import idempotency_key
from app.mcp_client import ToolError, Toolbox, ToolUnavailable
from app.observability import Tracer
from app.schemas import InvitationResult, Policy, ReviewerLoad, Verdict

SENT, ACCEPTED, DECLINED, NO_RESPONSE, WITHDRAWN = "SENT", "ACCEPTED", "DECLINED", "NO_RESPONSE", "WITHDRAWN"
FINISHED = ("completed", "completed_with_errors")
_locks: dict[str, asyncio.Lock] = {}


class FollowupError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class _Invitation(BaseModel):
    id: str
    reviewer_id: str
    status: str
    created_at: float
    run_id: str | None = None


class _InvitationList(BaseModel):
    manuscript_id: str
    invitations: list[_Invitation]


def status_of(status: str, created_at: float, now: float, window_hours: float) -> str:
    if status == "accepted":
        return ACCEPTED
    if status == "withdrawn":
        return WITHDRAWN
    if status == "declined":
        return DECLINED
    return NO_RESPONSE if now - created_at >= window_hours * 3600 else SENT


def _run(store: Store, run_id: str) -> tuple[dict, dict, Policy]:
    row = store.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not row:
        raise FollowupError(f"run {run_id} not found", 404)
    return dict(row), (json.loads(row["state"]) if row["state"] else {}), Policy.model_validate_json(row["policy"])


def ranked_available(state: dict, p: Policy) -> list[tuple[float, str]]:
    """Candidates who may be suggested, best first, scored like the Invitation Ranker
    (weight_expertise x expertise + weight_availability x availability)."""
    overridden = set((state.get("approval") or {}).get("override_ids", []))
    out = []
    for cid, r in state.get("reports", {}).items():
        if cid.startswith("unresolved:"):
            continue
        ok = r["verdict"] == Verdict.CLEAR.value or (r["verdict"] == Verdict.FLAG.value and cid in overridden)
        if not ok:
            continue
        avail = max(0.0, 1.0 - (r.get("active_reviews") or 0) / p.max_active_reviews)
        out.append((round(p.weight_expertise * r.get("expertise", 0.0) + p.weight_availability * avail, 4), cid))
    out.sort(key=lambda t: (-t[0], t[1]))
    return out


async def next_reviewer(tb: Toolbox, state: dict, p: Policy, invited: set[str],
                        only: str | None = None) -> tuple[dict | None, list[dict]]:
    """(suggestion or None, skipped candidates with the reason). Load is re-checked now, not taken from vetting.

    only: consider just this candidate (re-validating a suggestion the editor approved)."""
    reports, skipped = state.get("reports", {}), []
    for score, cid in ranked_available(state, p):
        if cid in invited or (only is not None and cid != only):
            continue
        load = await tb.call("get_reviewer_load", {"author_id": cid}, ReviewerLoad, agent="followups")
        name = reports[cid]["candidate_name"]
        if load.active_reviews >= p.max_active_reviews:
            skipped.append({"author_id": cid, "name": name,
                            "reason": f"now {load.active_reviews} active reviews (limit {p.max_active_reviews})"})
            continue
        return {"author_id": cid, "name": name, "verdict": reports[cid]["verdict"], "score": score,
                "active_reviews": load.active_reviews,
                "overridden": reports[cid]["verdict"] == Verdict.FLAG.value}, skipped
    return None, skipped


def _message(name: str, kind: str, window: int, suggestion: dict | None, suggest: bool) -> str:
    head = {"no_response": f"{name} has not replied in {window} hours.",
            "withdrawn": f"The invitation to {name} was withdrawn (conflict confirmed)."}.get(
        kind, f"{name} declined the invitation.")
    if not suggest:
        return head
    if suggestion:
        return f"{head} Next ranked available reviewer: {suggestion['name']}."
    return f"{head} No eligible reviewer is left in this run: widen the search."


def notices(store: Store, run_id: str) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM followup_notices WHERE run_id=? ORDER BY created_at, id", (run_id,)):
        d = dict(r)
        d["suggestion"] = json.loads(d["suggestion"]) if d["suggestion"] else None
        d["skipped"] = json.loads(d["skipped"])
        out.append(d)
    return out


def snapshot(store: Store, run_id: str) -> dict:
    """Last check of this run: invitation statuses and notices (no new lookups)."""
    row = store.one("SELECT * FROM followup_snapshots WHERE run_id=?", (run_id,))
    return {"run_id": run_id, "checked_at": row["checked_at"] if row else None,
            "invitations": json.loads(row["statuses"]) if row else [], "notices": notices(store, run_id)}


async def check_run(store: Store, tb: Toolbox, run_id: str, now: float) -> dict:
    row, state, p = _run(store, run_id)
    mine = {i["invitation_id"] for i in state.get("invitations", [])}
    if row["status"] not in FINISHED or not mine:
        return snapshot(store, run_id)
    listed = await tb.call("list_invitations", {"manuscript_id": row["manuscript_id"]}, _InvitationList,
                           agent="followups")
    invited = {i.reviewer_id for i in listed.invitations}
    existing = notices(store, run_id)
    known = {n["invitation_id"] for n in existing}
    # each open notice reserves its suggestion, so two notices never name the same next reviewer
    reserved = {n["suggestion"]["author_id"] for n in existing if n["status"] == "open" and n["suggestion"]}
    statuses = []
    for inv in listed.invitations:
        if inv.id not in mine:
            continue
        st = status_of(inv.status, inv.created_at, now, p.invitations.response_window_hours)
        name = state.get("reports", {}).get(inv.reviewer_id, {}).get("candidate_name", inv.reviewer_id)
        statuses.append({"invitation_id": inv.id, "reviewer_id": inv.reviewer_id, "name": name, "status": st,
                         "sent_at": inv.created_at, "hours_since_sent": round((now - inv.created_at) / 3600, 1)})
        if st in (DECLINED, NO_RESPONSE) and inv.id not in known:
            suggest = p.invitations.suggest_next_on_decline
            sugg, skipped = await next_reviewer(tb, state, p, invited | reserved) if suggest else (None, [])
            if sugg:
                reserved.add(sugg["author_id"])
            kind = "declined" if st == DECLINED else "no_response"
            store.execute("INSERT INTO followup_notices(id, run_id, manuscript_id, invitation_id, reviewer_id, kind, "
                          "message, suggestion, skipped, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (f"NOT-{uuid.uuid4().hex[:10]}", run_id, row["manuscript_id"], inv.id, inv.reviewer_id,
                           kind, _message(name, kind, p.invitations.response_window_hours, sugg, suggest),
                           json.dumps(sugg) if sugg else None, json.dumps(skipped), "open", now))
            store.audit("system", "followup_notice", {"run_id": run_id, "invitation_id": inv.id,
                                                      "reviewer_id": inv.reviewer_id, "kind": kind,
                                                      "suggestion": sugg["author_id"] if sugg else None})
    store.execute("INSERT INTO followup_snapshots VALUES (?,?,?) ON CONFLICT(run_id) DO UPDATE SET "
                  "checked_at=excluded.checked_at, statuses=excluded.statuses", (run_id, now, json.dumps(statuses)))
    return snapshot(store, run_id)


async def withdrawal_notice(store: Store, tb: Toolbox, run_id: str, invitation_id: str, reviewer_id: str,
                            now: float) -> dict | None:
    """After the editor confirms a conflict and the invitation is withdrawn: a notice naming the next suitable
    reviewer (same rules as for a decline). Nothing is sent until the editor clicks Invite."""
    row, state, p = _run(store, run_id)
    if store.one("SELECT 1 FROM followup_notices WHERE invitation_id=?", (invitation_id,)):
        return None
    listed = await tb.call("list_invitations", {"manuscript_id": row["manuscript_id"]}, _InvitationList,
                           agent="followups")
    reserved = {n["suggestion"]["author_id"] for n in notices(store, run_id) if n["status"] == "open" and n["suggestion"]}
    sugg, skipped = await next_reviewer(tb, state, p, {i.reviewer_id for i in listed.invitations} | reserved)
    name = state.get("reports", {}).get(reviewer_id, {}).get("candidate_name", reviewer_id)
    nid = f"NOT-{uuid.uuid4().hex[:10]}"
    store.execute("INSERT INTO followup_notices(id, run_id, manuscript_id, invitation_id, reviewer_id, kind, "
                  "message, suggestion, skipped, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (nid, run_id, row["manuscript_id"], invitation_id, reviewer_id, "withdrawn",
                   _message(name, "withdrawn", p.invitations.response_window_hours, sugg, True),
                   json.dumps(sugg) if sugg else None, json.dumps(skipped), "open", now))
    store.audit("system", "followup_notice", {"run_id": run_id, "invitation_id": invitation_id,
                                              "reviewer_id": reviewer_id, "kind": "withdrawn",
                                              "suggestion": sugg["author_id"] if sugg else None})
    return {"notice_id": nid, "suggestion": sugg}


def runs_to_check(store: Store) -> list[str]:
    """Finished runs that sent invitations and still have an invitation without a notice or answer."""
    out = []
    for r in store.query("SELECT id, state FROM runs WHERE status IN ('completed', 'completed_with_errors')"):
        st = json.loads(r["state"]) if r["state"] else {}
        if st.get("invitations"):
            out.append(r["id"])
    return out


async def check(store: Store, settings, now: float, run_ids: list[str] | None = None) -> list[dict]:
    """Check the given runs (default: every run with invitations). Opens the MCP servers only if needed."""
    ids = run_ids if run_ids is not None else runs_to_check(store)
    if not ids:
        return []
    async with Toolbox(Tracer(store, "followups"), settings) as tb:
        return [await check_run(store, tb, rid, now) for rid in ids]


def _notice(store: Store, notice_id: str) -> dict:
    row = store.one("SELECT * FROM followup_notices WHERE id=?", (notice_id,))
    if not row:
        raise FollowupError(f"notice {notice_id} not found", 404)
    return dict(row)


async def invite_next(store: Store, settings, notice_id: str, editor: str, now: float) -> dict:
    """The editor approves the suggestion: re-validate it on current data and send one invitation."""
    lock = _locks.setdefault(notice_id, asyncio.Lock())
    async with lock:
        n = _notice(store, notice_id)
        if n["status"] == "invited":
            return {"notice_id": notice_id, "status": "already_invited", "invitation_id": n["new_invitation_id"]}
        if n["status"] != "open":
            raise FollowupError(f"notice is {n['status']}")
        row, state, p = _run(store, n["run_id"])
        async with Toolbox(Tracer(store, n["run_id"]), settings) as tb:
            listed = await tb.call("list_invitations", {"manuscript_id": n["manuscript_id"]}, _InvitationList,
                                   agent="followups")
            # the person this notice named, unless they are no longer eligible; never someone another open
            # notice names (the editor approved a specific reviewer, not "whoever ranks first now")
            invited = {i.reviewer_id for i in listed.invitations}
            reserved = {o["suggestion"]["author_id"] for o in notices(store, n["run_id"])
                        if o["id"] != notice_id and o["status"] == "open" and o["suggestion"]}
            stored = json.loads(n["suggestion"]) if n["suggestion"] else None
            sugg, skipped = None, []
            if stored and stored["author_id"] not in invited:
                sugg, skipped = await next_reviewer(tb, state, p, invited | reserved, only=stored["author_id"])
            if sugg is None:
                sugg, more = await next_reviewer(tb, state, p, invited | reserved)
                skipped += more
            if sugg is None:
                raise FollowupError("No eligible reviewer is left in this run: widen the search.")
            replaced = stored is not None and stored["author_id"] != sugg["author_id"]
            msg = (f"Dear {sugg['name']},\n\nWe invite you to review \"{state['manuscript']['title']}\".\n"
                   f"Your published work matches this manuscript.\n\nPlease reply with any competing interests.\n"
                   f"-- {editor}")
            try:
                res = await tb.call("send_invitation", {
                    "manuscript_id": n["manuscript_id"], "reviewer_id": sugg["author_id"],
                    "idempotency_key": idempotency_key(n["manuscript_id"], sugg["author_id"]), "message": msg,
                    "run_id": n["run_id"]}, InvitationResult, agent="followups")
            except (ToolError, ToolUnavailable) as e:
                raise FollowupError(f"Invitation could not be sent: {e.message}", 502)
        state.setdefault("invitations", []).append(res.model_dump())
        appr = state.setdefault("approval", {})
        appr.setdefault("reviewer_ids", []).append(sugg["author_id"])
        store.execute("INSERT INTO checkpoints(run_id, step, next_node, state, created_at) VALUES (?,?,?,?,?)",
                      (n["run_id"], state.get("_step", 0), None, json.dumps(state, default=str), time.time()))
        store.execute("UPDATE runs SET state=?, updated_at=? WHERE id=?",
                      (json.dumps(state, default=str), time.time(), n["run_id"]))
        store.execute("UPDATE followup_notices SET status='invited', resolved_at=?, resolved_by=?, "
                      "new_invitation_id=? WHERE id=?", (now, editor, res.invitation_id, notice_id))
        store.audit(editor, "followup_invitation_sent", {
            "run_id": n["run_id"], "notice_id": notice_id, "replaces": n["reviewer_id"],
            "reviewer_id": sugg["author_id"], "invitation_id": res.invitation_id, "status": res.status,
            "suggestion_changed": replaced, "verdict": sugg["verdict"]})
        return {"notice_id": notice_id, "status": res.status, "invitation_id": res.invitation_id,
                "reviewer_id": sugg["author_id"], "name": sugg["name"], "suggestion_changed": replaced,
                "skipped": skipped}


def widen(store: Store, jobs, notice_id: str, editor: str, now: float) -> dict:
    """Start a new run for the manuscript with a larger candidate pool."""
    n = _notice(store, notice_id)
    if n["status"] == "widened":
        return {"notice_id": notice_id, "status": "already_widened", "run_id": n["new_run_id"]}
    if n["status"] != "open":
        raise FollowupError(f"notice is {n['status']}")
    _, _, p = _run(store, n["run_id"])
    pool = min(200, p.candidate_pool + p.widen_step * (p.max_widen_rounds + 1))
    new_rid = jobs.create_run(n["manuscript_id"], {"candidate_pool": pool,
                                                   "coauthor_window_years": p.coauthor_window_years})
    jobs.start(new_rid)
    store.execute("UPDATE followup_notices SET status='widened', resolved_at=?, resolved_by=?, new_run_id=? "
                  "WHERE id=?", (now, editor, new_rid, notice_id))
    store.audit(editor, "followup_widened", {"run_id": n["run_id"], "notice_id": notice_id, "new_run_id": new_rid,
                                             "candidate_pool": pool})
    return {"notice_id": notice_id, "status": "widened", "run_id": new_rid, "candidate_pool": pool}


def dismiss(store: Store, notice_id: str, editor: str, now: float) -> dict:
    n = _notice(store, notice_id)
    if n["status"] != "open":
        return {"notice_id": notice_id, "status": n["status"]}
    store.execute("UPDATE followup_notices SET status='dismissed', resolved_at=?, resolved_by=? WHERE id=?",
                  (now, editor, notice_id))
    store.audit(editor, "followup_dismissed", {"run_id": n["run_id"], "notice_id": notice_id})
    return {"notice_id": notice_id, "status": "dismissed"}
