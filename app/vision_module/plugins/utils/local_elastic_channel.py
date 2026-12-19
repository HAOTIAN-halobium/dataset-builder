from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

from .droplet_preprocessing import build_polygon_mask


def apply_local_elastic_channel_support(
    signal: np.ndarray,
    polygon,
    channel_width_px: Optional[float],
    params: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Expose a bounded wall-crossing signal only near plausible local objects.

    The returned image is still anchored to the runtime-calibrated channel. A
    small outward band is opened only for compact connected evidence that spans
    the calibrated wall. Long channel-wall components cannot open the band.
    """

    params = dict(params or {})
    strict_mask = build_polygon_mask(signal.shape, polygon)
    if strict_mask is None:
        return signal, {
            "enabled": False,
            "reason": "calibrated_polygon_unavailable",
            "trigger_count": 0,
            "extension_px": 0,
        }

    strict_signal = cv2.bitwise_and(signal, strict_mask)
    if not bool(params.get("local_elastic_channel_enabled", False)):
        return strict_signal, {
            "enabled": False,
            "reason": "profile_disabled",
            "trigger_count": 0,
            "extension_px": 0,
        }

    width_px = _positive_float(channel_width_px)
    if width_px is None:
        return strict_signal, {
            "enabled": False,
            "reason": "calibrated_channel_width_unavailable",
            "trigger_count": 0,
            "extension_px": 0,
        }

    extension_ratio = max(
        0.0,
        float(params.get("local_elastic_extension_ratio", 0.12)),
    )
    extension_cap = max(
        1,
        int(params.get("local_elastic_extension_max_px", 32)),
    )
    extension_px = min(
        extension_cap,
        max(1, int(round(width_px * extension_ratio))),
    )
    kernel_size = extension_px * 2 + 1
    extension_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (kernel_size, kernel_size),
    )
    expanded_mask = cv2.dilate(strict_mask, extension_kernel, iterations=1)
    outer_band = cv2.bitwise_and(expanded_mask, cv2.bitwise_not(strict_mask))
    eroded_mask = cv2.erode(strict_mask, extension_kernel, iterations=1)
    inner_band = cv2.bitwise_and(strict_mask, cv2.bitwise_not(eroded_mask))
    expanded_signal = cv2.bitwise_and(signal, expanded_mask)

    # Closing is used only to discover compact local evidence. The returned
    # signal always comes from the original detector output, not this helper map.
    seed_kernel_px = max(1, int(params.get("local_elastic_seed_link_px", 3)))
    if seed_kernel_px % 2 == 0:
        seed_kernel_px += 1
    seed_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (seed_kernel_px, seed_kernel_px),
    )
    label_source = cv2.morphologyEx(
        expanded_signal,
        cv2.MORPH_CLOSE,
        seed_kernel,
        iterations=1,
    )
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(
        label_source,
        connectivity=8,
    )

    min_seed_pixels = max(
        1,
        int(params.get("local_elastic_min_seed_pixels", 8)),
    )
    max_span_ratio = max(
        0.25,
        float(params.get("local_elastic_max_span_ratio", 1.75)),
    )
    max_span_px = max(3.0, width_px * max_span_ratio)
    selected_support = np.zeros_like(strict_mask)
    trigger_count = 0

    for label in range(1, count):
        area = int(stats[label, cv2.CC_STAT_AREA])
        component_width = int(stats[label, cv2.CC_STAT_WIDTH])
        component_height = int(stats[label, cv2.CC_STAT_HEIGHT])
        if area < min_seed_pixels:
            continue
        if max(component_width, component_height) > max_span_px:
            # Channel walls and junction structures are long relative to the
            # calibrated channel width and cannot open an elastic patch.
            continue

        component = np.where(labels == label, 255, 0).astype(np.uint8)
        if cv2.countNonZero(cv2.bitwise_and(component, inner_band)) == 0:
            continue
        if cv2.countNonZero(cv2.bitwise_and(component, outer_band)) == 0:
            continue

        center_x, center_y = centroids[label]
        if not _mask_contains(strict_mask, center_x, center_y):
            continue

        selected_support = cv2.bitwise_or(selected_support, component)
        trigger_count += 1

    recovered_signal = cv2.bitwise_and(expanded_signal, selected_support)
    output = cv2.bitwise_or(strict_signal, recovered_signal)
    return output, {
        "enabled": True,
        "reason": "runtime_calibration_local_support",
        "trigger_count": int(trigger_count),
        "extension_px": int(extension_px),
        "recovered_signal_pixels": int(
            cv2.countNonZero(cv2.bitwise_and(recovered_signal, outer_band))
        ),
        "max_component_span_px": float(max_span_px),
    }


def select_outer_concentric_contours(
    contours,
    *,
    center_distance_ratio: float = 0.25,
    minimum_outer_area_ratio: float = 1.10,
):
    """Suppress nested near-concentric contours while preserving neighbours."""

    records = []
    for contour in list(contours or []):
        area = float(cv2.contourArea(contour))
        if area <= 0:
            continue
        moments = cv2.moments(contour)
        if moments["m00"] == 0:
            continue
        center = (
            float(moments["m10"] / moments["m00"]),
            float(moments["m01"] / moments["m00"]),
        )
        equivalent_radius = float(np.sqrt(area / np.pi))
        records.append((area, center, equivalent_radius, contour))

    records.sort(key=lambda item: item[0], reverse=True)
    kept = []
    suppressed = 0
    for area, center, radius, contour in records:
        nested = False
        for outer_area, outer_center, outer_radius, outer_contour in kept:
            if outer_area < area * max(1.0, minimum_outer_area_ratio):
                continue
            center_distance = float(
                np.hypot(center[0] - outer_center[0], center[1] - outer_center[1])
            )
            center_limit = max(2.0, min(radius, outer_radius) * center_distance_ratio)
            if center_distance > center_limit:
                continue
            if cv2.pointPolygonTest(outer_contour, center, False) < 0:
                continue
            nested = True
            suppressed += 1
            break
        if not nested:
            kept.append((area, center, radius, contour))

    return [item[3] for item in kept], {
        "input_count": len(records),
        "kept_count": len(kept),
        "suppressed_inner_count": int(suppressed),
    }


def _mask_contains(mask: np.ndarray, x: float, y: float) -> bool:
    ix = int(round(float(x)))
    iy = int(round(float(y)))
    return 0 <= iy < mask.shape[0] and 0 <= ix < mask.shape[1] and mask[iy, ix] > 0


def _positive_float(value) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if np.isfinite(result) and result > 0 else None
