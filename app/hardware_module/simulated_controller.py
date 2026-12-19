"""In-memory pressure source with the same safe lifecycle as the interface."""
from hardware_module.pump_warmup import run_standard_warm_up

class SimulatedPumpController:
    """Deterministic in-memory pump controller that never loads the COMPONENT."""

    def __init__(self, total_hardware_channels=4, smoothness=15, pressure_range_mbar=(0.0, 1000.0)):
        if not isinstance(total_hardware_channels, int) or total_hardware_channels <= 0:
            raise ValueError("total_hardware_channels must be a positive integer")

        self.smoothness = smoothness
        self.total_hardware_channels = total_hardware_channels
        pmin, pmax = pressure_range_mbar
        self.pressure_range_mbar = (float(pmin), float(pmax))
        self.active_channels = {}
        self._pressures = {
            physical_index: 0.0
            for physical_index in range(total_hardware_channels)
        }
        self.pressure_channel_info = [
            {"index": physical_index, "source": "simulated"}
            for physical_index in range(total_hardware_channels)
        ]
        self.closed = False

    def get_available_pressure_channels(self):
        return [dict(item) for item in self.pressure_channel_info]

    def describe_device(self):
        from hardware_module.pressure_discovery import builtin_pressure_descriptors
        return builtin_pressure_descriptors(self, simulated=True)[0]

    def describe_channels(self):
        from hardware_module.pressure_discovery import builtin_pressure_descriptors
        return builtin_pressure_descriptors(self, simulated=True)[1]

    def get_pressure_range(self, logical_name):
        if logical_name not in self.active_channels:
            raise KeyError(f"未找到逻辑通道 '{logical_name}'")
        return self.pressure_range_mbar

    def assign_channel(self, logical_name, physical_index):
        if not isinstance(physical_index, int):
            raise ValueError("physical_index must be an integer")
        if physical_index not in self._pressures:
            raise ValueError(
                f"physical_index must be between 0 and "
                f"{self.total_hardware_channels - 1}"
            )
        self.active_channels[logical_name] = physical_index

    def set_pressure(self, logical_name, target_pressure):
        physical_index = self.active_channels[logical_name]
        self._pressures[physical_index] = float(target_pressure)

    def get_pressure(self, logical_name):
        physical_index = self.active_channels[logical_name]
        return self._pressures[physical_index]

    def get_all_active_pressures(self):
        return {
            name: round(self.get_pressure(name), 2)
            for name in self.active_channels
        }

    def reconnect(self, current_targets=None):
        if current_targets:
            for logical_name, target_pressure in current_targets.items():
                self.set_pressure(logical_name, target_pressure)
        return True

    def pulse(self, logical_name, pulse_pressure=150.0, duration_sec=1.5):
        original_pressure = self.get_pressure(logical_name)
        self.set_pressure(logical_name, pulse_pressure)
        self.set_pressure(logical_name, original_pressure)

    def warm_up(self, duration_minutes=10, idle_pressure=20.0, status_callback=None):
        try:
            for logical_name in self.active_channels:
                self.set_pressure(logical_name, idle_pressure)
            return True
        finally:
            self.emergency_stop_all()

    def safe_soft_landing(self):
        self.emergency_stop_all()

    def emergency_stop_all(self):
        for physical_index in self._pressures:
            self._pressures[physical_index] = 0.0

    def safe_shutdown(self, ramp_down_time=5.0):
        self.emergency_stop_all()

    def close(self):
        self.emergency_stop_all()
        self.closed = True
