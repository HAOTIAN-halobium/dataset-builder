# -*- coding: utf-8 -*-
"""
Steady-state detector cartridge entrypoint.

Steady-state detectors are organized as cartridges: the application creates them only through the
registry. Rules may be legacy hard-coded rules, new window-based rules, or future model-based rules.
"""

from .core import (
    CARTRIDGE_LEGACY_CV_DRIFT,
    CARTRIDGE_stability_CANDIDATE_ALIAS,
    CARTRIDGE_WINDOW_STREAK_CORE,
    PROFILE_LEGACY_CV_DRIFT,
    PROFILE_stability_CANDIDATE,
    BaseSteadyStateCartridge,
)
from .registry import (
    available_steady_state_cartridges,
    create_steady_state_cartridge,
    normalize_steady_state_cartridge_name,
)

__all__ = [
    "BaseSteadyStateCartridge",
    "CARTRIDGE_LEGACY_CV_DRIFT",
    "CARTRIDGE_stability_CANDIDATE_ALIAS",
    "CARTRIDGE_WINDOW_STREAK_CORE",
    "PROFILE_LEGACY_CV_DRIFT",
    "PROFILE_stability_CANDIDATE",
    "available_steady_state_cartridges",
    "create_steady_state_cartridge",
    "normalize_steady_state_cartridge_name",
]
