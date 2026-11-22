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
    return LLMClient(tr, list(providers)), store


def run(c, agent="topic_extractor"):
    return asyncio.run(c.complete_json(agent, "sys", "user", ManuscriptTopics, lambda: FALLBACK))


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
