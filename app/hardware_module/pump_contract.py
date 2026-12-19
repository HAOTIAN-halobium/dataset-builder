from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class PumpContractError(TypeError):
    """Raised when a constructed pump controller violates the formal contract."""


@runtime_checkable
class PumpControllerProtocol(Protocol):
    """
    Required host-facing pump controller contract.

    This is the smallest method set the current live host always needs,
    regardless of optional capabilities such as warm-up or reconnect.
    """

    def assign_channel(self, logical_name: str, physical_index: int) -> None:
        ...

    def set_pressure(self, logical_name: str, target_pressure: float) -> None:
        ...

    def get_pressure(self, logical_name: str) -> float:
        ...

    def safe_soft_landing(self) -> None:
        ...

    def close(self) -> None:
        ...


@runtime_checkable
class PumpWarmUpCapability(Protocol):
    """Optional capability for controllers that can run a warm-up routine."""

    def warm_up(
        self,
        duration_minutes: float = 10,
        idle_pressure: float = 20.0,
        status_callback=None,
    ) -> bool:
        ...


@runtime_checkable
class PumpReconnectCapability(Protocol):
    """Optional capability for controllers that can attempt runtime reconnect."""

    def reconnect(self, current_targets: dict[str, float] | None = None) -> bool:
        ...


@runtime_checkable
class PumpPressureRangeCapability(Protocol):
    """Optional capability for controllers that can report hardware pressure range."""

    def get_pressure_range(self, logical_name: str) -> tuple[float, float]:
        ...


def _has_callable_attribute(obj: Any, attribute_name: str) -> bool:
    return callable(getattr(obj, attribute_name, None))


def supports_warm_up(pump: Any) -> bool:
    return _has_callable_attribute(pump, "warm_up")


def supports_reconnect(pump: Any) -> bool:
    return _has_callable_attribute(pump, "reconnect")


def supports_pressure_range(pump: Any) -> bool:
    return _has_callable_attribute(pump, "get_pressure_range")


def validate_pump_controller(pump: Any, *, require_discovery: bool = False) -> Any:
    required_methods = (
        "assign_channel",
        "set_pressure",
        "get_pressure",
        "safe_soft_landing",
        "close",
    )
    if require_discovery:
        required_methods += ("describe_device", "describe_channels", "emergency_stop_all")
    missing = [
        method_name
        for method_name in required_methods
        if not _has_callable_attribute(pump, method_name)
    ]
    if missing:
        missing_text = ", ".join(missing)
        raise PumpContractError(
            f"Constructed pump controller is missing required contract methods: {missing_text}."
        )
    return pump
