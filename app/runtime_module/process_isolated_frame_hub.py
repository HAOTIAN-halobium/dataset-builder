"""Optional camera-process isolation with bounded latest-frame shared memory.

The legacy :class:`FrameHub` remains the production default.  This candidate
keeps the selected camera adapter/COMPONENT in one spawned child process and exposes
the existing FrameHub read/lifecycle surface to parent-process consumers.
Vision, UI, recording, Dataset and pump code never enter the child.
"""

from __future__ import annotations

import importlib
import json
import math
import multiprocessing as mp
import statistics
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from typing import Any, cast

import numpy as np
from numpy.typing import NDArray

from runtime_module.frame_hub import FrameHub

PROCESS_ISOLATION_SCHEMA = "process-isolated-frame-hub-v1"
DEFAULT_SOURCE_FACTORY_PATH = (
    "hardware_source.camera_factory:create_camera_source_from_spec"
)


def _resolve_factory(path: str) -> Callable[[Mapping[str, Any]], Any]:
    module_name, separator, attribute_name = str(path).partition(":")
    if not separator or not module_name or not attribute_name:
        raise ValueError("source factory path must use 'module:attribute'")
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute_name)
    if not callable(factory):
        raise TypeError(f"source factory is not callable: {path}")
    return factory


def _send_child_event(connection: Any, event: str, **details: Any) -> None:
    connection.send(
        {
            "schema_version": PROCESS_ISOLATION_SCHEMA,
            "event": str(event),
            "captured_monotonic": time.monotonic(),
            "details": details,
        }
    )


def _receive_child_command(connection: Any) -> dict[str, Any] | None:
    if not connection.poll():
        return None
    value = connection.recv()
    return value if isinstance(value, dict) else None


