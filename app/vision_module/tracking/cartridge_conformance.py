from typing import Any, Dict, List, Optional

import numpy as np

from vision_module.core.vision_result import VisionResult


class CartridgeConformanceError(Exception):
    """Raised when cartridge candidate output or shared semantics are malformed."""


def normalize_candidate_detections(
    raw_detections: Any,
    *,
    fallback_timestamp: float,
) -> List[Dict[str, Any]]:
    if raw_detections is None:
        return []

    if not isinstance(raw_detections, list):
        raise CartridgeConformanceError("last_detections must be a list of dicts.")

    normalized = []
    for index, detection in enumerate(raw_detections):
        if not isinstance(detection, dict):
            raise CartridgeConformanceError(
                f"Detection #{index} must be a dict, got {type(detection).__name__}."
            )

        center_x = _require_positive_float(
            detection.get("center_x"),
            field_name=f"detection[{index}].center_x",
            allow_zero=True,
        )
        center_y = _require_positive_float(
            detection.get("center_y"),
            field_name=f"detection[{index}].center_y",
            allow_zero=True,
        )
        diameter_px = _require_positive_float(
            detection.get("diameter_px"),
            field_name=f"detection[{index}].diameter_px",
        )
        if diameter_px <= 0:
            raise CartridgeConformanceError(
                f"detection[{index}].diameter_px must be > 0."
            )

        bbox = _to_optional_bbox(detection.get("bbox"))
        contour = _to_optional_contour(detection.get("contour"))
        timestamp = _to_optional_float(detection.get("timestamp"))
        if timestamp is None:
            timestamp = float(fallback_timestamp)

        normalized.append(
            {
                "id": _to_optional_int(detection.get("id")),
                "center_x": center_x,
                "center_y": center_y,
                "diameter_px": diameter_px,
                "diameter_um": _to_optional_float(detection.get("diameter_um")),
                "bbox": bbox,
                "contour": contour,
                "confidence": _to_optional_float(detection.get("confidence")),
                "tag": str(detection.get("tag") or "unknown"),
                "timestamp": timestamp,
                "area": _to_optional_float(detection.get("area")),
                "aspect_ratio": _to_optional_float(detection.get("aspect_ratio")),
                "meta": dict(detection.get("meta") or {}),
            }
        )

    return normalized


