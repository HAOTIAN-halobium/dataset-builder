import inspect
from typing import Any, Dict, List, Optional

from vision_module.core.plugin_contract import PluginContractError, validate_plugin


class PluginRegistryError(Exception):
    """Raised when a plugin cannot be registered, found, or created."""


class PluginRegistry:
    def __init__(self):
        self._plugin_classes: Dict[str, Any] = {}

    def register(self, name: str, plugin_class: Any) -> None:
        if not isinstance(name, str) or not name.strip():
            raise PluginRegistryError("Plugin name must be a non-empty string.")
        if not callable(plugin_class):
            raise PluginRegistryError(
                f"Plugin class registered as '{name}' must be callable."
            )
        if name in self._plugin_classes:
            raise PluginRegistryError(f"Plugin '{name}' is already registered.")
        self._plugin_classes[name] = plugin_class

    def get_plugin_class(self, name: str):
        if name not in self._plugin_classes:
            available = ", ".join(self.list_plugins()) or "<none>"
            raise PluginRegistryError(
                f"Unknown plugin '{name}'. Available plugins: {available}."
            )
        return self._plugin_classes[name]

    def create(
        self,
        name: str,
        config: Optional[Dict[str, Any]] = None,
        *,
        runtime_mode: Optional[str] = None,
    ):
        plugin_class = self.get_plugin_class(name)
        plugin = None
        try:
            plugin = self._create_compatible_instance(plugin_class, config)
            validate_plugin(plugin)
            self._validate_runtime_mode(plugin, runtime_mode=runtime_mode)
        except PluginContractError as exc:
            error = PluginRegistryError(
                f"Created plugin '{name}' violates the plugin contract: {exc}"
            )
            self._rollback_created_plugin(plugin, error)
            raise error from exc
        except Exception as exc:
            error = PluginRegistryError(
                f"Failed to create plugin '{name}': {type(exc).__name__}: {exc}"
            )
            self._rollback_created_plugin(plugin, error)
            raise error from exc
        except BaseException as exc:
            self._rollback_created_plugin(plugin, exc)
            raise
        return plugin

    @staticmethod
    def _rollback_created_plugin(plugin: Any, primary_error: BaseException) -> None:
        if plugin is None:
            return
        try:
            close_plugin = getattr(plugin, "close", None)
            if callable(close_plugin):
                close_plugin()
        except BaseException as rollback_error:
            if hasattr(primary_error, "add_note"):
                primary_error.add_note(
                    "Plugin construction rollback also failed: "
                    f"{rollback_error!r}"
                )

    def create_for_runtime_mode(
        self,
        name: str,
        runtime_mode: str,
        config: Optional[Dict[str, Any]] = None,
    ):
        return self.create(name, config=config, runtime_mode=runtime_mode)

    def list_plugins(self) -> List[str]:
        return sorted(self._plugin_classes)

    @staticmethod
    def _create_compatible_instance(plugin_class: Any, config):
        candidates = [
            ((), {"config": config}),
            ((config,), {}),
            ((), {}),
        ]
        try:
            signature = inspect.signature(plugin_class)
        except (TypeError, ValueError):
            signature = None
        if signature is not None:
            for args, kwargs in candidates:
                try:
                    signature.bind(*args, **kwargs)
                except TypeError:
                    continue
                return plugin_class(*args, **kwargs)
            raise TypeError(
                "Plugin class constructor does not accept config=config, "
                "config, or no arguments."
            )
        last_error = None
        for args, kwargs in candidates:
            try:
                return plugin_class(*args, **kwargs)
            except TypeError as exc:
                last_error = exc
        raise TypeError(
            "Plugin class constructor does not accept config=config, "
            "config, or no arguments."
        ) from last_error

    @staticmethod
    def _validate_runtime_mode(plugin: Any, runtime_mode: Optional[str]) -> None:
        if runtime_mode is None:
            return
        requested_mode = str(runtime_mode).strip().lower()
        if not requested_mode:
            return
        declared_mode = getattr(plugin, "runtime_mode", None)
        if declared_mode is None:
            return
        declared_mode = str(declared_mode).strip().lower()
        if declared_mode and declared_mode != requested_mode:
            raise PluginContractError(
                f"Plugin runtime_mode '{declared_mode}' does not match requested mode "
                f"'{requested_mode}'."
            )


def create_default_registry() -> PluginRegistry:
    """Create the production registry from validated recipe aliases only."""

    from vision_module.recipes import register_recipe_catalog

    registry = PluginRegistry()
    register_recipe_catalog(registry)
    return registry
