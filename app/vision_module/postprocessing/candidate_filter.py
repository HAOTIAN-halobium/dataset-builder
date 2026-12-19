"""Auditable host-side candidate filtering for recipe-backed cartridges."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


BBox = Tuple[float, float, float, float]


@dataclass(frozen=True)
class CandidateFilterDecision:
    candidate_index: int
    action: str
    reason_codes: Tuple[str, ...]
    candidate_snapshot: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidate_index": int(self.candidate_index),
            "action": str(self.action),
            "reason_codes": list(self.reason_codes),
            "candidate_snapshot": dict(self.candidate_snapshot),
        }


@dataclass(frozen=True)
class CandidateFilterBatch:
    kept: List[Dict[str, Any]]
    rejected: List[Dict[str, Any]]
    deferred: List[Dict[str, Any]]
    decisions: List[CandidateFilterDecision]
    profile_id: str
    pipeline: str

    def to_metadata(self) -> Dict[str, Any]:
        reason_counts: Dict[str, int] = {}
        for decision in self.decisions:
            for reason in decision.reason_codes:
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
        return {
            "profile_id": self.profile_id,
            "pipeline": self.pipeline,
            "raw_candidate_count": len(self.decisions),
            "kept_candidate_count": len(self.kept),
            "rejected_candidate_count": len(self.rejected),
            "deferred_candidate_count": len(self.deferred),
            "reason_counts": reason_counts,
            "decisions": [decision.to_dict() for decision in self.decisions],
        }


def apply_candidate_filter_profile(
    detections: Sequence[Dict[str, Any]],
    profile_values: Optional[Dict[str, Any]],
    *,
    static_geometry=None,
    analysis_roi=None,
    profile_id: str = "",
) -> CandidateFilterBatch:
    """Apply one recipe filter without mutating detector-owned candidates."""

    values = dict(profile_values or {})
    pipeline = str(values.get("pipeline") or "pass_through").strip().lower()
    copied = [_copy_detection(item) for item in detections]
    if pipeline != "physical_guard_v1":
        decisions = [
            CandidateFilterDecision(
                candidate_index=index,
                action="keep",
                reason_codes=("pass_through",),
                candidate_snapshot=_candidate_snapshot(detection),
            )
            for index, detection in enumerate(copied)
        ]
        for detection in copied:
            _attach_filter_meta(detection, "keep", ("pass_through",), profile_id)
        return CandidateFilterBatch(
            kept=copied,
            rejected=[],
            deferred=[],
            decisions=decisions,
            profile_id=str(profile_id or "pass_through"),
            pipeline=pipeline or "pass_through",
        )

    actions: Dict[int, str] = {}
    reasons: Dict[int, List[str]] = {}
    channel_width = _resolve_channel_width(static_geometry, analysis_roi)
    for index, detection in enumerate(copied):
        action, reason_codes = _evaluate_single_candidate(
            detection,
            values,
            static_geometry=static_geometry,
            analysis_roi=analysis_roi,
            channel_width=channel_width,
        )
        actions[index] = action
        reasons[index] = list(reason_codes)

    _apply_duplicate_suppression(copied, values, actions, reasons)

    kept: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    decisions: List[CandidateFilterDecision] = []
    for index, detection in enumerate(copied):
        action = actions.get(index, "keep")
        reason_codes = tuple(reasons.get(index) or ["physical_guard_pass"])
        _attach_filter_meta(detection, action, reason_codes, profile_id)
        if action == "reject":
            rejected.append(detection)
        elif action == "defer":
            deferred.append(detection)
        else:
            kept.append(detection)
        decisions.append(
            CandidateFilterDecision(
                candidate_index=index,
                action=action,
                reason_codes=reason_codes,
                candidate_snapshot=_candidate_snapshot(detection),
            )
        )

    return CandidateFilterBatch(
        kept=kept,
        rejected=rejected,
        deferred=deferred,
        decisions=decisions,
        profile_id=str(profile_id or "physical_guard_v1"),
        pipeline=pipeline,
    )


def _evaluate_single_candidate(
    detection: Dict[str, Any],
    values: Dict[str, Any],
    *,
    static_geometry,
    analysis_roi,
    channel_width: Optional[float],
) -> Tuple[str, List[str]]:
    bbox = _coerce_bbox(detection.get("bbox"))
    if bbox is None:
        return "reject", ["invalid_bbox"]
    _, _, width, height = bbox
    short_side = min(width, height)
    long_side = max(width, height)
    area = width * height
    aspect = long_side / max(short_side, 1e-9)

    allowed_tags = {
        str(item).strip().upper()
        for item in (values.get("allowed_geometry_tags") or [])
        if str(item).strip()
    }
    candidate_tag = str(detection.get("tag") or "UNKNOWN").strip().upper()
    rejected_tags = {
        str(item).strip().upper()
        for item in (values.get("rejected_geometry_tags") or [])
        if str(item).strip()
    }
    if candidate_tag in rejected_tags:
        return "reject", [
            "geometry_tag_explicitly_rejected",
            "temporary_unsupported_geometry_tag",
            f"tag_{candidate_tag.lower()}",
        ]
    if allowed_tags and candidate_tag not in allowed_tags:
        return "reject", [
            "geometry_tag_not_admitted",
            "nonplug_state_disallows_elongated_tag",
            f"tag_{candidate_tag.lower()}",
        ]

    evidence_rejection = _evaluate_hough_outer_evidence(detection, values)
    if evidence_rejection is not None:
        return "reject", evidence_rejection

    if bool(values.get("require_channel_valid_hint", False)):
        hint = (detection.get("meta") or {}).get("channel_valid_hint")
        if hint is False:
            return "reject", ["channel_mask_center_invalid"]
    if static_geometry is not None and bool(getattr(static_geometry, "has_geometry", getattr(static_geometry, "is_calibrated", False))):
        polygon = getattr(static_geometry, "mask_polygon", None)
        if polygon and not static_geometry.contains_point(
            (detection.get("center_x"), detection.get("center_y"))
        ):
            return "reject", ["calibrated_channel_center_invalid"]

    if short_side < _float(values.get("min_short_side_px"), 0.0):
        return "reject", ["short_side_below_min"]
    max_short = _float(values.get("max_short_side_px"), 0.0)
    if max_short > 0 and short_side > max_short:
        return "defer", ["short_side_above_max"]
    if area < _float(values.get("min_bbox_area_px2"), 0.0):
        return "reject", ["bbox_area_below_min"]
    max_area = _float(values.get("max_bbox_area_px2"), 0.0)
    if max_area > 0 and area > max_area:
        return "defer", ["bbox_area_above_max"]
    max_aspect = _float(values.get("max_aspect_ratio"), 0.0)
    if max_aspect > 0 and aspect > max_aspect:
        return "reject", ["needle_aspect_ratio"]
    if not _inside_center_corridor(detection, analysis_roi, values, static_geometry):
        return "reject", ["center_outside_channel_corridor"]

    if channel_width:
        minor_ratio = short_side / max(channel_width, 1e-9)
        min_minor_ratio = _float(values.get("min_minor_to_channel_ratio"), 0.0)
        max_minor_ratio = _float(values.get("max_minor_to_channel_ratio"), 0.0)
        if min_minor_ratio > 0 and minor_ratio < min_minor_ratio:
            return "reject", ["minor_to_channel_ratio_below_min"]
        if max_minor_ratio > 0 and minor_ratio > max_minor_ratio:
            return "defer", ["minor_to_channel_ratio_above_max"]

    max_major_ratio = _float(values.get("max_major_to_channel_ratio"), 0.0)
    if channel_width and max_major_ratio > 0 and long_side > channel_width * max_major_ratio:
        tag = str(detection.get("tag") or "").upper()
        allow_plug = bool(values.get("allow_channel_filling_plug", False))
        minor_ratio = short_side / max(channel_width, 1e-9)
        plug_minor_low = _float(values.get("plug_minor_to_channel_min"), 0.85)
        plug_minor_high = _float(values.get("plug_minor_to_channel_max"), 1.20)
        if not (
            allow_plug
            and tag == "PLUG"
            and plug_minor_low <= minor_ratio <= plug_minor_high
        ):
            return "defer", ["merged_chain_or_oversize_candidate"]
    return "keep", ["physical_guard_pass"]


def _apply_duplicate_suppression(
    detections: Sequence[Dict[str, Any]],
    values: Dict[str, Any],
    actions: Dict[int, str],
    reasons: Dict[int, List[str]],
) -> None:
    if not bool(values.get("suppress_duplicates", False)):
        return
    iou_threshold = _float(values.get("duplicate_iou_threshold"), 0.65)
    containment_threshold = _float(values.get("duplicate_containment_threshold"), 0.85)
    center_ratio = _float(values.get("duplicate_center_distance_ratio"), 0.30)
    selection_mode = str(values.get("duplicate_selection_mode") or "").strip().lower()
    if selection_mode == "stable":
        # R1 keeps duplicate suppression but removes the rejected assumption
        # that the larger (or smaller) nested box is physically correct.
        ordered = list(range(len(detections)))
    elif selection_mode == "hough_outer_evidence":
        ordered = sorted(
            range(len(detections)),
            key=lambda index: _hough_outer_evidence_priority(detections[index]),
            reverse=True,
        )
    else:
        prefer_outer = bool(values.get("duplicate_prefer_outer", True))
        ordered = sorted(
            range(len(detections)),
            key=lambda index: _candidate_priority(detections[index], prefer_outer),
            reverse=True,
        )
    accepted: List[int] = []
    for index in ordered:
        if actions.get(index) != "keep":
            continue
        duplicate_of = None
        for accepted_index in accepted:
            if _is_duplicate(
                detections[index],
                detections[accepted_index],
                iou_threshold=iou_threshold,
                containment_threshold=containment_threshold,
                center_distance_ratio=center_ratio,
            ):
                duplicate_of = accepted_index
                break
        if duplicate_of is None:
            accepted.append(index)
            continue
        actions[index] = "reject"
        reasons[index] = ["nested_or_duplicate_candidate", f"kept_candidate_{duplicate_of}"]


def _inside_center_corridor(detection, analysis_roi, values, static_geometry) -> bool:
    fraction = _float(values.get("center_corridor_fraction"), 1.0)
    if fraction >= 1.0 or fraction <= 0.0 or analysis_roi is None:
        return True
    if not bool(getattr(analysis_roi, "enabled", False)):
        return True
    horizontal = getattr(static_geometry, "is_horizontal", None)
    if horizontal is None:
        horizontal = True
    if horizontal:
        low = float(analysis_roi.y_min)
        high = float(analysis_roi.y_max)
        value = _float(detection.get("center_y"), math.nan)
    else:
        low = float(analysis_roi.x_min)
        high = float(analysis_roi.x_max)
        value = _float(detection.get("center_x"), math.nan)
    if not math.isfinite(value) or high <= low:
        return False
    half = (high - low) * max(0.0, min(1.0, fraction)) / 2.0
    midpoint = (low + high) / 2.0
    return midpoint - half <= value <= midpoint + half


def _is_duplicate(
    first: Dict[str, Any],
    second: Dict[str, Any],
    *,
    iou_threshold: float,
    containment_threshold: float,
    center_distance_ratio: float,
) -> bool:
    bbox_a = _coerce_bbox(first.get("bbox"))
    bbox_b = _coerce_bbox(second.get("bbox"))
    if bbox_a is None or bbox_b is None:
        return False
    center_a = (_float(first.get("center_x"), math.nan), _float(first.get("center_y"), math.nan))
    center_b = (_float(second.get("center_x"), math.nan), _float(second.get("center_y"), math.nan))
    if not all(math.isfinite(value) for value in (*center_a, *center_b)):
        return False
    shortest = max(1.0, min(bbox_a[2], bbox_a[3], bbox_b[2], bbox_b[3]))
    center_distance = math.hypot(center_a[0] - center_b[0], center_a[1] - center_b[1])
    if center_distance > shortest * max(0.0, center_distance_ratio):
        return False
    intersection = _intersection_area(bbox_a, bbox_b)
    if intersection <= 0:
        return False
    area_a = bbox_a[2] * bbox_a[3]
    area_b = bbox_b[2] * bbox_b[3]
    union = area_a + area_b - intersection
    iou = intersection / max(union, 1e-9)
    containment = intersection / max(min(area_a, area_b), 1e-9)
    return iou >= iou_threshold or containment >= containment_threshold


def _candidate_priority(detection: Dict[str, Any], prefer_outer: bool) -> Tuple[float, float]:
    bbox = _coerce_bbox(detection.get("bbox")) or (0.0, 0.0, 0.0, 0.0)
    area = bbox[2] * bbox[3]
    confidence = _float(detection.get("confidence"), 0.0)
    # Equal-confidence contour candidates are common. A positive area
    # tie-break would keep the enclosing merged box even when the profile
    # explicitly requests inner-box preference.
    return (area, confidence) if prefer_outer else (confidence, -area)


def _evaluate_hough_outer_evidence(
    detection: Dict[str, Any],
    values: Dict[str, Any],
) -> Optional[List[str]]:
    if not bool(values.get("require_hough_outer_evidence", False)):
        return None
    evidence = (detection.get("meta") or {}).get("hough_outer_evidence")
    if not isinstance(evidence, dict):
        return ["hough_outer_evidence_missing"]
    if bool(values.get("require_hough_outer_orientation", True)) and not bool(
        evidence.get("orientation_resolved", False)
    ):
        return ["hough_outer_orientation_unresolved"]

    min_valid = max(0, int(_float(values.get("min_hough_outer_valid_samples_per_side"), 0)))
    positive_valid = int(_float(evidence.get("positive_axis_valid_samples"), 0.0))
    negative_valid = int(_float(evidence.get("negative_axis_valid_samples"), 0.0))
    if min(positive_valid, negative_valid) < min_valid:
        return ["hough_outer_axis_evidence_incomplete"]

    min_support = _float(values.get("min_hough_outer_side_support_ratio"), 0.0)
    positive_support = _float(evidence.get("positive_axis_support_ratio"), 0.0)
    negative_support = _float(evidence.get("negative_axis_support_ratio"), 0.0)
    if min(positive_support, negative_support) < min_support:
        return ["hough_outer_bilateral_support_low"]

    min_polarity = _float(values.get("min_hough_outer_bilateral_polarity_score"), 0.0)
    polarity = _float(evidence.get("bilateral_polarity_score"), 0.0)
    if polarity < min_polarity:
        return ["hough_outer_polarity_reversed_or_weak"]
    return None


def _hough_outer_evidence_priority(detection: Dict[str, Any]) -> Tuple[float, ...]:
    evidence = (detection.get("meta") or {}).get("hough_outer_evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    bbox = _coerce_bbox(detection.get("bbox")) or (0.0, 0.0, 0.0, 0.0)
    area = bbox[2] * bbox[3]
    return (
        1.0 if bool(evidence.get("orientation_resolved", False)) else 0.0,
        _float(evidence.get("outer_evidence_score"), 0.0),
        _float(evidence.get("bilateral_support_ratio"), 0.0),
        _float(evidence.get("bilateral_polarity_score"), 0.0),
        area,
        _float(detection.get("confidence"), 0.0),
    )


def _resolve_channel_width(static_geometry, analysis_roi) -> Optional[float]:
    value = getattr(static_geometry, "channel_width_px", None)
    try:
        if value is not None and float(value) > 0:
            return float(value)
    except (TypeError, ValueError):
        pass
    if analysis_roi is None or not bool(getattr(analysis_roi, "enabled", False)):
        return None
    horizontal = getattr(static_geometry, "is_horizontal", None)
    if horizontal is False:
        return float(max(1, int(analysis_roi.x_max) - int(analysis_roi.x_min)))
    return float(max(1, int(analysis_roi.y_max) - int(analysis_roi.y_min)))


def _candidate_snapshot(detection: Dict[str, Any]) -> Dict[str, Any]:
    bbox = _coerce_bbox(detection.get("bbox"))
    evidence = (detection.get("meta") or {}).get("hough_outer_evidence")
    return {
        "bbox": [round(value, 4) for value in bbox] if bbox is not None else None,
        "center_x": _optional_round(detection.get("center_x")),
        "center_y": _optional_round(detection.get("center_y")),
        "confidence": _optional_round(detection.get("confidence")),
        "tag": str(detection.get("tag") or "UNKNOWN"),
        "source": str((detection.get("meta") or {}).get("source") or ""),
        "hough_outer_bilateral_support_ratio": (
            _optional_round(evidence.get("bilateral_support_ratio"))
            if isinstance(evidence, dict)
            else None
        ),
        "hough_outer_bilateral_polarity_score": (
            _optional_round(evidence.get("bilateral_polarity_score"))
            if isinstance(evidence, dict)
            else None
        ),
        "hough_outer_evidence_score": (
            _optional_round(evidence.get("outer_evidence_score"))
            if isinstance(evidence, dict)
            else None
        ),
        "hough_outer_positive_axis_valid_samples": (
            int(_float(evidence.get("positive_axis_valid_samples"), 0.0))
            if isinstance(evidence, dict)
            else None
        ),
        "hough_outer_negative_axis_valid_samples": (
            int(_float(evidence.get("negative_axis_valid_samples"), 0.0))
            if isinstance(evidence, dict)
            else None
        ),
    }


def _attach_filter_meta(
    detection: Dict[str, Any],
    action: str,
    reason_codes: Iterable[str],
    profile_id: str,
) -> None:
    meta = dict(detection.get("meta") or {})
    meta["candidate_filter"] = {
        "profile_id": str(profile_id or ""),
        "action": str(action),
        "reason_codes": list(reason_codes),
    }
    detection["meta"] = meta


def _copy_detection(detection: Dict[str, Any]) -> Dict[str, Any]:
    copied = dict(detection)
    copied["meta"] = dict(detection.get("meta") or {})
    return copied


def _coerce_bbox(value: Any) -> Optional[BBox]:
    try:
        x, y, width, height = value
        bbox = float(x), float(y), float(width), float(height)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in bbox) or bbox[2] <= 0 or bbox[3] <= 0:
        return None
    return bbox


def _intersection_area(first: BBox, second: BBox) -> float:
    left = max(first[0], second[0])
    top = max(first[1], second[1])
    right = min(first[0] + first[2], second[0] + second[2])
    bottom = min(first[1] + first[3], second[1] + second[3])
    return max(0.0, right - left) * max(0.0, bottom - top)


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _optional_round(value: Any) -> Optional[float]:
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None
