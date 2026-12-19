# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Any, Dict, Optional

from .auto_module_interface import AutoModuleInterface


class UnavailableAutoModule(AutoModuleInterface):
    """
    Default placeholder implementation.

    Indicates that the application supports a future automation module at this boundary, but no
    implementation is currently available.
    """

    module_id = "unavailable"

    def __init__(self, requested_module: Optional[str] = None):
        requested = str(requested_module or self.module_id).strip() or self.module_id
        self.requested_module = requested

    def is_available(self) -> bool:
        return False

    def get_unavailable_reason(self) -> str:
        if self.requested_module != self.module_id:
            return f"AUTO module '{self.requested_module}' is unavailable."
        return 'No AUTO module is available.'

    def get_mode_label(self) -> str:
        return "UNAVAILABLE"

    def enter(self, context: Optional[Dict[str, Any]] = None) -> bool:
        return False

    def exit(self) -> None:
        return None

    def update(self, runtime_snapshot: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        return None
