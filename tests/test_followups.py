"""Invitation follow-up: SENT / ACCEPTED / DECLINED / NO_RESPONSE, notices with the next ranked available reviewer,
editor-approved "Invite next" (exactly once), "Widen search" when nobody is left, demo-only clock and replies."""
import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time

import pytest
import requests

from app import followups
from app.config import get_settings
from app.db import Store
from app.jobs import JobManager
from app.mcp_client import Toolbox
from app.observability import Tracer
from app.schemas import ApproveRequest, InvitationResponseResult, Policy, ReviewerLoad
from tests.conftest import ROOT
from tests.test_workflow import run_to_gate

H = 3600


# ------------------------------------------------------------------ helpers --
def sent_run(env, n=2):
    """MS-001 run with the top `n` recommended reviewers invited. Returns (store, jm, run id, view)."""
    store, jm, rid, v = run_to_gate(env, "MS-001")
    top = [s["author_id"] for s in v["shortlist"][:n]]
    jm.approve(rid, ApproveRequest(reviewer_ids=top, editor="ed"))
    asyncio.run(jm.execute(rid))
    return store, jm, rid, top


def invitations():
    c = sqlite3.connect(str(get_settings().db_path))
    rows = c.execute("SELECT id, reviewer_id, status, created_at FROM invitations ORDER BY created_at").fetchall()
    c.close()
    return rows


def check(store, rid, now):
    return asyncio.run(followups.check(store, get_settings(), now, [rid]))[0]


def respond(invitation_id, response):
    async def go():
        async with Toolbox(Tracer(Store(get_settings().db_path), "t"), get_settings()) as tb:
            return await tb.call("record_invitation_response", {"invitation_id": invitation_id, "response": response},
                                 InvitationResponseResult)
    return asyncio.run(go())


class FakeTools:
    """Stands in for the MCP toolbox in unit tests: per-reviewer loads."""
    def __init__(self, loads):
        self.loads, self.calls = loads, []

    async def call(self, tool, args, model, agent=None):
        self.calls.append((tool, args))
        return ReviewerLoad(author_id=args["author_id"], active_reviews=self.loads.get(args["author_id"], 0),
                            completed_last_year=0, known=True)


def state(reports, overrides=()):
    return {"reports": {cid: {"candidate_name": f"Dr {cid}", "verdict": v, "expertise": e, "active_reviews": 0}
                        for cid, (v, e) in reports.items()},
            "approval": {"reviewer_ids": [], "override_ids": list(overrides)}}


# ----------------------------------------------------------------- statuses --
def test_status_of():
    assert followups.status_of("sent", 0, 47.9 * H, 48) == "SENT"
    assert followups.status_of("sent", 0, 48 * H, 48) == "NO_RESPONSE"
    assert followups.status_of("accepted", 0, 100 * H, 48) == "ACCEPTED"
    assert followups.status_of("declined", 0, 1, 48) == "DECLINED"


# ------------------------------------------------------- next-reviewer rules --
def test_suggestion_skips_invited_conflicted_unverified_and_unoverridden_flags():
    st = state({"X": ("CONFLICT", 1.0), "U": ("UNVERIFIED", .99), "F": ("FLAG", .98), "I": ("CLEAR", .97),
                "C": ("CLEAR", .5), "unresolved:z": ("UNVERIFIED", 1.0)})
    sugg, skipped = asyncio.run(followups.next_reviewer(FakeTools({}), st, Policy(), invited={"I"}))
    assert sugg["author_id"] == "C" and sugg["verdict"] == "CLEAR" and skipped == []


def test_a_flag_the_editor_overrode_can_be_suggested():
    st = state({"F": ("FLAG", .98), "C": ("CLEAR", .5)}, overrides=["F"])
    sugg, _ = asyncio.run(followups.next_reviewer(FakeTools({}), st, Policy(), invited=set()))
    assert sugg["author_id"] == "F" and sugg["overridden"]


def test_a_reviewer_who_became_overloaded_is_skipped():
    st = state({"A": ("CLEAR", .9), "B": ("CLEAR", .8)})
    tools = FakeTools({"A": 3})
    sugg, skipped = asyncio.run(followups.next_reviewer(tools, st, Policy(), invited=set()))
    assert sugg["author_id"] == "B" and skipped[0]["author_id"] == "A" and "3 active reviews" in skipped[0]["reason"]
    assert ("get_reviewer_load", {"author_id": "A"}) in tools.calls  # load re-checked, not taken from vetting


def test_nobody_left():
    st = state({"A": ("CLEAR", .9), "B": ("CONFLICT", .8)})
    sugg, skipped = asyncio.run(followups.next_reviewer(FakeTools({"A": 5}), st, Policy(), invited=set()))
    assert sugg is None and [s["author_id"] for s in skipped] == ["A"]


