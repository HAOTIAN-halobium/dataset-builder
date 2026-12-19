from __future__ import annotations

from dataclasses import dataclass, field

from .chip_geometry_profile import RoiRegion


@dataclass(frozen=True)
class AnalysisRoiContract:
    """
    Minimal shared contract for the valid detection-candidate region.

    This lightweight runtime constraint sits above calibrated channel geometry:
    - `channel_mask` determines whether a candidate center lies inside the calibrated main channel.
    - `analysis_roi` determines whether it lies in the currently accepted stable detection region.
    - `counting_geometry` defines the counting-line location.
    """

    enabled: bool = False
    frame_width: int = 0
    frame_height: int = 0
    x_min: int = 0
    x_max: int = 0
    y_min: int = 0
    y_max: int = 0
    profile_name: str = "disabled"
    junction_pos: str | None = None
    max_bounds_exclusive: bool = False
    meta: dict[str, object] = field(default_factory=dict)

    def contains_point(self, x: float, y: float) -> bool:
        if not self.enabled:
            return True
        try:
            px = float(x)
            py = float(y)
        except (TypeError, ValueError):
            return False
        if self.max_bounds_exclusive:
            return (
                float(self.x_min) <= px < float(self.x_max)
                and float(self.y_min) <= py < float(self.y_max)
            )
        return (
            float(self.x_min) <= px <= float(self.x_max)
            and float(self.y_min) <= py <= float(self.y_max)
        )

    def to_rect(self) -> tuple[int, int, int, int] | None:
        if not self.enabled:
            return None
        width = max(0, int(self.x_max) - int(self.x_min))
        height = max(0, int(self.y_max) - int(self.y_min))
        return int(self.x_min), int(self.y_min), width, height


def build_analysis_roi_from_region(
    frame_shape,
    region: RoiRegion,
    *,
    profile_name: str | None = None,
) -> AnalysisRoiContract:
    """Adapt a validated half-open ``RoiRegion`` to the legacy ROI consumer."""

    if frame_shape is None or len(frame_shape) < 2:
        raise ValueError("frame_shape must provide height and width")
    frame_height = int(frame_shape[0])
    frame_width = int(frame_shape[1])
    x = int(region.x)
    y = int(region.y)
    width = int(region.width)
    height = int(region.height)
    if frame_width <= 0 or frame_height <= 0:
        raise ValueError("frame_shape dimensions must be positive")
    if width <= 0 or height <= 0:
        raise ValueError("ROI width and height must be positive")
    if x < 0 or y < 0 or x + width > frame_width or y + height > frame_height:
        raise ValueError("ROI extends outside the bound frame")

    roi_id = str(getattr(region, "roi_id", "main_roi") or "main_roi")
    role = str(getattr(region, "role", "main_detection") or "main_detection")
    return AnalysisRoiContract(
        enabled=True,
        frame_width=frame_width,
        frame_height=frame_height,
        x_min=x,
        x_max=x + width,
        y_min=y,
        y_max=y + height,
        profile_name=str(profile_name or roi_id),
        max_bounds_exclusive=True,
        meta={
            "roi_id": roi_id,
            "role": role,
            "bounds_mode": "half_open",
        },
    )


def build_directional_analysis_roi(
    frame_shape,
    junction_pos,
    *,
    enabled: bool = False,
    junction_exclusion_ratio: float = 0.20,
    exit_margin_ratio: float = 0.05,
    profile_name: str = "directional_main_channel",
) -> AnalysisRoiContract:
    if not enabled:
        return AnalysisRoiContract(enabled=False)

    if frame_shape is None or len(frame_shape) < 2:
        return AnalysisRoiContract(enabled=False)

    junction = str(junction_pos or "").strip().upper()
    if junction not in {"R", "L", "T", "B"}:
        return AnalysisRoiContract(enabled=False)

    frame_height = max(1, int(frame_shape[0]))
    frame_width = max(1, int(frame_shape[1]))
    junction_block = _clamp_ratio(junction_exclusion_ratio)
    exit_margin = _clamp_ratio(exit_margin_ratio)

    x_min = 0
    x_max = frame_width - 1
    y_min = 0
    y_max = frame_height - 1

    if junction == "R":
        x_min = round(frame_width * exit_margin)
        x_max = round(frame_width * (1.0 - junction_block))
    elif junction == "L":
        x_min = frame_width - 1 - round(frame_width * (1.0 - junction_block))
        x_max = frame_width - 1 - round(frame_width * exit_margin)
    elif junction == "T":
        y_min = frame_height - 1 - round(frame_height * (1.0 - junction_block))
        y_max = frame_height - 1 - round(frame_height * exit_margin)
    elif junction == "B":
        y_min = round(frame_height * exit_margin)
        y_max = round(frame_height * (1.0 - junction_block))

    x_min = _clamp_int(x_min, 0, frame_width - 1)
    x_max = _clamp_int(max(x_min, x_max), x_min, frame_width - 1)
    y_min = _clamp_int(y_min, 0, frame_height - 1)
    y_max = _clamp_int(max(y_min, y_max), y_min, frame_height - 1)

    return AnalysisRoiContract(
        enabled=True,
        frame_width=frame_width,
        frame_height=frame_height,
        x_min=x_min,
        x_max=x_max,
        y_min=y_min,
        y_max=y_max,
        profile_name=str(profile_name or "directional_main_channel"),
        junction_pos=junction,
        meta={
            "junction_exclusion_ratio": junction_block,
            "exit_margin_ratio": exit_margin,
        },
    )


def detection_in_analysis_roi(
    detection,
    analysis_roi: AnalysisRoiContract | None,
) -> bool:
    if detection is None:
        return False
    if analysis_roi is None or not analysis_roi.enabled:
        return True
    try:
        center_x = detection.get("center_x")
        center_y = detection.get("center_y")
    except AttributeError:
        return False
    return analysis_roi.contains_point(center_x, center_y)


def _clamp_ratio(value: float) -> float:
    try:
        return max(0.0, min(0.49, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _clamp_int(value: int, low: int, high: int) -> int:
    return max(int(low), min(int(high), int(value)))
