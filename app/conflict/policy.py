"""Load the journal policy from YAML and apply per-run overrides (validated)."""
from __future__ import annotations

from pathlib import Path

import yaml

from app.schemas import Policy


def load_policy(path: Path, overrides: dict | None = None) -> Policy:
    data = yaml.safe_load(Path(path).read_text()) if Path(path).exists() else {}
    data = {**(data or {}), **(overrides or {})}
    return Policy.model_validate(data)
