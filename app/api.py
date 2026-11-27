"""HTTP API + live progress stream + dashboard.

Built on Starlette (the ASGI toolkit FastAPI is built on). Routes and JSON
contracts are framework-neutral; porting to FastAPI is a decorator swap.

    uvicorn app.api:app --port 8000
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager

from pydantic import ValidationError
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import yaml

from app.config import ROOT, get_settings
from app.conflict.coverage import journal_coverage, report_coverage
from app.conflict.policy import load_policy
from app.db import Store
from app import reconciliation
from app.jobs import JobManager, RunError, run_view
from app.observability import run_report, setup_logging
from app import auth, consent, send_checklist, declaration_checks as checks, declaration_service as decl, followups, portal
from app.clock import Clock, DemoModeOff
from app.expertise import panel as panel_optimizer
from app.mcp_client import ToolError, Toolbox
from app.observability import Tracer
from app.schemas import (
    ApproveRequest, TopicsConfirm, CaseAction, ClarificationAnswer, ConsentUpdate, CreateManuscript, DeclarationSubmit, DemoSwitch, DevClock, DevResponse, InvitationAnswer,
    InvitationResponseResult, LoginRequest, NoticeAction, PanelRequest, Policy, RecordResponse, StartRun,
)

TERMINAL = {"completed", "completed_with_errors", "failed", "awaiting_approval", "awaiting_topics"}


@asynccontextmanager
async def lifespan(app: Starlette):
    setup_logging()
    settings = get_settings()
    app.state.store = Store(settings.db_path)
    app.state.jobs = JobManager(app.state.store, settings)
    app.state.jobs.recover_interrupted()
    app.state.clock = Clock(app.state.store, settings.demo_mode)
    loop = asyncio.create_task(_followup_loop(app))
    yield
    loop.cancel()
    for t in app.state.jobs.tasks.values():
        t.cancel()
    app.state.store.close()


async def _followup_loop(app: Starlette) -> None:
    """Periodic invitation follow-up (policy invitations.check_interval_minutes). Creates notices only; it never
    sends an invitation. A failed check is logged and retried at the next interval."""
    settings = get_settings()
    while True:
        try:
            minutes = load_policy(settings.policy_path).invitations.check_interval_minutes
        except Exception:  # noqa: BLE001 - a broken policy file must not stop the loop
            minutes = 15
        await asyncio.sleep(minutes * 60)
        try:
            await followups.check(app.state.store, settings, app.state.clock.now())
        except Exception as e:  # noqa: BLE001
            Tracer(app.state.store, "followups").emit("warning", "followups", message=f"follow-up check failed: {e}")


def _actor(request: Request) -> str:
    """Who did it, for the audit log: the signed-in user (a name in the request body is not trusted)."""
    u = auth.current_user(request)
    return u["name"]


def _err(status: int, message: str, details=None) -> JSONResponse:
    body = {"error": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(body, status_code=status)


async def _body(request: Request, model):
    try:
        raw = await request.json()
    except (json.JSONDecodeError, ValueError):
        raise RunError("request body must be valid JSON", 400)
    try:
        return model.model_validate(raw)
    except ValidationError as e:
        raise RunError(json.dumps(e.errors(include_url=False, include_context=False), default=str), 422)


def handle(fn):
    async def wrapper(request: Request):
        try:
            return await fn(request)
        except (RunError, reconciliation.ReplyError) as e:
            msg = str(e)
            try:
                return _err(e.status, "validation failed", json.loads(msg))
            except json.JSONDecodeError:
                return _err(e.status, msg)
    return wrapper


@handle
async def index(request: Request):
    return FileResponse(ROOT / "app" / "static" / "index.html")


class RevalidatedStatic(StaticFiles):
    """Static files the browser must revalidate (ETag, usually a 304), so an updated app is never half old:
    ES modules imported by path are otherwise reused from the heuristic cache."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def dataset_info(store) -> dict:
    """Which data this server runs on: 'openalex' (data/ingest_openalex.py marks its database) or 'synthetic'."""
    if not store.one("SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = 'dataset_info'"):
        return {"source": "synthetic"}
    rows = {r["key"]: json.loads(r["value"]) for r in store.query("SELECT key, value FROM dataset_info")}
    return {"source": rows.get("source", "synthetic"), "queries": rows.get("queries", [])}


