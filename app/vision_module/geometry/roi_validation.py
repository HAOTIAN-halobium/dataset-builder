"""Pure active-ROI resolution and frame-bound admission checks."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from .chip_geometry_profile import ChipGeometryProfile, FrameBinding, RoiRegion

RoiSourceStatus = Literal["active", "inactive", "unknown"]


@dataclass(frozen=True)
class RoiCandidate:
    source_id: str
    roi: RoiRegion
    status: RoiSourceStatus = "active"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": str(self.source_id),
            "status": str(self.status),
            "roi": self.roi.to_dict(),
        }


@dataclass(frozen=True)
class RoiResolutionIssue:
    code: str
    message: str
    source_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": str(self.code),
            "message": str(self.message),
            "source_ids": list(self.source_ids),
        }


@dataclass(frozen=True)
class RoiResolution:
    profile_id: str
    declared_frame_binding_id: str
    actual_frame_binding_id: str
    candidates: tuple[RoiCandidate, ...]
    effective_roi: RoiRegion | None
    blockers: tuple[RoiResolutionIssue, ...]
    warnings: tuple[RoiResolutionIssue, ...]

    @property
    def admitted(self) -> bool:
        return not self.blockers and self.effective_roi is not None

    def to_receipt(self) -> dict[str, Any]:
        return {
            "profile_id": str(self.profile_id),
            "declared_frame_binding_id": str(self.declared_frame_binding_id),
            "actual_frame_binding_id": str(self.actual_frame_binding_id),
            "status": "pass" if self.admitted else "block",
            "effective_roi": (
                None if self.effective_roi is None else self.effective_roi.to_dict()
            ),
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "blockers": [issue.to_dict() for issue in self.blockers],
            "warnings": [issue.to_dict() for issue in self.warnings],
        }


def candidate_from_profile(
    profile: ChipGeometryProfile,
    *,
    status: RoiSourceStatus = "active",
) -> RoiCandidate:
    return RoiCandidate(
        source_id=f"chip_profile:{profile.profile_id}",
        roi=profile.main_roi,
        status=status,
    )


def resolve_active_main_roi(
    profile: ChipGeometryProfile,
    actual_frame: FrameBinding,
    candidates: Iterable[RoiCandidate],
) -> RoiResolution:
    """Resolve one effective main ROI without silent last-writer precedence."""

    candidate_values = tuple(candidates)
    blockers: list[RoiResolutionIssue] = []
    warnings: list[RoiResolutionIssue] = []

    if not actual_frame.is_valid:
        blockers.append(
            RoiResolutionIssue(
                "ACTUAL_FRAME_INVALID",
                "The actual frame binding is missing a source or valid dimensions.",
            )
        )
    if not profile.frame_binding.is_valid:
        blockers.append(
            RoiResolutionIssue(
                "DECLARED_FRAME_INVALID",
                "The chip profile has an invalid declared frame binding.",
            )
        )
    if profile.frame_binding.identity != actual_frame.identity:
        blockers.append(
            RoiResolutionIssue(
                "FRAME_BINDING_MISMATCH",
                "The actual frame identity differs from the frame used to confirm the ROI.",
            )
        )

    active = tuple(item for item in candidate_values if item.status == "active")
    inactive = tuple(item for item in candidate_values if item.status == "inactive")
    unknown = tuple(item for item in candidate_values if item.status == "unknown")
    if unknown:
        warnings.append(
            RoiResolutionIssue(
                "ROI_SOURCE_STATUS_UNKNOWN",
                "One or more ROI sources are present but not active authorities.",
                tuple(item.source_id for item in unknown),
            )
        )

    effective_roi: RoiRegion | None = None
    if not active:
        blockers.append(
            RoiResolutionIssue(
                "MAIN_ROI_MISSING",
                "No active main ROI authority was declared.",
            )
        )
    else:
        distinct = {item.roi.geometry_key for item in active}
        if len(distinct) > 1:
            blockers.append(
                RoiResolutionIssue(
                    "ACTIVE_ROI_CONFLICT",
                    "Active ROI authorities declare different effective values.",
                    tuple(item.source_id for item in active),
                )
            )
        else:
            effective_roi = active[0].roi

    for candidate in active:
        _append_roi_blockers(candidate, actual_frame, blockers)

    active_keys = {item.roi.geometry_key for item in active}
    differing_inactive = tuple(
        item for item in inactive if item.roi.geometry_key not in active_keys
    )
    if differing_inactive:
        warnings.append(
            RoiResolutionIssue(
                "INACTIVE_ROI_DIFFERENCE",
                "Inactive ROI metadata differs from the active value and cannot change this run.",
                tuple(item.source_id for item in differing_inactive),
            )
        )

    return RoiResolution(
        profile_id=profile.profile_id,
        declared_frame_binding_id=profile.frame_binding.identity,
        actual_frame_binding_id=actual_frame.identity,
        candidates=candidate_values,
        effective_roi=effective_roi,
        blockers=tuple(_deduplicate_issues(blockers)),
        warnings=tuple(_deduplicate_issues(warnings)),
    )


def _append_roi_blockers(
    candidate: RoiCandidate,
    frame: FrameBinding,
    blockers: list[RoiResolutionIssue],
) -> None:
    roi = candidate.roi
    source_ids = (candidate.source_id,)
    if str(roi.role).strip().lower() != "main_detection":
        blockers.append(
            RoiResolutionIssue(
                "MAIN_ROI_ROLE_INVALID",
                "An active main ROI authority does not declare role 'main_detection'.",
                source_ids,
            )
        )
    if roi.is_degenerate:
        blockers.append(
            RoiResolutionIssue(
                "MAIN_ROI_DEGENERATE",
                "An active main ROI has non-positive width or height.",
                source_ids,
            )
        )
    elif not roi.is_within(frame):
        blockers.append(
            RoiResolutionIssue(
                "MAIN_ROI_OUT_OF_BOUNDS",
                "An active main ROI extends outside the actual frame.",
                source_ids,
            )
        )


def _deduplicate_issues(
    issues: Iterable[RoiResolutionIssue],
) -> list[RoiResolutionIssue]:
    result: list[RoiResolutionIssue] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for issue in issues:
        key = issue.code, issue.source_ids
        if key in seen:
            continue
        seen.add(key)
        result.append(issue)
    return result


__all__ = [
    "RoiCandidate",
    "RoiResolution",
    "RoiResolutionIssue",
    "RoiSourceStatus",
    "candidate_from_profile",
    "resolve_active_main_roi",
]
