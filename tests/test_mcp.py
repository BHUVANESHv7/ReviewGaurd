"""MCP integration: real stdio servers, discovery, retries, timeouts, idempotency, outages."""
import asyncio

import pytest

from app.config import get_settings
from app.db import Store
from app.mcp_client import ServerSpec, Toolbox, ToolError, ToolUnavailable
from app.observability import Tracer
from app.schemas import AffiliationsResult, CoauthorsResult, InvitationResult, SearchExpertsResult


def tb(env, servers=None, faults=""):
    store = Store(get_settings().db_path)
    return Toolbox(Tracer(store, "mcp-test"), servers=servers, env={"RG_FAULTS": faults}), store


async def _with(env, fn, **kw):
    box, store = tb(env, **kw)
    async with box:
        return await fn(box, store)


def go(env, fn, **kw):
    return asyncio.run(_with(env, fn, **kw))


def test_discovery_lists_tools_from_both_servers(env):
    async def fn(box, store):
        return box.discovered()
    d = go(env, fn)
    assert {"search_experts", "get_coauthors", "get_affiliations", "find_authors"} <= set(d["authors-mcp"])
    assert {"get_reviewer_load", "send_invitation"} <= set(d["editorial-mcp"])


def test_search_returns_explained_hits(env):
    async def fn(box, store):
        return await box.call("search_experts", {"query": "graph attention networks molecular property prediction",
                                                 "top_k": 5}, SearchExpertsResult)
    res = go(env, fn)
    assert len(res.hits) == 5 and res.hits[0].matched_works
    assert res.hits[0].score >= res.hits[-1].score * 0.5


def test_not_found_is_not_retried(env):
    async def fn(box, store):
        with pytest.raises(ToolError) as e:
            await box.call("get_affiliations", {"author_id": "NOPE"}, AffiliationsResult)
        return e.value, store.one("SELECT attempts FROM tool_calls WHERE tool='get_affiliations'")
    err, row = go(env, fn)
    assert not err.transient and row["attempts"] == 1


def test_transient_errors_are_retried_then_succeed(env):
    async def fn(box, store):
        r = await box.call("get_coauthors", {"author_id": "A0001", "since_year": 2020}, CoauthorsResult)
        return r, store.one("SELECT attempts, ok FROM tool_calls WHERE tool='get_coauthors'")
    res, row = go(env, fn, faults="get_coauthors=error_first:2")
    assert row["attempts"] == 3 and row["ok"] == 1


def test_timeout_is_bounded(env, monkeypatch):
    monkeypatch.setenv("RG_TOOL_TIMEOUT", "0.3")
    monkeypatch.setenv("RG_TOOL_RETRIES", "1")

    async def fn(box, store):
        with pytest.raises(ToolError) as e:
            await box.call("get_affiliations", {"author_id": "A0001"}, AffiliationsResult)
        return e.value, store.one("SELECT attempts FROM tool_calls")
    err, row = go(env, fn, faults="get_affiliations=slow:1.5")
    assert "TIMEOUT" in err.message and row["attempts"] == 2


def test_index_tools_get_the_longer_timeout(env, monkeypatch):
    """The first expert search builds the index; a lookup-sized timeout must not cut it off."""
    monkeypatch.setenv("RG_TOOL_TIMEOUT", "0.3")
    monkeypatch.setenv("RG_TOOL_RETRIES", "0")
    monkeypatch.setenv("RG_INDEX_TIMEOUT", "30")

    async def fn(box, store):
        res = await box.call("search_experts", {"query": "graph neural networks", "top_k": 3}, SearchExpertsResult)
        return res, store.one("SELECT attempts, ok FROM tool_calls")
    res, row = go(env, fn, faults="search_experts=slow:1.0")
    assert res.hits and row["attempts"] == 1 and row["ok"]


def test_permanent_injected_error_not_retried(env):
    async def fn(box, store):
        with pytest.raises(ToolError):
            await box.call("get_affiliations", {"author_id": "A0001"}, AffiliationsResult)
        return store.one("SELECT attempts FROM tool_calls")
    assert go(env, fn, faults="get_affiliations=permanent:1")["attempts"] == 1


def test_server_down_is_reported_not_fatal(env):
    servers = [ServerSpec("authors-mcp", "mcp_servers.authors_mcp.server"),
               ServerSpec("editorial-mcp", "mcp_servers.does_not_exist")]

    async def fn(box, store):
        assert not box.available("editorial-mcp") and box.available("authors-mcp")
        with pytest.raises(ToolUnavailable):
            await box.call("send_invitation", {"manuscript_id": "MS-001", "reviewer_id": "A0001",
                                               "idempotency_key": "k" * 16}, InvitationResult)
        return store.one("SELECT COUNT(*) n FROM events WHERE type='mcp_unavailable'")["n"]
    assert go(env, fn, servers=servers) == 1


def test_send_invitation_is_idempotent(env):
    async def fn(box, store):
        args = {"manuscript_id": "MS-001", "reviewer_id": "A0001", "idempotency_key": "same-key-123456"}
        a = await box.call("send_invitation", args, InvitationResult)
        b = await box.call("send_invitation", args, InvitationResult)
        n = store.one("SELECT COUNT(*) n FROM invitations")["n"]
        return a, b, n
    a, b, n = go(env, fn)
    assert a.status == "created" and b.status == "already_sent" and a.invitation_id == b.invitation_id and n == 1
    assert len(list((env / "outbox").glob("*.eml"))) == 1


def test_concurrent_calls_share_one_connection(env):
    async def fn(box, store):
        return await asyncio.gather(*(box.call("get_affiliations", {"author_id": f"A{i:04d}"}, AffiliationsResult)
                                      for i in range(1, 21)))
    res = go(env, fn)
    assert len(res) == 20 and all(r.affiliations for r in res)
