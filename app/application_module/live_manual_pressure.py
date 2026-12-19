"""Guarded preparation on the existing Live pump; never creates hardware."""
from __future__ import annotations

import json
import math
import logging
from dataclasses import dataclass
from pathlib import Path
import time
import threading
from functools import wraps
from typing import Any, Callable, Literal

from config import Config
from automation_module.sequences.condition_timer import ConditionTimer
from automation_module.sequences.pressure_condition_clock import PressureConditionClock
from data_module.initialization_record import InitializationRecord
from runtime_module.manual_pressure_pulse import PressurePulses, PulseSetting

ManualPressureState = Literal['idle', 'manual', 'timed', 'zeroing', 'handoff', 'complete', 'fault', 'template_wait']

def serialized(method):
    @wraps(method)
    def call(self,*args,**kwargs):
        with self._lock:
            return method(self,*args,**kwargs)
    return call

@dataclass(frozen=True)
class ManualPressureView:
    state: ManualPressureState
    targets: dict[str, float]
    readbacks: dict[str, float]
    message: str
    last_poll: float
    deadline: float | None
    timed_stop_at: float | None
    handoff_complete: bool


class LiveManualPressure:
    def __init__(self, pump: Any, mapping: dict[str, int], output: Path,
                 eligible: Callable[[], bool], changed: Callable[[], None],
                 sync_targets: Callable[[dict[str, float]], None],
                 clock: Callable[[], float] = time.monotonic,
                 current_targets: Callable[[], dict[str, float]] | None = None,
                 scientific_channels: tuple[str, ...] | None = None,
                 independent_deadlines: bool = False):
        if not 1 <= len(mapping) <= 4 or len(set(mapping.values())) != len(mapping):
            raise ValueError('Preparation requires one to four distinct channels')
        self.pump=pump
        self.event_observer: Any = None
        self.storage_failure_handler: Callable[[Exception], None] | None = None
        self.initialization_record: InitializationRecord | None = None
        self.mapping=dict(mapping)
        self.output=output
        self.eligible=eligible
        self.changed=changed
        self.sync_targets=sync_targets
        self.clock=clock
        self.current_targets=current_targets
        self.scientific_channels = set(scientific_channels if scientific_channels is not None else mapping)
        self.handoff_zero_channels: set[str] = set()
        self.handoff_started = 0.
        self._retained_handoff = False
        self._lock=threading.RLock()
        self._deadline_timer:threading.Timer|None=None
        self._owner_thread = threading.get_ident()
        self._pending_targets: dict[str, float] | None = None
        self._timer_generation=0
        self.independent_deadlines=independent_deadlines
        self.continuity_check: Callable[[], None] | None = None
        self._template_step = False
        self.template_timer = ConditionTimer(clock=clock)
        self.template_pressure_clock = PressureConditionClock(
            clock=clock, tolerance_mbar=float(Config.PRESSURE_READY_TOLERANCE_MBAR),
            required_consecutive_samples=int(Config.PRESSURE_READY_CONSECUTIVE_SAMPLES))
        self.template_timing: dict[str, Any] = {}
        self.template_timer_origin = 'from_pressure_ready'
        self._template_last_sample = float('-inf')
        self.timed_stop_at:float|None=None
        self.targets:dict[str,float]={}
        self.readbacks:dict[str,float]={}
        self.state: ManualPressureState = 'idle'
        self.deadline:float|None=None
        self.last_poll=0.
        self.ceiling: float | None = None
        self.zero_samples=0
        self.message='Manual pressure disabled'
        self.monitor_zero = False
        self.zero_requested_at = 0.0
        self.handoff_complete=not (set(mapping)-{'oil','water'})
        for name,physical in mapping.items():
            pump.assign_channel(name,physical)
        self.pulses=PressurePulses(apply=self._apply_one,validate=self._validate,event=self.event,clock=clock)

    def _publish_targets(self) -> None:
        # Protection stays independent of UI ticks; Live state belongs to its owner.
        self._pending_targets = dict(self.targets)
        if threading.get_ident() == self._owner_thread:
            self._flush_targets()

    def _flush_targets(self) -> None:
        if threading.get_ident() != self._owner_thread:
            raise RuntimeError('Live state must be published on its owning thread')
        if self._pending_targets is not None:
            self.sync_targets(dict(self._pending_targets))
            self._pending_targets = None

    @serialized
    def snapshot(self) -> ManualPressureView:
        """Copy related fields under one lock for a consistent UI view."""
        return ManualPressureView(
            self.state, dict(self.targets), dict(self.readbacks), self.message,
            self.last_poll, self.deadline, self.timed_stop_at, self.handoff_complete,
        )

    def _fail_and_stop(self, primary: Exception, context: str) -> None:
        failures = [f'{type(primary).__name__}: {primary}']
        cleanup_failure = None
        try:
            self.stop(str(primary))
        except Exception as cleanup_error:
            cleanup_failure = cleanup_error
            failures.append(f'cleanup {type(cleanup_error).__name__}: {cleanup_error}')
        self.state = 'fault'
        self.message = context + '; zero / retry required: ' + '; '.join(failures)
        # Diagnostics follow every zero attempt, even if a logging handler fails.
        logger = logging.getLogger(__name__)
        logger.error(context, exc_info=(type(primary), primary, primary.__traceback__))
        if cleanup_failure is not None:
            logger.error('Pressure cleanup also failed', exc_info=(
                type(cleanup_failure), cleanup_failure, cleanup_failure.__traceback__))

    def _schedule_deadline(self) -> None:
        self._timer_generation+=1
        if self._deadline_timer is not None:
            self._deadline_timer.cancel()
            self._deadline_timer=None
        if not self.independent_deadlines or self.state not in {'manual','timed'}:
            return
        deadlines=[v for v in (self.deadline,self.timed_stop_at) if v is not None]
        deadlines.extend(p.deadline for p in self.pulses.active.values())
        if self._template_step and self.template_timer_origin == 'from_pressure_ready':
            deadlines.append(self.clock() + 1. / float(Config.PRESSURE_READY_SAMPLING_HZ))
        if not deadlines:
            return
        generation=self._timer_generation
        self._deadline_timer=threading.Timer(max(.001,min(deadlines)-self.clock()),self._deadline_tick,args=(generation,))
        self._deadline_timer.daemon=True
        self._deadline_timer.start()

    @serialized
    def _deadline_tick(self, generation: int) -> None:
        if generation!=self._timer_generation:
            return
        # No Qt, focus, paint or page event is required to restore/zero pressure.
        self._check_deadlines()
        self._schedule_deadline()

    def _check_deadlines(self) -> None:
        if self.state not in {'manual','timed'}:
            return
        try:
            if self.continuity_check is not None:
                self.continuity_check()
            now=self.clock()
            if self._template_step and self.template_timer_origin == 'from_pressure_ready':
                self._advance_template_timer(now)
                return
            if (self.deadline is not None and now>=self.deadline) or (self.timed_stop_at is not None and now>=self.timed_stop_at):
                if self._template_step:
                    self._template_step = False
                    self.deadline = self.timed_stop_at = None
                    self.state = 'template_wait'
                    self.template_timing['duration_completed_monotonic_sec'] = now
                    self.event('liquid_step_completed', targets_mbar=dict(self.targets), timing=dict(self.template_timing))
                    self.message = 'Liquid-path step completed; retaining pressure for the confirmed chain'
                else:
                    self.stop('Preparation duration elapsed')
                return
            self.pulses.tick()
        except Exception as exc:
            self._fail_and_stop(exc, 'Pressure timer failed')

    @serialized
    def cancel_pulses(self) -> None:
        self.pulses.cancel()
        self._schedule_deadline()

    def event(self, action: str, **data: Any) -> None:
        from runtime_module.run_traceability import notify
        from runtime_module.storage_protection import StorageWriteError
        advancing = self.state in {'manual', 'timed', 'template_wait'}
        notify(self.event_observer, action, dict(mapping=self.mapping, **data))
        if getattr(self, 'storage_evidence_error', ''):
            if advancing:
                raise StorageWriteError(self.storage_evidence_error)
            return  # Latched persistence fault; keep monitoring real pressure.
        try:
            self.output.parent.mkdir(parents=True,exist_ok=True)
            with self.output.open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(dict(action=action,monotonic_sec=self.clock(),mapping=self.mapping,**data),ensure_ascii=False)+'\n')
                stream.flush()
        except OSError as exc:
            handler = getattr(self, 'storage_failure_handler', None)
            if not callable(handler):
                raise
            self.storage_evidence_error = str(exc)
            handler(exc)
            if advancing:
                raise StorageWriteError(str(exc)) from exc

    def _validate(self, name: str, value: float) -> None:
        if (name not in self.mapping or not math.isfinite(value) or value < 0
                or (self.ceiling is not None and value > self.ceiling)):
            raise ValueError('Pressure exceeds the confirmed preparation limit or channel mapping')
        self.pump.validate_pressure_target(name,value)

    def _apply_one(self, name: str, value: float) -> None:
        if value != 0 and getattr(self, 'storage_evidence_error', ''):
            from runtime_module.storage_protection import StorageWriteError
            raise StorageWriteError(self.storage_evidence_error)
        if self.continuity_check is not None:
            self.continuity_check()
        self._validate(name,value)
        if self.state not in {'manual', 'timed'} or (self.deadline is not None and self.clock() >= self.deadline):
            raise RuntimeError('Pressure protection has expired')
        requested_ns = time.monotonic_ns()
        accepted = False
        try:
            self.pump.set_pressure(name,value)
            accepted = True
        finally:
            if self.initialization_record is not None:
                try:
                    self.initialization_record.pressure_command(name, value, requested_ns, accepted=accepted)
                except OSError as exc:
                    handler = getattr(self, 'storage_failure_handler', None)
                    if callable(handler):
                        self.storage_evidence_error = str(exc)
                        handler(exc)
                    raise
                except Exception:
                    logging.getLogger(__name__).exception('Initialization evidence could not be recorded')
        self.targets[name]=value
        self._publish_targets()

    def _read(self) -> None:
        values={name:float(self.pump.get_pressure(name)) for name in self.mapping}
        if not all(math.isfinite(v) for v in values.values()):
            raise RuntimeError('Invalid pressure readback')
        validate = getattr(self.pump, 'validate_pressure_readback', None)
        if callable(validate):
            for name, value in values.items():
                validate(name, value)
        self.readbacks=values

    @serialized
    def arm(self) -> None:
        """Manual control uses the pump's confirmed global/run limits, with no session timeout."""
        self._begin()

    def _begin(self, ceiling: float | None = None, seconds: float | None = None, *, timed: bool=False,
               source: str = 'manual') -> None:
        if not self.eligible() or self.state not in {'idle','complete'}:
            raise RuntimeError('Finish pressure preparation or the active production operation first')
        if timed and (ceiling is None or seconds is None or not all(math.isfinite(v) and v>0 for v in (ceiling,seconds))):
            raise ValueError('Enter the approved pressure ceiling and protection duration')
        self.ceiling=ceiling
        if ceiling is not None:
            for name in self.mapping:
                self._validate(name,ceiling)
        self._read()
        if self.current_targets is not None:
            self.targets.update({k:float(v) for k,v in self.current_targets().items() if k in self.mapping})
        # Retain successful setpoints. Initial readback is only an estimate;
        # use the existing near-zero policy, never preserve sensor noise as a target.
        for name,value in self.readbacks.items():
            if name not in self.targets:
                self.targets[name]=0. if abs(value)<=float(Config.PUMP_INITIAL_TARGET_ZERO_SNAP_MBAR) else value
            self._validate(name,self.targets[name])
        self.changed()
        self.handoff_complete=False
        self.zero_samples=0
        self.deadline=None if seconds is None else self.clock()+seconds
        self.timed_stop_at=None
        self.state='timed' if timed else 'manual'
        try:
            event_name = 'liquid_template_enabled' if source == 'liquid_template' else ('timed_enabled' if timed else 'manual_enabled')
            self.event(event_name,ceiling_mbar=ceiling,protection_sec=seconds)
        except Exception as exc:
            self._fail_and_stop(exc, 'Evidence write failed')
            raise
        self.message=('Timed pressure protection active' if timed else 'Global pressure limits active') + '; disabling keys does not zero pressure'
        self._schedule_deadline()

    @serialized
    def adjust(self, name: str, delta: float) -> None:
        if self.state!='manual' or not self.eligible():
            raise RuntimeError('Manual pressure unavailable')
        if name in self.pulses.active:
            raise RuntimeError('Wait for this channel pulse to finish or stop pressure')
        target=max(0.,self.targets[name]+delta)
        self._validate(name,target)
        try:
            self._apply_one(name,target)
            self.event('adjust',channel=name,target_mbar=target)
        except Exception as exc:
            self._fail_and_stop(exc, 'Manual command failed')
            raise

    @serialized
    def pulse(self, name: str, setting: PulseSetting) -> None:
        if self.state!='manual' or not self.eligible():
            raise RuntimeError('Manual pressure unavailable')
        if name in self.pulses.active:
            raise RuntimeError('Pulse already active; wait or stop pressure')
        try:
            self.pulses.start(name,self.targets[name],setting,self.deadline)
            self._schedule_deadline()
        except Exception as exc:
            # Rejected repeated keys must never re-arm or extend a pulse;
            # stopping also prevents restoration after a failed command.
            self._fail_and_stop(exc, 'Pulse rejected or failed')
            raise

    @serialized
    def timed(self, targets: dict[str,float], seconds: float, ceiling: float, protection_sec: float) -> None:
        if not self.eligible() or self.state not in {'idle','complete'}:
            raise RuntimeError('Finish the active pressure operation first')
        if set(targets)!=set(self.mapping):
            raise ValueError('Enter every enabled channel target')
        if not math.isfinite(ceiling) or ceiling<=0:
            raise ValueError('Enter approved pressure ceiling')
        if not math.isfinite(seconds) or seconds<=0 or not math.isfinite(protection_sec) or protection_sec<seconds:
            raise ValueError('Enter a positive duration and a protection limit at least as long')
        self.ceiling=ceiling
        for name,value in targets.items():
            self._validate(name,value)
        self._begin(ceiling,protection_sec,timed=True)
        self.timed_stop_at=self.clock()+seconds
        try:
            for name,value in targets.items():
                self._apply_one(name,value)
            self.event('timed_targets',targets_mbar=targets,duration_sec=seconds,protection_sec=protection_sec)
            self._schedule_deadline()
        except Exception as exc:
            self._fail_and_stop(exc, 'Timed preparation command failed')
            raise

    @serialized
    def start_template_step(self, targets: dict[str, float], seconds: float, *, timer_origin='from_pressure_ready') -> None:
        """Only the confirmed liquid-path coordinator calls this fixed-time operation."""
        if not self.eligible() or self.state not in {'idle', 'complete', 'template_wait'}:
            raise RuntimeError('Finish the active pressure operation first')
        if set(targets) != set(self.mapping) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('Every preparation channel and a positive duration are required')
        if timer_origin not in {'from_pressure_ready', 'from_command'}:
            raise ValueError('Unknown liquid-path timer origin')
        self.ceiling = None  # The pump retains the confirmed global/run limits.
        for name, value in targets.items():
            self._validate(name, value)
        if self.state == 'template_wait':
            self.state = 'complete'
        self._begin(source='liquid_template')
        self.state = 'timed'
        self._template_step = True
        commanded_at = self.clock()
        self.template_timer_origin = timer_origin
        self.template_timer.configure(seconds)
        self.template_pressure_clock.arm_channels(targets, now=commanded_at, source='liquid_template')
        self._template_last_sample = commanded_at
        self.template_timing = dict(timer_origin=timer_origin, pressure_command_monotonic_sec=commanded_at,
                                    duration_sec=seconds, targets_mbar=dict(targets))
        self.timed_stop_at = commanded_at + seconds if timer_origin == 'from_command' else None
        self.deadline = (commanded_at + seconds + float(Config.PRESSURE_TRANSITION_TIMEOUT_SEC)
                         if timer_origin == 'from_pressure_ready' else None)
        try:
            for name, value in targets.items():
                self._apply_one(name, value)
            self.event('liquid_step_started', targets_mbar=dict(targets), duration_sec=seconds,
                       timer_origin=timer_origin, timing=dict(self.template_timing))
            self._schedule_deadline()
        except Exception as exc:
            self._fail_and_stop(exc, 'Liquid-path pressure command failed')
            raise

    def _advance_template_timer(self, now: float) -> None:
        if self.deadline is not None and now >= self.deadline:
            raise TimeoutError('Liquid-path pressure dwell exceeded the existing transition-time allowance')
        origin = self.template_pressure_clock.command_started_at
        if (self.template_pressure_clock.pressure_ready_at is None and origin is not None
                and now - origin >= float(Config.PRESSURE_TRANSITION_TIMEOUT_SEC)):
            raise TimeoutError('Liquid-path pressure did not reach its target before the transition timeout')
        if now - self._template_last_sample < 1. / float(Config.PRESSURE_READY_SAMPLING_HZ):
            return
        self._template_last_sample = now
        self._read()
        self.last_poll = now
        ready = self.template_pressure_clock.observe_channels(self.readbacks, sample_token=now, now=now)
        self.event('readback', actual_mbar=dict(self.readbacks), targets_mbar=dict(self.targets))
        if not ready:
            self.message = 'Waiting for valid pressure readiness before liquid-path dwell'
            return
        if 'pressure_ready_monotonic_sec' not in self.template_timing:
            self.template_timing['pressure_ready_monotonic_sec'] = now
            self.event('liquid_step_pressure_ready', timing=dict(self.template_timing))
        if not self.template_pressure_clock.in_range(0., 0.):
            self.template_timer.pause(now)
            self.message = 'Liquid-path pressure drifted; effective dwell paused'
            return
        self.template_timer.start(now)
        if self.template_timer.advance(now):
            self.template_timing.update(duration_completed_monotonic_sec=now,
                                        condition_timer=self.template_timer.snapshot(now))
            self._template_step = False
            self.deadline = self.timed_stop_at = None
            self.state = 'template_wait'
            self.event('liquid_step_completed', targets_mbar=dict(self.targets), timing=dict(self.template_timing))
            self.message = 'Liquid-path dwell completed; retaining pressure for production'
        else:
            elapsed = self.template_timer.elapsed(now)
            self.message = f'Liquid path: {elapsed:.1f} / {self.template_timer.duration_sec:g} s after pressure readiness'

    @serialized
    def template_timing_snapshot(self) -> dict[str, Any]:
        return dict(self.template_timing, condition_timer=self.template_timer.snapshot())

    @serialized
    def stop(self, reason: str) -> None:
        self._retained_handoff = False
        self._template_step = False
        self.template_timer.pause(self.clock())
        self.pulses.cancel()
        self.deadline=None
        self.timed_stop_at=None
        self.handoff_complete=False
        self.zero_samples=0
        self.readbacks={}
        self.state='zeroing'
        self.zero_requested_at = self.clock()
        self._schedule_deadline()
        errors=[]
        command_failures = []
        # Attempt every owned channel even if a previous command fails.
        for name in self.mapping:
            try:
                self.pump.set_pressure(name,0.)
                self.targets[name]=0.
            except Exception as exc:
                errors.append(f'{name}: {type(exc).__name__}: {exc}')
                command_failures.append((name, exc))
        try:
            self._publish_targets()
        except Exception as exc:
            errors.append(f'state publication: {type(exc).__name__}: {exc}')
            logging.getLogger(__name__).exception('State publication failed after zero requests')
        self.message=reason+' · checking valid zero readback'
        try:
            self.event('stop',reason=reason,command_errors=errors)
        except Exception as exc:
            errors.append(f'evidence: {type(exc).__name__}: {exc}')
            logging.getLogger(__name__).exception('Stop evidence write failed after zero requests')
        if errors:
            self.state='fault'
            self.message='Stop incomplete; retry: '+'; '.join(errors)
            for name, exc in command_failures:
                logging.getLogger(__name__).error('Zero command failed for %s', name,
                    exc_info=(type(exc), exc, exc.__traceback__))
            raise RuntimeError(self.message)

    @serialized
    def operator_stop(self) -> None:
        if self.monitor_zero:
            if self.state == 'zeroing':
                return  # An extra stop must not reset consecutive zero samples.
            if self.state == 'complete':
                self.require_current_zero()
                return
            self.stop('Operator retry zero during Live end')
            return
        if self.state not in {'manual','timed','template_wait','zeroing','handoff','fault'} and not self.eligible():
            raise RuntimeError('Scientific operation active: use the guarded SAFETY STOP control')
        self.stop('Operator preparation stop')

    @serialized
    def keep_pressure_handoff(self) -> None:
        """Explicitly transfer baseline targets, never an active pulse peak."""
        if self.state not in {'manual', 'template_wait'} or not self.eligible():
            raise RuntimeError('Keep-pressure handoff requires idle manual preparation')
        if not self.scientific_channels or not self.scientific_channels.issubset(self.mapping):
            raise RuntimeError('Scientific channels do not match confirmed preparation channels')
        bases = {name:pulse.before_mbar for name,pulse in self.pulses.active.items()}
        self.pulses.cancel()
        self.state = 'handoff'
        self.deadline = self.timed_stop_at = None
        self._schedule_deadline()
        self.handoff_complete = False
        self.handoff_zero_channels = set(self.mapping) - self.scientific_channels
        self.handoff_started = self.clock()
        self.zero_samples = 0
        try:
            for name in self.mapping:
                if name in self.handoff_zero_channels or name in bases:
                    value = 0. if name in self.handoff_zero_channels else bases[name]
                    self._validate(name, value)
                    self.pump.set_pressure(name, value)
                    self.targets[name] = value
            self._read()
            self._publish_targets()
            self.event('keep_pressure_handoff_requested', targets_mbar=self.targets,
                       actual_mbar=self.readbacks, zero_channels=sorted(self.handoff_zero_channels))
            self.message = 'Keeping sequence channel pressure; checking unused channels at zero'
            if not self.handoff_zero_channels:
                self._complete_keep_handoff()
        except Exception as exc:
            self._fail_and_stop(exc, 'Pressure handoff failed')
            raise

    def _complete_keep_handoff(self) -> None:
        self.event('keep_pressure_handoff_completed', targets_mbar=self.targets, actual_mbar=self.readbacks)
        self.state = 'complete'
        self.handoff_complete = True
        self._retained_handoff = True
        self.message = 'Pressure retained for sequence control · independently confirm liquid-path establishment'

    @serialized
    def tick(self) -> None:
        try:
            self._flush_targets()
        except Exception as exc:
            self._fail_and_stop(exc, 'Live state publication failed')
            return
        if self.state not in {'manual','timed','template_wait','zeroing','handoff'} and not (
                self.monitor_zero and self.state == 'complete'):
            return
        try:
            if self.state in {'manual','timed','template_wait'}:
                if not self.eligible():
                    self.stop('Production state changed')
                    return
                self._check_deadlines()
                if self.state=='fault':
                    return
            interval=1./float(Config.PRESSURE_READY_SAMPLING_HZ)
            if self.clock()-self.last_poll<interval:
                return
            self.last_poll=self.clock()
            self._read()
            self.event('readback',actual_mbar=self.readbacks,targets_mbar=self.targets)
            if self.monitor_zero and self.state == 'complete':
                if not self._readbacks_are_zero():
                    raise RuntimeError('Pressure rose during zero-pressure observation')
            if self.state == 'handoff':
                if not self.eligible():
                    raise RuntimeError('Production state changed before pressure handoff completed')
                zero = all(abs(self.readbacks[name]) <= float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR)
                           for name in self.handoff_zero_channels)
                self.zero_samples = self.zero_samples + 1 if zero else 0
                if self.zero_samples >= int(Config.PUMP_WARMUP_ZERO_CONSECUTIVE_SAMPLES):
                    self._complete_keep_handoff()
                elif self.clock() - self.handoff_started >= float(Config.PUMP_WARMUP_ZERO_TIMEOUT_SEC):
                    raise RuntimeError('Unused channel zero verification timed out')
            if self.state=='zeroing':
                zero=all(abs(v)<=float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR) for v in self.readbacks.values())
                self.zero_samples=self.zero_samples+1 if zero else 0
                if self.zero_samples>=int(Config.PUMP_WARMUP_ZERO_CONSECUTIVE_SAMPLES):
                    self.event('zero_confirmed')
                    self.state='complete'
                    self.handoff_complete=True
                    self.message='Valid zero confirmed · pressure preparation released'
                elif self.monitor_zero and self.clock() - self.zero_requested_at >= float(Config.PUMP_WARMUP_ZERO_TIMEOUT_SEC):
                    raise RuntimeError('Live end zero verification timed out; retry zero')
        except Exception as exc:
            self._fail_and_stop(exc, 'Pressure preparation failed')

    @serialized
    def require_handoff(self) -> None:
        if self.state not in {'idle','complete'} or not self.handoff_complete:
            raise RuntimeError('Finish manual preparation: choose KEEP PRESSURE or ZERO AND HANDOFF, then wait for confirmation')

    def _readbacks_are_zero(self) -> bool:
        return bool(set(self.readbacks) == set(self.mapping) and all(
            abs(value) <= float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR)
            for value in self.readbacks.values()))

    @serialized
    def require_current_zero(self) -> None:
        """Re-read before release; an earlier confirmation is not current evidence."""
        if self.state != 'complete' or not self.handoff_complete or self._retained_handoff:
            raise RuntimeError('Wait for valid zero confirmation before release')
        try:
            self._read()  # Adapter readback validity remains authoritative.
            self.last_poll = self.clock()
            if not self._readbacks_are_zero():
                raise RuntimeError('Pressure is no longer zero; retry zero before release')
        except Exception as exc:
            self._fail_and_stop(exc, 'Release zero verification failed')
            raise

    @serialized
    def before_close(self) -> None:
        self.cancel_pulses()
        if self.state not in {'idle','complete'} or not self.handoff_complete or self._retained_handoff:
            if self.state!='zeroing':
                self.stop('Live ending')
            raise RuntimeError('Pressure zero requested; wait for valid zero confirmation, then retry End Live / Exit')
