"""Bounded, monotonic and low-overhead runtime observability primitives.

Detailed stage distributions are opt-in.  Cheap heartbeats, persistent counters
and rate meters are separate so health evidence does not disappear when detailed
profiling is disabled.
"""

from __future__ import annotations

import gc
import math
import os
import threading
import time
import tracemalloc
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from runtime_module.clock_contract import CLOCK_MONOTONIC

Clock = Callable[[], float]


def _finite_nonnegative(value: float, field_name: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{field_name} must be finite and non-negative")
    return number


def _linear_percentile(sorted_values: list[float], quantile: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * float(quantile)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    fraction = position - lower
    return sorted_values[lower] + (
        sorted_values[upper] - sorted_values[lower]
    ) * fraction


class BoundedDistribution:
    """Trailing sampled distribution plus all-time count/min/max.

    Percentiles describe only the bounded trailing sample, never the full
    process lifetime.  Count and historical extrema include every recorded
    value even when sampling is configured.
    """

    def __init__(
        self,
        name: str,
        *,
        enabled: bool,
        sample_capacity: int = 512,
        sample_every: int = 1,
    ) -> None:
        if int(sample_capacity) < 1:
            raise ValueError("sample_capacity must be at least 1")
        if int(sample_every) < 1:
            raise ValueError("sample_every must be at least 1")
        self.name = str(name)
        self.enabled = bool(enabled)
        self.sample_capacity = int(sample_capacity)
        self.sample_every = int(sample_every)
        self._samples: deque[float] = deque(maxlen=self.sample_capacity)
        self._lock = threading.Lock()
        self._count = 0
        self._historical_min: float | None = None
        self._historical_max: float | None = None
        self._last: float | None = None

    def record(self, value: float) -> None:
        if not self.enabled:
            return
        number = _finite_nonnegative(value, self.name)
        with self._lock:
            self._count += 1
            self._last = number
            self._historical_min = (
                number
                if self._historical_min is None
                else min(self._historical_min, number)
            )
            self._historical_max = (
                number
                if self._historical_max is None
                else max(self._historical_max, number)
            )
            if (self._count - 1) % self.sample_every == 0:
                self._samples.append(number)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            samples = sorted(self._samples)
            return {
                "name": self.name,
                "enabled": self.enabled,
                "clock_domain": CLOCK_MONOTONIC,
                "count": self._count,
                "last": self._last,
                "historical_min": self._historical_min,
                "historical_max": self._historical_max,
                "sample_count": len(samples),
                "sample_capacity": self.sample_capacity,
                "sample_every": self.sample_every,
                "sample_scope": "bounded_trailing_sample",
                "percentile_method": "linear_interpolation",
                "sample_min": samples[0] if samples else None,
                "sample_max": samples[-1] if samples else None,
                "p50": _linear_percentile(samples, 0.50),
                "p95": _linear_percentile(samples, 0.95),
                "p99": _linear_percentile(samples, 0.99),
            }


class StageMetrics:
    """Fixed-name detailed distributions with no dynamic hot-path allocation."""

    def __init__(
        self,
        names: Iterable[str],
        *,
        enabled: bool,
        sample_capacity: int = 512,
        sample_every: int = 1,
    ) -> None:
        self.enabled = bool(enabled)
        self._metrics = {
            str(name): BoundedDistribution(
                str(name),
                enabled=self.enabled,
                sample_capacity=sample_capacity,
                sample_every=sample_every,
            )
            for name in tuple(names)
        }

    def record(self, name: str, duration_ms: float) -> None:
        metric = self._metrics.get(str(name))
        if metric is None:
            raise KeyError(f"unknown observability metric: {name}")
        metric.record(duration_ms)

    def snapshot(self) -> dict[str, Any]:
        return {
            "detailed_enabled": self.enabled,
            "metrics": {
                name: metric.snapshot() for name, metric in self._metrics.items()
            },
        }


class MonotonicHeartbeat:
    """Cheap liveness/stall evidence independent of frame or display progress."""

    def __init__(
        self,
        name: str,
        *,
        stall_threshold_sec: float,
        sample_capacity: int = 256,
        sample_every: int = 16,
        clock: Clock = time.monotonic,
    ) -> None:
        self.name = str(name)
        self.stall_threshold_sec = _finite_nonnegative(
            stall_threshold_sec, "stall_threshold_sec"
        )
        if self.stall_threshold_sec <= 0.0:
            raise ValueError("stall_threshold_sec must be positive")
        if int(sample_capacity) < 1 or int(sample_every) < 1:
            raise ValueError("heartbeat sampling bounds must be positive")
        self.sample_capacity = int(sample_capacity)
        self.sample_every = int(sample_every)
        self._clock = clock
        self._lock = threading.Lock()
        self._samples: deque[float] = deque(maxlen=self.sample_capacity)
        self._beat_count = 0
        self._interval_count = 0
        self._last_beat: float | None = None
        self._last_interval_sec: float | None = None
        self._min_interval_sec: float | None = None
        self._max_interval_sec: float | None = None
        self._stall_count = 0

    def beat(self, now: float | None = None) -> float | None:
        current = float(self._clock() if now is None else now)
        if not math.isfinite(current):
            raise ValueError("heartbeat time must be finite")
        with self._lock:
            self._beat_count += 1
            interval = None
            if self._last_beat is not None:
                interval = current - self._last_beat
                if interval < 0.0:
                    raise ValueError("heartbeat clock moved backwards")
                self._interval_count += 1
                self._last_interval_sec = interval
                self._min_interval_sec = (
                    interval
                    if self._min_interval_sec is None
                    else min(self._min_interval_sec, interval)
                )
                self._max_interval_sec = (
                    interval
                    if self._max_interval_sec is None
                    else max(self._max_interval_sec, interval)
                )
                if interval > self.stall_threshold_sec:
                    self._stall_count += 1
                if (self._interval_count - 1) % self.sample_every == 0:
                    self._samples.append(interval)
            self._last_beat = current
            return interval

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        current = float(self._clock() if now is None else now)
        with self._lock:
            samples = sorted(self._samples)
            age = (
                None
                if self._last_beat is None
                else max(0.0, current - self._last_beat)
            )
            return {
                "name": self.name,
                "clock_domain": CLOCK_MONOTONIC,
                "beat_count": self._beat_count,
                "interval_count": self._interval_count,
                "last_beat_monotonic": self._last_beat,
                "last_beat_age_sec": age,
                "last_interval_sec": self._last_interval_sec,
                "min_interval_sec": self._min_interval_sec,
                "max_interval_sec": self._max_interval_sec,
                "stall_threshold_sec": self.stall_threshold_sec,
                "stall_count": self._stall_count,
                "sample_count": len(samples),
                "sample_capacity": self.sample_capacity,
                "sample_every": self.sample_every,
                "sample_scope": "bounded_trailing_sample",
                "p50_interval_sec": _linear_percentile(samples, 0.50),
                "p95_interval_sec": _linear_percentile(samples, 0.95),
                "p99_interval_sec": _linear_percentile(samples, 0.99),
            }


class WindowedRateMeter:
    """Elapsed-time-correct event rate; no assumption that a window is 1 second."""

    def __init__(
        self,
        name: str,
        *,
        window_sec: float = 1.0,
        clock: Clock = time.monotonic,
    ) -> None:
        self.name = str(name)
        self.window_sec = _finite_nonnegative(window_sec, "window_sec")
        if self.window_sec <= 0.0:
            raise ValueError("window_sec must be positive")
        self._clock = clock
        self._lock = threading.Lock()
        self._window_start: float | None = None
        self._window_count = 0
        self._total_count = 0
        self._current_rate_hz = 0.0
        self._last_rate_update: float | None = None
        self._last_window_elapsed_sec: float | None = None
        self._last_event: float | None = None

    def mark(self, now: float | None = None) -> float:
        current = float(self._clock() if now is None else now)
        if not math.isfinite(current):
            raise ValueError("rate time must be finite")
        with self._lock:
            if self._window_start is not None and current < self._window_start:
                raise ValueError("rate clock moved backwards")
            self._total_count += 1
            self._last_event = current
            if self._window_start is None:
                self._window_start = current
                return self._current_rate_hz
            # The first event anchors the interval.  Counting it again in the
            # numerator would overstate a periodic stream by one event/window
            # (for example, six timestamps spanning five 0.2 s intervals).
            self._window_count += 1
            elapsed = current - self._window_start
            if elapsed >= self.window_sec:
                self._current_rate_hz = self._window_count / elapsed
                self._last_window_elapsed_sec = elapsed
                self._last_rate_update = current
                self._window_start = current
                self._window_count = 0
            return self._effective_rate_locked(current)

    def current_rate(self, now: float | None = None) -> float:
        current = float(self._clock() if now is None else now)
        if not math.isfinite(current):
            raise ValueError("rate time must be finite")
        with self._lock:
            return self._effective_rate_locked(current)

    def _effective_rate_locked(self, current: float) -> float:
        if self._last_event is None:
            return 0.0
        age = current - self._last_event
        if age < 0.0:
            raise ValueError("rate clock moved backwards")
        if age > self.window_sec:
            return 0.0
        return self._current_rate_hz

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        current = float(self._clock() if now is None else now)
        if not math.isfinite(current):
            raise ValueError("rate time must be finite")
        with self._lock:
            rate = self._effective_rate_locked(current)
            return {
                "name": self.name,
                "clock_domain": CLOCK_MONOTONIC,
                "rate_hz": rate,
                "total_count": self._total_count,
                "open_window_count": self._window_count,
                "open_window_sample_kind": "inter_event_intervals",
                "window_sec": self.window_sec,
                "last_window_elapsed_sec": self._last_window_elapsed_sec,
                "last_rate_update_monotonic": self._last_rate_update,
                "last_event_monotonic": self._last_event,
                "last_event_age_sec": (
                    None if self._last_event is None else current - self._last_event
                ),
                "stale_after_sec": self.window_sec,
                "last_rate_update_age_sec": (
                    None
                    if self._last_rate_update is None
                    else max(0.0, current - self._last_rate_update)
                ),
            }


class MainLoopObservability:
    """Main-loop heartbeat, consumed-frame rate and optional UI stage timing."""

    STAGE_NAMES = (
        "event_pump_ms",
        "ui_compose_ms",
        "highgui_present_ms",
        "highgui_event_wait_ms",
        "presentation_interval_ms",
        "displayed_frame_age_ms",
    )

    def __init__(
        self,
        *,
        detailed_enabled: bool,
        sample_capacity: int,
        sample_every: int,
        heartbeat_stall_threshold_sec: float,
        clock: Clock = time.monotonic,
    ) -> None:
        self.detailed_enabled = bool(detailed_enabled)
        self._clock = clock
        self.heartbeat = MonotonicHeartbeat(
            "main_loop",
            stall_threshold_sec=heartbeat_stall_threshold_sec,
            clock=clock,
        )
        self.consumed_rate = WindowedRateMeter(
            "main_consumed_new_frame_rate",
            clock=clock,
        )
        self.stages = StageMetrics(
            self.STAGE_NAMES,
            enabled=self.detailed_enabled,
            sample_capacity=sample_capacity,
            sample_every=sample_every,
        )
        self._last_presentation_monotonic: float | None = None

    def mark_loop(self, now: float | None = None) -> None:
        self.heartbeat.beat(now)

    def mark_consumed_frame(self, now: float | None = None) -> float:
        return self.consumed_rate.mark(now)

    def current_consumed_rate(self, now: float | None = None) -> float:
        return self.consumed_rate.current_rate(now)

    def record_stage(self, name: str, duration_ms: float) -> None:
        self.stages.record(name, duration_ms)

    def mark_presentation(
        self,
        *,
        displayed_frame_timestamp: float | None,
        now: float | None = None,
    ) -> None:
        if not self.detailed_enabled:
            return
        current = float(self._clock() if now is None else now)
        if self._last_presentation_monotonic is not None:
            self.stages.record(
                "presentation_interval_ms",
                max(0.0, current - self._last_presentation_monotonic) * 1000.0,
            )
        self._last_presentation_monotonic = current
        if displayed_frame_timestamp is not None:
            age = current - float(displayed_frame_timestamp)
            if math.isfinite(age) and age >= 0.0:
                self.stages.record("displayed_frame_age_ms", age * 1000.0)

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        return {
            "clock_domain": CLOCK_MONOTONIC,
            "metric_contract": "runtime_phase_a_v1",
            "heartbeat": self.heartbeat.snapshot(now),
            "consumed_new_frame_rate": self.consumed_rate.snapshot(now),
            "stages": self.stages.snapshot(),
            "context": process_context_snapshot(),
        }


class GcPauseObserver:
    """Optional, removable GC callback with bounded pause distributions."""

    def __init__(
        self,
        *,
        enabled: bool,
        sample_capacity: int = 256,
        sample_every: int = 1,
        clock: Clock = time.monotonic,
    ) -> None:
        self.enabled = bool(enabled)
        self._clock = clock
        self._metrics = StageMetrics(
            ("gc_pause_ms",),
            enabled=self.enabled,
            sample_capacity=sample_capacity,
            sample_every=sample_every,
        )
        self._lock = threading.Lock()
        self._starts: dict[int, list[float]] = {0: [], 1: [], 2: []}
        self._generation_counts = {0: 0, 1: 0, 2: 0}
        self._registered = False
        self._callback_ref = self._callback

    def start(self) -> None:
        if self.enabled and not self._registered:
            gc.callbacks.append(self._callback_ref)
            self._registered = True

    def close(self) -> None:
        if self._registered:
            try:
                gc.callbacks.remove(self._callback_ref)
            except ValueError:
                pass
            self._registered = False

    def _callback(self, phase: str, info: dict[str, Any]) -> None:
        generation = int(info.get("generation", -1))
        if generation not in self._starts:
            return
        now = float(self._clock())
        with self._lock:
            if phase == "start":
                self._starts[generation].append(now)
                return
            if phase != "stop" or not self._starts[generation]:
                return
            started = self._starts[generation].pop()
            self._generation_counts[generation] += 1
        self._metrics.record("gc_pause_ms", max(0.0, now - started) * 1000.0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counts = dict(self._generation_counts)
        return {
            "enabled": self.enabled,
            "registered": self._registered,
            "clock_domain": CLOCK_MONOTONIC,
            "generation_counts": counts,
            "stages": self._metrics.snapshot(),
        }


def process_memory_sample() -> dict[str, Any]:
    """Read lightweight process counters only on the one-second trace tick."""
    try:
        import psutil
        process = psutil.Process()
        sample = {"rss_bytes": int(process.memory_info().rss), "rss_status": "sampled"}
        handles = getattr(process, "num_handles", None)
        if callable(handles):
            count = handles()
            if isinstance(count, int):
                sample["handle_count"] = count
        return sample
    except Exception as exc:
        return {"rss_bytes": None, "rss_status": f"unavailable:{type(exc).__name__}"}


def process_context_snapshot() -> dict[str, Any]:
    traced_current = None
    traced_peak = None
    if tracemalloc.is_tracing():
        traced_current, traced_peak = tracemalloc.get_traced_memory()
    return {
        "supporting_context_only": True,
        "causal_interpretation_allowed": False,
        "process_id": os.getpid(),
        "thread_count": threading.active_count(),
        "gc_counts": list(gc.get_count()),
        "tracemalloc_enabled": tracemalloc.is_tracing(),
        "traced_current_bytes": traced_current,
        "traced_peak_bytes": traced_peak,
        "rss_bytes": None,
        "rss_status": "not_collected_without_optional_process_dependency",
    }


__all__ = [
    "BoundedDistribution",
    "GcPauseObserver",
    "MainLoopObservability",
    "MonotonicHeartbeat",
    "StageMetrics",
    "WindowedRateMeter",
    "process_context_snapshot",
]
