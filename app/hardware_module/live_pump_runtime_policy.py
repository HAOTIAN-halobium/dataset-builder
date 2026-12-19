from __future__ import annotations

import time
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from hardware_module.pump_contract import supports_reconnect
from hardware_module.pump_safety_lock import PumpPressureSafetyError
from runtime_module.fault_contract import FaultTracker
from runtime_module.storage_protection import StorageWriteError


class _PressureReading(Protocol):
    @property
    def oil_actual_mbar(self) -> float | None: ...

    @property
    def water_actual_mbar(self) -> float | None: ...

    @property
    def source_id(self) -> str: ...

    @property
    def valid(self) -> bool: ...

    @property
    def invalid_reason(self) -> str | None: ...

    @property
    def timestamp_utc_ns(self) -> int | None: ...

    @property
    def timestamp_monotonic_ns(self) -> int | None: ...


@dataclass(frozen=True)
class _PressureReadingView:
    oil_actual_mbar: float | None
    water_actual_mbar: float | None
    source_id: str
    valid: bool
    invalid_reason: str | None = None
    timestamp_utc_ns: int | None = None
    timestamp_monotonic_ns: int | None = None
    channels: dict = field(default_factory=dict)


@dataclass
class LivePumpRuntimePolicy:
    read_interval_sec: float = 0.1
    pressure_ready_sample_interval_sec: float = 0.5
    zombie_target_floor_mbar: float = 15.0
    zombie_noise_band_mbar: float = 5.0
    fault_trip_count: int = 15
    reconnect_interval_sec: float = 3.0
    pump_error_state: int = 99
    telemetry_source: Any = None
    telemetry_recorder: Any = None
    _last_read_attempt_time: float | None = field(default=None, init=False, repr=False)
    _fault_tracker: FaultTracker = field(
        default_factory=lambda: FaultTracker("pump.runtime_policy"),
        init=False,
        repr=False,
    )

    def build_current_targets(self, flow) -> dict[str, float]:
        if getattr(flow, 'auto_state', None) == self.pump_error_state or getattr(flow, '_pump_fault_requires_reprepare', False):
            return {name: 0.0 for name in (getattr(flow, 'scientific_mapping', {}) or {'oil': 0, 'water': 1})}
        if getattr(flow, 'scientific_mapping', {}):
            if flow.auto_state == self.pump_error_state or getattr(flow, 'emergency_stop_reason_pending', False):
                return {name: 0.0 for name in flow.scientific_mapping}
            return flow.current_channel_targets()
        stop_record = getattr(flow, "emergency_stop_record", {})
        if getattr(flow, "emergency_stop_reason_pending", False) or stop_record.get("recovery_required"):
            return {"oil": 0.0, "water": 0.0}
        return {
            "oil": float(getattr(flow, "manual_p_oil", 0.0)),
            "water": float(getattr(flow, "manual_p_water", 0.0)),
        }

    def process_runtime_cycle(self, flow, raw_frame, current_time) -> None:
        if flow.auto_state != self.pump_error_state and not bool(flow.pump_is_offline):
            self._poll_pressures(flow, current_time)

        if flow.auto_state == self.pump_error_state:
            self._attempt_reconnect(flow, raw_frame, current_time)

    def handle_command_failure(self, flow, exc: Exception) -> None:
        """Immediately trip the existing fault path after an COMPONENT write failure."""
        self._enter_pump_error_state(flow, exc)

    def _poll_pressures(self, flow, current_time) -> None:
        if current_time - float(getattr(flow, "last_pump_read_time", 0.0)) < self.read_interval_sec:
            return
        if self._last_read_attempt_time is not None and current_time - self._last_read_attempt_time < self.read_interval_sec:
            return
        # Failed reads obey the same configured cadence as successful reads.
        # Faster main ticks must not multiply fault votes for one short outage.
        self._last_read_attempt_time = current_time

        targets = self.build_current_targets(flow)
        try:
            reading = self._read_pressures(flow, targets)
            if getattr(flow, 'scientific_mapping', {}):
                channel_values = getattr(reading, 'channels', {})
                flow.scientific_actual = {k: channel_values.get(k, {}).get('actual_mbar')
                    if channel_values.get(k, {}).get('valid') else None for k in flow.scientific_mapping}
            if not reading.valid:
                self._record_run_pressure_sample(flow, reading, targets)
                raise ConnectionError(reading.invalid_reason or "pressure_read_failed")

            real_oil = reading.oil_actual_mbar
            real_water = reading.water_actual_mbar
            values = (getattr(flow, 'scientific_actual', {}) or {'oil': real_oil, 'water': real_water})
            validate = getattr(getattr(flow, 'pump', None), 'validate_pressure_readback', None)
            for name, value in values.items():
                if value is None or not math.isfinite(float(value)):
                    raise PumpPressureSafetyError(f'Invalid pressure readback: {name}={value}')
                if callable(validate):
                    validate(name, float(value))
            flow.real_p_oil = real_oil
            flow.real_p_water = real_water

            channel_zombie = any(float(targets.get(k, 0)) > self.zombie_target_floor_mbar and
                v is not None and abs(float(v)) < self.zombie_noise_band_mbar
                for k, v in getattr(flow, 'scientific_actual', {}).items())
            if channel_zombie or self._is_zombie_pressure(targets, real_oil, real_water):
                reading = _PressureReadingView(
                    real_oil,
                    real_water,
                    reading.source_id,
                    False,
                    "zombie_pressure_sensor_reading",
                    reading.timestamp_utc_ns, reading.timestamp_monotonic_ns,
                    {name: {**value, **({'valid': False, 'invalid_reason': 'zombie_pressure_sensor_reading'}
                        if float(targets.get(name, 0)) > self.zombie_target_floor_mbar and value.get('actual_mbar') is not None
                        and abs(float(value['actual_mbar'])) < self.zombie_noise_band_mbar else {})}
                     for name, value in dict(getattr(reading, 'channels', {}) or {}).items()},
                )
                self._record_run_pressure_sample(flow, reading, targets)
                raise ConnectionError("检测到传感器底噪异常(疑似物理断线)")

            self._record_run_pressure_sample(flow, reading, targets)
            if getattr(flow, "pump_error_count", 0) > 0:
                flow.pump_error_count = 0
            flow.last_pump_read_time = current_time
            self._publish_pressure_ready_sample(flow, current_time)
        except PumpPressureSafetyError as exc:
            # A dangerous readback is not a vote in the connection retry counter.
            self._enter_pump_error_state(flow, exc)
        except StorageWriteError:
            raise  # Persistence must never cast a device-fault vote.
        except Exception as exc:
            flow.pump_error_count += 1
            if flow.pump_error_count >= self.fault_trip_count:
                self._enter_pump_error_state(flow, exc)

    def _publish_pressure_ready_sample(self, flow, current_time) -> bool:
        """Publish one fresh sample identity at the configured readiness cadence."""
        last_time = float(getattr(flow, "last_pressure_ready_sample_time", 0.0) or 0.0)
        if current_time - last_time < self.pressure_ready_sample_interval_sec:
            return False
        flow.pressure_ready_sample_id = int(
            getattr(flow, "pressure_ready_sample_id", 0) or 0
        ) + 1
        flow.last_pressure_ready_sample_time = float(current_time)
        return True

    def _read_pressures(self, flow, targets) -> _PressureReading:
        source = self.telemetry_source
        read_sample = getattr(source, "read_sample", None)
        if callable(read_sample):
            try:
                candidate = read_sample(targets=targets)
            except Exception as exc:
                return _PressureReadingView(
                    None,
                    None,
                    "pressure_telemetry_source",
                    False,
                    f"{type(exc).__name__}: {exc}",
                )
            return self._normalize_pressure_reading(candidate)

        try:
            return _PressureReadingView(
                float(flow.pump.get_pressure("oil")),
                float(flow.pump.get_pressure("water")),
                "live_pump_legacy_direct",
                True,
            )
        except Exception as exc:
            return _PressureReadingView(
                None,
                None,
                "live_pump_legacy_direct",
                False,
                f"{type(exc).__name__}: {exc}",
            )

    @staticmethod
    def _normalize_pressure_reading(candidate: Any) -> _PressureReading:
        """Fail closed when a telemetry plug-in violates its reading contract."""
        try:
            oil_raw = candidate.oil_actual_mbar
            water_raw = candidate.water_actual_mbar
            source_id = str(candidate.source_id)
            valid = bool(candidate.valid)
            reason_raw = candidate.invalid_reason
            timestamp_utc_raw = getattr(candidate, "timestamp_utc_ns", None)
            timestamp_monotonic_raw = getattr(candidate, "timestamp_monotonic_ns", None)
        except Exception as exc:
            return _PressureReadingView(
                None,
                None,
                "pressure_telemetry_source",
                False,
                f"invalid_pressure_reading_contract: {type(exc).__name__}: {exc}",
            )

        try:
            oil = None if oil_raw is None else float(oil_raw)
            water = None if water_raw is None else float(water_raw)
        except (TypeError, ValueError) as exc:
            return _PressureReadingView(
                None,
                None,
                source_id or "pressure_telemetry_source",
                False,
                f"invalid_pressure_value: {type(exc).__name__}: {exc}",
            )

        reason = None if reason_raw is None else str(reason_raw)
        try:
            timestamp_utc_ns = (
                None if timestamp_utc_raw is None else int(timestamp_utc_raw)
            )
            timestamp_monotonic_ns = (
                None
                if timestamp_monotonic_raw is None
                else int(timestamp_monotonic_raw)
            )
        except (TypeError, ValueError) as exc:
            return _PressureReadingView(
                oil,
                water,
                source_id or "pressure_telemetry_source",
                False,
                f"invalid_pressure_timestamp: {type(exc).__name__}: {exc}",
            )
        channels = getattr(candidate, 'channels', {})
        if channels:
            import math
            if not isinstance(channels, dict) or not all(isinstance(v, dict) for v in channels.values()):
                return _PressureReadingView(None, None, source_id, False, 'invalid_channel_reading_contract')
            if valid and not all(v.get('valid') and v.get('actual_mbar') is not None and math.isfinite(float(v['actual_mbar'])) for v in channels.values()):
                return _PressureReadingView(None, None, source_id, False, 'valid_channel_reading_missing_value')
            return candidate
        if valid and (oil is None or water is None):
            return _PressureReadingView(
                oil,
                water,
                source_id or "pressure_telemetry_source",
                False,
                "valid_pressure_reading_missing_value",
            )
        return _PressureReadingView(
            oil,
            water,
            source_id or "pressure_telemetry_source",
            valid,
            reason,
            timestamp_utc_ns,
            timestamp_monotonic_ns,
        )

    def _is_zombie_pressure(self, targets, real_oil, real_water) -> bool:
        oil_is_zombie = (
            float(targets.get("oil", 0.0)) > self.zombie_target_floor_mbar
            and real_oil is not None
            and abs(float(real_oil)) < self.zombie_noise_band_mbar
        )
        water_is_zombie = (
            float(targets.get("water", 0.0)) > self.zombie_target_floor_mbar
            and real_water is not None
            and abs(float(real_water)) < self.zombie_noise_band_mbar
        )
        return bool(oil_is_zombie or water_is_zombie)

    def _record_run_pressure_sample(self, flow, reading, targets) -> bool:
        recorder = self.telemetry_recorder
        record_if_due = getattr(recorder, "record_reading_if_due", None)
        if not callable(record_if_due):
            return False

        try:
            return bool(
                record_if_due(
                    reading,
                    targets=targets,
                    context=self._build_pressure_context(flow),
                )
            )
        except OSError as exc:
            raise StorageWriteError("Pressure history write failed: " + str(exc)) from exc

    @staticmethod
    def _build_pressure_context(flow) -> dict:
        sequence_step_id = ""
        status_getter = getattr(flow, "get_pressure_sequence_status", None)
        if callable(status_getter):
            try:
                status = status_getter()
            except Exception:
                status = {}
            current_step = status.get("current_step") if isinstance(status, dict) else None
            if isinstance(current_step, dict):
                sequence_step_id = str(current_step.get("step_id") or "")

        writer = getattr(flow, "writer", None)
        workflow_snapshot_getter = getattr(flow, "get_workflow_state_snapshot", None)
        try:
            workflow_snapshot_raw = (
                workflow_snapshot_getter()
                if callable(workflow_snapshot_getter)
                else {}
            )
        except Exception:
            workflow_snapshot_raw = {}
        workflow_snapshot = (
            workflow_snapshot_raw
            if isinstance(workflow_snapshot_raw, Mapping)
            else {}
        )

        return {
            "intake_mode": getattr(flow, "intake_mode", ""),
            "auto_state": getattr(flow, "auto_state", ""),
            "sequence_step_id": sequence_step_id,
            "runtime_phase": str(workflow_snapshot.get("state_name") or ""),
            "point_id": str(getattr(writer, "current_point_id", "") or ""),
            "seq_id": str(getattr(writer, "current_seq_id", "") or ""),
        }

    def _enter_pump_error_state(self, flow, exc: Exception) -> None:
        safety_violation = isinstance(exc, PumpPressureSafetyError)
        fault_label = 'Pressure safety boundary violated' if safety_violation else 'Pump connection or sensor fault'
        print(f"\n[Pump] {fault_label}: {exc}")
        print(">> Action: interrupt recording and enter the pump fault state.")

        flow._pump_fault_requires_reprepare = True
        flow.auto_advance_pending = {}
        flow.pulse_oil_end_time = flow.pulse_water_end_time = 0.0
        if getattr(flow, 'scientific_mapping', {}):
            flow.auto_advance_pending = {}
            flow.pulse_oil_end_time = flow.pulse_water_end_time = 0.0
            try:
                flow._zero_scientific_channels()
            except Exception as stop_error:
                exc.add_note(f'All-channel zero recovery: {stop_error}')
        else:
            # Attempt both outputs before file finalization, including when the
            # first COMPONENT call fails. Never replay old pressure after reconnect.
            for name in ('oil', 'water'):
                try:
                    flow.pump.set_pressure(name, 0.0)
                except Exception as stop_error:
                    exc.add_note(f'{name} zero request failed: {stop_error}')
        previous_state = flow.auto_state
        preserve_finalize = bool(getattr(flow, "early_finalize_context", {}))
        control_stop_context = getattr(flow, "control_stop_context", {})
        abort_control_stop = bool(control_stop_context)
        if abort_control_stop:
            # The two-second evidence tail after X/G still belongs to an unfinished transaction. If the pump disconnects during this interval,
            # fail closed so the main loop cannot later commit it as a normal operator stop.
            previous_state = control_stop_context.get("source_state", previous_state)
        flow.pump_is_offline = True
        flow.pump_error_count = 0
        recording = {}
        recording_stop_error = ""
        try:
            recording = flow.stop_active_recording()
        except Exception as stop_exc:
            recording_stop_error = f"{type(stop_exc).__name__}: {stop_exc}"
            print(f">> Additional warning: recording stop failed; pump fault state remains locked. ({recording_stop_error})")
        if preserve_finalize:
            context = flow.early_finalize_context
            context["recording_stopped"] = not bool(recording_stop_error)
            context["recorder_stop_time"] = time.time()
            context["recording"] = recording
            context["recording_stop_error"] = recording_stop_error
            context["pump_failure_during_finalize"] = f"{type(exc).__name__}: {exc}"
            context["recovery_retry_safe"] = False
        else:
            if abort_control_stop:
                flow.control_stop_context = {}
            try:
                flow.writer.abort_sequence()
                if hasattr(flow, "mark_sequence_interrupted"):
                    flow.mark_sequence_interrupted("pump_disconnect")
            except Exception as record_error:
                exc.add_note(f'Pump fault evidence pending: {record_error}')
        transition = getattr(flow, "enter_pump_error_state", None)
        if not callable(transition):
            raise RuntimeError("Live flow does not expose enter_pump_error_state()")
        transition(previous_state)
        self._fault_tracker.report(
            "pressure_safety_violation" if safety_violation else "pump_connection_lost",
            f"{type(exc).__name__}: {exc}" + (
                ' | ' + '; '.join(exc.__notes__) if getattr(exc, '__notes__', None) else ''),
            evidence_status=(
                "operator_finalize_reconciliation_required"
                if preserve_finalize
                else (
                    "control_stop_aborted"
                    if abort_control_stop
                    else "point_aborted"
                )
            ),
            recovery_owner="pump_runtime_then_operator",
        )

    def _attempt_reconnect(self, flow, raw_frame, current_time) -> bool:
        if current_time - float(getattr(flow, "last_reconnect_time", 0.0)) <= self.reconnect_interval_sec:
            return False

        flow.last_reconnect_time = current_time

        if not supports_reconnect(flow.pump):
            if hasattr(flow, "set_status_message"):
                flow.set_status_message(
                    "Current pump controller does not support reconnect recovery.",
                    duration_sec=4.0,
                )
            return False

        try:
            recovered = bool(
                flow.pump.reconnect(current_targets=self.build_current_targets(flow))
            )
        except Exception:
            return False

        if not recovered:
            return False

        print("\n[Builder] 🔌 Pump communication restored; checking interrupted acquisition state...")
        flow.pump_error_count = 0
        flow.pump_is_offline = False
        flow.last_pump_read_time = current_time
        self._fault_tracker.clear()
        flow.restore_after_pump_reconnect(raw_frame)
        return True

    def get_status(self) -> dict:
        return {"fault": self._fault_tracker.snapshot()}
