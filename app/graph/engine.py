"""A small, explicit state-graph runtime (the LangGraph idea, ~150 lines).

Built in-house so every behaviour the blueprint asks for is visible and
explainable: nodes, conditional edges, shared state, checkpoint after every
node, human-approval interrupt, resume from the last checkpoint, and loop /
time guards. Swapping in LangGraph later means mapping `add_node`,
`add_edge`, `add_conditional_edges` and `interrupt_before` one to one.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.db import Store
from app.observability import Tracer

END = "__end__"
NodeFn = Callable[[dict, Any], Awaitable[dict]]
Router = Callable[[dict], str]


class LoopGuardError(RuntimeError):
    pass


class SimulatedCrash(RuntimeError):
    """Raised by RG_CRASH_BEFORE=<node> to demonstrate crash recovery."""


_crashed_once: set[str] = set()


@dataclass
class Graph:
    entry: str
    nodes: dict[str, NodeFn] = field(default_factory=dict)
    edges: dict[str, str | Router] = field(default_factory=dict)
    interrupt_before: set[str] = field(default_factory=set)  # editor approval (state["approval"])
    # Other human pauses: node -> (state key that must be set, run status while waiting, reason)
    pauses: dict[str, tuple[str, str, str]] = field(default_factory=dict)

    def add_pause(self, node: str, state_key: str, status: str, reason: str) -> "Graph":
        self.pauses[node] = (state_key, status, reason)
        return self

    def add_node(self, name: str, fn: NodeFn) -> "Graph":
        self.nodes[name] = fn
        return self

    def add_edge(self, src: str, dst: str) -> "Graph":
        self.edges[src] = dst
        return self

    def add_conditional_edges(self, src: str, router: Router) -> "Graph":
        self.edges[src] = router
        return self

    def validate(self) -> None:
        for n in self.nodes:
            if n not in self.edges:
                raise ValueError(f"node {n} has no outgoing edge")
        for src, dst in self.edges.items():
            if isinstance(dst, str) and dst != END and dst not in self.nodes:
                raise ValueError(f"edge {src} -> {dst}: unknown node")


class Runner:
    def __init__(self, graph: Graph, store: Store, tracer: Tracer, max_steps: int, max_seconds: float):
        graph.validate()
        self.g, self.store, self.tracer = graph, store, tracer
        self.max_steps, self.max_seconds = max_steps, max_seconds

    def checkpoint(self, run_id: str, step: int, next_node: str | None, state: dict, status: str) -> None:
        blob = json.dumps(state, default=str)
        now = time.time()
        self.store.execute("INSERT INTO checkpoints(run_id, step, next_node, state, created_at) VALUES (?,?,?,?,?)",
                           (run_id, step, next_node, blob, now))
        self.store.execute("UPDATE runs SET status=?, next_node=?, state=?, updated_at=? WHERE id=?",
                           (status, next_node, blob, now, run_id))

    @staticmethod
    def latest(store: Store, run_id: str) -> tuple[dict, str | None]:
        row = store.one("SELECT state, next_node FROM checkpoints WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,))
        if not row:
            raise KeyError(f"no checkpoint for run {run_id}")
        return json.loads(row["state"]), row["next_node"]

    async def run(self, run_id: str, state: dict, ctx: Any, start: str | None = None) -> dict:
        node = start or self.g.entry
        step = int(state.get("_step", 0))
        started = time.monotonic()
        while node != END:
            if step >= self.max_steps:
                raise LoopGuardError(f"step limit {self.max_steps} reached at node {node}")
            if time.monotonic() - started > self.max_seconds:
                raise LoopGuardError(f"time limit {self.max_seconds}s reached at node {node}")
            if node in self.g.interrupt_before and not state.get("approval"):
                self.checkpoint(run_id, step, node, state, "awaiting_approval")
                self.tracer.emit("interrupt", node, reason="waiting for editor approval")
                return state
            pause = self.g.pauses.get(node)
            if pause and not state.get(pause[0]):
                self.checkpoint(run_id, step, node, state, pause[1])
                self.tracer.emit("interrupt", node, reason=pause[2])
                return state
            self.checkpoint(run_id, step, node, state, "running")
            crash_at = os.environ.get("RG_CRASH_BEFORE")
            if crash_at == node and run_id not in _crashed_once:
                _crashed_once.add(run_id)
                raise SimulatedCrash(f"simulated crash before {node}")
            self.tracer.emit("node_start", node, step=step)
            t0 = time.perf_counter()
            updates = await self.g.nodes[node](state, ctx)
            state.update(updates or {})
            self.tracer.emit("node_end", node, step=step, duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                             updated=sorted((updates or {}).keys()))
            edge = self.g.edges[node]
            nxt = edge(state) if callable(edge) else edge
            if callable(edge):
                self.tracer.emit("route", node, next=nxt)
            step += 1
            state["_step"] = step
            node = nxt
        self.checkpoint(run_id, step, None, state, state.get("_final_status", "completed"))
        self.tracer.emit("run_complete", None, status=state.get("_final_status", "completed"))
        return state
