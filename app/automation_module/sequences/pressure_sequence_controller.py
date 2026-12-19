# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import os
import time
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .pressure_sequence import (
    ACTION_EMERGENCY_STOP_BY_X,
    ACTION_INTERRUPT_BY_PUMP_DISCONNECT,
    ACTION_MARK_BAD_BY_X,
    BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW,
    COMPLETION_STEADY_STATE,
    INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP,
    INTERRUPT_REASON_PUMP_DISCONNECT,
    MODE_CUSTOM,
    MODE_STARTUP,
    MODE_STEP,
    OUTCOME_INTERRUPTED,
    OUTCOME_OPERATOR_EARLY_FINALIZED,
    REGIME_NO_DROP_SUSPECTED_BACKFLOW,
    STATUS_ACTIVE,
    STATUS_DONE,
    STATUS_EXCLUDED,
    STATUS_INTERRUPTED,
    STATUS_PENDING,
    STATUS_TERMINATED,
    STATUS_OPERATOR_FINALIZED,
    PressureSequencePlan,
    PressureSequenceStep,
    clone_plan_as_template,
    clone_step_for_template,
    clone_template_for_run,
    create_empty_plan,
    mark_step_excluded,
    normalize_bad_point_record,
    normalize_completion_policy,
    normalize_condition_duration,
    validate_step_semantics,
)
from .pressure_sequence_audit import PressureSequenceAuditLogger
from .pressure_channel_configuration import (
    channel_configuration_from_metadata,
    runtime_channel_block_reason,
    basis_pressures_from_metadata,
)
from .platform_startup_profile import (
    PlatformStartupProfile,
    build_platform_startup_plan,
)
from .workflow_execution_contract import (
    TERMINAL_RETURN_MANUAL_READY,
    canonical_plan_sha256,
    contract_from_metadata,
)
from .pressure_sequence_run_store import (
    archive_legacy_root_files,
    create_run_paths,
    list_saved_runs,
    quarantine_corrupt_plan,
    write_current_run_pointer,
)
from data_module.pressure_transition_metadata import write_pressure_transition_metadata
from .closed_hysteresis_step import (
    BOUNDARY_BACKFLOW_SUSPECTED,
    BOUNDARY_NO_DROP_CONFIRMED,
    SEGMENT_ASCEND_CLOSURE,
    SEGMENT_DESCEND_BOUNDARY,
    SEGMENT_DESCEND_RETURN,
    STEP_SEQUENCE_MODE,
    BoundaryObservation,
    ClosedHysteresisStepSpec,
    group_steps,
    make_closed_hysteresis_step,
    next_descending_target,
    realize_closed_return_targets,
    stepped_target_from_step,
)


