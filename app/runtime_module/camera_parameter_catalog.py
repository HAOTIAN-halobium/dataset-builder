"""Read only explicitly provided capabilities and settings."""
from __future__ import annotations

import inspect
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_EXPLICIT_DESCRIBE_NAMES = (
    "describe_settable_parameters",
    "documented_settable_parameters",
    "list_settable_parameters",
)
_MAX_ROWS = 80


@dataclass(frozen=True)
class CameraParameterRecord:
    key: str
    label: str
    writable: bool
    current: str
    minimum: str
    maximum: str
    unit: str
    provenance: str
    command: str = ""


def describe_camera_parameters(
    adapter_id: str = "",
    info: Mapping[str, Any] | None = None,
    source: object | None = None,
    *,
    component: object | None = None,
) -> tuple[CameraParameterRecord, ...]:
    """Describe settable parameters from a bound camera object, not from adapter id."""

    payload = dict(info or {})
    if source is not None:
        records = _from_explicit_describe(source, payload)
        if records:
            return _with_current(records, _flatten_current(payload))
        if not payload:
            payload = _mapping(getattr(source, "get_info", None))
    if component is not None:
        records = _from_explicit_describe(component, payload)
        if records:
            return _with_current(records, _flatten_current(payload))
    return _from_observed(adapter_id, payload)


def _from_explicit_describe(
    obj: object,
    info: Mapping[str, Any] | None = None,
) -> tuple[CameraParameterRecord, ...]:
    payload = dict(info or {})
    actual = dict(payload.get("actual") or {})
    requested = dict(payload.get("requested") or {})
    for name in _EXPLICIT_DESCRIBE_NAMES:
        function = getattr(obj, name, None)
        if not callable(function):
            continue
        candidates = (
            lambda fn=function: fn(
                actual=actual, requested=requested, info=payload
            ),
            lambda fn=function: fn(actual=actual, requested=requested),
            lambda fn=function: fn(info=payload),
            lambda fn=function: fn(),
        )
        for attempt in candidates:
            try:
                records = _coerce_records(attempt())
            except TypeError:
                continue
            except Exception:
                continue
            if records:
                return records
    return ()


def _from_observed(
    adapter_id: str,
    payload: Mapping[str, Any],
) -> tuple[CameraParameterRecord, ...]:
    rows: list[CameraParameterRecord] = []
    if adapter_id:
        rows.append(
            CameraParameterRecord(
                "adapter",
                "Adapter",
                False,
                adapter_id,
                "—",
                "—",
                "",
                "observed",
            )
        )
    capability_rows = _from_capabilities(payload)
    if capability_rows:
        return tuple(rows + list(capability_rows))
    current = _flatten_current(payload)
    if not current:
        rows.append(
            CameraParameterRecord(
                "component",
                "COMPONENT parameters",
                False,
                "unavailable",
                "—",
                "—",
                "",
                "no_readback",
            )
        )
        return tuple(rows)
    for key, value in current.items():
        rows.append(
            CameraParameterRecord(
                key,
                _label(key),
                key in {"gain", "exposure_us", "fps", "width", "height", "mode"},
                _text(value),
                "—",
                "—",
                _unit_for(key),
                "component_readback",
            )
        )
    return tuple(rows)


def _from_capabilities(payload: Mapping[str, Any]) -> tuple[CameraParameterRecord, ...]:
    raw = payload.get("capabilities")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    rows: list[CameraParameterRecord] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("canonical_key") or item.get("key") or "").strip()
        if not key:
            continue
        choices = item.get("choices") or ()
        maximum = _text(item.get("maximum"))
        if choices and maximum in {"", "—"}:
            maximum = ", ".join(str(choice) for choice in choices)
        rows.append(
            CameraParameterRecord(
                key=key,
                label=_label(key),
                writable=bool(item.get("writable")),
                current=_text(item.get("current", item.get("default_value"))),
                minimum=_text(item.get("minimum")),
                maximum=maximum,
                unit=_text(item.get("unit"), ""),
                provenance=str(item.get("constraint_provenance") or "capability"),
                command=_text(item.get("vendor_key"), ""),
            )
        )
    return tuple(rows)


def _with_current(
    rows: Sequence[CameraParameterRecord],
    current: Mapping[str, Any],
) -> tuple[CameraParameterRecord, ...]:
    if not current:
        return tuple(rows)
    updated: list[CameraParameterRecord] = []
    for row in rows:
        value = current.get(row.key)
        if value in (None, "", row.current):
            updated.append(row)
            continue
        updated.append(
            CameraParameterRecord(
                key=row.key,
                label=row.label,
                writable=row.writable,
                current=_text(value),
                minimum=row.minimum,
                maximum=row.maximum,
                unit=row.unit,
                provenance="component_readback",
                command=row.command,
            )
        )
    return tuple(updated)


def _flatten_current(payload: Mapping[str, Any]) -> dict[str, Any]:
    # Read each layer once; actual readback takes precedence over requested values.
    actual = payload.get("actual")
    requested = payload.get("requested")
    merged = dict(payload)
    if isinstance(requested, Mapping):
        merged.update(requested)
    if isinstance(actual, Mapping):
        merged.update(actual)
    current: dict[str, Any] = {}
    for key, value in merged.items():
        if key in {"actual", "requested", "capabilities", "raw_readback", "component_diagnostics"}:
            continue
        if isinstance(value, (dict, list, tuple)):
            continue
        current[_normalize_key(str(key))] = value
        current[str(key)] = value
    return current


def _mapping(getter: object) -> dict[str, Any]:
    if not callable(getter):
        return {}
    try:
        payload = getter()
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def _coerce_records(payload: object) -> tuple[CameraParameterRecord, ...]:
    if not payload:
        return ()
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        rows: list[CameraParameterRecord] = []
        for item in payload:
            if isinstance(item, CameraParameterRecord):
                rows.append(item)
            elif isinstance(item, Mapping):
                rows.append(_record_from_mapping(item))
        return tuple(rows)
    return ()


def _record_from_mapping(item: Mapping[str, Any]) -> CameraParameterRecord:
    return CameraParameterRecord(
        key=str(item.get("key") or ""),
        label=str(item.get("label") or item.get("key") or ""),
        writable=bool(item.get("writable")),
        current=_text(item.get("current")),
        minimum=_text(item.get("minimum")),
        maximum=_text(item.get("maximum")),
        unit=_text(item.get("unit"), ""),
        provenance=_text(item.get("provenance"), "component_documented"),
        command=_text(item.get("command"), ""),
    )


def _normalize_key(raw: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(raw or ""))
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text)
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    parts = [part for part in text.upper().split("_") if part]
    return "_".join(parts).lower()


def _label(key: str) -> str:
    if not key:
        return "Parameter"
    text = key[:-3] + " µs" if key.endswith("_us") else key
    return text.replace("_", " ").title()


def _unit_for(key: str) -> str:
    if "exposure" in key or key.endswith("_us"):
        return "us"
    if key in {"fps", "framerate"}:
        return "FPS"
    if key in {"width", "height", "frame_size"}:
        return "px"
    return ""


def _text(value: object, fallback: str = "—") -> str:
    if value is None or value == "":
        return fallback
    return str(value)


__all__ = [
    "CameraParameterRecord",
    "describe_camera_parameters",
]
