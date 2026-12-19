from __future__ import annotations

import math
from typing import Any, Dict, Optional

import cv2
import numpy as np


REQUIRED_DETECTION_KEYS = {
    "center_x",
    "center_y",
    "diameter_px",
    "diameter_um",
    "bbox",
    "contour",
    "tag",
    "area",
    "aspect_ratio",
    "confidence",
    "meta",
}

TAG_COLORS = {
    "SPHERE": (0, 255, 0),
    "SQUEEZED": (0, 255, 255),
    "PLUG": (0, 0, 255),
    "UNKNOWN": (255, 255, 255),
}


def get_um_per_px(analysis_context) -> float:
    value = getattr(analysis_context, "um_per_pixel", None)
    if value is None:
        return 1.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


def classify_geometry_tag(aspect_ratio: float) -> str:
    try:
        ratio = float(aspect_ratio)
    except (TypeError, ValueError):
        return "UNKNOWN"
    if not np.isfinite(ratio) or ratio <= 0:
        return "UNKNOWN"
    if ratio < 1.2:
        return "SPHERE"
    if ratio < 2.0:
        return "SQUEEZED"
    return "PLUG"


def normalize_contour(contour: Any) -> np.ndarray:
    if contour is None:
        raise ValueError("Contour must not be None.")
    array = np.asarray(contour)
    if array.size == 0:
        raise ValueError("Contour must not be empty.")
    if array.ndim == 1:
        if array.size % 2 != 0:
            raise ValueError("1D contour must contain an even number of values.")
        array = array.reshape(-1, 2)
    if array.ndim == 2 and array.shape[1] == 2:
        array = array.reshape(-1, 1, 2)
    if array.ndim != 3 or array.shape[1:] != (1, 2):
        raise ValueError(f"Unsupported contour shape: {array.shape}")
    return np.round(array).astype(np.int32)


def center_in_mask(calibrator_view, h: int, w: int, cx: float, cy: float):
    if calibrator_view is None or not hasattr(calibrator_view, "get_mask_points"):
        return True, None
    strict_channel_mask = calibrator_view.get_mask_points(h, w)
    if strict_channel_mask is None:
        return True, None
    valid = cv2.pointPolygonTest(
        normalize_contour(strict_channel_mask),
        (float(cx), float(cy)),
        False,
    ) >= 0
    return bool(valid), normalize_contour(strict_channel_mask)


