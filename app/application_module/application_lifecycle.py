"""Qt-shell lifecycle authority; it does not own camera or pump semantics."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from PySide6 import QtCore, QtWidgets


class ApplicationLifecycleState(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    CLOSING = "closing"
    CLOSED = "closed"


@dataclass(frozen=True)
class ApplicationLifecycleReceipt:
    state: ApplicationLifecycleState
    reason: str
    completed_steps: tuple[str, ...]
    errors: tuple[str, ...]
    closed_monotonic_sec: float | None


class _CloseObserver(QtCore.QObject):
    def __init__(self, owner: ApplicationLifecycle) -> None:
        super().__init__()
        self._owner = owner

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if event.type() == QtCore.QEvent.Type.Close:
            if not self._owner.confirm_close():
                event.ignore()
                return True
            receipt = self._owner.prepare_close("window_close")
            if receipt.state is not ApplicationLifecycleState.CLOSED:
                event.ignore()
                return True
        return False


class ApplicationLifecycle:
    """One idempotent owner for shell-level close ordering and receipts."""

    def __init__(self) -> None:
        self._state = ApplicationLifecycleState.CREATED
        self._shell: QtWidgets.QWidget | None = None
        self._cleanup_steps: list[tuple[str, Callable[[], Any]]] = []
        self._completed: list[str] = []
        self._errors: list[str] = []
        self._reason = ""
        self._closed_at: float | None = None
        self._observer = _CloseObserver(self)
        self._exit_confirmed = False
        self._confirmation_open = False

    @property
    def state(self) -> ApplicationLifecycleState:
        return self._state

    def bind_shell(self, shell: QtWidgets.QWidget) -> None:
        if self._shell is not None and self._shell is not shell:
            raise RuntimeError("application lifecycle already owns a shell")
        self._shell = shell
        shell.installEventFilter(self._observer)

    def add_cleanup(self, name: str, cleanup: Callable[[], Any]) -> None:
        label = str(name).strip()
        if not label or not callable(cleanup):
            raise ValueError("cleanup name and callable are required")
        if self._state is not ApplicationLifecycleState.CREATED:
            raise RuntimeError("cleanup registration is closed after start")
        if any(existing == label for existing, _ in self._cleanup_steps):
            raise ValueError(f"cleanup already registered: {label}")
        self._cleanup_steps.append((label, cleanup))

    def mark_running(self) -> None:
        if self._state is not ApplicationLifecycleState.CREATED:
            raise RuntimeError(f"cannot start lifecycle from {self._state.value}")
        self._state = ApplicationLifecycleState.RUNNING

    def request_close(self, reason: str = "controlled_exit") -> dict[str, object]:
        if self._state is ApplicationLifecycleState.CLOSED:
            return {"accepted": True, "state": self._state.value, "idempotent": True}
        if not self.confirm_close():
            return {"accepted": False, "state": self._state.value, "reason": "operator_cancelled"}
        self.prepare_close(reason)
        shell = self._shell
        if self._state is ApplicationLifecycleState.CLOSED and shell is not None and shell.isVisible():
            QtCore.QTimer.singleShot(0, shell.close)
        return {"accepted": self._state is ApplicationLifecycleState.CLOSED,
                "state": self._state.value, "reason": self._reason, "errors": tuple(self._errors)}

    def confirm_close(self) -> bool:
        """One confirmation for title-bar X, Alt+F4 and the application command."""
        if self._exit_confirmed or self._state is ApplicationLifecycleState.CLOSED:
            return True
        if self._confirmation_open:
            return False
        shell = self._shell
        if shell is not None and shell.isVisible():
            self._confirmation_open = True
            try:
                answer = QtWidgets.QMessageBox.question(
                    shell, "Exit Dataset Builder",
                    "Exit the application?\n\n"
                    "After confirmation, pressure will be set to zero, recordings and "
                    "data will be finalized, and devices will be released.\n"
                    "The current run continues until you confirm.",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.No,
                )
            finally:
                self._confirmation_open = False
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
        self._exit_confirmed = True
        return True

    def prepare_close(self, reason: str) -> ApplicationLifecycleReceipt:
        if self._state is ApplicationLifecycleState.CLOSED:
            return self.receipt()
        if self._state is ApplicationLifecycleState.CLOSING:
            return self.receipt()
        self._state = ApplicationLifecycleState.CLOSING
        if self._shell is not None:
            self._shell.setEnabled(False)
        self._reason = str(reason or "application_close")
        self._errors.clear()
        for name, cleanup in reversed(self._cleanup_steps):
            if name in self._completed:
                continue
            try:
                completed = cleanup()
            except Exception as exc:  # noqa: BLE001 - keep the failed owner available for retry
                self._errors.append(f"{name}: {type(exc).__name__}: {exc}")
                self._state = ApplicationLifecycleState.RUNNING
                if self._shell is not None:
                    self._shell.setEnabled(True)
                    self._shell.setWindowTitle(f"Close pending - {self._errors[-1]}")
                return self.receipt()
            if completed is False:
                # A cooperating worker needs the Qt event loop to finish its stop.
                self._state = ApplicationLifecycleState.RUNNING
                QtCore.QTimer.singleShot(100, lambda: self.request_close(self._reason))
                return self.receipt()
            self._completed.append(name)
        self._state = ApplicationLifecycleState.CLOSED
        self._closed_at = time.monotonic()
        return self.receipt()

    def receipt(self) -> ApplicationLifecycleReceipt:
        return ApplicationLifecycleReceipt(
            state=self._state,
            reason=self._reason,
            completed_steps=tuple(self._completed),
            errors=tuple(self._errors),
            closed_monotonic_sec=self._closed_at,
        )


__all__ = [
    "ApplicationLifecycle",
    "ApplicationLifecycleReceipt",
    "ApplicationLifecycleState",
]
