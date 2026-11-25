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


# Test accounts (test-only passwords). Reviewer accounts are created per test, linked to a planted author.
TEST_USERS = {
    "editor": {"username": "editor@test", "password": "editor-pass-1", "role": "editor", "name": "Test Editor"},
    "senior": {"username": "chief@test", "password": "chief-pass-1", "role": "editor", "name": "Test Chief",
               "is_senior": True},
}


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    from app.auth import create_user
    from app.db import Store
    path = tmp_path_factory.mktemp("tmpl") / "template.db"
    build(path)
    store = Store(path)
    for u in TEST_USERS.values():
        create_user(store, u["username"], u["password"], u["role"], u["name"], is_senior=u.get("is_senior", False))
    store.close()
    return path


def login_session(base: str, who: str = "editor", username: str | None = None, password: str | None = None):
    """A requests.Session signed in to the test server as one of TEST_USERS (or given credentials)."""
    import requests
    s = requests.Session()
    u = TEST_USERS.get(who, {})
    r = s.post(base + "/api/auth/login", json={"username": username or u["username"],
                                               "password": password or u["password"]})
    assert r.status_code == 200, r.text
    return s


@pytest.fixture
def env(tmp_path, template_db, monkeypatch):
    """Fresh DB + outbox per test; settings read these env vars."""
    db = tmp_path / "rg.db"
    shutil.copy(template_db, db)
    monkeypatch.setenv("RG_DB_PATH", str(db))
    # never let a test rewrite the real config/policy.yaml (PUT /api/policy writes the file)
    shutil.copy(ROOT / "config" / "policy.yaml", tmp_path / "policy.yaml")
    monkeypatch.setenv("RG_POLICY_PATH", str(tmp_path / "policy.yaml"))
    monkeypatch.setenv("RG_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("RG_TOOL_TIMEOUT", "3")
    monkeypatch.setenv("RG_LLM_TIMEOUT", "2")
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "RG_FAULTS", "RG_CRASH_BEFORE"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


@pytest.fixture(scope="session")
def ground_truth() -> dict:
    return json.loads((ROOT / "tests" / "fixtures" / "ground_truth.json").read_text())