def _compute_diameter_px(area: float) -> float:
    return float(2.0 * math.sqrt(max(area, 0.0) / math.pi))


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _build_meta(
    source: str,
    algorithm_group: str,
    area_type: str,
    runtime_recommendation: str,
    channel_valid_hint: bool,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    meta = {
        "source": source,
        "algorithm_group": algorithm_group,
        "area_type": area_type,
        "channel_valid_hint": bool(channel_valid_hint),
        "runtime_recommendation": runtime_recommendation,
    }
    if extra_meta:
        meta.update(extra_meta)
    return meta


def _build_detection(
    *,
    contour: np.ndarray,
    cx: float,
    cy: float,
    area: float,
    bbox: tuple[int, int, int, int],
    aspect_ratio: float,
    analysis_context,
    calibrator_view,
    frame_shape,
    confidence: Optional[float],
    meta: Dict[str, Any],
    tag: Optional[str] = None,
) -> Dict[str, Any]:
    h = int(frame_shape[0]) if frame_shape is not None else bbox[1] + bbox[3]
    w = int(frame_shape[1]) if frame_shape is not None else bbox[0] + bbox[2]
    channel_valid, _ = center_in_mask(calibrator_view, h, w, cx, cy)
    meta = dict(meta)
    meta["channel_valid_hint"] = bool(channel_valid)
    final_tag = tag or classify_geometry_tag(aspect_ratio)
    diameter_px = _compute_diameter_px(area)
    diameter_um = float(diameter_px * get_um_per_px(analysis_context))
    detection = {
        "center_x": float(cx),
        "center_y": float(cy),
        "diameter_px": float(diameter_px),
        "diameter_um": float(diameter_um),
        "bbox": tuple(int(value) for value in bbox),
        "contour": normalize_contour(contour),
        "tag": final_tag,
        "area": float(area),
        "aspect_ratio": float(aspect_ratio),
        "confidence": _safe_float(confidence),
        "meta": meta,
    }
    validate_detection_schema(detection)
    return detection


def make_detection_from_contour(
    contour: Any,
    *,
    source: str,
    analysis_context,
    calibrator_view,
    frame_shape,
    confidence: Optional[float] = None,
    meta: Optional[Dict[str, Any]] = None,
    area_mode: str = "convex_hull",
    algorithm_group: str = "traditional",
    runtime_recommendation: str = "live_conditional",
) -> Optional[Dict[str, Any]]:
    normalized = normalize_contour(contour)
    raw_area = float(cv2.contourArea(normalized))
    hull = cv2.convexHull(normalized)
    hull_area = float(cv2.contourArea(hull))
    if area_mode == "raw_contour":
        area = raw_area
        area_type = "raw_contour"
        working_contour = normalized
    else:
        area = hull_area
        area_type = "convex_hull"
        working_contour = hull
    if area <= 0:
        return None
    moments = cv2.moments(working_contour)
    if moments["m00"] == 0:
        return None
    cx = moments["m10"] / moments["m00"]
    cy = moments["m01"] / moments["m00"]
    x, y, w, h = cv2.boundingRect(working_contour)
    minor_axis = float(max(1, min(w, h)))
    major_axis = float(max(w, h))
    aspect_ratio = major_axis / minor_axis
    return _build_detection(
        contour=working_contour,
        cx=cx,
        cy=cy,
        area=area,
        bbox=(x, y, w, h),
        aspect_ratio=aspect_ratio,
        analysis_context=analysis_context,
        calibrator_view=calibrator_view,
        frame_shape=frame_shape,
        confidence=confidence,
        meta=_build_meta(
            source=source,
            algorithm_group=algorithm_group,
            area_type=area_type,
            runtime_recommendation=runtime_recommendation,
            channel_valid_hint=True,
            extra_meta=meta,
        ),
    )


def make_detection_from_circle(
    cx: float,
    cy: float,
    radius_px: float,
    *,
    source: str,
    analysis_context,
    calibrator_view,
    frame_shape,
    confidence: Optional[float] = None,
    meta: Optional[Dict[str, Any]] = None,
    runtime_recommendation: str = "live_conditional",
    algorithm_group: str = "traditional",
    point_count: int = 32,
) -> Optional[Dict[str, Any]]:
    radius = float(radius_px)
    if radius <= 0:
        return None
    angles = np.linspace(0.0, 2.0 * math.pi, num=max(8, point_count), endpoint=False)
    contour = np.array(
        [
            [cx + radius * math.cos(angle), cy + radius * math.sin(angle)]
            for angle in angles
        ],
        dtype=np.float32,
    )
    bbox = (
        int(round(cx - radius)),
        int(round(cy - radius)),
        int(round(2.0 * radius)),
        int(round(2.0 * radius)),
    )
    return _build_detection(
        contour=normalize_contour(contour),
        cx=float(cx),
        cy=float(cy),
        area=float(math.pi * radius * radius),
        bbox=bbox,
        aspect_ratio=1.0,
        analysis_context=analysis_context,
        calibrator_view=calibrator_view,
        frame_shape=frame_shape,
        confidence=confidence,
        meta=_build_meta(
            source=source,
            algorithm_group=algorithm_group,
            area_type="hough_circle",
            runtime_recommendation=runtime_recommendation,
            channel_valid_hint=True,
            extra_meta=meta,
        ),
    )


def make_detection_from_bbox_xyxy(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    source: str,
    analysis_context,
    calibrator_view,
    frame_shape,
    confidence: Optional[float] = None,
    meta: Optional[Dict[str, Any]] = None,
    runtime_recommendation: str = "pretrained_domain_mismatch",
    algorithm_group: str = "pretrained_dl",
) -> Optional[Dict[str, Any]]:
    width = max(0.0, float(x2) - float(x1))
    height = max(0.0, float(y2) - float(y1))
    if width <= 0 or height <= 0:
        return None
    contour = np.array(
        [
            [x1, y1],
            [x1 + width, y1],
            [x1 + width, y1 + height],
            [x1, y1 + height],
        ],
        dtype=np.float32,
    )
    area = float(width * height)
    aspect_ratio = float(max(width, height) / max(1.0, min(width, height)))
    return _build_detection(
        contour=normalize_contour(contour),
        cx=float(x1) + width / 2.0,
        cy=float(y1) + height / 2.0,
        area=area,
        bbox=(int(round(x1)), int(round(y1)), int(round(width)), int(round(height))),
        aspect_ratio=aspect_ratio,
        analysis_context=analysis_context,
        calibrator_view=calibrator_view,
        frame_shape=frame_shape,
        confidence=confidence,
        meta=_build_meta(
            source=source,
            algorithm_group=algorithm_group,
            area_type="bbox_proxy",
            runtime_recommendation=runtime_recommendation,
            channel_valid_hint=True,
            extra_meta=meta,
        ),
    )


def make_detection_from_blob(
    cy: float,
    cx: float,
    sigma_or_radius: float,
    *,
    source: str,
    analysis_context,
    calibrator_view,
    frame_shape,
    confidence: Optional[float] = None,
    meta: Optional[Dict[str, Any]] = None,
    runtime_recommendation: str = "live_conditional",
    algorithm_group: str = "traditional",
    radius_mode: str = "log_sigma",
) -> Optional[Dict[str, Any]]:
    scale = float(sigma_or_radius)
    if scale <= 0:
        return None
    radius = float(math.sqrt(2.0) * scale) if radius_mode == "log_sigma" else scale
    blob_meta = dict(meta or {})
    blob_meta.setdefault("blob_radius_px", float(radius))
    blob_meta.setdefault("blob_scale_input", float(scale))
    return make_detection_from_circle(
        cx=float(cx),
        cy=float(cy),
        radius_px=radius,
        source=source,
        analysis_context=analysis_context,
        calibrator_view=calibrator_view,
        frame_shape=frame_shape,
        confidence=confidence,
        meta=_build_meta(
            source=source,
            algorithm_group=algorithm_group,
            area_type="blob_sigma",
            runtime_recommendation=runtime_recommendation,
            channel_valid_hint=True,
            extra_meta=blob_meta,
        ),
        runtime_recommendation=runtime_recommendation,
        algorithm_group=algorithm_group,
    )


def draw_detection_overlay(output: np.ndarray, detection: Dict[str, Any]) -> np.ndarray:
    if output is None:
        raise ValueError("Output image must not be None.")
    contour = normalize_contour(detection["contour"])
    tag = str(detection.get("tag") or "UNKNOWN").upper()
    color = TAG_COLORS.get(tag, TAG_COLORS["UNKNOWN"])
    cv2.drawContours(output, [contour], -1, color, 2, cv2.LINE_AA)
    cx = int(round(float(detection["center_x"])))
    cy = int(round(float(detection["center_y"])))
    cv2.circle(output, (cx, cy), 3, color, -1)
    return output


def append_detection(
    detections: list,
    detection: Optional[Dict[str, Any]],
    output: Optional[np.ndarray] = None,
    draw: bool = True,
) -> None:
    if detection is None:
        return
    detections.append(detection)
    if output is not None and draw:
        draw_detection_overlay(output, detection)


def validate_detection_schema(detection: Dict[str, Any]) -> bool:
    if not isinstance(detection, dict):
        raise TypeError("Detection must be a dict.")
    missing = REQUIRED_DETECTION_KEYS - set(detection)
    if missing:
        raise ValueError(f"Detection missing keys: {sorted(missing)}")
    bbox = detection["bbox"]
    if not (
        isinstance(bbox, tuple)
        and len(bbox) == 4
        and all(isinstance(value, (int, np.integer)) for value in bbox)
    ):
        raise ValueError("bbox must be a tuple[int, int, int, int].")
    contour = normalize_contour(detection["contour"])
    if contour.dtype != np.int32:
        raise ValueError("contour must normalize to np.int32.")
    if detection["tag"] not in {"SPHERE", "SQUEEZED", "PLUG", "UNKNOWN"}:
        raise ValueError("tag must be one of SPHERE/SQUEEZED/PLUG/UNKNOWN.")
    if not isinstance(detection["meta"], dict):
        raise ValueError("meta must be a dict.")
    return True
