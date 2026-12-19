"""Vendor-neutral, injected fake-adapter contract for Camera Probe.

The module imports no camera COMPONENT and owns no discovery or device factory.  A
probe is one bounded transaction: descriptor read, original-setting snapshot,
fake setting change/readback, best-effort restore, and close on every exit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


@dataclass(frozen=True)
class CameraProbeDescriptor:
    adapter_id: str
    device_id: str
    display_name: str
    setting_keys: tuple[str, ...]


@dataclass(frozen=True)
class CameraSettingSnapshot:
    values: tuple[tuple[str, str], ...]


class CameraProbeAdapter(Protocol):
    def descriptor(self) -> CameraProbeDescriptor: ...

    def read_settings(self) -> CameraSettingSnapshot: ...

    def apply_settings(self, settings: CameraSettingSnapshot) -> None: ...

    def close(self) -> None: ...


class CameraProbeState(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    RESTORING = "restoring"
    RELEASED = "released"
    FAULT = "fault"


@dataclass(frozen=True)
class CameraProbeReceipt:
    accepted: bool
    state: CameraProbeState
    descriptor: CameraProbeDescriptor | None
    original: CameraSettingSnapshot | None
    requested: CameraSettingSnapshot | None
    observed: CameraSettingSnapshot | None
    restored: bool | None
    closed: bool
    detail: str


@dataclass
class FakeCameraProbeAdapter:
    """Deterministic fake only; failure switches exercise cleanup boundaries."""

    current: CameraSettingSnapshot = field(
        default_factory=lambda: CameraSettingSnapshot((("fake.setting", "original"),))
    )
    fail_at: str | None = None
    calls: list[str] = field(default_factory=list)

    def descriptor(self) -> CameraProbeDescriptor:
        self.calls.append("descriptor")
        self._fail("descriptor")
        return CameraProbeDescriptor(
            adapter_id="injected.fake.camera",
            device_id="fake-camera-001",
            display_name="Injected fake camera",
            setting_keys=tuple(key for key, _ in self.current.values),
        )

    def read_settings(self) -> CameraSettingSnapshot:
        action = (
            "snapshot"
            if any(value == "original" for _, value in self.current.values)
            else "readback"
        )
        self.calls.append(action)
        self._fail(action)
        return self.current

    def apply_settings(self, settings: CameraSettingSnapshot) -> None:
        restoring = any(value == "original" for _, value in settings.values)
        action = "restore" if restoring else "apply"
        self.calls.append(action)
        if self.fail_at == "apply_after_change" and action == "apply":
            self.current = settings
            raise RuntimeError("injected apply failure after change")
        self._fail(action)
        self.current = settings

    def close(self) -> None:
        self.calls.append("close")
        self._fail("close")

    def _fail(self, action: str) -> None:
        if self.fail_at == action:
            raise RuntimeError(f"injected {action} failure")


@dataclass
class CameraProbeWorkflow:
    adapter: CameraProbeAdapter
    state: CameraProbeState = CameraProbeState.CREATED
    latest_receipt: CameraProbeReceipt | None = None

    def run(
        self,
        requested: CameraSettingSnapshot,
        *,
        cancel_after_snapshot: bool = False,
    ) -> CameraProbeReceipt:
        if self.state is not CameraProbeState.CREATED:
            return self._record(
                accepted=False,
                descriptor=None,
                original=None,
                requested=requested,
                observed=None,
                restored=None,
                closed=self.state is CameraProbeState.RELEASED,
                detail="probe transaction is single-use",
            )

        self.state = CameraProbeState.RUNNING
        descriptor: CameraProbeDescriptor | None = None
        original: CameraSettingSnapshot | None = None
        observed: CameraSettingSnapshot | None = None
        operation_ok = False
        detail = "probe completed"
        try:
            descriptor = self.adapter.descriptor()
            original = self.adapter.read_settings()
            if cancel_after_snapshot:
                detail = "cancelled after original-setting snapshot"
            else:
                self.adapter.apply_settings(requested)
                observed = self.adapter.read_settings()
                operation_ok = observed == requested
                if not operation_ok:
                    detail = "fake setting readback differed from request"
        except Exception as exc:  # noqa: BLE001 - injected adapter fault boundary
            detail = f"{type(exc).__name__} during fake probe"

        self.state = CameraProbeState.RESTORING
        restored: bool | None = None
        if original is not None:
            try:
                self.adapter.apply_settings(original)
                restored = True
            except Exception:  # noqa: BLE001 - receipt must report restore truth
                restored = False
                detail += "; restore failed"

        closed = True
        try:
            self.adapter.close()
        except Exception:  # noqa: BLE001 - receipt must report close truth
            closed = False
            detail += "; close failed"

        accepted = operation_ok and restored is True and closed
        if cancel_after_snapshot:
            accepted = False
        self.state = CameraProbeState.RELEASED if closed else CameraProbeState.FAULT
        return self._record(
            accepted=accepted,
            descriptor=descriptor,
            original=original,
            requested=requested,
            observed=observed,
            restored=restored,
            closed=closed,
            detail=detail,
        )

    def _record(
        self,
        *,
        accepted: bool,
        descriptor: CameraProbeDescriptor | None,
        original: CameraSettingSnapshot | None,
        requested: CameraSettingSnapshot | None,
        observed: CameraSettingSnapshot | None,
        restored: bool | None,
        closed: bool,
        detail: str,
    ) -> CameraProbeReceipt:
        receipt = CameraProbeReceipt(
            accepted=accepted,
            state=self.state,
            descriptor=descriptor,
            original=original,
            requested=requested,
            observed=observed,
            restored=restored,
            closed=closed,
            detail=detail,
        )
        self.latest_receipt = receipt
        return receipt


__all__ = [
    "CameraProbeAdapter",
    "CameraProbeDescriptor",
    "CameraProbeReceipt",
    "CameraProbeState",
    "CameraProbeWorkflow",
    "CameraSettingSnapshot",
    "FakeCameraProbeAdapter",
]
