"""Explicit maintenance ownership over the shared cleaner workflow; inert until admitted."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
import json
import math
import uuid
import time

from config import Config

from application_module.operation_coordinator import OperationCoordinator
from runtime_module.chip_cleaner_workflow import (
    ChipCleanerWorkflow, CleanerAdmission, CleanerHumanChecklist, CleanerPhysicalChannel,
)
from runtime_module.offline_execution import LeaseReceipt
from runtime_module.frame_hub import FrameHub


@dataclass(frozen=True)
class CleaningBinding:
    channels: tuple[CleanerPhysicalChannel, ...]
    output_root: Path
    identity: dict[str, Any]
    factory: Callable[[], Any]
    validate_controller: Callable[[Any], None]
    camera_factory: Callable[[], Any] | None = None
    validate_camera: Callable[[Any], None] | None = None


class _PhysicalPump:
    """Translate declared physical selections to ordinary guarded pump channel names."""
    def __init__(self, controller: Any, channels: tuple[CleanerPhysicalChannel, ...]):
        self.controller = controller
        self.names = {c.physical_index: f"cleaning_{c.physical_index}" for c in channels}
        for physical, name in self.names.items():
            controller.assign_channel(name, physical)

    def validate_pressure_target(self, physical_channel: int, target: float) -> None:
        self.controller.validate_pressure_target(self.names[physical_channel], target)

    def set_pressure(self, physical_channel: int, pressure_mbar: float) -> None:
        self.controller.set_pressure(self.names[physical_channel], pressure_mbar)

    def get_pressure(self, physical_channel: int) -> float:
        value = float(self.controller.get_pressure(self.names[physical_channel]))
        if not math.isfinite(value):
            raise RuntimeError("Pressure readback is not finite")
        return value

    def emergency_stop_all(self) -> None:
        self.controller.emergency_stop_all()

    def close(self) -> None:
        self.controller.close()


class ProductionCleaningSession:
    def __init__(self, coordinator: OperationCoordinator, binding: Callable[[], CleaningBinding],
                 clock: Callable[[], float] = time.monotonic):
        self.coordinator = coordinator
        self.event_observer: Any = None
        self.binding = binding
        self.workflow: ChipCleanerWorkflow | None = None
        self.controller: Any = None
        self.lease: LeaseReceipt | None = None
        self.output: Path | None = None
        self.events: list[dict[str, Any]] = []
        self._saved = 0
        self._zero_completed = False
        self.camera: Any = None
        self.frame_hub: FrameHub | None = None
        self.binding_snapshot: CleaningBinding | None = None
        self.clock = clock
        self.zero_started: float | None = None
        self.zero_last_poll = float('-inf')
        self.zero_samples = 0
        self.zero_confirmed = False
        self.zero_error = ''
        self.zero_readbacks: dict[int, float] = {}
        self.release_started = False

    @property
    def active(self) -> bool:
        return self.lease is not None or self.controller is not None or self.camera is not None or self.frame_hub is not None

    def _event(self, action: str, **values: Any) -> None:
        from runtime_module.run_traceability import notify
        notify(self.event_observer, action, values)
        self.events.append(dict(action=action, at=datetime.now().astimezone().isoformat(), **values))
        self.flush()

    def flush(self) -> None:
        if self.output is None:
            return
        while self._saved < len(self.events):
            with (self.output / 'cleaning_events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(self.events[self._saved], ensure_ascii=False) + '\n')
                stream.flush()
            self._saved += 1

    def admit(self, indices: tuple[int, ...], ceiling: float, checklist: CleanerHumanChecklist,
              *, confirmed_binding: CleaningBinding | None = None, gas_path_clear: bool = False) -> None:
        if self.active:
            raise RuntimeError("Cleaning is already admitted; close it before rebinding")
        if not indices or len(set(indices)) != len(indices):
            raise ValueError("Select distinct physical channels")
        if not math.isfinite(ceiling) or ceiling <= 0:
            raise ValueError("Enter the approved pressure ceiling")
        if not all((checklist.reservoir_changed, checklist.waste_tube_sample_checked,
                    checklist.physical_mapping_confirmed, checklist.safe_range_confirmed,
                    checklist.onsite_observer_ready, checklist.checkpoint_ref.strip())):
            raise ValueError("Complete every fluid-change check and enter the approved procedure reference")
        if not gas_path_clear:
            raise ValueError('Confirm the gas path is clear before manual pressure admission')
        binding = self.binding()  # Actual host state, never the checkboxes, decides ownership.
        if not 1 <= len(indices) <= 4:
            raise ValueError('Cleaning supports one to four confirmed channels')
        if confirmed_binding is not None and (binding.channels != confirmed_binding.channels
                or binding.identity != confirmed_binding.identity or binding.output_root != confirmed_binding.output_root):
            raise RuntimeError('Cleaning configuration changed; confirm the inherited mapping again')
        mapping = binding.identity.get('channel_mapping')
        if mapping is not None and set(indices) != set(mapping.values()):
            raise ValueError('Cleaning must inherit every confirmed mapped channel')
        selected = tuple(c for c in binding.channels if c.physical_index in indices)
        if len(selected) != len(indices):
            raise ValueError("Selected channels are absent from current discovery")
        if self.coordinator.current() is not None:
            raise RuntimeError("End Live, Offline or Pump Tester and release devices before cleaning")
        # The existing LIVE lease represents exclusive instrument ownership, with a distinct owner.
        self.lease = self.coordinator.acquire_live('production-cleaning-' + uuid.uuid4().hex[:10])
        self.events = []
        self._saved = 0
        self.workflow = None
        self.output = None
        self._zero_completed = False
        self.zero_started = None
        self.zero_confirmed = False
        self.zero_error = ''
        self.binding_snapshot = binding
        self.release_started = False
        try:
            folder = binding.output_root / 'maintenance' / ('cleaning_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
            folder.mkdir(parents=True, exist_ok=False)
            self.output = folder
            self._event('admission_requested', identity=binding.identity, channels=list(indices), ceiling_mbar=ceiling, checklist={**asdict(checklist), 'gas_path_clear': gas_path_clear})
            if binding.camera_factory is not None:
                self.camera = binding.camera_factory()
                if not self.camera.start():
                    raise RuntimeError('Cleaning camera did not start')
                if binding.validate_camera is not None:
                    binding.validate_camera(self.camera)
                self.frame_hub = FrameHub(self.camera, max_buffer_size=2, store_recent_buffer=False, copy_on_read=False, name='CleaningFrameHub')
                if not self.frame_hub.start():
                    raise RuntimeError('Cleaning frame acquisition did not start')
                self._event('camera_opened', info=self.camera.get_info())
            self.controller = binding.factory()
            binding.validate_controller(self.controller)
            port = _PhysicalPump(self.controller, selected)
            # Validate the operator's envelope against the actual adapter before any non-zero command.
            for index in indices:
                port.validate_pressure_target(index, ceiling)
            port.emergency_stop_all()
            self.workflow = ChipCleanerWorkflow(port, require_exact_readback=False)
            receipt = self.workflow.admit(CleanerAdmission(
                acquisition_inactive=True, physical_channels=selected,
                pressure_ceiling_mbar=ceiling, admission_evidence_ref=str(folder),
                run_ended=True, devices_released=True, exclusive_lease_id=self.lease.owner_id))
            if not receipt.accepted:
                raise RuntimeError(receipt.detail)
            receipt = self.workflow.confirm_fluid_change(checklist=checklist)
            if not receipt.accepted:
                raise RuntimeError(receipt.detail)
            self._event('admitted', component_load_info=getattr(self.controller, 'component_load_info', None))
        except Exception as exc:
            self.controller = self.controller or getattr(exc, 'pending_pressure_controller', None)
            try:
                self.close()
            except Exception as cleanup:
                raise RuntimeError(f"{exc}; cleaning cleanup pending: {cleanup}") from exc
            raise

    def set_pressure(self, channel: int, target: float, duration: float | None = None) -> None:
        if self.workflow is None or not self.active:
            raise RuntimeError("Admit cleaning first")
        if duration is not None and (not math.isfinite(duration) or duration <= 0):
            raise ValueError("Enter a positive approved duration")
        self.zero_confirmed = False
        self.zero_started = None
        receipt = self.workflow.set_pressure(channel, target, duration_sec=duration)
        try:
            self._event('pressure', receipt=asdict(receipt))
        except Exception:
            self.workflow.emergency_stop(reason='Cleaning evidence write failed')
            raise
        if not receipt.accepted:
            raise RuntimeError(receipt.detail)

    def readbacks(self) -> dict[int, float]:
        if self.workflow is None or self.workflow.state.value == 'closed':
            return {}
        port = self.workflow.pump
        admission = self.workflow._admission
        if admission is None:
            return {}
        try:
            values = {c.physical_index: float(port.get_pressure(c.physical_index)) for c in admission.physical_channels}
            if not all(math.isfinite(v) for v in values.values()):
                raise RuntimeError('Invalid pressure readback')
            if self.zero_started is not None and any(abs(v) > float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR) for v in values.values()):
                self.zero_confirmed = False
                self.zero_samples = 0
            self._event('readback', pressures_mbar=values)
            return values
        except Exception:
            self.workflow.emergency_stop(reason='Cleaning readback or evidence failed')
            raise

    def finish_channel(self, channel: int) -> None:
        if self.workflow is None:
            raise RuntimeError('Cleaning is not admitted')
        receipt = self.workflow.set_pressure(channel, 0)
        try:
            self._event('duration_elapsed', receipt=asdict(receipt))
            if not receipt.accepted:
                raise RuntimeError(receipt.detail)
        except Exception:
            self.workflow.emergency_stop(reason='Timed zero or evidence failed')
            raise

    def stop(self, reason: str = 'Operator cleaning stop') -> None:
        self.zero_started = self.clock()
        self.zero_last_poll = float('-inf')
        self.zero_samples = 0
        self.zero_confirmed = False
        self.zero_error = ''
        self.zero_readbacks = {}
        if self.workflow is None:
            if self.controller is not None:
                self.controller.emergency_stop_all()
            return
        receipt = self.workflow.emergency_stop(reason=reason)
        if not receipt.accepted:
            self.zero_error = 'Zero command failed; keep devices owned and retry'
        try:
            self._event('stop', receipt=asdict(receipt))
        except Exception as exc:
            self.zero_error = self.zero_error or f'Zero evidence failed: {exc}'
            raise
        if self.zero_error:
            raise RuntimeError(self.zero_error)

    def poll_zero(self) -> bool:
        """Read each admitted channel afresh; command acceptance alone is insufficient.

        Adapters currently expose synchronous reads, not sample timestamps. This
        detects stuck-high/invalid reads, not a vendor returning cached false zeros.
        """
        if self.zero_started is None or self.workflow is None:
            return False
        if self.clock() - self.zero_last_poll < 1. / float(Config.PUMP_WARMUP_ZERO_SAMPLING_HZ):
            return self.zero_confirmed
        self.zero_last_poll = self.clock()
        try:
            self.zero_readbacks = self.readbacks()
            admission = self.workflow._admission
            expected = {c.physical_index for c in admission.physical_channels} if admission else set()
            valid = bool(expected) and set(self.zero_readbacks) == expected and all(
                abs(v) <= float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR) for v in self.zero_readbacks.values())
            self.zero_samples = self.zero_samples + 1 if valid else 0
            if not valid:
                self.zero_confirmed = False
            if not self.zero_error and self.zero_samples >= int(Config.PUMP_WARMUP_ZERO_CONSECUTIVE_SAMPLES):
                if not self.zero_confirmed:
                    self._event('zero_confirmed', pressures_mbar=self.zero_readbacks, samples=self.zero_samples)
                self.zero_confirmed = True
            if not self.zero_confirmed and self.clock() - self.zero_started >= float(Config.PUMP_WARMUP_ZERO_TIMEOUT_SEC):
                self.zero_error = self.zero_error or 'Zero readback timed out; inspect pressure and retry STOP / ZERO'
        except Exception as exc:
            self.zero_readbacks = {}
            self.zero_samples = 0
            self.zero_confirmed = False
            self.zero_error = f'Zero readback / evidence failed: {exc}; retry STOP / ZERO'
        return self.zero_confirmed and not self.zero_error

    def resume_after_zero(self) -> None:
        if self.release_started:
            raise RuntimeError('Device release is incomplete; retry release before reconnecting')
        self.readbacks()  # A fresh adapter read is required at the transition itself.
        if not self.zero_confirmed or self.zero_error or self.workflow is None:
            raise RuntimeError('Wait for valid zero pressure; failures require a successful retry')
        current = self.binding()
        previous = self.binding_snapshot
        if previous is None or (current.identity, current.channels, current.output_root) != (previous.identity, previous.channels, previous.output_root):
            raise RuntimeError('Device or channel connections changed; release and confirm preparation again')
        self._event('resume_after_verified_zero')
        self.workflow.resume_after_verified_zero()
        self.zero_started = None

    def close(self) -> None:
        # A failed close retains controller/lease for an explicit retry.
        if self.controller is not None and self.workflow is not None:
            if self.zero_started is None or self.zero_error:
                self.stop('Release requested')
            self.readbacks()
            if not self.poll_zero():
                raise RuntimeError(self.zero_error or 'Checking actual zero pressure; keep this window open and retry release after confirmation')
        errors = []
        self.release_started = True
        if self.controller is not None:
            try:
                if self.workflow is not None:
                    receipt = self.workflow.close()
                    if not receipt.accepted:
                        raise RuntimeError(receipt.detail)
                else:
                    self.controller.emergency_stop_all()
                    self.controller.close()
                self.controller = None
                self._zero_completed = True
            except Exception as exc:
                errors.append(str(exc))
        if self.frame_hub is not None:
            try:
                if not self.frame_hub.stop():
                    raise RuntimeError('Cleaning acquisition has not stopped')
                self.frame_hub = None
            except Exception as exc:
                errors.append(str(exc))
        if self.camera is not None and self.frame_hub is None:
            try:
                if self.camera.close() is False:
                    raise RuntimeError('Cleaning camera close failed')
                self.camera = None
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError('; '.join(errors))
        self._event('closed', zero_command_completed=self._zero_completed,
                    valid_zero_confirmed=self.zero_confirmed, controller_released=True)
        if self.lease is not None:
            self.coordinator.release(self.lease)
            self.lease = None
        # This observational event follows actual release and cannot veto zero/release.
        from runtime_module.run_traceability import notify
        notify(self.event_observer, 'released', {'valid_zero_confirmed': self.zero_confirmed})


__all__ = ['CleaningBinding', 'ProductionCleaningSession']
