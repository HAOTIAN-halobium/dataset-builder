"""Single application-owned lifecycle authority for the live runtime."""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from collections.abc import Callable
from enum import Enum
from typing import Any

from runtime_module.terminal_receipt import (
    ResourceReleaseOutcome,
    ResourceReleaseState,
    TerminalKind,
    TerminalReceiptSession,
)


class LiveLifecycleState(str, Enum):
    BUILDING = "building"
    ACTIVE = "active"
    CLEANUP_PENDING = "cleanup_pending"
    CLOSED = "closed"


def _add_cleanup_note(
    primary_error: BaseException,
    label: str,
    cleanup_error: BaseException,
) -> None:
    if hasattr(primary_error, "add_note"):
        primary_error.add_note(f"{label} also failed: {cleanup_error!r}")


class LiveRuntimeLifecycleService:
    """Own live resources from incremental construction through confirmed close."""

    _RESOURCE_ATTRIBUTES = (
        "pressure_sequence_editor",
        "operator_finalize_dialog",
        "bad_point_reason_dialog",
        "generation_state_selector_window",
        "live_tk_ui_host",
        "ui_event_boundary",
        "highgui_window",
        "vision_recipe_dispatcher",
        "recorder_ui",
        "recorder_raw",
        "pressure_telemetry_recorder",
        "writer",
        "vision_worker",
        "runtime",
        "pump",
        "runtime_diagnostic_sidecar",
    )

    def __init__(self) -> None:
        self.runtime: Any = None
        self.pump: Any = None
        self.pump_shutdown: Callable[[], Any] | None = None
        self.vision_worker: Any = None
        self.recorder_ui: Any = None
        self.recorder_raw: Any = None
        self.writer: Any = None
        self.pressure_telemetry_recorder: Any = None
        self.pressure_sequence_editor: Any = None
        self.operator_finalize_dialog: Any = None
        self.bad_point_reason_dialog: Any = None
        self.generation_state_selector_window: Any = None
        self.live_tk_ui_host: Any = None
        self.ui_event_boundary: Any = None
        self.highgui_window: Any = None
        self.vision_recipe_dispatcher: Any = None
        self.runtime_diagnostic_sidecar: Any = None
        self._state = LiveLifecycleState.BUILDING
        self._completed_steps: set[str] = set()
        self._attempt_counts: dict[str, int] = defaultdict(int)
        self._last_cleanup_errors: deque[str] = deque(maxlen=8)
        self._pending_step_results: dict[str, Any] = {}
        self._final_raw_name: str | None = None
        self._terminal_receipt_session: TerminalReceiptSession | None = None
        self._lock = threading.RLock()

    @property
    def state(self) -> LiveLifecycleState:
        return self._state

    def activate(self, runtime: Any, pump: Any) -> None:
        self._claim("runtime", runtime)
        self._claim("pump", pump)

    def set_pump(self, pump: Any) -> None:
        """Claim the pump immediately, before camera/runtime construction."""

        self._claim("pump", pump)

    def set_runtime(self, runtime: Any) -> None:
        """Claim the assembled acquisition runtime without reclaiming the pump."""

        self._claim("runtime", runtime)

    def set_vision_worker(self, vision_worker: Any) -> None:
        self._claim("vision_worker", vision_worker)

    def set_recording_resources(
        self,
        recorder_ui: Any = None,
        recorder_raw: Any = None,
        writer: Any = None,
    ) -> None:
        if recorder_ui is not None:
            self._claim("recorder_ui", recorder_ui)
        if recorder_raw is not None:
            self._claim("recorder_raw", recorder_raw)
        if writer is not None:
            self._claim("writer", writer)

    def set_pressure_telemetry_recorder(self, recorder: Any) -> None:
        self._claim("pressure_telemetry_recorder", recorder)

    def set_pressure_sequence_editor(self, editor: Any) -> None:
        self._claim("pressure_sequence_editor", editor)

    def set_operator_finalize_dialog(self, dialog: Any) -> None:
        self._claim("operator_finalize_dialog", dialog)

    def set_bad_point_reason_dialog(self, dialog: Any) -> None:
        self._claim("bad_point_reason_dialog", dialog)

    def set_generation_state_resources(
        self,
        *,
        window: Any = None,
        dispatcher: Any = None,
    ) -> None:
        if window is not None:
            self._claim("generation_state_selector_window", window)
        if dispatcher is not None:
            self._claim("vision_recipe_dispatcher", dispatcher)

    def set_ui_event_boundary(self, boundary: Any) -> None:
        self._claim("ui_event_boundary", boundary)

    def set_live_tk_ui_host(self, host: Any) -> None:
        self._claim("live_tk_ui_host", host)

    def set_highgui_window(self, window: Any) -> None:
        self._claim("highgui_window", window)

    def set_runtime_diagnostic_sidecar(self, sidecar: Any) -> None:
        self._claim("runtime_diagnostic_sidecar", sidecar)

    def set_terminal_receipt_session(
        self,
        session: TerminalReceiptSession,
    ) -> None:
        with self._lock:
            if (
                self._terminal_receipt_session is not None
                and self._terminal_receipt_session is not session
            ):
                raise RuntimeError("terminal receipt session already has an owner")
            self._terminal_receipt_session = session

    def mark_root_exception(self, error: BaseException) -> None:
        session = self._terminal_receipt_session
        if session is None:
            return
        from runtime_module.fault_contract import FaultTracker

        fault = FaultTracker("runtime.main").report_exception(
            "root_exception",
            error,
            recovery_owner="application_lifecycle",
            evidence_status="terminal_receipt_required",
        )
        session.set_terminal(
            TerminalKind.ROOT_EXCEPTION,
            f"{type(error).__name__}: {error}"[:640],
            root_fault=fault,
        )

    def finalize_terminal_receipt(self):
        session = self._terminal_receipt_session
        if session is None:
            return None
        status = self.get_status()
        release_confirmed = bool(
            status["state"] == LiveLifecycleState.CLOSED.value
            and not status["owned_resources"]
            and not status["pending_finalization_steps"]
        )
        if release_confirmed and "finalization" in session.planned_phases:
            session.complete_phase("finalization", stage="resource_release_confirmed")
        release = ResourceReleaseOutcome(
            state=(
                ResourceReleaseState.CONFIRMED.value
                if release_confirmed
                else ResourceReleaseState.INCOMPLETE.value
            ),
            completed_steps=tuple(status["completed_steps"]),
            pending_resources=tuple(status["owned_resources"]),
            errors=(
                ()
                if release_confirmed
                else tuple(status["recent_cleanup_errors"])
                or ("resource release was not confirmed",)
            ),
        )
        return session.finalize(release)

    def adopt_started_acquisition(self) -> None:
        """Mark already-started, owned resources active without starting them twice."""
        with self._lock:
            if self._state not in {LiveLifecycleState.BUILDING, LiveLifecycleState.ACTIVE}:
                raise RuntimeError("Cannot adopt acquisition during or after cleanup")
            if self.runtime is None or self.pump is None:
                raise RuntimeError("Runtime and pump must be claimed before adoption")
            self._state = LiveLifecycleState.ACTIVE

    def start_acquisition(self) -> bool:
        with self._lock:
            if self._state == LiveLifecycleState.CLOSED:
                raise RuntimeError("live lifecycle is already closed")
            if self._state == LiveLifecycleState.CLEANUP_PENDING:
                raise RuntimeError("live lifecycle cleanup is still pending")
            if self.runtime is None or self.pump is None:
                raise RuntimeError("runtime and pump must be claimed before start")
            try:
                started = self.runtime.start()
            except BaseException as start_error:
                self._rollback_start(primary_error=start_error)
                raise
            if not started:
                self._rollback_start(primary_error=None)
                return False
            self._state = LiveLifecycleState.ACTIVE
            return True

    def cleanup(self) -> None:
        with self._lock:
            if self._state == LiveLifecycleState.CLOSED:
                return
            self._state = LiveLifecycleState.CLEANUP_PENDING
            errors: list[tuple[str, BaseException]] = []

            self._close_simple_resource(
                "pressure_sequence_editor_close",
                "Pressure sequence editor close",
                "pressure_sequence_editor",
                errors,
            )
            self._close_simple_resource(
                "operator_finalize_dialog_close",
                "Operator finalize dialog close",
                "operator_finalize_dialog",
                errors,
            )
            self._close_simple_resource(
                "bad_point_reason_dialog_close",
                "Bad-point reason dialog close",
                "bad_point_reason_dialog",
                errors,
            )
            self._close_simple_resource(
                "generation_state_selector_close",
                "Generation-state selector close",
                "generation_state_selector_window",
                errors,
            )
            self._close_simple_resource(
                "live_tk_ui_host_close",
                "Live Tk UI host close",
                "live_tk_ui_host",
                errors,
            )
            self._close_simple_resource(
                "ui_event_boundary_close",
                "UI event boundary close",
                "ui_event_boundary",
                errors,
            )
            self._close_simple_resource(
                "highgui_window_close",
                "HighGUI window close",
                "highgui_window",
                errors,
            )

            self._attempt_method(
                "vision_recipe_dispatcher_stop",
                "Vision recipe dispatcher stop",
                "vision_recipe_dispatcher",
                "shutdown",
                errors,
                false_message=(
                    "vision recipe dispatcher shutdown incomplete; a prepare "
                    "or plugin cleanup worker remains unresolved"
                ),
                clear_resource=True,
            )
            self._stop_recorder(
                "ui_recorder_stop",
                "UI recorder stop",
                "recorder_ui",
                errors,
            )
            self._stop_recorder(
                "raw_recorder_stop",
                "Raw recorder stop",
                "recorder_raw",
                errors,
                capture_raw_name=True,
            )
            self._close_simple_resource(
                "pressure_telemetry_close",
                "Pressure telemetry close",
                "pressure_telemetry_recorder",
                errors,
            )

            if "raw_recorder_stop" in self._completed_steps:
                if self.writer is None or not self._final_raw_name:
                    self._completed_steps.add("final_raw_link")
                else:
                    self._attempt_callback(
                        "final_raw_link",
                        "Final video link",
                        lambda: self.writer.link_video(self._final_raw_name),
                        errors,
                    )
            if "final_raw_link" in self._completed_steps:
                self._attempt_method(
                    "dataset_writer_close",
                    "Dataset writer lease release",
                    "writer",
                    "close",
                    errors,
                    missing_method_is_success=True,
                    clear_resource=True,
                )

            self._attempt_method(
                "vision_worker_stop",
                "Vision worker stop",
                "vision_worker",
                "stop",
                errors,
                false_message=(
                    "VisionWorker stop was not confirmed; acquisition "
                    "resources remain open."
                ),
                clear_resource=True,
            )
            if {
                "vision_worker_stop",
                "raw_recorder_stop",
            }.issubset(self._completed_steps):
                self._attempt_method(
                    "acquisition_runtime_stop",
                    "Acquisition runtime stop",
                    "runtime",
                    "stop",
                    errors,
                    false_message="Acquisition runtime stop was not confirmed",
                    clear_resource=False,
                )

            if self.pump_shutdown is not None:
                self._attempt_callback("pump_soft_landing", "All-channel zero", self.pump_shutdown, errors)
            else:
                self._attempt_method(
                    "pump_soft_landing",
                    "Pump soft landing",
                    "pump",
                    "safe_soft_landing",
                    errors,
                    clear_resource=False,
                )

            if "acquisition_runtime_stop" in self._completed_steps:
                self._attempt_method(
                    "acquisition_runtime_close",
                    "Acquisition runtime close",
                    "runtime",
                    "close",
                    errors,
                    clear_resource=True,
                )
            if "pump_soft_landing" in self._completed_steps:
                self._attempt_method(
                    "pump_connection_close",
                    "Pump connection close",
                    "pump",
                    "close",
                    errors,
                    missing_method_is_success=True,
                    clear_resource=True,
                )

            sidecar = self.runtime_diagnostic_sidecar
            if sidecar is not None:
                marker = getattr(sidecar, "record_marker", None)
                if callable(marker):
                    try:
                        marker(
                            "lifecycle_cleanup_summary",
                            {
                                "lifecycle_state": self._state.value,
                                "completed_steps": sorted(self._completed_steps),
                                "attempt_counts": dict(
                                    sorted(self._attempt_counts.items())
                                ),
                                "remaining_owned_resources": [
                                    name
                                    for name in self._RESOURCE_ATTRIBUTES
                                    if name != "runtime_diagnostic_sidecar"
                                    and getattr(self, name) is not None
                                ],
                                "cleanup_errors": [
                                    f"{label}: {type(error).__name__}: {error}"[:320]
                                    for label, error in errors[-8:]
                                ],
                            },
                        )
                    except BaseException as exc:  # diagnostic evidence only
                        self._last_cleanup_errors.append(
                            "Runtime diagnostic cleanup marker: "
                            f"{type(exc).__name__}: {exc}"[:320]
                        )
                self._close_simple_resource(
                    "runtime_diagnostic_sidecar_close",
                    "Runtime diagnostic sidecar close",
                    "runtime_diagnostic_sidecar",
                    errors,
                )

            if self._all_resources_released():
                self._state = LiveLifecycleState.CLOSED
                self._final_raw_name = None
            if errors:
                self._raise_cleanup_errors(errors)

    def cleanup_preserving(self, primary_error: BaseException) -> None:
        try:
            self.cleanup()
        except BaseException as cleanup_error:  # noqa: BLE001 - preserve caller error
            _add_cleanup_note(primary_error, "Live session cleanup", cleanup_error)
            cleanup_notes = list(getattr(cleanup_error, "__notes__", []))
            if hasattr(primary_error, "add_note"):
                for note in cleanup_notes[:8]:
                    primary_error.add_note(f"Live session cleanup detail: {note}")
                if len(cleanup_notes) > 8:
                    primary_error.add_note(
                        "Live session cleanup detail overflow: "
                        f"{len(cleanup_notes) - 8} additional note(s)"
                    )

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state.value,
                "owned_resources": [
                    name
                    for name in self._RESOURCE_ATTRIBUTES
                    if getattr(self, name) is not None
                ],
                "completed_steps": sorted(self._completed_steps),
                "attempt_counts": dict(sorted(self._attempt_counts.items())),
                "pending_finalization_steps": sorted(self._pending_step_results),
                "recent_cleanup_errors": list(self._last_cleanup_errors),
            }

    def _claim(self, attribute: str, resource: Any) -> None:
        if resource is None:
            return
        with self._lock:
            if self._state in {
                LiveLifecycleState.CLEANUP_PENDING,
                LiveLifecycleState.CLOSED,
            }:
                raise RuntimeError(
                    f"cannot claim {attribute} after lifecycle cleanup began"
                )
            current = getattr(self, attribute)
            if current is not None and current is not resource:
                raise RuntimeError(f"{attribute} already has a different owner")
            setattr(self, attribute, resource)

    def _rollback_start(self, primary_error: BaseException | None) -> None:
        errors: list[tuple[str, BaseException]] = []
        self._attempt_method(
            "acquisition_runtime_close",
            "Acquisition runtime startup rollback",
            "runtime",
            "close",
            errors,
            false_message="Acquisition runtime startup rollback was not confirmed",
            clear_resource=True,
        )
        if "acquisition_runtime_close" in self._completed_steps:
            self._completed_steps.add("acquisition_runtime_stop")
        self._attempt_method(
            "pump_soft_landing",
            "Pump startup rollback soft landing",
            "pump",
            "safe_soft_landing",
            errors,
            clear_resource=False,
        )
        if "pump_soft_landing" in self._completed_steps:
            self._attempt_method(
                "pump_connection_close",
                "Pump startup rollback connection close",
                "pump",
                "close",
                errors,
                missing_method_is_success=True,
                clear_resource=True,
            )
        self._state = (
            LiveLifecycleState.CLOSED
            if self._all_resources_released()
            else LiveLifecycleState.CLEANUP_PENDING
        )
        if primary_error is not None:
            for label, cleanup_error in errors:
                _add_cleanup_note(primary_error, label, cleanup_error)
            return
        if errors:
            self._raise_cleanup_errors(errors)

    def _close_simple_resource(
        self,
        step: str,
        label: str,
        attribute: str,
        errors: list[tuple[str, BaseException]],
    ) -> None:
        self._attempt_method(
            step,
            label,
            attribute,
            "close",
            errors,
            false_message=f"{label} was not confirmed",
            clear_resource=True,
        )

    def _stop_recorder(
        self,
        step: str,
        label: str,
        attribute: str,
        errors: list[tuple[str, BaseException]],
        *,
        capture_raw_name: bool = False,
    ) -> None:
        if step in self._completed_steps:
            return
        recorder = getattr(self, attribute)
        if recorder is None:
            self._completed_steps.add(step)
            return
        if step not in self._pending_step_results:
            try:
                needs_stop = bool(
                    getattr(recorder, "is_recording", False)
                    or getattr(recorder, "writer", None) is not None
                )
            except BaseException as exc:  # noqa: BLE001 - continue independent cleanup
                self._attempt_counts[step] += 1
                self._record_cleanup_error(label, exc, errors)
                return
            if not needs_stop:
                self._completed_steps.add(step)
                setattr(self, attribute, None)
                return

        def on_success(result: Any) -> None:
            if capture_raw_name and result:
                self._final_raw_name = str(result)
            setattr(self, attribute, None)

        self._attempt_callback(
            step,
            label,
            lambda: recorder.stop(),
            errors,
            false_message=f"{label} was not confirmed",
            on_success=on_success,
        )

    def _attempt_method(
        self,
        step: str,
        label: str,
        attribute: str,
        method_name: str,
        errors: list[tuple[str, BaseException]],
        *,
        false_message: str = "",
        missing_method_is_success: bool = False,
        clear_resource: bool,
    ) -> None:
        if step in self._completed_steps:
            return
        resource = getattr(self, attribute)
        if resource is None:
            self._completed_steps.add(step)
            return
        try:
            callback = getattr(resource, method_name, None)
        except BaseException as exc:  # noqa: BLE001 - continue independent cleanup
            self._attempt_counts[step] += 1
            self._record_cleanup_error(label, exc, errors)
            return
        if not callable(callback):
            if missing_method_is_success:
                self._completed_steps.add(step)
                if clear_resource:
                    setattr(self, attribute, None)
                return
            self._attempt_counts[step] += 1
            self._record_cleanup_error(
                label,
                RuntimeError(f"{attribute}.{method_name} is not callable"),
                errors,
            )
            return

        def on_success(_result: Any) -> None:
            if clear_resource:
                setattr(self, attribute, None)

        self._attempt_callback(
            step,
            label,
            callback,
            errors,
            false_message=false_message,
            on_success=on_success,
        )

    def _attempt_callback(
        self,
        step: str,
        label: str,
        callback: Callable[[], Any],
        errors: list[tuple[str, BaseException]],
        *,
        false_message: str = "",
        on_success: Callable[[Any], None] | None = None,
    ) -> None:
        if step in self._completed_steps:
            return
        self._attempt_counts[step] += 1
        has_pending_result = step in self._pending_step_results
        callback_confirmed = False
        result: Any = None
        try:
            result = (
                self._pending_step_results[step]
                if has_pending_result
                else callback()
            )
            if false_message and result is False:
                raise RuntimeError(false_message)
            callback_confirmed = True
            if on_success is not None:
                on_success(result)
        except BaseException as exc:  # noqa: BLE001 - cleanup owns interrupt paths too
            if on_success is not None and not has_pending_result and callback_confirmed:
                self._pending_step_results[step] = result
            self._record_cleanup_error(label, exc, errors)
            return
        self._pending_step_results.pop(step, None)
        self._completed_steps.add(step)

    def _record_cleanup_error(
        self,
        label: str,
        error: BaseException,
        errors: list[tuple[str, BaseException]],
    ) -> None:
        self._last_cleanup_errors.append(
            f"{label}: {type(error).__name__}: {error}"[:320]
        )
        errors.append((label, error))

    def _all_resources_released(self) -> bool:
        return all(
            getattr(self, attribute) is None
            for attribute in self._RESOURCE_ATTRIBUTES
        )

    @staticmethod
    def _raise_cleanup_errors(
        errors: list[tuple[str, BaseException]],
    ) -> None:
        primary_label, primary_error = errors[0]
        for label, cleanup_error in errors[1:]:
            _add_cleanup_note(primary_error, label, cleanup_error)
        if hasattr(primary_error, "add_note"):
            primary_error.add_note(f"Primary cleanup step: {primary_label}")
        raise primary_error


