from typing import Optional, Tuple

import cv2
import numpy as np


TAG_DROPLET_COLORS = {
    "SPHERE": (0, 255, 0),
    "SQUEEZED": (0, 255, 255),
    "PLUG": (0, 0, 255),
}
DEFAULT_DROPLET_COLOR = (0, 255, 255)
DEFAULT_CENTER_COLOR = (0, 255, 255)
DEFAULT_TEXT_COLOR = (190, 120, 45)
DEFAULT_TEXT_OUTLINE_COLOR = (32, 32, 32)
CALIBRATED_GUIDE_LABELS = {"analysis_roi", "channel_wall", "channel_width", "channel_mask"}


def render_vision_overlay(
    frame,
    result,
    *,
    draw_droplets=True,
    draw_primitives=True,
    draw_labels=True,
    guides_confirmed=False,
    copy=True,
):
    """Render structured VisionResult overlays onto a BGR display frame."""
    output = _prepare_display_frame(frame, copy=copy)

    if result is None:
        return output

    if draw_primitives:
        primitives = list(getattr(result, "overlay_primitives", []) or [])
        # Geometry can exist in a candidate preview before operator confirmation.
        calibrated = bool(guides_confirmed)
        guides = [item for item in primitives if calibrated and getattr(item, "label", None) in CALIBRATED_GUIDE_LABELS]
        if guides:
            # One display-only blend for all guides, rather than a full-frame
            # copy per line. Source pixels and scientific result objects stay intact.
            guide_layer = output.copy()
            for primitive in guides:
                _draw_primitive(guide_layer, primitive)
            cv2.addWeighted(guide_layer, 0.35, output, 0.65, 0, dst=output)
        for primitive in primitives:
            if calibrated and getattr(primitive, "label", None) in CALIBRATED_GUIDE_LABELS:
                continue
            _draw_primitive(output, primitive)

    if draw_droplets:
        for droplet in getattr(result, "droplets", []) or []:
            _draw_droplet(output, droplet, draw_labels=draw_labels)

    return output


def _prepare_display_frame(frame, *, copy: bool) -> np.ndarray:
    if frame is None:
        raise ValueError("frame must not be None")

    image = np.asarray(frame)

    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)

    if image.ndim == 3 and image.shape[2] == 1:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)

    if image.ndim == 3 and image.shape[2] == 3:
        return image.copy() if copy else image

    raise ValueError(
        "frame must have shape (H, W), (H, W, 1), or (H, W, 3)"
    )


def _draw_droplet(frame: np.ndarray, droplet, *, draw_labels: bool) -> None:
    if droplet is None:
        return
    tag = _resolve_operational_tag(getattr(droplet, "tag", None))
    if tag is None:
        return

    bbox = _to_bbox(getattr(droplet, "bbox", None))
    center = _to_point(
        (
            getattr(droplet, "center_x", None),
            getattr(droplet, "center_y", None),
        )
    )
    droplet_color = TAG_DROPLET_COLORS.get(tag, DEFAULT_DROPLET_COLOR)

    if _draw_oriented_geometry(frame, droplet, center, droplet_color):
        pass
    elif bbox is not None:
        x, y, w, h = bbox
        cv2.rectangle(
            frame,
            (x, y),
            (x + w, y + h),
            droplet_color,
            1,
            cv2.LINE_AA,
        )

    if center is not None:
        cv2.circle(frame, center, 3, droplet_color, -1, cv2.LINE_AA)

    if not draw_labels:
        return

    label = _make_droplet_label(droplet)
    if not label:
        return

    if bbox is not None:
        label_position = (bbox[0], max(12, bbox[1] - 5))
    elif center is not None:
        label_position = (center[0] + 5, max(12, center[1] - 5))
    else:
        return

    _draw_text(
        frame,
        label,
        label_position,
        DEFAULT_TEXT_COLOR,
        1,
        outline_color=DEFAULT_TEXT_OUTLINE_COLOR,
    )


def _draw_oriented_geometry(frame, droplet, center, color) -> bool:
    if center is None or not bool(getattr(droplet, "geometry_valid", False)):
        return False
    orientation = _to_float(getattr(droplet, "projected_orientation_deg", None))
    major = _to_float(getattr(droplet, "projected_major_axis_px", None))
    minor = _to_float(getattr(droplet, "projected_minor_axis_px", None))
    if orientation is None or major is None or minor is None or major <= 0 or minor <= 0:
        return False
    if major / max(minor, 1e-9) < 1.03:
        return False
    box = cv2.boxPoints((center, (major, minor), orientation))
    polygon = np.round(box).astype(np.int32).reshape((-1, 1, 2))
    cv2.polylines(frame, [polygon], True, color, 1, cv2.LINE_AA)
    return True


def _make_droplet_label(droplet) -> str:
    droplet_id = getattr(droplet, "id", None)
    if droplet_id is None:
        meta = dict(getattr(droplet, "meta", {}) or {})
        droplet_id = meta.get("track_id")
    droplet_id = _to_positive_int(droplet_id)
    return "" if droplet_id is None else f"#{droplet_id}"


