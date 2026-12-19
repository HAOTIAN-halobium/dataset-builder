# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from .generation_direction import resolve_gate_ratio_for_flow
from .static_channel_geometry import StaticChannelGeometry


Point = Tuple[float, float]


@dataclass(frozen=True)
class CountingGeometryContract:
    """
    Static geometry contract consumed by the shared counting logic.

    Combines calibrated fixed geometry with the static counting-gate definition, but owns no dynamic
    state across frames.
    """

    static_geometry: StaticChannelGeometry
    frame_height: Optional[int] = None
    frame_width: Optional[int] = None
    gate_line_ratio: Optional[float] = None
    gate_position: Optional[float] = None
    gate_points: Optional[List[Point]] = None

    @property
    def is_calibrated(self) -> bool:
        return bool(self.static_geometry.is_calibrated)

    @property
    def channel_width_px(self) -> Optional[float]:
        return self.static_geometry.channel_width_px

    @property
    def flow_direction(self) -> Optional[str]:
        return self.static_geometry.flow_direction

    @property
    def is_horizontal(self) -> Optional[bool]:
        return self.static_geometry.is_horizontal

    @property
    def mask_polygon(self):
        return self.static_geometry.mask_polygon

    @property
    def geometry_ready(self):
        return self.static_geometry.has_geometry

    def supports_channel_filtering(self) -> bool:
        return bool(self.geometry_ready and self.mask_polygon)

    def supports_counting(self) -> bool:
        return bool(
            self.geometry_ready
            and self.mask_polygon
            and self.channel_width_px is not None
            and self.flow_direction is not None
            and self.is_horizontal is not None
            and self.gate_position is not None
        )

    def contains_point(self, point) -> bool:
        return self.static_geometry.contains_point(point)


def build_counting_geometry(
    static_geometry: StaticChannelGeometry,
    frame_shape,
    gate_line_ratio,
) -> CountingGeometryContract:
    if frame_shape is None or len(frame_shape) < 2:
        return CountingGeometryContract(static_geometry=static_geometry)

    h, w = int(frame_shape[0]), int(frame_shape[1])
    ratio = _to_optional_float(gate_line_ratio)
    if (
        ratio is None
        or not static_geometry.has_geometry
        or not static_geometry.mask_polygon
        or static_geometry.is_horizontal is None
        or str(static_geometry.flow_direction or "").upper()
        not in {"R2L", "L2R", "B2T", "T2B"}
    ):
        return CountingGeometryContract(
            static_geometry=static_geometry,
            frame_height=h,
            frame_width=w,
            gate_line_ratio=ratio,
        )

    effective_ratio = resolve_gate_ratio_for_flow(
        ratio,
        static_geometry.flow_direction,
    )
    if effective_ratio is None:
        return CountingGeometryContract(
            static_geometry=static_geometry,
            frame_height=h,
            frame_width=w,
            gate_line_ratio=ratio,
        )

    if bool(static_geometry.is_horizontal):
        gate_position = float(w * effective_ratio)
        gate_points = [(gate_position, 0.0), (gate_position, float(h))]
    else:
        gate_position = float(h * effective_ratio)
        gate_points = [(0.0, gate_position), (float(w), gate_position)]

    return CountingGeometryContract(
        static_geometry=static_geometry,
        frame_height=h,
        frame_width=w,
        gate_line_ratio=ratio,
        gate_position=gate_position,
        gate_points=gate_points,
    )


def _to_optional_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
