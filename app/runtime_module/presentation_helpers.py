# -*- coding: utf-8 -*-

from __future__ import annotations


def measurement_display_from_result(result):
    if result is None:
        return {
            "metrics_mean": 0.0,
            "metrics_std": 0.0,
            "metrics_unit": "px",
            "scale_um_per_px": None,
        }

    channel = getattr(result, "channel", None)
    metrics = getattr(result, "metrics", None)
    is_calibrated = bool(
        channel is not None
        and getattr(channel, "calibration_status", None) == "calibrated"
    )

    if metrics is None:
        return {
            "metrics_mean": 0.0,
            "metrics_std": 0.0,
            "metrics_unit": "um" if is_calibrated else "px",
            "scale_um_per_px": getattr(channel, "um_per_pixel", None)
            if channel is not None
            else None,
        }

    if is_calibrated:
        mean_value = metrics.recent_mean_um or 0.0
        std_value = metrics.recent_std_um or 0.0
        unit = "um"
    else:
        mean_value = metrics.recent_mean_px or 0.0
        std_value = metrics.recent_std_px or 0.0
        unit = "px"

    return {
        "metrics_mean": mean_value,
        "metrics_std": std_value,
        "metrics_unit": unit,
        "scale_um_per_px": getattr(channel, "um_per_pixel", None)
        if channel is not None
        else None,
    }


def count_flash_event_key(event):
    droplet = getattr(event, "droplet", None)
    meta = dict(getattr(droplet, "meta", {}) or {}) if droplet is not None else {}
    return (
        getattr(event, "frame_id", None),
        round(float(getattr(event, "timestamp", 0.0) or 0.0), 6),
        meta.get("track_id"),
        round(float(getattr(droplet, "center_x", 0.0) or 0.0), 3)
        if droplet is not None
        else None,
        round(float(getattr(droplet, "center_y", 0.0) or 0.0), 3)
        if droplet is not None
        else None,
    )


def collect_count_flash_markers_from_result(
    result,
    active_markers,
    seen_event_keys,
    *,
    ttl_frames: int = 6,
) -> None:
    if result is None:
        return
    for event in getattr(result, "events", []) or []:
        if getattr(event, "event_type", None) != "new_droplet_detected":
            continue
        droplet = getattr(event, "droplet", None)
        center_x = getattr(droplet, "center_x", None) if droplet is not None else None
        center_y = getattr(droplet, "center_y", None) if droplet is not None else None
        if center_x is None or center_y is None:
            continue
        event_key = count_flash_event_key(event)
        if event_key in seen_event_keys:
            continue
        seen_event_keys.append(event_key)
        active_markers.append(
            {
                "center_x": float(center_x),
                "center_y": float(center_y),
                "ttl": int(ttl_frames),
                "radius": 10,
                "thickness": 1,
            }
        )


def snapshot_count_flash_markers(active_markers):
    return [
        {
            "center_x": float(marker["center_x"]),
            "center_y": float(marker["center_y"]),
            "radius": int(marker.get("radius", 10)),
            "thickness": int(marker.get("thickness", 1)),
        }
        for marker in list(active_markers or [])
        if marker.get("ttl", 0) > 0
    ]


def age_count_flash_markers(active_markers) -> None:
    kept_markers = []
    for marker in list(active_markers or []):
        ttl = int(marker.get("ttl", 0)) - 1
        if ttl > 0:
            updated = dict(marker)
            updated["ttl"] = ttl
            kept_markers.append(updated)
    active_markers[:] = kept_markers