def _counter_value(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        return int(value)
    return 0


def _positive_finite_timeout(value: object, name: str) -> float:
    try:
        converted = float(cast(Any, value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if not math.isfinite(converted) or converted <= 0.0:
        raise ValueError(f"{name} must be a finite positive number")
    return converted


def _camera_child_main(
    connection: Any,
    source_spec: dict[str, Any],
    source_factory_path: str,
    slot_locks: Sequence[Any],
    metadata_lock: Any,
    published_sequence: Any,
    published_slot: Any,
    published_capture_monotonic: Any,
    slot_sequences: Any,
    new_frame_event: Any,
    stop_event: Any,
    startup_timeout_sec: float,
) -> None:
    """Spawn-safe child entry.  It imports only the selected source factory."""

    source = None
    shared_segments: list[SharedMemory] = []
    acquired_count = 0
    none_count = 0
    exception_count = 0
    publish_count = 0
    publish_drop_count = 0
    sequence = -1
    paused = False
    # Acquisition may fault while its resources still retire cooperatively.
    # This flag represents cleanup integrity only, not acquisition outcome.
    clean_close = True
    close_error = ""
    started_at = time.monotonic()
    status_window_started = started_at
    status_window_acquired = 0

    try:
        factory = _resolve_factory(source_factory_path)
        source = factory(source_spec)
        if not source.start():
            _send_child_event(
                connection,
                "START_FAILED",
                reason="frame source start() returned false",
            )
            return

        first_frame: NDArray[np.generic] | None = None
        first_capture_monotonic = 0.0
        deadline = time.monotonic() + float(startup_timeout_sec)
        while not stop_event.is_set() and time.monotonic() < deadline:
            command = _receive_child_command(connection)
            if command and command.get("command") == "STOP":
                stop_event.set()
                break
            candidate = source.get_frame()
            candidate_captured = time.monotonic()
            if candidate is None:
                none_count += 1
                time.sleep(0.001)
                continue
            first_frame = np.ascontiguousarray(np.asarray(candidate))
            first_capture_monotonic = candidate_captured
            break

        if stop_event.is_set():
            return
        if first_frame is None:
            _send_child_event(
                connection,
                "START_FAILED",
                reason="no valid first frame before startup timeout",
                none_count=none_count,
            )
            return
        if first_frame.dtype.hasobject or first_frame.nbytes <= 0:
            raise TypeError("camera frame dtype/size cannot be shared safely")

        shape = tuple(int(value) for value in first_frame.shape)
        dtype_text = first_frame.dtype.str
        frame_nbytes = int(first_frame.nbytes)
        _send_child_event(
            connection,
            "FORMAT_REQUEST",
            shape=list(shape),
            dtype=dtype_text,
            frame_nbytes=frame_nbytes,
        )

        format_ready: dict[str, Any] | None = None
        deadline = time.monotonic() + float(startup_timeout_sec)
        while not stop_event.is_set() and time.monotonic() < deadline:
            if not connection.poll(0.05):
                continue
            command = connection.recv()
            if not isinstance(command, dict):
                continue
            if command.get("command") == "STOP":
                stop_event.set()
                break
            if command.get("command") == "FORMAT_READY":
                format_ready = command
                break
        if stop_event.is_set():
            return
        if format_ready is None:
            raise TimeoutError("parent did not acknowledge shared-memory format")

        names = format_ready.get("shared_memory_names")
        if not isinstance(names, list) or len(names) != len(slot_locks):
            raise ValueError("parent returned an invalid shared-memory slot list")
        shared_segments = [SharedMemory(name=str(name), create=False) for name in names]
        shared_views = [
            np.ndarray(shape, dtype=np.dtype(dtype_text), buffer=segment.buf)
            for segment in shared_segments
        ]

        try:
            camera_info = source.get_info()
        except Exception as exc:  # noqa: BLE001 - optional vendor status boundary
            camera_info = {"source_info_error": f"{type(exc).__name__}: {exc}"}
        _send_child_event(
            connection,
            "STARTED",
            process_id=mp.current_process().pid,
            camera_info=camera_info if isinstance(camera_info, dict) else {},
            shape=list(shape),
            dtype=dtype_text,
            frame_nbytes=frame_nbytes,
        )

        pending_frame: NDArray[np.generic] | None = first_frame
        pending_capture_monotonic = first_capture_monotonic
        next_slot = 0
        while not stop_event.is_set():
            while connection.poll():
                command = connection.recv()
                if not isinstance(command, dict):
                    continue
                command_name = str(command.get("command", "")).upper()
                if command_name == "STOP":
                    stop_event.set()
                    break
                if command_name == "SNAPSHOT_STATUS":
                    _send_child_event(
                        connection,
                        "STATUS_SNAPSHOT",
                        request_id=str(command.get("request_id", "")),
                        acquired_count=acquired_count,
                        none_count=none_count,
                        exception_count=exception_count,
                        publish_count=publish_count,
                        publish_drop_count=publish_drop_count,
                        last_published_sequence=sequence,
                        paused=paused,
                    )
                if command_name == "PAUSE":
                    paused = True
                    _send_child_event(
                        connection,
                        "PAUSED",
                        last_published_sequence=sequence,
                    )
                elif command_name == "RESUME":
                    paused = False
                    _send_child_event(connection, "RESUMED")
            if stop_event.is_set():
                break
            if paused:
                time.sleep(0.005)
                continue

            capture_monotonic = time.monotonic()
            if pending_frame is None:
                raw_frame = source.get_frame()
                capture_monotonic = time.monotonic()
                if raw_frame is None:
                    none_count += 1
                    time.sleep(0.001)
                    continue
                frame = np.ascontiguousarray(np.asarray(raw_frame))
            else:
                frame = pending_frame
                pending_frame = None
                capture_monotonic = pending_capture_monotonic

            acquired_count += 1
            status_window_acquired += 1
            if tuple(frame.shape) != shape or frame.dtype.str != dtype_text:
                raise ValueError(
                    "camera frame format changed after negotiation: "
                    f"expected={shape}/{dtype_text}, "
                    f"actual={tuple(frame.shape)}/{frame.dtype.str}"
                )

            selected_slot = -1
            for offset in range(len(slot_locks)):
                candidate_slot = (next_slot + offset) % len(slot_locks)
                if slot_locks[candidate_slot].acquire(False):
                    selected_slot = candidate_slot
                    break
            if selected_slot < 0:
                publish_drop_count += 1
            else:
                try:
                    np.copyto(shared_views[selected_slot], frame, casting="no")
                    sequence += 1
                    slot_sequences[selected_slot] = sequence
                    with metadata_lock:
                        published_slot.value = selected_slot
                        published_capture_monotonic.value = capture_monotonic
                        published_sequence.value = sequence
                    publish_count += 1
                    next_slot = (selected_slot + 1) % len(slot_locks)
                    new_frame_event.set()
                finally:
                    slot_locks[selected_slot].release()

            now = time.monotonic()
            if now - status_window_started >= 1.0:
                elapsed = max(now - status_window_started, 1e-9)
                try:
                    camera_info = source.get_info()
                except Exception as exc:  # noqa: BLE001 - optional vendor status boundary
                    camera_info = {"source_info_error": f"{type(exc).__name__}: {exc}"}
                _send_child_event(
                    connection,
                    "STATUS",
                    acquired_count=acquired_count,
                    none_count=none_count,
                    exception_count=exception_count,
                    publish_count=publish_count,
                    publish_drop_count=publish_drop_count,
                    delivery_fps=status_window_acquired / elapsed,
                    paused=paused,
                    camera_info=(camera_info if isinstance(camera_info, dict) else {}),
                )
                status_window_started = now
                status_window_acquired = 0

    except Exception as exc:  # noqa: BLE001 - child must publish any adapter failure
        exception_count += 1
        try:
            _send_child_event(
                connection,
                "FAULT",
                error_type=type(exc).__name__,
                message=str(exc),
                traceback=traceback.format_exc(limit=20),
                acquired_count=acquired_count,
                publish_count=publish_count,
                publish_drop_count=publish_drop_count,
            )
        except Exception as report_error:  # noqa: BLE001
            print(f"[CameraProcess] FAULT event could not be sent: {report_error}")
    finally:
        if source is not None:
            try:
                source.close()
            except Exception as exc:  # noqa: BLE001 - vendor close boundary
                clean_close = False
                close_error = f"{type(exc).__name__}: {exc}"
        for segment in shared_segments:
            try:
                segment.close()
            except Exception as segment_error:  # noqa: BLE001
                clean_close = False
                print(f"[CameraProcess] shared-memory close failed: {segment_error}")
        try:
            _send_child_event(
                connection,
                "CLOSED",
                clean=bool(clean_close and not close_error),
                close_error=close_error,
                acquired_count=acquired_count,
                none_count=none_count,
                exception_count=exception_count,
                publish_count=publish_count,
                publish_drop_count=publish_drop_count,
            )
        except Exception as report_error:  # noqa: BLE001
            print(f"[CameraProcess] CLOSED event could not be sent: {report_error}")
        try:
            connection.close()
        except Exception as connection_error:  # noqa: BLE001
            print(
                f"[CameraProcess] control connection close failed: {connection_error}"
            )


class _ChildCameraInfoView:
    """Read-only camera metadata view used by the inherited FrameHub status."""

    def __init__(self, owner: ProcessIsolatedFrameHub) -> None:
        self._owner = owner

    def get_info(self) -> dict[str, Any]:
        return self._owner._camera_info_snapshot()

    def start(self) -> bool:
        return False

    def get_frame(self) -> None:
        return None

    def get_frame_size(self) -> tuple[int, int]:
        return self._owner.get_frame_size()

    def close(self) -> None:
        return None


class ProcessIsolatedFrameHub(FrameHub):
    """FrameHub-compatible parent proxy for a spawned camera owner process."""

    def __init__(
        self,
        source_spec: Mapping[str, Any],
        *,
        source_factory_path: str = DEFAULT_SOURCE_FACTORY_PATH,
        shared_slot_count: int = 3,
        startup_timeout_sec: float = 10.0,
        stop_timeout_sec: float = 5.0,
        forced_terminate_timeout_sec: float = 1.0,
        max_frame_bytes: int = 64 * 1024 * 1024,
        ingest_wait_sec: float = 0.01,
        multiprocessing_context: str = "spawn",
        **frame_hub_kwargs: Any,
    ) -> None:
        slot_count = int(shared_slot_count)
        if slot_count != 3:
            raise ValueError("process candidate currently requires exactly 3 slots")
        if int(max_frame_bytes) < 1:
            raise ValueError("max_frame_bytes must be positive")
        if not 0.0005 <= float(ingest_wait_sec) <= 0.5:
            raise ValueError("ingest_wait_sec must be between 0.0005 and 0.5")

        try:
            self.source_spec = json.loads(
                json.dumps(
                    dict(source_spec), ensure_ascii=False, allow_nan=False
                )
            )
        except (TypeError, ValueError) as exc:
            raise TypeError(
                "process camera source_spec must contain only plain JSON values"
            ) from exc
        if not isinstance(self.source_spec, dict):
            raise TypeError("process camera source_spec must serialize to a mapping")
        self.source_factory_path = str(source_factory_path)
        self.shared_slot_count = slot_count
        self.startup_timeout_sec = _positive_finite_timeout(
            startup_timeout_sec, "startup_timeout_sec"
        )
        self.stop_timeout_sec = _positive_finite_timeout(
            stop_timeout_sec, "stop_timeout_sec"
        )
        self.forced_terminate_timeout_sec = _positive_finite_timeout(
            forced_terminate_timeout_sec,
            "forced_terminate_timeout_sec",
        )
        self.max_frame_bytes = int(max_frame_bytes)
        self.ingest_wait_sec = float(ingest_wait_sec)
        self._mp_context_name = str(multiprocessing_context)
        self._mp_context: Any = mp.get_context(self._mp_context_name)

        self._state_lock = threading.RLock()
        self._state_condition = threading.Condition(self._state_lock)
        self._send_lock = threading.Lock()
        self._retirement_lock = threading.Lock()
        self._reader_stop = threading.Event()
        self._ingest_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._ingest_thread: threading.Thread | None = None
        self._process: Any = None
        self._parent_connection: Any = None
        self._child_connection: Any = None
        self._slot_locks: list[Any] = []
        self._metadata_lock: Any = None
        self._published_sequence: Any = None
        self._published_slot: Any = None
        self._published_capture_monotonic: Any = None
        self._slot_sequences: Any = None
        self._new_frame_event: Any = None
        self._child_stop_event: Any = None
        self._shared_segments: list[SharedMemory] = []
        self._shared_memory_receipts: deque[dict[str, Any]] = deque(maxlen=48)
        self._frame_shape: tuple[int, ...] | None = None
        self._frame_dtype: np.dtype[Any] | None = None
        self._frame_nbytes = 0
        self._generation = 0
        self._startup_state = "NEW"
        self._started = False
        self._permanently_closed = False
        self._paused = False
        self._pause_ack_count = 0
        self._pause_barrier_sequence = -1
        self._resume_ack_count = 0
        self._stop_ack_count = 0
        self._closed_received = False
        self._closed_clean = False
        self._forced_termination = False
        self._unexpected_exit = False
        self._last_exitcode: int | None = None
        self._last_status_monotonic = 0.0
        self._last_event_monotonic = 0.0
        self._child_status: dict[str, Any] = {}
        self._status_snapshots: dict[str, dict[str, Any]] = {}
        self._pending_status_snapshot_ids: set[str] = set()
        self._status_snapshot_counter = 0
        self._child_camera_info: dict[str, Any] = {}
        self._process_fault: dict[str, Any] | None = None
        self._cleanup_errors: list[str] = []
        self._retirement_integrity_failed = False
        self._transport_parent_copied = 0
        self._transport_parent_skipped = 0
        self._transport_slot_retry = 0
        self._latest_child_sequence = -1
        self._latest_child_capture_monotonic = 0.0
        self._latest_parent_publish_monotonic = 0.0
        self._latest_transport_age_ms: float | None = None
        self._transport_age_samples: deque[float] = deque(maxlen=512)
        self._shared_monotonic_verified = False
        self._last_ingested_child_sequence = -1

        info_view = _ChildCameraInfoView(self)
        super().__init__(camera=info_view, **frame_hub_kwargs)

    def start(self) -> bool:
        """Spawn the camera owner and wait for a complete first-frame handshake."""

        # Serialize only generation construction with retirement. The handshake
        # wait stays outside this lock so another thread can cancel startup.
        with self._retirement_lock, self._state_condition:
            if self._permanently_closed:
                raise RuntimeError("ProcessIsolatedFrameHub is already closed")
            if self._retirement_integrity_failed:
                raise RuntimeError(
                    "previous camera-process retirement was incomplete; "
                    "restart is forbidden"
                )
            direct_live_main = Path(__file__).resolve().parents[1] / "main.py"
            bootstrap_file = getattr(sys.modules.get("__main__"), "__file__", "")
            if bootstrap_file and Path(bootstrap_file).resolve() == direct_live_main:
                raise RuntimeError(
                    "process_candidate must be launched through "
                    "tools/run_live_diagnostic.py so the Windows spawn "
                    "bootstrap remains hardware-minimal"
                )
            if self.is_running() and self._startup_state == "RUNNING":
                return True
            if self._process is not None:
                raise RuntimeError("previous camera process cleanup is unresolved")
            try:
                self._prepare_generation_locked()
            except Exception:  # noqa: BLE001 - transactional IPC allocation boundary
                return False

            process = None
            startup_phase = "process_construct"
            try:
                process = self._mp_context.Process(
                    target=_camera_child_main,
                    name=f"{self.name}-Process",
                    args=(
                        self._child_connection,
                        dict(self.source_spec),
                        self.source_factory_path,
                        self._slot_locks,
                        self._metadata_lock,
                        self._published_sequence,
                        self._published_slot,
                        self._published_capture_monotonic,
                        self._slot_sequences,
                        self._new_frame_event,
                        self._child_stop_event,
                        self.startup_timeout_sec,
                    ),
                    daemon=False,
                )
                self._process = process
                self._startup_state = "STARTING"
                startup_phase = "process_start"
                process.start()
                startup_phase = "child_pipe_close"
                if self._child_connection is not None:
                    self._child_connection.close()
                    self._child_connection = None
                startup_phase = "control_reader_start"
                self._reader_thread = threading.Thread(
                    target=self._event_reader_loop,
                    name=f"{self.name}-ControlReader",
                    daemon=True,
                )
                self._reader_thread.start()
            except Exception as exc:  # noqa: BLE001 - spawn rollback boundary
                self._rollback_failed_process_start_locked(
                    process,
                    exc,
                    phase=startup_phase,
                )
                return False

        with self._state_condition:
            deadline = time.monotonic() + self.startup_timeout_sec
            while self._startup_state not in {"RUNNING", "FAILED", "CLOSED"}:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    self._process_fault = {
                        "error_type": "TimeoutError",
                        "message": "camera process startup handshake timed out",
                    }
                    self._startup_state = "FAILED"
                    break
                self._state_condition.wait(timeout=min(0.1, remaining))

            succeeded = self._startup_state == "RUNNING"

        if succeeded:
            print(f"[FrameHub] ✅ Isolated acquisition process started: {self.name}")
            return True

        self.stop(timeout=self.stop_timeout_sec)
        return False

    def _prepare_generation_locked(self) -> None:
        parent_connection = None
        child_connection = None
        prepare_cleanup_errors: list[str] = []
        try:
            parent_connection, child_connection = self._mp_context.Pipe(duplex=True)
            slot_locks = [
                self._mp_context.Lock() for _ in range(self.shared_slot_count)
            ]
            metadata_lock = self._mp_context.Lock()
            published_sequence = self._mp_context.Value("q", -1, lock=False)
            published_slot = self._mp_context.Value("i", -1, lock=False)
            published_capture_monotonic = self._mp_context.Value("d", 0.0, lock=False)
            slot_sequences = self._mp_context.Array(
                "q", [-1] * self.shared_slot_count, lock=False
            )
            new_frame_event = self._mp_context.Event()
            child_stop_event = self._mp_context.Event()
        except Exception as exc:
            for label, connection in (
                ("parent", parent_connection),
                ("child", child_connection),
            ):
                if connection is None:
                    continue
                try:
                    connection.close()
                except Exception as cleanup_error:  # noqa: BLE001
                    prepare_cleanup_errors.append(
                        f"generation prepare {label} pipe close failed: {cleanup_error}"
                    )
            self._process_fault = {
                "error_type": type(exc).__name__,
                "message": str(exc),
                "phase": "generation_prepare",
            }
            self._startup_state = "FAILED"
            self._started = False
            self._cleanup_errors = prepare_cleanup_errors
            if prepare_cleanup_errors:
                self._retirement_integrity_failed = True
            raise

        # Commit a generation only after every required IPC owner exists.
        self._generation += 1
        self._reader_stop.clear()
        self._ingest_stop.clear()
        self._reader_thread = None
        self._ingest_thread = None
        self._parent_connection = parent_connection
        self._child_connection = child_connection
        self._slot_locks = slot_locks
        self._metadata_lock = metadata_lock
        self._published_sequence = published_sequence
        self._published_slot = published_slot
        self._published_capture_monotonic = published_capture_monotonic
        self._slot_sequences = slot_sequences
        self._new_frame_event = new_frame_event
        self._child_stop_event = child_stop_event
        self._shared_segments = []
        self._frame_shape = None
        self._frame_dtype = None
        self._frame_nbytes = 0
        self._started = True
        self._paused = False
        self._pause_barrier_sequence = -1
        self._closed_received = False
        self._closed_clean = False
        self._forced_termination = False
        self._unexpected_exit = False
        self._last_exitcode = None
        self._last_status_monotonic = 0.0
        self._last_event_monotonic = 0.0
        self._child_status = {}
        self._status_snapshots = {}
        self._pending_status_snapshot_ids = set()
        self._child_camera_info = {}
        self._process_fault = None
        self._cleanup_errors = []
        self._transport_parent_copied = 0
        self._transport_parent_skipped = 0
        self._transport_slot_retry = 0
        self._latest_child_sequence = -1
        self._latest_child_capture_monotonic = 0.0
        self._latest_parent_publish_monotonic = 0.0
        self._latest_transport_age_ms = None
        self._transport_age_samples.clear()
        self._shared_monotonic_verified = False
        self._last_ingested_child_sequence = -1
        self._reset_fps_window()
        self._started_monotonic = time.monotonic()
        self._freshness_grace_started = self._started_monotonic
        self._last_source_delivery_monotonic = None
        with self._lock:
            self._latest_frame = None
            self._latest_frame_id = -1
            self._latest_timestamp = 0.0
            self._ring_buffer.clear()

    def _rollback_failed_process_start_locked(
        self,
        process: Any | None,
        error: Exception,
        *,
        phase: str,
    ) -> None:
        """Retire all parent IPC after Process.start() fails part-way."""

        self._process_fault = {
            "error_type": type(error).__name__,
            "message": str(error),
            "phase": str(phase),
        }
        self._startup_state = "FAILED"
        self._started = False
        pid = None if process is None else getattr(process, "pid", None)
        if process is not None and pid is not None:
            self._forced_termination = True
            self._retirement_integrity_failed = True
            try:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=self.forced_terminate_timeout_sec)
            except Exception as cleanup_error:  # noqa: BLE001
                self._cleanup_errors.append(
                    f"partially started child rollback failed: {cleanup_error}"
                )
            if process.is_alive():
                self._cleanup_errors.append(
                    f"partially started child {pid} remained alive"
                )
            else:
                self._last_exitcode = process.exitcode
        for attribute in ("_child_connection", "_parent_connection"):
            connection = getattr(self, attribute)
            if connection is not None:
                try:
                    connection.close()
                except Exception as cleanup_error:  # noqa: BLE001
                    self._cleanup_errors.append(
                        f"failed spawn {attribute} close failed: {cleanup_error}"
                    )
                setattr(self, attribute, None)
        if process is not None and (pid is None or not process.is_alive()):
            try:
                process.close()
            except Exception as cleanup_error:  # noqa: BLE001
                self._cleanup_errors.append(
                    f"failed spawn process handle close failed: {cleanup_error}"
                )
            self._process = None
            self._clear_generation_ipc_references()
        elif process is None:
            self._process = None
            self._clear_generation_ipc_references()
        self._reader_stop.set()
        self._ingest_stop.set()
        self._reader_thread = None
        self._ingest_thread = None
        if self._cleanup_errors:
            self._retirement_integrity_failed = True
        self._state_condition.notify_all()

    def _clear_generation_ipc_references(self) -> None:
        """Release synchronization handles owned only by the retired generation."""

        self._slot_locks = []
        self._metadata_lock = None
        self._published_sequence = None
        self._published_slot = None
        self._published_capture_monotonic = None
        self._slot_sequences = None
        self._new_frame_event = None
        self._child_stop_event = None
        self._child_connection = None

    def _event_reader_loop(self) -> None:
        connection = self._parent_connection
        if connection is None:
            return
        try:
            while not self._reader_stop.is_set():
                if not connection.poll(0.05):
                    process = self._process
                    if process is not None and not process.is_alive():
                        break
                    continue
                event = connection.recv()
                if isinstance(event, dict):
                    self._handle_child_event(event)
        except (EOFError, OSError) as exc:
            with self._state_condition:
                if not self._closed_received and self._startup_state != "FAILED":
                    self._unexpected_exit = True
                    self._process_fault = {
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                    self._startup_state = "FAILED"
                    self._discard_published_frames_locked()
                    self._state_condition.notify_all()
        finally:
            process = self._process
            with self._state_condition:
                if (
                    process is not None
                    and not process.is_alive()
                    and not self._closed_received
                    and self._startup_state != "FAILED"
                ):
                    self._unexpected_exit = True
                    self._process_fault = {
                        "error_type": "UnexpectedProcessExit",
                        "message": f"camera child exited with code {process.exitcode}",
                    }
                    self._startup_state = "FAILED"
                    self._discard_published_frames_locked()
                self._state_condition.notify_all()

    def _handle_child_event(self, event: Mapping[str, Any]) -> None:
        event_name = str(event.get("event", ""))
        details_value = event.get("details")
        details = dict(details_value) if isinstance(details_value, Mapping) else {}
        with self._state_condition:
            self._last_event_monotonic = time.monotonic()
            child_event_monotonic = event.get("captured_monotonic")
            if isinstance(child_event_monotonic, (int, float)):
                event_age = self._last_event_monotonic - float(child_event_monotonic)
                if 0.0 <= event_age <= max(30.0, self.startup_timeout_sec):
                    self._shared_monotonic_verified = True
            if event_name == "FORMAT_REQUEST":
                try:
                    self._configure_shared_memory_locked(details)
                except Exception as exc:  # noqa: BLE001 - fail-closed format gate
                    self._process_fault = {
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                    self._startup_state = "FAILED"
                    self._send_command_locked("STOP")
            elif event_name == "STARTED":
                camera_info = details.get("camera_info")
                if isinstance(camera_info, Mapping):
                    self._child_camera_info = dict(camera_info)
                for receipt in self._shared_memory_receipts:
                    if receipt.get("generation") == self._generation:
                        receipt["child_attach_state"] = "attached"
                self._startup_state = "RUNNING"
            elif event_name == "STATUS":
                self._child_status = details
                self._last_status_monotonic = time.monotonic()
                camera_info = details.get("camera_info")
                if isinstance(camera_info, Mapping):
                    self._child_camera_info = dict(camera_info)
                self._dropped_none_count = _counter_value(details.get("none_count", 0))
                self._exception_count = _counter_value(
                    details.get("exception_count", 0)
                )
            elif event_name == "STATUS_SNAPSHOT":
                request_id = str(details.get("request_id", ""))
                if request_id in self._pending_status_snapshot_ids:
                    self._status_snapshots[request_id] = details
            elif event_name == "PAUSED":
                self._paused = True
                self._pause_barrier_sequence = _counter_value(
                    details.get("last_published_sequence", -1)
                )
                if details.get("last_published_sequence") == -1:
                    self._pause_barrier_sequence = -1
                self._pause_ack_count += 1
            elif event_name == "RESUMED":
                self._paused = False
                self._resume_ack_count += 1
            elif event_name in {"START_FAILED", "FAULT"}:
                self._process_fault = details
                self._startup_state = "FAILED"
                self._exception_count = max(1, self._exception_count)
                self._discard_published_frames_locked()
                self._fault_tracker.report(
                    "camera_process_fault",
                    str(details.get("message") or details.get("reason") or event_name),
                    evidence_status="capture_interrupted_partial",
                    recovery_owner="operator",
                )
            elif event_name == "CLOSED":
                self._closed_received = True
                self._closed_clean = bool(details.get("clean", False))
                self._stop_ack_count += 1
                self._child_status.update(details)
                if self._startup_state != "FAILED":
                    self._startup_state = "CLOSED"
            self._state_condition.notify_all()

    def _configure_shared_memory_locked(self, details: Mapping[str, Any]) -> None:
        if self._shared_segments:
            raise RuntimeError("child requested frame format more than once")
        raw_shape = details.get("shape")
        if not isinstance(raw_shape, list) or not 2 <= len(raw_shape) <= 3:
            raise ValueError("camera frame shape must have two or three dimensions")
        shape = tuple(int(value) for value in raw_shape)
        if any(value <= 0 for value in shape):
            raise ValueError("camera frame dimensions must be positive")
        dtype = np.dtype(str(details.get("dtype", "")))
        if dtype.hasobject:
            raise TypeError("object camera frames cannot use shared memory")
        expected_nbytes = int(np.prod(shape, dtype=np.int64)) * int(dtype.itemsize)
        declared_nbytes = int(details.get("frame_nbytes", -1))
        if expected_nbytes != declared_nbytes:
            raise ValueError("declared frame byte count does not match shape/dtype")
        if not 0 < expected_nbytes <= self.max_frame_bytes:
            raise ValueError(
                f"camera frame requires {expected_nbytes} bytes; "
                f"limit is {self.max_frame_bytes}"
            )

        segments: list[SharedMemory] = []
        try:
            for _ in range(self.shared_slot_count):
                segment = SharedMemory(create=True, size=expected_nbytes)
                segments.append(segment)
                self._shared_memory_receipts.append(
                    {
                        "schema_version": "shared-memory-generation-receipt-v1",
                        "generation": int(self._generation),
                        "name": segment.name,
                        "size_bytes": expected_nbytes,
                        "allocation_owner": "parent_process",
                        "unlink_owner": "parent_process",
                        "child_attach_state": "pending",
                        "close_state": "open",
                        "unlink_state": "linked",
                        "cleanup_state": "owned",
                        "errors": [],
                    }
                )
        except Exception:
            unresolved_segments: list[SharedMemory] = []
            for segment in segments:
                cleanup_failed = False
                try:
                    segment.close()
                    receipt = self._shared_memory_receipt_for(segment.name)
                    if receipt is not None:
                        receipt["close_state"] = "closed"
                except Exception as cleanup_error:  # noqa: BLE001
                    cleanup_failed = True
                    self._cleanup_errors.append(
                        f"partial shared memory {segment.name} close failed: "
                        f"{cleanup_error}"
                    )
                    receipt = self._shared_memory_receipt_for(segment.name)
                    if receipt is not None:
                        receipt["close_state"] = "error"
                        receipt["errors"].append(str(cleanup_error))
                try:
                    segment.unlink()
                    receipt = self._shared_memory_receipt_for(segment.name)
                    if receipt is not None:
                        receipt["unlink_state"] = "unlinked"
                except FileNotFoundError:
                    receipt = self._shared_memory_receipt_for(segment.name)
                    if receipt is not None:
                        receipt["unlink_state"] = "already_unlinked"
                except Exception as cleanup_error:  # noqa: BLE001
                    cleanup_failed = True
                    self._cleanup_errors.append(
                        f"partial shared memory {segment.name} unlink failed: "
                        f"{cleanup_error}"
                    )
                    receipt = self._shared_memory_receipt_for(segment.name)
                    if receipt is not None:
                        receipt["unlink_state"] = "error"
                        receipt["errors"].append(str(cleanup_error))
                if cleanup_failed:
                    unresolved_segments.append(segment)
                receipt = self._shared_memory_receipt_for(segment.name)
                if receipt is not None:
                    receipt["cleanup_state"] = (
                        "unresolved" if cleanup_failed else "released"
                    )
            if unresolved_segments:
                self._shared_segments = unresolved_segments
                self._retirement_integrity_failed = True
            raise
        self._shared_segments = segments
        self._frame_shape = shape
        self._frame_dtype = dtype
        self._frame_nbytes = expected_nbytes
        self._ingest_thread = threading.Thread(
            target=self._ingest_loop,
            name=f"{self.name}-SharedMemoryIngest",
            daemon=True,
        )
        self._ingest_thread.start()
        self._send_command_locked(
            "FORMAT_READY",
            shared_memory_names=[segment.name for segment in segments],
        )

    def _shared_memory_receipt_for(self, name: str) -> dict[str, Any] | None:
        for receipt in reversed(self._shared_memory_receipts):
            if (
                receipt.get("generation") == self._generation
                and receipt.get("name") == name
            ):
                return receipt
        return None

    def _send_command_locked(self, command: str, **details: Any) -> bool:
        connection = self._parent_connection
        if connection is None:
            return False
        message = {"command": str(command), **details}
        try:
            with self._send_lock:
                connection.send(message)
            return True
        except (BrokenPipeError, EOFError, OSError) as exc:
            process = self._process
            # A child that has already exited cannot receive STOP and needs no
            # command-channel cleanup. A broken pipe while it is still alive is
            # materially different and remains explicit evidence.
            if (
                str(command).upper() != "STOP"
                and process is not None
                and process.is_alive()
            ):
                self._cleanup_errors.append(f"command {command} failed: {exc}")
            return False

    def _ingest_loop(self) -> None:
        while not self._ingest_stop.is_set():
            with self._state_lock:
                generation = self._generation
            with self._metadata_lock:
                sequence = int(self._published_sequence.value)
                slot = int(self._published_slot.value)
                capture_monotonic = float(self._published_capture_monotonic.value)
            if sequence <= self._last_ingested_child_sequence:
                self._new_frame_event.wait(self.ingest_wait_sec)
                self._new_frame_event.clear()
                continue
            if not 0 <= slot < len(self._shared_segments):
                self._transport_slot_retry += 1
                continue

            copy_started = time.monotonic()
            slot_lock = self._slot_locks[slot]
            if not slot_lock.acquire(timeout=self.ingest_wait_sec):
                self._transport_slot_retry += 1
                continue
            try:
                if int(self._slot_sequences[slot]) != sequence:
                    self._transport_slot_retry += 1
                    continue
                shape = self._frame_shape
                dtype = self._frame_dtype
                if shape is None or dtype is None:
                    self._transport_slot_retry += 1
                    continue
                view = np.ndarray(
                    shape,
                    dtype=dtype,
                    buffer=self._shared_segments[slot].buf,
                )
                frame = view.copy()
            finally:
                slot_lock.release()

            parent_publish = time.monotonic()
            with self._state_condition:
                if generation != self._generation or self._startup_state != "RUNNING":
                    continue
                transport_age_ms: float | None = None
                if self._shared_monotonic_verified:
                    candidate_age_ms = (parent_publish - capture_monotonic) * 1000.0
                    if candidate_age_ms >= 0.0:
                        transport_age_ms = candidate_age_ms
                    else:
                        self._shared_monotonic_verified = False
                if sequence > self._last_ingested_child_sequence + 1:
                    self._transport_parent_skipped += (
                        sequence - self._last_ingested_child_sequence - 1
                    )
                self._last_ingested_child_sequence = sequence
                self._transport_parent_copied += 1
                self._heartbeat.beat(parent_publish)
                if self.detailed_profiling:
                    if self._last_source_delivery_monotonic is not None:
                        self._observability.record(
                            "source_delivery_interval_ms",
                            (capture_monotonic - self._last_source_delivery_monotonic)
                            * 1000.0,
                        )
                    self._last_source_delivery_monotonic = capture_monotonic
                    self._observability.record(
                        "capture_copy_ms",
                        (parent_publish - copy_started) * 1000.0,
                    )
                    self._observability.record(
                        "capture_loop_ms",
                        (parent_publish - copy_started) * 1000.0,
                    )

                with self._lock:
                    self._frame_sequence_counter += 1
                    host_frame_id = self._frame_sequence_counter
                    self._latest_frame_id = host_frame_id
                    self._latest_frame = frame
                    self._latest_timestamp = parent_publish
                    self._latest_child_sequence = sequence
                    self._latest_child_capture_monotonic = capture_monotonic
                    self._latest_parent_publish_monotonic = parent_publish
                    self._latest_transport_age_ms = transport_age_ms
                    if transport_age_ms is not None:
                        self._transport_age_samples.append(transport_age_ms)
                    elif not self._shared_monotonic_verified:
                        self._transport_age_samples.clear()
                    if self.store_recent_buffer:
                        if len(self._ring_buffer) == self.max_buffer_size:
                            self._ring_buffer_overwrite_count += 1
                        self._ring_buffer.append((host_frame_id, parent_publish, frame))
                        self._ring_buffer_high_water = max(
                            self._ring_buffer_high_water,
                            len(self._ring_buffer),
                        )
                    self._acquired_count_total += 1
                    self._fps_window_count += 1
                    self._last_exception_message = ""
                    dt = parent_publish - self._fps_window_start
                    if dt >= 1.0:
                        instant_fps = self._fps_window_count / dt
                        if self._acquisition_fps <= 0.0:
                            self._acquisition_fps = instant_fps
                        else:
                            self._acquisition_fps = (
                                0.8 * self._acquisition_fps + 0.2 * instant_fps
                            )
                        self._fps_window_start = parent_publish
                        self._fps_window_count = 0
                self._state_condition.notify_all()

    def snapshot_transport_counters(
        self,
        timeout: float = 2.0,
    ) -> dict[str, Any]:
        """Return a child-acknowledged counter boundary plus parent counters."""

        timeout_value = _positive_finite_timeout(timeout, "transport snapshot timeout")
        with self._state_condition:
            if not self.is_running():
                raise RuntimeError("camera process is not running")
            if len(self._pending_status_snapshot_ids) >= 8:
                raise RuntimeError("too many concurrent transport snapshots")
            self._status_snapshot_counter += 1
            request_id = f"{self._generation}:{self._status_snapshot_counter}"
            self._pending_status_snapshot_ids.add(request_id)
            try:
                if not self._send_command_locked(
                    "SNAPSHOT_STATUS", request_id=request_id
                ):
                    raise RuntimeError("transport snapshot command could not be sent")
                deadline = time.monotonic() + timeout_value
                while request_id not in self._status_snapshots:
                    if self._startup_state != "RUNNING":
                        raise RuntimeError(
                            "camera process faulted during transport snapshot"
                        )
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise TimeoutError(
                            "transport snapshot acknowledgement timed out"
                        )
                    self._state_condition.wait(timeout=min(0.05, remaining))
                details = self._status_snapshots.pop(request_id)
                return {
                    "boundary_model": "child_ack_plus_parent_read_after_ack",
                    "request_id": request_id,
                    "child_acquired": _counter_value(
                        details.get("acquired_count", 0)
                    ),
                    "child_published": _counter_value(
                        details.get("publish_count", 0)
                    ),
                    "child_publish_drop": _counter_value(
                        details.get("publish_drop_count", 0)
                    ),
                    "child_last_published_sequence": _counter_value(
                        details.get("last_published_sequence", -1)
                    ),
                    "child_none": _counter_value(details.get("none_count", 0)),
                    "child_exceptions": _counter_value(
                        details.get("exception_count", 0)
                    ),
                    "parent_copied": int(self._transport_parent_copied),
                    "parent_skipped": int(self._transport_parent_skipped),
                    "slot_retry": int(self._transport_slot_retry),
                    "parent_ack_monotonic": time.monotonic(),
                }
            finally:
                self._pending_status_snapshot_ids.discard(request_id)
                self._status_snapshots.pop(request_id, None)

    def pause(self, timeout: float = 1.0) -> bool:
        timeout_value = _positive_finite_timeout(timeout, "pause timeout")
        with self._state_condition:
            if not self.is_running():
                return True
            target = self._pause_ack_count + 1
            if not self._send_command_locked("PAUSE"):
                return False
            deadline = time.monotonic() + timeout_value
            while self._pause_ack_count < target:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._state_condition.wait(timeout=min(0.05, remaining))
            barrier = self._pause_barrier_sequence
            while self._last_ingested_child_sequence < barrier:
                if self._startup_state != "RUNNING":
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._state_condition.wait(timeout=min(0.05, remaining))
            self._pause_count += 1
            return True

    def resume(self, timeout: float = 1.0) -> bool:
        timeout_value = _positive_finite_timeout(timeout, "resume timeout")
        with self._state_condition:
            if not self.is_running():
                return False
            target = self._resume_ack_count + 1
            if not self._send_command_locked("RESUME"):
                return False
            deadline = time.monotonic() + timeout_value
            while self._resume_ack_count < target:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._state_condition.wait(timeout=min(0.05, remaining))
            self._resume_count += 1
            self._reset_fps_window()
            resumed_at = time.monotonic()
            self._freshness_grace_started = resumed_at
            self._last_source_delivery_monotonic = None
            return True

    def stop(self, timeout: float | None = None) -> bool:
        """Serialize retirement so concurrent callers share one final result."""

        with self._retirement_lock:
            return self._stop_once(timeout)

    def _stop_once(self, timeout: float | None = None) -> bool:
        """Request cooperative close; forced retirement is explicit failure."""

        process = self._process
        if process is None:
            return bool(
                not self._retirement_integrity_failed and not self._cleanup_errors
            )
        timeout_value = (
            self.stop_timeout_sec
            if timeout is None
            else _positive_finite_timeout(timeout, "stop timeout")
        )
        with self._state_condition:
            if self._child_stop_event is not None:
                self._child_stop_event.set()
            self._send_command_locked("STOP")
        process.join(timeout=max(0.0, timeout_value))
        cooperative = not process.is_alive()
        if not cooperative:
            self._forced_termination = True
            process.terminate()
            process.join(timeout=self.forced_terminate_timeout_sec)
        if process.is_alive():
            self._cleanup_errors.append(
                f"camera child {process.pid} remained alive after terminate"
            )
        elif cooperative and not self._closed_received:
            # The child can exit a few scheduler ticks before the control reader
            # consumes its final CLOSED message. Give that bounded evidence a
            # chance to arrive before retiring the reader.
            with self._state_condition:
                receipt_deadline = time.monotonic() + min(0.5, timeout_value)
                while not self._closed_received:
                    remaining = receipt_deadline - time.monotonic()
                    if remaining <= 0.0:
                        break
                    self._state_condition.wait(timeout=min(0.05, remaining))
        self._last_exitcode = process.exitcode
        self._ingest_stop.set()
        if self._new_frame_event is not None:
            self._new_frame_event.set()
        ingest = self._ingest_thread
        if ingest is not None:
            ingest.join(timeout=1.0)
            if ingest.is_alive():
                self._cleanup_errors.append("shared-memory ingest thread did not stop")
        self._reader_stop.set()
        reader = self._reader_thread
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)
            if reader.is_alive():
                self._cleanup_errors.append("control reader thread did not stop")
        connection = self._parent_connection
        if connection is not None:
            try:
                connection.close()
            except Exception as exc:  # noqa: BLE001 - cleanup evidence boundary
                self._cleanup_errors.append(f"parent connection close failed: {exc}")
        self._parent_connection = None

        if not process.is_alive():
            self._release_shared_memory()
            try:
                process.close()
            except Exception as exc:  # noqa: BLE001 - process-handle boundary
                self._cleanup_errors.append(
                    f"camera process handle close failed: {exc}"
                )
            self._process = None
            self._clear_generation_ipc_references()
            self._started = False
            self._paused = False
            if self._startup_state != "FAILED":
                self._startup_state = "CLOSED"
        retirement_clean = bool(
            cooperative
            and self._closed_received
            and self._closed_clean
            and self._last_exitcode == 0
            and not self._unexpected_exit
            and not self._cleanup_errors
        )
        if not retirement_clean:
            self._retirement_integrity_failed = True
        return retirement_clean

    def _release_shared_memory(self) -> None:
        segments = self._shared_segments
        self._shared_segments = []
        for segment in segments:
            receipt = self._shared_memory_receipt_for(segment.name)
            cleanup_failed = False
            try:
                segment.close()
                if receipt is not None:
                    receipt["close_state"] = "closed"
            except Exception as exc:  # noqa: BLE001 - cleanup evidence boundary
                cleanup_failed = True
                self._cleanup_errors.append(
                    f"shared memory {segment.name} close failed: {exc}"
                )
                if receipt is not None:
                    receipt["close_state"] = "error"
                    receipt["errors"].append(str(exc))
            try:
                segment.unlink()
                if receipt is not None:
                    receipt["unlink_state"] = "unlinked"
            except FileNotFoundError:
                if receipt is not None:
                    receipt["unlink_state"] = "already_unlinked"
            except Exception as exc:  # noqa: BLE001 - cleanup evidence boundary
                cleanup_failed = True
                self._cleanup_errors.append(
                    f"shared memory {segment.name} unlink failed: {exc}"
                )
                if receipt is not None:
                    receipt["unlink_state"] = "error"
                    receipt["errors"].append(str(exc))
            if receipt is not None:
                receipt["cleanup_state"] = (
                    "unresolved" if cleanup_failed else "released"
                )

    def close(self) -> None:
        if self._permanently_closed:
            return
        stopped = self.stop()
        if not stopped:
            raise RuntimeError(
                "isolated camera cleanup was not cooperative/complete: "
                f"{self._cleanup_errors or self._process_fault}"
            )
        self._permanently_closed = True

    def get_frame(self) -> NDArray[np.generic] | None:
        frame, _frame_id, _timestamp = self.get_latest_frame()
        return frame

    def get_frame_size(self) -> tuple[int, int]:
        shape = self._frame_shape
        if shape is None or len(shape) < 2:
            return 0, 0
        return int(shape[1]), int(shape[0])

    def get_latest_frame_packet(self) -> dict[str, Any]:
        packet = super().get_latest_frame_packet()
        with self._lock:
            packet.update(
                {
                    "child_sequence": int(self._latest_child_sequence),
                    "source_capture_monotonic": float(
                        self._latest_child_capture_monotonic
                    ),
                    "parent_publish_monotonic": float(
                        self._latest_parent_publish_monotonic
                    ),
                    "transport_age_ms": self._latest_transport_age_ms,
                    "transport_clock_relation": (
                        "same_host_monotonic_verified_by_control_event"
                        if self._shared_monotonic_verified
                        else "same_host_monotonic_relation_not_verified"
                    ),
                }
            )
        return packet

    def get_info(self) -> dict[str, Any]:
        info = super().get_info()
        now = time.monotonic()
        process = self._process
        with self._lock:
            age_samples = sorted(self._transport_age_samples)
            latest_transport_age_ms = self._latest_transport_age_ms
        with self._state_lock:
            child_status = dict(self._child_status)
            process_fault = (
                None if self._process_fault is None else dict(self._process_fault)
            )
            status_age = (
                None
                if self._last_status_monotonic <= 0.0
                else max(0.0, now - self._last_status_monotonic)
            )
            if age_samples:
                p50_age = statistics.median(age_samples)
                p95_age = float(np.percentile(age_samples, 95))
                p99_age = float(np.percentile(age_samples, 99))
            else:
                p50_age = None
                p95_age = None
                p99_age = None
            process_info = {
                "schema_version": PROCESS_ISOLATION_SCHEMA,
                "mode": "process_candidate",
                "generation": int(self._generation),
                "child_pid": None if process is None else process.pid,
                "child_alive": bool(process is not None and process.is_alive()),
                "child_exitcode": (
                    self._last_exitcode if process is None else process.exitcode
                ),
                "startup_state": self._startup_state,
                "last_status_age_sec": status_age,
                "child_status": child_status,
                "frame_format": {
                    "shape": None
                    if self._frame_shape is None
                    else list(self._frame_shape),
                    "dtype": None
                    if self._frame_dtype is None
                    else self._frame_dtype.str,
                    "frame_nbytes": int(self._frame_nbytes),
                },
                "transport": {
                    "model": "three_slot_shared_memory_latest_only",
                    "slot_count": int(self.shared_slot_count),
                    "parent_copied": int(self._transport_parent_copied),
                    "parent_skipped": int(self._transport_parent_skipped),
                    "slot_retry": int(self._transport_slot_retry),
                    "child_published": int(child_status.get("publish_count", 0) or 0),
                    "child_publish_drop": int(
                        child_status.get("publish_drop_count", 0) or 0
                    ),
                    "latest_child_sequence": int(self._latest_child_sequence),
                    "transport_age_ms": latest_transport_age_ms,
                    "transport_age_sample_count": len(age_samples),
                    "transport_age_p50_ms": p50_age,
                    "transport_age_p95_ms": p95_age,
                    "transport_age_p99_ms": p99_age,
                    "clock_relation": (
                        "same_host_monotonic_verified_by_control_event"
                        if self._shared_monotonic_verified
                        else "same_host_monotonic_relation_not_verified"
                    ),
                },
                "pause_ack_count": int(self._pause_ack_count),
                "resume_ack_count": int(self._resume_ack_count),
                "stop_ack_count": int(self._stop_ack_count),
                "closed_received": bool(self._closed_received),
                "closed_clean": bool(self._closed_clean),
                "forced_termination": bool(self._forced_termination),
                "unexpected_exit": bool(self._unexpected_exit),
                "fault": process_fault,
                "cleanup_errors": list(self._cleanup_errors),
                "shared_memory_receipts": [
                    {
                        key: (list(value) if key == "errors" else value)
                        for key, value in receipt.items()
                    }
                    for receipt in self._shared_memory_receipts
                ],
                "retirement_integrity_failed": bool(self._retirement_integrity_failed),
                "burst_buffer_supported": False,
            }
        info["process_isolation"] = process_info
        if process_fault is not None:
            info["framehub_health_state"] = "FAULTED"
            info["framehub_is_stale"] = True
            info["framehub_last_exception"] = str(
                process_fault.get("message") or process_fault
            )
        observability = info.get("observability")
        if isinstance(observability, dict):
            observability["process_isolation"] = process_info
            source_delivery = observability.get("source_delivery")
            if isinstance(source_delivery, dict):
                source_delivery["frame_id_evidence"] = "child_publication_sequence"
                source_delivery["child_sequence"] = int(self._latest_child_sequence)
        return info

    def _camera_info_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._child_camera_info)

    def is_running(self) -> bool:
        process = self._process
        return bool(
            self._started
            and process is not None
            and process.is_alive()
            and self._startup_state == "RUNNING"
        )

    def is_paused(self) -> bool:
        return bool(self._paused)

    def _discard_published_frames_locked(self) -> None:
        with self._lock:
            self._latest_frame = None
            self._latest_frame_id = -1
            self._latest_timestamp = 0.0
            self._ring_buffer.clear()
