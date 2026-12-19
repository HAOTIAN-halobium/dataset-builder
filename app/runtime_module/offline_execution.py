"""Controlled Offline worker and bidirectional LIVE/Offline lease.

Only explicitly selected importable processor functions may execute in the
child. Contract-test processors live in the development workspace. This module
imports no camera, pump, COMPONENT, codec or scientific implementation.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import os
import queue
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import uuid4
from runtime_module.operation_lock_recovery import lease_transaction, owner_status
from runtime_module.runtime_continuity import process_birth

from runtime_module.offline_job_contract import OfflineJobSpec


class LeaseMode(StrEnum):
    LIVE = "live"
    OFFLINE = "offline"


@dataclass(frozen=True)
class LeaseReceipt:
    mode: LeaseMode
    owner_id: str
    lease_path: str
    token: str = ''


class OperationLeaseService:
    """One atomic filesystem lease shared by LIVE and Offline starters."""

    def __init__(self, lease_path: str | Path) -> None:
        self.lease_path = Path(lease_path)
        self.session_id = ''
        self._lock = threading.RLock()

    def acquire(self, mode: LeaseMode, owner_id: str) -> LeaseReceipt:
        if not owner_id.strip():
            raise ValueError("lease owner_id is required")
        token = uuid4().hex
        _, birth = process_birth(os.getpid())
        payload = {"mode": mode.value, "owner_id": owner_id.strip(), "token": token,
                   "pid": os.getpid(), "process_birth": birth, "session_id": self.session_id}
        self.lease_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, lease_transaction(self.lease_path):
            try:
                descriptor = os.open(
                    self.lease_path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError as exc:
                active = self._read_current()
                detail = "unknown" if active is None else f"{active.mode.value}:{active.owner_id}"
                raise RuntimeError(f"operation lease is held by {detail}") from exc
            try:
                handle = os.fdopen(descriptor, "w", encoding="utf-8")
            except BaseException:
                os.close(descriptor)
                self.lease_path.unlink()
                raise
            try:
                with handle:
                    json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                # No receipt was returned: only this incomplete acquisition is
                # rolled back. An existing owner's lock is never removed here.
                self.lease_path.unlink()
                raise
        return LeaseReceipt(mode, owner_id.strip(), str(self.lease_path), token)

    def current(self) -> LeaseReceipt | None:
        with self._lock, lease_transaction(self.lease_path):
            return self._read_current()

    def _read_current(self) -> LeaseReceipt | None:
        try:
            payload = json.loads(self.lease_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return LeaseReceipt(
            LeaseMode(str(payload["mode"])),
            str(payload["owner_id"]),
            str(self.lease_path),
            str(payload.get('token', '')),
        )

    def recovery_evidence(self) -> dict:
        with self._lock, lease_transaction(self.lease_path):
            raw = self.lease_path.read_text(encoding='utf-8')
            payload = json.loads(raw)
            return dict(raw=raw, owner=payload, status=owner_status(payload))

    def recover_stale(self, evidence: dict, *, site_confirmed: bool,
                      legacy_owner_exit_confirmed: bool = False) -> Path:
        """Archive only the inspected owner, with no device calls or auto-reconnect."""
        if not site_confirmed:
            raise RuntimeError('Confirm safe stopped devices and no other experiment first')
        with self._lock, lease_transaction(self.lease_path):
            raw = self.lease_path.read_text(encoding='utf-8')
            if raw != evidence['raw']:
                raise RuntimeError('Occupancy changed; inspect again')
            state = owner_status(json.loads(raw))
            if state != 'dead' and not (state == 'legacy_unknown' and legacy_owner_exit_confirmed):
                raise RuntimeError('Owner alive or unverifiable; recovery refused')
            archived = self.lease_path.with_name(self.lease_path.name + '.interrupted_' + uuid4().hex + '.preserved')
            self.lease_path.rename(archived)
            return archived

    def release(self, receipt: LeaseReceipt) -> None:
        with self._lock, lease_transaction(self.lease_path):
            active = self._read_current()
            if active is None:
                return
            if active.mode != receipt.mode or active.owner_id != receipt.owner_id or active.token != receipt.token:
                raise RuntimeError("operation lease ownership changed; refusing release")
            self.lease_path.unlink()


class WorkerEventKind(StrEnum):
    SESSION_STARTED = "session_started"
    ITEM_STARTED = "item_started"
    ITEM_PASSED = "item_passed"
    ITEM_SKIPPED = "item_skipped"
    ITEM_FAILED = "item_failed"
    ITEM_NEEDS_CALIBRATION = "item_needs_calibration"
    STOP_REQUESTED = "stop_requested"
    SESSION_STOPPED = "session_stopped"
    SESSION_COMPLETED = "session_completed"
    SESSION_FAILED = "session_failed"


@dataclass(frozen=True)
class OfflineWorkerEvent:
    kind: WorkerEventKind
    session_id: str
    job_id: str = ""
    detail: str = ""
    attempt: int = 0


class OfflineProcessor(Protocol):
    def __call__(self, job: OfflineJobSpec) -> object: ...


def _resolve_processor(reference: str) -> OfflineProcessor:
    module_name, separator, attribute = reference.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("processor reference must be 'module:function'")
    processor = getattr(importlib.import_module(module_name), attribute)
    if not callable(processor):
        raise TypeError("processor reference is not callable")
    return processor


def _worker_main(
    session_id: str,
    jobs: tuple[OfflineJobSpec, ...],
    processor_reference: str,
    stop_event: Any,
    event_queue: Any,
) -> None:
    try:
        processor = _resolve_processor(processor_reference)
        event_queue.put(OfflineWorkerEvent(WorkerEventKind.SESSION_STARTED, session_id))
        for job in jobs:
            if stop_event.is_set():
                event_queue.put(OfflineWorkerEvent(WorkerEventKind.SESSION_STOPPED, session_id))
                return
            if not job.selected:
                event_queue.put(
                    OfflineWorkerEvent(
                        WorkerEventKind.ITEM_SKIPPED,
                        session_id,
                        job.job_id,
                        "not selected",
                    )
                )
                continue
            event_queue.put(
                OfflineWorkerEvent(WorkerEventKind.ITEM_STARTED, session_id, job.job_id, attempt=1)
            )
            try:
                processor(job)
            except Exception as exc:  # noqa: BLE001 - isolate one item
                event_queue.put(
                    OfflineWorkerEvent(
                        WorkerEventKind.ITEM_FAILED,
                        session_id,
                        job.job_id,
                        f"{type(exc).__name__}: {exc}",
                        1,
                    )
                )
            else:
                event_queue.put(
                    OfflineWorkerEvent(
                        WorkerEventKind.ITEM_PASSED,
                        session_id,
                        job.job_id,
                        attempt=1,
                    )
                )
        terminal = (
            WorkerEventKind.SESSION_STOPPED
            if stop_event.is_set()
            else WorkerEventKind.SESSION_COMPLETED
        )
        event_queue.put(OfflineWorkerEvent(terminal, session_id))
    except Exception as exc:  # noqa: BLE001 - terminal child isolation
        event_queue.put(
            OfflineWorkerEvent(
                WorkerEventKind.SESSION_FAILED,
                session_id,
                detail=f"{type(exc).__name__}: {exc}",
            )
        )


class ControlledOfflineWorker:
    """Spawn-controlled serial worker with truthful stop-after-current semantics."""

    def __init__(
        self,
        *,
        lease_service: OperationLeaseService,
        processor_reference: str,
    ) -> None:
        self.lease_service = lease_service
        self.processor_reference = processor_reference
        self._context = multiprocessing.get_context("spawn")
        self._process: Any | None = None
        self._stop_event: Any | None = None
        self._event_queue: Any | None = None
        self._lease: LeaseReceipt | None = None
        self._session_id = ""
        self._terminal_seen = False

    @property
    def running(self) -> bool:
        return bool(self._process is not None and self._process.is_alive())

    def start(self, session_id: str, jobs: tuple[OfflineJobSpec, ...]) -> None:
        if self._process is not None:
            raise RuntimeError("offline worker session is already allocated")
        if not jobs:
            raise ValueError("offline worker requires at least one job")
        for job in jobs:
            job.validate()
        self._lease = self.lease_service.acquire(LeaseMode.OFFLINE, session_id)
        self._session_id = session_id
        self._stop_event = self._context.Event()
        self._event_queue = self._context.Queue()
        process = self._context.Process(
            target=_worker_main,
            args=(
                session_id,
                jobs,
                self.processor_reference,
                self._stop_event,
                self._event_queue,
            ),
            name=f"db-offline-{session_id}",
        )
        try:
            process.start()
        except Exception:
            self._release_lease()
            self._process = None
            raise
        self._process = process

    def request_stop_after_current(self) -> OfflineWorkerEvent:
        if self._stop_event is None or self._process is None:
            raise RuntimeError("offline worker is not allocated")
        self._stop_event.set()
        return OfflineWorkerEvent(
            WorkerEventKind.STOP_REQUESTED,
            self._session_id,
            detail="stop-after-current",
        )

    def poll(self) -> tuple[OfflineWorkerEvent, ...]:
        if self._event_queue is None:
            return ()
        events: list[OfflineWorkerEvent] = []
        while True:
            try:
                event = self._event_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(event, OfflineWorkerEvent):
                events.append(event)
                if event.kind in {
                    WorkerEventKind.SESSION_COMPLETED,
                    WorkerEventKind.SESSION_STOPPED,
                    WorkerEventKind.SESSION_FAILED,
                }:
                    self._terminal_seen = True
        if self._process is not None and not self._process.is_alive():
            self._process.join(timeout=0.2)
            if self._terminal_seen:
                self._release_lease()
        return tuple(events)

    def close(self, timeout: float = 5.0) -> tuple[OfflineWorkerEvent, ...]:
        process = self._process
        if process is None:
            return ()
        process.join(timeout=max(0.0, timeout))
        events = self.poll()
        if process.is_alive():
            raise RuntimeError("offline worker did not reach a safe terminal state")
        self._release_lease()
        return events

    def _release_lease(self) -> None:
        if self._lease is not None:
            self.lease_service.release(self._lease)
            self._lease = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        if self._process is not None and self._process.is_alive():
            self.request_stop_after_current()
        self.close()


__all__ = [
    "ControlledOfflineWorker",
    "LeaseMode",
    "LeaseReceipt",
    "OfflineWorkerEvent",
    "OperationLeaseService",
    "WorkerEventKind",
]
