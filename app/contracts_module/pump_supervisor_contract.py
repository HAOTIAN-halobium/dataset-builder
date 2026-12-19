"""Pure-data command-lease and pump-supervisor contracts for pressure control.

This module imports no pump COMPONENT and contains no pressure landing policy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

PUMP_SUPERVISOR_CONTRACT_VERSION = "1.0"


class SupervisorState(str, Enum):
    STARTING = "starting"
    CONNECTED_SAFE = "connected_safe"
    COMMAND_ACTIVE = "command_active"
    LEASE_WARNING = "lease_warning"
    LEASE_EXPIRED = "lease_expired"
    APPLICATION_DISCONNECTED = "application_disconnected"
    PUMP_DISCONNECTED = "pump_disconnected"
    RECOVERY_REQUIRED = "recovery_required"
    LANDING = "landing"
    CLOSED = "closed"
    UNRECOVERABLE = "unrecoverable"


class SupervisorEvent(str, Enum):
    SESSION_REGISTERED = "session_registered"
    HEARTBEAT = "heartbeat"
    COMMAND = "command"
    RENEWAL = "renewal"
    RELEASE = "release"
    LEASE_WARNING = "lease_warning"
    LEASE_EXPIRED = "lease_expired"
    APPLICATION_DISCONNECTED = "application_disconnected"
    PUMP_DISCONNECTED = "pump_disconnected"
    READBACK_FAILURE = "readback_failure"
    SAFETY_TRANSITION = "safety_transition"
    OUTSIDE_SOFTWARE_GUARANTEE = "outside_software_guarantee"
    CLOSED = "closed"


class SupervisorDisposition(str, Enum):
    ACCEPTED = "accepted"
    RENEWED = "renewed"
    RELEASED = "released"
    OBSERVED = "observed"
    REJECTED = "rejected"
    DUPLICATE = "duplicate"
    STALE = "stale"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    TRANSITIONED = "transitioned"
    PARTIAL = "partial"
    FAILED = "failed"
    BLOCKED = "blocked"
    CLOSED = "closed"


class SupervisorFaultCode(str, Enum):
    INVALID_AUTHORITY = "invalid_authority"
    STALE_IDENTITY = "stale_identity"
    STALE_SEQUENCE = "stale_sequence"
    DUPLICATE_CONFLICT = "duplicate_conflict"
    INVALID_TIME = "invalid_time"
    LEASE_EXPIRED = "lease_expired"
    LEASE_MISMATCH = "lease_mismatch"
    LEASE_NOT_SUPPORTED = "lease_not_supported"
    SAFETY_STRATEGY_MISSING = "safety_strategy_missing"
    SAFETY_STRATEGY_UNAPPROVED = "safety_strategy_unapproved"
    SAFETY_PREREQUISITES_UNMET = "safety_prerequisites_unmet"
    COMMAND_PARTIAL = "command_partial"
    READBACK_UNAVAILABLE = "readback_unavailable"
    APPLICATION_HEARTBEAT_LOST = "application_heartbeat_lost"
    PUMP_DISCONNECTED = "pump_disconnected"
    RECOVERY_REQUIRED = "recovery_required"
    SAFETY_TRANSITION_FAILED = "safety_transition_failed"
    AUDIT_WRITE_FAILED = "audit_write_failed"
    OUTSIDE_SOFTWARE_GUARANTEE = "outside_software_guarantee"
    CLOSED = "closed"
    INTERNAL = "internal"


@dataclass(frozen=True, slots=True)
class PumpTarget:
    channel_id: str
    value: float
    unit: str

    def __post_init__(self) -> None:
        _require_text(self.channel_id, "channel_id")
        _require_finite(self.value, "value")
        _require_text(self.unit, "unit")


@dataclass(frozen=True, slots=True)
class ApplicationSession:
    session_id: str
    generation: int
    started_at_monotonic: float

    def __post_init__(self) -> None:
        _require_text(self.session_id, "session_id")
        _require_nonnegative_int(self.generation, "generation")
        _require_nonnegative_time(self.started_at_monotonic, "started_at_monotonic")

    @property
    def authority_key(self) -> str:
        return f"{self.session_id}:{self.generation}"


@dataclass(frozen=True, slots=True)
class ApplicationHeartbeat:
    session_id: str
    generation: int
    sequence: int
    sent_at_monotonic: float

    def __post_init__(self) -> None:
        _require_text(self.session_id, "session_id")
        _require_nonnegative_int(self.generation, "generation")
        _require_nonnegative_int(self.sequence, "sequence")
        _require_nonnegative_time(self.sent_at_monotonic, "sent_at_monotonic")

    @property
    def authority_key(self) -> str:
        return f"{self.session_id}:{self.generation}"


@dataclass(frozen=True, slots=True)
class SafetyStrategyReference:
    strategy_id: str
    revision: str
    approved: bool
    approval_reference: str | None = None
    prerequisites: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.strategy_id, "strategy_id")
        _require_text(self.revision, "revision")
        if not isinstance(self.approved, bool):
            raise TypeError("approved must be bool")
        object.__setattr__(self, "prerequisites", tuple(self.prerequisites))
        for prerequisite in self.prerequisites:
            _require_text(prerequisite, "prerequisite")
        if len(set(self.prerequisites)) != len(self.prerequisites):
            raise ValueError("prerequisites must be unique")
        if self.approved:
            if self.approval_reference is None:
                raise ValueError("approved strategy requires approval_reference")
            _require_text(self.approval_reference, "approval_reference")
        elif self.approval_reference is not None:
            raise ValueError("unapproved strategy cannot claim approval_reference")


@dataclass(frozen=True, slots=True)
class PumpLeaseCommand:
    command_id: str
    lease_id: str
    session_id: str
    generation: int
    sequence: int
    issued_at_monotonic: float
    lease_duration_s: float
    targets: tuple[PumpTarget, ...]
    safety_strategy_id: str
    safety_strategy_revision: str
    require_readback: bool = True
    supersedes_lease_id: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "command_id",
            "lease_id",
            "session_id",
            "safety_strategy_id",
            "safety_strategy_revision",
        ):
            _require_text(getattr(self, name), name)
        _require_nonnegative_int(self.generation, "generation")
        _require_nonnegative_int(self.sequence, "sequence")
        _require_nonnegative_time(self.issued_at_monotonic, "issued_at_monotonic")
        _require_positive(self.lease_duration_s, "lease_duration_s")
        _require_finite_deadline(
            self.issued_at_monotonic,
            self.lease_duration_s,
            "command lease expiry",
        )
        if not isinstance(self.require_readback, bool):
            raise TypeError("require_readback must be bool")
        if self.supersedes_lease_id is not None:
            _require_text(self.supersedes_lease_id, "supersedes_lease_id")
            if self.supersedes_lease_id == self.lease_id:
                raise ValueError("a new lease cannot supersede itself")
        object.__setattr__(self, "targets", tuple(self.targets))
        if not self.targets:
            raise ValueError("lease command requires at least one target")
        if not all(isinstance(target, PumpTarget) for target in self.targets):
            raise TypeError("targets must contain PumpTarget values")
        channels = [target.channel_id for target in self.targets]
        if len(set(channels)) != len(channels):
            raise ValueError("lease command target channels must be unique")

    @property
    def authority_key(self) -> str:
        return f"{self.session_id}:{self.generation}"

    @property
    def expires_at_monotonic(self) -> float:
        return self.issued_at_monotonic + self.lease_duration_s


@dataclass(frozen=True, slots=True)
class PumpLeaseRenewal:
    renewal_id: str
    lease_id: str
    session_id: str
    generation: int
    sequence: int
    issued_at_monotonic: float
    lease_duration_s: float

    def __post_init__(self) -> None:
        for name in ("renewal_id", "lease_id", "session_id"):
            _require_text(getattr(self, name), name)
        _require_nonnegative_int(self.generation, "generation")
        _require_nonnegative_int(self.sequence, "sequence")
        _require_nonnegative_time(self.issued_at_monotonic, "issued_at_monotonic")
        _require_positive(self.lease_duration_s, "lease_duration_s")
        _require_finite_deadline(
            self.issued_at_monotonic,
            self.lease_duration_s,
            "renewal lease expiry",
        )

    @property
    def authority_key(self) -> str:
        return f"{self.session_id}:{self.generation}"

    @property
    def expires_at_monotonic(self) -> float:
        return self.issued_at_monotonic + self.lease_duration_s


@dataclass(frozen=True, slots=True)
class PumpLeaseRelease:
    release_id: str
    lease_id: str
    session_id: str
    generation: int
    sequence: int
    issued_at_monotonic: float

    def __post_init__(self) -> None:
        for name in ("release_id", "lease_id", "session_id"):
            _require_text(getattr(self, name), name)
        _require_nonnegative_int(self.generation, "generation")
        _require_nonnegative_int(self.sequence, "sequence")
        _require_nonnegative_time(self.issued_at_monotonic, "issued_at_monotonic")

    @property
    def authority_key(self) -> str:
        return f"{self.session_id}:{self.generation}"


@dataclass(frozen=True, slots=True)
class SupervisorFault:
    code: SupervisorFaultCode
    message: str
    occurred_at_monotonic: float
    channel_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, SupervisorFaultCode):
            raise TypeError("code must be SupervisorFaultCode")
        _require_text(self.message, "message")
        if len(self.message) > 512:
            raise ValueError("fault message cannot exceed 512 characters")
        _require_nonnegative_time(
            self.occurred_at_monotonic,
            "occurred_at_monotonic",
        )
        if self.channel_id is not None:
            _require_text(self.channel_id, "channel_id")


@dataclass(frozen=True, slots=True)
class ChannelCommandOutcome:
    channel_id: str
    command_acknowledged: bool
    applied_value_available: bool
    applied_value: float | None = None
    readback_available: bool = False
    readback_value: float | None = None
    readback_at_monotonic: float | None = None
    fault: SupervisorFault | None = None

    def __post_init__(self) -> None:
        _require_text(self.channel_id, "channel_id")
        for name in (
            "command_acknowledged",
            "applied_value_available",
            "readback_available",
        ):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be bool")
        if self.applied_value_available:
            if self.applied_value is None:
                raise ValueError("available applied value requires a value")
            _require_finite(self.applied_value, "applied_value")
        elif self.applied_value is not None:
            raise ValueError("applied value requires availability")
        if self.readback_available:
            if self.readback_value is None or self.readback_at_monotonic is None:
                raise ValueError("available readback requires value and time")
            _require_finite(self.readback_value, "readback_value")
            _require_nonnegative_time(
                self.readback_at_monotonic,
                "readback_at_monotonic",
            )
        elif self.readback_value is not None or self.readback_at_monotonic is not None:
            raise ValueError("readback value/time require availability")
        if not self.command_acknowledged:
            if self.applied_value_available or self.readback_available:
                raise ValueError("unacknowledged command cannot claim applied/readback")
            if self.fault is None:
                raise ValueError("unacknowledged command requires a fault")
        if self.fault is not None and not isinstance(self.fault, SupervisorFault):
            raise TypeError("fault must be SupervisorFault or None")


@dataclass(frozen=True, slots=True)
class SafetyChannelOutcome:
    channel_id: str
    acknowledged: bool
    detail: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.channel_id, "channel_id")
        if not isinstance(self.acknowledged, bool):
            raise TypeError("acknowledged must be bool")
        if self.detail is not None:
            _require_text(self.detail, "detail")
            if len(self.detail) > 256:
                raise ValueError("safety outcome detail cannot exceed 256 characters")


@dataclass(frozen=True, slots=True)
class ActiveLeaseSnapshot:
    lease_id: str
    command_id: str
    authority_key: str
    issued_at_monotonic: float
    expires_at_monotonic: float
    safety_strategy_id: str
    safety_strategy_revision: str
    targets: tuple[PumpTarget, ...]

    def __post_init__(self) -> None:
        for name in (
            "lease_id",
            "command_id",
            "authority_key",
            "safety_strategy_id",
            "safety_strategy_revision",
        ):
            _require_text(getattr(self, name), name)
        _require_nonnegative_time(self.issued_at_monotonic, "issued_at_monotonic")
        _require_nonnegative_time(self.expires_at_monotonic, "expires_at_monotonic")
        if self.expires_at_monotonic <= self.issued_at_monotonic:
            raise ValueError("lease expiry must follow issue time")
        object.__setattr__(self, "targets", tuple(self.targets))
        if not self.targets or not all(
            isinstance(target, PumpTarget) for target in self.targets
        ):
            raise ValueError("active lease requires PumpTarget values")
        channels = [target.channel_id for target in self.targets]
        if len(set(channels)) != len(channels):
            raise ValueError("active lease target channels must be unique")


@dataclass(frozen=True, slots=True)
class SupervisorAuditRecord:
    audit_id: str
    event: SupervisorEvent
    disposition: SupervisorDisposition
    occurred_at_monotonic: float
    state_before: SupervisorState
    state_after: SupervisorState
    authority_key: str | None = None
    message_id: str | None = None
    lease_id: str | None = None
    primary_fault: SupervisorFault | None = None
    secondary_faults: tuple[SupervisorFault, ...] = ()
    channel_outcomes: tuple[ChannelCommandOutcome | SafetyChannelOutcome, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.audit_id, "audit_id")
        if not isinstance(self.event, SupervisorEvent):
            raise TypeError("event must be SupervisorEvent")
        if not isinstance(self.disposition, SupervisorDisposition):
            raise TypeError("disposition must be SupervisorDisposition")
        if not isinstance(self.state_before, SupervisorState) or not isinstance(
            self.state_after, SupervisorState
        ):
            raise TypeError("audit states must be SupervisorState")
        _require_nonnegative_time(
            self.occurred_at_monotonic,
            "occurred_at_monotonic",
        )
        for name in ("authority_key", "message_id", "lease_id"):
            value = getattr(self, name)
            if value is not None:
                _require_text(value, name)
        if self.primary_fault is not None and not isinstance(
            self.primary_fault, SupervisorFault
        ):
            raise TypeError("primary_fault must be SupervisorFault or None")
        object.__setattr__(self, "secondary_faults", tuple(self.secondary_faults))
        if not all(isinstance(item, SupervisorFault) for item in self.secondary_faults):
            raise TypeError("secondary_faults must contain SupervisorFault values")
        object.__setattr__(self, "channel_outcomes", tuple(self.channel_outcomes))
        if not all(
            isinstance(item, (ChannelCommandOutcome, SafetyChannelOutcome))
            for item in self.channel_outcomes
        ):
            raise TypeError("channel_outcomes contain an invalid value")


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_finite(value: float, name: str) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{name} must be numeric")
    if not math.isfinite(float(value)):
        raise ValueError(f"{name} must be finite")


def _require_positive(value: float, name: str) -> None:
    _require_finite(value, name)
    if float(value) <= 0.0:
        raise ValueError(f"{name} must be positive")


def _require_nonnegative_time(value: float, name: str) -> None:
    _require_finite(value, name)
    if float(value) < 0.0:
        raise ValueError(f"{name} cannot be negative")


def _require_finite_deadline(start: float, duration: float, name: str) -> None:
    if not math.isfinite(float(start) + float(duration)):
        raise ValueError(f"{name} must be finite")


def _require_nonnegative_int(value: object, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} cannot be negative")


__all__ = [
    "PUMP_SUPERVISOR_CONTRACT_VERSION",
    "ActiveLeaseSnapshot",
    "ApplicationHeartbeat",
    "ApplicationSession",
    "ChannelCommandOutcome",
    "PumpLeaseCommand",
    "PumpLeaseRelease",
    "PumpLeaseRenewal",
    "PumpTarget",
    "SafetyChannelOutcome",
    "SafetyStrategyReference",
    "SupervisorAuditRecord",
    "SupervisorDisposition",
    "SupervisorEvent",
    "SupervisorFault",
    "SupervisorFaultCode",
    "SupervisorState",
]
