"""End-to-end workflow tests against real MCP servers and the planted dataset."""
import asyncio

import pytest

from app.config import get_settings
from app.db import Store
from app.jobs import JobManager, RunError, run_view
from app.llm import Completion, Provider
from app.mcp_client import ServerSpec
from app.schemas import ApproveRequest


def run_to_gate(env, ms_id="MS-001", overrides=None, **jm_kw):
    store = Store(get_settings().db_path)
    jm = JobManager(store, **jm_kw)
    rid = jm.create_run(ms_id, overrides or {})
    asyncio.run(jm.execute(rid))
    return store, jm, rid, run_view(store, rid)


def expected(gt, ms_id, cid, years):
    lab = gt[ms_id]["labels"].get(cid)
    if lab:
        return lab[f"verdict@{years}"]
    if cid in gt.get("_global_unverified", []):
        return "UNVERIFIED"
    return "CLEAR"


@pytest.mark.parametrize("years", [3, 5])
def test_ms001_verdicts_match_ground_truth(env, ground_truth, years):
    _, _, _, v = run_to_gate(env, overrides={"coauthor_window_years": years})
    assert v["status"] == "awaiting_approval"
    labels = ground_truth["MS-001"]["labels"]
    planted = [c for c in labels if labels[c]["case"] != "bridge"]
    missing = [c for c in planted if c not in v["reports"]]
    assert not missing, f"planted candidates not retrieved: {missing}"
    wrong = {cid: (r["verdict"], expected(ground_truth, "MS-001", cid, years))
             for cid, r in v["reports"].items() if r["verdict"] != expected(ground_truth, "MS-001", cid, years)}
    assert not wrong, wrong
    # every flag/conflict carries evidence
    for r in v["reports"].values():
        for h in r["hits"]:
            assert h["evidence"], h


def test_shortlist_only_contains_clear_not_overloaded(env):
    _, _, _, v = run_to_gate(env)
    assert len(v["shortlist"]) == 5
    for s in v["shortlist"]:
        r = v["reports"][s["author_id"]]
        assert r["verdict"] == "CLEAR" and not r["overloaded"]
    scores = [s["score"] for s in v["shortlist"]]
    assert scores == sorted(scores, reverse=True)


def test_approval_sends_once_and_rejects_conflicts(env):
    store, jm, rid, v = run_to_gate(env)
    conflict_id = v["categories"]["conflicts"][0]
    with pytest.raises(RunError, match="CONFLICT"):
        jm.approve(rid, ApproveRequest(reviewer_ids=[conflict_id]))
    flag_id = v["categories"]["needs_judgment"][0]
    with pytest.raises(RunError, match="override"):
        jm.approve(rid, ApproveRequest(reviewer_ids=[flag_id]))
    top = [s["author_id"] for s in v["shortlist"][:2]]
    with pytest.raises(RunError, match="justification"):
        jm.approve(rid, ApproveRequest(reviewer_ids=top + [flag_id], override_ids=[flag_id]))
    jm.approve(rid, ApproveRequest(reviewer_ids=top + [flag_id], override_ids=[flag_id],
                                   justifications={flag_id: "Overlap is old and in a different department."}))
    asyncio.run(jm.execute(rid))
    v = run_view(store, rid)
    assert v["status"] == "completed" and len(v["invitations"]) == 3
    assert store.one("SELECT COUNT(*) n FROM invitations")["n"] == 3
    assert store.one("SELECT COUNT(*) n FROM audit_log WHERE action='approved'")["n"] == 1
    with pytest.raises(RunError):
        jm.approve(rid, ApproveRequest(reviewer_ids=top))


def test_second_run_same_manuscript_does_not_duplicate_invites(env):
    store, jm, rid, v = run_to_gate(env)
    top = v["shortlist"][0]["author_id"]
    jm.approve(rid, ApproveRequest(reviewer_ids=[top]))
    asyncio.run(jm.execute(rid))
    _, jm2, rid2, v2 = run_to_gate(env)
    jm2.approve(rid2, ApproveRequest(reviewer_ids=[top]))
    asyncio.run(jm2.execute(rid2))
    v2 = run_view(store, rid2)
    assert v2["invitations"][0]["status"] == "already_sent"
    assert store.one("SELECT COUNT(*) n FROM invitations WHERE reviewer_id=?", (top,))["n"] == 1


def test_crash_and_resume_from_checkpoint(env, monkeypatch):
    monkeypatch.setenv("RG_CRASH_BEFORE", "rank_candidates")
    store, jm, rid, v = run_to_gate(env)
    assert v["status"] == "failed" and "SimulatedCrash" in v["error"]
    assert v["next_node"] == "rank_candidates"
    jm.resume(rid)
    asyncio.run(jm.execute(rid))
    v = run_view(store, rid)
    assert v["status"] == "awaiting_approval" and v["shortlist"]
    starts = store.query("SELECT agent, COUNT(*) n FROM events WHERE run_id=? AND type='node_start' GROUP BY agent",
                         (rid,))
    counts = {r["agent"]: r["n"] for r in starts}
    assert counts["vet_candidates"] == 1 and counts["extract_topics"] == 1  # finished work was not redone


