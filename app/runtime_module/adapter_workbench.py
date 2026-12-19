"""Deterministic, import-free-first hardware adapter onboarding workbench."""

from __future__ import annotations

import ast
import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts_module.hardware_backend_contract import (
    BufferOwnership,
    DeviceClass,
    FrameDeliveryMode,
)
from runtime_module.hardware_adapter_registry import DECLARATION_SCHEMA

WORKBENCH_SCHEMA = "dataset-builder-adapter-workbench-v1"
MAPPING_SCHEMA = "dataset-builder-adapter-mapping-v1"
RESULT_SCHEMA = "dataset-builder-adapter-workbench-result-v1"
_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_UNTRUSTED = ("ignore previous", "system prompt", "run this command", "disable safety")


class WorkbenchError(RuntimeError):
    """A deterministic workbench request failed closed."""


@dataclass(frozen=True, slots=True)
class MappingValidation:
    valid: bool
    errors: tuple[str, ...]
    unknowns: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"valid": self.valid, "errors": list(self.errors), "unknowns": list(self.unknowns)}


def read_json(path: str | Path) -> dict[str, Any]:
    raw = json.loads(Path(path).resolve().read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise WorkbenchError("JSON root must be an object")
    return raw


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def safe_child(root: Path, relative: str | Path) -> Path:
    if root.is_symlink():
        raise WorkbenchError("workspace root must not be a symlink")
    target = (root / relative).resolve()
    resolved = root.resolve()
    if target != resolved and resolved not in target.parents:
        raise WorkbenchError(f"path escapes workspace: {relative}")
    if target.exists() and target.is_symlink():
        raise WorkbenchError(f"symlink targets are not accepted: {target}")
    return target


def initialize_workspace(
    workspace: str | Path,
    *,
    adapter_id: str,
    device_class: str,
    source_root: str | Path,
    source_reference: str,
    license_status: str,
) -> dict[str, Any]:
    root = Path(workspace).resolve()
    if root.exists() and any(root.iterdir()):
        raise WorkbenchError("workspace must be new or empty")
    if not _ID_RE.fullmatch(adapter_id):
        raise WorkbenchError("adapter_id must be lower_snake_case")
    device = DeviceClass(device_class)
    if device not in {DeviceClass.CAMERA, DeviceClass.PRESSURE_CONTROLLER}:
        raise WorkbenchError("prototype supports camera or pressure_controller")
    source = Path(source_root).resolve()
    if not source.is_dir():
        raise WorkbenchError("source_root must be an existing directory")
    product = Path(__file__).resolve().parents[2]
    if root == product or product in root.parents:
        raise WorkbenchError("candidate workspace must be outside the product directory")
    if root == source or source in root.parents or root in source.parents:
        raise WorkbenchError("source and candidate workspace must be separate")
    root.mkdir(parents=True, exist_ok=True)
    project = {
        "schema_version": WORKBENCH_SCHEMA,
        "adapter_id": adapter_id,
        "device_class": device.value,
        "source_root": str(source),
        "source_reference": source_reference or "unknown",
        "license_status": license_status or "unknown",
        "created_at_local": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    write_json(root / "workbench.json", project)
    write_json(root / "evidence_ledger.json", {"schema_version": "adapter-evidence-ledger-v1", "events": []})
    return project


def inspect_python_sources(workspace: str | Path) -> dict[str, Any]:
    root = Path(workspace).resolve()
    project = read_json(safe_child(root, "workbench.json"))
    source = Path(project["source_root"]).resolve()
    files: list[dict[str, Any]] = []
    suspicious: list[dict[str, str]] = []
    for path in sorted(source.rglob("*.py")):
        if path.is_symlink() or source not in path.resolve().parents:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text, filename=str(path))
            error = None
            functions = sorted({node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))})
            classes = sorted({node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)})
            definitions: list[dict[str, Any]] = []
            def visit(body: list[ast.stmt], prefix: str = "") -> None:
                for node in body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        definitions.append({"symbol": prefix + node.name,
                            "signature": ast.unparse(node.args), "line": node.lineno})
                    elif isinstance(node, ast.ClassDef):
                        visit(node.body, prefix + node.name + ".")
            visit(tree.body)
        except SyntaxError as exc:
            functions, classes, error = [], [], f"{exc.msg} at line {exc.lineno}"
            definitions = []
        relative = path.relative_to(source).as_posix()
        files.append({"path": relative, "functions": functions, "classes": classes,
                      "definitions": definitions, "parse_error": error})
        lowered = text.lower()
        suspicious.extend({"path": relative, "pattern": item} for item in _UNTRUSTED if item in lowered)
    result = {
        "schema_version": "adapter-static-inventory-v1",
        "inspection_mode": "ast_only_no_import",
        "source_root": str(source),
        "files": files,
        "binding_status": "python_sources_found" if files else "blocked_no_python_binding_sources",
        "untrusted_document_hits": suspicious,
    }
    write_json(safe_child(root, "inventory.json"), result)
    return result


