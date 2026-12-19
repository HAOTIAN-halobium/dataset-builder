# runtime_module/raw_record_worker.py
# -*- coding: utf-8 -*-

"""
RawRecordWorker: record RAW-live video directly from FrameHub.

Purpose
-------
The previous RAW-live path submitted frames from main.py. That limited RAW-live
recording to the main loop FPS because main.py also runs vision, UI, pump logic,
and event handling.

This worker pulls frames directly from FrameHub's ring buffer and submits them to
AsyncVideoWriter from its own thread. It is intended for raw-view live evidence
recording, not for UI replay.

Important
---------
This is still not the highest-grade scientific evidence. It is encoded video.

"""

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT

import json
from runtime_module.storage_protection import persist_recorder_metadata
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

import numpy as np

from runtime_module.async_video_writer import AsyncVideoWriter
from runtime_module.runtime_observability import MonotonicHeartbeat, StageMetrics
from data_module.video_frame_timeline_sidecar import move_video_frame_timeline


class RawRecordWorker:
    """
    Record frames from FrameHub independently of the main loop.

    This class intentionally mimics the old VideoRecorder-like API used by
    main.py:
        start(...)
        stop()
        is_recording
        write_frame(...)  # compatibility no-op

    The frame source is FrameHub, not write_frame().
    """

    def __init__(
        self,
        frame_hub: Any,
        output_dir: str = str(ACQUISITION_ROOT / "videos"),
        *,
        default_resize_policy: str = "strict",
        write_metadata: bool = True,
        name: str = "RawRecordWorker",
        poll_interval_sec: float = 0.002,
        max_batch_frames: int = 120,
        max_queue_size: int = 1024,
        detailed_profiling: bool = False,
        observability_sample_capacity: int = 512,
        observability_sample_every: int = 1,
        heartbeat_stall_threshold_sec: float = 0.5,
    ):
        self.frame_hub = frame_hub
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.default_resize_policy = str(default_resize_policy).lower()
        self.write_metadata = bool(write_metadata)
        self.name = str(name)
        self.poll_interval_sec = float(poll_interval_sec)
        self.max_batch_frames = int(max_batch_frames)
        self.max_queue_size = int(max_queue_size)
        self.detailed_profiling = bool(detailed_profiling)
        self.observability_sample_capacity = int(observability_sample_capacity)
        self.observability_sample_every = int(observability_sample_every)
        self.heartbeat_stall_threshold_sec = float(heartbeat_stall_threshold_sec)
        self._observability = StageMetrics(
            ("framehub_batch_get_ms", "writer_submit_ms", "poll_cycle_ms"),
            enabled=self.detailed_profiling,
            sample_capacity=self.observability_sample_capacity,
            sample_every=self.observability_sample_every,
        )
        self._heartbeat = MonotonicHeartbeat(
            f"{self.name}.raw_pull_loop",
            stall_threshold_sec=self.heartbeat_stall_threshold_sec,
        )

        self.writer: Optional[AsyncVideoWriter] = None
        self.is_recording = False

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

        self.current_filename = ""
        self.current_filepath = ""
        self.mode = "raw_live"
        self.target_fps = 0.0
        self.frame_size: Tuple[int, int] = (0, 0)
        self.resize_policy = self.default_resize_policy
        self.source_fps = None
        self.extra_metadata: Dict[str, Any] = {}
        self.add_real_fps_suffix = True
        self.codec = "MJPG"
        self.is_color = False
        self.start_time = 0.0
        self.stop_time = 0.0
        self._start_monotonic = 0.0
        self._stop_monotonic = 0.0

        self.worker_submitted_count = 0
        self.worker_duplicate_skip_count = 0
        self.worker_frame_gap_count = 0
        self.worker_poll_count = 0
        self.worker_exception_count = 0
        self.worker_last_exception = ""
        self.first_frame_id = None
        self.last_frame_id = None
        self._last_consumed_frame_id = -1
        self.last_recording_status: Dict[str, Any] = {}

    def start(
        self,
        filename: str,
        target_fps: float,
        frame_size: Tuple[int, int],
        *,
        mode: str = "raw_live",
        resize_policy: Optional[str] = None,
        codec: str = "MJPG",
        source_fps: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        evidence_cursor: Optional[int] = None,
        add_real_fps_suffix: bool = True,
        overwrite: bool = False,
        is_color: Optional[bool] = None,
    ) -> str:
        if getattr(self, 'pending_metadata', None):
            raise RuntimeError('Previous video metadata is pending; review storage recovery before recording again')
        if (
            self.is_recording
            or self.writer is not None
            or self._thread is not None
        ):
            self.stop()

        target_w, target_h = int(frame_size[0]), int(frame_size[1])
        if target_w <= 0 or target_h <= 0:
            raise ValueError(f"Invalid frame_size: {frame_size}")

        policy = str(resize_policy or self.default_resize_policy).lower()
        if policy not in ["strict", "resize"]:
            raise ValueError(f"RawRecordWorker only supports strict/resize, got: {policy}")

        codec = str(codec or "MJPG")
        filename = self._normalize_raw_filename(filename, codec)
        filepath = self.output_dir / filename
        if not overwrite:
            filepath = self._make_unique_path(filepath)

        latest_frame, latest_id, _ = self.frame_hub.get_latest_frame()
        if is_color is None:
            if latest_frame is not None:
                inferred_is_color = bool(getattr(latest_frame, "ndim", 0) == 3)
            else:
                inferred_is_color = True
        else:
            inferred_is_color = bool(is_color)

        writer = AsyncVideoWriter(
            output_path=str(filepath),
            fps=float(target_fps),
            frame_size=(target_w, target_h),
            is_color=inferred_is_color,
            fourcc=codec,
            max_queue_size=self.max_queue_size,
            resize_mode=policy,
            drop_policy="drop_new",
            name=f"{self.name}-{mode}",
            detailed_profiling=self.detailed_profiling,
            observability_sample_capacity=self.observability_sample_capacity,
            observability_sample_every=self.observability_sample_every,
            heartbeat_stall_threshold_sec=self.heartbeat_stall_threshold_sec,
        )
        self.current_filename = filepath.name
        self.current_filepath = str(filepath)
        self.mode = str(mode)
        self.target_fps = float(target_fps)
        self.frame_size = (target_w, target_h)
        self.resize_policy = policy
        self.source_fps = float(source_fps) if source_fps is not None else None
        self.extra_metadata = dict(metadata or {})
        self.add_real_fps_suffix = bool(add_real_fps_suffix)
        self.codec = codec
        self.is_color = inferred_is_color
        self.last_recording_status = {}
        self.writer = writer

        evidence_owned = self.extra_metadata.get("recording_scope") in {"initialization", "conditioning"}
        try:
            if evidence_owned:
                writer.start(timeout=3.0, defer_cleanup=True)
            else:
                writer.start(timeout=3.0)
        except Exception:
            if evidence_owned:
                # The pressure owner must request zero before any blocking drain.
                self.is_recording = False
                raise
            stopped_cleanly = writer.stop(wait=True, timeout=1.0)
            self.last_recording_status = writer.get_status()
            if stopped_cleanly:
                self.writer = None
            self.is_recording = False
            raise

        self.worker_submitted_count = 0
        self.worker_duplicate_skip_count = 0
        self.worker_frame_gap_count = 0
        self.worker_poll_count = 0
        self.worker_exception_count = 0
        self.worker_last_exception = ""
        self.first_frame_id = None
        self.last_frame_id = None

        # Include the evidence of pending events during encoder setup. Never reset
        # detection or drop events to fit a later movie boundary.
        self._last_consumed_frame_id = int(latest_id) if latest_id is not None else -1
        if evidence_cursor is not None and -1 <= evidence_cursor < self._last_consumed_frame_id:
            self.extra_metadata["writer_open_frame_id"] = self._last_consumed_frame_id
            self.extra_metadata["evidence_cursor"] = int(evidence_cursor)
            self._last_consumed_frame_id = int(evidence_cursor)

        self.start_time = time.time()
        self._start_monotonic = time.monotonic()
        self._stop_monotonic = 0.0
        self.stop_time = 0.0
        self._stop_event.clear()
        self.is_recording = bool(writer.is_ready())
        if not self.is_recording:
            raise RuntimeError(f"RAW recorder did not become ready: {filepath}")

        self._thread = threading.Thread(
            target=self._worker_loop,
            name=self.name,
            daemon=True,
        )
        self._thread.start()

        print(
            f"\n[RawRecordWorker] 🔴 Starting independent RAW-live recording: {filepath}\n"
            f"                  fps={self.target_fps:.2f} | size={self.frame_size} | "
            f"codec={self.codec} | is_color={self.is_color} | policy={self.resize_policy}\n"
            f"                  framehub_start_id={self._last_consumed_frame_id}"
        )

        return str(filepath)

    def write_frame(self, frame, frame_id=None, timestamp=None):
        """
        Compatibility no-op.

        RAW-live frames are pulled directly from FrameHub by this worker.
        main.py may still call write_frame() during migration; we deliberately
        ignore it to avoid duplicate writes.
        """
        return False

    def request_stop(self) -> None:
        """Revoke raw frame pulling before non-blocking writer drain."""
        self._stop_event.set()
        # A pull already in progress may still submit its final batch. Closing
        # the writer first races those submissions and can silently drop them.
        if self.writer is not None and (self._thread is None or not self._thread.is_alive()):
            self.writer.stop(wait=False)

    def stop_ready(self) -> bool:
        return bool((self._thread is None or not self._thread.is_alive())
                    and (self.writer is None or self.writer.stop(wait=False)))

    def stop(self, wait: bool = True) -> Optional[str]:
        if not self.is_recording and self.writer is None:
            return None

        self._stop_event.set()
        if self._thread is not None:
            if wait and self._thread.is_alive():
                self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                raise RuntimeError(
                    "RAW frame-pull worker did not stop within the ownership timeout; "
                    "recording handles were preserved"
                )
            self._thread = None

        self.stop_time = time.time()
        self._stop_monotonic = time.monotonic()

        writer_status = {}
        old_path = Path(self.current_filepath)
        final_path = old_path

        if self.writer is not None:
            stopped_cleanly = self.writer.stop(wait=wait, timeout=3.0)
            writer_status = self.writer.get_status()
            writer_status["stopped_cleanly"] = bool(stopped_cleanly)
            writer_status["recording_outcome"] = self._recording_outcome(
                writer_status
            )
            self.last_recording_status = dict(writer_status)
            if not stopped_cleanly:
                raise RuntimeError(
                    "RAW video writer did not stop within the ownership timeout; "
                    "the active writer handle and original path were preserved"
                )
            self.writer = None

        real_fps = float(writer_status.get("effective_write_fps", 0.0))

        if self.add_real_fps_suffix and old_path.exists():
            stem = re.sub(r"_RealFPS_[0-9.]+$", "", old_path.stem)
            candidate = old_path.with_name(f"{stem}_RealFPS_{real_fps:.1f}{old_path.suffix}")
            candidate = self._make_unique_path(candidate)
            try:
                old_path.rename(candidate)
                final_path = candidate
            except Exception as exc:
                print(f"[RawRecordWorker] ⚠️ File rename failed; keeping the original filename: {exc}")
                final_path = old_path

        try:
            frame_timeline_path = move_video_frame_timeline(old_path, final_path)
            if frame_timeline_path is not None:
                writer_status["frame_timeline_path"] = str(frame_timeline_path)
        except Exception as exc:
            print(f"[RawRecordWorker] ⚠️ Frame timeline rename failed; keeping the original sidecar: {exc}")

        self.is_recording = False
        self.current_filename = final_path.name
        self.current_filepath = str(final_path)

        if self.write_metadata:
            metadata = self._build_metadata(final_path, writer_status)
            persist_recorder_metadata(self, final_path.with_suffix(".metadata.json"), metadata)

        print(
            f"[RawRecordWorker] ⏹️ RAW-live recording stopped: {final_path.name}\n"
            f"                  worker_submitted={self.worker_submitted_count} | "
            f"written={writer_status.get('written_count', 0)} | "
            f"writer_dropped={writer_status.get('dropped_count', 0)} | "
            f"frame_gap_count={self.worker_frame_gap_count} | "
            f"real_write_fps={real_fps:.2f}\n"
        )

        return final_path.name

    def get_status(self) -> Dict[str, Any]:
        writer_status = self.writer.get_status() if self.writer is not None else {}
        return {
            "name": self.name,
            "is_recording": self.is_active(),
            "current_filepath": self.current_filepath,
            "target_fps": self.target_fps,
            "frame_size": list(self.frame_size),
            "codec": self.codec,
            "is_color": self.is_color,
            "worker_submitted_count": int(self.worker_submitted_count),
            "worker_duplicate_skip_count": int(self.worker_duplicate_skip_count),
            "worker_frame_gap_count": int(self.worker_frame_gap_count),
            "worker_poll_count": int(self.worker_poll_count),
            "worker_exception_count": int(self.worker_exception_count),
            "worker_last_exception": self.worker_last_exception,
            "first_frame_id": self.first_frame_id,
            "last_frame_id": self.last_frame_id,
            "writer_status": writer_status,
            "last_recording_status": dict(self.last_recording_status),
            "observability": {
                "metric_contract": "runtime_phase_a_v1",
                "clock_domain": "monotonic",
                "heartbeat": self._heartbeat.snapshot(),
                "stages": self._observability.snapshot(),
            },
        }

    def is_active(self) -> bool:
        return bool(
            self.is_recording
            and self._thread is not None
            and self._thread.is_alive()
            and self.writer is not None
            and self.writer.is_ready()
        )

    def _worker_loop(self) -> None:
        recent_after: Optional[Callable[[int, int], Iterable[Tuple[int, float, Any]]]] = getattr(
            self.frame_hub, "recent_after", None
        )
        while not self._stop_event.is_set():
            poll_t0 = time.monotonic() if self.detailed_profiling else 0.0
            self._heartbeat.beat(time.monotonic())
            try:
                self.worker_poll_count += 1

                get_t0 = time.monotonic() if self.detailed_profiling else 0.0
                if callable(recent_after):
                    items = recent_after(self._last_consumed_frame_id, self.max_batch_frames)
                else:
                    items = self.frame_hub.get_recent_frames(
                        max_count=self.max_batch_frames,
                        copy_frames=False,
                    )
                if self.detailed_profiling:
                    self._observability.record(
                        "framehub_batch_get_ms",
                        (time.monotonic() - get_t0) * 1000.0,
                    )

                wrote_any = False
                for frame_id, timestamp, frame in items:
                    frame_id = int(frame_id)

                    if frame_id <= self._last_consumed_frame_id:
                        self.worker_duplicate_skip_count += 1
                        continue

                    if self._last_consumed_frame_id >= 0 and frame_id > self._last_consumed_frame_id + 1:
                        self.worker_frame_gap_count += frame_id - self._last_consumed_frame_id - 1

                    ok = False
                    if self.writer is not None:
                        submit_t0 = (
                            time.monotonic() if self.detailed_profiling else 0.0
                        )
                        ok = self.writer.write(frame, frame_id=frame_id, timestamp=timestamp)
                        if self.detailed_profiling:
                            self._observability.record(
                                "writer_submit_ms",
                                (time.monotonic() - submit_t0) * 1000.0,
                            )

                    if self.writer is not None and self.writer.is_failed():
                        self.worker_exception_count += 1
                        self.worker_last_exception = str(
                            self.writer.get_status().get("last_error") or "writer_failed"
                        )
                        self._stop_event.set()
                        break

                    if ok:
                        self.worker_submitted_count += 1
                        if self.first_frame_id is None:
                            self.first_frame_id = frame_id
                        self.last_frame_id = frame_id

                    self._last_consumed_frame_id = frame_id
                    wrote_any = True

                if not wrote_any:
                    time.sleep(self.poll_interval_sec)

                if self.detailed_profiling:
                    self._observability.record(
                        "poll_cycle_ms", (time.monotonic() - poll_t0) * 1000.0
                    )

            except Exception as exc:
                self.worker_exception_count += 1
                self.worker_last_exception = repr(exc)
                print(f"[RawRecordWorker] ⚠️ worker loop exception: {exc}")
                if self.detailed_profiling:
                    self._observability.record(
                        "poll_cycle_ms", (time.monotonic() - poll_t0) * 1000.0
                    )
                time.sleep(0.01)

        # Asynchronous writer failure may stop this thread before the caller
        # invokes stop().  Status must not continue advertising RAW recording
        # as active after its only submission worker has exited.
        self.is_recording = False

    @staticmethod
    def _recording_outcome(status: Dict[str, Any]) -> str:
        if bool(status.get("failed")) or int(status.get("error_count", 0)) > 0:
            return "failed_partial"
        if int(status.get("written_count", 0)) <= 0:
            return "empty"
        return "completed"

    def _build_metadata(self, final_path: Path, writer_status: Dict[str, Any]) -> Dict[str, Any]:
        elapsed = 0.0
        if self._start_monotonic > 0:
            end = (
                self._stop_monotonic
                if self._stop_monotonic > 0
                else time.monotonic()
            )
            elapsed = max(0.0, end - self._start_monotonic)

        framehub_info = {}
        if hasattr(self.frame_hub, "get_info"):
            try:
                framehub_info = self.frame_hub.get_info()
            except Exception as exc:
                framehub_info = {"framehub_info_error": repr(exc)}

        metadata = {
            "record_type": "raw_live_worker_video",
            "created_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": self.mode,
            "filename": final_path.name,
            "path": str(final_path),
            "container_fps": self.target_fps,
            "source_fps": self.source_fps,
            "frame_size": list(self.frame_size),
            "codec": self.codec,
            "is_color_writer": bool(self.is_color),
            "resize_policy": self.resize_policy,
            "duration_sec": elapsed,
            "timing_note": "framehub_ring_buffer_worker_not_hardware_timestamp",
            "raw_worker_status": {
                "worker_submitted_count": int(self.worker_submitted_count),
                "worker_duplicate_skip_count": int(self.worker_duplicate_skip_count),
                "worker_frame_gap_count": int(self.worker_frame_gap_count),
                "worker_poll_count": int(self.worker_poll_count),
                "worker_exception_count": int(self.worker_exception_count),
                "worker_last_exception": self.worker_last_exception,
                "first_frame_id": self.first_frame_id,
                "last_frame_id": self.last_frame_id,
            },
            "async_writer_status": writer_status,
            "framehub_info_at_stop": framehub_info,
            "extra": self.extra_metadata,
        }
        return metadata

    def _normalize_raw_filename(self, filename: str, codec: str) -> str:
        filename = self._sanitize_filename(filename)
        stem, ext = os.path.splitext(filename)

        # MJPG is safest as AVI. If caller still passes .mp4, normalize to .avi
        # and record the actual filename in metadata.
        if codec.upper() == "MJPG" and ext.lower() != ".avi":
            ext = ".avi"

        return stem + ext

    def _sanitize_filename(self, filename: str) -> str:
        filename = str(filename).strip()
        if not filename:
            filename = f"raw_live_{time.strftime('%H%M%S')}.avi"

        stem, ext = os.path.splitext(filename)
        if not ext:
            ext = ".avi"

        stem = re.sub(r"[\\/:*?\"<>|]+", "_", stem)
        stem = re.sub(r"\s+", "_", stem).strip("._")
        if not stem:
            stem = f"raw_live_{time.strftime('%H%M%S')}"

        return stem + ext

    def _make_unique_path(self, path: Path) -> Path:
        path = Path(path)
        if not path.exists():
            return path

        for i in range(1, 10000):
            candidate = path.with_name(f"{path.stem}_{i:03d}{path.suffix}")
            if not candidate.exists():
                return candidate

        raise RuntimeError(f"Unable to create unique filename for {path}")
