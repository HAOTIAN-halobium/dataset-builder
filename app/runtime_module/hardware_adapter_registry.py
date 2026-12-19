"""Declarative, COMPONENT-free adapter discovery with lazy construction.

Discovery reads JSON declarations only.  Vendor modules are imported only when
an operator has selected one adapter and asks the factory to construct it.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

from contracts_module.hardware_backend_contract import DeviceClass

DECLARATION_SCHEMA = "dataset-builder-hardware-adapter-v1"
EXTERNAL_PATH_ENV = "DB_EXTENSION_PATHS"
TRUSTED_PATH_ENV = "DB_TRUSTED_EXTENSIONS"
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BUILTIN_DECLARATIONS = _PROJECT_ROOT / "config" / "hardware_adapter_manifests.json"
_DEMO_FACTORIES = {
    "synthetic": ("create_synthetic", DeviceClass.CAMERA),
    "simulated_pressure": ("create_simulated_pressure", DeviceClass.PRESSURE_CONTROLLER),
}


def demo_mode() -> bool:
    return os.environ.get("DB_DEMO") == "1"


class AdapterRegistryError(RuntimeError):
    """A declaration or selected adapter could not be used safely."""


@dataclass(frozen=True, slots=True)
class AdapterDeclaration:
    adapter_id: str
    adapter_version: str
    device_class: DeviceClass
    display_name: str
    aliases: tuple[str, ...]
    component_path_kind: str
    component_config_key: str
    required_names: tuple[str, ...]
    path_hint: str
    factory_module: str
    factory_callable: str
    declaration_path: Path
    factory_file: Path | None = None
    capability_evidence: Mapping[str, Any] | None = None
    source_references: tuple[str, ...] = ()
    factory_config_keys: Mapping[str, str] | None = None
    factory_config_defaults: Mapping[str, Any] | None = None
    declaration_digest: str = ""

    @property
    def builtin(self) -> bool:
        return self.declaration_path == _BUILTIN_DECLARATIONS

    def all_ids(self) -> tuple[str, ...]:
        return (self.adapter_id, *self.aliases)


@dataclass(frozen=True, slots=True)
class AdapterDiscoveryIssue:
    declaration_path: str
    message: str


@dataclass(frozen=True, slots=True)
class AdapterDiscoveryResult:
    declarations: tuple[AdapterDeclaration, ...]
    issues: tuple[AdapterDiscoveryIssue, ...]

    def by_id(self, adapter_id: str) -> AdapterDeclaration:
        needle = _normalize_id(adapter_id)
        matches = [
            declaration
            for declaration in self.declarations
            if needle in {_normalize_id(item) for item in declaration.all_ids()}
        ]
        if not matches:
            raise KeyError(f"unknown hardware adapter: {adapter_id}")
        if len(matches) != 1:
            raise AdapterRegistryError(f"ambiguous hardware adapter: {adapter_id}")
        return matches[0]


def _normalize_id(value: object) -> str:
    return str(value or "").strip().lower()


def _require_text(item: Mapping[str, Any], key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _parse_declaration(item: Mapping[str, Any], source: Path, digest: str = "") -> AdapterDeclaration:
    if item.get("schema_version") != DECLARATION_SCHEMA:
        raise ValueError(f"unsupported schema_version: {item.get('schema_version')!r}")
    adapter_id = _normalize_id(_require_text(item, "adapter_id"))
    adapter_version = str(item.get("adapter_version") or "unknown").strip()
    device_class = DeviceClass(_require_text(item, "device_class"))
    display_name = _require_text(item, "display_name")
    raw_aliases = item.get("aliases", ())
    if not isinstance(raw_aliases, (list, tuple)):
        raise TypeError("aliases must be an array")
    if not all(isinstance(value, str) for value in raw_aliases):
        raise TypeError("aliases must be strings")
    aliases = tuple(_normalize_id(value) for value in raw_aliases)
    if any(not re.fullmatch(r"[\w-][\w.-]*", name) for name in (adapter_id, *aliases)):
        raise ValueError("invalid adapter id or alias for per-device settings")
    if any(not value for value in aliases) or len(set(aliases)) != len(aliases):
        raise ValueError("aliases must be unique non-empty strings")
    if adapter_id in aliases:
        raise ValueError("aliases must not repeat adapter_id")

    install = item.get("installation")
    if not isinstance(install, Mapping):
        raise TypeError("installation must be an object")
    component_path_kind = _require_text(install, "component_path_kind")
    if component_path_kind not in {"none", "file", "directory"}:
        raise ValueError("component_path_kind must be none, file or directory")
    raw_required_names = install.get("required_names", ())
    if not isinstance(raw_required_names, (list, tuple)):
        raise TypeError("required_names must be an array")
    if any(not isinstance(name, str) or not name.strip() or Path(name).anchor
           or ".." in Path(name).parts for name in raw_required_names):
        raise ValueError("required_names must be relative installation paths")
    required_names = tuple(raw_required_names)

    factory = item.get("factory")
    if not isinstance(factory, Mapping):
        raise TypeError("factory must be an object")
    factory_callable = _require_text(factory, "callable")
    factory_module = str(factory.get("module") or "").strip()
    raw_file = str(factory.get("file") or "").strip()
    if bool(factory_module) == bool(raw_file):
        raise ValueError("factory must name exactly one of module or file")
    raw_config_keys = factory.get("config_keys", {})
    if not isinstance(raw_config_keys, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in raw_config_keys.items()
    ):
        raise TypeError("factory.config_keys must map argument names to Config fields")
    raw_config_defaults = factory.get("config_defaults", {})
    if not isinstance(raw_config_defaults, Mapping):
        raise TypeError("factory.config_defaults must be an object")
    if not set(raw_config_defaults).issubset(raw_config_keys):
        raise ValueError("factory.config_defaults keys must also appear in config_keys")
    factory_file = None
    if raw_file:
        if Path(raw_file).anchor or Path(raw_file).suffix.lower() != ".py":
            raise ValueError("external factory must name a relative Python file")
        factory_file = (source.parent / raw_file).resolve()
        if source.parent.resolve() not in factory_file.parents:
            raise ValueError("external factory file must stay below its declaration directory")

    capability_evidence = item.get("capability_evidence")
    if capability_evidence is not None and not isinstance(capability_evidence, Mapping):
        raise ValueError("capability_evidence must be an object")
    raw_references = item.get("source_references", ())
    if not isinstance(raw_references, (list, tuple)):
        raise TypeError("source_references must be an array")
    references = tuple(str(value) for value in raw_references)
    return AdapterDeclaration(
        adapter_id=adapter_id,
        adapter_version=adapter_version,
        device_class=device_class,
        display_name=display_name,
        aliases=aliases,
        component_path_kind=component_path_kind,
        component_config_key=str(install.get("config_key") or "").strip(),
        required_names=required_names,
        path_hint=str(install.get("path_hint") or ""),
        factory_module=factory_module,
        factory_callable=factory_callable,
        declaration_path=source,
        factory_file=factory_file,
        capability_evidence=(dict(capability_evidence) if capability_evidence else None),
        source_references=references,
        factory_config_keys=dict(raw_config_keys),
        factory_config_defaults=dict(raw_config_defaults),
        declaration_digest=digest,
    )


def trusted_hardware_roots() -> tuple[Path, ...]:
    """The discovery list alone never grants permission to execute code."""
    if demo_mode():
        return ()
    roots = []
    for value in os.environ.get(TRUSTED_PATH_ENV, "").split(os.pathsep):
        if not value.strip():
            continue
        try:
            path = Path(value.strip()).expanduser()
            if path.is_absolute() and path.is_dir():
                roots.append(path.resolve(strict=True))
        except (OSError, RuntimeError, ValueError):
            continue
    return tuple(dict.fromkeys(roots))


def adapter_unavailable_reason(declaration: AdapterDeclaration) -> str:
    """Check permission and source location again before import, including in a child."""
    if demo_mode() and not _allowed_in_demo(declaration):
        return "Demo mode allows only the built-in synthetic camera and simulated pressure."
    if declaration.builtin:
        return ""
    source = declaration.declaration_path
    factory = declaration.factory_file
    if not factory:
        return "External adapters must use a local factory.file, not a module search."
    try:
        if not any(source.is_relative_to(root) for root in trusted_hardware_roots()):
            return f"Unapproved adapter. Review its folder before adding it to {TRUSTED_PATH_ENV}."
        if not source.is_file() or source.resolve() != source:
            return "Adapter declaration moved. Restore it and restart."
        if (not factory.is_file() or factory.resolve() != factory
                or not factory.is_relative_to(source.parent)):
            return f"Missing or redirected adapter factory: {factory}. Restore it and restart."
    except (OSError, RuntimeError, ValueError) as exc:
        return f"Cannot check adapter files: {exc}"
    return ""


def _allowed_in_demo(item: AdapterDeclaration) -> bool:
    return (
        item.builtin and item.factory_module in ("runtime_module.simulation")
        and _DEMO_FACTORIES.get(item.adapter_id) == (item.factory_callable, item.device_class)
        and item.component_path_kind == "none"
    )


def _declaration_paths(roots: tuple[str, ...], issues: list[AdapterDiscoveryIssue]):
    yield _BUILTIN_DECLARATIONS
    seen = {_BUILTIN_DECLARATIONS}
    for value in roots:
        try:
            root = Path(value).expanduser().resolve()
            if root.is_file():
                candidates = (root,)
            elif root.is_dir():
                candidates = sorted(root.rglob("hardware_adapter.json"))
            else:
                issues.append(AdapterDiscoveryIssue(value, "declaration path is unavailable"))
                continue
        except (OSError, RuntimeError, ValueError) as exc:
            issues.append(AdapterDiscoveryIssue(value, str(exc)))
            continue
        for candidate in candidates:
            try:
                path = candidate.resolve(strict=True)
                if not path.is_relative_to(root):
                    raise ValueError("declaration points outside its discovery root")
                if path not in seen:
                    seen.add(path)
                    yield path
            except (OSError, RuntimeError, ValueError) as exc:
                issues.append(AdapterDiscoveryIssue(str(candidate), str(exc)))


@lru_cache(maxsize=8)
def _discover(builtin_path: Path, roots: tuple[str, ...], demo: bool) -> AdapterDiscoveryResult:
    declarations: list[AdapterDeclaration] = []
    issues: list[AdapterDiscoveryIssue] = []
    reserved: set[str] = set(_DEMO_FACTORIES)
    occupied: set[str] = set()
    collisions: set[str] = set()
    for path in _declaration_paths(roots, issues):
        try:
            contents = path.read_bytes()
            raw = json.loads(contents.decode("utf-8-sig"))
            digest = hashlib.sha256(contents).hexdigest() if path != builtin_path else ""
            items = raw["adapters"] if isinstance(raw, Mapping) and "adapters" in raw else [raw]
            if not isinstance(items, list):
                raise ValueError("adapters must be an array")
        except (OSError, ValueError, RecursionError) as exc:
            issues.append(AdapterDiscoveryIssue(str(path), str(exc)))
            continue
        for index, item in enumerate(items, 1):
            try:
                if not isinstance(item, Mapping):
                    raise ValueError("declaration must be an object")
                if path == builtin_path:
                    # A malformed built-in must never release its name to a plug-in.
                    reserved.add(_normalize_id(item.get("adapter_id")))
                    if isinstance(item.get("aliases"), list):
                        reserved.update(_normalize_id(key) for key in item["aliases"])
                declaration = _parse_declaration(item, path, digest)
                if demo and not _allowed_in_demo(declaration):
                    continue
                ids = set(declaration.all_ids())
                if path != builtin_path and ids & reserved:
                    raise ValueError(f"duplicate adapter id or alias: {sorted(ids & reserved)}")
                duplicate = occupied & ids
                occupied.update(ids)
                if duplicate:
                    # Neither of two colliding external factories wins by scan order.
                    collisions.update(duplicate)
                    raise ValueError(f"duplicate adapter id or alias: {sorted(duplicate)}")
                declarations.append(declaration)
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                issues.append(AdapterDiscoveryIssue(str(path), f"entry {index}: {exc}"))
    valid = []
    for declaration in declarations:
        if collisions.intersection(declaration.all_ids()):
            issues.append(AdapterDiscoveryIssue(
                str(declaration.declaration_path), f"ambiguous adapter: {declaration.adapter_id}",
            ))
        else:
            valid.append(declaration)
    return AdapterDiscoveryResult(tuple(valid), tuple(issues))


def discover_adapter_declarations(
    *, extra_roots: Iterable[str | Path] = (), refresh: bool = False,
) -> AdapterDiscoveryResult:
    """Read only JSON. Reuse one snapshot across both Prepare rows and all lookups."""
    demo = demo_mode()
    roots = () if demo else tuple(dict.fromkeys(
        str(value).strip() for value in (
            *extra_roots, *os.environ.get(EXTERNAL_PATH_ENV, "").split(os.pathsep)
        ) if str(value).strip()
    ))
    if refresh:
        _discover.cache_clear()
    return _discover(_BUILTIN_DECLARATIONS, roots, demo)


def resolve_adapter_declaration(
    adapter_id: str, *, extra_roots: Iterable[str | Path] = ()
) -> AdapterDeclaration:
    return discover_adapter_declarations(extra_roots=extra_roots).by_id(adapter_id)


def external_adapter_identity(declaration: AdapterDeclaration) -> str:
    """Pin the reviewed location and entry files across Validate and child creation."""
    problem = adapter_unavailable_reason(declaration)
    if problem:
        raise ValueError(problem)
    path = declaration.factory_file
    if path is None:
        return ""
    digest = hashlib.sha256(declaration.declaration_path.read_bytes()).hexdigest()
    if digest != declaration.declaration_digest:
        raise ValueError("Adapter declaration changed. Restart and validate again.")
    identity = hashlib.sha256(str(declaration.declaration_path).encode())
    identity.update(digest.encode())
    identity.update(hashlib.sha256(path.read_bytes()).digest())
    mapping = path.with_name("mapping.json")
    if mapping.is_file():
        if mapping.resolve() != mapping:
            raise ValueError("Redirected adapter mapping. Check the reviewed folder.")
        identity.update(hashlib.sha256(mapping.read_bytes()).digest())
    return identity.hexdigest()


def _load_python_file(path: Path) -> ModuleType:
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
    module_name = f"_dataset_builder_external_adapter_{digest}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise AdapterRegistryError(f"cannot create module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_adapter_factory(
    adapter_id: str, *, extra_roots: Iterable[str | Path] = ()
) -> Callable[..., Any]:
    declaration = resolve_adapter_declaration(adapter_id, extra_roots=extra_roots)
    try:
        external_adapter_identity(declaration)
        module = (
            _load_python_file(declaration.factory_file)
            if declaration.factory_file is not None
            else importlib.import_module(declaration.factory_module)
        )
    except Exception as exc:
        raise AdapterRegistryError(
            f"adapter {declaration.adapter_id} import failed: {exc}"
        ) from exc
    factory = getattr(module, declaration.factory_callable, None)
    if not callable(factory):
        raise AdapterRegistryError(
            f"adapter {declaration.adapter_id} factory is missing or not callable: "
            f"{declaration.factory_callable}"
        )
    return factory


def construct_adapter(
    adapter_id: str,
    *,
    extra_roots: Iterable[str | Path] = (),
    **kwargs: Any,
) -> Any:
    factory = resolve_adapter_factory(adapter_id, extra_roots=extra_roots)
    try:
        inspect.signature(factory).bind(**kwargs)
    except (TypeError, ValueError) as exc:
        raise AdapterRegistryError(
            f"adapter {adapter_id} factory arguments are incompatible"
        ) from exc
    return factory(**kwargs)


def adapter_factory_kwargs(
    adapter_id: str,
    config: Any,
    *,
    confirmed_component_path: str | None = None,
) -> dict[str, Any]:
    """Return only values declared by the selected adapter.

    A Prepare-confirmed COMPONENT path takes precedence over legacy Config storage and
    is forwarded only when the declaration explicitly names its factory key.
    """

    declaration = resolve_adapter_declaration(adapter_id)
    kwargs: dict[str, Any] = {}
    for argument, config_key in dict(declaration.factory_config_keys or {}).items():
        if hasattr(config, config_key):
            kwargs[str(argument)] = getattr(config, config_key)
        elif argument in dict(declaration.factory_config_defaults or {}):
            kwargs[str(argument)] = dict(
                declaration.factory_config_defaults or {}
            )[argument]
        else:
            raise AdapterRegistryError(
                f"adapter {declaration.adapter_id} requires missing Config field "
                f"{config_key}"
            )
    if declaration.component_config_key:
        if confirmed_component_path is not None:
            kwargs[declaration.component_config_key] = str(confirmed_component_path)
        elif hasattr(config, declaration.component_config_key):
            kwargs[declaration.component_config_key] = getattr(
                config, declaration.component_config_key
            )
    return kwargs


__all__ = [
    "DECLARATION_SCHEMA",
    "EXTERNAL_PATH_ENV",
    "TRUSTED_PATH_ENV",
    "AdapterDeclaration",
    "AdapterDiscoveryIssue",
    "AdapterDiscoveryResult",
    "AdapterRegistryError",
    "adapter_factory_kwargs",
    "adapter_unavailable_reason",
    "construct_adapter",
    "demo_mode",
    "discover_adapter_declarations",
    "external_adapter_identity",

    "resolve_adapter_declaration",
    "resolve_adapter_factory",
    "trusted_hardware_roots",
]
