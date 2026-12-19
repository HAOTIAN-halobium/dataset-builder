from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

import numpy as np

from vision_module.core.analysis_context import AnalysisContext, LegacyAnalysisContextView

from .droplet_detection_contract import normalize_contour


Point = Tuple[float, float]
Line = Tuple[Point, Point]


def build_scaled_analysis_context(
    analysis_context: Optional[AnalysisContext],
    process_scale: float,
) -> Optional[AnalysisContext]:
    if analysis_context is None:
        return None
    scale = _safe_scale(process_scale)
    if scale == 1.0:
        return analysis_context

    metadata = dict(getattr(analysis_context, "metadata", {}) or {})
    metadata.update(
        {
            "process_scale": scale,
            "working_coordinate_space": "scaled_processing_frame",
        }
    )
    return AnalysisContext(
        calibration_status=getattr(analysis_context, "calibration_status", "missing"),
        is_calibrated=bool(getattr(analysis_context, "is_calibrated", False)),
        geometry_ready=bool(getattr(analysis_context, "geometry_ready", False)),
        real_width_um=getattr(analysis_context, "real_width_um", None),
        um_per_pixel=_scale_um_per_pixel(
            getattr(analysis_context, "um_per_pixel", None),
            scale,
        ),
        channel_width_px=_scale_optional_float(
            getattr(analysis_context, "channel_width_px", None),
            scale,
        ),
        junction_pos=getattr(analysis_context, "junction_pos", None),
        flow_direction=getattr(analysis_context, "flow_direction", None),
        is_horizontal=getattr(analysis_context, "is_horizontal", None),
        channel_polygon=_scale_polygon(
            getattr(analysis_context, "channel_polygon", None),
            scale,
        ),
        mask_polygon=_scale_polygon(
            getattr(analysis_context, "mask_polygon", None),
            scale,
        ),
        wall_lines=_scale_lines(getattr(analysis_context, "wall_lines", []) or [], scale),
        width_measurement_line=_scale_line(
            getattr(analysis_context, "width_measurement_line", None),
            scale,
        ),
        calibration_slice_pos=_scale_optional_float(
            getattr(analysis_context, "calibration_slice_pos", None),
            scale,
        ),
        scale_bar=_scale_scale_bar(getattr(analysis_context, "scale_bar", None), scale),
        metadata=metadata,
    )


def build_scaled_context_view(
    analysis_context: Optional[AnalysisContext],
    process_scale: float,
) -> LegacyAnalysisContextView:
    scaled_context = build_scaled_analysis_context(analysis_context, process_scale)
    if scaled_context is None:
        scaled_context = AnalysisContext()
    return LegacyAnalysisContextView(scaled_context, calibrator_delegate=None)


def restore_detection_to_source_space(
    detection: Optional[Dict[str, Any]],
    process_scale: float,
) -> Optional[Dict[str, Any]]:
    if detection is None:
        return None
    scale = _safe_scale(process_scale)
    if scale == 1.0:
        restored = dict(detection)
        restored["meta"] = dict(restored.get("meta") or {})
        restored["meta"].update(
            {
                "process_scale": scale,
                "coordinate_restored_to_source_frame": True,
            }
        )
        return restored

    restored = dict(detection)
    restored["center_x"] = _divide_optional_float(restored.get("center_x"), scale)
    restored["center_y"] = _divide_optional_float(restored.get("center_y"), scale)
    restored["diameter_px"] = _divide_optional_float(restored.get("diameter_px"), scale)
    restored["bbox"] = _restore_bbox(restored.get("bbox"), scale)
    restored["contour"] = _restore_contour(restored.get("contour"), scale)
    restored["area"] = _restore_area(restored.get("area"), scale)
    restored["meta"] = dict(restored.get("meta") or {})
    restored["meta"].update(
        {
            "process_scale": scale,
            "coordinate_restored_to_source_frame": True,
        }
    )
    return restored


def _safe_scale(value: Any) -> float:
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return 1.0
    if scale <= 0:
        return 1.0
    return scale


def _scale_optional_float(value: Any, scale: float):
    if value is None:
        return None
    try:
        return float(value) * float(scale)
    except (TypeError, ValueError):
        return None


def _scale_um_per_pixel(value: Any, scale: float):
    if value is None:
        return None
    try:
        return float(value) / float(scale)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _divide_optional_float(value: Any, scale: float):
    if value is None:
        return None
    try:
        return float(value) / float(scale)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _scale_point(point: Any, scale: float):
    try:
        x, y = point
        return (float(x) * scale, float(y) * scale)
    except (TypeError, ValueError):
        return None


def _scale_polygon(polygon: Any, scale: float):
    if not polygon:
        return None
    scaled = []
    for point in polygon:
        scaled_point = _scale_point(point, scale)
        if scaled_point is None:
            return None
        scaled.append(scaled_point)
    return scaled


def _scale_line(line: Any, scale: float):
    if not line:
        return None
    try:
        p1, p2 = line
    except (TypeError, ValueError):
        return None
    scaled_p1 = _scale_point(p1, scale)
    scaled_p2 = _scale_point(p2, scale)
    if scaled_p1 is None or scaled_p2 is None:
        return None
    return (scaled_p1, scaled_p2)


def _scale_lines(lines: Iterable[Line], scale: float):
    scaled_lines = []
    for line in lines:
        scaled_line = _scale_line(line, scale)
        if scaled_line is not None:
            scaled_lines.append(scaled_line)
    return scaled_lines


def _scale_scale_bar(scale_bar: Any, scale: float):
    if not isinstance(scale_bar, dict):
        return scale_bar
    scaled = dict(scale_bar)
    for key in ("start_point", "end_point", "text_position"):
        if key in scaled:
            scaled[key] = _scale_point(scaled.get(key), scale)
    if "length_px" in scaled:
        scaled["length_px"] = _scale_optional_float(scaled.get("length_px"), scale)
    return scaled


def _restore_bbox(bbox: Any, scale: float):
    if bbox is None:
        return None
    try:
        x, y, w, h = bbox
        return (
            int(round(float(x) / scale)),
            int(round(float(y) / scale)),
            int(round(float(w) / scale)),
            int(round(float(h) / scale)),
        )
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _restore_contour(contour: Any, scale: float):
    if contour is None:
        return None
    try:
        array = np.asarray(contour, dtype=np.float32) / float(scale)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return normalize_contour(array)


def _restore_area(area: Any, scale: float):
    if area is None:
        return None
    try:
        return float(area) / (float(scale) * float(scale))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