class PressureSequenceController:
    """
    Initial execution layer for pressure sequences.

    Maintains only the plan, queue state, and audit log; it does not operate the pump directly or
    advance recording automatically.
    This allows later steady-state/backflow detector upgrades to replace the decision layer without
    changing the underlying recording format.
    """

    def __init__(
        self,
        plan: PressureSequencePlan,
        audit_logger: Optional[PressureSequenceAuditLogger] = None,
        plan_path: Optional[str | Path] = None,
        transition_metadata_path: Optional[str | Path] = None,
        template_open_status: Optional[Dict[str, Any]] = None,
        output_dir: Optional[str | Path] = None,
        run_id: str = "",
        compatibility_plan_path: Optional[str | Path] = None,
        compatibility_transition_metadata_path: Optional[str | Path] = None,
    ):
        self.plan = plan
        self.audit_logger = audit_logger
        self.plan_path = Path(plan_path) if plan_path is not None else None
        self.transition_metadata_path = (
            Path(transition_metadata_path) if transition_metadata_path is not None else None
        )
        self.active = False
        self.terminated = False
        self.current_step_id: Optional[str] = None
        self.template_open_status: Dict[str, Any] = dict(template_open_status or {})
        self.output_dir = Path(output_dir) if output_dir is not None else None
        self.run_id = str(run_id or plan.metadata.get("run_id") or "")
        self.compatibility_plan_path = (
            Path(compatibility_plan_path) if compatibility_plan_path is not None else None
        )
        self.compatibility_transition_metadata_path = (
            Path(compatibility_transition_metadata_path)
            if compatibility_transition_metadata_path is not None
            else None
        )
        self._transition_metadata_dirty = False
        self.last_preview_block_reason = ""
        self.study_audit_logger: Optional[PressureSequenceAuditLogger] = None
        self.study_manifest_path: Optional[Path] = None
        self.study_step_summary_path: Optional[Path] = None
        self._sequence_started_monotonic: Optional[float] = None
        # Process-local authorization only. Persisted restart metadata must never
        # make a newly constructed controller eligible for implicit resume.
        self._in_process_restart_staged = False

    @classmethod
    def create_for_output_dir(
        cls,
        output_dir: str | Path,
        *,
        basis_oil_mbar: float = 0.0,
        basis_water_mbar: float = 0.0,
        template_path: Optional[str | Path] = None,
        start_new_run: bool = False,
        resume_run_id: Optional[str] = None,
    ) -> "PressureSequenceController":
        output = Path(output_dir)
        compatibility_plan_path = output / "pressure_sequence_plan.json"
        compatibility_transition_metadata_path = output / "pressure_transition_metadata.json"
        run_id = ""
        paths = None
        if start_new_run or resume_run_id:
            if start_new_run:
                archive_legacy_root_files(output)
            if resume_run_id:
                requested_plan = (
                    output
                    / "pressure_sequence_runs"
                    / str(resume_run_id)
                    / "pressure_sequence_plan.json"
                )
                if not requested_plan.is_file():
                    raise FileNotFoundError(
                        f"pressure-sequence run has no plan: {resume_run_id}"
                    )
            paths = create_run_paths(output, resume_run_id)
            run_id = paths.run_id
            plan_path = paths.plan_path
            audit_path = paths.audit_path
            transition_metadata_path = paths.transition_metadata_path
        else:
            plan_path = compatibility_plan_path
            audit_path = output / "pressure_sequence_audit.jsonl"
            transition_metadata_path = compatibility_transition_metadata_path
        template_open_status: Dict[str, Any] = {"status": "not_requested", "message": ""}
        if plan_path.exists():
            plan = PressureSequencePlan.load_json(plan_path)
            if template_path:
                if not plan.steps:
                    template = PressureSequencePlan.load_json(template_path)
                    plan = clone_template_for_run(template, template_path=template_path)
                    plan.save_json(plan_path)
                    template_open_status = {
                        "status": "loaded",
                        "message": "template loaded into empty run plan",
                        "template_path": str(template_path),
                    }
                else:
                    template_open_status = {
                        "status": "rejected_non_empty_plan",
                        "message": "template path ignored because current run plan already has steps",
                        "template_path": str(template_path),
                    }
        elif template_path:
            template = PressureSequencePlan.load_json(template_path)
            plan = clone_template_for_run(template, template_path=template_path)
            plan.save_json(plan_path)
            template_open_status = {
                "status": "loaded",
                "message": "template loaded into new run plan",
                "template_path": str(template_path),
            }
        else:
            plan = create_empty_plan(
                basis_oil_mbar=basis_oil_mbar,
                basis_water_mbar=basis_water_mbar,
                metadata={
                    "source": "live_sequence_minimal_prototype",
                    "run_id": run_id,
                    "run_storage": "run_scoped" if run_id else "legacy_root_compatibility",
                },
            )
            plan.save_json(plan_path)
        if run_id:
            if paths is None:
                raise RuntimeError("run-scoped pressure-sequence paths were not initialized")
            plan.metadata["run_id"] = run_id
            plan.metadata["run_storage"] = "run_scoped"
            plan.save_json(plan_path)
            plan.save_json(compatibility_plan_path)
            write_current_run_pointer(output, paths)
        logger = PressureSequenceAuditLogger(audit_path, plan_id=plan.plan_id)
        logger.append(
            "plan_loaded",
            payload={
                "plan_path": str(plan_path),
                "template_path": str(template_path) if template_path else "",
                "template_open_status": template_open_status.get("status", ""),
                "template_open_message": template_open_status.get("message", ""),
            },
        )
        controller = cls(
            plan=plan,
            audit_logger=logger,
            plan_path=plan_path,
            transition_metadata_path=transition_metadata_path,
            template_open_status=template_open_status,
            output_dir=output,
            run_id=run_id,
            compatibility_plan_path=compatibility_plan_path if run_id else None,
            compatibility_transition_metadata_path=(
                compatibility_transition_metadata_path if run_id else None
            ),
        )
        controller._interrupt_stale_active_steps_after_restart()
        controller.plan.auto_advance_enabled = False
        controller.plan.metadata.pop("automatic_liquid_path", None)
        controller.plan.metadata["manual_priming_confirmed"] = False
        controller.plan.metadata["run_authorization_reset_reason"] = "new_live_session"
        controller._persist_plan()
        controller._persist_transition_metadata()
        return controller

    @staticmethod
    def saved_runs(output_dir: str | Path) -> List[Dict[str, object]]:
        return list_saved_runs(output_dir)

    @staticmethod
    def quarantine_plan(path: str | Path) -> Path:
        return quarantine_corrupt_plan(path)

    def _interrupt_stale_active_steps_after_restart(self) -> None:
        """Never trust an old process's applied-pressure state after restart."""
        stale_steps = [step for step in self.plan.steps if step.status == STATUS_ACTIVE]
        interrupted_at = _now_iso()
        for step in stale_steps:
            finalize_state = str(step.metadata.get("operator_finalize_state") or "")
            recovery_reason = (
                "OPERATOR_FINALIZE_RECONCILIATION_REQUIRED"
                if finalize_state in {"prepared", "dataset_committed"}
                else "PROCESS_RESTART_RECOVERY_REQUIRED"
            )
            step.status = STATUS_INTERRUPTED
            step.metadata.update(
                {
                    "interrupted_at": interrupted_at,
                    "outcome_code": OUTCOME_INTERRUPTED,
                    "reason_code": recovery_reason,
                    "reason_label": (
                        "Operator-finalize transaction requires dataset/plan reconciliation"
                        if finalize_state
                        else "Previous process ended with an active pressure step"
                    ),
                    "action_code": "REVIEW_REQUIRED_AFTER_PROCESS_RESTART",
                    "operator_note": "",
                    "outcome_marked_at": interrupted_at,
                }
            )
            self._audit(
                "stale_active_step_interrupted_after_restart",
                step_id=step.step_id,
                payload={
                    "reason_code": recovery_reason,
                    "previous_pressure_applied": bool(
                        step.metadata.get("pressure_applied")
                    ),
                    "operator_finalize_state": finalize_state,
                },
            )
            self._interrupt_closed_hysteresis_group(
                step,
                recovery_reason,
                persist=False,
            )
            pause = self.plan.metadata.get('operator_pause') or {}
            if not (pause.get('step_id') == step.step_id and pause.get('phase') in {'requested', 'closing'}):
                self._stage_study_restart(step, recovery_reason)

        terminal_group_states = {
            "completed",
            "interrupted",
            "initiation_not_reproduced",
            "closure_not_restored",
            "closure_failed",
            "boundary_not_observed",
        }
        for group_id, group in list(self._closed_hysteresis_groups().items()):
            previous_group_status = str(group.get("status") or "")
            if previous_group_status in terminal_group_states:
                continue
            members = group_steps(self.plan.steps, group_id)
            progressed = [
                step
                for step in members
                if step.status not in {STATUS_PENDING, STATUS_EXCLUDED, STATUS_TERMINATED}
            ]
            if not progressed:
                continue
            anchor = progressed[-1]
            self._interrupt_closed_hysteresis_group(
                anchor,
                "PROCESS_RESTART_MIDGROUP_RESTART_REQUIRED",
                persist=False,
            )
            self._audit(
                "incomplete_closed_hysteresis_group_interrupted_after_restart",
                step_id=anchor.step_id,
                payload={
                    "group_id": group_id,
                    "previous_group_status": previous_group_status,
                    "progressed_step_count": len(progressed),
                    "restart_policy": "new_group_from_initiation_required",
                },
            )
        if stale_steps or any(
            str(group.get("status") or "") == "interrupted"
            and str(group.get("terminal_reason") or "")
            == "PROCESS_RESTART_MIDGROUP_RESTART_REQUIRED"
            for group in self._closed_hysteresis_groups().values()
        ):
            self._persist_plan()
            for step in stale_steps:
                self._append_study_step_summary_best_effort(step)

    def save_plan(self, path: str | Path) -> None:
        self.plan.save_json(path)

    def export_template(self, path: str | Path, *, template_name: str = "") -> Path:
        """Save a reusable, runtime-clean template copy of the current plan."""
        template = clone_plan_as_template(self.plan, template_name=template_name or None)
        target = template.save_json(path)
        self._audit(
            "template_exported",
            payload={"template_path": str(target), "template_name": str(template_name or "")},
        )
        return target

    def template_load_block_reason(self) -> str:
        if (
            self.active or self.terminated or self.current_step_id is not None
            or self.plan.metadata.get("execution_started_at")
            or any(step.status not in {STATUS_PENDING, STATUS_EXCLUDED} for step in self.plan.steps)
        ):
            return "This run has started; end Live and prepare a new run to load another template"
        return ""

    def load_template_plan(self, path: str | Path, *, reset_runtime_state: bool = True) -> Dict[str, Any]:
        """
        Load or replace a template only before this run has started.

        `reset_runtime_state` is kept explicit because inheriting active/done
        pressure state from old runs would be unsafe for operator-led execution.
        """
        if not reset_runtime_state:
            raise ValueError("pressure sequence templates must reset runtime state")
        block_reason = self.template_load_block_reason()
        if block_reason:
            result = {
                "loaded": False,
                "status": "rejected_started_run",
                "message": block_reason,
                "template_path": str(path),
                "step_count": len(self.plan.steps),
            }
            self.template_open_status = dict(result)
            self._audit("template_load_rejected", payload=result)
            return result
        template = PressureSequencePlan.load_json(path)
        previous_plan = self.plan
        previous_active = self.active
        previous_terminated = self.terminated
        previous_current_step_id = self.current_step_id
        previous_template_open_status = dict(self.template_open_status)
        previous_audit_plan_id = (
            self.audit_logger.plan_id if self.audit_logger is not None else None
        )
        self.plan = clone_template_for_run(template, template_path=path)
        for key in ("run_id", "run_storage", "pressure_trace_reference", "pressure_trace_reference_scope"):
            if key in previous_plan.metadata:
                self.plan.metadata[key] = previous_plan.metadata[key]
        if self.run_id:
            self.plan.metadata["run_id"] = self.run_id
        self.plan.metadata["basis_confirmation_required"] = True
        self.plan.metadata["basis_confirmed"] = False
        self.plan.metadata.pop("basis_confirmed_at", None)
        self.active = False
        self.terminated = False
        self.current_step_id = None
        if self.audit_logger is not None:
            self.audit_logger.plan_id = self.plan.plan_id
        result = {
            "loaded": True,
            "status": "loaded",
            "message": "template loaded; confirm the new plan before execution",
            "previous_plan_id": previous_plan.plan_id,
            "template_path": str(path),
            "step_count": len(self.plan.steps),
        }
        self.template_open_status = dict(result)
        warnings: List[str] = []
        try:
            self._audit("template_load_requested", payload=result)
            self._persist_plan(post_commit_warnings=warnings)
        except Exception:
            self.plan = previous_plan
            self.active = previous_active
            self.terminated = previous_terminated
            self.current_step_id = previous_current_step_id
            self.template_open_status = previous_template_open_status
            if self.audit_logger is not None:
                self.audit_logger.plan_id = str(
                    previous_audit_plan_id or previous_plan.plan_id
                )
            raise
        # The authoritative plan has committed. A failed derived copy or audit
        # cannot turn that successful commit into a rollback of memory alone.
        try:
            self._audit("template_loaded", payload={**result, "warnings": list(warnings)})
        except Exception as exc:
            warnings.append(f"template audit failed: {type(exc).__name__}: {exc}")
        if warnings:
            result["status"] = "loaded_with_warning"
            result["warning"] = "; ".join(warnings)
            result["message"] += "; WARNING: " + result["warning"]
        self.template_open_status = dict(result)
        return result

    def start(self, *, context: Optional[Dict[str, Any]] = None) -> bool:
        if self.terminated:
            return False
        block_reason = self.startup_execution_block_reason()
        if block_reason:
            self.last_preview_block_reason = block_reason
            return False
        snapshot = self._capture_mutation_state()
        try:
            execution_already_started = bool(
                str(self.plan.metadata.get("execution_started_at") or "").strip()
            )
            is_active_continuation = bool(
                execution_already_started and self.active
            )
            is_in_process_restart = bool(
                execution_already_started
                and not self.active
                and self._in_process_restart_staged
            )
            if (
                execution_already_started
                and not is_active_continuation
                and not is_in_process_restart
            ):
                self.last_preview_block_reason = (
                    "inactive workflow requires explicit run resume"
                )
                return False
            if not is_active_continuation and not is_in_process_restart:
                self._prepare_workflow_evidence(context or {})
            self.active = True
            if not execution_already_started:
                self._sequence_started_monotonic = time.monotonic()
                self.plan.metadata.update(
                    {
                        "execution_started_at": _now_iso(),
                        "execution_clock_domain": "monotonic",
                    }
                )
            if self.current_step_id is None:
                self._activate_next_step()
            if is_in_process_restart:
                event = "sequence_restarted_after_interruption"
            elif is_active_continuation:
                event = "sequence_continued"
            else:
                event = "sequence_started"
            self._in_process_restart_staged = False
            self._audit(
                event,
                payload=dict(context or {}),
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return True

    def prepare_preview(self, *, context: Optional[Dict[str, Any]] = None) -> bool:
        """Audit an operator preview without activating or mutating any step."""
        if self.terminated:
            return False
        block_reason = self.startup_execution_block_reason()
        if block_reason:
            self.last_preview_block_reason = block_reason
            self._audit(
                "sequence_preview_blocked",
                payload={"reason": block_reason, **dict(context or {})},
            )
            return False
        self.last_preview_block_reason = ""
        self._audit("sequence_preview_opened", payload=dict(context or {}))
        return True

    def startup_execution_block_reason(self, *, pending_automatic_liquid: bool = False) -> str:
        """Return a truthful reason when basis-dependent rows are not ready."""

        if self.plan.metadata.get('liquid_path_template'):
            return 'This is a liquid-path preparation template. Select it in Automatic liquid path, alongside a separate production template.'

        if self.plan.metadata.get("completed_at"):
            return "pressure sequence is already completed; start a new run"
        if (
            self.plan.metadata.get("execution_started_at")
            and not self.active
            and not self._in_process_restart_staged
        ):
            return "inactive workflow requires explicit run resume"
        automatic_handoff = (self.automatic_liquid_path_ready()
                             and self.plan.metadata['automatic_liquid_path'].get('handoff_readback_verified') is True)
        if self.plan.metadata.get('queue_first_start_interrupted'):
            return 'Initialization was interrupted; preserve the attempt and review a new real startup, not a point retake'
        if (self.plan.metadata.get('requires_automatic_startup_initialization')
                and not self._in_process_restart_staged
                and not pending_automatic_liquid and not automatic_handoff):
            return 'This queue requires its own automatic initialization before startup_sequence'
        if (
            self.plan.metadata.get("basis_confirmation_required") is True
            and self.plan.metadata.get("basis_confirmed") is not True
            and not pending_automatic_liquid
            and not automatic_handoff
        ):
            return 'The loaded sequence requires run-basis confirmation'

        try:
            channel_reason = runtime_channel_block_reason(
                channel_configuration_from_metadata(self.plan.metadata)
            )
        except (TypeError, ValueError) as exc:
            return f"invalid pressure-channel configuration: {exc}"
        if channel_reason:
            return channel_reason

        contract = contract_from_metadata(self.plan.metadata)
        if contract is not None:
            if (
                contract.manual_priming_required
                and self.plan.metadata.get("manual_priming_confirmed") is not True
                and not self.automatic_liquid_path_ready()
                and not pending_automatic_liquid
            ):
                return 'Confirm liquid-path establishment before platform preconditioning pressure can be applied'
            if contract.terminal_action == TERMINAL_RETURN_MANUAL_READY:
                active_rows = [
                    step for step in self.plan.steps if step.is_active_queue_item()
                ]
                terminal_positions = [
                    index
                    for index, step in enumerate(active_rows)
                    if step.step_purpose == "terminal_basis"
                ]
                invalid_terminal = any(
                    index != len(active_rows) - 1 and not (
                        self.plan.metadata.get('template_queue')
                        and active_rows[index].metadata.get('queue_entry_end')
                        and ((active_rows[index + 1].metadata.get('queue_handoff') == 'manual'
                              and active_rows[index + 1].requires_operator_confirmation)
                             or (active_rows[index].metadata.get('queue_endpoint_continuation_confirmed') is True
                                 and active_rows[index].metadata.get('terminal_action') == 'continue_plan'
                                 and active_rows[index + 1].metadata.get('queue_handoff') == 'continuous')))
                    for index in terminal_positions)
                if invalid_terminal:
                    return 'Plan rejected: executable pressure rows follow the return_manual_ready endpoint'

        if self.plan.metadata.get("study_cycle_restart_required") is True:
            contract = contract_from_metadata(self.plan.metadata)
            anchor = contract.restart_anchor_purpose if contract is not None else "declared"
            return f"interrupted workflow cycle must restart from its {anchor} boundary"

        has_startup_rows = any(
            step.mode == MODE_STARTUP and step.is_active_queue_item()
            for step in self.plan.steps
        )
        if not has_startup_rows:
            has_step_rows = any(
                step.mode == MODE_STEP
                and (step.metadata or {}).get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
                and step.is_active_queue_item()
                for step in self.plan.steps
            )
            if not has_step_rows:
                return ""
            if str(self.plan.metadata.get("builder_mode") or "") != MODE_STEP:
                return 'Closed-loop hysteresis mode has not been confirmed'
            if not self._closed_hysteresis_groups():
                return 'Closed-loop hysteresis group has no executable definition'
        elif str(self.plan.metadata.get("builder_mode") or "") != MODE_STARTUP:
            return 'Startup sequence mode has not been confirmed'
        if self.plan.metadata.get("basis_confirmed") is not True and not pending_automatic_liquid and not automatic_handoff:
            return 'The operator has not confirmed the basis for this run'
        if self.plan.metadata.get("basis_hold_pending") is True:
            return 'The previous startup point is awaiting run-basis confirmation'
        return ""

    def invalidate_manual_priming(self) -> None:
        """Preparation pressure changes invalidate the operator's liquid-path confirmation."""
        self.plan.metadata.pop("automatic_liquid_path", None)
        self.plan.metadata["manual_priming_confirmed"] = False
        self.plan.metadata["manual_priming_confirmed_at"] = ""
        self._persist_plan()

    def automatic_liquid_path_ready(self) -> bool:
        evidence = self.plan.metadata.get('automatic_liquid_path') or {}
        return bool(evidence.get('status') == 'completed' and evidence.get('chain_id')
                    and evidence.get('chain_id') == getattr(self, '_automatic_liquid_chain_id', None)
                    and evidence.get('run_id') == self.plan.metadata.get('run_id')
                    and evidence.get('production_plan_id') == self.plan.plan_id)

    def record_automatic_liquid_path(self, evidence: Dict[str, Any]) -> None:
        if self.active or self.terminated or not evidence.get('chain_id') or evidence.get('status') != 'completed':
            raise ValueError('A completed liquid-path execution is required before production')
        self.plan.metadata['automatic_liquid_path'] = dict(
            evidence, run_id=self.plan.metadata.get('run_id'), production_plan_id=self.plan.plan_id)
        if evidence.get('basis_readback_verified') is True:
            self.plan.metadata.update(basis_confirmed=True, basis_confirmed_at=_now_iso(),
                                      basis_policy='joint_template_authorization_verified_after_liquid_path')
        self._audit('automatic_liquid_path_completed', payload=self.plan.metadata['automatic_liquid_path'])
        self._persist_plan()
        self._automatic_liquid_chain_id = str(evidence['chain_id'])

    def confirm_manual_priming(
        self,
        *,
        note: str = "",
        confirmation_source: str = "operator",
    ) -> Dict[str, Any]:
        """Persist the human liquid-path confirmation independently of plan start."""

        contract = contract_from_metadata(self.plan.metadata)
        if contract is None or not contract.manual_priming_required:
            raise ValueError("current plan does not require manual priming confirmation")
        if self.active or self.terminated:
            raise ValueError("manual priming must be confirmed before AUTO starts")
        snapshot = self._capture_mutation_state()
        confirmed_at = _now_iso()
        self.plan.metadata.update(
            {
                "manual_priming_confirmed": True,
                "manual_priming_confirmed_at": confirmed_at,
                "manual_priming_confirmation_source": str(
                    confirmation_source or "operator"
                ),
                "manual_priming_operator_note": str(note or ""),
            }
        )
        try:
            self._audit(
                "manual_priming_completed",
                payload={
                    "confirmed_at": confirmed_at,
                    "confirmation_source": str(confirmation_source or "operator"),
                    "operator_note": str(note or ""),
                    "profile_id": contract.profile_id,
                },
            )
            self._persist_plan(refresh_transition=False)
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return {
            "confirmed": True,
            "confirmed_at": confirmed_at,
            "profile_id": contract.profile_id,
        }

    def apply_platform_startup_profile(
        self,
        profile_payload: Dict[str, Any],
        *,
        effective_value_sources: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Replace only an empty inactive run with a validated profile instance."""

        if self.active or self.current_step_id is not None:
            raise ValueError("cannot replace a pressure plan while AUTO is active")
        if self.plan.steps:
            raise ValueError("platform startup profile can only be applied to an empty plan")
        profile = PlatformStartupProfile.from_mapping(profile_payload)
        built = build_platform_startup_plan(
            profile,
            effective_value_sources=effective_value_sources,
        )
        preserved = {
            key: self.plan.metadata[key]
            for key in ("run_id", "run_storage")
            if key in self.plan.metadata
        }
        built.metadata.update(preserved)
        previous = self.plan
        previous_plan_id = self.audit_logger.plan_id if self.audit_logger else ""
        self.plan = built
        if self.audit_logger is not None:
            self.audit_logger.plan_id = built.plan_id
        try:
            self._audit(
                "platform_startup_profile_applied",
                payload={
                    "profile_id": profile.profile_id,
                    "profile_snapshot": profile.to_dict(),
                    "effective_value_sources": dict(effective_value_sources or {}),
                },
            )
            self._persist_plan()
        except Exception:
            self.plan = previous
            if self.audit_logger is not None:
                self.audit_logger.plan_id = str(previous_plan_id or previous.plan_id)
            raise
        return {
            "applied": True,
            "profile_id": profile.profile_id,
            "step_count": len(self.plan.steps),
            "manual_priming_required": profile.manual_priming_required,
        }

    def commit_editor_mutation(
        self,
        event: str,
        step_id: Optional[str],
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Narrow persistence port used by the independent editor service."""
        reason = self.template_load_block_reason()
        if reason:
            raise ValueError(reason)
        previous_metadata = deepcopy(self.plan.metadata)
        previous_auto = self.plan.auto_advance_enabled
        for key in (
            "basis_confirmed", "basis_confirmed_at", "manual_priming_confirmed",
            "manual_priming_confirmed_at", "manual_priming_confirmation_source",
            "manual_priming_operator_note", "automatic_liquid_path", "platform_ready", "platform_ready_at",
            "platform_ready_step_id",
        ):
            self.plan.metadata.pop(key, None)
        self.plan.metadata["basis_confirmation_required"] = True
        self.plan.metadata["run_authorization_reset_reason"] = "plan_edited"
        self.plan.auto_advance_enabled = False
        try:
            self._audit(str(event), step_id=step_id, payload=dict(payload or {}))
            self._persist_plan(refresh_transition=False, post_commit_warnings=[])
        except Exception:
            self.plan.metadata = previous_metadata
            self.plan.auto_advance_enabled = previous_auto
            raise

    def flush_derived_metadata(self) -> None:
        """Refresh the reproducible projection at explicit editor/runtime boundaries."""

        if self._transition_metadata_dirty:
            self._persist_transition_metadata()
            self._transition_metadata_dirty = False

    def terminate(self, *, note: str = "") -> None:
        previous_active = self.active
        previous_terminated = self.terminated
        previous_statuses = {step.step_id: step.status for step in self.plan.steps}
        self.active = False
        self.terminated = True
        terminated_step_ids = []
        for step in self.plan.steps:
            if step.status in {STATUS_PENDING, STATUS_ACTIVE}:
                step.status = STATUS_TERMINATED
                terminated_step_ids.append(step.step_id)
        try:
            self._audit(
                "sequence_terminated",
                step_id=self.current_step_id,
                payload={
                    "note": note,
                    "terminated_step_ids": terminated_step_ids,
                    "terminated_step_count": len(terminated_step_ids),
                },
            )
            self._persist_plan()
            self._update_study_manifest(
                "terminated",
                extra={"termination_note": str(note or "")},
            )
            for step in self.plan.steps:
                if step.step_id in terminated_step_ids:
                    self._append_study_step_summary_best_effort(step)
        except Exception:
            self.active = previous_active
            self.terminated = previous_terminated
            for step in self.plan.steps:
                if step.step_id in previous_statuses:
                    step.status = previous_statuses[step.step_id]
            raise

    def complete(self, *, note: str = "") -> None:
        """Close a fully consumed run without rewriting it as terminated."""

        if self.current_step is not None or self.plan.active_steps():
            raise ValueError("pressure sequence still has active or queued rows")
        snapshot = self._capture_mutation_state()
        try:
            self.active = False
            self.plan.metadata["completed_at"] = _now_iso()
            elapsed = (
                None
                if self._sequence_started_monotonic is None
                else max(0.0, time.monotonic() - self._sequence_started_monotonic)
            )
            self.plan.metadata["automation_elapsed_sec"] = elapsed
            self.plan.metadata["basis_hold_pending"] = False
            self.plan.metadata["basis_hold_confirmed_at"] = _now_iso()
            self._audit("sequence_completed", payload={"note": str(note or "")})
            self._persist_plan()
            self._update_study_manifest("completed", extra={"automation_elapsed_sec": elapsed})
        except Exception:
            self._restore_mutation_state(snapshot)
            raise

    def append_custom_step(
        self,
        oil_mbar: float,
        water_mbar: float,
        *,
        note: str = "",
        completion_policy: str = COMPLETION_STEADY_STATE,
        condition_duration_sec: Optional[float] = None,
        requires_operator_confirmation: bool = True,
        refresh_transition: bool = True,
    ) -> PressureSequenceStep:
        if self.terminated:
            raise ValueError("pressure sequence is terminated; start a new run before adding rows")
        plan_mode = str(self.plan.metadata.get("builder_mode") or "").strip().lower()
        if plan_mode in {MODE_STARTUP, MODE_STEP} or any(
            step.mode == MODE_STARTUP
            or (step.metadata or {}).get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
            for step in self.plan.steps
        ):
            raise ValueError("custom rows cannot be mixed with startup or step rows")
        self.plan.metadata["builder_mode"] = MODE_CUSTOM
        existing_ids = {step.step_id for step in self.plan.steps}
        index = 1 + len([step for step in self.plan.steps if step.mode == MODE_CUSTOM])
        while f"custom_runtime_{index:03d}" in existing_ids:
            index += 1
        step = PressureSequenceStep(
            step_id=f"custom_runtime_{index:03d}",
            mode=MODE_CUSTOM,
            target_oil_mbar=float(oil_mbar),
            target_water_mbar=float(water_mbar),
            basis_oil_mbar=self.plan.basis_oil_mbar,
            basis_water_mbar=self.plan.basis_water_mbar,
            requires_operator_confirmation=bool(requires_operator_confirmation),
            completion_policy=completion_policy,
            condition_duration_sec=condition_duration_sec,
            note=str(note or ""),
            metadata={"append_policy": "append_to_queue_tail"},
        )
        self.plan.append_step(step)
        try:
            self._audit(
                "custom_step_appended",
                step_id=step.step_id,
                payload={"oil_mbar": float(oil_mbar), "water_mbar": float(water_mbar), "note": note},
            )
            self._persist_plan(refresh_transition=bool(refresh_transition))
        except Exception:
            self.plan.steps.remove(step)
            raise
        return step

    def set_basis(self, oil_mbar: float, water_mbar: float, *, note: str = "") -> None:
        """Update the operator-confirmed basis used by future generated steps."""
        snapshot = self._capture_mutation_state()
        try:
            self.plan.basis_oil_mbar = float(oil_mbar)
            self.plan.basis_water_mbar = float(water_mbar)
            self.plan.metadata["basis_policy"] = "operator_configurable"
            for step in self.plan.steps:
                if step.mode in {MODE_STARTUP, MODE_STEP} and step.status == STATUS_PENDING:
                    step.basis_oil_mbar = self.plan.basis_oil_mbar
                    step.basis_water_mbar = self.plan.basis_water_mbar
            self._audit(
                "basis_updated",
                payload={
                    "oil_mbar": self.plan.basis_oil_mbar,
                    "water_mbar": self.plan.basis_water_mbar,
                    "note": str(note or ""),
                },
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise

    def set_auto_advance_enabled(self, enabled: bool) -> bool:
        """Persist the run-level opt-in without weakening per-step confirmation gates."""

        snapshot = self._capture_mutation_state()
        try:
            self.plan.auto_advance_enabled = bool(enabled)
            self._audit(
                "auto_advance_setting_changed",
                payload={"enabled": self.plan.auto_advance_enabled},
            )
            self._persist_plan(refresh_transition=False)
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return self.plan.auto_advance_enabled

    def configure_pending_step_execution(
        self,
        step_id: str,
        *,
        completion_policy: str,
        condition_duration_sec: Optional[float],
        requires_operator_confirmation: bool,
    ) -> PressureSequenceStep:
        """Atomically configure completion and confirmation semantics before execution."""

        step = self.plan.find_step(str(step_id))
        if step is None:
            raise KeyError(f"unknown pressure sequence step: {step_id}")
        if step.status != STATUS_PENDING or step.locked_group:
            raise ValueError("only pending unlocked pressure rows can be configured")
        policy = normalize_completion_policy(
            completion_policy,
            condition_duration_sec,
        )
        duration = normalize_condition_duration(policy, condition_duration_sec)
        snapshot = self._capture_mutation_state()
        try:
            step.completion_policy = policy
            step.condition_duration_sec = duration
            step.requires_operator_confirmation = bool(requires_operator_confirmation)
            validate_step_semantics(step)
            self._audit(
                "step_execution_policy_changed",
                step_id=step.step_id,
                payload={
                    "completion_policy": policy,
                    "condition_duration_sec": duration,
                    "requires_operator_confirmation": bool(
                        requires_operator_confirmation
                    ),
                },
            )
            self._persist_plan(refresh_transition=False)
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def select_builder_mode(self, mode: str) -> str:
        """Choose one isolated plan mode before rows are added."""

        normalized = str(mode or "").strip().lower()
        if normalized not in {MODE_CUSTOM, MODE_STARTUP, MODE_STEP}:
            raise ValueError(f"unsupported pressure sequence mode: {mode}")
        existing_modes = {step.mode for step in self.plan.steps}
        if existing_modes and existing_modes != {normalized}:
            raise ValueError("an existing pressure sequence cannot be switched to another mode")
        snapshot = self._capture_mutation_state()
        try:
            self.plan.metadata["builder_mode"] = normalized
            if normalized in {MODE_STARTUP, MODE_STEP}:
                self.plan.metadata["basis_confirmed"] = False
                self.plan.metadata.pop("basis_confirmed_at", None)
            else:
                self.plan.metadata.pop("basis_confirmed", None)
                self.plan.metadata.pop("basis_confirmed_at", None)
                self.plan.metadata.pop("basis_confirmation_note", None)
                self.plan.metadata.pop("basis_out_of_tolerance_override", None)
            self._audit("builder_mode_selected", payload={"mode": normalized})
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return normalized

    def pause_basis_reconfirmation_pending(self):
        pause = self.plan.metadata.get('operator_pause') or {}
        return bool(not self.active and pause.get('phase') == 'continued'
                    and self.plan.metadata.get('basis_confirmed') is not True
                    and pause.get('inserted_step_ids'))

    def _reconfirm_pause_basis(self, values, *, note, override_out_of_tolerance):
        expected = self.plan.metadata.get('pressure_basis_mbar') or {
            'oil': self.plan.basis_oil_mbar, 'water': self.plan.basis_water_mbar}
        if dict(values) != dict(expected):
            raise ValueError('Recovery must retain the existing run basis; changing it requires a new run')
        saved = self._capture_mutation_state()
        try:
            self.plan.metadata.update(basis_confirmed=True, basis_confirmed_at=_now_iso(),
                basis_confirmation_note=str(note), basis_out_of_tolerance_override=bool(override_out_of_tolerance))
            self._audit('pause_basis_reconfirmed', payload=dict(targets_mbar=values, note=note))
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(saved)
            raise
        return dict(confirmed=True, pressure_basis_mbar=dict(values))

    def confirm_channel_basis(self, values, *, note='', override_out_of_tolerance=False):
        from .pressure_channel_configuration import normalized_pressure_map, legacy_oil_water_configuration
        configuration = channel_configuration_from_metadata(self.plan.metadata)
        if self.pause_basis_reconfirmation_pending():
            normalized = normalized_pressure_map(values, configuration, label='run basis')
            return self._reconfirm_pause_basis(normalized, note=note, override_out_of_tolerance=override_out_of_tolerance)
        if legacy_oil_water_configuration(configuration):
            return self.confirm_startup_basis(values['oil'], values['water'], note=note,
                                             override_out_of_tolerance=override_out_of_tolerance)
        if not self.plan.metadata.get('basis_confirmation_required'):
            raise ValueError('This template does not require run-basis confirmation')
        if self.template_load_block_reason():
            raise ValueError('Run basis is locked after execution begins')
        normalized = normalized_pressure_map(values, configuration, label='run basis')
        snapshot = self._capture_mutation_state()
        try:
            self.plan.metadata.update(pressure_basis_mbar=normalized, basis_confirmed=True,
                basis_confirmed_at=_now_iso(), basis_confirmation_note=str(note),
                basis_out_of_tolerance_override=bool(override_out_of_tolerance))
            for step in self.plan.steps:
                if step.status == STATUS_PENDING:
                    step.metadata['pressure_basis_mbar'] = dict(normalized)
            for group in self._closed_hysteresis_groups().values():
                if group.get('pressure_channel_configuration'):
                    group['pressure_basis_mbar'] = dict(normalized)
            self._audit('run_channel_basis_confirmed', payload=dict(targets_mbar=normalized, note=note))
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return dict(confirmed=True, pressure_basis_mbar=normalized)

    def confirm_startup_basis(
        self,
        oil_mbar: float,
        water_mbar: float,
        *,
        note: str = "",
        override_out_of_tolerance: bool = False,
    ) -> Dict[str, Any]:
        if self.pause_basis_reconfirmation_pending():
            return self._reconfirm_pause_basis({'oil': float(oil_mbar), 'water': float(water_mbar)},
                note=note, override_out_of_tolerance=override_out_of_tolerance)
        builder_mode = str(self.plan.metadata.get("builder_mode") or "")
        basis_required = bool(
            self.plan.metadata.get("basis_confirmation_required")
            or builder_mode in {MODE_STARTUP, MODE_STEP}
        )
        if not basis_required:
            raise ValueError(
                "current pressure sequence does not require run-basis confirmation"
            )
        if self.active or any(
            step.status not in {STATUS_PENDING, STATUS_EXCLUDED}
            for step in self.plan.steps
        ):
            raise ValueError("startup basis is locked after sequence execution begins")
        snapshot = self._capture_mutation_state()
        confirmed_at = _now_iso()
        try:
            self.plan.basis_oil_mbar = float(oil_mbar)
            self.plan.basis_water_mbar = float(water_mbar)
            self.plan.metadata.update(
                {
                    "basis_policy": "operator_confirmed_each_run",
                    "basis_confirmed": True,
                    "basis_confirmed_at": confirmed_at,
                    "basis_confirmation_note": str(note or ""),
                    "basis_out_of_tolerance_override": bool(override_out_of_tolerance),
                }
            )
            for step in self.plan.steps:
                if step.status == STATUS_PENDING:
                    step.basis_oil_mbar = float(oil_mbar)
                    step.basis_water_mbar = float(water_mbar)
                    if self.plan.metadata.get('pressure_channel_configuration'):
                        step.metadata['pressure_basis_mbar'] = {'oil': float(oil_mbar), 'water': float(water_mbar)}
            if self.plan.metadata.get('pressure_channel_configuration'):
                self.plan.metadata['pressure_basis_mbar'] = {'oil': float(oil_mbar), 'water': float(water_mbar)}
            for group in self._closed_hysteresis_groups().values():
                group.update(basis_oil_mbar=float(oil_mbar), basis_water_mbar=float(water_mbar))
                if group.get('pressure_channel_configuration'):
                    group['pressure_basis_mbar'] = {'oil': float(oil_mbar), 'water': float(water_mbar)}
            self._audit(
                "run_basis_confirmed",
                payload={
                    "oil_mbar": float(oil_mbar),
                    "water_mbar": float(water_mbar),
                    "confirmed_at": confirmed_at,
                    "override_out_of_tolerance": bool(override_out_of_tolerance),
                    "note": str(note or ""),
                },
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return {
            "confirmed": True,
            "oil_mbar": float(oil_mbar),
            "water_mbar": float(water_mbar),
            "confirmed_at": confirmed_at,
        }

    def append_startup_step(
        self,
        oil_mbar: float,
        water_mbar: float,
        *,
        note: str = "",
        completion_policy: str = COMPLETION_STEADY_STATE,
        condition_duration_sec: Optional[float] = None,
        requires_operator_confirmation: bool = True,
        refresh_transition: bool = True,
    ) -> PressureSequenceStep:
        if str(self.plan.metadata.get("builder_mode") or "") != MODE_STARTUP:
            raise ValueError("select startup mode before adding startup rows")
        if self.plan.metadata.get("basis_confirmed") is not True:
            raise ValueError("confirm the startup basis before adding pressure rows")
        existing_ids = {step.step_id for step in self.plan.steps}
        index = 1 + len([step for step in self.plan.steps if step.mode == MODE_STARTUP])
        while f"startup_runtime_{index:03d}" in existing_ids:
            index += 1
        step = PressureSequenceStep(
            step_id=f"startup_runtime_{index:03d}",
            mode=MODE_STARTUP,
            target_oil_mbar=float(oil_mbar),
            target_water_mbar=float(water_mbar),
            basis_oil_mbar=float(self.plan.basis_oil_mbar),
            basis_water_mbar=float(self.plan.basis_water_mbar),
            requires_operator_confirmation=bool(requires_operator_confirmation),
            completion_policy=completion_policy,
            condition_duration_sec=condition_duration_sec,
            note=str(note or ""),
            metadata={
                "append_policy": "append_to_startup_queue_tail",
                "return_to_basis_after_step": True,
                "basis_confirmation_required": True,
            },
        )
        self.plan.append_step(step)
        try:
            self._audit(
                "startup_step_appended",
                step_id=step.step_id,
                payload={"oil_mbar": float(oil_mbar), "water_mbar": float(water_mbar)},
            )
            self._persist_plan(refresh_transition=bool(refresh_transition))
        except Exception:
            self.plan.steps.remove(step)
            raise
        return step

    def append_startup_steps(
        self,
        targets: Iterable[Tuple[float, float]],
        *,
        basis: Optional[Tuple[float, float]] = None,
        note: str = "",
    ) -> List[PressureSequenceStep]:
        """
        Append startup-mode points that return to basis after each condition.

        This records the future execution policy but does not apply pressure.
        """
        existing_modes = {step.mode for step in self.plan.steps}
        if existing_modes and existing_modes != {MODE_STARTUP}:
            raise ValueError("startup and custom pressure rows cannot be mixed in one run")
        if str(self.plan.metadata.get("builder_mode") or "") not in {"", MODE_STARTUP}:
            raise ValueError("startup and custom pressure rows cannot be mixed in one run")
        self.plan.metadata["builder_mode"] = MODE_STARTUP
        self.plan.metadata.setdefault("basis_confirmed", False)
        if basis is not None:
            self.set_basis(float(basis[0]), float(basis[1]), note=note)
        start_index = 1 + len([step for step in self.plan.steps if step.mode == MODE_STARTUP])
        appended: List[PressureSequenceStep] = []
        for offset, (oil, water) in enumerate(list(targets), start=0):
            step_index = start_index + offset
            step = PressureSequenceStep(
                step_id=f"startup_runtime_{step_index:03d}",
                mode=MODE_STARTUP,
                target_oil_mbar=float(oil),
                target_water_mbar=float(water),
                basis_oil_mbar=self.plan.basis_oil_mbar,
                basis_water_mbar=self.plan.basis_water_mbar,
                requires_operator_confirmation=True,
                note=str(note or ""),
                metadata={
                    "append_policy": "append_to_queue_tail",
                    "return_to_basis_after_step": True,
                    "basis_confirmation_required": True,
                    "step_index": step_index,
                },
            )
            self.plan.append_step(step)
            appended.append(step)
        self._audit(
            "startup_steps_appended",
            payload={
                "count": len(appended),
                "basis_oil_mbar": self.plan.basis_oil_mbar,
                "basis_water_mbar": self.plan.basis_water_mbar,
                "note": str(note or ""),
                "step_ids": [step.step_id for step in appended],
            },
        )
        self._persist_plan()
        return appended

    def append_closed_hysteresis_group(
        self,
        config: Dict[str, Any],
        *,
        note: str = "",
    ) -> PressureSequenceStep:
        """Create one locked group with only its initiation row realized."""

        if self.terminated:
            raise ValueError("pressure sequence is terminated; start a new run")
        if str(self.plan.metadata.get("builder_mode") or "") != MODE_STEP:
            raise ValueError("select step mode before creating a closed-hysteresis group")
        if self.plan.metadata.get("basis_confirmed") is not True:
            raise ValueError("confirm the run basis before creating the step group")
        if self.plan.steps:
            raise ValueError("manual step mode accepts one isolated locked group per run")
        payload = {
            **dict(config or {}),
            "basis_oil_mbar": self.plan.basis_oil_mbar,
            "basis_water_mbar": self.plan.basis_water_mbar,
        }
        spec = ClosedHysteresisStepSpec.from_mapping(payload)
        snapshot = self._capture_mutation_state()
        group_index = max(
            1,
            int(self.plan.metadata.get("closed_hysteresis_next_group_ordinal", 1) or 1),
        )
        self.plan.metadata["closed_hysteresis_next_group_ordinal"] = group_index + 1
        group_id = f"closed_hysteresis_runtime_{group_index:03d}"
        step = make_closed_hysteresis_step(
            spec,
            group_id=group_id,
            step_id=f"{group_id}_001",
            stepped_target_mbar=spec.initiation_target_mbar,
            segment_id=SEGMENT_DESCEND_BOUNDARY,
            visit_index=1,
            segment_index=1,
            requires_operator_confirmation=True,
        )
        step.note = str(note or "")
        try:
            self.plan.append_step(step)
            groups = self._closed_hysteresis_groups(create=True)
            groups[group_id] = {
                **spec.to_dict(),
                "group_id": group_id,
                "status": "configured",
                "current_segment": SEGMENT_DESCEND_BOUNDARY,
                "threshold_source": "operator_input",
                "boundary_authority": "manual",
                "automation_authorized": False,
                "next_step_ordinal": 2,
                "last_drop_target_mbar": None,
                "last_drop_step_id": "",
                "p_off_mbar": None,
                "p_last_drop_mbar": None,
                "boundary_resolution_mbar": spec.step_mbar,
                "locked_group_policy": "no_reorder_or_midgroup_insert",
            }
            self.plan.metadata["pressure_sequence_mode"] = STEP_SEQUENCE_MODE
            self._audit(
                "closed_hysteresis_group_created",
                step_id=step.step_id,
                payload={**groups[group_id], "note": str(note or "")},
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def remove_pending_locked_group(self, group_id: str) -> Dict[str, Any]:
        """Remove one never-started locked group without touching runtime hardware."""

        normalized_group_id = str(group_id or "").strip()
        members = group_steps(self.plan.steps, normalized_group_id)
        group = self._closed_hysteresis_groups().get(normalized_group_id)
        if not normalized_group_id or not members or not isinstance(group, dict):
            raise ValueError("unknown locked pressure-step group")
        if self.active or self.current_step_id is not None:
            raise ValueError("cannot remove a pressure-step group after execution starts")
        if str(group.get("status") or "") != "configured":
            raise ValueError("only a configured, never-started pressure-step group can be removed")
        if not all(
            item.mode == MODE_STEP
            and item.locked_group
            and item.status in {STATUS_PENDING, STATUS_EXCLUDED}
            for item in members
        ):
            raise ValueError("locked pressure-step group already contains execution evidence")

        snapshot = self._capture_mutation_state()
        removed_steps = [deepcopy(item.to_dict()) for item in members]
        removed_group = deepcopy(group)
        try:
            self._audit(
                "group_removal_requested",
                step_id=members[0].step_id,
                payload={
                    "group_id": normalized_group_id,
                    "requested_step_ids": [item.step_id for item in members],
                },
            )
            member_ids = {item.step_id for item in members}
            self.plan.steps[:] = [
                item for item in self.plan.steps if item.step_id not in member_ids
            ]
            self._closed_hysteresis_groups(create=True).pop(normalized_group_id, None)
            self._persist_plan()
            self._audit(
                "group_removed_before_execution",
                step_id=members[0].step_id,
                payload={
                    "group_id": normalized_group_id,
                    "group_snapshot": removed_group,
                    "step_snapshots": removed_steps,
                    "removed_step_ids": sorted(member_ids),
                },
            )
        except Exception:
            self._restore_mutation_state(snapshot)
            try:
                self._persist_plan()
            finally:
                self._audit(
                    "group_removal_failed",
                    step_id=members[0].step_id,
                    payload={"group_id": normalized_group_id},
                )
            raise
        return {
            "removed": True,
            "group_id": normalized_group_id,
            "removed_step_ids": sorted(member_ids),
        }

    def append_step_group(
        self,
        start: Tuple[float, float],
        delta: Tuple[float, float],
        count: int,
        *,
        basis: Optional[Tuple[float, float]] = None,
        exclude_indices: Optional[Iterable[int]] = None,
        note: str = "",
    ) -> List[PressureSequenceStep]:
        """
        Append one locked step-mode group.

        Excluded points remain in the plan record but leave the active queue,
        matching the current "X out impossible edge points" workflow.
        """
        if basis is not None:
            self.set_basis(float(basis[0]), float(basis[1]), note=note)
        group_index = 1 + len({step.group_id for step in self.plan.steps if step.mode == MODE_STEP and step.group_id})
        group_id = f"step_group_runtime_{group_index:03d}"
        excluded = {int(item) for item in (exclude_indices or [])}
        appended: List[PressureSequenceStep] = []
        for index in range(max(0, int(count))):
            step_index = index + 1
            is_excluded = step_index in excluded
            step = PressureSequenceStep(
                step_id=f"{group_id}_{step_index:03d}",
                mode=MODE_STEP,
                target_oil_mbar=float(start[0]) + index * float(delta[0]),
                target_water_mbar=float(start[1]) + index * float(delta[1]),
                basis_oil_mbar=self.plan.basis_oil_mbar,
                basis_water_mbar=self.plan.basis_water_mbar,
                group_id=group_id,
                locked_group=True,
                requires_operator_confirmation=True,
                status=STATUS_EXCLUDED if is_excluded else STATUS_PENDING,
                regime_code=REGIME_NO_DROP_SUSPECTED_BACKFLOW if is_excluded else "",
                note=str(note or "") if is_excluded else "",
                metadata={
                    "append_policy": "append_locked_group_to_queue_tail",
                    "step_index": step_index,
                    "excluded_at_plan_build": bool(is_excluded),
                    "locked_group_policy": "no_reorder_or_midgroup_insert",
                },
            )
            self.plan.append_step(step)
            appended.append(step)
            if is_excluded:
                self._audit(
                    "step_excluded_at_plan_build",
                    step_id=step.step_id,
                    payload={"group_id": group_id, "step_index": step_index, "note": str(note or "")},
                )
        self._audit(
            "step_group_appended",
            payload={
                "group_id": group_id,
                "count": len(appended),
                "excluded_indices": sorted(excluded),
                "start_oil_mbar": float(start[0]),
                "start_water_mbar": float(start[1]),
                "delta_oil_mbar": float(delta[0]),
                "delta_water_mbar": float(delta[1]),
                "note": str(note or ""),
                "step_ids": [step.step_id for step in appended],
            },
        )
        self._persist_plan()
        return appended

    def exclude_step(
        self,
        step_id: str,
        *,
        note: str = "",
        regime_code: str = REGIME_NO_DROP_SUSPECTED_BACKFLOW,
        reason_code: str = BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW,
        reason_label: str = "",
        action_code: str = ACTION_MARK_BAD_BY_X,
    ) -> PressureSequenceStep:
        bad_record = normalize_bad_point_record(
            {
                "reason_code": reason_code,
                "reason_label": reason_label,
                "regime_code": regime_code,
                "action_code": action_code,
                "operator_note": note,
            }
        )
        step = mark_step_excluded(self.plan, step_id, note=note, regime_code=regime_code)
        marked_at = _now_iso()
        step.metadata.update(
            {
                "outcome_code": bad_record["outcome_code"],
                "reason_code": bad_record["reason_code"],
                "reason_label": bad_record["reason_label"],
                "action_code": bad_record["action_code"],
                "operator_note": bad_record["operator_note"],
                "outcome_marked_at": marked_at,
            }
        )
        if self.current_step_id == step.step_id:
            self.current_step_id = None
        self._audit(
            "step_excluded",
            step_id=step.step_id,
            payload={
                "note": str(note or ""),
                "regime_code": bad_record["regime_code"],
                "reason_code": bad_record["reason_code"],
                "reason_label": bad_record["reason_label"],
                "action_code": bad_record["action_code"],
                "operator_note": bad_record["operator_note"],
                "outcome_marked_at": marked_at,
            },
        )
        self._persist_plan()
        return step

    def mark_current_bad(
        self,
        *,
        note: str = "",
        regime_code: str = REGIME_NO_DROP_SUSPECTED_BACKFLOW,
        record: Optional[Dict[str, Any]] = None,
    ) -> Optional[PressureSequenceStep]:
        bad_record = normalize_bad_point_record(
            record if record is not None else {"operator_note": note, "regime_code": regime_code}
        )
        marked_at = _now_iso()
        step = self.current_step
        if step is None:
            payload = dict(bad_record)
            payload.update({"note": bad_record["operator_note"], "outcome_marked_at": marked_at})
            self._audit("bad_point_marked_without_active_step", payload=payload)
            return None
        snapshot = self._capture_mutation_state()
        try:
            mark_step_excluded(
                self.plan,
                step.step_id,
                note=bad_record["operator_note"],
                regime_code=bad_record["regime_code"],
            )
            step.metadata.update(
                {
                    "outcome_code": bad_record["outcome_code"],
                    "reason_code": bad_record["reason_code"],
                    "reason_label": bad_record["reason_label"],
                    "action_code": bad_record["action_code"],
                    "operator_note": bad_record["operator_note"],
                    "outcome_marked_at": marked_at,
                }
            )
            self._audit(
                "bad_point_marked",
                step_id=step.step_id,
                payload={
                    "note": bad_record["operator_note"],
                    "regime_code": bad_record["regime_code"],
                    "outcome_marked_at": marked_at,
                    **bad_record,
                },
            )
            self.current_step_id = None
            self._interrupt_closed_hysteresis_group(
                step,
                "OPERATOR_BAD_POINT_DISCARD",
                persist=False,
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def confirm_current_step(
        self,
        *,
        note: str = "",
        confirmation_source: str = "operator",
    ) -> Optional[PressureSequenceStep]:
        """
        Confirm the next queued step for pressure transition.

        The controller only records the operator decision. The live flow
        controller applies pump pressure after receiving the returned step.
        """
        if self.terminated:
            return None
        if not self.active and self.plan.metadata.get("execution_started_at"):
            raise RuntimeError("Run is inactive; review preparation and confirm sequence preview before applying a step")
        if not self.active and self.startup_execution_block_reason():
            raise RuntimeError(self.startup_execution_block_reason())
        snapshot = self._capture_mutation_state()
        try:
            self.active = True
            step = self.current_step or self._activate_next_step(confirmation_source=confirmation_source)
            if step is None:
                self._audit("step_confirmation_without_queued_step", payload={"note": str(note or "")})
                self._persist_plan()
                return None
            source = str(confirmation_source or "operator")
            step.metadata["transition_confirmation_source"] = source
            step.metadata["operator_confirmed_for_transition"] = source == "operator"
            step.metadata["confirmed_at"] = _now_iso()
            self._audit(
                "step_confirmed_for_transition",
                step_id=step.step_id,
                payload={
                    "target_oil_mbar": step.target_oil_mbar,
                    "target_water_mbar": step.target_water_mbar,
                    "note": str(note or ""),
                    "confirmation_source": source,
                    "operator_confirmed": source == "operator",
                },
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def mark_current_pressure_applied(self, *, note: str = "") -> Optional[PressureSequenceStep]:
        step = self.current_step
        if step is None:
            self._audit("pressure_applied_without_active_step", payload={"note": str(note or "")})
            return None
        snapshot = self._capture_mutation_state()
        try:
            step.metadata["pressure_applied"] = True
            step.metadata["pressure_applied_at"] = _now_iso()
            self._audit(
                "step_pressure_applied",
                step_id=step.step_id,
                payload={
                    "target_oil_mbar": step.target_oil_mbar,
                    "target_water_mbar": step.target_water_mbar,
                    "note": str(note or ""),
                },
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def mark_interrupted(self, *, note: str = "") -> Optional[PressureSequenceStep]:
        step = self.current_step
        if step is None:
            self._audit("interrupt_without_active_step", payload={"note": note})
            return None
        snapshot = self._capture_mutation_state()
        try:
            self.plan.auto_advance_enabled = False
            self.plan.metadata.pop("automatic_liquid_path", None)
            self.plan.metadata["manual_priming_confirmed"] = False
            step.status = STATUS_INTERRUPTED
            step.note = str(note or "")
            interrupted_at = _now_iso()
            step.metadata["interrupted_at"] = interrupted_at
            step.metadata.update(
            {
                "outcome_code": OUTCOME_INTERRUPTED,
                "reason_code": INTERRUPT_REASON_PUMP_DISCONNECT if str(note or "") == "pump_disconnect" else str(note or "INTERRUPTED"),
                "reason_label": "Pump disconnect" if str(note or "") == "pump_disconnect" else "Interrupted",
                "action_code": ACTION_INTERRUPT_BY_PUMP_DISCONNECT,
                "operator_note": str(note or ""),
                "outcome_marked_at": interrupted_at,
            }
            )
            self.active = False
            self.current_step_id = None
            self._interrupt_closed_hysteresis_group(
                step,
                str(step.metadata["reason_code"]),
                persist=False,
            )
            restart_cycle_id = self._stage_study_restart(
                step,
                str(step.metadata["reason_code"]),
            )
            self._in_process_restart_staged = bool(restart_cycle_id)
            self._audit(
            "step_interrupted",
            step_id=step.step_id,
            payload={
                "note": note,
                "outcome_code": OUTCOME_INTERRUPTED,
                "reason_code": step.metadata["reason_code"],
                "reason_label": step.metadata["reason_label"],
                "action_code": ACTION_INTERRUPT_BY_PUMP_DISCONNECT,
                "operator_note": str(note or ""),
                "outcome_marked_at": interrupted_at,
            },
            )
            self._persist_plan()
            self._append_study_step_summary_best_effort(step)
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def mark_emergency_stop(self, *, note: str = "") -> Optional[PressureSequenceStep]:
        """Record an operator emergency stop without labeling it as a pump fault."""
        step = self.current_step
        if step is None:
            self._audit("emergency_stop_without_active_step", payload={"note": str(note or "")})
            self._persist_plan()
            return None
        snapshot = self._capture_mutation_state()
        try:
            self.plan.auto_advance_enabled = False
            self.plan.metadata.pop("automatic_liquid_path", None)
            self.plan.metadata["manual_priming_confirmed"] = False
            step.status = STATUS_INTERRUPTED
            step.note = str(note or "")
            stopped_at = _now_iso()
            step.metadata["interrupted_at"] = stopped_at
            step.metadata.update(
            {
                "outcome_code": OUTCOME_INTERRUPTED,
                "reason_code": INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP,
                "reason_label": "Operator emergency stop",
                "action_code": ACTION_EMERGENCY_STOP_BY_X,
                "operator_note": str(note or ""),
                "outcome_marked_at": stopped_at,
            }
            )
            self.active = False
            self.current_step_id = None
            self._interrupt_closed_hysteresis_group(
                step,
                INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP,
                persist=False,
            )
            restart_cycle_id = self._stage_study_restart(
                step,
                INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP,
            )
            self._in_process_restart_staged = bool(restart_cycle_id)
            self._audit(
            "step_emergency_stopped",
            step_id=step.step_id,
            payload={
                "note": str(note or ""),
                "outcome_code": OUTCOME_INTERRUPTED,
                "reason_code": INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP,
                "reason_label": "Operator emergency stop",
                "action_code": ACTION_EMERGENCY_STOP_BY_X,
                "operator_note": str(note or ""),
                "outcome_marked_at": stopped_at,
            },
            )
            self._persist_plan()
            self._append_study_step_summary_best_effort(step)
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def mark_current_done(self) -> Optional[PressureSequenceStep]:
        step = self.current_step
        if step is None:
            return None
        snapshot = self._capture_mutation_state()
        try:
            step.status = STATUS_DONE
            step.metadata["done_at"] = _now_iso()
            if step.step_purpose == "terminal_basis":
                self.plan.metadata.update(
                    {
                        "platform_ready": True,
                        "platform_ready_at": step.metadata["done_at"],
                        "platform_ready_step_id": step.step_id,
                    }
                )
                self._audit(
                    "platform_startup_gate_released",
                    step_id=step.step_id,
                    payload={
                        "terminal_action": str(
                            (step.metadata or {}).get("terminal_action") or ""
                        )
                    },
                )
            closed_result = self._advance_closed_hysteresis_after_done(step)
            if closed_result.get("basis_hold"):
                self._stage_startup_basis_hold(step)
            elif step.mode == MODE_STARTUP:
                self._stage_startup_basis_hold(step)
            self._audit("step_done", step_id=step.step_id)
            self.current_step_id = None
            self._persist_plan()
            self._append_study_step_summary_best_effort(step)
            if (self.plan.metadata.get('queue_handoff_pressure_policy') == 'completed_final_target'
                    and (self.plan.metadata.get('workflow_execution_contract') or {}).get('terminal_action') == 'continue_plan'
                    and not self.terminated and all(s.status == STATUS_DONE for s in self.plan.steps)):
                self.complete(note='All rows saved; retain final target for the next template')
            elif (not self.terminated and step.mode == MODE_CUSTOM
                    and not self.plan.metadata.get('basis_hold_pending')
                    and not self.plan.metadata.get('workflow_execution_contract')
                    and all(s.status in (STATUS_DONE, STATUS_EXCLUDED) for s in self.plan.steps)):
                # Ordinary Studio plans have no generated terminal-basis row.
                # This event is reached after capture/save succeeds, not when
                # the dwell timer merely expires. Queue boundary checks remain
                # owned by PressureTemplateQueue.
                self.complete(note='All ordinary workflow rows saved')
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def _stage_study_restart(
        self,
        interrupted_step: PressureSequenceStep,
        reason_code: str,
    ) -> Optional[str]:
        """Insert a fresh control boundary before any later study cycle runs."""

        source_contract = interrupted_step.metadata.get('queue_source_workflow_contract')
        contract = contract_from_metadata({'workflow_execution_contract': source_contract}
                                          if source_contract else self.plan.metadata)
        if ((source_contract or self.plan.metadata.get('template_queue_execution'))
                and self.plan.metadata.get('requires_automatic_startup_initialization')):
            self.plan.metadata['queue_first_start_interrupted'] = True
            return None
        if contract is None:
            return None
        existing_restart = str(
            (interrupted_step.metadata or {}).get("restart_cycle_id") or ""
        )
        if existing_restart and any(
            str((step.metadata or {}).get("cycle_id") or "") == existing_restart
            and step.is_active_queue_item()
            for step in self.plan.steps
        ):
            return existing_restart

        cycle_id = str((interrupted_step.metadata or {}).get("cycle_id") or "")
        if cycle_id:
            indexed_members = [
                (index, step)
                for index, step in enumerate(self.plan.steps)
                if str((step.metadata or {}).get("cycle_id") or "") == cycle_id
            ]
        else:
            indexed_members = [
                (index, step)
                for index, step in enumerate(self.plan.steps)
                if step is interrupted_step
            ]
        restart_anchor = contract.restart_anchor_purpose
        has_conditioning_boundary = any(
            step.step_purpose == restart_anchor for _index, step in indexed_members
        )
        is_terminal_basis = interrupted_step.step_purpose == "terminal_basis"
        if not indexed_members or not (has_conditioning_boundary or is_terminal_basis):
            self.plan.metadata.update(
                {
                    "study_cycle_restart_required": True,
                    "study_interrupted_cycle_id": cycle_id,
                    "study_restart_policy": f"restart_cycle_from_{restart_anchor}_boundary",
                    "study_restart_block_reason": f"{restart_anchor}_boundary_not_found",
                }
            )
            return None

        attempt = int(self.plan.metadata.get("study_restart_counter", 0) or 0) + 1
        restart_root = cycle_id or interrupted_step.step_id
        restart_cycle_id = f"{restart_root}_restart_{attempt:02d}"
        existing_step_ids = {step.step_id for step in self.plan.steps}
        restarted_steps: List[PressureSequenceStep] = []
        for _index, source in indexed_members:
            if source.status == STATUS_PENDING:
                source.status = STATUS_TERMINATED
                source.metadata.update(
                    {
                        "superseded_by_restart_cycle_id": restart_cycle_id,
                        "superseded_reason_code": str(reason_code or "INTERRUPTED"),
                    }
                )
            clone = clone_step_for_template(source)
            candidate_id = f"{source.step_id}_restart_{attempt:02d}"
            suffix = 1
            while candidate_id in existing_step_ids:
                suffix += 1
                candidate_id = f"{source.step_id}_restart_{attempt:02d}_{suffix:02d}"
            existing_step_ids.add(candidate_id)
            clone.step_id = candidate_id
            clone.group_id = restart_cycle_id
            clone.metadata.update(
                {
                    "cycle_id": restart_cycle_id,
                    "restart_of_cycle_id": restart_root,
                    "restart_attempt": attempt,
                    "restart_reason_code": str(reason_code or "INTERRUPTED"),
                    "campaign_eligible": False,
                }
            )
            restarted_steps.append(clone)

        insertion_index = max(index for index, _step in indexed_members) + 1
        self.plan.steps[insertion_index:insertion_index] = restarted_steps
        interrupted_step.metadata["restart_cycle_id"] = restart_cycle_id
        interrupted_step.metadata["restart_staged_at"] = _now_iso()
        self.plan.metadata.update(
            {
                "study_restart_counter": attempt,
                "study_cycle_restart_required": False,
                "study_cycle_restart_staged": True,
                "study_interrupted_cycle_id": cycle_id,
                "study_restart_cycle_id": restart_cycle_id,
                "study_restart_policy": f"restart_cycle_from_{restart_anchor}_boundary",
            }
        )
        self._audit(
            "study_cycle_restart_staged",
            step_id=interrupted_step.step_id,
            payload={
                "interrupted_cycle_id": cycle_id,
                "restart_cycle_id": restart_cycle_id,
                "restart_attempt": attempt,
                "restart_step_ids": [step.step_id for step in restarted_steps],
                "reason_code": str(reason_code or "INTERRUPTED"),
            },
        )
        return restart_cycle_id

    def record_current_step_evidence(self, event: str, payload: Dict[str, Any]) -> None:
        """Append bounded control-step timing evidence without touching Dataset rows."""

        step = self.current_step
        self._audit(
            str(event),
            step_id=step.step_id if step is not None else None,
            payload=dict(payload or {}),
        )

    def record_boundary_observation(
        self,
        observation: Dict[str, Any],
        *,
        step_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist advisory evidence without granting it path-changing authority."""

        target = self.plan.find_step(step_id) if step_id else self.current_step
        normalized = BoundaryObservation(
            **{
                key: value
                for key, value in dict(observation or {}).items()
                if key in BoundaryObservation.__dataclass_fields__
            }
        )
        payload = {
            "observation": normalized.to_dict(),
            "path_changed": False,
            "manual_finalize_required": normalized.authorizes_manual_no_drop(),
        }
        self._audit(
            "closed_hysteresis_boundary_observation_recorded",
            step_id=target.step_id if target is not None else step_id,
            payload=payload,
        )
        return payload

    def mark_operator_finalized(self, record: Dict[str, Any]) -> Optional[PressureSequenceStep]:
        """Persist a retained early-finish outcome distinct from done/interrupted."""

        step = self.current_step
        if step is None:
            raise ValueError("operator finalize requires an active pressure step")
        snapshot = self._capture_mutation_state()
        payload = dict(record or {})
        transaction_id = str(payload.get("operator_finalize_transaction_id") or "")
        prepared_id = str(step.metadata.get("operator_finalize_transaction_id") or "")
        if prepared_id and transaction_id != prepared_id:
            raise ValueError("operator finalize transaction does not match the prepared pressure step")
        finalized_at = str(payload.get("operator_finalize_commit_time") or _now_iso())
        try:
            step.status = STATUS_OPERATOR_FINALIZED
            step.metadata.update(
                {
                    **payload,
                    "outcome_code": OUTCOME_OPERATOR_EARLY_FINALIZED,
                    "operator_finalized_at": finalized_at,
                    "operator_finalize_state": "finalized",
                }
            )
            closed_result = self._advance_closed_hysteresis_after_operator_finalize(
                step,
                payload,
            )
            if closed_result.get("basis_hold") or step.mode == MODE_STARTUP:
                self._stage_startup_basis_hold(step)
            step.note = str(payload.get("operator_note") or "")
            self._audit(
                "step_operator_early_finalized",
                step_id=step.step_id,
                payload={**payload, "outcome_code": OUTCOME_OPERATOR_EARLY_FINALIZED},
            )
            self.current_step_id = None
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def _stage_startup_basis_hold(self, step: PressureSequenceStep) -> None:
        """Keep the post-point confirmation gate atomic with terminal row state."""

        mode = str(step.mode or "").lower()
        if mode == MODE_STEP:
            group = self._closed_group_for_step(step)
            if not group or str(group.get("status") or "") not in {
                "completed",
                "interrupted",
                "initiation_not_reproduced",
                "closure_not_restored",
                "closure_failed",
                "boundary_not_observed",
            }:
                return
        elif mode != MODE_STARTUP:
            return
        self.plan.metadata.update(
            {
                "basis_hold_pending": True,
                "basis_hold_step_id": str(step.step_id),
                "basis_hold_oil_mbar": float(step.basis_oil_mbar),
                "basis_hold_water_mbar": float(step.basis_water_mbar),
                "basis_hold_entered_at": _now_iso(),
                "basis_hold_mode": mode,
                "basis_hold_group_id": str(step.group_id or ""),
            }
        )

    def _advance_closed_hysteresis_after_done(
        self,
        step: PressureSequenceStep,
    ) -> Dict[str, Any]:
        group = self._closed_group_for_step(step)
        if not group:
            return {"basis_hold": False}
        spec = ClosedHysteresisStepSpec.from_mapping(group)
        segment = str((step.metadata or {}).get("segment_id") or "")
        stepped_target = stepped_target_from_step(step, spec)
        if segment == SEGMENT_DESCEND_BOUNDARY:
            group["last_drop_target_mbar"] = stepped_target
            group["last_drop_step_id"] = step.step_id
            next_target = next_descending_target(spec, stepped_target)
            if next_target is None:
                group.update(
                    {
                        "status": "boundary_not_observed",
                        "terminal_reason": "NO_OFF_BOUNDARY_WITHIN_SAFE_RANGE",
                        "completed_at": _now_iso(),
                    }
                )
                self._audit(
                    "closed_hysteresis_boundary_not_observed",
                    step_id=step.step_id,
                    payload={
                        "last_drop_target_mbar": stepped_target,
                        "stepped_safe_min_mbar": spec.stepped_safe_min_mbar,
                    },
                )
                return {"basis_hold": True}
            self._append_closed_step(
                spec,
                group,
                next_target,
                SEGMENT_DESCEND_BOUNDARY,
                segment_index=int((step.metadata or {}).get("segment_index", 0)) + 1,
            )
            group["status"] = "exploring_boundary"
            return {"basis_hold": False}
        returned_at_closure = (
            segment == SEGMENT_ASCEND_CLOSURE
            and stepped_target == spec.closure_target_mbar == spec.initiation_target_mbar
        )
        if segment == SEGMENT_ASCEND_CLOSURE and not returned_at_closure:
            group["status"] = (
                "returning_to_initiation"
                if stepped_target == spec.closure_target_mbar
                else "ascending_to_closure"
            )
            return {"basis_hold": False}
        if returned_at_closure or (
            segment == SEGMENT_DESCEND_RETURN and stepped_target == spec.initiation_target_mbar
        ):
            group.update({"status": "completed", "completed_at": _now_iso()})
            self._audit(
                "closed_hysteresis_group_completed",
                step_id=step.step_id,
                payload={
                    "p_off_mbar": group.get("p_off_mbar"),
                    "p_last_drop_mbar": group.get("p_last_drop_mbar"),
                    "boundary_resolution_mbar": spec.step_mbar,
                },
            )
            return {"basis_hold": True}
        return {"basis_hold": False}

    def _advance_closed_hysteresis_after_operator_finalize(
        self,
        step: PressureSequenceStep,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        group = self._closed_group_for_step(step)
        if not group:
            return {"basis_hold": False}
        spec = ClosedHysteresisStepSpec.from_mapping(group)
        observation = BoundaryObservation(**{
            key: value
            for key, value in dict(payload.get("boundary_observation") or {}).items()
            if key in BoundaryObservation.__dataclass_fields__
        })
        segment = str((step.metadata or {}).get("segment_id") or "")
        current_target = stepped_target_from_step(step, spec)
        step.metadata["boundary_observation"] = observation.to_dict()
        if not observation.authorizes_manual_no_drop():
            self._interrupt_closed_hysteresis_group(
                step,
                str(payload.get("tag_code") or "OPERATOR_FINALIZE_WITHOUT_BOUNDARY"),
                persist=False,
            )
            return {"basis_hold": True}
        if segment == SEGMENT_DESCEND_BOUNDARY:
            last_drop = group.get("last_drop_target_mbar")
            if last_drop is None:
                group.update(
                    {
                        "status": "initiation_not_reproduced",
                        "terminal_reason": "INITIATION_NOT_REPRODUCED",
                        "p_off_mbar": current_target,
                        "completed_at": _now_iso(),
                    }
                )
                self._terminate_pending_group_steps(step.group_id, "INITIATION_NOT_REPRODUCED")
                self._audit(
                    "closed_hysteresis_initiation_not_reproduced",
                    step_id=step.step_id,
                    payload={"p_off_mbar": current_target},
                )
                return {"basis_hold": True}
            group.update(
                {
                    "status": "ascending_to_closure",
                    "current_segment": SEGMENT_ASCEND_CLOSURE,
                    "p_off_mbar": current_target,
                    "p_last_drop_mbar": float(last_drop),
                    "p_off_step_id": step.step_id,
                    "boundary_observation": observation.to_dict(),
                }
            )
            ascent, final_descent = realize_closed_return_targets(spec, current_target)
            for index, target in enumerate(ascent, start=1):
                self._append_closed_step(
                    spec,
                    group,
                    target,
                    SEGMENT_ASCEND_CLOSURE,
                    segment_index=index,
                )
            for index, target in enumerate(final_descent, start=1):
                self._append_closed_step(
                    spec,
                    group,
                    target,
                    SEGMENT_DESCEND_RETURN,
                    segment_index=index,
                )
            self._audit(
                "closed_hysteresis_boundary_confirmed",
                step_id=step.step_id,
                payload={
                    "p_off_mbar": current_target,
                    "p_last_drop_mbar": float(last_drop),
                    "boundary_resolution_mbar": spec.step_mbar,
                    "ascent_count": len(ascent),
                    "return_count": len(final_descent),
                    "observation": observation.to_dict(),
                },
            )
            return {"basis_hold": False}
        if segment == SEGMENT_ASCEND_CLOSURE:
            if current_target >= spec.closure_target_mbar:
                group.update(
                    {
                        "status": "closure_not_restored",
                        "terminal_reason": "CLOSURE_DROPLETS_NOT_RESTORED",
                        "completed_at": _now_iso(),
                    }
                )
                self._terminate_pending_group_steps(step.group_id, "CLOSURE_DROPLETS_NOT_RESTORED")
                return {"basis_hold": True}
            group["status"] = "ascending_to_closure"
            return {"basis_hold": False}
        group.update(
            {
                "status": "closure_failed",
                "terminal_reason": "DROPLETS_LOST_DURING_CLOSURE_RETURN",
                "completed_at": _now_iso(),
            }
        )
        self._terminate_pending_group_steps(step.group_id, "DROPLETS_LOST_DURING_CLOSURE_RETURN")
        return {"basis_hold": True}

    def _append_closed_step(
        self,
        spec: ClosedHysteresisStepSpec,
        group: Dict[str, Any],
        target: float,
        segment: str,
        *,
        segment_index: int,
    ) -> PressureSequenceStep:
        ordinal = int(group.get("next_step_ordinal", 1))
        group["next_step_ordinal"] = ordinal + 1
        existing = group_steps(self.plan.steps, str(group["group_id"]))
        visit = 1 + len(
            [
                item
                for item in existing
                if abs(float((item.metadata or {}).get("stepped_target_mbar", -1e30)) - float(target)) < 1e-9
            ]
        )
        created = make_closed_hysteresis_step(
            spec,
            group_id=str(group["group_id"]),
            step_id=f"{group['group_id']}_{ordinal:03d}",
            stepped_target_mbar=target,
            segment_id=segment,
            visit_index=visit,
            segment_index=segment_index,
            requires_operator_confirmation=False,
        )
        # Runtime expansion must retain this group's explicit video choice.
        # Copy only recording fields; never inherit status, confirmations or IDs.
        # Absent fields retain the historical paired-video default. Preserve
        # legacy policy names so their additional admission checks still apply.
        if existing:
            previous_metadata = existing[-1].metadata
            keys = ("recording_streams", "video_recording_policy",
                    "raw_recording_required", "ui_recording_required",
                    "raw_recording_omission_reason")
            if any(key in previous_metadata for key in keys[:-1]):
                from contracts_module.recording_selection import recording_selection
                recording_selection(previous_metadata)  # Reject contradictory choices.
                created.metadata.update({key: deepcopy(previous_metadata[key])
                                         for key in keys if key in previous_metadata})
        self.plan.append_step(created)
        self._audit(
            "closed_hysteresis_runtime_step_appended",
            step_id=created.step_id,
            payload={
                "group_id": group["group_id"],
                "segment_id": segment,
                "stepped_target_mbar": float(target),
                "visit_index": visit,
            },
        )
        return created

    def _closed_hysteresis_groups(self, *, create: bool = False) -> Dict[str, Dict[str, Any]]:
        groups = self.plan.metadata.get("closed_hysteresis_groups")
        if isinstance(groups, dict):
            return groups
        if create:
            self.plan.metadata["closed_hysteresis_groups"] = {}
            return self.plan.metadata["closed_hysteresis_groups"]
        return {}

    def _closed_group_for_step(self, step: Optional[PressureSequenceStep]) -> Optional[Dict[str, Any]]:
        if step is None or str(step.mode or "") != MODE_STEP:
            return None
        if (step.metadata or {}).get("pressure_sequence_mode") != STEP_SEQUENCE_MODE:
            return None
        return self._closed_hysteresis_groups().get(str(step.group_id or ""))

    def _terminate_pending_group_steps(self, group_id: Optional[str], reason: str) -> None:
        for item in group_steps(self.plan.steps, str(group_id or "")):
            if item.status == STATUS_PENDING:
                item.status = STATUS_TERMINATED
                item.metadata["terminal_reason"] = str(reason)
                item.metadata["terminated_at"] = _now_iso()

    def _interrupt_closed_hysteresis_group(
        self,
        step: Optional[PressureSequenceStep],
        reason: str,
        *,
        persist: bool,
    ) -> bool:
        group = self._closed_group_for_step(step)
        if not group:
            return False
        if step is None:
            raise RuntimeError("closed hysteresis group resolved without an owning step")
        group.update(
            {
                "status": "interrupted",
                "terminal_reason": str(reason),
                "interrupted_at": _now_iso(),
                "restart_policy": "new_group_from_initiation_required",
            }
        )
        self._terminate_pending_group_steps(step.group_id, str(reason))
        self._audit(
            "closed_hysteresis_group_interrupted",
            step_id=step.step_id,
            payload={"group_id": step.group_id, "reason": str(reason)},
        )
        if persist:
            self._persist_plan()
        return True

    def prepare_operator_finalize(self, record: Dict[str, Any]) -> PressureSequenceStep:
        """Durably bind one early-finalize transaction before dataset commit."""

        step = self.current_step
        if step is None:
            raise ValueError("operator finalize requires an active pressure step")
        payload = dict(record or {})
        transaction_id = str(payload.get("operator_finalize_transaction_id") or "").strip()
        if not transaction_id:
            raise ValueError("operator finalize transaction id is required")
        existing_id = str(step.metadata.get("operator_finalize_transaction_id") or "")
        if existing_id and existing_id != transaction_id:
            raise ValueError("pressure step already owns another operator-finalize transaction")
        snapshot = self._capture_mutation_state()
        try:
            step.metadata.update(
                {
                    **payload,
                    "operator_finalize_transaction_id": transaction_id,
                    "operator_finalize_state": "prepared",
                    "operator_finalize_prepared_at": _now_iso(),
                }
            )
            self._audit(
                "operator_finalize_prepared",
                step_id=step.step_id,
                payload={"operator_finalize_transaction_id": transaction_id},
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def mark_operator_finalize_dataset_committed(self, record: Dict[str, Any]) -> PressureSequenceStep:
        """Record that dataset persistence succeeded so retries never write it twice."""

        step = self.current_step
        if step is None:
            raise ValueError("dataset-commit marker requires an active pressure step")
        payload = dict(record or {})
        transaction_id = str(payload.get("operator_finalize_transaction_id") or "").strip()
        if transaction_id != str(step.metadata.get("operator_finalize_transaction_id") or ""):
            raise ValueError("dataset-commit marker does not match the prepared transaction")
        snapshot = self._capture_mutation_state()
        try:
            step.metadata.update(
                {
                    "operator_finalize_state": "dataset_committed",
                    "operator_finalize_dataset_committed_at": _now_iso(),
                    "operator_finalize_dataset_result": dict(
                        payload.get("operator_finalize_dataset_result") or {}
                    ),
                }
            )
            self._audit(
                "operator_finalize_dataset_committed",
                step_id=step.step_id,
                payload={"operator_finalize_transaction_id": transaction_id},
            )
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return step

    def enter_startup_basis_hold(self, record: Dict[str, Any]) -> None:
        """Persist the operator-confirmation gate that follows a startup point."""

        payload = dict(record or {})
        snapshot = self._capture_mutation_state()
        try:
            self.plan.metadata.update(
                {
                    "basis_hold_pending": True,
                    "basis_hold_step_id": str(payload.get("step_id") or ""),
                    "basis_hold_oil_mbar": float(payload["basis_oil_mbar"]),
                    "basis_hold_water_mbar": float(payload["basis_water_mbar"]),
                    "basis_hold_entered_at": _now_iso(),
                }
            )
            self._audit("startup_basis_hold_entered", payload=payload)
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise

    def resume_startup_basis_hold(self) -> Dict[str, Any]:
        """Resume only the persisted hold gate; never resume pressure execution."""

        if self.plan.metadata.get("basis_hold_pending") is not True:
            raise ValueError("this run has no startup basis hold to resume")
        snapshot = self._capture_mutation_state()
        try:
            self.active = True
            self._audit("startup_basis_hold_resumed_after_restart")
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise
        return {
            "basis_oil_mbar": self.plan.metadata.get("basis_hold_oil_mbar"),
            "basis_water_mbar": self.plan.metadata.get("basis_hold_water_mbar"),
            "step_id": self.plan.metadata.get("basis_hold_step_id", ""),
        }

    def confirm_startup_basis_hold(self, *, note: str = "") -> None:
        if self.plan.metadata.get("basis_hold_pending") is not True:
            raise ValueError("startup basis hold is not pending")
        snapshot = self._capture_mutation_state()
        try:
            self.plan.metadata["basis_hold_pending"] = False
            self.plan.metadata["basis_hold_confirmed_at"] = _now_iso()
            self._audit("startup_basis_hold_confirmed", payload={"note": str(note or "")})
            self._persist_plan()
        except Exception:
            self._restore_mutation_state(snapshot)
            raise

    @property
    def current_step(self) -> Optional[PressureSequenceStep]:
        if not self.current_step_id:
            return None
        return self.plan.find_step(self.current_step_id)

    def summary(self) -> Dict[str, Any]:
        active_steps = self.plan.active_steps()
        current = self.current_step
        next_step = None
        for step in active_steps:
            if current is not None and step.step_id == current.step_id:
                continue
            next_step = step
            break
        builder_counts: Dict[str, int] = {}
        locked_groups = []
        for step in self.plan.steps:
            builder_counts[step.mode] = builder_counts.get(step.mode, 0) + 1
            if step.group_id and step.group_id not in locked_groups:
                locked_groups.append(step.group_id)
        done_steps = len([step for step in self.plan.steps if step.status == STATUS_DONE])
        excluded_steps = len([step for step in self.plan.steps if step.status == STATUS_EXCLUDED])
        interrupted_steps = len([step for step in self.plan.steps if step.status == STATUS_INTERRUPTED])
        operator_finalized_steps = len(
            [step for step in self.plan.steps if step.status == STATUS_OPERATOR_FINALIZED]
        )
        contract = contract_from_metadata(self.plan.metadata)
        applied_steps = len([
            step
            for step in self.plan.steps
            if bool((step.metadata or {}).get("pressure_applied"))
        ])
        return {
            "plan_id": self.plan.plan_id,
            "operator_pause": deepcopy(self.plan.metadata.get('operator_pause') or {}),
            "completed_at": str(self.plan.metadata.get('completed_at') or ''),
            "active": bool(self.active),
            "restart_preparation_available": bool(self._in_process_restart_staged and not self.active),
            "terminated": bool(self.terminated),
            "execution_phase": self._execution_phase(current, next_step),
            "current_step_id": self.current_step_id,
            "current_step": current.to_dict() if current is not None else None,
            "next_step": next_step.to_dict() if next_step is not None else None,
            "total_steps": len(self.plan.steps),
            "schema_version": self.plan.schema_version,
            "pressure_channel_configuration": channel_configuration_from_metadata(self.plan.metadata).to_dict(),
            "pressure_basis_mbar": basis_pressures_from_metadata(self.plan.metadata,
                channel_configuration_from_metadata(self.plan.metadata), fallback_oil=self.plan.basis_oil_mbar,
                fallback_water=self.plan.basis_water_mbar),
            "queued_steps": len(active_steps),
            "done_steps": done_steps,
            "excluded_steps": excluded_steps,
            "interrupted_steps": interrupted_steps,
            "operator_finalized_steps": operator_finalized_steps,
            "applied_steps": applied_steps,
            "builder_counts": builder_counts,
            "locked_groups": locked_groups,
            "basis_oil_mbar": self.plan.basis_oil_mbar,
            "basis_water_mbar": self.plan.basis_water_mbar,
            "auto_advance_enabled": bool(self.plan.auto_advance_enabled),
            "startup_block_reason": self.startup_execution_block_reason(),
            "automatic_liquid_path": dict(self.plan.metadata.get("automatic_liquid_path") or {}),
            "liquid_path_ready": self.automatic_liquid_path_ready() or self.plan.metadata.get("manual_priming_confirmed") is True,
            "manual_priming_required": bool(contract and contract.manual_priming_required),
            "manual_priming_confirmed": self.plan.metadata.get("manual_priming_confirmed") is True,
            "manual_priming_confirmed_at": str(self.plan.metadata.get("manual_priming_confirmed_at") or ""),
            "plan_source": self.plan.metadata.get("source", ""),
            "study_kind": self.plan.metadata.get("study_kind", ""),
            "source_template_plan_id": self.plan.metadata.get(
                "source_template_plan_id", ""
            ),
            "source_template_sha256": self.plan.metadata.get(
                "source_template_sha256",
                self.plan.metadata.get("canonical_plan_sha256", ""),
            ),
            "workflow_profile_id": contract.profile_id if contract is not None else "",
            "template_name": self.plan.metadata.get("template_name", ""),
            "source_template_path": self.plan.metadata.get("source_template_path", ""),
            "template_open_status": self.template_open_status.get("status", ""),
            "template_open_message": self.template_open_status.get("message", ""),
            "template_open_path": self.template_open_status.get("template_path", ""),
            "template_load_warning": self.template_open_status.get("warning", ""),
            "can_load_template": not self.template_load_block_reason(),
            "template_load_block_reason": self.template_load_block_reason(),
            "builder_mode": str(self.plan.metadata.get("builder_mode") or ""),
            "basis_confirmed": self.plan.metadata.get("basis_confirmed") is True,
            "basis_confirmed_at": str(self.plan.metadata.get("basis_confirmed_at") or ""),
            "basis_confirmation_required": bool(
                self.plan.metadata.get("basis_confirmation_required")
                or str(self.plan.metadata.get("builder_mode") or "")
                in {MODE_STARTUP, MODE_STEP}
            ),
            "basis_reconfirm_allowed": self.pause_basis_reconfirmation_pending() or (not self.active
            and all(
                step.status in {STATUS_PENDING, STATUS_EXCLUDED}
                for step in self.plan.steps
            )),
            "steps": [step.to_dict() for step in self.plan.steps],
            "basis_hold_pending": self.plan.metadata.get("basis_hold_pending") is True,
            "basis_hold_step_id": str(self.plan.metadata.get("basis_hold_step_id") or ""),
            "basis_hold_oil_mbar": self.plan.metadata.get("basis_hold_oil_mbar"),
            "basis_hold_water_mbar": self.plan.metadata.get("basis_hold_water_mbar"),
            "basis_hold_mode": str(self.plan.metadata.get("basis_hold_mode") or ""),
            "pressure_sequence_mode": str(self.plan.metadata.get("pressure_sequence_mode") or ""),
            "closed_hysteresis_groups": deepcopy(self._closed_hysteresis_groups()),
            "closed_hysteresis_group": deepcopy(
                self._closed_group_for_step(current)
                or self._closed_group_for_step(next_step)
                or next(iter(self._closed_hysteresis_groups().values()), {})
            ),
            "run_id": self.run_id,
        }

    def sequence_preview(self, *, limit: int = 12) -> Dict[str, Any]:
        """Return a compact operator-facing preview of queued pressure steps."""
        active_steps = self.plan.active_steps()
        shown_steps = []
        for index, step in enumerate(active_steps[: max(0, int(limit))], start=1):
            shown_steps.append(
                {
                    "index": index,
                    "step_id": step.step_id,
                    "mode": step.mode,
                    "completion_policy": step.completion_policy,
                    "condition_duration_sec": step.condition_duration_sec,
                    "step_purpose": step.step_purpose,
                    "acquisition_policy": step.acquisition_policy,
                    "metadata": dict(step.metadata),
                    "target_oil_mbar": float(step.target_oil_mbar),
                    "target_water_mbar": float(step.target_water_mbar),
                    "status": step.status,
                    "locked_group": bool(step.locked_group),
                    "group_id": step.group_id or "",
                    "segment_id": str((step.metadata or {}).get("segment_id") or ""),
                    "visit_index": int((step.metadata or {}).get("visit_index", 1) or 1),
                    "pressure_sequence_mode": str(
                        (step.metadata or {}).get("pressure_sequence_mode") or ""
                    ),
                }
            )
        return {
            "plan_id": self.plan.plan_id,
            "total_active_steps": len(active_steps),
            "shown_count": len(shown_steps),
            "steps": shown_steps,
        }

    def _audit(self, event: str, *, step_id: Optional[str] = None, payload: Optional[Dict[str, Any]] = None) -> None:
        if self.audit_logger is not None:
            self.audit_logger.append(event, step_id=step_id, payload=payload)
        if self.study_audit_logger is not None:
            self.study_audit_logger.append(event, step_id=step_id, payload=payload)

    def set_pressure_trace_reference(self, reference: str) -> None:
        """Bind workflow evidence to the active run-local pressure trace."""

        normalized = str(reference or "pressure_trace_v2.csv").replace("\\", "/")
        relative = Path(normalized)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("pressure trace reference must be dataset-relative")
        scope = "run_scoped" if len(relative.parts) > 1 else "dataset_root"
        self.plan.metadata["pressure_trace_reference"] = normalized
        self.plan.metadata["pressure_trace_reference_scope"] = scope
        for step in self.plan.steps:
            if str((step.metadata or {}).get("workflow_kind") or ""):
                step.metadata["pressure_trace_reference"] = normalized
                step.metadata["pressure_trace_reference_scope"] = scope
        self._persist_plan()

    def _prepare_workflow_evidence(
        self,
        context: Dict[str, Any],
    ) -> None:
        """Freeze evidence using only the validated plan-level workflow contract."""

        contract = contract_from_metadata(self.plan.metadata)
        if not self.output_dir or contract is None:
            return
        source_template_sha256 = str(
            self.plan.metadata.get("source_template_sha256")
            or self.plan.metadata.get("canonical_plan_sha256")
            or ""
        )
        study_run_id = str(
            self.plan.metadata.get("workflow_run_id")
            or self.plan.metadata.get("study_run_id")
            or self.run_id
            or self.plan.plan_id
        )
        stored_evidence_ref = str(
            self.plan.metadata.get("workflow_evidence_dir")
            or self.plan.metadata.get("study_evidence_dir")
            or ""
        ).strip()
        output_root = self.output_dir.resolve()
        if stored_evidence_ref:
            relative_evidence = Path(stored_evidence_ref)
            if relative_evidence.is_absolute() or ".." in relative_evidence.parts:
                raise RuntimeError("workflow evidence reference must stay under output root")
            dated_root = (output_root / relative_evidence).resolve()
            try:
                dated_root.relative_to(output_root)
            except ValueError as exc:
                raise RuntimeError(
                    "workflow evidence reference escaped output root"
                ) from exc
        else:
            dated_root = (
                output_root
                / Path(contract.evidence_namespace)
                / time.strftime("%Y-%m-%d")
                / study_run_id
            )
        dated_root.mkdir(parents=True, exist_ok=True)
        relative_root = dated_root.relative_to(output_root)
        pressure_trace_reference = str(
            self.plan.metadata.get("pressure_trace_reference")
            or "pressure_trace_v2.csv"
        )
        pressure_trace_scope = str(
            self.plan.metadata.get("pressure_trace_reference_scope")
            or (
                "run_scoped"
                if len(Path(pressure_trace_reference).parts) > 1
                else "dataset_root"
            )
        )
        self.plan.metadata.update(
            {
                "study_run_id": study_run_id,
                "workflow_run_id": study_run_id,
                "study_evidence_dir": str(relative_root),
                "workflow_evidence_dir": str(relative_root),
                "pressure_trace_reference": pressure_trace_reference,
                "pressure_trace_reference_scope": pressure_trace_scope,
            }
        )
        for step in self.plan.steps:
            if str((step.metadata or {}).get("workflow_kind") or ""):
                step.metadata["study_run_id"] = study_run_id
                step.metadata["workflow_run_id"] = study_run_id
                step.metadata["study_evidence_dir"] = str(relative_root)
                step.metadata["workflow_evidence_dir"] = str(relative_root)
                step.metadata["pressure_trace_reference"] = pressure_trace_reference
                step.metadata["pressure_trace_reference_scope"] = pressure_trace_scope
        if source_template_sha256:
            self.plan.metadata["source_template_sha256"] = source_template_sha256
        frozen_plan_path = dated_root / "frozen_pressure_sequence_plan.json"
        manifest_path = dated_root / "study_manifest.json"
        step_summary_path = dated_root / "step_summary.jsonl"

        if manifest_path.exists():
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            existing_plan_id = str(existing.get("plan_id") or "")
            existing_run_id = str(
                existing.get("workflow_run_id")
                or existing.get("study_run_id")
                or ""
            )
            existing_hash = str(existing.get("canonical_plan_sha256") or "")
            if existing_plan_id and existing_plan_id != self.plan.plan_id:
                raise RuntimeError(
                    "existing workflow manifest belongs to a different plan identity"
                )
            if existing_run_id and existing_run_id != study_run_id:
                raise RuntimeError(
                    "existing workflow manifest belongs to a different run identity"
                )
            if not existing_hash:
                raise RuntimeError("existing workflow manifest has no frozen plan hash")
            if not frozen_plan_path.is_file():
                raise RuntimeError("existing workflow manifest has no frozen plan file")
            frozen_plan = PressureSequencePlan.load_json(frozen_plan_path)
            frozen_hash = canonical_plan_sha256(frozen_plan)
            if frozen_hash != existing_hash:
                raise RuntimeError(
                    "existing workflow frozen plan does not match its manifest"
                )

            # A workflow manifest is immutable start evidence. Later steps and
            # audited run-level settings legitimately mutate the live plan, so
            # continuation must bind the existing evidence instead of freezing
            # the current runtime snapshot again.
            self.study_audit_logger = PressureSequenceAuditLogger(
                dated_root / "workflow_events.jsonl",
                plan_id=self.plan.plan_id,
            )
            self.study_manifest_path = manifest_path
            self.study_step_summary_path = step_summary_path
            return

        # The reusable template and this run-local execution snapshot are
        # different artifacts. Freeze and fingerprint the actual snapshot that
        # will be executed so the manifest hash can be independently verified.
        self.plan.metadata["canonical_plan_sha256"] = canonical_plan_sha256(self.plan)
        self.plan.save_json(frozen_plan_path)
        self.study_audit_logger = PressureSequenceAuditLogger(
            dated_root / "workflow_events.jsonl",
            plan_id=self.plan.plan_id,
        )
        self.study_manifest_path = manifest_path
        self.study_step_summary_path = step_summary_path
        manifest_payload = {
                "schema_version": 1,
                "study_kind": self.plan.metadata.get("study_kind"),
                "workflow_kind": contract.workflow_kind,
                "profile_id": contract.profile_id,
                "study_run_id": study_run_id,
                "workflow_run_id": study_run_id,
                "plan_id": self.plan.plan_id,
                "canonical_plan_sha256": self.plan.metadata.get("canonical_plan_sha256", ""),
                "source_template_sha256": self.plan.metadata.get(
                    "source_template_sha256", ""
                ),
                "status": "started",
                "started_at": _now_iso(),
                "replicate_semantics": self.plan.metadata.get("replicate_semantics", ""),
                "pressure_trace_reference": pressure_trace_reference,
                "pressure_trace_reference_scope": pressure_trace_scope,
                "active_calibration_snapshot_id": context.get(
                    "active_calibration_snapshot_id", ""
                ),
                "configuration_fingerprint": context.get("configuration_fingerprint", ""),
                "operator_id": context.get("operator_id", ""),
                "chip_id": context.get("chip_id", ""),
                "fluid_system_id": context.get("fluid_system_id", ""),
                "claim_boundary": contract.claim_boundary,
                "campaign_eligible": contract.campaign_eligible,
                "manual_priming_confirmed": bool(
                    self.plan.metadata.get("manual_priming_confirmed", False)
                ),
                "manual_priming_confirmed_at": self.plan.metadata.get(
                    "manual_priming_confirmed_at", ""
                ),
                "automatic_liquid_path": dict(self.plan.metadata.get("automatic_liquid_path") or {}),
                "effective_value_sources": dict(
                    self.plan.metadata.get("effective_value_sources") or {}
                ),
                "automation_elapsed_includes_pauses": True,
                "step_summary_reference": "step_summary.jsonl",
            }
        self._write_json_atomic(self.study_manifest_path, manifest_payload)

    # Kept for internal compatibility while callers migrate to workflow naming.
    def _prepare_study_evidence(self, context: Dict[str, Any]) -> None:
        self._prepare_workflow_evidence(context)

    def _append_study_step_summary(self, step: PressureSequenceStep) -> None:
        path = self.study_step_summary_path
        if path is None:
            return
        metadata = dict(step.metadata or {})
        payload = {
            "recorded_at": _now_iso(),
            "plan_id": self.plan.plan_id,
            "study_run_id": self.plan.metadata.get("study_run_id", ""),
            "step_id": step.step_id,
            "status": step.status,
            "step_purpose": step.step_purpose,
            "acquisition_policy": step.acquisition_policy,
            "target_oil_mbar": float(step.target_oil_mbar),
            "target_water_mbar": float(step.target_water_mbar),
            "block_id": metadata.get("block_id", ""),
            "cycle_id": metadata.get("cycle_id", ""),
            "basis_wait_min": metadata.get("basis_wait_min"),
            "execution_order": metadata.get("execution_order"),
            "campaign_eligible": bool(metadata.get("campaign_eligible", False)),
            "done_at": metadata.get("done_at", ""),
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _append_study_step_summary_best_effort(
        self,
        step: PressureSequenceStep,
    ) -> None:
        """Refresh a derived summary only after the authoritative plan commits."""

        try:
            self._append_study_step_summary(step)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            print(
                "[PressureSequence] WARNING: study step summary refresh failed; "
                f"the authoritative plan remains saved ({message})"
            )
            try:
                self._audit(
                    "study_step_summary_refresh_failed",
                    step_id=step.step_id,
                    payload={"error": message},
                )
            except Exception:
                pass

    def _update_study_manifest(self, status: str, *, extra: Optional[Dict[str, Any]] = None) -> None:
        path = self.study_manifest_path
        if path is None or not path.exists():
            return
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload.update(dict(extra or {}))
        payload["status"] = str(status)
        payload[f"{status}_at"] = _now_iso()
        self._write_json_atomic(path, payload)

    @staticmethod
    def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _persist_plan(self, *, refresh_transition: bool = True, post_commit_warnings: Optional[List[str]] = None) -> None:
        if self.plan_path is not None:
            self.plan.save_json(self.plan_path)
        if (
            self.compatibility_plan_path is not None
            and self.compatibility_plan_path != self.plan_path
        ):
            try:
                self.plan.save_json(self.compatibility_plan_path)
            except Exception as exc:
                if post_commit_warnings is None or self.plan_path is None:
                    raise
                post_commit_warnings.append(f"compatibility plan copy failed: {type(exc).__name__}: {exc}")
        if not refresh_transition:
            self._transition_metadata_dirty = True
            return
        try:
            self._persist_transition_metadata()
            self._transition_metadata_dirty = False
        except Exception as exc:
            if post_commit_warnings is not None:
                post_commit_warnings.append(f"transition metadata refresh failed: {type(exc).__name__}: {exc}")
            # Transition metadata is a reproducible projection of the plan.
            # Keep the last valid projection instead of rolling back an
            # already-committed authoritative plan.
            print(
                "[PressureSequence] WARNING: transition metadata refresh failed; "
                f"the authoritative plan remains saved ({type(exc).__name__}: {exc})"
            )
            try:
                self._audit(
                    "transition_metadata_refresh_failed",
                    payload={"error_type": type(exc).__name__, "error": str(exc)},
                )
            except Exception:
                pass

    def _persist_transition_metadata(self) -> None:
        if self.transition_metadata_path is not None:
            write_pressure_transition_metadata(self.plan, self.transition_metadata_path)
        if (
            self.compatibility_transition_metadata_path is not None
            and self.compatibility_transition_metadata_path != self.transition_metadata_path
        ):
            write_pressure_transition_metadata(
                self.plan,
                self.compatibility_transition_metadata_path,
            )

    def _capture_mutation_state(self) -> Dict[str, Any]:
        """Capture enough state to roll back a failed critical persistence mutation."""

        return {
            "plan": deepcopy(self.plan.to_dict()),
            "active": bool(self.active),
            "terminated": bool(self.terminated),
            "current_step_id": self.current_step_id,
            "in_process_restart_staged": bool(self._in_process_restart_staged),
        }

    def _restore_mutation_state(self, snapshot: Dict[str, Any]) -> None:
        restored = PressureSequencePlan.from_dict(dict(snapshot["plan"]))
        existing = {step.step_id: step for step in self.plan.steps}
        restored_steps = []
        for restored_step in restored.steps:
            current = existing.get(restored_step.step_id)
            if current is None:
                current = restored_step
            else:
                current.__dict__.clear()
                current.__dict__.update(deepcopy(restored_step.__dict__))
            restored_steps.append(current)
        self.plan.plan_id = restored.plan_id
        self.plan.basis_oil_mbar = restored.basis_oil_mbar
        self.plan.basis_water_mbar = restored.basis_water_mbar
        self.plan.schema_version = restored.schema_version
        self.plan.auto_advance_enabled = restored.auto_advance_enabled
        self.plan.created_at = restored.created_at
        self.plan.metadata = deepcopy(restored.metadata)
        self.plan.steps[:] = restored_steps
        self.active = bool(snapshot["active"])
        self.terminated = bool(snapshot["terminated"])
        self.current_step_id = snapshot["current_step_id"]
        self._in_process_restart_staged = bool(
            snapshot.get("in_process_restart_staged", False)
        )

    def _execution_phase(
        self,
        current: Optional[PressureSequenceStep],
        next_step: Optional[PressureSequenceStep],
    ) -> str:
        if self.terminated:
            return "TERMINATED"
        if current is not None:
            metadata = current.metadata or {}
            if metadata.get("pressure_applied") is True:
                return "APPLIED"
            if metadata.get("operator_confirmed_for_transition") is True:
                return "CONFIRMED"
            return "CONFIRM"
        if next_step is not None:
            return "READY"
        if self.plan.steps:
            return "COMPLETE"
        return "EMPTY"

    def _activate_next_step(self, *, confirmation_source="internal") -> Optional[PressureSequenceStep]:
        for step in self.plan.active_steps():
            if step.metadata.get('queue_handoff') == 'manual' and confirmation_source != 'operator':
                raise RuntimeError('Queue handoff requires explicit operator confirmation; cleaning/refill must use pause and preparation first')
            if step.metadata.get('queue_handoff') == 'manual':
                step.metadata['queue_handoff_confirmed_at'] = _now_iso()
                self._audit('queue_manual_handoff_confirmed', step_id=step.step_id,
                            payload={'entry_id': step.metadata.get('queue_entry_id'),
                                     'history_continuity': 'not_inferred'})
            if step.status == STATUS_ACTIVE:
                self.current_step_id = step.step_id
                return step
            step.status = STATUS_ACTIVE
            step.metadata["activated_at"] = _now_iso()
            self.current_step_id = step.step_id
            self._audit("step_activated", step_id=step.step_id)
            return step
        return None


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