# ---------------------------------------------------------------- end to end --
def test_overdue_after_48_hours_not_before(env):
    store, jm, rid, top = sent_run(env)
    t0 = max(r[3] for r in invitations())
    before = check(store, rid, t0 + 47 * H)
    assert {i["status"] for i in before["invitations"]} == {"SENT"} and before["notices"] == []
    after = check(store, rid, t0 + 49 * H)
    assert {i["status"] for i in after["invitations"]} == {"NO_RESPONSE"}
    assert len(after["notices"]) == 2
    sugg = [x["suggestion"]["author_id"] for x in after["notices"]]
    assert len(set(sugg)) == 2  # two notices never name the same next reviewer
    n = after["notices"][0]
    assert n["kind"] == "no_response" and "has not replied in 48 hours" in n["message"]
    assert n["suggestion"] and n["suggestion"]["author_id"] not in top
    assert "Next ranked available reviewer:" in n["message"]
    again = check(store, rid, t0 + 60 * H)  # checking again does not duplicate notices
    assert len(again["notices"]) == 2


def test_a_decline_triggers_a_suggestion_and_nothing_is_sent_without_approval(env):
    store, jm, rid, top = sent_run(env)
    inv = invitations()
    first = next(r for r in inv if r[1] == top[0])
    assert respond(first[0], "declined").status == "declined"
    res = check(store, rid, first[3] + 1 * H)
    by = {i["reviewer_id"]: i["status"] for i in res["invitations"]}
    assert by[top[0]] == "DECLINED" and by[top[1]] == "SENT"
    [n] = res["notices"]
    assert n["kind"] == "declined" and "declined the invitation" in n["message"]
    report = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])["reports"]
    assert report[n["suggestion"]["author_id"]]["verdict"] == "CLEAR"
    assert n["suggestion"]["author_id"] not in top
    assert len(invitations()) == len(inv)  # a notice never sends anything


def test_record_invitation_response_first_answer_wins(env):
    store, jm, rid, top = sent_run(env, n=1)
    inv_id = invitations()[0][0]
    assert respond(inv_id, "accepted").changed is True
    again = respond(inv_id, "declined")
    assert again.changed is False and again.status == "accepted"


def test_overloaded_suggestion_is_skipped_end_to_end(env):
    store, jm, rid, top = sent_run(env, n=1)
    inv = invitations()[0]
    respond(inv[0], "declined")
    st = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])
    expected = [c for _, c in followups.ranked_available(st, Policy()) if c not in top]
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("INSERT INTO reviewer_load VALUES (?,3,0) ON CONFLICT(author_id) DO UPDATE SET active_reviews=3",
              (expected[0],))
    c.commit()
    c.close()
    [n] = check(store, rid, inv[3] + H)["notices"]
    assert n["suggestion"]["author_id"] == expected[1]
    assert n["skipped"][0]["author_id"] == expected[0]


def test_invite_next_sends_once_even_when_approved_twice(env):
    store, jm, rid, top = sent_run(env, n=1)
    inv = invitations()[0]
    respond(inv[0], "declined")
    [n] = check(store, rid, inv[3] + H)["notices"]
    settings = get_settings()

    async def twice():
        return await asyncio.gather(followups.invite_next(store, settings, n["id"], "ed", inv[3] + 2 * H),
                                    followups.invite_next(store, settings, n["id"], "ed", inv[3] + 2 * H))
    a, b = asyncio.run(twice())
    after = invitations()
    assert len(after) == 2
    assert {a["invitation_id"], b["invitation_id"]} == {after[1][0]}
    assert "already_invited" in {a["status"], b["status"]}
    assert followups.notices(store, rid)[0]["status"] == "invited"
    state_ = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])
    assert n["suggestion"]["author_id"] in [i["reviewer_id"] for i in state_["invitations"]]
    assert store.one("SELECT COUNT(*) n FROM audit_log WHERE action='followup_invitation_sent'")["n"] == 1


def test_invite_sends_the_reviewer_the_notice_named(env):
    """Two open notices name different people; inviting from the second must not send the first one's person."""
    store, jm, rid, top = sent_run(env)
    t0 = max(r[3] for r in invitations())
    notices = check(store, rid, t0 + 49 * H)["notices"]
    st = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])
    rank = [c for _, c in followups.ranked_available(st, Policy())]
    # first = the notice naming the higher-ranked person; inviting from the other one is the case that went wrong
    first, second = sorted(notices, key=lambda n: rank.index(n["suggestion"]["author_id"]))
    assert first["suggestion"]["author_id"] != second["suggestion"]["author_id"]
    res = asyncio.run(followups.invite_next(store, get_settings(), second["id"], "ed", t0 + 50 * H))
    assert res["reviewer_id"] == second["suggestion"]["author_id"] and res["suggestion_changed"] is False
    # the first notice still gets its own person
    res1 = asyncio.run(followups.invite_next(store, get_settings(), first["id"], "ed", t0 + 51 * H))
    assert res1["reviewer_id"] == first["suggestion"]["author_id"] and res1["suggestion_changed"] is False


