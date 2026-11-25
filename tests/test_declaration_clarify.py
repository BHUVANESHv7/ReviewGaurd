"""Declaration Reconciliation 2.0, phase 4: neutral clarification requests and the reviewer's response."""
import json
import os
import sqlite3

import yaml

from app.config import get_settings
from app.conflict.declarations import is_neutral
from tests.test_auth import invited_reviewers, live  # noqa: F401  (fixture reuse)
from tests.test_declaration_checks import _accept_and_declare


def add_joint_paper(ground_truth, reviewer_id, ms="MS-001"):
    author = ground_truth[ms]["author_ids"][0]
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("INSERT INTO works VALUES ('WNEW', 'A fresh joint paper', '', 2026, '10.9/new', 'gnn')")
    c.executemany("INSERT INTO authorships VALUES (?,?,?)", [("WNEW", reviewer_id, 0), ("WNEW", author, 1)])
    c.commit()
    c.close()


def set_double_blind(on=True):
    path = os.environ["RG_POLICY_PATH"]
    data = yaml.safe_load(open(path, encoding="utf-8"))
    data["declarations"]["double_blind"] = on
    open(path, "w", encoding="utf-8").write(yaml.safe_dump(data, sort_keys=False))


def test_discrepancy_sends_a_neutral_request_and_the_reviewer_answers(env, live, ground_truth):  # noqa: F811
    (u1, p1, a1), (u2, p2, a2) = invited_reviewers(env)
    add_joint_paper(ground_truth, a1)
    s, iid, st = _accept_and_declare(live, u1, p1)
    assert st["status"] == "awaiting_you"
    [req] = st["clarifications"]
    assert req["message"] == ('Our records show a co-authored paper from 2026 ("A fresh joint paper", DOI 10.9/new). '
                              'Could you please confirm?')
    assert is_neutral(req["message"]) and not req["answered"]
    # the reviewer's view carries the request text only: no evidence objects, no other candidates
    body = json.dumps(s.get(f"{live}/api/reviewer/invitations/{iid}").json())
    assert '"evidence"' not in body and a2 not in body and "verdict" not in body
    url = f"{live}/api/reviewer/invitations/{iid}/clarification"
    assert s.post(url, json={"event_id": req["event_id"], "response": "nope", "explanation": "x y z"}).status_code == 422
    assert s.post(url, json={"event_id": req["event_id"], "response": "other", "explanation": ""}).status_code == 422
    r = s.post(url, json={"event_id": req["event_id"], "response": "wrong_identity",
                          "explanation": "That paper is by a different person with my name."})
    assert r.status_code == 201
    st = r.json()["declaration"]
    assert st["status"] == "under_review" and st["clarifications"][0]["answered"]
    assert st["clarifications"][0]["answer_label"] == "That's not me (wrong identity)"
    assert s.post(url, json={"event_id": req["event_id"], "response": "other", "explanation": "again"}).status_code == 404
    c = sqlite3.connect(str(get_settings().db_path))
    kinds = [k for (k,) in c.execute("SELECT kind FROM case_events ORDER BY id")]
    assert kinds == ["opened", "clarification_requested", "clarification_response"]
    acts = [a for (a,) in c.execute("SELECT action FROM audit_log")]
    assert {"declaration_submitted", "declaration_checked", "case_opened", "clarification_requested",
            "clarification_response"} <= set(acts)


def test_double_blind_sends_nothing_identifying(env, live, ground_truth):  # noqa: F811
    set_double_blind(True)
    (u1, p1, a1), _ = invited_reviewers(env)
    add_joint_paper(ground_truth, a1)
    s, iid, st = _accept_and_declare(live, u1, p1)
    assert st["double_blind"] and st["status"] == "under_review" and st["clarifications"] == []
    c = sqlite3.connect(str(get_settings().db_path))
    assert c.execute("SELECT COUNT(*) FROM case_events WHERE kind='clarification_requested'").fetchone()[0] == 0
    names = [n for (n,) in c.execute("SELECT name FROM manuscript_authors WHERE manuscript_id='MS-001'")]
    body = s.get(f"{live}/api/reviewer/invitations/{iid}").text
    assert not any(n in body or n.split()[-1] in body for n in names)
