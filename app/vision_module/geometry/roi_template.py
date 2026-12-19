"""Reusable ROI geometry, independent of camera admission and physical calibration."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from vision_module.geometry.generation_direction import require_generation_direction

Bounds = tuple[float, float, float, float]


def rotate_bounds(bounds: Bounds, direction: str) -> Bounds:
    """Map half-open normalized R coordinates to the chosen camera direction."""
    x0, y0, x1, y1 = bounds
    direction = require_generation_direction(direction)
    if direction == "L":
        return 1 - x1, 1 - y1, 1 - x0, 1 - y0
    if direction == "T":
        return y0, 1 - x1, y1, 1 - x0
    if direction == "B":
        return 1 - y1, x0, 1 - y0, x1
    return bounds


@dataclass(frozen=True)
class RoiTemplate:
    template_id: str
    name: str
    bounds_r: Bounds | None = None  # None retains the current directional recipe default.

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("Template name is required")
        if self.bounds_r is not None:
            a, b, c, d = self.bounds_r
            if not all(isfinite(v) for v in self.bounds_r) or not (0 <= a < c <= 1 and 0 <= b < d <= 1):
                raise ValueError("Template ROI must be a positive rectangle inside the image")

    @classmethod
    def from_rect(cls, name: str, rect: tuple[int, int, int, int], width: int, height: int,
                  direction: str, template_id: str = "") -> RoiTemplate:
        if width <= 0 or height <= 0:
            raise ValueError("An image is required to save an ROI template")
        x, y, w, h = rect
        current = (x / width, y / height, (x + w) / width, (y + h) / height)
        inverse = {"R": "R", "L": "L", "T": "B", "B": "T"}[require_generation_direction(direction)]
        return cls(template_id, name.strip(), rotate_bounds(current, inverse))

    def rect_for(self, width: int, height: int, direction: str) -> tuple[int, int, int, int]:
        if self.bounds_r is None:
            raise ValueError("The built-in template uses the current recipe's directional ROI")
        if width <= 0 or height <= 0:
            raise ValueError("Image dimensions must be positive")
        a, b, c, d = rotate_bounds(self.bounds_r, direction)
        x0, y0 = min(width - 1, round(a * width)), min(height - 1, round(b * height))
        x1, y1 = min(width, max(x0 + 1, round(c * width))), min(height, max(y0 + 1, round(d * height)))
        return x0, y0, x1 - x0, y1 - y0