def _resolve_operational_tag(tag_value) -> Optional[str]:
    tag = str(tag_value or "").strip().upper()
    if tag in TAG_DROPLET_COLORS:
        return tag
    return None


def _draw_primitive(frame: np.ndarray, primitive) -> None:
    if primitive is None:
        return

    try:
        meta = getattr(primitive, "meta", {}) or {}
        if meta.get("official_display_visible", True) is False:
            return

        primitive_type = str(
            getattr(primitive, "primitive_type", "") or ""
        ).lower()
        points = [
            point
            for point in (
                _to_point(value)
                for value in (getattr(primitive, "points", []) or [])
            )
            if point is not None
        ]
        center = _to_point(getattr(primitive, "center", None))
        color = _to_color(getattr(primitive, "color", None))
        thickness = _to_thickness(getattr(primitive, "thickness", None))

        if str(getattr(primitive, "label", "") or "").startswith("scale_bar"):
            # Ruler and text share red interiors and a thin dark outline.
            # Geometry, units and the text anchor are unchanged.
            if primitive_type == "line" and len(points) >= 2:
                cv2.line(frame, points[0], points[1], (32, 32, 32), 3, cv2.LINE_AA)
                cv2.line(frame, points[0], points[1], (0, 0, 255), 1, cv2.LINE_AA)
            elif primitive_type == "text" and points:
                _draw_text(frame, str(getattr(primitive, "text", "") or ""), points[0],
                           (0, 0, 255), 1, outline_color=(32, 32, 32), font_scale=0.55)
            return

        if primitive_type == "line" and len(points) >= 2:
            cv2.line(frame, points[0], points[1], color, thickness, cv2.LINE_AA)
        elif primitive_type == "polygon" and len(points) >= 3:
            polygon = np.asarray(points, dtype=np.int32).reshape((-1, 1, 2))
            if bool(meta.get("fill", False)):
                cv2.fillPoly(frame, [polygon], color, cv2.LINE_AA)
            else:
                cv2.polylines(
                    frame, [polygon], True, color, thickness, cv2.LINE_AA
                )
        elif primitive_type == "circle" and center is not None:
            radius = _to_positive_int(getattr(primitive, "radius", None))
            if radius is not None:
                cv2.circle(frame, center, radius, color, thickness, cv2.LINE_AA)
        elif primitive_type == "rectangle":
            rectangle = _primitive_rectangle(points, meta)
            if rectangle is not None:
                cv2.rectangle(
                    frame,
                    rectangle[0],
                    rectangle[1],
                    color,
                    thickness,
                    cv2.LINE_AA,
                )
        elif primitive_type == "text":
            text = getattr(primitive, "text", None)
            if text is None:
                text = getattr(primitive, "label", None)
            position = points[0] if points else center
            if text is not None and position is not None:
                _draw_text(frame, str(text), position, color, thickness)
    except (TypeError, ValueError, OverflowError, cv2.error):
        # A malformed UI-only primitive must not prevent the frame from rendering.
        return


def _primitive_rectangle(points, meta):
    if len(points) >= 2:
        return points[0], points[1]

    bbox = _to_bbox(meta.get("bbox"))
    if bbox is None:
        return None

    x, y, w, h = bbox
    return (x, y), (x + w, y + h)


def _draw_text(
    frame,
    text: str,
    position,
    color,
    thickness: int,
    *,
    outline_color=None,
    font_scale=0.45,
) -> None:
    if outline_color is not None:
        # Display-only outline; numerical values and anchor points are unchanged.
        cv2.putText(
            frame,
            text,
            position,
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            outline_color,
            max(2, thickness + 1),
            cv2.LINE_AA,
        )
    cv2.putText(
        frame,
        text,
        position,
        cv2.FONT_HERSHEY_SIMPLEX,
        font_scale,
        color,
        max(1, thickness),
        cv2.LINE_AA,
    )


def _to_point(value) -> Optional[Tuple[int, int]]:
    if value is None:
        return None

    try:
        if len(value) != 2 or value[0] is None or value[1] is None:
            return None
        return int(round(float(value[0]))), int(round(float(value[1])))
    except (TypeError, ValueError, OverflowError):
        return None


def _to_bbox(value):
    if value is None:
        return None

    try:
        if len(value) != 4:
            return None
        x, y, width, height = (int(round(float(item))) for item in value)
        if width < 0 or height < 0:
            return None
        return x, y, width, height
    except (TypeError, ValueError, OverflowError):
        return None


def _to_color(value) -> Tuple[int, int, int]:
    try:
        if value is None or len(value) != 3:
            return DEFAULT_DROPLET_COLOR
        return (
            max(0, min(255, int(value[0]))),
            max(0, min(255, int(value[1]))),
            max(0, min(255, int(value[2]))),
        )
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_DROPLET_COLOR


def _to_thickness(value) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError, OverflowError):
        return 1


def _to_positive_int(value):
    try:
        result = int(round(float(value)))
        return result if result >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _to_float(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
