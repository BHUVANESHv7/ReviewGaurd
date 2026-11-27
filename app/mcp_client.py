"""MCP client side: connect to both servers, discover tools, call them safely.

What "safely" means here:
  * discovery: tools are found by listing each server, not hard-coded; a tool
    the workflow needs but no server offers raises ToolUnavailable.
  * an unreachable server is marked down; its tools raise ToolUnavailable
    instead of crashing the run.
  * timeouts per call; bounded retries with exponential backoff + jitter for
    TRANSIENT errors and timeouts only. NOT_FOUND / INVALID / PERMANENT and
    schema-invalid results are never retried.
  * a semaphore per server caps concurrency, and a token bucket caps call rate.
  * results are validated against Pydantic models before agents see them.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, TypeVar

import anyio
from mcp import StdioServerParameters
from mcp.client.client import Client
from pydantic import BaseModel, ValidationError

from app.config import ROOT, Settings, get_settings
from app.observability import Tracer

T = TypeVar("T", bound=BaseModel)

# authors-mcp tools that need the expertise index, which the server builds on the first such call.
INDEX_TOOLS = frozenset({"search_experts", "score_components", "get_recent_similar_papers"})


class ToolError(Exception):
    def __init__(self, tool: str, message: str, transient: bool):
        super().__init__(f"{tool}: {message}")
        self.tool, self.message, self.transient = tool, message, transient


class ToolUnavailable(ToolError):
    def __init__(self, tool: str, message: str):
        super().__init__(tool, message, transient=False)


class RateLimiter:
    """Token bucket: at most `rate` calls per second, small bursts allowed."""

    def __init__(self, rate: float, burst: int = 10):
        self.rate, self.capacity = rate, burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self.lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


@dataclass
class ServerSpec:
    name: str
    module: str
    required: bool = True


DEFAULT_SERVERS = [ServerSpec("authors-mcp", "mcp_servers.authors_mcp.server"),
                   ServerSpec("editorial-mcp", "mcp_servers.editorial_mcp.server")]


@dataclass
class _Conn:
    spec: ServerSpec
    client: Client | None = None
    tools: dict[str, dict] = field(default_factory=dict)
    error: str | None = None
    sem: asyncio.Semaphore | None = None
    limiter: RateLimiter | None = None


def _classify(text: str) -> bool:
    """True if an MCP error message is transient (worth retrying)."""
    t = text.upper()
    if any(k in t for k in ("NOT_FOUND", "INVALID", "PERMANENT", "UNKNOWN TOOL", "VALIDATION ERROR")):
        return False
    return "TRANSIENT" in t or "TIMEOUT" in t or "BUSY" in t


class Toolbox:
    """Async context manager owning the MCP connections for one workflow run."""

    def __init__(self, tracer: Tracer, settings: Settings | None = None, servers: list[ServerSpec] | None = None,
                 env: dict[str, str] | None = None, concurrency: int = 5):
        self.settings = settings or get_settings()
        self.tracer = tracer
        self.servers = servers or DEFAULT_SERVERS
        self.env = env or {}
        self.concurrency = concurrency
        self.conns: dict[str, _Conn] = {}
        self.tool_owner: dict[str, str] = {}
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> "Toolbox":
        """Start every server at the same time (each one is a Python process that takes ~2 s to import), and
        keep each connection open in its own task until the Toolbox closes."""
        await self._stack.__aenter__()
        import os
        env = {**os.environ, **self.env, "RG_DB_PATH": str(self.settings.db_path),
               "RG_OUTBOX_DIR": str(self.settings.outbox_dir), "PYTHONPATH": str(ROOT)}
        self._closing = anyio.Event()
        tg = await self._stack.enter_async_context(anyio.create_task_group())
        ready = []
        for spec in self.servers:
            conn = _Conn(spec, sem=asyncio.Semaphore(self.concurrency),
                         limiter=RateLimiter(self.settings.tool_rate_per_s, burst=20))
            self.conns[spec.name] = conn
            ev = anyio.Event()
            ready.append(ev)
            tg.start_soon(self._hold, spec, conn, env, ev)
        for ev in ready:
            await ev.wait()
        for spec in self.servers:  # register tools in a stable order (first server wins a name clash)
            for name in self.conns[spec.name].tools:
                self.tool_owner.setdefault(name, spec.name)
        return self

    async def _hold(self, spec: ServerSpec, conn: "_Conn", env: dict, ready: anyio.Event) -> None:
        """Owns one server's connection. Never raises: a dead server must not cancel the run."""
        params = StdioServerParameters(command=sys.executable, args=["-m", spec.module], env=env, cwd=str(ROOT))
        try:
            async with Client(params) as client:
                with anyio.fail_after(20):
                    listed = await client.list_tools()
                for t in listed.tools:
                    conn.tools[t.name] = {"description": t.description, "input_schema": t.input_schema}
                conn.client = client
                self.tracer.emit("mcp_connected", None, server=spec.name, tools=sorted(conn.tools))
                ready.set()
                await self._closing.wait()
        except anyio.get_cancelled_exc_class():
            raise
        except BaseException as exc:  # noqa: BLE001 - startup failure or a crash while shutting down
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if not ready.is_set():
                conn.error = f"{type(exc).__name__}: {str(exc)[:200]}"
                conn.client = None
                self.tracer.emit("mcp_unavailable", None, server=spec.name, error=conn.error)
        finally:
            ready.set()

    async def __aexit__(self, *exc: Any) -> None:
        self._closing.set()
        try:
            await self._stack.__aexit__(*exc)
        except BaseException:  # noqa: BLE001 - shutting down a crashed stdio child can raise; ignore
            pass

    # ------------------------------------------------------------------ API --
    def available(self, server: str) -> bool:
        c = self.conns.get(server)
        return bool(c and c.client and not c.error)

    def discovered(self) -> dict[str, list[str]]:
        return {name: sorted(c.tools) for name, c in self.conns.items()}

    def require(self, *tools: str) -> None:
        missing = [t for t in tools if t not in self.tool_owner]
        if missing:
            raise ToolUnavailable(",".join(missing), "no connected MCP server offers this tool")

    async def call(self, tool: str, args: dict, model: type[T], agent: str | None = None,
                   timeout: float | None = None) -> T:
        server = self.tool_owner.get(tool)
        if server is None:
            down = [n for n, c in self.conns.items() if c.error]
            raise ToolUnavailable(tool, f"tool not discovered (servers down: {down or 'none'})")
        conn = self.conns[server]
        if conn.error or conn.client is None:
            raise ToolUnavailable(tool, f"{server} is unavailable: {conn.error}")
        timeout = timeout or (self.settings.index_timeout_s if tool in INDEX_TOOLS else self.settings.tool_timeout_s)
        max_attempts = 1 + self.settings.tool_max_retries
        t0 = time.perf_counter()
        last: ToolError | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                async with conn.sem:
                    await conn.limiter.acquire()
                    with anyio.fail_after(timeout):
                        res = await conn.client.call_tool(tool, args)
                if res.is_error:
                    text = " ".join(getattr(c, "text", "") for c in res.content)
                    raise ToolError(tool, text, transient=_classify(text))
                payload = res.structured_content
                if payload is None:
                    payload = json.loads(res.content[0].text)
                if isinstance(payload, dict) and set(payload) == {"result"} and model is not dict:
                    payload = payload["result"]
                out = model.model_validate(payload)
                self.tracer.tool_call(server, tool, (time.perf_counter() - t0) * 1000, attempt, True, agent=agent)
                return out
            except TimeoutError:
                last = ToolError(tool, f"TIMEOUT after {timeout}s", transient=True)
            except ValidationError as ve:
                last = ToolError(tool, f"INVALID tool output: {ve.errors()[:2]}", transient=False)
            except ToolError as te:
                last = te
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, ConnectionError) as ce:
                conn.error = f"disconnected: {type(ce).__name__}"
                last = ToolUnavailable(tool, f"{server} disconnected")
            if not last.transient or attempt == max_attempts:
                break
            backoff = min(4.0, 0.1 * 2 ** (attempt - 1)) * (0.5 + random.random())
            await asyncio.sleep(backoff)
        self.tracer.tool_call(server, tool, (time.perf_counter() - t0) * 1000, attempt, False,
                              error=last.message[:300], agent=agent)
        raise last
