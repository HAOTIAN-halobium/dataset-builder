"""Coordinate live dataset writers with offline supplement linkage.

The marker is intentionally small and dataset-root local. It is not a generic
process lock: it only prevents a formal offline supplement transaction from
rewriting live indexes while the live writer owns that dataset root.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4


ACTIVITY_MARKER = ".dataset_writer_active.json"
SUPPLEMENT_LINK_LOCK = ".offline_supplement_link.lock"
DATASET_INDEX_MUTATION_LOCK = ".dataset_v2_index_mutation.lock"


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        return {}


def _pid_is_alive(pid: object) -> bool:
    try:
        parsed = int(str(pid))
    except (TypeError, ValueError):
        return False
    if parsed <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_is_alive(parsed)
    try:
        os.kill(parsed, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _windows_pid_is_alive(pid: int) -> bool:
    """Query a process handle without Windows os.kill(..., 0), which kills it."""
    import ctypes
    from ctypes import wintypes

    if pid > 0xFFFFFFFF:
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: no such PID
            return False
        if error == 5:  # Access denied is not evidence of an exited writer.
            return True
        raise ctypes.WinError(error)
    try:
        state = kernel.WaitForSingleObject(handle, 0)
        if state == 0:  # Process signalled: exited, even if its exit code is 259.
            return False
        if state == 258:  # WAIT_TIMEOUT: still running; no blocking wait.
            return True
        raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def inspect_dataset_writer_activity(
    dataset_root: str | os.PathLike[str],
) -> dict[str, Any]:
    """Return truthful activity evidence; dead-process markers are stale."""

    marker = Path(dataset_root).resolve() / ACTIVITY_MARKER
    payload = _read_json(marker) if marker.exists() else {}
    active = bool(payload) and _pid_is_alive(payload.get("pid"))
    return {
        "active": active,
        "stale": bool(payload) and not active,
        "marker_path": str(marker),
        "payload": payload,
    }


class DatasetWriterActivityLease:
    """Own the live-writer marker until ``close`` is called."""

    def __init__(self, dataset_root: str | os.PathLike[str], *, run_id: str = ""):
        self.root = Path(dataset_root).resolve()
        self.marker = self.root / ACTIVITY_MARKER
        self.link_lock = self.root / SUPPLEMENT_LINK_LOCK
        self.index_mutation_lock = self.root / DATASET_INDEX_MUTATION_LOCK
        self.token = uuid4().hex
        self.closed = False
        self.root.mkdir(parents=True, exist_ok=True)
        if self.link_lock.exists():
            raise RuntimeError("offline supplement linkage is active for this dataset root")
        if self.index_mutation_lock.exists():
            raise RuntimeError("dataset v2 index migration is active for this dataset root")
        _atomic_json(
            self.marker,
            {
                "schema_version": "dataset-writer-activity-v1",
                "pid": os.getpid(),
                "token": self.token,
                "run_id": str(run_id or ""),
                "started_unix_sec": time.time(),
            },
        )
        if self.link_lock.exists():
            self.close()
            raise RuntimeError("offline supplement linkage started during writer acquisition")
        if self.index_mutation_lock.exists():
            self.close()
            raise RuntimeError("dataset v2 index migration started during writer acquisition")

    def update_run_id(self, run_id: str) -> None:
        if self.closed:
            return
        payload = _read_json(self.marker)
        if payload.get("token") != self.token:
            return
        payload["run_id"] = str(run_id or "")
        _atomic_json(self.marker, payload)

    def close(self) -> None:
        if self.closed:
            return
        if not self.marker.exists():
            self.closed = True
            return
        payload = _read_json(self.marker)
        if not payload:
            if not self.marker.exists():
                self.closed = True
                return
            raise RuntimeError(
                "dataset writer activity marker ownership could not be confirmed"
            )
        if payload.get("token") != self.token:
            self.closed = True
            return
        try:
            self.marker.unlink()
        except FileNotFoundError:
            pass
        self.closed = True

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


@contextmanager
def acquire_supplement_link_lock(dataset_root: str | os.PathLike[str]):
    """Acquire the dataset-local supplement lock without waiting."""

    root = Path(dataset_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = root / SUPPLEMENT_LINK_LOCK
    payload = {
        "schema_version": "offline-supplement-link-lock-v1",
        "pid": os.getpid(),
        "token": uuid4().hex,
        "started_unix_sec": time.time(),
    }
    try:
        descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        existing = _read_json(lock)
        if existing and not _pid_is_alive(existing.get("pid")):
            lock.unlink(missing_ok=True)
            descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        else:
            raise RuntimeError("another offline supplement link transaction is active") from exc
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        yield payload
    finally:
        existing = _read_json(lock)
        if existing.get("token") == payload["token"]:
            lock.unlink(missing_ok=True)
