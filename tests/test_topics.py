"""Check 2: the editor confirms the topics before the reviewer search (a pause after the Topic Extractor)."""
import asyncio
import json

import pytest

from app.agents import candidate_finder
from app.config import get_settings
from app.db import Store
from app.jobs import JobManager, RunError, run_view
from app.schemas import TopicsConfirm

ON = {"topics": {"require_confirmation": True}}


def paused(env):
    store = Store(get_settings().db_path)
    jm = JobManager(store)
    rid = jm.create_run("MS-001", ON)
    asyncio.run(jm.execute(rid))
    return store, jm, rid


def confirm(**kw):
    base = {"topics": ["graph neural networks"], "keywords": ["graph attention", "molecular property prediction"],
            "components": [{"name": "graph attention networks", "kind": "method"}]}
    base.update(kw)
    return TopicsConfirm.model_validate(base)


def test_the_run_pauses_after_extraction(env):
    store, jm, rid = paused(env)
    v = run_view(store, rid)
    assert v["status"] == "awaiting_topics" and v["topics"]["topics"] and not v["candidates"]
    assert v["progress"]["current_node"] == "confirm_topics"
    nodes = [json.loads(r["data"]).get("step") for r in store.query(
        "SELECT data FROM events WHERE run_id=? AND type='node_start' AND agent='find_candidates'", (rid,))]
    assert nodes == []  # nothing depends on the topics yet


def test_edited_topics_are_what_the_candidate_finder_receives(env, monkeypatch):
    seen = []
    real = candidate_finder.run

    async def spy(ctx, manuscript, topics, exclude_ids, widen_round):
        seen.append(topics)
        return await real(ctx, manuscript, topics, exclude_ids, widen_round)
    monkeypatch.setattr(candidate_finder, "run", spy)
    store, jm, rid = paused(env)
    jm.confirm_topics(rid, confirm(), "Ed")
    asyncio.run(jm.execute(rid))
    v = run_view(store, rid)
    assert v["status"] == "awaiting_approval"
    assert seen and seen[0].topics == ["graph neural networks"]
    assert seen[0].keywords == ["graph attention", "molecular property prediction"]
    assert "graph attention" in seen[0].search_query


def test_original_and_final_versions_are_stored_and_audited(env):
    store, jm, rid = paused(env)
    original = run_view(store, rid)["topics"]
    res = jm.confirm_topics(rid, confirm(), "Ed")
    v = run_view(store, rid)
    assert v["topics_original"] == original and v["topics"]["topics"] == ["graph neural networks"]
    assert res["changed"] and v["topics_confirmed"]["by"] == "Ed"
    a = json.loads(store.one("SELECT details FROM audit_log WHERE action='topics_confirmed'")["details"])
    assert a["original"]["topics"] == original["topics"] and a["final"]["topics"] == ["graph neural networks"]
    assert "graph neural networks" in a["changes"]["topics"]["added"] or original["topics"] == ["graph neural networks"]


@pytest.mark.parametrize("bad", [
    {"topics": []}, {"topics": ["  "]}, {"topics": ["gnn", "GNN"]}, {"topics": ["x" * 61]},
    {"topics": [f"topic {i}" for i in range(11)]}, {"keywords": []},
    {"components": [{"name": "message passing", "kind": "method"}, {"name": "Message Passing", "kind": "data"}]},
])
def test_invalid_topics_are_rejected(env, bad):
    store, jm, rid = paused(env)
    with pytest.raises(RunError) as e:
        jm.confirm_topics(rid, confirm(**bad), "Ed")
    assert e.value.status == 422
    assert run_view(store, rid)["status"] == "awaiting_topics"


def test_confirming_when_not_paused_is_refused(env):
    store = Store(get_settings().db_path)
    jm = JobManager(store)
    rid = jm.create_run("MS-001", {})
    asyncio.run(jm.execute(rid))
    with pytest.raises(RunError) as e:
        jm.confirm_topics(rid, confirm(), "Ed")
    assert e.value.status == 409


def test_a_restart_resumes_at_the_pause_without_re_extracting(env):
    store, jm, rid = paused(env)
    fresh = JobManager(Store(get_settings().db_path))  # as after a server restart
    assert rid not in fresh.recover_interrupted()     # a paused run is not "interrupted"
    assert run_view(store, rid)["status"] == "awaiting_topics"
    fresh.confirm_topics(rid, confirm(), "Ed")
    asyncio.run(fresh.execute(rid))
    assert run_view(store, rid)["status"] == "awaiting_approval"
    starts = [r["agent"] for r in store.query("SELECT agent FROM events WHERE run_id=? AND type='node_start'", (rid,))]
    assert starts.count("extract_topics") == 1 and starts.count("confirm_topics") == 1


def test_without_require_confirmation_the_run_does_not_pause(env):
    store = Store(get_settings().db_path)
    jm = JobManager(store)
    rid = jm.create_run("MS-001", {"topics": {"require_confirmation": False}})
    asyncio.run(jm.execute(rid))
    assert run_view(store, rid)["status"] == "awaiting_approval"
    starts = [r["agent"] for r in store.query("SELECT agent FROM events WHERE run_id=? AND type='node_start'", (rid,))]
    assert "confirm_topics" not in starts
