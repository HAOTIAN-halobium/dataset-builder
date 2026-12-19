"""Explicit pump construction boundary for live main and deterministic tests."""

from collections.abc import Callable
from typing import Any, cast

from contracts_module.hardware_backend_contract import DeviceClass
from hardware_module.pump_contract import validate_pump_controller
from hardware_module.pump_safety_lock import PumpPressureSafetyLock
from runtime_module.hardware_adapter_registry import (
    adapter_factory_kwargs,
    demo_mode,
    resolve_adapter_declaration,
    resolve_adapter_factory,
)


def _normalize_mode(mode):
    return str(mode).strip().upper()


def _default_controller_factory(mode):
    try:
        declaration = resolve_adapter_declaration(str(mode).strip().lower())
    except KeyError as exc:
        raise ValueError(f"Unsupported pump hardware mode: {mode!r}") from exc
    if declaration.device_class not in {
        DeviceClass.PRESSURE_CONTROLLER,
        DeviceClass.FLOW_CONTROLLER,
        DeviceClass.COMPOSITE_CONTROLLER,
        DeviceClass.SIMULATOR,
    }:
        raise ValueError(f"Adapter is not pressure-capable: {declaration.adapter_id}")
    return resolve_adapter_factory(declaration.adapter_id)


def resolve_pressure_adapter_id(config, adapter_id=None):
    """Resolve an explicit selection, or migrate the legacy mode through aliases."""

    selected = str(
        adapter_id
        or getattr(config, "PRESSURE_ADAPTER_ID", "")
        or getattr(config, "PUMP_HARDWARE_MODE", "")
    ).strip()
    if not selected:
        raise ValueError("A pressure adapter ID or legacy pump mode is required")
    try:
        declaration = resolve_adapter_declaration(selected.lower())
    except KeyError as exc:
        raise ValueError(f"Unknown pressure adapter: {selected!r}") from exc
    if declaration.device_class not in {
        DeviceClass.PRESSURE_CONTROLLER,
        DeviceClass.FLOW_CONTROLLER,
        DeviceClass.COMPOSITE_CONTROLLER,
        DeviceClass.SIMULATOR,
    }:
        raise ValueError(f"Adapter is not pressure-capable: {declaration.adapter_id}")
    return declaration.adapter_id


def _default_controller_kwargs(mode, smoothness, total_hardware_channels, simulated_pressure_range_mbar=(0.0, 1000.0)):
    if mode == "REAL":
        return {"smoothness": smoothness}
    if mode == "SIMULATED":
        return {
            "smoothness": smoothness,
            "total_hardware_channels": total_hardware_channels,
            "pressure_range_mbar": tuple(simulated_pressure_range_mbar),
        }
    raise ValueError(f"Unsupported pump hardware mode: {mode!r}")


def _maybe_wrap_pressure_safety(pump, *, enabled=False, safety_factor=0.8):
    if not enabled:
        return pump
    return PumpPressureSafetyLock(
        pump,
        enabled=True,
        safety_factor=float(safety_factor),
        fail_safe_on_missing_range=True,
    )


def configure_pump_channels(pump, channel_map, *, initialize_to_zero=True):
    """Assign logical channels, optionally preserving live hardware pressure."""
    validate_pump_controller(pump)
    for logical_name, physical_index in channel_map.items():
        pump.assign_channel(logical_name, physical_index)
        if initialize_to_zero:
            pump.set_pressure(logical_name, 0.0)
    return pump


def create_pump(
    *,
    mode,
    channel_map,
    smoothness=15,
    total_hardware_channels=4,
    simulated_pressure_range_mbar=(0.0, 1000.0),
    pressure_safety_enabled=False,
    pressure_safety_factor=0.8,
    controller_factory=None,
    controller_kwargs=None,
):
    normalized_mode = _normalize_mode(mode)
    if demo_mode() and (controller_factory is not None or normalized_mode != "SIMULATED"):
        raise ValueError("Demo mode requires the built-in simulated pressure controller.")
    factory = cast(
        Callable[..., Any],
        controller_factory or _default_controller_factory(normalized_mode),
    )
    kwargs = (
        dict(controller_kwargs)
        if controller_kwargs is not None
        else _default_controller_kwargs(
            normalized_mode,
            smoothness=smoothness,
            total_hardware_channels=total_hardware_channels,
            simulated_pressure_range_mbar=simulated_pressure_range_mbar,
        )
    )
    pump = factory(**kwargs)
    pump = _maybe_wrap_pressure_safety(
        pump,
        enabled=pressure_safety_enabled,
        safety_factor=pressure_safety_factor,
    )
    return configure_pump_channels(pump, dict(channel_map))


def create_live_pump_controller(
    config,
    *,
    adapter_id=None,
    adapter_selection=None,
    controller_factory=None,
    controller_kwargs=None,
):
    """Construct a live pump controller before logical channel assignment."""
    selected_adapter_id = resolve_pressure_adapter_id(
        config,
        getattr(adapter_selection, "adapter_id", None) or adapter_id,
    )
    declaration = resolve_adapter_declaration(selected_adapter_id)
    if adapter_selection is not None and declaration.component_path_kind != "none" and not str(adapter_selection.component_path).strip():
        raise ValueError("Select and validate the pressure COMPONENT path; configured defaults will not replace an empty selection")
    if demo_mode() and controller_factory is not None:
        raise ValueError("Demo mode requires the built-in simulated pressure controller.")
    if adapter_selection is not None:
        from runtime_module.prepare_hardware_capabilities import require_current_installation
        require_current_installation(adapter_selection)
    safety_enabled = bool(getattr(config, "PUMP_PRESSURE_SAFETY_ENABLED", False))
    safety_factor = float(getattr(config, "PUMP_PRESSURE_SAFETY_FACTOR", 0.8))
    factory = cast(
        Callable[..., Any],
        controller_factory or resolve_adapter_factory(selected_adapter_id),
    )
    kwargs = (
        dict(controller_kwargs)
        if controller_kwargs is not None
        else adapter_factory_kwargs(
            selected_adapter_id,
            config,
            confirmed_component_path=(
                None
                if adapter_selection is None
                else str(getattr(adapter_selection, "component_path", ""))
            ),
        )
    )
    if (adapter_selection is not None and declaration.component_config_key
            and kwargs.get(declaration.component_config_key) != adapter_selection.component_path):
        raise ValueError("Pressure COMPONENT path does not match the confirmed selection.")
    pump = factory(**kwargs)
    pump = _maybe_wrap_pressure_safety(
        pump,
        enabled=safety_enabled,
        safety_factor=safety_factor,
    )
    try:
        validate_pump_controller(pump, require_discovery=True)
    except Exception as exc:
        try:
            pump.close()
        except Exception as cleanup_error:
            from hardware_module.pump_errors import PumpConstructionError
            raise PumpConstructionError(f"{exc}; incompatible adapter cleanup failed: {cleanup_error}", pump) from exc
        raise
    return pump


def create_live_pump(
    config,
    *,
    oil_channel,
    water_channel,
    adapter_id=None,
    controller_factory=None,
):
    channel_map = {
        "oil": int(oil_channel),
        "water": int(water_channel),
    }
    pump = create_live_pump_controller(
        config,
        adapter_id=adapter_id,
        controller_factory=controller_factory,
    )
    return configure_pump_channels(pump, channel_map)
