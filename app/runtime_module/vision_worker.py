import threading
import time
import math
from collections import deque
from typing import Any, Callable, Dict, Optional, Tuple

import numpy as np

from vision_module.core.plugin_contract import validate_plugin, validate_vision_result
from vision_module.core.plugin_registry import create_default_registry
from vision_module.core.tuning_capability import VisionTuningCapability
from vision_module.core.vision_result import VisionResult
from vision_module.tracking import validate_vision_result_semantics
from runtime_module.clock_contract import CLOCK_MONOTONIC, require_clock_domain
from runtime_module.async_resource_cleanup import AsyncResourceCleanupRegistry
from runtime_module.fault_contract import FaultTracker
from runtime_module.runtime_observability import MonotonicHeartbeat, StageMetrics


class VisionWorker:
    """
    Background thread for live vision analysis.

    Responsibilities:
    1. Get the latest frame from FrameHub.
    2. Invoke the vision plugin.
    3. Cache latest_result.
    4. Cache new_droplet / bad_frame / warning events.
    5. Track analysis_fps, latency_ms, and frame_gap_count.

    VisionWorker is not an algorithm implementation; it only runs plugins.
    """

    def __init__(
        self,
        frame_hub: Any,
        plugin: Any = None,
        calibrator: Any = None,
        *,
        plugin_name: Optional[str] = None,
        plugin_config: Optional[Dict[str, Any]] = None,
        plugin_runtime_mode: Optional[str] = None,
        plugin_registry: Any = None,
        frame_getter: Optional[Callable[[], Any]] = None,
        copy_frame: bool = True,
        sleep_when_idle_sec: float = 0.001,
        max_event_buffer: int = 1000,
        skip_duplicate_frame_id: bool = True,
        target_analysis_fps: Optional[float] = None,
        expected_clock_domain: str = CLOCK_MONOTONIC,
        detailed_profiling: bool = False,
        observability_sample_capacity: int = 512,
        observability_sample_every: int = 1,
        heartbeat_stall_threshold_sec: float = 0.25,
    ):
        self.frame_hub = frame_hub
        self.calibrator = calibrator

        # Direct injection takes precedence to preserve existing callers and tests.
        if plugin is not None:
            self.plugin = plugin
        else:
            registry = plugin_registry or create_default_registry()
            selected_name = plugin_name or "legacy_beta"
            self.plugin = registry.create(
                selected_name,
                config=plugin_config,
                runtime_mode=plugin_runtime_mode,
            )

        validate_plugin(self.plugin)

        self.frame_getter = frame_getter or self._default_frame_getter
        self.copy_frame = bool(copy_frame)
        self.sleep_when_idle_sec = float(sleep_when_idle_sec)
        self.skip_duplicate_frame_id = bool(skip_duplicate_frame_id)
        self.target_analysis_fps = (
            float(target_analysis_fps)
            if target_analysis_fps is not None and float(target_analysis_fps) > 0
            else None
        )
        self.expected_clock_domain = str(expected_clock_domain)
        self.detailed_profiling = bool(detailed_profiling)
        self._observability = StageMetrics(
            (
                "input_getter_ms",
                "frame_copy_ms",
                "analysis_ms",
                "publish_ms",
                "end_to_end_frame_age_ms",
            ),
            enabled=self.detailed_profiling,
            sample_capacity=int(observability_sample_capacity),
            sample_every=int(observability_sample_every),
        )
        self._heartbeat = MonotonicHeartbeat(
            "vision_worker.loop",
            stall_threshold_sec=float(heartbeat_stall_threshold_sec),
        )
        self._min_analysis_interval_sec = (
            1.0 / self.target_analysis_fps
            if self.target_analysis_fps is not None
            else 0.0
        )
        self._last_analysis_start_time = 0.0
        self._throttled_skip_count = 0
        self._analysis_enabled = True
        self._analysis_suspension_reason = ""
        self._analysis_suspended_loop_count = 0

        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._plugin_lock = threading.Lock()
        self._plugin_switch_commit_lock = threading.Lock()
        self._plugin_cleanup_registry = AsyncResourceCleanupRegistry(
            thread_name="VisionPluginCleanup"
        )
        self._active_plugin_closed = False

        self._latest_result: Optional[VisionResult] = None
        self._event_buffer = deque(maxlen=int(max_event_buffer))

        self._processed_frame_count = 0
        self._none_frame_count = 0
        self._exception_count = 0

        self._last_input_frame_id: Optional[int] = None
        self._internal_frame_id = 0
        self._frame_gap_count = 0
        self._duplicate_frame_skip_count = 0
        self._event_buffer_high_water = 0
        self._events_generated = 0
        self._events_dequeued = 0
        self._preview_events = 0
        self._published_frames = 0
        self._generation = 0
        self._active_recipe_id = str(
            (getattr(self.plugin, "resolved_recipe_snapshot", {}) or {}).get("recipe_id")
            or getattr(self.plugin, "plugin_name", self.plugin.__class__.__name__)
        )
        self._stale_generation_discard_count = 0
        self._discarded_event_count = 0
        self._event_discards = {"reset": 0, "stale_generation": 0, "overflow": 0}
        self._switch_request_counter = 0
        self._pending_plugin_switch = None
        self._claimed_plugin_switches = {}
        self._plugin_switch_results = {}
        self._discard_plugin_switch_results = set()
        self._last_error = ""
        self._fault_tracker = FaultTracker("vision.worker")

        self._fps_start_time = time.monotonic()
        self._fps_frame_count = 0
        self._analysis_fps = 0.0
        self._last_analysis_start_time = 0.0
        self._throttled_skip_count = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @classmethod
    def create_transactional(cls, *args: Any, **kwargs: Any) -> "VisionWorker":
        """Construct one worker while rolling back an already-created plugin."""

        call_args = list(args)
        call_kwargs = dict(kwargs)
        plugin = call_args[1] if len(call_args) > 1 else call_kwargs.get("plugin")
        try:
            if plugin is None:
                registry = call_kwargs.get("plugin_registry") or create_default_registry()
                selected_name = call_kwargs.get("plugin_name") or "legacy_beta"
                plugin = registry.create(
                    selected_name,
                    config=call_kwargs.get("plugin_config"),
                    runtime_mode=call_kwargs.get("plugin_runtime_mode"),
                )
                if len(call_args) > 1:
                    call_args[1] = plugin
                else:
                    call_kwargs["plugin"] = plugin
            return cls(*call_args, **call_kwargs)
        except BaseException as construction_error:  # noqa: BLE001
            try:
                close_plugin = getattr(plugin, "close", None)
                if callable(close_plugin):
                    close_plugin()
            except BaseException as rollback_error:  # noqa: BLE001
                if hasattr(construction_error, "add_note"):
                    construction_error.add_note(
                        "VisionWorker plugin rollback also failed: "
                        f"{rollback_error!r}"
                    )
            raise

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if self._active_plugin_closed:
            raise RuntimeError("VisionWorker cannot restart after plugin resources were closed")

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="VisionWorker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        self._stop_event.set()
        retry_previous_cleanup = self._active_plugin_closed

        if self._thread is not None:
            self._thread.join(timeout=max(0.0, deadline - time.monotonic()))

        stopped = not self.is_running()
        if not stopped:
            return False
        if not self._active_plugin_closed:
            pending_plugins = []
            with self._lock:
                if self._pending_plugin_switch is not None:
                    self._pending_plugin_switch["cancel_event"].set()
                    pending_plugins.append(self._pending_plugin_switch["plugin"])
                    self._pending_plugin_switch = None
                for request in self._claimed_plugin_switches.values():
                    request["cancel_event"].set()
                    pending_plugins.append(request["plugin"])
                self._claimed_plugin_switches.clear()
                self._discard_plugin_switch_results.clear()
            for plugin in pending_plugins:
                self._schedule_plugin_close(plugin)
            with self._plugin_lock:
                active_plugin = self.plugin
            self._active_plugin_closed = self._schedule_plugin_close(active_plugin)
        return self.wait_for_plugin_cleanup(
            timeout=max(0.0, deadline - time.monotonic()),
            retry_failed=retry_previous_cleanup,
        )

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def reset(self) -> None:
        with self._lock:
            # Increment first so any analysis already running under the old
            # generation can finish but can no longer publish into the new point.
            self._generation += 1
            self._latest_result = None
            self._discard_buffered_events_locked()

            self._processed_frame_count = 0
            self._none_frame_count = 0
            self._exception_count = 0
            self._last_error = ""
            self._fault_tracker.clear()

            self._last_input_frame_id = None
            self._internal_frame_id = 0
            self._frame_gap_count = 0

            self._fps_start_time = time.monotonic()
            self._fps_frame_count = 0
            self._analysis_fps = 0.0

            self._last_analysis_start_time = 0.0
            self._throttled_skip_count = 0

        with self._plugin_lock:
            if hasattr(self.plugin, "reset"):
                self.plugin.reset()

    def invalidate_results(self) -> int:
        """Drop old/in-flight output without synchronously resetting a plugin."""

        with self._lock:
            self._generation += 1
            self._latest_result = None
            self._discard_buffered_events_locked()
            self._last_input_frame_id = None
            self._last_error = ""
            return self._generation

    def set_analysis_enabled(self, enabled: bool, *, reason: str = "") -> int:
        """Pause detector work while invalidating outputs from the old boundary."""

        enabled = bool(enabled)
        with self._lock:
            changed = enabled != self._analysis_enabled
            self._analysis_enabled = enabled
            self._analysis_suspension_reason = "" if enabled else str(reason or "paused")
            if changed:
                self._generation += 1
                self._latest_result = None
                self._discard_buffered_events_locked()
                self._last_input_frame_id = None
            return self._generation

    def reset_counting_state(self) -> int:
        """Invalidate in-flight output and reset only plugin tracking/counting."""

        with self._lock:
            self._generation += 1
            self._latest_result = None
            self._discard_buffered_events_locked()
            self._last_input_frame_id = None
            generation = self._generation
        with self._plugin_lock:
            resetter = getattr(self.plugin, "reset_counting_state", None)
            if callable(resetter):
                resetter()
            elif hasattr(self.plugin, "reset"):
                self.plugin.reset()
        return generation

    def switch_plugin(
        self,
        plugin: Any,
        *,
        recipe_id: str = "",
        plugin_prepared: bool = False,
        _cancel_event=None,
    ) -> Dict[str, Any]:
        """Atomically swap a prebuilt plugin and invalidate all in-flight results."""

        self._plugin_cleanup_registry.ensure_accepts_new_work(
            "vision plugin switch",
            additional_cleanup_slots=1,
        )
        validate_plugin(plugin)
        with self._plugin_lock:
            if _cancel_event is not None and _cancel_event.is_set():
                with self._lock:
                    generation = self._generation
                return {
                    "status": "cancelled",
                    "generation": generation,
                    "recipe_id": str(recipe_id),
                    "plugin_name": getattr(
                        plugin, "plugin_name", plugin.__class__.__name__
                    ),
                }
            old_plugin = self.plugin
            if not plugin_prepared and hasattr(plugin, "reset"):
                plugin.reset()
            active_recipe_id = str(
                recipe_id
                or (getattr(plugin, "resolved_recipe_snapshot", {}) or {}).get(
                    "recipe_id"
                )
                or getattr(plugin, "plugin_name", plugin.__class__.__name__)
            )
            if old_plugin is not plugin:
                # Transfer old-plugin cleanup ownership before publishing the
                # replacement. A concurrent cleanup failure therefore leaves
                # the old plugin active instead of leaking it after commit.
                self._schedule_plugin_close(old_plugin)
            with self._lock:
                self._generation += 1
                self.plugin = plugin
                self._active_recipe_id = active_recipe_id
                self._latest_result = None
                self._discard_buffered_events_locked()
                self._last_input_frame_id = None
                self._last_error = ""
                generation = self._generation
        return {
            "generation": generation,
            "recipe_id": self._active_recipe_id,
            "plugin_name": getattr(plugin, "plugin_name", plugin.__class__.__name__),
        }

    def request_plugin_switch(
        self,
        plugin: Any,
        *,
        recipe_id: str = "",
        plugin_prepared: bool = False,
    ) -> int:
        """Queue a swap for the worker's next safe frame boundary."""

        self._plugin_cleanup_registry.ensure_accepts_new_work(
            "vision plugin switch request",
            additional_cleanup_slots=2,
        )
        validate_plugin(plugin)
        cancel_event = threading.Event()
        superseded = None
        with self._lock:
            self._switch_request_counter += 1
            token = self._switch_request_counter
            superseded = self._pending_plugin_switch
            self._pending_plugin_switch = {
                "token": token,
                "plugin": plugin,
                "recipe_id": str(recipe_id),
                "plugin_prepared": bool(plugin_prepared),
                "cancel_event": cancel_event,
            }
        if superseded is not None:
            superseded["cancel_event"].set()
            self._schedule_plugin_close(superseded["plugin"])
        if not self.is_running():
            self._apply_pending_plugin_switch()
        return token

    def poll_plugin_switch(self, token: int) -> Dict[str, Any] | None:
        with self._lock:
            result = self._plugin_switch_results.pop(int(token), None)
        return dict(result) if isinstance(result, dict) else None

    def cancel_plugin_switch_with_status(self, token: int) -> Dict[str, Any]:
        """Cancel only if activation has not committed, and consume stale results."""

        pending = None
        token = int(token)
        with self._plugin_switch_commit_lock:
            with self._lock:
                current = self._pending_plugin_switch
                if current is not None and int(current["token"]) == token:
                    current["cancel_event"].set()
                    pending = current
                    self._pending_plugin_switch = None
                    outcome = {
                        "cancelled": True,
                        "status": "cancelled",
                        "generation": self._generation,
                    }
                else:
                    completed = self._plugin_switch_results.pop(token, None)
                    if completed is not None:
                        return {
                            **dict(completed),
                            "cancelled": str(completed.get("status")) != "active",
                        }
                    claimed = self._claimed_plugin_switches.get(token)
                    if claimed is None:
                        return {"cancelled": False, "status": "not_found"}
                    claimed["cancel_event"].set()
                    self._discard_plugin_switch_results.add(token)
                    outcome = {
                        "cancelled": True,
                        "status": "cancelled",
                        "generation": self._generation,
                    }
        if pending is not None:
            self._schedule_plugin_close(pending["plugin"])
        return outcome

    def cancel_plugin_switch(self, token: int) -> bool:
        return bool(self.cancel_plugin_switch_with_status(token).get("cancelled"))

    def _schedule_plugin_close(self, plugin) -> bool:
        return self._plugin_cleanup_registry.schedule(plugin)

    def wait_for_plugin_cleanup(
        self,
        timeout: float = 2.0,
        *,
        retry_failed: bool = True,
    ) -> bool:
        return self._plugin_cleanup_registry.wait(
            timeout=max(0.0, float(timeout)),
            retry_failed=retry_failed,
        )

    def _apply_pending_plugin_switch(self) -> None:
        with self._plugin_switch_commit_lock:
            with self._lock:
                request = self._pending_plugin_switch
                self._pending_plugin_switch = None
                if request is not None:
                    self._claimed_plugin_switches[int(request["token"])] = request
            if request is None:
                return
            token = int(request["token"])
            cancel_event = request["cancel_event"]
            if cancel_event.is_set():
                self._schedule_plugin_close(request["plugin"])
                result = {
                    "status": "cancelled",
                    "generation": self._generation,
                    "recipe_id": request["recipe_id"],
                }
            else:
                try:
                    result = self.switch_plugin(
                        request["plugin"],
                        recipe_id=request["recipe_id"],
                        plugin_prepared=request["plugin_prepared"],
                        _cancel_event=cancel_event,
                    )
                    if result.get("status") == "cancelled":
                        self._schedule_plugin_close(request["plugin"])
                    else:
                        result["status"] = "active"
                except Exception as exc:
                    self._schedule_plugin_close(request["plugin"])
                    result = {
                        "status": "failed",
                        "generation": self._generation,
                        "recipe_id": request["recipe_id"],
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
            with self._lock:
                self._claimed_plugin_switches.pop(token, None)
                if token in self._discard_plugin_switch_results:
                    self._discard_plugin_switch_results.discard(token)
                else:
                    self._plugin_switch_results[token] = result

    def get_latest_result(self) -> Optional[VisionResult]:
        with self._lock:
            return self._latest_result

    def raw_evidence_cursor(self):
        """Last safe RAW cursor before events which the dataset can still consume.

        Read once at point startup. Published preview events already drained by
        the host are absent. The in-flight analysis follows the last publication.
        """
        with self._lock:
            cursor = getattr(self._latest_result, "frame_id", None)
            for event in self._event_buffer:
                frame_id = getattr(event, "frame_id", None)
                if frame_id is not None and getattr(event, "droplet", None) is not None:
                    previous = int(frame_id) - 1
                    cursor = previous if cursor is None else min(cursor, previous)
            return cursor

    def get_new_events(self):
        with self._lock:
            if not self._event_buffer:
                return []
            events = self._event_buffer
            self._event_buffer = deque(maxlen=events.maxlen)
            self._events_dequeued += len(events)
        return list(events)

    def drain_preview_events(self) -> int:
        """Release preview-only events outside the publisher lock."""
        with self._lock:
            if not self._event_buffer:
                return 0
            events = self._event_buffer
            self._event_buffer = deque(maxlen=events.maxlen)
            self._preview_events += len(events)
        return len(events)

    def _discard_buffered_events_locked(self) -> int:
        discarded = len(self._event_buffer)
        if discarded:
            self._discarded_event_count += discarded
            self._event_discards["reset"] += discarded
            self._event_buffer.clear()
        return discarded

    def get_status(self) -> Dict[str, Any]:
        now_monotonic = time.monotonic()
        observability = {
            "metric_contract": "runtime_phase_a_v1",
            "clock_domain": self.expected_clock_domain,
            "heartbeat": self._heartbeat.snapshot(now_monotonic),
            "stages": self._observability.snapshot(),
            "input_queue": {
                "model": "latest_frame_pull_no_queue",
                "occupancy": None,
                "capacity": None,
                "high_water": None,
            },
        }
        with self._lock:
            return {
                "is_running": self.is_running(),
                "processed_frame_count": self._processed_frame_count,
                "none_frame_count": self._none_frame_count,
                "exception_count": self._exception_count,
                "analysis_fps": self._analysis_fps,
                "frame_gap_count": self._frame_gap_count,
                "duplicate_frame_skip_count": self._duplicate_frame_skip_count,
                "last_input_frame_id": self._last_input_frame_id,
                "latest_result_available": self._latest_result is not None,
                "pending_event_count": len(self._event_buffer),
                "lifetime_processed_frames": self._published_frames,
                "generated_events": self._events_generated,
                "dequeued_events": self._events_dequeued,
                "preview_events": self._preview_events,
                "plugin_name": getattr(self.plugin, "plugin_name", self.plugin.__class__.__name__),
                "active_recipe_id": self._active_recipe_id,
                "generation": self._generation,
                "stale_generation_discard_count": self._stale_generation_discard_count,
                "discarded_event_count": self._discarded_event_count,
                "discarded_events_by_reason": dict(self._event_discards),
                "plugin_switch_pending": bool(
                    self._pending_plugin_switch or self._claimed_plugin_switches
                ),
                "last_error": self._last_error,
                "clock_domain": self.expected_clock_domain,
                "fault": self._fault_tracker.snapshot(),
                "target_analysis_fps": self.target_analysis_fps,
                "throttled_skip_count": self._throttled_skip_count,
                "analysis_enabled": bool(self._analysis_enabled),
                "analysis_suspension_reason": self._analysis_suspension_reason,
                "analysis_suspended_loop_count": self._analysis_suspended_loop_count,
                "event_buffer_capacity": self._event_buffer.maxlen,
                "event_buffer_high_water": self._event_buffer_high_water,
                "plugin_cleanup": self._plugin_cleanup_registry.status(),
                "observability": observability,
            }

    def get_active_recipe_id(self) -> str:
        """Return only the hot-path recipe identity without building status."""

        with self._lock:
            return self._active_recipe_id

    def get_tuning_state(self) -> Dict[str, Any]:
        with self._plugin_lock:
            plugin = self.plugin
            if not isinstance(plugin, VisionTuningCapability):
                return {}
            state = plugin.get_tuning_state()

        return dict(state) if isinstance(state, dict) else {}

    def set_tuning_value(self, key: str, value: Any) -> bool:
        with self._plugin_lock:
            plugin = self.plugin
            if not isinstance(plugin, VisionTuningCapability):
                return False
            return bool(plugin.set_tuning_value(key, value))

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self._heartbeat.beat(time.monotonic())
            try:
                self._apply_pending_plugin_switch()
                with self._lock:
                    analysis_enabled = self._analysis_enabled
                if not analysis_enabled:
                    self._analysis_suspended_loop_count += 1
                    time.sleep(max(self.sleep_when_idle_sec, 0.002))
                    continue
                # ------------------------------------------------------
                # Throttle BEFORE reading from FrameHub.
                #
                # Important:
                # If throttling is done after frame_getter(), VisionWorker
                # still reads/copies latest frames at a very high rate and
                # can slow down FrameHub acquisition.
                # ------------------------------------------------------
                if self._min_analysis_interval_sec > 0:
                    now_perf = time.monotonic()

                    if self._last_analysis_start_time > 0:
                        elapsed_since_last_analysis = now_perf - self._last_analysis_start_time
                        sleep_time = self._min_analysis_interval_sec - elapsed_since_last_analysis

                        if sleep_time > 0:
                            self._throttled_skip_count += 1
                            time.sleep(sleep_time)
                            continue

                    self._last_analysis_start_time = now_perf

                with self._lock:
                    analysis_generation = self._generation

                getter_t0 = time.monotonic() if self.detailed_profiling else 0.0
                packet = self.frame_getter()
                if self.detailed_profiling:
                    getter_t1 = time.monotonic()
                    self._observability.record(
                        "input_getter_ms", (getter_t1 - getter_t0) * 1000.0
                    )
                normalized = self._normalize_frame_packet(packet)

                if normalized is None:
                    self._none_frame_count += 1
                    time.sleep(self.sleep_when_idle_sec)
                    continue

                frame, input_frame_id, timestamp, meta = normalized

                if (
                    self.skip_duplicate_frame_id
                    and input_frame_id is not None
                    and self._last_input_frame_id is not None
                    and input_frame_id == self._last_input_frame_id
                ):
                    with self._lock:
                        self._duplicate_frame_skip_count += 1
                    time.sleep(self.sleep_when_idle_sec)
                    continue

                with self._lock:
                    if analysis_generation != self._generation:
                        self._stale_generation_discard_count += 1
                        continue
                    frame_id = self._make_frame_id(input_frame_id)
                    gap_this_frame = self._update_frame_gap(input_frame_id)

                copy_t0 = time.monotonic() if self.detailed_profiling else 0.0
                if self.copy_frame:
                    frame = frame.copy()
                if self.detailed_profiling:
                    copy_t1 = time.monotonic()
                    self._observability.record(
                        "frame_copy_ms", (copy_t1 - copy_t0) * 1000.0
                    )

                t0 = time.monotonic()

                with self._plugin_lock:
                    result = self.plugin.analyze_frame(
                        frame,
                        calibrator=self.calibrator,
                        frame_id=frame_id,
                        timestamp=timestamp,
                    )
                validate_vision_result(result)
                validate_vision_result_semantics(result)

                analysis_finished = time.monotonic()
                worker_latency_ms = (analysis_finished - t0) * 1000.0
                self._observability.record("analysis_ms", worker_latency_ms)
                self._update_analysis_fps()

                result.frame_id = frame_id
                result.timestamp = timestamp
                result.analysis_fps = self._analysis_fps
                result.frame_gap_count = self._frame_gap_count
                result.meta.setdefault("vision_worker", {})
                clock_domain = require_clock_domain(
                    meta.get("clock_domain"), self.expected_clock_domain
                )
                result.meta["clock_domain"] = clock_domain
                result.meta["vision_worker"].update(
                    {
                        "worker_latency_ms": worker_latency_ms,
                        "gap_this_frame": gap_this_frame,
                        "input_frame_id": input_frame_id,
                        "input_meta": meta,
                        "target_analysis_fps": self.target_analysis_fps,
                        "throttled_skip_count": self._throttled_skip_count,
                        "generation": analysis_generation,
                    }
                )
                for droplet in result.droplets:
                    droplet.meta.setdefault("clock_domain", clock_domain)
                for event in result.events:
                    event.meta.setdefault("clock_domain", clock_domain)
                    if event.droplet is not None:
                        event.droplet.meta.setdefault("clock_domain", clock_domain)

                publish_t0 = time.monotonic() if self.detailed_profiling else 0.0
                # Serialize events before taking the reader lock.
                events = result.to_dataset_events()
                with self._lock:
                    self._events_generated += len(events)
                    if analysis_generation != self._generation:
                        self._stale_generation_discard_count += 1
                        self._discarded_event_count += len(events)
                        self._event_discards["stale_generation"] += len(events)
                        continue
                    self._latest_result = result
                    self._processed_frame_count += 1
                    self._published_frames += 1
                    self._last_error = ""
                    self._fault_tracker.clear()

                    for event in events:
                        if len(self._event_buffer) == self._event_buffer.maxlen:
                            self._discarded_event_count += 1
                            self._event_discards["overflow"] += 1
                        self._event_buffer.append(event)
                        self._event_buffer_high_water = max(
                            self._event_buffer_high_water,
                            len(self._event_buffer),
                        )
                if self.detailed_profiling:
                    publish_finished = time.monotonic()
                    self._observability.record(
                        "publish_ms", (publish_finished - publish_t0) * 1000.0
                    )
                    frame_age_sec = publish_finished - float(timestamp)
                    if math.isfinite(frame_age_sec) and frame_age_sec >= 0.0:
                        self._observability.record(
                            "end_to_end_frame_age_ms", frame_age_sec * 1000.0
                        )

            except Exception as e:
                with self._lock:
                    self._exception_count += 1
                    self._last_error = f"{type(e).__name__}: {e}"
                    self._fault_tracker.report(
                        "vision_analysis_exception",
                        self._last_error,
                        evidence_status="vision_result_rejected",
                        recovery_owner="vision_runtime",
                    )
                print(f"[VisionWorker] ⚠️ Vision thread error: {type(e).__name__}: {e}")
                time.sleep(0.01)

    # ------------------------------------------------------------------
    # FrameHub compatibility
    # ------------------------------------------------------------------
    def _default_frame_getter(self):
        if self.frame_hub is None:
            return None

        if hasattr(self.frame_hub, "get_latest_frame_packet"):
            return self.frame_hub.get_latest_frame_packet()

        if hasattr(self.frame_hub, "get_latest_frame"):
            frame, frame_id, timestamp = self.frame_hub.get_latest_frame()
            return {
                "frame": frame,
                "frame_id": frame_id,
                "timestamp": timestamp,
                "clock_domain": self.expected_clock_domain,
                "compatibility_adapter": "legacy_framehub_tuple",
            }

        if hasattr(self.frame_hub, "read"):
            return self.frame_hub.read()

        raise AttributeError(
            "frame_hub must provide get_latest_frame() or read(), "
            "or you must pass frame_getter=..."
        )

    def _normalize_frame_packet(
        self,
        packet: Any,
    ) -> Optional[Tuple[np.ndarray, Optional[int], float, Dict[str, Any]]]:
        """
        Accept the supported FrameHub return formats:

        frame
        (frame, frame_id)
        (frame, frame_id, timestamp)
        {"frame": frame, "frame_id": id, "timestamp": ts}
        {"raw_frame": frame, "id": id, "ts": ts}
        """
        if packet is None:
            return None

        timestamp = time.monotonic()
        frame_id = None
        meta: Dict[str, Any] = {}

        if isinstance(packet, dict):
            frame = (
                packet.get("frame", None)
                if packet.get("frame", None) is not None
                else packet.get("raw_frame", None)
            )
            if frame is None:
                frame = packet.get("image", None)

            frame_id = packet.get("frame_id", packet.get("id", packet.get("index", None)))
            timestamp = float(packet.get("timestamp", packet.get("ts", packet.get("time", timestamp))))
            meta = dict(packet)
            require_clock_domain(
                meta.get("clock_domain"), self.expected_clock_domain
            )

            if "frame" in meta:
                meta["frame"] = "<ndarray>"
            if "raw_frame" in meta:
                meta["raw_frame"] = "<ndarray>"
            if "image" in meta:
                meta["image"] = "<ndarray>"

            if frame is None:
                return None

            meta["clock_domain"] = self.expected_clock_domain
            return np.asarray(frame), self._to_optional_int(frame_id), timestamp, meta

        if isinstance(packet, tuple):
            if len(packet) == 0:
                return None

            frame = packet[0]

            if len(packet) >= 2:
                if isinstance(packet[1], dict):
                    meta = dict(packet[1])
                    frame_id = meta.get("frame_id", meta.get("id", meta.get("index", None)))
                    timestamp = float(meta.get("timestamp", meta.get("ts", meta.get("time", timestamp))))
                else:
                    frame_id = packet[1]

            if len(packet) >= 3:
                timestamp = float(packet[2])

            if frame is None:
                return None

            declared_domain = meta.get("clock_domain", self.expected_clock_domain)
            require_clock_domain(declared_domain, self.expected_clock_domain)
            inferred_domain = "clock_domain" not in meta
            meta["clock_domain"] = self.expected_clock_domain
            meta["clock_domain_inferred"] = inferred_domain
            return np.asarray(frame), self._to_optional_int(frame_id), timestamp, meta

        meta["clock_domain"] = self.expected_clock_domain
        meta["clock_domain_inferred"] = True
        return np.asarray(packet), None, timestamp, meta

    def _make_frame_id(self, input_frame_id: Optional[int]) -> int:
        if input_frame_id is not None:
            return int(input_frame_id)

        self._internal_frame_id += 1
        return self._internal_frame_id

    def _update_frame_gap(self, input_frame_id: Optional[int]) -> int:
        gap_this_frame = 0

        if input_frame_id is not None:
            if self._last_input_frame_id is not None:
                expected = self._last_input_frame_id + 1
                if input_frame_id > expected:
                    gap_this_frame = input_frame_id - expected
                    self._frame_gap_count += gap_this_frame

            self._last_input_frame_id = input_frame_id

        return gap_this_frame

    def _update_analysis_fps(self) -> None:
        self._fps_frame_count += 1
        now = time.monotonic()
        elapsed = now - self._fps_start_time

        if elapsed >= 1.0:
            self._analysis_fps = self._fps_frame_count / elapsed
            self._fps_frame_count = 0
            self._fps_start_time = now

    def _to_optional_int(self, value):
        if value is None:
            return None

        try:
            return int(value)
        except (TypeError, ValueError):
            return None
