"""Apply the host-owned OpenCV CPU budget before live workers start."""

from __future__ import annotations

import cv2
from functools import wraps


def offline_thread_budget(process):
    """Scope the OpenCV budget to one exclusively leased Offline operation."""
    @wraps(process)
    def run(*args, **kwargs):
        from config import Config
        requested = kwargs.get('opencv_threads')
        if requested is None:
            requested = Config.OPENCV_OFFLINE_NUM_THREADS
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
            raise ValueError('Offline OpenCV threads must be a positive integer')
        previous = cv2.getNumThreads()
        try:
            cv2.setNumThreads(requested)
            return process(*args, **kwargs)
        finally:
            cv2.setNumThreads(previous)
    return run



def configure_live_opencv_threads(requested_threads: int) -> dict[str, int | bool]:
    """Apply the optional live-only thread cap and return auditable evidence."""

    requested = int(requested_threads)
    before = int(cv2.getNumThreads())
    applied = requested > 0
    if applied:
        cv2.setNumThreads(requested)
    actual = int(cv2.getNumThreads())
    return {
        "requested": requested,
        "before": before,
        "actual": actual,
        "applied": applied,
    }
