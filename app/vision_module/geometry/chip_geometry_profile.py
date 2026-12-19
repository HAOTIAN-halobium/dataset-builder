"""Versioned, device-free chip and ROI geometry values."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


def _normalized_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


@dataclass(frozen=True)
class FrameBinding:
    """Identity of the frame space against which geometry was confirmed."""

    source_id: str
    width: int
    height: int
    pixel_format: str = ""
    capture_config_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": str(self.source_id),
            "width": int(self.width),
            "height": int(self.height),
            "pixel_format": str(self.pixel_format),
            "capture_config_id": str(self.capture_config_id),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> FrameBinding:
        return cls(
            source_id=str(value.get("source_id", "")),
            width=int(value.get("width", 0)),
            height=int(value.get("height", 0)),
            pixel_format=str(value.get("pixel_format", "")),
            capture_config_id=str(value.get("capture_config_id", "")),
        )

    @property
    def identity(self) -> str:
        payload = _normalized_json(self.to_dict()).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @property
    def is_valid(self) -> bool:
        return bool(str(self.source_id).strip()) and self.width > 0 and self.height > 0


@dataclass(frozen=True)
class RoiRegion:
    """Half-open rectangular ROI: ``[x, x + width) x [y, y + height)``."""

    roi_id: str
    role: str
    x: int
    y: int
    width: int
    height: int

    @property
    def x_end(self) -> int:
        return int(self.x) + int(self.width)

    @property
    def y_end(self) -> int:
        return int(self.y) + int(self.height)

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return int(self.x), int(self.y), int(self.width), int(self.height)

    @property
    def geometry_key(self) -> tuple[str, int, int, int, int]:
        return (
            str(self.role),
            int(self.x),
            int(self.y),
            int(self.width),
            int(self.height),
        )

    @property
    def is_degenerate(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def is_within(self, frame: FrameBinding) -> bool:
        return (
            frame.is_valid
            and not self.is_degenerate
            and self.x >= 0
            and self.y >= 0
            and self.x_end <= frame.width
            and self.y_end <= frame.height
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "roi_id": str(self.roi_id),
            "role": str(self.role),
            "x": int(self.x),
            "y": int(self.y),
            "width": int(self.width),
            "height": int(self.height),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RoiRegion:
        return cls(
            roi_id=str(value.get("roi_id", "")),
            role=str(value.get("role", "")),
            x=int(value.get("x", 0)),
            y=int(value.get("y", 0)),
            width=int(value.get("width", 0)),
            height=int(value.get("height", 0)),
        )


@dataclass(frozen=True)
class ChipGeometryProfile:
    """One versioned chip geometry profile bound to one exact frame identity."""

    profile_id: str
    frame_binding: FrameBinding
    main_roi: RoiRegion
    generation_direction: str
    schema_version: str = "chip-geometry-profile-v1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": str(self.schema_version),
            "profile_id": str(self.profile_id),
            "frame_binding": self.frame_binding.to_dict(),
            "main_roi": self.main_roi.to_dict(),
            "generation_direction": str(self.generation_direction).strip().upper(),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ChipGeometryProfile:
        raw_frame = value.get("frame_binding")
        raw_roi = value.get("main_roi")
        if not isinstance(raw_frame, Mapping):
            raise TypeError("frame_binding must be a mapping")
        if not isinstance(raw_roi, Mapping):
            raise TypeError("main_roi must be a mapping")
        return cls(
            schema_version=str(
                value.get("schema_version", "chip-geometry-profile-v1")
            ),
            profile_id=str(value.get("profile_id", "")),
            frame_binding=FrameBinding.from_dict(raw_frame),
            main_roi=RoiRegion.from_dict(raw_roi),
            generation_direction=str(value.get("generation_direction", "")),
        )

    @property
    def normalized_json(self) -> str:
        return _normalized_json(self.to_dict())

    @property
    def content_fingerprint(self) -> str:
        return hashlib.sha256(self.normalized_json.encode("utf-8")).hexdigest()


__all__ = ["ChipGeometryProfile", "FrameBinding", "RoiRegion"]
