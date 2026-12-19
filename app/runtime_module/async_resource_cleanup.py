"""Bounded ownership for asynchronous resource cleanup.

Successful receipts are retired immediately. Failed receipts keep the exact
resource and callback so a later lifecycle call can retry without relying on a
permanent numeric-object-ID history.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class _CleanupRecord:
    resource: Any
    close_callback: Callable[[], Any]
    completed: threading.Event = field(default_factory=threading.Event)
    success: bool = False
    attempts: int = 0
    error: str = ""
    unresolved_failure: bool = False


class AsyncResourceCleanupRegistry:
    """Own unresolved async cleanup without retaining successful history."""

    def __init__(self, *, thread_name: str, max_unresolved: int = 8) -> None:
        self._thread_name = str(thread_name)
        self._max_unresolved = max(1, int(max_unresolved))
        self._lock = threading.Lock()
        self._records: dict[int, _CleanupRecord] = {}

    def schedule(self, resource: Any) -> bool:
        if resource is None:
            return False
        close_callback = getattr(resource, "close", None)
        if not callable(close_callback):
            return False

        resource_id = id(resource)
        thread = None
        new_record = False
        with self._lock:
            record = self._records.get(resource_id)
            if record is not None and record.resource is not resource:
                raise RuntimeError(
                    "cleanup identity collision while ownership is active"
                )
            if record is not None and not record.completed.is_set():
                return True
            if record is None:
                if any(item.unresolved_failure for item in self._records.values()):
                    raise RuntimeError(
                        "asynchronous cleanup has an unresolved failure; "
                        "new resource ownership was not accepted"
                    )
                if len(self._records) >= self._max_unresolved:
                    raise RuntimeError(
                        "asynchronous cleanup capacity is exhausted; "
                        "new resource ownership was not accepted"
                    )
                record = _CleanupRecord(
                    resource=resource,
                    close_callback=close_callback,
                )
                self._records[resource_id] = record
                new_record = True
            thread = self._prepare_attempt_locked(resource_id, record)
        try:
            thread.start()
        except BaseException as exc:  # noqa: BLE001 - preserve cleanup ownership truth
            with self._lock:
                current = self._records.get(resource_id)
                if current is record:
                    if new_record:
                        self._records.pop(resource_id, None)
                    else:
                        record.error = f"{type(exc).__name__}: {exc}"
                        record.success = False
                        record.unresolved_failure = True
                        record.completed.set()
            raise
        return True

    def wait(self, timeout: float, *, retry_failed: bool = True) -> bool:
        if retry_failed:
            self._retry_failed()
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._lock:
            records = list(self._records.values())
        for record in records:
            if not record.completed.is_set():
                record.completed.wait(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            return not self._records

    def ensure_no_failed(self, context: str) -> None:
        status = self.status()
        if int(status["failed_count"]) > 0:
            raise RuntimeError(
                f"{context} blocked by unresolved plugin cleanup failure; "
                "retry lifecycle cleanup before accepting new work"
            )

    def ensure_accepts_new_work(
        self,
        context: str,
        *,
        additional_cleanup_slots: int = 1,
    ) -> None:
        self.ensure_no_failed(context)
        additional = max(0, int(additional_cleanup_slots))
        status = self.status()
        if int(status["unresolved_count"]) + additional > self._max_unresolved:
            raise RuntimeError(
                f"{context} blocked by asynchronous cleanup capacity "
                f"({status['unresolved_count']}/{self._max_unresolved})"
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            records = list(self._records.values())
        pending = [record for record in records if not record.completed.is_set()]
        failed = [record for record in records if record.unresolved_failure]
        return {
            "unresolved_count": len(records),
            "pending_count": len(pending),
            "failed_count": len(failed),
            "failure_summaries": [record.error[:240] for record in failed[:8]],
            "failure_summary_overflow": max(0, len(failed) - 8),
            "attempt_high_water": max(
                (record.attempts for record in records),
                default=0,
            ),
            "capacity": self._max_unresolved,
        }

    def _retry_failed(self) -> None:
        attempts: list[tuple[int, _CleanupRecord, threading.Thread]] = []
        with self._lock:
            for resource_id, record in self._records.items():
                if record.completed.is_set() and not record.success:
                    attempts.append(
                        (
                            resource_id,
                            record,
                            self._prepare_attempt_locked(resource_id, record),
                        )
                    )
        for resource_id, record, thread in attempts:
            try:
                thread.start()
            except BaseException as exc:  # noqa: BLE001 - keep retry ownership
                with self._lock:
                    current = self._records.get(resource_id)
                    if current is record:
                        record.error = f"{type(exc).__name__}: {exc}"
                        record.success = False
                        record.unresolved_failure = True
                        record.completed.set()

    def _prepare_attempt_locked(
        self,
        resource_id: int,
        record: _CleanupRecord,
    ) -> threading.Thread:
        record.completed = threading.Event()
        record.success = False
        record.attempts += 1
        return threading.Thread(
            target=self._run_attempt,
            args=(resource_id, record),
            name=f"{self._thread_name}-{record.attempts}",
            daemon=True,
        )

    def _run_attempt(self, resource_id: int, record: _CleanupRecord) -> None:
        error = ""
        try:
            record.close_callback()
        except BaseException as exc:  # noqa: BLE001 - worker must publish terminal state
            error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            current = self._records.get(resource_id)
            if current is not record:
                record.completed.set()
                return
            if error:
                record.error = error
                record.success = False
                record.unresolved_failure = True
            else:
                record.success = True
                record.unresolved_failure = False
                self._records.pop(resource_id, None)
            record.completed.set()


__all__ = ["AsyncResourceCleanupRegistry"]
