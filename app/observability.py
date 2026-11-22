"""Tracing, structured logs, token and cost accounting.

Every agent step, routing decision, tool call and LLM call becomes a row in the
`events` table (the trace, also streamed to the dashboard over SSE), and LLM /
tool calls also land in `llm_calls` / `tool_calls` for the cost-latency report.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

from app.db import Store

# USD per 1M tokens (input, output). ESTIMATES: check your provider's current pricing.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gpt-4o-mini": (0.15, 0.60),
    # Groq (OpenAI-compatible: RG_OPENAI_BASE_URL=https://api.groq.com/openai/v1)
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "offline-heuristic": (0.0, 0.0),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    return round(input_tokens / 1e6 * pin + output_tokens / 1e6 * pout, 8)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": round(record.created, 3), "level": record.levelname, "logger": record.name,
                   "msg": record.getMessage()}
        payload.update(getattr(record, "extra_fields", {}))
        return json.dumps(payload, default=str)


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("reviewguard")
    if root.handlers:
        return
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter())
    root.addHandler(h)
    root.setLevel(level)


log = logging.getLogger("reviewguard")


class Tracer:
    """Per-run trace writer. Cheap enough to call on every step."""

    def __init__(self, store: Store, run_id: str | None):
        self.store = store
        self.run_id = run_id or "-"

    def emit(self, type_: str, agent: str | None = None, **data: Any) -> None:
        self.store.execute("INSERT INTO events(run_id, ts, type, agent, data) VALUES (?,?,?,?,?)",
                           (self.run_id, time.time(), type_, agent, json.dumps(data, default=str)))
        log.info(type_, extra={"extra_fields": {"run_id": self.run_id, "agent": agent, **data}})

    def llm_call(self, agent: str, provider: str, model: str, input_tokens: int, output_tokens: int,
                 latency_ms: float, attempts: int, ok: bool, error: str | None = None) -> float:
        cost = estimate_cost(model, input_tokens, output_tokens) if ok else 0.0
        self.store.execute(
            "INSERT INTO llm_calls(run_id, agent, provider, model, input_tokens, output_tokens, cost_usd, latency_ms,"
            " attempts, ok, error, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.run_id, agent, provider, model, input_tokens, output_tokens, cost, latency_ms, attempts,
             int(ok), error, time.time()))
        self.emit("llm_call", agent, provider=provider, model=model, input_tokens=input_tokens,
                  output_tokens=output_tokens, cost_usd=cost, latency_ms=round(latency_ms, 1), ok=ok, error=error)
        return cost

    def tool_call(self, server: str, tool: str, latency_ms: float, attempts: int, ok: bool,
                  error: str | None = None, agent: str | None = None) -> None:
        self.store.execute(
            "INSERT INTO tool_calls(run_id, server, tool, latency_ms, attempts, ok, error, ts) VALUES (?,?,?,?,?,?,?,?)",
            (self.run_id, server, tool, latency_ms, attempts, int(ok), error, time.time()))
        if not ok or attempts > 1:  # successful first-try calls are summarised in the report, not the live feed
            self.emit("tool_call", agent, server=server, tool=tool, latency_ms=round(latency_ms, 1),
                      attempts=attempts, ok=ok, error=error)


def run_report(store: Store, run_id: str) -> dict:
    """Tokens, cost, latency and failure stats for one run (per agent and per tool)."""
    llm = store.query("""SELECT agent, provider, model, COUNT(*) calls, SUM(input_tokens) input_tokens,
                         SUM(output_tokens) output_tokens, ROUND(SUM(cost_usd), 6) cost_usd,
                         ROUND(AVG(latency_ms), 1) avg_latency_ms, SUM(attempts) attempts,
                         SUM(1 - ok) failures
                         FROM llm_calls WHERE run_id = ? GROUP BY agent, provider, model""", (run_id,))
    tools = store.query("""SELECT server, tool, COUNT(*) calls, ROUND(AVG(latency_ms), 1) avg_latency_ms,
                           ROUND(MAX(latency_ms), 1) max_latency_ms, SUM(attempts - 1) retries,
                           SUM(1 - ok) failures
                           FROM tool_calls WHERE run_id = ? GROUP BY server, tool ORDER BY server, tool""",
                        (run_id,))
    run = store.one("SELECT created_at, updated_at, status FROM runs WHERE id = ?", (run_id,)) or {}
    nodes = store.query("""SELECT agent, data FROM events WHERE run_id = ? AND type = 'node_end'""", (run_id,))
    node_ms: dict[str, float] = {}
    for n in nodes:
        d = json.loads(n["data"])
        node_ms[n["agent"]] = round(node_ms.get(n["agent"], 0) + d.get("duration_ms", 0), 1)
    totals = {
        "llm_calls": sum(r["calls"] for r in llm),
        "input_tokens": sum(r["input_tokens"] or 0 for r in llm),
        "output_tokens": sum(r["output_tokens"] or 0 for r in llm),
        "cost_usd": round(sum(r["cost_usd"] or 0 for r in llm), 6),
        "tool_calls": sum(r["calls"] for r in tools),
        "tool_retries": sum(r["retries"] or 0 for r in tools),
        "tool_failures": sum(r["failures"] or 0 for r in tools),
        "wall_seconds": round((run.get("updated_at", 0) or 0) - (run.get("created_at", 0) or 0), 2),
        "status": run.get("status"),
    }
    return {"run_id": run_id, "totals": totals, "per_agent_llm": llm, "per_tool": tools, "node_ms": node_ms}
