"""Typed, device-free Prepare configuration service for Desktop-S3.

The service is shared by Qt and CLI adapters.  It validates and confirms
operator inputs, but it never opens hardware and never authorizes a live run.
"""

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT, product_path_text

import hashlib
import json
import math
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from automation_module.sequences.pressure_channel_configuration import (
    PressureChannelConfiguration,
    explicit_channel_configuration_from_metadata,
    runtime_channel_block_reason,
    validate_channel_configuration,
)
from automation_module.sequences.pressure_sequence import PressureSequencePlan
from vision_module.geometry.generation_direction import (
    VALID_GENERATION_DIRECTIONS,
    derive_flow_direction,
)

from runtime_module.prepare_hardware_capabilities import (
    ConfirmedAdapterSelection,
    PrepareCapabilityEvidence,
)
from runtime_module.pressure_channel_mapping import (
    PressureChannelMappingSelection,
    load_remembered_pressure_channel_mapping,
)
from runtime_module.run_admission_contract import (
    AdmissionGate,
    GateStatus,
    RunAdmissionReport,
    evaluate_run_admission,
)

PREPARE_RECEIPT_SCHEMA = "desktop.prepare-configuration-receipt.v1"
PREPARE_REQUEST_SCHEMA = "desktop.prepare-configuration-request.v1"
PREPARE_MEMORY_KEY = "last_prepare_configuration"
CHECKLIST_ITEMS: tuple[tuple[str, str], ...] = (
    ("fluidic_connections", "Tubing is connected as intended"),
    ("waste_outlet_clear", "Waste outlet is open and unobstructed"),
    ("gas_supply_ready", "Pressure supply is available"),
)


class ValueSource(str, Enum):
    SYSTEM_DEFAULT = "system_default"
    REMEMBERED = "remembered_prefill"
    OPERATOR = "operator_entry"
    PRESSURE_TEMPLATE = "pressure_template"
    RUNTIME_DISCOVERY = "runtime_discovery"


@dataclass(frozen=True)
class PrepareValidationIssue:
    field_id: str
    severity: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "field_id": self.field_id,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }


def _freeze_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return MappingProxyType(dict(value or {}))


def _finite_positive(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} must be finite and greater than zero")
    return number


def normalize_pressure_envelope(
    value: Sequence[Any] | None,
) -> tuple[float, float] | None:
    if value is None:
        return None
    if isinstance(value, (str, bytes, bytearray)) or len(value) != 2:
        raise ValueError("pressure envelope must contain minimum and maximum")
    minimum = float(value[0])
    maximum = float(value[1])
    if not math.isfinite(minimum) or not math.isfinite(maximum):
        raise ValueError("pressure envelope values must be finite")
    if minimum >= maximum:
        raise ValueError("pressure envelope minimum must be below maximum")
    return minimum, maximum


@dataclass(frozen=True)
class PrepareDraft:
    output_root: str
    channel_width_um: float
    channel_height_um: float
    generation_direction: str
    pressure_template_path: str
    channel_configuration: PressureChannelConfiguration | None
    physical_channels: Mapping[str, int] = field(default_factory=dict)
    pressure_envelope_mbar: tuple[float, float] | None = None
    checklist: Mapping[str, bool] = field(default_factory=dict)
    chip_roi_summary: Mapping[str, Any] = field(default_factory=dict)
    hardware_adapters: Mapping[str, ConfirmedAdapterSelection] = field(
        default_factory=dict
    )
    experiment_identity: Mapping[str, str] = field(default_factory=dict)
    sources: Mapping[str, str] = field(default_factory=dict)
    preparation_channels: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "preparation_channels", MappingProxyType(
            {str(k): int(v) for k, v in (self.preparation_channels or self.physical_channels).items()}))
        object.__setattr__(
            self,
            "physical_channels",
            MappingProxyType(
                {str(key): int(value) for key, value in self.physical_channels.items()}
            ),
        )
        object.__setattr__(
            self,
            "checklist",
            MappingProxyType(
                {key: bool(self.checklist.get(key, False)) for key, _ in CHECKLIST_ITEMS}
            ),
        )
        object.__setattr__(self, "experiment_identity", MappingProxyType({
            key: str(self.experiment_identity.get(key, "") or "").strip()
            for key in ("operator_id", "chip_id", "fluid_system_id")
        }))
        object.__setattr__(self, "chip_roi_summary", _freeze_mapping(self.chip_roi_summary))
        object.__setattr__(
            self,
            "hardware_adapters",
            MappingProxyType(dict(self.hardware_adapters)),
        )
        object.__setattr__(self, "sources", _freeze_mapping(self.sources))

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_identity": dict(self.experiment_identity),
            "output_root": self.output_root,
            "channel_width_um": float(self.channel_width_um),
            "channel_height_um": float(self.channel_height_um),
            "generation_direction": self.generation_direction,
            "flow_direction": derive_flow_direction(self.generation_direction),
            "pressure_template_path": self.pressure_template_path,
            "pressure_channel_configuration": (
                None
                if self.channel_configuration is None
                else self.channel_configuration.to_dict()
            ),
            "physical_channels": dict(self.physical_channels),
            "preparation_channels": dict(self.preparation_channels),
            "pressure_envelope_mbar": (
                None
                if self.pressure_envelope_mbar is None
                else {
                    "min_mbar": float(self.pressure_envelope_mbar[0]),
                    "max_mbar": float(self.pressure_envelope_mbar[1]),
                }
            ),
            "checklist": dict(self.checklist),
            "chip_roi_summary": dict(self.chip_roi_summary),
            "hardware_adapters": {
                key: selection.to_dict()
                for key, selection in self.hardware_adapters.items()
            },
            "value_sources": dict(self.sources),
        }


