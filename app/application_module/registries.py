"""Pure-data route and typed-service registries for the DatasetBuilder frontend."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Generic, TypeVar, cast

from application_module.route_contract import CANONICAL_ROUTES, ROUTE_LABELS


class ProviderMode(StrEnum):
    """Explicit construction modes; fixture truth never becomes production truth."""

    PRODUCTION = "production"
    REVIEWER = "reviewer"
    FIXTURE = "fixture"


class ProviderState(StrEnum):
    BOUND = "bound"
    READ_ONLY = "read_only"
    SIM = "sim"
    NOT_BOUND = "not_bound"


@dataclass(frozen=True)
class ProviderPort:
    port_id: str
    contract: str
    state: ProviderState
    provider_id: str
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.port_id or not self.contract or not self.provider_id:
            raise ValueError("provider port identity and contract are required")
        if self.state is ProviderState.NOT_BOUND and not self.reason:
            raise ValueError("NOT BOUND provider ports require an explicit reason")


class ProviderCatalog:
    """Truthful port availability; it never substitutes for a concrete service."""

    def __init__(self) -> None:
        self._ports: dict[str, ProviderPort] = {}

    def register(self, port: ProviderPort) -> None:
        if port.port_id in self._ports:
            raise ValueError(f"provider port already registered: {port.port_id}")
        self._ports[port.port_id] = port

    def snapshot(self) -> tuple[ProviderPort, ...]:
        return tuple(self._ports[key] for key in sorted(self._ports))

    def require(self, port_id: str) -> ProviderPort:
        try:
            return self._ports[port_id]
        except KeyError as exc:
            raise LookupError(f"provider port is not declared: {port_id}") from exc

    def replace(self, port: ProviderPort) -> None:
        if port.port_id not in self._ports:
            raise LookupError(f"provider port is not declared: {port.port_id}")
        self._ports[port.port_id] = port


@dataclass(frozen=True)
class RouteDefinition:
    route_id: str
    label: str
    position: int
    provider_mode: ProviderMode
    provider_id: str
    available: bool
    unavailable_reason: str = ""

    def __post_init__(self) -> None:
        if not self.route_id or not self.label or not self.provider_id:
            raise ValueError("route_id, label and provider_id are required")
        if self.position < 0:
            raise ValueError("route position must be non-negative")
        if self.available and self.unavailable_reason:
            raise ValueError("an available route cannot have an unavailable reason")
        if not self.available and not self.unavailable_reason:
            raise ValueError("an unavailable route must state its reason")


class RouteRegistry:
    """Canonical seven-route inventory plus the provider truth for each route."""

    def __init__(self) -> None:
        self._routes: dict[str, RouteDefinition] = {}

    def register(self, definition: RouteDefinition) -> None:
        if definition.route_id in self._routes:
            raise ValueError(f"route already registered: {definition.route_id}")
        if any(item.position == definition.position for item in self._routes.values()):
            raise ValueError(f"route position already registered: {definition.position}")
        self._routes[definition.route_id] = definition

    def snapshot(self) -> tuple[RouteDefinition, ...]:
        return tuple(sorted(self._routes.values(), key=lambda item: item.position))

    def by_id(self) -> MappingProxyType[str, RouteDefinition]:
        return MappingProxyType(dict(self._routes))

    def validate_canonical_order(self) -> None:
        actual = tuple(item.route_id for item in self.snapshot())
        if actual != CANONICAL_ROUTES:
            raise RuntimeError(
                f"route order mismatch: expected {CANONICAL_ROUTES}, got {actual}"
            )

    def replace(self, definition: RouteDefinition) -> None:
        current = self._routes.get(definition.route_id)
        if current is None:
            raise LookupError(f"route is not registered: {definition.route_id}")
        if definition.position != current.position:
            raise ValueError("route replacement cannot change canonical position")
        self._routes[definition.route_id] = definition


ServiceT = TypeVar("ServiceT")


@dataclass(frozen=True)
class ServiceKey(Generic[ServiceT]):
    name: str
    service_type: type[ServiceT]

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("service key name is required")


class ServiceRegistry:
    """Single-owner typed service map; missing services fail closed."""

    def __init__(self) -> None:
        self._services: dict[str, tuple[type[Any], Any]] = {}

    def register(self, key: ServiceKey[ServiceT], service: ServiceT) -> None:
        if key.name in self._services:
            raise ValueError(f"service already registered: {key.name}")
        if not isinstance(service, key.service_type):
            raise TypeError(
                f"service {key.name} must be {key.service_type.__name__}, "
                f"got {type(service).__name__}"
            )
        self._services[key.name] = (key.service_type, service)

    def require(self, key: ServiceKey[ServiceT]) -> ServiceT:
        entry = self._services.get(key.name)
        if entry is None:
            raise LookupError(f"service is not registered: {key.name}")
        registered_type, service = entry
        if registered_type is not key.service_type or not isinstance(
            service, key.service_type
        ):
            raise TypeError(f"service type changed for {key.name}")
        return cast(ServiceT, service)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._services))

    def replace(self, key: ServiceKey[ServiceT], service: ServiceT) -> None:
        if key.name not in self._services:
            self.register(key, service)
            return
        if not isinstance(service, key.service_type):
            raise TypeError(
                f"service {key.name} must be {key.service_type.__name__}, "
                f"got {type(service).__name__}"
            )
        self._services[key.name] = (key.service_type, service)

    def __iter__(self) -> Iterator[str]:
        return iter(self.names())


def build_route_registry(
    mode: ProviderMode,
    *,
    bound_routes: Mapping[str, str] | None = None,
) -> RouteRegistry:
    """Build the complete inventory without constructing any page or service."""

    registry = RouteRegistry()
    explicit = dict(bound_routes or {})
    for position, route_id in enumerate(CANONICAL_ROUTES):
        optional_fixture_route = route_id in {"offline", "diagnostics_maintenance"}
        fixture_bound = mode is ProviderMode.FIXTURE and optional_fixture_route
        built_in = not optional_fixture_route
        explicit_provider = explicit.get(route_id, "").strip()
        available = built_in or fixture_bound or bool(explicit_provider)
        registry.register(
            RouteDefinition(
                route_id=route_id,
                label=ROUTE_LABELS[route_id],
                position=position,
                provider_mode=mode,
                provider_id=(
                    explicit_provider
                    if explicit_provider
                    else "desktop.fixture.sim"
                    if fixture_bound
                    else "desktop.shell.builtin"
                    if built_in
                    else "desktop.unbound"
                ),
                available=available,
                unavailable_reason=(
                    "no admitted production provider is bound"
                    if not available
                    else ""
                ),
            )
        )
    registry.validate_canonical_order()
    return registry


def build_provider_catalog(
    mode: ProviderMode,
    *,
    bound_ports: Mapping[str, ProviderPort] | None = None,
) -> ProviderCatalog:
    """Declare all C-1 ports without manufacturing missing implementations."""

    catalog = ProviderCatalog()
    explicit = dict(bound_ports or {})
    for port_id, contract in (
        ("camera", "admitted camera adapter descriptor and command port"),
        ("pressure", "admitted pressure adapter descriptor and command port"),
    ):
        catalog.register(
            explicit.get(port_id)
            or ProviderPort(
                port_id,
                contract,
                ProviderState.NOT_BOUND,
                "none",
                "no admitted COMPONENT/adapter is bound at device-free construction",
            )
        )
    catalog.register(
        explicit.get("offline")
        or ProviderPort(
            "offline",
            "typed Offline job/controller/worker port",
            ProviderState.SIM if mode is ProviderMode.FIXTURE else ProviderState.NOT_BOUND,
            "offline.injected_fake" if mode is ProviderMode.FIXTURE else "none",
            "" if mode is ProviderMode.FIXTURE else "no admitted production processor/media tuple",
        )
    )
    catalog.register(
        ProviderPort(
            "evidence",
            "read-only EvidenceIndex projection port",
            ProviderState.READ_ONLY,
            "review.evidence_index",
        )
    )
    catalog.register(
        ProviderPort(
            "settings",
            "ordinary QSettings preference port",
            ProviderState.BOUND,
            "qt.qsettings.ini",
        )
    )
    catalog.register(
        ProviderPort(
            "commands",
            "CommandRegistry plus bounded command mailbox",
            ProviderState.SIM if mode is ProviderMode.FIXTURE else ProviderState.BOUND,
            "desktop.command_boundary",
        )
    )
    return catalog


__all__ = [
    "ProviderCatalog",
    "ProviderMode",
    "ProviderPort",
    "ProviderState",
    "RouteDefinition",
    "RouteRegistry",
    "ServiceKey",
    "ServiceRegistry",
    "build_provider_catalog",
    "build_route_registry",
]
