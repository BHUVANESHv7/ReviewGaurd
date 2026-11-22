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
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Awaitable, Callable, TypeVar
from urllib.parse import urlparse

import requests
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.observability import Tracer, estimate_tokens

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

    def __init__(self) -> None:
        self.disabled_until = 0.0

    async def complete(self, system: str, user: str, timeout: float) -> Completion:  # pragma: no cover
        raise NotImplementedError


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

    def __init__(self, api_key: str, model: str):
        super().__init__()
        self.api_key, self.model = api_key, model

    async def complete(self, system: str, user: str, timeout: float) -> Completion:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}

        def _post() -> Completion:
            try:
                r = requests.post(url, params={"key": self.api_key}, json=body, timeout=timeout)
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

    def __init__(self, api_key: str, model: str, base_url: str):
        super().__init__()
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.name = provider_name(self.base_url)

    async def complete(self, system: str, user: str, timeout: float) -> Completion:
        body = {"model": self.model, "temperature": 0.2, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}

        def _post() -> Completion:
            try:
                r = requests.post(f"{self.base_url}/chat/completions", json=body, timeout=timeout,
                                  headers={"Authorization": f"Bearer {self.api_key}"})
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
    if settings.gemini_api_key:
        out.append(GeminiProvider(settings.gemini_api_key, settings.gemini_model))
    if settings.openai_api_key:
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
    def __init__(self, tracer: Tracer, providers: list[Provider] | None = None, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.tracer = tracer
        self.providers = default_providers(self.settings) if providers is None else providers

    async def complete_json(self, agent: str, system: str, user: str, schema: type[T],
                            fallback: Callable[[], T] | Callable[[], Awaitable[T]]) -> tuple[T, str]:
        """Returns (validated output, provider name used)."""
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
        # Every provider failed (or none configured): deterministic fallback keeps the workflow alive.
        t0 = time.perf_counter()
        result = fallback()
        if asyncio.iscoroutine(result):
            result = await result
        self.tracer.llm_call(agent, "offline", "offline-heuristic", estimate_tokens(system + user),
                             estimate_tokens(result.model_dump_json()), (time.perf_counter() - t0) * 1000, 1, True)
        if self.providers:
            self.tracer.emit("llm_fallback", agent, reason="all LLM providers failed; used deterministic fallback")
        return result, "offline"
