"""Shared fixtures: every test session gets its own fresh copy of the sample DB."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Tests are offline and deterministic: never read the developer's .env (also inherited by servers we spawn).
os.environ["RG_ENV_FILE"] = str(ROOT / "tests" / "no-such.env")

from tests.fixtures.planted_data import build  # noqa: E402

_TEMPLATE: Path | None = None


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("tmpl") / "template.db"
    build(path)
    return path


@pytest.fixture
def env(tmp_path, template_db, monkeypatch):
    """Fresh DB + outbox per test; settings read these env vars."""
    db = tmp_path / "rg.db"
    shutil.copy(template_db, db)
    monkeypatch.setenv("RG_DB_PATH", str(db))
    monkeypatch.setenv("RG_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("RG_TOOL_TIMEOUT", "3")
    monkeypatch.setenv("RG_LLM_TIMEOUT", "2")
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "RG_FAULTS", "RG_CRASH_BEFORE"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


@pytest.fixture(scope="session")
def ground_truth() -> dict:
    return json.loads((ROOT / "tests" / "fixtures" / "ground_truth.json").read_text())
