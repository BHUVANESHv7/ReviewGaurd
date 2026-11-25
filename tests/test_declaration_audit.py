"""Declaration Reconciliation 2.0, phase 6: the audit trail, and the simulation script."""
import asyncio
import json
import sqlite3

from app.config import get_settings
from tests.conftest import login_session
from tests.test_auth import invited_reviewers, live  # noqa: F401  (fixture reuse)
from tests.test_declaration_editor import REASON, act, discrepancy_case, standing


def test_every_step_is_in_the_audit_log_with_the_user(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, a1 = discrepancy_case(env, live, ground_truth)
    req = standing(rv, live, iid)["clarifications"][0]
    rv.post(f"{live}/api/reviewer/invitations/{iid}/clarification",
            json={"event_id": req["event_id"], "response": "incorrect_record", "explanation": "Old affiliation data."})
    act(ed, live, cid, action="request_clarification", message="Could you please confirm the year?")
    act(ed, live, cid, action="escalate")
    chief = login_session(live, "senior")
    act(chief, live, cid, action="dismiss")
    c = sqlite3.connect(str(get_settings().db_path))
    rows = c.execute("SELECT actor, action, details FROM audit_log ORDER BY id").fetchall()
    by_action = {a: (actor, json.loads(d)) for actor, a, d in rows}
    expected = {"invitation_accepted": "Reviewer 1", "declaration_submitted": "Reviewer 1",
                "declaration_checked": "ReviewGuard", "case_opened": "ReviewGuard",
                "clarification_requested": "ReviewGuard", "clarification_response": "Reviewer 1",
                "case_request_clarification": "Test Editor", "case_escalate": "Test Editor",
                "case_dismiss": "Test Chief"}
    for action, actor in expected.items():
        assert action in by_action, action
        assert by_action[action][0] == actor, (action, by_action[action][0])
    assert by_action["case_dismiss"][1]["senior"] is True and by_action["case_dismiss"][1]["reason"] == REASON
    # the audit holds no declaration details, and the case screen shows the full history
    assert "Old affiliation data." not in json.dumps(by_action["clarification_response"][1])
    events = ed.get(f"{live}/api/declarations/cases/{cid}").json()["events"]
    assert [e["kind"] for e in events] == ["opened", "clarification_requested", "clarification_response",
                                           "clarification_requested", "escalated", "decision"]
    assert [e["actor_name"] for e in events][-1] == "Test Chief"


def test_simulation_runs_and_is_deterministic():
    from eval.simulate_declarations import markdown, simulate
    a = asyncio.run(simulate(5, authors=400))
    b = asyncio.run(simulate(5, authors=400))
    assert a["summary"] == b["summary"] and a["per_kind"] == b["per_kind"]
    s = a["summary"]
    assert s["reviewers"] > 0 and s["cases_per_manuscript"] is not None
    assert a["per_kind"]["concealing"]["undeclared_true_links"] >= a["per_kind"]["concealing"]["caught"]
    assert a["per_kind"]["honest"]["undeclared_true_links"] == 0  # honest reviewers declare every true link
    assert "| 5 |" in markdown([a])
