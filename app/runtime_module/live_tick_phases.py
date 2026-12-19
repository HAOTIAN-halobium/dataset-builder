"""Explicit ordering boundary for one live host-loop tick."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class LiveTickPhases:
    """Run no-frame-safe work before optional matched-frame work."""

    def __init__(
        self,
        *,
        pump_tick: Callable[[float, Any], Any],
        event_tick: Callable[[float], Any],
        health_tick: Callable[[float], Any],
        stop_tail_tick: Callable[[float], Any],
        frame_tick: Callable[[Any], Any],
        measurement_tick: Callable[[float], Any] | None = None,
        continue_work: Callable[[], bool] | None = None,
    ) -> None:
        self._pump_tick = pump_tick
        self._event_tick = event_tick
        self._health_tick = health_tick
        self._stop_tail_tick = stop_tail_tick
        self._frame_tick = frame_tick
        self._measurement_tick = measurement_tick
        self._continue_work = continue_work or (lambda: True)
        self._last_frame_id: Any = None

    def run_tick(
        self,
        current_time: float,
        runtime_frame: Any,
        frame_poll: Any,
    ) -> Any | None:
        """Run the complete ordered host tick through the optional frame phase."""

        self.health_event_tick(current_time, runtime_frame)
        return self.frame_presentation_tick(frame_poll)

    def health_event_tick(self, current_time: float, runtime_frame: Any) -> None:
        self._pump_tick(current_time, runtime_frame)
        self._event_tick(current_time)
        if not self._continue_work():
            return
        self._health_tick(current_time)
        # Published measurements precede wall-clock deadlines, even without a
        # new camera frame. Health and explicit operator commands retain priority.
        if self._measurement_tick is not None:
            self._measurement_tick(current_time)
        self._stop_tail_tick(current_time)

    def frame_presentation_tick(self, frame_poll: Any) -> Any | None:
        if not self._continue_work():
            return None
        if not bool(getattr(frame_poll, "is_new", False)):
            return None
        if getattr(frame_poll, "frame", None) is None:
            return None
        if getattr(frame_poll, "frame_id", None) is None:
            return None
        if getattr(frame_poll, "frame_timestamp", None) is None:
            return None
        frame_id = getattr(frame_poll, "frame_id")
        if frame_id == self._last_frame_id:
            return None
        self._last_frame_id = frame_id
        return self._frame_tick(frame_poll)


__all__ = ["LiveTickPhases"]
