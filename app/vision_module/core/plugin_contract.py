import inspect
from typing import Any, Optional

import numpy as np

from vision_module.core.vision_result import ChannelResult, VisionMetrics, VisionResult


class PluginContractError(Exception):
    """Raised when a vision plugin or its result violates the core contract."""


def validate_plugin(plugin: Any) -> None:
    if plugin is None:
        raise PluginContractError("Plugin must not be None.")

    for attribute_name in ("plugin_name", "plugin_version"):
        if not hasattr(plugin, attribute_name):
            raise PluginContractError(
                f"Plugin is missing required attribute '{attribute_name}'."
            )

        value = getattr(plugin, attribute_name)
        if not isinstance(value, str) or not value.strip():
            raise PluginContractError(
                f"Plugin attribute '{attribute_name}' must be a non-empty string."
            )

    for method_name in ("analyze_frame", "reset"):
        method = getattr(plugin, method_name, None)
        if not callable(method):
            raise PluginContractError(
                f"Plugin must provide callable method '{method_name}'."
            )

    analyze_frame = plugin.analyze_frame
    try:
        signature = inspect.signature(analyze_frame)
    except (TypeError, ValueError) as exc:
        raise PluginContractError(
            "Unable to inspect plugin analyze_frame() signature."
        ) from exc

    try:
        signature.bind(
            object(),
            calibrator=None,
            frame_id=0,
            timestamp=0.0,
        )
    except TypeError as exc:
        raise PluginContractError(
            "Plugin analyze_frame() must accept frame plus keyword arguments "
            "calibrator, frame_id, and timestamp."
        ) from exc


def validate_vision_result(result: Any) -> None:
    if not isinstance(result, VisionResult):
        raise PluginContractError(
            f"Plugin analyze_frame() must return VisionResult, got "
            f"{type(result).__name__}."
        )

    if not isinstance(result.channel, ChannelResult):
        raise PluginContractError("VisionResult.channel must be ChannelResult.")

    if not isinstance(result.metrics, VisionMetrics):
        raise PluginContractError("VisionResult.metrics must be VisionMetrics.")

    for attribute_name in ("droplets", "events", "overlay_primitives"):
        value = getattr(result, attribute_name, None)
        if not isinstance(value, list):
            raise PluginContractError(
                f"VisionResult.{attribute_name} must be a list."
            )


def smoke_test_plugin(
    plugin: Any,
    frame: Optional[np.ndarray] = None,
) -> VisionResult:
    validate_plugin(plugin)

    if frame is None:
        frame = np.zeros((256, 256), dtype=np.uint8)

    result = plugin.analyze_frame(
        frame,
        calibrator=None,
        frame_id=0,
        timestamp=0.0,
    )
    validate_vision_result(result)
    plugin.reset()
    return result
