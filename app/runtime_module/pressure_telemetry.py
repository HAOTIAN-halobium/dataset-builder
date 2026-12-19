from __future__ import annotations

import math
import json
import time
import uuid
from threading import RLock
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence, runtime_checkable

from runtime_module.pressure_history_index import PressureHistoryIndex

from data_module.pressure_telemetry_sidecar import (
    append_pressure_telemetry_sample,
    ensure_pressure_telemetry_sidecar,
    read_pressure_telemetry_samples,
)


@dataclass(frozen=True)
class PressureSourceReading:
    oil_actual_mbar: Optional[float]
    water_actual_mbar: Optional[float]
    source_id: str
    valid: bool
    invalid_reason: Optional[str] = None
    timestamp_utc_ns: Optional[int] = None
    timestamp_monotonic_ns: Optional[int] = None
    channels: dict = field(default_factory=dict)


@runtime_checkable
class PressureTelemetrySource(Protocol):
    source_id: str

    def read_sample(self, targets=None) -> PressureSourceReading:
        ...

    def get_status(self) -> dict:
        ...


class LivePumpPressureTelemetrySource:
    def __init__(self, pump, *, source_id="live_pump", channels: Sequence[str] | None = None):
        self.pump = pump
        self.channels = tuple(channels or ())
        self.source_id = str(source_id)

    def read_sample(self, targets=None) -> PressureSourceReading:
        if self.channels:
            values = {}
            for channel in self.channels:
                error = ''
                try:
                    value = _finite_float(self.pump.get_pressure(channel))
                    if value is None:
                        raise ValueError('Non-finite pressure readback')
                except Exception as exc:
                    value = None
                    error = f'{type(exc).__name__}: {exc}'
                values[channel] = dict(actual_mbar=value, valid=not error, invalid_reason=error,
                                       timestamp_monotonic_ns=time.monotonic_ns(), timestamp_utc_ns=time.time_ns())
            valid = all(v['valid'] for v in values.values())
            return PressureSourceReading(values.get('oil', {}).get('actual_mbar'),
                values.get('water', {}).get('actual_mbar'), self.source_id, valid,
                None if valid else 'One or more channel readbacks failed', channels=values)
        try:
            oil = _finite_float(self.pump.get_pressure("oil"))
            water = _finite_float(self.pump.get_pressure("water"))
            if oil is None or water is None:
                raise ValueError("pump returned a non-finite pressure")
            return PressureSourceReading(oil, water, self.source_id, True)
        except Exception as exc:
            return PressureSourceReading(
                None,
                None,
                self.source_id,
                False,
                f"{type(exc).__name__}: {exc}",
            )

    def get_status(self) -> dict:
        return {"available": True, "source_id": self.source_id, "mode": "live"}


class SimulatedPressureTelemetrySource(LivePumpPressureTelemetrySource):
    def __init__(self, pump, *, source_id="simulated_pump", channels: Sequence[str] | None = None):
        super().__init__(pump, source_id=source_id, channels=channels)

    def get_status(self) -> dict:
        return {"available": True, "source_id": self.source_id, "mode": "simulated"}


class RecordedPressureSidecarSource:
    def __init__(self, path):
        self.path = Path(path)
        self.source_id = f"recorded_sidecar:{self.path.name}"
        if self.path.suffix.lower() == '.jsonl':
            records = [json.loads(line) for line in self.path.read_text(encoding='utf-8').splitlines() if line.strip()]
            if not records or records[0].get('schema_version') != 'pressure-channels-1':
                raise ValueError('Unrecognized channel pressure sidecar')
            self._rows = [dict(row, channel_trace_ref=str(self.path.resolve())) for row in records if row.get('kind') == 'sample']
        else:
            self._rows = read_pressure_telemetry_samples(self.path)
        self._index = 0

    def read_sample(self, targets=None) -> PressureSourceReading:
        if self._index >= len(self._rows):
            return PressureSourceReading(
                None,
                None,
                self.source_id,
                False,
                "recorded_sidecar_exhausted",
            )
        row: dict = self._rows[self._index]
        self._index += 1
        valid = str(row.get("pressure_sample_valid", "")).strip().upper() == "TRUE"
        return PressureSourceReading(
            _finite_float(row.get("oil_actual_mbar")),
            _finite_float(row.get("water_actual_mbar")),
            str(row.get("pressure_source_id") or self.source_id),
            valid,
            str(row.get("invalid_reason") or "") or None,
            _optional_int(row.get("timestamp_utc_ns")),
            _optional_int(row.get("timestamp_monotonic_ns")),
            dict(row["channels"]) if isinstance(row.get("channels"), dict) else {},
        )

    def get_status(self) -> dict:
        return {
            "available": True,
            "source_id": self.source_id,
            "mode": "recorded_sidecar",
            "sample_count": len(self._rows),
            "path": str(self.path),
        }

    def get_samples(self):
        return [dict(row) for row in self._rows]


