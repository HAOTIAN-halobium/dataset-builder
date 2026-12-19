"""Lossless cardinal image/ROI conversion at the analysis boundary."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from vision_module.geometry.generation_direction import require_generation_direction
from vision_module.geometry.roi_template import RoiTemplate


@dataclass(frozen=True)
class CardinalFrame:
    source_direction: str
    source_height: int
    source_width: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_direction", require_generation_direction(self.source_direction))
        if self.source_height <= 0 or self.source_width <= 0:
            raise ValueError("Source image dimensions must be positive")

    def to_r(self, image: np.ndarray) -> np.ndarray:
        if image.shape[:2] != (self.source_height, self.source_width):
            raise ValueError("Source image size changed during directional replay")
        k = {"R": 0, "L": 2, "T": 3, "B": 1}[self.source_direction]
        return np.ascontiguousarray(np.rot90(image, k)) if k else image

    def point_from_r(self, x: float, y: float) -> tuple[float, float]:
        if self.source_direction == "L":
            return self.source_width - 1 - x, self.source_height - 1 - y
        if self.source_direction == "T":
            return y, self.source_height - 1 - x
        if self.source_direction == "B":
            return self.source_width - 1 - y, x
        return x, y

    def config_to_r(self, config: dict[str, Any]) -> dict[str, Any]:
        result = dict(config)
        roi = result.get("confirmed_analysis_roi")
        if roi is None:
            return result
        if list(roi["frame_shape"]) != [self.source_height, self.source_width]:
            raise ValueError("Confirmed ROI frame size changed; confirm geometry again")
        if require_generation_direction(roi["generation_direction"]) != self.source_direction:
            raise ValueError("Confirmed ROI direction does not match source direction")
        w, h = self.source_width, self.source_height
        rw, rh = (w, h) if self.source_direction in "RL" else (h, w)
        template = RoiTemplate.from_rect("replay", tuple(roi["rect"]), w, h, self.source_direction)
        result["confirmed_analysis_roi"] = {**roi, "rect": list(template.rect_for(rw, rh, "R")),
            "frame_shape": [rh, rw], "generation_direction": "R"}
        return result
