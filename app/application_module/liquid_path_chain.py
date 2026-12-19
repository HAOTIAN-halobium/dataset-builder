"""Two separately saved plans, one explicitly confirmed Live execution.

This coordinator owns stage transitions, not hardware or scientific measurements.
Pressure commands and stops remain in LiveManualPressure; production uses its
existing preview/start and per-step admission path.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
from contracts_module.recording_selection import RecordingSelection, recording_selection

from automation_module.sequences.pressure_channel_configuration import (
    channel_configuration_from_metadata, target_pressures_from_metadata,
)
from automation_module.sequences.pressure_sequence import PressureSequencePlan
from application_module.live_manual_pressure import LiveManualPressure


@dataclass(frozen=True)
class LiquidStep:
    step_id: str
    targets: dict[str, float]
    seconds: float
    recording: RecordingSelection = RecordingSelection(False, False)
    timer_origin: str = 'from_pressure_ready'


def liquid_steps(plan: PressureSequencePlan, mapping: dict[str, int],
                 validate: Callable[[str, float], None]) -> list[LiquidStep]:
    """Reject ambiguous semantics before any command is issued."""
    spec = plan.metadata.get('liquid_path_template') or {}
    if spec.get('version') != 1 or spec.get('timer_origin') not in {'from_command', 'from_pressure_ready'}:
        raise ValueError('Select a liquid-path template with an explicit supported timing convention')
    if not str(spec.get('applicability') or '').strip():
        raise ValueError('Liquid-path template must describe its platform/chip/fluid-path applicability')
    configuration = channel_configuration_from_metadata(plan.metadata)
    names = {channel.channel_id for channel in configuration.channels}
    if not names or not names.issubset(mapping) or len(names) > 4:
        raise ValueError('Liquid-path channels do not match the confirmed preparation mapping')
    steps = []
    for step in plan.steps:
        if not step.is_active_queue_item():
            continue
        if (step.mode != 'custom' or step.completion_policy != 'fixed_duration'
                or step.requires_operator_confirmation or step.status != 'pending'
                or step.acquisition_policy != 'evidence_only'
                or step.step_purpose != 'conditioning'):
            raise ValueError('Liquid-path steps must be pending fixed-time conditioning, evidence only, without manual boundaries')
        seconds = float(step.condition_duration_sec or 0)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('Enter an explicit positive duration for every liquid-path step')
        targets = target_pressures_from_metadata(step.metadata, configuration,
            fallback_oil=step.target_oil_mbar, fallback_water=step.target_water_mbar)
        # An unassigned role is never pressured. Owned but unused channels are zero.
        full_targets = {name: float(targets.get(name, 0.0)) for name in mapping}
        for name, value in full_targets.items():
            validate(name, value)
        requested = any(key in step.metadata for key in ('recording_streams', 'video_recording_policy'))
        selected = recording_selection(step.metadata) if requested else RecordingSelection(False, False)
        if (selected.ui or selected.raw) and step.metadata.get('recording_scope') != 'initialization':
            raise ValueError('Liquid-path recording must explicitly use initialization scope')
        steps.append(LiquidStep(step.step_id, full_targets, seconds, selected, spec['timer_origin']))
    if not steps:
        raise ValueError('Liquid-path template contains no executable steps')
    return steps


class LiquidPathChain:
    """Explicit lifecycle: draft -> confirmed -> liquid -> handoff -> production.

    All callbacks run on the production owner thread. The pressure service owns
    its independent deadline wakeup. Faults never advance to the next stage.
    """
    def __init__(self, pressure: LiveManualPressure, output: Path, *,
                 load_production: Callable[[Path], None],
                 production_snapshot: Callable[[], dict[str, Any]],
                 check: Callable[[bool], None],
                 start_production: Callable[[dict[str, Any]], None],
                 invalidate_liquid: Callable[[], None],
                 production_status: Callable[[], dict[str, Any]],
                 preflight_production: Callable[[Path, dict[str, float]], None] = lambda path, targets: None,
                 authorize: Callable[[], None] = lambda: None,
                 prepare_timing: Callable[[], None] = lambda: None,
                 recording=None,
                 cancel_production: Callable[[], None] | None = None,
                 abort_production: Callable[[Exception], None] = lambda error: None):
        self.recording = recording
        self.pressure = pressure
        self.output = output
        self.load_production = load_production
        self.production_snapshot = production_snapshot
        self.prepare_template_path = ''
        self.check = check
        self.start_production = start_production
        self.invalidate_liquid = invalidate_liquid
        self.production_status = production_status
        self.preflight_production = preflight_production
        self.authorize = authorize
        self.prepare_timing = prepare_timing
        self.abort_production = abort_production
        self.cancel_production = cancel_production
        self.state = 'empty'
        self.message = 'Select liquid-path and production templates'
        self.steps: list[LiquidStep] = []
        self.index = -1
        self.chain_id = ''
        self.liquid: dict[str, Any] = {}
        self.confirmed_production: dict[str, Any] = {}
        self.candidate_production: dict[str, Any] = {}
        self.mapping: dict[str, int] = {}
        self.sources: dict[str, str] = {}

    @property
    def busy(self) -> bool:
        return self.state in {'liquid', 'recording_stop', 'handoff'}

    def event(self, action: str, **payload: Any) -> None:
        self.pressure.event('liquid_chain_' + action, chain_id=self.chain_id, **payload)

    def load(self, liquid_path: Path, production_path: Path) -> str:
        if self.busy or self.state == 'production':
            raise RuntimeError('Finish the active run before changing templates')
        if self.pressure.state not in {'idle', 'complete'}:
            raise RuntimeError('Finish manual pressure preparation before selecting an automatic chain')
        self.state = 'empty'
        liquid = PressureSequencePlan.load_json(liquid_path)
        steps = liquid_steps(liquid, self.pressure.mapping, self.pressure.pump.validate_pressure_target)
        production = PressureSequencePlan.load_json(production_path)
        if production.metadata.get('liquid_path_template'):
            raise ValueError('The production selection is a liquid-path template')
        self.preflight_production(production_path, steps[-1].targets)
        self.candidate_production = copy.deepcopy(production.to_dict())
        self.liquid = copy.deepcopy(liquid.to_dict())
        self.steps = steps
        self.sources = dict(liquid=str(liquid_path.resolve()), production=str(production_path.resolve()))
        self.state = 'draft'
        self.message = 'Review both templates and applicability, then confirm the chain'
        spec = liquid.metadata['liquid_path_template']
        lines = [f'Liquid path: {liquid_path.name}', f'Applies to: {spec["applicability"]}',
                 ('Timing: after valid pressure readiness (effective dwell); normal completion retains pressure'
                  if steps[0].timer_origin == 'from_pressure_ready' else 'Legacy timing: from command, including pressure rise; normal completion retains pressure'), '']
        for index, step in enumerate(steps, 1):
            values = ', '.join(f'{name}: {value:g} mbar' for name, value in step.targets.items())
            streams = ', '.join(name.upper() for name, enabled in step.recording.to_dict().items() if enabled) or 'Off'
            lines.append(f'{index}. {values} / {step.seconds:g} s / Initialization recording: {streams}')
        lines += ['', f'Production: {production_path.name} ({len(production.steps)} steps)',
                  'Production internal manual boundaries remain active.']
        for index, step in enumerate(production.steps, 1):
            configuration = channel_configuration_from_metadata(production.metadata)
            targets = target_pressures_from_metadata(step.metadata, configuration,
                fallback_oil=step.target_oil_mbar, fallback_water=step.target_water_mbar)
            values = ', '.join(f'{name}: {value:g} mbar' for name, value in targets.items())
            lines.append(f'{index}. {values} / {step.completion_policy} '
                         f'{step.condition_duration_sec or ""} / {step.step_purpose}'
                         + (' / manual boundary' if step.requires_operator_confirmation else ''))
        return '\n'.join(lines)

    def confirm(self) -> None:
        if self.state != 'draft':
            raise RuntimeError('Load and preview both templates first')
        if self.recording is not None:
            self.recording.validate(self.steps)
        elif any(step.recording.ui or step.recording.raw for step in self.steps):
            raise RuntimeError('Initialization recorder is unavailable')
        self.chain_id = 'liquid_chain_' + uuid4().hex[:12]
        folder = self.output / self.chain_id
        folder.mkdir(parents=True, exist_ok=False)
        candidate_path = folder / 'selected_production.json'
        candidate_path.write_text(json.dumps(self.candidate_production, ensure_ascii=False, indent=2), encoding='utf-8')
        self.load_production(candidate_path)
        self.check(True)
        self.authorize()
        self.confirmed_production = copy.deepcopy(self.production_snapshot())
        self.mapping = dict(self.pressure.mapping)
        for name, document in [('liquid_template', self.liquid), ('production_template', self.confirmed_production)]:
            (folder / (name + '.json')).write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
        self.event('confirmed', sources=self.sources, snapshot_directory=str(folder), mapping_snapshot=self.mapping)
        self.state = 'confirmed'
        self.message = 'Both templates confirmed. Start liquid path and production when ready.'

    def start(self) -> None:
        if self.state != 'confirmed':
            raise RuntimeError('Confirm the joint preview first')
        if self.mapping != self.pressure.mapping or self.confirmed_production != self.production_snapshot():
            self.state = 'draft'
            raise RuntimeError('Configuration or production plan changed; review and confirm again')
        self.check(True)
        self.prepare_timing()
        self.state = 'liquid'
        self.index = 0
        try:
            self.event('started')
            self._start_step()
        except Exception as exc:
            self.fail(exc)
            raise

    def _start_step(self) -> None:
        step = self.steps[self.index]
        if self.recording is not None:
            self.recording.start(self.chain_id, step)
        self.pressure.start_template_step(step.targets, step.seconds, timer_origin=step.timer_origin)
        self.event('step_started', index=self.index, step_id=step.step_id)
        self.message = f'Liquid path {self.index + 1}/{len(self.steps)} · {step.timer_origin}'

    def tick(self) -> None:
        if not self.busy:
            if self.state == 'production':
                try:
                    status = self.production_status()
                    if status.get('interrupted_steps') or status.get('terminated') or status.get('recovery_required'):
                        self.state = 'interrupted'
                        self.message = 'Production interrupted; original evidence retained'
                    elif status.get('completed_at') or (status.get('total_steps', 0) > 0
                            and status.get('done_steps', 0) + status.get('excluded_steps', 0) == status['total_steps']):
                        self.state = 'complete'
                        self.message = 'Paired production template finished; follow the current run controls'
                        self.event('production_steps_finished')
                except Exception as exc:
                    self.fail(exc)
            return
        try:
            self.check(True)
            if self.mapping != self.pressure.mapping:
                raise RuntimeError('Channel mapping changed during liquid-path execution')
            pressure_view = self.pressure.snapshot()
            state = pressure_view.state
            if self.state == 'liquid' and state == 'timed':
                self.message = f'Liquid path {self.index + 1}/{len(self.steps)} · {pressure_view.message}'
            if state in {'fault', 'zeroing'}:
                raise RuntimeError('Preparation stopped or failed; automatic continuation cancelled')
            if self.state == 'liquid' and state == 'template_wait':
                self.event('step_completed', index=self.index, step_id=self.steps[self.index].step_id, timing=self.pressure.template_timing_snapshot())
                if self.recording is not None and self.recording.owned:
                    self.recording.boundary('pressure_dwell_completed', self.pressure.template_timing_snapshot())
                self.state = 'recording_stop'
                if self.recording is not None:
                    self.recording.request_stop('step_completed')
            if self.state == 'recording_stop' and (self.recording is None or self.recording.poll_stop()):
                self.event('recording_finalized', index=self.index, step_id=self.steps[self.index].step_id,
                           timing=self.pressure.template_timing_snapshot())
                self.index += 1
                if self.index < len(self.steps):
                    self.state = 'liquid'
                    self._start_step()
                else:
                    self.state = 'handoff'
                    self.pressure.keep_pressure_handoff()
            if self.state == 'handoff' and self.pressure.snapshot().handoff_complete:
                self.pressure.require_handoff()
                evidence = dict(status='completed', chain_id=self.chain_id,
                    liquid_plan_id=self.liquid['plan_id'], sources=self.sources,
                    snapshot_directory=str(self.output / self.chain_id),
                    completed_monotonic=self.pressure.clock(),
                    initialization_final_targets_mbar=dict(self.steps[-1].targets),
                    initialization_timing=self.pressure.template_timing_snapshot(),
                    completion_source='automatic_template', physical_liquid_detection=False)
                self.event('handoff', targets_mbar=dict(self.pressure.targets), actual_mbar=dict(self.pressure.readbacks))
                self.start_production(evidence)
                self.state = 'production'
                self.message = 'Production selected · liquid-path template completed; any production manual boundary remains active'
                self.event('production_started')
        except Exception as exc:
            self.fail(exc)

    def cancel(self) -> None:
        """Operator cancellation is a stop, not a failed state-file write."""
        if not self.busy:
            return
        if self.cancel_production is None:
            self.fail(RuntimeError('Operator cancelled liquid-path setup'))
            return
        # Re-entry cannot submit another stop while the owner is draining video.
        self.state = 'cancelled'
        self.message = 'Initialization cancelled. Observe zero pressure, record the reason, then release.'
        self.cancel_production()

    def fail(self, error: Exception) -> None:
        # Cancel advancement before either diagnostics or zero writes can fail.
        self.state = 'fault'
        self.message = f'Automatic chain stopped: {type(error).__name__}: {error}'
        try:
            self.pressure.stop(self.message)
        except Exception as stop_error:
            self.message += f'; zero retry required: {stop_error}'
        if self.recording is not None and self.recording.owned:
            try:
                self.recording.stop(self.message)
            except Exception as cleanup_error:
                self.message += f'; initialization recording pending: {cleanup_error}'
        try:
            self.abort_production(error)
        except Exception as cleanup_error:
            self.message += f'; production cleanup failure: {cleanup_error}'
        try:
            self.invalidate_liquid()
            self.event('failed', reason=self.message)
        except Exception as record_error:
            self.message += f'; evidence failure: {record_error}'

    def invalidate(self) -> None:
        if self.busy:
            raise RuntimeError('Stop the automatic chain before changing the run setup')
        if self.state != 'production':
            self.state = 'empty'
            self.message = 'Selection changed; load and confirm both templates again'
