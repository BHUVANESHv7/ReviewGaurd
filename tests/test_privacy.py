"""Manuscript confidentiality for LLM calls (policy llm_privacy): one gateway (LLMClient.complete_json), payloads
limited by data_sharing, identities redacted, every send audited without content."""
import asyncio
import json
import re
import sqlite3

import pytest

from app import consent
from app.config import get_settings
from app.db import Store
from app.jobs import JobManager, run_view
from app.llm import Completion, LLMClient, Provider
from app.observability import Tracer
from app.privacy import REDACTED, disclosure, manuscript_identities, prepare, redact
from app.schemas import LlmPrivacy, ManuscriptTopics

TOPICS = '{"field": "ML", "topics": ["gnn"], "keywords": ["graph", "molecules"], "search_query": "graph molecules"}'


class Recorder(Provider):
    """A mock LLM that records every payload it is sent and answers for both agents."""
    name, model, endpoint = "groq", "test-model", "api.groq.com"

    def __init__(self):
        super().__init__()
        self.payloads: list[str] = []

    async def complete(self, system, user, timeout):
        self.payloads.append(user)
        if "Invitation Ranker" in system:
            ids = re.findall(r'"id": "([^"]+)"', user)
            names = re.findall(r'"name": "([^"]+)"', user)
            reasons = {i: f"{n} published closely matching work and has capacity." for i, n in zip(ids, names)}
            return Completion(text=json.dumps({"reasons": reasons}), input_tokens=10, output_tokens=10)
        return Completion(text=TOPICS, input_tokens=10, output_tokens=10)


# ------------------------------------------------------------------ unit --
MS = {"title": "Graph models for X", "abstract": "Building on Maya Okafor's work (maya.okafor@uni.edu) we study X.",
      "keywords": ["graphs"], "authors": [{"name": "Maya Okafor", "email": "maya.okafor@uni.edu", "orcid": None}]}


def test_identities_and_redaction():
    ids = manuscript_identities(MS, ["Okafor Lab, University of Testing"])
    assert {"Maya Okafor", "Okafor", "maya.okafor@uni.edu", "uni.edu"} <= set(ids)
    out = redact(MS["abstract"] + " Also okafor et al. and someone@else.org; Okafor Lab, University of Testing.", ids)
    assert "Okafor" not in out and "okafor" not in out and "@" not in out
    assert "we study X" in out and out.count(REDACTED) >= 4


def test_levels():
    fields = {"title": "T", "abstract": "A", "keywords": "K", "full_text": "BODY TEXT"}
    a = prepare("abstract_only", False, fields, [])
    assert a.fields == ["title", "abstract", "keywords"] and a.dropped == ["full_text"] and "BODY" not in a.text
    f = prepare("full_text", False, fields, [])
    assert "BODY TEXT" in f.text and f.fields == list(fields)
    assert prepare("none", True, fields, []) is None
    assert a.chars == len(a.text)


def test_raw_text_is_refused(env):
    c = LLMClient(Tracer(Store(get_settings().db_path), "t"), [Recorder()])
    with pytest.raises(TypeError, match="data-sharing policy"):
        asyncio.run(c.complete_json("topic_extractor", "s", "raw text", ManuscriptTopics, lambda: None))


def test_disclosure_lines():
    assert disclosure([])["text"] == "No data sent (offline mode)"
    assert disclosure([{"action": "llm_not_sent"}])["text"] == "No data sent (data sharing: none)"
    line = disclosure([{"action": "llm_data_sent", "provider": "groq", "fields": ["title", "abstract", "keywords"],
                        "redacted": True, "ok": True, "chars": 10}])["text"]
    assert line == "Sent to LLM: title + abstract + keywords (redacted) → Groq"
    local = disclosure([{"action": "llm_data_sent", "provider": "openai", "endpoint": "localhost",
                         "fields": ["title"], "redacted": False, "ok": True}])["text"]
    assert local == "Sent to LLM: title → OpenAI-compatible at localhost"