@handle
async def health(request: Request):
    return JSONResponse({"ok": True, "time": time.time(), "demo_mode": get_settings().demo_mode,
                         "dataset": dataset_info(request.app.state.store),
                         "clock": request.app.state.clock.now() if hasattr(request.app.state, "clock") else None})


def _verdict_counts(state_json: str | None) -> dict[str, int]:
    counts = {"CLEAR": 0, "FLAG": 0, "UNVERIFIED": 0, "CONFLICT": 0}
    if not state_json:
        return counts
    for r in json.loads(state_json).get("reports", {}).values():
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return counts


@handle
async def list_manuscripts(request: Request):
    """Every manuscript with its author names and its latest run (status, verdict counts)."""
    store: Store = request.app.state.store
    rows = store.query("SELECT id, title, submitted_year, status, created_at FROM manuscripts ORDER BY id")
    authors: dict[str, list[str]] = {}
    for a in store.query("SELECT manuscript_id, name FROM manuscript_authors ORDER BY manuscript_id, position"):
        authors.setdefault(a["manuscript_id"], []).append(a["name"])
    latest = {}
    for r in store.query("""SELECT r.id, r.manuscript_id, r.status, r.updated_at, r.next_node, r.error, r.state
                            FROM runs r WHERE r.rowid = (SELECT r2.rowid FROM runs r2
                              WHERE r2.manuscript_id = r.manuscript_id ORDER BY r2.created_at DESC LIMIT 1)"""):
        state = json.loads(r["state"]) if r["state"] else {}
        latest[r["manuscript_id"]] = {
            "id": r["id"], "status": r["status"], "updated_at": r["updated_at"], "next_node": r["next_node"],
            "error": r["error"], "verdict_counts": _verdict_counts(r["state"]),
            "shortlist_size": len(state.get("shortlist", [])), "invitations": len(state.get("invitations", [])),
            "warnings": len(state.get("warnings", []))}
    return JSONResponse([{**m, "authors": authors.get(m["id"], []), "latest_run": latest.get(m["id"])}
                         for m in rows])


@handle
async def get_manuscript(request: Request):
    from app.graph.workflow import load_manuscript_row
    store = request.app.state.store
    try:
        m = load_manuscript_row(store, request.path_params["mid"])
    except KeyError as e:
        raise RunError(str(e).strip("'"), 404)
    return JSONResponse({**m, "ai_consent": consent.current(store, m["id"]),
                         "ai_consent_history": consent.history(store, m["id"])})


@handle
async def manuscript_consent(request: Request):
    """The editor records the author's consent (or its withdrawal: refused, with a note). Future LLM calls only;
    the history and past audit entries stay."""
    body = await _body(request, ConsentUpdate)
    store = request.app.state.store
    mid = request.path_params["mid"]
    if not store.one("SELECT 1 FROM manuscripts WHERE id=?", (mid,)):
        raise RunError(f"manuscript {mid} not found", 404)
    return JSONResponse(consent.record(store, mid, body.ai_consent, _actor(request), body.note))


@handle
async def create_manuscript(request: Request):
    m = await _body(request, CreateManuscript)
    store = request.app.state.store
    mid = m.id or f"MS-{int(time.time() * 1000) % 10**9}"
    if store.one("SELECT 1 FROM manuscripts WHERE id=?", (mid,)):
        raise RunError(f"manuscript {mid} already exists", 409)
    store.execute("INSERT INTO manuscripts VALUES (?,?,?,?,?,?,?,?)",
                  (mid, m.title, m.abstract, json.dumps(m.keywords), m.submitted_year,
                   json.dumps([s.model_dump() for s in m.suggested_reviewers]), "submitted", time.time()))
    for pos, a in enumerate(m.authors):
        store.execute("INSERT INTO manuscript_authors VALUES (?,?,?,?,?)", (mid, pos, a.name, a.email, a.orcid))
    consent.record(store, mid, m.ai_consent, _actor(request), "recorded with the submission")
    return JSONResponse({"id": mid, "ai_consent": m.ai_consent}, status_code=201)


@handle
async def get_policy(request: Request):
    return JSONResponse(load_policy(get_settings().policy_path).model_dump())


POLICY_HEADER = ("# Conflict-of-interest policy for one journal. Edited from the ReviewGuard dashboard.\n"
                 "# Field meanings: see app/schemas.py (Policy). Per-run overrides are still allowed.\n\n")


