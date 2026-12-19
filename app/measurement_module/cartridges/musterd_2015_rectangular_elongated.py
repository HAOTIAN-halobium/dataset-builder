from __future__ import annotations

import math

from ..core import (
    PhysicalMeasurementCartridge,
    PhysicalMeasurementInput,
    PhysicalMeasurementResult,
)


class Musterd2015RectangularElongatedCartridge(PhysicalMeasurementCartridge):
    """Sharp-corner rectangular-channel approximation from Musterd et al."""

    cartridge_id = "musterd_2015_rectangular_elongated"
    cartridge_version = "1.0.0"
    source_doi = "10.1039/C4RA15163A"

    def estimate(self, measurement: PhysicalMeasurementInput) -> PhysicalMeasurementResult:
        reason = self._inapplicable_reason(measurement)
        if reason is not None:
            return self._result(validity="not_applicable", reason=reason)

        assert measurement.projected_major_axis_um is not None
        assert measurement.channel_width_um is not None
        assert measurement.channel_height_um is not None
        length = float(measurement.projected_major_axis_um)
        width = float(measurement.channel_width_um)
        height = float(measurement.channel_height_um)
        aspect_ratio = height / width
        length_ratio = length / width

        if not 0.1 <= aspect_ratio <= 1.0:
            return self._result(
                validity="not_applicable",
                reason="channel_aspect_ratio_outside_published_fit_range",
                metadata={"height_to_width_ratio": aspect_ratio},
            )
        if not 2.0 <= length_ratio <= 9.0:
            return self._result(
                validity="not_applicable",
                reason="droplet_length_outside_published_fit_range",
                metadata={"length_to_width_ratio": length_ratio},
            )

        # Musterd et al., eq. (1). For rectangular sharp corners c = 0.
        corner_radius = (2.0 / height + 2.0 / width) ** -1
        body_area = height * width - (4.0 - math.pi) * corner_radius**2
        volume = body_area * (length - width / 3.0)
        if not math.isfinite(volume) or volume <= 0:
            return self._result(validity="error", reason="non_positive_model_volume")

        equivalent_diameter = (6.0 * volume / math.pi) ** (1.0 / 3.0)
        validity = "valid" if length_ratio >= 3.0 else "provisional"
        reason = None if validity == "valid" else "published_short_end_has_weaker_validation"
        return self._result(
            estimated_volume_um3=volume,
            equivalent_diameter_um=equivalent_diameter,
            validity=validity,
            reason=reason,
            metadata={
                "source_doi": self.source_doi,
                "equation": "V=[HW-(4-pi)(2/H+2/W)^(-2)](L-W/3)",
                "sharp_corner_c": 0.0,
                "height_to_width_ratio": aspect_ratio,
                "length_to_width_ratio": length_ratio,
                "projected_length_um": length,
                "channel_width_um": width,
                "channel_height_um": height,
                "regime_label": measurement.regime_label,
            },
        )

    def _inapplicable_reason(self, measurement: PhysicalMeasurementInput):
        if not measurement.calibration_valid:
            return "calibration_not_valid"
        if not measurement.geometry_valid:
            return "projected_geometry_not_valid"
        if measurement.channel_cross_section_profile != "rectangular_sharp_corner":
            return "unsupported_channel_cross_section_profile"
        if measurement.water_phase_wetting != "non_wetting_confirmed":
            return "non_wetting_not_confirmed"
        if not measurement.confinement_confirmed:
            return "droplet_confinement_not_confirmed"
        if not measurement.quasi_static_confirmed:
            return "quasi_static_assumption_not_confirmed"
        if not measurement.thin_film_confirmed:
            return "thin_film_assumption_not_confirmed"
        for value, reason in (
            (measurement.projected_major_axis_um, "missing_projected_major_axis_um"),
            (measurement.projected_minor_axis_um, "missing_projected_minor_axis_um"),
            (measurement.channel_width_um, "missing_channel_width_um"),
            (measurement.channel_height_um, "missing_channel_height_um"),
        ):
            if value is None:
                return reason
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return reason
            if not math.isfinite(parsed) or parsed <= 0:
                return reason
        return None

    def _result(
        self,
        *,
        validity,
        reason,
        estimated_volume_um3=None,
        equivalent_diameter_um=None,
        metadata=None,
    ):
        return PhysicalMeasurementResult(
            estimated_volume_um3=estimated_volume_um3,
            volume_equivalent_diameter_estimate_um=equivalent_diameter_um,
            cartridge_id=self.cartridge_id,
            cartridge_version=self.cartridge_version,
            validity=str(validity),
            reason=reason,
            metadata=dict(metadata or {}),
        )
