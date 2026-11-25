"""Check 1: author consent before any external LLM use. Enforced in the LLM client (the single gateway)."""
import json
import sqlite3

import pytest
import requests

from app import consent
from app.config import get_settings
from app.db import Store
from tests.conftest import login_session
from tests.test_api import server  # noqa: F401  (fixture reuse)
from tests.test_privacy import Recorder, run


@pytest.mark.parametrize("value", ["not_asked", "refused"])
def test_without_consent_nothing_is_sent_and_the_run_completes(env, value):
    store, rid, v, rec = run(env, ai_consent=value)
    assert rec.payloads == [] and v["status"] == "awaiting_approval" and v["shortlist"]
    assert v["topics_provider"] == "offline" and v["ai_consent"] == value
    expect = "refused" if value == "refused" else "not given"
    assert v["llm_disclosure"]["text"] == f"Author consent: {expect}. Running offline."
    rows = [json.loads(r["details"]) for r in store.query("SELECT details FROM audit_log WHERE action='llm_not_sent'")]
    assert rows and all(r["ai_consent"] == value and r["run_id"] == rid for r in rows)


def test_consent_cannot_widen_a_journal_setting_of_none(env):
    store, rid, v, rec = run(env, {"llm_privacy": {"data_sharing": "none"}}, ai_consent="granted")
    assert rec.payloads == [] and v["status"] == "awaiting_approval"


def test_with_consent_the_privacy_policy_applies(env):
    store, rid, v, rec = run(env, ai_consent="granted")
    assert len(rec.payloads) == 2 and v["topics_provider"] == "groq"


def test_withdrawal_applies_to_future_calls_and_keeps_the_past(env):
    store, rid1, v1, rec1 = run(env, ai_consent="granted")
    assert len(rec1.payloads) == 2
    consent.record(store, "MS-001", "refused", "Test Editor", "withdrawn by the author")
    store2, rid2, v2, rec2 = run(env, ai_consent="not_asked", rec=Recorder())
    assert rec2.payloads == [] and v2["ai_consent"] == "refused"
    assert [h["value"] for h in consent.history(store, "MS-001")] == ["granted", "refused"]
    sent = store.query("SELECT details FROM audit_log WHERE action='llm_data_sent'")
    assert len(sent) == 2 and all(json.loads(r["details"])["run_id"] == rid1 for r in sent)  # past entries stay
    c = sqlite3.connect(str(get_settings().db_path), isolation_level=None)
    with pytest.raises(sqlite3.DatabaseError, match="permanent"):
        c.execute("DELETE FROM manuscript_consent")


def test_consent_changes_are_audited_over_http(server):  # noqa: F811
    r = requests.post(server + "/api/manuscripts/MS-001/consent", json={"ai_consent": "granted", "note": "signed form"})
    assert r.status_code == 200 and r.json()["from"] == "not_asked"
    requests.post(server + "/api/manuscripts/MS-001/consent", json={"ai_consent": "refused", "note": "withdrawn"})
    m = requests.get(server + "/api/manuscripts/MS-001").json()
    assert m["ai_consent"] == "refused" and [h["value"] for h in m["ai_consent_history"]] == ["granted", "refused"]
    audit = [a for a in requests.get(server + "/api/audit?limit=20").json() if a["action"] == "ai_consent_recorded"]
    assert [(a["details"]["from"], a["details"]["to"], a["actor"]) for a in reversed(audit)] == [
        ("not_asked", "granted", "Test Editor"), ("granted", "refused", "Test Editor")]
    assert requests.post(server + "/api/manuscripts/MS-001/consent", json={"ai_consent": "maybe"}).status_code == 422
    ms = {"id": "MS-C1", "title": "A manuscript with consent", "abstract": "x" * 60, "keywords": ["a"],
          "authors": [{"name": "Some Author", "email": "s@a.org"}], "ai_consent": "granted"}
    assert requests.post(server + "/api/manuscripts", json=ms).json()["ai_consent"] == "granted"
    assert requests.get(server + "/api/manuscripts/MS-C1").json()["ai_consent"] == "granted"
    anon = requests.Session.__new__(requests.Session)
    anon.__init__()
    assert anon.post(server + "/api/manuscripts/MS-001/consent", json={"ai_consent": "granted"}).status_code == 401