def mapping_draft(project: Mapping[str, Any]) -> dict[str, Any]:
    """An intentionally incomplete draft; symbol spelling proves no semantics."""
    camera = project["device_class"] == "camera"
    draft: dict[str, Any] = {
        "schema_version": MAPPING_SCHEMA, "adapter_id": project["adapter_id"],
        "device_class": project["device_class"], "component_module": "",
        "component_version": "", "source_reference": project["source_reference"],
        "installation": {"component_path_kind": "directory", "required_names": []},
        "symbols": {key: "" for key in (("open", "start", "read", "close") if camera
                    else ("open", "set_pressure", "get_pressure", "close"))},
        "evidence": {"level": "static_observed", "reference": ""},
        "semantic_references": {key: "" for key in (
            ("data_format", "buffer_ownership", "lifecycle") if camera else
            ("units", "channel_indices", "return_codes", "stop_release"))},
    }
    if camera:
        draft.update(width=None, height=None, buffer_ownership="unknown",
                     delivery_mode="unknown", drop_semantics="unknown")
    else:
        draft.update(channels=[], setpoint_ack="", watchdog="unknown")
    return draft


def validate_reviewed_mapping(mapping: Mapping[str, Any]) -> MappingValidation:
    """GUI generation gate, in addition to the backward-compatible CLI contract."""
    base = validate_mapping(mapping)
    if "profile_id" in mapping:
        return base
    errors = list(base.errors)
    for key in ("component_version", "source_reference"):
        if str(mapping.get(key) or "").strip().lower() in {"", "unknown"}:
            errors.append(f"{key} needs a source-backed value")
    refs = mapping.get("semantic_references")
    required = ("data_format", "buffer_ownership", "lifecycle") if mapping.get("device_class") == "camera" else ("units", "channel_indices", "return_codes", "stop_release")
    for key in required:
        if not isinstance(refs, Mapping) or not str(refs.get(key) or "").strip():
            errors.append(f"semantic_references.{key} needs a document/source location")
    if mapping.get("source_review_required"):
        from runtime_module.adapter_source_inspection import resolve_python_binding
        if not str(mapping.get("component_source_root") or "").strip():
            errors.append("component_source_root must identify the inspected source folder")
        else:
            try:
                resolve_python_binding(str(mapping["component_source_root"]), str(mapping.get("component_module") or ""))
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    return MappingValidation(not errors, tuple(errors), base.unknowns)


def mapping_questions(device_class: str) -> list[dict[str, Any]]:
    keys = ["component_module", "installation", "symbols.open", "symbols.close"]
    if DeviceClass(device_class) == DeviceClass.CAMERA:
        keys += ["symbols.start", "symbols.read", "buffer_ownership", "drop_semantics"]
    else:
        keys += ["symbols.set_pressure", "channels", "setpoint_ack", "watchdog"]
    optional = {"drop_semantics", "watchdog"}
    return [{"key": key, "required": key not in optional, "must_not_guess": True} for key in keys]


