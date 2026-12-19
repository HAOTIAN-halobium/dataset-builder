from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import cv2
import numpy as np


@dataclass(frozen=True)
class ProjectedGeometry:
    """Normalized top-view geometry derived from declared candidate evidence."""

    area_px2: Optional[float] = None
    area_um2: Optional[float] = None
    equivalent_diameter_px: Optional[float] = None
    equivalent_diameter_um: Optional[float] = None
    major_axis_px: Optional[float] = None
    minor_axis_px: Optional[float] = None
    major_axis_um: Optional[float] = None
    minor_axis_um: Optional[float] = None
    orientation_deg: Optional[float] = None
    circularity: Optional[float] = None
    source: str = "unknown"
    valid: bool = False
    invalid_reason: Optional[str] = None


_BBOX_AREA_TYPES = {"bbox_proxy", "bounding_box"}
_CIRCLE_AREA_TYPES = {"hough_circle", "blob_sigma", "circle_proxy"}


def measure_projected_geometry(
    detection: Mapping[str, Any],
    *,
    um_per_pixel: Optional[float] = None,
) -> ProjectedGeometry:
    """Measure geometry without changing segmentation, ROI, or counting policy."""

    meta = dict(detection.get("meta") or {})
    area_type = str(meta.get("area_type") or "").strip().lower()
    scale = _positive_float(um_per_pixel)

    if area_type in _BBOX_AREA_TYPES:
        return _measure_bbox_proxy(detection, scale)
    if area_type in _CIRCLE_AREA_TYPES:
        return _measure_circle_proxy(detection, scale)

    contour = _normalize_contour(detection.get("contour"))
    if contour is None:
        if detection.get("bbox") is not None:
            return _measure_bbox_proxy(detection, scale)
        return ProjectedGeometry(invalid_reason="missing_contour_or_bbox")

    area = _positive_float(detection.get("area"))
    if area is None:
        area = _positive_float(cv2.contourArea(contour))
    if area is None:
        return ProjectedGeometry(source="contour", invalid_reason="non_positive_area")

    perimeter = _positive_float(cv2.arcLength(contour, True))
    circularity = None
    if perimeter is not None:
        circularity = max(0.0, min(1.0, 4.0 * math.pi * area / (perimeter * perimeter)))

    axes = _fit_contour_axes(contour)
    if axes is None:
        return _build_geometry(
            area=area,
            major=None,
            minor=None,
            orientation=None,
            circularity=circularity,
            source="contour",
            scale=scale,
            valid=False,
            reason="insufficient_axis_evidence",
        )

    major, minor, orientation, source = axes
    if major / max(minor, 1e-9) < 1.03:
        orientation = None
    return _build_geometry(
        area=area,
        major=major,
        minor=minor,
        orientation=orientation,
        circularity=circularity,
        source=source,
        scale=scale,
        valid=True,
        reason=None,
    )


def _measure_bbox_proxy(detection, scale) -> ProjectedGeometry:
    try:
        _, _, width, height = detection.get("bbox")
        width = float(width)
        height = float(height)
    except (TypeError, ValueError):
        return ProjectedGeometry(source="bbox_proxy", invalid_reason="invalid_bbox")
    if width <= 0 or height <= 0:
        return ProjectedGeometry(source="bbox_proxy", invalid_reason="non_positive_bbox")
    area = _positive_float(detection.get("area")) or width * height
    return _build_geometry(
        area=area,
        major=max(width, height),
        minor=min(width, height),
        orientation=None,
        circularity=None,
        source="bbox_proxy",
        scale=scale,
        valid=True,
        reason=None,
    )


def _measure_circle_proxy(detection, scale) -> ProjectedGeometry:
    diameter = _positive_float(detection.get("diameter_px"))
    area = _positive_float(detection.get("area"))
    if area is None and diameter is not None:
        area = math.pi * (diameter / 2.0) ** 2
    if diameter is None and area is not None:
        diameter = 2.0 * math.sqrt(area / math.pi)
    if area is None or diameter is None:
        return ProjectedGeometry(source="circle_proxy", invalid_reason="invalid_circle_proxy")
    return _build_geometry(
        area=area,
        major=diameter,
        minor=diameter,
        orientation=None,
        circularity=1.0,
        source="circle_proxy",
        scale=scale,
        valid=True,
        reason=None,
    )


def _fit_contour_axes(contour):
    point_count = int(contour.reshape(-1, 2).shape[0])
    if point_count >= 5:
        try:
            _, axis_pair, angle = cv2.fitEllipse(contour.astype(np.float32))
            axes = _normalize_axes(axis_pair[0], axis_pair[1], angle)
            if axes is not None:
                return (*axes, "ellipse_fit")
        except cv2.error:
            pass
    if point_count >= 3:
        try:
            _, axis_pair, angle = cv2.minAreaRect(contour.astype(np.float32))
            axes = _normalize_axes(axis_pair[0], axis_pair[1], angle)
            if axes is not None:
                return (*axes, "rotated_rect")
        except cv2.error:
            pass
    return None


def _normalize_axes(axis_a, axis_b, angle):
    first = _positive_float(axis_a)
    second = _positive_float(axis_b)
    parsed_angle = _finite_float(angle)
    if first is None or second is None or parsed_angle is None:
        return None
    if first >= second:
        major, minor = first, second
        orientation = parsed_angle
    else:
        major, minor = second, first
        orientation = parsed_angle + 90.0
    return major, minor, orientation % 180.0


def _build_geometry(*, area, major, minor, orientation, circularity, source, scale, valid, reason):
    equivalent = 2.0 * math.sqrt(area / math.pi)
    return ProjectedGeometry(
        area_px2=float(area),
        area_um2=float(area * scale * scale) if scale is not None else None,
        equivalent_diameter_px=float(equivalent),
        equivalent_diameter_um=float(equivalent * scale) if scale is not None else None,
        major_axis_px=float(major) if major is not None else None,
        minor_axis_px=float(minor) if minor is not None else None,
        major_axis_um=float(major * scale) if major is not None and scale is not None else None,
        minor_axis_um=float(minor * scale) if minor is not None and scale is not None else None,
        orientation_deg=float(orientation) if orientation is not None else None,
        circularity=float(circularity) if circularity is not None else None,
        source=str(source),
        valid=bool(valid),
        invalid_reason=reason,
    )


def _normalize_contour(value):
    if value is None:
        return None
    try:
        contour = np.asarray(value, dtype=np.float32)
    except (TypeError, ValueError):
        return None
    if contour.size < 6:
        return None
    if contour.ndim == 2 and contour.shape[1] == 2:
        contour = contour.reshape(-1, 1, 2)
    if contour.ndim != 3 or contour.shape[1:] != (1, 2):
        return None
    return contour


def _positive_float(value):
    parsed = _finite_float(value)
    return parsed if parsed is not None and parsed > 0 else None


def _finite_float(value):
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None
