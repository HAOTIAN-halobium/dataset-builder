"""Staged multi-ROI authoring contract; never a live runtime owner."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .chip_geometry_profile import ChipGeometryProfile, FrameBinding, RoiRegion
from .generation_direction import require_generation_direction

MULTI_ROI_PROFILE_SCHEMA_VERSION = 1
ROI_ROLES = {
    "main_detection",
    "junction_exclusion",
    "outlet_monitor",
    "background_reference",
}


@dataclass(frozen=True)
class MultiRoiValidationIssue:
    code: str
    message: str
    roi_ids: tuple[str, ...] = ()
    severity: str = "error"


@dataclass(frozen=True)
class MultiRoiValidationResult:
    issues: tuple[MultiRoiValidationIssue, ...]

    @property
    def valid(self) -> bool:
        return not any(item.severity == "error" for item in self.issues)


@dataclass(frozen=True)
class MultiRoiGeometryProfile:
    profile_id: str
    profile_version: int
    frame_binding: FrameBinding
    generation_direction: str
    regions: tuple[RoiRegion, ...]
    allowed_overlap_pairs: tuple[tuple[str, str], ...] = ()
    schema_version: int = MULTI_ROI_PROFILE_SCHEMA_VERSION
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "frame_binding": self.frame_binding.to_dict(),
            "generation_direction": self.generation_direction,
            "regions": [item.to_dict() for item in self.regions],
            "allowed_overlap_pairs": [list(item) for item in self.allowed_overlap_pairs],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, source: Mapping[str, Any]) -> MultiRoiGeometryProfile:
        frame = source.get("frame_binding")
        regions = source.get("regions") or []
        if not isinstance(frame, Mapping):
            raise TypeError("frame_binding must be a mapping")
        if not isinstance(regions, list):
            raise TypeError("regions must be a list")
        pairs = []
        for raw_pair in list(source.get("allowed_overlap_pairs") or []):
            if not isinstance(raw_pair, (list, tuple)) or len(raw_pair) != 2:
                raise TypeError("allowed_overlap_pairs entries require two ROI IDs")
            pairs.append(_normalized_pair(str(raw_pair[0]), str(raw_pair[1])))
        return cls(
            profile_id=str(source.get("profile_id") or ""),
            profile_version=int(source.get("profile_version") or 0),
            frame_binding=FrameBinding.from_dict(frame),
            generation_direction=require_generation_direction(source.get("generation_direction")),
            regions=tuple(
                RoiRegion.from_dict(item) for item in regions if isinstance(item, Mapping)
            ),
            allowed_overlap_pairs=tuple(pairs),
            schema_version=int(source.get("schema_version") or 0),
            metadata=dict(source.get("metadata") or {}),
        )

    @classmethod
    def load_json(cls, path: str | Path) -> MultiRoiGeometryProfile:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("multi-ROI profile JSON must contain an object")
        return cls.from_dict(payload)

    def normalized_sha256(self) -> str:
        payload = json.dumps(
            self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def save_json(self, path: str | Path) -> Path:
        result = validate_multi_roi_profile(self)
        if not result.valid:
            raise ValueError(
                "; ".join(f"{item.code}: {item.message}" for item in result.issues)
            )
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(self.to_dict(), ensure_ascii=False, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    def with_regions(self, regions: tuple[RoiRegion, ...]) -> MultiRoiGeometryProfile:
        return replace(self, regions=regions)

    def to_legacy_chip_profile(self) -> ChipGeometryProfile:
        result = validate_multi_roi_profile(self)
        if not result.valid:
            raise ValueError("invalid multi-ROI profile cannot project to runtime")
        main = next(item for item in self.regions if item.role == "main_detection")
        return ChipGeometryProfile(
            profile_id=self.profile_id,
            frame_binding=self.frame_binding,
            main_roi=main,
            generation_direction=self.generation_direction,
        )


def validate_multi_roi_profile(profile: MultiRoiGeometryProfile) -> MultiRoiValidationResult:
    issues: list[MultiRoiValidationIssue] = []
    if profile.schema_version != MULTI_ROI_PROFILE_SCHEMA_VERSION:
        issues.append(MultiRoiValidationIssue("SCHEMA_UNSUPPORTED", "Only schema 1 is supported."))
    if not profile.profile_id.strip() or profile.profile_version < 1:
        issues.append(MultiRoiValidationIssue("PROFILE_IDENTITY_INVALID", "Profile ID/version is invalid."))
    if not profile.frame_binding.is_valid:
        issues.append(MultiRoiValidationIssue("FRAME_INVALID", "Frame binding is invalid."))
    try:
        require_generation_direction(profile.generation_direction)
    except ValueError as exc:
        issues.append(MultiRoiValidationIssue("DIRECTION_INVALID", str(exc)))
    ids = [item.roi_id for item in profile.regions]
    if not ids or any(not item.strip() for item in ids) or len(ids) != len(set(ids)):
        issues.append(MultiRoiValidationIssue("ROI_IDS_INVALID", "ROI IDs must be non-empty and unique."))
    mains = [item for item in profile.regions if item.role == "main_detection"]
    if len(mains) != 1:
        issues.append(MultiRoiValidationIssue("MAIN_ROI_COUNT", "V1 requires exactly one main_detection ROI."))
    for region in profile.regions:
        if region.role not in ROI_ROLES:
            issues.append(MultiRoiValidationIssue("ROI_ROLE_INVALID", f"Unsupported ROI role: {region.role}", (region.roi_id,)))
        if not region.is_within(profile.frame_binding):
            issues.append(MultiRoiValidationIssue("ROI_OUT_OF_BOUNDS", "ROI is degenerate or outside the bound frame.", (region.roi_id,)))
    allowed = {_normalized_pair(*item) for item in profile.allowed_overlap_pairs}
    known = set(ids)
    for pair in allowed:
        if pair[0] not in known or pair[1] not in known or pair[0] == pair[1]:
            issues.append(MultiRoiValidationIssue("OVERLAP_POLICY_INVALID", "Allowed overlap pair references invalid ROI IDs.", pair))
    for left_index, left in enumerate(profile.regions):
        for right in profile.regions[left_index + 1 :]:
            pair = _normalized_pair(left.roi_id, right.roi_id)
            if _overlaps(left, right) and pair not in allowed:
                issues.append(MultiRoiValidationIssue("ROI_OVERLAP_UNDECLARED", "Overlapping ROIs require an explicit pair declaration.", pair))
    return MultiRoiValidationResult(tuple(issues))


def _overlaps(left: RoiRegion, right: RoiRegion) -> bool:
    return left.x < right.x_end and right.x < left.x_end and left.y < right.y_end and right.y < left.y_end


def _normalized_pair(left: str, right: str) -> tuple[str, str]:
    return tuple(sorted((str(left), str(right))))  # type: ignore[return-value]


__all__ = [
    "MULTI_ROI_PROFILE_SCHEMA_VERSION",
    "ROI_ROLES",
    "MultiRoiGeometryProfile",
    "MultiRoiValidationIssue",
    "MultiRoiValidationResult",
    "validate_multi_roi_profile",
]
