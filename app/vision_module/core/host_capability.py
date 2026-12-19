from typing import Any, Dict, Protocol, runtime_checkable


@runtime_checkable
class VisionHostCapability(Protocol):
    """Optional capability for plugins that can describe host-facing behavior."""

    def get_host_capabilities(self) -> Dict[str, Any]:
        """Return a plain-data capability view for host/UI orchestration."""
        ...
