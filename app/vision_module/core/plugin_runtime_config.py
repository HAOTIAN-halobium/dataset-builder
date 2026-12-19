# -*- coding: utf-8 -*-

from __future__ import annotations


def _normalize_direction_value(value):
    text = str(value or "").strip().upper()
    return text or None


def _ensure_host_direction_integrity(source_name, override_kwargs, host_junction_pos):
    if not isinstance(override_kwargs, dict):
        return

    if "junction_pos" not in override_kwargs:
        return

    requested = _normalize_direction_value(override_kwargs.get("junction_pos"))
    host_value = _normalize_direction_value(host_junction_pos)
    if requested is None or requested == host_value:
        return

    raise ValueError(
        f"{source_name} attempted to override host-selected junction_pos "
        f"'{host_value}' with conflicting value '{requested}'."
    )


def build_runtime_plugin_config(
    *,
    junction_pos,
    plugin_config=None,
    engine_overrides=None,
):
    """
    Assemble the minimal runtime configuration passed to cartridges by the shared live/offline host.
    """

    merged_config = {"engine_kwargs": {"junction_pos": junction_pos}}
    extra_config = dict(plugin_config or {})

    merged_engine_kwargs = dict(merged_config["engine_kwargs"])
    _ensure_host_direction_integrity(
        "engine_overrides",
        engine_overrides,
        junction_pos,
    )
    merged_engine_kwargs.update(dict(engine_overrides or {}))

    for key, value in extra_config.items():
        if key == "engine_kwargs" and isinstance(value, dict):
            _ensure_host_direction_integrity(
                "plugin_config.engine_kwargs",
                value,
                junction_pos,
            )
            merged_engine_kwargs.update(value)
        else:
            merged_config[key] = value

    merged_engine_kwargs["junction_pos"] = junction_pos
    merged_config["engine_kwargs"] = merged_engine_kwargs
    return merged_config
