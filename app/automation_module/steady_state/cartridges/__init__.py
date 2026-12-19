# -*- coding: utf-8 -*-
"""Built-in steady-state detector cartridges."""

from .legacy_cv_drift import LegacyCvDriftCartridge
from .window_streak_core import WindowStreakCoreCartridge

__all__ = [
    "LegacyCvDriftCartridge",
    "WindowStreakCoreCartridge",
]
