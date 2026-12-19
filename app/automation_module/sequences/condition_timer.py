# -*- coding: utf-8 -*-

"""Monotonic condition clock with explicit start, pause and stop ownership."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Dict


@dataclass
class ConditionTimer:
    """Track one admitted pressure condition without making stability claims."""

    clock: Callable[[], float] = time.monotonic
    duration_sec: float = 0.0
    state: str = "idle"
    _started_at: float = 0.0
    _elapsed_before_start: float = 0.0

    def configure(self, duration_sec: float) -> None:
        duration = float(duration_sec)
        if not (duration > 0.0 and duration < float("inf")):
            raise ValueError("condition duration must be finite and greater than zero")
        self.duration_sec = duration
        self.reset()

    def start(self, now: float | None = None) -> None:
        if self.duration_sec <= 0.0:
            raise RuntimeError("condition timer is not configured")
        if self.state == "running":
            return
        tick = self._tick(now)
        if self.state == "completed":
            return
        self._started_at = tick
        self.state = "running"

    def pause(self, now: float | None = None) -> None:
        if self.state != "running":
            return
        self._elapsed_before_start = self.elapsed(now)
        self._started_at = 0.0
        self.state = "paused"

    def stop(self) -> None:
        self.duration_sec = 0.0
        self.reset()

    def reset(self) -> None:
        self.state = "idle"
        self._started_at = 0.0
        self._elapsed_before_start = 0.0

    def elapsed(self, now: float | None = None) -> float:
        elapsed = self._elapsed_before_start
        if self.state == "running":
            elapsed += max(0.0, self._tick(now) - self._started_at)
        return min(max(0.0, elapsed), max(0.0, self.duration_sec))

    def advance(self, now: float | None = None) -> bool:
        if self.state != "running":
            return self.state == "completed"
        if self.elapsed(now) < self.duration_sec:
            return False
        self._elapsed_before_start = self.duration_sec
        self._started_at = 0.0
        self.state = "completed"
        return True

    def snapshot(self, now: float | None = None) -> Dict[str, float | str | bool]:
        elapsed = self.elapsed(now)
        return {
            "state": self.state,
            "duration_sec": float(self.duration_sec),
            "elapsed_sec": float(elapsed),
            "remaining_sec": max(0.0, float(self.duration_sec) - elapsed),
            "completed": self.state == "completed",
            "clock_domain": "monotonic",
        }

    def _tick(self, now: float | None) -> float:
        return float(self.clock() if now is None else now)
