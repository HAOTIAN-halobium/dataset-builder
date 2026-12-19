"""File-boundary validation; no UI, device imports or legacy object mutation."""
from __future__ import annotations

import json
import math
import os
from typing import Any


class TemplateInputError(ValueError):
    def __init__(self, path: str, message: str, code: str = "invalid_input"):
        self.path, self.code, self.message = path, code, message
        super().__init__(f"{path}: {message}")

    def to_dict(self) -> dict:
        return dict(code=self.code, path=self.path, message=self.message,
                    severity="error", node_id="", channel_id="")


def parse_json(text: str) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise TemplateInputError("$", f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def constant(value):
        raise TemplateInputError("$", f"Non-finite JSON number: {value}")

    try:
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except json.JSONDecodeError as exc:
        raise TemplateInputError("$", f"JSON line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    return object_value(result, "$")


def object_value(value: Any, path: str) -> dict:
    if not isinstance(value, dict):
        raise TemplateInputError(path, "Expected an object")
    return value


def number(value: Any, path: str, *, strict: bool = False) -> float:
    if isinstance(value, bool) or (strict and not isinstance(value, (float, int))):
        raise TemplateInputError(path, "Expected a finite number, not a boolean or string")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise TemplateInputError(path, "Expected a finite number") from exc
    if not math.isfinite(result):
        raise TemplateInputError(path, "Expected a finite number")
    return result


def validate_groups(raw: Any, path: str) -> None:
    state = object_value(raw, path)
    if "version" in state and (type(state["version"]) is not int or state["version"] != 1):
        raise TemplateInputError(path + ".version", "Expected Studio metadata version 1")
    locks = object_value(state.get("phase_locks", {}), path + ".phase_locks")
    for key, value in locks.items():
        if type(value) is not bool:
            raise TemplateInputError(path + ".phase_locks." + key, "Expected true or false")
    groups = state.get("groups", [])
    if not isinstance(groups, list):
        raise TemplateInputError(path + ".groups", "Expected an array")
    for i, group in enumerate(groups):
        loc = f"{path}.groups[{i}]"
        group = object_value(group, loc)
        if "locked" in group and type(group["locked"]) is not bool:
            raise TemplateInputError(loc + ".locked", "Expected true or false")
        ids = group.get("direct_node_ids", [])
        if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
            raise TemplateInputError(loc + ".direct_node_ids", "Expected an array of IDs")


def _metadata(value: Any, path: str) -> dict:
    value = object_value(value, path)
    for name in ("pressure_targets_mbar", "pressure_basis_mbar"):
        if name in value:
            for channel, pressure in object_value(value[name], path + "." + name).items():
                number(pressure, f"{path}.{name}.{channel}")
    if "pressure_workflow_studio" in value:
        validate_groups(value["pressure_workflow_studio"], path + ".pressure_workflow_studio")
    if "pressure_channel_configuration" in value:
        config = object_value(value["pressure_channel_configuration"], path + ".pressure_channel_configuration")
        channels = config.get("channels")
        if not isinstance(channels, list) or any(not isinstance(c, dict) for c in channels):
            raise TemplateInputError(path + ".pressure_channel_configuration.channels", "Expected an array of channel objects")
    return value


def validate_authoring_defaults(metadata: dict) -> None:
    """Validate UI-required defaults before a candidate replaces the open document."""
    key = "studio_new_phase_defaults_mbar"
    if key not in metadata:
        return  # Legacy documents derive new-step defaults from their basis.
    path = "$.metadata." + key
    values = object_value(metadata[key], path)
    for channel, value in values.items():
        number(value, path + "." + channel)
    from .pressure_channel_configuration import channel_configuration_from_metadata, normalized_pressure_map
    try:
        normalized_pressure_map(values, channel_configuration_from_metadata(metadata), label="new-step default")
    except (TypeError, ValueError) as exc:
        raise TemplateInputError(path, str(exc)) from exc


def validate_template_payload(payload: Any, kind: str) -> dict:
    """Keep optional legacy defaults, but never invent missing pressure targets."""
    data = object_value(payload, "$")
    if data.get("plan_id") in ("db_simulation_only",) and os.getenv("DB_DEMO") != "1":
        raise TemplateInputError("plan_id", "The simulation example requires DATASET BUILDER --demo.")
    if kind not in ("steps", "nodes"):
        raise ValueError("Unknown template kind")
    if "steps" in data and "nodes" in data:
        raise TemplateInputError("$", "Cannot contain both steps and nodes")
    items = data.get(kind)
    if not isinstance(items, list):
        raise TemplateInputError("$." + kind, "Expected an array of objects")
    if "schema_version" in data and type(data["schema_version"]) is not int:
        raise TemplateInputError("$.schema_version", "Expected an integer version")
    validate_authoring_defaults(_metadata(data.get("metadata", {}), "$.metadata"))
    _fields(data, "$")
    for i, item in enumerate(items):
        path = f"$.{kind}[{i}]"
        item = object_value(item, path)
        _fields(item, path)
        meta_key = "metadata" if kind == "steps" else "advanced_metadata"
        meta = _metadata(item.get(meta_key, {}), path + "." + meta_key)
        if "pressure_targets_mbar" not in meta:
            for name in ("target_oil_mbar", "target_water_mbar"):
                if name not in item:
                    raise TemplateInputError(path + "." + name, "Pressure target is required", "missing_pressure")
        # Enum membership is checked by the existing semantic validator.
        for name in ("mode", "completion_policy", "step_purpose", "acquisition_policy", "status"):
            if name in item and (not isinstance(item[name], str) or not item[name].strip()):
                raise TemplateInputError(path + "." + name, "Expected a non-empty string")
        from .pressure_sequence import PLAN_MODES, PLAN_STATUSES
        for name, allowed in (("mode", PLAN_MODES), ("status", PLAN_STATUSES)):
            if name in item and item[name] not in allowed:
                raise TemplateInputError(path + "." + name, f"Unsupported {name}: {item[name]}")
    return data


def _fields(data: dict, path: str) -> None:
    for name in ("auto_advance_enabled", "locked_group", "requires_operator_confirmation"):
        if name in data and type(data[name]) is not bool:
            raise TemplateInputError(path + "." + name, "Expected JSON true or false")
    for name in ("target_oil_mbar", "target_water_mbar", "basis_oil_mbar", "basis_water_mbar", "condition_duration_sec"):
        if name in data:
            value = data[name]
            if (value is None or value == "") and name in ("basis_oil_mbar", "basis_water_mbar", "condition_duration_sec") and path != "$":
                continue
            number(value, path + "." + name)
