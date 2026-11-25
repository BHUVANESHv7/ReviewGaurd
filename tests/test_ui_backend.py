"""Backend additions for the editor UI: per-rule checks, candidate profiles, override justifications,
run progress, manuscript/candidate/audit/policy endpoints."""
import asyncio
import shutil
import time

import pytest
import requests
import yaml

from app.conflict.rules import CandidateData, evaluate
from app.config import get_settings
from app.db import Store
from app.jobs import STEPS, JobManager, RunError, run_view
from app.schemas import ApproveRequest, AuthorRecord, MatchedWork, Policy
from tests.conftest import ROOT
from tests.test_api import server, wait  # noqa: F401  (fixture reuse)
from tests.test_rules import P, aff, cand, link, ms
from tests.test_workflow import run_to_gate


def checks_of(report):
    return {c.rule_id: c for c in report.checks}


# ------------------------------------------------------------- rule checks --
def test_clear_candidate_has_eight_checks_all_pass_or_skipped():
    r = evaluate(cand(), ms(), P)
    c = checks_of(r)
    assert sorted(c) == [f"R{i}" for i in range(1, 9)]
    assert all(x.status == "pass" for k, x in c.items() if k != "R7")
    assert c["R7"].status == "skipped" and "not an author-suggested" in c["R7"].summary


def test_checks_mark_fired_rules_as_hit():
    r = evaluate(cand(coauthor_links=[link("M1", 2025)], affiliations=[aff("I1", 2020)]), ms(), P)
    c = checks_of(r)
    assert c["R1"].status == "hit" and c["R2"].status == "hit"
    assert c["R5"].status == "pass"


def test_missing_affiliations_skip_r2_r3_and_hit_r6():
    c = checks_of(evaluate(cand(affiliations=[]), ms(), P))
    assert c["R2"].status == "skipped" and c["R3"].status == "skipped"
    assert c["R6"].status == "hit"


def test_unresolved_person_skips_data_rules():
    c = checks_of(evaluate(cand(record=None, sources=["suggested"], suggested_email="x@gmail.com"), ms(), P))
    for rid in ("R1", "R2", "R3", "R4", "R7"):
        assert c[rid].status == "skipped", rid
    assert c["R6"].status == "hit"


def test_r7_checked_for_suggested_and_r8_reports_load():
    c = checks_of(evaluate(cand(sources=["suggested"], suggested_email="a@gmail.com"), ms(), P))
    assert c["R7"].status == "hit"
    from app.schemas import ReviewerLoad
    over = cand(load=ReviewerLoad(author_id="C1", active_reviews=5, completed_last_year=0, known=True))
    r = evaluate(over, ms(), P)
    assert r.overloaded and checks_of(r)["R8"].status == "hit"
    assert checks_of(evaluate(cand(load=None), ms(), P))["R8"].status == "skipped"


def test_policy_disables_r3_and_r4_as_skipped():
    c = checks_of(evaluate(cand(), ms(), Policy(institution_window_years=0, second_degree_enabled=False)))
    assert c["R3"].status == "skipped" and c["R4"].status == "skipped"


# ---------------------------------------------------------------- profile --
def test_profile_comes_from_fetched_data():
    rec = AuthorRecord(author_id="C1", name="Cand", orcid="0000-1", email="c@uni.edu", works_count=7)
    mw = [MatchedWork(work_id="W9", title="T", year=2024, score=0.5)]
    r = evaluate(CandidateData(**{**cand().__dict__, "record": rec, "matched_works": mw}), ms(), P)
    assert r.profile.orcid == "0000-1" and r.profile.email_domain == "uni.edu"
    assert r.profile.papers_indexed == 7 and r.profile.matched_works[0].work_id == "W9"
    assert r.profile.affiliations[0].start_year == 2010


def test_workflow_reports_carry_checks_and_profile(env):
    _, _, _, v = run_to_gate(env)
    for rep in v["reports"].values():
        assert len(rep["checks"]) == 8
        assert rep["profile"] is not None
    a = v["reports"]["A0486"]  # planted R3 case
    assert {c["rule_id"]: c["status"] for c in a["checks"]}["R3"] == "hit"
    assert a["profile"]["papers_indexed"] and a["profile"]["affiliations"]


# --------------------------------------------------------------- progress --
def test_run_view_progress(env):
    store, jm, rid, v = run_to_gate(env)
    p = v["progress"]
    assert p["total_steps"] == 8 == len(STEPS)
    assert p["current_node"] == "approval" and p["step_index"] == 7
    assert p["vetted"] == p["total_candidates"] == len(v["reports"])
    assert {"load_manuscript", "vet_candidates", "rank_candidates"} <= set(p["node_ms"])
    top = v["shortlist"][0]["author_id"]
    jm.approve(rid, ApproveRequest(reviewer_ids=[top]))
    asyncio.run(jm.execute(rid))
    p = run_view(store, rid)["progress"]
    assert p["step_index"] == 8 and "send_invitations" in p["node_ms"]