def validate_vision_result_semantics(result: VisionResult) -> None:
    calibration_status = getattr(result.channel, "calibration_status", "unknown")
    for index, droplet in enumerate(result.droplets):
        if str(getattr(droplet, "coordinate_space", "pixel")) != "pixel":
            raise CartridgeConformanceError(
                f"Droplet #{index} must use pixel coordinate space."
            )

        measurement_valid = bool(getattr(droplet, "measurement_valid", False))
        channel_valid = getattr(droplet, "channel_valid", None)
        diameter_px = getattr(droplet, "diameter_px", None)
        diameter_um = getattr(droplet, "diameter_um", None)
        geometry_valid = bool(getattr(droplet, "geometry_valid", False))
        geometry_source = str(getattr(droplet, "geometry_source", "unknown"))
        projected_equivalent = getattr(
            droplet, "projected_equivalent_diameter_px", None
        )
        projected_orientation = getattr(droplet, "projected_orientation_deg", None)
        estimate_validity = str(
            getattr(droplet, "estimate_validity", "not_applicable")
        )
        estimated_volume = getattr(droplet, "estimated_volume_um3", None)
        estimated_equivalent = getattr(
            droplet, "volume_equivalent_diameter_estimate_um", None
        )

        if diameter_px is not None and float(diameter_px) <= 0:
            raise CartridgeConformanceError(
                f"Droplet #{index} has non-positive diameter_px."
            )

        if measurement_valid:
            if channel_valid is not True:
                raise CartridgeConformanceError(
                    f"Droplet #{index} is measurement-valid but not channel-valid."
                )
            if diameter_um is None:
                raise CartridgeConformanceError(
                    f"Droplet #{index} is measurement-valid but missing diameter_um."
                )
        elif diameter_um is not None:
            raise CartridgeConformanceError(
                f"Droplet #{index} is not measurement-valid but still exposes diameter_um."
            )

        if channel_valid is True and calibration_status not in {"calibrated", "pixel_geometry"}:
            raise CartridgeConformanceError(
                "Channel-valid droplets require a calibrated channel result."
            )

        if geometry_valid and (
            projected_equivalent is None or float(projected_equivalent) <= 0
        ):
            raise CartridgeConformanceError(
                f"Droplet #{index} has valid geometry without a positive equivalent diameter."
            )
        if projected_orientation is not None and not (
            0.0 <= float(projected_orientation) < 180.0
        ):
            raise CartridgeConformanceError(
                f"Droplet #{index} orientation must be in [0, 180)."
            )
        if geometry_source == "bbox_proxy" and projected_orientation is not None:
            raise CartridgeConformanceError(
                f"Droplet #{index} bbox proxy must not invent orientation."
            )
        if estimate_validity not in {
            "valid",
            "provisional",
            "not_applicable",
            "error",
        }:
            raise CartridgeConformanceError(
                f"Droplet #{index} has unknown physical estimate validity."
            )
        if estimate_validity in {"valid", "provisional"}:
            if estimated_volume is None or float(estimated_volume) <= 0:
                raise CartridgeConformanceError(
                    f"Droplet #{index} has a valid estimate without positive volume."
                )
            if estimated_equivalent is None or float(estimated_equivalent) <= 0:
                raise CartridgeConformanceError(
                    f"Droplet #{index} has a valid estimate without positive equivalent diameter."
                )
            if not getattr(droplet, "physical_estimator_cartridge_id", None):
                raise CartridgeConformanceError(
                    f"Droplet #{index} physical estimate is missing cartridge identity."
                )
        elif estimated_volume is not None or estimated_equivalent is not None:
            raise CartridgeConformanceError(
                f"Droplet #{index} exposes a number for an inapplicable/error estimate."
            )

    for event in result.events:
        if event.event_type != "new_droplet_detected":
            continue

        if calibration_status not in {"calibrated", "pixel_geometry"}:
            raise CartridgeConformanceError(
                "new_droplet_detected events are forbidden before calibration."
            )

        droplet = event.droplet
        if droplet is None:
            raise CartridgeConformanceError(
                "new_droplet_detected event must include a droplet payload."
            )
        pixel_event = (calibration_status == "pixel_geometry"
                       and bool(getattr(droplet, "pixel_measurement_valid", False))
                       and droplet.diameter_px is not None and droplet.diameter_px > 0
                       and droplet.diameter_um is None)
        if not bool(getattr(droplet, "measurement_valid", False)) and not pixel_event:
            raise CartridgeConformanceError(
                "new_droplet_detected droplet must be measurement-valid."
            )
        if getattr(droplet, "channel_valid", None) is not True:
            raise CartridgeConformanceError(
                "new_droplet_detected droplet must be channel-valid."
            )
        if str(getattr(droplet, "coordinate_space", "pixel")) != "pixel":
            raise CartridgeConformanceError(
                "new_droplet_detected droplet must remain in pixel coordinate space."
            )


def _require_positive_float(value, *, field_name: str, allow_zero: bool = False) -> float:
    parsed = _to_optional_float(value)
    if parsed is None:
        raise CartridgeConformanceError(f"{field_name} must be a finite number.")
    if allow_zero:
        return parsed
    if parsed <= 0:
        raise CartridgeConformanceError(f"{field_name} must be > 0.")
    return parsed


def _to_optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(parsed):
        return None
    return parsed


def _to_optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_optional_bbox(value: Any):
    if value is None:
        return None
    try:
        if len(value) != 4:
            raise CartridgeConformanceError("bbox must contain exactly 4 values.")
        return tuple(int(item) for item in value)
    except TypeError as exc:
        raise CartridgeConformanceError("bbox must be an iterable of 4 values.") from exc
    except ValueError as exc:
        raise CartridgeConformanceError("bbox values must be integers.") from exc


def _to_optional_contour(value: Any):
    if value is None:
        return None
    try:
        contour = np.asarray(value)
    except Exception as exc:  # pragma: no cover - defensive conversion guard
        raise CartridgeConformanceError("contour must be array-like.") from exc
    if contour.size == 0:
        raise CartridgeConformanceError("contour must not be empty when provided.")
    return contour
