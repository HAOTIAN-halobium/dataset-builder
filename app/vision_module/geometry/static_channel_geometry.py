# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


Point = Tuple[float, float]
Line = Tuple[Point, Point]


@dataclass(frozen=True)
class StaticChannelGeometry:
    """
    Static geometric reference obtained through calibration.

    Describes only calibrated, fixed spatial properties; it carries no cross-frame tracking,
    counting state, or temporal buffers.
    """

    calibration_status: str = "missing"
    is_calibrated: bool = False
    real_width_um: Optional[float] = None
    um_per_pixel: Optional[float] = None
    channel_width_px: Optional[float] = None
    junction_pos: Optional[str] = None
    flow_direction: Optional[str] = None
    is_horizontal: Optional[bool] = None
    detection_support_polygon: Optional[List[Point]] = None
    mask_polygon: Optional[List[Point]] = None
    wall_lines: List[Line] = field(default_factory=list)
    width_measurement_line: Optional[Line] = None
    calibration_slice_pos: Optional[float] = None
    scale_bar: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    geometry_ready: bool = False

    @property
    def has_geometry(self):
        return bool(self.is_calibrated or self.geometry_ready)

    @classmethod
    def from_analysis_context(cls, analysis_context):
        if analysis_context is None:
            return cls()

        return cls(
            calibration_status=str(
                getattr(analysis_context, "calibration_status", "missing") or "missing"
            ),
            is_calibrated=bool(getattr(analysis_context, "is_calibrated", False)),
            geometry_ready=bool(getattr(analysis_context, "geometry_ready", False)),
            real_width_um=_to_optional_float(
                getattr(analysis_context, "real_width_um", None)
            ),
            um_per_pixel=_to_optional_float(
                getattr(analysis_context, "um_per_pixel", None)
            ),
            channel_width_px=_to_optional_float(
                getattr(analysis_context, "channel_width_px", None)
            ),
            junction_pos=getattr(analysis_context, "junction_pos", None),
            flow_direction=getattr(analysis_context, "flow_direction", None),
            is_horizontal=_to_optional_bool(
                getattr(analysis_context, "is_horizontal", None)
            ),
            detection_support_polygon=list(
                getattr(analysis_context, "mask_polygon", None) or []
            ),
            mask_polygon=list(
                getattr(analysis_context, "channel_polygon", None)
                or getattr(analysis_context, "mask_polygon", None)
                or []
            ),
            wall_lines=list(getattr(analysis_context, "wall_lines", []) or []),
            width_measurement_line=getattr(
                analysis_context,
                "width_measurement_line",
                None,
            ),
            calibration_slice_pos=_to_optional_float(
                getattr(analysis_context, "calibration_slice_pos", None)
            ),
            scale_bar=getattr(analysis_context, "scale_bar", None),
            metadata=dict(getattr(analysis_context, "metadata", {}) or {}),
        )

    def contains_point(self, point: Tuple[float, float]) -> bool:
        if not self.has_geometry:
            return False
        polygon = self.mask_polygon or []
        normalized = _normalize_polygon(polygon)
        if len(normalized) < 3:
            return False

        x, y = point
        x = float(x)
        y = float(y)

        for index in range(len(normalized)):
            x1, y1 = normalized[index]
            x2, y2 = normalized[(index + 1) % len(normalized)]
            if _point_on_segment((x, y), (x1, y1), (x2, y2)):
                return True

        inside = False
        for index in range(len(normalized)):
            x1, y1 = normalized[index]
            x2, y2 = normalized[(index + 1) % len(normalized)]
            if (y1 > y) != (y2 > y):
                x_cross = (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1
                if x < x_cross:
                    inside = not inside
        return inside


def _normalize_polygon(polygon):
    normalized = []
    for vertex in polygon:
        try:
            px, py = vertex
            normalized.append((float(px), float(py)))
        except (TypeError, ValueError):
            return []
    return normalized


def _point_on_segment(point, start, end, eps: float = 1e-6) -> bool:
    x, y = point
    x1, y1 = start
    x2, y2 = end
    cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
    if abs(cross) > eps:
        return False

    min_x = min(x1, x2) - eps
    max_x = max(x1, x2) + eps
    min_y = min(y1, y2) - eps
    max_y = max(y1, y2) + eps
    return min_x <= x <= max_x and min_y <= y <= max_y


def _to_optional_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_optional_bool(value):
    if value is None:
        return None
    return bool(value)
