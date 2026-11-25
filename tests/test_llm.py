"""LLM layer: retries, repair, provider fallback, circuit breaker, offline fallback."""
import asyncio

import pytest

from app.config import get_settings
from app.db import Store
from app.llm import Completion, LLMClient, Provider, ProviderError
from app.observability import Tracer
from app.schemas import ManuscriptTopics

GOOD = '{"field": "ML", "topics": ["gnn"], "keywords": ["graph", "molecules"], "search_query": "graph molecules"}'
FALLBACK = ManuscriptTopics(field="fallback", topics=["x"], keywords=["a", "b"], search_query="abc")


class Scripted(Provider):
    def __init__(self, name, script):
        super().__init__()
        self.name, self.model, self.script, self.calls = name, f"{name}-model", list(script), 0

    async def complete(self, system, user, timeout):
        self.calls += 1
        step = self.script.pop(0) if self.script else self.script_last
        self.script_last = step
        if isinstance(step, Exception):
            raise step
        if step == "SLEEP":
            await asyncio.sleep(10)
        return Completion(text=step, input_tokens=100, output_tokens=20)


def client(env, *providers):
    store = Store(get_settings().db_path)
    tr = Tracer(store, "llm-test")
    return LLMClient(tr, list(providers), consent="granted"), store  # client mechanics; consent: test_consent.py


def run(c, agent="topic_extractor"):
    return asyncio.run(c.complete_json(agent, "sys", {"abstract": "user"}, ManuscriptTopics, lambda: FALLBACK))


def test_valid_json_first_try(env):
    p = Scripted("a", [GOOD])
    c, store = client(env, p)
    out, provider = run(c)
    assert provider == "a" and out.keywords == ["graph", "molecules"] and p.calls == 1
    row = store.one("SELECT * FROM llm_calls")
    assert row["ok"] == 1 and row["input_tokens"] == 100


def test_code_fenced_json_is_accepted(env):
    c, _ = client(env, Scripted("a", ["```json\n" + GOOD + "\n```"]))
    assert run(c)[1] == "a"


def test_malformed_output_gets_one_repair(env):
    p = Scripted("a", ["not json at all", GOOD])
    c, _ = client(env, p)
    out, provider = run(c)
    assert provider == "a" and p.calls == 2


def test_schema_invalid_twice_moves_to_next_provider(env):
    bad = '{"field": "ML", "topics": [], "keywords": ["x"], "search_query": "q"}'
    a, b = Scripted("a", [bad, bad]), Scripted("b", [GOOD])
    c, _ = client(env, a, b)
    assert run(c)[1] == "b" and a.calls == 2


def test_transient_errors_are_retried(env):
    p = Scripted("a", [ProviderError("429", transient=True), ProviderError("503", transient=True), GOOD])
    c, _ = client(env, p)
    assert run(c)[1] == "a" and p.calls == 3


def test_permanent_error_is_not_retried_and_opens_breaker(env):
    a = Scripted("a", [ProviderError("401", transient=False, auth=True)])
    b = Scripted("b", [GOOD, GOOD])
    c, _ = client(env, a, b)
    assert run(c)[1] == "b" and a.calls == 1
    assert run(c)[1] == "b" and a.calls == 1  # breaker: provider a skipped on the next call


def test_timeout_then_fallback_when_all_fail(env):
    a = Scripted("a", ["SLEEP", "SLEEP", "SLEEP"])
    b = Scripted("b", [ProviderError("500", transient=True)] * 5)
    c, store = client(env, a, b)
    out, provider = run(c)
    assert provider == "offline" and out == FALLBACK
    assert store.one("SELECT COUNT(*) n FROM events WHERE type='llm_fallback'")["n"] == 1
    assert store.one("SELECT COUNT(*) n FROM llm_calls WHERE ok=0")["n"] == 2


def test_no_providers_configured_uses_offline_silently(env):
    c, store = client(env)
    assert run(c)[1] == "offline"
    assert store.one("SELECT COUNT(*) n FROM events WHERE type='llm_fallback'")["n"] == 0


@pytest.mark.parametrize("text", ['{"reasons": {"A1": "fine", "ZZZ": "invented"}}'])
def test_ranker_ignores_unknown_ids(env, text):
    from app.schemas import RankerReasons
    out = RankerReasons.model_validate_json(text)
    assert "ZZZ" in out.reasons  # model keeps it, ranker only reads ids it ranked (see test_workflow)


