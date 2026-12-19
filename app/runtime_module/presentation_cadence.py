"""Presentation cadence only; acquisition and workflow timers stay independent."""
import math
import time


def presentation_interval_ms(recorder_ui):
    if recorder_ui is None or not recorder_ui.is_active():
        return 25
    fps = float(recorder_ui.target_fps)
    if not math.isfinite(fps) or fps <= 0:
        return 25
    writer = getattr(recorder_ui, "writer", None)
    origin = getattr(writer, "presentation_origin", None)
    if getattr(writer, "presentation_clock", False) is True and isinstance(origin, (float, int)):
        # Align the start of rendering to the first eighth of the writer slot.
        # A free-running timer can straddle a slot edge indefinitely: a few ms
        # of render jitter then cause alternating coalesced and repeated frames.
        # Correct gradually, never burst to catch up after a blocked event loop.
        period = 1000.0 / fps
        phase = ((time.monotonic() - origin) * fps) % 1.0
        correction = (0.125 - phase + 0.5) % 1.0 - 0.5
        return max(1, round(period * (1.0 + min(0.25, max(-0.25, correction)))))
    # QTimer uses integer milliseconds. Round down to avoid undersupplying
    # non-integer video rates (e.g. 29.97), leaving slotting to the writer.
    return max(1, int(1000.0 / fps))
