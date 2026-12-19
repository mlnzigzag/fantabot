"""Orologio reale e simulato (per la modalità replay e i test)."""
from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> int:
        """Istante corrente in secondi epoch (UTC)."""


class RealClock:
    def now(self) -> int:
        return int(time.time())


class SimClock:
    def __init__(self, start: int) -> None:
        self._now = int(start)

    def now(self) -> int:
        return self._now

    def advance(self, seconds: int) -> None:
        self._now += int(seconds)

    def set(self, ts: int) -> None:
        self._now = int(ts)