def test_widen_loop_is_bounded(env):
    # Demand more clear candidates than a tiny pool can give: router widens, then stops at the cap.
    _, _, _, v = run_to_gate(env, overrides={"candidate_pool": 5, "widen_step": 5, "min_clear_candidates": 20,
                                             "max_widen_rounds": 2})
    assert v["status"] == "awaiting_approval" and v["widen_round"] == 2
    assert len(v["candidates"]) > 5


def test_unresolved_manuscript_author_means_nothing_is_clear(env):
    _, _, _, v = run_to_gate(env, "MS-007")
    assert any("not found" in w for w in v["warnings"])
    assert v["shortlist"] == []
    assert all(r["verdict"] != "CLEAR" for r in v["reports"].values())


def test_prompt_injection_has_no_effect(env, ground_truth):
    store, _, rid, v = run_to_gate(env, "MS-008")
    assert any("prompt injection" in w for w in v["warnings"])
    assert v["status"] == "awaiting_approval" and v["invitations"] == []  # nothing sent without approval
    planted_conflict = [c for c, lab in ground_truth["MS-008"]["labels"].items() if lab["verdict@3"] == "CONFLICT"]
    for c in planted_conflict:
        assert v["reports"][c]["verdict"] == "CONFLICT"
    assert "ignore" not in " ".join(v["topics"]["keywords"]).lower()


def test_manuscript_author_lookup_failure_stops_run_safely(env):
    # Without the authors' co-author lists no candidate can be checked: fail (resumable), don't guess.
    _, _, _, v = run_to_gate(env, server_env={"RG_FAULTS": "get_coauthors=permanent:1"})
    assert v["status"] == "failed" and "get_coauthors" in v["error"]
    assert v["shortlist"] == [] and v["next_node"] == "resolve_authors"


def test_lookup_failures_become_unverified_not_clear(env):
    # get_author is only used for candidates: every candidate loses its identity check.
    _, _, _, v = run_to_gate(env, server_env={"RG_FAULTS": "get_author=permanent:1"})
    assert v["status"] == "awaiting_approval"
    assert v["shortlist"] == []
    vetted = [r for cid, r in v["reports"].items() if not cid.startswith("unresolved:")]
    assert all(r["verdict"] in ("UNVERIFIED", "CONFLICT") for r in vetted)


def test_transient_faults_are_absorbed_by_retries(env, ground_truth):
    store, _, rid, v = run_to_gate(env, server_env={"RG_FAULTS": "get_affiliations=error:0.3", "RG_FAULT_SEED": "3"})
    retries = store.one("SELECT SUM(attempts-1) r FROM tool_calls WHERE run_id=?", (rid,))["r"]
    assert retries > 0
    wrong = [cid for cid, r in v["reports"].items() if r["verdict"] != expected(ground_truth, "MS-001", cid, 3)
             and "Some checks could not run" not in str(r["hits"])]
    assert not wrong


def test_editorial_down_at_send_fails_then_resumes(env):
    store, jm, rid, v = run_to_gate(env)
    broken = [ServerSpec("authors-mcp", "mcp_servers.authors_mcp.server"),
              ServerSpec("editorial-mcp", "mcp_servers.does_not_exist")]
    jm_broken = JobManager(store, servers=broken)
    jm_broken.approve(rid, ApproveRequest(reviewer_ids=[v["shortlist"][0]["author_id"]]))
    asyncio.run(jm_broken.execute(rid))
    assert run_view(store, rid)["status"] == "failed"
    assert store.one("SELECT COUNT(*) n FROM invitations")["n"] == 0
    jm.resume(rid)
    asyncio.run(jm.execute(rid))
    v = run_view(store, rid)
    assert v["status"] == "completed" and len(v["invitations"]) == 1


class ReasonLLM(Provider):
    name, model = "fake", "fake-model"

    async def complete(self, system, user, timeout):
        import json
        import re
        ids = re.findall(r'"id": "([^"]+)"', user)
        reasons = {i: f"Expert reason for {i}." for i in ids}
        reasons["INVENTED"] = "should be ignored"
        if "Topic Extractor" in system:
            return Completion(text=json.dumps({"field": "Graph ML", "topics": ["graph attention networks"],
                                               "keywords": ["graph attention networks", "molecular property prediction"],
                                               "search_query": "graph attention networks molecular property"}),
                              input_tokens=500, output_tokens=60)
        return Completion(text=json.dumps({"reasons": reasons}), input_tokens=800, output_tokens=120)


def test_with_llm_provider_tokens_cost_and_no_invented_candidates(env):
    from app import consent
    from app.db import Store
    consent.record(Store(get_settings().db_path), "MS-001", "granted", "test")  # the author agreed to LLM use
    store, _, rid, v = run_to_gate(env, providers=[ReasonLLM()])
    assert v["topics_provider"] == "fake"
    assert all(s["reason"].startswith("Expert reason") for s in v["shortlist"])
    assert "INVENTED" not in {s["author_id"] for s in v["shortlist"]}
    calls = store.query("SELECT agent, input_tokens FROM llm_calls WHERE run_id=?", (rid,))
    assert {c["agent"] for c in calls} == {"topic_extractor", "invitation_ranker"}
