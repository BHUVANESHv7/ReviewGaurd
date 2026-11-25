"""Completeness check before invitations are sent (Check 3). Deterministic; enforced on the server.

The same function serves GET /api/runs/{id}/send-checklist (what the approve screen shows) and the approve/send
endpoint, which re-runs it and refuses with 409 when any item fails, so calling the API directly cannot skip it.
Workload and existing invitations are read fresh through editorial-mcp at that moment.

Items: all vetted; no CONFLICT; no UNVERIFIED; FLAG overrides justified; workload re-checked now; no duplicates;
count within policy; no open declaration cases; topics confirmed (only when the topic pause is on).
"""
from __future__ import annotations


from app.agents.conflict_checker import lookup_failed

from app.db import Store
from app.graph.engine import Runner
from app.mcp_client import ServerSpec, Toolbox
from app.observability import Tracer
from app.schemas import MIN_JUSTIFICATION, Policy, ReviewerLoad

EDITORIAL = [ServerSpec("editorial-mcp", "mcp_servers.editorial_mcp.server")]
ACTIVE = ("sent", "accepted")




def _item(key: str, label: str, ok: bool, reason: str, fix: str) -> dict:
    return {"id": key, "label": label, "status": "pass" if ok else "fail", "reason": reason, "fix": None if ok else fix}


def _names(reports: dict, ids: list[str]) -> str:
    return ", ".join(reports.get(i, {}).get("candidate_name", i) for i in ids[:4]) + (" …" if len(ids) > 4 else "")


async def checklist(store: Store, settings, run_id: str, reviewer_ids: list[str], override_ids: list[str],
                    justifications: dict[str, str]) -> dict:
    from pydantic import BaseModel

    class Row(BaseModel):
        id: str
        reviewer_id: str
        status: str
        created_at: float
        run_id: str | None = None

    class Listed(BaseModel):
        manuscript_id: str
        invitations: list[Row]

    row = store.one("SELECT manuscript_id, policy FROM runs WHERE id=?", (run_id,))
    if not row:
        raise KeyError(run_id)
    p = Policy.model_validate_json(row["policy"])
    state, _ = Runner.latest(store, run_id)
    reports = state.get("reports", {})
    ids = list(dict.fromkeys(reviewer_ids))
    base = f"#/runs/{run_id}"
    items = []

    not_vetted = [i for i in ids if i not in reports or i.startswith("unresolved:") or lookup_failed(reports[i])]
    items.append(_item("all_vetted", "All vetted", not not_vetted,
                       "Every selected reviewer has a completed conflict check" if not not_vetted
                       else f"No completed conflict check for: {_names(reports, not_vetted)}", base))
    conflicts = [i for i in ids if reports.get(i, {}).get("verdict") == "CONFLICT"]
    items.append(_item("no_conflict", "No CONFLICT selected", not conflicts,
                       "No selected reviewer has a CONFLICT" if not conflicts
                       else f"CONFLICT: {_names(reports, conflicts)}", f"{base}/review"))
    unverified = [i for i in ids if reports.get(i, {}).get("verdict") == "UNVERIFIED"]
    items.append(_item("no_unverified", "No UNVERIFIED selected", not unverified,
                       "No selected reviewer is UNVERIFIED" if not unverified
                       else f"UNVERIFIED (data missing or ambiguous): {_names(reports, unverified)}",
                       f"{base}/review#needs-judgement"))
    flags = [i for i in ids if reports.get(i, {}).get("verdict") == "FLAG"]
    unjustified = [i for i in flags if i not in override_ids or len((justifications.get(i) or "").strip()) < MIN_JUSTIFICATION]
    items.append(_item("flags_justified", "FLAG overrides justified", not unjustified,
                       (f"{len(flags)} FLAG reviewer(s), each with a written override" if flags else "No FLAG reviewer selected")
                       if not unjustified else f"Needs an override with a written reason: {_names(reports, unjustified)}",
                       f"{base}/review#needs-judgement"))

    loads, listed = {}, None
    async with Toolbox(Tracer(store, run_id), settings, servers=EDITORIAL) as tb:
        for i in ids:
            if i in reports and not i.startswith("unresolved:"):
                loads[i] = (await tb.call("get_reviewer_load", {"author_id": i}, ReviewerLoad, agent="send_checklist"))
        listed = await tb.call("list_invitations", {"manuscript_id": row["manuscript_id"]}, Listed,
                               agent="send_checklist")
    over = [i for i, ld in loads.items() if ld.active_reviews >= p.max_active_reviews]
    items.append(_item("workload_now", "Workload re-checked now", not over,
                       f"Current review load checked for {len(loads)} reviewer(s); all under the limit of "
                       f"{p.max_active_reviews}" if not over else
                       f"Now at or over the review limit: {_names(reports, over)}", f"{base}/review"))
    invited = {r.reviewer_id for r in listed.invitations}
    dups = [i for i in ids if i in invited]
    items.append(_item("no_duplicates", "No duplicates", not dups,
                       "Nobody selected is already invited for this manuscript" if not dups
                       else f"Already invited for this manuscript: {_names(reports, dups)}", f"{base}/invitations"))
    active = sum(1 for r in listed.invitations if r.status in ACTIVE)
    lo, hi = p.invitations.min_per_manuscript, p.invitations.max_per_manuscript
    total = active + len(ids)
    ok_count = len(ids) >= lo and total <= hi
    items.append(_item("count", "Count within policy", ok_count,
                       f"{len(ids)} selected ({total} active invitations in total); policy {lo}–{hi}" if ok_count
                       else (f"Select at least {lo}" if len(ids) < lo
                             else f"{total} active invitations would exceed the maximum of {hi} "
                                  f"({active} already active)"), f"{base}/review"))

    if store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cases'"):  # Declaration Reconciliation
        from app.declaration_checks import cases_for
        open_for = []
        for r in listed.invitations:
            if r.reviewer_id in ids and any(c["open"] for c in cases_for(store, r.id)):
                open_for.append(r.reviewer_id)
        items.append(_item("no_open_cases", "No open declaration cases", not open_for,
                           "No selected reviewer has an open declaration case" if not open_for
                           else f"Open declaration case: {_names(reports, open_for)}", "#/declarations"))
    if p.topics.require_confirmation:
        confirmed = bool(state.get("topics_confirmed"))
        items.append(_item("topics_confirmed", "Topics confirmed", confirmed,
                           "The editor confirmed the topics before the search" if confirmed
                           else "The topics were not confirmed by an editor", base))
    return {"run_id": run_id, "ok": all(i["status"] == "pass" for i in items), "items": items,
            "failing": [i for i in items if i["status"] == "fail"]}


def summary(res: dict) -> str:
    return "; ".join(f"{i['label']}: {i['reason']}" for i in res["failing"])


__all__ = ["checklist", "summary"]
