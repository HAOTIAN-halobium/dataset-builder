"""Filesystem-backed loader for explicit vision recipe assets."""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any, Optional

from vision_module.recipes.contract import (
    ResolvedVisionRecipe,
    VisionRecipeError,
    deep_freeze,
    deep_thaw,
)
from vision_module.recipes.offline_replay import RecipeOfflineReplayAdapter


class VisionRecipeLoader:
    def __init__(self, vision_root: Optional[Path] = None):
        self.vision_root = Path(vision_root or Path(__file__).resolve().parents[1])
        self.recipe_root = self.vision_root / "recipes"
        self.cartridge_root = self.vision_root / "cartridges"
        self._aliases: Optional[dict[str, str]] = None
        self._cache: dict[str, ResolvedVisionRecipe] = {}

    def list_aliases(self) -> list[str]:
        return sorted(self._load_aliases())

    def resolve_alias(self, name: str) -> str:
        normalized = str(name or "").strip()
        aliases = self._load_aliases()
        if normalized not in aliases:
            available = ", ".join(sorted(aliases)) or "<none>"
            raise VisionRecipeError(
                f"Unknown vision recipe/plugin alias '{normalized}'. Available: {available}."
            )
        return aliases[normalized]

    def resolve(self, recipe_or_alias: str) -> ResolvedVisionRecipe:
        requested = str(recipe_or_alias or "").strip()
        recipe_id = self._load_aliases().get(requested, requested)
        if recipe_id in self._cache:
            return self._cache[recipe_id]

        recipe_path = self.recipe_root / "catalog" / f"{recipe_id}.json"
        recipe = self._read_json(recipe_path)
        self._require_keys(
            recipe,
            {
                "schema_version",
                "recipe_id",
                "plugin_name",
                "runtime_mode",
                "execution_mode",
                "manifest",
                "parameter_profile",
                "filter_profile",
                "tracking_profile",
            },
            recipe_path,
        )
        if recipe["recipe_id"] != recipe_id:
            raise VisionRecipeError(
                f"Recipe ID mismatch in {recipe_path}: {recipe['recipe_id']!r}."
            )
        runtime_mode = str(recipe["runtime_mode"]).strip().lower()
        if runtime_mode not in {"live", "offline"}:
            raise VisionRecipeError(f"Invalid runtime_mode in {recipe_path}: {runtime_mode}.")
        execution_mode = str(recipe["execution_mode"]).strip().lower()
        if execution_mode not in {"direct", "live_frame_replay", "external_adapter"}:
            raise VisionRecipeError(
                f"Invalid execution_mode in {recipe_path}: {execution_mode}."
            )
        if execution_mode == "live_frame_replay" and runtime_mode != "offline":
            raise VisionRecipeError("live_frame_replay recipes must target offline mode.")

        manifest_path = self._asset_path(recipe["manifest"])
        parameter_path = self._asset_path(recipe["parameter_profile"])
        filter_path = self._asset_path(recipe["filter_profile"])
        tracking_path = self._asset_path(recipe["tracking_profile"])
        try:
            manifest = self._read_json(manifest_path)
        except VisionRecipeError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
            raise VisionRecipeError(
                f"{exc} Install the selected cartridge for {recipe_id} and retry."
            ) from exc
        parameter = self._read_profile(parameter_path, "parameter")
        filter_profile = self._read_profile(filter_path, "filter")
        tracking = self._read_profile(tracking_path, "tracking")
        self._require_keys(
            manifest,
            {"schema_version", "manifest_id", "implementation", "supported_modes"},
            manifest_path,
        )
        if runtime_mode not in set(str(item) for item in manifest["supported_modes"]):
            if execution_mode != "live_frame_replay" or "live" not in manifest["supported_modes"]:
                raise VisionRecipeError(
                    f"Manifest {manifest['manifest_id']} does not support {runtime_mode}."
                )

        canonical_payload = {
            "recipe": recipe,
            "manifest": manifest,
            "parameter": parameter,
            "filter": filter_profile,
            "tracking": tracking,
        }
        canonical = json.dumps(
            canonical_payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        resolved = ResolvedVisionRecipe(
            recipe_id=recipe_id,
            plugin_name=str(recipe["plugin_name"]),
            runtime_mode=runtime_mode,
            execution_mode=execution_mode,
            manifest_id=str(manifest["manifest_id"]),
            unsupported_state_ids=tuple(str(x) for x in manifest.get("unsupported_state_ids", [])),
            implementation=str(manifest["implementation"]),
            parameter_profile_id=str(parameter["profile_id"]),
            filter_profile_id=str(filter_profile["profile_id"]),
            tracking_profile_id=str(tracking["profile_id"]),
            parameter_values=deep_freeze(parameter["values"]),
            filter_values=deep_freeze(filter_profile["values"]),
            tracking_values=deep_freeze(tracking["values"]),
            source_files=tuple(
                str(path.relative_to(self.vision_root)).replace("\\", "/")
                for path in (recipe_path, manifest_path, parameter_path, filter_path, tracking_path)
            ),
            snapshot_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
        self._cache[recipe_id] = resolved
        return resolved

    def create(self, recipe_or_alias: str, config: Optional[dict[str, Any]] = None):
        resolved = self.resolve(recipe_or_alias)
        plugin_class = self._import_implementation(resolved.implementation)
        merged_config = dict(config or {})
        merged_config["resolved_recipe_snapshot"] = resolved.to_dict()
        merged_config["recipe_parameter_values"] = deep_thaw(
            resolved.parameter_values
        )
        merged_config["recipe_filter_values"] = deep_thaw(resolved.filter_values)
        merged_config["recipe_tracking_values"] = deep_thaw(
            resolved.tracking_values
        )
        self._attach_host_admission_policy(merged_config, resolved)
        self._attach_measurement_diagnostics_policy(merged_config)

        wrapped = plugin_class(config=merged_config)
        if resolved.execution_mode == "live_frame_replay":
            plugin = RecipeOfflineReplayAdapter(
                wrapped,
                plugin_name=resolved.plugin_name,
                resolved_recipe=resolved,
            )
        else:
            plugin: Any = wrapped
            plugin.resolved_recipe_snapshot = resolved.to_dict()
            plugin.recipe_snapshot_sha256 = resolved.snapshot_sha256
            if str(getattr(plugin, "plugin_name", "")) != resolved.plugin_name:
                raise VisionRecipeError(
                    f"Recipe {resolved.recipe_id} expects plugin_name "
                    f"{resolved.plugin_name!r}, got {getattr(plugin, 'plugin_name', None)!r}."
                )
            if str(getattr(plugin, "runtime_mode", "")).lower() != resolved.runtime_mode:
                raise VisionRecipeError(
                    f"Recipe {resolved.recipe_id} runtime mode does not match implementation."
                )
        return plugin

    def _attach_host_admission_policy(
        self,
        merged_config: dict[str, Any],
        resolved: ResolvedVisionRecipe,
    ) -> None:
        """Resolve the global host gate without rewriting frozen recipe assets."""

        from config import Config

        policy = dict(getattr(Config, "VISION_HOST_ADMISSION_FILTER", {}) or {})
        if not bool(policy.get("enabled", False)):
            return
        runtime_modes = {
            str(item).strip().lower()
            for item in (policy.get("runtime_modes") or ["live"])
        }
        if str(resolved.runtime_mode).strip().lower() not in runtime_modes:
            return
        profile_path = self._asset_path(policy.get("profile"))
        profile = self._read_profile(profile_path, "filter")
        merged_config["host_admission_filter_values"] = dict(profile["values"])
        merged_config["host_admission_filter_profile_id"] = str(profile["profile_id"])
        merged_config["host_disable_recipe_filter_stage"] = bool(
            policy.get("disable_recipe_filter_stage", False)
        )
        merged_config["host_admission_transition"] = {
            "preserve_legacy_internal_filter": bool(
                policy.get("preserve_legacy_internal_filter", False)
            ),
            "transition_note": str(policy.get("transition_note") or ""),
            "resolved_runtime_mode": str(resolved.runtime_mode),
            "active_generation_state_id": str(
                merged_config.get("active_generation_state_id") or ""
            ),
        }

    @staticmethod
    def _attach_measurement_diagnostics_policy(
        merged_config: dict[str, Any],
    ) -> None:
        """Attach bounded diagnostic policy without changing frozen recipes."""

        from config import Config

        policy = dict(
            getattr(Config, "VISION_MEASUREMENT_DIAGNOSTICS", {}) or {}
        )
        merged_config["measurement_diagnostics"] = policy

    def _load_aliases(self) -> dict[str, str]:
        if self._aliases is None:
            path = self.recipe_root / "aliases.json"
            payload = self._read_json(path)
            aliases = payload.get("aliases")
            if not isinstance(aliases, dict) or not aliases:
                raise VisionRecipeError(f"Recipe alias map is empty or invalid: {path}.")
            self._aliases = {str(key): str(value) for key, value in aliases.items()}
        return dict(self._aliases)

    def _asset_path(self, relative: Any) -> Path:
        candidate = (self.vision_root / str(relative)).resolve()
        root = self.vision_root.resolve()
        if root not in candidate.parents:
            raise VisionRecipeError(f"Recipe asset escapes vision root: {relative!r}.")
        return candidate

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise VisionRecipeError(f"Missing vision recipe asset: {path}.") from exc
        except json.JSONDecodeError as exc:
            raise VisionRecipeError(f"Invalid JSON in vision recipe asset {path}: {exc}.") from exc
        if not isinstance(payload, dict):
            raise VisionRecipeError(f"Vision recipe asset must be a JSON object: {path}.")
        return payload

    def _read_profile(self, path: Path, expected_kind: str) -> dict[str, Any]:
        payload = self._read_json(path)
        self._require_keys(
            payload,
            {"schema_version", "profile_id", "profile_kind", "values"},
            path,
        )
        if payload["profile_kind"] != expected_kind:
            raise VisionRecipeError(
                f"Profile kind mismatch in {path}: expected {expected_kind}."
            )
        if not isinstance(payload["values"], dict):
            raise VisionRecipeError(f"Profile values must be an object: {path}.")
        return payload

    @staticmethod
    def _require_keys(payload: dict[str, Any], keys: set[str], path: Path) -> None:
        missing = sorted(keys.difference(payload))
        if missing:
            raise VisionRecipeError(f"Missing keys in {path}: {', '.join(missing)}.")

    @staticmethod
    def _import_implementation(entry_point: str):
        module_name, separator, class_name = str(entry_point).partition(":")
        if not separator or not module_name or not class_name:
            raise VisionRecipeError(f"Invalid implementation entry point: {entry_point!r}.")
        try:
            module = importlib.import_module(module_name)
        except (ImportError, OSError) as exc:
            raise VisionRecipeError(
                f"Cannot load {module_name}: {exc}. Install the selected cartridge and "
                "its dependencies, then retry. No substitute was selected."
            ) from exc
        try:
            plugin_class = getattr(module, class_name)
        except AttributeError as exc:
            raise VisionRecipeError(
                f"Implementation class {class_name!r} not found in {module_name!r}."
            ) from exc
        if not callable(plugin_class):
            raise VisionRecipeError(f"Implementation is not callable: {entry_point!r}.")
        return plugin_class


_DEFAULT_LOADER: Optional[VisionRecipeLoader] = None


def get_default_recipe_loader() -> VisionRecipeLoader:
    global _DEFAULT_LOADER
    if _DEFAULT_LOADER is None:
        _DEFAULT_LOADER = VisionRecipeLoader()
    return _DEFAULT_LOADER
