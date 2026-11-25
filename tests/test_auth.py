"""Roles and sign-in: every /api endpoint is authorised server-side; reviewers see only their own data."""
import asyncio
import os
import socket
import subprocess
import sys
import time

import pytest
import requests

from app.auth import create_user, hash_password, required_role, verify_password
from app.config import get_settings
from app.db import Store
from app.schemas import ApproveRequest
from tests.conftest import ROOT, TEST_USERS, login_session
from tests.test_workflow import run_to_gate


@pytest.fixture
def live(env):
    """A live server with no session (each test signs in as it needs)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--port", str(port), "--log-level",
                             "warning"], cwd=ROOT, env={**os.environ}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            requests.get(base + "/api/health", timeout=1)
            break
        except requests.ConnectionError:
            time.sleep(0.2)
    yield base
    proc.terminate()
    proc.wait(10)


def invited_reviewers(env, n=2):
    """Invite the top n of MS-001 and give each a reviewer account. Returns [(username, password, author_id)]."""
    store, jm, rid, v = run_to_gate(env, "MS-001")
    top = [s["author_id"] for s in v["shortlist"][:n]]
    jm.approve(rid, ApproveRequest(reviewer_ids=top, editor="ed"))
    asyncio.run(jm.execute(rid))
    out = []
    for i, aid in enumerate(top, start=1):
        create_user(store, f"rev{i}@test", f"rev-pass-{i}x", "reviewer", f"Reviewer {i}", author_id=aid)
        out.append((f"rev{i}@test", f"rev-pass-{i}x", aid))
    return out


# --------------------------------------------------------------------- unit --
def test_password_hashing():
    h = hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert verify_password("correct horse", h) and not verify_password("wrong", h)
    assert hash_password("same") != hash_password("same")  # salted
    assert not verify_password("x", "garbage")


def test_route_roles():
    assert required_role("/api/reviewer/invitations") == "reviewer"
    assert required_role("/api/auth/me") is None
    for p in ("/api/manuscripts", "/api/runs/x/approve", "/api/audit", "/api/dev/clock", "/api/policy"):
        assert required_role(p) == "editor"


def test_accounts_need_valid_role_link_and_password(env):
    store = Store(get_settings().db_path)
    with pytest.raises(ValueError):
        create_user(store, "x@test", "longenough", "admin", "X")
    with pytest.raises(ValueError):
        create_user(store, "y@test", "longenough", "reviewer", "Y")  # a reviewer must be linked to an author
    with pytest.raises(ValueError):
        create_user(store, "z@test", "short", "editor", "Z")


# --------------------------------------------------------------------- HTTP --
def test_unauthenticated_requests_are_rejected(live):
    assert requests.get(live + "/api/health").status_code == 200
    for method, path in (("get", "/api/manuscripts"), ("post", "/api/runs"), ("get", "/api/audit"),
                         ("get", "/api/reviewer/invitations"), ("put", "/api/policy")):
        assert getattr(requests, method)(live + path, json={}).status_code == 401, path
    assert requests.get(live + "/api/auth/me").json()["user"] is None  # public, but tells you nothing
    assert requests.post(live + "/api/auth/login", json={"username": "editor@test", "password": "nope"}).status_code == 401
    assert requests.post(live + "/api/auth/login", json={"username": "nobody@test", "password": "nope"}).status_code == 401


def test_cookie_is_httponly_and_strict(live):
    r = requests.post(live + "/api/auth/login", json={"username": TEST_USERS["editor"]["username"],
                                                      "password": TEST_USERS["editor"]["password"]})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "rg_session=" in cookie
    assert "password" not in r.text


def test_each_role_is_blocked_from_the_other_roles_endpoints(env, live):
    (u1, p1, a1), _ = invited_reviewers(env)
    ed = login_session(live)
    rv = login_session(live, username=u1, password=p1)
    assert ed.get(live + "/api/manuscripts").status_code == 200
    assert ed.get(live + "/api/reviewer/invitations").status_code == 403
    for method, path in (("get", "/api/manuscripts"), ("post", "/api/runs"), ("get", "/api/audit"),
                         ("get", "/api/coverage"), ("get", "/api/policy"), ("post", "/api/dev/clock")):
        assert getattr(rv, method)(live + path, json={}).status_code == 403, path
    me = rv.get(live + "/api/auth/me").json()["user"]
    assert me["role"] == "reviewer" and me["author_id"] == a1


def test_a_reviewer_sees_only_their_own_invitations(env, live):
    (u1, p1, a1), (u2, p2, a2) = invited_reviewers(env)
    r1 = login_session(live, username=u1, password=p1)
    r2 = login_session(live, username=u2, password=p2)
    mine = r1.get(live + "/api/reviewer/invitations").json()["invitations"]
    theirs = r2.get(live + "/api/reviewer/invitations").json()["invitations"]
    assert len(mine) == 1 and len(theirs) == 1 and mine[0]["invitation_id"] != theirs[0]["invitation_id"]
    assert r1.get(f"{live}/api/reviewer/invitations/{mine[0]['invitation_id']}").status_code == 200
    assert r1.get(f"{live}/api/reviewer/invitations/{theirs[0]['invitation_id']}").status_code == 404
    res = r1.get(f"{live}/api/reviewer/invitations/{mine[0]['invitation_id']}")
    body = res.text
    assert "authors" not in res.json()["invitation"]  # no author list for the reviewer
    import sqlite3
    from app.config import get_settings
    names = [n for (n,) in sqlite3.connect(str(get_settings().db_path)).execute(
        "SELECT name FROM manuscript_authors WHERE manuscript_id='MS-001'")]
    assert not any(n in body for n in names) and '"verdict"' not in body and "shortlist" not in body


def test_logout_ends_the_session(live):
    s = login_session(live)
    assert s.get(live + "/api/manuscripts").status_code == 200
    assert s.post(live + "/api/auth/logout", json={}).status_code == 200
    assert s.get(live + "/api/manuscripts").status_code == 401


def test_demo_switch_only_in_demo_mode(live):
    assert requests.get(live + "/api/auth/demo-users").status_code == 404  # does not exist outside demo mode
    assert requests.post(live + "/api/auth/demo-switch", json={"username": "editor@demo"}).status_code == 404
    s = login_session(live)
    assert s.post(live + "/api/auth/demo-switch", json={"username": "editor@demo"}).status_code == 404
    assert s.get(live + "/api/auth/demo-users").status_code == 404


def test_audit_actor_is_the_signed_in_user(live):
    s = login_session(live)
    p = s.get(live + "/api/policy").json()
    assert s.put(live + "/api/policy?editor=Someone%20Else", json=p).status_code == 200
    entry = next(a for a in s.get(live + "/api/audit?limit=5").json() if a["action"] == "policy_updated")
    assert entry["actor"] == "Test Editor"
