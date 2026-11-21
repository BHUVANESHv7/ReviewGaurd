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
from starlette.routing import Route

from app.config import ROOT, get_settings
from app.conflict.policy import load_policy
from app.db import Store
from app.jobs import JobManager, RunError, run_view
from app.observability import run_report, setup_logging
from app.schemas import ApproveRequest, CreateManuscript, StartRun

TERMINAL = {"completed", "completed_with_errors", "failed", "awaiting_approval"}


@asynccontextmanager
async def lifespan(app: Starlette):
    setup_logging()
    settings = get_settings()
    app.state.store = Store(settings.db_path)
    app.state.jobs = JobManager(app.state.store, settings)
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
        except RunError as e:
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


@handle
async def list_manuscripts(request: Request):
    rows = request.app.state.store.query("SELECT id, title, submitted_year, status FROM manuscripts ORDER BY id")
    return JSONResponse(rows)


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


@handle
async def start_run(request: Request):
    body = await _body(request, StartRun)
    jobs: JobManager = request.app.state.jobs
    run_id = jobs.create_run(body.manuscript_id, body.policy_overrides)
    jobs.start(run_id)
    return JSONResponse({"run_id": run_id, "status": "pending"}, status_code=202)


@handle
async def list_runs(request: Request):
    rows = request.app.state.store.query(
        "SELECT id, manuscript_id, status, created_at, updated_at FROM runs ORDER BY created_at DESC LIMIT 50")
    return JSONResponse(rows)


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
async def resume_run(request: Request):
    rid = request.path_params["rid"]
    jobs: JobManager = request.app.state.jobs
    jobs.resume(rid)
    jobs.start(rid)
    return JSONResponse({"run_id": rid, "status": "pending"}, status_code=202)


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
    after = int(request.query_params.get("after", "0"))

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
    Route("/api/policy", get_policy),
    Route("/api/runs", list_runs, methods=["GET"]), Route("/api/runs", start_run, methods=["POST"]),
    Route("/api/runs/{rid}", get_run), Route("/api/runs/{rid}/events", events),
    Route("/api/runs/{rid}/approve", approve_run, methods=["POST"]),
    Route("/api/runs/{rid}/resume", resume_run, methods=["POST"]),
    Route("/api/runs/{rid}/report", report), Route("/api/runs/{rid}/trace", trace),
]

app = Starlette(routes=routes, lifespan=lifespan)
