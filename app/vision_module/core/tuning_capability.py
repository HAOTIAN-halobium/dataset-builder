from typing import Any, Dict, Protocol, runtime_checkable


@runtime_checkable
class VisionTuningCapability(Protocol):
    """Optional capability for plugins that expose live UI tuning controls."""

    def get_tuning_state(self) -> Dict[str, Any]:
        """Return a plain-data view of supported tuning values."""
        ...

    def set_tuning_value(self, key: str, value: Any) -> bool:
        """Apply one supported tuning value. Return True on success."""
        ...


@runtime_checkable
class VisionTuningSchemaCapability(Protocol):
    """Optional capability for plugins that can self-describe their UI tuning schema."""

    def get_tuning_schema(self) -> list[Dict[str, Any]]:
        """Return a plain-data tuning schema for UI/orchestration consumption."""
        ...