def validate_mapping(mapping: Mapping[str, Any]) -> MappingValidation:
    errors: list[str] = []
    unknowns: list[str] = []
    if mapping.get("schema_version") != MAPPING_SCHEMA:
        errors.append(f"schema_version must be {MAPPING_SCHEMA}")
    if not _ID_RE.fullmatch(str(mapping.get("adapter_id") or "")):
        errors.append("adapter_id must be lower_snake_case")
    if "profile_id" in mapping:
        from runtime_module.adapter_workbench_profiles import validate_profile
        errors.extend(validate_profile(mapping))
        return MappingValidation(not errors, tuple(errors),
            ("physical_channels_and_ranges", "native_library_version", "hardware_validation"))
    try:
        device = DeviceClass(str(mapping.get("device_class")))
    except ValueError:
        device = DeviceClass.UNKNOWN
        errors.append("invalid device_class")
    if device not in {DeviceClass.CAMERA, DeviceClass.PRESSURE_CONTROLLER}:
        errors.append("prototype supports camera or pressure_controller")
    if not _MODULE_RE.fullmatch(str(mapping.get("component_module") or "")):
        errors.append("component_module must be a dotted Python identifier")
    symbols = mapping.get("symbols")
    if not isinstance(symbols, Mapping):
        symbols = {}
        errors.append("symbols must be an object")
    required = ("open", "start", "read", "close") if device == DeviceClass.CAMERA else ("open", "set_pressure", "close")
    for key in required:
        if not _MODULE_RE.fullmatch(str(symbols.get(key) or "")):
            errors.append(f"symbols.{key} is required")
    install = mapping.get("installation")
    if not isinstance(install, Mapping) or install.get("component_path_kind") not in {"none", "file", "directory"}:
        errors.append("installation must declare component_path_kind")
    elif not isinstance(install.get("required_names", []), list):
        errors.append("installation.required_names must be an array")
    evidence = mapping.get("evidence")
    if not isinstance(evidence, Mapping) or evidence.get("level") not in {"declared", "static_observed", "contract_tested", "hil_confirmed"}:
        errors.append("evidence.level is invalid")
    if not isinstance(evidence, Mapping) or not str(evidence.get("reference") or "").strip():
        errors.append("evidence.reference is required")
    for key, symbol in symbols.items():
        if symbol and not _MODULE_RE.fullmatch(str(symbol)):
            errors.append(f"symbols.{key} must be a dotted Python identifier")
    if device == DeviceClass.CAMERA:
        try:
            ownership = BufferOwnership(str(mapping.get("buffer_ownership")))
            FrameDeliveryMode(str(mapping.get("delivery_mode")))
        except ValueError:
            ownership = None
            errors.append("camera ownership/delivery enums are invalid")
        if (
            ownership == BufferOwnership.BORROWED_REQUIRES_RELEASE
            and not _MODULE_RE.fullmatch(str(symbols.get("release") or ""))
        ):
            errors.append(
                "symbols.release is required for borrowed_requires_release ownership"
            )
        if mapping.get("drop_semantics") in {None, "", "unknown"}:
            unknowns.append("drop_semantics")
        for key in ("width", "height"):
            value = mapping.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                errors.append(f"{key} must be a positive integer")
    elif device == DeviceClass.PRESSURE_CONTROLLER:
        channels = mapping.get("channels")
        if not isinstance(channels, list) or not 1 <= len(channels) <= 4:
            errors.append("channels must contain 1-4 entries")
        else:
            indices: set[int] = set()
            for offset, item in enumerate(channels):
                if not isinstance(item, Mapping):
                    errors.append(f"channels[{offset}] must be an object")
                    continue
                index = item.get("physical_index")
                if not isinstance(index, int) or isinstance(index, bool) or index < 0 or index in indices:
                    errors.append(f"channels[{offset}].physical_index must be unique")
                else:
                    indices.add(index)
                if not str(item.get("unit") or ""):
                    errors.append(f"channels[{offset}].unit is required")
                low, high = item.get("minimum"), item.get("maximum")
                if not isinstance(low, (int, float)) or isinstance(low, bool) or not isinstance(high, (int, float)) or isinstance(high, bool) or not math.isfinite(low) or not math.isfinite(high) or low > high:
                    errors.append(f"channels[{offset}] needs valid numeric bounds")
                if not str(item.get("evidence_reference") or ""):
                    errors.append(f"channels[{offset}].evidence_reference is required")
        if mapping.get("setpoint_ack") not in {"return_code_zero", "truthy", "none_is_success"}:
            errors.append("setpoint_ack must be explicitly mapped")
        if not symbols.get("get_pressure"):
            unknowns.append("actual_pressure_readback")
        if mapping.get("watchdog") in {None, "", "unknown"}:
            unknowns.append("hardware_watchdog")
    calls = mapping.get("calls")
    if "calls" in mapping:
        if device != DeviceClass.PRESSURE_CONTROLLER or not isinstance(calls, Mapping):
            errors.append("calls recipes are supported only for pressure controllers")
        else:
            for operation in ("open", "set_pressure", "close", "get_pressure"):
                if not symbols.get(operation):
                    continue
                recipe = calls.get(operation)
                if not isinstance(recipe, Mapping):
                    errors.append(f"calls.{operation} is required")
                    continue
                allowed = {"channel", "value", "unit", "handle"} if operation == "set_pressure" else ({"channel", "unit", "handle"} if operation == "get_pressure" else ({"handle"} if operation == "close" else set()))
                args = recipe.get("args")
                if not isinstance(args, list) or any(not isinstance(a, str) or a not in allowed for a in args):
                    errors.append(f"calls.{operation}.args contains unavailable tokens")
                kwargs = recipe.get("kwargs", {})
                if not isinstance(kwargs, Mapping) or any(not isinstance(k, str) or not k.isidentifier() or not isinstance(v, (str, int, float, bool, type(None))) for k, v in kwargs.items()):
                    errors.append(f"calls.{operation}.kwargs must contain literal scalar values")
                policies = {"status_zero", "value"} if operation == "open" else ({"status_value", "value"} if operation == "get_pressure" else {"status_zero", "truthy", "none_is_success"})
                if recipe.get("result") not in policies:
                    errors.append(f"calls.{operation}.result is not supported")
                if not str(recipe.get("reference") or "").strip():
                    errors.append(f"calls.{operation}.reference is required")
    return MappingValidation(not errors, tuple(errors), tuple(sorted(set(unknowns))))


