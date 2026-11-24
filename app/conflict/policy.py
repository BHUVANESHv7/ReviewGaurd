"""Load the journal policy from YAML and apply per-run overrides (validated)."""
from __future__ import annotations

from pathlib import Path

import yaml

from app.schemas import Policy


def _merge(base: dict, over: dict) -> dict:
    """Overrides replace values; a nested section (e.g. competitor_check) is merged key by key."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_policy(path: Path, overrides: dict | None = None) -> Policy:
    data = yaml.safe_load(Path(path).read_text()) if Path(path).exists() else {}
    data = _merge(data or {}, overrides or {})
    return Policy.model_validate(data)
