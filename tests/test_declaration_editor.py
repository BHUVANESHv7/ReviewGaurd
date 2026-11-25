"""Declaration Reconciliation 2.0, phase 5: the editor's queue, case and decisions."""
import sqlite3

from app.config import get_settings
from tests.conftest import login_session
from tests.test_auth import invited_reviewers, live  # noqa: F401  (fixture reuse)
from tests.test_declaration_checks import _accept_and_declare
from tests.test_declaration_clarify import add_joint_paper, set_double_blind

REASON = "Checked the record: written reason for the audit trail."


def discrepancy_case(env, live, ground_truth):
    """A reviewer who said No to co-authorship although our data has a 2026 joint paper."""
    (u1, p1, a1), (u2, p2, a2) = invited_reviewers(env)
    add_joint_paper(ground_truth, a1)
    rv, iid, st = _accept_and_declare(live, u1, p1)
    ed = login_session(live)
    [case] = ed.get(live + "/api/declarations/cases").json()
    return rv, iid, ed, case["case_id"], a1


def act(s, live, cid, **body):
    return s.post(f"{live}/api/declarations/cases/{cid}/actions", json={"reason": REASON, **body})


def standing(rv, live, iid):
    return rv.get(f"{live}/api/reviewer/invitations/{iid}").json()["declaration"]


def test_full_flow_declare_discrepancy_clarify_dismiss_then_manuscript(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, a1 = discrepancy_case(env, live, ground_truth)
    assert rv.get(f"{live}/api/reviewer/invitations/{iid}/manuscript").status_code == 403
    q = ed.get(live + "/api/declarations/cases?status=awaiting_reviewer").json()
    assert [c["case_id"] for c in q] == [cid]
    req = standing(rv, live, iid)["clarifications"][0]
    rv.post(f"{live}/api/reviewer/invitations/{iid}/clarification",
            json={"event_id": req["event_id"], "response": "wrong_identity", "explanation": "Not my paper."})
    detail = ed.get(f"{live}/api/declarations/cases/{cid}").json()
    assert detail["case"]["status"] == "awaiting_editor"
    co = next(i for i in detail["declarations"][-1]["result"]["items"] if i["question_id"] == "coauthorship")
    assert co["status"] == "DISCREPANCY" and co["evidence"][0]["doi"] == "10.9/new"
    assert detail["verdict"]["verdict"] == "CLEAR"  # the R1-R8 verdict, unchanged
    r = act(ed, live, cid, action="dismiss", correction={"kind": "wrong_identity", "note": "Paper belongs to a namesake."})
    assert r.status_code == 200 and r.json()["case"]["status"] == "resolved"
    st = standing(rv, live, iid)
    assert st["status"] == "cleared" and st["manuscript_access"]
    assert rv.get(f"{live}/api/reviewer/invitations/{iid}/manuscript").status_code == 200
    c = sqlite3.connect(str(get_settings().db_path))
    assert c.execute("SELECT kind, author_id FROM data_corrections").fetchone() == ("wrong_identity", a1)
    assert c.execute("SELECT COUNT(*) FROM authorships WHERE work_id='WNEW'").fetchone()[0] == 2  # records untouched
    kinds = [k for (k,) in c.execute("SELECT kind FROM case_events ORDER BY id")]
    assert kinds == ["opened", "clarification_requested", "clarification_response", "decision"]
    assert act(ed, live, cid, action="mark_unresolved").status_code == 409  # closed cases stay closed


def test_every_action_needs_a_written_reason(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    for a in ("dismiss", "confirm_conflict", "mark_unresolved", "escalate", "request_clarification"):
        assert ed.post(f"{live}/api/declarations/cases/{cid}/actions", json={"action": a, "reason": "short"}).status_code == 422
    assert ed.get(f"{live}/api/declarations/cases/{cid}").json()["case"]["status"] == "awaiting_reviewer"


def test_request_clarification_must_be_neutral(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    assert act(ed, live, cid, action="request_clarification",
               message="This is part of a fraud investigation.").status_code == 422
    r = act(ed, live, cid, action="request_clarification", message="Could you please confirm the year of that paper?")
    assert r.status_code == 200
    msgs = [c["message"] for c in standing(rv, live, iid)["clarifications"]]
    assert "Could you please confirm the year of that paper?" in msgs


def test_double_blind_messages_cannot_name_an_author(env, live, ground_truth):  # noqa: F811
    set_double_blind(True)
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    c = sqlite3.connect(str(get_settings().db_path))
    author = c.execute("SELECT name FROM manuscript_authors WHERE manuscript_id='MS-001' ORDER BY position").fetchone()[0]
    for bad in (f"Could you please confirm your link with {author}?",
                'Could you please confirm the paper "A fresh joint paper"?'):
        assert act(ed, live, cid, action="request_clarification", message=bad).status_code == 422
    ok = act(ed, live, cid, action="request_clarification",
             message="Could you please confirm whether you have co-authored with any author of this manuscript recently?")
    assert ok.status_code == 200
    assert author not in rv.get(f"{live}/api/reviewer/invitations/{iid}").text


def test_confirm_conflict_withdraws_and_suggests_the_next_reviewer(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, a1 = discrepancy_case(env, live, ground_truth)
    r = act(ed, live, cid, action="confirm_conflict")
    assert r.status_code == 200 and r.json()["case"]["status"] == "closed_conflict"
    assert r.json()["notice"]["suggestion"]["author_id"] != a1
    st = standing(rv, live, iid)
    assert st["status"] == "withdrawn" and not st["manuscript_access"]
    c = sqlite3.connect(str(get_settings().db_path))
    assert c.execute("SELECT status FROM invitations WHERE id=?", (iid,)).fetchone()[0] == "withdrawn"
    assert c.execute("SELECT kind, status FROM followup_notices").fetchone() == ("withdrawn", "open")
    assert c.execute("SELECT COUNT(*) FROM invitations").fetchone()[0] == 2  # nothing sent without the editor


def test_mark_unresolved_keeps_the_reviewer_ineligible(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    assert act(ed, live, cid, action="mark_unresolved").json()["case"]["status"] == "closed_unresolved"
    st = standing(rv, live, iid)
    assert st["status"] == "ineligible" and not st["manuscript_access"]


def test_only_a_senior_editor_resolves_an_escalated_case(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    assert act(ed, live, cid, action="escalate").json()["case"]["escalated"]
    assert act(ed, live, cid, action="dismiss").status_code == 403
    chief = login_session(live, "senior")
    assert act(chief, live, cid, action="dismiss").json()["case"]["status"] == "resolved"


def test_reviewers_cannot_act_on_cases(env, live, ground_truth):  # noqa: F811
    rv, iid, ed, cid, _ = discrepancy_case(env, live, ground_truth)
    assert act(rv, live, cid, action="dismiss").status_code == 403
    assert rv.get(live + "/api/declarations/cases").status_code == 403
    assert rv.get(f"{live}/api/declarations/cases/{cid}").status_code == 403
