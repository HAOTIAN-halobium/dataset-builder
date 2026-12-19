"""Headless deterministic ROI draft-command model.

The production alignment editor reuses this model for original-frame geometry;
Qt pixel mapping and pointer interaction remain in the view.
"""

from __future__ import annotations

from dataclasses import replace

from vision_module.geometry.chip_geometry_profile import RoiRegion
from vision_module.geometry.multi_roi_profile import (
    MultiRoiGeometryProfile,
    validate_multi_roi_profile,
)

MAX_ROI_REGIONS = 64
MAX_ROI_HISTORY = 100


class RoiGeometryDraftSession:
    def __init__(self, profile: MultiRoiGeometryProfile):
        self._profile = profile
        self._history = [profile]
        self._index = 0

    @property
    def profile(self) -> MultiRoiGeometryProfile:
        return self._profile

    def add(self, region: RoiRegion) -> None:
        if len(self._profile.regions) >= MAX_ROI_REGIONS:
            raise ValueError(f"ROI region limit reached: {MAX_ROI_REGIONS}")
        self._commit(self._profile.with_regions((*self._profile.regions, region)))

    def delete(self, roi_id: str) -> None:
        self._commit(
            self._profile.with_regions(
                tuple(item for item in self._profile.regions if item.roi_id != roi_id)
            )
        )

    def set_rect(self, roi_id: str, *, x: int, y: int, width: int, height: int) -> None:
        self._replace_region(
            roi_id, x=int(x), y=int(y), width=int(width), height=int(height)
        )

    def set_role(self, roi_id: str, role: str) -> None:
        self._replace_region(roi_id, role=str(role))

    def move(self, roi_id: str, *, dx: int, dy: int) -> None:
        region = self._find(roi_id)
        self.set_rect(
            roi_id,
            x=region.x + int(dx),
            y=region.y + int(dy),
            width=region.width,
            height=region.height,
        )

    def align(self, roi_ids: tuple[str, ...], edge: str) -> None:
        selected = [self._find(roi_id) for roi_id in roi_ids]
        if len(selected) < 2:
            raise ValueError("alignment requires at least two ROIs")
        if edge == "left":
            anchor = min(item.x for item in selected)
            updates = {item.roi_id: {"x": anchor} for item in selected}
        elif edge == "top":
            anchor = min(item.y for item in selected)
            updates = {item.roi_id: {"y": anchor} for item in selected}
        elif edge == "center_x":
            anchor = round(sum(item.x + item.width / 2 for item in selected) / len(selected))
            updates = {item.roi_id: {"x": round(anchor - item.width / 2)} for item in selected}
        elif edge == "center_y":
            anchor = round(sum(item.y + item.height / 2 for item in selected) / len(selected))
            updates = {item.roi_id: {"y": round(anchor - item.height / 2)} for item in selected}
        else:
            raise ValueError(f"unsupported alignment: {edge}")
        regions = tuple(replace(item, **updates.get(item.roi_id, {})) for item in self._profile.regions)
        self._commit(self._profile.with_regions(regions))

    def undo(self) -> bool:
        if self._index <= 0:
            return False
        self._index -= 1
        self._profile = self._history[self._index]
        return True

    def redo(self) -> bool:
        if self._index + 1 >= len(self._history):
            return False
        self._index += 1
        self._profile = self._history[self._index]
        return True

    def commit_profile(self) -> MultiRoiGeometryProfile:
        result = validate_multi_roi_profile(self._profile)
        if not result.valid:
            raise ValueError("; ".join(f"{item.code}: {item.message}" for item in result.issues))
        return self._profile

    def _find(self, roi_id: str) -> RoiRegion:
        found = next((item for item in self._profile.regions if item.roi_id == roi_id), None)
        if found is None:
            raise KeyError(f"unknown ROI: {roi_id}")
        return found

    def _replace_region(self, roi_id: str, **changes: object) -> None:
        self._find(roi_id)
        regions = tuple(
            replace(item, **changes) if item.roi_id == roi_id else item
            for item in self._profile.regions
        )
        self._commit(self._profile.with_regions(regions))

    def _commit(self, profile: MultiRoiGeometryProfile) -> None:
        del self._history[self._index + 1 :]
        self._history.append(profile)
        if len(self._history) > MAX_ROI_HISTORY:
            self._history.pop(0)
        self._index = len(self._history) - 1
        self._profile = profile


__all__ = ["MAX_ROI_HISTORY", "MAX_ROI_REGIONS", "RoiGeometryDraftSession"]
