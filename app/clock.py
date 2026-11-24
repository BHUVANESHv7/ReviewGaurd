"""Injectable clock for the invitation follow-up: real time, plus an offset that only demo mode can move.

Tests pass `now` explicitly to app.followups; the demo (RG_DEMO_MODE=1) moves time forward with
POST /api/dev/clock so a 48-hour reply window can be shown in seconds. The offset is stored in the database, so
every request sees the same time. Outside demo mode the offset is always 0.
"""
from __future__ import annotations

import time

from app.db import Store


class DemoModeOff(RuntimeError):
    pass


class Clock:
    def __init__(self, store: Store, demo_mode: bool):
        self.store, self.demo_mode = store, demo_mode

    def offset(self) -> float:
        if not self.demo_mode:
            return 0.0
        row = self.store.one("SELECT offset_seconds FROM demo_clock WHERE id = 1")
        return float(row["offset_seconds"]) if row else 0.0

    def now(self) -> float:
        return time.time() + self.offset()

    def advance(self, hours: float) -> float:
        if not self.demo_mode:
            raise DemoModeOff("the clock can only be moved in demo mode (RG_DEMO_MODE=1)")
        self.store.execute("INSERT INTO demo_clock(id, offset_seconds) VALUES (1, ?) ON CONFLICT(id) DO UPDATE "
                           "SET offset_seconds = offset_seconds + excluded.offset_seconds", (hours * 3600,))
        return self.now()
