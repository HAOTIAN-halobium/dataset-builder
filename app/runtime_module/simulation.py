"""Built-in examples. No external packages or device enumeration."""
from typing import Any

def create_synthetic(*, config: dict[str, Any]):
    from hardware_source.synthetic_camera_source import SyntheticFrameSource

    print("[Factory] Loading camera source: Synthetic (software-generated; no physical camera connected)")
    return SyntheticFrameSource(config=config)


def create_simulated_pressure(**kwargs: Any):
    from hardware_module.simulated_controller import SimulatedPumpController

    return SimulatedPumpController(**kwargs)

