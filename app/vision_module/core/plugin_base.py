from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

import numpy as np

from vision_module.core.vision_result import VisionResult


class VisionPluginBase(ABC):
    plugin_name: str = "base_plugin"
    plugin_version: str = "0.0.1"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.is_initialized = False

    def initialize(self) -> None:
        self.is_initialized = True

    @abstractmethod
    def analyze_frame(
        self,
        frame: np.ndarray,
        calibrator=None,
        frame_id: Optional[int] = None,
        timestamp: Optional[float] = None,
    ) -> VisionResult:
        raise NotImplementedError

    def reset(self) -> None:
        pass

    def get_status(self) -> Dict[str, Any]:
        status = {
            "plugin_name": self.plugin_name,
            "plugin_version": self.plugin_version,
            "is_initialized": self.is_initialized,
        }
        snapshot = dict(self.config.get("resolved_recipe_snapshot") or {})
        if snapshot:
            status.update(
                {
                    "recipe_id": snapshot.get("recipe_id"),
                    "recipe_snapshot_sha256": snapshot.get("snapshot_sha256"),
                    "parameter_profile_id": snapshot.get("parameter_profile_id"),
                    "filter_profile_id": snapshot.get("filter_profile_id"),
                    "tracking_profile_id": snapshot.get("tracking_profile_id"),
                }
            )
        return status