_COMPATIBILITY_SERVICE_ATTRIBUTE = "_dataset_builder_live_lifecycle_service"
_COMPATIBILITY_SERVICE_LOCK = threading.RLock()


def _compatibility_service(runtime: Any, pump: Any) -> LiveRuntimeLifecycleService:
    """Persist legacy helper ownership on the runtime instead of per call."""

    with _COMPATIBILITY_SERVICE_LOCK:
        service = getattr(runtime, _COMPATIBILITY_SERVICE_ATTRIBUTE, None)
        if service is not None:
            if not isinstance(service, LiveRuntimeLifecycleService):
                raise RuntimeError(
                    "runtime has an incompatible lifecycle compatibility owner"
                )
            if service.pump is not None and service.pump is not pump:
                raise RuntimeError(
                    "runtime lifecycle compatibility owner has a different pump"
                )
            return service
        service = LiveRuntimeLifecycleService()
        service.activate(runtime, pump)
        try:
            setattr(runtime, _COMPATIBILITY_SERVICE_ATTRIBUTE, service)
        except BaseException as exc:  # noqa: BLE001 - unsafe fallback is forbidden
            raise RuntimeError(
                "legacy lifecycle helpers require a runtime that can retain "
                "the persistent lifecycle owner"
            ) from exc
        return service


def start_live_runtime(runtime: Any, pump: Any) -> bool:
    """Compatibility start backed by one runtime-attached lifecycle service."""

    service = _compatibility_service(runtime, pump)
    if service.state == LiveLifecycleState.ACTIVE:
        return True
    return service.start_acquisition()


def stop_live_runtime(vision_worker: Any, runtime: Any, pump: Any) -> None:
    """Compatibility stop/retry using the runtime-attached lifecycle owner."""

    service = _compatibility_service(runtime, pump)
    if service.state == LiveLifecycleState.CLOSED:
        return
    if service.state in {LiveLifecycleState.BUILDING, LiveLifecycleState.ACTIVE}:
        service.set_vision_worker(vision_worker)
    service.cleanup()


__all__ = [
    "LiveLifecycleState",
    "LiveRuntimeLifecycleService",
    "start_live_runtime",
    "stop_live_runtime",
]
