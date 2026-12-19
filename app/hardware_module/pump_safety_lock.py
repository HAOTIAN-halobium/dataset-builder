from __future__ import annotations

import time
import math
from dataclasses import dataclass
from typing import Any

from hardware_module.pump_warmup import run_standard_warm_up


class PumpPressureSafetyError(RuntimeError):
    """A command or actual readback violates the configured pressure boundary."""


@dataclass(frozen=True)
class PressureSafetyLimit:
    logical_name: str
    physical_index: int
    min_mbar: float | None
    max_mbar: float | None
    safe_min_mbar: float | None
    safe_max_mbar: float | None
    safety_factor: float
    range_source: str


def _normalize_safety_factor(value: float) -> float:
    factor = float(value)
    if not math.isfinite(factor) or factor <= 0.0 or factor > 1.0:
        raise ValueError("PUMP_PRESSURE_SAFETY_FACTOR must be in the range (0, 1].")
    return factor


class PumpPressureSafetyLock:
    """
    Hardware-boundary pressure guard.

    The wrapped controller still owns the COMPONENT calls. This lock only decides
    whether a target pressure is safe enough to forward, using hardware-reported
    channel ranges and the configured safety factor.
    """

    def __init__(
        self,
        pump: Any,
        *,
        enabled: bool = True,
        safety_factor: float = 0.8,
        fail_safe_on_missing_range: bool = True,
        output_func=print,
    ):
        self._pump = pump
        self.enabled = bool(enabled)
        self.safety_factor = _normalize_safety_factor(safety_factor)
        self.fail_safe_on_missing_range = bool(fail_safe_on_missing_range)
        self.output_func = output_func
        self._limits: dict[str, PressureSafetyLimit] = {}
        self._run_pressure_envelope: tuple[float, float] | None = None
        self._run_pressure_envelope_source = ""

    def __getattr__(self, name):
        return getattr(self._pump, name)

    @property
    def wrapped_controller(self):
        return self._pump

    def assign_channel(self, logical_name: str, physical_index: int) -> None:
        self._pump.assign_channel(logical_name, physical_index)
        self._refresh_limit(logical_name)

    def _refresh_limit(self, logical_name: str) -> PressureSafetyLimit:
        physical_index = int(self._pump.active_channels[logical_name])
        min_mbar = None
        max_mbar = None
        source = "missing"

        range_getter = getattr(self._pump, "get_pressure_range", None)
        if callable(range_getter):
            try:
                pressure_range = range_getter(logical_name)
                if not isinstance(pressure_range, (tuple, list)) or len(pressure_range) != 2:
                    raise ValueError("pump pressure range must contain min and max values")
                min_mbar, max_mbar = pressure_range
                min_mbar = float(min_mbar)
                max_mbar = float(max_mbar)
                if not all(math.isfinite(v) for v in (min_mbar, max_mbar)) or min_mbar >= max_mbar:
                    raise ValueError('Hardware pressure range must be finite and ordered')
                source = "hardware"
            except Exception as exc:
                min_mbar = max_mbar = None
                self.output_func(
                    f"[PumpSafety] ⚠️ 无法读取 {logical_name} 通道量程，"
                    f"正按 fail-safe 处理: {exc}"
                )

        safe_min = None
        safe_max = None
        if min_mbar is not None:
            safe_min = (
                min_mbar * self.safety_factor
                if min_mbar < 0.0
                else min_mbar
            )
        if max_mbar is not None:
            safe_max = max(0.0, max_mbar * self.safety_factor)

        limit = PressureSafetyLimit(
            logical_name=str(logical_name),
            physical_index=physical_index,
            min_mbar=min_mbar,
            max_mbar=max_mbar,
            safe_min_mbar=safe_min,
            safe_max_mbar=safe_max,
            safety_factor=self.safety_factor,
            range_source=source,
        )
        self._limits[str(logical_name)] = limit

        if self.enabled:
            if safe_max is None:
                self.output_func(
                    f"[PumpSafety] 🔒 {logical_name} 未取得硬件量程；"
                    "正压命令将被阻止。"
                )
            else:
                self.output_func(
                    f"[PumpSafety] 🔒 {logical_name} channel {physical_index}: "
                    f"range {min_mbar:.1f}~{max_mbar:.1f} mbar, "
                    f"safe range {safe_min:.1f}~{safe_max:.1f} mbar "
                    f"(factor {self.safety_factor:.2f})."
                )
        return limit

    def get_pressure_safety_limits(self):
        result = {}
        for name, item in self._limits.items():
            safe_min, safe_max = self._effective_safe_bounds(item)
            result[name] = {
                "logical_name": item.logical_name,
                "physical_index": item.physical_index,
                "min_mbar": item.min_mbar,
                "max_mbar": item.max_mbar,
                "safe_min_mbar": safe_min,
                "safe_max_mbar": safe_max,
                "hardware_safe_min_mbar": item.safe_min_mbar,
                "hardware_safe_max_mbar": item.safe_max_mbar,
                "run_min_mbar": (
                    self._run_pressure_envelope[0]
                    if self._run_pressure_envelope is not None
                    else None
                ),
                "run_max_mbar": (
                    self._run_pressure_envelope[1]
                    if self._run_pressure_envelope is not None
                    else None
                ),
                "run_envelope_source": self._run_pressure_envelope_source,
                "safety_factor": item.safety_factor,
                "range_source": item.range_source,
            }
        return result

    def set_run_pressure_envelope(self, minimum_mbar, maximum_mbar, *, source="operator"):
        """Apply an optional, narrower envelope for this controller instance only."""
        minimum = float(minimum_mbar)
        maximum = float(maximum_mbar)
        if not all(math.isfinite(v) for v in (minimum, maximum)) or minimum >= maximum:
            raise ValueError("Run pressure envelope minimum must be below maximum.")
        for item in self._limits.values():
            if item.safe_min_mbar is None or item.safe_max_mbar is None:
                continue
            if max(minimum, item.safe_min_mbar) > min(maximum, item.safe_max_mbar):
                raise ValueError(
                    f"Run pressure envelope {minimum:.1f}~{maximum:.1f} mbar "
                    f"does not intersect {item.logical_name} hardware-safe range."
                )
        self._run_pressure_envelope = (minimum, maximum)
        self._run_pressure_envelope_source = str(source or "operator")
        self.output_func(
            "[PumpSafety] 🔒 本次运行附加压力包络: "
            f"{minimum:.1f}~{maximum:.1f} mbar "
            f"(source={self._run_pressure_envelope_source})."
        )

    def clear_run_pressure_envelope(self):
        self._run_pressure_envelope = None
        self._run_pressure_envelope_source = ""

    def _effective_safe_bounds(self, limit: PressureSafetyLimit):
        safe_min = limit.safe_min_mbar
        safe_max = limit.safe_max_mbar
        if self._run_pressure_envelope is None:
            return safe_min, safe_max
        run_min, run_max = self._run_pressure_envelope
        if safe_min is not None:
            safe_min = max(float(safe_min), run_min)
        if safe_max is not None:
            safe_max = min(float(safe_max), run_max)
        return safe_min, safe_max

    def _limit_for(self, logical_name: str) -> PressureSafetyLimit:
        name = str(logical_name)
        if name not in self._limits and name in getattr(self._pump, "active_channels", {}):
            return self._refresh_limit(name)
        return self._limits.get(
            name,
            PressureSafetyLimit(name, -1, None, None, None, None, self.safety_factor, "unmapped"),
        )

    def _validate_target(self, logical_name: str, target_pressure: float) -> None:
        target = float(target_pressure)
        if not math.isfinite(target):
            raise PumpPressureSafetyError(f'Non-finite pressure command for {logical_name}')
        if not self.enabled:
            return

        # Zero remains an explicit release action. Negative targets are normal
        # pressure commands and must obey the hardware-reported lower bound.
        if target == 0.0:
            return

        limit = self._limit_for(logical_name)
        safe_min, safe_max = self._effective_safe_bounds(limit)
        if safe_min is None or safe_max is None:
            if self.fail_safe_on_missing_range:
                raise PumpPressureSafetyError(
                    f"Pump safety lock blocked {logical_name}={target:.1f} mbar: "
                    "hardware pressure range is unavailable."
                )
            return

        if target < float(safe_min):
            raise PumpPressureSafetyError(
                f"Pump safety lock blocked {logical_name}={target:.1f} mbar: "
                f"effective safe min is {safe_min:.1f} mbar "
                f"(hardware pmin {limit.min_mbar:.1f} mbar, "
                f"factor {limit.safety_factor:.2f})."
            )

        if target > float(safe_max):
            raise PumpPressureSafetyError(
                f"Pump safety lock blocked {logical_name}={target:.1f} mbar: "
                f"effective safe max is {safe_max:.1f} mbar "
                f"(hardware pmax {limit.max_mbar:.1f} mbar, "
                f"factor {limit.safety_factor:.2f})."
            )

    def validate_pressure_target(self, logical_name: str, target_pressure: float) -> None:
        """Public preflight hook for callers that need all-or-nothing pair updates."""
        self._validate_target(logical_name, float(target_pressure))

    def validate_pressure_readback(self, logical_name: str, actual_pressure: float) -> None:
        """Check existing limits, allowing only the established zero-readback band."""
        from config import Config
        value = float(actual_pressure)
        if not math.isfinite(value):
            raise PumpPressureSafetyError(f'Non-finite pressure readback for {logical_name}')
        if not self.enabled:
            return
        low, high = self._effective_safe_bounds(self._limit_for(logical_name))
        if low is None or high is None:
            if self.fail_safe_on_missing_range:
                raise PumpPressureSafetyError(f'Pressure readback limits unavailable for {logical_name}')
            return
        # Sensor noise around a zero target already has an approved tolerance.
        # This exception never increases the positive safe-pressure ceiling.
        # A command envelope's positive minimum must not reject the physical
        # ramp from/to zero, which is always an admitted release command.
        lower = -float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR) if low >= 0 else float(low)
        if value < lower or value > float(high):
            raise PumpPressureSafetyError(
                f'Pressure readback outside confirmed limits: {logical_name}={value:g} mbar; '
                f'allowed {lower:g}..{float(high):g} mbar')

    def set_pressure(self, logical_name: str, target_pressure: float) -> None:
        self._validate_target(logical_name, float(target_pressure))
        self._pump.set_pressure(logical_name, float(target_pressure))

    def reconnect(self, current_targets=None):
        if current_targets:
            for logical_name, target_pressure in dict(current_targets).items():
                self._validate_target(logical_name, float(target_pressure))
        reconnect = getattr(self._pump, "reconnect", None)
        if not callable(reconnect):
            return False
        return reconnect(current_targets=current_targets)

    def pulse(self, logical_name, pulse_pressure=150.0, duration_sec=1.5):
        original_pressure = self.get_pressure(logical_name)
        self.set_pressure(logical_name, pulse_pressure)
        time.sleep(float(duration_sec))
        self.set_pressure(logical_name, original_pressure)

    def warm_up(self, duration_minutes=10, idle_pressure=20.0, status_callback=None):
        return run_standard_warm_up(
            channel_names=getattr(self._pump, "active_channels", {}).keys(),
            set_pressure=self.set_pressure,
            get_pressure=self.get_pressure,
            emergency_stop_all=self.emergency_stop_all,
            duration_minutes=duration_minutes,
            idle_pressure=idle_pressure,
            status_callback=status_callback,
        )

    def safe_soft_landing(self):
        try:
            if "water" in getattr(self._pump, "active_channels", {}):
                self.set_pressure("water", 5.0)
                time.sleep(0.8)
            if "oil" in getattr(self._pump, "active_channels", {}):
                self.set_pressure("oil", 5.0)
                time.sleep(0.5)
            if "water" in getattr(self._pump, "active_channels", {}):
                self.set_pressure("water", 0.0)
            if "oil" in getattr(self._pump, "active_channels", {}):
                self.set_pressure("oil", 0.0)
        except Exception as exc:
            self.output_func(f"[PumpSafety] 软着陆过程异常: {exc}")
            self.emergency_stop_all()
            raise
