from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class PhysicalMeasurementInput:
    """Calibrated evidence and declared assumptions for one estimate."""

    projected_major_axis_um: Optional[float]
    projected_minor_axis_um: Optional[float]
    channel_width_um: Optional[float]
    channel_height_um: Optional[float]
    channel_cross_section_profile: str
    water_phase_wetting: str
    calibration_valid: bool
    geometry_valid: bool
    confinement_confirmed: bool
    quasi_static_confirmed: bool
    thin_film_confirmed: bool
    regime_label: str = "unknown"


@dataclass(frozen=True)
class PhysicalMeasurementResult:
    estimated_volume_um3: Optional[float] = None
    volume_equivalent_diameter_estimate_um: Optional[float] = None
    cartridge_id: Optional[str] = None
    cartridge_version: Optional[str] = None
    validity: str = "not_applicable"
    reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class PhysicalMeasurementCartridge(ABC):
    cartridge_id = "unknown"
    cartridge_version = "0.0.0"

    @abstractmethod
    def estimate(self, measurement: PhysicalMeasurementInput) -> PhysicalMeasurementResult:
        raise NotImplementedError