def _capability_evidence(mapping: Mapping[str, Any], unknowns: tuple[str, ...]) -> dict[str, Any]:
    if "profile_id" in mapping:
        return {"origin": "offline_snapshot", "observed_at_utc": None,
                "evidence_reference": mapping["source_reference"], "device_descriptor": None,
                "pump_channels": [], "unknowns": list(unknowns),
                "status": "reviewed_integration_candidate_not_connected"}
    from runtime_module.adapter_workbench_runtime import (
        build_descriptor,
        build_pump_channels,
    )

    return {
        "origin": "offline_snapshot",
        "observed_at_utc": None,
        "evidence_reference": str(mapping["evidence"]["reference"]),
        "device_descriptor": build_descriptor(mapping),
        "pump_channels": build_pump_channels(mapping),
        "unknowns": list(unknowns),
        "status": "candidate_not_hil_confirmed",
    }


def generate_candidate(workspace: str | Path, mapping_path: str | Path) -> dict[str, Any]:
    root = Path(workspace).resolve()
    project = read_json(safe_child(root, "workbench.json"))
    mapping = read_json(mapping_path)
    validation = validate_reviewed_mapping(mapping) if mapping.get("source_review_required") else validate_mapping(mapping)
    if not validation.valid:
        raise WorkbenchError("mapping is invalid: " + "; ".join(validation.errors))
    if mapping["adapter_id"] != project["adapter_id"] or mapping["device_class"] != project["device_class"]:
        raise WorkbenchError("mapping identity does not match workspace")
    output = safe_child(root, Path("generated") / str(mapping["adapter_id"]))
    if output.exists() and any(output.iterdir()):
        raise WorkbenchError("generated candidate already exists")
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "mapping.json", mapping)
    (output / "adapter.py").write_text(
        "from runtime_module.adapter_workbench_runtime import create_generated_adapter\n\n"
        "def create_adapter(**kwargs):\n"
        "    return create_generated_adapter(__file__, **kwargs)\n",
        encoding="utf-8",
    )
    install = dict(mapping["installation"])
    declaration = {
        "schema_version": DECLARATION_SCHEMA,
        "adapter_id": mapping["adapter_id"],
        "adapter_version": mapping.get("adapter_version", "0.1.0"),
        "device_class": mapping["device_class"],
        "display_name": mapping.get("display_name", mapping["adapter_id"]),
        "aliases": [],
        "installation": {
            "component_path_kind": install["component_path_kind"],
            "config_key": str(install.get("config_key") or ""),
            "required_names": list(install.get("required_names", [])),
            "path_hint": str(install.get("path_hint") or ""),
        },
        "factory": {"file": "adapter.py", "callable": "create_adapter"},
        "source_references": [project["source_reference"]],
        "capability_evidence": _capability_evidence(mapping, validation.unknowns),
    }
    write_json(output / "hardware_adapter.json", declaration)
    result = {
        "schema_version": RESULT_SCHEMA,
        "operation": "generate",
        "adapter_id": mapping["adapter_id"],
        "candidate_dir": str(output),
        "validation": validation.to_dict(),
        "promotion_state": "generated_unstaged",
        "hil_required": True,
    }
    write_json(safe_child(root, "generation_result.json"), result)
    return result


def capability_report(candidate_dir: str | Path) -> dict[str, Any]:
    declaration = read_json(Path(candidate_dir).resolve() / "hardware_adapter.json")
    evidence = dict(declaration.get("capability_evidence") or {})
    return {
        "schema_version": RESULT_SCHEMA,
        "operation": "capability-report",
        "adapter_id": declaration.get("adapter_id"),
        "device_descriptor": evidence.get("device_descriptor"),
        "pump_channels": evidence.get("pump_channels", []),
        "unknowns": evidence.get("unknowns", []),
        "claim_boundary": "offline candidate; hardware capability requires HIL",
    }


