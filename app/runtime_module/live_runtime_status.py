"""Build the plain-data runtime status consumed by the live presentation UI.

This module owns provider fault-tolerance and schema normalization.  It does
not own worker lifecycle, UI rendering, or hardware access.
"""

from __future__ import annotations

from typing import Any


def _read_status_dict(provider: Any, method_name: str) -> dict[str, Any]:
    if provider is None:
        return {}

    method = getattr(provider, method_name, None)
    if not callable(method):
        return {}

    try:
        status = method()
    except Exception:
        return {}

    return status if isinstance(status, dict) else {}


def read_status_bool(provider: Any, method_name: str) -> bool | None:
    if provider is None:
        return None

    method = getattr(provider, method_name, None)
    if not callable(method):
        return None

    try:
        value = method()
    except Exception:
        return None

    return value if isinstance(value, bool) else None


def _read_status_attr(provider: Any, attr_name: str) -> Any:
    if provider is None:
        return None
    try:
        return getattr(provider, attr_name, None)
    except Exception:
        return None


def plain_status_value(value: Any) -> bool | int | float | str | None:
    return value if value is None or isinstance(value, (bool, int, float, str)) else None


def _status_value(status: dict[str, Any], key: str) -> bool | int | float | str | None:
    return plain_status_value(status.get(key))


