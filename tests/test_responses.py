"""Reviewer replies: editorial-mcp tools, the mock inbox, and the planted replies' expected outcomes."""
import json

import pytest

from app.conflict.reconcile import reconcile
from app.mcp_client import ToolError
from app.schemas import (
    ConflictReport, Declaration, InvitationResult, Policy, ReviewerResponse, ReviewerResponses,
)
from tests.test_mcp import go
from tests.test_workflow import run_to_gate


def gt_replies(ground_truth):
    return {(ms, rid): r for ms, v in ground_truth.items() if ms.startswith("MS")
            for rid, r in v.get("replies", {}).items()}


async def invite(box, ms_id, rid):
    return await box.call("send_invitation", {"manuscript_id": ms_id, "reviewer_id": rid,
                                              "idempotency_key": f"test-{ms_id}-{rid}"}, InvitationResult)


# ------------------------------------------------------------------- record --
def test_record_response_is_validated_and_idempotent(env):
    decl = {"items": [{"type": "coauthorship", "author_name": "Someone", "year": 2024}]}

    async def fn(box, store):
        inv = await invite(box, "MS-001", "A0001")
        a = await box.call("record_reviewer_response", {"invitation_id": inv.invitation_id, "accepted": True,
                                                        "declaration": decl}, ReviewerResponse)
        b = await box.call("record_reviewer_response", {"invitation_id": inv.invitation_id, "accepted": False},
                           ReviewerResponse)
        status = store.one("SELECT status FROM invitations WHERE id=?", (inv.invitation_id,))["status"]
        n = store.one("SELECT COUNT(*) n FROM reviewer_responses")["n"]
        return a, b, status, n
    a, b, status, n = go(env, fn)
    assert a.created and a.accepted and a.source == "recorded"
    assert a.declaration.reviewer_id == "A0001" and a.declaration.items[0].type.value == "coauthorship"
    assert not b.created and b.accepted and b.received_at == a.received_at  # first reply on file wins
    assert status == "accepted" and n == 1


@pytest.mark.parametrize("args, fragment", [
    ({"accepted": True}, "needs a competing-interest declaration"),
    ({"accepted": True, "declaration": {}}, "declaration"),
    ({"accepted": True, "declaration": {"items": [{"type": "friendship"}]}}, "declaration"),
    ({"accepted": True, "declaration": {"none_declared": True, "reviewer_id": "A0002"}}, "invitation is for A0001"),
    ({"accepted": False, "declaration": {"none_declared": True}}, "declined invitation takes no declaration"),
])
def test_invalid_replies_are_rejected_without_retry(env, args, fragment):
    async def fn(box, store):
        inv = await invite(box, "MS-001", "A0001")
        with pytest.raises(ToolError) as e:
            await box.call("record_reviewer_response", {"invitation_id": inv.invitation_id, **args}, ReviewerResponse)
        return e.value, store.one("SELECT COUNT(*) n FROM reviewer_responses")["n"]
    err, n = go(env, fn)
    assert "INVALID" in err.message and fragment in err.message and not err.transient and n == 0


def test_unknown_invitation_is_not_found(env):
    async def fn(box, store):
        with pytest.raises(ToolError) as e:
            await box.call("record_reviewer_response", {"invitation_id": "INV-nope", "accepted": False},
                           ReviewerResponse)
        return e.value
    assert "NOT_FOUND" in go(env, fn).message


# ---------------------------------------------------------------- mock inbox --
def test_list_delivers_scripted_replies_once_and_reports_awaiting(env, ground_truth):
    scripted = next(rid for (ms, rid), r in gt_replies(ground_truth).items() if ms == "MS-003" and r["case"] == "S_ok")

    async def fn(box, store):
        before = await box.call("list_reviewer_responses", {"manuscript_id": "MS-003"}, ReviewerResponses)
        inv = await invite(box, "MS-003", scripted)
        other = await invite(box, "MS-003", "A0001")  # nobody scripted a reply for this one
        first = await box.call("list_reviewer_responses", {"manuscript_id": "MS-003"}, ReviewerResponses)
        again = await box.call("list_reviewer_responses", {"manuscript_id": "MS-003"}, ReviewerResponses)
        return before, inv, other, first, again
    before, inv, other, first, again = go(env, fn)
    assert before.responses == [] and before.awaiting == []  # scripted replies only arrive after an invitation
    assert [r.invitation_id for r in first.responses] == [inv.invitation_id]
    r = first.responses[0]
    assert r.source == "simulated" and r.accepted and r.declaration.items[0].type.value == "coauthorship"
    assert [a.invitation_id for a in first.awaiting] == [other.invitation_id]
    assert again.model_dump() == first.model_dump()


def test_list_unknown_manuscript_is_not_found(env):
    async def fn(box, store):
        with pytest.raises(ToolError) as e:
            await box.call("list_reviewer_responses", {"manuscript_id": "MS-999"}, ReviewerResponses)
        return e.value
    assert "NOT_FOUND" in go(env, fn).message


# ------------------------------------------------------------- ground truth --
def test_every_reply_outcome_is_covered(ground_truth):
    replies = gt_replies(ground_truth).values()
    outcomes = {o for r in replies for k in ("expected@3", "expected@5") if k in r for o in r[k]["outcomes"]}
    statuses = {r[k]["status"] for r in replies for k in ("expected@3", "expected@5") if k in r}
    assert outcomes == {"confirmed", "undeclared", "data_gap", "outside_policy", "outside_data"}
    assert statuses == {"consistent", "needs_attention", "data_gap"}
    assert any(not r["accepted"] for r in replies)


@pytest.mark.parametrize("years", [3, 5])
def test_planted_replies_reconcile_as_ground_truth_says(env, ground_truth, years):
    """The hand-written expectations hold against real vetting runs, for both co-authorship windows."""
    replies = gt_replies(ground_truth)
    scripted = {}
    for ms_id in sorted({ms for ms, _ in replies}):
        store, _, _, v = run_to_gate(env, ms_id, {"coauthor_window_years": years})
        year = store.one("SELECT submitted_year FROM manuscripts WHERE id=?", (ms_id,))["submitted_year"]
        for row in store.query("SELECT * FROM scripted_replies WHERE manuscript_id=? AND accepted=1", (ms_id,)):
            rep = v["reports"].get(row["reviewer_id"])
            assert rep is not None, f"{ms_id}/{row['reviewer_id']} was not vetted"
            r = reconcile(Declaration.model_validate_json(row["declaration"]), ConflictReport.model_validate(rep),
                          submitted_year=year, policy=Policy.model_validate(v["policy"]))
            scripted[(ms_id, row["reviewer_id"])] = r
    wrong = []
    for key, exp in replies.items():
        if not exp["accepted"]:
            assert key not in scripted
            continue
        want = exp[f"expected@{years}"]
        got = scripted[key]
        if got.status != want["status"] or sorted(i.outcome.value for i in got.items) != want["outcomes"]:
            wrong.append((key, exp["case"], want, got.status, [i.outcome.value for i in got.items]))
    assert not wrong, json.dumps(wrong, indent=1, default=str)
    injected = [r for r in scripted.values() if r.warnings]
    assert len(injected) == 1 and "prompt injection" in injected[0].warnings[0]
