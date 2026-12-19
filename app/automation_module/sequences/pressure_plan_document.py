from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .pressure_channel_configuration import (
    PressureChannelConfiguration,
    basis_pressures_from_metadata,
    channel_configuration_from_metadata,
    compatibility_values,
    store_basis_pressures,
    store_channel_configuration,
    store_target_pressures,
    target_pressures_from_metadata,
)
from .pressure_sequence import (
    ACQUISITION_DATASET_POINT,
    COMPLETION_STEADY_STATE,
    MODE_CUSTOM,
    STATUS_PENDING,
    STEP_PURPOSE_MEASUREMENT,
)

PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION = 1


def _new_document_id() -> str:
    return f"pressure_plan_{uuid.uuid4().hex[:10]}"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


@dataclass
class PressurePlanNode:
    node_id: str
    title: str
    target_oil_mbar: float
    target_water_mbar: float
    next_node_id: str | None = None
    mode: str = MODE_CUSTOM
    basis_oil_mbar: float | None = None
    basis_water_mbar: float | None = None
    group_id: str | None = None
    locked_group: bool = False
    completion_policy: str = COMPLETION_STEADY_STATE
    condition_duration_sec: float | None = None
    step_purpose: str = STEP_PURPOSE_MEASUREMENT
    acquisition_policy: str = ACQUISITION_DATASET_POINT
    requires_operator_confirmation: bool = True
    status: str = STATUS_PENDING
    regime_code: str = ""
    expected_outlet_id: str = ""
    note: str = ""
    created_at: str = field(default_factory=_now_iso)
    advanced_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": str(self.node_id),
            "title": str(self.title),
            "target_oil_mbar": float(self.target_oil_mbar),
            "target_water_mbar": float(self.target_water_mbar),
            "next_node_id": self.next_node_id,
            "mode": str(self.mode),
            "basis_oil_mbar": self.basis_oil_mbar,
            "basis_water_mbar": self.basis_water_mbar,
            "group_id": self.group_id,
            "locked_group": bool(self.locked_group),
            "completion_policy": str(self.completion_policy),
            "condition_duration_sec": self.condition_duration_sec,
            "step_purpose": str(self.step_purpose),
            "acquisition_policy": str(self.acquisition_policy),
            "requires_operator_confirmation": bool(self.requires_operator_confirmation),
            "status": str(self.status),
            "regime_code": str(self.regime_code or ""),
            "expected_outlet_id": str(self.expected_outlet_id or ""),
            "note": str(self.note or ""),
            "created_at": str(self.created_at),
            "advanced_metadata": dict(self.advanced_metadata or {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PressurePlanNode:
        duration = data.get("condition_duration_sec")
        return cls(
            node_id=str(data.get("node_id") or ""),
            title=str(data.get("title") or data.get("node_id") or "Untitled phase"),
            target_oil_mbar=float(data.get("target_oil_mbar", 0.0)),
            target_water_mbar=float(data.get("target_water_mbar", 0.0)),
            next_node_id=(
                str(data["next_node_id"])
                if data.get("next_node_id") not in {None, ""}
                else None
            ),
            mode=str(data.get("mode") or MODE_CUSTOM),
            basis_oil_mbar=(
                float(data["basis_oil_mbar"])
                if data.get("basis_oil_mbar") not in {None, ""}
                else None
            ),
            basis_water_mbar=(
                float(data["basis_water_mbar"])
                if data.get("basis_water_mbar") not in {None, ""}
                else None
            ),
            group_id=(
                str(data["group_id"])
                if data.get("group_id") not in {None, ""}
                else None
            ),
            locked_group=bool(data.get("locked_group", False)),
            completion_policy=str(
                data.get("completion_policy") or COMPLETION_STEADY_STATE
            ),
            condition_duration_sec=(
                float(str(duration)) if duration not in {None, ""} else None
            ),
            step_purpose=str(data.get("step_purpose") or STEP_PURPOSE_MEASUREMENT),
            acquisition_policy=str(
                data.get("acquisition_policy") or ACQUISITION_DATASET_POINT
            ),
            requires_operator_confirmation=bool(
                data.get("requires_operator_confirmation", True)
            ),
            status=str(data.get("status") or STATUS_PENDING),
            regime_code=str(data.get("regime_code") or ""),
            expected_outlet_id=str(data.get("expected_outlet_id") or ""),
            note=str(data.get("note") or ""),
            created_at=str(data.get("created_at") or _now_iso()),
            advanced_metadata=dict(data.get("advanced_metadata") or {}),
        )


@dataclass
class PressurePlanDocument:
    document_id: str = field(default_factory=_new_document_id)
    title: str = "Untitled pressure workflow"
    basis_oil_mbar: float = 0.0
    basis_water_mbar: float = 0.0
    entry_node_id: str = ""
    nodes: list[PressurePlanNode] = field(default_factory=list)
    sequence_plan_id: str = ""
    auto_advance_enabled: bool = False
    schema_version: int = PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION
    created_at: str = field(default_factory=_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "document_id": str(self.document_id),
            "title": str(self.title),
            "basis_oil_mbar": float(self.basis_oil_mbar),
            "basis_water_mbar": float(self.basis_water_mbar),
            "entry_node_id": str(self.entry_node_id),
            "created_at": str(self.created_at),
            "nodes": [node.to_dict() for node in self.nodes],
            "sequence_plan_id": str(self.sequence_plan_id or ""),
            "auto_advance_enabled": bool(self.auto_advance_enabled),
            # A serialized document must not retain aliases to mutable nested
            # authoring metadata.  Studio command-availability checks build a
            # candidate document from this mapping and are required to remain
            # side-effect free.
            "metadata": copy.deepcopy(self.metadata or {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PressurePlanDocument:
        if not isinstance(data, dict):
            raise TypeError("pressure-plan document JSON must contain an object")
        raw_nodes = data.get("nodes") or []
        if not isinstance(raw_nodes, list):
            raise TypeError("pressure-plan document nodes must be a list")
        return cls(
            document_id=str(data.get("document_id") or _new_document_id()),
            title=str(data.get("title") or "Untitled pressure workflow"),
            basis_oil_mbar=float(data.get("basis_oil_mbar", 0.0)),
            basis_water_mbar=float(data.get("basis_water_mbar", 0.0)),
            entry_node_id=str(data.get("entry_node_id") or ""),
            nodes=[
                PressurePlanNode.from_dict(item)
                for item in raw_nodes
                if isinstance(item, dict)
            ],
            sequence_plan_id=str(data.get("sequence_plan_id") or ""),
            auto_advance_enabled=bool(data.get("auto_advance_enabled", False)),
            schema_version=int(
                data.get("schema_version", PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION)
            ),
            created_at=str(data.get("created_at") or _now_iso()),
            metadata=dict(data.get("metadata") or {}),
        )

    @classmethod
    def load_json(cls, path: str | Path) -> PressurePlanDocument:
        from .pressure_template_input import parse_json, validate_template_payload
        payload = parse_json(Path(path).read_text(encoding="utf-8-sig"))
        validate_template_payload(payload, "nodes")
        return cls.from_dict(payload)

    def save_json(self, path: str | Path) -> Path:
        from .pressure_plan_validator import require_valid_pressure_plan_document

        require_valid_pressure_plan_document(self)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    def normalized_sha256(self) -> str:
        payload = json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def find_node(self, node_id: str) -> PressurePlanNode | None:
        return next((node for node in self.nodes if node.node_id == node_id), None)

    def channel_configuration(self) -> PressureChannelConfiguration:
        return channel_configuration_from_metadata(self.metadata)

    def basis_pressures(self) -> dict[str, float]:
        return basis_pressures_from_metadata(
            self.metadata,
            self.channel_configuration(),
            fallback_oil=self.basis_oil_mbar,
            fallback_water=self.basis_water_mbar,
        )

    def node_target_pressures(self, node: PressurePlanNode) -> dict[str, float]:
        return target_pressures_from_metadata(
            node.advanced_metadata,
            self.channel_configuration(),
            fallback_oil=node.target_oil_mbar,
            fallback_water=node.target_water_mbar,
        )

    def configure_channels(
        self,
        configuration: PressureChannelConfiguration,
        *,
        basis_pressures: dict[str, float],
        node_targets: dict[str, dict[str, float]] | None = None,
    ) -> None:
        """Apply one channel model and keep the legacy execution projection synced."""

        store_channel_configuration(self.metadata, configuration)
        normalized_basis = store_basis_pressures(
            self.metadata, configuration, basis_pressures
        )
        self.basis_oil_mbar, self.basis_water_mbar = compatibility_values(
            configuration,
            normalized_basis,
            fallback_oil=self.basis_oil_mbar,
            fallback_water=self.basis_water_mbar,
        )
        supplied = dict(node_targets or {})
        for node in self.nodes:
            values = supplied.get(node.node_id)
            if values is None:
                values = target_pressures_from_metadata(
                    node.advanced_metadata,
                    configuration,
                    fallback_oil=node.target_oil_mbar,
                    fallback_water=node.target_water_mbar,
                )
            normalized_targets = store_target_pressures(
                node.advanced_metadata, configuration, values
            )
            node.target_oil_mbar, node.target_water_mbar = compatibility_values(
                configuration,
                normalized_targets,
                fallback_oil=node.target_oil_mbar,
                fallback_water=node.target_water_mbar,
            )

    def append_node(self, node: PressurePlanNode) -> PressurePlanNode:
        if self.nodes:
            self.nodes[-1].next_node_id = node.node_id
        else:
            self.entry_node_id = node.node_id
        self.nodes.append(node)
        return node

    def ordered_node_ids(self) -> list[str]:
        by_id = {node.node_id: node for node in self.nodes}
        ordered: list[str] = []
        seen: set[str] = set()
        current = self.entry_node_id
        while current and current not in seen and current in by_id:
            ordered.append(current)
            seen.add(current)
            current = by_id[current].next_node_id or ""
        return ordered


def create_example_pressure_plan() -> PressurePlanDocument:
    document = PressurePlanDocument(
        title="Example linear pressure workflow",
        basis_oil_mbar=0.0,
        basis_water_mbar=0.0,
    )
    document.append_node(
        PressurePlanNode(
            node_id="phase_001",
            title="Condition at basis",
            target_oil_mbar=0.0,
            target_water_mbar=0.0,
            completion_policy="fixed_duration",
            condition_duration_sec=5.0,
            step_purpose="conditioning",
            acquisition_policy="evidence_only",
        )
    )
    document.append_node(
        PressurePlanNode(
            node_id="phase_002",
            title="Measure target condition",
            target_oil_mbar=10.0,
            target_water_mbar=10.0,
            completion_policy="fixed_duration",
            condition_duration_sec=10.0,
            expected_outlet_id="waste_outlet",
        )
    )
    return document


def finite_document_pressures(document: PressurePlanDocument) -> bool:
    values = list(document.basis_pressures().values())
    for node in document.nodes:
        values.extend(document.node_target_pressures(node).values())
    return all(math.isfinite(float(value)) for value in values)


__all__ = [
    "PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION",
    "PressurePlanDocument",
    "PressurePlanNode",
    "create_example_pressure_plan",
    "finite_document_pressures",
]
