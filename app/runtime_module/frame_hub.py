# runtime_module/frame_hub.py
# -*- coding: utf-8 -*-

"""
FrameHub: asynchronous camera acquisition hub for Chat Droplet.

Goal:
    Decouple camera acquisition from main.py UI / vision / recording loop.

Current design:
    - One background thread continuously calls camera.get_frame().
    - The latest frame is always available to the main loop.
    - A small ring buffer stores recent frames for future replay / async recording.
    - Acquisition FPS is measured independently from UI FPS and vision FPS.
    - The acquisition thread can be paused temporarily for exclusive COMPONENT operations,


Important:
    This module does NOT run vision algorithms.
    This module does NOT write videos.
    This module does NOT control pumps.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional, Tuple

import numpy as np
from numpy.typing import NDArray

from hardware_source.frame_source import FrameSource
from runtime_module.clock_contract import CLOCK_MONOTONIC
from runtime_module.fault_contract import FaultTracker
from runtime_module.runtime_observability import MonotonicHeartbeat, StageMetrics
from runtime_module import route_timing_trace


class FrameHub:
    """
    Background camera acquisition manager.

    Parameters
    ----------
    camera:
        FrameSource implementation providing the required live-frame lifecycle.

    max_buffer_size:
        Number of recent frames stored in memory.
        For 1024x768 BGR:
            1 frame ≈ 2.25 MB
            300 frames ≈ 675 MB
        For 1024x768 gray:
            1 frame ≈ 0.75 MB
            300 frames ≈ 225 MB

    copy_on_read:
        If True, get_latest_frame() returns a copy so downstream code cannot
        accidentally modify FrameHub internal memory.
    """

    def __init__(
        self,
        camera: FrameSource,
        max_buffer_size: int = 300,
        copy_on_read: bool = True,
        name: str = "FrameHub",
        copy_on_capture: bool = True,
        store_recent_buffer: bool = True,
        stall_timeout_sec: float = 1.0,
        detailed_profiling: bool = False,
        observability_sample_capacity: int = 512,
        observability_sample_every: int = 1,
        heartbeat_stall_threshold_sec: float = 0.25,
    ):
        self.camera = camera
        self.max_buffer_size = int(max_buffer_size)
        if self.max_buffer_size < 1:
            raise ValueError("max_buffer_size must be at least 1")
        self.copy_on_read = bool(copy_on_read)
        self.name = str(name)

        self.copy_on_capture = bool(copy_on_capture)
        self.store_recent_buffer = bool(store_recent_buffer)
        self.stall_timeout_sec = max(0.05, float(stall_timeout_sec))
        self.detailed_profiling = bool(detailed_profiling)
        self._observability = StageMetrics(
            (
                "camera_call_ms",
                "no_frame_return_ms",
                "source_delivery_interval_ms",
                "capture_copy_ms",
                "capture_lock_ms",
                "capture_loop_ms",
            ),
            enabled=self.detailed_profiling,
            sample_capacity=int(observability_sample_capacity),
            sample_every=int(observability_sample_every),
        )
        self._heartbeat = MonotonicHeartbeat(
            f"{self.name}.capture_loop",
            stall_threshold_sec=float(heartbeat_stall_threshold_sec),
        )
        self._last_source_delivery_monotonic: float | None = None

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._paused_ack_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._latest_frame: Optional[NDArray[np.generic]] = None
        self._latest_frame_id: int = -1
        self._frame_sequence_counter: int = -1
        self._latest_timestamp: float = 0.0
        self._started_monotonic: float = 0.0
        self._freshness_grace_started: float = 0.0

        self._ring_buffer: Deque[Tuple[int, float, NDArray[np.generic]]] = deque(
            maxlen=self.max_buffer_size
        )

        self._acquired_count_total: int = 0
        self._dropped_none_count: int = 0
        self._exception_count: int = 0
        self._pause_count: int = 0
        self._resume_count: int = 0
        self._ring_buffer_high_water: int = 0
        self._ring_buffer_overwrite_count: int = 0
        self._stale_episode_count: int = 0
        self._stale_episode_active_started: float | None = None
        self._stale_episode_total_completed_sec: float = 0.0
        self._stale_episode_max_sec: float = 0.0

        # FPS windows use the same monotonic clock as captured-frame timestamps.
        self._fps_window_start: float = time.monotonic()
        self._fps_window_count: int = 0
        self._acquisition_fps: float = 0.0

        self._last_exception_message: str = ""
        self._fault_tracker = FaultTracker("camera.frame_hub")

        # Lightweight profiling for acquisition-loop diagnostics.
        # These values are updated once per FPS window, not every get_info() call.
        self._profile_window_count: int = 0
        self._profile_get_frame_ms_sum: float = 0.0
        self._profile_copy_ms_sum: float = 0.0
        self._profile_lock_ms_sum: float = 0.0
        self._profile_loop_ms_sum: float = 0.0

        self._profile_get_frame_ms_avg: float = 0.0
        self._profile_copy_ms_avg: float = 0.0
        self._profile_lock_ms_avg: float = 0.0
        self._profile_loop_ms_avg: float = 0.0

    def start(self) -> bool:
        """Start background acquisition thread."""
        if self._thread is not None and self._thread.is_alive():
            return True

        self._stop_event.clear()
        self._pause_event.clear()
        self._paused_ack_event.clear()
        self._reset_fps_window()
        self._started_monotonic = time.monotonic()
        self._freshness_grace_started = self._started_monotonic
        self._last_source_delivery_monotonic = None
        with self._lock:
            # A restarted source must not publish a frame retained from the
            # previous run.  Keep the sequence counter monotonic so the first
            # post-restart frame cannot masquerade as an old host frame ID.
            self._latest_frame = None
            self._latest_frame_id = -1
            self._latest_timestamp = 0.0
            self._ring_buffer.clear()

        self._thread = threading.Thread(target=self._capture_loop, name=self.name, daemon=True)
        self._thread.start()
        print(f"[FrameHub] ✅ Acquisition thread started: {self.name}")
        return True

    def stop(self, timeout: float = 2.0) -> bool:
        """Stop background acquisition thread.

        Returns True only after the thread is confirmed stopped.
        """
        self._stop_event.set()
        self._pause_event.clear()

        thread = self._thread
        if thread is None:
            self._paused_ack_event.clear()
            print("[FrameHub] 🛑 Acquisition thread stopped.")
            return True

        thread.join(timeout=timeout)

        if thread.is_alive():
            print("[FrameHub] ⚠️ Timed out waiting for the acquisition thread to stop.")
            return False

        self._thread = None
        stopped_at = time.monotonic()
        with self._lock:
            self._capture_stale_before_transition_locked(stopped_at)
            self._finish_stale_episode_locked(stopped_at)
        self._paused_ack_event.clear()
        print("[FrameHub] 🛑 Acquisition thread stopped.")
        return True

    def pause(self, timeout: float = 1.0) -> bool:
        """
        Temporarily pause camera.get_frame() calls from the background thread.


        The function waits until the capture loop acknowledges the pause.
        """
        if not self.is_running():
            return True

        self._pause_event.set()
        self._pause_count += 1

        deadline = time.perf_counter() + float(timeout)
        while time.perf_counter() < deadline:
            if self._paused_ack_event.is_set():
                print("[FrameHub] ⏸️ Acquisition thread paused.")
                return True
            time.sleep(0.002)

        print("[FrameHub] ⚠️ Acquisition pause timed out; exclusive COMPONENT operation will still be attempted.")
        return False

    def resume(self) -> bool:
        """Resume camera acquisition after pause()."""
        self._pause_event.clear()
        self._paused_ack_event.clear()
        self._resume_count += 1
        self._reset_fps_window()
        resumed_at = time.monotonic()
        with self._lock:
            self._capture_stale_before_transition_locked(resumed_at)
            self._finish_stale_episode_locked(resumed_at)
        self._freshness_grace_started = resumed_at
        self._last_source_delivery_monotonic = None
        print("[FrameHub] ▶️ Acquisition thread resumed.")
        return True

    def _capture_loop(self) -> None:
        while not self._stop_event.is_set():
            loop_t0 = time.monotonic()
            self._heartbeat.beat(loop_t0)

            if self._pause_event.is_set():
                self._paused_ack_event.set()
                time.sleep(0.005)
                continue

            self._paused_ack_event.clear()

            try:
                get_t0 = time.monotonic() if self.detailed_profiling else 0.0
                trace_get = route_timing_trace.begin()
                frame = self.camera.get_frame()
                route_timing_trace.end("camera_get_frame", trace_get)
                get_frame_ms = 0.0
                if self.detailed_profiling:
                    get_frame_ms = (time.monotonic() - get_t0) * 1000.0
                    self._observability.record("camera_call_ms", get_frame_ms)

                if frame is None:
                    self._dropped_none_count += 1
                    if self.detailed_profiling:
                        self._observability.record("no_frame_return_ms", get_frame_ms)
                        self._observability.record(
                            "capture_loop_ms",
                            (time.monotonic() - loop_t0) * 1000.0,
                        )
                    time.sleep(0.001)
                    continue

                # This timestamp is shared with pressure telemetry and the
                # profiling stages below in the same monotonic clock domain.
                now = time.monotonic()
                if (
                    self.detailed_profiling
                    and self._last_source_delivery_monotonic is not None
                ):
                    self._observability.record(
                        "source_delivery_interval_ms",
                        (now - self._last_source_delivery_monotonic) * 1000.0,
                    )
                if self.detailed_profiling:
                    self._last_source_delivery_monotonic = now

                copy_t0 = time.monotonic() if self.detailed_profiling else 0.0

                # Safe mode:
                #     copy_on_capture=True keeps FrameHub memory isolated from camera buffers.
                #
                # High-speed mode:
                #     copy_on_capture=False avoids an extra full-frame copy in the
                #     acquisition thread. This is suitable when the camera source already

                trace_copy = route_timing_trace.begin()
                if self.copy_on_capture:
                    stored_frame = frame.copy()
                else:
                    stored_frame = frame
                route_timing_trace.end("capture_copy", trace_copy)

                copy_ms = 0.0
                if self.detailed_profiling:
                    copy_ms = (time.monotonic() - copy_t0) * 1000.0
                    self._observability.record("capture_copy_ms", copy_ms)

                lock_t0 = time.monotonic() if self.detailed_profiling else 0.0

                trace_lock = route_timing_trace.begin()
                with self._lock:
                    route_timing_trace.end("capture_lock_wait", trace_lock)
                    previous_freshness_reference = max(
                        float(self._latest_timestamp),
                        float(self._freshness_grace_started),
                    )
                    previous_was_stale = bool(
                        previous_freshness_reference > 0.0
                        and now - previous_freshness_reference
                        > self.stall_timeout_sec
                    )
                    if previous_was_stale:
                        self._begin_stale_episode_locked(
                            previous_freshness_reference + self.stall_timeout_sec
                        )
                        self._finish_stale_episode_locked(now)
                    self._frame_sequence_counter += 1
                    self._latest_frame_id = self._frame_sequence_counter
                    frame_id = self._latest_frame_id

                    self._latest_frame = stored_frame
                    self._latest_timestamp = now

                    if self.store_recent_buffer:
                        if len(self._ring_buffer) == self.max_buffer_size:
                            self._ring_buffer_overwrite_count += 1
                        self._ring_buffer.append((frame_id, now, stored_frame))
                        self._ring_buffer_high_water = max(
                            self._ring_buffer_high_water,
                            len(self._ring_buffer),
                        )

                    self._acquired_count_total += 1
                    self._fps_window_count += 1
                    self._last_exception_message = ""
                    self._fault_tracker.clear()

                    if self.detailed_profiling:
                        loop_t1 = time.monotonic()
                        self._profile_window_count += 1
                        self._profile_get_frame_ms_sum += get_frame_ms
                        self._profile_copy_ms_sum += copy_ms
                        self._profile_lock_ms_sum += (loop_t1 - lock_t0) * 1000.0
                        self._profile_loop_ms_sum += (loop_t1 - loop_t0) * 1000.0

                    dt = now - self._fps_window_start
                    if dt >= 1.0:
                        instant_fps = self._fps_window_count / dt

                        if self._acquisition_fps <= 0:
                            self._acquisition_fps = instant_fps
                        else:
                            self._acquisition_fps = 0.8 * self._acquisition_fps + 0.2 * instant_fps

                        if self._profile_window_count > 0:
                            n = float(self._profile_window_count)
                            self._profile_get_frame_ms_avg = self._profile_get_frame_ms_sum / n
                            self._profile_copy_ms_avg = self._profile_copy_ms_sum / n
                            self._profile_lock_ms_avg = self._profile_lock_ms_sum / n
                            self._profile_loop_ms_avg = self._profile_loop_ms_sum / n

                        self._fps_window_start = now
                        self._fps_window_count = 0

                        self._profile_window_count = 0
                        self._profile_get_frame_ms_sum = 0.0
                        self._profile_copy_ms_sum = 0.0
                        self._profile_lock_ms_sum = 0.0
                        self._profile_loop_ms_sum = 0.0

                if self.detailed_profiling:
                    lock_t1 = time.monotonic()
                    self._observability.record(
                        "capture_lock_ms", (lock_t1 - lock_t0) * 1000.0
                    )
                    self._observability.record(
                        "capture_loop_ms", (lock_t1 - loop_t0) * 1000.0
                    )

            except Exception as e:
                self._exception_count += 1
                self._last_exception_message = str(e)
                self._fault_tracker.report(
                    "camera_acquisition_exception",
                    str(e),
                    evidence_status="frame_delivery_unknown",
                    recovery_owner="camera_runtime",
                )
                print(f"[FrameHub] ⚠️ Acquisition thread error: {e}")
                if self.detailed_profiling:
                    self._observability.record(
                        "capture_loop_ms", (time.monotonic() - loop_t0) * 1000.0
                    )
                time.sleep(0.01)

    def get_latest_frame(
        self,
    ) -> Tuple[Optional[NDArray[np.generic]], int, float]:
        """
        Return latest frame.

        Returns
        -------
        frame:
            Latest frame or None.

        frame_id:
            Monotonically increasing frame id.

        timestamp:
            monotonic timestamp when the frame entered FrameHub.

        Notes
        -----
        The frame copy is intentionally done outside the lock.

        This keeps the acquisition thread from being blocked by a full-frame
        numpy copy when VisionWorker or UI frequently reads the latest frame.
        """
        with self._lock:
            if self._latest_frame is None:
                return None, -1, 0.0

            frame_ref = self._latest_frame
            frame_id = self._latest_frame_id
            timestamp = self._latest_timestamp

        if self.copy_on_read:
            frame = frame_ref.copy()
        else:
            frame = frame_ref

        return frame, frame_id, timestamp

    def get_latest_frame_packet(self) -> Dict[str, Any]:
        """Return an explicit cross-thread packet with a declared clock domain."""

        frame, frame_id, timestamp = self.get_latest_frame()
        return {
            "frame": frame,
            "frame_id": frame_id,
            "timestamp": timestamp,
            "clock_domain": CLOCK_MONOTONIC,
            "source": self.name,
        }

    def get_frame_by_id(
        self,
        frame_id: int,
        *,
        copy_frame: bool = True,
    ) -> Optional[NDArray[np.generic]]:
        """Return the retained capture frame for an exact FrameHub frame ID.

        The live UI uses ``copy_frame=False`` only as an immutable source for
        the renderer, which performs its own display copy. The lookup scans at
        most the bounded recent-frame buffer and never waits for a future frame.
        """

        target_id = int(frame_id)
        frame_ref: Optional[NDArray[np.generic]] = None
        with self._lock:
            if self._latest_frame_id == target_id:
                frame_ref = self._latest_frame
            elif self.store_recent_buffer:
                for buffered_id, _timestamp, buffered_frame in reversed(
                    self._ring_buffer
                ):
                    if buffered_id == target_id:
                        frame_ref = buffered_frame
                        break

        if frame_ref is None:
            return None
        return frame_ref.copy() if copy_frame else frame_ref

    def recent_after(self, last_id: int, max_count: int):
        """Borrow only unseen ring entries, oldest first. Readers must not mutate them."""
        batch = []
        with self._lock:
            for item in reversed(self._ring_buffer):
                if item[0] <= last_id or (max_count > 0 and len(batch) >= max_count):
                    break
                batch.append(item)
        batch.reverse()
        return batch

    def get_recent_frames(self, max_count: Optional[int] = None, copy_frames: bool = True):
        """
        Return recent frames from ring buffer.

        Used later for replay, async raw saving, or debugging.
        """
        with self._lock:
            items = list(self._ring_buffer)

        if max_count is not None:
            items = items[-int(max_count):]

        if not copy_frames:
            return items

        return [(fid, ts, frame.copy()) for fid, ts, frame in items]

    def get_info(self) -> Dict[str, Any]:
        """Return FrameHub status plus camera info when available."""
        return self._snapshot(health_only=False)

    def get_live_health(self) -> Dict[str, Any]:
        """Evaluate freshness on every poll without fetching device metadata."""
        return self._snapshot(health_only=True)

    def _snapshot(self, *, health_only: bool) -> Dict[str, Any]:
        now_monotonic = time.monotonic()
        stage_snapshot = None if health_only else self._observability.snapshot()
        heartbeat_snapshot = None if health_only else self._heartbeat.snapshot(now_monotonic)
        running = self.is_running()
        paused = self.is_paused()
        with self._lock:
            latest_timestamp = float(self._latest_timestamp)
            freshness_reference = max(
                latest_timestamp,
                float(self._freshness_grace_started),
            )
            latest_frame_age_sec = (
                None
                if latest_timestamp <= 0.0
                else max(0.0, now_monotonic - latest_timestamp)
            )
            freshness_age_sec = (
                None
                if freshness_reference <= 0.0
                else max(0.0, now_monotonic - freshness_reference)
            )
            stale = bool(
                running
                and not paused
                and freshness_age_sec is not None
                and freshness_age_sec > self.stall_timeout_sec
            )
            stale_episode_started = False
            if stale:
                stale_episode_started = self._begin_stale_episode_locked(
                    freshness_reference + self.stall_timeout_sec
                )
            else:
                self._finish_stale_episode_locked(now_monotonic)
            stale_active_duration_sec = (
                None
                if self._stale_episode_active_started is None
                else max(
                    0.0,
                    now_monotonic - self._stale_episode_active_started,
                )
            )
            stale_max_duration_sec = max(
                self._stale_episode_max_sec,
                stale_active_duration_sec or 0.0,
            )
            if stale and stale_episode_started:
                fault = self._fault_tracker.report(
                    "camera_frame_stale",
                    f"No fresh frame within {self.stall_timeout_sec:.3f}s",
                    evidence_status="capture_interrupted_partial",
                    recovery_owner="operator",
                )
            else:
                fault = None if health_only else self._fault_tracker.snapshot()
            if not running:
                health_state = "STOPPED"
            elif paused:
                health_state = "PAUSED"
            elif stale:
                health_state = "STALE"
            elif self._latest_frame is None:
                health_state = "STARTING"
            else:
                health_state = "RUNNING"
            if health_only:
                return {"framehub_health_state": health_state, "framehub_is_stale": stale}
            reported_fps = 0.0 if stale else float(self._acquisition_fps)
            info = {
                "framehub_acquisition_fps": round(reported_fps, 2),
                "framehub_historical_acquisition_fps": round(
                    float(self._acquisition_fps), 2
                ),
                "framehub_total_frames": int(self._acquired_count_total),
                "framehub_latest_frame_id": int(self._latest_frame_id),
                "framehub_latest_frame_age_sec": (
                    None
                    if latest_frame_age_sec is None
                    else round(latest_frame_age_sec, 4)
                ),
                "framehub_freshness_age_sec": (
                    None
                    if freshness_age_sec is None
                    else round(freshness_age_sec, 4)
                ),
                "framehub_stall_timeout_sec": float(self.stall_timeout_sec),
                "framehub_is_stale": stale,
                "framehub_health_state": health_state,
                "framehub_buffer_size": int(len(self._ring_buffer)),
                "framehub_max_buffer_size": int(self.max_buffer_size),
                "framehub_buffer_high_water": int(self._ring_buffer_high_water),
                "framehub_buffer_overwrite_count": int(
                    self._ring_buffer_overwrite_count
                ),
                "framehub_stale_episode_count": int(self._stale_episode_count),
                "framehub_stale_episode_active_duration_sec": (
                    None
                    if stale_active_duration_sec is None
                    else round(stale_active_duration_sec, 6)
                ),
                "framehub_stale_episode_total_completed_sec": round(
                    self._stale_episode_total_completed_sec, 6
                ),
                "framehub_stale_episode_max_sec": round(
                    stale_max_duration_sec, 6
                ),
                "framehub_none_frame_count": int(self._dropped_none_count),
                "framehub_exception_count": int(self._exception_count),
                "framehub_last_exception": self._last_exception_message,
                "clock_domain": CLOCK_MONOTONIC,
                "fault": fault,
                "framehub_is_paused": paused,
                "framehub_pause_count": int(self._pause_count),
                "framehub_resume_count": int(self._resume_count),
                "framehub_copy_on_capture": bool(self.copy_on_capture),
                "framehub_copy_on_read": bool(self.copy_on_read),
                "framehub_detailed_profiling_enabled": self.detailed_profiling,
                "framehub_profile_get_frame_ms_avg": round(float(self._profile_get_frame_ms_avg), 3),
                "framehub_profile_copy_ms_avg": round(float(self._profile_copy_ms_avg), 3),
                "framehub_profile_lock_ms_avg": round(float(self._profile_lock_ms_avg), 3),
                "framehub_profile_loop_ms_avg": round(float(self._profile_loop_ms_avg), 3),
            }

        info["observability"] = {
            "metric_contract": "runtime_phase_a_v1",
            "clock_domain": CLOCK_MONOTONIC,
            "heartbeat": heartbeat_snapshot,
            "stages": stage_snapshot,
            "ring_buffer": {
                "occupancy": info["framehub_buffer_size"],
                "capacity": info["framehub_max_buffer_size"],
                "high_water": info["framehub_buffer_high_water"],
                "overwrite_count": info["framehub_buffer_overwrite_count"],
            },
            "source_delivery": {
                "frame_id_evidence": "unavailable_legacy_frame_source",
                "frame_id_gap_count": None,
                "duplicate_count": None,
                "stale_age_sec": info["framehub_latest_frame_age_sec"],
            },
            "stale_episodes": {
                "count": info["framehub_stale_episode_count"],
                "active_duration_sec": info[
                    "framehub_stale_episode_active_duration_sec"
                ],
                "total_completed_sec": info[
                    "framehub_stale_episode_total_completed_sec"
                ],
                "max_duration_sec": info["framehub_stale_episode_max_sec"],
            },
        }

        if hasattr(self.camera, "get_info"):
            try:
                camera_info = self.camera.get_info()
                if isinstance(camera_info, dict):
                    info["camera_info"] = camera_info
            except Exception as e:
                info["camera_info_error"] = str(e)

        return info

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def _reset_fps_window(self) -> None:
        with self._lock:
            self._fps_window_start = time.monotonic()
            self._fps_window_count = 0
            self._profile_window_count = 0
            self._profile_get_frame_ms_sum = 0.0
            self._profile_copy_ms_sum = 0.0
            self._profile_lock_ms_sum = 0.0
            self._profile_loop_ms_sum = 0.0

            self._profile_get_frame_ms_avg = 0.0
            self._profile_copy_ms_avg = 0.0
            self._profile_lock_ms_avg = 0.0
            self._profile_loop_ms_avg = 0.0

    def _begin_stale_episode_locked(self, started_at: float) -> bool:
        if self._stale_episode_active_started is not None:
            return False
        self._stale_episode_active_started = float(started_at)
        self._stale_episode_count += 1
        return True

    def _capture_stale_before_transition_locked(self, now: float) -> None:
        freshness_reference = max(
            float(self._latest_timestamp),
            float(self._freshness_grace_started),
        )
        if (
            freshness_reference > 0.0
            and float(now) - freshness_reference > self.stall_timeout_sec
        ):
            self._begin_stale_episode_locked(
                freshness_reference + self.stall_timeout_sec
            )

    def _finish_stale_episode_locked(self, finished_at: float) -> None:
        if self._stale_episode_active_started is None:
            return
        duration = max(
            0.0,
            float(finished_at) - self._stale_episode_active_started,
        )
        self._stale_episode_total_completed_sec += duration
        self._stale_episode_max_sec = max(self._stale_episode_max_sec, duration)
        self._stale_episode_active_started = None