def _status_dict_value(status: dict[str, Any], key: str) -> dict[str, Any]:
    value = status.get(key) if isinstance(status, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def current_recording_health_status(cached_status, recorder_ui, recorder_raw):
    """Overlay live recorder activity onto rate-limited diagnostic details.

    Queue depths and writer diagnostics are intentionally sampled at a lower
    rate for UI cost control. Recorder activity is a safety invariant, though,
    and must never be compared with a point-start expectation from a newer host
    iteration.
    """

    status = dict(cached_status or {})
    for key, recorder in (
        ("ui_active", recorder_ui),
        ("raw_active", recorder_raw),
    ):
        live_value = read_status_bool(recorder, "is_active")
        if live_value is None:
            live_value = _read_status_attr(recorder, "is_recording")
        if isinstance(live_value, bool):
            status[key] = live_value
    return status


def collect_live_runtime_status(
    frame_hub,
    vision_worker,
    recorder_ui,
    recorder_raw,
    pump_runtime_policy=None,
    writer=None,
    qc_listener=None,
    *,
    framehub_status_override=None,
):
    """Build the small plain-data runtime view consumed by the live UI."""
    framehub_status = (
        dict(framehub_status_override)
        if isinstance(framehub_status_override, dict)
        else _read_status_dict(frame_hub, "get_info")
    )
    vision_status = _read_status_dict(vision_worker, "get_status")
    ui_status = _read_status_dict(recorder_ui, "get_status")
    raw_status = _read_status_dict(recorder_raw, "get_status")
    pump_status = _read_status_dict(pump_runtime_policy, "get_status")
    writer_status = _read_status_dict(writer, "get_status")
    qc_status = _read_status_dict(qc_listener, "get_status")

    ui_writer_status = ui_status.get("writer_status", {})
    if not isinstance(ui_writer_status, dict):
        ui_writer_status = {}
    ui_status_scope = "live"
    if not ui_writer_status:
        ui_writer = _read_status_attr(recorder_ui, "writer")
        ui_writer_status = _read_status_dict(ui_writer, "get_status")
    if not ui_writer_status:
        ui_writer_status = ui_status.get("last_recording_status", {})
        if not isinstance(ui_writer_status, dict):
            ui_writer_status = {}
        ui_status_scope = "last_recording" if ui_writer_status else "unavailable"
    raw_writer_status = raw_status.get("writer_status", {})
    if not isinstance(raw_writer_status, dict):
        raw_writer_status = {}
    raw_status_scope = "live"
    if not raw_writer_status:
        raw_writer_status = raw_status.get("last_recording_status", {})
        if not isinstance(raw_writer_status, dict):
            raw_writer_status = {}
        raw_status_scope = "last_recording" if raw_writer_status else "unavailable"

    ui_active = _status_value(ui_status, "is_recording")
    if ui_active is None:
        ui_active = read_status_bool(recorder_ui, "is_active")
    if ui_active is None:
        ui_active = plain_status_value(
            _read_status_attr(recorder_ui, "is_recording")
        )

    faults = []
    for source_status in (
        framehub_status,
        vision_status,
        ui_writer_status,
        raw_writer_status,
        pump_status,
        writer_status,
        qc_status,
    ):
        fault = source_status.get("fault") if isinstance(source_status, dict) else None
        if isinstance(fault, dict):
            faults.append(dict(fault))

    return {
        "acquisition": {
            "running": read_status_bool(frame_hub, "is_running"),
            "paused": _status_value(framehub_status, "framehub_is_paused"),
            "fps": _status_value(framehub_status, "framehub_acquisition_fps"),
            "total_frames": _status_value(framehub_status, "framehub_total_frames"),
            "buffer_size": _status_value(framehub_status, "framehub_buffer_size"),
            "buffer_capacity": _status_value(framehub_status, "framehub_max_buffer_size"),
            "buffer_high_water": _status_value(
                framehub_status, "framehub_buffer_high_water"
            ),
            "buffer_overwrites": _status_value(
                framehub_status, "framehub_buffer_overwrite_count"
            ),
            "none_frames": _status_value(framehub_status, "framehub_none_frame_count"),
            "exceptions": _status_value(framehub_status, "framehub_exception_count"),
            "stale": _status_value(framehub_status, "framehub_is_stale"),
            "frame_age_sec": _status_value(
                framehub_status, "framehub_latest_frame_age_sec"
            ),
            "health_state": _status_value(
                framehub_status, "framehub_health_state"
            ),
            "observability": _status_dict_value(framehub_status, "observability"),
        },
        "vision": {
            "running": _status_value(vision_status, "is_running"),
            "fps": _status_value(vision_status, "analysis_fps"),
            "plugin": _status_value(vision_status, "plugin_name"),
            "frame_gaps": _status_value(vision_status, "frame_gap_count"),
            "exceptions": _status_value(vision_status, "exception_count"),
            "generation": _status_value(vision_status, "generation"),
            "stale_discards": _status_value(
                vision_status, "stale_generation_discard_count"
            ),
            "last_error": _status_value(vision_status, "last_error"),
            "duplicate_skips": _status_value(
                vision_status, "duplicate_frame_skip_count"
            ),
            **{key: _status_value(vision_status, key) for key in (
                "processed_frame_count", "lifetime_processed_frames", "pending_event_count",
                "event_buffer_capacity", "generated_events", "dequeued_events",
                "preview_events", "discarded_event_count",
            )},
            "discarded_events_by_reason": _status_dict_value(vision_status, "discarded_events_by_reason"),
            "event_buffer_high_water": _status_value(
                vision_status, "event_buffer_high_water"
            ),
            "observability": _status_dict_value(vision_status, "observability"),
        },
        "recording": {
            "ui_active": ui_active,
            "ui_status_scope": ui_status_scope,
            "ui_path": _status_value(ui_status, "current_filepath"),
            "ui_queue": _status_value(ui_writer_status, "queue_size"),
            "ui_queue_high_water": _status_value(
                ui_writer_status, "queue_high_water"
            ),
            "ui_dropped": _status_value(ui_writer_status, "dropped_count"),
            "ui_errors": _status_value(ui_writer_status, "error_count"),
            "ui_state": _status_value(ui_writer_status, "state"),
            "ui_failed": _status_value(ui_writer_status, "failed"),
            "raw_active": _status_value(raw_status, "is_recording"),
            "raw_status_scope": raw_status_scope,
            "raw_path": _status_value(raw_status, "current_filepath"),
            "raw_queue": _status_value(raw_writer_status, "queue_size"),
            "raw_queue_high_water": _status_value(
                raw_writer_status, "queue_high_water"
            ),
            "raw_dropped": _status_value(raw_writer_status, "dropped_count"),
            "raw_errors": _status_value(raw_writer_status, "error_count"),
            "raw_state": _status_value(raw_writer_status, "state"),
            "raw_failed": _status_value(raw_writer_status, "failed"),
            "raw_worker_exceptions": _status_value(raw_status, "worker_exception_count"),
            "ui_observability": _status_dict_value(
                ui_writer_status, "observability"
            ),
            "raw_observability": _status_dict_value(
                raw_writer_status, "observability"
            ),
            "raw_worker_observability": _status_dict_value(
                raw_status, "observability"
            ),
        },
        "faults": faults,
    }


__all__ = [
    "collect_live_runtime_status",
    "current_recording_health_status",
    "plain_status_value",
    "read_status_bool",
]