@handle
async def put_policy(request: Request):
    """Replace the journal policy (validated by the Policy model), write config/policy.yaml, audit the change."""
    new = await _body(request, Policy)
    path = get_settings().policy_path
    old = load_policy(path).model_dump()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(POLICY_HEADER + yaml.safe_dump(new.model_dump(), sort_keys=False, allow_unicode=True),
                    encoding="utf-8", newline="\n")
    changes = {k: {"from": old.get(k), "to": v} for k, v in new.model_dump().items() if old.get(k) != v}
    editor = _actor(request)
    request.app.state.store.audit(editor, "policy_updated", {"changes": changes})
    return JSONResponse({"policy": new.model_dump(), "changes": changes})


@handle
async def audit_log(request: Request):
    try:
        limit = int(request.query_params.get("limit", "100"))
    except ValueError:
        raise RunError("limit must be an integer", 400)
    limit = max(1, min(limit, 1000))
    rows = request.app.state.store.query(
        "SELECT id, ts, actor, action, details FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
    return JSONResponse([{**r, "details": json.loads(r["details"])} for r in rows])



@handle
async def coverage(request: Request):
    """Journal-wide: declared relationships our data confirmed, and every blind spot it missed."""
    rows = request.app.state.store.query(
        "SELECT c.run_id, r.manuscript_id, c.result, c.checked_at FROM reconciliations c "
        "JOIN runs r ON r.id = c.run_id ORDER BY c.checked_at")
    return JSONResponse(journal_coverage([{"run_id": r["run_id"], "manuscript_id": r["manuscript_id"],
                                           "reconciliation": json.loads(r["result"]), "checked_at": r["checked_at"]}
                                          for r in rows]))

@handle
async def start_run(request: Request):
    body = await _body(request, StartRun)
    jobs: JobManager = request.app.state.jobs
    run_id = jobs.create_run(body.manuscript_id, body.policy_overrides)
    jobs.start(run_id)
    return JSONResponse({"run_id": run_id, "status": "pending"}, status_code=202)


@handle
async def list_runs(request: Request):
    mid = request.query_params.get("manuscript_id")
    sql = "SELECT id, manuscript_id, status, created_at, updated_at, next_node, error, policy, state FROM runs"
    rows = request.app.state.store.query(sql + (" WHERE manuscript_id=?" if mid else "") +
                                         " ORDER BY created_at DESC LIMIT 50", (mid,) if mid else ())
    out = []
    for r in rows:
        pol = json.loads(r.pop("policy"))
        counts = _verdict_counts(r.pop("state"))
        out.append({**r, "verdict_counts": counts, "coauthor_window_years": pol.get("coauthor_window_years")})
    return JSONResponse(out)


@handle
async def get_candidate(request: Request):
    """One candidate of one run: search data and conflict report (all eight checks and the profile)."""
    rid, cid = request.path_params["rid"], request.path_params["cid"]
    row = request.app.state.store.one("SELECT state FROM runs WHERE id=?", (rid,))
    if not row:
        raise RunError(f"run {rid} not found", 404)
    state = json.loads(row["state"]) if row["state"] else {}
    cand = state.get("candidates", {}).get(cid)
    rep = state.get("reports", {}).get(cid)
    if rep is None:  # vetted, but the vet node has not checkpointed yet (run still in progress)
        row = request.app.state.store.one("SELECT report FROM conflict_reports WHERE run_id=? AND candidate_id=?",
                                          (rid, cid))
        rep = json.loads(row["report"]) if row else None
    if cand is None and rep is None:
        raise RunError(f"candidate {cid} not found in run {rid}", 404)
    ranked = next((s for s in state.get("shortlist", []) if s["author_id"] == cid), None)
    category = next((k for k, ids in state.get("categories", {}).items() if cid in ids), None)
    if category is None and ranked:
        category = "recommended"
    appr = state.get("approval") or {}
    rec_row = request.app.state.store.one("SELECT result FROM reconciliations WHERE run_id=? AND reviewer_id=?",
                                          (rid, cid))
    return JSONResponse({"run_id": rid, "candidate_id": cid,
                         "reconciliation": json.loads(rec_row["result"]) if rec_row else None,
                         "coverage": report_coverage(rep).model_dump(mode="json") if rep else None, "candidate": cand, "report": rep, "ranked": ranked,
                         "category": category, "approved": cid in appr.get("reviewer_ids", []),
                         "override_justification": (appr.get("justifications") or {}).get(cid),
                         "invitation": next((i for i in state.get("invitations", []) if i["reviewer_id"] == cid),
                                            None)})


@handle
async def get_run(request: Request):
    return JSONResponse(run_view(request.app.state.store, request.path_params["rid"]))


@handle
async def approve_run(request: Request):
    rid = request.path_params["rid"]
    body = (await _body(request, ApproveRequest)).model_copy(update={"editor": _actor(request)})
    jobs: JobManager = request.app.state.jobs
    missing = body.justification_errors()
    if missing:  # the same 422 as before for a missing written reason
        raise RunError(json.dumps(missing), 422)
    # Check 3: the send re-runs the completeness checklist itself; any failing item blocks it, nothing is sent
    store = request.app.state.store
    if not store.one("SELECT 1 FROM runs WHERE id=?", (rid,)):
        raise RunError(f"run {rid} not found", 404)
    res = await send_checklist.checklist(store, get_settings(), rid, body.reviewer_ids, body.override_ids,
                                         body.justifications)
    store.audit(_actor(request), "send_checklist", {"run_id": rid, "allowed": res["ok"],
                                                    "reviewer_ids": body.reviewer_ids,
                                                    "failing": [i["id"] for i in res["failing"]]})
    if not res["ok"]:
        return JSONResponse({"error": "Not sent: " + send_checklist.summary(res), "details": res["failing"],
                             "checklist": res["items"]}, status_code=409)
    jobs.approve(rid, body)
    jobs.start(rid)
    return JSONResponse({"run_id": rid, "status": "pending"}, status_code=202)


@handle
async def expertise_panel(request: Request):
    """Recompute the complementary panel for the editor's size and additions/removals. Uses the run's stored
    coverage matrix (no new lookups); conflict eligibility is unchanged and CONFLICT reviewers can't be added."""
    rid = request.path_params["rid"]
    body = await _body(request, PanelRequest)
    store: Store = request.app.state.store
    row = store.one("SELECT state, policy FROM runs WHERE id=?", (rid,))
    if not row:
        raise RunError(f"run {rid} not found", 404)
    cov = (json.loads(row["state"]) if row["state"] else {}).get("expertise_coverage")
    if not cov or cov.get("error") or "matrix" not in cov:
        raise RunError("this run has no expertise coverage (not ranked yet, or scores were unavailable)", 409)
    try:
        result = panel_optimizer.select(cov, Policy.model_validate_json(row["policy"]), body.size, body.include,
                                        body.exclude)
    except panel_optimizer.PanelError as e:
        raise RunError(str(e), 422)
    return JSONResponse(result)


def _followup_error(e: followups.FollowupError) -> RunError:
    return RunError(str(e), e.status)


# ---------------------------------------------------------- reviewer portal --
def _portal_error(e) -> RunError:
    return RunError(str(e), e.status)


@handle
async def reviewer_invitations(request: Request):
    """The signed-in reviewer's own invitations (title, abstract, status). Never other reviewers' data."""
    user = auth.current_user(request)
    async with portal.toolbox(request.app.state.store, get_settings()) as tb:
        invs = await portal.my_invitations(tb, user)
    return JSONResponse({"reviewer": {"name": user["name"]}, "invitations": [i.model_dump() for i in invs]})


async def _my_invitation(request: Request, tb) -> tuple[dict, object]:
    user = auth.current_user(request)
    try:
        return user, await portal.my_invitation(tb, user, request.path_params["iid"])
    except portal.PortalError as e:
        raise _portal_error(e)


def _decl_error(e: decl.DeclarationError) -> RunError:
    return RunError(str(e), e.status)


@handle
async def reviewer_invitation(request: Request):
    """One of the reviewer's own invitations, with their declaration state (and nothing about anyone else)."""
    store = request.app.state.store
    async with portal.toolbox(store, get_settings()) as tb:
        user, inv = await _my_invitation(request, tb)
    p = decl.run_policy(store, inv.run_id, get_settings())
    return JSONResponse({"invitation": inv.model_dump(), "declaration": checks.standing(store, inv, p)})


@handle
async def reviewer_respond(request: Request):
    """Accept or decline one's own invitation (editorial-mcp record_invitation_response; the first answer wins)."""
    body = await _body(request, InvitationAnswer)
    store = request.app.state.store
    async with portal.toolbox(store, get_settings()) as tb:
        user, inv = await _my_invitation(request, tb)
        if inv.status != "sent":
            raise RunError(f"this invitation is already {inv.status}", 409)
        res = await tb.call("record_invitation_response", {"invitation_id": inv.invitation_id,
                                                           "response": body.response},
                            InvitationResponseResult, agent="portal")
    store.audit(user["name"], f"invitation_{res.status}", {"invitation_id": inv.invitation_id,
                                                            "manuscript_id": inv.manuscript_id,
                                                            "reviewer_id": user["author_id"]})
    return JSONResponse(res.model_dump())


@handle
async def reviewer_declare(request: Request):
    """Submit a declaration (or a corrected one: a new version that links to the previous one)."""
    body = await _body(request, DeclarationSubmit)
    store = request.app.state.store
    settings = get_settings()
    async with portal.toolbox(store, settings) as tb:
        user, inv = await _my_invitation(request, tb)
    p = decl.run_policy(store, inv.run_id, settings)
    try:
        res = decl.submit(store, user, inv, body, p)
    except decl.DeclarationError as e:
        raise _decl_error(e)
    try:  # phase 3: compare with fresh evidence right away (the reviewer only sees a neutral status)
        await checks.check_declaration(store, settings, user, inv, p, res["declaration_id"])
    except ToolError as e:
        store.audit("ReviewGuard", "declaration_check_failed", {"declaration_id": res["declaration_id"],
                                                                "error": e.message})
    return JSONResponse({"declaration_id": res["declaration_id"], "version": res["version"],
                         "declaration": checks.standing(store, inv, p)}, status_code=201)


@handle
async def reviewer_clarify(request: Request):
    """The reviewer answers a clarification request about their own declaration."""
    body = await _body(request, ClarificationAnswer)
    store = request.app.state.store
    async with portal.toolbox(store, get_settings()) as tb:
        user, inv = await _my_invitation(request, tb)
    try:
        res = checks.respond(store, user, inv, body.event_id, body.response, body.explanation)
    except decl.DeclarationError as e:
        raise _decl_error(e)
    p = decl.run_policy(store, inv.run_id, get_settings())
    return JSONResponse({**res, "declaration": checks.standing(store, inv, p)}, status_code=201)


@handle
async def reviewer_manuscript(request: Request):
    """The full manuscript, only once the reviewer's declaration is cleared. Double-blind: without authors."""
    store = request.app.state.store
    async with portal.toolbox(store, get_settings()) as tb:
        user, inv = await _my_invitation(request, tb)
    p = decl.run_policy(store, inv.run_id, get_settings())
    state = checks.standing(store, inv, p)
    if not state["manuscript_access"]:
        raise RunError("The full manuscript is available once your declaration has been checked.", 403)
    from app.graph.workflow import load_manuscript_row
    m = load_manuscript_row(store, inv.manuscript_id)
    out = {"id": m["id"], "title": m["title"], "abstract": m["abstract"], "keywords": m["keywords"],
           "full_text": "The full manuscript file would be attached here."}
    if not p.declarations.double_blind:
        out["authors"] = [a["name"] for a in m["authors"]]
    store.audit(user["name"], "manuscript_opened", {"invitation_id": inv.invitation_id, "manuscript_id": m["id"]})
    return JSONResponse(out)


# ------------------------------------------------------- declaration cases (editors) --
@handle
async def declaration_queue(request: Request):
    """Open and closed declaration cases (filter: ?status=awaiting_reviewer|awaiting_editor|escalated|...)."""
    return JSONResponse(checks.queue(request.app.state.store, request.query_params.get("status") or None))


@handle
async def declaration_case(request: Request):
    try:
        return JSONResponse(checks.case_detail(request.app.state.store, request.path_params["cid"]))
    except decl.DeclarationError as e:
        raise _decl_error(e)


@handle
async def declaration_action(request: Request):
    body = await _body(request, CaseAction)
    store = request.app.state.store
    settings = get_settings()
    row = store.one("SELECT run_id FROM cases WHERE id=?", (request.path_params["cid"],))
    p = decl.run_policy(store, row["run_id"] if row else None, settings)
    try:
        res = await checks.act(store, settings, auth.current_user(request), request.path_params["cid"], body.action,
                               body.reason, p, body.message, body.correction.model_dump() if body.correction else None)
    except decl.DeclarationError as e:
        raise _decl_error(e)
    except ToolError as e:
        raise RunError(f"Could not complete the action: {e.message}", 502)
    return JSONResponse(res)


# ------------------------------------------------------------------ auth --
@handle
async def auth_login(request: Request):
    body = await _body(request, LoginRequest)
    try:
        token, user = auth.login(request.app.state.store, body.username, body.password)
    except auth.AuthError as e:
        raise RunError(str(e), e.status)
    request.app.state.store.audit(user["name"], "signed_in", {"user": user["username"], "role": user["role"]})
    resp = JSONResponse({"user": user, "demo_mode": get_settings().demo_mode})
    auth.set_cookie(resp, token, get_settings().cookie_secure)
    return resp


@handle
async def auth_logout(request: Request):
    auth.logout(request.app.state.store, request.cookies.get(auth.COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@handle
async def auth_me(request: Request):
    """The signed-in user, or {"user": null} (public, so a signed-out page load is not an error)."""
    user = auth.user_for_token(request.app.state.store, request.cookies.get(auth.COOKIE))
    return JSONResponse({"user": user, "demo_mode": get_settings().demo_mode,
                         "dataset": dataset_info(request.app.state.store)})


@handle
async def auth_demo_users(request: Request):
    """Demo mode only: the seeded demo users (never passwords), for the login buttons and the role switcher."""
    _demo_only()
    rows = request.app.state.store.query("SELECT * FROM users WHERE username LIKE '%@demo' ORDER BY role, username")
    return JSONResponse([auth.public_user(r) for r in rows])


@handle
async def auth_demo_switch(request: Request):
    """Demo mode only: sign in as (or switch to) a seeded demo user without a password, so one person can show
    both sides. Outside demo mode this endpoint does not exist (404)."""
    _demo_only()
    body = await _body(request, DemoSwitch)
    row = request.app.state.store.one("SELECT * FROM users WHERE username = ? AND username LIKE '%@demo'",
                                      (body.username.lower(),))
    if not row:
        raise RunError("no such demo user", 404)
    auth.logout(request.app.state.store, request.cookies.get(auth.COOKIE))
    token = auth.start_session(request.app.state.store, row["id"])
    request.app.state.store.audit(row["name"], "demo_role_switch", {"user": row["username"], "role": row["role"]})
    resp = JSONResponse({"user": auth.public_user(row)})
    auth.set_cookie(resp, token, get_settings().cookie_secure)
    return resp


@handle
async def followup_view(request: Request):
    """Invitation statuses and follow-up notices of a run, as of the last check (no new lookups)."""
    rid = request.path_params["rid"]
    run_view(request.app.state.store, rid)  # 404 if missing
    out = followups.snapshot(request.app.state.store, rid)
    return JSONResponse({**out, "now": request.app.state.clock.now()})


@handle
async def followup_check(request: Request):
    """"Check now": derive each invitation's status and create notices for declines and overdue invitations."""
    rid = request.path_params["rid"]
    store = request.app.state.store
    run_view(store, rid)
    now = request.app.state.clock.now()
    try:
        res = await followups.check(store, get_settings(), now, [rid])
    except ToolError as e:
        raise RunError(f"Follow-up check failed: {e.message}", 502)
    out = res[0] if res else followups.snapshot(store, rid)
    return JSONResponse({**out, "now": now})


@handle
async def notice_invite(request: Request):
    """The editor approves "Invite next": re-validated, sent once (idempotent)."""
    body = await _body(request, NoticeAction)
    try:
        res = await followups.invite_next(request.app.state.store, get_settings(), request.path_params["nid"],
                                          _actor(request), request.app.state.clock.now())
    except followups.FollowupError as e:
        raise _followup_error(e)
    return JSONResponse(res)


@handle
async def notice_widen(request: Request):
    body = await _body(request, NoticeAction)
    try:
        res = followups.widen(request.app.state.store, request.app.state.jobs, request.path_params["nid"],
                              _actor(request), request.app.state.clock.now())
    except followups.FollowupError as e:
        raise _followup_error(e)
    return JSONResponse(res, status_code=202 if res["status"] == "widened" else 200)


@handle
async def notice_dismiss(request: Request):
    body = await _body(request, NoticeAction)
    try:
        res = followups.dismiss(request.app.state.store, request.path_params["nid"], _actor(request),
                                request.app.state.clock.now())
    except followups.FollowupError as e:
        raise _followup_error(e)
    return JSONResponse(res)


def _demo_only():
    if not get_settings().demo_mode:
        raise RunError("not found", 404)  # dev endpoints do not exist outside demo mode


@handle
async def dev_clock(request: Request):
    """Demo mode only: move the app's clock forward (e.g. 49 hours, to show an overdue invitation)."""
    _demo_only()
    body = await _body(request, DevClock)
    try:
        now = request.app.state.clock.advance(body.advance_hours)
    except DemoModeOff as e:
        raise RunError(str(e), 404)
    request.app.state.store.audit("demo", "demo_clock_advanced", {"hours": body.advance_hours})
    return JSONResponse({"now": now, "offset_hours": round(request.app.state.clock.offset() / 3600, 2)})


@handle
async def dev_response(request: Request):
    """Demo mode only: simulate a reviewer accepting or declining (editorial-mcp record_invitation_response)."""
    _demo_only()
    body = await _body(request, DevResponse)
    store = request.app.state.store
    async with Toolbox(Tracer(store, "demo"), get_settings()) as tb:
        try:
            res = await tb.call("record_invitation_response", {"invitation_id": request.path_params["iid"],
                                                               "response": body.response},
                                InvitationResponseResult, agent="demo")
        except ToolError as e:
            raise RunError(e.message, 404 if e.message.startswith("NOT_FOUND") else 422)
    store.audit("demo", "demo_invitation_response", res.model_dump())
    return JSONResponse(res.model_dump())


@handle
async def confirm_topics(request: Request):
    """The editor confirms (and may edit) the AI's topics; the run then continues to the reviewer search."""
    rid = request.path_params["rid"]
    body = await _body(request, TopicsConfirm)
    jobs: JobManager = request.app.state.jobs
    res = jobs.confirm_topics(rid, body, _actor(request))
    jobs.start(rid)
    return JSONResponse({**res, "status": "pending"}, status_code=202)


@handle
async def get_send_checklist(request: Request):
    """The completeness checklist for a selection (?selection={"reviewer_ids": [...], "override_ids": [...],
    "justifications": {...}}). The send endpoint re-runs the same checks itself."""
    rid = request.path_params["rid"]
    store = request.app.state.store
    if not store.one("SELECT 1 FROM runs WHERE id=?", (rid,)):
        raise RunError(f"run {rid} not found", 404)
    try:
        sel = json.loads(request.query_params.get("selection") or "{}")
        ids, ov, just = list(sel.get("reviewer_ids", [])), list(sel.get("override_ids", [])), dict(sel.get("justifications", {}))
    except (ValueError, TypeError, AttributeError):
        raise RunError("selection must be JSON: {reviewer_ids, override_ids, justifications}", 400)
    return JSONResponse(await send_checklist.checklist(store, get_settings(), rid, ids, ov, just))


@handle
async def resume_run(request: Request):
    rid = request.path_params["rid"]
    jobs: JobManager = request.app.state.jobs
    jobs.resume(rid)
    jobs.start(rid)
    return JSONResponse({"run_id": rid, "status": "pending"}, status_code=202)



@handle
async def list_replies(request: Request):
    """Invited reviewers with their reply (awaiting / declined / accepted) and latest reconciliation."""
    return JSONResponse(reconciliation.view(request.app.state.store, request.path_params["rid"]))


@handle
async def record_reply(request: Request):
    rid = request.path_params["rid"]
    body = (await _body(request, RecordResponse)).model_copy(update={"editor": _actor(request)})
    res = await request.app.state.jobs.record_reply(rid, body)
    return JSONResponse(res.model_dump(mode="json"), status_code=201 if res.created else 200)


@handle
async def reconcile_replies(request: Request):
    """Fetch replies, re-check accepting reviewers on current data, compare with their declarations."""
    rid = request.path_params["rid"]
    return JSONResponse(await request.app.state.jobs.reconcile(rid, _actor(request)))

@handle
async def report(request: Request):
    rid = request.path_params["rid"]
    run_view(request.app.state.store, rid)  # 404 if missing
    return JSONResponse(run_report(request.app.state.store, rid))


@handle
async def trace(request: Request):
    rid = request.path_params["rid"]
    rows = request.app.state.store.query("SELECT id, ts, type, agent, data FROM events WHERE run_id=? ORDER BY id",
                                         (rid,))
    return JSONResponse([{**r, "data": json.loads(r["data"])} for r in rows])


@handle
async def events(request: Request):
    """SSE: replays the run's trace, then streams new events until the run stops or pauses."""
    rid = request.path_params["rid"]
    store: Store = request.app.state.store
    run_view(store, rid)
    try:
        after = int(request.query_params.get("after", "0"))
    except ValueError:
        raise RunError("after must be an integer event id", 400)

    async def gen():
        last, idle = after, 0
        while True:
            if await request.is_disconnected():
                return
            rows = store.query("SELECT id, ts, type, agent, data FROM events WHERE run_id=? AND id>? ORDER BY id",
                               (rid, last))
            for r in rows:
                last = r["id"]
                yield {"id": str(r["id"]), "event": "trace",
                       "data": json.dumps({"type": r["type"], "agent": r["agent"], "ts": r["ts"],
                                           "data": json.loads(r["data"])})}
            status = store.one("SELECT status FROM runs WHERE id=?", (rid,))["status"]
            idle = 0 if rows else idle + 1
            if status in TERMINAL and idle >= 2:
                yield {"event": "end", "data": json.dumps({"status": status})}
                return
            await asyncio.sleep(0.25)

    return EventSourceResponse(gen())


routes = [
    Route("/", index), Route("/api/health", health),
    Route("/api/auth/login", auth_login, methods=["POST"]), Route("/api/auth/logout", auth_logout, methods=["POST"]),
    Route("/api/auth/me", auth_me, methods=["GET"]),
    Route("/api/auth/demo-users", auth_demo_users, methods=["GET"]),
    Route("/api/auth/demo-switch", auth_demo_switch, methods=["POST"]),
    Route("/api/declarations/cases", declaration_queue, methods=["GET"]),
    Route("/api/declarations/cases/{cid}", declaration_case, methods=["GET"]),
    Route("/api/declarations/cases/{cid}/actions", declaration_action, methods=["POST"]),
    Route("/api/reviewer/invitations", reviewer_invitations, methods=["GET"]),
    Route("/api/reviewer/invitations/{iid}", reviewer_invitation, methods=["GET"]),
    Route("/api/reviewer/invitations/{iid}/respond", reviewer_respond, methods=["POST"]),
    Route("/api/reviewer/invitations/{iid}/declaration", reviewer_declare, methods=["POST"]),
    Route("/api/reviewer/invitations/{iid}/manuscript", reviewer_manuscript, methods=["GET"]),
    Route("/api/reviewer/invitations/{iid}/clarification", reviewer_clarify, methods=["POST"]),
    Route("/api/manuscripts", list_manuscripts, methods=["GET"]),
    Route("/api/manuscripts", create_manuscript, methods=["POST"]),
    Route("/api/manuscripts/{mid}", get_manuscript),
    Route("/api/manuscripts/{mid}/consent", manuscript_consent, methods=["POST"]),
    Route("/api/policy", get_policy, methods=["GET"]), Route("/api/policy", put_policy, methods=["PUT"]),
    Route("/api/audit", audit_log), Route("/api/coverage", coverage),
    Route("/api/runs", list_runs, methods=["GET"]), Route("/api/runs", start_run, methods=["POST"]),
    Route("/api/runs/{rid}", get_run), Route("/api/runs/{rid}/events", events),
    Route("/api/runs/{rid}/approve", approve_run, methods=["POST"]),
    Route("/api/runs/{rid}/resume", resume_run, methods=["POST"]),
    Route("/api/runs/{rid}/topics", confirm_topics, methods=["POST"]),
    Route("/api/runs/{rid}/send-checklist", get_send_checklist, methods=["GET"]),
    Route("/api/runs/{rid}/panel", expertise_panel, methods=["POST"]),
    Route("/api/runs/{rid}/followups", followup_view, methods=["GET"]),
    Route("/api/runs/{rid}/followups/check", followup_check, methods=["POST"]),
    Route("/api/notices/{nid}/invite", notice_invite, methods=["POST"]),
    Route("/api/notices/{nid}/widen", notice_widen, methods=["POST"]),
    Route("/api/notices/{nid}/dismiss", notice_dismiss, methods=["POST"]),
    Route("/api/dev/clock", dev_clock, methods=["POST"]),
    Route("/api/dev/invitations/{iid}/response", dev_response, methods=["POST"]),
    Route("/api/runs/{rid}/responses", list_replies, methods=["GET"]),
    Route("/api/runs/{rid}/responses", record_reply, methods=["POST"]),
    Route("/api/runs/{rid}/reconcile", reconcile_replies, methods=["POST"]),
    Route("/api/runs/{rid}/report", report), Route("/api/runs/{rid}/trace", trace),
    Route("/api/runs/{rid}/candidates/{cid:path}", get_candidate),
    Mount("/static", app=RevalidatedStatic(directory=ROOT / "app" / "static"), name="static"),
]

app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(auth.AuthMiddleware)])
