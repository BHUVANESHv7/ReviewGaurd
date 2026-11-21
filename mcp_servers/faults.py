"""Fault injection for MCP servers, driven by env vars, so failure handling can be
demonstrated and tested without touching code.

RG_FAULTS="get_coauthors=error:0.3,get_affiliations=slow:2.0,search_experts=error_first:2"
  error:P        raise a transient error with probability P
  slow:S         sleep S seconds before answering (use to trigger client timeouts)
  latency:S      sleep S seconds (simulated network latency, below the timeout)
  error_first:N  fail the first N calls to this tool, then succeed (retry demo)
  permanent:1    always raise a permanent error (should NOT be retried)
RG_FAULT_SEED makes probabilistic faults repeatable.
"""
from __future__ import annotations

import os
import random
import threading
import time

from mcp.server.mcpserver.exceptions import ToolError

_lock = threading.Lock()
_counts: dict[str, int] = {}
_rng = random.Random(int(os.environ.get("RG_FAULT_SEED", "7")))


def _parse() -> dict[str, tuple[str, float]]:
    spec = os.environ.get("RG_FAULTS", "").strip()
    out = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        tool, rule = part.split("=", 1)
        mode, val = rule.split(":", 1)
        out[tool.strip()] = (mode.strip(), float(val))
    return out


FAULTS = _parse()


def inject(tool: str) -> None:
    if tool not in FAULTS:
        return
    mode, val = FAULTS[tool]
    with _lock:
        _counts[tool] = _counts.get(tool, 0) + 1
        n = _counts[tool]
        roll = _rng.random()
    if mode in ("slow", "latency"):
        time.sleep(val)
    elif mode == "error" and roll < val:
        raise ToolError(f"TRANSIENT: injected failure in {tool}")
    elif mode == "error_first" and n <= int(val):
        raise ToolError(f"TRANSIENT: injected failure {n}/{int(val)} in {tool}")
    elif mode == "permanent":
        raise ToolError(f"PERMANENT: injected permanent failure in {tool}")