@dataclass(frozen=True)
class PreparePreview:
    draft: PrepareDraft
    issues: tuple[PrepareValidationIssue, ...]
    admission_report: RunAdmissionReport
    pressure_plan: PressureSequencePlan | None

    @property
    def ready_for_confirmation(self) -> bool:
        return self.admission_report.admitted and not any(
            item.severity == "error" for item in self.issues
        )


@dataclass(frozen=True)
class PrepareReceipt:
    draft: PrepareDraft
    admission_report: RunAdmissionReport
    confirmed_at_utc: str
    hardware_capabilities: Mapping[str, PrepareCapabilityEvidence] = field(
        default_factory=dict
    )
    schema_version: str = PREPARE_RECEIPT_SCHEMA

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "hardware_capabilities",
            MappingProxyType(dict(self.hardware_capabilities)),
        )

    def to_dict(self) -> dict[str, Any]:
        fields = (
            "output_root",
            "channel_width_um",
            "channel_height_um",
            "generation_direction",
            "pressure_template_path",
            "pressure_channel_mapping",
            "pressure_envelope_mbar",
            "run_checklist",
            "chip_roi_summary",
            "hardware_adapters",
        )
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "confirmation_state": "confirmed_for_this_run",
            "confirmed_at_utc": self.confirmed_at_utc,
            "remembered_values_are_prefill_only": True,
            "admission_scope": "configuration_only_no_device_authorization",
            "run_authorized": False,
            "device_action_authorized": False,
            "confirmed_fields": {
                name: {
                    "confirmed_for_this_run": True,
                    "source": str(self.draft.sources.get(name, ValueSource.OPERATOR.value)),
                }
                for name in fields
            },
            "effective_configuration": self.draft.to_dict(),
            "hardware_capability_evidence": {
                key: evidence.to_dict()
                for key, evidence in self.hardware_capabilities.items()
            },
            "admission_report": self.admission_report.to_dict(),
        }
        normalized = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        payload["content_fingerprint"] = hashlib.sha256(normalized).hexdigest()
        return payload

    def render_human_summary(self) -> str:
        draft = self.draft
        lines = [
            "Dataset Builder — Prepare configuration receipt",
            "State: CONFIRMED FOR THIS RUN",
            f"Confirmed UTC: {self.confirmed_at_utc}",
            "Scope: configuration only; no device action or live-run authorization",
            f"Output root: {draft.output_root}",
            (
                "Channel geometry: "
                f"{draft.channel_width_um:g} × {draft.channel_height_um:g} µm"
            ),
            (
                f"Generation direction: {draft.generation_direction} "
                f"({derive_flow_direction(draft.generation_direction)})"
            ),
            f"Pressure template: {draft.pressure_template_path or 'manual/no template'}",
            "Hardware adapters:",
            *(
                (
                    f"  {key}: {selection.adapter_id} "
                    f"(version {selection.adapter_version}; "
                    f"installation {'valid' if selection.installation_valid else 'not validated'})"
                )
                for key, selection in draft.hardware_adapters.items()
            ),
            "Pressure mapping:",
        ]
        if draft.channel_configuration is None:
            raise ValueError("a confirmed Prepare receipt requires logical channels")
        labels = {
            item.channel_id: item.display_name
            for item in draft.channel_configuration.channels
        }
        lines.extend(
            f"  {labels[channel_id]} ({channel_id}) -> physical {physical}"
            for channel_id, physical in draft.physical_channels.items()
        )
        lines.append("Separate preparation / cleaning mapping:")
        lines.extend(f"  {role} -> device channel {physical}" for role,physical in draft.preparation_channels.items())
        envelope = draft.pressure_envelope_mbar
        lines.append(
            "Run pressure envelope: global safety only"
            if envelope is None
            else f"Run pressure envelope: {envelope[0]:g}–{envelope[1]:g} mbar"
        )
        lines.append("Checklist:")
        lines.extend(
            f"  [{'YES' if draft.checklist[key] else 'NO'}] {label}"
            for key, label in CHECKLIST_ITEMS
        )
        lines.append("")
        lines.append(self.admission_report.render_human_summary())
        return "\n".join(lines)

    def save_bundle(self, json_path: str | Path, *, confirmed_roi=None) -> tuple[Path, Path, Path, Path]:
        machine = Path(json_path)
        human = machine.with_suffix(".txt")
        machine.parent.mkdir(parents=True, exist_ok=True)
        payload = self.to_dict()
        if confirmed_roi is not None:
            payload["confirmed_analysis_roi"] = confirmed_roi
        _atomic_write_text(
            machine,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )
        _atomic_write_text(human, self.render_human_summary() + "\n")
        admission_machine = machine.with_name(f"{machine.stem}_admission.json")
        admission_machine, admission_human = self.admission_report.save_bundle(
            admission_machine
        )
        return machine, human, admission_machine, admission_human


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_config(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def _load_remembered_envelope(payload: Mapping[str, Any]) -> tuple[float, float] | None:
    stored = payload.get("last_run_pressure_envelope_mbar")
    if not isinstance(stored, Mapping):
        return None
    try:
        return normalize_pressure_envelope((stored["min_mbar"], stored["max_mbar"]))
    except (KeyError, TypeError, ValueError):
        return None


def _load_plan(path: str) -> PressureSequencePlan | None:
    if not path:
        return None
    plan = PressureSequencePlan.load_json(path)
    if int(plan.schema_version) != 3:
        raise ValueError("the formal Pressure Workflow Studio format must be schema v3")
    return plan


def _template_configuration(path: str) -> PressureChannelConfiguration | None:
    plan = _load_plan(path)
    return (
        None
        if plan is None
        else explicit_channel_configuration_from_metadata(plan.metadata)
    )


def _normalize_hardware_capabilities(
    values: Mapping[str, PrepareCapabilityEvidence | Mapping[str, Any]] | None,
) -> Mapping[str, PrepareCapabilityEvidence]:
    normalized: dict[str, PrepareCapabilityEvidence] = {}
    for key, raw in dict(values or {}).items():
        if isinstance(raw, PrepareCapabilityEvidence):
            normalized[str(key)] = raw
        elif isinstance(raw, Mapping):
            normalized[str(key)] = PrepareCapabilityEvidence.from_mapping(raw)
        else:
            raise TypeError(f"hardware capability evidence must be an object: {key}")
    return MappingProxyType(normalized)


class PrepareConfigurationSession:
    """Mutable draft session whose confirmed receipt is always immutable."""

    def __init__(
        self,
        draft: PrepareDraft,
        *,
        config_path: str | Path,
        hardware_capabilities: Mapping[
            str, PrepareCapabilityEvidence | Mapping[str, Any]
        ] | None = None,
        unverified_physical_channels: Sequence[int] = (),
    ) -> None:
        self.config_path = Path(config_path)
        self.hardware_capabilities = _normalize_hardware_capabilities(
            hardware_capabilities
        )
        pressure_evidence = self.hardware_capabilities.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        self.available_physical_channels = pressure_evidence.physical_channel_indices
        self.unverified_physical_channels = tuple(
            sorted({int(value) for value in unverified_physical_channels})
        )
        self._draft = draft
        self._confirmed_receipt: PrepareReceipt | None = None
        self._revision = 0

    @classmethod
    def from_config(
        cls,
        config_path: str | Path,
        *,
        available_physical_channels: Sequence[int] = (),
        hardware_capabilities: Mapping[
            str, PrepareCapabilityEvidence | Mapping[str, Any]
        ] | None = None,
        default_output_root: str = str(ACQUISITION_ROOT),
        default_channel_width_um: float = 300.0,
        default_channel_height_um: float = 100.0,
        default_generation_direction: str = "R",
        default_pressure_template_path: str = "",
        chip_roi_summary: Mapping[str, Any] | None = None,
    ) -> PrepareConfigurationSession:
        payload = _read_config(config_path)
        prepare_memory = payload.get(PREPARE_MEMORY_KEY)
        prepare_memory = prepare_memory if isinstance(prepare_memory, Mapping) else {}
        sources: dict[str, str] = {}

        def remembered(name: str, fallback: Any) -> Any:
            if name in prepare_memory:
                sources[name] = ValueSource.REMEMBERED.value
                return prepare_memory[name]
            sources[name] = ValueSource.SYSTEM_DEFAULT.value
            return fallback

        import db_projects
        previous_root = prepare_memory.get("project_base")
        output_root = product_path_text(
            db_projects.project_path(remembered(
                "output_root",
                payload.get("last_output_dir") or default_output_root,
            ), previous_root)
        )
        if payload.get("last_output_dir") and "output_root" not in prepare_memory:
            sources["output_root"] = ValueSource.REMEMBERED.value
        channel_geometry = payload.get("channel_geometry")
        channel_geometry = channel_geometry if isinstance(channel_geometry, Mapping) else {}
        channel_width_um = remembered(
            "channel_width_um",
            channel_geometry.get("channel_width_um", default_channel_width_um),
        )
        channel_height_um = remembered(
            "channel_height_um",
            channel_geometry.get("channel_height_um", default_channel_height_um),
        )
        if channel_geometry.get("channel_height_um") is not None and "channel_height_um" not in prepare_memory:
            sources["channel_height_um"] = ValueSource.REMEMBERED.value
        direction = str(
            remembered("generation_direction", default_generation_direction)
        ).strip().upper()
        pressure_template_path = product_path_text(
            db_projects.project_path(remembered("pressure_template_path", default_pressure_template_path), previous_root) or ""
        ).strip()
        remembered_mapping = load_remembered_pressure_channel_mapping(config_path)
        configuration = (
            remembered_mapping.configuration
            if remembered_mapping is not None
            else None
        )
        mapping = (
            dict(remembered_mapping.physical_channels)
            if remembered_mapping is not None
            else {}
        )
        if remembered_mapping is not None:
            sources["pressure_channel_mapping"] = ValueSource.REMEMBERED.value
        else:
            sources["pressure_channel_mapping"] = ValueSource.SYSTEM_DEFAULT.value
        try:
            selected_configuration = _template_configuration(pressure_template_path)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            selected_configuration = None
        if selected_configuration is not None:
            configuration = selected_configuration
            mapping = {
                channel.channel_id: mapping[channel.channel_id]
                for channel in configuration.channels
                if channel.channel_id in mapping
            }
            sources["pressure_template_path"] = ValueSource.PRESSURE_TEMPLATE.value
        envelope = _load_remembered_envelope(payload)
        sources["pressure_envelope_mbar"] = (
            ValueSource.REMEMBERED.value
            if envelope is not None
            else ValueSource.SYSTEM_DEFAULT.value
        )
        sources["run_checklist"] = ValueSource.OPERATOR.value
        sources["chip_roi_summary"] = ValueSource.RUNTIME_DISCOVERY.value
        return cls(
            PrepareDraft(
                output_root=output_root,
                channel_width_um=float(channel_width_um),
                channel_height_um=float(channel_height_um),
                generation_direction=direction,
                pressure_template_path=pressure_template_path,
                channel_configuration=configuration,
                physical_channels=mapping,
                preparation_channels=dict(prepare_memory.get("preparation_channels") or mapping),
                pressure_envelope_mbar=envelope,
                checklist={},
                chip_roi_summary=chip_roi_summary or {},
                hardware_adapters={},
                experiment_identity=remembered("experiment_identity", {}),
                sources=sources,
            ),
            config_path=config_path,
            hardware_capabilities=hardware_capabilities,
            unverified_physical_channels=(
                ()
                if isinstance(hardware_capabilities, Mapping)
                and "pressure" in hardware_capabilities
                else available_physical_channels
            ),
        )

    @classmethod
    def from_request(
        cls,
        request: Mapping[str, Any],
        *,
        config_path: str | Path,
    ) -> PrepareConfigurationSession:
        if request.get("schema_version") != PREPARE_REQUEST_SCHEMA:
            raise ValueError("unsupported Prepare request schema")
        values = request.get("values")
        if not isinstance(values, Mapping):
            raise TypeError("Prepare request values must be an object")
        configuration_raw = values.get("pressure_channel_configuration")
        configuration = (
            PressureChannelConfiguration.from_dict(configuration_raw)
            if isinstance(configuration_raw, Mapping)
            else None
        )
        envelope_raw = values.get("pressure_envelope_mbar")
        if isinstance(envelope_raw, Mapping):
            envelope: Sequence[Any] | None = (
                envelope_raw.get("min_mbar"),
                envelope_raw.get("max_mbar"),
            )
        else:
            envelope = None
        raw_hardware_capabilities = request.get("hardware_capabilities")
        hardware_capabilities = (
            raw_hardware_capabilities
            if isinstance(raw_hardware_capabilities, Mapping)
            else None
        )
        has_pressure_evidence = bool(
            isinstance(hardware_capabilities, Mapping)
            and isinstance(hardware_capabilities.get("pressure"), Mapping)
        )
        raw_hardware_adapters = values.get("hardware_adapters")
        hardware_adapters = {
            str(key): ConfirmedAdapterSelection.from_mapping(item)
            for key, item in dict(raw_hardware_adapters or {}).items()
            if isinstance(item, Mapping)
        }
        return cls(
            PrepareDraft(
                experiment_identity=values.get("experiment_identity") or {},
                output_root=product_path_text(str(values.get("output_root") or "")),
                channel_width_um=float(values.get("channel_width_um", 0.0)),
                channel_height_um=float(values.get("channel_height_um", 0.0)),
                generation_direction=str(values.get("generation_direction") or ""),
                pressure_template_path=product_path_text(str(values.get("pressure_template_path") or "")),
                channel_configuration=configuration,
                physical_channels=dict(values.get("physical_channels") or {}),
                preparation_channels=dict(values.get("preparation_channels") or values.get("physical_channels") or {}),
                pressure_envelope_mbar=normalize_pressure_envelope(envelope),
                checklist=dict(values.get("checklist") or {}),
                chip_roi_summary=dict(values.get("chip_roi_summary") or {}),
                hardware_adapters=hardware_adapters,
                sources=dict(values.get("value_sources") or {}),
            ),
            config_path=config_path,
            hardware_capabilities=hardware_capabilities,
            unverified_physical_channels=(
                ()
                if has_pressure_evidence
                else list(request.get("available_physical_channels") or [])
            ),
        )

    @property
    def draft(self) -> PrepareDraft:
        return self._draft

    @property
    def confirmed_receipt(self) -> PrepareReceipt | None:
        return self._confirmed_receipt

    @property
    def confirmed_for_this_run(self) -> bool:
        return self._confirmed_receipt is not None

    @property
    def revision(self) -> int:
        return self._revision

    def invalidate_confirmation(self) -> None:
        """Mark edited UI values as unconfirmed before the next draft sync."""

        self._confirmed_receipt = None

    def replace_hardware_capabilities(
        self,
        values: Mapping[str, PrepareCapabilityEvidence | Mapping[str, Any]],
    ) -> None:
        """Replace discovery evidence without manufacturing positional channels."""

        normalized = _normalize_hardware_capabilities(values)
        pressure = normalized.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        self.hardware_capabilities = normalized
        self.available_physical_channels = pressure.physical_channel_indices
        admitted = set(self.available_physical_channels)
        retained_mapping = {
            channel_id: physical_index
            for channel_id, physical_index in self._draft.physical_channels.items()
            if physical_index in admitted
        }
        self._draft = replace(
            self._draft,
            physical_channels=retained_mapping,
            preparation_channels={k:v for k,v in self._draft.preparation_channels.items() if v in admitted},
            sources={
                **dict(self._draft.sources),
                "pressure_channel_mapping": "live_device_discovery",
            },
        )
        self.invalidate_confirmation()

    def to_request(self) -> dict[str, Any]:
        return {
            "schema_version": PREPARE_REQUEST_SCHEMA,
            "available_physical_channels": list(self.available_physical_channels),
            "hardware_capabilities": {
                key: evidence.to_dict()
                for key, evidence in self.hardware_capabilities.items()
            },
            "values": self.draft.to_dict(),
        }

    def update(
        self,
        *,
        output_root: str,
        channel_width_um: float,
        channel_height_um: float,
        generation_direction: str,
        pressure_template_path: str,
        physical_channels: Mapping[str, int],
        pressure_envelope_mbar: Sequence[Any] | None,
        checklist: Mapping[str, bool],
        hardware_adapters: Mapping[str, ConfirmedAdapterSelection] | None = None,
        experiment_identity: Mapping[str, str] | None = None,
        preparation_channels: Mapping[str, int] | None = None,
    ) -> None:
        template_path = product_path_text(pressure_template_path)
        normalized_output = product_path_text(output_root)
        normalized_width = float(channel_width_um)
        normalized_height = float(channel_height_um)
        normalized_direction = str(generation_direction or "").strip().upper()
        normalized_envelope = normalize_pressure_envelope(pressure_envelope_mbar)
        configuration = self._draft.channel_configuration
        template_configuration = _template_configuration(template_path)
        if template_configuration is not None:
            configuration = template_configuration
        expected_ids = (
            set()
            if configuration is None
            else {item.channel_id for item in configuration.channels}
        )
        filtered_mapping = {
            str(key): int(value)
            for key, value in physical_channels.items()
            if str(key) in expected_ids
        }
        sources = dict(self._draft.sources)
        comparisons = {
            "output_root": normalized_output != self._draft.output_root,
            "channel_width_um": normalized_width != self._draft.channel_width_um,
            "channel_height_um": normalized_height != self._draft.channel_height_um,
            "generation_direction": normalized_direction
            != self._draft.generation_direction,
            "pressure_template_path": template_path
            != self._draft.pressure_template_path,
            "pressure_channel_mapping": filtered_mapping
            != dict(self._draft.physical_channels),
            "pressure_envelope_mbar": normalized_envelope
            != self._draft.pressure_envelope_mbar,
        }
        for name, changed in comparisons.items():
            if changed:
                sources[name] = ValueSource.OPERATOR.value
        sources["run_checklist"] = ValueSource.OPERATOR.value
        normalized_adapters = (
            dict(self._draft.hardware_adapters)
            if hardware_adapters is None
            else dict(hardware_adapters)
        )
        if hardware_adapters is not None and normalized_adapters != dict(
            self._draft.hardware_adapters
        ):
            sources["hardware_adapters"] = ValueSource.OPERATOR.value
        self._draft = PrepareDraft(
            output_root=normalized_output,
            channel_width_um=normalized_width,
            channel_height_um=normalized_height,
            generation_direction=normalized_direction,
            pressure_template_path=template_path,
            channel_configuration=configuration,
            physical_channels=filtered_mapping,
            preparation_channels=(dict(physical_channels) if preparation_channels is None else preparation_channels),
            pressure_envelope_mbar=normalized_envelope,
            checklist=checklist,
            chip_roi_summary=self._draft.chip_roi_summary,
            experiment_identity=(self._draft.experiment_identity if experiment_identity is None else experiment_identity),
            hardware_adapters=normalized_adapters,
            sources=sources,
        )
        self._revision += 1
        self._confirmed_receipt = None

    def preview(self) -> PreparePreview:
        issues: list[PrepareValidationIssue] = []
        draft = self._draft
        output_path: Path | None = None
        if not draft.output_root:
            issues.append(
                PrepareValidationIssue(
                    "output_root", "error", "OUTPUT_EMPTY", "Output root is required."
                )
            )
        else:
            output_path = Path(draft.output_root)
            if output_path.exists() and not output_path.is_dir():
                issues.append(
                    PrepareValidationIssue(
                        "output_root",
                        "error",
                        "OUTPUT_NOT_DIRECTORY",
                        "The selected output root is an existing file.",
                    )
                )
        try:
            _finite_positive(draft.channel_width_um, "channel width")
            _finite_positive(draft.channel_height_um, "channel height")
        except ValueError as exc:
            issues.append(
                PrepareValidationIssue(
                    "channel_geometry", "error", "GEOMETRY_INVALID", str(exc)
                )
            )
        if draft.generation_direction not in VALID_GENERATION_DIRECTIONS:
            issues.append(
                PrepareValidationIssue(
                    "generation_direction",
                    "error",
                    "DIRECTION_INVALID",
                    "Generation direction must be R, L, T or B.",
                )
            )
        plan: PressureSequencePlan | None = None
        if draft.channel_configuration is None:
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "LOGICAL_CHANNELS_UNCONFIGURED",
                    "Logical pressure channels must come from a pressure "
                    "template or an explicit experiment configuration.",
                )
            )
        else:
            try:
                plan = _load_plan(draft.pressure_template_path)
                validate_channel_configuration(draft.channel_configuration)
                if plan is not None:
                    expected = explicit_channel_configuration_from_metadata(
                        plan.metadata
                    )
                    if expected is None:
                        raise ValueError(
                            "the selected pressure template does not declare "
                            "a versioned pressure-channel configuration"
                        )
                    if expected.to_dict() != draft.channel_configuration.to_dict():
                        raise ValueError(
                            "pressure-channel configuration does not match "
                            "the selected template"
                        )
                    if not plan.active_steps():
                        raise ValueError(
                            "the selected pressure template has no active steps"
                        )
            except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
                issues.append(
                    PrepareValidationIssue(
                        "pressure_template_path",
                        "error",
                        "PRESSURE_TEMPLATE_INVALID",
                        str(exc),
                    )
                )
        expected_ids = (
            set()
            if draft.channel_configuration is None
            else {
                channel.channel_id
                for channel in draft.channel_configuration.channels
            }
        )
        mapped_ids = set(draft.physical_channels)
        preparation = dict(draft.preparation_channels)
        if (not 1 <= len(preparation) <= 4 or len(set(preparation.values())) != len(preparation)
                or any(v not in self.available_physical_channels for v in preparation.values())
                or any(preparation.get(k) != v for k, v in draft.physical_channels.items())):
            issues.append(PrepareValidationIssue("pressure_channel_mapping", "error", "PREPARATION_MAPPING_INVALID",
                "Preparation requires 1–4 distinct discovered channels and the same confirmed scientific channel mapping."))
        mapped_values = list(draft.physical_channels.values())
        if mapped_ids != expected_ids:
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "MAPPING_INCOMPLETE",
                    "Every logical pressure channel requires one physical mapping.",
                )
            )
        elif len(set(mapped_values)) != len(mapped_values):
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "MAPPING_DUPLICATE_PHYSICAL",
                    "A physical pressure channel cannot serve two logical channels.",
                )
            )
        elif any(
            value not in self.available_physical_channels for value in mapped_values
        ):
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "MAPPING_NOT_DISCOVERED",
                    "The mapping references a physical channel absent from discovery.",
                )
            )
        if not self.available_physical_channels:
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "PHYSICAL_CHANNELS_UNAVAILABLE",
                    "No discovered physical pressure channels were supplied.",
                )
            )
        if self.unverified_physical_channels:
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "PHYSICAL_CHANNEL_SOURCE_UNVERIFIED",
                    "Bare physical-channel indices are not capability evidence; "
                    "use a dated offline snapshot or explicit live readback.",
                )
            )
        try:
            normalize_pressure_envelope(draft.pressure_envelope_mbar)
        except (TypeError, ValueError) as exc:
            issues.append(
                PrepareValidationIssue(
                    "pressure_envelope_mbar",
                    "error",
                    "PRESSURE_ENVELOPE_INVALID",
                    str(exc),
                )
            )
        missing_checks = [
            label for key, label in CHECKLIST_ITEMS if not draft.checklist.get(key)
        ]
        if missing_checks:
            issues.append(
                PrepareValidationIssue(
                    "run_checklist",
                    "error",
                    "CHECKLIST_INCOMPLETE",
                    "Confirm every listed pre-run item for this run.",
                )
            )
        executor_reason = (
            ""
            if draft.channel_configuration is None
            else runtime_channel_block_reason(draft.channel_configuration)
        )
        if executor_reason:
            issues.append(
                PrepareValidationIssue(
                    "pressure_channel_mapping",
                    "error",
                    "EXECUTOR_CHANNEL_SEMANTICS_UNSUPPORTED",
                    executor_reason,
                )
            )
        report = _build_admission_report(draft, issues, plan)
        return PreparePreview(draft, tuple(issues), report, plan)

    def confirm(self, *, confirmed_at_utc: str | None = None) -> PrepareReceipt:
        preview = self.preview()
        if not preview.ready_for_confirmation:
            reasons = "; ".join(
                item.message for item in preview.issues if item.severity == "error"
            )
            raise ValueError(f"Prepare configuration cannot be confirmed: {reasons}")
        receipt = PrepareReceipt(
            draft=self._draft,
            admission_report=preview.admission_report,
            confirmed_at_utc=confirmed_at_utc
            or datetime.now(timezone.utc).isoformat(),
            hardware_capabilities=self.hardware_capabilities,
        )
        self._confirmed_receipt = None
        self._remember_confirmed_values()
        self._confirmed_receipt = receipt
        return receipt

    def _remember_confirmed_values(self) -> None:
        draft = self._draft
        from runtime_module.pressure_channel_mapping import _read_config_object
        try:
            payload = _read_config_object(self.config_path)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot update {self.config_path}. Restore settings or select another profile: {exc}") from exc
        payload["last_output_dir"] = draft.output_root
        payload["channel_geometry"] = {
            **dict(payload.get("channel_geometry") or {}),
            "channel_width_um": float(draft.channel_width_um),
            "channel_height_um": float(draft.channel_height_um),
        }
        import db_projects
        payload[PREPARE_MEMORY_KEY] = {
            **({"project_base":str(db_projects.active)} if db_projects.active else {}),
            "preparation_channels": dict(draft.preparation_channels),
            "experiment_identity": dict(draft.experiment_identity),
            "output_root": draft.output_root,
            "channel_width_um": float(draft.channel_width_um),
            "channel_height_um": float(draft.channel_height_um),
            "generation_direction": draft.generation_direction,
            "pressure_template_path": draft.pressure_template_path,
        }
        if draft.pressure_envelope_mbar is None:
            payload.pop("last_run_pressure_envelope_mbar", None)
        else:
            payload["last_run_pressure_envelope_mbar"] = {
                "min_mbar": float(draft.pressure_envelope_mbar[0]),
                "max_mbar": float(draft.pressure_envelope_mbar[1]),
            }
        _atomic_write_text(
            self.config_path,
            json.dumps(payload, ensure_ascii=False, indent=4) + "\n",
        )
        if draft.channel_configuration is None:
            raise ValueError("cannot remember an unconfigured pressure mapping")
        mapping = PressureChannelMappingSelection(
            configuration=draft.channel_configuration,
            physical_channels=dict(draft.physical_channels),
            source="desktop_prepare_confirmed",
            reused_previous=False,
        )
        from runtime_module.pressure_channel_mapping import (
            remember_pressure_channel_mapping,
        )

        remember_pressure_channel_mapping(self.config_path, mapping)


