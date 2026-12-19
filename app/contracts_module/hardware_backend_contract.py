"""Vendor-neutral hardware capability and evidence contracts.

This module owns vocabulary only.  It must remain safe to import on a machine
that has no camera or pump COMPONENT installed.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
import hashlib
import inspect
import json
import math
from collections.abc import Mapping
from typing import Any, Protocol, TypeAlias, cast, runtime_checkable


HARDWARE_BACKEND_CONTRACT_VERSION = "1.0"

ScalarValue: TypeAlias = str | int | float | bool | None


class DeviceClass(str, Enum):
    CAMERA = "camera"
    PRESSURE_CONTROLLER = "pressure_controller"
    FLOW_CONTROLLER = "flow_controller"
    COMPOSITE_CONTROLLER = "composite_controller"
    SIMULATOR = "simulator"
    UNKNOWN = "unknown"


class DeviceLifecycleState(str, Enum):
    UNAVAILABLE = "unavailable"
    DISCOVERED = "discovered"
    OPEN = "open"
    ACTIVE = "active"
    DEGRADED = "degraded"
    DISCONNECTED = "disconnected"
    STOPPING = "stopping"
    CLOSED = "closed"


class CapabilityValueKind(str, Enum):
    BOOLEAN = "boolean"
    INTEGER = "integer"
    FLOAT = "float"
    STRING = "string"
    ENUM = "enum"


class CapabilityApplyStage(str, Enum):
    BEFORE_OPEN = "before_open"
    AFTER_OPEN_BEFORE_START = "after_open_before_start"
    RUNTIME = "runtime"
    RESTART_REQUIRED = "restart_required"
    UNSUPPORTED = "unsupported"


class SettingApplyStatus(str, Enum):
    ACCEPTED = "accepted"
    APPLIED = "applied"
    APPLIED_WITH_ADJUSTMENT = "applied_with_adjustment"
    REJECTED = "rejected"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    READ_ONLY = "read_only"
    UNIT_MISMATCH = "unit_mismatch"
    OUT_OF_RANGE = "out_of_range"
    TYPE_MISMATCH = "type_mismatch"
    ERROR = "error"


class HardwareErrorCategory(str, Enum):
    COMPONENT_UNAVAILABLE = "component_unavailable"
    DEVICE_NOT_FOUND = "device_not_found"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    INVALID_REQUEST = "invalid_request"
    DEVICE_REJECTED = "device_rejected"
    BUFFER = "buffer"
    DATA_INTEGRITY = "data_integrity"
    INTERNAL = "internal"
    UNKNOWN = "unknown"


class FrameDeliveryMode(str, Enum):
    BLOCKING_PULL = "blocking_pull"
    CALLBACK_LATEST = "callback_latest"
    BUFFERED_SEQUENCE = "buffered_sequence"
    HARDWARE_BURST = "hardware_burst"


class FrameReadStatus(str, Enum):
    FRAME = "frame"
    TIMEOUT = "timeout"
    NO_FRAME = "no_frame"
    DISCONNECTED = "disconnected"
    CLOSED = "closed"
    ERROR = "error"


class BufferOwnership(str, Enum):
    OWNED_IMMUTABLE = "owned_immutable"
    OWNED_MUTABLE = "owned_mutable"
    COPIED_IMMUTABLE = "copied_immutable"
    BORROWED_UNTIL_NEXT_READ = "borrowed_until_next_read"
    BORROWED_REQUIRES_RELEASE = "borrowed_requires_release"


class SupportState(str, Enum):
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"
    SUPPORTED = "supported"


class HardwareFailureMode(str, Enum):
    HOST_PROCESS_LOSS = "host_process_loss"
    TRANSPORT_LOSS = "transport_loss"
    DEVICE_POWER_LOSS = "device_power_loss"


@runtime_checkable
class FrameReleaseHandle(Protocol):
    """Vendor-neutral one-shot ownership token for a borrowed frame buffer."""

    @property
    def released(self) -> bool:
        ...

    def release(self) -> None:
        ...


class HardwareBackendContractError(TypeError):
    """Raised when a backend does not satisfy the executable common boundary."""


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _require_finite(value: float, field_name: str) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{field_name} must be numeric")
    if not math.isfinite(float(value)):
        raise ValueError(f"{field_name} must be finite")


def _require_bool(value: bool, field_name: str) -> None:
    if not isinstance(value, bool):
        raise TypeError(f"{field_name} must be bool")


def _validate_scalar(value: ScalarValue, field_name: str) -> None:
    if not isinstance(value, (str, int, float, bool)) and value is not None:
        raise TypeError(f"{field_name} must be a JSON scalar")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{field_name} must be finite")


def _matches_value_kind(value: ScalarValue, kind: CapabilityValueKind) -> bool:
    if kind == CapabilityValueKind.BOOLEAN:
        return isinstance(value, bool)
    if kind == CapabilityValueKind.INTEGER:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == CapabilityValueKind.FLOAT:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == CapabilityValueKind.STRING:
        return isinstance(value, str)
    if kind == CapabilityValueKind.ENUM:
        return isinstance(value, (str, int)) and not isinstance(value, bool)
    return False


@dataclass(frozen=True, slots=True)
class ExtensionField:
    """A vendor/future field that remains serializable without API leakage."""

    namespace: str
    key: str
    value: ScalarValue

    def __post_init__(self) -> None:
        _require_text(self.namespace, "namespace")
        _require_text(self.key, "key")
        _validate_scalar(self.value, "value")


@dataclass(frozen=True, slots=True)
class CapabilityChoice:
    value: ScalarValue
    label: str

    def __post_init__(self) -> None:
        _validate_scalar(self.value, "value")
        _require_text(self.label, "label")


@dataclass(frozen=True, slots=True)
class CapabilityDescriptor:
    canonical_key: str
    value_kind: CapabilityValueKind
    available: bool
    readable: bool
    writable: bool
    apply_stage: CapabilityApplyStage
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    constraint_provenance: str | None = None
    choices: tuple[CapabilityChoice, ...] = ()
    applied_value_reported: bool = False
    readback_supported: bool = False
    has_default: bool = False
    default_value: ScalarValue = None
    default_provenance: str | None = None
    dependencies: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    disabled_reason: str | None = None
    vendor_key: str | None = None
    extensions: tuple[ExtensionField, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "choices", tuple(self.choices))
        object.__setattr__(self, "dependencies", tuple(self.dependencies))
        object.__setattr__(self, "conflicts", tuple(self.conflicts))
        object.__setattr__(self, "extensions", tuple(self.extensions))
        if not all(isinstance(choice, CapabilityChoice) for choice in self.choices):
            raise TypeError("choices must contain CapabilityChoice values")
        if not all(isinstance(item, ExtensionField) for item in self.extensions):
            raise TypeError("extensions must contain ExtensionField values")
        _require_text(self.canonical_key, "canonical_key")
        if not isinstance(self.value_kind, CapabilityValueKind):
            raise TypeError("value_kind must be CapabilityValueKind")
        if not isinstance(self.apply_stage, CapabilityApplyStage):
            raise TypeError("apply_stage must be CapabilityApplyStage")
        for field_name in (
            "available",
            "readable",
            "writable",
            "applied_value_reported",
            "readback_supported",
            "has_default",
        ):
            _require_bool(getattr(self, field_name), field_name)
        if self.unit is not None:
            _require_text(self.unit, "unit")
        if self.vendor_key is not None:
            _require_text(self.vendor_key, "vendor_key")
        if self.constraint_provenance is not None:
            _require_text(self.constraint_provenance, "constraint_provenance")
        if self.disabled_reason is not None:
            _require_text(self.disabled_reason, "disabled_reason")
        for key in self.dependencies + self.conflicts:
            _require_text(key, "dependency/conflict key")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError("dependencies must be unique")
        if len(set(self.conflicts)) != len(self.conflicts):
            raise ValueError("conflicts must be unique")
        if not self.available and (self.readable or self.writable):
            raise ValueError("an unavailable capability cannot be readable or writable")
        if not self.available and not self.disabled_reason:
            raise ValueError("an unavailable capability requires disabled_reason")
        if self.writable and self.apply_stage == CapabilityApplyStage.UNSUPPORTED:
            raise ValueError("a writable capability requires a supported apply stage")
        if not self.writable and self.apply_stage != CapabilityApplyStage.UNSUPPORTED:
            raise ValueError("a non-writable capability must use the unsupported apply stage")

        numeric_bounds = (self.minimum, self.maximum, self.step)
        has_constraints = any(value is not None for value in numeric_bounds) or bool(
            self.choices
        )
        if has_constraints and not self.constraint_provenance:
            raise ValueError("declared bounds/choices require constraint_provenance")
        if not has_constraints and self.constraint_provenance is not None:
            raise ValueError("constraint_provenance requires declared bounds/choices")
        if any(value is not None for value in numeric_bounds):
            if self.value_kind not in (
                CapabilityValueKind.INTEGER,
                CapabilityValueKind.FLOAT,
            ):
                raise ValueError("only numeric capabilities may declare bounds")
            for name, value in zip(("minimum", "maximum", "step"), numeric_bounds):
                if value is not None:
                    _require_finite(value, name)
            if self.minimum is not None and self.maximum is not None:
                if self.minimum > self.maximum:
                    raise ValueError("minimum must not exceed maximum")
            if self.step is not None and self.step <= 0:
                raise ValueError("step must be positive")

        if self.value_kind == CapabilityValueKind.ENUM:
            choice_values = [choice.value for choice in self.choices]
            if any(
                not _matches_value_kind(choice.value, CapabilityValueKind.ENUM)
                for choice in self.choices
            ):
                raise TypeError("enum choice values must be strings or integers")
            if len(set(choice_values)) != len(choice_values):
                raise ValueError("enum choice values must be unique")
        elif self.choices:
            raise ValueError("choices are only valid for enum capabilities")

        if self.has_default:
            if not _matches_value_kind(self.default_value, self.value_kind):
                raise TypeError("default_value does not match value_kind")
            if not self.default_provenance:
                raise ValueError("a declared default requires default_provenance")
            if isinstance(self.default_value, (int, float)) and not isinstance(
                self.default_value, bool
            ):
                numeric_default = float(self.default_value)
                if not math.isfinite(numeric_default):
                    raise ValueError("numeric default_value must be finite")
                if self.minimum is not None and numeric_default < self.minimum:
                    raise ValueError("default_value is below minimum")
                if self.maximum is not None and numeric_default > self.maximum:
                    raise ValueError("default_value is above maximum")
                if self.step is not None:
                    step_origin = self.minimum if self.minimum is not None else 0.0
                    step_count = (numeric_default - step_origin) / self.step
                    if not math.isclose(
                        step_count,
                        round(step_count),
                        rel_tol=1e-9,
                        abs_tol=1e-9,
                    ):
                        raise ValueError("default_value does not align to step")
            if self.value_kind == CapabilityValueKind.ENUM and self.choices:
                if self.default_value not in {choice.value for choice in self.choices}:
                    raise ValueError("default_value is not an allowed enum choice")
        elif self.default_provenance is not None:
            raise ValueError("default_provenance requires has_default")


@dataclass(frozen=True, slots=True)
class HardwareErrorRecord:
    operation: str
    category: HardwareErrorCategory
    message: str
    recoverable: bool
    occurred_at_monotonic: float
    native_code: str | None = None
    extensions: tuple[ExtensionField, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "extensions", tuple(self.extensions))
        if not all(isinstance(item, ExtensionField) for item in self.extensions):
            raise TypeError("extensions must contain ExtensionField values")
        _require_text(self.operation, "operation")
        if not isinstance(self.category, HardwareErrorCategory):
            raise TypeError("category must be HardwareErrorCategory")
        _require_text(self.message, "message")
        _require_bool(self.recoverable, "recoverable")
        _require_finite(self.occurred_at_monotonic, "occurred_at_monotonic")
        if self.native_code is not None:
            _require_text(self.native_code, "native_code")


@dataclass(frozen=True, slots=True)
class DeviceDescriptor:
    backend_id: str
    device_class: DeviceClass
    vendor: str
    model: str
    device_id: str
    adapter_version: str
    transport: str
    lifecycle_state: DeviceLifecycleState
    runtime_available: bool
    capabilities: tuple[CapabilityDescriptor, ...]
    contract_version: str = HARDWARE_BACKEND_CONTRACT_VERSION
    serial_number: str | None = None
    unavailable_reason: str | None = None
    extensions: tuple[ExtensionField, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", tuple(self.capabilities))
        object.__setattr__(self, "extensions", tuple(self.extensions))
        if not all(
            isinstance(capability, CapabilityDescriptor)
            for capability in self.capabilities
        ):
            raise TypeError("capabilities must contain CapabilityDescriptor values")
        if not all(isinstance(item, ExtensionField) for item in self.extensions):
            raise TypeError("extensions must contain ExtensionField values")
        for field_name in (
            "backend_id",
            "vendor",
            "model",
            "device_id",
            "adapter_version",
            "transport",
            "contract_version",
        ):
            _require_text(getattr(self, field_name), field_name)
        if not isinstance(self.device_class, DeviceClass):
            raise TypeError("device_class must be DeviceClass")
        if not isinstance(self.lifecycle_state, DeviceLifecycleState):
            raise TypeError("lifecycle_state must be DeviceLifecycleState")
        _require_bool(self.runtime_available, "runtime_available")
        if self.serial_number is not None:
            _require_text(self.serial_number, "serial_number")
        if self.unavailable_reason is not None:
            _require_text(self.unavailable_reason, "unavailable_reason")
        if not self.runtime_available and not self.unavailable_reason:
            raise ValueError("an unavailable runtime requires unavailable_reason")
        if self.runtime_available and self.unavailable_reason is not None:
            raise ValueError("an available runtime cannot have unavailable_reason")
        keys = [capability.canonical_key for capability in self.capabilities]
        if len(set(keys)) != len(keys):
            raise ValueError("capability canonical keys must be unique")

    def capability(self, canonical_key: str) -> CapabilityDescriptor | None:
        return next(
            (
                capability
                for capability in self.capabilities
                if capability.canonical_key == canonical_key
            ),
            None,
        )

    def stable_hash(self) -> str:
        return stable_contract_hash(self)


@dataclass(frozen=True, slots=True)
class SettingRequest:
    request_id: str
    capability_key: str
    value: ScalarValue
    requested_at_monotonic: float
    unit: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.request_id, "request_id")
        _require_text(self.capability_key, "capability_key")
        _validate_scalar(self.value, "value")
        _require_finite(self.requested_at_monotonic, "requested_at_monotonic")
        if self.unit is not None:
            _require_text(self.unit, "unit")


@dataclass(frozen=True, slots=True)
class SettingApplyResult:
    request: SettingRequest
    status: SettingApplyStatus
    completed_at_monotonic: float
    applied_value_available: bool
    command_acknowledged: bool | None = None
    applied_value: ScalarValue = None
    applied_at_monotonic: float | None = None
    readback_available: bool = False
    readback_value: ScalarValue = None
    readback_at_monotonic: float | None = None
    error: HardwareErrorRecord | None = None

    def __post_init__(self) -> None:
        _require_finite(self.completed_at_monotonic, "completed_at_monotonic")
        if not isinstance(self.status, SettingApplyStatus):
            raise TypeError("status must be SettingApplyStatus")
        _require_bool(self.applied_value_available, "applied_value_available")
        _require_bool(self.readback_available, "readback_available")
        if self.completed_at_monotonic < self.request.requested_at_monotonic:
            raise ValueError("completion time cannot precede request time")
        _validate_scalar(self.applied_value, "applied_value")
        _validate_scalar(self.readback_value, "readback_value")
        if self.command_acknowledged is not None and not isinstance(
            self.command_acknowledged, bool
        ):
            raise TypeError("command_acknowledged must be bool or None")
        if not self.applied_value_available and self.applied_value is not None:
            raise ValueError("applied_value requires applied_value_available")
        if self.applied_value_available:
            if self.applied_value is None:
                raise ValueError("available applied value cannot be None")
            if self.applied_at_monotonic is None:
                raise ValueError("available applied value requires applied_at_monotonic")
            _require_finite(self.applied_at_monotonic, "applied_at_monotonic")
            if not (
                self.request.requested_at_monotonic
                <= self.applied_at_monotonic
                <= self.completed_at_monotonic
            ):
                raise ValueError("applied_at_monotonic must lie within the operation")
        elif self.applied_at_monotonic is not None:
            raise ValueError("applied_at_monotonic requires an available applied value")
        if not self.readback_available and self.readback_value is not None:
            raise ValueError("readback_value requires readback_available")
        if self.readback_available:
            if self.readback_value is None:
                raise ValueError("available readback value cannot be None")
            if self.readback_at_monotonic is None:
                raise ValueError("available readback requires readback_at_monotonic")
            _require_finite(self.readback_at_monotonic, "readback_at_monotonic")
            if not (
                self.request.requested_at_monotonic
                <= self.readback_at_monotonic
                <= self.completed_at_monotonic
            ):
                raise ValueError("readback_at_monotonic must lie within the operation")
        elif self.readback_at_monotonic is not None:
            raise ValueError("readback_at_monotonic requires available readback")

        applied_statuses = {
            SettingApplyStatus.APPLIED,
            SettingApplyStatus.APPLIED_WITH_ADJUSTMENT,
        }
        successful_statuses = applied_statuses | {SettingApplyStatus.ACCEPTED}
        if self.status in applied_statuses:
            if self.command_acknowledged is not True:
                raise ValueError("applied status requires explicit command acknowledgement")
            if not self.applied_value_available:
                raise ValueError("applied status requires an applied value")
        elif self.status == SettingApplyStatus.ACCEPTED:
            if self.command_acknowledged is not True:
                raise ValueError("accepted status requires explicit command acknowledgement")
            if self.applied_value_available or self.readback_available:
                raise ValueError("accepted-only status cannot claim applied/readback values")
        else:
            if self.applied_value_available or self.readback_available:
                raise ValueError("failed setting result cannot carry applied/readback values")
        if self.status in successful_statuses and self.error is not None:
            raise ValueError("successful setting result cannot carry an error")
        if self.error is not None and not isinstance(self.error, HardwareErrorRecord):
            raise TypeError("error must be HardwareErrorRecord or None")
        if self.status == SettingApplyStatus.ERROR and self.error is None:
            raise ValueError("error status requires HardwareErrorRecord")
        if self.error is not None and not (
            self.request.requested_at_monotonic
            <= self.error.occurred_at_monotonic
            <= self.completed_at_monotonic
        ):
            raise ValueError("error time must lie within the setting operation")


@dataclass(frozen=True, slots=True)
class FramePacket:
    payload: Any
    width: int
    height: int
    dtype: str
    channel_order: str
    pixel_format: str
    delivery_mode: FrameDeliveryMode
    ownership: BufferOwnership
    host_received_monotonic: float
    published_monotonic: float
    source_settings_hash: str
    source_frame_id: int | str | None = None
    device_capture_timestamp: float | None = None
    dropped_before: int | None = None
    duplicate_source_frame: bool | None = None
    stale: bool | None = None
    release_handle: FrameReleaseHandle | None = None
    extensions: tuple[ExtensionField, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "extensions", tuple(self.extensions))
        if not all(isinstance(item, ExtensionField) for item in self.extensions):
            raise TypeError("extensions must contain ExtensionField values")
        if not isinstance(self.width, int) or isinstance(self.width, bool) or self.width <= 0:
            raise ValueError("width must be a positive integer")
        if not isinstance(self.height, int) or isinstance(self.height, bool) or self.height <= 0:
            raise ValueError("height must be a positive integer")
        if not isinstance(self.delivery_mode, FrameDeliveryMode):
            raise TypeError("delivery_mode must be FrameDeliveryMode")
        if not isinstance(self.ownership, BufferOwnership):
            raise TypeError("ownership must be BufferOwnership")
        for field_name in ("dtype", "channel_order", "pixel_format", "source_settings_hash"):
            _require_text(getattr(self, field_name), field_name)
        _require_finite(self.host_received_monotonic, "host_received_monotonic")
        _require_finite(self.published_monotonic, "published_monotonic")
        if self.published_monotonic < self.host_received_monotonic:
            raise ValueError("publication time cannot precede host receipt")
        if self.device_capture_timestamp is not None:
            _require_finite(self.device_capture_timestamp, "device_capture_timestamp")
        if self.dropped_before is not None:
            if not isinstance(self.dropped_before, int) or isinstance(
                self.dropped_before, bool
            ):
                raise TypeError("dropped_before must be an integer or None")
            if self.dropped_before < 0:
                raise ValueError("dropped_before cannot be negative")
        for field_name in ("duplicate_source_frame", "stale"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, bool):
                raise TypeError(f"{field_name} must be bool or None")
        requires_release_ownership = self.ownership == BufferOwnership.BORROWED_REQUIRES_RELEASE
        if requires_release_ownership:
            if self.release_handle is None or not callable(
                getattr(self.release_handle, "release", None)
            ):
                raise ValueError("borrowed-requires-release ownership needs a release handle")
            if not isinstance(getattr(self.release_handle, "released", None), bool):
                raise ValueError("release handle must expose a bool released property")
        elif self.release_handle is not None:
            raise ValueError("release handle is only valid for borrowed-requires-release ownership")

    @property
    def release_required(self) -> bool:
        return self.release_handle is not None and not self.release_handle.released

    def release(self) -> None:
        if self.release_required and self.release_handle is not None:
            self.release_handle.release()


@dataclass(frozen=True, slots=True)
class FrameReadResult:
    status: FrameReadStatus
    started_at_monotonic: float
    completed_at_monotonic: float
    packet: FramePacket | None = None
    error: HardwareErrorRecord | None = None

    def __post_init__(self) -> None:
        _require_finite(self.started_at_monotonic, "started_at_monotonic")
        _require_finite(self.completed_at_monotonic, "completed_at_monotonic")
        if self.completed_at_monotonic < self.started_at_monotonic:
            raise ValueError("frame-read completion cannot precede start")
        if not isinstance(self.status, FrameReadStatus):
            raise TypeError("status must be FrameReadStatus")
        if self.status == FrameReadStatus.FRAME:
            if not isinstance(self.packet, FramePacket) or self.error is not None:
                raise ValueError("frame status requires exactly one frame packet")
            if self.packet.published_monotonic > self.completed_at_monotonic:
                raise ValueError("read completion cannot precede frame publication")
            return
        if self.packet is not None:
            raise ValueError("non-frame read status cannot carry a frame packet")
        error_statuses = {FrameReadStatus.ERROR, FrameReadStatus.DISCONNECTED}
        if self.status in error_statuses and self.error is None:
            raise ValueError("error/disconnected read status requires an error record")
        if self.error is not None and not isinstance(self.error, HardwareErrorRecord):
            raise TypeError("error must be HardwareErrorRecord or None")
        if self.status not in error_statuses and self.error is not None:
            raise ValueError("timeout/no-frame/closed status cannot carry an error")
        if self.error is not None and not (
            self.started_at_monotonic
            <= self.error.occurred_at_monotonic
            <= self.completed_at_monotonic
        ):
            raise ValueError("frame-read error must lie within the current read")


@dataclass(frozen=True, slots=True)
class PumpChannelDescriptor:
    channel_id: str
    controller_id: str
    display_name: str
    physical_index: int | None
    supported_units: tuple[str, ...]
    setpoint_capability_key: str
    actual_readback_capability_key: str | None = None
    extensions: tuple[ExtensionField, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported_units", tuple(self.supported_units))
        object.__setattr__(self, "extensions", tuple(self.extensions))
        if not all(isinstance(item, ExtensionField) for item in self.extensions):
            raise TypeError("extensions must contain ExtensionField values")
        for field_name in (
            "channel_id",
            "controller_id",
            "display_name",
            "setpoint_capability_key",
        ):
            _require_text(getattr(self, field_name), field_name)
        if self.actual_readback_capability_key is not None:
            _require_text(self.actual_readback_capability_key, "actual_readback_capability_key")
        if self.physical_index is not None:
            if not isinstance(self.physical_index, int) or isinstance(self.physical_index, bool):
                raise TypeError("physical_index must be an integer")
            if self.physical_index < 0:
                raise ValueError("physical_index cannot be negative")
        if not self.supported_units:
            raise ValueError("supported_units cannot be empty")
        for unit in self.supported_units:
            _require_text(unit, "supported unit")
        if len(set(self.supported_units)) != len(self.supported_units):
            raise ValueError("supported_units must be unique")


@dataclass(frozen=True, slots=True)
class FailureBehaviorEvidence:
    failure_mode: HardwareFailureMode
    support_state: SupportState
    policy_reference: str | None = None
    evidence_reference: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.failure_mode, HardwareFailureMode):
            raise TypeError("failure_mode must be HardwareFailureMode")
        if not isinstance(self.support_state, SupportState):
            raise TypeError("support_state must be SupportState")
        if self.policy_reference is not None:
            _require_text(self.policy_reference, "policy_reference")
        if self.evidence_reference is not None:
            _require_text(self.evidence_reference, "evidence_reference")
        if self.support_state == SupportState.SUPPORTED:
            if not self.policy_reference or not self.evidence_reference:
                raise ValueError("documented failure behavior requires policy and evidence references")
        elif self.support_state == SupportState.UNSUPPORTED:
            if self.policy_reference is not None or not self.evidence_reference:
                raise ValueError("unsupported failure behavior requires evidence but no policy")
        elif self.policy_reference is not None:
            raise ValueError("unknown failure behavior cannot name a policy")


@dataclass(frozen=True, slots=True)
class SupportEvidence:
    state: SupportState
    evidence_reference: str | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.state, SupportState):
            raise TypeError("state must be SupportState")
        if self.evidence_reference is not None:
            _require_text(self.evidence_reference, "evidence_reference")
        if self.detail is not None:
            _require_text(self.detail, "detail")
        if self.state != SupportState.UNKNOWN and not self.evidence_reference:
            raise ValueError("supported/unsupported claims require evidence_reference")


@dataclass(frozen=True, slots=True)
class PumpSafetyCapabilities:
    reconnect: SupportEvidence
    hardware_watchdog: SupportEvidence
    expiring_command_lease: SupportEvidence
    failure_behaviors: tuple[FailureBehaviorEvidence, ...]
    watchdog_min_timeout_s: float | None = None
    watchdog_max_timeout_s: float | None = None
    native_safe_action_reference: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "failure_behaviors", tuple(self.failure_behaviors))
        for field_name in ("reconnect", "hardware_watchdog", "expiring_command_lease"):
            if not isinstance(getattr(self, field_name), SupportEvidence):
                raise TypeError(f"{field_name} must be SupportEvidence")
        if not all(
            isinstance(behavior, FailureBehaviorEvidence)
            for behavior in self.failure_behaviors
        ):
            raise TypeError(
                "failure_behaviors must contain FailureBehaviorEvidence values"
            )
        modes = [behavior.failure_mode for behavior in self.failure_behaviors]
        if len(set(modes)) != len(modes):
            raise ValueError("failure behavior modes must be unique")
        if set(modes) != set(HardwareFailureMode):
            raise ValueError("failure_behaviors must explicitly cover every failure mode")
        if self.hardware_watchdog.state == SupportState.SUPPORTED:
            if self.watchdog_min_timeout_s is None or self.watchdog_max_timeout_s is None:
                raise ValueError("supported watchdog requires timeout bounds")
            _require_finite(self.watchdog_min_timeout_s, "watchdog_min_timeout_s")
            _require_finite(self.watchdog_max_timeout_s, "watchdog_max_timeout_s")
            if self.watchdog_min_timeout_s <= 0:
                raise ValueError("watchdog_min_timeout_s must be positive")
            if self.watchdog_max_timeout_s < self.watchdog_min_timeout_s:
                raise ValueError("watchdog timeout maximum must not be below minimum")
            if self.native_safe_action_reference is None:
                raise ValueError("supported watchdog requires a documented native safe action")
        elif self.watchdog_min_timeout_s is not None or self.watchdog_max_timeout_s is not None:
            raise ValueError("watchdog bounds require documented watchdog support")
        if self.native_safe_action_reference is not None:
            _require_text(self.native_safe_action_reference, "native_safe_action_reference")
            if self.hardware_watchdog.state != SupportState.SUPPORTED:
                raise ValueError("native safe action requires documented watchdog support")


class CapabilityValidationError(ValueError):
    """A deterministic request rejection before a vendor adapter is called."""

    def __init__(self, status: SettingApplyStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def validate_setting_request(
    descriptor: DeviceDescriptor, request: SettingRequest
) -> CapabilityDescriptor:
    """Validate one request without applying, converting or clamping it."""

    capability = descriptor.capability(request.capability_key)
    if capability is None:
        raise CapabilityValidationError(
            SettingApplyStatus.UNSUPPORTED,
            f"unknown capability: {request.capability_key}",
        )
    if not capability.available:
        raise CapabilityValidationError(
            SettingApplyStatus.UNAVAILABLE,
            capability.disabled_reason or "capability is unavailable",
        )
    if not capability.writable:
        raise CapabilityValidationError(
            SettingApplyStatus.READ_ONLY,
            f"capability is read-only: {request.capability_key}",
        )
    if request.unit != capability.unit:
        raise CapabilityValidationError(
            SettingApplyStatus.UNIT_MISMATCH,
            f"expected unit {capability.unit!r}, received {request.unit!r}",
        )
    if not _matches_value_kind(request.value, capability.value_kind):
        raise CapabilityValidationError(
            SettingApplyStatus.TYPE_MISMATCH,
            f"value does not match {capability.value_kind.value}",
        )
    if isinstance(request.value, (int, float)) and not isinstance(request.value, bool):
        numeric_value = float(request.value)
        if not math.isfinite(numeric_value):
            raise CapabilityValidationError(
                SettingApplyStatus.TYPE_MISMATCH,
                "numeric setting value must be finite",
            )
        if capability.minimum is not None and numeric_value < capability.minimum:
            raise CapabilityValidationError(
                SettingApplyStatus.OUT_OF_RANGE,
                f"value is below minimum {capability.minimum}",
            )
        if capability.maximum is not None and numeric_value > capability.maximum:
            raise CapabilityValidationError(
                SettingApplyStatus.OUT_OF_RANGE,
                f"value is above maximum {capability.maximum}",
            )
        if capability.step is not None:
            step_origin = capability.minimum if capability.minimum is not None else 0.0
            step_count = (numeric_value - step_origin) / capability.step
            if not math.isclose(step_count, round(step_count), rel_tol=1e-9, abs_tol=1e-9):
                raise CapabilityValidationError(
                    SettingApplyStatus.REJECTED,
                    f"value does not align to step {capability.step}",
                )
    if capability.value_kind == CapabilityValueKind.ENUM:
        allowed = {choice.value for choice in capability.choices}
        if allowed and request.value not in allowed:
            raise CapabilityValidationError(
                SettingApplyStatus.REJECTED,
                f"value is not an allowed choice for {request.capability_key}",
            )
    return capability


def contract_to_primitive(value: Any) -> Any:
    """Return a stable JSON-compatible representation of contract evidence."""

    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: contract_to_primitive(getattr(value, field.name))
            for field in fields(value)
        }
    if isinstance(value, tuple):
        return [contract_to_primitive(item) for item in value]
    if isinstance(value, list):
        return [contract_to_primitive(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): contract_to_primitive(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    scalar_value = cast(ScalarValue, value)
    _validate_scalar(scalar_value, "contract value")
    return scalar_value


def canonical_contract_json(value: Any) -> str:
    return json.dumps(
        contract_to_primitive(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


_ORDER_INSENSITIVE_FIELDS = {
    "capabilities",
    "choices",
    "conflicts",
    "dependencies",
    "extensions",
    "failure_behaviors",
    "supported_units",
}


def _normalize_contract_hash_primitive(value: Any, field_name: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            key: _normalize_contract_hash_primitive(item, key)
            for key, item in sorted(value.items())
        }
    if isinstance(value, list):
        normalized = [
            _normalize_contract_hash_primitive(item, None) for item in value
        ]
        if field_name in _ORDER_INSENSITIVE_FIELDS:
            return sorted(
                normalized,
                key=lambda item: json.dumps(
                    item,
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
        return normalized
    return value


def stable_contract_hash(value: Any) -> str:
    primitive = contract_to_primitive(value)
    normalized = _normalize_contract_hash_primitive(primitive)
    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _require_mapping(value: Any, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field_name} must be an object")
    return cast(Mapping[str, Any], value)


def _decode_extension(value: Any) -> ExtensionField:
    item = _require_mapping(value, "extension")
    return ExtensionField(
        namespace=cast(str, item["namespace"]),
        key=cast(str, item["key"]),
        value=cast(ScalarValue, item["value"]),
    )


def _decode_choice(value: Any) -> CapabilityChoice:
    item = _require_mapping(value, "choice")
    return CapabilityChoice(
        value=cast(ScalarValue, item["value"]),
        label=cast(str, item["label"]),
    )


def capability_descriptor_from_primitive(value: Any) -> CapabilityDescriptor:
    """Decode the canonical JSON shape while preserving extension scalars."""

    item = _require_mapping(value, "capability descriptor")
    return CapabilityDescriptor(
        canonical_key=cast(str, item["canonical_key"]),
        value_kind=CapabilityValueKind(item["value_kind"]),
        available=cast(bool, item["available"]),
        readable=cast(bool, item["readable"]),
        writable=cast(bool, item["writable"]),
        apply_stage=CapabilityApplyStage(item["apply_stage"]),
        unit=cast(str | None, item.get("unit")),
        minimum=cast(float | None, item.get("minimum")),
        maximum=cast(float | None, item.get("maximum")),
        step=cast(float | None, item.get("step")),
        constraint_provenance=cast(str | None, item.get("constraint_provenance")),
        choices=tuple(_decode_choice(choice) for choice in item.get("choices", ())),
        applied_value_reported=cast(bool, item["applied_value_reported"]),
        readback_supported=cast(bool, item["readback_supported"]),
        has_default=cast(bool, item["has_default"]),
        default_value=cast(ScalarValue, item.get("default_value")),
        default_provenance=cast(str | None, item.get("default_provenance")),
        dependencies=tuple(cast(str, key) for key in item.get("dependencies", ())),
        conflicts=tuple(cast(str, key) for key in item.get("conflicts", ())),
        disabled_reason=cast(str | None, item.get("disabled_reason")),
        vendor_key=cast(str | None, item.get("vendor_key")),
        extensions=tuple(
            _decode_extension(extension) for extension in item.get("extensions", ())
        ),
    )


def device_descriptor_from_primitive(value: Any) -> DeviceDescriptor:
    """Rebuild a device descriptor from its canonical JSON-compatible object."""

    item = _require_mapping(value, "device descriptor")
    return DeviceDescriptor(
        backend_id=cast(str, item["backend_id"]),
        device_class=DeviceClass(item["device_class"]),
        vendor=cast(str, item["vendor"]),
        model=cast(str, item["model"]),
        device_id=cast(str, item["device_id"]),
        adapter_version=cast(str, item["adapter_version"]),
        transport=cast(str, item["transport"]),
        lifecycle_state=DeviceLifecycleState(item["lifecycle_state"]),
        runtime_available=cast(bool, item["runtime_available"]),
        capabilities=tuple(
            capability_descriptor_from_primitive(capability)
            for capability in item.get("capabilities", ())
        ),
        contract_version=cast(
            str, item.get("contract_version", HARDWARE_BACKEND_CONTRACT_VERSION)
        ),
        serial_number=cast(str | None, item.get("serial_number")),
        unavailable_reason=cast(str | None, item.get("unavailable_reason")),
        extensions=tuple(
            _decode_extension(extension) for extension in item.get("extensions", ())
        ),
    )


@runtime_checkable
class HardwareCapabilityBackend(Protocol):
    """Small common boundary for future project-owned vendor adapters."""

    def describe_device(self) -> DeviceDescriptor:
        ...

    def apply_setting(self, request: SettingRequest) -> SettingApplyResult:
        ...

    def close(self) -> None:
        ...


@runtime_checkable
class CameraFramePacketBackend(HardwareCapabilityBackend, Protocol):
    def read_frame_packet(self, timeout_s: float | None = None) -> FrameReadResult:
        ...


@runtime_checkable
class PumpCapabilityBackend(HardwareCapabilityBackend, Protocol):
    def describe_channels(self) -> tuple[PumpChannelDescriptor, ...]:
        ...

    def describe_safety_capabilities(self) -> PumpSafetyCapabilities:
        ...


def _require_method_signature(backend: Any, method_name: str, *sample_args: Any) -> Any:
    method = getattr(backend, method_name, None)
    if not callable(method):
        raise HardwareBackendContractError(
            f"backend method is missing or not callable: {method_name}"
        )
    try:
        inspect.signature(method).bind(*sample_args)
    except (TypeError, ValueError) as exc:
        raise HardwareBackendContractError(
            f"backend method has incompatible signature: {method_name}"
        ) from exc
    return method


def validate_hardware_backend_contract(backend: Any) -> DeviceDescriptor:
    """Validate callable shape and the returned immutable descriptor."""

    describe = _require_method_signature(backend, "describe_device")
    _require_method_signature(backend, "apply_setting", object())
    _require_method_signature(backend, "close")
    descriptor = describe()
    if not isinstance(descriptor, DeviceDescriptor):
        raise HardwareBackendContractError(
            "describe_device must return DeviceDescriptor"
        )
    return descriptor


def validate_frame_read_result(value: Any) -> FrameReadResult:
    if not isinstance(value, FrameReadResult):
        raise HardwareBackendContractError(
            "read_frame_packet must return FrameReadResult"
        )
    return value


def validate_camera_backend_contract(backend: Any) -> DeviceDescriptor:
    descriptor = validate_hardware_backend_contract(backend)
    _require_method_signature(backend, "read_frame_packet", None)
    if descriptor.device_class not in (DeviceClass.CAMERA, DeviceClass.SIMULATOR):
        raise HardwareBackendContractError(
            "camera backend descriptor must identify a camera or simulator"
        )
    return descriptor


def validate_pump_backend_contract(
    backend: Any,
) -> tuple[DeviceDescriptor, tuple[PumpChannelDescriptor, ...], PumpSafetyCapabilities]:
    descriptor = validate_hardware_backend_contract(backend)
    describe_channels = _require_method_signature(backend, "describe_channels")
    describe_safety = _require_method_signature(
        backend, "describe_safety_capabilities"
    )
    if descriptor.device_class not in (
        DeviceClass.PRESSURE_CONTROLLER,
        DeviceClass.FLOW_CONTROLLER,
        DeviceClass.COMPOSITE_CONTROLLER,
        DeviceClass.SIMULATOR,
    ):
        raise HardwareBackendContractError(
            "pump backend descriptor has an incompatible device class"
        )
    channels_value = describe_channels()
    if not isinstance(channels_value, tuple) or not all(
        isinstance(channel, PumpChannelDescriptor) for channel in channels_value
    ):
        raise HardwareBackendContractError(
            "describe_channels must return tuple[PumpChannelDescriptor, ...]"
        )
    channel_ids = [channel.channel_id for channel in channels_value]
    if len(set(channel_ids)) != len(channel_ids):
        raise HardwareBackendContractError("pump channel IDs must be unique")
    physical_mappings = [
        (channel.controller_id, channel.physical_index)
        for channel in channels_value
        if channel.physical_index is not None
    ]
    if len(set(physical_mappings)) != len(physical_mappings):
        raise HardwareBackendContractError(
            "pump physical channel mappings must be unique"
        )
    capabilities_by_key = {
        capability.canonical_key: capability
        for capability in descriptor.capabilities
    }
    for channel in channels_value:
        if channel.controller_id != descriptor.device_id:
            raise HardwareBackendContractError(
                f"channel controller does not match descriptor: {channel.channel_id}"
            )
        setpoint = capabilities_by_key.get(channel.setpoint_capability_key)
        if setpoint is None:
            raise HardwareBackendContractError(
                f"channel setpoint capability is missing: {channel.channel_id}"
            )
        if (
            not setpoint.available
            or not setpoint.writable
            or setpoint.value_kind
            not in (CapabilityValueKind.INTEGER, CapabilityValueKind.FLOAT)
            or setpoint.unit is None
        ):
            raise HardwareBackendContractError(
                f"channel setpoint must be available, writable, numeric and unit-bearing: {channel.channel_id}"
            )
        expected_units = {setpoint.unit}
        if channel.actual_readback_capability_key is not None:
            readback = capabilities_by_key.get(
                channel.actual_readback_capability_key
            )
            if readback is None:
                raise HardwareBackendContractError(
                    f"channel readback capability is missing: {channel.channel_id}"
                )
            if (
                not readback.available
                or not readback.readable
                or readback.value_kind
                not in (CapabilityValueKind.INTEGER, CapabilityValueKind.FLOAT)
                or readback.unit is None
            ):
                raise HardwareBackendContractError(
                    f"channel readback must be available, readable, numeric and unit-bearing: {channel.channel_id}"
                )
            expected_units.add(readback.unit)
        if set(channel.supported_units) != expected_units:
            raise HardwareBackendContractError(
                f"channel units do not match referenced capabilities: {channel.channel_id}"
            )
    safety = describe_safety()
    if not isinstance(safety, PumpSafetyCapabilities):
        raise HardwareBackendContractError(
            "describe_safety_capabilities must return PumpSafetyCapabilities"
        )
    return descriptor, channels_value, safety


__all__ = [
    "HARDWARE_BACKEND_CONTRACT_VERSION",
    "BufferOwnership",
    "CameraFramePacketBackend",
    "CapabilityApplyStage",
    "CapabilityChoice",
    "CapabilityDescriptor",
    "CapabilityValidationError",
    "CapabilityValueKind",
    "DeviceClass",
    "DeviceDescriptor",
    "DeviceLifecycleState",
    "ExtensionField",
    "FailureBehaviorEvidence",
    "FrameDeliveryMode",
    "FramePacket",
    "FrameReadResult",
    "FrameReadStatus",
    "FrameReleaseHandle",
    "HardwareBackendContractError",
    "HardwareCapabilityBackend",
    "HardwareErrorCategory",
    "HardwareErrorRecord",
    "HardwareFailureMode",
    "PumpCapabilityBackend",
    "PumpChannelDescriptor",
    "PumpSafetyCapabilities",
    "ScalarValue",
    "SettingApplyResult",
    "SettingApplyStatus",
    "SettingRequest",
    "SupportEvidence",
    "SupportState",
    "capability_descriptor_from_primitive",
    "canonical_contract_json",
    "contract_to_primitive",
    "device_descriptor_from_primitive",
    "stable_contract_hash",
    "validate_camera_backend_contract",
    "validate_frame_read_result",
    "validate_hardware_backend_contract",
    "validate_pump_backend_contract",
    "validate_setting_request",
]
