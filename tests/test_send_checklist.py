"""Check 3: the completeness checklist before invitations are sent, enforced by the send endpoint itself."""
import json
import sqlite3

import requests

from app.config import get_settings
from tests.test_api import server, wait  # noqa: F401  (fixture reuse)

JUST = "Checked by the editor: a written reason for this override."


def start(server, overrides=None):  # noqa: F811
    rid = requests.post(server + "/api/runs", json={"manuscript_id": "MS-001",
                                                    "policy_overrides": overrides or {}}).json()["run_id"]
    return rid, wait(server, rid)


def send(server, rid, ids, overrides=(), just=None):  # noqa: F811
    body = {"reviewer_ids": list(ids), "override_ids": list(overrides),
            "justifications": just if just is not None else {i: JUST for i in overrides}}
    return requests.post(f"{server}/api/runs/{rid}/approve", json=body)


def failing(r):
    assert r.status_code == 409, r.text
    return {i["id"] for i in r.json()["details"]}


def by_verdict(v, verdict):
    return [c for c, r in v["reports"].items() if r["verdict"] == verdict and not c.startswith("unresolved:")]


def invitations():
    c = sqlite3.connect(str(get_settings().db_path))
    n = c.execute("SELECT COUNT(*) FROM invitations").fetchone()[0]
    c.close()
    return n


def test_each_failing_item_blocks_the_send(server):  # noqa: F811
    rid, v = start(server)
    top = v["shortlist"][0]["author_id"]
    assert failing(send(server, rid, ["A9999-unknown"])) >= {"all_vetted"}
    assert "no_conflict" in failing(send(server, rid, [top, by_verdict(v, "CONFLICT")[0]]))
    unv = by_verdict(v, "UNVERIFIED")[0]
    assert "no_unverified" in failing(send(server, rid, [unv], overrides=[unv]))  # even with an override
    flag = by_verdict(v, "FLAG")[0]
    assert "flags_justified" in failing(send(server, rid, [flag]))               # FLAG without an override
    assert invitations() == 0 and requests.get(f"{server}/api/runs/{rid}").json()["status"] == "awaiting_approval"


def test_count_limits(server):  # noqa: F811
    rid, v = start(server, {"invitations": {"max_per_manuscript": 1}})
    two = [s["author_id"] for s in v["shortlist"][:2]]
    assert failing(send(server, rid, two)) == {"count"}


def test_a_reviewer_who_became_overloaded_blocks_the_send(server):  # noqa: F811
    rid, v = start(server)
    top = v["shortlist"][0]["author_id"]
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("INSERT INTO reviewer_load VALUES (?,3,0) ON CONFLICT(author_id) DO UPDATE SET active_reviews=3", (top,))
    c.commit()
    c.close()
    assert failing(send(server, rid, [top])) == {"workload_now"}
    assert invitations() == 0


def test_all_items_pass_then_exactly_once_and_no_duplicates_later(server):  # noqa: F811
    rid, v = start(server)
    top2 = [s["author_id"] for s in v["shortlist"][:2]]
    sel = json.dumps({"reviewer_ids": top2, "override_ids": [], "justifications": {}})
    chk = requests.get(f"{server}/api/runs/{rid}/send-checklist", params={"selection": sel}).json()
    assert chk["ok"] and {i["id"] for i in chk["items"]} >= {
        "all_vetted", "no_conflict", "no_unverified", "flags_justified", "workload_now", "no_duplicates", "count",
        "no_open_cases"}
    assert "topics_confirmed" not in {i["id"] for i in chk["items"]}  # the topic pause is off in this run
    assert send(server, rid, top2).status_code == 202
    wait(server, rid, ("completed", "completed_with_errors", "failed"))
    assert invitations() == 2
    assert send(server, rid, top2).status_code == 409 and invitations() == 2  # approving twice sends once
    rid2, v2 = start(server)
    assert "no_duplicates" in failing(send(server, rid2, top2[:1]))           # already invited for MS-001
    audit = [a for a in requests.get(server + "/api/audit?limit=50").json() if a["action"] == "send_checklist"]
    assert any(a["details"]["allowed"] for a in audit) and any(not a["details"]["allowed"] for a in audit)


def test_topics_item_when_the_pause_is_on(server):  # noqa: F811
    rid, v = start(server)
    c = sqlite3.connect(str(get_settings().db_path))
    pol = json.loads(c.execute("SELECT policy FROM runs WHERE id=?", (rid,)).fetchone()[0])
    pol["topics"]["require_confirmation"] = True  # as if the journal required it, but nobody confirmed
    c.execute("UPDATE runs SET policy=? WHERE id=?", (json.dumps(pol), rid))
    c.commit()
    c.close()
    assert failing(send(server, rid, [v["shortlist"][0]["author_id"]])) == {"topics_confirmed"}


def test_checklist_endpoint_gives_reasons_and_fix_links(server):  # noqa: F811
    rid, v = start(server)
    conflict = by_verdict(v, "CONFLICT")[0]
    sel = json.dumps({"reviewer_ids": [conflict]})
    chk = requests.get(f"{server}/api/runs/{rid}/send-checklist", params={"selection": sel}).json()
    item = next(i for i in chk["items"] if i["id"] == "no_conflict")
    assert not chk["ok"] and item["status"] == "fail" and item["fix"].endswith("/review") and item["reason"]
    assert requests.get(f"{server}/api/runs/{rid}/send-checklist", params={"selection": "{oops"}).status_code == 400
    assert requests.get(f"{server}/api/runs/nope/send-checklist").status_code == 404
