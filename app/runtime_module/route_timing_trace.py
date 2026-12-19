"""Opt-in route profiling; buffered observations only, never production commands.

Set DATASET_BUILDER_TIMING_TRACE to a new file before launching the normal
frontend. No frame clocks, scheduling, device settings or algorithms change.
"""
from __future__ import annotations

import atexit
import json
import os
import time
from typing import Any, TextIO

_stream: TextIO | None = None
_rows: list[dict[str, Any]] = []
_route = "prepare"
_recording = False
_recording_streams = {"ui": False, "raw": False}
_limit = 200_000
_omitted = 0
_last_camera_sample = 0
_origin = {"wall_time_ns": time.time_ns(), "perf_counter_ns": time.perf_counter_ns()}
_path = os.environ.get("DATASET_BUILDER_TIMING_TRACE", "")
if _path:
    try:
        _stream = open(_path, "x", encoding="utf-8")
    except OSError as exc:
        print(f"[Route timing] Disabled: {exc}")


def begin() -> tuple[int, int] | None:
    return (time.perf_counter_ns(), time.thread_time_ns()) if _stream is not None else None


def end(stage: str, started: tuple[int, int] | None, **detail: Any) -> None:
    global _omitted
    if started is None:
        return
    finished, cpu = time.perf_counter_ns(), time.thread_time_ns()
    if len(_rows) >= _limit:
        _omitted += 1
        return
    _rows.append({"stage": stage, "start_ns": started[0], "end_ns": finished,
                  "wall_ns": finished-started[0], "thread_cpu_ns": cpu-started[1],
                  "route": _route, "recording": _recording,
                  "recording_streams": dict(_recording_streams), **detail})


def set_route(route: str) -> None:
    global _route
    _route = route
    end("route_changed", begin())


def set_recording(*, ui: bool, raw: bool) -> None:
    global _recording, _recording_streams
    streams = {"ui": bool(ui), "raw": bool(raw)}
    if streams != _recording_streams:
        _recording_streams = streams
        _recording = any(streams.values())
        end("recording_changed", begin())


def sample_camera(info: dict[str, Any]) -> None:
    global _last_camera_sample
    if _stream is None:
        return
    now = time.perf_counter_ns()
    if now-_last_camera_sample >= 1_000_000_000:
        _last_camera_sample = now
        end("camera_counters", begin(), counters=dict(info.get("live_read_evidence", {})))


def _flush() -> None:
    if _stream is not None:
        try:
            json.dump({"schema": "route-timing-v1", "origin": _origin,
                       "clock": "perf_counter_ns; thread_time_ns for caller CPU",
                       "omitted_rows": _omitted, "rows": _rows}, _stream)
        finally:
            _stream.close()


atexit.register(_flush)
