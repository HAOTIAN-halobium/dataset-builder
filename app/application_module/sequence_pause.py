"""Operator-supervised fixed-path pauses; the existing executor still owns steps.

The plan holds the checkpoint. No pressure, video or duration is resumed from
an old process. A selected template supplies preparation rows without guessing
new scientific parameters.
"""
from copy import deepcopy
from pathlib import Path
import time
from uuid import uuid4

from automation_module.sequences.pressure_sequence import PressureSequencePlan, clone_step_for_template
from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata
from runtime_module.workflow_state import STATE_OPERATOR_FINALIZING, STATE_MANUAL_CAPTURE_READY
from data_module.point_commit_transaction import STAGE_COMMITTED


class SequencePause:
    def __init__(self, controller, flow, pressure, *, check_resume, fault, available=lambda: True):
        self.controller = controller
        self.flow = flow
        self.pressure = pressure
        self.check_resume = check_resume
        self.fault = fault
        self.available = available
        self.zero_checked_here = False
        self.closed_here = False
        self.last_error = ''
        if self.record.get('phase') in {'requested', 'closing'}:
            self.controller.plan.metadata['operator_pause']['phase'] = 'restart_review'
            self.last_error = 'Interrupted save or active point requires transaction review; no automatic retake.'
        elif self.record.get('phase') == 'continued' and not controller._in_process_restart_staged:
            ids = self.record.get('inserted_step_ids') or []
            staged = [step for step in controller.plan.steps if step.step_id in ids]
            if ids and len(staged) == len(ids) and all(step.status == 'pending' for step in staged):
                controller.plan.metadata['operator_pause']['phase'] = 'restart_staged'
                controller.plan.metadata['operator_pause']['reuse_staged'] = True

    @property
    def record(self):
        return self.controller.plan.metadata.get('operator_pause') or {}

    @property
    def blocking(self):
        return self.record.get('phase') not in {None, 'cancelled', 'continued', 'requested'}

    def save(self, phase, **values):
        record = dict(self.record, phase=phase, **values)
        record.setdefault('events', [])
        record['events'] = [*record['events'], dict(phase=phase, wall_time=time.time())]
        self.controller.plan.metadata['operator_pause'] = record
        self.controller._persist_plan()

    def eligible(self):
        step = self.controller.current_step
        contract = ((step.metadata.get('queue_source_workflow_contract') if step else None)
                    or self.controller.plan.metadata.get('workflow_execution_contract') or {})
        supported = not contract or contract.get('workflow_kind') in {
            'predeclared_pressure_path', 'predeclared_pressure_path_supplement', 'predeclared_closed_pressure_path', 'template_queue'}
        return bool(self.available() and not self.blocking and not self.last_error and step
                    and supported
                    and step.status == 'active' and step.mode == 'custom'
                    and step.acquisition_policy != 'evidence_only'
                    and (step.completion_policy == 'fixed_duration' or (
                        getattr(self.flow, 'active_completion_policy', None) == 'fixed_duration'
                        and (getattr(self.flow, 'production_experience_decision', {}) or {}).get('measurement_suppressed')))
                    and not self.flow.control_stop_context
                    and not self.flow.emergency_stop_reason_pending
                    and self.flow.intake_mode == 'AUTO')

    def request(self, kind):
        if kind not in {'after_point', 'retake'} or not self.eligible():
            raise RuntimeError('Pause is available only during an active fixed-duration production point')
        if self.record.get('phase') == 'requested':
            raise RuntimeError('A pause is already requested; cancel it before changing the request')
        step = self.controller.current_step
        previous = deepcopy(self.record)
        if previous:
            self.controller.plan.metadata.setdefault('operator_pause_history', []).append(previous)
        self.controller.plan.metadata['operator_pause'] = dict(phase='requested', pause_id=uuid4().hex, kind=kind, step_id=step.step_id,
                  point_id=str(self.flow.writer.current_point_id),
                  seq_id=str(self.flow.writer.current_seq_id),
                  transaction_id=str(self.flow.writer.current_transaction_id or ''),
                  auto_advance_before=bool(self.controller.plan.auto_advance_enabled))
        if kind == 'retake':
            self.begin_zero()
        else:
            self.save('requested')

    def cancel_request(self):
        if self.record.get('phase') != 'requested' or self.record.get('kind') != 'after_point':
            raise RuntimeError('Only a pending pause-after-point request can be cancelled')
        self.save('cancelled')

    def point_completed(self, step):
        if self.record.get('phase') != 'requested' or self.record.get('step_id') != step.step_id:
            return False
        # Called only after the writer commit and the plan's done marker succeed.
        if not any(item.status == 'pending' for item in self.controller.plan.steps):
            self.save('cancelled', reason='No remaining step; normal terminal handling retained')
            return False
        self.begin_zero()
        return True

    def begin_zero(self):
        self.flow.auto_advance_pending = {}
        self.flow.condition_timer.pause()
        # Make advancement impossible even if checkpoint persistence fails.
        self.controller.plan.metadata['operator_pause']['phase'] = 'closing'
        self.controller.plan.auto_advance_enabled = False
        self.close_deadline = time.monotonic() + 3.0
        self.pressure.monitor_zero = True
        errors = []
        try:
            self.pressure.stop('Operator pause: zero pressure before refill')
        except Exception as exc:
            errors.append(exc)
        self.flow.auto_state = STATE_OPERATOR_FINALIZING
        # Both streams are deliberately draining; inactivity is expected now.
        # Recorder errors are still checked by the normal health/finalization path.
        self.flow.recording_expected_active = False
        for recorder in (self.flow.recorder_ui, self.flow.recorder_raw):
            try:
                recorder.request_stop()
            except Exception as exc:
                errors.append(exc)
        try:
            self.flow._set_worker_analysis_enabled(False, reason='operator_pause')
            self.save('closing')
        except Exception as exc:
            errors.append(exc)
        if errors:
            self.last_error = '; '.join(str(error) for error in errors)
            self.fault(errors[0])
            return
        self.flow.set_status_message('Pause: checking zero pressure and closing recordings.', duration_sec=3600.)

    def tick(self):
        if self.record.get('phase') != 'closing' or self.last_error:
            return
        try:
            if not all(recorder.stop_ready() for recorder in (self.flow.recorder_ui, self.flow.recorder_raw)):
                if time.monotonic() >= self.close_deadline:
                    raise RuntimeError('Recording drain pending after ownership timeout; review finalization')
                return
            self.flow.stop_active_recording()
            if self.record.get('kind') == 'retake':
                step = self.controller.current_step
                if step is None or step.step_id != self.record['step_id']:
                    raise RuntimeError('The interrupted step changed; reconcile the checkpoint before continuing')
                transaction_id = self.flow.writer.current_transaction_id
                journal = self.flow.writer.commit_journal.read(transaction_id) if transaction_id else None
                if journal and journal.get('stage') == STAGE_COMMITTED:
                    raise RuntimeError('Point already committed; reconcile plan progress before choosing a retake')
                self.flow.writer.update_current_point_metadata({
                    'interruption_reason': 'operator_pause_retake',
                    'operator_pause_id': self.record['pause_id'],
                    'condition_timer': self.flow.condition_timer.snapshot()})
                self.flow._finalize_generation_provenance('operator_pause_retake')
                self.flow.writer.abort_sequence()
                step.status = 'interrupted'
                step.metadata.update(outcome_code='interrupted', interruption_reason='operator_pause_retake',
                                     interrupted_point_id=self.record['point_id'],
                                     operator_pause_id=self.record['pause_id'])
            self.controller.current_step_id = None
            self.controller.active = False
            self.controller.plan.metadata.pop('automatic_liquid_path', None)
            self.controller.plan.metadata['manual_priming_confirmed'] = False
            self.controller.plan.metadata['basis_confirmed'] = False
            self.closed_here = True
            self.save('zero_observation')
            self.flow.set_status_message('Recordings closed. Wait for valid zero, then observe and confirm refill.', duration_sec=3600.)
        except Exception as exc:
            self.last_error = f'{type(exc).__name__}: {exc}'
            # Latch once. Safety stop remains independent of disk/cleanup errors.
            self.fault(exc)

    def confirm_refill(self):
        if not self.available():
            raise RuntimeError('Live is ending or unavailable; finish safe release first')
        if self.record.get('phase') != 'zero_observation' or not self.closed_here:
            raise RuntimeError('Recheck the interrupted run and recording finalization before refill')
        if self.last_error:
            raise RuntimeError(self.last_error)
        self.pressure.require_current_zero()
        self.zero_checked_here = True
        self.save('refill_confirmed')
        self.flow.set_status_message('Refill confirmed. Select an approved preparation path; pressure remains zero.', duration_sec=3600.)

    def recheck_after_restart(self):
        if not self.available():
            raise RuntimeError('Live is ending or unavailable')
        if not self.blocking or self.closed_here:
            raise RuntimeError('No saved pause requires restart checks')
        # A mid-save interruption is intentionally not guessed to be complete.
        if self.record.get('phase') not in {'zero_observation', 'refill_confirmed', 'restart_staged'}:
            raise RuntimeError('Interrupted save requires transaction review; automatic retake is blocked')
        if any(r.is_recording for r in (self.flow.recorder_ui, self.flow.recorder_raw)):
            raise RuntimeError('Finish the active recording first')
        self.pressure.monitor_zero = True
        self.pressure.stop('Recheck saved pause at zero; no production target is replayed')
        self.closed_here = True
        self.save('zero_observation')

    def preparation(self, path):
        plan = PressureSequencePlan.load_json(Path(path))
        if channel_configuration_from_metadata(plan.metadata).to_dict() != channel_configuration_from_metadata(self.controller.plan.metadata).to_dict():
            raise ValueError('Preparation channels differ from the confirmed production mapping')
        rows = []
        for step in plan.steps:
            if step.status == 'excluded':
                continue
            if step.acquisition_policy != 'evidence_only':
                break
            if (step.status != 'pending' or step.step_purpose not in {'conditioning', 'basis_wait'}
                    or step.completion_policy not in {'fixed_duration', 'pressure_ready'}):
                raise ValueError('Select a preparation prefix without a terminal or scientific data point')
            rows.append(step)
        if not rows:
            raise ValueError('Selected template has no supported preparation prefix')
        return rows

    def resume(self, path, *, approved=False):
        if not self.available():
            raise RuntimeError('Live is ending or unavailable')
        if not approved or not self.zero_checked_here or self.record.get('phase') != 'refill_confirmed':
            raise RuntimeError('Confirm refill at valid zero pressure and explicitly approve a preparation path first')
        self.pressure.require_current_zero()
        rows = self.preparation(path)
        self.check_resume()
        controller = self.controller
        saved = controller._capture_mutation_state()
        try:
            if self.record.get('reuse_staged'):
                if Path(path).resolve() != Path(self.record['preparation_source']).resolve():
                    raise ValueError('Reconfirm the already staged preparation template; no duplicate path will be inserted')
                if self.record.get('preparation_steps') != [row.to_dict() for row in rows]:
                    raise ValueError('Preparation template changed after staging; review the saved path before continuing')
                ids = self.record['inserted_step_ids']
                staged = [step for step in controller.plan.steps if step.step_id in ids]
                if len(staged) != len(ids) or any(step.status != 'pending' for step in staged):
                    raise RuntimeError('Staged recovery has executed or changed; review saved progress before continuing')
                controller._in_process_restart_staged = True
                controller.plan.metadata.update(basis_confirmed=False, manual_priming_confirmed=False)
                self.save('continued', reuse_staged=False)
                self._ready_for_preview()
                return
            identifier = self.record['pause_id'][:12]
            additions = []
            for index, source in enumerate(rows):
                clone = clone_step_for_template(source)
                clone.step_id = f'pause_{identifier}_prep_{index + 1}'
                clone.metadata.update(operator_pause_id=self.record['pause_id'],
                                      preparation_source=str(Path(path).resolve()),
                                      preparation_source_step_id=source.step_id)
                additions.append(clone)
            original = next(s for s in controller.plan.steps if s.step_id == self.record['step_id'])
            if self.record['kind'] == 'retake':
                if original.status != 'interrupted':
                    raise RuntimeError('Original attempt is not interrupted; refusing duplicate retake')
                clone = clone_step_for_template(original)
                clone.step_id = f'{original.step_id}_retake_{identifier}'
                clone.metadata.update(operator_pause_id=self.record['pause_id'],
                                      retake_of_step_id=original.step_id,
                                      retake_of_point_id=self.record['point_id'])
                additions.append(clone)
            position = controller.plan.steps.index(original) + 1
            next_pending = next((s for s in controller.plan.steps[position:] if s.status == 'pending'), None)
            for index, step in enumerate(additions):
                successor = additions[index+1] if index+1 < len(additions) else next_pending
                step.metadata.update(pressure_plan_node_id=step.step_id,
                                     pressure_plan_next_node_id=successor.step_id if successor else None)
            for step in controller.plan.steps[position:]:
                if step.status == 'pending':
                    step.metadata.update(operator_pause_id=self.record['pause_id'],
                                         resumed_after_point_id=self.record['point_id'])
            for step in additions + [s for s in controller.plan.steps[position:] if s.status == 'pending']:
                step.metadata.update(resume_segment_id='pause_' + identifier, campaign_eligible=False)
                if step.metadata.get('cycle_id'):
                    step.metadata['source_cycle_id'] = step.metadata['cycle_id']
                    step.metadata['cycle_id'] = str(step.metadata['cycle_id']) + '_pause_' + identifier
                if step.group_id:
                    step.metadata['source_group_id'] = step.group_id
                    step.group_id = str(step.group_id) + '_pause_' + identifier
            controller.plan.steps[position:position] = additions
            controller.current_step_id = None
            controller.active = False
            controller._in_process_restart_staged = True
            controller.plan.auto_advance_enabled = bool(self.record['auto_advance_before'])
            # Basis/liquid-path confirmations are still owned by the existing editor.
            self.save('continued', preparation_source=str(Path(path).resolve()),
                      preparation_steps=[row.to_dict() for row in rows],
                      inserted_step_ids=[s.step_id for s in additions])
        except Exception:
            controller._restore_mutation_state(saved)
            raise
        self._ready_for_preview()

    def _ready_for_preview(self):
        self.pressure.monitor_zero = False
        self.flow.reset_sequence_analysis_state()
        self.flow.intake_mode = 'MANUAL'
        self.flow.auto_state = STATE_MANUAL_CAPTURE_READY
        self.flow.set_status_message('Recovery path staged. Confirm run basis and liquid path in Prepare, then preview and execute.', duration_sec=3600.)

    def view(self):
        return dict(self.record, blocking=self.blocking, eligible=self.eligible(),
                    restart_recheck_required=self.blocking and not self.closed_here,
                    error=self.last_error)