# ---------------------------------------------------------- end to end --
def _seed_identities(ms_id="MS-001"):
    """Put an author's name and email into the abstract, as manuscripts often do."""
    c = sqlite3.connect(str(get_settings().db_path))
    name, email = c.execute("SELECT name, email FROM manuscript_authors WHERE manuscript_id=? ORDER BY position",
                            (ms_id,)).fetchone()
    email = email or "first.author@example.org"
    c.execute("UPDATE manuscript_authors SET email=? WHERE manuscript_id=? AND position=0", (email, ms_id))
    c.execute("UPDATE manuscripts SET abstract = abstract || ? WHERE id=?",
              (f" Contact {name} at {email} for the code.", ms_id))
    c.commit()
    c.close()
    return name, email


def run(env, overrides=None, rec=None, ai_consent="granted"):
    store = Store(get_settings().db_path)
    if ai_consent != "not_asked":  # these tests are about what is sent once the author agreed (see test_consent.py)
        consent.record(store, "MS-001", ai_consent, "test")
    rec = rec or Recorder()
    jm = JobManager(store, providers=[rec])
    rid = jm.create_run("MS-001", overrides or {})
    asyncio.run(jm.execute(rid))
    return store, rid, run_view(store, rid), rec


def test_abstract_only_sends_no_body_no_names_no_emails(env):
    name, email = _seed_identities()
    store, rid, v, rec = run(env)
    assert v["status"] == "awaiting_approval" and v["topics_provider"] == "groq"
    assert len(rec.payloads) == 2  # topic extraction + ranking reasons
    joined = "\n".join(rec.payloads)
    assert name not in joined and email not in joined and name.split()[-1] not in joined
    assert "for the code" in rec.payloads[0]  # the abstract itself is sent
    shortlist_names = [s["name"] for s in v["shortlist"]]
    assert shortlist_names and not any(n in rec.payloads[1] for n in shortlist_names)  # reviewers pseudonymised
    assert "Reviewer 1" in rec.payloads[1]
    top = v["shortlist"][0]
    assert top["reason"].startswith(top["name"])  # alias mapped back to the real name
    assert v["llm_disclosure"]["text"] == ("Sent to LLM: title + abstract + keywords + candidate papers (redacted) "
                                           "→ Groq")


def test_none_makes_no_call_and_the_run_completes(env):
    store, rid, v, rec = run(env, {"llm_privacy": {"data_sharing": "none"}})
    assert rec.payloads == [] and v["status"] == "awaiting_approval"
    assert v["topics_provider"] == "offline" and v["shortlist"]
    assert v["llm_disclosure"]["text"] == "No data sent (data sharing: none)"
    rows = store.query("SELECT details FROM audit_log WHERE action='llm_not_sent'")
    assert len(rows) == 2 and all(json.loads(r["details"])["run_id"] == rid for r in rows)


def test_audit_entries_hold_no_manuscript_text(env):
    name, email = _seed_identities()
    store, rid, v, rec = run(env)
    title, abstract = sqlite3.connect(str(get_settings().db_path)).execute(
        "SELECT title, abstract FROM manuscripts WHERE id='MS-001'").fetchone()
    rows = [json.loads(r["details"]) for r in store.query("SELECT details FROM audit_log WHERE action='llm_data_sent'")]
    assert len(rows) == 2
    for d in rows:
        assert set(d) >= {"provider", "model", "data_sharing", "fields", "chars", "redacted"}
        assert d["provider"] == "groq" and d["data_sharing"] == "abstract_only" and d["chars"] > 0
        blob = json.dumps(d)
        assert title not in blob and abstract[:40] not in blob and name not in blob and email not in blob


def test_redaction_off_sends_names(env):
    name, _ = _seed_identities()
    _, _, v, rec = run(env, {"llm_privacy": {"redact_identities": False}})
    assert name in rec.payloads[0]
    assert any(s["name"] in rec.payloads[1] for s in v["shortlist"])
    assert "(redacted)" not in v["llm_disclosure"]["text"]
