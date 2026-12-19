# -*- coding: utf-8 -*-

"""Transactional startup boundary for the formal UI and RAW recorders."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List


class DualRecordingStartError(RuntimeError):
    """Startup failure; the pressure owner may defer rollback until after zero."""

    def __init__(self, message: str, *, cleanup_errors=None):
        super().__init__(message)
        self.cleanup_errors = list(cleanup_errors or [])


@dataclass
class DualRecordingStartTransaction:
    """Start selected streams; evidence owners retain failed handles for zero-first cleanup."""

    ui_recorder: Any
    raw_recorder: Any
    started: List[Any] = field(default_factory=list)
    candidate_paths: List[Path] = field(default_factory=list)
    protected_paths: set[Path] = field(default_factory=set)
    defer_rollback: bool = False

    def _prepare(self) -> None:
        for recorder in (self.ui_recorder, self.raw_recorder):
            if bool(getattr(recorder, "is_recording", False)) or getattr(recorder, "writer", None) is not None:
                raise DualRecordingStartError("recording startup requires both previous recorders to be stopped")
            path = self._current_path(recorder)
            if path is not None:
                self.protected_paths.add(path.resolve())

    def start(self, ui_start, raw_start) -> Dict[str, Any]:
        self._prepare()
        try:
            self.started.append(self.ui_recorder)
            ui_start()
            self._remember_path(self.ui_recorder)
            self._assert_ready(self.ui_recorder, "UI")
            self.started.append(self.raw_recorder)
            raw_start()
            self._remember_path(self.raw_recorder)
            self._assert_ready(self.raw_recorder, "RAW")
        except Exception as exc:
            self._remember_path(self.ui_recorder)
            self._remember_path(self.raw_recorder)
            cleanup_errors = [] if self.defer_rollback else self.rollback()
            raise DualRecordingStartError(
                f"dual recording startup failed: {type(exc).__name__}: {exc}",
                cleanup_errors=cleanup_errors,
            ) from exc
        return {
            "started": True,
            "ui_active": self._is_ready(self.ui_recorder),
            "raw_active": self._is_ready(self.raw_recorder),
        }

    def start_ui_only(
        self,
        ui_start,
        *,
        recording_policy: str = "ui_only",
    ) -> Dict[str, Any]:
        """Start only UI under an already validated recording policy."""

        if bool(getattr(self.raw_recorder, "is_recording", False)) or self._is_ready(
            self.raw_recorder
        ):
            raise DualRecordingStartError(
                "UI-only recording refused because RAW is already active"
            )
        self._prepare()
        try:
            self.started.append(self.ui_recorder)
            ui_start()
            self._remember_path(self.ui_recorder)
            self._assert_ready(self.ui_recorder, "UI")
            if bool(getattr(self.raw_recorder, "is_recording", False)) or self._is_ready(
                self.raw_recorder
            ):
                self.started.append(self.raw_recorder)
                self._remember_path(self.raw_recorder)
                raise RuntimeError("RAW became active during UI-only startup")
        except Exception as exc:
            self._remember_path(self.ui_recorder)
            cleanup_errors = [] if self.defer_rollback else self.rollback()
            raise DualRecordingStartError(
                f"UI-only recording startup failed: {type(exc).__name__}: {exc}",
                cleanup_errors=cleanup_errors,
            ) from exc
        return {
            "started": True,
            "ui_active": self._is_ready(self.ui_recorder),
            "raw_active": False,
            "recording_policy": str(recording_policy),
        }

    def start_raw_only(self, raw_start, *, recording_policy="raw_only") -> Dict[str, Any]:
        """Start RAW atomically, preserving ownership when rollback cannot finish."""
        self._prepare()
        try:
            self.started.append(self.raw_recorder)
            raw_start()
            self._remember_path(self.raw_recorder)
            self._assert_ready(self.raw_recorder, "RAW")
            if self._is_ready(self.ui_recorder):
                self.started.append(self.ui_recorder)
                self._remember_path(self.ui_recorder)
                raise RuntimeError("UI became active during RAW-only startup")
        except Exception as exc:
            self._remember_path(self.raw_recorder)
            cleanup_errors = [] if self.defer_rollback else self.rollback()
            raise DualRecordingStartError(
                f"RAW-only recording startup failed: {type(exc).__name__}: {exc}",
                cleanup_errors=cleanup_errors,
            ) from exc
        return {"started": True, "ui_active": False, "raw_active": True,
                "recording_policy": str(recording_policy)}

    def rollback(self) -> List[str]:
        errors: List[str] = []
        for recorder in reversed(self.started):
            try:
                recorder.stop()
            except Exception as exc:
                errors.append(f"stop {type(recorder).__name__}: {exc}")
            self._remember_path(recorder)
        if errors:
            # An unfinished writer still owns its files; retain evidence for retry.
            return errors
        for path in self.candidate_paths:
            for candidate in (path, path.with_suffix(".metadata.json"), path.with_suffix(".frames.csv")):
                try:
                    if candidate.exists():
                        candidate.unlink()
                except Exception as exc:
                    errors.append(f"delete {candidate}: {exc}")
        return errors

    def _remember_path(self, recorder) -> None:
        path = self._current_path(recorder)
        if path is not None and path.resolve() not in self.protected_paths and path not in self.candidate_paths:
            self.candidate_paths.append(path)

    @staticmethod
    def _current_path(recorder) -> Path | None:
        current_path = str(getattr(recorder, "current_filepath", "") or "")
        if current_path:
            path = Path(current_path)
        else:
            current_name = str(getattr(recorder, "current_filename", "") or "")
            output_dir = str(getattr(recorder, "output_dir", "") or "")
            if not current_name or not output_dir:
                return None
            path = Path(output_dir) / current_name
        return path

    @staticmethod
    def _is_ready(recorder) -> bool:
        status_getter = getattr(recorder, "get_status", None)
        if callable(status_getter):
            status = status_getter()
            if isinstance(status, dict):
                writer_status = status.get("writer_status", {})
                if isinstance(writer_status, dict) and writer_status:
                    return bool(writer_status.get("ready"))
        writer = getattr(recorder, "writer", None)
        ready_getter = getattr(writer, "is_ready", None)
        if callable(ready_getter):
            return bool(ready_getter())
        return bool(getattr(recorder, "is_recording", False))

    def _assert_ready(self, recorder, label: str) -> None:
        if not self._is_ready(recorder):
            raise RuntimeError(f"{label} recorder did not acknowledge readiness")
