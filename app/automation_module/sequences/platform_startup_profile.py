"""Reusable, operator-configurable platform-startup workflow profile."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .pressure_sequence import (
    ACQUISITION_EVIDENCE_ONLY,
    COMPLETION_FIXED_DURATION,
    COMPLETION_PRESSURE_READY,
    MODE_CUSTOM,
    STEP_PURPOSE_BASIS_WAIT,
    STEP_PURPOSE_CONDITIONING,
    STEP_PURPOSE_TERMINAL_BASIS,
    PressureSequencePlan,
    PressureSequenceStep,
)
from .workflow_execution_contract import (
    TERMINAL_RELEASE_STARTUP_GATE,
    WORKFLOW_CONTRACT_KEY,
    WorkflowExecutionContract,
    canonical_plan_sha256,
)

PROFILE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class PlatformStartupProfile:
    """Configuration only; pressure application remains owned by LiveFlowController."""

    profile_id: str
    display_name: str
    conditioning_oil_mbar: float
    conditioning_water_mbar: float
    conditioning_duration_sec: float
    basis_oil_mbar: float
    basis_water_mbar: float
    basis_wait_sec: float | None
    manual_priming_required: bool = True
    block_sequences_until_ready: bool = True
    terminal_action: str = TERMINAL_RELEASE_STARTUP_GATE
    schema_version: int = PROFILE_SCHEMA_VERSION
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if int(self.schema_version) != PROFILE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported platform-startup profile version: {self.schema_version}"
            )
        if not str(self.profile_id or "").strip():
            raise ValueError("platform-startup profile_id is required")
        for label, value in (
            ("conditioning_oil_mbar", self.conditioning_oil_mbar),
            ("conditioning_water_mbar", self.conditioning_water_mbar),
            ("basis_oil_mbar", self.basis_oil_mbar),
            ("basis_water_mbar", self.basis_water_mbar),
        ):
            if float(value) < 0:
                raise ValueError(f"{label} cannot be negative")
        if float(self.conditioning_duration_sec) <= 0:
            raise ValueError("conditioning_duration_sec must be positive")
        if self.basis_wait_sec is not None and float(self.basis_wait_sec) < 0:
            raise ValueError("basis_wait_sec cannot be negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "profile_id": self.profile_id,
            "display_name": self.display_name,
            "conditioning": {
                "oil_mbar": float(self.conditioning_oil_mbar),
                "water_mbar": float(self.conditioning_water_mbar),
                "duration_sec": float(self.conditioning_duration_sec),
            },
            "basis": {
                "oil_mbar": float(self.basis_oil_mbar),
                "water_mbar": float(self.basis_water_mbar),
                "wait_sec": (
                    None if self.basis_wait_sec is None else float(self.basis_wait_sec)
                ),
            },
            "manual_priming_required": bool(self.manual_priming_required),
            "block_sequences_until_ready": bool(self.block_sequences_until_ready),
            "terminal_action": self.terminal_action,
            "metadata": dict(self.metadata or {}),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> PlatformStartupProfile:
        source = dict(value or {})
        conditioning = dict(source.get("conditioning") or {})
        basis = dict(source.get("basis") or {})
        basis_wait = basis.get("wait_sec")
        return cls(
            schema_version=int(source.get("schema_version", PROFILE_SCHEMA_VERSION)),
            profile_id=str(source.get("profile_id") or ""),
            display_name=str(source.get("display_name") or source.get("profile_id") or ""),
            conditioning_oil_mbar=float(conditioning.get("oil_mbar", 0.0)),
            conditioning_water_mbar=float(conditioning.get("water_mbar", 0.0)),
            conditioning_duration_sec=float(conditioning.get("duration_sec", 0.0)),
            basis_oil_mbar=float(basis.get("oil_mbar", 0.0)),
            basis_water_mbar=float(basis.get("water_mbar", 0.0)),
            basis_wait_sec=None if basis_wait is None else float(basis_wait),
            manual_priming_required=bool(source.get("manual_priming_required", True)),
            block_sequences_until_ready=bool(
                source.get("block_sequences_until_ready", True)
            ),
            terminal_action=str(
                source.get("terminal_action") or TERMINAL_RELEASE_STARTUP_GATE
            ),
            metadata=dict(source.get("metadata") or {}),
        )

    @classmethod
    def load_json(cls, path: str | Path) -> PlatformStartupProfile:
        return cls.from_mapping(json.loads(Path(path).read_text(encoding="utf-8")))

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target


def profile_sha256(profile: PlatformStartupProfile) -> str:
    encoded = json.dumps(
        profile.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_platform_startup_profile(
    system_default: PlatformStartupProfile,
    *,
    selected_profile: PlatformStartupProfile | None = None,
    runtime_overrides: Mapping[str, Any] | None = None,
) -> tuple[PlatformStartupProfile, dict[str, str]]:
    """Resolve values using runtime input > selected profile > system default."""

    profile = selected_profile or system_default
    source = "selected_profile" if selected_profile is not None else "system_default"
    fields = {
        name: source
        for name in (
            "conditioning_oil_mbar",
            "conditioning_water_mbar",
            "conditioning_duration_sec",
            "basis_oil_mbar",
            "basis_water_mbar",
            "basis_wait_sec",
            "manual_priming_required",
            "block_sequences_until_ready",
            "terminal_action",
        )
    }
    overrides = {
        key: value
        for key, value in dict(runtime_overrides or {}).items()
        if value is not None and key in fields
    }
    if overrides:
        profile = replace(profile, **overrides)
        for key in overrides:
            fields[key] = "runtime_override"
    return profile, fields


def build_platform_startup_plan(
    profile: PlatformStartupProfile,
    *,
    effective_value_sources: Mapping[str, str] | None = None,
) -> PressureSequencePlan:
    """Build the generic startup gate as ordinary evidence-only pressure steps."""

    if profile.basis_wait_sec is None:
        raise ValueError(
            "basis_wait_sec is not configured; provide a run value or a validated profile"
        )
    contract = WorkflowExecutionContract(
        workflow_kind="platform_startup",
        profile_id=profile.profile_id,
        evidence_namespace="platform_initialization/startup",
        claim_boundary="standardized_platform_startup_not_scientific_steady_state",
        restart_anchor_purpose=STEP_PURPOSE_CONDITIONING,
        terminal_action=profile.terminal_action,
        manual_priming_required=profile.manual_priming_required,
        campaign_eligible=False,
    )
    common = {
        "workflow_kind": "platform_startup",
        "profile_id": profile.profile_id,
        "cycle_id": "platform_startup_cycle_01",
        "scientific_steady_state_claim": False,
    }
    plan = PressureSequencePlan(
        plan_id=f"platform_startup_{profile.profile_id}",
        basis_oil_mbar=float(profile.basis_oil_mbar),
        basis_water_mbar=float(profile.basis_water_mbar),
        schema_version=3,
        auto_advance_enabled=True,
        metadata={
            "builder_mode": MODE_CUSTOM,
            "template_kind": "platform_startup_profile_instance",
            "profile_snapshot": profile.to_dict(),
            "source_profile_sha256": profile_sha256(profile),
            "effective_value_sources": dict(effective_value_sources or {}),
            "platform_ready": False,
            "manual_priming_confirmed": not profile.manual_priming_required,
            "block_sequences_until_ready": bool(profile.block_sequences_until_ready),
            WORKFLOW_CONTRACT_KEY: contract.to_dict(),
        },
    )
    plan.steps.extend(
        [
            PressureSequenceStep(
                step_id="platform_startup_conditioning",
                mode=MODE_CUSTOM,
                target_oil_mbar=profile.conditioning_oil_mbar,
                target_water_mbar=profile.conditioning_water_mbar,
                basis_oil_mbar=profile.basis_oil_mbar,
                basis_water_mbar=profile.basis_water_mbar,
                locked_group=True,
                group_id="platform_startup",
                requires_operator_confirmation=False,
                completion_policy=COMPLETION_FIXED_DURATION,
                condition_duration_sec=profile.conditioning_duration_sec,
                step_purpose=STEP_PURPOSE_CONDITIONING,
                acquisition_policy=ACQUISITION_EVIDENCE_ONLY,
                metadata=dict(common),
            ),
            PressureSequenceStep(
                step_id="platform_startup_basis_wait",
                mode=MODE_CUSTOM,
                target_oil_mbar=profile.basis_oil_mbar,
                target_water_mbar=profile.basis_water_mbar,
                basis_oil_mbar=profile.basis_oil_mbar,
                basis_water_mbar=profile.basis_water_mbar,
                locked_group=True,
                group_id="platform_startup",
                requires_operator_confirmation=False,
                completion_policy=(
                    COMPLETION_PRESSURE_READY
                    if float(profile.basis_wait_sec) == 0.0
                    else COMPLETION_FIXED_DURATION
                ),
                condition_duration_sec=(
                    None
                    if float(profile.basis_wait_sec) == 0.0
                    else float(profile.basis_wait_sec)
                ),
                step_purpose=STEP_PURPOSE_BASIS_WAIT,
                acquisition_policy=ACQUISITION_EVIDENCE_ONLY,
                metadata=dict(common),
            ),
            PressureSequenceStep(
                step_id="platform_startup_terminal_basis",
                mode=MODE_CUSTOM,
                target_oil_mbar=profile.basis_oil_mbar,
                target_water_mbar=profile.basis_water_mbar,
                basis_oil_mbar=profile.basis_oil_mbar,
                basis_water_mbar=profile.basis_water_mbar,
                locked_group=True,
                group_id="platform_startup",
                requires_operator_confirmation=False,
                completion_policy=COMPLETION_PRESSURE_READY,
                step_purpose=STEP_PURPOSE_TERMINAL_BASIS,
                acquisition_policy=ACQUISITION_EVIDENCE_ONLY,
                metadata={**common, "terminal_action": profile.terminal_action},
            ),
        ]
    )
    plan.metadata["canonical_plan_sha256"] = canonical_plan_sha256(plan)
    return plan
