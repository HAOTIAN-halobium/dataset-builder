from __future__ import annotations

from typing import Any, Dict, Optional

from vision_module.core.host_capability import VisionHostCapability
from vision_module.core.vision_result import DropletResult, VisionResult


def collect_vision_host_capabilities(
    vision_worker: Any,
    latest_result: Optional[VisionResult],
    *,
    tuning_schema=None,
) -> Dict[str, Any]:
    plugin = getattr(vision_worker, "plugin", None)
    declared = _read_declared_capabilities(plugin)

    counting_declared = bool(
        _capability_flag(declared, "counting", default=False)
    )
    regime_declared = bool(
        _capability_flag(declared, "regime_label", default=False)
    )
    tuning_declared = bool(
        _capability_flag(
            declared,
            "tuning",
            default=bool(isinstance(tuning_schema, list) and tuning_schema),
        )
    )

    total_count = None
    if latest_result is not None and counting_declared:
        try:
            total_count = int(latest_result.metrics.total_count)
        except (TypeError, ValueError, AttributeError):
            total_count = 0

    regime_label = "UNAVAILABLE"
    regime_source = "unavailable"
    if regime_declared:
        regime_label, regime_source = resolve_regime_label(latest_result)

    return {
        "counting_declared": counting_declared,
        "regime_declared": regime_declared,
        "tuning_declared": tuning_declared,
        "total_count": total_count,
        "regime_label": regime_label,
        "regime_source": regime_source,
        "counting_notice": (
            ""
            if counting_declared
            else "Current cartridge does not expose host counting capability."
        ),
        "regime_notice": (
            ""
            if regime_declared
            else "Current cartridge does not expose host regime capability."
        ),
        "tuning_notice": (
            ""
            if tuning_declared
            else "Current cartridge does not expose live tuning capability."
        ),
    }


def resolve_regime_label(latest_result: Optional[VisionResult]):
    if latest_result is None:
        return "NONE", "no_result"

    metrics = getattr(latest_result, "metrics", None)
    if metrics is not None:
        current_flow_state = str(getattr(metrics, "current_flow_state", "") or "").strip()
        if current_flow_state and current_flow_state.lower() not in {"unknown", "none"}:
            return current_flow_state.upper(), "metrics.current_flow_state"

    droplet = _latest_valid_droplet(latest_result)
    if droplet is not None:
        tag = str(getattr(droplet, "tag", "") or "").strip()
        if tag:
            return tag.upper(), "droplet.tag"

    return "NONE", "no_current_regime"


def _latest_valid_droplet(latest_result: VisionResult) -> Optional[DropletResult]:
    droplets = list(getattr(latest_result, "droplets", []) or [])
    for droplet in reversed(droplets):
        if not isinstance(droplet, DropletResult):
            continue
        tag = str(getattr(droplet, "tag", "") or "").strip()
        if not tag or tag.lower() == "unknown":
            continue
        return droplet
    return None


def _read_declared_capabilities(plugin: Any) -> Dict[str, Any]:
    if not isinstance(plugin, VisionHostCapability):
        return {}
    try:
        raw = plugin.get_host_capabilities()
    except Exception:
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _capability_flag(declared: Dict[str, Any], key: str, *, default: bool) -> bool:
    value = declared.get(key, default)
    if isinstance(value, dict):
        value = value.get("available", default)
    return bool(value)
