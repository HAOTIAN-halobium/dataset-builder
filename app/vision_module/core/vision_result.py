from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np


Point = Tuple[float, float]
Line = Tuple[Point, Point]


@dataclass
class OverlayPrimitive:
    """Structured UI-only drawing instruction."""

    primitive_type: str
    points: List[Point] = field(default_factory=list)
    center: Optional[Point] = None
    radius: Optional[float] = None
    text: Optional[str] = None
    color: Tuple[int, int, int] = (0, 255, 0)
    thickness: int = 1
    label: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DropletResult:
    id: Optional[int] = None
    center_x: Optional[float] = None
    center_y: Optional[float] = None
    diameter_px: Optional[float] = None
    diameter_um: Optional[float] = None
    projected_area_px2: Optional[float] = None
    projected_area_um2: Optional[float] = None
    projected_equivalent_diameter_px: Optional[float] = None
    projected_equivalent_diameter_um: Optional[float] = None
    projected_major_axis_px: Optional[float] = None
    projected_minor_axis_px: Optional[float] = None
    projected_major_axis_um: Optional[float] = None
    projected_minor_axis_um: Optional[float] = None
    projected_orientation_deg: Optional[float] = None
    projected_circularity: Optional[float] = None
    geometry_source: str = "unknown"
    geometry_valid: bool = False
    geometry_invalid_reason: Optional[str] = None
    estimated_volume_um3: Optional[float] = None
    volume_equivalent_diameter_estimate_um: Optional[float] = None
    physical_estimator_cartridge_id: Optional[str] = None
    physical_estimator_version: Optional[str] = None
    estimate_validity: str = "not_applicable"
    estimate_reason: Optional[str] = None
    bbox: Optional[Tuple[int, int, int, int]] = None
    contour: Optional[np.ndarray] = None
    confidence: Optional[float] = None
    tag: str = "unknown"
    timestamp: Optional[float] = None
    measurement_valid: bool = False
    pixel_measurement_valid: bool = False
    channel_valid: Optional[bool] = None
    coordinate_space: str = "pixel"
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChannelResult:
    junction_pos: Optional[Union[str, Point]] = None
    roi: Optional[Tuple[int, int, int, int]] = None
    channel_width_px: Optional[float] = None
    um_per_pixel: Optional[float] = None
    calibration_status: str = "unknown"
    meta: Dict[str, Any] = field(default_factory=dict)
    real_width_um: Optional[float] = None
    flow_direction: Optional[str] = None
    is_horizontal: Optional[bool] = None
    mask_polygon: Optional[List[Point]] = None
    wall_lines: List[Line] = field(default_factory=list)
    calibration_slice_pos: Optional[float] = None
    calibration_geometry: Dict[str, Any] = field(default_factory=dict)


@dataclass
class VisionMetrics:
    total_count: int = 0
    recent_mean_px: Optional[float] = None
    recent_std_px: Optional[float] = None
    recent_mean_um: Optional[float] = None
    recent_std_um: Optional[float] = None
    recent_hz: Optional[float] = None
    current_flow_state: str = "unknown"
    stability_score: Optional[float] = None
    measurement_unit: str = "px"
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class VisionEvent:
    event_type: str
    timestamp: float
    frame_id: Optional[int] = None
    droplet: Optional[DropletResult] = None
    severity: str = "info"
    message: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class VisionResult:
    frame_id: Optional[int] = None
    timestamp: Optional[float] = None

    algorithm_name: str = "unknown"
    analysis_fps: Optional[float] = None
    latency_ms: Optional[float] = None
    frame_gap_count: int = 0

    droplets: List[DropletResult] = field(default_factory=list)
    channel: ChannelResult = field(default_factory=ChannelResult)
    metrics: VisionMetrics = field(default_factory=VisionMetrics)
    events: List[VisionEvent] = field(default_factory=list)

    # Short-term legacy compatibility: old algorithms already draw lines and boxes directly on the frame.
    annotated_frame: Optional[np.ndarray] = None

    # Long-term goal: gradually replace annotated_frame with overlay primitives.
    overlay_primitives: List[OverlayPrimitive] = field(default_factory=list)

    bad_frame: bool = False
    warning_flags: List[str] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def has_new_droplet(self) -> bool:
        return any(event.event_type == "new_droplet_detected" for event in self.events)

    def to_dataset_events(self) -> List[VisionEvent]:
        return [
            event
            for event in self.events
            if event.event_type in {
                "new_droplet_detected",
                "bad_frame",
                "unstable_flow",
                "aliasing_warning",
            }
        ]
