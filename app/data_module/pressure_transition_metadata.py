# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict

from contracts_module.pressure_sequence_contract import (
    PressureSequencePlanView,
    PressureSequenceStepView,
)


SCHEMA_VERSION = 1
KEY_TIME_FIELDS = (
    "activated_at",
    "confirmed_at",
    "pressure_applied_at",
    "done_at",
    "interrupted_at",
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _fmt_pressure(value: float) -> str:
    as_float = float(value)
    if as_float.is_integer():
        return str(int(as_float))
    return f"{as_float:.3f}".rstrip("0").rstrip(".")


def transition_label_for_step(step: PressureSequenceStepView) -> str:
    return (
        f"O {_fmt_pressure(step.basis_oil_mbar)}->{_fmt_pressure(step.target_oil_mbar)} | "
        f"W {_fmt_pressure(step.basis_water_mbar)}->{_fmt_pressure(step.target_water_mbar)}"
    )


def build_step_metadata(step: PressureSequenceStepView) -> Dict[str, Any]:
    """
    Build one writer-facing transition record from one planned pressure step.

    The raw step metadata is retained, while key timestamps are also lifted into
    a stable field so later writer/QC code does not need to parse audit JSONL.
    """
    raw_metadata = dict(step.metadata or {})
    key_times = {
        field: raw_metadata[field]
        for field in KEY_TIME_FIELDS
        if raw_metadata.get(field)
    }
    return {
        "step_id": step.step_id,
        "mode": step.mode,
        "status": step.status,
        "outcome_code": raw_metadata.get("outcome_code", ""),
        "reason_code": raw_metadata.get("reason_code", ""),
        "reason_label": raw_metadata.get("reason_label", ""),
        "action_code": raw_metadata.get("action_code", ""),
        "operator_note": raw_metadata.get("operator_note", ""),
        "basis_oil_mbar": float(step.basis_oil_mbar),
        "basis_water_mbar": float(step.basis_water_mbar),
        "target_oil_mbar": float(step.target_oil_mbar),
        "target_water_mbar": float(step.target_water_mbar),
        "transition_label": transition_label_for_step(step),
        "group_id": step.group_id,
        "locked_group": bool(step.locked_group),
        "requires_operator_confirmation": bool(step.requires_operator_confirmation),
        "regime_code": step.regime_code,
        "note": step.note,
        "created_at": step.created_at,
        "key_times": key_times,
        "metadata": raw_metadata,
    }


def build_pressure_transition_metadata(plan: PressureSequencePlanView) -> Dict[str, Any]:
    """
    Build the run-local pressure-transition metadata snapshot.

    This is intentionally a sidecar bridge, not the final dataset index schema.
    It summarizes the current run plan and key execution timestamps after each
    plan refresh, leaving full event history in pressure_sequence_audit.jsonl.
    """
    plan_metadata = dict(plan.metadata or {})
    steps = [build_step_metadata(step) for step in plan.steps]
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_id": plan.plan_id,
        "plan_schema_version": int(plan.schema_version),
        "created_at": plan.created_at,
        "generated_at": _now_iso(),
        "source": plan_metadata.get("source", ""),
        "template_name": plan_metadata.get("template_name", ""),
        "source_template_path": plan_metadata.get("source_template_path", ""),
        "basis_oil_mbar": float(plan.basis_oil_mbar),
        "basis_water_mbar": float(plan.basis_water_mbar),
        "step_count": len(steps),
        "plan_metadata": plan_metadata,
        "steps": steps,
    }


def write_pressure_transition_metadata(
    plan: PressureSequencePlanView,
    path: str | Path,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = json.dumps(
        build_pressure_transition_metadata(plan),
        ensure_ascii=False,
        indent=2,
    )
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
