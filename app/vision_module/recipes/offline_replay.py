"""One generic adapter for replaying any live recipe in the offline host."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict

from vision_module.core.host_capability import VisionHostCapability
from vision_module.core.plugin_base import VisionPluginBase
from vision_module.core.tuning_capability import (
    VisionTuningCapability,
    VisionTuningSchemaCapability,
)
from vision_module.core.vision_result import VisionResult


class RecipeOfflineReplayAdapter(
    VisionPluginBase,
    VisionHostCapability,
    VisionTuningCapability,
    VisionTuningSchemaCapability,
):
    runtime_mode = "offline"
    execution_mode = "live_frame_replay"

    def __init__(self, wrapped_plugin, *, plugin_name: str, resolved_recipe):
        super().__init__(config={"resolved_recipe_snapshot": resolved_recipe.to_dict()})
        self._wrapped_plugin = wrapped_plugin
        self.plugin_name = str(plugin_name)
        self.plugin_version = (
            f"{getattr(wrapped_plugin, 'plugin_version', '0.0.0')}+offline-replay"
        )
        self.wrapped_plugin_name = str(getattr(wrapped_plugin, "plugin_name", "unknown"))
        self.cartridge_family = str(
            getattr(wrapped_plugin, "cartridge_family", resolved_recipe.manifest_id)
        )
        self.cartridge_variant = (
            f"{getattr(wrapped_plugin, 'cartridge_variant', 'live')}_offline_replay"
        )
        self.resolved_recipe_snapshot = resolved_recipe.to_dict()
        self.recipe_snapshot_sha256 = resolved_recipe.snapshot_sha256
        self.last_detections = []
        self.is_initialized = bool(getattr(wrapped_plugin, "is_initialized", True))

    def analyze_frame(self, frame, calibrator=None, frame_id=None, timestamp=None):
        result = self._wrapped_plugin.analyze_frame(
            frame,
            calibrator=calibrator,
            frame_id=frame_id,
            timestamp=timestamp,
        )
        if not isinstance(result, VisionResult):
            raise TypeError(
                f"{self.wrapped_plugin_name}.analyze_frame returned "
                f"{type(result).__name__}; expected VisionResult"
            )
        self.last_detections = list(getattr(self._wrapped_plugin, "last_detections", []))
        meta = dict(getattr(result, "meta", None) or {})
        meta.update(
            {
                "execution_mode": self.execution_mode,
                "host_runtime_mode": self.runtime_mode,
                "source_runtime_mode": getattr(self._wrapped_plugin, "runtime_mode", "live"),
                "adapter_plugin_name": self.plugin_name,
                "wrapped_plugin_name": self.wrapped_plugin_name,
                "recipe_id": self.resolved_recipe_snapshot["recipe_id"],
                "recipe_snapshot_sha256": self.recipe_snapshot_sha256,
            }
        )
        result.meta = meta
        return result

    def reset(self) -> None:
        self.last_detections = []
        self._wrapped_plugin.reset()

    def reset_counting_state(self) -> None:
        self.last_detections = []
        resetter = getattr(self._wrapped_plugin, "reset_counting_state", None)
        if callable(resetter):
            resetter()
        else:
            self._wrapped_plugin.reset()

    @staticmethod
    def _mapping_payload(value: Any) -> Dict[str, Any]:
        if isinstance(value, Mapping):
            return dict(value)
        return {}

    def get_status(self) -> Dict[str, Any]:
        getter = getattr(self._wrapped_plugin, "get_status", None)
        status = self._mapping_payload(getter()) if callable(getter) else {}
        status.update(
            {
                "plugin_name": self.plugin_name,
                "plugin_version": self.plugin_version,
                "runtime_mode": self.runtime_mode,
                "execution_mode": self.execution_mode,
                "wrapped_plugin_name": self.wrapped_plugin_name,
                "recipe_snapshot_sha256": self.recipe_snapshot_sha256,
                "is_initialized": self.is_initialized,
            }
        )
        return status

    def get_host_capabilities(self) -> Dict[str, Any]:
        getter = getattr(self._wrapped_plugin, "get_host_capabilities", None)
        capabilities = self._mapping_payload(getter()) if callable(getter) else {}
        capabilities["offline_replay_adapter"] = {
            "available": True,
            "execution_mode": self.execution_mode,
            "wrapped_plugin_name": self.wrapped_plugin_name,
            "source_runtime_mode": getattr(self._wrapped_plugin, "runtime_mode", "live"),
        }
        return capabilities

    def get_tuning_state(self) -> Dict[str, Any]:
        getter = getattr(self._wrapped_plugin, "get_tuning_state", None)
        return self._mapping_payload(getter()) if callable(getter) else {}

    def set_tuning_value(self, key: str, value: Any) -> bool:
        setter = getattr(self._wrapped_plugin, "set_tuning_value", None)
        return bool(setter(key, value)) if callable(setter) else False

    def get_tuning_schema(self) -> list[Dict[str, Any]]:
        getter = getattr(self._wrapped_plugin, "get_tuning_schema", None)
        raw_schema = getter() if callable(getter) else None
        if not isinstance(raw_schema, (list, tuple)):
            return []
        return [dict(item) for item in raw_schema if isinstance(item, Mapping)]