class UnavailablePressureTelemetrySource:
    source_id = "unavailable"

    def __init__(self, reason="compatible_pressure_sidecar_not_provided"):
        self.reason = str(reason)

    def read_sample(self, targets=None) -> PressureSourceReading:
        return PressureSourceReading(
            None,
            None,
            self.source_id,
            False,
            self.reason,
        )

    def get_status(self) -> dict:
        return {
            "available": False,
            "source_id": self.source_id,
            "mode": "unavailable",
            "reason": self.reason,
        }

    def get_samples(self):
        return []


class RunPressureTelemetryRecorder:
    """Own the run trace independently of point/video recording lifecycle."""

    def __init__(
        self,
        output_dir,
        *,
        sampling_hz=2.0,
        run_id=None,
        utc_ns_clock: Callable[[], int] = time.time_ns,
        monotonic_ns_clock: Callable[[], int] = time.monotonic_ns,
        channel_configuration=None,
        physical_channels=None,
    ):
        if float(sampling_hz) <= 0:
            raise ValueError("sampling_hz must be positive")
        self.sampling_hz = float(sampling_hz)
        self.interval_ns = int(round(1_000_000_000.0 / self.sampling_hz))
        self.run_id = str(run_id or _new_run_id())
        self.utc_ns_clock = utc_ns_clock
        self.monotonic_ns_clock = monotonic_ns_clock
        self.output_dir = Path(output_dir)
        self.path = ensure_pressure_telemetry_sidecar(
            self.output_dir,
            run_id=self.run_id,
        )
        self.trace_ref = self.path.relative_to(self.output_dir).as_posix()
        self.channel_configuration = channel_configuration
        self.physical_channels = dict(physical_channels or {})
        self.channel_path = self.path.with_name('pressure_channels_v1.jsonl') if channel_configuration is not None else None
        self.channel_trace_ref = self.channel_path.relative_to(self.output_dir).as_posix() if self.channel_path else ''
        if self.channel_path is not None:
            with self.channel_path.open('x', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(schema_version='pressure-channels-1', kind='configuration', run_id=self.run_id,
                    channel_configuration=channel_configuration, physical_channels=self.physical_channels), ensure_ascii=False) + '\n')
        self.sample_count = 0
        self.first_sample_monotonic_ns: Optional[int] = None
        self.last_recorded_monotonic_ns: Optional[int] = None
        self._history = PressureHistoryIndex(max(32, int(round(self.sampling_hz * 3600))))
        self._record_lock = RLock()
        self.closed = False

    def record_reading_if_due(
        self, reading: PressureSourceReading, *, targets, context=None,
        timestamp_utc_ns=None, timestamp_monotonic_ns=None,
    ) -> bool:
        with self._record_lock:
            return self._record_reading_if_due(
                reading, targets=targets, context=context,
                timestamp_utc_ns=timestamp_utc_ns,
                timestamp_monotonic_ns=timestamp_monotonic_ns,
            )

    def _record_reading_if_due(
        self,
        reading: PressureSourceReading,
        *,
        targets,
        context=None,
        timestamp_utc_ns=None,
        timestamp_monotonic_ns=None,
    ) -> bool:
        if self.closed:
            return False
        monotonic_ns = int(
            timestamp_monotonic_ns
            if timestamp_monotonic_ns is not None
            else reading.timestamp_monotonic_ns
            if reading.timestamp_monotonic_ns is not None
            else self.monotonic_ns_clock()
        )
        if (
            self.last_recorded_monotonic_ns is not None
            and monotonic_ns - self.last_recorded_monotonic_ns < self.interval_ns
        ):
            return False
        utc_ns = int(
            timestamp_utc_ns
            if timestamp_utc_ns is not None
            else reading.timestamp_utc_ns
            if reading.timestamp_utc_ns is not None
            else self.utc_ns_clock()
        )
        self.sample_count += 1
        if self.first_sample_monotonic_ns is None:
            self.first_sample_monotonic_ns = monotonic_ns
        context = dict(context or {})
        target_values = dict(targets or {})
        oil_target = _finite_float(target_values.get("oil"))
        water_target = _finite_float(target_values.get("water"))
        sample = {
            "schema_version": "2.1.0",
            "run_id": self.run_id,
            "pressure_sample_id": f"PS_{self.sample_count:08d}",
            "timestamp_utc_ns": utc_ns,
            "timestamp_monotonic_ns": monotonic_ns,
            "oil_target_mbar": _csv_number(oil_target),
            "water_target_mbar": _csv_number(water_target),
            "oil_actual_mbar": _csv_number(reading.oil_actual_mbar),
            "water_actual_mbar": _csv_number(reading.water_actual_mbar),
            "pressure_source_id": str(reading.source_id),
            "pressure_sample_valid": "TRUE" if reading.valid else "FALSE",
            "invalid_reason": str(reading.invalid_reason or ""),
            "intake_mode": str(context.get("intake_mode") or ""),
            "auto_state": str(context.get("auto_state", "")),
            "sequence_step_id": str(context.get("sequence_step_id") or ""),
            "timestamp_local_iso": _local_iso_from_utc_ns(utc_ns),
            "elapsed_run_sec": round(
                (monotonic_ns - self.first_sample_monotonic_ns) / 1_000_000_000.0,
                3,
            ),
            "runtime_phase": str(context.get("runtime_phase") or ""),
            "point_id": str(context.get("point_id") or ""),
            "seq_id": str(context.get("seq_id") or ""),
            "oil_error_mbar": _csv_difference(reading.oil_actual_mbar, oil_target),
            "water_error_mbar": _csv_difference(
                reading.water_actual_mbar,
                water_target,
            ),
        }
        if self.channel_path is not None:
            channel_readings = dict(getattr(reading, 'channels', {}) or {})
            channels = {name: {**channel_readings.get(name, dict(actual_mbar=None, valid=False, invalid_reason='missing_readback')),
                'target_mbar': _finite_float(target_values.get(name)), 'physical_channel': physical}
                for name, physical in self.physical_channels.items()}
            sample['channels'] = channels
            sample['channel_trace_ref'] = self.channel_trace_ref
            with self.channel_path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({**sample, 'schema_version':'pressure-channels-1', 'kind':'sample'}, ensure_ascii=False) + '\n')
        append_pressure_telemetry_sample(self.path, sample)
        self._history.append(sample)
        self.last_recorded_monotonic_ns = monotonic_ns
        return True

    def get_samples(self):
        return self._history.get_samples()

    def get_causal_samples(self, event_ns, window_ns):
        return self._history.get_window(event_ns, window_ns)

    def get_status(self):
        return {
            "run_id": self.run_id,
            "path": str(self.path),
            "trace_ref": self.trace_ref,
            "sampling_hz": self.sampling_hz,
            "sample_count": self.sample_count,
            "closed": self.closed,
        }

    def close(self):
        with self._record_lock:
            self.closed = True


