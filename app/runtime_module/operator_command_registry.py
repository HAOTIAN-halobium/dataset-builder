"""Pure-data keyboard command declarations for the DatasetBuilder frontend.

This module deliberately has no Qt, COMPONENT, device-discovery, or command-dispatch
dependency.  It describes discoverable commands; runtime availability and
operator bindings remain separate projections.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType


class CommandSafety(str, Enum):
    ORDINARY = "ordinary"
    GUARDED = "guarded"
    EMERGENCY = "emergency"


class RemapPolicy(str, Enum):
    EDITABLE_LATER = "editable_later"
    FIXED = "fixed"
    POINTER_ONLY = "pointer_only"


class TextFocusPolicy(str, Enum):
    BLOCK = "block"
    ALLOW_STANDARD_EDIT = "allow_standard_edit"
    ALLOW = "allow"


@dataclass(frozen=True)
class CommandScope:
    """A bounded shortcut scope.

    An empty route denotes the application shell.  A tool scope is subordinate
    to its route.  Two different tools on the same route do not overlap.
    """

    route: str = ""
    tool: str = ""

    def __post_init__(self) -> None:
        if self.tool and not self.route:
            raise ValueError("a tool command must declare its first-level route")

    @property
    def label(self) -> str:
        if not self.route:
            return "Application"
        return self.route if not self.tool else f"{self.route} / {self.tool}"

    def overlaps(self, other: CommandScope) -> bool:
        if not self.route or not other.route:
            return True
        if self.route != other.route:
            return False
        if self.tool and other.tool:
            return self.tool == other.tool
        return True


@dataclass(frozen=True)
class CommandSpec:
    command_id: str
    provider: str
    name: str
    description: str
    category: str
    scope: CommandScope
    safety: CommandSafety
    remap_policy: RemapPolicy
    default_bindings: tuple[str, ...] = ()
    allow_repeat: bool = False
    text_focus_policy: TextFocusPolicy = TextFocusPolicy.BLOCK
    required_capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.command_id or not self.provider or not self.name:
            raise ValueError("command_id, provider and name are required")
        if (
            self.safety is CommandSafety.EMERGENCY
            and self.remap_policy is not RemapPolicy.POINTER_ONLY
        ):
            raise ValueError("emergency commands remain pointer-only in F1")


@dataclass(frozen=True)
class CommandAvailability:
    command_id: str
    available: bool
    reason: str = ""


@dataclass(frozen=True)
class UserBinding:
    command_id: str
    bindings: tuple[str, ...]


@dataclass(frozen=True)
class CommandConflict:
    binding: str
    first_command_id: str
    second_command_id: str
    reason: str


def _normalise_binding(value: str) -> str:
    return "".join(str(value).split()).casefold()


class CommandRegistry:
    """Validated immutable snapshots plus a scope-aware conflict audit."""

    def __init__(self) -> None:
        self._specs: dict[str, CommandSpec] = {}
        self._providers: dict[str, tuple[str, ...]] = {}

    def register_provider(
        self,
        provider: str,
        specs: Iterable[CommandSpec],
    ) -> None:
        provider_id = str(provider).strip()
        if not provider_id:
            raise ValueError("provider is required")
        if provider_id in self._providers:
            raise ValueError(f"provider already registered: {provider_id}")
        resolved = tuple(specs)
        ids: list[str] = []
        for spec in resolved:
            if spec.provider != provider_id:
                raise ValueError(
                    f"provider mismatch for {spec.command_id}: {spec.provider}"
                )
            if spec.command_id in self._specs:
                raise ValueError(f"duplicate command_id: {spec.command_id}")
            self._specs[spec.command_id] = spec
            ids.append(spec.command_id)
        self._providers[provider_id] = tuple(ids)

    def snapshot(self) -> tuple[CommandSpec, ...]:
        return tuple(self._specs[key] for key in sorted(self._specs))

    def by_id(self) -> Mapping[str, CommandSpec]:
        return MappingProxyType(dict(self._specs))

    def audit_conflicts(
        self,
        bindings: Iterable[UserBinding] = (),
    ) -> tuple[CommandConflict, ...]:
        overrides = {item.command_id: item.bindings for item in bindings}
        unknown = sorted(set(overrides).difference(self._specs))
        if unknown:
            raise ValueError(f"bindings reference unknown commands: {unknown}")
        indexed: dict[str, list[tuple[str, CommandScope, str]]] = {}
        for spec in self.snapshot():
            effective = overrides.get(spec.command_id, spec.default_bindings)
            for display_binding in effective:
                normalised = _normalise_binding(display_binding)
                if normalised:
                    indexed.setdefault(normalised, []).append(
                        (spec.command_id, spec.scope, display_binding)
                    )
        conflicts: list[CommandConflict] = []
        for entries in indexed.values():
            for index, first in enumerate(entries):
                for second in entries[index + 1 :]:
                    if first[1].overlaps(second[1]):
                        conflicts.append(
                            CommandConflict(
                                binding=first[2],
                                first_command_id=first[0],
                                second_command_id=second[0],
                                reason="binding overlaps in an active command scope",
                            )
                        )
        return tuple(conflicts)


__all__ = [
    "CommandAvailability",
    "CommandConflict",
    "CommandRegistry",
    "CommandSafety",
    "CommandScope",
    "CommandSpec",
    "RemapPolicy",
    "TextFocusPolicy",
    "UserBinding",
]
