import csv
import math
import queue
import threading
import time
from runtime_module import route_timing_trace
from pathlib import Path

import cv2

from data_module.video_frame_timeline_sidecar import ensure_video_frame_timeline
from runtime_module.fault_contract import FaultTracker
from runtime_module.runtime_observability import MonotonicHeartbeat, StageMetrics


class _ObservedQueue(queue.Queue):
    """Queue insertion that returns occupancy under Queue's own mutex."""

    def put_nowait_with_size(self, item):
        with self.not_full:
            if self.maxsize > 0 and self._qsize() >= self.maxsize:
                raise queue.Full
            self._put(item)
            occupancy = self._qsize()
            self.unfinished_tasks += 1
            self.not_empty.notify()
            return occupancy


class AsyncVideoWriter:
    """
    Asynchronous OpenCV VideoWriter.

    Purpose:
        Move cv2.VideoWriter.write() away from the main/UI loop.

    Notes:
        - This does not magically remove CPU load from video encoding.
        - It only prevents the main loop from blocking on write().
        - If encoding/writing is slower than incoming frames, frames may be dropped.
        - Dropped frame count must be treated as metadata, not ignored.
    """

    STATE_CREATED = "CREATED"
    STATE_STARTING = "STARTING"
    STATE_READY = "READY"
    STATE_FAILED = "FAILED"
    STATE_STOPPING = "STOPPING"
    STATE_STOPPED = "STOPPED"

    def __init__(
        self,
        output_path,
        fps,
        frame_size,
        is_color=True,
        fourcc="mp4v",
        max_queue_size=256,
        resize_mode="strict",
        drop_policy="drop_new",
        name="AsyncVideoWriter",
        detailed_profiling=False,
        observability_sample_capacity=512,
        observability_sample_every=1,
        heartbeat_stall_threshold_sec=0.5,
        write_observer=None,
        presentation_clock=False,
    ):
        self.output_path = str(output_path)
        self.fps = float(fps)
        self.frame_size = tuple(frame_size)  # (width, height)
        self.is_color = bool(is_color)
        self.fourcc = fourcc
        self.max_queue_size = int(max_queue_size)
        self.resize_mode = resize_mode
        self.drop_policy = drop_policy
        self.name = name
        self.detailed_profiling = bool(detailed_profiling)
        if write_observer is not None and not callable(write_observer):
            raise TypeError("write_observer must be callable or None")
        self.write_observer = write_observer
        self.presentation_clock = bool(presentation_clock)
        self.presentation_origin = None
        self.stop_requested_at = None
        self._last_presentation_item = None
        self.presentation_repeat_count = 0
        self.presentation_coalesced_count = 0
        self.presentation_gap = None
        self._abort_event = threading.Event()

        if not math.isfinite(self.fps) or self.fps <= 0.0:
            raise ValueError(f"fps must be finite and positive, got {fps!r}")
        if len(self.frame_size) != 2 or any(int(value) <= 0 for value in self.frame_size):
            raise ValueError(f"frame_size must contain two positive values, got {frame_size!r}")
        if self.max_queue_size < 1:
            raise ValueError(
                f"max_queue_size must be at least 1, got {max_queue_size!r}"
            )

        self._queue = _ObservedQueue(maxsize=self.max_queue_size)
        self._observability = StageMetrics(
            (
                "enqueue_copy_ms",
                "dequeue_block_ms",
                "queue_residence_ms",
                "prepare_ms",
                "write_ms",
            ),
            enabled=self.detailed_profiling,
            sample_capacity=int(observability_sample_capacity),
            sample_every=int(observability_sample_every),
        )
        self._heartbeat = MonotonicHeartbeat(
            f"{self.name}.writer_loop",
            stall_threshold_sec=float(heartbeat_stall_threshold_sec),
        )
        self._queue_high_water = 0
        self._metrics_lock = threading.Lock()
        self._thread = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._finished_event = threading.Event()
        self._state_lock = threading.Lock()
        self._writer = None
        self._state = self.STATE_CREATED

        self.submitted_count = 0
        self.written_count = 0
        self.dropped_count = 0
        self.aborted_count = 0
        self.rejected_size_count = 0
        self.error_count = 0
        self.timeline_error_count = 0
        self.observer_error_count = 0
        self.cleanup_error_count = 0
        self.last_cleanup_error = None
        self.last_error = None
        self._fault_tracker = FaultTracker(f"recorder.{self.name}")
        self.frame_timeline_path = ""

        self.start_time = None
        self.stop_time = None

    def start(self, timeout=3.0, *, defer_cleanup=False):
        if self._thread is not None and self._thread.is_alive():
            if self.is_ready():
                return True
            raise RuntimeError(f"{self.name} is already starting or stopping")
        if self.start_time is not None:
            raise RuntimeError(
                f"{self.name} is single-use; create a new writer for a new session"
            )

        Path(self.output_path).parent.mkdir(parents=True, exist_ok=True)

        self.start_time = time.monotonic()
        self.stop_time = None
        self._stop_event.clear()
        self._ready_event.clear()
        self._finished_event.clear()
        self._set_state(self.STATE_STARTING)

        self._thread = threading.Thread(
            target=self._worker_loop,
            name=self.name,
            daemon=True,
        )
        self._thread.start()

        if not self._ready_event.wait(timeout=max(0.01, float(timeout))):
            self._record_failure(
                f"Writer readiness timeout after {float(timeout):.2f}s: {self.output_path}"
            )
            if not defer_cleanup:
                self.stop(wait=True, timeout=1.0)
            raise RuntimeError(self.last_error)

        if not self.is_ready():
            if not defer_cleanup:
                self.stop(wait=True, timeout=1.0)
            raise RuntimeError(self.last_error or f"Failed to start writer: {self.output_path}")

        return True

    def write(self, frame, frame_id=None, timestamp=None):
        """
        Submit one frame to the async writer.

        This method is non-blocking.
        """
        return self._submit(frame, frame_id, timestamp, copy=True)

    def write_owned(self, frame, frame_id, timestamp):
        """Transfer a fresh, detached image. Nobody may mutate it after submission."""
        if not frame.flags.owndata or not frame.flags.c_contiguous:
            raise ValueError("owned video frame must have a private contiguous allocation")
        return self._submit(frame, frame_id, timestamp, copy=False)

    def _submit(self, frame, frame_id, timestamp, *, copy):
        if frame is None:
            return False

        if self._thread is None or not self.is_ready():
            return False

        if self.resize_mode == "strict":
            h, w = frame.shape[:2]
            expected_w, expected_h = self.frame_size

            if (w, h) != (expected_w, expected_h):
                with self._metrics_lock:
                    self.rejected_size_count += 1
                return False

        copy_t0 = time.monotonic() if self.detailed_profiling else 0.0
        frame_copy = frame.copy() if copy else frame
        if self.detailed_profiling:
            self._observability.record(
                "enqueue_copy_ms", (time.monotonic() - copy_t0) * 1000.0
            )
        item = {
            "presentation_monotonic": time.monotonic(),
            "frame": frame_copy,
            "frame_id": frame_id,
            "timestamp": timestamp if timestamp is not None else time.monotonic(),
            "enqueued_monotonic_ns": (
                time.monotonic_ns() if self.write_observer is not None else None
            ),
            "enqueued_monotonic": (
                time.monotonic() if self.detailed_profiling else None
            ),
        }

        try:
            with self._metrics_lock:
                occupancy = self._queue.put_nowait_with_size(item)
                self.submitted_count += 1
                self._queue_high_water = max(
                    self._queue_high_water,
                    occupancy,
                )
            return True

        except queue.Full:
            if self.drop_policy == "drop_oldest":
                removed_oldest = False
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                    removed_oldest = True
                except queue.Empty:
                    pass
                if removed_oldest:
                    with self._metrics_lock:
                        self.dropped_count += 1

                try:
                    with self._metrics_lock:
                        occupancy = self._queue.put_nowait_with_size(item)
                        self.submitted_count += 1
                        self._queue_high_water = max(
                            self._queue_high_water,
                            occupancy,
                        )
                    return True
                except queue.Full:
                    with self._metrics_lock:
                        self.dropped_count += 1
                    return False

            with self._metrics_lock:
                self.dropped_count += 1
            return False

    def abort_presentation(self, reason):
        """Cancel abnormal fill/drain work without losing the active sink owner."""
        self._abort_event.set()
        self._stop_event.set()
        self._record_failure(str(reason))

    def stop(self, wait=True, timeout=3.0):
        thread = self._thread
        if thread is None:
            if self.get_state() not in {self.STATE_FAILED, self.STATE_STOPPED}:
                self._set_state(self.STATE_STOPPED)
            return True

        if self.stop_requested_at is None:
            self.stop_requested_at = time.monotonic()
        self._stop_event.set()
        if self.get_state() != self.STATE_FAILED:
            self._set_state(self.STATE_STOPPING)

        if thread.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                # The worker also exits when stop is requested and the queue drains.
                # Never block the caller merely to insert a sentinel.
                pass

        if wait and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout)))

        if thread.is_alive() and wait:
            self._record_failure(
                f"Writer stop timeout after {float(timeout):.2f}s: {self.output_path}"
            )
            self.stop_time = time.monotonic()
            return False
        if thread.is_alive():
            return False

        self._thread = None
        self._drain_pending_items()
        self.stop_time = time.monotonic()
        if self.get_state() != self.STATE_FAILED:
            self._set_state(self.STATE_STOPPED)
        return True

    def get_state(self):
        with self._state_lock:
            return self._state

    def is_ready(self):
        return self.get_state() == self.STATE_READY

    def is_failed(self):
        return self.get_state() == self.STATE_FAILED

    def get_status(self):
        with self._metrics_lock:
            submitted_count = self.submitted_count
            written_count = self.written_count
            dropped_count = self.dropped_count
            aborted_count = self.aborted_count
            rejected_size_count = self.rejected_size_count
            error_count = self.error_count
            timeline_error_count = self.timeline_error_count
            observer_error_count = self.observer_error_count
            cleanup_error_count = self.cleanup_error_count
            last_cleanup_error = self.last_cleanup_error
            queue_high_water = self._queue_high_water
            last_error = self.last_error
        elapsed = None
        effective_write_fps = 0.0

        if self.start_time is not None:
            end_time = self.stop_time if self.stop_time is not None else time.monotonic()
            elapsed = max(1e-6, end_time - self.start_time)
            effective_write_fps = written_count / elapsed

        return {
            "name": self.name,
            "state": self.get_state(),
            "ready": self.is_ready(),
            "failed": self.is_failed(),
            "worker_alive": bool(
                self._thread is not None and self._thread.is_alive()
            ),
            "output_path": self.output_path,
            "fps": self.fps,
            "frame_size": self.frame_size,
            "is_color": self.is_color,
            "queue_size": self._queue.qsize(),
            "max_queue_size": self.max_queue_size,
            "queue_high_water": queue_high_water,
            "submitted_count": submitted_count,
            "written_count": written_count,
            "dropped_count": dropped_count,
            "aborted_count": aborted_count,
            "rejected_size_count": rejected_size_count,
            "error_count": error_count,
            "timeline_error_count": timeline_error_count,
            "observer_error_count": observer_error_count,
            "cleanup_error_count": cleanup_error_count,
            "last_cleanup_error": last_cleanup_error,
            "last_error": last_error,
            "fault": self._fault_tracker.snapshot(),
            "effective_write_fps": effective_write_fps,
            "presentation_clock": self.presentation_clock,
            "presentation_origin_monotonic": self.presentation_origin,
            "presentation_stop_monotonic": self.stop_requested_at,
            "presentation_repeat_count": self.presentation_repeat_count,
            "presentation_gap": self.presentation_gap,
            "presentation_coalesced_count": self.presentation_coalesced_count,
            "playback_duration_sec": written_count / self.fps,

            "frame_timeline_path": self.frame_timeline_path,
            "observability": {
                "metric_contract": "runtime_phase_a_v1",
                "clock_domain": "monotonic",
                "heartbeat": self._heartbeat.snapshot(),
                "stages": self._observability.snapshot(),
                "queue": {
                    "occupancy": self._queue.qsize(),
                    "capacity": self.max_queue_size,
                    "high_water": queue_high_water,
                    "drop_count": dropped_count,
                    "aborted_count": aborted_count,
                    "error_count": error_count,
                    "timeline_error_count": timeline_error_count,
                    "observer_error_count": observer_error_count,
                    "cleanup_error_count": cleanup_error_count,
                },
            },
        }

    def _worker_loop(self):
        try:
            from config.user_storage import writable_path
            writable_path(self.output_path)
            fourcc_factory = cv2.__dict__["VideoWriter_fourcc"]
            fourcc = fourcc_factory(*self.fourcc)

            self._writer = cv2.VideoWriter(
                self.output_path,
                fourcc,
                self.fps,
                self.frame_size,
                self.is_color,
            )

            if not self._writer.isOpened():
                self._record_failure(f"Failed to open VideoWriter: {self.output_path}")
                return

            try:
                timeline_path = ensure_video_frame_timeline(self.output_path)
                self.frame_timeline_path = str(timeline_path)
            except Exception as exc:
                self._record_failure(f"frame_timeline_open_failed: {exc!r}")
                return

            if self._stop_event.is_set() or self.is_failed():
                return
            with timeline_path.open("a", newline="", encoding="utf-8") as timeline_handle:
                timeline_writer = csv.writer(timeline_handle)
                if self._stop_event.is_set() or self.is_failed():
                    return
                # Readiness means both the video sink and its mandatory frame
                # timeline are open.  Publishing READY any earlier can turn a
                # sidecar setup failure into false success.
                self.presentation_origin = time.monotonic()
                self._set_state(self.STATE_READY)
                self._ready_event.set()
                while True:
                    if self._abort_event.is_set():
                        break
                    self._heartbeat.beat(time.monotonic())
                    queue_t0 = time.monotonic() if self.detailed_profiling else 0.0
                    try:
                        item = self._queue.get(timeout=0.05)
                    except queue.Empty:
                        if self.detailed_profiling:
                            self._observability.record(
                                "dequeue_block_ms",
                                (time.monotonic() - queue_t0) * 1000.0,
                            )
                        if self._stop_event.is_set():
                            break
                        continue

                    if self.detailed_profiling:
                        self._observability.record(
                            "dequeue_block_ms",
                            (time.monotonic() - queue_t0) * 1000.0,
                        )

                    if item is None:
                        self._queue.task_done()
                        break

                    try:
                        for sample in self._presentation_samples(item):
                            self._write_timeline_frame(sample, timeline_writer, timeline_handle)
                    except Exception:
                        break
                    finally:
                        self._queue.task_done()
                if self.presentation_clock and not self.is_failed():
                    for sample in self._presentation_samples(None):
                        self._write_timeline_frame(sample, timeline_writer, timeline_handle)

        except Exception as exc:
            if not self.is_failed():
                self._record_failure(f"writer_runtime_failed: {exc!r}")
        finally:
            release_error = None
            if self._writer is not None:
                try:
                    self._writer.release()
                except Exception as exc:
                    release_error = exc
                self._writer = None
            self._drain_pending_items()
            if release_error is not None:
                with self._metrics_lock:
                    self.cleanup_error_count += 1
                    self.last_cleanup_error = (
                        f"writer_release_failed: {release_error!r}"
                    )
                    last_cleanup_error = self.last_cleanup_error
                if not self.is_failed():
                    self._record_failure(last_cleanup_error)
            if not self._ready_event.is_set():
                if self.get_state() != self.STATE_FAILED:
                    self._record_failure(
                        f"Writer exited before readiness: {self.output_path}"
                    )
                self._ready_event.set()
            if self.get_state() != self.STATE_FAILED:
                self._set_state(self.STATE_STOPPED)
            self._finished_event.set()

    def _write_timeline_frame(self, item, timeline_writer, timeline_handle):
        video_written = False
        timeline_recorded = False
        try:
            if self._writer is None:
                raise RuntimeError("video sink is not open")
            if self.detailed_profiling:
                enqueued_monotonic = item.get("enqueued_monotonic")
                if isinstance(enqueued_monotonic, (int, float)):
                    self._observability.record(
                        "queue_residence_ms",
                        max(
                            0.0,
                            time.monotonic()
                            - float(enqueued_monotonic),
                        )
                        * 1000.0,
                    )
            frame = item["frame"]
            prepare_t0 = (
                time.monotonic() if self.detailed_profiling else 0.0
            )
            frame = self._prepare_frame_for_writer(frame)
            if self.detailed_profiling:
                self._observability.record(
                    "prepare_ms",
                    (time.monotonic() - prepare_t0) * 1000.0,
                )
            write_t0 = (
                time.monotonic() if self.detailed_profiling else 0.0
            )
            write_started_ns = (
                time.monotonic_ns()
                if self.write_observer is not None
                else None
            )
            trace_write = route_timing_trace.begin()
            self._writer.write(frame)
            route_timing_trace.end("video_encode_write", trace_write, writer=self.name)
            write_finished_ns = (
                time.monotonic_ns()
                if self.write_observer is not None
                else None
            )
            video_written = True
            if self.detailed_profiling:
                self._observability.record(
                    "write_ms",
                    (time.monotonic() - write_t0) * 1000.0,
                )
            with self._metrics_lock:
                video_frame_index = self.written_count
                self.written_count += 1
            timestamp_ns = _seconds_to_ns(item.get("timestamp"))
            timeline_writer.writerow(
                [
                    video_frame_index,
                    "" if item.get("frame_id") is None else int(item["frame_id"]),
                    "" if timestamp_ns is None else timestamp_ns,
                    round(video_frame_index / self.fps, 9),
                ]
            )
            timeline_recorded = True
            if self.write_observer is not None:
                self.write_observer(
                    {
                        "writer_name": self.name,
                        "video_frame_index": video_frame_index,
                        "source_frame_id": item.get("frame_id"),
                        "source_timestamp_monotonic_ns": timestamp_ns,
                        "enqueue_timestamp_monotonic_ns": item.get(
                            "enqueued_monotonic_ns"
                        ),
                        "write_call_start_monotonic_ns": write_started_ns,
                        "write_call_end_monotonic_ns": write_finished_ns,
                        "observed_monotonic_ns": time.monotonic_ns(),
                    }
                )
            if (video_frame_index + 1) % 64 == 0:
                timeline_handle.flush()
        except Exception as exc:
            if video_written and timeline_recorded:
                with self._metrics_lock:
                    self.observer_error_count += 1
                operation = "write_observer_failed"
            elif video_written:
                with self._metrics_lock:
                    self.timeline_error_count += 1
                operation = "timeline_write_failed"
            else:
                with self._metrics_lock:
                    self.aborted_count += 1
                operation = "frame_write_failed"
            self._record_failure(f"{operation}: {exc!r}")
            raise

    def _presentation_samples(self, item):
        """Constant-rate media slots use presentation time, not source-camera FPS.

        Repeat the last displayed image across gaps. Its original frame ID and
        camera timestamp remain unchanged in every timeline row. RAW bypasses
        this function's resampling branch entirely.
        """
        if not self.presentation_clock:
            if item is not None and not self._abort_event.is_set():
                yield item
            return
        origin = float(self.presentation_origin or self.start_time or 0.0)
        target_time = float(self.stop_requested_at or origin) if item is None else float(item['presentation_monotonic'])
        previous_time = float(self._last_presentation_item['presentation_monotonic']) if self._last_presentation_item is not None else origin
        # A missing source interval cannot become a continuous scientific record.
        # Reuse the existing camera-stale limit, not a new science threshold.
        from config import Config
        if target_time - previous_time > float(Config.CAMERA_STALL_TIMEOUT_SEC):
            self.presentation_gap = dict(start_monotonic=previous_time, end_monotonic=target_time,
                                         last_source_frame_id=None if self._last_presentation_item is None else self._last_presentation_item.get('frame_id'))
            self.abort_presentation('presentation_gap: source interval exceeds camera-stale limit')
            return
        if self._abort_event.is_set():
            return
        if item is None:
            target = math.ceil(max(0.0, float(self.stop_requested_at or origin) - origin) * self.fps)
            while self._last_presentation_item is not None and self.written_count < target:
                if self._abort_event.is_set():
                    return
                self.presentation_repeat_count += 1
                yield self._last_presentation_item
            return
        slot = math.floor(max(0.0, float(item["presentation_monotonic"]) - origin) * self.fps)
        previous = self._last_presentation_item or item
        while self.written_count < slot:
            if self._abort_event.is_set():
                return
            self.presentation_repeat_count += 1
            yield previous
        if self.written_count == slot:
            yield item
        else:
            self.presentation_coalesced_count += 1
        self._last_presentation_item = item

    def _set_state(self, state):
        with self._state_lock:
            self._state = str(state)

    def _record_failure(self, message):
        with self._metrics_lock:
            self.error_count += 1
            self.last_error = str(message)
        self._fault_tracker.report(
            "video_writer_failed",
            self.last_error,
            evidence_status="partial_video_retained",
            recovery_owner="recording_runtime",
        )
        self._set_state(self.STATE_FAILED)
        self._ready_event.set()

    def _drain_pending_items(self):
        aborted = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            else:
                if item is not None:
                    aborted += 1
                self._queue.task_done()
        with self._metrics_lock:
            self.aborted_count += aborted
        return aborted

    def _prepare_frame_for_writer(self, frame):
        expected_w, expected_h = self.frame_size
        h, w = frame.shape[:2]

        if (w, h) != (expected_w, expected_h):
            if self.resize_mode == "resize":
                frame = cv2.resize(frame, (expected_w, expected_h), interpolation=cv2.INTER_AREA)
            else:
                raise ValueError(
                    f"Frame size mismatch: got {(w, h)}, expected {(expected_w, expected_h)}"
                )

        if self.is_color:
            if frame.ndim == 2:
                frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        else:
            if frame.ndim == 3:
                frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        return frame


def _seconds_to_ns(value):
    try:
        return int(round(float(value) * 1_000_000_000.0))
    except (TypeError, ValueError):
        return None
