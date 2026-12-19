# -*- coding: utf-8 -*-

"""Child-process file chooser so dialogs cannot stall the live OpenCV loop."""

from __future__ import annotations

import multiprocessing
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional


def _dialog_worker(connection, request: Dict[str, Any]) -> None:
    root = None
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        mode = str(request.get("mode") or "open")
        options = dict(request.get("options") or {})
        path = (
            filedialog.asksaveasfilename(**options)
            if mode == "save"
            else filedialog.askopenfilename(**options)
        )
        connection.send({"ok": True, "mode": mode, "path": str(path or "")})
    except Exception as exc:
        try:
            connection.send(
                {
                    "ok": False,
                    "mode": str(request.get("mode") or "open"),
                    "path": "",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        except Exception:
            pass
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        try:
            connection.close()
        except Exception:
            pass


@dataclass
class NonBlockingFileDialog:
    """Retryable one-child file chooser with confirmed ownership release."""

    context_factory: Callable[[str], Any] = multiprocessing.get_context
    join_timeout_sec: float = 0.05
    kill_after_terminate_attempts: int = 2
    _process: Any = None
    _connection: Any = None
    _child_connection: Any = None
    _process_started: bool = False
    _state: str = "idle"
    _terminate_attempts: int = 0
    _last_error: str = ""
    _result_received: bool = False

    @property
    def busy(self) -> bool:
        return any(
            resource is not None
            for resource in (
                self._process,
                self._connection,
                self._child_connection,
            )
        )

    @property
    def cleanup_pending(self) -> bool:
        return self._state == "cleanup_pending"

    def request(self, mode: str, **options) -> bool:
        if self.busy:
            return False
        self._state = "constructing"
        self._terminate_attempts = 0
        self._last_error = ""
        self._result_received = False
        try:
            context = self.context_factory("spawn")
            parent, child = context.Pipe(duplex=False)
            self._connection = parent
            self._child_connection = child
            process = context.Process(
                target=_dialog_worker,
                args=(child, {"mode": str(mode), "options": dict(options)}),
                daemon=True,
            )
            self._process = process
            process.start()
            self._process_started = True
            if not self._close_owned_connection("_child_connection"):
                self._state = "cleanup_pending"
                return True
            self._state = "active"
            return True
        except BaseException as start_error:
            self._last_error = f"{type(start_error).__name__}: {start_error}"
            self._state = "cleanup_pending"
            rollback_errors: list[BaseException] = []
            if not self._process_may_be_alive_after_start_error():
                self._release_stopped_resources(rollback_errors)
            if rollback_errors and hasattr(start_error, "add_note"):
                for rollback_error in rollback_errors[:4]:
                    start_error.add_note(
                        f"file-dialog construction rollback failed: {rollback_error!r}"
                    )
            raise

    def poll(self) -> Optional[Dict[str, Any]]:
        if not self.busy:
            return None
        result: Optional[Dict[str, Any]] = None
        if self._connection is not None:
            try:
                if self._connection.poll():
                    result = dict(self._connection.recv())
                    self._result_received = True
                    self._close_owned_connection("_connection")
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                result = {
                    "ok": False,
                    "mode": "",
                    "path": "",
                    "error": f"file dialog pipe failed: {self._last_error}",
                }
                self._close_owned_connection("_connection")
        alive = self._process_is_alive()
        if alive is False:
            exitcode = getattr(self._process, "exitcode", None)
            had_result = self._result_received
            release_errors: list[BaseException] = []
            self._release_stopped_resources(release_errors)
            if release_errors:
                self._last_error = "; ".join(
                    f"{type(exc).__name__}: {exc}" for exc in release_errors
                )
            if result is not None:
                if not self.busy:
                    self._result_received = False
                return result
            if had_result:
                if not self.busy:
                    self._result_received = False
                return None
            return {
                "ok": False,
                "mode": "",
                "path": "",
                "error": f"file dialog process exited with code {exitcode}",
            }
        if result is not None:
            self._state = "cleanup_pending"
        return result

    def close(self) -> bool:
        if not self.busy:
            self._state = "idle"
            return True
        self._state = "cleanup_pending"
        self._close_owned_connection("_connection")
        self._close_owned_connection("_child_connection")
        process = self._process
        if process is None:
            return self._finish_if_released()
        alive = self._process_is_alive()
        if alive is not False:
            self._terminate_attempts += 1
            terminate_failed = False
            try:
                process.terminate()
            except BaseException as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                terminate_failed = True
            if not terminate_failed:
                self._bounded_join()
                alive = self._process_is_alive()
            elif self._terminate_attempts < max(
                1, int(self.kill_after_terminate_attempts)
            ):
                return False
        if alive is not False and self._terminate_attempts >= max(
            1, int(self.kill_after_terminate_attempts)
        ):
            kill = getattr(process, "kill", None)
            if not callable(kill):
                self._last_error = "file dialog process has no callable kill()"
                return False
            try:
                kill()
            except BaseException as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                return False
            self._bounded_join()
            alive = self._process_is_alive()
        if alive is not False:
            self._last_error = "file dialog process exit is not yet confirmed"
            return False
        release_errors: list[BaseException] = []
        self._release_stopped_resources(release_errors)
        if release_errors:
            self._last_error = "; ".join(
                f"{type(exc).__name__}: {exc}" for exc in release_errors
            )
            return False
        return self._finish_if_released()

    def get_status(self) -> Dict[str, Any]:
        return {
            "state": self._state,
            "busy": self.busy,
            "cleanup_pending": self.cleanup_pending,
            "process_started": self._process_started,
            "terminate_attempts": self._terminate_attempts,
            "owns_process": self._process is not None,
            "owns_parent_connection": self._connection is not None,
            "owns_child_connection": self._child_connection is not None,
            "last_error": self._last_error,
            "result_received": self._result_received,
        }

    def _process_is_alive(self) -> Optional[bool]:
        if self._process is None:
            return False
        if not self._process_started:
            return False
        try:
            return bool(self._process.is_alive())
        except BaseException as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return None

    def _process_may_be_alive(self) -> bool:
        return self._process_is_alive() is not False

    def _process_may_be_alive_after_start_error(self) -> bool:
        if self._process is None:
            return False
        try:
            alive = bool(self._process.is_alive())
        except BaseException:
            # process.start() may fail after the child has been created.  If
            # its state cannot be queried, ownership must be retained until a
            # later bounded close attempt confirms that the child exited.
            self._process_started = True
            return True
        if alive:
            self._process_started = True
            return True
        try:
            pid = getattr(self._process, "pid", None)
        except BaseException:
            pid = None
        if pid is not None:
            self._process_started = True
            return True
        return False

    def _bounded_join(self) -> bool:
        if self._process is None or not self._process_started:
            return True
        try:
            self._process.join(timeout=max(0.0, float(self.join_timeout_sec)))
            return True
        except BaseException as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return False

    def _close_owned_connection(self, attribute: str) -> bool:
        connection = getattr(self, attribute)
        if connection is None:
            return True
        try:
            connection.close()
        except BaseException as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return False
        setattr(self, attribute, None)
        return True

    def _release_stopped_resources(self, errors: list[BaseException]) -> None:
        if self._process is not None:
            if self._process_started:
                try:
                    self._process.join(timeout=0.0)
                except BaseException as exc:
                    errors.append(exc)
            close_process = getattr(self._process, "close", None)
            process_close_succeeded = not callable(close_process)
            if callable(close_process):
                try:
                    close_process()
                except BaseException as exc:
                    errors.append(exc)
                else:
                    process_close_succeeded = True
            if process_close_succeeded:
                self._process = None
                self._process_started = False
        for attribute in ("_connection", "_child_connection"):
            if not self._close_owned_connection(attribute):
                errors.append(RuntimeError(self._last_error or f"failed to close {attribute}"))
        self._finish_if_released()

    def _finish_if_released(self) -> bool:
        if self.busy:
            self._state = "cleanup_pending"
            return False
        self._state = "idle"
        self._terminate_attempts = 0
        self._result_received = False
        return True
