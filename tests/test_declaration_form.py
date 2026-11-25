"""Declaration Reconciliation 2.0, phase 2: the declaration form and permanent, versioned declarations."""
import sqlite3

import pytest

from app.config import get_settings
from tests.conftest import login_session
from tests.test_auth import invited_reviewers, live  # noqa: F401  (fixture reuse)

NO = {"coauthorship": "no", "institution": "no", "personal": "no", "financial": "no", "professional": "no"}


def answers(**over):
    a = {**NO, **over}
    return [{"question_id": k, "answer": v if v in ("yes", "no") else "yes",
             "details": "" if v in ("yes", "no") else v} for k, v in a.items()]


def my_invitation(s, base):
    inv = s.get(base + "/api/reviewer/invitations").json()["invitations"][0]
    return inv["invitation_id"]


def test_accept_then_declare_with_versions(env, live):  # noqa: F811
    (u1, p1, a1), _ = invited_reviewers(env)
    s = login_session(live, username=u1, password=p1)
    iid = my_invitation(s, live)
    st = s.get(f"{live}/api/reviewer/invitations/{iid}").json()["declaration"]
    assert st["status"] == "needs_answer" and not st["manuscript_access"]
    assert "3 years" in st["questions"][0]["text"] and "{window}" not in st["questions"][0]["text"]
    # cannot declare before accepting; the manuscript stays locked
    assert s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": answers()}).status_code == 409
    assert s.get(f"{live}/api/reviewer/invitations/{iid}/manuscript").status_code == 403
    assert s.post(f"{live}/api/reviewer/invitations/{iid}/respond", json={"response": "accepted"}).json()["status"] == "accepted"
    assert s.post(f"{live}/api/reviewer/invitations/{iid}/respond", json={"response": "declined"}).status_code == 409
    st = s.get(f"{live}/api/reviewer/invitations/{iid}").json()["declaration"]
    assert st["status"] == "needs_declaration"
    # validation: every question once, details for a Yes, no unknown questions
    bad = [answers()[:-1], answers(personal="yes"), answers() + [{"question_id": "nope", "answer": "no"}]]
    for a in bad:
        assert s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": a}).status_code == 422
    r = s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": answers()})
    assert r.status_code == 201 and r.json()["version"] == 1
    r = s.post(f"{live}/api/reviewer/invitations/{iid}/declaration",
               json={"answers": answers(personal="Former PhD advisor, 2012-2016"), "free_text": "Also on a panel."})
    assert r.json()["version"] == 2
    st = r.json()["declaration"]
    assert [d["version"] for d in st["declarations"]] == [1, 2]
    assert st["declarations"][0]["answers"]["personal"]["answer"] == "no"  # the old version remains as it was
    assert st["declarations"][1]["answers"]["personal"]["details"] == "Former PhD advisor, 2012-2016"


def test_declarations_are_permanent_in_the_database(env, live):  # noqa: F811
    (u1, p1, _), _ = invited_reviewers(env)
    s = login_session(live, username=u1, password=p1)
    iid = my_invitation(s, live)
    s.post(f"{live}/api/reviewer/invitations/{iid}/respond", json={"response": "accepted"})
    s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": answers()})
    c = sqlite3.connect(str(get_settings().db_path), isolation_level=None)  # autocommit: hold no lock
    first = c.execute("SELECT id, supersedes FROM declarations").fetchone()
    with pytest.raises(sqlite3.DatabaseError, match="permanent"):
        c.execute("UPDATE declarations SET answers='{}'")
    with pytest.raises(sqlite3.DatabaseError, match="permanent"):
        c.execute("DELETE FROM declarations")
    s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": answers(financial="Shares, 2023")})
    rows = c.execute("SELECT id, version, supersedes FROM declarations ORDER BY version").fetchall()
    assert rows[0][0] == first[0] and first[1] is None and rows[1][1] == 2 and rows[1][2] == first[0]
    c.close()


def test_a_reviewer_cannot_declare_on_someone_elses_invitation(env, live):  # noqa: F811
    (u1, p1, _), (u2, p2, _) = invited_reviewers(env)
    s1 = login_session(live, username=u1, password=p1)
    s2 = login_session(live, username=u2, password=p2)
    other = my_invitation(s2, live)
    assert s1.post(f"{live}/api/reviewer/invitations/{other}/respond", json={"response": "accepted"}).status_code == 404
    assert s1.post(f"{live}/api/reviewer/invitations/{other}/declaration", json={"answers": answers()}).status_code == 404
    assert s1.get(f"{live}/api/reviewer/invitations/{other}/manuscript").status_code == 404
    ed = login_session(live)
    assert ed.post(f"{live}/api/reviewer/invitations/{other}/respond", json={"response": "accepted"}).status_code == 403
