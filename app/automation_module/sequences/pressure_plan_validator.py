from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .pressure_channel_configuration import runtime_channel_block_reason
from .pressure_plan_document import (
    PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION,
    PressurePlanDocument,
    PressurePlanNode,
    finite_document_pressures,
)
from .pressure_sequence import PressureSequenceStep

PressurePairValidator = Callable[[float, float], Any]


@dataclass(frozen=True)
class PressurePlanValidationIssue:
    code: str
    message: str
    severity: str = "error"
    node_id: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "node_id": self.node_id,
        }


@dataclass
class PressurePlanValidationResult:
    issues: list[PressurePlanValidationIssue] = field(default_factory=list)
    ordered_node_ids: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    @property
    def errors(self) -> list[PressurePlanValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    @property
    def warnings(self) -> list[PressurePlanValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]


def _node_as_sequence_step(
    document: PressurePlanDocument,
    node: PressurePlanNode,
) -> PressureSequenceStep:
    return PressureSequenceStep(
        step_id=node.node_id,
        mode=node.mode,
        target_oil_mbar=node.target_oil_mbar,
        target_water_mbar=node.target_water_mbar,
        basis_oil_mbar=(
            document.basis_oil_mbar
            if node.basis_oil_mbar is None
            else node.basis_oil_mbar
        ),
        basis_water_mbar=(
            document.basis_water_mbar
            if node.basis_water_mbar is None
            else node.basis_water_mbar
        ),
        group_id=node.group_id,
        locked_group=node.locked_group,
        requires_operator_confirmation=node.requires_operator_confirmation,
        completion_policy=node.completion_policy,
        condition_duration_sec=node.condition_duration_sec,
        step_purpose=node.step_purpose,
        acquisition_policy=node.acquisition_policy,
        status=node.status,
        regime_code=node.regime_code,
        note=node.note,
        created_at=node.created_at,
        metadata=dict(node.advanced_metadata or {}),
    )


def validate_pressure_plan_document(
    document: PressurePlanDocument,
    *,
    pressure_pair_validator: PressurePairValidator | None = None,
) -> PressurePlanValidationResult:
    result = PressurePlanValidationResult()

    def add(code: str, message: str, *, node_id: str = "", severity: str = "error"):
        result.issues.append(
            PressurePlanValidationIssue(
                code=code,
                message=message,
                severity=severity,
                node_id=node_id,
            )
        )

    if document.schema_version != PRESSURE_PLAN_DOCUMENT_SCHEMA_VERSION:
        add(
            "unsupported_document_schema",
            "Only pressure-plan document schema version 1 is supported.",
        )
    if not document.document_id.strip():
        add("missing_document_id", "Document ID is required.")
    from .pressure_template_input import validate_authoring_defaults
    try:
        validate_authoring_defaults(document.metadata)
    except (TypeError, ValueError) as exc:
        add("invalid_new_phase_defaults", str(exc))
    if not document.nodes:
        add("empty_plan", "Add at least one pressure phase before export.")
        return result
    try:
        channel_configuration = document.channel_configuration()
        basis_pressures = document.basis_pressures()
        finite = finite_document_pressures(document)
    except (TypeError, ValueError) as exc:
        add("invalid_pressure_channel_configuration", str(exc))
        return result
    if not finite:
        add("non_finite_pressure", "All basis and target pressures must be finite.")
    for channel in channel_configuration.channels:
        value = basis_pressures[channel.channel_id]
        if math.isfinite(float(value)) and not math.isclose(
            float(value), round(float(value), 1), rel_tol=0.0, abs_tol=1e-9
        ):
            add(
                "pressure_precision_exceeded",
                f"Basis pressure for {channel.display_name} must use at most one decimal place.",
            )

    node_ids = [node.node_id.strip() for node in document.nodes]
    if any(not node_id for node_id in node_ids):
        add("missing_node_id", "Every phase requires a stable node ID.")
    if len(node_ids) != len(set(node_ids)):
        add("duplicate_node_id", "Phase node IDs must be unique.")

    by_id = {node.node_id: node for node in document.nodes if node.node_id}
    if not document.entry_node_id:
        add("missing_entry_node", "The workflow requires one entry phase.")
    elif document.entry_node_id not in by_id:
        add("unknown_entry_node", "The entry phase does not exist in the document.")

    indegree = {node_id: 0 for node_id in by_id}
    terminal_ids: list[str] = []
    for node in document.nodes:
        try:
            node_pressures = document.node_target_pressures(node)
        except (TypeError, ValueError) as exc:
            add("invalid_pressure_targets", str(exc), node_id=node.node_id)
            continue
        for channel in channel_configuration.channels:
            value = node_pressures[channel.channel_id]
            if math.isfinite(float(value)) and not math.isclose(
                float(value), round(float(value), 1), rel_tol=0.0, abs_tol=1e-9
            ):
                add(
                    "pressure_precision_exceeded",
                    f"{channel.display_name} pressure must use at most one decimal place.",
                    node_id=node.node_id,
                )
        if node.next_node_id:
            if node.next_node_id not in by_id:
                add(
                    "unknown_next_node",
                    f"Next phase '{node.next_node_id}' does not exist.",
                    node_id=node.node_id,
                )
            else:
                indegree[node.next_node_id] += 1
        else:
            terminal_ids.append(node.node_id)
        try:
            _node_as_sequence_step(document, node)
        except (TypeError, ValueError) as exc:
            add("invalid_phase_semantics", str(exc), node_id=node.node_id)
        if pressure_pair_validator is not None and not runtime_channel_block_reason(
            channel_configuration
        ):
            try:
                accepted = pressure_pair_validator(
                    float(node.target_oil_mbar),
                    float(node.target_water_mbar),
                )
                if accepted is False:
                    raise ValueError("pressure pair was rejected")
            except (TypeError, ValueError, RuntimeError) as exc:
                add("pressure_pair_rejected", str(exc), node_id=node.node_id)

    if pressure_pair_validator is None:
        add(
            "runtime_pressure_limits_not_evaluated",
            "Hardware/run-specific pressure limits are checked again at run admission.",
            severity="warning",
        )
    channel_block_reason = runtime_channel_block_reason(channel_configuration)
    if channel_block_reason:
        add(
            "runtime_channel_adapter_unavailable",
            channel_block_reason,
            severity="warning",
        )
    if len(terminal_ids) != 1:
        add(
            "terminal_count_not_one",
            f"A linear workflow requires exactly one terminal phase; found {len(terminal_ids)}.",
        )
    entry_candidates = [node_id for node_id, count in indegree.items() if count == 0]
    if len(entry_candidates) != 1:
        add(
            "entry_count_not_one",
            f"A linear workflow requires exactly one zero-indegree phase; found {len(entry_candidates)}.",
        )
    elif document.entry_node_id and entry_candidates[0] != document.entry_node_id:
        add(
            "entry_node_mismatch",
            "The declared entry phase does not match the graph entry.",
        )
    for node_id, count in indegree.items():
        if count > 1:
            add(
                "multiple_predecessors",
                "A V1 linear phase cannot have more than one predecessor.",
                node_id=node_id,
            )

    ordered = document.ordered_node_ids()
    result.ordered_node_ids = ordered
    closes_cycle = bool(
        ordered
        and ordered[-1] in by_id
        and by_id[ordered[-1]].next_node_id in set(ordered)
    )
    if closes_cycle or len(ordered) != len(document.nodes):
        add(
            "cycle_or_unreachable_phase",
            "Every phase must be reachable exactly once from the entry phase.",
        )
    if result.valid:
        from .pressure_review import review_pressures
        try:
            review = review_pressures(document)
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
            add("invalid_pressure_review", str(exc))
        else:
            for warning in review["warnings"]:
                add(warning["code"], warning["message"], node_id=warning["node_id"], severity="warning")
    return result


def require_valid_pressure_plan_document(
    document: PressurePlanDocument,
    *,
    pressure_pair_validator: PressurePairValidator | None = None,
) -> PressurePlanValidationResult:
    result = validate_pressure_plan_document(
        document,
        pressure_pair_validator=pressure_pair_validator,
    )
    if not result.valid:
        details = "; ".join(
            f"{issue.code}{f'[{issue.node_id}]' if issue.node_id else ''}: {issue.message}"
            for issue in result.errors
        )
        raise ValueError(f"pressure-plan document is not compilable: {details}")
    return result


__all__ = [
    "PressurePairValidator",
    "PressurePlanValidationIssue",
    "PressurePlanValidationResult",
    "require_valid_pressure_plan_document",
    "validate_pressure_plan_document",
]
