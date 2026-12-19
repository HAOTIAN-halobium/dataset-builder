# -*- coding: utf-8 -*-
"""window default consecutive-window steady-state cartridge."""

from __future__ import annotations

import numpy as np

from automation_module.steady_state.core import (
    CARTRIDGE_WINDOW_STREAK_CORE,
    BaseSteadyStateCartridge,
)


class WindowStreakCoreCartridge(BaseSteadyStateCartridge):
    """
    Consecutive-window steady-state rule promoted as the window default core.

    The rule is derived from stability's weak-supervision shape: require several
    adjacent windows with small CV, small window-to-window mean drift, and low
    within-window slope. It is a practical live-testing default, not final
    scientific validation.
    """

    def __init__(
        self,
        *,
        name: str = CARTRIDGE_WINDOW_STREAK_CORE,
        version: str = "default",
        status: str = "window_default_practice_core",
        window_size: int = 30,
        dead_time_sec: float = 30.0,
        timeout_sec: float = 300.0,
        candidate_consecutive_windows: int = 3,
        candidate_mean_delta_ratio_threshold: float = 0.03,
        candidate_slope_ratio_threshold: float = 0.0005,
        candidate_cv_threshold: float = 0.03,
        **_unused,
    ):
        self.candidate_consecutive_windows = max(1, int(candidate_consecutive_windows))
        self.candidate_mean_delta_ratio_threshold = float(
            candidate_mean_delta_ratio_threshold
        )
        self.candidate_slope_ratio_threshold = float(candidate_slope_ratio_threshold)
        self.candidate_cv_threshold = float(candidate_cv_threshold)
        super().__init__(
            name=name,
            version=version,
            status=status,
            window_size=window_size,
            dead_time_sec=dead_time_sec,
            timeout_sec=timeout_sec,
            required_buffer_len=window_size * self.candidate_consecutive_windows,
        )

    def _check_stability(self) -> bool:
        dias = np.array(self.dia_buffer)
        times = np.array(self.time_buffer)
        windows = [
            dias[index * self.window_size : (index + 1) * self.window_size]
            for index in range(self.candidate_consecutive_windows)
        ]
        means = [float(np.mean(window)) for window in windows]
        stds = [float(np.std(window)) for window in windows]
        cvs = [
            (std / mean) if abs(mean) > 0.001 else float("inf")
            for mean, std in zip(means, stds)
        ]
        slopes = [self._linear_slope(window) for window in windows]
        slope_ratios = [
            abs(slope) / abs(mean) if abs(mean) > 0.001 else float("inf")
            for slope, mean in zip(slopes, means)
        ]

        mean_delta_ratios = []
        for previous, current in zip(means[:-1], means[1:]):
            denominator = abs(previous) if abs(previous) > 0.001 else abs(current)
            mean_delta_ratios.append(
                abs(current - previous) / denominator if denominator > 0.001 else float("inf")
            )

        all_cv_ok = all(cv <= self.candidate_cv_threshold for cv in cvs)
        all_slope_ok = all(
            ratio <= self.candidate_slope_ratio_threshold
            for ratio in slope_ratios
        )
        all_mean_delta_ok = all(
            ratio <= self.candidate_mean_delta_ratio_threshold
            for ratio in mean_delta_ratios
        )

        time_span = float(times[-1] - times[0])
        freq_hz = (len(times) - 1) / time_span if time_span > 0 else 0.0
        mean_dia = float(np.mean(dias))
        std_dia = float(np.std(dias))
        cv_dia = std_dia / mean_dia if mean_dia > 0.001 else 0.0
        max_mean_delta = max(mean_delta_ratios) if mean_delta_ratios else 0.0
        max_slope_ratio = max(slope_ratios) if slope_ratios else 0.0
        max_window_cv = max(cvs) if cvs else 0.0

        self.current_stats = {
            **self._empty_stats(),
            "mean_dia": round(mean_dia, 2),
            "std_dia": round(std_dia, 2),
            "cv_dia": round(cv_dia, 4),
            "drift_rate": round(max_mean_delta, 4),
            "freq_hz": round(freq_hz, 2),
            "candidate_consecutive_windows": self.candidate_consecutive_windows,
            "candidate_mean_delta_ratio_max": round(max_mean_delta, 6),
            "candidate_slope_ratio_max": round(max_slope_ratio, 8),
            "candidate_window_cv_max": round(max_window_cv, 6),
            "candidate_runtime_substitute": (
                "window_cv_threshold_replaces_unavailable_tail_std_ratio"
            ),
        }
        return bool(all_cv_ok and all_slope_ok and all_mean_delta_ok)

    @staticmethod
    def _linear_slope(values):
        if len(values) < 2:
            return 0.0
        xs = np.arange(len(values), dtype=float)
        ys = np.asarray(values, dtype=float)
        return float(np.polyfit(xs, ys, 1)[0])
