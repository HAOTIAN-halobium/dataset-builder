from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


Point = Tuple[float, float]
Line = Tuple[Point, Point]


@dataclass(frozen=True)
class AnalysisContext:
    calibration_status: str = "missing"
    is_calibrated: bool = False
    real_width_um: Optional[float] = None
    um_per_pixel: Optional[float] = None
    channel_width_px: Optional[float] = None
    junction_pos: Optional[str] = None
    flow_direction: Optional[str] = None
    is_horizontal: Optional[bool] = None
    channel_polygon: Optional[List[Point]] = None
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
    def from_calibrator(cls, calibrator, frame_shape=None):
        if calibrator is None:
            return cls()

        state_getter = getattr(calibrator, "export_state", None)
        state: Dict[str, Any] = {}
        try:
            raw_state = state_getter() if callable(state_getter) else None
            if isinstance(raw_state, Mapping):
                state = {
                    key: value
                    for key, value in raw_state.items()
                    if isinstance(key, str)
                }
        except Exception:
            state = {}
        geometry: Dict[str, Any] = {}

        if (
            frame_shape is not None
            and len(frame_shape) >= 2
            and hasattr(calibrator, "get_calibration_geometry")
        ):
            h, w = int(frame_shape[0]), int(frame_shape[1])
            try:
                raw_geometry = calibrator.get_calibration_geometry(h, w)
                if isinstance(raw_geometry, Mapping):
                    geometry = {
                        key: value
                        for key, value in raw_geometry.items()
                        if isinstance(key, str)
                    }
            except Exception:
                geometry = {}

        if geometry:
            state.update(
                {
                    "is_calibrated": geometry.get("is_calibrated"),
                    "geometry_ready": geometry.get("geometry_ready", geometry.get("is_calibrated")),
                    "real_width_um": geometry.get("real_width_um"),
                    "um_per_pixel": geometry.get("um_per_pixel"),
                    "final_px_dist": geometry.get("channel_width_px"),
                    "junction_pos": geometry.get("junction_pos"),
                    "flow_direction": geometry.get("flow_direction"),
                    "is_horizontal": geometry.get("is_horizontal"),
                }
            )
        is_calibrated = bool(
            state.get("is_calibrated", getattr(calibrator, "is_calibrated", False))
        )
        geometry_ready = bool(state.get("geometry_ready", is_calibrated))
        calibration_status = "calibrated" if is_calibrated else "pixel_geometry" if geometry_ready else "not_calibrated"

        return cls(
            calibration_status=calibration_status,
            geometry_ready=geometry_ready,
            is_calibrated=is_calibrated,
            real_width_um=_to_optional_float(state.get("real_width_um", getattr(calibrator, "real_width_um", None))),
            um_per_pixel=(
                _to_optional_float(state.get("um_per_pixel", getattr(calibrator, "um_per_pixel", None)))
                if is_calibrated
                else None
            ),
            channel_width_px=(
                _to_optional_float(state.get("final_px_dist", getattr(calibrator, "final_px_dist", None)))
                if geometry_ready
                else None
            ),
            junction_pos=state.get("junction_pos", getattr(calibrator, "junction_pos", None)),
            flow_direction=state.get("flow_direction", getattr(calibrator, "flow_direction", None)),
            is_horizontal=_to_optional_bool(state.get("is_horizontal", getattr(calibrator, "is_horizontal", None))),
            channel_polygon=geometry.get("channel_polygon"),
            mask_polygon=geometry.get("mask_polygon"),
            wall_lines=list(geometry.get("wall_lines", []) or []),
            width_measurement_line=geometry.get("width_measurement_line"),
            calibration_slice_pos=geometry.get("calibration_slice_pos"),
            scale_bar=geometry.get("scale_bar"),
            metadata={
                "calibrator_class": calibrator.__class__.__name__,
                "geometry_available": bool(geometry),
            },
        )


class LegacyAnalysisContextView:
    """
    Compatibility view that exposes the legacy calibrator shape while carrying a
    standardized immutable analysis context.
    """

    def __init__(self, context: AnalysisContext, calibrator_delegate=None):
        self.context = context
        self._delegate = calibrator_delegate

        self.is_calibrated = bool(context.is_calibrated)
        self.geometry_ready = context.has_geometry
        self.real_width_um = context.real_width_um
        self.um_per_pixel = context.um_per_pixel if context.um_per_pixel is not None else 1.0
        self.final_px_dist = (
            context.channel_width_px if context.channel_width_px is not None else 100.0
        )
        self.junction_pos = context.junction_pos
        self.flow_direction = context.flow_direction
        self.is_horizontal = context.is_horizontal

    def get_mask_points(self, h, w):
        polygon = self.context.mask_polygon
        if not polygon:
            return None
        try:
            return np.asarray(
                [[int(round(float(x))), int(round(float(y)))] for x, y in polygon],
                dtype=np.int32,
            )
        except (TypeError, ValueError):
            return None

    def get_calibration_geometry(self, h, w):
        return {
            "is_calibrated": self.context.is_calibrated,
            "geometry_ready": self.context.has_geometry,
            "real_width_um": self.context.real_width_um,
            "junction_pos": self.context.junction_pos,
            "flow_direction": self.context.flow_direction,
            "is_horizontal": self.context.is_horizontal,
            "channel_polygon": self.context.channel_polygon,
            "channel_width_px": self.context.channel_width_px,
            "um_per_pixel": self.context.um_per_pixel,
            "mask_polygon": self.context.mask_polygon,
            "wall_lines": self.context.wall_lines,
            "width_measurement_line": self.context.width_measurement_line,
            "calibration_slice_pos": self.context.calibration_slice_pos,
            "scale_bar": self.context.scale_bar,
        }

    def get_overlay_primitives(self, h, w):
        if self._delegate is not None and hasattr(self._delegate, "get_overlay_primitives"):
            try:
                return self._delegate.get_overlay_primitives(h, w) or []
            except Exception:
                return []
        return []

    def draw_calibration_ui(self, frame):
        if self._delegate is not None and hasattr(self._delegate, "draw_calibration_ui"):
            try:
                return self._delegate.draw_calibration_ui(frame)
            except Exception:
                return frame
        return frame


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
