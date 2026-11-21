"""Replies and reconciliation on finished runs: re-check on current data, storage, audit, safety fallbacks."""
import asyncio

import pytest
import requests

from app.config import get_settings
from app.db import Store
from app.jobs import JobManager, run_view
from app.reconciliation import ReplyError, view
from app.schemas import ApproveRequest, RecordResponse
from tests.test_ui_backend import http, policy_copy  # noqa: F401  (fixture reuse)
from tests.test_api import server  # noqa: F401
from tests.test_workflow import run_to_gate

JUST = "Checked with the handling editor; acceptable for this paper."


def planted(ground_truth, ms_id, case):
    return next(rid for rid, r in ground_truth[ms_id]["replies"].items() if r["case"] == case)


def finished_ms003(env, ground_truth):
    """MS-003 at 3 years, with four scripted reviewers and one unscripted CLEAR reviewer invited."""
    store, jm, rid, v = run_to_gate(env, "MS-003")
    r3, r4 = planted(ground_truth, "MS-003", "R3_past_inst"), planted(ground_truth, "MS-003", "R4_second_degree")
    ok, busy = planted(ground_truth, "MS-003", "S_ok"), planted(ground_truth, "MS-003", "R8_overloaded")
    scripted = {r3, r4, ok, busy}
    extra = next(s["author_id"] for s in v["shortlist"] if s["author_id"] not in scripted)
    jm.approve(rid, ApproveRequest(reviewer_ids=[r3, r4, ok, busy, extra], override_ids=[r3, r4], editor="ed",
                                   justifications={r3: JUST, r4: JUST}))
    asyncio.run(jm.execute(rid))
    assert run_view(store, rid)["status"] == "completed"
    return store, jm, rid, {"r3": r3, "r4": r4, "ok": ok, "busy": busy, "extra": extra}


def by_id(result):
    return {r["reviewer_id"]: r for r in result["reviewers"]}


def add_paper(store, author_ids, year=2026, wid="W99999"):
    store.execute("INSERT INTO works VALUES (?,?,?,?,?,?)",
                  (wid, "A paper published after the run", "", year, f"10.5555/{wid}", "medseg"))
    for pos, a in enumerate(author_ids):
        store.execute("INSERT INTO authorships VALUES (?,?,?)", (wid, a, pos))


def test_reconcile_needs_a_finished_run(env):
    store, jm, rid, _ = run_to_gate(env, "MS-003")
    with pytest.raises(ReplyError) as e:
        asyncio.run(jm.reconcile(rid))
    assert e.value.status == 409


def test_reconcile_end_to_end(env, ground_truth):
    store, jm, rid, who = finished_ms003(env, ground_truth)
    before = {r["candidate_id"]: r["verdict"] for r in store.query(
        "SELECT candidate_id, verdict FROM conflict_reports WHERE run_id=?", (rid,))}
    res = asyncio.run(jm.reconcile(rid, editor="ed"))
    r = by_id(res)
    assert r[who["r3"]]["reconciliation"]["status"] == "consistent"
    assert r[who["r4"]]["reconciliation"]["status"] == "consistent"
    gap = r[who["ok"]]["reconciliation"]
    assert gap["status"] == "data_gap" and gap["items"][0]["gap_reason"] == "not_found"
    assert gap["compared_with"] == "recheck" and gap["verdict_at_invitation"] == "CLEAR"
    assert r[who["busy"]]["reply"] == "declined" and r[who["busy"]]["reconciliation"] is None
    assert r[who["extra"]]["reply"] == "awaiting"
    assert r[who["ok"]]["reply_source"] == "simulated"
    assert res["summary"] == {"awaiting": 1, "declined": 1, "not_reconciled": 0, "consistent": 2,
                              "needs_attention": 0, "data_gap": 1}
    # the run's own reports are untouched; audit and trace record the reconciliation
    after = {r["candidate_id"]: r["verdict"] for r in store.query(
        "SELECT candidate_id, verdict FROM conflict_reports WHERE run_id=?", (rid,))}
    assert after == before
    audit = store.one("SELECT actor, details FROM audit_log WHERE action='declarations_reconciled'")
    assert audit["actor"] == "ed" and who["ok"] in audit["details"]
    assert store.one("SELECT COUNT(*) n FROM events WHERE run_id=? AND type='reconciled'", (rid,))["n"] == 3
    # running it again replaces the stored results instead of piling them up
    asyncio.run(jm.reconcile(rid))
    assert store.one("SELECT COUNT(*) n FROM reconciliations WHERE run_id=?", (rid,))["n"] == 3


