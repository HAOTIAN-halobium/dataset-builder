# -*- coding: utf-8 -*-

"""Always-on pressure-condition timing without owning pump commands."""

from __future__ import annotations

import time
import math
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class PressureConditionClock:
    """Separate command latency from the scientific dwell after pressure readiness."""

    tolerance_mbar: float = 4.0
    required_consecutive_samples: int = 10
    clock: Callable[[], float] = time.monotonic
    target_oil_mbar: float = 0.0
    target_water_mbar: float = 0.0
    state: str = "idle"
    source: str = ""
    command_started_at: float | None = None
    pressure_ready_at: float | None = None
    last_sample_token: object | None = None
    consecutive_in_range_samples: int = 0
    channel_targets: dict[str, float] = field(default_factory=dict)
    channel_actual: dict[str, float | None] = field(default_factory=dict)
    _last_in_range: bool = field(default=False, init=False)
    interrupted_at: float | None = None

    def invalidate(self, reason: str, now: float | None = None) -> None:
        self.interrupted_at = self.clock() if now is None else float(now)
        self.state = 'interrupted'
        self.source = reason
        self.pressure_ready_at = None
        self._last_in_range = False
        self.consecutive_in_range_samples = 0

    def arm(
        self,
        oil_mbar: float,
        water_mbar: float,
        *,
        sample_token: object | None = None,
        source: str = "",
        now: float | None = None,
    ) -> None:
        self.channel_targets.clear()
        self.interrupted_at = None
        self.target_oil_mbar = float(oil_mbar)
        self.target_water_mbar = float(water_mbar)
        self.command_started_at = self.clock() if now is None else float(now)
        self.pressure_ready_at = None
        self.last_sample_token = sample_token
        self.consecutive_in_range_samples = 0
        self._last_in_range = False
        self.state = "converging"
        self.source = str(source or "pressure_command")

    def observe(
        self,
        real_oil_mbar: float,
        real_water_mbar: float,
        *,
        sample_token: object | None = None,
        now: float | None = None,
    ) -> bool:
        if self.command_started_at is None:
            return False
        if sample_token is not None:
            if sample_token == self.last_sample_token:
                return self.pressure_ready_at is not None
            self.last_sample_token = sample_token
        current = self.clock() if now is None else float(now)
        self._last_in_range = self.in_range(real_oil_mbar, real_water_mbar)
        self.consecutive_in_range_samples = (
            self.consecutive_in_range_samples + 1 if self._last_in_range else 0
        )
        if (
            self.pressure_ready_at is None
            and self.consecutive_in_range_samples >= max(1, int(self.required_consecutive_samples))
        ):
            self.pressure_ready_at = current
            self.state = "ready"
        elif self.pressure_ready_at is not None:
            self.state = "ready" if self._last_in_range else "ready_drift"
        return self.pressure_ready_at is not None

    def in_range(self, real_oil_mbar: float, real_water_mbar: float) -> bool:
        tolerance = max(0.0, float(self.tolerance_mbar))
        if self.channel_targets:
            for channel, target in self.channel_targets.items():
                actual = self.channel_actual.get(channel)
                if actual is None or not math.isfinite(actual) or abs(actual - target) > tolerance:
                    return False
            return True
        return bool(
            abs(float(real_oil_mbar) - self.target_oil_mbar) <= tolerance
            and abs(float(real_water_mbar) - self.target_water_mbar) <= tolerance
        )

    def snapshot(self, now: float | None = None) -> dict[str, object]:
        current = self.clock() if now is None else float(now)
        if self.interrupted_at is not None:
            current = self.interrupted_at
        command_elapsed = (
            0.0
            if self.command_started_at is None
            else max(0.0, current - self.command_started_at)
        )
        ready_elapsed = (
            0.0
            if self.pressure_ready_at is None
            else max(0.0, current - self.pressure_ready_at)
        )
        convergence_sec = (
            None
            if self.command_started_at is None or self.pressure_ready_at is None
            else max(0.0, self.pressure_ready_at - self.command_started_at)
        )
        return {
            "state": self.state,
            "source": self.source,
            "target_oil_mbar": self.target_oil_mbar,
            "target_water_mbar": self.target_water_mbar,
            "command_elapsed_sec": command_elapsed,
            "ready_elapsed_sec": ready_elapsed,
            "pressure_convergence_sec": convergence_sec,
            "pressure_ready": self.pressure_ready_at is not None,
            "currently_in_range": bool(self._last_in_range),
            "fresh_samples": int(self.consecutive_in_range_samples),
            "required_fresh_samples": max(1, int(self.required_consecutive_samples)),
            "tolerance_mbar": float(self.tolerance_mbar),
            "clock_domain": "monotonic",
            **({"channel_targets_mbar": dict(self.channel_targets), "channel_actual_mbar": dict(self.channel_actual)} if self.channel_targets else {}),
        }

    def arm_channels(self, targets, **kwargs):
        if not targets or not all(math.isfinite(float(v)) for v in targets.values()):
            raise ValueError('Complete finite channel targets are required')
        self.arm(0.0, 0.0, **kwargs)
        self.channel_targets = {str(k): float(v) for k, v in targets.items()}
        self.channel_actual = {}

    def observe_channels(self, actual, **kwargs):
        self.channel_actual = dict(actual)
        return self.observe(0.0, 0.0, **kwargs)
