from __future__ import annotations

import json
from pathlib import Path

from .pressure_channel_configuration import (
    basis_pressures_from_metadata,
    channel_configuration_from_metadata,
    compatibility_values,
    store_basis_pressures,
    store_channel_configuration,
    store_target_pressures,
    target_pressures_from_metadata,
)
from .pressure_plan_document import PressurePlanDocument, PressurePlanNode
from .pressure_plan_validator import (
    PressurePairValidator,
    require_valid_pressure_plan_document,
)
from .pressure_sequence import (
    MODE_CUSTOM,
    SUPPORTED_PLAN_SCHEMA_VERSION,
    PressureSequencePlan,
    PressureSequenceStep,
    validate_pressure_sequence_plan,
)
from .pressure_workflow_authoring import hydrate_runtime_groups_as_studio_groups
from .workflow_execution_contract import canonical_plan_sha256

PRESSURE_PLAN_COMPILER_VERSION = 1


def pressure_plan_document_from_sequence(
    plan: PressureSequencePlan,
) -> PressurePlanDocument:
    """Map a runtime schema-v3 plan into the Studio's linear working model."""

    validate_pressure_sequence_plan(plan)
    if int(plan.schema_version) != SUPPORTED_PLAN_SCHEMA_VERSION:
        raise ValueError(
            "Studio sequence input must use schema version "
            f"{SUPPORTED_PLAN_SCHEMA_VERSION}; found {plan.schema_version}"
        )
    plan_metadata = dict(plan.metadata or {})
    channel_configuration = channel_configuration_from_metadata(plan_metadata)
    basis_pressures = basis_pressures_from_metadata(
        plan_metadata,
        channel_configuration,
        fallback_oil=plan.basis_oil_mbar,
        fallback_water=plan.basis_water_mbar,
    )
    store_channel_configuration(plan_metadata, channel_configuration)
    store_basis_pressures(plan_metadata, channel_configuration, basis_pressures)
    document = PressurePlanDocument(
        document_id=str(
            plan_metadata.get("source_pressure_plan_document_id") or plan.plan_id
        ),
        title=str(
            plan_metadata.get("pressure_plan_title")
            or plan_metadata.get("template_name")
            or plan.plan_id
        ),
        basis_oil_mbar=float(plan.basis_oil_mbar),
        basis_water_mbar=float(plan.basis_water_mbar),
        sequence_plan_id=str(plan.plan_id),
        auto_advance_enabled=bool(plan.auto_advance_enabled),
        created_at=str(plan.created_at),
        metadata=plan_metadata,
    )
    for index, step in enumerate(plan.steps):
        step_metadata = dict(step.metadata or {})
        target_pressures = target_pressures_from_metadata(
            step_metadata,
            channel_configuration,
            fallback_oil=step.target_oil_mbar,
            fallback_water=step.target_water_mbar,
        )
        store_target_pressures(step_metadata, channel_configuration, target_pressures)
        next_node_id = (
            plan.steps[index + 1].step_id if index + 1 < len(plan.steps) else None
        )
        document.nodes.append(
            PressurePlanNode(
                node_id=str(step.step_id),
                title=str(
                    step_metadata.get("pressure_plan_node_title") or step.step_id
                ),
                target_oil_mbar=float(step.target_oil_mbar),
                target_water_mbar=float(step.target_water_mbar),
                next_node_id=next_node_id,
                mode=str(step.mode),
                basis_oil_mbar=float(step.basis_oil_mbar),
                basis_water_mbar=float(step.basis_water_mbar),
                group_id=step.group_id,
                locked_group=bool(step.locked_group),
                completion_policy=str(step.completion_policy),
                condition_duration_sec=step.condition_duration_sec,
                step_purpose=str(step.step_purpose),
                acquisition_policy=str(step.acquisition_policy),
                requires_operator_confirmation=bool(
                    step.requires_operator_confirmation
                ),
                status=str(step.status),
                regime_code=str(step.regime_code),
                expected_outlet_id=str(step_metadata.get("expected_outlet_id") or ""),
                note=str(step.note),
                created_at=str(step.created_at),
                advanced_metadata=step_metadata,
            )
        )
    document.entry_node_id = document.nodes[0].node_id if document.nodes else ""
    hydrate_runtime_groups_as_studio_groups(document)
    return document