def _issue_for(issues: Sequence[PrepareValidationIssue], field_id: str) -> bool:
    return any(item.field_id == field_id and item.severity == "error" for item in issues)


def _build_admission_report(
    draft: PrepareDraft,
    issues: Sequence[PrepareValidationIssue],
    plan: PressureSequencePlan | None,
) -> RunAdmissionReport:
    output_ok = not _issue_for(issues, "output_root")
    geometry_ok = not _issue_for(issues, "channel_geometry") and not _issue_for(
        issues, "generation_direction"
    )
    template_ok = not _issue_for(issues, "pressure_template_path") and not _issue_for(
        issues, "pressure_channel_mapping"
    )
    pressure_ok = template_ok and not _issue_for(issues, "pressure_envelope_mbar")
    checklist_ok = not _issue_for(issues, "run_checklist")

    def gate(
        gate_id: str,
        ok: bool,
        *,
        pass_code: str,
        pass_message: str,
        block_code: str,
        block_message: str,
        status_when_ok: GateStatus = GateStatus.PASS,
        identity: str = "",
    ) -> AdmissionGate:
        return AdmissionGate(
            gate_id=gate_id,
            status=status_when_ok if ok else GateStatus.BLOCK,
            reason_code=pass_code if ok else block_code,
            message=pass_message if ok else block_message,
            resolved_identity=identity if ok else "",
        )

    gates = [
        gate(
            "output",
            output_ok,
            pass_code="OUTPUT_PATH_TYPED",
            pass_message="Output path is typed; dataset-index compatibility is rechecked at runtime.",
            block_code="OUTPUT_INVALID",
            block_message="Output root is missing or invalid.",
            status_when_ok=GateStatus.WARN,
            identity=draft.output_root,
        ),
        AdmissionGate(
            "input_frame",
            GateStatus.WARN,
            "DEVICE_BINDING_DEFERRED",
            "Actual camera frame binding is deferred to hardware admission.",
        ),
        gate(
            "geometry",
            geometry_ok,
            pass_code="GEOMETRY_TYPED",
            pass_message="Run geometry and generation direction are typed and valid.",
            block_code="GEOMETRY_INVALID",
            block_message="Run geometry or generation direction is invalid.",
            identity=(
                f"{draft.channel_width_um:g}x{draft.channel_height_um:g}um:"
                f"{draft.generation_direction}"
            ),
        ),
        AdmissionGate(
            "calibration",
            GateStatus.WARN,
            "CALIBRATION_DEFERRED",
            "Calibration identity is read from the live controller in a later slice.",
        ),
        AdmissionGate(
            "roi",
            GateStatus.WARN,
            "ROI_PREFLIGHT_DEFERRED",
            "Chip/ROI authority is resolved by the independent runtime preflight; "
            "this Prepare summary is not confirmation evidence.",
            resolved_identity=str(draft.chip_roi_summary.get("profile_id") or ""),
        ),
        AdmissionGate(
            "label_profile",
            GateStatus.WARN,
            "LABEL_PROFILE_DEFERRED",
            "The effective label profile is supplied by the live snapshot.",
        ),
        AdmissionGate(
            "vision_recipe",
            GateStatus.WARN,
            "VISION_RECIPE_DEFERRED",
            "The effective vision recipe is supplied by the live snapshot.",
        ),
        gate(
            "pressure_template",
            template_ok,
            pass_code="PRESSURE_CONFIGURATION_TYPED",
            pass_message="Pressure template/profile and logical mapping are valid.",
            block_code="PRESSURE_CONFIGURATION_INVALID",
            block_message="Pressure template/profile or channel mapping is invalid.",
            identity=(plan.plan_id if plan is not None else "manual_pressure_profile"),
        ),
        gate(
            "pressure_safety",
            pressure_ok and checklist_ok,
            pass_code="RUN_ENVELOPE_CONFIRMED",
            pass_message="Run envelope and fluidic checklist are confirmed; controller limits are rechecked at execution.",
            block_code="PRESSURE_SAFETY_INPUT_INCOMPLETE",
            block_message="Pressure envelope or fluidic checklist is incomplete.",
            status_when_ok=GateStatus.WARN,
            identity=(
                "global_safety_only"
                if draft.pressure_envelope_mbar is None
                else f"{draft.pressure_envelope_mbar[0]:g}:{draft.pressure_envelope_mbar[1]:g}"
            ),
        ),
        gate(
            "dataset_write",
            output_ok,
            pass_code="DATASET_WRITE_PREFLIGHT_DEFERRED",
            pass_message="Dataset-index and write checks remain mandatory before hardware startup.",
            block_code="DATASET_WRITE_PATH_INVALID",
            block_message="Dataset write path is invalid.",
            status_when_ok=GateStatus.WARN,
        ),
    ]
    phases = []
    if plan is not None:
        phases = [
            {
                "step_id": step.step_id,
                "target_oil_mbar": step.target_oil_mbar,
                "target_water_mbar": step.target_water_mbar,
                "completion_policy": step.completion_policy,
            }
            for step in plan.active_steps()
        ]
    return evaluate_run_admission(
        gates,
        {
            "runtime_mode": "configuration_only_no_device_authorization",
            "experiment_identity": dict(draft.experiment_identity),
            "output_root": draft.output_root,
            "pressure_plan_id": plan.plan_id if plan is not None else "manual/no template",
            "recording_policy": "plan_defined_or_runtime_selected",
            "roi_profile_id": str(
                draft.chip_roi_summary.get("profile_id") or "runtime_pending"
            ),
            "label_profile_id": "runtime_pending",
            "vision_recipe_id": "runtime_pending",
            "pressure_phases": phases,
            "physical_pressure_channels": dict(draft.physical_channels),
            "run_authorized": False,
            "device_action_authorized": False,
        },
    )


__all__ = [
    "CHECKLIST_ITEMS",
    "PREPARE_MEMORY_KEY",
    "PREPARE_RECEIPT_SCHEMA",
    "PREPARE_REQUEST_SCHEMA",
    "PrepareConfigurationSession",
    "PrepareDraft",
    "PreparePreview",
    "PrepareReceipt",
    "PrepareValidationIssue",
    "ValueSource",
    "normalize_pressure_envelope",
]
