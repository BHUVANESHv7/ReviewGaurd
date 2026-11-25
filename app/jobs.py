"""Run lifecycle: create, execute in the background, approve, resume.

Status flow:  pending -> running -> awaiting_approval -> running -> completed
                                 \\-> failed (resumable from its last checkpoint)
Runs execute as asyncio background tasks, at most `max_concurrent_runs` at a
time (others wait as `pending`). Each run gets its own MCP connections.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from app.agents.base import RunContext
from app.config import Settings, get_settings
from app.conflict.coverage import run_coverage
from app import consent, privacy
from app.conflict.policy import load_policy
from app.db import Store
from app.graph.engine import Runner
from app.graph.workflow import build_graph
from app.llm import LLMClient, Provider
from app.mcp_client import ServerSpec, Toolbox
from app.observability import Tracer, log
from app import reconciliation
from app.schemas import ApproveRequest, Policy, RecordResponse, ReviewerResponse, Verdict


class RunError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class JobManager:
    def __init__(self, store: Store, settings: Settings | None = None, providers: list[Provider] | None = None,
                 servers: list[ServerSpec] | None = None, server_env: dict[str, str] | None = None):
        self.store = store
        self.settings = settings or get_settings()
        self.providers = providers  # None = build from env
        self.servers = servers
        self.server_env = server_env or {}
        self.sem = asyncio.Semaphore(self.settings.max_concurrent_runs)
        self.tasks: dict[str, asyncio.Task] = {}

    # ---------------------------------------------------------- creation --
    def create_run(self, manuscript_id: str, overrides: dict | None = None) -> str:
        if not self.store.one("SELECT 1 FROM manuscripts WHERE id=?", (manuscript_id,)):
            raise RunError(f"manuscript {manuscript_id} not found", 404)
        try:
            policy = load_policy(self.settings.policy_path, overrides)
        except Exception as e:  # pydantic validation error -> 400
            raise RunError(f"invalid policy override: {e}") from e
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        now = time.time()
        self.store.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                           (run_id, manuscript_id, "pending", policy.model_dump_json(), "load_manuscript", None, None,
                            now, now))
        state = {"run_id": run_id, "manuscript_id": manuscript_id, "warnings": [], "widen_round": 0, "_step": 0}
        self.store.execute("INSERT INTO checkpoints(run_id, step, next_node, state, created_at) VALUES (?,?,?,?,?)",
                           (run_id, 0, "load_manuscript", json.dumps(state), now))
        Tracer(self.store, run_id).emit("status", None, status="pending", manuscript_id=manuscript_id,
                                        policy=policy.model_dump())
        return run_id

    # --------------------------------------------------------- execution --
    def start(self, run_id: str) -> asyncio.Task:
        task = asyncio.create_task(self.execute(run_id))
        self.tasks[run_id] = task
        return task

    async def execute(self, run_id: str) -> dict:
        row = self.store.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not row:
            raise RunError(f"run {run_id} not found", 404)
        policy = Policy.model_validate_json(row["policy"])
        tracer = Tracer(self.store, run_id)
        state, next_node = Runner.latest(self.store, run_id)
        if next_node is None:
            return state
        async with self.sem:
            self._status(run_id, "running")
            tracer.emit("status", None, status="running", resume_from=next_node)
            try:
                async with Toolbox(tracer, self.settings, servers=self.servers, env=self.server_env,
                                   concurrency=policy.vetting_concurrency) as tb:
                    ctx = RunContext(run_id=run_id, store=self.store, tracer=tracer, toolbox=tb,
                                     llm=LLMClient(tracer, self.providers, self.settings, policy.llm_privacy,
                                                   consent=lambda: consent.current(self.store, row["manuscript_id"])),
                                     policy=policy,
                                     settings=self.settings)
                    runner = Runner(build_graph(policy), self.store, tracer, self.settings.max_steps,
                                    self.settings.max_run_seconds)
                    return await runner.run(run_id, state, ctx, start=next_node)
            except Exception as e:  # noqa: BLE001 - any failure leaves a resumable run
                msg = f"{type(e).__name__}: {e}"
                self.store.execute("UPDATE runs SET status='failed', error=?, updated_at=? WHERE id=?",
                                   (msg[:1000], time.time(), run_id))
                tracer.emit("status", None, status="failed", error=msg[:500], resumable=True)
                log.error("run failed", extra={"extra_fields": {"run_id": run_id, "error": msg}})
                return state

    def recover_interrupted(self) -> list[str]:
        """On startup: runs left `running`/`pending` by a stopped server have no task behind them any more.
        Mark them failed so the editor can Resume them from their last checkpoint."""
        rows = self.store.query("SELECT id FROM runs WHERE status IN ('running', 'pending')")
        msg = "interrupted: the server stopped before this run finished"
        for r in rows:
            self.store.execute("UPDATE runs SET status='failed', error=?, updated_at=? WHERE id=?",
                               (msg, time.time(), r["id"]))
            Tracer(self.store, r["id"]).emit("status", None, status="failed", error=msg, resumable=True)
        if rows:
            log.warning("recovered interrupted runs", extra={"extra_fields": {"run_ids": [r["id"] for r in rows]}})
        return [r["id"] for r in rows]

    def _status(self, run_id: str, status: str) -> None:
        self.store.execute("UPDATE runs SET status=?, error=NULL, updated_at=? WHERE id=?",
                           (status, time.time(), run_id))

    # ---------------------------------------------------------- approval --
    def approve(self, run_id: str, req: ApproveRequest) -> None:
        row = self.store.one("SELECT status FROM runs WHERE id=?", (run_id,))
        if not row:
            raise RunError(f"run {run_id} not found", 404)
        if row["status"] not in ("awaiting_approval", "completed_with_errors"):
            raise RunError(f"run is {row['status']}; approval only allowed when awaiting_approval", 409)
        missing = req.justification_errors()  # every override needs a written reason (>= MIN_JUSTIFICATION chars)
        if missing:
            raise RunError(json.dumps(missing), 422)
        state, next_node = Runner.latest(self.store, run_id)
        reports = state.get("reports", {})
        problems = []
        for rid in req.reviewer_ids:
            rep = reports.get(rid)
            if rep is None:
                problems.append(f"{rid}: not a vetted candidate for this run")
            elif rep["verdict"] == Verdict.CONFLICT.value:
                problems.append(f"{rid}: has a CONFLICT and cannot be invited")
            elif rep["verdict"] in (Verdict.FLAG.value, Verdict.UNVERIFIED.value) and rid not in req.override_ids:
                problems.append(f"{rid}: is {rep['verdict']}; add it to override_ids to accept it explicitly")
            elif rid.startswith("unresolved:"):
                problems.append(f"{rid}: unresolved person cannot be invited")
        if problems:
            raise RunError("; ".join(problems), 422)
        req = req.model_copy(update={"justifications": {k: v.strip() for k, v in req.justifications.items()
                                                        if k in req.override_ids}})
        state["approval"] = req.model_dump()
        resume_at = next_node or "send_invitations"
        self.store.execute("INSERT INTO checkpoints(run_id, step, next_node, state, created_at) VALUES (?,?,?,?,?)",
                           (run_id, state.get("_step", 0), resume_at, json.dumps(state, default=str), time.time()))
        self.store.execute("UPDATE runs SET status='pending', next_node=?, state=?, updated_at=? WHERE id=?",
                           (resume_at, json.dumps(state, default=str), time.time(), run_id))
        self.store.audit(req.editor, "approved", {"run_id": run_id, **req.model_dump()})
        Tracer(self.store, run_id).emit("approved", None, editor=req.editor, reviewer_ids=req.reviewer_ids,
                                        override_ids=req.override_ids, justifications=req.justifications)

    def resume(self, run_id: str) -> None:
        row = self.store.one("SELECT status FROM runs WHERE id=?", (run_id,))
        if not row:
            raise RunError(f"run {run_id} not found", 404)
        if row["status"] != "failed":
            raise RunError(f"only failed runs can be resumed (run is {row['status']})", 409)
        self.store.execute("UPDATE runs SET status='pending', updated_at=? WHERE id=?", (time.time(), run_id))
        Tracer(self.store, run_id).emit("status", None, status="pending", resumed=True)


    # ------------------------------------------------- replies & declarations --
    async def record_reply(self, run_id: str, req: RecordResponse) -> ReviewerResponse:
        async with Toolbox(Tracer(self.store, run_id), self.settings, servers=self.servers,
                           env=self.server_env) as tb:
            return await reconciliation.record_reply(self.store, tb, run_id, req)

    async def reconcile(self, run_id: str, editor: str = "editor") -> dict:
        return await reconciliation.reconcile_run(self.store, self.settings, run_id, providers=self.providers,
                                                  servers=self.servers, server_env=self.server_env, editor=editor)

# The eight steps the UI shows. `widen` loops back into step 4; `approval` is the human gate.
STEPS = ["load_manuscript", "extract_topics", "resolve_authors", "find_candidates", "vet_candidates",
         "rank_candidates", "approval", "send_invitations"]
_STEP_OF = {**{n: i + 1 for i, n in enumerate(STEPS)}, "widen": 4}


def run_progress(store: Store, run_id: str, status: str, next_node: str | None, state: dict) -> dict:
    """Where the run is, derived from the events table (node_start / node_end / candidate_vetted)."""
    rows = store.query("SELECT type, agent, data FROM events WHERE run_id=? AND type IN "
                       "('node_start','node_end','candidate_vetted','candidates_found') ORDER BY id", (run_id,))
    node_ms: dict[str, float] = {}
    vetted: set[str] = set()
    current, found = None, 0
    for r in rows:
        if r["type"] == "node_start":
            current = r["agent"]
        elif r["type"] == "node_end":
            d = json.loads(r["data"])
            node_ms[r["agent"]] = round(node_ms.get(r["agent"], 0) + d.get("duration_ms", 0), 1)
        elif r["type"] == "candidate_vetted":
            vetted.add(json.loads(r["data"]).get("candidate"))
        elif r["type"] == "candidates_found":
            found = json.loads(r["data"]).get("count", found)
    if status == "awaiting_approval":
        current = "approval"
    elif status in ("completed", "completed_with_errors"):
        current = "send_invitations"
    elif status == "failed" and next_node:
        current = next_node
    elif current is None:
        current = next_node or "load_manuscript"
    total = len(state.get("candidates", {})) or found
    return {"current_node": current, "step_index": _STEP_OF.get(current, 1), "total_steps": len(STEPS),
            "vetted": len(vetted), "total_candidates": max(total, len(vetted)), "node_ms": node_ms}


def llm_disclosure(store: Store, run_id: str) -> dict:
    """What this run sent to an LLM (from the audit log, which never holds the content)."""
    rows = store.query("SELECT action, details FROM audit_log WHERE action IN ('llm_data_sent', 'llm_not_sent') "
                       "AND json_extract(details, '$.run_id') = ? ORDER BY id", (run_id,))
    return privacy.disclosure([{"action": r["action"], **json.loads(r["details"])} for r in rows])


def run_view(store: Store, run_id: str) -> dict:
    row = store.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not row:
        raise RunError(f"run {run_id} not found", 404)
    state = json.loads(row["state"]) if row["state"] else {}
    return {
        "run_id": run_id, "manuscript_id": row["manuscript_id"], "status": row["status"],
        "next_node": row["next_node"], "error": row["error"], "policy": json.loads(row["policy"]),
        "warnings": state.get("warnings", []), "topics": state.get("topics"),
        "topics_provider": state.get("topics_provider"), "widen_round": state.get("widen_round", 0),
        "shortlist": state.get("shortlist", []), "categories": state.get("categories", {}),
        "reports": state.get("reports", {}),
        "candidates": {k: {"name": v["name"], "sources": v["sources"], "expertise": v["expertise"],
                           "matched_works": v["matched_works"][:2]} for k, v in state.get("candidates", {}).items()},
        "approval": state.get("approval"), "invitations": state.get("invitations", []),
        "send_errors": state.get("send_errors", []),
        "injection_detected": state.get("injection_detected", False),
        "ranker_provider": state.get("ranker_provider"),
        "expertise_coverage": state.get("expertise_coverage"),
        "llm_disclosure": llm_disclosure(store, run_id),
        "ai_consent": consent.current(store, row["manuscript_id"]),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "progress": run_progress(store, run_id, row["status"], row["next_node"], state),
        "coverage": run_coverage(state.get("reports", {}), [i["reviewer_id"] for i in state.get("invitations", [])]),
    }
