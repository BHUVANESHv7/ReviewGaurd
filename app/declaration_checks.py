"""Declaration Reconciliation 2.0: checking declarations, cases and their event history.

check_declaration() compares a declaration with fresh evidence (app/conflict/declarations.py, deterministic), stores
the permanent result and opens or updates a case. A case's status is derived from its permanent events.
"""
from __future__ import annotations

import json
import time

from app.db import Store
from app.declaration_service import DeclarationError, _id, versions
from app.schemas import Policy


# ------------------------------------------------------------- comparison (phase 3) --
async def gather_evidence(tb, store: Store, settings, inv, p: Policy, reviewer_id: str):
    """Fresh evidence, through the same authors-mcp tools the Conflict Checker uses (get_author, get_coauthors,
    get_affiliations, get_linked_records) and the same manuscript-author resolution. Not the old report: data may
    have changed since selection (a new paper, a new record link)."""
    from app.agents import conflict_checker
    from app.agents.base import RunContext
    from app.conflict.declarations import Evidence
    from app.graph.workflow import load_manuscript_row
    from app.llm import LLMClient
    from app.mcp_client import ToolError
    from app.observability import Tracer
    from app.schemas import AffiliationsResult, AuthorRecord, CoauthorsResult, LinkedRecordsResult

    tracer = Tracer(store, inv.run_id or "declarations")
    ctx = RunContext(run_id=inv.run_id or "declarations", store=store, tracer=tracer, toolbox=tb,
                     llm=LLMClient(tracer, [], settings), policy=p, settings=settings)
    manuscript = load_manuscript_row(store, inv.manuscript_id)
    failures: list[str] = []
    authors, unresolved = [], []
    try:
        ms, _ = await conflict_checker.resolve_manuscript_authors(ctx, manuscript)
        unresolved = list(ms.unresolved_authors)
        for a in ms.authors:
            authors.append({"author_id": a.author_id, "name": a.name, "owner_name": a.owner_name,
                            "via_id": a.via_id, "link_strength": a.link.strength if a.link else None,
                            "affiliations": [{"institution_id": x.institution_id, "name": x.name,
                                              "start_year": x.start_year, "end_year": x.end_year}
                                             for x in a.affiliations]})
    except ToolError as e:
        failures.append(f"the manuscript authors could not be looked up ({e.message})")

    async def call(tool, args, model):
        try:
            return await tb.call(tool, args, model, agent="declarations")
        except ToolError as e:
            failures.append(f"{tool} failed ({e.message})")
            return None

    rec = await call("get_author", {"author_id": reviewer_id}, AuthorRecord)
    records = [(reviewer_id, None)]
    linked = await call("get_linked_records", {"author_id": reviewer_id}, LinkedRecordsResult)
    if linked:
        records += [(l.author_id, l.strength) for l in linked.links]
    links, affs = [], []
    links_ok = affs_ok = True
    for rid, strength in records:
        cos = await call("get_coauthors", {"author_id": rid, "since_year": 1900}, CoauthorsResult)
        af = await call("get_affiliations", {"author_id": rid}, AffiliationsResult)
        via = rid if rid != reviewer_id else None
        if cos is None:
            links_ok = False
        else:
            links += [{"work_id": l.work_id, "title": l.title, "year": l.year, "doi": l.doi,
                       "coauthor_id": l.coauthor_id, "via_record": via, "link_strength": strength} for l in cos.links]
        if af is None:
            affs_ok = False
        else:
            affs += [{"institution_id": x.institution_id, "name": x.name, "start_year": x.start_year,
                      "end_year": x.end_year, "via_record": via, "link_strength": strength} for x in af.affiliations]
    return Evidence(reviewer_id=reviewer_id, submitted_year=manuscript["submitted_year"],
                    coauthor_links=links if links_ok else None, affiliations=affs if affs_ok else None,
                    authors=authors, unresolved_authors=unresolved,
                    identity_ambiguous=bool(rec and rec.same_name_ids and not rec.orcid), failures=failures)


def store_result(store: Store, declaration_id: str, items: list[dict], opens: bool, now: float) -> str:
    from app.conflict.declarations import summary
    rid = _id("RES")
    store.execute("INSERT INTO declaration_results(id, declaration_id, items, summary, opens_case, computed_at) "
                  "VALUES (?,?,?,?,?,?)", (rid, declaration_id, json.dumps(items), json.dumps(summary(items)),
                                           int(opens), now))
    return rid


def latest_result(store: Store, declaration_id: str) -> dict | None:
    r = store.one("SELECT * FROM declaration_results WHERE declaration_id=? ORDER BY computed_at DESC, id DESC LIMIT 1",
                  (declaration_id,))
    if not r:
        return None
    d = dict(r)
    d["items"], d["summary"] = json.loads(d["items"]), json.loads(d["summary"])
    return d


