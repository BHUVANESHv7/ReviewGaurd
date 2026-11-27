"""Central settings, read from environment variables with safe defaults.

Values can also live in a `.env` file at the project root (see `.env.example`). The file is loaded once,
on import, and never overrides a variable that is already set in the real environment.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | str | None = None) -> dict[str, str]:
    """Minimal .env reader (KEY=VALUE lines, # comments, optional quotes, optional `export `).

    Existing environment variables win; empty values are skipped so defaults still apply.
    Returns the variables it set.
    """
    p = Path(path) if path else Path(os.environ.get("RG_ENV_FILE", ROOT / ".env"))
    if not p.is_file():
        return {}
    applied: dict[str, str] = {}
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        q = value[:1]
        if q in ("'", '"') and q in value[1:]:
            value = value[1:value.index(q, 1)]  # quoted: keep everything inside, drop anything after
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()  # inline comment after an unquoted value
        if not key or not value or key in os.environ:
            continue
        os.environ[key] = value
        applied[key] = value
    return applied


load_dotenv()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    db_path: Path = field(default_factory=lambda: Path(_env("RG_DB_PATH", str(ROOT / "data" / "reviewguard.db"))))
    policy_path: Path = field(default_factory=lambda: Path(_env("RG_POLICY_PATH", str(ROOT / "config" / "policy.yaml"))))
    outbox_dir: Path = field(default_factory=lambda: Path(_env("RG_OUTBOX_DIR", str(ROOT / "data" / "outbox"))))

    # LLM providers (tried in this order; the offline heuristic is always last)
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: _env("RG_GEMINI_MODEL", "gemini-2.5-flash"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY", ""))
    openai_model: str = field(default_factory=lambda: _env("RG_OPENAI_MODEL", "gpt-4o-mini"))
    openai_base_url: str = field(default_factory=lambda: _env("RG_OPENAI_BASE_URL", "https://api.openai.com/v1"))
    llm_timeout_s: float = field(default_factory=lambda: float(_env("RG_LLM_TIMEOUT", "30")))
    llm_max_retries: int = field(default_factory=lambda: int(_env("RG_LLM_RETRIES", "2")))

    # MCP tool calls
    tool_timeout_s: float = field(default_factory=lambda: float(_env("RG_TOOL_TIMEOUT", "5")))
    tool_max_retries: int = field(default_factory=lambda: int(_env("RG_TOOL_RETRIES", "3")))
    # Tools that use the expertise index: the first call in a server builds it (scikit-learn import + indexing
    # every paper, ~7 s on 5,000 authors), which a lookup-sized timeout cuts off on a slow or busy machine.
    index_timeout_s: float = field(default_factory=lambda: float(_env("RG_INDEX_TIMEOUT", "60")))
    tool_rate_per_s: float = field(default_factory=lambda: float(_env("RG_TOOL_RATE", "200")))

    # Workflow limits
    max_steps: int = field(default_factory=lambda: int(_env("RG_MAX_STEPS", "30")))
    max_run_seconds: float = field(default_factory=lambda: float(_env("RG_MAX_RUN_SECONDS", "300")))
    max_concurrent_runs: int = field(default_factory=lambda: int(_env("RG_MAX_CONCURRENT_RUNS", "2")))

    # Demo mode: enables /api/dev/* (move the clock forward, simulate reviewer answers). Never on in production.
    demo_mode: bool = field(default_factory=lambda: _env("RG_DEMO_MODE", "0") == "1")
    # Session cookie: set RG_COOKIE_SECURE=1 when served over HTTPS (the cookie is then sent over HTTPS only).
    cookie_secure: bool = field(default_factory=lambda: _env("RG_COOKIE_SECURE", "0") == "1")


def get_settings() -> Settings:
    """Re-read env each call so tests can override settings per test."""
    return Settings()
