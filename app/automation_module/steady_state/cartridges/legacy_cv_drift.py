# -*- coding: utf-8 -*-
"""Deprecated legacy CV+drift steady-state cartridge."""

from __future__ import annotations

import numpy as np

from automation_module.steady_state.core import (
    CARTRIDGE_LEGACY_CV_DRIFT,
    BaseSteadyStateCartridge,
)


class LegacyCvDriftCartridge(BaseSteadyStateCartridge):
    """
    Historical CV+drift rule kept for comparison and fallback.

    It is no longer the default runtime core after window because the legacy
    data-intake path did not reliably use this detector as an operational gate.
    """

    def __init__(
        self,
        *,
        name: str = CARTRIDGE_LEGACY_CV_DRIFT,
        version: str = "legacy",
        status: str = "deprecated_legacy_fallback",
        window_size: int = 60,
        dead_time_sec: float = 10.0,
        timeout_sec: float = 150.0,
        cv_dia_threshold: float = 0.03,
        drift_threshold: float = 0.02,
        **_unused,
    ):
        self.cv_dia_threshold = float(cv_dia_threshold)
        self.drift_threshold = float(drift_threshold)
        super().__init__(
            name=name,
            version=version,
            status=status,
            window_size=window_size,
            dead_time_sec=dead_time_sec,
            timeout_sec=timeout_sec,
            required_buffer_len=window_size,
        )

    def _check_stability(self) -> bool:
        dias = np.array(self.dia_buffer)
        times = np.array(self.time_buffer)
        mean_dia = float(np.mean(dias))
        std_dia = float(np.std(dias))
        if mean_dia <= 0.001:
            return False

        cv_dia = std_dia / mean_dia
        mean_first_half = float(np.mean(dias[: self.half_window]))
        mean_second_half = float(np.mean(dias[self.half_window :]))
        drift_rate = abs(mean_second_half - mean_first_half) / mean_dia
        time_span = float(times[-1] - times[0])
        freq_hz = (self.window_size - 1) / time_span if time_span > 0 else 0.0

        self.current_stats = {
            **self._empty_stats(),
            "mean_dia": round(mean_dia, 2),
            "std_dia": round(std_dia, 2),
            "cv_dia": round(cv_dia, 4),
            "drift_rate": round(drift_rate, 4),
            "freq_hz": round(freq_hz, 2),
        }
        return bool(cv_dia < self.cv_dia_threshold and drift_rate < self.drift_threshold)