# ------------------------------------------------------------------- cases --
OPEN_STATUSES = ("awaiting_reviewer", "awaiting_editor", "escalated")
CLOSING = {"dismiss": "resolved", "confirm_conflict": "closed_conflict", "mark_unresolved": "closed_unresolved"}
RESPONSE_OPTIONS = [
    ("wrong_identity", "That's not me (wrong identity)"),
    ("incorrect_record", "The record is incorrect or outdated"),
    ("should_not_count", "The relationship exists, but I believe it should not count under the policy"),
    ("confirmed", "I confirm the relationship"),
    ("other", "Other"),
]
RESPONSE_LABEL = dict(RESPONSE_OPTIONS)


def add_event(store: Store, case_id: str, kind: str, actor: dict, payload: dict, now: float) -> int:
    cur = store.execute("INSERT INTO case_events(case_id, kind, actor_user_id, actor_name, actor_role, payload, "
                        "created_at) VALUES (?,?,?,?,?,?,?)",
                        (case_id, kind, actor.get("id"), actor["name"], actor["role"], json.dumps(payload), now))
    return cur.lastrowid


def events(store: Store, case_id: str) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM case_events WHERE case_id=? ORDER BY id", (case_id,)):
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        out.append(d)
    return out


def case_state(evs: list[dict]) -> dict:
    """Status from the permanent event history (nothing is ever updated in place)."""
    pending: dict[int, dict] = {}
    escalated, closed, decision = False, None, None
    for e in evs:
        k, pl = e["kind"], e["payload"]
        if k == "clarification_requested":
            pending[e["id"]] = e
        elif k == "clarification_response":
            pending.pop(pl.get("request_event_id"), None)
        elif k == "escalated":
            escalated = True
        elif k == "decision":
            decision = pl
            closed = CLOSING.get(pl["action"])
    if closed:
        status = closed
    elif pending:
        status = "awaiting_reviewer"
    elif escalated:
        status = "escalated"
    else:
        status = "awaiting_editor"
    return {"status": status, "open": status in OPEN_STATUSES, "escalated": escalated,
            "pending_requests": sorted(pending), "decision": decision,
            "last_activity": evs[-1]["created_at"] if evs else None}


def cases_for(store: Store, invitation_id: str) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM cases WHERE invitation_id=? ORDER BY opened_at, id", (invitation_id,)):
        d = dict(r)
        d.update(case_state(events(store, d["id"])))
        out.append(d)
    return out


SYSTEM = {"id": None, "name": "ReviewGuard", "role": "system"}


def _auto_requests(store: Store, case_id: str, items: list[dict], p: Policy, now: float) -> list[int]:
    """Phase 4: one neutral clarification request per DISCREPANCY, unless the journal is double-blind (then the
    editor decides what, if anything, to ask)."""
    from app.conflict.declarations import DISCREPANCY, clarification_message
    if p.declarations.double_blind:
        return []
    ids = []
    asked = {(e["payload"].get("question_id"), e["payload"].get("message")) for e in events(store, case_id)
             if e["kind"] == "clarification_requested"}
    for it in items:
        if it["status"] != DISCREPANCY:
            continue
        msg = clarification_message(it)
        if (it["question_id"], msg) in asked:
            continue
        ids.append(add_event(store, case_id, "clarification_requested", SYSTEM,
                             {"question_id": it["question_id"], "message": msg, "by": "system"}, now))
        store.audit("ReviewGuard", "clarification_requested", {"case_id": case_id, "question_id": it["question_id"],
                                                               "automatic": True})
    return ids


async def check_declaration(store: Store, settings, user: dict, inv, p: Policy, declaration_id: str,
                            now: float | None = None) -> dict:
    """Phase 3: compare the declaration with fresh evidence, store the result, open or update the case."""
    from app.conflict.declarations import compare, opens_case, summary
    from app.mcp_client import Toolbox
    from app.observability import Tracer
    now = now or time.time()
    d = next(v for v in versions(store, inv.invitation_id) if v["id"] == declaration_id)
    async with Toolbox(Tracer(store, inv.run_id or "declarations"), settings) as tb:
        ev = await gather_evidence(tb, store, settings, inv, p, d["reviewer_id"])
    items = compare(d["questions"], d["answers"], d["free_text"], ev, p)
    opens = opens_case(items, d["questions"], p.declarations.case_on_unverified)
    result_id = store_result(store, declaration_id, items, opens, now)
    store.audit("ReviewGuard", "declaration_checked", {"declaration_id": declaration_id, "result_id": result_id,
                                                       "invitation_id": inv.invitation_id, "summary": summary(items),
                                                       "opens_case": opens})
    existing = cases_for(store, inv.invitation_id)
    latest = existing[-1] if existing else None
    case_id = None
    if latest and latest["open"]:
        case_id = latest["id"]
        add_event(store, case_id, "declaration_updated", user,
                  {"declaration_id": declaration_id, "result_id": result_id, "version": d["version"],
                   "summary": summary(items)}, now)
    elif opens and not (latest and latest["status"] in ("closed_conflict", "closed_unresolved")):
        case_id = _id("CASE")
        store.execute("INSERT INTO cases(id, invitation_id, manuscript_id, run_id, reviewer_id, opened_at) "
                      "VALUES (?,?,?,?,?,?)", (case_id, inv.invitation_id, inv.manuscript_id, inv.run_id,
                                               d["reviewer_id"], now))
        add_event(store, case_id, "opened", SYSTEM, {"declaration_id": declaration_id, "result_id": result_id,
                                                     "version": d["version"], "summary": summary(items)}, now)
        store.audit("ReviewGuard", "case_opened", {"case_id": case_id, "invitation_id": inv.invitation_id,
                                                   "reviewer_id": d["reviewer_id"], "summary": summary(items)})
    if case_id:
        _auto_requests(store, case_id, items, p, now)
    return {"result_id": result_id, "opens_case": opens, "case_id": case_id, "summary": summary(items)}