def test_failed_run_progress_points_at_stopped_step(env, monkeypatch):
    monkeypatch.setenv("RG_CRASH_BEFORE", "rank_candidates")
    _, _, _, v = run_to_gate(env)
    assert v["status"] == "failed"
    assert v["progress"]["current_node"] == "rank_candidates" and v["progress"]["step_index"] == 6


# ---------------------------------------------------------- justifications --
def test_justification_errors_unit():
    req = ApproveRequest(reviewer_ids=["A", "B"], override_ids=["B"], justifications={"B": "short"})
    assert req.justification_errors()[0]["loc"] == ["justifications", "B"]
    ok = ApproveRequest(reviewer_ids=["B"], override_ids=["B"], justifications={"B": "Different lab since 2019."})
    assert ok.justification_errors() == []


def test_job_manager_rejects_override_without_justification(env):
    store, jm, rid, v = run_to_gate(env)
    flag = v["categories"]["needs_judgment"][0]
    for just in ({}, {flag: "too short"}, {flag: "          x         "}):
        with pytest.raises(RunError) as e:
            jm.approve(rid, ApproveRequest(reviewer_ids=[flag], override_ids=[flag], justifications=just))
        assert e.value.status == 422 and "justification" in str(e.value)
    assert run_view(store, rid)["status"] == "awaiting_approval" and run_view(store, rid)["approval"] is None
    # nothing about the rejected approval is audited (vetting may audit competitor badges; those are not approvals)
    assert store.one("SELECT COUNT(*) n FROM audit_log WHERE action != 'competitor_badge'")["n"] == 0


def test_audit_api_lists_overrides_with_justifications(http):
    rid = requests.post(http + "/api/runs", json={"manuscript_id": "MS-001"}).json()["run_id"]
    v = wait(http, rid)
    flags = v["categories"]["needs_judgment"][:2]
    why = {flags[0]: "Shared institution ended in 2024; different department.",
           flags[1]: "Free-mail address verified by phone with the reviewer."}
    r = requests.post(f"{http}/api/runs/{rid}/approve", json={
        "reviewer_ids": flags, "override_ids": flags, "editor": "Auditor", "note": "audit test", "justifications": why})
    assert r.status_code == 202
    wait(http, rid, ("completed", "completed_with_errors", "failed"))
    audit = requests.get(http + "/api/audit?limit=5").json()
    appr = next(a for a in audit if a["action"] == "approved")
    assert appr["actor"] == "Test Editor" and appr["details"]["run_id"] == rid  # the signed-in editor
    assert sorted(appr["details"]["override_ids"]) == sorted(flags)
    assert appr["details"]["justifications"] == why and appr["details"]["note"] == "audit test"


def test_justification_stored_in_state_and_audit(env):
    store, jm, rid, v = run_to_gate(env)
    flag = v["categories"]["needs_judgment"][0]
    why = "Overlap ended years ago; different department."
    jm.approve(rid, ApproveRequest(reviewer_ids=[flag], override_ids=[flag],
                                   justifications={flag: why, "not-an-override": "ignored text here"}))
    v = run_view(store, rid)
    assert v["approval"]["justifications"] == {flag: why}
    row = store.one("SELECT details FROM audit_log WHERE action='approved'")
    assert why in row["details"]


# ------------------------------------------------------------------- HTTP --
@pytest.fixture
def policy_copy(env, monkeypatch):
    """The per-test policy copy the env fixture made (headless: the topic pause is off)."""
    path = env / "policy.yaml"
    monkeypatch.setenv("RG_POLICY_PATH", str(path))
    return path


@pytest.fixture
def http(policy_copy, server):  # noqa: F811
    return server


def test_http_override_requires_justification(http):
    rid = requests.post(http + "/api/runs", json={"manuscript_id": "MS-001"}).json()["run_id"]
    v = wait(http, rid)
    flag = v["categories"]["needs_judgment"][0]
    r = requests.post(f"{http}/api/runs/{rid}/approve", json={"reviewer_ids": [flag], "override_ids": [flag]})
    assert r.status_code == 422 and r.json()["details"][0]["loc"] == ["justifications", flag]
    r = requests.post(f"{http}/api/runs/{rid}/approve", json={"reviewer_ids": [flag], "override_ids": [flag],
                                                              "justifications": {flag: "too short"}})
    assert r.status_code == 422
    r = requests.post(f"{http}/api/runs/{rid}/approve", json={
        "reviewer_ids": [flag], "override_ids": [flag], "editor": "Ed",
        "justifications": {flag: "Shared institution only; different department."}})
    assert r.status_code == 202
    wait(http, rid, ("completed", "completed_with_errors", "failed"))
    audit = requests.get(http + "/api/audit?limit=10").json()
    appr = next(a for a in audit if a["action"] == "approved")
    # the audit actor is the signed-in editor, not the name typed into the request
    assert appr["actor"] == "Test Editor" and appr["details"]["justifications"][flag].startswith("Shared institution")
    assert any(a["action"] == "invitations_sent" for a in audit)


