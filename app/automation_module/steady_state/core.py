# -*- coding: utf-8 -*-
"""Shared contract for steady-state detector cartridges."""

from __future__ import annotations

import time
from collections import deque


CARTRIDGE_LEGACY_CV_DRIFT = "legacy_cv_drift"
CARTRIDGE_WINDOW_STREAK_CORE = "window_streak_core"
CARTRIDGE_stability_CANDIDATE_ALIAS = "stability_candidate"


PROFILE_LEGACY_CV_DRIFT = CARTRIDGE_LEGACY_CV_DRIFT
PROFILE_stability_CANDIDATE = CARTRIDGE_stability_CANDIDATE_ALIAS


class BaseSteadyStateCartridge:
    """
    Minimal runtime contract for a steady-state detector cartridge.

    Runtime code depends only on this small surface: reset, update, current
    decision flags, timeout metadata, and stats for UI / debugging.
    """

    def __init__(
        self,
        *,
        name: str,
        version: str = "default",
        status: str = "experimental",
        window_size: int = 30,
        dead_time_sec: float = 30.0,
        timeout_sec: float = 300.0,
        required_buffer_len: int | None = None,
    ):
        self.name = str(name or "").strip().lower()
        self.cartridge_name = self.name
        self.profile_name = self.name  # Compatibility for old report scripts.
        self.version = str(version or "default")
        self.status = str(status or "")
        self.profile_status = self.status
        self.window_size = int(window_size)
        self.half_window = max(1, self.window_size // 2)
        self.dead_time_sec = float(dead_time_sec)
        self.timeout_sec = float(timeout_sec)
        self.required_buffer_len = int(required_buffer_len or self.window_size)
        self.dia_buffer = deque(maxlen=self.required_buffer_len)
        self.time_buffer = deque(maxlen=self.required_buffer_len)
        self.start_time = None
        self.is_steady = False
        self.is_timeout = False
        self.current_stats = {}
        self.reset()

    @property
    def capabilities(self) -> dict:
        return {
            "steady_state_detection": True,
            "runtime_update": True,
            "stats": True,
        }

    def reset(self):
        self.dia_buffer.clear()
        self.time_buffer.clear()
        # The caller owns the clock domain. Live events use monotonic time while
        # offline replay uses video-relative time, so reset cannot choose one.
        self.start_time = None
        self.is_steady = False
        self.is_timeout = False
        self.current_stats = self._empty_stats()

    def tick(self, current_time=None):
        """Advance wait/timeout state without inventing a droplet measurement."""
        now = time.monotonic() if current_time is None else float(current_time)
        if self.start_time is None:
            self.start_time = now
        elapsed_time = max(0.0, now - float(self.start_time))
        if elapsed_time > self.timeout_sec:
            self.is_timeout = True
        return self.is_timeout

    def update(self, dia_um, current_time=None):
        now = (
            time.monotonic() if current_time is None else float(current_time)
        )

        if self.tick(now):
            return False
        start_time = self.start_time
        if start_time is None:
            raise RuntimeError("steady-state clock did not initialize")
        elapsed_time = now - start_time
        if elapsed_time < self.dead_time_sec:
            return False

        self.dia_buffer.append(float(dia_um))
        self.time_buffer.append(now)
        if len(self.dia_buffer) < self.required_buffer_len:
            return False

        self.is_steady = bool(self._check_stability())
        return self.is_steady

    def get_stats(self):
        return dict(self.current_stats)

    def _check_stability(self) -> bool:
        raise NotImplementedError

    def _empty_stats(self) -> dict:
        return {
            "cartridge_name": self.name,
            "cartridge_version": self.version,
            "cartridge_status": self.status,
            "profile_name": self.profile_name,
            "profile_status": self.profile_status,
            "mean_dia": 0.0,
            "std_dia": 0.0,
            "cv_dia": 0.0,
            "drift_rate": 0.0,
            "freq_hz": 0.0,
        }
