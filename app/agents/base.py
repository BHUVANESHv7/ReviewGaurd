"""Shared run context handed to every agent."""
from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings
from app.db import Store
from app.llm import LLMClient
from app.mcp_client import Toolbox
from app.observability import Tracer
from app.schemas import Policy


@dataclass
class RunContext:
    run_id: str
    store: Store
    tracer: Tracer
    toolbox: Toolbox
    llm: LLMClient
    policy: Policy
    settings: Settings
