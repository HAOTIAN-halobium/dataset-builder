"""Device-free hardware installation and capability evidence for Prepare.

This module never imports a vendor COMPONENT while it discovers adapters. It reuses the project-wide
DeviceDescriptor and PumpChannelDescriptor vocabulary, then adds only the
evidence origin needed to distinguish a static adapter manifest, a dated
offline snapshot and a live readback.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from config.application_paths import product_path_text

from contracts_module.hardware_backend_contract import (
    DeviceClass,
    DeviceDescriptor,
    ExtensionField,
    PumpChannelDescriptor,
    contract_to_primitive,
    device_descriptor_from_primitive,
)

from runtime_module.hardware_adapter_registry import (
    AdapterDeclaration,
    adapter_unavailable_reason,
    discover_adapter_declarations,
    external_adapter_identity,

    resolve_adapter_declaration,
)

_APP = Path(__file__).resolve().parents[1]


class CapabilityEvidenceOrigin(str, Enum):
    STATIC_MANIFEST = "static_manifest"
    OFFLINE_SNAPSHOT = "offline_snapshot"
    LIVE_READBACK = "live_readback"
    SIM_FIXTURE = "sim_fixture"
    EXPECTED_FALLBACK = "expected_fallback"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class PrepareCapabilityEvidence:
    origin: CapabilityEvidenceOrigin
    descriptor: DeviceDescriptor | None = None
    pump_channels: tuple[PumpChannelDescriptor, ...] = ()
    observed_at_utc: str = ""
    evidence_reference: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "pump_channels", tuple(self.pump_channels))
        if self.origin in {
            CapabilityEvidenceOrigin.OFFLINE_SNAPSHOT,
            CapabilityEvidenceOrigin.LIVE_READBACK,
            CapabilityEvidenceOrigin.SIM_FIXTURE,
            CapabilityEvidenceOrigin.EXPECTED_FALLBACK,
        }:
            if self.descriptor is None:
                raise ValueError(f"{self.origin.value} requires a device descriptor")
            if not self.observed_at_utc.strip():
                raise ValueError(f"{self.origin.value} requires observed_at_utc")
        if self.origin == CapabilityEvidenceOrigin.STATIC_MANIFEST and self.pump_channels:
            raise ValueError("a static manifest cannot claim detected pump channels")
        if (
            self.origin == CapabilityEvidenceOrigin.STATIC_MANIFEST
            and self.descriptor is not None
            and self.descriptor.capabilities
        ):
            raise ValueError(
                "a static installation manifest cannot claim parameter capabilities"
            )
        if self.origin == CapabilityEvidenceOrigin.UNAVAILABLE and (
            self.descriptor is not None or self.pump_channels
        ):
            raise ValueError("unavailable evidence cannot carry device capabilities")
        if self.pump_channels:
            if self.descriptor is None:
                raise ValueError("pump channel evidence requires a device descriptor")
            if self.descriptor.device_class not in {
                DeviceClass.PRESSURE_CONTROLLER,
                DeviceClass.FLOW_CONTROLLER,
                DeviceClass.COMPOSITE_CONTROLLER,
                DeviceClass.SIMULATOR,
            }:
                raise ValueError("pump channels require a pressure-capable descriptor")
            indices = [
                channel.physical_index
                for channel in self.pump_channels
                if channel.physical_index is not None
            ]
            if len(indices) != len(set(indices)):
                raise ValueError("physical pump-channel indices must be unique")

    @property
    def adapter_id(self) -> str:
        return "" if self.descriptor is None else self.descriptor.backend_id

    @property
    def physical_channel_indices(self) -> tuple[int, ...]:
        return tuple(
            sorted(
                channel.physical_index
                for channel in self.pump_channels
                if channel.physical_index is not None
            )
        )

    @property
    def is_live(self) -> bool:
        return self.origin == CapabilityEvidenceOrigin.LIVE_READBACK

    @property
    def is_current(self) -> bool:
        return self.origin in {
            CapabilityEvidenceOrigin.LIVE_READBACK,
            CapabilityEvidenceOrigin.SIM_FIXTURE,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin.value,
            "observed_at_utc": self.observed_at_utc,
            "evidence_reference": self.evidence_reference,
            "device_descriptor": (
                None
                if self.descriptor is None
                else contract_to_primitive(self.descriptor)
            ),
            "pump_channels": [
                contract_to_primitive(channel) for channel in self.pump_channels
            ],
        }

    @classmethod
    def from_mapping(
        cls,
        value: Mapping[str, Any] | None,
    ) -> PrepareCapabilityEvidence:
        if not value:
            return cls(CapabilityEvidenceOrigin.UNAVAILABLE)
        origin = CapabilityEvidenceOrigin(
            str(value.get("origin") or CapabilityEvidenceOrigin.UNAVAILABLE.value)
        )
        raw_descriptor = value.get("device_descriptor")
        descriptor = (
            device_descriptor_from_primitive(raw_descriptor)
            if isinstance(raw_descriptor, Mapping)
            else None
        )
        raw_channels = value.get("pump_channels")
        channels = tuple(
            _pump_channel_from_mapping(item)
            for item in list(raw_channels or ())
            if isinstance(item, Mapping)
        )
        return cls(
            origin=origin,
            descriptor=descriptor,
            pump_channels=channels,
            observed_at_utc=str(value.get("observed_at_utc") or ""),
            evidence_reference=str(value.get("evidence_reference") or ""),
        )

    def concise_summary(self) -> str:
        if self.origin == CapabilityEvidenceOrigin.UNAVAILABLE:
            return "No verified capability evidence"
        adapter = self.adapter_id or "unnamed adapter"
        if self.pump_channels:
            count = len(self.physical_channel_indices)
            detail = f"{count} physical channel(s)"
        elif self.descriptor is not None:
            detail = f"{len(self.descriptor.capabilities)} declared capability item(s)"
        else:
            detail = "manifest only"
        live_state = (
            "live readback"
            if self.is_live
            else self.origin.value.replace("_", " ")
        )
        return f"{adapter} · {detail} · {live_state}"


def _pump_channel_from_mapping(value: Mapping[str, Any]) -> PumpChannelDescriptor:
    extensions = tuple(
        ExtensionField(
            namespace=str(item["namespace"]),
            key=str(item["key"]),
            value=item.get("value"),
        )
        for item in list(value.get("extensions") or ())
        if isinstance(item, Mapping)
    )
    physical = value.get("physical_index")
    return PumpChannelDescriptor(
        channel_id=str(value["channel_id"]),
        controller_id=str(value["controller_id"]),
        display_name=str(value["display_name"]),
        physical_index=None if physical is None else int(physical),
        supported_units=tuple(str(item) for item in value.get("supported_units", ())),
        setpoint_capability_key=str(value["setpoint_capability_key"]),
        actual_readback_capability_key=(
            None
            if value.get("actual_readback_capability_key") is None
            else str(value["actual_readback_capability_key"])
        ),
        extensions=extensions,
    )


@dataclass(frozen=True, slots=True)
class AdapterInstallManifest:
    adapter_id: str
    device_class: DeviceClass
    display_name: str
    component_path_kind: str
    component_config_key: str = ""
    required_names: tuple[str, ...] = ()
    path_hint: str = ""
    adapter_version: str = ""
    source: str = ""
    unavailable_reason: str = ""
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.component_path_kind not in {"none", "file", "directory"}:
            raise ValueError("component_path_kind must be none, file or directory")


@dataclass(frozen=True, slots=True)
class AdapterInstallValidation:
    adapter_id: str
    valid: bool
    normalized_path: str
    message: str
    source_identity: str = ""


@dataclass(frozen=True, slots=True)
class ConfirmedAdapterSelection:
    """Device-free record of the exact adapter choice confirmed in Prepare."""

    device_class: DeviceClass
    adapter_id: str
    adapter_version: str
    component_path: str
    installation_checked: bool
    installation_valid: bool | None
    installation_message: str
    capability_evidence: PrepareCapabilityEvidence
    source_identity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_class": self.device_class.value,
            "adapter_id": self.adapter_id,
            "adapter_version": self.adapter_version,
            "component_path": self.component_path,
            "installation_validation": {
                "checked": self.installation_checked,
                "valid": self.installation_valid,
                "message": self.installation_message,
                **({"source_identity": self.source_identity} if self.source_identity else {}),
            },
            "capability_evidence": self.capability_evidence.to_dict(),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> ConfirmedAdapterSelection:
        validation = value.get("installation_validation")
        validation = validation if isinstance(validation, Mapping) else {}
        evidence = PrepareCapabilityEvidence.from_mapping(
            value.get("capability_evidence")
            if isinstance(value.get("capability_evidence"), Mapping)
            else None
        )
        selection = build_confirmed_adapter_selection(
            adapter_id=str(value.get("adapter_id") or ""),
            component_path=str(value.get("component_path") or ""),
            capability_evidence=evidence,
            installation_validation=AdapterInstallValidation(
                adapter_id=str(value.get("adapter_id") or ""),
                valid=validation.get("valid") is True,
                normalized_path=str(value.get("component_path") or ""),
                message=str(validation.get("message") or ""),
                source_identity=str(validation.get("source_identity") or ""),
            )
            if validation.get("checked") is True
            else None,
        )
        expected_class = DeviceClass(str(value.get("device_class")))
        if selection.device_class != expected_class:
            raise ValueError("adapter selection device class does not match declaration")
        stated_version = str(value.get("adapter_version") or "").strip()
        if stated_version and stated_version != selection.adapter_version:
            raise ValueError("adapter selection version does not match declaration")
        return selection


def build_confirmed_adapter_selection(
    *,
    adapter_id: str,
    component_path: str = "",
    capability_evidence: PrepareCapabilityEvidence | None = None,
    installation_validation: AdapterInstallValidation | None = None,
) -> ConfirmedAdapterSelection:
    declaration = resolve_adapter_declaration(adapter_id)
    evidence = capability_evidence or adapter_declared_capability_evidence(
        declaration.adapter_id
    )
    if evidence.adapter_id:
        evidence_id = resolve_adapter_declaration(evidence.adapter_id).adapter_id
        if evidence_id != declaration.adapter_id:
            raise ValueError("capability evidence belongs to a different adapter")
    validation = installation_validation
    if validation is not None:
        validation_id = resolve_adapter_declaration(validation.adapter_id).adapter_id
        if validation_id != declaration.adapter_id:
            raise ValueError("installation validation belongs to a different adapter")
    descriptor_version = (
        ""
        if evidence.descriptor is None
        else str(evidence.descriptor.adapter_version or "").strip()
    )
    return ConfirmedAdapterSelection(
        device_class=declaration.device_class,
        adapter_id=declaration.adapter_id,
        adapter_version=descriptor_version or declaration.adapter_version or "unknown",
        component_path=(
            str(validation.normalized_path)
            if validation is not None
            else str(component_path or "").strip()
        ),
        installation_checked=validation is not None,
        installation_valid=None if validation is None else bool(validation.valid),
        installation_message="" if validation is None else validation.message,
        capability_evidence=evidence,
        source_identity="" if validation is None else validation.source_identity,
    )


def configured_adapter_selection(
    config: Any,
    device_class: DeviceClass,
) -> ConfirmedAdapterSelection:
    """Migrate explicit current and legacy Config choices without loading an COMPONENT."""

    if device_class == DeviceClass.CAMERA:
        adapter_id = str(
            getattr(config, "CAMERA_ADAPTER_ID", "")
            or getattr(config, "CAMERA_SOURCE", "")
        ).strip()
        item = resolve_adapter_declaration(adapter_id)
        adapter_config = {}
        if callable(getattr(config, "get_camera_config", None)):
            adapter_config = config.get_camera_config(adapter_id) or {}
            if not adapter_config and adapter_id != item.adapter_id:
                adapter_config = config.get_camera_config(item.adapter_id) or {}
        component_path = str(adapter_config.get(
            item.component_config_key, adapter_config.get("component_path") or adapter_config.get("dll_path")
        ) or "")
    elif device_class == DeviceClass.PRESSURE_CONTROLLER:
        adapter_id = str(getattr(config, "PRESSURE_ADAPTER_ID", "") or "").strip()
        if not adapter_id:
            legacy_mode = str(
                getattr(config, "PUMP_HARDWARE_MODE", "")
            ).strip().lower()
            adapter_id = resolve_adapter_declaration(legacy_mode).adapter_id
        component_paths = dict(getattr(config, "PRESSURE_ADAPTER_COMPONENT_PATHS", {}) or {})
        item = resolve_adapter_declaration(adapter_id)
        component_path = str(next((component_paths[key] for key in item.all_ids() if key in component_paths), ""))
    else:
        raise ValueError(f"unsupported configurable device class: {device_class.value}")
    evidence = configured_capability_evidence(
        config, device_class, adapter_id=adapter_id
    )
    validation = validate_adapter_installation(adapter_id, component_path)
    return build_confirmed_adapter_selection(
        adapter_id=adapter_id,
        component_path=component_path,
        capability_evidence=evidence,
        installation_validation=validation,
    )


def _manifest(item: AdapterDeclaration) -> AdapterInstallManifest:
    reason = adapter_unavailable_reason(item)
    try:
        if not reason and item.capability_evidence:
            evidence = PrepareCapabilityEvidence.from_mapping(item.capability_evidence)
            if evidence.adapter_id and evidence.adapter_id.lower() not in item.all_ids():
                raise ValueError("evidence belongs to another adapter")
            if not item.builtin and evidence.is_current:
                raise ValueError("a declaration cannot claim a current device readback")
    except (OSError, ImportError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        reason = f"Check adapter installation or capability declaration: {exc}"
    tips = {
        "synthetic": "Software-generated camera frames",
        "simulated_pressure": "Software-generated pressure channels",

    }
    return AdapterInstallManifest(
        item.adapter_id, item.device_class, item.display_name, item.component_path_kind,
        item.component_config_key, item.required_names, tips.get(item.adapter_id, item.path_hint),
        item.adapter_version, "Built-in" if item.builtin else str(item.declaration_path),
        reason, item.aliases,
    )


def adapter_install_manifests(
    device_class: DeviceClass,
) -> tuple[AdapterInstallManifest, ...]:
    return tuple(
        _manifest(item) for item in discover_adapter_declarations().declarations
        if item.device_class == device_class
    )


def configured_capability_evidence(
    config: Any,
    device_class: DeviceClass,
    *,
    adapter_id: str,
) -> PrepareCapabilityEvidence:
    """Read one explicit dated evidence file without importing an COMPONENT."""
    keys = {
        DeviceClass.CAMERA: "CAMERA_CAPABILITY_EVIDENCE_PATH",
        DeviceClass.PRESSURE_CONTROLLER: "PRESSURE_CAPABILITY_EVIDENCE_PATH",
    }
    if device_class not in keys:
        raise ValueError(f"unsupported configurable device class: {device_class.value}")
    raw_path = str(getattr(config, keys[device_class], "") or "").strip()
    if not raw_path:
        return adapter_declared_capability_evidence(adapter_id)
    payload = json.loads(Path(raw_path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise TypeError("capability evidence file must contain a JSON object")
    raw = payload.get("capability_evidence", payload)
    if not isinstance(raw, Mapping):
        raise TypeError("capability_evidence must be a JSON object")
    evidence = PrepareCapabilityEvidence.from_mapping(raw)
    _validate_configured_evidence(evidence, device_class, adapter_id)
    return evidence


def _validate_configured_evidence(
    evidence: PrepareCapabilityEvidence,
    device_class: DeviceClass,
    adapter_id: str,
) -> None:
    if evidence.origin not in {
        CapabilityEvidenceOrigin.OFFLINE_SNAPSHOT,
        CapabilityEvidenceOrigin.LIVE_READBACK,
    }:
        raise ValueError("capability evidence must be a dated snapshot or live readback")
    if not evidence.evidence_reference.strip() or evidence.descriptor is None:
        raise ValueError("capability evidence requires a descriptor and reference")
    selected = resolve_adapter_declaration(adapter_id).adapter_id
    observed = resolve_adapter_declaration(evidence.adapter_id).adapter_id
    if selected != observed:
        raise ValueError("capability evidence belongs to another adapter")
    if device_class == DeviceClass.CAMERA:
        if evidence.descriptor.device_class != DeviceClass.CAMERA:
            raise ValueError("camera capability evidence has the wrong device class")
    elif not evidence.pump_channels:
        raise ValueError("pressure capability evidence requires physical channels")


def adapter_install_manifest(adapter_id: str) -> AdapterInstallManifest:
    try:
        return _manifest(resolve_adapter_declaration(adapter_id))
    except KeyError as exc:
        raise KeyError(f"unknown Prepare adapter: {adapter_id}") from exc


def validate_adapter_installation(
    adapter_id: str,
    component_path: str,
) -> AdapterInstallValidation:
    """Validate installation files without importing a factory, wrapper or driver."""
    normalized = str(component_path or "").strip()
    try:
        item = resolve_adapter_declaration(adapter_id)
        adapter_id = item.adapter_id
        manifest = _manifest(item)
        if manifest.unavailable_reason:
            raise ValueError(manifest.unavailable_reason)
        identity = external_adapter_identity(item)
        detail = "No external path required."
        if manifest.component_path_kind == "none":
            normalized = ""
        else:
            if not normalized:
                raise ValueError(f"Choose an COMPONENT installation path. {manifest.path_hint}")
            path = Path(product_path_text(normalized)).resolve()
            normalized = str(path)
            detail = "Installation files found."
            if manifest.component_path_kind == "file":
                if not path.is_file() or (
                    manifest.required_names and path.name.casefold()
                    not in {name.casefold() for name in manifest.required_names}
                ):
                    raise ValueError(f"COMPONENT file missing or name mismatch. {manifest.path_hint}")
            elif not path.is_dir() or any(
                not (path / name).exists() or not (path / name).resolve().is_relative_to(path)
                for name in manifest.required_names
            ):
                raise ValueError(f"COMPONENT directory missing or incomplete. {manifest.path_hint}")
        return AdapterInstallValidation(
            adapter_id, True, normalized,
            f"{detail} COMPONENT not loaded; no device was opened.", identity,
        )
    except (KeyError, OSError, ValueError, TypeError, RuntimeError, SyntaxError, OverflowError) as exc:
        return AdapterInstallValidation(adapter_id, False, normalized, str(exc))


def require_current_installation(selection: ConfirmedAdapterSelection) -> None:
    """Recheck both ends before opening either one. Never use a stale Validate result."""
    item = resolve_adapter_declaration(selection.adapter_id)
    if item.device_class != selection.device_class:
        raise ValueError("Adapter class changed. Select and validate again.")
    if selection.installation_valid is False:
        raise ValueError(selection.installation_message or "COMPONENT installation invalid.")
    needs_check = item.component_path_kind != "none" or not item.builtin
    if needs_check and (not selection.installation_checked or selection.installation_valid is not True):
        raise ValueError(f"Validate the {item.adapter_id} installation first.")
    result = validate_adapter_installation(item.adapter_id, selection.component_path)
    if not result.valid:
        raise ValueError(result.message)
    if needs_check and (
        selection.source_identity != result.source_identity
        or selection.component_path != result.normalized_path
    ):
        raise ValueError("Adapter or COMPONENT files changed. Validate the selected installation again.")


def adapter_declared_capability_evidence(adapter_id: str) -> PrepareCapabilityEvidence:
    item = resolve_adapter_declaration(adapter_id)
    return PrepareCapabilityEvidence.from_mapping(item.capability_evidence)


__all__ = [
    "AdapterInstallManifest",
    "AdapterInstallValidation",
    "CapabilityEvidenceOrigin",
    "ConfirmedAdapterSelection",
    "PrepareCapabilityEvidence",
    "adapter_declared_capability_evidence",
    "adapter_install_manifest",
    "adapter_install_manifests",
    "build_confirmed_adapter_selection",
    "configured_adapter_selection",
    "configured_capability_evidence",
    "require_current_installation",
    "validate_adapter_installation",
]
