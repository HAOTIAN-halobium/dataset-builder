from __future__ import annotations

from typing import Dict, Iterable, Type

from .core import PhysicalMeasurementCartridge


class PhysicalMeasurementRegistry:
    """Small explicit registry for swappable physical-estimation cartridges."""

    def __init__(self):
        self._cartridges: Dict[str, Type[PhysicalMeasurementCartridge]] = {}

    def register(self, cartridge_type: Type[PhysicalMeasurementCartridge]) -> None:
        cartridge_id = str(getattr(cartridge_type, "cartridge_id", "") or "").strip()
        if not cartridge_id:
            raise ValueError("Physical measurement cartridge needs a cartridge_id.")
        if cartridge_id in self._cartridges:
            raise ValueError(f"Duplicate physical measurement cartridge: {cartridge_id}")
        self._cartridges[cartridge_id] = cartridge_type

    def create(self, cartridge_id: str) -> PhysicalMeasurementCartridge:
        key = str(cartridge_id or "").strip()
        if key not in self._cartridges:
            available = ", ".join(sorted(self._cartridges)) or "<none>"
            raise ValueError(
                f"Unknown physical measurement cartridge: {key}. Available: {available}"
            )
        return self._cartridges[key]()

    def names(self) -> Iterable[str]:
        return tuple(sorted(self._cartridges))


def create_default_physical_measurement_registry() -> PhysicalMeasurementRegistry:
    from .cartridges.musterd_2015_rectangular_elongated import (
        Musterd2015RectangularElongatedCartridge,
    )

    registry = PhysicalMeasurementRegistry()
    registry.register(Musterd2015RectangularElongatedCartridge)
    return registry

