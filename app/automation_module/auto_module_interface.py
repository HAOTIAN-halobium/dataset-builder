# -*- coding: utf-8 -*-

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


class AutoModuleInterface(ABC):
    """
    Minimal shared boundary for a future automated intake skill or module.

    the automation interface defines only the connection between the application and future automation modules; it
    does not implement steady-state detection, flow-state assessment, task scheduling, or other
    automation capabilities.
    """

    module_id = "unknown"

    @abstractmethod
    def is_available(self) -> bool:
        """Whether an automation module is actually available for activation in the current runtime."""

    @abstractmethod
    def get_unavailable_reason(self) -> str:
        """Return a reason for the UI and logs when automation is unavailable."""

    @abstractmethod
    def get_mode_label(self) -> str:
        """Return a module/mode label suitable for UI display."""

    @abstractmethod
    def enter(self, context: Optional[Dict[str, Any]] = None) -> bool:
        """Attempt to enter automatic mode; the the automation interface default implementation may simply return False."""

    @abstractmethod
    def exit(self) -> None:
        """Cleanup hook when leaving automatic mode."""

    @abstractmethod
    def update(self, runtime_snapshot: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        Periodic update entry point for future automatic mode.

        the automation interface may return None as a placeholder.
        Future implementations may return suggested actions such as changing conditions, starting
        recording, or waiting for steady state.
        """
