from __future__ import annotations

from dataclasses import dataclass


@dataclass
class VisionAdmissionGate:
    """Own the short clock boundary before structured vision is admitted."""

    delay_sec: float = 0.0
    clock_domain: str = "unknown"
    started_at: float | None = None
    opens_at: float | None = None
    active: bool = False
    opened: bool = True

    def start(self, origin_time: float) -> None:
        origin = float(origin_time)
        delay = max(0.0, float(self.delay_sec))
        self.started_at = origin
        self.opens_at = origin + delay
        self.active = delay > 0.0
        self.opened = not self.active

    def advance(self, current_time: float) -> bool:
        """Return True exactly once when the admission boundary opens."""

        if not self.active or self.opens_at is None:
            return False
        if float(current_time) < self.opens_at:
            return False
        self.active = False
        self.opened = True
        return True

    def cancel(self) -> None:
        self.started_at = None
        self.opens_at = None
        self.active = False
        self.opened = True

    def allows_measurement(self) -> bool:
        return bool(self.opened and not self.active)

    def snapshot(self, current_time: float | None = None) -> dict[str, object]:
        remaining = 0.0
        if self.active and self.opens_at is not None and current_time is not None:
            remaining = max(0.0, self.opens_at - float(current_time))
        return {
            "policy": "transition_visual_admission_quarantine_v1",
            "clock_domain": str(self.clock_domain),
            "delay_sec": max(0.0, float(self.delay_sec)),
            "active": bool(self.active),
            "opened": bool(self.opened),
            "remaining_sec": float(remaining),
            "transition_video_pressure_evidence": "retained_from_t0",
            "structured_visual_measurement": (
                "admitted" if self.allows_measurement() else "suppressed_before_boundary"
            ),
        }
