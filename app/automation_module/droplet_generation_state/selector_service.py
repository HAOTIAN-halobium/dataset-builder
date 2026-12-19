"""UI-independent state-selection and point-epoch lifecycle service."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Iterable

from automation_module.droplet_generation_state.contract import (
    CompletionPolicy,
    MappingKind,
    SelectorPhase,
    StateOption,
    VisionEpoch,
)


class DropletGenerationStateSelector:
    """Own selection state; UI code may only call these explicit actions."""

    def __init__(self, options: Iterable[StateOption], *, timed_observation_sec=360.0, clock=None):
        ordered = sorted((item for item in options if item.enabled), key=lambda item: item.display_order)
        if not ordered:
            raise ValueError("at least one enabled generation-state option is required")
        if len({item.state_id for item in ordered}) != len(ordered):
            raise ValueError("generation-state IDs must be unique")
        self._options = {item.state_id: item for item in ordered}
        self._ordered_ids = tuple(item.state_id for item in ordered)
        self.timed_observation_sec = float(timed_observation_sec)
        if self.timed_observation_sec <= 0:
            raise ValueError("timed_observation_sec must be positive")
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._phase = SelectorPhase.IDLE
        self._selected_state_id = ""
        self._active_state_id = ""
        self._active_recipe_id = ""
        self._active_epoch: VisionEpoch | None = None
        self._epochs: list[VisionEpoch] = []
        self._point_id = ""
        self._pressure_ready = False
        self._timer_started_at: float | None = None
        self._timer_paused_at: float | None = None
        self._failure = ""
        self._epoch_counter = 0
        self._frame_id: int | None = None
        self._video_time_sec: float | None = None
        self._discard_counter = 0
        self._active_discard_start = 0
        self._pending_switch: dict[str, Any] | None = None
        self._first_accepted_epoch_id = ""
        self._timed_observation_reason = ""
        self._timed_observation_source_recipe_id = ""
        self._timed_observation_started_at: float | None = None

    @classmethod
    def from_config(cls, config: dict[str, Any], *, clock=None, runtime_mode="live"):
        mode = str(runtime_mode or "live").strip().lower()
        raw_options = []
        for source in list(config.get("states") or []):
            item = dict(source)
            mapping = dict(item.get("mapping") or {})
            if mode == "offline" and str(mapping.get("kind") or "") == "recipe":
                offline_recipe_id = str(mapping.get("offline_recipe_id") or "").strip()
                if not offline_recipe_id:
                    raise ValueError(
                        f"offline recipe mapping missing for state {item.get('state_id')!r}"
                    )
                mapping["recipe_id"] = offline_recipe_id
                mapping["fallback_recipe_id"] = str(
                    mapping.get("offline_fallback_recipe_id") or ""
                ).strip()
            # StateMapping owns only recipe IDs for the selected runtime mode.
            mapping.pop("offline_recipe_id", None)
            mapping.pop("offline_fallback_recipe_id", None)
            item["mapping"] = mapping
            raw_options.append(item)
        options = [StateOption.from_mapping(item) for item in raw_options]
        return cls(
            options,
            timed_observation_sec=float(config.get("timed_observation_sec", 360.0)),
            clock=clock,
        )

    def begin_point(self, point_id: str) -> None:
        with self._lock:
            self._point_id = str(point_id or "")
            self._phase = SelectorPhase.AWAITING_SELECTION
            self._selected_state_id = ""
            self._active_state_id = ""
            self._active_recipe_id = ""
            self._active_epoch = None
            self._epochs.clear()
            self._pressure_ready = False
            self._timer_started_at = None
            self._timer_paused_at = None
            self._failure = ""
            self._epoch_counter = 0
            self._frame_id = None
            self._video_time_sec = None
            self._discard_counter = 0
            self._active_discard_start = 0
            self._pending_switch = None
            self._first_accepted_epoch_id = ""
            self._timed_observation_reason = ""
            self._timed_observation_source_recipe_id = ""
            self._timed_observation_started_at = None

    def update_frame_context(self, frame_id=None, video_time_sec=None) -> None:
        with self._lock:
            try:
                self._frame_id = None if frame_id is None else int(frame_id)
            except (TypeError, ValueError):
                self._frame_id = None
            try:
                self._video_time_sec = (
                    None if video_time_sec is None else max(0.0, float(video_time_sec))
                )
            except (TypeError, ValueError):
                self._video_time_sec = None

    def update_runtime_evidence(self, *, discard_counter=None) -> None:
        """Attach cumulative worker evidence without giving the UI worker ownership."""

        with self._lock:
            if discard_counter is None:
                return
            try:
                current = max(0, int(discard_counter))
            except (TypeError, ValueError):
                return
            self._discard_counter = max(self._discard_counter, current)
            if self._active_epoch is not None:
                self._active_epoch = replace(
                    self._active_epoch,
                    discarded_event_count=max(
                        0, self._discard_counter - self._active_discard_start
                    ),
                )

    def select(self, state_id: str) -> bool:
        with self._lock:
            if self._phase in {SelectorPhase.LOCKED, SelectorPhase.SWITCHING}:
                return False
            state_id = str(state_id)
            if state_id not in self._options:
                raise KeyError(f"unknown droplet-generation state: {state_id}")
            self._selected_state_id = state_id
            if self._phase not in {
                SelectorPhase.ACTIVE,
                SelectorPhase.TIMED_OBSERVATION,
            }:
                self._phase = SelectorPhase.SELECTED
            self._failure = ""
            return True

    def confirm_selection(self) -> dict[str, Any]:
        with self._lock:
            option = self._options.get(self._selected_state_id)
            if option is None:
                raise RuntimeError("select a droplet-generation state before confirming")
            if self._phase is SelectorPhase.LOCKED:
                raise RuntimeError("state selection is locked during final-count capture")
            if self._pending_switch is not None:
                self._record_pending_switch(
                    "superseded",
                    "operator_confirmed_another_state",
                )
            self._close_active_epoch("operator_state_change")
            self._active_state_id = ""
            self._active_recipe_id = ""
            self._timer_started_at = None
            self._timer_paused_at = None
            self._pending_switch = None
            mapping = option.mapping
            if mapping.kind is MappingKind.RECIPE:
                self._pending_switch = {
                    "state_id": option.state_id,
                    "recipe_id": mapping.recipe_id,
                    "requested_monotonic_sec": float(self._clock()),
                    "requested_frame_id": self._frame_id,
                    "requested_video_time_sec": self._video_time_sec,
                    "discard_counter_start": self._discard_counter,
                }
                self._phase = SelectorPhase.SWITCHING
            else:
                self._activate_epoch(option, recipe_id="", snapshot_sha256="")
                self._phase = SelectorPhase.TIMED_OBSERVATION
                self._start_timer_if_ready()
            return {
                "state_id": option.state_id,
                "mapping_kind": mapping.kind.value,
                "recipe_id": mapping.recipe_id,
                "fallback_recipe_id": mapping.fallback_recipe_id,
                "completion_policy": mapping.completion_policy.value,
            }

    def confirm_label(
        self,
        active_recipe_id: str,
        snapshot_sha256: str = "",
        *,
        worker_generation=None,
    ) -> dict[str, Any]:
        """Confirm an operator label without changing the active vision recipe."""

        with self._lock:
            option = self._options.get(self._selected_state_id)
            if option is None:
                raise RuntimeError("select a droplet-generation state before confirming")
            if self._phase is SelectorPhase.LOCKED:
                raise RuntimeError("state selection is locked during final-count capture")
            recipe_id = str(active_recipe_id or "").strip()
            if not recipe_id:
                raise RuntimeError("label-only confirmation requires an active vision recipe")
            if self._pending_switch is not None:
                self._record_pending_switch(
                    "cancelled",
                    "label_only_confirmation",
                )
            self._close_active_epoch("operator_label_change")
            self._pending_switch = None
            self._timer_started_at = None
            self._timer_paused_at = None
            self._activate_epoch(
                option,
                recipe_id=recipe_id,
                snapshot_sha256=str(snapshot_sha256 or ""),
                worker_generation=worker_generation,
                mapping_kind="operator_label_only",
                completion_policy=CompletionPolicy.STEADY_THEN_FINAL_COUNT.value,
                switch_reason="operator_label_confirmed",
            )
            self._phase = SelectorPhase.ACTIVE
            self._failure = ""
            return {
                "state_id": option.state_id,
                "mapping_kind": "operator_label_only",
                "recipe_id": recipe_id,
                "completion_policy": CompletionPolicy.STEADY_THEN_FINAL_COUNT.value,
            }

    def mark_recipe_active(
        self,
        state_id: str,
        recipe_id: str,
        snapshot_sha256: str = "",
        *,
        dispatch_request_id=None,
        worker_generation=None,
    ) -> VisionEpoch:
        with self._lock:
            if self._phase is not SelectorPhase.SWITCHING:
                raise RuntimeError("recipe activation received outside switching phase")
            if state_id != self._selected_state_id:
                raise RuntimeError("stale recipe activation rejected")
            option = self._options[state_id]
            if option.mapping.recipe_id != str(recipe_id):
                raise RuntimeError("recipe activation does not match selected mapping")
            pending = dict(self._pending_switch or {})
            epoch = self._activate_epoch(
                option,
                recipe_id=recipe_id,
                snapshot_sha256=snapshot_sha256,
                switch_request=pending,
                dispatch_request_id=dispatch_request_id,
                worker_generation=worker_generation,
            )
            self._pending_switch = None
            self._phase = SelectorPhase.ACTIVE
            return epoch

    def bind_dispatch_request(self, dispatch_request_id) -> None:
        """Attach the dispatcher token to the current pending switch evidence."""

        with self._lock:
            if self._pending_switch is None or self._phase is not SelectorPhase.SWITCHING:
                raise RuntimeError("dispatch request received outside switching phase")
            self._pending_switch["dispatch_request_id"] = int(dispatch_request_id)

    def mark_recipe_failed(
        self,
        state_id: str,
        reason: str,
        snapshot_sha256: str = "",
        *,
        dispatch_request_id=None,
        worker_generation=None,
    ) -> None:
        with self._lock:
            if state_id != self._selected_state_id:
                return
            self._record_pending_switch(
                "failed",
                str(reason or "recipe_switch_failed"),
                snapshot_sha256=snapshot_sha256,
                dispatch_request_id=dispatch_request_id,
                worker_generation=worker_generation,
            )
            self._phase = SelectorPhase.FAILED
            self._failure = str(reason or "recipe_switch_failed")
            self._timer_started_at = None
            self._timer_paused_at = None

    def cancel_recipe_switch(self, reason="operator_cancelled_recipe_switch") -> bool:
        """Return a pending switch to a retryable selected state."""

        with self._lock:
            if self._phase is not SelectorPhase.SWITCHING:
                return False
            self._record_pending_switch("cancelled", str(reason))
            self._phase = SelectorPhase.SELECTED
            self._failure = str(reason)
            self._timer_started_at = None
            self._timer_paused_at = None
            return True

    def set_pressure_ready(self, ready: bool = True) -> None:
        with self._lock:
            self._pressure_ready = bool(ready)
            self._start_timer_if_ready()

    def enter_operator_timed_observation(
        self,
        reason="operator_declared_recipe_unusable",
    ) -> dict[str, Any]:
        """Downgrade one active recipe point to a truthful timed observation."""

        with self._lock:
            if self._phase not in {
                SelectorPhase.ACTIVE,
                SelectorPhase.FAILED,
                SelectorPhase.SWITCHING,
            }:
                raise RuntimeError(
                    "operator timed observation requires an active or failed recipe point"
                )
            state_id = str(self._active_state_id or self._selected_state_id or "")
            option = self._options.get(state_id)
            if option is None:
                raise RuntimeError("operator timed observation requires a confirmed state")

            source_recipe_id = str(
                self._active_recipe_id or option.mapping.recipe_id or ""
            )
            if not source_recipe_id:
                raise RuntimeError("operator timed observation requires an active recipe")
            if self._pending_switch is not None:
                self._record_pending_switch("cancelled", str(reason))
            self._close_active_epoch(str(reason))
            started_at = float(self._clock())
            self._activate_epoch(
                option,
                recipe_id="",
                snapshot_sha256="",
                mapping_kind=MappingKind.OPERATOR_TIMED_FALLBACK.value,
                completion_policy=CompletionPolicy.TIMED_OBSERVATION_NO_VISION.value,
                switch_reason=str(reason),
            )
            self._phase = SelectorPhase.TIMED_OBSERVATION
            self._timer_started_at = started_at
            self._timer_paused_at = None
            self._timed_observation_reason = str(reason)
            self._timed_observation_source_recipe_id = source_recipe_id
            self._timed_observation_started_at = started_at
            self._failure = ""
            return {
                "state_id": state_id,
                "source_recipe_id": source_recipe_id,
                "mapping_kind": MappingKind.OPERATOR_TIMED_FALLBACK.value,
                "completion_policy": CompletionPolicy.TIMED_OBSERVATION_NO_VISION.value,
                "timer_started_at": started_at,
                "timed_observation_sec": self.timed_observation_sec,
                "reason": str(reason),
            }

    def lock_for_final_count(self) -> None:
        with self._lock:
            if self._phase is not SelectorPhase.ACTIVE:
                raise RuntimeError("final-count capture requires an active measurable recipe")
            self._phase = SelectorPhase.LOCKED

    def timed_observation_complete(self, now=None) -> bool:
        with self._lock:
            if self._phase is not SelectorPhase.TIMED_OBSERVATION or self._timer_started_at is None:
                return False
            current = self._clock() if now is None else float(now)
            if self._timer_paused_at is not None:
                current = min(current, self._timer_paused_at)
            return current - self._timer_started_at >= self.timed_observation_sec

    def set_timed_observation_running(self, running: bool, now=None) -> None:
        """Exclude unhealthy capture intervals without changing the pressure state."""

        with self._lock:
            if self._phase is not SelectorPhase.TIMED_OBSERVATION:
                self._timer_paused_at = None
                return
            current = self._clock() if now is None else float(now)
            if not running and self._timer_paused_at is None:
                self._timer_paused_at = current
            elif running and self._timer_paused_at is not None:
                if self._timer_started_at is not None:
                    self._timer_started_at += max(0.0, current - self._timer_paused_at)
                self._timer_paused_at = None

    def close_point(self, reason="point_completed") -> list[dict[str, Any]]:
        with self._lock:
            if self._pending_switch is not None:
                self._record_pending_switch("cancelled", str(reason))
            self._close_active_epoch(str(reason))
            self._phase = SelectorPhase.IDLE
            return [item.to_dict() for item in self._epochs]

    def current_context(self) -> dict[str, str]:
        with self._lock:
            epoch = self._active_epoch
            return {
                "droplet_generation_state_label": self._active_state_id,
                "vision_recipe_id": self._active_recipe_id,
                "vision_epoch_id": epoch.epoch_id if epoch else "",
            }

    def get_view_model(self, now=None) -> dict[str, Any]:
        with self._lock:
            current = self._clock() if now is None else float(now)
            elapsed = 0.0
            remaining = None
            if self._timer_started_at is not None:
                effective_current = (
                    min(current, self._timer_paused_at)
                    if self._timer_paused_at is not None
                    else current
                )
                elapsed = max(0.0, effective_current - self._timer_started_at)
                remaining = max(0.0, self.timed_observation_sec - elapsed)
            return {
                "point_id": self._point_id,
                "phase": self._phase.value,
                "selected_state_id": self._selected_state_id,
                "active_state_id": self._active_state_id,
                "active_recipe_id": self._active_recipe_id,
                "active_epoch_id": self._active_epoch.epoch_id if self._active_epoch else "",
                "pressure_ready": self._pressure_ready,
                "timed_observation_sec": self.timed_observation_sec,
                "timed_remaining_sec": remaining,
                "timed_observation_reason": self._timed_observation_reason,
                "timed_observation_source_recipe_id": (
                    self._timed_observation_source_recipe_id
                ),
                "timed_observation_started_at": self._timed_observation_started_at,
                "timed_observation_paused": self._timer_paused_at is not None,
                "failure": self._failure,
                "data_accepted": self._phase in {SelectorPhase.ACTIVE, SelectorPhase.LOCKED},
                "options": [self._options[state_id].to_dict() for state_id in self._ordered_ids],
            }

    def epoch_records(self) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._epochs)
            if self._active_epoch is not None:
                records.append(self._active_epoch)
            return [item.to_dict() for item in records]

    def mark_first_accepted_event(self, frame_id=None, video_time_sec=None) -> None:
        with self._lock:
            if (
                self._active_epoch is None
                or self._first_accepted_epoch_id == self._active_epoch.epoch_id
            ):
                return
            try:
                accepted_frame = self._frame_id if frame_id is None else int(frame_id)
            except (TypeError, ValueError):
                accepted_frame = None
            try:
                accepted_time = (
                    self._video_time_sec
                    if video_time_sec is None
                    else max(0.0, float(video_time_sec))
                )
            except (TypeError, ValueError):
                accepted_time = None
            self._active_epoch = replace(
                self._active_epoch,
                first_accepted_frame_id=accepted_frame,
                first_accepted_video_time_sec=accepted_time,
            )
            self._first_accepted_epoch_id = self._active_epoch.epoch_id

    @property
    def phase(self) -> SelectorPhase:
        with self._lock:
            return self._phase

    @property
    def completion_policy(self) -> CompletionPolicy | None:
        with self._lock:
            if self._active_epoch is not None:
                return CompletionPolicy(self._active_epoch.completion_policy)
            option = self._options.get(self._active_state_id)
            return option.mapping.completion_policy if option else None

    def _activate_epoch(
        self,
        option: StateOption,
        *,
        recipe_id: str,
        snapshot_sha256: str,
        switch_request: dict[str, Any] | None = None,
        dispatch_request_id=None,
        worker_generation=None,
        mapping_kind=None,
        completion_policy=None,
        switch_reason="operator_confirmed",
    ) -> VisionEpoch:
        self._epoch_counter += 1
        switch_request = dict(switch_request or {})
        epoch = VisionEpoch(
            epoch_id=f"EPOCH_{self._epoch_counter:03d}",
            state_id=option.state_id,
            recipe_id=str(recipe_id),
            mapping_kind=str(mapping_kind or option.mapping.kind.value),
            completion_policy=str(
                completion_policy or option.mapping.completion_policy.value
            ),
            start_monotonic_sec=float(self._clock()),
            start_frame_id=self._frame_id,
            start_video_time_sec=self._video_time_sec,
            snapshot_sha256=str(snapshot_sha256 or ""),
            switch_requested_monotonic_sec=switch_request.get(
                "requested_monotonic_sec"
            ),
            switch_requested_frame_id=switch_request.get("requested_frame_id"),
            switch_requested_video_time_sec=switch_request.get(
                "requested_video_time_sec"
            ),
            dispatch_request_id=(
                int(dispatch_request_id)
                if dispatch_request_id is not None
                else switch_request.get("dispatch_request_id")
            ),
            worker_generation=(
                None if worker_generation is None else int(worker_generation)
            ),
            switch_reason=str(switch_reason or "operator_confirmed"),
        )
        self._active_epoch = epoch
        self._first_accepted_epoch_id = ""
        self._active_discard_start = int(
            switch_request.get("discard_counter_start", self._discard_counter)
        )
        self._active_state_id = option.state_id
        self._active_recipe_id = str(recipe_id)
        return epoch

    def _close_active_epoch(self, reason: str) -> None:
        if self._active_epoch is None:
            return
        self._epochs.append(
            replace(
                self._active_epoch,
                end_monotonic_sec=float(self._clock()),
                end_frame_id=self._frame_id,
                end_video_time_sec=self._video_time_sec,
                discarded_event_count=max(
                    0, self._discard_counter - self._active_discard_start
                ),
                gap_reason=str(reason or ""),
            )
        )
        self._active_epoch = None
        self._first_accepted_epoch_id = ""

    def _record_pending_switch(
        self,
        result: str,
        reason: str,
        *,
        snapshot_sha256: str = "",
        dispatch_request_id=None,
        worker_generation=None,
    ) -> None:
        pending = dict(self._pending_switch or {})
        if not pending:
            return
        option = self._options[str(pending["state_id"])]
        self._epoch_counter += 1
        requested_at = float(pending.get("requested_monotonic_sec", self._clock()))
        self._epochs.append(
            VisionEpoch(
                epoch_id=f"EPOCH_{self._epoch_counter:03d}",
                state_id=option.state_id,
                recipe_id=option.mapping.recipe_id,
                mapping_kind=option.mapping.kind.value,
                completion_policy=option.mapping.completion_policy.value,
                start_monotonic_sec=requested_at,
                start_frame_id=pending.get("requested_frame_id"),
                start_video_time_sec=pending.get("requested_video_time_sec"),
                snapshot_sha256=str(snapshot_sha256 or ""),
                switch_result=str(result),
                end_monotonic_sec=float(self._clock()),
                end_frame_id=self._frame_id,
                end_video_time_sec=self._video_time_sec,
                discarded_event_count=max(
                    0,
                    self._discard_counter
                    - int(pending.get("discard_counter_start", self._discard_counter)),
                ),
                gap_reason=str(reason or ""),
                switch_requested_monotonic_sec=requested_at,
                switch_requested_frame_id=pending.get("requested_frame_id"),
                switch_requested_video_time_sec=pending.get("requested_video_time_sec"),
                dispatch_request_id=(
                    int(dispatch_request_id)
                    if dispatch_request_id is not None
                    else pending.get("dispatch_request_id")
                ),
                worker_generation=(
                    None if worker_generation is None else int(worker_generation)
                ),
            )
        )
        self._pending_switch = None

    def _start_timer_if_ready(self) -> None:
        if (
            self._phase is SelectorPhase.TIMED_OBSERVATION
            and self._pressure_ready
            and self._timer_started_at is None
        ):
            self._timer_started_at = float(self._clock())
            self._timer_paused_at = None
