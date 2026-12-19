"""Low-cost outer-boundary recovery for near-wall sphere recipes."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np


BoundaryRecord = Dict[str, Any]


def resolve_seeded_physical_boundaries(
    gray: np.ndarray,
    contours: Sequence[np.ndarray],
    polygon,
    channel_width_px: Optional[float],
    params: Optional[Dict[str, Any]] = None,
) -> Tuple[List[BoundaryRecord], List[np.ndarray], Dict[str, Any]]:
    """Resolve one physical outer boundary from each compact in-channel seed.

    The resolver samples only short radial profiles around coarse contour
    centres. It therefore avoids a second full-frame segmentation pass while
    distinguishing the bright-centre/dark-ring/bright-background transitions.
    """

    values = dict(params or {})
    width = _positive_float(channel_width_px)
    polygon_array = _polygon_array(polygon)
    if width is None or polygon_array is None:
        return [], [], _metadata("calibrated_geometry_unavailable")

    seed_records = _build_seed_records(contours, polygon_array, width, values)
    groups = _group_seed_records(
        seed_records,
        max(2.0, width * float(values.get("physical_seed_group_ratio", 0.18))),
    )

    resolved: List[BoundaryRecord] = []
    uncertain: List[Tuple[np.ndarray, Tuple[float, float]]] = []
    for group in groups:
        seed_center = _robust_seed_center(group)
        boundary = _fit_outer_boundary(gray, seed_center, width, values)
        if boundary is None:
            fallback = max(group, key=lambda item: float(item["area"]))
            uncertain.append((fallback["contour"], seed_center))
            continue
        resolved.append(boundary)

    resolved, duplicate_count = _deduplicate_resolved(
        resolved,
        max(2.0, width * float(values.get("physical_boundary_dedup_ratio", 0.22))),
    )
    uncertain_contours = _deduplicate_uncertain(
        uncertain,
        resolved,
        max(2.0, width * float(values.get("physical_boundary_dedup_ratio", 0.22))),
    )
    return resolved, uncertain_contours, {
        "enabled": True,
        "reason": "seeded_radial_outer_boundary",
        "input_contour_count": len(contours),
        "seed_count": len(seed_records),
        "seed_group_count": len(groups),
        "resolved_count": len(resolved),
        "uncertain_count": len(uncertain_contours),
        "suppressed_duplicate_count": int(duplicate_count),
        "radial_sample_count": int(values.get("physical_boundary_angle_samples", 24)),
    }


def _build_seed_records(contours, polygon_array, width: float, values) -> List[BoundaryRecord]:
    min_area = max(1.0, float(values.get("min_area", 300)))
    min_short = width * float(values.get("physical_seed_min_short_ratio", 0.12))
    max_span = width * float(values.get("physical_seed_max_span_ratio", 1.35))
    records: List[BoundaryRecord] = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        if area < min_area:
            continue
        x, y, bbox_width, bbox_height = cv2.boundingRect(contour)
        if min(bbox_width, bbox_height) < min_short:
            continue
        if max(bbox_width, bbox_height) > max_span:
            continue
        moments = cv2.moments(contour)
        if moments["m00"] == 0:
            continue
        center = (
            float(moments["m10"] / moments["m00"]),
            float(moments["m01"] / moments["m00"]),
        )
        if cv2.pointPolygonTest(polygon_array, center, False) < 0:
            continue
        records.append(
            {
                "contour": np.asarray(contour, dtype=np.int32),
                "center": center,
                "area": area,
                "bbox": (x, y, bbox_width, bbox_height),
            }
        )
    return records


def _group_seed_records(records: Sequence[BoundaryRecord], distance_limit: float):
    cell_size = max(1.0, float(distance_limit))
    groups: List[List[BoundaryRecord]] = []
    cells: Dict[Tuple[int, int], List[int]] = {}
    for record in sorted(records, key=lambda item: item["center"][0]):
        center_x, center_y = record["center"]
        cell = (int(np.floor(center_x / cell_size)), int(np.floor(center_y / cell_size)))
        target_index = None
        target_distance = None
        for offset_x in (-1, 0, 1):
            for offset_y in (-1, 0, 1):
                for group_index in cells.get((cell[0] + offset_x, cell[1] + offset_y), []):
                    group_center = _robust_seed_center(groups[group_index])
                    distance = float(
                        np.hypot(center_x - group_center[0], center_y - group_center[1])
                    )
                    if distance <= distance_limit and (
                        target_distance is None or distance < target_distance
                    ):
                        target_index = group_index
                        target_distance = distance
        if target_index is None:
            groups.append([record])
            cells.setdefault(cell, []).append(len(groups) - 1)
        else:
            groups[target_index].append(record)
    return groups


def _robust_seed_center(group: Sequence[BoundaryRecord]) -> Tuple[float, float]:
    centers = np.asarray([item["center"] for item in group], dtype=np.float32)
    return float(np.median(centers[:, 0])), float(np.median(centers[:, 1]))


def _fit_outer_boundary(
    gray: np.ndarray,
    seed_center: Tuple[float, float],
    width: float,
    values: Dict[str, Any],
) -> Optional[BoundaryRecord]:
    angle_count = max(12, int(values.get("physical_boundary_angle_samples", 24)))
    min_radius = max(3, int(round(width * float(values.get("physical_radius_min_ratio", 0.16)))))
    max_radius = max(
        min_radius + 4,
        int(round(width * float(values.get("physical_radius_max_ratio", 0.68)))),
    )
    radii = np.arange(min_radius, max_radius + 1, dtype=np.float32)
    angles = np.linspace(0.0, 2.0 * np.pi, angle_count, endpoint=False, dtype=np.float32)
    cosines = np.cos(angles)[:, None]
    sines = np.sin(angles)[:, None]
    x_values = np.rint(seed_center[0] + cosines * radii[None, :]).astype(np.int32)
    y_values = np.rint(seed_center[1] + sines * radii[None, :]).astype(np.int32)
    valid = (
        (x_values >= 0)
        & (x_values < gray.shape[1])
        & (y_values >= 0)
        & (y_values < gray.shape[0])
    )
    x_values = np.clip(x_values, 0, gray.shape[1] - 1)
    y_values = np.clip(y_values, 0, gray.shape[0] - 1)
    profiles = gray[y_values, x_values].astype(np.float32)
    profiles = cv2.blur(profiles, (3, 1))
    gradient = profiles[:, 2:] - profiles[:, :-2]

    min_contrast = float(values.get("physical_boundary_min_contrast", 5.0))
    min_ring_gap = max(1, int(values.get("physical_boundary_min_ring_gap_px", 3)))
    detected_radii: List[float] = []
    detected_angles: List[float] = []
    detected_scores: List[float] = []
    for angle_index in range(angle_count):
        valid_gradient = valid[angle_index, 1:-1]
        if not np.any(valid_gradient):
            continue
        row = gradient[angle_index].copy()
        row[~valid_gradient] = 0.0
        negative_index = int(np.argmin(row))
        if row[negative_index] > -min_contrast:
            continue
        positive_start = negative_index + min_ring_gap
        if positive_start >= row.size:
            continue
        positive_offset = int(np.argmax(row[positive_start:]))
        positive_index = positive_start + positive_offset
        positive_score = float(row[positive_index])
        if positive_score < min_contrast:
            continue
        detected_radii.append(float(radii[min(positive_index + 1, radii.size - 1)]))
        detected_angles.append(float(angles[angle_index]))
        detected_scores.append(positive_score)

    minimum_coverage = float(values.get("physical_boundary_min_coverage", 0.45))
    if len(detected_radii) < max(8, int(np.ceil(angle_count * minimum_coverage))):
        return None

    radii_array = np.asarray(detected_radii, dtype=np.float32)
    median_radius = float(np.median(radii_array))
    tolerance = max(
        4.0,
        width * float(values.get("physical_boundary_radius_tolerance_ratio", 0.16)),
    )
    keep = np.abs(radii_array - median_radius) <= tolerance
    if int(np.count_nonzero(keep)) < max(8, int(np.ceil(angle_count * minimum_coverage))):
        return None

    kept_radii = radii_array[keep]
    kept_angles = np.asarray(detected_angles, dtype=np.float32)[keep]
    points = np.column_stack(
        (
            seed_center[0] + np.cos(kept_angles) * kept_radii,
            seed_center[1] + np.sin(kept_angles) * kept_radii,
        )
    ).astype(np.float32)
    if len(points) < 5:
        return None
    ellipse = cv2.fitEllipse(points.reshape((-1, 1, 2)))
    center, axes, angle = ellipse
    minor_axis = float(min(axes))
    major_axis = float(max(axes))
    if minor_axis < width * float(values.get("physical_boundary_min_minor_ratio", 0.45)):
        return None
    if major_axis > width * float(values.get("physical_boundary_max_major_ratio", 1.30)):
        return None
    if major_axis / max(1.0, minor_axis) > float(
        values.get("physical_boundary_max_aspect_ratio", 1.45)
    ):
        return None
    center_shift = float(np.hypot(center[0] - seed_center[0], center[1] - seed_center[1]))
    if center_shift > width * float(values.get("physical_boundary_max_center_shift_ratio", 0.14)):
        return None

    contour = np.asarray(
        cv2.ellipse2Poly(
            (int(round(center[0])), int(round(center[1]))),
            (max(1, int(round(axes[0] / 2.0))), max(1, int(round(axes[1] / 2.0)))),
            int(round(angle)),
            0,
            360,
            10,
        ),
        dtype=np.int32,
    ).reshape((-1, 1, 2))
    return {
        "contour": contour.astype(np.int32),
        "center": (float(center[0]), float(center[1])),
        "score": float(np.mean(np.asarray(detected_scores, dtype=np.float32)[keep])),
        "coverage": float(np.count_nonzero(keep) / angle_count),
        "seed_center": tuple(float(item) for item in seed_center),
        "method": "seeded_radial_outer_boundary",
    }


def _deduplicate_resolved(records, distance_limit: float):
    kept: List[BoundaryRecord] = []
    cells: Dict[Tuple[int, int], List[int]] = {}
    cell_size = max(1.0, float(distance_limit))
    suppressed = 0
    for record in sorted(records, key=lambda item: item["score"], reverse=True):
        center_x, center_y = record["center"]
        cell = (int(np.floor(center_x / cell_size)), int(np.floor(center_y / cell_size)))
        nearby_indices = []
        for offset_x in (-1, 0, 1):
            for offset_y in (-1, 0, 1):
                nearby_indices.extend(
                    cells.get((cell[0] + offset_x, cell[1] + offset_y), [])
                )
        if any(
            np.hypot(
                center_x - kept[index]["center"][0],
                center_y - kept[index]["center"][1],
            ) <= distance_limit
            for index in nearby_indices
        ):
            suppressed += 1
            continue
        kept.append(record)
        cells.setdefault(cell, []).append(len(kept) - 1)
    return kept, suppressed


def _deduplicate_uncertain(uncertain, resolved, distance_limit: float):
    kept: List[Tuple[np.ndarray, Tuple[float, float]]] = []
    cell_size = max(1.0, float(distance_limit))
    resolved_cells: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    uncertain_cells: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    for item in resolved:
        center = item["center"]
        cell = (int(np.floor(center[0] / cell_size)), int(np.floor(center[1] / cell_size)))
        resolved_cells.setdefault(cell, []).append(center)

    for contour, center in uncertain:
        cell = (int(np.floor(center[0] / cell_size)), int(np.floor(center[1] / cell_size)))
        nearby = []
        for offset_x in (-1, 0, 1):
            for offset_y in (-1, 0, 1):
                neighbour = (cell[0] + offset_x, cell[1] + offset_y)
                nearby.extend(resolved_cells.get(neighbour, []))
                nearby.extend(uncertain_cells.get(neighbour, []))
        if any(
            np.hypot(center[0] - other[0], center[1] - other[1]) <= distance_limit
            for other in nearby
        ):
            continue
        kept.append((contour, center))
        uncertain_cells.setdefault(cell, []).append(center)
    return [item[0] for item in kept]


def _metadata(reason: str) -> Dict[str, Any]:
    return {
        "enabled": False,
        "reason": reason,
        "input_contour_count": 0,
        "seed_count": 0,
        "seed_group_count": 0,
        "resolved_count": 0,
        "uncertain_count": 0,
        "suppressed_duplicate_count": 0,
        "radial_sample_count": 0,
    }


def _positive_float(value) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if np.isfinite(result) and result > 0 else None


def _polygon_array(polygon) -> Optional[np.ndarray]:
    if polygon is None:
        return None
    try:
        points = np.asarray(polygon, dtype=np.float32).reshape((-1, 1, 2))
    except (TypeError, ValueError):
        return None
    return points if len(points) >= 3 else None
