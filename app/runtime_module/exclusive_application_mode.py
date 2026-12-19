"""Cross-process exclusion between formal acquisition and standalone editors."""

from __future__ import annotations

import os
from config.user_storage import RUNTIME_ROOT
from config.application_paths import USER_ROOT, PRODUCT_ROOT
from pathlib import Path
from typing import BinaryIO, Self

APPLICATION_MODE_LOCK_PATH = (
    RUNTIME_ROOT / "dataset_builder_application_mode.lock"
)


class ExclusiveApplicationMode:
    def __init__(self, owner: str, path: str | Path = APPLICATION_MODE_LOCK_PATH):
        self.owner = str(owner or "unknown")
        self.path = Path(path)
        self._handle: BinaryIO | None = None
        self._guards: list[ExclusiveApplicationMode] = []
        if path is APPLICATION_MODE_LOCK_PATH:
            # One account-wide lock across installations/profiles plus the original
            # installation lock for older builds. Explicit per-dataset locks stay local.
            common = USER_ROOT / "runtime" / "application.lock"
            old = PRODUCT_ROOT / "cache" / APPLICATION_MODE_LOCK_PATH.name
            shared = USER_ROOT.parent / "runtime" / "application.lock"
            for other in dict.fromkeys((shared, common, old)):
                if other != self.path and (other in (shared, common) or other.exists()):
                    self._guards.append(ExclusiveApplicationMode(owner, other))

    @property
    def acquired(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        if self._handle is not None:
            return True
        try:
            for guard in self._guards:
                if not guard.acquire():
                    return False
            return self._acquire_file()
        finally:
            if self._handle is None:
                for guard in reversed(self._guards):
                    guard.release()

    def _acquire_file(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
            for guard in reversed(self._guards):
                guard.release()

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback
        self.release()


__all__ = ["APPLICATION_MODE_LOCK_PATH", "ExclusiveApplicationMode"]