def test_groq_endpoint_is_named_groq_and_priced(env, monkeypatch):
    """An OpenAI-compatible provider pointed at api.groq.com is reported as 'groq', with Groq's prices."""
    import app.llm as llm
    from app.llm import OpenAIProvider, provider_name
    from app.observability import estimate_cost

    assert provider_name("https://api.groq.com/openai/v1") == "groq"
    assert provider_name("https://api.openai.com/v1") == "openai"
    assert provider_name("http://localhost:11434/v1") == "openai"
    assert estimate_cost("openai/gpt-oss-120b", 1_000_000, 1_000_000) == 0.75
    assert estimate_cost("openai/gpt-oss-20b", 1_000_000, 1_000_000) == 0.375

    sent = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": GOOD}}],
                    "usage": {"prompt_tokens": 2_000, "completion_tokens": 500}}

    def fake_post(url, json, timeout, headers):
        sent["url"], sent["model"] = url, json["model"]
        return Resp()

    monkeypatch.setattr(llm.requests, "post", fake_post)
    p = OpenAIProvider("test-key", "openai/gpt-oss-120b", "https://api.groq.com/openai/v1")
    c, store = client(env, p)
    out, provider = run(c)
    assert provider == "groq" and sent["url"] == "https://api.groq.com/openai/v1/chat/completions"
    row = store.one("SELECT * FROM llm_calls")
    assert row["provider"] == "groq" and row["model"] == "openai/gpt-oss-120b"
    assert row["cost_usd"] == round(2_000 / 1e6 * 0.15 + 500 / 1e6 * 0.60, 8)


class _R:
    def __init__(self, status, headers=None):
        self.status_code, self.headers, self.text = status, headers or {}, ""

    def json(self):
        return {"choices": [{"message": {"content": GOOD}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def _groq(monkeypatch, keys, statuses):
    """An OpenAI-compatible provider with several keys; `statuses` maps key -> HTTP status it gets."""
    import app.llm as llm
    used = []

    def fake_post(url, json, timeout, headers):
        key = headers["Authorization"].removeprefix("Bearer ")
        used.append(key)
        return _R(statuses.get(key, 200))
    monkeypatch.setattr(llm.requests, "post", fake_post)
    monkeypatch.setattr(llm, "_RINGS", {})  # fresh rotation for each test
    return llm.OpenAIProvider(keys, "openai/gpt-oss-120b", "https://api.groq.com/openai/v1"), used


def test_parse_keys():
    from app.llm import parse_keys
    assert parse_keys("gsk_a, gsk_b;gsk_c  gsk_a") == ["gsk_a", "gsk_b", "gsk_c"]
    assert parse_keys("") == [] and parse_keys(" , ") == []


def test_two_keys_are_used_in_turn(env, monkeypatch):
    p, used = _groq(monkeypatch, "gsk_one,gsk_two", {})
    c, store = client(env, p)
    for _ in range(4):
        assert run(c)[1] == "groq"
    assert used == ["gsk_one", "gsk_two", "gsk_one", "gsk_two"]


def test_rotation_continues_across_runs(env, monkeypatch):
    """Each run builds its own client and provider; the cycle is shared, so run 2 starts on the next key."""
    import app.llm as llm
    p, used = _groq(monkeypatch, "gsk_one,gsk_two", {})
    run(client(env, p)[0])
    run(client(env, llm.OpenAIProvider("gsk_one,gsk_two", "openai/gpt-oss-120b",
                                       "https://api.groq.com/openai/v1"))[0])
    assert used == ["gsk_one", "gsk_two"]


def test_rate_limited_key_is_skipped_in_the_same_call_and_rested(env, monkeypatch):
    p, used = _groq(monkeypatch, "gsk_one,gsk_two", {"gsk_one": 429})
    c, store = client(env, p)
    assert run(c)[1] == "groq"
    assert used == ["gsk_one", "gsk_two"]  # first key limited -> second key, same call
    run(c)
    run(c)
    assert used[2:] == ["gsk_two", "gsk_two"]  # the limited key rests


def test_all_keys_rejected_opens_the_breaker_without_leaking_keys(env, monkeypatch):
    p, used = _groq(monkeypatch, "gsk_secret1,gsk_secret2", {"gsk_secret1": 401, "gsk_secret2": 401})
    c, store = client(env, p)
    out, provider = run(c)
    assert provider == "offline" and p.disabled_until > 0
    row = store.one("SELECT * FROM llm_calls WHERE ok=0")
    assert "key 1/2 rejected" in row["error"] and "key 2/2 rejected" in row["error"]
    assert "gsk_secret" not in row["error"]


def test_ranker_reason_with_a_gendered_pronoun_is_replaced(env):
    """Gender is unknown, so a model-written reason that guesses one never reaches an invitation email."""
    from app.agents import invitation_ranker
    from app.schemas import Candidate, ConflictReport, MatchedWork, Policy, RankerReasons, Verdict

    class Ctx:
        policy = Policy()

        class llm:
            @staticmethod
            async def complete_json(agent, system, fields, schema, fallback, identities=()):
                return RankerReasons(reasons={"A": "She wrote the key paper.", "B": "They wrote the key paper."}), "x"

    cands = {cid: Candidate(author_id=cid, name=f"Person {cid}", matched_works=[
        MatchedWork(work_id="W1", title="A paper", year=2024, score=0.5)]) for cid in "AB"}
    reps = {cid: ConflictReport(candidate_id=cid, candidate_name=f"Person {cid}", verdict=Verdict.CLEAR,
                                active_reviews=0, expertise=0.9 if cid == "A" else 0.8) for cid in "AB"}
    ranked, _ = asyncio.run(invitation_ranker.run(Ctx(), {"title": "T"}, cands, reps))
    by = {r.author_id: r.reason for r in ranked}
    assert by["B"] == "They wrote the key paper."
    assert by["A"].startswith("Strong topical match") and "She" not in by["A"]
