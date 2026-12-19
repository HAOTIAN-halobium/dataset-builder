"""Device-free state and receipt contract for the Diagnostics half of E."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class DiagnosticsState(StrEnum):
    CREATED = "created"
    ADMITTED = "admitted"
    STOPPED = "stopped"
    CLOSED = "closed"


@dataclass(frozen=True)
class DiagnosticsAdmission:
    acquisition_inactive: bool
    devices_released: bool
    exclusive_lease_id: str
    evidence_ref: str


@dataclass(frozen=True)
class DiagnosticsReceipt:
    sequence: int
    action: str
    accepted: bool
    state: DiagnosticsState
    detail: str
    sample_count: int = 0


@dataclass
class DiagnosticsSimulationWorkflow:
    state: DiagnosticsState = DiagnosticsState.CREATED
    receipts: list[DiagnosticsReceipt] = field(default_factory=list)
    _sequence: int = 0
    _lease_active: bool = False

    def admit(self, admission: DiagnosticsAdmission) -> DiagnosticsReceipt:
        if self.state is not DiagnosticsState.CREATED:
            return self._record("admit", False, "diagnostics already admitted")
        if not admission.acquisition_inactive or not admission.devices_released:
            return self._record("admit", False, "Run must be inactive and devices released")
        if not admission.exclusive_lease_id.strip() or not admission.evidence_ref.strip():
            return self._record("admit", False, "lease and admission evidence are required")
        self._lease_active = True
        self.state = DiagnosticsState.ADMITTED
        return self._record("admit", True, "SIM diagnostics lease admitted")

    def record_camera_probe(self, adapter_id: str) -> DiagnosticsReceipt:
        if self.state is not DiagnosticsState.ADMITTED or not self._lease_active:
            return self._record("camera_probe", False, "diagnostics is not admitted")
        if not adapter_id.strip():
            return self._record("camera_probe", False, "simulated adapter identity is required")
        return self._record("camera_probe", True, f"simulated descriptor: {adapter_id.strip()}")

    def record_pressure_samples(
        self, channel: str, samples_mbar: tuple[float, ...]
    ) -> DiagnosticsReceipt:
        if self.state is not DiagnosticsState.ADMITTED or not self._lease_active:
            return self._record("pressure_samples", False, "diagnostics is not admitted")
        if not channel.strip() or not samples_mbar:
            return self._record("pressure_samples", False, "channel and samples are required")
        return self._record(
            "pressure_samples",
            True,
            f"simulated samples only; no stability conclusion for {channel.strip()}",
            len(samples_mbar),
        )

    def stop(self, reason: str) -> DiagnosticsReceipt:
        self.state = DiagnosticsState.STOPPED
        return self._record("stop", True, reason.strip() or "SIM diagnostics stop")

    def close(self) -> DiagnosticsReceipt:
        self._lease_active = False
        self.state = DiagnosticsState.CLOSED
        return self._record("close", True, "SIM diagnostics lease released")

    def _record(
        self,
        action: str,
        accepted: bool,
        detail: str,
        sample_count: int = 0,
    ) -> DiagnosticsReceipt:
        self._sequence += 1
        receipt = DiagnosticsReceipt(
            self._sequence,
            action,
            accepted,
            self.state,
            detail,
            sample_count,
        )
        self.receipts.append(receipt)
        return receipt


__all__ = [
    "DiagnosticsAdmission",
    "DiagnosticsReceipt",
    "DiagnosticsSimulationWorkflow",
    "DiagnosticsState",
]
