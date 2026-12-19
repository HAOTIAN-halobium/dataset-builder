"""UI- and COMPONENT-neutral contract for the guarded chip-cleaner workflow.

This module deliberately owns no pressure values, channel discovery, adapter
construction, camera lifecycle, or fluid semantics.  Those remain explicit
inputs or separately admitted hardware responsibilities.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import math
from typing import Protocol


class CleanerPump(Protocol):
    """Smallest pump surface required after external hardware admission."""

    def set_pressure(self, physical_channel: int, pressure_mbar: float) -> None: ...

    def get_pressure(self, physical_channel: int) -> float: ...

    def emergency_stop_all(self) -> None: ...

    def close(self) -> None: ...


class CleanerState(StrEnum):
    CREATED = "created"
    WAITING_FOR_FLUID_CHANGE = "waiting_for_fluid_change"
    READY = "ready"
    STOPPED = "stopped"
    CLOSED = "closed"


@dataclass(frozen=True)
class CleanerPhysicalChannel:
    """One adapter-reported physical pump channel available to the cleaner."""

    physical_index: int
    display_name: str
    channel_id: str = ""
    controller_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.physical_index, int) or isinstance(
            self.physical_index, bool
        ):
            raise TypeError("physical_index must be an integer")
        if self.physical_index < 0:
            raise ValueError("physical_index cannot be negative")
        if not self.display_name.strip():
            raise ValueError("display_name cannot be empty")


@dataclass(frozen=True)
class CleanerAdmission:
    acquisition_inactive: bool
    physical_channels: tuple[CleanerPhysicalChannel, ...]
    pressure_ceiling_mbar: float | None
    admission_evidence_ref: str
    run_ended: bool = False
    devices_released: bool = False
    exclusive_lease_id: str = ""


@dataclass(frozen=True)
class CleanerHumanChecklist:
    reservoir_changed: bool
    waste_tube_sample_checked: bool
    physical_mapping_confirmed: bool
    safe_range_confirmed: bool
    onsite_observer_ready: bool
    checkpoint_ref: str


@dataclass(frozen=True)
class CleanerCommandReceipt:
    sequence: int
    action: str
    accepted: bool
    state: CleanerState
    detail: str
    requested_mbar: float | None = None
    readback_mbar: float | None = None
    physical_channel: int | None = None
    requested_duration_sec: float | None = None
    lease_active: bool = False


@dataclass
class ChipCleanerWorkflow:
    """Guard commands behind admission and a human fluid-change checkpoint."""

    pump: CleanerPump
    state: CleanerState = CleanerState.CREATED
    _admission: CleanerAdmission | None = None
    _sequence: int = 0
    receipts: list[CleanerCommandReceipt] = field(default_factory=list)
    _lease_active: bool = False
    require_exact_readback: bool = True

    def admit(self, admission: CleanerAdmission) -> CleanerCommandReceipt:
        if self.state is not CleanerState.CREATED:
            return self._record("admit", False, "workflow already admitted")
        if not admission.acquisition_inactive:
            return self._record("admit", False, "main acquisition must be inactive")
        if not admission.run_ended or not admission.devices_released:
            return self._record(
                "admit", False, "Run must end and release all devices before maintenance"
            )
        if not admission.exclusive_lease_id.strip():
            return self._record("admit", False, "exclusive device lease is required")
        channels = tuple(admission.physical_channels)
        if not channels:
            return self._record("admit", False, "select at least one physical channel")
        indices = [channel.physical_index for channel in channels]
        if len(set(indices)) != len(indices):
            return self._record("admit", False, "physical channels must be distinct")
        if (
            admission.pressure_ceiling_mbar is not None
            and admission.pressure_ceiling_mbar <= 0
        ):
            return self._record("admit", False, "admitted pressure ceiling is invalid")
        if not admission.admission_evidence_ref.strip():
            return self._record("admit", False, "admission evidence reference is required")
        self._admission = admission
        self._lease_active = True
        self.state = CleanerState.WAITING_FOR_FLUID_CHANGE
        return self._record("admit", True, "awaiting human fluid-change confirmation")

    def confirm_fluid_change(
        self,
        *,
        checklist: CleanerHumanChecklist,
    ) -> CleanerCommandReceipt:
        if self.state is not CleanerState.WAITING_FOR_FLUID_CHANGE:
            return self._record("confirm_fluid_change", False, "checkpoint is unavailable")
        checks = (
            checklist.reservoir_changed,
            checklist.waste_tube_sample_checked,
            checklist.physical_mapping_confirmed,
            checklist.safe_range_confirmed,
            checklist.onsite_observer_ready,
        )
        if not all(checks) or not checklist.checkpoint_ref.strip():
            return self._record(
                "confirm_fluid_change",
                False,
                "all human fluid-path checks and a checkpoint reference are required",
            )
        self.state = CleanerState.READY
        return self._record("confirm_fluid_change", True, checklist.checkpoint_ref)

    def set_pressure(
        self,
        physical_channel: int,
        pressure_mbar: float,
        *,
        duration_sec: float | None = None,
    ) -> CleanerCommandReceipt:
        admission = self._admission
        if self.state is not CleanerState.READY or admission is None:
            return self._record("set_pressure", False, "cleaner is not ready", pressure_mbar)
        admitted_indices = {
            channel.physical_index for channel in admission.physical_channels
        }
        if physical_channel not in admitted_indices:
            return self._record(
                "set_pressure",
                False,
                "physical channel is not admitted",
                pressure_mbar,
                physical_channel=physical_channel,
            )
        target = float(pressure_mbar)
        if not math.isfinite(target) or target < 0 or (
            admission.pressure_ceiling_mbar is not None
            and target > admission.pressure_ceiling_mbar
        ):
            return self._record(
                "set_pressure",
                False,
                "target exceeds admitted bounds",
                target,
                physical_channel=physical_channel,
            )
        if duration_sec is not None and (not math.isfinite(duration_sec) or duration_sec <= 0):
            return self._record(
                "set_pressure",
                False,
                "fixed duration must be positive",
                target,
                physical_channel=physical_channel,
            )
        try:
            validator = getattr(self.pump, "validate_pressure_target", None)
            if callable(validator):
                validator(physical_channel, target)
            self.pump.set_pressure(physical_channel, target)
            readback = float(self.pump.get_pressure(physical_channel))
        except Exception as exc:  # noqa: BLE001 - adapter boundary must fail safe
            self._stop_after_failure(f"pressure command failed: {type(exc).__name__}")
            return self._record(
                "set_pressure",
                False,
                "pressure command failed; stop requested",
                target,
                physical_channel=physical_channel,
                requested_duration_sec=duration_sec,
            )
        if not math.isfinite(readback) or (self.require_exact_readback and readback != target):
            self._stop_after_failure("pressure readback differs from requested SIM target")
            return self._record(
                "set_pressure",
                False,
                "readback deviation; stop requested",
                target,
                readback,
                physical_channel=physical_channel,
                requested_duration_sec=duration_sec,
            )
        return self._record(
            "set_pressure",
            True,
            f"physical_channel={physical_channel}",
            target,
            readback,
            physical_channel=physical_channel,
            requested_duration_sec=duration_sec,
        )

    def emergency_stop(self, *, reason: str) -> CleanerCommandReceipt:
        accepted = self._request_zero()
        self.state = CleanerState.STOPPED
        detail = reason.strip() or "unspecified stop"
        return self._record("emergency_stop", accepted, detail)

    def resume_after_verified_zero(self) -> None:
        """The owning session verifies sustained zero before reopening this gate."""
        if self.state is not CleanerState.STOPPED or not self._lease_active or self._admission is None:
            raise RuntimeError('Cleaning has no stopped, admitted connection to resume')
        self.state = CleanerState.READY

    def close(self) -> CleanerCommandReceipt:
        if self.state is CleanerState.CLOSED:
            return self._record("close", True, "already closed")
        zero_ok = self._request_zero()
        if not zero_ok:
            self.state = CleanerState.STOPPED
            return self._record("close", False, "zero command failed; retain ownership and retry")
        close_ok = True
        try:
            self.pump.close()
        except Exception:  # noqa: BLE001 - adapter close must become a receipt
            close_ok = False
        if close_ok:
            self._lease_active = False
            self.state = CleanerState.CLOSED
        else:
            self.state = CleanerState.STOPPED
        return self._record(
            "close",
            zero_ok and close_ok,
            f"zero_requested={zero_ok}; pump_closed={close_ok}",
        )

    def _stop_after_failure(self, detail: str) -> None:
        zero_ok = self._request_zero()
        self.state = CleanerState.STOPPED
        self._record("automatic_stop", zero_ok, detail)

    def _request_zero(self) -> bool:
        try:
            self.pump.emergency_stop_all()
        except Exception:  # noqa: BLE001 - emergency zero reports any adapter failure
            return False
        return True

    def _record(
        self,
        action: str,
        accepted: bool,
        detail: str,
        requested_mbar: float | None = None,
        readback_mbar: float | None = None,
        physical_channel: int | None = None,
        requested_duration_sec: float | None = None,
    ) -> CleanerCommandReceipt:
        self._sequence += 1
        receipt = CleanerCommandReceipt(
            sequence=self._sequence,
            action=action,
            accepted=accepted,
            state=self.state,
            detail=detail,
            requested_mbar=requested_mbar,
            readback_mbar=readback_mbar,
            physical_channel=physical_channel,
            requested_duration_sec=requested_duration_sec,
            lease_active=self._lease_active,
        )
        self.receipts.append(receipt)
        return receipt


__all__ = [
    "ChipCleanerWorkflow",
    "CleanerAdmission",
    "CleanerCommandReceipt",
    "CleanerHumanChecklist",
    "CleanerPhysicalChannel",
    "CleanerPump",
    "CleanerState",
]