def create_offline_pressure_source(trace_path=None):
    if trace_path is None or not str(trace_path).strip():
        return UnavailablePressureTelemetrySource()
    path = Path(trace_path)
    if not path.exists():
        return UnavailablePressureTelemetrySource("pressure_sidecar_not_found")
    try:
        return RecordedPressureSidecarSource(path)
    except (OSError, ValueError) as exc:
        return UnavailablePressureTelemetrySource(
            f"incompatible_pressure_sidecar:{type(exc).__name__}"
        )


def _new_run_id():
    return "RUN_" + time.strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:8]


def _finite_float(value):
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _optional_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _csv_number(value):
    parsed = _finite_float(value)
    return "" if parsed is None else round(parsed, 4)


def _csv_difference(actual, target):
    actual_value = _finite_float(actual)
    target_value = _finite_float(target)
    if actual_value is None or target_value is None:
        return ""
    return round(actual_value - target_value, 4)


def _local_iso_from_utc_ns(timestamp_utc_ns):
    try:
        utc_value = datetime.fromtimestamp(
            int(timestamp_utc_ns) / 1_000_000_000.0,
            tz=timezone.utc,
        )
    except (OSError, OverflowError, TypeError, ValueError):
        return ""
    return utc_value.astimezone().isoformat(timespec="milliseconds")