def check_candidate_files(candidate_dir: str | Path, *, persist: bool = True) -> dict[str, Any]:
    """Check generated artifacts without executing candidate code or its COMPONENT."""
    from runtime_module.hardware_adapter_registry import discover_adapter_declarations
    root = Path(candidate_dir).resolve()
    errors: list[str] = []
    try:
        ast.parse((root / "adapter.py").read_text(encoding="utf-8"))
        mapping = read_json(root / "mapping.json")
        result = validate_reviewed_mapping(mapping) if mapping.get("source_review_required") else validate_mapping(mapping)
        errors.extend(result.errors)
        discovery = discover_adapter_declarations(extra_roots=(root,))
        errors.extend(item.message for item in discovery.issues)
        local = [d for d in discovery.declarations if d.declaration_path.parent == root]
        if len(local) != 1:
            errors.append("Exactly one candidate declaration is required")
    except (OSError, ValueError, TypeError, AttributeError, SyntaxError, WorkbenchError) as exc:
        errors.append(str(exc))
    result = {"valid": not errors, "errors": errors, "component_loaded": False,
              "hardware_tested": False, "check_type": "files_and_declaration_only"}
    if persist:
        write_json(root / "file_check_result.json", result)
    return result


def contract_test_candidate(
    candidate_dir: str | Path,
    *,
    factory_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from contracts_module.hardware_backend_contract import (
        validate_camera_backend_contract,
        validate_pump_backend_contract,
    )
    from runtime_module.hardware_adapter_registry import (
        construct_adapter,
        discover_adapter_declarations,
    )

    root = Path(candidate_dir).resolve()
    discovery = discover_adapter_declarations(extra_roots=(root,))
    local = [item for item in discovery.declarations if item.declaration_path.parent == root]
    if discovery.issues or len(local) != 1:
        messages = "; ".join(item.message for item in discovery.issues)
        raise WorkbenchError(messages or "candidate declaration was not uniquely discovered")
    declaration = local[0]
    adapter = construct_adapter(
        declaration.adapter_id,
        extra_roots=(root,),
        **dict(factory_kwargs or {}),
    )
    try:
        if declaration.device_class == DeviceClass.CAMERA:
            descriptor = validate_camera_backend_contract(adapter)
        else:
            descriptor, _, _ = validate_pump_backend_contract(adapter)
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()
    result = {
        "schema_version": RESULT_SCHEMA,
        "operation": "contract-test",
        "adapter_id": declaration.adapter_id,
        "contract_valid": True,
        "backend_id": descriptor.backend_id,
        "evidence_level": "contract_tested",
        "hil_confirmed": False,
    }
    write_json(root / "contract_test_result.json", result)
    return result


def prepare_hil(candidate_dir: str | Path) -> dict[str, Any]:
    report = capability_report(candidate_dir)
    return {
        "schema_version": RESULT_SCHEMA,
        "operation": "prepare-hil",
        "adapter_id": report["adapter_id"],
        "steps": [
            "confirm device and runtime identity",
            "validate installation path without Prepare import",
            "construct only selected adapter",
            "retain native return and readback evidence",
            "perform bounded operator-approved device exercise",
            "release resources and confirm recovery",
        ],
        "unknowns_requiring_resolution": report["unknowns"],
        "automatic_hil_authorized": False,
    }


def change_candidate_state(workspace: str | Path, candidate_dir: str | Path, action: str) -> dict[str, Any]:
    if action not in {"stage", "withdraw", "restore"}:
        raise WorkbenchError("invalid candidate state action")
    root = Path(workspace).resolve()
    candidate = Path(candidate_dir).resolve()
    if not (candidate / "hardware_adapter.json").is_file():
        raise WorkbenchError("candidate declaration is unavailable")
    ledger = read_json(safe_child(root, "evidence_ledger.json"))
    events = list(ledger.get("events") or [])
    event = {"sequence": len(events) + 1, "action": action, "candidate_dir": str(candidate), "at_local": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    events.append(event)
    write_json(safe_child(root, "evidence_ledger.json"), {**ledger, "events": events})
    state = {"schema_version": "adapter-candidate-state-v1", "state": {"stage": "staged", "withdraw": "withdrawn", "restore": "staged"}[action], "event": event, "production_promoted": False}
    write_json(candidate / "candidate_state.json", state)
    return state
