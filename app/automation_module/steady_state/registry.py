# -*- coding: utf-8 -*-
"""Registry for steady-state detector cartridges."""

from __future__ import annotations

from automation_module.steady_state.cartridges import (
    LegacyCvDriftCartridge,
    WindowStreakCoreCartridge,
)
from automation_module.steady_state.core import (
    CARTRIDGE_LEGACY_CV_DRIFT,
    CARTRIDGE_stability_CANDIDATE_ALIAS,
    CARTRIDGE_WINDOW_STREAK_CORE,
)


_ALIASES = {
    CARTRIDGE_stability_CANDIDATE_ALIAS: CARTRIDGE_WINDOW_STREAK_CORE,
}

_FACTORIES = {
    CARTRIDGE_LEGACY_CV_DRIFT: LegacyCvDriftCartridge,
    CARTRIDGE_WINDOW_STREAK_CORE: WindowStreakCoreCartridge,
}


def normalize_steady_state_cartridge_name(name: str | None) -> str:
    key = str(name or CARTRIDGE_WINDOW_STREAK_CORE).strip().lower()
    return key or CARTRIDGE_WINDOW_STREAK_CORE


def available_steady_state_cartridges(include_aliases: bool = True) -> list[str]:
    names = sorted(_FACTORIES.keys())
    if include_aliases:
        names.extend(sorted(_ALIASES.keys()))
    return names


def create_steady_state_cartridge(cartridge_name=None, **config):
    """Create a steady-state detector cartridge from a registry name or alias."""
    requested_name = normalize_steady_state_cartridge_name(
        cartridge_name
        or config.pop("cartridge_name", None)
        or config.pop("profile_name", None)
    )
    canonical_name = _ALIASES.get(requested_name, requested_name)
    if canonical_name not in _FACTORIES:
        available = ", ".join(available_steady_state_cartridges()) or "<none>"
        raise ValueError(
            f"Unknown steady-state cartridge: {requested_name}. Available: {available}"
        )

    clean_config = dict(config)
    clean_config.pop("canonical_cartridge_name", None)
    clean_config.pop("alias_for", None)
    clean_config["name"] = requested_name
    if requested_name in _ALIASES and "status" not in clean_config:
        clean_config["status"] = "compatibility_alias_for_window_streak_core"
    return _FACTORIES[canonical_name](**clean_config)