def test_no_one_left_offers_widen_search(env):
    store, jm, rid, top = sent_run(env, n=1)
    inv = invitations()[0]
    respond(inv[0], "declined")
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("UPDATE reviewer_load SET active_reviews = 9")
    c.execute("INSERT OR IGNORE INTO reviewer_load SELECT id, 9, 0 FROM authors")
    c.commit()
    c.close()
    [n] = check(store, rid, inv[3] + H)["notices"]
    assert n["suggestion"] is None and "widen the search" in n["message"]
    with pytest.raises(followups.FollowupError, match="widen"):
        asyncio.run(followups.invite_next(store, get_settings(), n["id"], "ed", inv[3] + 2 * H))

    async def widen():
        res = followups.widen(store, jm, n["id"], "ed", inv[3] + 2 * H)
        await jm.tasks[res["run_id"]]  # the new run is started in the background; let it finish
        return res
    res = asyncio.run(widen())
    assert res["status"] == "widened"
    assert store.one("SELECT status FROM runs WHERE id=?", (res["run_id"],))["status"] == "awaiting_approval"
    new_policy = Policy.model_validate_json(store.one("SELECT policy FROM runs WHERE id=?", (res["run_id"],))["policy"])
    assert new_policy.candidate_pool > Policy().candidate_pool
    assert len(invitations()) == 1


def test_suggestions_can_be_turned_off(env):
    store, jm, rid, top = sent_run(env, n=1)
    st = json.loads(store.one("SELECT policy FROM runs WHERE id=?", (rid,))["policy"])
    st["invitations"]["suggest_next_on_decline"] = False
    store.execute("UPDATE runs SET policy=? WHERE id=?", (json.dumps(st), rid))
    inv = invitations()[0]
    [n] = check(store, rid, inv[3] + 49 * H)["notices"]
    assert n["suggestion"] is None and "Next ranked" not in n["message"] and "widen" not in n["message"]


# ------------------------------------------------------------- HTTP and demo --
def _server(extra_env, monkeypatch):
    """A live server; requests.* go through a session signed in as the test editor."""
    from tests.conftest import login_session
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--port", str(port), "--log-level",
                             "warning"], cwd=ROOT, env={**os.environ, **extra_env}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            requests.get(base + "/api/health", timeout=1)
            break
        except requests.ConnectionError:
            time.sleep(0.2)
    s = login_session(base)
    for verb in ("get", "post", "put", "delete"):
        monkeypatch.setattr(requests, verb, getattr(s, verb))
    return proc, base


def test_dev_endpoints_do_not_exist_outside_demo_mode(env, monkeypatch):
    proc, base = _server({"RG_DEMO_MODE": "0"}, monkeypatch)
    try:
        assert requests.post(base + "/api/dev/clock", json={"advance_hours": 49}).status_code == 404
        assert requests.post(base + "/api/dev/invitations/INV-x/response",
                             json={"response": "declined"}).status_code == 404
        assert requests.get(base + "/api/health").json()["demo_mode"] is False
    finally:
        proc.terminate()
        proc.wait(10)


def test_demo_flow_over_http(env, monkeypatch):
    store, jm, rid, top = sent_run(env, n=1)
    proc, base = _server({"RG_DEMO_MODE": "1"}, monkeypatch)
    try:
        r = requests.post(f"{base}/api/runs/{rid}/followups/check").json()
        assert [i["status"] for i in r["invitations"]] == ["SENT"] and r["notices"] == []
        moved = requests.post(base + "/api/dev/clock", json={"advance_hours": 49}).json()
        assert moved["offset_hours"] == 49
        r = requests.post(f"{base}/api/runs/{rid}/followups/check").json()
        assert [i["status"] for i in r["invitations"]] == ["NO_RESPONSE"]
        nid = r["notices"][0]["id"]
        one = requests.post(f"{base}/api/notices/{nid}/invite", json={"editor": "ed"}).json()
        two = requests.post(f"{base}/api/notices/{nid}/invite", json={"editor": "ed"}).json()
        assert one["invitation_id"] == two["invitation_id"] and two["status"] == "already_invited"
        assert requests.get(f"{base}/api/runs/{rid}/followups").json()["notices"][0]["status"] == "invited"
        new_inv = one["invitation_id"]
        d = requests.post(f"{base}/api/dev/invitations/{new_inv}/response", json={"response": "declined"}).json()
        assert d["status"] == "declined"
        assert requests.post(f"{base}/api/notices/NOT-none/invite", json={}).status_code == 404
    finally:
        proc.terminate()
        proc.wait(10)
