"""Cleaning-only execution state. No widgets, scientific acquisition or hardware creation."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import time
from typing import Callable
from runtime_module.manual_pressure_pulse import PressurePulses, PulseSetting

from application_module.production_cleaning import ProductionCleaningSession
from automation_module.sequences.condition_timer import ConditionTimer
from automation_module.sequences.pressure_sequence import PressureSequencePlan
from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata, target_pressures_from_metadata


@dataclass(frozen=True)
class CleaningStep:
    step_id: str
    targets: dict[str, float]
    seconds: float
    confirm: bool


class CleaningRun:
    def __init__(self, session: ProductionCleaningSession, clock: Callable[[], float] = time.monotonic):
        self.session = session
        self.clock = clock
        self.timer = ConditionTimer(clock=clock)
        self.state = 'idle'
        self.steps: tuple[CleaningStep, ...] = ()
        self.plan_snapshot: dict = {}
        self.plan_path = ''
        self.index = -1
        self.targets: dict[int, float] = {}
        self.readbacks: dict[int, float] = {}
        self.last_poll = 0.
        self.message = 'Complete cleaning preparation'
        self.interventions = 0
        self.pause_started: float | None = None
        self.pause_seconds = 0.
        self.auto_seconds = 0.
        self.after_zero = 'ready'
        self.fault_requires_confirmation = False
        self.pulses = PressurePulses(apply=self._pulse_apply, validate=self._pulse_validate,
                                     event=self.event, clock=clock)

    def _pulse_validate(self, name: str, value: float) -> None:
        self.validate_targets({name:value})

    def _pulse_apply(self, name: str, value: float) -> None:
        if self.state not in {'manual', 'paused'}:
            raise RuntimeError('Manual cleaning control is not active')
        self.apply({name:value})

    def pulse(self, slot: int, setting: PulseSetting) -> None:
        if self.state not in {'manual','paused'}:
            raise RuntimeError('Enable manual cleaning before using a pulse')
        name=list(self.mapping)[slot]
        self.pulses.start(name,self.targets[self.mapping[name]],setting,None)

    @property
    def mapping(self) -> dict[str, int]:
        binding = self.session.binding_snapshot
        raw = dict(binding.identity['channel_mapping']) if binding is not None else {}
        order = [k for k in ('oil','water','ch3','ch4') if k in raw]
        order += [k for k in raw if k not in order]
        return {k:raw[k] for k in order}

    def event(self, action: str, **data) -> None:
        try:
            self.session._event(action, monotonic_sec=self.clock(), **data)
        except Exception:
            self.stop('Cleaning event persistence failed', fault=True)
            raise

    def ready(self) -> None:
        self.recovery_blocked_reason = ''
        self.pulses.cancel()
        self.state = 'ready'
        self.fault_requires_confirmation = False
        self.index = -1
        self.targets = dict.fromkeys(self.mapping.values(), 0.)
        self.readbacks = {}
        self.steps = ()
        self.plan_snapshot = {}
        self.timer.stop()
        self.interventions = 0
        self.pause_started = None
        self.pause_seconds = self.auto_seconds = 0.
        self.message = 'Ready · select automatic or manual cleaning'

    def require_camera(self) -> None:
        hub = self.session.frame_hub
        if hub is None or hub.get_info().get('framehub_health_state') != 'RUNNING':
            raise RuntimeError('Cleaning requires current camera frames')

    def load(self, path: str) -> None:
        if self.state not in {'ready', 'completed'}:
            raise RuntimeError('Stop and release before replacing a running cleaning plan')
        resolved = Path(path).expanduser().resolve(strict=True)
        plan = PressureSequencePlan.load_json(resolved)
        config = channel_configuration_from_metadata(plan.metadata)
        names = {c.channel_id for c in config.channels}
        if not names or names != set(self.mapping):
            raise ValueError('Template channels must match the confirmed cleaning mapping')
        steps = []
        for step in plan.steps:
            if step.completion_policy != 'fixed_duration' or step.acquisition_policy != 'evidence_only' or step.step_purpose == 'measurement':
                raise ValueError(f'{step.step_id}: cleaning accepts fixed-time control steps only')
            raw = step.metadata.get('pressure_targets_mbar')
            if raw is not None and set(raw) != names:
                raise ValueError(f'{step.step_id}: incomplete or unknown channel targets')
            if raw is None and any(c.runtime_role not in {'oil', 'water'} for c in config.channels):
                raise ValueError(f'{step.step_id}: explicit targets required for additional channels')
            targets = target_pressures_from_metadata(step.metadata, config, fallback_oil=step.target_oil_mbar, fallback_water=step.target_water_mbar)
            full = {name: float(targets[name]) for name in self.mapping}
            self.validate_targets(full)
            steps.append(CleaningStep(step.step_id, full, float(step.condition_duration_sec or 0),
                                      bool(step.requires_operator_confirmation or not plan.auto_advance_enabled)))
        if not steps:
            raise ValueError('Cleaning template has no steps')
        self.steps = tuple(steps)
        self.plan_snapshot = plan.to_dict()
        self.plan_path = str(resolved)
        self.index = -1
        self.state = 'ready'
        self.message = f'Template loaded · {len(steps)} fixed-time steps · explicit start required'

    def validate_targets(self, targets: dict[str, float]) -> None:
        workflow = self.session.workflow
        if workflow is None or workflow._admission is None:
            raise RuntimeError('Complete cleaning admission first')
        ceiling = workflow._admission.pressure_ceiling_mbar
        for name, value in targets.items():
            if name not in self.mapping or not math.isfinite(value) or value < 0 or ceiling is None or value > ceiling:
                raise ValueError('Template target exceeds the confirmed mapping or pressure ceiling')
            validator = getattr(workflow.pump, 'validate_pressure_target', None)
            if callable(validator):
                validator(self.mapping[name], value)

    def apply(self, targets: dict[str, float], seconds: float | None = None) -> None:
        self.require_camera()
        self.validate_targets(targets)
        try:
            for name, value in targets.items():
                physical = self.mapping[name]
                self.session.set_pressure(physical, value, seconds)
                self.targets[physical] = value
            self.readbacks = self.session.readbacks()
        except Exception:
            self.stop('Pressure group failed', fault=True)
            raise

    def start_auto(self) -> None:
        if self.state not in {'ready', 'completed'} or not self.steps:
            raise RuntimeError('Load and review a fixed-time template first')
        if PressureSequencePlan.load_json(self.plan_path).to_dict() != self.plan_snapshot:
            self.steps = ()
            raise RuntimeError('Template changed after review; explicitly reload it before starting')
        self.require_camera()
        self._resume_connection()
        if self.session.output is None:
            raise RuntimeError('No cleaning evidence directory')
        # Unique file for each explicitly started sequence, never the source template.
        import uuid
        snapshot = self.session.output / ('plan_' + uuid.uuid4().hex + '.json')
        snapshot.write_text(json.dumps(self.plan_snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
        self.event('auto_start', source_path=self.plan_path, snapshot_path=str(snapshot))
        self.auto_seconds = self.pause_seconds = 0.
        self.interventions = 0
        self.pause_started = None
        self.index = 0
        self._start_step()

    def _start_step(self) -> None:
        step = self.steps[self.index]
        self.apply(step.targets, step.seconds)
        self.timer.configure(step.seconds)
        self.timer.start()
        self.state = 'auto_running'
        self.event('step_started', index=self.index, step_id=step.step_id, targets=step.targets, duration_sec=step.seconds)
        self.message = f'Automatic · step {self.index+1}/{len(self.steps)}'

    def confirm_next(self) -> None:
        if self.state != 'auto_wait':
            raise RuntimeError('No step is waiting for confirmation')
        self._resume_connection()
        self._start_step()

    def _resume_connection(self) -> None:
        if getattr(self, 'recovery_blocked_reason', ''):
            raise RuntimeError('Runtime interrupted: zero and release, then prepare cleaning again')
        if self.fault_requires_confirmation:
            raise RuntimeError('Confirm fault recovery before enabling cleaning')
        if self.session.workflow is not None and self.session.workflow.state.value == 'stopped':
            self.session.resume_after_zero()

    def confirm_recovery(self) -> None:
        if getattr(self, 'recovery_blocked_reason', ''):
            raise RuntimeError('Runtime interrupted: zero and release, then prepare cleaning again')
        if self.state != 'fault_zeroed':
            raise RuntimeError('Retry zero and wait for valid readback before confirming recovery')
        self.require_camera()
        self.session.resume_after_zero()
        self.event('fault_recovery_confirmed')
        self.fault_requires_confirmation = False
        self.state = 'ready'
        self.message = 'Recovery confirmed · explicitly select and enable a cleaning mode'

    def select_manual(self) -> None:
        if self.state not in {'ready', 'completed'}:
            raise RuntimeError('Pause automatic cleaning before manual control')
        self.index = -1
        self.state = 'manual_pending'
        self.message = 'Read keyboard instructions, then close the drawer to enable manual control'

    def arm_manual(self) -> None:
        if self.state == 'manual_pending':
            self.require_camera()
            self._resume_connection()
            self.state = 'manual'
            self.event('manual_started')
        elif self.state not in {'paused','manual'}:
            raise RuntimeError('Manual control is not available')
        self.message = ('AUTO PAUSED · manual intervention enabled · pressure remains applied' if self.state=='paused'
                        else 'Manual cleaning control enabled')
        self.event('manual_control_enabled', intervention=self.state=='paused')

    def adjust(self, slot: int, delta: float) -> None:
        if self.state not in {'manual','paused'}:
            raise RuntimeError('Manual mode is not active')
        names = list(self.mapping)
        if slot >= len(names):
            raise ValueError('Channel is not enabled')
        name = names[slot]
        physical = self.mapping[name]
        if name in self.pulses.active:
            raise RuntimeError('Wait for the pulse to finish or stop pressure')
        assert self.session.workflow is not None and self.session.workflow._admission is not None
        ceiling = float(self.session.workflow._admission.pressure_ceiling_mbar or 0)
        target = min(ceiling,max(0.,self.targets.get(physical,0.)+delta))
        self.apply({name:target})
        self.event('manual_adjustment', channel=name, target_mbar=target)

    def pause_auto(self) -> None:
        if self.state != 'auto_running':
            raise RuntimeError('Automatic step is not running')
        self.timer.pause()
        self.state = 'paused'
        self.pause_started = self.clock()
        self.interventions += 1
        self.event('auto_paused', step_id=self.steps[self.index].step_id, remaining_sec=self.timer.snapshot()['remaining_sec'], targets=self.targets)
        self.message = 'AUTO PAUSED · pressure remains applied · confirm return to automatic or stop explicitly'

    def resume_auto(self) -> None:
        if self.state != 'paused':
            raise RuntimeError('Automatic cleaning is not paused')
        self.pulses.cancel()
        remaining = float(self.timer.snapshot()['remaining_sec'])
        if remaining > 0:
            self.apply(self.steps[self.index].targets, remaining)
        self.pause_seconds += self.clock()-(self.pause_started or self.clock())
        self.pause_started = None
        self.timer.start()
        self.state = 'auto_running'
        self.event('auto_resumed', index=self.index, remaining_sec=remaining, pause_total_sec=self.pause_seconds)
        self.message = 'Automatic resumed · original step remaining time'

    def stop(self, reason: str, *, fault: bool = False, after_zero: str = 'ready') -> None:
        self.pulses.cancel()
        self.timer.pause()
        self.fault_requires_confirmation |= fault
        self.after_zero = after_zero
        self.state = 'zeroing'
        self.message = reason + ' · checking actual zero pressure; devices remain connected'
        self.readbacks = {}
        # Physical stop is attempted before any new evidence write.
        try:
            self.session.stop(reason)
            self.targets = dict.fromkeys(self.mapping.values(),0.)
        except Exception:
            self.fault_requires_confirmation = True
            self.state = 'zero_failed'
            raise

    def tick(self) -> None:
        if not self.session.active or self.state in {'idle','release_failed'}:
            return
        if self.state in {'zeroing', 'zero_failed', 'stopped'} or (
                self.session.zero_started is not None and self.state in {'ready','completed','auto_wait','fault_zeroed'}):
            confirmed = self.session.poll_zero()
            self.readbacks = dict(self.session.zero_readbacks)
            if self.session.zero_error:
                self.fault_requires_confirmation = True
                self.state = 'zero_failed'
                self.message = self.session.zero_error
            elif confirmed:
                self.state = 'fault_zeroed' if self.fault_requires_confirmation else self.after_zero
                self.message = ('Valid zero confirmed · confirm fault recovery' if self.fault_requires_confirmation else
                    'Valid zero confirmed · select MANUAL and explicitly enable keys, or release devices')
                if getattr(self, 'recovery_blocked_reason', ''):
                    self.message = 'Valid zero confirmed · release devices, then prepare cleaning again'
                if self.state == 'auto_wait':
                    self.message = 'Valid zero confirmed · confirm the next step'
                elif self.state == 'completed':
                    self.message = 'Cleaning sequence complete · valid zero confirmed'
            else:
                self.state = 'zeroing'
                self.message = 'Checking actual zero pressure; devices remain connected'
            return
        try:
            now = self.clock()
            if self.session.frame_hub is not None:
                health = self.session.frame_hub.get_info().get('framehub_health_state')
                if health not in {'RUNNING','STARTING'}:
                    raise RuntimeError(f'Camera unavailable: {health}')
            self.pulses.tick()
            if now-self.last_poll >= .25:
                self.readbacks = self.session.readbacks()
                self.last_poll = now
            if self.state == 'auto_running' and self.timer.advance():
                self.auto_seconds += self.steps[self.index].seconds
                self.event('step_completed', index=self.index, step_id=self.steps[self.index].step_id)
                self.index += 1
                if self.index >= len(self.steps):
                    self.stop('Automatic steps finished', after_zero='completed')
                    self.event('auto_steps_finished', automatic_sec=self.auto_seconds, paused_sec=self.pause_seconds, interventions=self.interventions)
                elif self.steps[self.index].confirm:
                    self.stop('Next step requires confirmation', after_zero='auto_wait')
                else:
                    self._start_step()
        except Exception as exc:
            try:
                self.stop(str(exc), fault=True)
            except Exception as cleanup:
                self.message = f'{exc}; zero / evidence retry required: {cleanup}'

    def close(self) -> None:
        self.pulses.cancel()
        self.timer.pause()
        self.after_zero = 'ready'
        self.state = 'zeroing'
        try:
            self.session.close()
        except Exception:
            if self.session.release_started:
                self.state = 'release_failed'
                self.message = 'Device release incomplete · retry ZERO AND RELEASE'
            raise
        self.state = 'idle'
        self.readbacks = {}
        self.targets = {}
        self.message = 'Cleaning devices released'