def test_http_manuscripts_include_latest_run_and_candidate_endpoint(http):
    ms_list = requests.get(http + "/api/manuscripts").json()
    m1 = next(m for m in ms_list if m["id"] == "MS-001")
    assert m1["latest_run"] is None and m1["authors"]
    rid = requests.post(http + "/api/runs", json={"manuscript_id": "MS-001"}).json()["run_id"]
    v = wait(http, rid)
    m1 = next(m for m in requests.get(http + "/api/manuscripts").json() if m["id"] == "MS-001")
    lr = m1["latest_run"]
    assert lr["id"] == rid and lr["status"] == "awaiting_approval" and lr["updated_at"]
    assert sum(lr["verdict_counts"].values()) == len(v["reports"]) and lr["verdict_counts"]["CONFLICT"] > 0
    runs = requests.get(http + "/api/runs?manuscript_id=MS-001").json()
    assert [r["id"] for r in runs] == [rid] and runs[0]["coauthor_window_years"] == 3

    cid = v["shortlist"][0]["author_id"]
    c = requests.get(f"{http}/api/runs/{rid}/candidates/{cid}").json()
    assert c["report"]["verdict"] == "CLEAR" and len(c["report"]["checks"]) == 8
    assert c["report"]["profile"]["matched_works"] and c["ranked"]["rank"] == 1 and c["category"] == "recommended"
    unresolved = "unresolved:pat.unlisted@example-mail.net"
    c = requests.get(f"{http}/api/runs/{rid}/candidates/{requests.utils.quote(unresolved)}")
    assert c.status_code == 200 and c.json()["report"]["verdict"] == "UNVERIFIED"
    assert requests.get(f"{http}/api/runs/{rid}/candidates/NOPE").status_code == 404
    assert requests.get(f"{http}/api/runs/run-missing/candidates/A1").status_code == 404


def test_http_policy_put_validates_writes_and_audits(http, policy_copy):
    pol = requests.get(http + "/api/policy").json()
    bad = {**pol, "coauthor_window_years": 99}
    assert requests.put(http + "/api/policy", json=bad).status_code == 422
    assert requests.put(http + "/api/policy", json={**pol, "nope": 1}).status_code == 422
    r = requests.put(http + "/api/policy?editor=Chief", json={**pol, "coauthor_window_years": 5})
    assert r.status_code == 200 and r.json()["changes"]["coauthor_window_years"] == {"from": 3, "to": 5}
    assert yaml.safe_load(policy_copy.read_text())["coauthor_window_years"] == 5
    assert requests.get(http + "/api/policy").json()["coauthor_window_years"] == 5
    audit = requests.get(http + "/api/audit").json()
    assert audit[0]["action"] == "policy_updated" and audit[0]["actor"] == "Test Editor"  # not ?editor=
    assert requests.get(http + "/api/audit?limit=abc").status_code == 400


def test_http_static_and_progress(http):
    assert "ReviewGuard" in requests.get(http + "/").text
    assert requests.get(http + "/static/css/app.css").status_code == 200
    rid = requests.post(http + "/api/runs", json={"manuscript_id": "MS-002"}).json()["run_id"]
    p = requests.get(f"{http}/api/runs/{rid}").json()["progress"]
    assert p["total_steps"] == 8 and 1 <= p["step_index"] <= 8
    deadline = time.time() + 60
    while time.time() < deadline:
        v = requests.get(f"{http}/api/runs/{rid}").json()
        if v["status"] == "awaiting_approval":
            break
        time.sleep(0.3)
    assert v["progress"]["step_index"] == 7 and v["progress"]["node_ms"]["vet_candidates"] > 0
    assert requests.get(f"{http}/api/runs/{rid}/events?after=abc").status_code == 400


# ------------------------------------------------------------ restart safety --
def test_runs_interrupted_by_a_restart_become_resumable(env):
    store = Store(get_settings().db_path)
    jm = JobManager(store)
    pending = jm.create_run("MS-001", {})          # queued, never started
    running = jm.create_run("MS-002", {})
    store.execute("UPDATE runs SET status='running' WHERE id=?", (running,))  # task died with the server
    assert sorted(JobManager(store).recover_interrupted()) == sorted([pending, running])
    for rid in (pending, running):
        v = run_view(store, rid)
        assert v["status"] == "failed" and "interrupted" in v["error"]
    jm.resume(pending)
    asyncio.run(jm.execute(pending))
    assert run_view(store, pending)["status"] == "awaiting_approval"
    assert JobManager(store).recover_interrupted() == []
