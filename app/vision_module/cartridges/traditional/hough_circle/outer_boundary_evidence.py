"""Low-cost directional evidence for distinguishing Hough inner/outer rings."""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

import numpy as np


def measure_directional_outer_boundary_evidence(
    gray: np.ndarray,
    *,
    center_x: float,
    center_y: float,
    radius_px: float,
    is_horizontal: Optional[bool],
    angular_samples_per_side: int = 8,
    sector_half_angle_deg: float = 32.0,
    radial_offset_px: float = 3.0,
    radial_band_samples: int = 2,
    radial_band_step_px: float = 2.0,
    min_contrast: float = 6.0,
) -> Dict[str, Any]:
    """Measure dark-inside/bright-outside support on both channel-axis arcs.

    Top and bottom arcs are intentionally ignored for a horizontal channel (and
    left/right arcs for a vertical channel), because those sectors can coincide
    with calibrated walls when a droplet nearly fills the channel.
    """

    image = np.asarray(gray)
    orientation_resolved = is_horizontal is not None
    if image.ndim != 2 or image.size == 0 or radius_px <= 0 or not orientation_resolved:
        return _empty_evidence(is_horizontal, orientation_resolved)

    samples = max(3, int(angular_samples_per_side))
    band_samples = max(1, int(radial_band_samples))
    base_offset = max(0.5, float(radial_offset_px))
    band_step = max(0.0, float(radial_band_step_px))
    offsets = base_offset + np.arange(band_samples, dtype=np.float64) * band_step
    if float(radius_px) <= float(offsets[-1]):
        return _empty_evidence(is_horizontal, orientation_resolved)

    if bool(is_horizontal):
        positive_angle, negative_angle = 0.0, math.pi
        orientation = "horizontal"
    else:
        positive_angle, negative_angle = math.pi / 2.0, -math.pi / 2.0
        orientation = "vertical"

    positive = _measure_axis_side(
        image,
        center_x=float(center_x),
        center_y=float(center_y),
        radius_px=float(radius_px),
        base_angle=positive_angle,
        sector_half_angle_deg=sector_half_angle_deg,
        angular_samples=samples,
        offsets=offsets,
        min_contrast=min_contrast,
    )
    negative = _measure_axis_side(
        image,
        center_x=float(center_x),
        center_y=float(center_y),
        radius_px=float(radius_px),
        base_angle=negative_angle,
        sector_half_angle_deg=sector_half_angle_deg,
        angular_samples=samples,
        offsets=offsets,
        min_contrast=min_contrast,
    )

    bilateral_support = float(
        min(positive["support_ratio"], negative["support_ratio"])
    )
    bilateral_polarity = float(
        min(positive["polarity_score"], negative["polarity_score"])
    )
    return {
        "schema_id": "hough_outer_evidence_v1",
        "orientation": orientation,
        "orientation_resolved": True,
        "positive_axis_support_ratio": float(positive["support_ratio"]),
        "negative_axis_support_ratio": float(negative["support_ratio"]),
        "positive_axis_polarity_score": float(positive["polarity_score"]),
        "negative_axis_polarity_score": float(negative["polarity_score"]),
        "positive_axis_valid_samples": int(positive["valid_samples"]),
        "negative_axis_valid_samples": int(negative["valid_samples"]),
        "bilateral_support_ratio": bilateral_support,
        "bilateral_polarity_score": bilateral_polarity,
        "outer_evidence_score": float(
            bilateral_support * max(0.0, bilateral_polarity)
        ),
        "sampled_pixel_count": int(
            positive["sampled_pixel_count"] + negative["sampled_pixel_count"]
        ),
    }


def _measure_axis_side(
    image: np.ndarray,
    *,
    center_x: float,
    center_y: float,
    radius_px: float,
    base_angle: float,
    sector_half_angle_deg: float,
    angular_samples: int,
    offsets: np.ndarray,
    min_contrast: float,
) -> Dict[str, float]:
    half_angle = math.radians(max(1.0, min(80.0, float(sector_half_angle_deg))))
    angles = base_angle + np.linspace(
        -half_angle,
        half_angle,
        num=angular_samples,
        endpoint=True,
        dtype=np.float64,
    )
    cos_values = np.cos(angles)[:, None]
    sin_values = np.sin(angles)[:, None]
    inside_radii = radius_px - offsets[None, :]
    outside_radii = radius_px + offsets[None, :]

    inside_x = np.rint(center_x + cos_values * inside_radii).astype(np.int64)
    inside_y = np.rint(center_y + sin_values * inside_radii).astype(np.int64)
    outside_x = np.rint(center_x + cos_values * outside_radii).astype(np.int64)
    outside_y = np.rint(center_y + sin_values * outside_radii).astype(np.int64)

    height, width = image.shape[:2]
    valid = (
        (inside_x >= 0)
        & (inside_x < width)
        & (inside_y >= 0)
        & (inside_y < height)
        & (outside_x >= 0)
        & (outside_x < width)
        & (outside_y >= 0)
        & (outside_y < height)
    )
    valid_angles = np.all(valid, axis=1)
    if not np.any(valid_angles):
        return {
            "support_ratio": 0.0,
            "polarity_score": 0.0,
            "valid_samples": 0.0,
            "sampled_pixel_count": 0.0,
        }

    inside = image[inside_y[valid_angles], inside_x[valid_angles]].astype(np.float32)
    outside = image[outside_y[valid_angles], outside_x[valid_angles]].astype(np.float32)
    per_angle_contrast = np.median(outside, axis=1) - np.median(inside, axis=1)
    return {
        "support_ratio": float(
            np.mean(per_angle_contrast >= float(min_contrast))
        ),
        "polarity_score": float(np.median(per_angle_contrast)),
        "valid_samples": float(per_angle_contrast.size),
        "sampled_pixel_count": float(per_angle_contrast.size * offsets.size * 2),
    }


def _empty_evidence(
    is_horizontal: Optional[bool],
    orientation_resolved: bool,
) -> Dict[str, Any]:
    orientation = "horizontal" if is_horizontal is True else "vertical"
    if not orientation_resolved:
        orientation = "unresolved"
    return {
        "schema_id": "hough_outer_evidence_v1",
        "orientation": orientation,
        "orientation_resolved": bool(orientation_resolved),
        "positive_axis_support_ratio": 0.0,
        "negative_axis_support_ratio": 0.0,
        "positive_axis_polarity_score": 0.0,
        "negative_axis_polarity_score": 0.0,
        "positive_axis_valid_samples": 0,
        "negative_axis_valid_samples": 0,
        "bilateral_support_ratio": 0.0,
        "bilateral_polarity_score": 0.0,
        "outer_evidence_score": 0.0,
        "sampled_pixel_count": 0,
    }
