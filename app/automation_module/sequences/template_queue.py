"""Compile reviewed templates before a run; never replace a running controller."""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from typing import Any

from .pressure_sequence import (PressureSequencePlan, clone_template_for_run,
                                validate_pressure_sequence_plan)
from .workflow_execution_contract import WorkflowExecutionContract, contract_from_metadata


def compile_template_queue(paths, handoffs=None):
    if not paths:
        raise ValueError('Select at least one template')
    handoffs = list(handoffs or ['manual'] * (len(paths) - 1))
    if len(handoffs) != len(paths) - 1 or any(x not in {'manual', 'continuous'} for x in handoffs):
        raise ValueError('Each boundary requires manual or continuous handoff')
    sources = [PressureSequencePlan.load_json(path) for path in paths]
    plans = [clone_template_for_run(plan) for plan in sources]
    basis = (plans[0].basis_oil_mbar, plans[0].basis_water_mbar)
    channels = plans[0].metadata.get('pressure_channel_configuration')
    anchors = set()
    startup_first = False
    for index, plan in enumerate(plans):
        if (plan.basis_oil_mbar, plan.basis_water_mbar) != basis or plan.metadata.get('pressure_channel_configuration') != channels:
            raise ValueError('Queue templates must use the same basis and logical channels')
        if not plan.steps or any(s.mode != 'custom' for s in plan.steps):
            raise ValueError('Queue currently requires predeclared custom workflows; dynamic startup/step builders remain separate')
        contract = contract_from_metadata(plan.metadata)
        if plan.metadata.get('study_kind') or plan.metadata.get('task_id') or plan.metadata.get('requires_automatic_startup_initialization'):
            raise ValueError('Study-specific workflows cannot be queued')
        if contract and contract.workflow_kind not in {
                'predeclared_pressure_path', 'predeclared_pressure_path_supplement', 'predeclared_closed_pressure_path'}:
            raise ValueError('Queue supports fixed production paths only; startup and scientific workflow contracts remain separate')
        if contract:
            anchors.add(contract.restart_anchor_purpose)
        active = [step for step in plan.steps if step.is_active_queue_item()]
        if not active:
            raise ValueError('Each queue entry needs an executable row')
        terminals = [i for i, s in enumerate(active) if s.step_purpose == 'terminal_basis']
        if terminals and terminals != [len(active) - 1]:
            raise ValueError('Each source terminal must be its final row')
        if plan.metadata.get('template_queue'):
            raise ValueError('Nested queues are not supported; select the original templates')
    if len(anchors) > 1 and not startup_first:
        raise ValueError('Queue templates have incompatible restart contracts')
    queue_id = 'queue_' + uuid4().hex[:12]
    steps, entries = [], []
    for index, (path, source, plan) in enumerate(zip(paths, sources, plans)):
        entry_id = f'entry_{index + 1:03d}'
        mapping = {s.step_id: f'{entry_id}__{s.step_id}' for s in plan.steps}
        mapping.update({s.group_id: f'{entry_id}__{s.group_id}' for s in plan.steps if s.group_id})
        mapping.update({s.metadata['cycle_id']: f"{entry_id}__{s.metadata['cycle_id']}" for s in plan.steps if s.metadata.get('cycle_id')})
        def namespace(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: namespace(v) for k, v in value.items()}
            if isinstance(value, list):
                return [namespace(v) for v in value]
            return mapping.get(value, value) if isinstance(value, str) else value
        mode = handoffs[index - 1] if index else 'initial'
        if index:
            previous = next(s for s in reversed(steps) if s.is_active_queue_item())
            terminal_action = previous.metadata.get('terminal_action', 'return_manual_ready')
            if previous.step_purpose == 'terminal_basis':
                if mode == 'continuous' and terminal_action == 'continue_plan':
                    previous.metadata['queue_source_terminal_action'] = terminal_action
                    previous.metadata['terminal_action'] = 'continue_plan'
                    previous.metadata['queue_endpoint_continuation_confirmed'] = True
                else:
                    mode = 'manual'
            previous.metadata['queue_entry_end'] = True
        first_active = next(s for s in plan.steps if s.is_active_queue_item())
        for position, step in enumerate(plan.steps):
            original_id = step.step_id
            step.step_id = mapping[step.step_id]
            if step.group_id:
                step.group_id = mapping.get(step.group_id, step.group_id)
            step.metadata = namespace(deepcopy(step.metadata))
            step.metadata.update(queue_entry_id=entry_id, queue_source_step_id=original_id,
                                 queue_source_plan_id=source.plan_id,
                                 queue_source_study_kind=source.metadata.get('study_kind', ''),
                                 queue_source_workflow_contract=deepcopy(source.metadata.get('workflow_execution_contract')))
            step.metadata.pop('queue_handoff_confirmed_at', None)
            if index and step is first_active:
                step.metadata['queue_handoff'] = mode
                step.requires_operator_confirmation = mode == 'manual'
            steps.append(step)
        entries.append({'entry_id': entry_id, 'source_path': str(Path(path).resolve()),
                        'source_snapshot': source.to_dict(), 'handoff': mode})
    contract = WorkflowExecutionContract(
        workflow_kind='template_queue', profile_id=queue_id,
        evidence_namespace='template_queue/' + queue_id,
        claim_boundary='Separate template entries; no inferred continuous history, new initialization, independent repeat or inclusion.',
        restart_anchor_purpose='source_entry' if startup_first else next(iter(anchors), 'conditioning'), terminal_action='return_manual_ready',
        manual_priming_required=any(c.manual_priming_required for p in plans if (c := contract_from_metadata(p.metadata)) is not None))
    result = PressureSequencePlan(queue_id, *basis, steps=steps, metadata={
        'template_kind': 'pressure_sequence_template', 'template_name': 'Template queue',
        'template_purpose': 'production', 'builder_mode': 'custom', 'basis_confirmation_required': True,
        'pressure_channel_configuration': deepcopy(channels),
        'pressure_basis_mbar': deepcopy(plans[0].metadata.get('pressure_basis_mbar', {})),
        'workflow_kind': 'template_queue', 'workflow_execution_contract': contract.to_dict(),
        'template_queue': {'version': 1, 'entries': entries},
        'requires_automatic_startup_initialization': startup_first,
        'campaign_eligible': False, 'scientific_steady_state_claim': False})
    validate_pressure_sequence_plan(result)
    return result


def require_fresh_startup_identity(plan, state, *, origin_in_this_process=False):
    """Require a new declaration in this process before startup_sequence issues pressure."""
    if not plan.metadata.get('requires_automatic_startup_initialization'):
        return
    if (origin_in_this_process is not True
            or not state or state.get('kind') != 'real_first_setup'
            or state.get('first_attempt_point_id') or state.get('pressure_origin')
            or state.get('timing_interruption')):
        raise RuntimeError('startup_sequence first entry requires a new real-first-setup initialization identity in this Live session before pressure; restored identities cannot start startup_sequence')
