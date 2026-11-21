"""The .env loader in app/config.py."""
from app.config import ROOT, get_settings, load_dotenv


def test_dotenv_sets_values_but_never_overrides_real_env(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("\n".join([
        "# comment",
        "RG_TEST_PLAIN=plain",
        'RG_TEST_QUOTED="has # hash"',
        "RG_TEST_SQUOTED='single' # note",
        "export RG_TEST_EXPORT=yes",
        "RG_TEST_INLINE=value # trailing comment",
        "RG_TEST_EMPTY=",
        "RG_TEST_EXISTING=from-file",
        "not a pair",
    ]), encoding="utf-8")
    for k in ("RG_TEST_SQUOTED", "RG_TEST_PLAIN", "RG_TEST_QUOTED", "RG_TEST_EXPORT", "RG_TEST_INLINE", "RG_TEST_EMPTY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("RG_TEST_EXISTING", "from-env")
    applied = load_dotenv(f)
    for k in applied:
        monkeypatch.setenv(k, applied[k])  # registered so monkeypatch cleans them up
    assert applied == {"RG_TEST_PLAIN": "plain", "RG_TEST_QUOTED": "has # hash", "RG_TEST_EXPORT": "yes",
                       "RG_TEST_INLINE": "value", "RG_TEST_SQUOTED": "single"}
    import os
    assert os.environ["RG_TEST_EXISTING"] == "from-env" and "RG_TEST_EMPTY" not in os.environ


def test_dotenv_feeds_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("RG_TOOL_RETRIES", raising=False)
    (tmp_path / ".env").write_text("RG_TOOL_RETRIES=7\n", encoding="utf-8")
    applied = load_dotenv(tmp_path / ".env")
    monkeypatch.setenv("RG_TOOL_RETRIES", applied["RG_TOOL_RETRIES"])
    assert get_settings().tool_max_retries == 7


def test_missing_file_is_fine(tmp_path):
    assert load_dotenv(tmp_path / "nope.env") == {}


def test_example_file_has_no_secrets():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip().endswith("_API_KEY=") or line.lstrip().startswith("#") or not line.strip():
            continue
        assert "KEY" not in line.split("=")[0], f"example must not contain a key value: {line}"
