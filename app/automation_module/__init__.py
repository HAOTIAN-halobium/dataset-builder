# -*- coding: utf-8 -*-

"""
Production entry point for future automation modules.

the automation interface only establishes the directory, interfaces, and default unavailable placeholder; it does not
implement actual automation here.
"""

from .auto_module_factory import create_auto_module
from .auto_module_interface import AutoModuleInterface
from .pressure_sequence_auto_module import PressureSequenceAutoModule
from .unavailable_auto_module import UnavailableAutoModule

__all__ = [
    "AutoModuleInterface",
    "PressureSequenceAutoModule",
    "UnavailableAutoModule",
    "create_auto_module",
]
