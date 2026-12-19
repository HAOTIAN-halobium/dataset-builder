# -*- coding: utf-8 -*-

"""Composition root for the live frame acquisition runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from hardware_source.camera_factory import (
    create_camera_source,
    create_camera_source_from_spec,
    get_camera_source_spec,
)
from hardware_source.frame_source import FrameSource
from runtime_module.frame_hub import FrameHub
from runtime_module.raw_record_worker import RawRecordWorker


@dataclass
class AcquisitionRuntime:
    """Own the composed frame source, frame hub, and raw-record worker."""

    frame_source: FrameSource
    frame_hub: Any
    raw_record_worker: Any

    _source_started: bool = field(default=False, init=False, repr=False)
    _frame_hub_start_attempted: bool = field(default=False, init=False, repr=False)
    _frame_hub_started: bool = field(default=False, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def adopt_already_started(self) -> None:
        """Own a source and FrameHub that the caller already started."""

        if self._closed:
            raise RuntimeError("AcquisitionRuntime is already closed")
        self._source_started = True
        self._frame_hub_start_attempted = True
        self._frame_hub_started = True

    def start(self) -> bool:
        """Start the source before starting FrameHub."""
        if self._closed:
            raise RuntimeError("AcquisitionRuntime is already closed")
        if self._frame_hub_started:
            return True

        try:
            if not self._source_started:
                if not self.frame_source.start():
                    return False
                self._source_started = True

            self._frame_hub_start_attempted = True
            self.frame_hub.start()
            self._frame_hub_started = True
            return True
        except Exception as start_error:
            try:
                self.close()
            except Exception as cleanup_error:
                if hasattr(start_error, "add_note"):
                    start_error.add_note(
                        f"AcquisitionRuntime cleanup also failed: {cleanup_error!r}"
                    )
            raise

    def stop(self) -> bool:
        """Stop owned active workers while leaving the source open."""
        errors = []
        stopped = True

        if bool(getattr(self.raw_record_worker, "is_recording", False)):
            try:
                raw_stopped = self.raw_record_worker.stop()
                if raw_stopped is False:
                    stopped = False
            except Exception as exc:
                stopped = False
                errors.append(exc)

        if self._frame_hub_start_attempted:
            hub_stopped = True
            try:
                hub_stopped = self.frame_hub.stop() is not False
            except Exception as exc:
                hub_stopped = False
                errors.append(exc)
            if hub_stopped:
                self._frame_hub_start_attempted = False
                self._frame_hub_started = False
            else:
                stopped = False

        if errors:
            primary_error = errors[0]
            if hasattr(primary_error, "add_note"):
                for secondary_error in errors[1:]:
                    primary_error.add_note(
                        "AcquisitionRuntime independent stop also failed: "
                        f"{secondary_error!r}"
                    )
            raise primary_error
        return stopped

    def close(self) -> None:
        """Close only after every owned worker and source confirms completion."""
        if self._closed:
            return

        stop_result = self.stop()

        hub_running = False
        if hasattr(self.frame_hub, "is_running"):
            try:
                hub_running = bool(self.frame_hub.is_running())
            except Exception as exc:
                raise RuntimeError(
                    "AcquisitionRuntime could not confirm FrameHub stop state"
                ) from exc

        if stop_result is False or hub_running:
            raise RuntimeError(
                "AcquisitionRuntime refused to close frame source while an "
                "owned recording worker or FrameHub remains unresolved"
            )

        self.frame_source.close()
        self._source_started = False
        self._closed = True


def build_acquisition_runtime(
    output_dir: str,
    *,
    acquisition_execution_mode: str = "thread",
    camera_source_spec: Optional[Dict[str, Any]] = None,
    frame_source_factory: Callable[[], FrameSource] = create_camera_source,
    frame_hub_factory: Callable[..., Any] = FrameHub,
    process_frame_hub_factory: Optional[Callable[..., Any]] = None,
    raw_record_worker_factory: Callable[..., Any] = RawRecordWorker,
    frame_hub_kwargs: Optional[Dict[str, Any]] = None,
    process_frame_hub_kwargs: Optional[Dict[str, Any]] = None,
    raw_record_worker_kwargs: Optional[Dict[str, Any]] = None,
) -> AcquisitionRuntime:
    """Construct the acquisition runtime without starting hardware or workers."""
    execution_mode = str(acquisition_execution_mode).strip().lower()
    if execution_mode not in {"thread", "process_candidate"}:
        raise ValueError(
            "acquisition_execution_mode must be 'thread' or 'process_candidate'"
        )
    source = None
    frame_hub = None
    try:
        hub_kwargs = dict(frame_hub_kwargs or {})
        if execution_mode == "thread":
            source = (
                create_camera_source_from_spec(camera_source_spec)
                if camera_source_spec is not None
                and frame_source_factory is create_camera_source
                else frame_source_factory()
            )
            frame_hub = frame_hub_factory(source, **hub_kwargs)
        else:
            if frame_source_factory is not create_camera_source:
                raise ValueError(
                    "process_candidate requires a serialized source spec; "
                    "inject process_frame_hub_factory for no-hardware tests"
                )
            if process_frame_hub_factory is None:
                from runtime_module.process_isolated_frame_hub import (
                    ProcessIsolatedFrameHub,
                )

                process_frame_hub_factory = ProcessIsolatedFrameHub
            candidate_kwargs = dict(process_frame_hub_kwargs or {})
            duplicate_keys = set(hub_kwargs).intersection(candidate_kwargs)
            if duplicate_keys:
                raise ValueError(
                    "duplicate process/frame hub settings: "
                    f"{sorted(duplicate_keys)}"
                )
            frame_hub = process_frame_hub_factory(
                dict(camera_source_spec or get_camera_source_spec()),
                **hub_kwargs,
                **candidate_kwargs,
            )
            # The proxy owns both the child camera lifecycle and the existing
            # parent-facing FrameHub contract. It intentionally does not expose

            source = frame_hub

        raw_kwargs = dict(raw_record_worker_kwargs or {})
        raw_worker = raw_record_worker_factory(
            frame_hub=frame_hub,
            output_dir=output_dir,
            **raw_kwargs,
        )
    except Exception as construction_error:
        cleanup_errors = []
        if frame_hub is not None:
            try:
                frame_hub.stop()
            except Exception as exc:
                cleanup_errors.append(exc)
        if source is not None:
            try:
                source.close()
            except Exception as exc:
                cleanup_errors.append(exc)
        if cleanup_errors and hasattr(construction_error, "add_note"):
            construction_error.add_note(
                f"Acquisition construction rollback also failed: {cleanup_errors!r}"
            )
        raise

    return AcquisitionRuntime(
        frame_source=source,
        frame_hub=frame_hub,
        raw_record_worker=raw_worker,
    )
