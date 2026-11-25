"""Author consent for external LLM use (ai_consent: granted | refused | not_asked).

Kept as an append-only history (manuscript_consent; triggers refuse UPDATE and DELETE): the current value is the
latest entry, "not_asked" when there is none. A withdrawal is a new "refused" entry, so it applies to future LLM
calls only and the past stays as it was. The LLM client reads the current value at every call (app/llm.py):
without "granted" nothing is sent to an external LLM. Consent can only narrow the journal's llm_privacy policy,
never widen it.
"""
from __future__ import annotations

import time

from app.db import Store

VALUES = ("granted", "refused", "not_asked")


def current(store: Store, manuscript_id: str) -> str:
    row = store.one("SELECT value FROM manuscript_consent WHERE manuscript_id=? ORDER BY id DESC LIMIT 1",
                    (manuscript_id,))
    return row["value"] if row else "not_asked"


def history(store: Store, manuscript_id: str) -> list[dict]:
    return store.query("SELECT value, recorded_by, note, recorded_at FROM manuscript_consent WHERE manuscript_id=? "
                       "ORDER BY id", (manuscript_id,))


def record(store: Store, manuscript_id: str, value: str, actor: str, note: str = "", now: float | None = None) -> dict:
    if value not in VALUES:
        raise ValueError(f"ai_consent must be one of {VALUES}")
    before = current(store, manuscript_id)
    store.execute("INSERT INTO manuscript_consent(manuscript_id, value, recorded_by, note, recorded_at) "
                  "VALUES (?,?,?,?,?)", (manuscript_id, value, actor, note.strip(), now or time.time()))
    store.audit(actor, "ai_consent_recorded", {"manuscript_id": manuscript_id, "from": before, "to": value,
                                               "note": note.strip()})
    return {"manuscript_id": manuscript_id, "from": before, "ai_consent": value}


def label(value: str) -> str:
    return {"granted": "given", "refused": "refused", "not_asked": "not given"}.get(value, value)
