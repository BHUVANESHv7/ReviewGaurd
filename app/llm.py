"""LLM access with structured output, retries, repair and provider fallback.

Provider chain (built from env): Gemini -> OpenAI-compatible -> offline heuristic.
  * Transient errors (timeout, 429, 5xx) -> bounded retries with backoff.
  * Permanent errors (400/401/403/404) -> no retry, move to next provider;
    auth failures also open a circuit breaker for that provider.
  * Malformed / schema-invalid JSON -> one repair attempt, then next provider.
  * All providers fail -> the agent's deterministic fallback runs, so the
    workflow still completes (the trace marks it as provider "offline").
Only `requests` is needed; any OpenAI-compatible server (Ollama, Groq, vLLM)
works via RG_OPENAI_BASE_URL.

Several API keys per provider (comma-separated in GEMINI_API_KEY / OPENAI_API_KEY) are used in turn: each call
starts with the next key in the cycle. A key that is rate limited (429) rests for its Retry-After time (default
RATE_LIMIT_REST_S) and a rejected key (401/403) for AUTH_REST_S; the same call then moves straight on to the
next key. The rotation is shared by every run in the process. Keys never appear in traces or errors, only
their position ("key 2/3").
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import threading
import time
from typing import Awaitable, Callable, TypeVar
from urllib.parse import urlparse

import requests
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.observability import Tracer, estimate_tokens
from app.privacy import Shared, prepare
from app.schemas import LlmPrivacy

T = TypeVar("T", bound=BaseModel)


class ProviderError(Exception):
    def __init__(self, message: str, transient: bool, auth: bool = False):
        super().__init__(message)
        self.transient, self.auth = transient, auth


class Completion(BaseModel):
    text: str
    input_tokens: int
    output_tokens: int


class Provider:
    name = "base"
    model = "none"
    endpoint = ""  # host the data goes to (shown to the editor and audited)

    def __init__(self) -> None:
        self.disabled_until = 0.0

    async def complete(self, system: str, user: str, timeout: float) -> Completion:  # pragma: no cover
        raise NotImplementedError


RATE_LIMIT_REST_S = 20.0
AUTH_REST_S = 300.0


def parse_keys(value: str) -> list[str]:
    """'k1, k2;k3' -> ['k1', 'k2', 'k3'] (commas, semicolons or whitespace; duplicates dropped, order kept)."""
    out: list[str] = []
    for k in re.split(r"[,;\s]+", value or ""):
        if k and k not in out:
            out.append(k)
    return out


class KeyRing:
    """Round-robin over API keys, with a rest period for keys that were rate limited or rejected."""

    def __init__(self, keys: list[str]):
        if not keys:
            raise ValueError("KeyRing needs at least one key")
        self.keys = list(keys)
        self._next = 0
        self._rest_until = [0.0] * len(keys)
        self._lock = threading.Lock()

    def order(self) -> list[int]:
        """Key positions to try for one call: the next in turn first, skipping resting keys."""
        with self._lock:
            start = self._next
            self._next = (start + 1) % len(self.keys)
            now = time.time()
            return [i for i in ((start + j) % len(self.keys) for j in range(len(self.keys)))
                    if self._rest_until[i] <= now]

    def rest(self, i: int, seconds: float) -> None:
        with self._lock:
            self._rest_until[i] = max(self._rest_until[i], time.time() + seconds)

    def label(self, i: int) -> str:
        return f"key {i + 1}/{len(self.keys)}"


_RINGS: dict[tuple[str, tuple[str, ...]], KeyRing] = {}
_RINGS_LOCK = threading.Lock()


def key_ring(endpoint: str, keys: list[str]) -> KeyRing:
    """One shared ring per endpoint and key list, so the cycle continues across runs."""
    with _RINGS_LOCK:
        return _RINGS.setdefault((endpoint, tuple(keys)), KeyRing(keys))


def _retry_after(resp: requests.Response) -> float:
    try:
        return max(1.0, float(resp.headers.get("retry-after", "")))
    except (TypeError, ValueError):
        return RATE_LIMIT_REST_S


def _cycle_keys(ring: KeyRing, provider: str, send: Callable[[str], requests.Response]) -> requests.Response:
    """Send with each available key in turn until one is not rate limited or rejected."""
    order = ring.order()
    if not order:
        raise ProviderError(f"{provider}: all {len(ring.keys)} keys are resting after rate limits", transient=True)
    errors, auth_only = [], True
    for i in order:
        r = send(ring.keys[i])
        if r.status_code == 429:
            ring.rest(i, _retry_after(r))
            errors.append(f"{ring.label(i)} rate limited")
            auth_only = False
            continue
        if r.status_code in (401, 403):
            ring.rest(i, AUTH_REST_S)
            errors.append(f"{ring.label(i)} rejected (HTTP {r.status_code})")
            continue
        return r
    raise ProviderError(f"{provider}: " + "; ".join(errors), transient=not auth_only, auth=auth_only)


def _raise_for(resp: requests.Response, provider: str) -> None:
    if resp.status_code < 400:
        return
    body = resp.text[:300]
    if resp.status_code in (408, 409, 429) or resp.status_code >= 500:
        raise ProviderError(f"{provider} HTTP {resp.status_code}: {body}", transient=True)
    raise ProviderError(f"{provider} HTTP {resp.status_code}: {body}", transient=False,
                        auth=resp.status_code in (401, 403))


class GeminiProvider(Provider):
    name = "gemini"
    endpoint = "generativelanguage.googleapis.com"

    def __init__(self, api_key: str | list[str], model: str):
        super().__init__()
        self.model = model
        self.ring = key_ring("gemini", parse_keys(api_key) if isinstance(api_key, str) else list(api_key))

    async def complete(self, system: str, user: str, timeout: float) -> Completion:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}

        def _post() -> Completion:
            try:
                r = _cycle_keys(self.ring, "gemini", lambda key: requests.post(
                    url, params={"key": key}, json=body, timeout=timeout))
            except requests.Timeout as e:
                raise ProviderError(f"gemini timeout: {e}", transient=True) from e
            except requests.RequestException as e:
                raise ProviderError(f"gemini network error: {e}", transient=True) from e
            _raise_for(r, "gemini")
            data = r.json()
            try:
                text = data["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError) as e:
                raise ProviderError(f"gemini unexpected response: {str(data)[:200]}", transient=True) from e
            usage = data.get("usageMetadata", {})
            return Completion(text=text, input_tokens=usage.get("promptTokenCount", estimate_tokens(system + user)),
                              output_tokens=usage.get("candidatesTokenCount", estimate_tokens(text)))

        return await asyncio.to_thread(_post)


def provider_name(base_url: str) -> str:
    """Name shown in traces and the cost report for an OpenAI-compatible endpoint."""
    host = (urlparse(base_url).hostname or "").lower()
    return "groq" if host == "api.groq.com" else "openai"


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, api_key: str | list[str], model: str, base_url: str):
        super().__init__()
        self.model, self.base_url = model, base_url.rstrip("/")
        self.name = provider_name(self.base_url)
        self.endpoint = urlparse(self.base_url).hostname or ""
        self.ring = key_ring(self.base_url, parse_keys(api_key) if isinstance(api_key, str) else list(api_key))

    async def complete(self, system: str, user: str, timeout: float) -> Completion:
        body = {"model": self.model, "temperature": 0.2, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}

        def _post() -> Completion:
            try:
                r = _cycle_keys(self.ring, self.name, lambda key: requests.post(
                    f"{self.base_url}/chat/completions", json=body, timeout=timeout,
                    headers={"Authorization": f"Bearer {key}"}))
            except requests.Timeout as e:
                raise ProviderError(f"{self.name} timeout: {e}", transient=True) from e
            except requests.RequestException as e:
                raise ProviderError(f"{self.name} network error: {e}", transient=True) from e
            _raise_for(r, self.name)
            data = r.json()
            text = data["choices"][0]["message"]["content"] or ""
            usage = data.get("usage", {})
            return Completion(text=text, input_tokens=usage.get("prompt_tokens", estimate_tokens(system + user)),
                              output_tokens=usage.get("completion_tokens", estimate_tokens(text)))

        return await asyncio.to_thread(_post)


def default_providers(settings: Settings) -> list[Provider]:
    out: list[Provider] = []
    if parse_keys(settings.gemini_api_key):
        out.append(GeminiProvider(settings.gemini_api_key, settings.gemini_model))
    if parse_keys(settings.openai_api_key):
        out.append(OpenAIProvider(settings.openai_api_key, settings.openai_model, settings.openai_base_url))
    return out


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json(text: str) -> dict:
    text = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)  # tolerate prose around the object
        if not m:
            raise
        return json.loads(m.group(0))


class LLMClient:
    """The only way the app talks to an LLM. Every call passes the data-sharing policy (policy.llm_privacy):
    agents hand over named fields, never raw text, and only what the policy allows is sent, redacted. Each send
    is audited (provider, model, policy level, field names, character count; never the content)."""

    def __init__(self, tracer: Tracer, providers: list[Provider] | None = None, settings: Settings | None = None,
                 privacy: LlmPrivacy | None = None, consent: Callable[[], str] | str = "not_asked"):
        self.settings = settings or get_settings()
        self.tracer = tracer
        self.providers = default_providers(self.settings) if providers is None else providers
        self.privacy = privacy or LlmPrivacy()
        # Author consent (app/consent.py), read at every call so a withdrawal applies to the next call.
        # The safe default: without "granted" nothing goes to an external LLM.
        self.consent = consent if callable(consent) else (lambda: consent)

    def _audit(self, action: str, **details) -> None:
        self.tracer.store.audit("system", action, {"run_id": self.tracer.run_id, **details})

    async def complete_json(self, agent: str, system: str, fields: dict[str, str], schema: type[T],
                            fallback: Callable[[], T] | Callable[[], Awaitable[T]],
                            identities: list[str] | tuple = ()) -> tuple[T, str]:
        """Returns (validated output, provider name used). `fields` are the named inputs the agent offers
        (title, abstract, keywords, candidates, ...); `identities` are strings to redact (author names, ...)."""
        if not isinstance(fields, dict):
            raise TypeError("complete_json takes named fields: raw text would bypass the data-sharing policy")
        shared = prepare(self.privacy.data_sharing, self.privacy.redact_identities, fields, list(identities))
        if shared is None:
            self._audit("llm_not_sent", agent=agent, data_sharing="none",
                        reason="policy llm_privacy.data_sharing is none: offline fallback used")
            self.tracer.emit("llm_skipped", agent, reason="data_sharing: none")
            return await self._fallback(agent, system, "", fallback, report=False)
        consent = self.consent()
        if consent != "granted" and self.providers:
            # Consent can only narrow llm_privacy, never widen it: checked after the policy, before any send.
            self._audit("llm_not_sent", agent=agent, data_sharing=shared.level, ai_consent=consent,
                        reason=f"author consent: {consent}: offline fallback used")
            self.tracer.emit("llm_skipped", agent, reason=f"author consent: {consent}")
            return await self._fallback(agent, system, "", fallback, report=False)
        user = shared.text
        schema_hint = json.dumps(schema.model_json_schema())[:3000]
        system_full = f"{system}\n\nReturn ONLY a JSON object matching this JSON Schema:\n{schema_hint}"
        for p in self.providers:
            if p.disabled_until > time.time():
                continue
            prompt, repaired, attempts, t0 = user, False, 0, time.perf_counter()
            last_err = ""
            in_tok = out_tok = 0
            while attempts < 1 + self.settings.llm_max_retries + 1:  # +1 slot for a repair attempt
                attempts += 1
                try:
                    comp = await asyncio.wait_for(p.complete(system_full, prompt, self.settings.llm_timeout_s),
                                                  timeout=self.settings.llm_timeout_s + 2)
                    in_tok += comp.input_tokens
                    out_tok += comp.output_tokens
                except (asyncio.TimeoutError, TimeoutError):
                    last_err = "timeout"
                    if attempts > self.settings.llm_max_retries:
                        break
                    await asyncio.sleep(min(4, 0.25 * 2 ** attempts) * (0.5 + random.random()))
                    continue
                except ProviderError as e:
                    last_err = str(e)[:300]
                    if e.auth:
                        p.disabled_until = time.time() + 300  # circuit breaker
                    if not e.transient or attempts > self.settings.llm_max_retries:
                        break
                    await asyncio.sleep(min(4, 0.25 * 2 ** attempts) * (0.5 + random.random()))
                    continue
                try:
                    out = schema.model_validate(parse_json(comp.text))
                    self.tracer.llm_call(agent, p.name, p.model, in_tok, out_tok,
                                         (time.perf_counter() - t0) * 1000, attempts, True)
                    self._audit_sent(agent, p, shared, attempts, True)
                    return out, p.name
                except (json.JSONDecodeError, ValidationError, ValueError) as e:
                    last_err = f"invalid output: {str(e)[:200]}"
                    if repaired:
                        break
                    repaired = True
                    prompt = (f"{user}\n\nYour previous reply was not valid for the schema "
                              f"({str(e)[:300]}). Reply again with ONLY the corrected JSON object.")
            self.tracer.llm_call(agent, p.name, p.model, in_tok, out_tok, (time.perf_counter() - t0) * 1000,
                                 attempts, False, last_err)
            self._audit_sent(agent, p, shared, attempts, False)
        return await self._fallback(agent, system, user, fallback, report=bool(self.providers))

    def _audit_sent(self, agent: str, p: Provider, shared: Shared, attempts: int, ok: bool) -> None:
        self._audit("llm_data_sent", agent=agent, provider=p.name, model=p.model, endpoint=p.endpoint,
                    data_sharing=shared.level, redacted=shared.redacted, fields=shared.fields,
                    fields_withheld=shared.dropped, chars=shared.chars, attempts=attempts, ok=ok)

    async def _fallback(self, agent: str, system: str, user: str, fallback, report: bool) -> tuple:
        """Every provider failed, none is configured, or the policy forbids sending: the deterministic fallback
        keeps the workflow alive."""
        t0 = time.perf_counter()
        result = fallback()
        if asyncio.iscoroutine(result):
            result = await result
        self.tracer.llm_call(agent, "offline", "offline-heuristic", estimate_tokens(system + user),
                             estimate_tokens(result.model_dump_json()), (time.perf_counter() - t0) * 1000, 1, True)
        if report:
            self.tracer.emit("llm_fallback", agent, reason="all LLM providers failed; used deterministic fallback")
        return result, "offline"
