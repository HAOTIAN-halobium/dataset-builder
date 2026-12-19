"""Orchestration-facing QC listener for authoritative dataset commits."""

from __future__ import annotations

from concurrent.futures import Future
from queue import Queue
from threading import Lock, Thread

from runtime_module.fault_contract import FaultTracker

from .qc_run_builder import refresh_qc_for_dataset


class QcPostCommitListener:
    """Refresh derived QC only after a neutral COMMITTED notification."""

    def __init__(self):
        self._fault_tracker = FaultTracker("quality.qc_post_commit")
        self.refresh_count = 0
        self.last_event = {}
        self.last_result = {}

    def __call__(self, event) -> bool:
        payload = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        self.last_event = dict(payload)
        if str(payload.get("stage")) != "COMMITTED":
            raise ValueError("QC listener accepts COMMITTED events only")
        try:
            result = refresh_qc_for_dataset(
                payload["output_dir"],
                index_filename=payload["index_filename"],
            )
        except Exception as exc:
            self._fault_tracker.report(
                "qc_refresh_failed",
                f"{type(exc).__name__}: {exc}",
                severity="warning",
                state="DEGRADED",
                latched=False,
                operator_action_required=False,
                recovery_owner="qc_orchestration",
                affected_point_id=str(payload.get("point_id") or ""),
                evidence_status="source_committed_qc_stale",
            )
            raise
        self.refresh_count += 1
        self.last_result = dict(result or {})
        self._fault_tracker.clear()
        return True

    def get_status(self) -> dict:
        return {
            "refresh_count": int(self.refresh_count),
            "last_event": dict(self.last_event),
            "fault": self._fault_tracker.snapshot(),
        }


class _DerivedQcWorker:
    """Serial, disposable derived work; never owns sources or device handles.

    A wedged QC read must not prevent process exit after device release. The
    builder persists a running/failed marker so an abandoned refresh is visible.
    """

    def __init__(self):
        self._queue = Queue()
        self._lock = Lock()
        self._thread = None

    def submit(self, callback):
        future = Future()
        with self._lock:
            if self._thread is None:
                self._thread = Thread(target=self._run, name="LiveQC", daemon=True)
                self._thread.start()
            self._queue.put((future, callback))
        return future

    def _run(self):
        while True:
            future, callback = self._queue.get()
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(callback())
                    except BaseException as exc:
                        future.set_exception(exc)
            finally:
                self._queue.task_done()


_live_qc_executor = _DerivedQcWorker()


class BackgroundQcPostCommitListener:
    """Accept committed sources promptly; refresh derived QC off the Live owner.

    Pending notifications for one index are coalesced, since each refresh reads
    the entire index. A commit received during a refresh always schedules another
    pass. No source commit, video finalization or pressure operation runs here.
    """

    def __init__(self):
        self._listener = QcPostCommitListener()
        self._lock = Lock()
        self._pending = {}
        self._running = False
        self._future = None
        self._status = self._listener.get_status()
        self._last_event = {}
        self._failure_count = 0

    def __call__(self, event) -> bool:
        payload = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        if str(payload.get("stage")) != "COMMITTED":
            raise ValueError("QC listener accepts COMMITTED events only")
        key = (str(payload["output_dir"]), str(payload["index_filename"]))
        with self._lock:
            self._last_event = dict(payload)
            self._pending[key] = dict(payload)
            if not self._running:
                self._running = True
                try:
                    self._future = _live_qc_executor.submit(self._drain)
                except Exception:
                    self._running = False
                    raise
        return True  # Notification accepted, not a claim that QC has completed.

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    self._running = False
                    return
                key = next(iter(self._pending))
                payload = self._pending.pop(key)
            failed = False
            try:
                self._listener(payload)
            except Exception:
                # The synchronous listener records the concrete fault. A failed
                # derived refresh never rolls back a committed source point.
                failed = True
            with self._lock:
                self._failure_count += int(failed)
                self._status = self._listener.get_status()

    def get_status(self) -> dict:
        with self._lock:
            return {
                **self._status,
                "mode": "background_serial",
                "last_event": dict(self._last_event),
                "pending_indexes": len(self._pending),
                "running": self._running,
                "qc_stale": bool(self._running or self._pending or self._status.get("fault")),
                "failure_count": self._failure_count,
            }

    def wait(self, timeout=None) -> None:
        """Device-free verification / post-release callers only; never Live tick."""
        with self._lock:
            future = self._future
        if future is not None:
            future.result(timeout=timeout)