# ------------------------------------------------------------- where a reviewer stands --
def standing(store: Store, inv, p: Policy) -> dict:
    """The reviewer's status for one invitation, from their declarations, results and cases.

    cleared     declared, checked, and no open case (none was needed, or the editor dismissed it)
    under_review / awaiting_you   a case is open (awaiting_you: the editor asked them something)
    ineligible  the editor confirmed a conflict or marked the case unresolved
    received    declared but not checked yet (the check could not run)
    A MATCH never changes the R1-R8 verdict; "cleared" only means the declaration step is done."""
    from app.declaration_service import reviewer_state
    st = reviewer_state(store, inv, p)
    if st["status"] != "received":
        return st
    vs = versions(store, inv.invitation_id)
    res = latest_result(store, vs[-1]["id"])
    cs = cases_for(store, inv.invitation_id)
    last = cs[-1] if cs else None
    if last and last["status"] in ("closed_conflict", "closed_unresolved"):
        status = "ineligible"
    elif last and last["open"]:
        status = "awaiting_you" if last["pending_requests"] else "under_review"
    elif res is None:
        status = "received"
    else:
        status = "cleared"
    st.update(status=status, manuscript_access=status == "cleared",
              clarifications=reviewer_clarifications(store, inv.invitation_id), response_options=RESPONSE_OPTIONS)
    return st


def confirmed_reviewer(store: Store, inv, p: Policy) -> bool:
    """Counted as a confirmed reviewer: accepted and the declaration step is cleared (no open or negative case)."""
    return inv.status == "accepted" and standing(store, inv, p)["status"] == "cleared"



# ------------------------------------------------------- clarification (reviewer side, phase 4) --
def reviewer_clarifications(store: Store, invitation_id: str) -> list[dict]:
    """The clarification requests addressed to the reviewer, and their own answers. Only the neutral message
    text: no evidence beyond it, no editor notes, nothing about other candidates."""
    out = []
    for c in cases_for(store, invitation_id):
        evs = events(store, c["id"])
        answers = {e["payload"]["request_event_id"]: e for e in evs if e["kind"] == "clarification_response"}
        for e in evs:
            if e["kind"] != "clarification_requested":
                continue
            a = answers.get(e["id"])
            out.append({"event_id": e["id"], "message": e["payload"]["message"], "asked_at": e["created_at"],
                        "answered": a is not None,
                        "answer_label": RESPONSE_LABEL.get(a["payload"]["response"], "") if a else "",
                        "explanation": a["payload"]["explanation"] if a else ""})
    return out


def respond(store: Store, user: dict, inv, request_event_id: int, response: str, explanation: str,
            now: float | None = None) -> dict:
    """The reviewer answers one open request about their own invitation. Stored permanently; the case then waits
    for the editor once nothing else is pending. Reviewers never change a status themselves."""
    now = now or time.time()
    if response not in RESPONSE_LABEL:
        raise DeclarationError("choose one of the listed responses", 422)
    if len(explanation.strip()) < 3:
        raise DeclarationError("please add a short explanation", 422)
    for c in cases_for(store, inv.invitation_id):
        if request_event_id in c["pending_requests"]:
            if not c["open"]:
                raise DeclarationError("this case is closed", 409)
            eid = add_event(store, c["id"], "clarification_response", user,
                            {"request_event_id": request_event_id, "response": response,
                             "explanation": explanation.strip()}, now)
            store.audit(user["name"], "clarification_response", {"case_id": c["id"], "request_event_id": request_event_id,
                                                                  "response": response})
            return {"case_id": c["id"], "event_id": eid}
    raise DeclarationError("no open request with that id for this invitation", 404)
