"""Small production boundary for latest-frame consumption by the live main.

This module deliberately owns no UI, workflow, hardware, recording or Dataset
behavior.  It centralizes only the identity/timing rule that decides whether a
FrameHub observation is one new frame consumed by Main.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from numbers import Integral, Real
from typing import Protocol, final

import numpy as np
from numpy.typing import NDArray


class LatestFrameHub(Protocol):
    def get_latest_frame(
        self,
    ) -> tuple[NDArray[np.generic] | None, object, object]: ...


class MainFrameObservability(Protocol):
    def mark_loop(self, now: float | None = None) -> None: ...

    def current_consumed_rate(self, now: float | None = None) -> float: ...

    def mark_consumed_frame(self, now: float | None = None) -> float: ...


@dataclass(frozen=True)
class LiveFramePoll:
    frame: NDArray[np.generic] | None
    frame_id: int | None
    frame_timestamp: float | None
    observed_monotonic: float
    consumed_rate_fps: float
    raw_frame_age_ms: float | None
    is_new: bool
    classification: str


@final
class LiveFrameConsumer:
    """Classify one latest-frame observation and account for new Main work."""

    def __init__(
        self,
        frame_hub: LatestFrameHub,
        observability: MainFrameObservability,
        *,
        clock: Callable[[], float] = time.monotonic,
        future_tolerance_sec: float = 0.050,
    ) -> None:
        tolerance = float(future_tolerance_sec)
        if not math.isfinite(tolerance) or tolerance < 0.0:
            raise ValueError("future_tolerance_sec must be finite and non-negative")
        self._frame_hub = frame_hub
        self._observability = observability
        self._clock = clock
        self._future_tolerance_sec = tolerance
        self._last_accepted_frame_id: int | None = None
        self._poll_count = 0
        self._new_frame_count = 0
        self._empty_count = 0
        self._duplicate_count = 0
        self._malformed_count = 0
        self._sequence_regression_count = 0

    @property
    def last_accepted_frame_id(self) -> int | None:
        return self._last_accepted_frame_id

    def poll(self) -> LiveFramePoll:
        loop_started = float(self._clock())
        self._observability.mark_loop(loop_started)
        consumed_rate = float(
            self._observability.current_consumed_rate(loop_started)
        )
        self._poll_count += 1

        frame, raw_frame_id, raw_timestamp = self._frame_hub.get_latest_frame()
        observed = float(self._clock())

        if frame is None:
            self._empty_count += 1
            return LiveFramePoll(
                frame=None,
                frame_id=None,
                frame_timestamp=None,
                observed_monotonic=observed,
                consumed_rate_fps=consumed_rate,
                raw_frame_age_ms=None,
                is_new=False,
                classification="empty",
            )

        frame_id = self._normalize_frame_id(raw_frame_id)
        frame_timestamp = self._normalize_timestamp(raw_timestamp, observed)
        if frame_id is None or frame_timestamp is None:
            self._malformed_count += 1
            return LiveFramePoll(
                frame=frame,
                frame_id=frame_id,
                frame_timestamp=frame_timestamp,
                observed_monotonic=observed,
                consumed_rate_fps=consumed_rate,
                raw_frame_age_ms=None,
                is_new=False,
                classification="malformed",
            )

        age_ms = max(0.0, (observed - frame_timestamp) * 1000.0)
        previous = self._last_accepted_frame_id
        if previous is not None and frame_id == previous:
            self._duplicate_count += 1
            return LiveFramePoll(
                frame=frame,
                frame_id=frame_id,
                frame_timestamp=frame_timestamp,
                observed_monotonic=observed,
                consumed_rate_fps=consumed_rate,
                raw_frame_age_ms=age_ms,
                is_new=False,
                classification="duplicate",
            )
        if previous is not None and frame_id < previous:
            self._sequence_regression_count += 1
            return LiveFramePoll(
                frame=frame,
                frame_id=frame_id,
                frame_timestamp=frame_timestamp,
                observed_monotonic=observed,
                consumed_rate_fps=consumed_rate,
                raw_frame_age_ms=age_ms,
                is_new=False,
                classification="sequence_regression",
            )

        self._last_accepted_frame_id = frame_id
        self._new_frame_count += 1
        consumed_rate = float(self._observability.mark_consumed_frame(observed))
        return LiveFramePoll(
            frame=frame,
            frame_id=frame_id,
            frame_timestamp=frame_timestamp,
            observed_monotonic=observed,
            consumed_rate_fps=consumed_rate,
            raw_frame_age_ms=age_ms,
            is_new=True,
            classification="new",
        )

    def snapshot(self) -> dict[str, str | int | float | None]:
        return {
            "metric_contract": "runtime_phase_b_e2_live_frame_consumer_v1",
            "future_tolerance_sec": self._future_tolerance_sec,
            "last_accepted_frame_id": self._last_accepted_frame_id,
            "poll_count": self._poll_count,
            "new_frame_count": self._new_frame_count,
            "empty_count": self._empty_count,
            "duplicate_count": self._duplicate_count,
            "malformed_count": self._malformed_count,
            "sequence_regression_count": self._sequence_regression_count,
        }

    @staticmethod
    def _normalize_frame_id(value: object) -> int | None:
        if isinstance(value, bool) or not isinstance(value, Integral):
            return None
        normalized = int(value)
        return normalized if normalized >= 0 else None

    def _normalize_timestamp(self, value: object, observed: float) -> float | None:
        if isinstance(value, bool) or not isinstance(value, Real):
            return None
        normalized = float(value)
        if not math.isfinite(normalized) or normalized <= 0.0:
            return None
        # Allow only a nanosecond-scale arithmetic margin at the declared
        # boundary; this is not an additional scheduling tolerance.
        if normalized - observed > self._future_tolerance_sec + 1e-9:
            return None
        return normalized


__all__ = [
    "LatestFrameHub",
    "LiveFrameConsumer",
    "LiveFramePoll",
    "MainFrameObservability",
]
