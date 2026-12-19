"""Operator-confirmed droplet-generation-state selection contracts."""

from automation_module.droplet_generation_state.contract import (
    CompletionPolicy,
    MappingKind,
    SelectorPhase,
    StateMapping,
    StateOption,
    VisionEpoch,
)
from automation_module.droplet_generation_state.selector_service import (
    DropletGenerationStateSelector,
)

__all__ = [
    "CompletionPolicy",
    "DropletGenerationStateSelector",
    "MappingKind",
    "SelectorPhase",
    "StateMapping",
    "StateOption",
    "VisionEpoch",
]

