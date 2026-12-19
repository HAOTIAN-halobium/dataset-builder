"""Bounded production binding for the Diagnostics engineering pressure check.

The binding is inert until an operator-confirmed profile is admitted.  It owns
no COMPONENT discovery: callers must inject one admitted descriptor and one existing
controller factory.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from application_module.operation_coordinator import OperationCoordinator
from contracts_module.hardware_backend_contract import (
    DeviceClass,
    DeviceDescriptor,
    PumpChannelDescriptor,
)
from hardware_module.pump_contract import validate_pump_controller
from runtime_module.offline_execution import LeaseMode, LeaseReceipt
from runtime_module.pump_tester_workflow import (
    PumpTestArtifactSink,
    PumpTesterClock,
    PumpTesterController,
    PumpTesterWorkflow,
    PumpTestProfile,
    PumpTestReceipt,
    SystemClock,
)

ENGINEERING_PRESSURE_COMMAND_SOURCE = "engineering_pressure"


class _UnavailableController:
    def _fail(self) -> None:
        raise RuntimeError("engineering pressure controller is not admitted")

    def set_pressure(self, channel: str, pressure_mbar: float) -> None:
        del channel, pressure_mbar
        self._fail()

    def get_pressure(self, channel: str) -> float:
        del channel
        self._fail()
        return 0.0

    def emergency_stop_all(self) -> None:
        self._fail()

    def close(self) -> None:
        self._fail()


class BorrowedPumpTesterController:
    """Expose one parent-owned controller without transferring its lifecycle."""

    def __init__(self, controller: object) -> None:
        validate_pump_controller(controller)
        self._controller = cast(PumpTesterController, controller)
        self._released = False

    def _require_open(self) -> PumpTesterController:
        if self._released:
            raise RuntimeError("borrowed engineering pressure port is released")
        return self._controller

    def set_pressure(self, channel: str, pressure_mbar: float) -> None:
        self._require_open().set_pressure(channel, pressure_mbar)

    def get_pressure(self, channel: str) -> float:
        return float(self._require_open().get_pressure(channel))

    def emergency_stop_all(self) -> None:
        self._require_open().emergency_stop_all()

    def safe_soft_landing(self) -> None:
        landing = getattr(self._require_open(), "safe_soft_landing", None)
        if not callable(landing):
            raise TypeError("parent pressure controller has no safe landing port")
        landing()

    def close(self) -> None:
        self._released = True

    def assign_channel(self, logical: str, physical_index: int) -> None:
        assign = getattr(self._require_open(), "assign_channel", None)
        if not callable(assign):
            raise TypeError("parent pressure controller has no channel assignment port")
        assign(logical, physical_index)

    def validate_pressure_target(self, logical: str, target_mbar: float) -> None:
        validator = getattr(self._require_open(), "validate_pressure_target", None)
        if not callable(validator):
            raise TypeError("parent pressure controller has no safety validator")
        validator(logical, target_mbar)

    def get_available_pressure_channels(self) -> object:
        available = getattr(
            self._require_open(), "get_available_pressure_channels", None
        )
        if not callable(available):
            return ()
        return available()


@dataclass(frozen=True)
class EngineeringPressureProvider:
    """One explicitly admitted Oil/Water engineering-check provider."""

    provider_id: str
    descriptor: DeviceDescriptor
    channels: tuple[PumpChannelDescriptor, ...]
    logical_to_channel_id: Mapping[str, str]
    pressure_ceiling_mbar: float
    admission_evidence_ref: str
    controller_factory: Callable[[], object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "channels", tuple(self.channels))
        object.__setattr__(self, "logical_to_channel_id", dict(self.logical_to_channel_id))
        self.validate()

    def validate(self) -> None:
        if not self.provider_id.strip() or not self.admission_evidence_ref.strip():
            raise ValueError("provider identity and admission evidence are required")
        if self.descriptor.device_class not in {
            DeviceClass.PRESSURE_CONTROLLER,
            DeviceClass.FLOW_CONTROLLER,
            DeviceClass.COMPOSITE_CONTROLLER,
            DeviceClass.SIMULATOR,
        }:
            raise ValueError("provider descriptor is not pressure-capable")
        if not self.descriptor.runtime_available:
            raise ValueError("provider descriptor is not runtime-available")
        if set(self.logical_to_channel_id) != {"oil", "water"}:
            raise ValueError("engineering check requires an exact Oil/Water mapping")
        by_id = {item.channel_id: item for item in self.channels}
        if len(by_id) != len(self.channels):
            raise ValueError("descriptor channel_id values must be unique")
        selected = []
        for logical in ("oil", "water"):
            channel_id = self.logical_to_channel_id[logical]
            channel = by_id.get(channel_id)
            if channel is None or channel.physical_index is None:
                raise ValueError(f"{logical} mapping is absent from the admitted descriptor")
            if "mbar" not in {unit.casefold() for unit in channel.supported_units}:
                raise ValueError(f"{logical} descriptor does not admit mbar")
            selected.append(channel)
        if len({item.physical_index for item in selected}) != 2:
            raise ValueError("Oil/Water must map to distinct physical channels")
        if self.pressure_ceiling_mbar <= 0:
            raise ValueError("a positive admitted pressure ceiling is required")

    @property
    def channel_mapping(self) -> dict[str, int]:
        by_id = {item.channel_id: item for item in self.channels}
        return {
            logical: cast(int, by_id[channel_id].physical_index)
            for logical, channel_id in self.logical_to_channel_id.items()
        }

    def channel_for(self, logical: str) -> PumpChannelDescriptor:
        channel_id = self.logical_to_channel_id[logical]
        return next(item for item in self.channels if item.channel_id == channel_id)

    def build_controller(self) -> PumpTesterController:
        controller = cast(PumpTesterController, self.controller_factory())
        try:
            return self._configure_controller(controller)
        except Exception as exc:
            from hardware_module.pump_errors import PumpConstructionError
            raise PumpConstructionError(str(exc), controller) from exc

    def _configure_controller(self, controller: PumpTesterController) -> PumpTesterController:
        validate_pump_controller(controller)
        assign = getattr(controller, "assign_channel", None)
        validator = getattr(controller, "validate_pressure_target", None)
        if not callable(assign) or not callable(validator):
            raise TypeError(
                "production engineering pressure controller must expose channel "
                "assignment and the admitted pressure safety lock"
            )
        available = getattr(controller, "get_available_pressure_channels", None)
        if callable(available):
            raw_channels = cast(Iterable[object], available())
            observed = {
                int(item["index"])
                for item in raw_channels
                if isinstance(item, Mapping) and item.get("index") is not None
            }
            missing = set(self.channel_mapping.values()) - observed
            if missing:
                raise RuntimeError(
                    f"live controller omitted admitted physical channels: {sorted(missing)}"
                )
        for logical, physical_index in self.channel_mapping.items():
            assign(logical, physical_index)
        controller.emergency_stop_all()
        return cast(PumpTesterController, controller)

    def to_remote_mapping(self) -> dict[str, Any]:
        """Return the serializable child-facing definition, never a factory."""

        from contracts_module.hardware_backend_contract import contract_to_primitive

        return {
            "schema_version": "db.engineering-pressure-remote.v1",
            "provider_id": self.provider_id,
            "descriptor": contract_to_primitive(self.descriptor),
            "channels": [contract_to_primitive(item) for item in self.channels],
            "logical_to_channel_id": dict(self.logical_to_channel_id),
            "pressure_ceiling_mbar": self.pressure_ceiling_mbar,
            "admission_evidence_ref": self.admission_evidence_ref,
            "controller_ownership": "parent_process",
        }

    @classmethod
    def from_remote_mapping(
        cls, value: Mapping[str, Any]
    ) -> EngineeringPressureProvider:
        """Rebuild display metadata without granting the child a controller."""

        from runtime_module.prepare_hardware_capabilities import (
            CapabilityEvidenceOrigin,
            PrepareCapabilityEvidence,
        )

        if str(value.get("schema_version") or "") != (
            "db.engineering-pressure-remote.v1"
        ):
            raise ValueError("unsupported engineering pressure remote schema")
        evidence = PrepareCapabilityEvidence.from_mapping(
            {
                "origin": CapabilityEvidenceOrigin.OFFLINE_SNAPSHOT.value,
                "observed_at_utc": "parent-runtime-projection",
                "evidence_reference": str(
                    value.get("admission_evidence_ref") or ""
                ),
                "device_descriptor": value.get("descriptor"),
                "pump_channels": list(value.get("channels") or ()),
            }
        )
        if evidence.descriptor is None:
            raise ValueError("remote pressure definition omitted its descriptor")
        return cls(
            provider_id=str(value.get("provider_id") or ""),
            descriptor=evidence.descriptor,
            channels=evidence.pump_channels,
            logical_to_channel_id=dict(
                cast(Mapping[str, str], value.get("logical_to_channel_id") or {})
            ),
            pressure_ceiling_mbar=float(
                value.get("pressure_ceiling_mbar") or 0.0
            ),
            admission_evidence_ref=str(
                value.get("admission_evidence_ref") or ""
            ),
            controller_factory=lambda: _UnavailableController(),
        )


@dataclass
class EngineeringPressureCheckSession:
    """Own an independent pump controller; refuse to open while Live occupies devices."""

    provider: EngineeringPressureProvider
    coordinator: OperationCoordinator
    clock: PumpTesterClock = field(default_factory=SystemClock)
    writer: PumpTestArtifactSink | None = None
    workflow: PumpTesterWorkflow = field(init=False)
    _lease: LeaseReceipt | None = field(default=None, init=False)
    _controller_bound: bool = field(default=False, init=False)
    _pending_action: str = field(default="", init=False)

    def __post_init__(self) -> None:
        self.workflow = PumpTesterWorkflow(_UnavailableController(), self.clock)
        if self.writer is not None:
            self.workflow.writer = self.writer

    @property
    def pending_action(self) -> str:
        return self._pending_action

    @property
    def controller_bound(self) -> bool:
        return self._controller_bound

    @property
    def lease(self) -> LeaseReceipt | None:
        return self._lease

    @contextmanager
    def _command(self, action: str) -> Iterator[None]:
        if self._pending_action:
            raise RuntimeError(f"command_pending:{self._pending_action}")
        self._pending_action = action
        try:
            yield
        finally:
            self._pending_action = ""

    def preflight(self, profile: PumpTestProfile) -> PumpTestReceipt:
        with self._command("preflight"):
            self.provider.validate()
            if dict(profile.channel_mapping) != self.provider.channel_mapping:
                raise ValueError("profile mapping differs from the admitted descriptor")
            if profile.pressure_ceiling_mbar != self.provider.pressure_ceiling_mbar:
                raise ValueError("profile ceiling differs from the admitted provider ceiling")
            if len(profile.pressure_steps_mbar) != 1:
                raise ValueError("engineering pressure check accepts exactly one target")
            return self.workflow.preflight(profile)

    def confirm(self, confirmation_ref: str) -> PumpTestReceipt:
        with self._command("confirm"):
            if self._controller_bound:
                raise RuntimeError("engineering pressure controller is already bound")
            current = self.coordinator.current()
            if current is not None and current.mode is LeaseMode.LIVE:
                raise RuntimeError(
                    "Pump Tester cannot run while Live occupies devices: "
                    f"lease held by {current.mode.value}:{current.owner_id}"
                )
            controller: PumpTesterController | None = None
            try:
                controller = self.provider.build_controller()
                self.workflow.controller = controller
                receipt = self.workflow.confirm(confirmation_ref)
                if not receipt.accepted:
                    raise RuntimeError(receipt.detail)
            except Exception as exc:
                controller = controller or getattr(exc, "pending_pressure_controller", None)
                if controller is not None:
                    self.workflow.controller = controller
                    self._controller_bound = True
                    try:
                        controller.emergency_stop_all()
                        controller.close()
                    except Exception as cleanup_error:
                        raise RuntimeError(f"{exc}; pressure cleanup pending: {cleanup_error}") from exc
                    self._controller_bound = False
                raise
            self._controller_bound = True
            return receipt

    def run(self, **kwargs: object) -> PumpTestReceipt:
        with self._command("run"):
            receipt = self.workflow.run(**kwargs)  # type: ignore[arg-type]
            if not receipt.accepted:
                self._safe_close_after_fault()
            return receipt

    def emergency_zero(self, reason: str) -> PumpTestReceipt:
        with self._command("emergency_zero"):
            if not self._controller_bound:
                raise RuntimeError("engineering pressure controller is not bound")
            return self.workflow.emergency_zero(reason)

    def safe_close(self) -> PumpTestReceipt:
        with self._command("safe_close"):
            if not self._controller_bound:
                raise RuntimeError("engineering pressure controller is not bound")
            receipt = self.workflow.safe_close()
            if receipt.accepted:
                self._release_lease()
                self._controller_bound = False
            return receipt

    def _safe_close_after_fault(self) -> None:
        if self._controller_bound:
            receipt = self.workflow.safe_close()
            if not receipt.accepted:
                raise RuntimeError(f"Pressure cleanup pending: {receipt.detail}")
        self._controller_bound = False
        self._release_lease()

    def _release_lease(self) -> None:
        lease, self._lease = self._lease, None
        if lease is not None:
            self.coordinator.release(lease)


def _profile_from_mapping(value: Mapping[str, Any]) -> PumpTestProfile:
    return PumpTestProfile(
        output_dir=Path(str(value.get("output_dir") or "")),
        channel_mapping={
            str(key): int(item)
            for key, item in dict(value.get("channel_mapping") or {}).items()
        },
        pressure_ceiling_mbar=float(value.get("pressure_ceiling_mbar") or 0.0),
        pressure_steps_mbar=tuple(
            float(item) for item in value.get("pressure_steps_mbar") or ()
        ),
        step_duration_sec=float(value.get("step_duration_sec") or 0.0),
        sampling_rate_hz=float(value.get("sampling_rate_hz") or 0.0),
        admission_evidence_ref=str(value.get("admission_evidence_ref") or ""),
        exclusive_lease_id=str(value.get("exclusive_lease_id") or ""),
        acquisition_inactive=bool(value.get("acquisition_inactive")),
        run_ended=bool(value.get("run_ended")),
        devices_released=bool(value.get("devices_released")),
        safe_range_confirmed=bool(value.get("safe_range_confirmed")),
        operator_present_for_stop=bool(value.get("operator_present_for_stop")),
    )


def _receipt_mapping(receipt: PumpTestReceipt) -> dict[str, Any]:
    artifacts = receipt.artifacts
    return {
        "sequence": receipt.sequence,
        "action": receipt.action,
        "accepted": receipt.accepted,
        "state": receipt.state.value,
        "detail": receipt.detail,
        "zero_requested": receipt.zero_requested,
        "release_succeeded": receipt.release_succeeded,
        "artifacts": (
            None
            if artifacts is None
            else {
                "raw_csv": str(artifacts.raw_csv),
                "summary_csv": str(artifacts.summary_csv),
                "summary_json": str(artifacts.summary_json),
            }
        ),
    }


def engineering_pressure_session_snapshot(
    session: EngineeringPressureCheckSession,
    latest: PumpTestReceipt | None = None,
) -> dict[str, Any]:
    workflow = session.workflow
    return {
        "schema_version": "db.engineering-pressure-session.v1",
        "provider_id": session.provider.provider_id,
        "state": workflow.state.value,
        "pending_action": session.pending_action,
        "controller_bound": session.controller_bound,
        "lease": (
            None
            if session.lease is None
            else {
                "mode": session.lease.mode.value,
                "owner_id": session.lease.owner_id,
                "lease_path": session.lease.lease_path,
            }
        ),
        "latest_receipt": None if latest is None else _receipt_mapping(latest),
        "receipts": [_receipt_mapping(item) for item in workflow.receipts],
        "samples": [
            {
                "elapsed_total_sec": item.elapsed_total_sec,
                "elapsed_step_sec": item.elapsed_step_sec,
                "target_pressure_mbar": item.target_pressure_mbar,
                "oil_real_mbar": item.oil_real_mbar,
                "water_real_mbar": item.water_real_mbar,
            }
            for item in workflow.samples
        ],
        "summaries": [
            {
                "target_pressure_mbar": item.target_pressure_mbar,
                "sample_count": item.sample_count,
                "oil_mean_mbar": item.oil_mean_mbar,
                "oil_std_mbar": item.oil_std_mbar,
                "oil_min_mbar": item.oil_min_mbar,
                "oil_max_mbar": item.oil_max_mbar,
                "water_mean_mbar": item.water_mean_mbar,
                "water_std_mbar": item.water_std_mbar,
                "water_min_mbar": item.water_min_mbar,
                "water_max_mbar": item.water_max_mbar,
            }
            for item in workflow.summaries
        ],
    }


class EngineeringPressureParentDispatcher:
    """Allow-list the child commands against the parent-owned session."""

    def __init__(self, session: EngineeringPressureCheckSession) -> None:
        self.session = session

    def __call__(
        self, action: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        if args:
            raise TypeError("engineering pressure commands accept keyword payload only")
        if action == "preflight":
            raw_profile = kwargs.pop("profile", None)
            if not isinstance(raw_profile, Mapping) or kwargs:
                raise TypeError("preflight requires exactly one profile object")
            receipt = self.session.preflight(_profile_from_mapping(raw_profile))
        elif action == "confirm":
            reference = str(kwargs.pop("confirmation_ref", ""))
            if kwargs:
                raise TypeError("confirm received unexpected fields")
            receipt = self.session.confirm(reference)
        elif action == "run":
            created_at = str(kwargs.pop("created_at", "") or "")
            if kwargs:
                raise TypeError("run received unexpected fields")
            receipt = self.session.run(created_at=created_at or None)
        elif action == "emergency_zero":
            reason = str(kwargs.pop("reason", ""))
            if kwargs:
                raise TypeError("emergency_zero received unexpected fields")
            receipt = self.session.emergency_zero(reason)
        elif action == "safe_close":
            if kwargs:
                raise TypeError("safe_close accepts no fields")
            receipt = self.session.safe_close()
        elif action == "status":
            if kwargs:
                raise TypeError("status accepts no fields")
            receipt = None
        else:
            raise ValueError(f"unsupported engineering pressure action: {action}")
        return engineering_pressure_session_snapshot(self.session, receipt)


__all__ = [
    "ENGINEERING_PRESSURE_COMMAND_SOURCE",
    "BorrowedPumpTesterController",
    "EngineeringPressureCheckSession",
    "EngineeringPressureParentDispatcher",
    "EngineeringPressureProvider",
    "engineering_pressure_session_snapshot",
]
