"""Schedule separate template executions; never concatenate their pressure rows."""
from copy import deepcopy
import json
import math
from pathlib import Path
from uuid import uuid4

from automation_module.sequences.pressure_sequence import PressureSequencePlan
from automation_module.sequences.pressure_channel_configuration import (
    channel_configuration_from_metadata, basis_pressures_from_metadata,
    target_pressures_from_metadata,
)
from config.user_storage import writable_path


class PressureTemplateQueue:
    def __init__(self, output, *, load_entry, current_controller, start_entry, failure_reason, pause_active):
        self.output = writable_path(output)
        self.load_entry, self.current_controller, self.start_entry = load_entry, current_controller, start_entry
        self.failure_reason, self.pause_active = failure_reason, pause_active
        self.state = 'empty'
        self.entries = []
        self.index = 0
        self.message = ''
        self.queue_id = ''
        self.folder = None

    def view(self):
        return dict(queue_id=self.queue_id, state=self.state, index=self.index, count=len(self.entries),
                    message=self.message, entries=deepcopy(self.entries))

    def save(self):
        if self.folder:
            target = self.folder / 'queue_execution.json'
            temporary = target.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.view(),ensure_ascii=False,indent=2),encoding='utf-8')
            temporary.replace(target)

    @staticmethod
    def handoff_targets(previous, following):
        configuration = channel_configuration_from_metadata(following.metadata)
        basis = basis_pressures_from_metadata(following.metadata, configuration,
            fallback_oil=following.basis_oil_mbar, fallback_water=following.basis_water_mbar)
        if previous.metadata.get('queue_handoff_pressure_policy') != 'completed_final_target':
            return basis
        contract = previous.metadata.get('workflow_execution_contract') or {}
        if contract.get('terminal_action') != 'continue_plan' or not previous.steps:
            raise ValueError('Final-target handoff requires an explicit continuing endpoint')
        first = following.steps[0] if following.steps else None
        if (first is None or first.mode != 'custom' or first.step_purpose != 'conditioning'
                or first.acquisition_policy != 'evidence_only'
                or first.completion_policy != 'fixed_duration'):
            raise ValueError('Final-target handoff requires the next template to start with timed conditioning')
        last = previous.steps[-1]
        return target_pressures_from_metadata(last.metadata, configuration,
            fallback_oil=last.target_oil_mbar, fallback_water=last.target_water_mbar)

    @staticmethod
    def confirm_handoff(previous, controller, *, read_pressure, tolerance, handoff, initialization_id):
        if (previous.active or previous.terminated or previous.current_step_id is not None
                or not previous.plan.metadata.get('completed_at')):
            raise RuntimeError('Previous template has not finished saving')
        final_target = previous.plan.metadata.get('queue_handoff_pressure_policy') == 'completed_final_target'
        if final_target and any(s.status != 'done' for s in previous.plan.steps):
            raise RuntimeError('Final-target handoff requires all source rows to be completed')
        targets = PressureTemplateQueue.handoff_targets(previous.plan, controller.plan)
        actual = {name: float(read_pressure(name)) for name in targets}
        if (not math.isfinite(tolerance) or tolerance < 0
                or any(not math.isfinite(value) or not math.isfinite(actual[name])
                       or abs(actual[name]-value) > tolerance for name, value in targets.items())):
            raise RuntimeError('Queue handoff requires verified ' + ('final target pressure' if final_target else 'basis pressure'))
        configuration = channel_configuration_from_metadata(controller.plan.metadata)
        basis = basis_pressures_from_metadata(controller.plan.metadata, configuration,
            fallback_oil=controller.plan.basis_oil_mbar, fallback_water=controller.plan.basis_water_mbar)
        at_basis = all(abs(actual[name]-value) <= tolerance for name, value in basis.items())
        controller.plan.metadata.update(
            basis_confirmation_required=not final_target, basis_confirmed=at_basis,
            manual_priming_confirmed=True, queue_preceding_pressure_run_id=previous.run_id,
            queue_handoff_evidence=dict(handoff=handoff, actual_mbar=actual, targets_mbar=targets,
                pressure_policy='completed_final_target' if final_target else 'basis',
                source_step_id=previous.plan.steps[-1].step_id,
                handoff_readback_verified=True, basis_readback_verified=at_basis,
                initialization_id=initialization_id))
        controller.plan.auto_advance_enabled = True
        controller.flush_derived_metadata()

    @staticmethod
    def require_queueable_endpoint(plan, index, source):
        rows = [s for s in plan.steps if s.status != 'excluded']
        if not rows:
            raise ValueError(f'Queue entry {index+1} ({Path(source).name}) has no executable steps')
        last = rows[-1]
        contract = plan.metadata.get('workflow_execution_contract') or {}
        action = last.metadata.get('terminal_action', contract.get('terminal_action'))
        final_group = [last]
        if last.group_id:
            for step in reversed(rows[:-1]):
                if step.group_id != last.group_id:
                    break
                final_group.append(step)
        if (action == 'return_manual_ready' or contract.get('terminal_action') == 'return_manual_ready'
                or (last.step_purpose == 'terminal_basis' and action is None)
                or any(s.requires_operator_confirmation or s.completion_policy == 'operator' for s in final_group)):
            raise ValueError(
                f'Queue entry {index+1} ({Path(source).name}) requires operator confirmation at its endpoint. '
                'It must be the last entry. Move it to the end or select a template with a continuous endpoint.')

    @staticmethod
    def validate_endpoint_order(paths, plans=None):
        if plans is None:
            plans = [PressureSequencePlan.load_json(p) for p in paths]
        for i, plan in enumerate(plans[:-1]):
            PressureTemplateQueue.require_queueable_endpoint(plan, i, paths[i])

    @staticmethod
    def require_continuous_boundary(previous, following):
        contract = previous.metadata.get('workflow_execution_contract') or {}
        action = previous.steps[-1].metadata.get('terminal_action', contract.get('terminal_action'))
        if action != 'continue_plan' or contract.get('terminal_action') == 'return_manual_ready':
            raise ValueError('The previous template has no continuous endpoint. Select its continuous/QUEUE version or place it last.')
        if following.steps[0].requires_operator_confirmation:
            raise ValueError('The next template requires an operator to start. Select its continuous/QUEUE version or Wait for operator.')

    @staticmethod
    def require_pressure_boundary(previous, following):
        """Reject an impossible handoff before creating any queue artifacts."""
        rows = [s for s in previous.steps if s.status != 'excluded']
        if not rows:
            raise ValueError('The preceding template has no executable endpoint')
        if previous.metadata.get('queue_handoff_pressure_policy') == 'completed_final_target':
            if len(rows) != len(previous.steps):
                raise ValueError('Final-target handoff requires every source row; excluded rows cannot hand off')
        configuration = channel_configuration_from_metadata(previous.metadata)
        last = rows[-1]
        actual_target = target_pressures_from_metadata(last.metadata, configuration,
            fallback_oil=last.target_oil_mbar, fallback_water=last.target_water_mbar)
        expected = PressureTemplateQueue.handoff_targets(previous, following)
        if actual_target != expected:
            raise ValueError(
                f'Queue pressure mismatch: preceding endpoint {actual_target} mbar; '
                f'next handoff requires {expected} mbar. '
                'Use a matching endpoint or an explicit final-target handoff. '
                'The queue does not insert a pressure change.')

    def configure(self, paths, handoffs):
        if self.state in {'running','waiting','switching'}:
            raise RuntimeError('Finish or stop the active template queue first')
        paths = [Path(p).resolve() for p in paths]
        if not paths or len(handoffs) != len(paths)-1 or any(m not in {'manual','continuous'} for m in handoffs):
            raise ValueError('Select independent templates and their handoff modes')
        plans = [PressureSequencePlan.load_json(p) for p in paths]
        first = plans[0]
        first_configuration = channel_configuration_from_metadata(first.metadata)
        first_basis = basis_pressures_from_metadata(first.metadata, first_configuration,
            fallback_oil=first.basis_oil_mbar, fallback_water=first.basis_water_mbar)
        for i,plan in enumerate(plans):
            if plan.metadata.get('template_queue') or plan.metadata.get('liquid_path_template'):
                raise ValueError('Select original production templates, not a merged queue or initialization')
            if not plan.steps or any(s.mode != 'custom' for s in plan.steps):
                raise ValueError('This queue supports fixed, predeclared production templates')
            if (plan.basis_oil_mbar,plan.basis_water_mbar,plan.metadata.get('pressure_channel_configuration')) != (
                    first.basis_oil_mbar,first.basis_water_mbar,first.metadata.get('pressure_channel_configuration')):
                raise ValueError('Queue entries must share the confirmed logical channels and basis')
            basis = basis_pressures_from_metadata(plan.metadata,
                channel_configuration_from_metadata(plan.metadata),
                fallback_oil=plan.basis_oil_mbar, fallback_water=plan.basis_water_mbar)
            if basis != first_basis:
                raise ValueError('Queue entries must share the run basis for every configured channel')
            if i and plan.metadata.get('study_kind'):
                raise ValueError('A scientific startup study must be first, with its own initialization')
        self.validate_endpoint_order(paths, plans)
        for i, handoff in enumerate(handoffs):
            self.require_pressure_boundary(plans[i], plans[i+1])
            if handoff == 'continuous':
                self.require_continuous_boundary(plans[i], plans[i+1])
        self.queue_id = 'queue_' + uuid4().hex
        self.folder = self.output / 'template_queues' / self.queue_id
        self.folder.mkdir(parents=True)
        self.entries = []
        for i,(path,plan) in enumerate(zip(paths,plans)):
            snapshot = self.folder / ('entry_%03d_source.json' % (i+1))
            plan.save_json(snapshot)
            self.entries.append(dict(entry_id='entry_%03d'%(i+1), source_path=str(path),snapshot_path=str(snapshot),
                                     source_plan_id=plan.plan_id, name=plan.metadata.get('template_name',path.name),
                                     handoff='initial' if i==0 else handoffs[i-1],status='pending'))
        self.index=0
        self.state='ready'
        try:
            self.load_entry(self.entries[0],False)
            self.bind_current()
            self.message='Queue ready: first template only; confirm its initialization and start'
            self.save()
        except Exception as exc:
            self.stop(str(exc));raise
        return self.view()

    def bind_current(self):
        controller=self.current_controller()
        entry=self.entries[self.index]
        controller.plan.metadata['template_queue_execution'] = dict(queue_id=self.queue_id,entry_id=entry['entry_id'])
        for step in controller.plan.steps:
            step.metadata.update(queue_id=self.queue_id,queue_entry_id=entry['entry_id'],
                                 queue_source_step_id=step.step_id,queue_source_plan_id=entry['source_plan_id'])
        if controller.plan.metadata.get('study_kind'):
            raise ValueError('Study-specific workflows cannot be queued')
        controller.flush_derived_metadata()
        entry.update(plan_id=controller.plan.plan_id,pressure_run_id=controller.run_id,plan_path=str(controller.plan_path))

    def reloaded_first(self, path):
        if self.state!='ready':
            raise RuntimeError('The initialization can only bind the queue before its first template starts')
        entry=self.entries[0]
        if PressureSequencePlan.load_json(path).to_dict()!=PressureSequencePlan.load_json(entry['snapshot_path']).to_dict():
            raise RuntimeError('Select the queue first template for the automatic initialization')
        self.bind_current();self.save()

    def stop(self, reason):
        if self.state in {'empty','complete','stopped'}:return
        self.state='stopped';self.message=str(reason)
        self.save()

    def tick(self):
        if self.state not in {'ready','running','waiting'}:return
        c=self.current_controller()
        if c.plan.plan_id!=self.entries[self.index].get('plan_id'):
            self.stop('Active template changed outside queue scheduling');return
        reason=self.failure_reason()
        if reason:
            self.stop(reason);return
        if self.pause_active():return
        if c.terminated:
            self.stop('Template terminated; later templates will not start');return
        if self.state=='ready' and (c.active or c.plan.metadata.get('execution_started_at')):
            self.state='running';self.entries[self.index]['status']='running';self.save()
        if self.state!='running' or not c.plan.metadata.get('completed_at'):return
        self.entries[self.index]['status']='complete'
        if self.index+1==len(self.entries):
            self.state='complete';self.message='All templates finished; End Live to zero and release';self.save();return
        self.state='waiting'
        self.message='Template saved. Confirm the next entry; cleaning/refill requires End Live and new Prepare.'
        self.save()
        if self.entries[self.index+1]['handoff']=='continuous':self.advance()

    def advance(self):
        if self.state!='waiting':raise RuntimeError('No completed-template handoff is waiting')
        reason=self.failure_reason()
        if reason or self.pause_active():raise RuntimeError(reason or 'Finish the operator pause first')
        self.state='switching';self.save()
        previous=self.current_controller()
        try:
            self.require_queueable_endpoint(previous.plan, self.index, self.entries[self.index]['source_path'])
            following = self.entries[self.index+1]
            if following['handoff'] == 'continuous':
                self.require_continuous_boundary(previous.plan, PressureSequencePlan.load_json(following['snapshot_path']))
            self.index+=1
            self.load_entry(self.entries[self.index],True)
            self.bind_current()
            self.start_entry(previous,self.entries[self.index]['handoff'])
            self.entries[self.index]['status']='running'
            self.state='running';self.message='Running template %d / %d'%(self.index+1,len(self.entries));self.save()
        except Exception as exc:
            self.stop('Queue handoff failed: '+str(exc));raise