def test_paper_published_after_the_run_is_caught_by_the_recheck(env, ground_truth):
    store, jm, rid, who = finished_ms003(env, ground_truth)
    ms_author = ground_truth["MS-003"]["author_ids"][0]
    # the unscripted reviewer replies "nothing to declare"; then a joint paper with a manuscript author appears
    inv = by_id(view(store, rid))[who["extra"]]["invitation_id"]
    res = asyncio.run(jm.record_reply(rid, RecordResponse(invitation_id=inv, accepted=True,
                                                          declaration={"none_declared": True}, editor="ed")))
    assert res.created and res.source == "recorded"
    add_paper(store, [who["extra"], ms_author])
    rec = by_id(asyncio.run(jm.reconcile(rid)))[who["extra"]]["reconciliation"]
    assert rec["status"] == "needs_attention" and rec["verdict"] == "CONFLICT"
    assert rec["verdict_at_invitation"] == "CLEAR" and any("CLEAR -> CONFLICT" in w for w in rec["warnings"])
    item = rec["items"][0]
    assert item["outcome"] == "undeclared" and item["rule_ids"] == ["R1"] and item["severity"] == "CONFLICT"
    assert store.one("SELECT COUNT(*) n FROM audit_log WHERE action='reply_recorded'")["n"] == 1


def test_lookup_failure_on_recheck_falls_back_to_the_invitation_report(env, ground_truth):
    store, jm, rid, who = finished_ms003(env, ground_truth)
    broken = JobManager(store, server_env={"RG_FAULTS": "get_coauthors=permanent:1"})
    r = by_id(asyncio.run(broken.reconcile(rid)))
    rec = r[who["r3"]]["reconciliation"]
    assert rec["compared_with"] == "invitation_report" and rec["status"] == "consistent"
    assert any("invitation time" in w for w in rec["warnings"])
    assert any("could not be re-checked" in w for w in rec["warnings"])


def test_record_reply_checks_the_invitation_and_declaration(env, ground_truth):
    store, jm, rid, who = finished_ms003(env, ground_truth)
    with pytest.raises(ReplyError) as e:
        asyncio.run(jm.record_reply(rid, RecordResponse(invitation_id="INV-other", accepted=False)))
    assert e.value.status == 404
    inv = by_id(view(store, rid))[who["extra"]]["invitation_id"]
    with pytest.raises(ReplyError) as e:
        asyncio.run(jm.record_reply(rid, RecordResponse(invitation_id=inv, accepted=True,
                                                        declaration={"items": [{"type": "friendship"}]})))
    assert e.value.status == 422 and "INVALID" in str(e.value)
    assert by_id(view(store, rid))[who["extra"]]["reply"] == "awaiting"


def test_http_endpoints(http):  # noqa: F811
    assert requests.get(f"{http}/api/runs/run-nope/responses").status_code == 404
    rid = requests.post(http + "/api/runs", json={"manuscript_id": "MS-002"}).json()["run_id"]
    assert requests.post(f"{http}/api/runs/{rid}/reconcile").status_code == 409
    r = requests.post(f"{http}/api/runs/{rid}/responses", json={"invitation_id": "INV-x", "accepted": False})
    assert r.status_code == 404
    assert requests.post(f"{http}/api/runs/{rid}/responses", json={"accepted": False}).status_code == 422
    got = requests.get(f"{http}/api/runs/{rid}/responses").json()
    assert got["reviewers"] == [] and got["summary"]["awaiting"] == 0
    cov = requests.get(f"{http}/api/coverage").json()
    assert cov["reviewers_reconciled"] == 0 and cov["blind_spot_list"] == []
    assert "coverage" in requests.get(f"{http}/api/runs/{rid}").json()
