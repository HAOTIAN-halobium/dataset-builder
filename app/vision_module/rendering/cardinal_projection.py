"""Project a canonical result for drawing; never alter measurement/event data."""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from vision_module.core.vision_result import VisionResult
from vision_module.geometry.cardinal_frame import CardinalFrame


def project_result_to_source(result: VisionResult, frame: CardinalFrame) -> VisionResult:
    if frame.source_direction == "R":
        return result
    point = frame.point_from_r
    angle = {"L": 180, "T": -90, "B": 90}[frame.source_direction]
    droplets = []
    for droplet in result.droplets:
        center = (None, None) if droplet.center_x is None or droplet.center_y is None else point(droplet.center_x, droplet.center_y)
        bbox = None
        if droplet.bbox is not None:
            x, y, w, h = droplet.bbox
            a, b = point(x, y), point(x + w, y + h)
            bbox = (int(min(a[0], b[0])), int(min(a[1], b[1])), int(abs(a[0] - b[0])), int(abs(a[1] - b[1])))
        contour = None
        if droplet.contour is not None:
            contour = np.asarray([point(float(x), float(y)) for x, y in droplet.contour.reshape(-1, 2)]).reshape(droplet.contour.shape)
        droplets.append(replace(droplet, center_x=center[0], center_y=center[1], bbox=bbox, contour=contour,
            projected_orientation_deg=None if droplet.projected_orientation_deg is None else droplet.projected_orientation_deg + angle))
    overlays = []
    for primitive in result.overlay_primitives:
        if str(primitive.label or "").startswith("scale_bar"):
            rh = frame.source_height if frame.source_direction in "RL" else frame.source_width
            points = [(x, y + frame.source_height - rh) for x, y in primitive.points]
        else:
            points = [point(*p) for p in primitive.points]
        if primitive.primitive_type == "rectangle" and len(points) == 2:
            a, b = points
            points = [(min(a[0], b[0]), min(a[1], b[1])), (max(a[0], b[0]), max(a[1], b[1]))]
        overlays.append(replace(primitive, points=points,
            center=None if primitive.center is None else point(*primitive.center)))
    return replace(result, droplets=droplets, overlay_primitives=overlays)


def project_count_markers(markers: list[dict], frame: CardinalFrame) -> list[dict]:
    projected = []
    for marker in markers:
        x, y = marker.get("center_x"), marker.get("center_y")
        if x is not None and y is not None:
            x, y = frame.point_from_r(float(x), float(y))
        projected.append({**marker, "center_x": x, "center_y": y})
    return projected
