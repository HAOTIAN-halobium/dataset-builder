"""Default-off, bounded runtime diagnostic JSONL sidecar.

The live host offers low-frequency status snapshots and discrete action markers.
Bounded payload detachment occurs only at those offers; process inspection,
JSON encoding and JSONL writes run on one owned worker. After that worker joins,
the close path writes one small digest-bound completion receipt. Queue admission
is non-blocking and any missing record remains a truthful incomplete outcome.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import queue
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, TextIO

from runtime_module.terminal_receipt import (
    TerminalReceipt,
    TerminalReceiptWriteResult,
    write_terminal_receipt_bundle,
)

Clock = Callable[[], float]
UtcClock = Callable[[], datetime]
ProcessSnapshotProvider = Callable[[], Mapping[str, Any]]
FileOpener = Callable[[Path], TextIO]


@dataclass(frozen=True)
class DiagnosticReceipt:
    accepted: bool
    sequence: int | None
    queue_depth: int
    reason: str = ""

    def __bool__(self) -> bool:
        return self.accepted


@dataclass(frozen=True)
class _PendingRecord:
    sequence: int
    record_type: str
    captured_monotonic_sec: float
    captured_utc: str
    payload: Mapping[str, Any]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_file_opener(path: Path) -> TextIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("x", encoding="utf-8", newline="\n")


def _safe_call(callback: Callable[[], Any]) -> Any:
    try:
        return callback()
    except BaseException as exc:  # supporting context must not crash the host
        return {
            "available": False,
            "error": f"{type(exc).__name__}: {exc}"[:320],
        }


def collect_process_snapshot() -> dict[str, Any]:
    """Collect supporting process evidence without making a causal claim."""

    fallback = {
        "supporting_context_only": True,
        "causal_interpretation_allowed": False,
        "process_id": os.getpid(),
        "thread_count": threading.active_count(),
        "rss_bytes": None,
        "private_bytes": None,
        "handle_count": None,
        "child_process_count": None,
        "child_process_ids": [],
        "provider": "stdlib_fallback",
        "available": False,
    }
    try:
        import psutil  # type: ignore[import-untyped]
    except Exception as exc:
        fallback["error"] = f"psutil unavailable: {type(exc).__name__}: {exc}"[:320]
        return fallback

    try:
        process = psutil.Process(os.getpid())
        memory = process.memory_info()
        full_memory = _safe_call(process.memory_full_info)
        children = process.children(recursive=True)
        child_ids = [int(child.pid) for child in children[:64]]
        private_bytes = (
            getattr(full_memory, "private", None)
            if not isinstance(full_memory, Mapping)
            else None
        )
        handle_callback = getattr(process, "num_handles", None)
        handle_count = (
            _safe_call(handle_callback) if callable(handle_callback) else None
        )
        return {
            "supporting_context_only": True,
            "causal_interpretation_allowed": False,
            "process_id": int(process.pid),
            "thread_count": int(process.num_threads()),
            "rss_bytes": int(memory.rss),
            "private_bytes": (
                int(private_bytes) if isinstance(private_bytes, int) else None
            ),
            "handle_count": (
                int(handle_count) if isinstance(handle_count, int) else None
            ),
            "child_process_count": len(children),
            "child_process_ids": child_ids,
            "child_process_ids_truncated": len(children) > len(child_ids),
            "provider": "psutil",
            "available": True,
        }
    except BaseException as exc:
        fallback["error"] = f"psutil snapshot failed: {type(exc).__name__}: {exc}"[:320]
        return fallback


def _normalize_payload(
    value: Any,
    *,
    remaining_nodes: list[int],
    remaining_text_bytes: list[int] | None = None,
    depth: int = 0,
) -> Any:
    if remaining_text_bytes is None:
        remaining_text_bytes = [1024 * 1024]
    remaining_nodes[0] -= 1
    if remaining_nodes[0] < 0:
        raise ValueError("diagnostic payload exceeds 16384 nodes")
    if depth > 32:
        raise ValueError("diagnostic payload exceeds nesting depth 32")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("diagnostic payload contains a non-finite float")
        return value
    if isinstance(value, str):
        if len(value) > 65536:
            raise ValueError("diagnostic string exceeds 65536 characters")
        remaining_text_bytes[0] -= len(value.encode("utf-8"))
        if remaining_text_bytes[0] < 0:
            raise ValueError("diagnostic payload exceeds 1 MiB of text")
        return value
    if isinstance(value, (Path, Enum, datetime)):
        return _normalize_payload(
            str(value),
            remaining_nodes=remaining_nodes,
            remaining_text_bytes=remaining_text_bytes,
            depth=depth + 1,
        )
    if isinstance(value, Mapping):
        if len(value) > 4096:
            raise ValueError("diagnostic mapping exceeds 4096 entries")
        normalized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if len(key) > 512:
                raise ValueError("diagnostic mapping key exceeds 512 characters")
            remaining_text_bytes[0] -= len(key.encode("utf-8"))
            if remaining_text_bytes[0] < 0:
                raise ValueError("diagnostic payload exceeds 1 MiB of text")
            normalized[key] = _normalize_payload(
                item,
                remaining_nodes=remaining_nodes,
                remaining_text_bytes=remaining_text_bytes,
                depth=depth + 1,
            )
        return normalized
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if len(value) > 8192:
            raise ValueError("diagnostic collection exceeds 8192 entries")
        return [
            _normalize_payload(
                item,
                remaining_nodes=remaining_nodes,
                remaining_text_bytes=remaining_text_bytes,
                depth=depth + 1,
            )
            for item in value
        ]
    scalar_converter = getattr(value, "item", None)
    if callable(scalar_converter):
        converted = scalar_converter()
        if converted is value:
            raise TypeError(
                f"unsupported diagnostic scalar: {type(value).__name__}"
            )
        return _normalize_payload(
            converted,
            remaining_nodes=remaining_nodes,
            remaining_text_bytes=remaining_text_bytes,
            depth=depth + 1,
        )
    raise TypeError(f"unsupported diagnostic value: {type(value).__name__}")


class RuntimeDiagnosticSidecar:
    """One bounded owner for low-frequency runtime diagnostic evidence."""

    SCHEMA_VERSION = "runtime-diagnostic-jsonl-v1"

    def __init__(
        self,
        output_dir: str | Path,
        *,
        enabled: bool,
        interval_sec: float = 1.0,
        queue_capacity: int = 64,
        max_record_bytes: int = 4 * 1024 * 1024,
        filename: str | None = None,
        session_context: Mapping[str, Any] | None = None,
        process_stats_enabled: bool = True,
        process_snapshot_provider: ProcessSnapshotProvider = collect_process_snapshot,
        clock: Clock = time.monotonic,
        utc_clock: UtcClock = _utc_now,
        file_opener: FileOpener = _default_file_opener,
    ) -> None:
        interval = float(interval_sec)
        if not math.isfinite(interval) or interval <= 0.0:
            raise ValueError("diagnostic interval_sec must be finite and positive")
        if not 1 <= int(queue_capacity) <= 1024:
            raise ValueError("diagnostic queue_capacity must be between 1 and 1024")
        if not 1024 <= int(max_record_bytes) <= 16 * 1024 * 1024:
            raise ValueError(
                "diagnostic max_record_bytes must be between 1024 and 16777216"
            )
        if filename is not None:
            name_path = Path(str(filename))
            if name_path.name != str(filename) or name_path.suffix.lower() != ".jsonl":
                raise ValueError("diagnostic filename must be one local .jsonl name")

        self.enabled = bool(enabled)
        self.interval_sec = interval
        self.queue_capacity = int(queue_capacity)
        self.max_record_bytes = int(max_record_bytes)
        self.process_stats_enabled = bool(process_stats_enabled)
        self._process_snapshot_provider = process_snapshot_provider
        self._clock = clock
        self._utc_clock = utc_clock
        self._file_opener = file_opener
        self._session_context = dict(session_context or {})
        self.session_id = uuid.uuid4().hex
        stamp = self._utc_clock().strftime("%Y%m%dT%H%M%S_%fZ")
        output_name = filename or (
            f"runtime_diagnostic_{stamp}_pid{os.getpid()}.jsonl"
        )
        self.output_path = Path(output_dir).resolve() / output_name
        self.completion_path = self.output_path.with_name(
            self.output_path.name + ".completion.json"
        )

        self._queue: queue.Queue[_PendingRecord] = queue.Queue(
            maxsize=self.queue_capacity
        )
        self._stop_event = threading.Event()
        self._start_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._state = "disabled" if not self.enabled else "new"
        self._accepting = False
        self._next_sequence = 1
        self._last_snapshot_offer: float | None = None
        self._accepted_snapshot_count = 0
        self._accepted_marker_count = 0
        self._written_snapshot_count = 0
        self._written_marker_count = 0
        self._skipped_interval_count = 0
        self._queue_full_drop_count = 0
        self._rejected_count = 0
        self._encoding_error_count = 0
        self._process_snapshot_error_count = 0
        self._close_timeout_count = 0
        self._writer_error = ""
        self._last_payload_error = ""
        self._incomplete_reasons: list[str] = []
        self._footer_written = False
        self._completion_receipt_written = False
        self._pending_close_handle: TextIO | None = None
        self._file_close_pending = False
        self._completion_receipt_pending = False
        self._finalization_error = ""
        self._stream_sha256 = hashlib.sha256()
        self._stream_byte_count = 0

    def start(self, *, timeout_sec: float = 5.0) -> bool:
        if not self.enabled:
            return False
        timeout = max(0.01, float(timeout_sec))
        with self._lock:
            if self._state == "running":
                return True
            if self._state not in {"new"}:
                raise RuntimeError(f"diagnostic sidecar cannot start from {self._state}")
            self._state = "starting"
            self._thread = threading.Thread(
                target=self._writer_loop,
                name="RuntimeDiagnosticSidecar",
                daemon=True,
            )
            self._thread.start()
        if not self._start_event.wait(timeout):
            with self._lock:
                self._state = "cleanup_pending"
                self._writer_error = "diagnostic writer start timed out"
                self._add_incomplete_reason_locked("writer_start_timeout")
            self._stop_event.set()
            raise RuntimeError(self._writer_error)
        with self._lock:
            if self._writer_error:
                self._state = "failed"
                raise RuntimeError(self._writer_error)
            self._state = "running"
            self._accepting = True
        return True

    def offer_snapshot(
        self,
        payload: Mapping[str, Any],
        *,
        now_monotonic: float | None = None,
    ) -> DiagnosticReceipt:
        if not isinstance(payload, Mapping):
            raise TypeError("diagnostic snapshot payload must be a mapping")
        return self._offer(
            "snapshot",
            payload,
            now_monotonic=now_monotonic,
            rate_limited=True,
        )

    def record_marker(
        self,
        event: str,
        payload: Mapping[str, Any] | None = None,
        *,
        now_monotonic: float | None = None,
    ) -> DiagnosticReceipt:
        event_name = str(event or "").strip()
        if not event_name or len(event_name) > 128:
            raise ValueError("diagnostic marker event must contain 1-128 characters")
        if payload is not None and not isinstance(payload, Mapping):
            raise TypeError("diagnostic marker payload must be a mapping")
        marker_payload = {"event": event_name, "details": dict(payload or {})}
        return self._offer(
            "marker",
            marker_payload,
            now_monotonic=now_monotonic,
            rate_limited=False,
        )

    def persist_terminal_receipt(
        self,
        receipt: TerminalReceipt,
        *,
        basename: str | None = None,
    ) -> TerminalReceiptWriteResult:
        """Persist JSON/text terminal evidence beside this diagnostic stream."""

        if not isinstance(receipt, TerminalReceipt):
            raise TypeError("receipt must be a TerminalReceipt")
        result = write_terminal_receipt_bundle(
            receipt,
            self.output_path.parent,
            basename=(
                basename
                or f"runtime_terminal_{self.session_id}"
            ),
        )
        marker = self.record_marker(
            "terminal_receipt_persisted",
            {
                "terminal_kind": receipt.terminal_kind,
                "run_id": receipt.run_id,
                "json_path": result.json_path,
                "text_path": result.text_path,
            },
        )
        if not marker and marker.reason not in {"disabled", "closed"}:
            raise RuntimeError(
                "terminal receipt was persisted but its diagnostic marker was "
                f"not accepted: {marker.reason}"
            )
        return result

    def close(self, *, timeout_sec: float = 5.0) -> bool:
        timeout = max(0.0, float(timeout_sec))
        if not self.enabled:
            with self._lock:
                self._state = "closed"
            return True
        with self._lock:
            if self._state == "closed":
                return True
            retrying_cleanup = self._state == "cleanup_pending"
            self._accepting = False
            if self._state == "new":
                self._state = "closed"
                return True
            self._state = "closing"
            thread = self._thread
            self._stop_event.set()
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                with self._lock:
                    self._state = "cleanup_pending"
                    self._close_timeout_count += 1
                    self._add_incomplete_reason_locked("close_timeout")
                return False
        with self._lock:
            file_close_pending = self._file_close_pending
        if file_close_pending:
            # The writer already attempted this close.  The call that first
            # observes its failure must report it; only a later close() retries.
            if not retrying_cleanup or not self._attempt_file_close():
                with self._lock:
                    self._state = "cleanup_pending"
                return False
        with self._lock:
            receipt_pending = self._completion_receipt_pending
        if receipt_pending and not self._attempt_completion_receipt():
            with self._lock:
                self._state = "cleanup_pending"
            return False
        with self._lock:
            self._state = "closed"
        return True

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            thread_alive = bool(self._thread and self._thread.is_alive())
            complete = bool(
                self._state == "closed"
                and self._footer_written
                and self._completion_receipt_written
                and not self._incomplete_reasons
                and not self._writer_error
                and not self._finalization_error
            )
            return {
                "schema_version": self.SCHEMA_VERSION,
                "enabled": self.enabled,
                "state": self._state,
                "accepting": self._accepting,
                "thread_alive": thread_alive,
                "session_id": self.session_id,
                "output_path": str(self.output_path),
                "completion_path": str(self.completion_path),
                "interval_sec": self.interval_sec,
                "queue_capacity": self.queue_capacity,
                "queue_depth": self._queue.qsize(),
                "accepted_snapshot_count": self._accepted_snapshot_count,
                "accepted_marker_count": self._accepted_marker_count,
                "written_snapshot_count": self._written_snapshot_count,
                "written_marker_count": self._written_marker_count,
                "skipped_interval_count": self._skipped_interval_count,
                "queue_full_drop_count": self._queue_full_drop_count,
                "rejected_count": self._rejected_count,
                "encoding_error_count": self._encoding_error_count,
                "process_snapshot_error_count": self._process_snapshot_error_count,
                "close_timeout_count": self._close_timeout_count,
                "writer_error": self._writer_error,
                "finalization_error": self._finalization_error,
                "last_payload_error": self._last_payload_error,
                "incomplete_reasons": list(self._incomplete_reasons),
                "footer_written": self._footer_written,
                "completion_receipt_written": self._completion_receipt_written,
                "file_close_pending": self._file_close_pending,
                "completion_receipt_pending": self._completion_receipt_pending,
                "stream_sha256": self._stream_sha256.hexdigest(),
                "stream_byte_count": self._stream_byte_count,
                "complete": complete,
            }

    def _offer(
        self,
        record_type: str,
        payload: Mapping[str, Any],
        *,
        now_monotonic: float | None,
        rate_limited: bool,
    ) -> DiagnosticReceipt:
        with self._lock:
            if not self.enabled:
                return DiagnosticReceipt(False, None, 0, "disabled")
            if self._writer_error or not self._accepting or self._state != "running":
                self._rejected_count += 1
                reason = "writer_error" if self._writer_error else self._state
                return DiagnosticReceipt(False, None, self._queue.qsize(), reason)
        now = float(self._clock() if now_monotonic is None else now_monotonic)
        if not math.isfinite(now):
            raise ValueError("diagnostic monotonic time must be finite")
        with self._lock:
            if rate_limited and self._last_snapshot_offer is not None:
                if now - self._last_snapshot_offer < self.interval_sec:
                    self._skipped_interval_count += 1
                    return DiagnosticReceipt(
                        False,
                        None,
                        self._queue.qsize(),
                        "interval_not_due",
                    )
        # Offers occur at 1 Hz or on explicit operator actions, never per frame.
        # Detach the bounded plain-data payload before ownership crosses threads;
        # JSON encoding, process inspection, file writes and flushes stay worker-only.
        try:
            detached_payload = _normalize_payload(
                payload,
                remaining_nodes=[16384],
            )
        except (TypeError, ValueError) as exc:
            with self._lock:
                self._encoding_error_count += 1
                self._rejected_count += 1
                self._last_payload_error = (
                    f"{type(exc).__name__}: {exc}"
                )[:640]
                self._add_incomplete_reason_locked("offer_payload_invalid")
                return DiagnosticReceipt(
                    False,
                    None,
                    self._queue.qsize(),
                    "payload_invalid",
                )
        if not isinstance(detached_payload, dict):
            raise TypeError("diagnostic record payload did not normalize to a mapping")
        with self._lock:
            if self._writer_error or not self._accepting or self._state != "running":
                self._rejected_count += 1
                reason = "writer_error" if self._writer_error else self._state
                return DiagnosticReceipt(False, None, self._queue.qsize(), reason)
            if rate_limited and self._last_snapshot_offer is not None:
                if now - self._last_snapshot_offer < self.interval_sec:
                    self._skipped_interval_count += 1
                    return DiagnosticReceipt(
                        False,
                        None,
                        self._queue.qsize(),
                        "interval_not_due",
                    )
            sequence = self._next_sequence
            self._next_sequence += 1
            pending = _PendingRecord(
                sequence=sequence,
                record_type=record_type,
                captured_monotonic_sec=now,
                captured_utc=self._utc_clock().isoformat(),
                payload=detached_payload,
            )
            try:
                self._queue.put_nowait(pending)
            except queue.Full:
                self._queue_full_drop_count += 1
                self._add_incomplete_reason_locked("queue_full_record_drop")
                return DiagnosticReceipt(
                    False,
                    sequence,
                    self._queue.qsize(),
                    "queue_full",
                )
            if rate_limited:
                self._last_snapshot_offer = now
                self._accepted_snapshot_count += 1
            else:
                self._accepted_marker_count += 1
            return DiagnosticReceipt(True, sequence, self._queue.qsize())

    def _writer_loop(self) -> None:
        handle: TextIO | None = None
        try:
            handle = self._file_opener(self.output_path)
            with self._lock:
                self._pending_close_handle = handle
            self._write_json_line(handle, self._header_record())
        except BaseException as exc:
            with self._lock:
                self._writer_error = (
                    f"diagnostic writer open/header failed: {type(exc).__name__}: {exc}"
                )[:640]
                self._add_incomplete_reason_locked("writer_open_or_header_failure")
            if handle is not None:
                self._attempt_file_close()
            self._start_event.set()
            return
        self._start_event.set()

        try:
            while not self._stop_event.is_set() or not self._queue.empty():
                try:
                    pending = self._queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                try:
                    record = self._pending_to_record(pending)
                    self._write_json_line(handle, record)
                except (TypeError, ValueError) as exc:
                    self._record_encoding_failure(handle, pending, exc)
                except BaseException as exc:
                    with self._lock:
                        self._writer_error = (
                            f"diagnostic writer failed: {type(exc).__name__}: {exc}"
                        )[:640]
                        self._add_incomplete_reason_locked("writer_io_failure")
                    break
                else:
                    with self._lock:
                        if pending.record_type == "snapshot":
                            self._written_snapshot_count += 1
                        else:
                            self._written_marker_count += 1
                finally:
                    self._queue.task_done()

            if not self._writer_error:
                self._write_json_line(handle, self._footer_record())
                with self._lock:
                    self._footer_written = True
        except BaseException as exc:
            with self._lock:
                self._writer_error = (
                    f"diagnostic writer finalization failed: {type(exc).__name__}: {exc}"
                )[:640]
                self._add_incomplete_reason_locked("writer_finalization_failure")
        finally:
            with self._lock:
                receipt_required_after_close = bool(
                    self._footer_written
                    and not self._writer_error
                    and not self._incomplete_reasons
                )
            close_succeeded = self._attempt_file_close()
            if close_succeeded:
                if receipt_required_after_close:
                    # Finalize the receipt in close() only after the worker has
                    # joined.  This prevents a concurrent close timeout from
                    # racing a complete=true receipt onto disk.
                    with self._lock:
                        self._completion_receipt_pending = True
            elif receipt_required_after_close:
                with self._lock:
                    self._completion_receipt_pending = True

    def _pending_to_record(self, pending: _PendingRecord) -> dict[str, Any]:
        payload: dict[str, Any] = dict(pending.payload)
        if pending.record_type == "snapshot" and self.process_stats_enabled:
            try:
                process_snapshot = dict(self._process_snapshot_provider() or {})
            except BaseException as exc:
                process_snapshot = {
                    "available": False,
                    "error": f"{type(exc).__name__}: {exc}"[:320],
                }
                with self._lock:
                    self._process_snapshot_error_count += 1
                    self._add_incomplete_reason_locked("process_snapshot_failure")
            payload = {
                "runtime": payload,
                "process": process_snapshot,
            }
        return {
            "schema_version": self.SCHEMA_VERSION,
            "record_type": pending.record_type,
            "session_id": self.session_id,
            "sequence": pending.sequence,
            "captured_monotonic_sec": pending.captured_monotonic_sec,
            "captured_utc": pending.captured_utc,
            "payload": _normalize_payload(
                payload,
                remaining_nodes=[16384],
            ),
        }

    def _record_encoding_failure(
        self,
        handle: TextIO,
        pending: _PendingRecord,
        error: BaseException,
    ) -> None:
        with self._lock:
            self._encoding_error_count += 1
            self._add_incomplete_reason_locked("record_encoding_failure")
        error_record = {
            "schema_version": self.SCHEMA_VERSION,
            "record_type": "diagnostic_record_error",
            "session_id": self.session_id,
            "sequence": pending.sequence,
            "captured_monotonic_sec": pending.captured_monotonic_sec,
            "captured_utc": pending.captured_utc,
            "failed_record_type": pending.record_type,
            "error": f"{type(error).__name__}: {error}"[:640],
        }
        self._write_json_line(handle, error_record)

    def _header_record(self) -> dict[str, Any]:
        context = _normalize_payload(
            self._session_context,
            remaining_nodes=[16384],
        )
        return {
            "schema_version": self.SCHEMA_VERSION,
            "record_type": "session_header",
            "session_id": self.session_id,
            "created_utc": self._utc_clock().isoformat(),
            "created_monotonic_sec": self._clock(),
            "process_id": os.getpid(),
            "python": sys.version,
            "platform": platform.platform(),
            "interval_sec": self.interval_sec,
            "queue_capacity": self.queue_capacity,
            "max_record_bytes": self.max_record_bytes,
            "process_stats_enabled": self.process_stats_enabled,
            "context": context,
        }

    def _footer_record(self) -> dict[str, Any]:
        with self._lock:
            incomplete_reasons = list(self._incomplete_reasons)
            return {
                "schema_version": self.SCHEMA_VERSION,
                "record_type": "session_footer",
                "session_id": self.session_id,
                "closed_utc": self._utc_clock().isoformat(),
                "closed_monotonic_sec": self._clock(),
                # The stream footer is written before the file can be closed.
                # It must never claim final completeness by itself.  A valid
                # digest-bound completion receipt is created only after close.
                "complete": False,
                "completion_receipt_required": True,
                "record_stream_complete_before_close": (
                    not incomplete_reasons and not self._writer_error
                ),
                "accepted_snapshot_count": self._accepted_snapshot_count,
                "accepted_marker_count": self._accepted_marker_count,
                "written_snapshot_count": self._written_snapshot_count,
                "written_marker_count": self._written_marker_count,
                "skipped_interval_count": self._skipped_interval_count,
                "queue_full_drop_count": self._queue_full_drop_count,
                "rejected_count": self._rejected_count,
                "encoding_error_count": self._encoding_error_count,
                "process_snapshot_error_count": self._process_snapshot_error_count,
                "close_timeout_count": self._close_timeout_count,
                "writer_error": self._writer_error,
                "last_payload_error": self._last_payload_error,
                "incomplete_reasons": incomplete_reasons,
            }

    def _write_json_line(self, handle: TextIO, record: Mapping[str, Any]) -> None:
        encoded = json.dumps(
            record,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        size = len(encoded.encode("utf-8")) + 1
        if size > self.max_record_bytes:
            raise ValueError(
                f"diagnostic record exceeds {self.max_record_bytes} bytes"
            )
        line = encoded + "\n"
        written = handle.write(line)
        if written != len(line):
            raise OSError(
                f"diagnostic short write: expected {len(line)}, wrote {written}"
            )
        handle.flush()
        encoded_line = line.encode("utf-8")
        self._stream_sha256.update(encoded_line)
        self._stream_byte_count += len(encoded_line)

    def _write_completion_receipt(self) -> None:
        receipt = {
            "schema_version": "runtime-diagnostic-completion-v1",
            "complete": True,
            "session_id": self.session_id,
            "jsonl_file": self.output_path.name,
            "jsonl_sha256": self._stream_sha256.hexdigest(),
            "jsonl_byte_count": self._stream_byte_count,
            "footer_written": self._footer_written,
            "accepted_snapshot_count": self._accepted_snapshot_count,
            "accepted_marker_count": self._accepted_marker_count,
            "written_snapshot_count": self._written_snapshot_count,
            "written_marker_count": self._written_marker_count,
            "created_utc": self._utc_clock().isoformat(),
        }
        encoded = json.dumps(
            receipt,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ) + "\n"
        pending_path = self.completion_path.with_name(
            self.completion_path.name + f".{self.session_id}.pending"
        )
        pending_path.parent.mkdir(parents=True, exist_ok=True)
        pending_matches = False
        if pending_path.exists():
            try:
                pending_matches = pending_path.read_text(encoding="utf-8") == encoded
            except BaseException:
                pending_matches = False
        if not pending_matches:
            # A partial write also keeps the same per-session name. Cleanup
            # failure is surfaced and ownership retained; retries cannot create
            # an unbounded family of UUID-named orphan files.
            pending_path.unlink(missing_ok=True)
            with pending_path.open("x", encoding="utf-8", newline="\n") as handle:
                written = handle.write(encoded)
                if written != len(encoded):
                    raise OSError(
                        "diagnostic completion receipt short write: "
                        f"expected {len(encoded)}, wrote {written}"
                    )
                handle.flush()
                os.fsync(handle.fileno())
        self._replace_completion_file(pending_path)
        with self._lock:
            self._completion_receipt_written = True

    def _replace_completion_file(self, pending_path: Path) -> None:
        os.replace(pending_path, self.completion_path)

    def _attempt_file_close(self) -> bool:
        with self._lock:
            handle = self._pending_close_handle
        if handle is None:
            with self._lock:
                self._file_close_pending = False
                self._remove_incomplete_reason_locked("file_close_failure")
            return True
        try:
            handle.close()
        except BaseException as exc:
            with self._lock:
                self._file_close_pending = True
                self._finalization_error = (
                    f"diagnostic file close failed: {type(exc).__name__}: {exc}"
                )[:640]
                self._add_incomplete_reason_locked("file_close_failure")
            return False
        with self._lock:
            self._pending_close_handle = None
            self._file_close_pending = False
            self._remove_incomplete_reason_locked("file_close_failure")
            if not self._completion_receipt_pending:
                self._finalization_error = ""
        return True

    def _attempt_completion_receipt(self) -> bool:
        with self._lock:
            self._completion_receipt_pending = False
            self._remove_incomplete_reason_locked("completion_receipt_failure")
            if not self._file_close_pending:
                self._finalization_error = ""
            receipt_blocked = bool(
                self._writer_error or self._incomplete_reasons
            )
        if receipt_blocked:
            # Cleanup can still be confirmed, but incomplete evidence must not
            # receive an authoritative completion receipt.
            return True
        try:
            self._write_completion_receipt()
        except BaseException as exc:
            with self._lock:
                self._completion_receipt_pending = True
                self._finalization_error = (
                    "diagnostic completion receipt failed: "
                    f"{type(exc).__name__}: {exc}"
                )[:640]
                self._add_incomplete_reason_locked("completion_receipt_failure")
            return False
        return True

    def _add_incomplete_reason_locked(self, reason: str) -> None:
        if reason not in self._incomplete_reasons and len(self._incomplete_reasons) < 16:
            self._incomplete_reasons.append(reason)

    def _remove_incomplete_reason_locked(self, reason: str) -> None:
        try:
            self._incomplete_reasons.remove(reason)
        except ValueError:
            pass


__all__ = [
    "DiagnosticReceipt",
    "RuntimeDiagnosticSidecar",
    "collect_process_snapshot",
]
