"""Pure draft generation. No devices, run confirmations or document writes.

One scan channel defines each group. Every other participating channel has an
explicit fixed target. Dynamic hysteresis keeps the existing runtime contract.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
import uuid

from .closed_hysteresis_step import (
    ClosedHysteresisStepSpec, SEGMENT_DESCEND_BOUNDARY, STEP_SEQUENCE_MODE,
    make_closed_hysteresis_step,
)
from .pressure_channel_configuration import compatibility_values, normalized_pressure_map
from .pressure_plan_compiler import pressure_plan_document_from_sequence
from .pressure_plan_document import PressurePlanDocument
from .pressure_workflow_editor_service import PressureWorkflowEditorService
from .pressure_sequence import (
    MODE_CUSTOM, MODE_STARTUP, MODE_STEP, COMPLETION_FIXED_DURATION,
    COMPLETION_STEADY_STATE, COMPLETION_OPERATOR, PressureSequencePlan,
)

GENERATOR_KINDS = ('startup', 'staircase', 'hysteresis', 'planned_return')
MAX_GENERATED_PHASES = 200


def pressure(value: Any, label: str) -> float:
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite() or number < 0 or number != number.quantize(Decimal('0.1')):
            raise ValueError(f'{label}: use a non-negative pressure with at most one decimal place')
    except InvalidOperation:
        raise ValueError(f'{label}: pressure cannot be represented at one-decimal precision') from None
    return float(number)


def scan_values(start: Any, end: Any, increment: Any) -> list[float]:
    first = int(round(pressure(start, 'Start') * 10))
    last = int(round(pressure(end, 'End') * 10))
    step = int(round(pressure(increment, 'Step magnitude') * 10))
    if step <= 0:
        raise ValueError('Step magnitude must be greater than zero')
    if abs(last - first) % step:
        raise ValueError('The start-to-end range must be exactly divisible by the step magnitude')
    if abs(last-first) // step + 1 > MAX_GENERATED_PHASES:
        raise ValueError(f'Generate at most {MAX_GENERATED_PHASES} phases at a time')
    direction = 1 if last >= first else -1
    return [value / 10 for value in range(first, last + direction, direction * step)]


@dataclass(frozen=True)
class GenerationDraft:
    document: PressurePlanDocument
    preview_rows: list[dict[str, Any]]
    explanation: str


def generate_workflow_draft(document: PressurePlanDocument, parameters: Mapping[str, Any]) -> GenerationDraft:
    """Return a detached draft; calling this never mutates the open document."""
    kind = str(parameters.get('kind', ''))
    if kind not in GENERATOR_KINDS:
        raise ValueError('Choose a generation type')
    configuration = document.channel_configuration()
    ids = {channel.channel_id for channel in configuration.channels}
    scan = str(parameters.get('scan_channel_id', ''))
    if scan not in ids:
        raise ValueError('Choose a configured scanning channel')
    fixed = dict(parameters.get('fixed_pressures_mbar') or {})
    if set(fixed) != ids - {scan}:
        raise ValueError('Enter an explicit fixed target for every other channel')
    fixed = {key: pressure(value, key) for key, value in fixed.items()}
    supplied_basis = parameters.get('basis_pressures_mbar')
    if not isinstance(supplied_basis, Mapping):
        raise ValueError('Enter a basis pressure for every channel')
    basis = normalized_pressure_map(supplied_basis, configuration, label='Basis')
    basis = {key: pressure(value, key + ' basis') for key, value in basis.items()}
    if document.nodes and (kind != 'staircase' or any(node.mode != MODE_CUSTOM for node in document.nodes)):
        raise ValueError('Startup and dynamic hysteresis require an empty workflow; use File > New')
    first = pressure(parameters.get('start_mbar'), 'Start')
    last = pressure(parameters.get('end_mbar'), 'End / closure upper target')
    increment = pressure(parameters.get('step_mbar'), 'Step magnitude')
    values = scan_values(first, last, increment)
    turning_index = len(values) - 1
    if kind == 'planned_return':
        if first == last:
            raise ValueError('A planned return needs different start and turning pressures')
        values += values[-2::-1]
    completion = str(parameters.get('completion_policy', ''))
    if completion not in {COMPLETION_FIXED_DURATION, COMPLETION_STEADY_STATE, COMPLETION_OPERATOR}:
        raise ValueError('Choose the completion condition')
    duration = None
    if completion == COMPLETION_FIXED_DURATION:
        try:
            duration = float(parameters.get('duration_sec', ''))
        except (TypeError, ValueError):
            raise ValueError('Enter a positive hold duration in seconds') from None
        import math
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Enter a positive hold duration in seconds')
    if kind == 'hysteresis' and completion != COMPLETION_STEADY_STATE:
        raise ValueError('Dynamic hysteresis retains the existing condition-gate and manual boundary rules')
    if kind == 'planned_return' and completion != COMPLETION_FIXED_DURATION:
        raise ValueError('Planned return uses an explicit fixed duration for every point')
    if len(document.nodes) + len(values) > MAX_GENERATED_PHASES:
        raise ValueError('The generated workflow exceeds the Studio phase limit')
    result = deepcopy(document)
    editor = PressureWorkflowEditorService(result)
    # Appending a staircase must not silently redefine earlier points' basis.
    if document.nodes and basis != document.basis_pressures():
        raise ValueError('Keep the existing basis when appending a staircase, or create a new workflow')
    editor.set_basis_pressures(basis)
    group_id = 'generated_' + uuid.uuid4().hex[:10]
    preview: list[dict[str, Any]] = []
    basis_oil, basis_water = compatibility_values(configuration, basis)
    if kind == 'hysteresis':
        spec = ClosedHysteresisStepSpec.from_mapping({
            'fixed_logical_name': '', 'stepped_logical_name': scan,
            'fixed_target_mbar': 0, 'initiation_target_mbar': first,
            'closure_target_mbar': last, 'step_mbar': increment,
            'basis_oil_mbar': basis_oil, 'basis_water_mbar': basis_water,
            'stepped_safe_min_mbar': pressure(parameters.get('safe_min_mbar'), 'Descent lower bound'),
            'pressure_channel_configuration': configuration.to_dict(),
            'fixed_pressures_mbar': fixed, 'pressure_basis_mbar': basis,
        })
        initial = make_closed_hysteresis_step(spec, group_id=group_id,
            step_id=group_id + '_001', stepped_target_mbar=first,
            segment_id=SEGMENT_DESCEND_BOUNDARY, visit_index=1, segment_index=1,
            requires_operator_confirmation=True)
        metadata = deepcopy(result.metadata)
        metadata.update(builder_mode=MODE_STEP, basis_confirmation_required=True,
            pressure_sequence_mode=STEP_SEQUENCE_MODE,
            closed_hysteresis_groups={group_id: {
                **spec.to_dict(), 'group_id': group_id, 'status': 'configured',
                'current_segment': SEGMENT_DESCEND_BOUNDARY, 'boundary_authority': 'manual',
                'automation_authorized': False, 'next_step_ordinal': 2,
                'last_drop_target_mbar': None, 'last_drop_step_id': '',
                'p_off_mbar': None, 'p_last_drop_mbar': None,
                'boundary_resolution_mbar': increment,
                'locked_group_policy': 'no_reorder_or_midgroup_insert',
            }})
        plan = PressureSequencePlan(plan_id=result.sequence_plan_id or result.document_id,
            basis_oil_mbar=basis_oil, basis_water_mbar=basis_water,
            steps=[initial], metadata=metadata, auto_advance_enabled=False)
        result = pressure_plan_document_from_sequence(plan)
        result.document_id = document.document_id
        result.title = document.title
        preview.append(dict(label='1 · Initial point', targets=spec.pressure_targets(first),
                            completion=completion, confirmation=True))
        scan_name = next(channel.display_name for channel in configuration.channels if channel.channel_id == scan)
        explanation = (
            f'Descend {scan_name} by {increment:g} mbar, no lower than {spec.stepped_safe_min_mbar:g} mbar. '
            f'The operator confirms the no-droplet boundary. Only then are ascent to {last:g} mbar '
            f'and return to {first:g} mbar realized. All other targets stay fixed. '
            'Future steps and total duration are not yet known. Finish at the confirmed run basis.'
        )
    else:
        mode = MODE_STARTUP if kind == 'startup' else MODE_CUSTOM
        for index, value in enumerate(values, 1):
            targets = {**fixed, scan: value}
            node = editor.add_phase(f'{group_id}_{index:03d}', title=f'{kind.title()} {index}')
            node.mode = mode
            node.basis_oil_mbar, node.basis_water_mbar = basis_oil, basis_water
            node.completion_policy = completion
            node.condition_duration_sec = duration
            node.requires_operator_confirmation = kind != 'planned_return'
            if kind == 'planned_return':
                node.advanced_metadata['planned_path'] = dict(
                    policy='predeclared_return_v1', group_id=group_id, ordinal=index,
                    leg='outbound' if index - 1 <= turning_index else 'return',
                    is_turning_point=index - 1 == turning_index,
                    turn_reason='operator_predeclared_target',
                    physical_boundary_claim=False)
            if kind == 'startup':
                node.advanced_metadata['return_to_basis_after_step'] = True
            editor.apply_node_patch(node.node_id, {'pressure_targets_mbar': targets})
            preview.append(dict(label=f'{index} · Test point', targets=targets,
                                completion=completion, duration_sec=duration, confirmation=node.requires_operator_confirmation))
            if kind == 'startup':
                preview.append(dict(label=f'{index} · Return to basis', targets=dict(basis),
                                    completion='pressure_ready + operator confirmation', confirmation=True))
        result.metadata['builder_mode'] = mode
        result.metadata['basis_confirmation_required'] = kind == 'startup'
        explanation = ('Each point returns to the complete run basis and waits for operator confirmation.'
                       if kind == 'startup' else 'Targets change step by step; all other channels stay fixed. Each point has a manual checkpoint.')
        if kind == 'planned_return':
            explanation = ('Complete fixed observation windows from start to the specified turning target and back. '
                'The turning target is a planned route, not a detected physical boundary. '
                'No per-point manual checkpoints are added. Run confirmation, measurement admission, recording and safety gates remain required. '
                'Completion does not certify droplets, valid measurements or steady state. Recording choices remain visible on the cards.')
    for key in ('basis_confirmed', 'basis_confirmed_at', 'manual_priming_confirmed', 'platform_ready'):
        result.metadata.pop(key, None)
    result.auto_advance_enabled = False
    result.metadata.setdefault('generation_history', []).append({
        'generator_version': 1, 'group_id': group_id, 'parameters': deepcopy(dict(parameters)),
    })
    PressureWorkflowEditorService(result).compile()
    return GenerationDraft(result, preview, explanation)