def load_pressure_plan_for_studio(path: str | Path) -> PressurePlanDocument:
    """Open canonical schema v3 or import a transitional author schema v1 file."""

    from .pressure_template_input import parse_json, validate_template_payload
    payload = parse_json(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise TypeError("pressure plan JSON must contain an object")
    has_steps = "steps" in payload
    has_nodes = "nodes" in payload
    if has_steps and has_nodes:
        raise ValueError("pressure plan cannot contain both 'steps' and 'nodes'")
    if has_steps:
        validate_template_payload(payload, "steps")
        plan = PressureSequencePlan.from_dict(payload)
        document = pressure_plan_document_from_sequence(plan)
    elif has_nodes or "document_id" in payload:
        validate_template_payload(payload, "nodes")
        document = PressurePlanDocument.from_dict(payload)
    else:
        raise ValueError("unrecognized pressure plan format: expected schema-v3 'steps' or transitional schema-v1 'nodes'")
    from .pressure_workflow_authoring import validate_pressure_workflow_studio_state
    require_valid_pressure_plan_document(document)
    validate_pressure_workflow_studio_state(document)
    return document


def compile_pressure_plan_document(
    document: PressurePlanDocument,
    *,
    pressure_pair_validator: PressurePairValidator | None = None,
) -> PressureSequencePlan:
    validation = require_valid_pressure_plan_document(
        document,
        pressure_pair_validator=pressure_pair_validator,
    )
    by_id = {node.node_id: node for node in document.nodes}
    channel_configuration = document.channel_configuration()
    basis_pressures = document.basis_pressures()
    plan_metadata = dict(document.metadata or {})
    store_channel_configuration(plan_metadata, channel_configuration)
    store_basis_pressures(plan_metadata, channel_configuration, basis_pressures)
    plan_metadata.update(
        {
            "builder": "pressure_workflow_studio",
            "pressure_plan_compiler_version": PRESSURE_PLAN_COMPILER_VERSION,
            "source_pressure_plan_document_id": document.document_id,
            "source_pressure_plan_schema_version": document.schema_version,
            "pressure_plan_title": document.title,
            "expected_outlet_semantics": "observation_metadata_only",
        }
    )
    plan_metadata.setdefault(
        "source_pressure_plan_sha256", document.normalized_sha256()
    )
    basis_oil, basis_water = compatibility_values(
        channel_configuration,
        basis_pressures,
        fallback_oil=document.basis_oil_mbar,
        fallback_water=document.basis_water_mbar,
    )
    compiled = PressureSequencePlan(
        plan_id=str(document.sequence_plan_id or f"compiled_{document.document_id}"),
        basis_oil_mbar=basis_oil,
        basis_water_mbar=basis_water,
        schema_version=SUPPORTED_PLAN_SCHEMA_VERSION,
        auto_advance_enabled=bool(document.auto_advance_enabled),
        created_at=document.created_at,
        metadata=plan_metadata,
    )
    for node_id in validation.ordered_node_ids:
        node = by_id[node_id]
        metadata = dict(node.advanced_metadata or {})
        target_pressures = document.node_target_pressures(node)
        store_target_pressures(metadata, channel_configuration, target_pressures)
        target_oil, target_water = compatibility_values(
            channel_configuration,
            target_pressures,
            fallback_oil=node.target_oil_mbar,
            fallback_water=node.target_water_mbar,
        )
        metadata.update(
            {
                "pressure_plan_node_id": node.node_id,
                "pressure_plan_node_title": node.title,
                "pressure_plan_next_node_id": node.next_node_id,
            }
        )
        if node.expected_outlet_id:
            metadata["expected_outlet_id"] = node.expected_outlet_id
            metadata["expected_outlet_role"] = "observation_only"
        compiled.steps.append(
            PressureSequenceStep(
                step_id=node.node_id,
                mode=node.mode or MODE_CUSTOM,
                target_oil_mbar=target_oil,
                target_water_mbar=target_water,
                basis_oil_mbar=float(
                    document.basis_oil_mbar
                    if node.basis_oil_mbar is None
                    else node.basis_oil_mbar
                ),
                basis_water_mbar=float(
                    document.basis_water_mbar
                    if node.basis_water_mbar is None
                    else node.basis_water_mbar
                ),
                group_id=node.group_id,
                locked_group=bool(node.locked_group),
                requires_operator_confirmation=bool(
                    node.requires_operator_confirmation
                ),
                completion_policy=node.completion_policy,
                condition_duration_sec=node.condition_duration_sec,
                step_purpose=node.step_purpose,
                acquisition_policy=node.acquisition_policy,
                status=node.status,
                regime_code=node.regime_code,
                note=node.note,
                created_at=node.created_at,
                metadata=metadata,
            )
        )
    validate_pressure_sequence_plan(compiled)
    compiled.metadata["canonical_plan_sha256"] = canonical_plan_sha256(compiled)
    return compiled


def pressure_sequence_semantic_projection(plan: PressureSequencePlan) -> dict:
    """Return stable execution fields for old/new editor equivalence checks."""

    return {
        "schema_version": int(plan.schema_version),
        "basis_oil_mbar": float(plan.basis_oil_mbar),
        "basis_water_mbar": float(plan.basis_water_mbar),
        "auto_advance_enabled": bool(plan.auto_advance_enabled),
        "steps": [
            {
                "step_id": step.step_id,
                "mode": step.mode,
                "target_oil_mbar": float(step.target_oil_mbar),
                "target_water_mbar": float(step.target_water_mbar),
                "basis_oil_mbar": float(step.basis_oil_mbar),
                "basis_water_mbar": float(step.basis_water_mbar),
                "group_id": step.group_id,
                "locked_group": bool(step.locked_group),
                "requires_operator_confirmation": bool(
                    step.requires_operator_confirmation
                ),
                "completion_policy": step.completion_policy,
                "condition_duration_sec": step.condition_duration_sec,
                "step_purpose": step.step_purpose,
                "acquisition_policy": step.acquisition_policy,
                "status": step.status,
            }
            for step in plan.steps
        ],
    }


def build_plain_language_preview(document: PressurePlanDocument) -> list[str]:
    from .pressure_recording_authoring import node_recording_selection
    validation = require_valid_pressure_plan_document(document)
    by_id = {node.node_id: node for node in document.nodes}
    configuration = document.channel_configuration()
    basis = document.basis_pressures()
    lines = [
        f"Plan: {document.title}",
        "Basis: "
        + " / ".join(
            f"{channel.display_name} {basis[channel.channel_id]:.1f} mbar"
            for channel in configuration.channels
        ),
    ]
    for index, node_id in enumerate(validation.ordered_node_ids, start=1):
        node = by_id[node_id]
        if node.completion_policy == "fixed_duration":
            completion = f"hold {float(node.condition_duration_sec or 0.0):.1f} s"
        else:
            completion = 'condition gate' if node.completion_policy == 'steady_state' else node.completion_policy.replace("_", " ")
        outlet = (
            f"; expected outlet observation={node.expected_outlet_id}"
            if node.expected_outlet_id
            else ""
        )
        targets = document.node_target_pressures(node)
        target_text = ", ".join(
            f"{channel.display_name} {targets[channel.channel_id]:.1f} mbar"
            for channel in configuration.channels
        )
        lines.append(
            f"{index}. {node.title}: {target_text}; {completion}; "
            f"recording={node.acquisition_policy}{outlet}"
            + ("; " + ", ".join(f"{key.upper()}={'on' if value else 'off'}" for key, value in node_recording_selection(node).to_dict().items())
               if any(node_recording_selection(node).to_dict().values()) else "; video not requested")
        )
    return lines


__all__ = [
    "PRESSURE_PLAN_COMPILER_VERSION",
    "build_plain_language_preview",
    "compile_pressure_plan_document",
    "load_pressure_plan_for_studio",
    "pressure_plan_document_from_sequence",
    "pressure_sequence_semantic_projection",
]
