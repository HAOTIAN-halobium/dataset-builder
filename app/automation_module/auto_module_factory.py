# -*- coding: utf-8 -*-

from __future__ import annotations

from .auto_module_interface import AutoModuleInterface
from .pressure_sequence_auto_module import PressureSequenceAutoModule
from .unavailable_auto_module import UnavailableAutoModule


def create_auto_module(module_name=None) -> AutoModuleInterface:
    """
    Minimal factory boundary for the automation interface.

    Currently returns only the unavailable placeholder.
    When actual automation modules are added, the application should continue to use this factory
    boundary.
    """

    normalized = str(module_name or "unavailable").strip().lower()
    if normalized in {"", "unavailable", "none"}:
        return UnavailableAutoModule()
    if normalized in {"pressure_sequence", "sequence", "semi_auto_sequence"}:
        return PressureSequenceAutoModule()

    return UnavailableAutoModule(requested_module=normalized)
