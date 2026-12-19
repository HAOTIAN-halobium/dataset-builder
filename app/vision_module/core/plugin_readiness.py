# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import numpy as np

from vision_module.core.plugin_contract import smoke_test_plugin
from vision_module.core.plugin_registry import create_default_registry


READY = "ready"
ASSET_BLOCKED = "asset_blocked"
DEPENDENCY_BLOCKED = "dependency_blocked"
CONSTRUCTION_FAILED = "construction_failed"
BAD_FRAME = "bad_frame"


def collect_preflight_reason(result) -> str:
    messages = []
    for event in list(getattr(result, "events", []) or []):
        message = str(getattr(event, "message", "") or "").strip()
        if message:
            messages.append(message)
    return " | ".join(messages)


def classify_preflight_result(result) -> Tuple[str, str]:
    if not bool(getattr(result, "bad_frame", False)):
        return READY, ""

    message_text = collect_preflight_reason(result)
    lowered = message_text.lower()
    if "optional dependency" in lowered:
        return DEPENDENCY_BLOCKED, message_text
    if "required file" in lowered:
        return ASSET_BLOCKED, message_text
    return BAD_FRAME, message_text


def preflight_plugin_instance(plugin, frame: Optional[np.ndarray] = None) -> Dict[str, Any]:
    recipe_snapshot = dict(getattr(plugin, "resolved_recipe_snapshot", {}) or {})
    try:
        result = smoke_test_plugin(plugin, frame=frame)
    except Exception as exc:
        return {
            "status": getattr(exc, "status", CONSTRUCTION_FAILED),
            "reason": f"{type(exc).__name__}: {exc}",
            "resolved_plugin_name": str(
                getattr(plugin, "plugin_name", plugin.__class__.__name__)
            ),
            "algorithm_name": str(
                getattr(
                    plugin,
                    "wrapped_plugin_name",
                    getattr(plugin, "plugin_name", plugin.__class__.__name__),
                )
            ),
            "cartridge_family": str(getattr(plugin, "cartridge_family", "")),
            "cartridge_variant": str(getattr(plugin, "cartridge_variant", "")),
            "declared_runtime_mode": str(getattr(plugin, "runtime_mode", "")),
            "execution_mode": str(getattr(plugin, "execution_mode", "")),
            "recipe_id": recipe_snapshot.get("recipe_id"),
            "recipe_snapshot_sha256": recipe_snapshot.get("snapshot_sha256"),
        }

    status, reason = classify_preflight_result(result)
    return {
        "status": status,
        "reason": reason,
        "resolved_plugin_name": str(getattr(plugin, "plugin_name", plugin.__class__.__name__)),
        "algorithm_name": str(
            getattr(
                plugin,
                "wrapped_plugin_name",
                getattr(plugin, "plugin_name", plugin.__class__.__name__),
            )
        ),
        "cartridge_family": str(getattr(plugin, "cartridge_family", "")),
        "cartridge_variant": str(getattr(plugin, "cartridge_variant", "")),
        "declared_runtime_mode": str(getattr(plugin, "runtime_mode", "")),
        "execution_mode": str(
            getattr(
                plugin,
                "execution_mode",
                "native_offline"
                if str(getattr(plugin, "runtime_mode", "")).lower() == "offline"
                else "",
            )
        ),
        "recipe_id": recipe_snapshot.get("recipe_id"),
        "recipe_snapshot_sha256": recipe_snapshot.get("snapshot_sha256"),
    }


def preflight_plugin_by_name(
    plugin_name,
    *,
    runtime_mode,
    config=None,
    registry=None,
    frame: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    registry = registry or create_default_registry()
    try:
        plugin = registry.create_for_runtime_mode(
            str(plugin_name),
            runtime_mode=str(runtime_mode),
            config=config,
        )
    except Exception as exc:
        return {
            "status": getattr(exc, "status", CONSTRUCTION_FAILED),
            "reason": f"{type(exc).__name__}: {exc}",
            "resolved_plugin_name": str(plugin_name),
            "algorithm_name": str(plugin_name),
            "cartridge_family": "",
            "cartridge_variant": "",
            "declared_runtime_mode": str(runtime_mode),
            "execution_mode": "",
        }

    info = preflight_plugin_instance(plugin, frame=frame)
    info["requested_plugin_name"] = str(plugin_name)
    return info
