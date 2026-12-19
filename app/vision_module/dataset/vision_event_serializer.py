from collections.abc import Mapping
from typing import Any, Dict, List

from vision_module.core.vision_result import VisionEvent, VisionResult


SCHEMA_VERSION = "vision_event_v1"


def serialize_vision_result_events(result: VisionResult) -> List[Dict[str, Any]]:
    """Serialize only the discrete events attached to a VisionResult."""
    return [serialize_vision_event(result, event) for event in result.events]


def serialize_vision_event(
    result: VisionResult,
    event: VisionEvent,
) -> Dict[str, Any]:
    """Convert one vision event and its result context to a plain dictionary."""
    metrics = result.metrics
    channel = result.channel

    row = {
        "schema_version": SCHEMA_VERSION,
        "event_type": event.event_type,
        "timestamp": event.timestamp,
        "result_timestamp": result.timestamp,
        "frame_id": event.frame_id if event.frame_id is not None else result.frame_id,
        "algorithm_name": result.algorithm_name,
        "severity": event.severity,
        "message": event.message,
        "bad_frame": result.bad_frame,
        "analysis_fps": result.analysis_fps,
        "latency_ms": result.latency_ms,
        "frame_gap_count": result.frame_gap_count,
        "total_count": metrics.total_count,
        "recent_mean_px": metrics.recent_mean_px,
        "recent_std_px": metrics.recent_std_px,
        "recent_mean_um": metrics.recent_mean_um,
        "recent_std_um": metrics.recent_std_um,
        "recent_hz": metrics.recent_hz,
        "current_flow_state": metrics.current_flow_state,
        "measurement_unit": metrics.measurement_unit,
        "channel_calibration_status": channel.calibration_status,
        "channel_width_px": channel.channel_width_px,
        "um_per_pixel": channel.um_per_pixel,
        "junction_pos": channel.junction_pos,
        "event_meta": event.meta,
        "result_meta": result.meta,
        "metrics_meta": metrics.meta,
        "channel_meta": channel.meta,
    }

    if event.droplet is not None:
        droplet = event.droplet
        bbox_x, bbox_y, bbox_w, bbox_h = _split_bbox(droplet.bbox)
        row.update(
            {
                "droplet_id": droplet.id,
                "droplet_center_x": droplet.center_x,
                "droplet_center_y": droplet.center_y,
                "droplet_diameter_px": droplet.diameter_px,
                "droplet_diameter_um": droplet.diameter_um,
                "droplet_bbox_x": bbox_x,
                "droplet_bbox_y": bbox_y,
                "droplet_bbox_w": bbox_w,
                "droplet_bbox_h": bbox_h,
                "droplet_tag": droplet.tag,
                "droplet_confidence": droplet.confidence,
                "droplet_measurement_valid": droplet.measurement_valid,
                "droplet_channel_valid": droplet.channel_valid,
                "droplet_coordinate_space": droplet.coordinate_space,
                "droplet_meta": droplet.meta,
            }
        )

    serialized = _to_json_safe(row)
    return serialized if isinstance(serialized, dict) else {}


def _split_bbox(bbox):
    if bbox is None:
        return None, None, None, None

    try:
        if len(bbox) != 4:
            return None, None, None, None
        return bbox[0], bbox[1], bbox[2], bbox[3]
    except (TypeError, IndexError):
        return None, None, None, None


def _to_json_safe(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, Mapping):
        return {str(key): _to_json_safe(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [_to_json_safe(item) for item in value]

    if hasattr(value, "item"):
        try:
            return _to_json_safe(value.item())
        except (TypeError, ValueError):
            pass

    if hasattr(value, "tolist"):
        try:
            return _to_json_safe(value.tolist())
        except (TypeError, ValueError):
            pass

    return str(value)
