"""Offline ownership boundary for state selection and recipe replacement."""

from __future__ import annotations

from typing import Any, Callable

from vision_module.core.plugin_readiness import (
    ASSET_BLOCKED,
    CONSTRUCTION_FAILED,
    DEPENDENCY_BLOCKED,
    preflight_plugin_instance,
)


class OfflineReplayClock:
    """Mutable video-time clock used by offline-only selector deadlines."""

    def __init__(self):
        self.current_sec = 0.0

    def set(self, value) -> None:
        self.current_sec = max(0.0, float(value))

    def __call__(self) -> float:
        return float(self.current_sec)


class OfflineGenerationStateController:
    """Own offline selector actions and synchronous cartridge replacement."""

    def __init__(
        self,
        *,
        selector,
        plugin_factory: Callable[[str], Any],
        initial_plugin,
        readiness_checker=preflight_plugin_instance,
    ):
        self.selector = selector
        self.plugin_factory = plugin_factory
        self._plugin = initial_plugin
        self.readiness_checker = readiness_checker
        self.generation = 0
        self.last_error = ""

    @property
    def plugin(self):
        return self._plugin

    def begin_point(self, point_id) -> None:
        self.selector.begin_point(str(point_id))
        self.selector.set_pressure_ready(True)

    def update_frame_context(self, frame_id, video_time_sec) -> None:
        self.selector.update_frame_context(frame_id, video_time_sec)

    def get_view_model(self) -> dict[str, Any]:
        view = dict(self.selector.get_view_model())
        phase = str(view.get("phase") or "idle")
        can_select = bool(view.get("point_id") and phase not in {"idle", "locked", "switching"})
        view["can_select"] = can_select
        view["can_confirm"] = bool(
            can_select and view.get("selected_state_id") and phase not in {"switching", "locked"}
        )
        # Offline construction is synchronous, so there is no pending dispatcher to cancel.
        view["can_cancel_switch"] = False
        return view

    def select(self, state_id) -> bool:
        if not self.get_view_model().get("can_select"):
            return False
        return bool(self.selector.select(str(state_id)))

    def confirm(self) -> bool:
        if not self.get_view_model().get("can_confirm"):
            return False
        request = dict(self.selector.confirm_selection())
        if request.get("mapping_kind") != "recipe":
            # A no-recipe confirmation is still a new provenance epoch.  The
            # host uses this revision to clear the previous steady-state gate
            # instead of silently carrying it into timed observation.
            self.generation += 1
            self.last_error = ""
            return True
        state_id = str(request.get("state_id") or "")
        recipe_id = str(request.get("recipe_id") or "")
        try:
            candidate = self.plugin_factory(recipe_id)
            preflight = dict(self.readiness_checker(candidate) or {})
            if preflight.get("status") in {
                ASSET_BLOCKED,
                DEPENDENCY_BLOCKED,
                CONSTRUCTION_FAILED,
            }:
                raise RuntimeError(
                    f"{preflight.get('status')}: {preflight.get('reason') or 'recipe unavailable'}"
                )
            snapshot_sha256 = str(getattr(candidate, "recipe_snapshot_sha256", "") or "")
            self.selector.mark_recipe_active(state_id, recipe_id, snapshot_sha256)
            self._plugin = candidate
            self.generation += 1
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.selector.mark_recipe_failed(state_id, self.last_error)
            return False

    def cancel_switch(self) -> bool:
        return False

    def measurement_enabled(self) -> bool:
        return bool(self.get_view_model().get("data_accepted"))

    def current_context(self) -> dict[str, str]:
        return dict(self.selector.current_context())

    def close_point_metadata(self, reason="offline_video_complete") -> dict[str, Any]:
        epochs = list(self.selector.close_point(reason))
        states = []
        recipes = []
        no_recipe_epoch_seen = False
        for epoch in epochs:
            state_id = str(epoch.get("state_id") or "")
            recipe_id = str(epoch.get("recipe_id") or "")
            mapping_kind = str(epoch.get("mapping_kind") or "")
            if state_id and (not states or states[-1] != state_id):
                states.append(state_id)
            if recipe_id and (not recipes or recipes[-1] != recipe_id):
                recipes.append(recipe_id)
            if mapping_kind and mapping_kind != "recipe":
                no_recipe_epoch_seen = True
        if recipes and no_recipe_epoch_seen:
            measurement_availability = "partial_mixed_recipe_availability"
        elif recipes:
            measurement_availability = "available"
        else:
            measurement_availability = "unavailable_no_vision_recipe"
        return {
            "vision_epoch_records": epochs,
            "droplet_generation_state_sequence": ";".join(states),
            "vision_recipe_sequence": ";".join(recipes),
            "measurement_availability": measurement_availability,
        }
