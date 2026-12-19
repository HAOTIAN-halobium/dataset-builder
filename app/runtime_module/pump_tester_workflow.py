"""UI-, COMPONENT- and device-factory-neutral Pump Tester contract.

The legacy pressure values are accepted only as caller-supplied profile data.
This service records engineering samples and descriptive statistics; it never
decides whether a pump is stable or derives a stabilization time.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

RAW_FIELDS = (
    "elapsed_total_sec",
    "elapsed_step_sec",
    "target_pressure_mbar",
    "oil_real_mbar",
    "water_real_mbar",
)


class PumpTesterController(Protocol):
    def set_pressure(self, channel: str, pressure_mbar: float) -> None: ...

    def get_pressure(self, channel: str) -> float: ...

    def emergency_stop_all(self) -> None: ...

    def close(self) -> None: ...


class PumpTesterClock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class PumpTesterState(StrEnum):
    CREATED = "created"
    PREFLIGHT = "preflight"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    ADMITTED_EXCLUSIVE = "admitted_exclusive"
    RUNNING = "running"
    STOPPING = "stopping"
    TERMINAL_RECEIPT = "terminal_receipt"
    RELEASED = "released"


@dataclass(frozen=True)
class PumpTestProfile:
    output_dir: Path
    channel_mapping: Mapping[str, int]
    pressure_ceiling_mbar: float
    pressure_steps_mbar: tuple[float, ...]
    step_duration_sec: float
    sampling_rate_hz: float
    admission_evidence_ref: str
    exclusive_lease_id: str
    acquisition_inactive: bool
    run_ended: bool
    devices_released: bool
    safe_range_confirmed: bool
    operator_present_for_stop: bool


@dataclass(frozen=True)
class PumpTestSample:
    elapsed_total_sec: float
    elapsed_step_sec: float
    target_pressure_mbar: float
    oil_real_mbar: float
    water_real_mbar: float


@dataclass(frozen=True)
class PumpTestSummary:
    target_pressure_mbar: float
    sample_count: int
    oil_mean_mbar: float
    oil_std_mbar: float
    oil_min_mbar: float
    oil_max_mbar: float
    water_mean_mbar: float
    water_std_mbar: float
    water_min_mbar: float
    water_max_mbar: float


@dataclass(frozen=True)
class PumpTestArtifacts:
    raw_csv: Path
    summary_csv: Path
    summary_json: Path


@dataclass(frozen=True)
class PumpTestProgress:
    step_index: int
    step_count: int
    sample_index: int
    sample_count: int
    target_pressure_mbar: float
    elapsed_step_sec: float
    oil_readback_mbar: float
    water_readback_mbar: float


@dataclass(frozen=True)
class PumpTestReceipt:
    sequence: int
    action: str
    accepted: bool
    state: PumpTesterState
    detail: str
    zero_requested: bool | None = None
    release_succeeded: bool | None = None
    artifacts: PumpTestArtifacts | None = None


class PumpTestArtifactSink(Protocol):
    def write(
        self,
        profile: PumpTestProfile,
        samples: tuple[PumpTestSample, ...],
        summaries: tuple[PumpTestSummary, ...],
        *,
        created_at: str,
    ) -> PumpTestArtifacts: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass
class DeterministicClock:
    """Clock for compressed device-free acceptance; it never blocks."""

    now: float = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


@dataclass
class SimulatedPumpController:
    """Explicit injected SIM pump; no discovery, factory or COMPONENT is involved."""

    pressures: dict[str, float] = field(
        default_factory=lambda: {"oil": 0.0, "water": 0.0}
    )
    log: list[tuple[str, object]] = field(default_factory=list)
    readback_offset_mbar: float = 0.0
    fail_set_call: int | None = None
    fail_read_call: int | None = None
    fail_zero: bool = False
    fail_close: bool = False
    _set_calls: int = 0
    _read_calls: int = 0

    def set_pressure(self, channel: str, pressure_mbar: float) -> None:
        self._set_calls += 1
        if self.fail_set_call == self._set_calls:
            raise RuntimeError("injected set failure")
        self.pressures[channel] = float(pressure_mbar)
        self.log.append(("set", (channel, float(pressure_mbar))))

    def get_pressure(self, channel: str) -> float:
        self._read_calls += 1
        if self.fail_read_call == self._read_calls:
            raise RuntimeError("injected read failure")
        value = self.pressures[channel] + self.readback_offset_mbar
        self.log.append(("read", (channel, value)))
        return value

    def emergency_stop_all(self) -> None:
        self.log.append(("zero", None))
        if self.fail_zero:
            raise RuntimeError("injected zero failure")
        self.pressures = {"oil": 0.0, "water": 0.0}

    def close(self) -> None:
        self.log.append(("close", None))
        if self.fail_close:
            raise RuntimeError("injected close failure")


class CsvJsonPumpTestWriter:
    """Retain the legacy raw CSV, summary CSV and summary JSON schema."""

    def write(
        self,
        profile: PumpTestProfile,
        samples: tuple[PumpTestSample, ...],
        summaries: tuple[PumpTestSummary, ...],
        *,
        created_at: str,
    ) -> PumpTestArtifacts:
        profile.output_dir.mkdir(parents=True, exist_ok=True)
        raw_csv = profile.output_dir / f"pump_stability_raw_{created_at}.csv"
        summary_csv = profile.output_dir / f"pump_stability_summary_{created_at}.csv"
        summary_json = profile.output_dir / f"pump_stability_summary_{created_at}.json"
        with raw_csv.open("w", newline="", encoding="utf-8-sig") as handle:
            raw_fields: list[str] = list(RAW_FIELDS)
            writer = csv.DictWriter(handle, fieldnames=raw_fields)
            writer.writeheader()
            for sample in samples:
                writer.writerow(sample_to_legacy_row(sample))
        summary_rows = [summary_to_legacy_row(item) for item in summaries]
        if summary_rows:
            with summary_csv.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=tuple(summary_rows[0]))
                writer.writeheader()
                writer.writerows(summary_rows)
        else:
            summary_csv.write_text("", encoding="utf-8-sig")
        summary_json.write_text(
            json.dumps(
                {
                    "created_at": created_at,
                    "channel_map": dict(profile.channel_mapping),
                    "pressure_steps_mbar": list(profile.pressure_steps_mbar),
                    "step_duration_sec": profile.step_duration_sec,
                    "sampling_rate_hz": profile.sampling_rate_hz,
                    "raw_csv": str(raw_csv),
                    "summary": summary_rows,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return PumpTestArtifacts(raw_csv, summary_csv, summary_json)


def sample_to_legacy_row(sample: PumpTestSample) -> dict[str, str]:
    return {
        "elapsed_total_sec": f"{sample.elapsed_total_sec:.3f}",
        "elapsed_step_sec": f"{sample.elapsed_step_sec:.3f}",
        "target_pressure_mbar": f"{sample.target_pressure_mbar:.3f}",
        "oil_real_mbar": f"{sample.oil_real_mbar:.4f}",
        "water_real_mbar": f"{sample.water_real_mbar:.4f}",
    }


def summarize_samples(
    target_pressure_mbar: float,
    samples: tuple[PumpTestSample, ...],
) -> PumpTestSummary:
    oil = [sample.oil_real_mbar for sample in samples]
    water = [sample.water_real_mbar for sample in samples]

    def standard_deviation(values: list[float]) -> float:
        return statistics.stdev(values) if len(values) >= 2 else 0.0

    return PumpTestSummary(
        target_pressure_mbar=float(target_pressure_mbar),
        sample_count=len(samples),
        oil_mean_mbar=statistics.fmean(oil),
        oil_std_mbar=standard_deviation(oil),
        oil_min_mbar=min(oil),
        oil_max_mbar=max(oil),
        water_mean_mbar=statistics.fmean(water),
        water_std_mbar=standard_deviation(water),
        water_min_mbar=min(water),
        water_max_mbar=max(water),
    )


def summary_to_legacy_row(summary: PumpTestSummary) -> dict[str, float | int]:
    return {
        "target_pressure_mbar": summary.target_pressure_mbar,
        "sample_count": summary.sample_count,
        "oil_mean_mbar": summary.oil_mean_mbar,
        "oil_std_mbar": summary.oil_std_mbar,
        "oil_min_mbar": summary.oil_min_mbar,
        "oil_max_mbar": summary.oil_max_mbar,
        "water_mean_mbar": summary.water_mean_mbar,
        "water_std_mbar": summary.water_std_mbar,
        "water_min_mbar": summary.water_min_mbar,
        "water_max_mbar": summary.water_max_mbar,
    }


@dataclass
class PumpTesterWorkflow:
    controller: PumpTesterController
    clock: PumpTesterClock = field(default_factory=SystemClock)
    writer: PumpTestArtifactSink = field(default_factory=CsvJsonPumpTestWriter)
    state: PumpTesterState = PumpTesterState.CREATED
    receipts: list[PumpTestReceipt] = field(default_factory=list)
    samples: list[PumpTestSample] = field(default_factory=list)
    summaries: list[PumpTestSummary] = field(default_factory=list)
    latest_progress: PumpTestProgress | None = None
    _profile: PumpTestProfile | None = None
    _sequence: int = 0
    _lease_active: bool = False

    def preflight(self, profile: PumpTestProfile) -> PumpTestReceipt:
        self.state = PumpTesterState.PREFLIGHT
        reason = self._profile_rejection(profile)
        if reason:
            return self._record("preflight", False, reason)
        self._profile = profile
        self.state = PumpTesterState.AWAITING_CONFIRMATION
        return self._record("preflight", True, "typed profile awaits explicit confirmation")

    def confirm(self, confirmation_ref: str) -> PumpTestReceipt:
        if self.state is not PumpTesterState.AWAITING_CONFIRMATION:
            return self._record("confirm", False, "profile is not awaiting confirmation")
        if not confirmation_ref.strip():
            return self._record("confirm", False, "profile confirmation reference is required")
        self._lease_active = True
        self.state = PumpTesterState.ADMITTED_EXCLUSIVE
        return self._record("confirm", True, confirmation_ref.strip())

    def run(
        self,
        *,
        created_at: str | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        progress: Callable[[PumpTestProgress], None] | None = None,
    ) -> PumpTestReceipt:
        profile = self._profile
        if self.state is not PumpTesterState.ADMITTED_EXCLUSIVE or profile is None:
            return self._record("run", False, "Pump Tester is not admitted")
        self.samples.clear()
        self.summaries.clear()
        self.latest_progress = None
        self.state = PumpTesterState.RUNNING
        self._record("run", True, "engineering sampling started; no stability verdict")
        interval = 1.0 / profile.sampling_rate_hz
        samples_per_step = max(1, math.ceil(profile.step_duration_sec * profile.sampling_rate_hz))
        total_start = self.clock.monotonic()
        try:
            for step_index, target in enumerate(profile.pressure_steps_mbar, start=1):
                if cancel_requested is not None and cancel_requested():
                    return self._finish("cancel", True, "sampling cancelled by request")
                self._validate_controller_target(target)
                self.controller.set_pressure("oil", target)
                self.controller.set_pressure("water", target)
                step_start = self.clock.monotonic()
                step_samples: list[PumpTestSample] = []
                for sample_index in range(1, samples_per_step + 1):
                    if cancel_requested is not None and cancel_requested():
                        return self._finish("cancel", True, "sampling cancelled by request")
                    now = self.clock.monotonic()
                    sample = PumpTestSample(
                        elapsed_total_sec=now - total_start,
                        elapsed_step_sec=now - step_start,
                        target_pressure_mbar=target,
                        oil_real_mbar=float(self.controller.get_pressure("oil")),
                        water_real_mbar=float(self.controller.get_pressure("water")),
                    )
                    self.samples.append(sample)
                    step_samples.append(sample)
                    self.latest_progress = PumpTestProgress(
                        step_index=step_index,
                        step_count=len(profile.pressure_steps_mbar),
                        sample_index=sample_index,
                        sample_count=samples_per_step,
                        target_pressure_mbar=target,
                        elapsed_step_sec=sample.elapsed_step_sec,
                        oil_readback_mbar=sample.oil_real_mbar,
                        water_readback_mbar=sample.water_real_mbar,
                    )
                    if progress is not None:
                        progress(self.latest_progress)
                    self.clock.sleep(interval)
                self.summaries.append(summarize_samples(target, tuple(step_samples)))
                self._record(
                    "step_complete",
                    True,
                    f"step={step_index}/{len(profile.pressure_steps_mbar)}; samples={len(step_samples)}",
                )
            artifacts = self.writer.write(
                profile,
                tuple(self.samples),
                tuple(self.summaries),
                created_at=created_at or time.strftime("%Y%m%d_%H%M%S"),
            )
        except Exception as exc:  # noqa: BLE001 - injected adapter/output boundary
            return self._finish(
                "run_failed",
                False,
                f"{type(exc).__name__}; stop requested; no stability verdict",
            )
        return self._finish(
            "run_complete",
            True,
            "engineering samples complete; no stability verdict",
            artifacts=artifacts,
        )

    def emergency_zero(self, reason: str) -> PumpTestReceipt:
        return self._finish("emergency_zero", True, reason.strip() or "operator stop")

    def safe_close(self) -> PumpTestReceipt:
        self.state = PumpTesterState.STOPPING
        zero_ok = self._request_zero()
        release_ok = False
        if zero_ok:
            try:
                self.controller.close()
                release_ok = True
            except Exception:  # noqa: BLE001 - retain ownership for cleanup retry
                pass
        if zero_ok and release_ok:
            self._lease_active = False
            self.state = PumpTesterState.RELEASED
        return self._record(
            "safe_close",
            zero_ok and release_ok,
            f"zero_requested={zero_ok}; controller_closed={release_ok}",
            zero_requested=zero_ok,
            release_succeeded=release_ok,
        )

    def _finish(
        self,
        action: str,
        accepted: bool,
        detail: str,
        *,
        artifacts: PumpTestArtifacts | None = None,
    ) -> PumpTestReceipt:
        self.state = PumpTesterState.STOPPING
        zero_ok = self._request_zero()
        self.state = PumpTesterState.TERMINAL_RECEIPT
        return self._record(
            action,
            accepted and zero_ok,
            detail,
            zero_requested=zero_ok,
            artifacts=artifacts,
        )

    def _request_zero(self) -> bool:
        try:
            self.controller.emergency_stop_all()
        except Exception:  # noqa: BLE001 - zero result must remain truthful
            return False
        return True

    def _validate_controller_target(self, target: float) -> None:
        validator = getattr(self.controller, "validate_pressure_target", None)
        if callable(validator):
            validator("oil", target)
            validator("water", target)

    @staticmethod
    def _profile_rejection(profile: PumpTestProfile) -> str:
        if not profile.acquisition_inactive or not profile.run_ended or not profile.devices_released:
            return "Run must end and release all devices"
        if not profile.exclusive_lease_id.strip() or not profile.admission_evidence_ref.strip():
            return "exclusive lease and admission evidence are required"
        if set(profile.channel_mapping) != {"oil", "water"}:
            return "oil/water channel mapping is incomplete"
        if len(set(profile.channel_mapping.values())) != 2:
            return "oil/water physical channels must be distinct"
        if profile.pressure_ceiling_mbar <= 0:
            return "externally admitted pressure ceiling is required"
        if not profile.pressure_steps_mbar:
            return "at least one ordered pressure target is required"
        if any(
            target < 0 or target > profile.pressure_ceiling_mbar
            for target in profile.pressure_steps_mbar
        ):
            return "ordered pressure target exceeds the admitted range"
        if profile.step_duration_sec <= 0 or profile.sampling_rate_hz <= 0:
            return "step duration and sampling frequency must be positive"
        if not str(profile.output_dir).strip():
            return "output directory is required"
        if not profile.safe_range_confirmed or not profile.operator_present_for_stop:
            return "safe range and operator stop presence must be confirmed"
        return ""

    def _record(
        self,
        action: str,
        accepted: bool,
        detail: str,
        *,
        zero_requested: bool | None = None,
        release_succeeded: bool | None = None,
        artifacts: PumpTestArtifacts | None = None,
    ) -> PumpTestReceipt:
        self._sequence += 1
        receipt = PumpTestReceipt(
            sequence=self._sequence,
            action=action,
            accepted=accepted,
            state=self.state,
            detail=detail,
            zero_requested=zero_requested,
            release_succeeded=release_succeeded,
            artifacts=artifacts,
        )
        self.receipts.append(receipt)
        return receipt


__all__ = [
    "RAW_FIELDS",
    "CsvJsonPumpTestWriter",
    "DeterministicClock",
    "PumpTestArtifactSink",
    "PumpTestArtifacts",
    "PumpTestProfile",
    "PumpTestProgress",
    "PumpTestReceipt",
    "PumpTestSample",
    "PumpTestSummary",
    "PumpTesterClock",
    "PumpTesterController",
    "PumpTesterState",
    "PumpTesterWorkflow",
    "SimulatedPumpController",
    "SystemClock",
    "sample_to_legacy_row",
    "summarize_samples",
    "summary_to_legacy_row",
]
