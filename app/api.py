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
from app.expertise import panel as panel_optimizer
from app.schemas import ApproveRequest, CreateManuscript, PanelRequest, Policy, RecordResponse, StartRun

TERMINAL = {"completed", "completed_with_errors", "failed", "awaiting_approval"}


@asynccontextmanager
async def lifespan(app: Starlette):
    setup_logging()
    settings = get_settings()
    app.state.store = Store(settings.db_path)
    app.state.jobs = JobManager(app.state.store, settings)
    app.state.jobs.recover_interrupted()
    yield
    for t in app.state.jobs.tasks.values():
        t.cancel()
    app.state.store.close()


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


@handle
async def health(request: Request):
    return JSONResponse({"ok": True, "time": time.time()})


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
    try:
        return JSONResponse(load_manuscript_row(request.app.state.store, request.path_params["mid"]))
    except KeyError as e:
        raise RunError(str(e).strip("'"), 404)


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
    return JSONResponse({"id": mid}, status_code=201)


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
    editor = (request.query_params.get("editor") or "editor")[:80]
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
    body = await _body(request, ApproveRequest)
    jobs: JobManager = request.app.state.jobs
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
    body = await _body(request, RecordResponse)
    res = await request.app.state.jobs.record_reply(rid, body)
    return JSONResponse(res.model_dump(mode="json"), status_code=201 if res.created else 200)


@handle
async def reconcile_replies(request: Request):
    """Fetch replies, re-check accepting reviewers on current data, compare with their declarations."""
    rid = request.path_params["rid"]
    editor = (request.query_params.get("editor") or "editor")[:80]
    return JSONResponse(await request.app.state.jobs.reconcile(rid, editor))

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
    Route("/api/manuscripts", list_manuscripts, methods=["GET"]),
    Route("/api/manuscripts", create_manuscript, methods=["POST"]),
    Route("/api/manuscripts/{mid}", get_manuscript),
    Route("/api/policy", get_policy, methods=["GET"]), Route("/api/policy", put_policy, methods=["PUT"]),
    Route("/api/audit", audit_log), Route("/api/coverage", coverage),
    Route("/api/runs", list_runs, methods=["GET"]), Route("/api/runs", start_run, methods=["POST"]),
    Route("/api/runs/{rid}", get_run), Route("/api/runs/{rid}/events", events),
    Route("/api/runs/{rid}/approve", approve_run, methods=["POST"]),
    Route("/api/runs/{rid}/resume", resume_run, methods=["POST"]),
    Route("/api/runs/{rid}/panel", expertise_panel, methods=["POST"]),
    Route("/api/runs/{rid}/responses", list_replies, methods=["GET"]),
    Route("/api/runs/{rid}/responses", record_reply, methods=["POST"]),
    Route("/api/runs/{rid}/reconcile", reconcile_replies, methods=["POST"]),
    Route("/api/runs/{rid}/report", report), Route("/api/runs/{rid}/trace", trace),
    Route("/api/runs/{rid}/candidates/{cid:path}", get_candidate),
    Mount("/static", app=StaticFiles(directory=ROOT / "app" / "static"), name="static"),
]

app = Starlette(routes=routes, lifespan=lifespan)
