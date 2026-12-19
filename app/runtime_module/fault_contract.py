"""Small structured fault envelope shared by runtime adapters."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass

FAULT_SCHEMA_VERSION = "runtime_fault_v1"


@dataclass(frozen=True)
class FaultEnvelope:
    fault_id: str
    source: str
    code: str
    severity: str
    state: str
    first_seen_monotonic_ns: int
    last_seen_monotonic_ns: int
    count: int
    latched: bool
    operator_action_required: bool
    recovery_owner: str
    affected_point_id: str
    evidence_status: str
    message: str = ""
    schema_version: str = FAULT_SCHEMA_VERSION

    def to_dict(self) -> dict:
        return asdict(self)


class FaultTracker:
    """Track one adapter's currently active fault without hiding repeats."""

    def __init__(self, source: str):
        self.source = str(source)
        self._active: FaultEnvelope | None = None

    def report(
        self,
        code: str,
        message: str,
        *,
        severity: str = "error",
        state: str = "FAILED_LATCHED",
        latched: bool = True,
        operator_action_required: bool = True,
        recovery_owner: str = "operator",
        affected_point_id: str = "",
        evidence_status: str = "unaffected",
    ) -> dict:
        now_ns = time.monotonic_ns()
        previous = self._active
        same_fault = previous is not None and previous.code == str(code)
        if same_fault and previous is not None:
            fault_id = previous.fault_id
            first_seen_monotonic_ns = previous.first_seen_monotonic_ns
            count = previous.count + 1
        else:
            fault_id = f"FAULT_{uuid.uuid4().hex[:16].upper()}"
            first_seen_monotonic_ns = now_ns
            count = 1
        self._active = FaultEnvelope(
            fault_id=fault_id,
            source=self.source,
            code=str(code),
            severity=str(severity),
            state=str(state),
            first_seen_monotonic_ns=first_seen_monotonic_ns,
            last_seen_monotonic_ns=now_ns,
            count=count,
            latched=bool(latched),
            operator_action_required=bool(operator_action_required),
            recovery_owner=str(recovery_owner),
            affected_point_id=str(affected_point_id or ""),
            evidence_status=str(evidence_status),
            message=str(message),
        )
        return self._active.to_dict()

    def clear(self) -> None:
        self._active = None

    def report_exception(
        self,
        code: str,
        error: BaseException,
        **kwargs,
    ) -> dict:
        """Report one root exception without losing its concrete type."""

        return self.report(
            code,
            f"{type(error).__name__}: {error}",
            **kwargs,
        )

    def snapshot(self) -> dict | None:
        return None if self._active is None else self._active.to_dict()
