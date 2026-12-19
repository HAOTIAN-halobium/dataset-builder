"""Explicit single-window hardware owner for the canonical DatasetBuilder frontend."""

from __future__ import annotations

import json

import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6 import QtCore

from application_module.engineering_pressure_check import (
    EngineeringPressureCheckSession,
    EngineeringPressureProvider,
)
from application_module.production_runtime_service import ProductionRuntimeService
from application_module.registries import ProviderPort, ProviderState, RouteDefinition
from application_module.route_contract import CANONICAL_ROUTES
from automation_module.sequences.pressure_plan_compiler import (
    compile_pressure_plan_document,
    load_pressure_plan_for_studio,
)
from automation_module.sequences.pressure_sequence import PressureSequencePlan
from config.system_settings import Config
from contracts_module.hardware_backend_contract import (
    DeviceClass,
    DeviceDescriptor,
    DeviceLifecycleState,
    PumpChannelDescriptor,
)
from hardware_module.pump_factory import create_live_pump_controller
from hardware_source.camera_factory import create_camera_source
from runtime_module.frame_hub import FrameHub
from runtime_module.presentation_cadence import presentation_interval_ms
from runtime_module.live_flow_controller import STATE_AUTO_SEQUENCE_PREVIEW
from runtime_module.offline_batch_controller import OfflineBatchViewState
from runtime_module.offline_execution import LeaseMode
from runtime_module.offline_session_store import OfflineEvidenceRecord
from runtime_module.opencv_runtime_policy import configure_live_opencv_threads
from runtime_module.windows_timer_policy import request_always_honor_timer_resolution
from runtime_module.prepare_hardware_capabilities import (
    CapabilityEvidenceOrigin,
    ConfirmedAdapterSelection,
    PrepareCapabilityEvidence,
    adapter_install_manifest,
)
from runtime_module.desktop_production_bridge import (
    ProductionLiveRunSnapshotBuilder,
)
from ui_module.frame_image import frame_to_qimage as _frame_to_qimage
from ui_module.desktop_offline_shell import OfflineMainPage


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _is_sim(adapter_id: str) -> bool:
    return adapter_id in {"synthetic", "simulated_pressure"}


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


class ProductionRuntimeHost(QtCore.QObject):
    """Construct selected adapters only after an explicit Prepare Discover."""

    def __init__(self, frontend: Any) -> None:
        super().__init__(frontend.shell)
        self.frontend = frontend
        if getattr(frontend, 'run_trace', None) is not None:
            frontend.operation_coordinator.lease_service.session_id = frontend.run_trace.session_id
        self.shell = frontend.shell
        from application_module.production_trace_bridge import ProductionTraceBridge
        self.trace_bridge = ProductionTraceBridge(frontend) if getattr(frontend, 'run_trace', None) else None
        self._last_trace_confirmation: bool | None = None
        if self.trace_bridge is not None and frontend.boundary is not None:
            frontend.boundary.event_observer = self.trace_bridge.command
        self.camera_source: Any | None = None
        self.frame_hub: FrameHub | None = None
        self.pressure_controller: Any | None = None
        self.pressure_evidence: PrepareCapabilityEvidence | None = None
        self.engineering_session: EngineeringPressureCheckSession | None = None
        self.camera_evidence: PrepareCapabilityEvidence | None = None
        self._loaded_plan: PressureSequencePlan | None = None
        self._loaded_plan_path = ""
        self._live_revision = 0
        self._last_pressure_poll = 0.0
        self._pressure_actuals: dict[str, float | None] = {
            "oil": None,
            "water": None,
        }
        self._calibration_status: dict[str, Any] = {
            "phase": "idle",
            "active_snapshot_id": "",
            "active_um_per_pixel": None,
            "candidate_available": False,
            "action_available": True,
            "reason": "Current FrameHub calibration request is available",
        }
        self._closed = False
        self._preview_session_id = ""
        self._occupancy_lease = None
        self.live_runtime_policy: dict[str, Any] = {}
        self._live_session_ended = False
        self._discovery_stage = ""
        self._cleanup_pending = False
        self._engineering_binding = None
        self._retained_camera_evidence: PrepareCapabilityEvidence | None = None
        self._retained_pressure_evidence: PrepareCapabilityEvidence | None = None
        self._discovered_pressure_selection: ConfirmedAdapterSelection | None = None
        self._confirmed_pressure_mapping: dict[str, int] = {}
        self._discovered_camera_selection: ConfirmedAdapterSelection | None = None
        self._offline_review_records: list[OfflineEvidenceRecord] = []
        from ui_module.camera_probe_qt import ProductionCameraProbeWorkbench

        self._camera_probe_page = ProductionCameraProbeWorkbench()
        from runtime_module.storage_protection import StorageProtection
        self.storage_guard = StorageProtection(Path(self.shell.settings.fileName()).parent)
        self.storage_retained_service = None
        self.production_service = ProductionRuntimeService(frontend)
        from application_module.stop_reason_gate import StopReasonGate
        self.stop_reason_gate = StopReasonGate(Path(self.shell.settings.fileName()).parent)
        self.shell.run_page.console.emergency_reason_submitter = self._submit_pending_stop_reason
        self.shell.run_page.console.emergency_reason_projection = self._pending_stop_projection
        self.shell.theme_change_block_reason = self.theme_change_block_reason
        self.shell.plan_page.studio.theme_change_block_reason = self.theme_change_block_reason
        self._presentation_timer = QtCore.QTimer(self)
        self._presentation_timer.setInterval(100)
        self._presentation_timer.timeout.connect(self._refresh_activity)
        self._presentation_timer.start()
        from runtime_module.manual_pressure_pulse import PulseSettingsStore
        from ui_module.live_manual_pressure_qt import LiveManualPressurePanel
        self.pulse_store = PulseSettingsStore(Path(frontend.shell.settings.fileName()).parent / Config.PRESSURE_MANUAL_SETTINGS_FILE)
        self.live_pressure_panel = LiveManualPressurePanel(self.shell.run_page,self.pulse_store)
        from ui_module.liquid_path_chain_qt import LiquidPathChainPanel
        self.liquid_chain_panel = LiquidPathChainPanel(self.shell.run_page, Path(self.shell.settings.fileName()).parent)
        column = self.shell.run_page.video_column.layout()
        column.insertWidget(column.count() - 1, self.liquid_chain_panel)
        from ui_module.live_operation_dock_qt import LiveOperationDock
        self.live_operation_dock = LiveOperationDock(
            self.shell.run_page, self.live_pressure_panel, self.liquid_chain_panel)

        self._manual_pressure_timer=QtCore.QTimer(self)
        self._manual_pressure_timer.setInterval(25)
        self._manual_pressure_timer.timeout.connect(self._tick_manual_pressure)
        self._manual_pressure_timer.start()
        from application_module.production_cleaning import ProductionCleaningSession
        from ui_module.production_cleaning_qt import ProductionCleaningPage
        self.cleaning_session = ProductionCleaningSession(frontend.operation_coordinator, self._cleaning_binding)
        if self.trace_bridge is not None:
            self.cleaning_session.event_observer = self.trace_bridge.cleaning_event
        from application_module.cleaning_run import CleaningRun
        self.cleaning_run = CleaningRun(self.cleaning_session)
        self.cleaning_page = ProductionCleaningPage(self.cleaning_run, self.pulse_store)
        self.shell.install_runtime_cleaning_page(self.cleaning_page)
        self._cleaning_timer = QtCore.QTimer(self)
        self._cleaning_timer.setInterval(25)
        self._cleaning_timer.timeout.connect(self._tick_cleaning)
        self._cleaning_timer.start()
        self.shell.prepare_page.confirm_cleaning_mapping.clicked.connect(self._confirm_cleaning_mapping)
        self.shell.plan_page.studio.plan_edit_block_reason = self._plan_edit_block_reason
        self.shell.prepare_page.require_channel_alignment = True
        self.shell.prepare_page.skip_live_assembly_prompt = False
        self.shell.run_page.console.skip_end_live_prompt = False
        self.shell.prepare_page.channel_alignment.sceneRequested.connect(self._configure_simulated_scene)
        self._frame_timer = QtCore.QTimer(self)
        self._frame_timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        # Allow headroom for input/layout work around the 30 painted-FPS goal.
        # Presentation health still counts actual new-image paint events.
        self._frame_timer.setInterval(25)
        self._frame_timer.timeout.connect(self._project_latest_frame)
        # One flow owner, with a cadence independent of rendering. Both callbacks
        # stay on the Qt thread; worker threads never access these widgets.
        self._runtime_timer = QtCore.QTimer(self)
        self._runtime_timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self._runtime_timer.setInterval(4)
        self._last_runtime_dispatch: float | None = None
        self._runtime_timer.timeout.connect(self._advance_runtime)
        self.shell.prepare_page.hardwareDiscoveryRequested.connect(self.discover)
        self.shell.prepare_page.cleanup_retry.clicked.connect(self._retry_discovery_cleanup)
        self.shell.prepare_page.confirmationChanged.connect(
            self._prepare_confirmation_changed
        )
        frontend.lifecycle.add_cleanup("production_runtime_host", self.safe_close)
        if frontend.boundary is not None:
            frontend.boundary.replace_dispatcher(
                "application", self._dispatch_application
            )
        offline_page = self.shell.offline_page
        if not isinstance(offline_page, OfflineMainPage):
            raise TypeError(
                "production Offline page must be OfflineMainPage, "
                f"got {type(offline_page).__name__}"
            )
        offline_page.set_live_busy_getter(self._live_lease_is_held)
        offline_page.set_occupancy_reason_getter(self.occupancy_reason)
        offline_page.set_lease_coordinator(frontend.operation_coordinator)
        default_offline = str(
            self.shell.settings.value(
                self.shell.settings_page.OFFLINE_DATASET_PREFERENCE_KEY, ""
            )
            or ""
        ).strip()
        if default_offline:
            for panel in (offline_page.single_panel, offline_page.batch_panel):
                source = panel.offline_controller_panel.source
                if not source.text().strip():
                    source.setText(default_offline)
        self._connect_offline_review(offline_page)
        from application_module.runtime_continuity_qt import RuntimeContinuityQt
        self.continuity = RuntimeContinuityQt(self)
        self._apply_offline_prepare_geometry()
        self.shell.navigation.currentRowChanged.connect(self._diagnostics_route_selected)
        self.shell.navigation.currentRowChanged.connect(self._release_idle_offline_lease)
        if self.trace_bridge is not None:
            from ui_module.run_trace_review_qt import RunTraceReviewPage, install_review_tabs
            from PySide6 import QtWidgets
            review = self.shell.review_page
            self.trace_page = RunTraceReviewPage(frontend.run_trace, Path(self.shell.settings.fileName()).parent, review)
            install_review_tabs(review, self.trace_page)
            self.shell.navigation.currentRowChanged.connect(lambda _: self.trace_page.reload() if self.trace_page.isVisible() else None)

        from ui_module.storage_safety_qt import StorageSafetyPanel
        self.storage_panel = StorageSafetyPanel(self.storage_guard, self.storage_settings_busy_reason,
            self.review_storage_recovery, self.shell.settings_page)
        self.shell.settings_page.settings_sections.addTab(self.storage_panel, 'Safety && Storage')

    def storage_settings_busy_reason(self) -> str:
        return self.occupancy_reason() or ('Cleaning is active' if self.cleaning_session.active else '')

    def review_storage_recovery(self):
        reason = self.storage_settings_busy_reason()
        if reason:
            raise RuntimeError(reason)
        retained = self.storage_retained_service
        if retained is not None and not retained.retry_storage_evidence():
            raise RuntimeError('; '.join(retained.storage_evidence_errors))
        self.storage_guard.acknowledge()
        self.storage_retained_service = None
        if self._live_session_ended:
            self._publish_ended_snapshot(retained.final_terminal_evidence if retained is not None else None)

    def _live_lease_is_held(self) -> bool:
        current = self.frontend.operation_coordinator.current()
        return current is not None and current.mode is LeaseMode.LIVE

    def theme_change_block_reason(self) -> str:
        from application_module.stop_reason_gate import recording_busy
        return ('Theme is locked until UI / RAW recording has finished releasing its writer.'
                if recording_busy(self.production_service) else '')

    def _refresh_activity(self) -> None:
        started = time.perf_counter()
        try:
            self.shell.refresh_theme_admission()
            self.shell.plan_page.studio.refresh_theme_admission()
            service = self.production_service
            active = ((service.assembled and not service.closed) or service.owns_resources
                      or self._offline_queue_running())
            self.shell.product_button.set_running(bool(active))
            panel = getattr(self, 'storage_panel', None)
            if panel is not None and panel.isVisible():
                panel.refresh()
        finally:
            self.production_service._timings.record("host_activity_ms", (time.perf_counter() - started) * 1000)

    def _pending_stop_projection(self) -> dict:
        pending = self.stop_reason_gate.pending()
        flow = self.production_service.flow
        if flow is not None and flow.emergency_stop_reason_pending:
            current = dict(flow.emergency_stop_record)
            pending = [current] + [r for r in pending if r['event_id'] != current['event_id']]
        if not pending:
            return {'pending': False}
        from runtime_module.live_flow_controller import EARLY_FINALIZE_TAG_LABELS
        shown = self.shell.run_page.console._emergency_reason_shown_id
        record = next((r for r in pending if r['event_id'] == shown), pending[0])
        return dict(record, pending=True, tag_options=dict(EARLY_FINALIZE_TAG_LABELS))

    def _show_pending_stop_reason(self) -> bool:
        record = self._pending_stop_projection()
        if not record['pending']:
            return False
        console = self.shell.run_page.console
        console._render_emergency_reason({'emergency_stop_reason': record})
        console.emergency_reason_submit.setEnabled(True)
        console._open_emergency_reason()
        return True

    def require_stop_reason_clear(self, *, reload=False) -> None:
        if reload:
            self.stop_reason_gate.reload()
            self.stop_reason_gate.include_dataset(self.frontend.session.draft.output_root)
        if self.stop_reason_gate.load_error:
            raise RuntimeError('Cannot read pending stop reasons: ' + self.stop_reason_gate.load_error)
        if self._show_pending_stop_reason():
            raise RuntimeError('Record the previous emergency-stop reason, then retry this action.')

    def _submit_pending_stop_reason(self, code, note) -> None:
        flow = self.production_service.flow
        event_id = self.shell.run_page.console._emergency_reason_shown_id
        # Automatic dialogs originate from the current flow snapshot.
        if (flow is not None and flow.emergency_stop_reason_pending
                and event_id == flow.emergency_stop_record['event_id']):
            flow.submit_emergency_stop_reason(code, note)
        else:
            self.stop_reason_gate.submit(event_id, code, note)
        console = self.shell.run_page.console
        console.emergency_reason_dialog.hide()
        self._show_pending_stop_reason()

    @QtCore.Slot(str, int)
    def _configure_simulated_scene(self, video_path: str, angle: int) -> None:
        panel = self.shell.prepare_page.channel_alignment
        try:
            if self.production_service.assembled:
                raise RuntimeError("END LIVE before changing the simulated camera")
            from hardware_source.synthetic_camera_source import SyntheticFrameSource
            if not isinstance(self.camera_source, SyntheticFrameSource):
                raise TypeError("Discover the synthetic camera first")
            self.camera_source.configure_scene(video_path=video_path, rotation_degrees=angle)
            panel.scene_applied()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            panel.status.setText(str(exc))

    def occupancy_reason(self) -> str:
        if getattr(self, "_cleanup_pending", False):
            return "Cleanup pending · use RETRY CLEANUP in Prepare"
        if self.production_service.assembled and not self.production_service.closed:
            return "Live session active · finish Live before starting Offline"
        if self._live_lease_is_held():
            current = self.frontend.operation_coordinator.current()
            owner = "live" if current is None else f"{current.mode.value}:{current.owner_id}"
            return f"Live occupancy is held ({owner})"
        if self.camera_source is not None or self.pressure_controller is not None:
            return (
                "Camera preview ready · align the channel, confirm ROI, then confirm this run"
            )
        current = self.frontend.operation_coordinator.current()
        if current is not None:
            return f"lease held by {current.mode.value}:{current.owner_id}"
        return ""

    def _refresh_occupancy(self) -> None:
        reason = self.occupancy_reason()
        self.shell.set_occupancy_text(reason)

    def _apply_offline_prepare_geometry(self) -> None:
        draft = self.frontend.session.draft
        self.shell.offline_page.apply_prepare_geometry(
            draft.channel_width_um, draft.channel_height_um, draft.generation_direction,
            confirmed_analysis_roi=self.shell.prepare_page.channel_alignment.confirmed,
        )

    def _connect_offline_review(self, offline_page: OfflineMainPage) -> None:
        for panel in (offline_page.single_panel, offline_page.batch_panel):
            panel.offline_controller_panel.queueFinished.connect(
                self._project_offline_review
            )
            if self.trace_bridge is not None:
                control = panel.offline_controller_panel
                bridge = self.trace_bridge
                control.workerEvent.connect(lambda event, p=control: bridge.offline_event(p, event))
                control.queueFinished.connect(lambda state, p=control: bridge.offline_finished(p, state))

    @QtCore.Slot(object)
    def _project_offline_review(self, state: object) -> None:
        if not isinstance(state, OfflineBatchViewState):
            raise TypeError(
                "Offline queueFinished must emit OfflineBatchViewState, "
                f"got {type(state).__name__}"
            )
        receipt = state.receipt
        if receipt is None:
            return
        passed = int(receipt.passed)
        failed = int(receipt.failed)
        stopped = bool(receipt.stopped)
        session_id = str(receipt.confirmation_ref or "offline-queue")
        record = OfflineEvidenceRecord(
            session_id=session_id,
            manifest_path=str(state.output_dir or ""),
            state=(
                "completed_with_failures"
                if failed
                else (
                    "stopped"
                    if stopped and passed == 0
                    else (
                        "completed_skipped"
                        if int(getattr(receipt, "skipped", 0) or 0) > 0
                        and passed == 0
                        else "completed"
                    )
                )
            ),
            passed=passed,
            failed=failed,
            stopped=int(stopped),
            updated_at_utc=_utc_now(),
        )
        self._offline_review_records = [
            item
            for item in self._offline_review_records
            if item.session_id != record.session_id
        ]
        self._offline_review_records.append(record)
        self.shell.review_page.apply_offline_evidence(tuple(self._offline_review_records))

    def _dispatch_application(
        self,
        action: str,
        _args: tuple[Any, ...],
        _kwargs: dict[str, Any],
    ) -> Any:
        if action == "request_controlled_exit":
            # Finish this event/vision tick before closing objects it still owns.
            QtCore.QTimer.singleShot(0, lambda: self.frontend.lifecycle.request_close(action))
            return {"accepted": True, "scheduled": True}
        if action == "end_live_session":
            phase = self.production_service.end_phase
            if phase == 'idle' and self.production_service.manual_pressure is not None:
                if not self._stop_reason_allows_close():
                    raise RuntimeError('Finish the emergency-stop tail before ending Live')
                # Stop pressure/advancement in this command tick, not a later Qt turn.
                self.production_service.request_live_end()
                return {"accepted": True, "phase": self.production_service.end_phase, "resources_released": False}
            QtCore.QTimer.singleShot(0, lambda: self.end_live_session(expected_phase=phase))
            return {"accepted": True, "scheduled": True, "requested_phase": phase, "resources_released": False}
        raise RuntimeError(f"application.{action} is not bound")

    @QtCore.Slot(object)
    def discover(self, raw_selections: object) -> None:
        page = self.shell.prepare_page
        if self._cleanup_pending:
            return
        if self.camera_source is not None or self.pressure_controller is not None:
            page.discovery_status.setText("Already connected · use END LIVE SESSION before rediscovery")
            page.discover_hardware.setEnabled(not self.production_service.assembled)
            return
        self._discovery_stage = "admission"
        # Admission precedes opening a new preview/device. Refusal must not run
        # the discovery-failure teardown against an already running operation.
        try:
            self.require_stop_reason_clear(reload=True)
        except Exception as exc:
            self.shell.prepare_page.discover_hardware.setEnabled(True)
            self.shell.prepare_page.confirmation_banner.setText(str(exc))
            return
        trace = getattr(self.frontend, 'run_trace', None)
        if self.trace_bridge is not None:
            # Explicit discovery starts a new preparation, not a continuation of old Live.
            self.trace_bridge.previous_live_id = ''
        try:
            if not isinstance(raw_selections, Mapping):
                raise TypeError("adapter selections were not a mapping")
            current = self.frontend.operation_coordinator.current()
            if current is not None:
                try:
                    self._offer_stale_occupancy_recovery()
                finally:
                    self.shell.prepare_page.discover_hardware.setEnabled(True)
                return  # Recovery never loads an COMPONENT. Discover again explicitly.
            camera = raw_selections.get("camera")
            pressure = raw_selections.get("pressure")
            if not isinstance(camera, ConfirmedAdapterSelection) or not isinstance(
                pressure, ConfirmedAdapterSelection
            ):
                raise TypeError("both camera and pressure selections are required")
            evidence = self._open_selected(camera, pressure)
            self._confirmed_pressure_mapping = {}
            self._live_session_ended = False
        except Exception as exc:  # noqa: BLE001 - show exact discovery failure
            if trace is not None:
                trace.event('prepare', 'discovery_failed', error=f'{type(exc).__name__}: {exc}')
            self._report_discovery_failure(exc)
            return
        self.shell.prepare_page.apply_hardware_discovery(
            evidence,
            message=(
                "CONNECTED · current descriptor readback received · "
                "confirm logical→physical mapping before pressure commands"
            ),
        )
        self._load_session_plan()
        self._publish_live_snapshot()
        self._refresh_occupancy()
        self._bind_camera_probe()
        if trace is not None:
            from runtime_module.run_traceability import loaded_device_identity
            trace.event('prepare', 'devices_discovered',
                camera=loaded_device_identity(self.camera_source, self._discovered_camera_selection),
                pressure=loaded_device_identity(self.pressure_controller, self._discovered_pressure_selection))

    def _offer_stale_occupancy_recovery(self) -> None:
        from PySide6 import QtWidgets
        service = self.frontend.operation_coordinator.lease_service
        evidence = service.recovery_evidence()
        status = evidence['status']
        page = self.shell.prepare_page
        if status not in {'dead', 'legacy_unknown'}:
            page.discovery_status.setText('Another run owns the devices, or its identity cannot be verified. No COMPONENT was opened.')
            return
        extra = ('This old record has no process identity. Independently verify that its original program has exited.\n\n'
                 if status == 'legacy_unknown' else 'The recorded process has exited.\n\n')
        box = QtWidgets.QMessageBox(self.shell)
        box.setObjectName('recoverOperationLockDialog')
        box.setWindowTitle('Recover an interrupted run')
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setText(extra + 'Confirm: the original program is closed, no other experiment owns the devices, '
                    'and the pump is safely stopped.\n\nArchive the old occupancy record? '
                    'Data and videos are retained. This does not connect devices or certify data completeness.')
        box.setDetailedText(json.dumps(evidence['owner'], ensure_ascii=False, indent=2))
        box.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        if box.exec() != QtWidgets.QMessageBox.StandardButton.Yes:
            page.discovery_status.setText('Recovery cancelled; occupancy retained. No COMPONENT was opened.')
            return
        archived = service.recover_stale(evidence, site_confirmed=True,
                                        legacy_owner_exit_confirmed=status == 'legacy_unknown')
        page.discovery_status.setText('Old occupancy archived. Select Discover explicitly to check devices.')
        trace = getattr(self.frontend, 'run_trace', None)
        if trace is not None:
            trace.event('prepare', 'occupancy_recovered', archived_path=str(archived), old_owner=evidence['owner'],
                        site_confirmation=True, legacy_exit_confirmation=status == 'legacy_unknown')

    def _publish_retained_descriptors_after_live(self) -> None:
        """Refresh Prepare mapping from the last Live descriptors without occupying the camera."""

        if (
            self._retained_camera_evidence is None
            or self._retained_pressure_evidence is None
        ):
            self.shell.prepare_page.apply_hardware_discovery_failure(
                "Live ended · select Discover to start a new preview."
            )
            return
        self.shell.prepare_page.apply_hardware_discovery(
            {
                "camera": self._retained_camera_evidence,
                "pressure": self._retained_pressure_evidence,
            },
            message=(
                "Live ended · select Discover to preview and confirm a new ROI. "
                "Live and Offline cannot run at the same time."
            ),
            connected=False,
        )

    @staticmethod
    def _require_installation_ready(selection: ConfirmedAdapterSelection) -> None:
        manifest = adapter_install_manifest(selection.adapter_id)
        if manifest.component_path_kind != "none" and selection.installation_valid is not True:
            raise RuntimeError(
                f"validate the selected {selection.adapter_id} COMPONENT installation first"
            )
        if selection.installation_valid is False:
            raise RuntimeError(selection.installation_message or "COMPONENT installation invalid")
        if not _is_sim(selection.adapter_id):
            from runtime_module.prepare_hardware_capabilities import require_current_installation
            require_current_installation(selection)

    def _require_no_operation_lease(self) -> None:
        current = self.frontend.operation_coordinator.current()
        if current is not None:
            raise RuntimeError(
                "Live and Offline cannot run at the same time: "
                f"lease held by {current.mode.value}:{current.owner_id}"
            )

    def _release_occupancy_lease(self) -> None:
        lease = self._occupancy_lease
        if lease is not None:
            self.frontend.operation_coordinator.release(lease)
            self._occupancy_lease = None

    def _report_discovery_failure(self, exc: Exception) -> None:
        # _open_selected has already attempted teardown. Never implicitly retry it.
        page = self.shell.prepare_page
        reason = f"{type(exc).__name__}: {exc}"
        pending = any(x is not None for x in (self.camera_source, self.frame_hub, self.pressure_controller))
        if pending:
            reason += " · Cleanup pending: " + " ".join(getattr(exc, "__notes__", ()))
        self._closed = False
        if not pending:
            reason += " | Check the failed device, then select Discover to retry."
        page.apply_hardware_discovery_failure(reason)
        camera = {"admission": "NOT ATTEMPTED", "camera": "FAILED", "pressure": "VERIFIED · CLOSED"}
        page.camera_adapter.set_connection_status(
            "CLEANUP PENDING" if self.camera_source is not None or self.frame_hub is not None
            else camera.get(self._discovery_stage, "CLOSED"), reason)
        page.pressure_adapter.set_connection_status(
            "CLEANUP PENDING" if self.pressure_controller is not None else
            ("FAILED" if self._discovery_stage == "pressure" else "NOT ATTEMPTED"), reason)
        if pending:
            self._offer_cleanup_retry()
        self._refresh_occupancy()

    def _offer_cleanup_retry(self) -> None:
        self._cleanup_pending = True
        page = self.shell.prepare_page
        page.set_runtime_configuration_locked(True)
        page.cleanup_retry.setEnabled(True)
        page.cleanup_retry.show()
        page.confirmation_banner.setText("Cleanup pending · retry cleanup before editing")

    def _retry_discovery_cleanup(self) -> None:
        if not self._cleanup_pending:
            return
        page = self.shell.prepare_page
        page.cleanup_retry.setEnabled(False)
        try:
            self._teardown_live_resources()
        except Exception as exc:
            page.discovery_status.setText(f"Cleanup pending · {exc}")
            self._offer_cleanup_retry()
            return
        if self.production_service.closed:
            self.production_service = ProductionRuntimeService(self.frontend)
        page.discovery_status.setText("DISCONNECTED · Cleanup complete. Select Discover to retry.")

    def _open_selected(
        self,
        camera: ConfirmedAdapterSelection,
        pressure: ConfirmedAdapterSelection,
    ) -> dict[str, PrepareCapabilityEvidence]:
        if self.engineering_session is not None and self.engineering_session.controller_bound:
            raise RuntimeError(
                "Live cannot occupy devices while Pump Tester is bound"
            )
        self._require_no_operation_lease()
        self._require_installation_ready(camera)
        self._require_installation_ready(pressure)
        from runtime_module.deployment import precheck_live
        precheck_live()
        import db_projects
        if db_projects.active:
            db_projects.open_project(db_projects.active)
        from runtime_module.deferred_ui_video_compressor import capture_guard
        guard = capture_guard(None)
        guard.__enter__()
        self._capture_guard = guard
        self._closed = False
        source = None
        hub = None
        controller: Any | None = None
        try:
            self._clear_engineering_binding()
            self._discovery_stage = "camera"
            self._apply_live_runtime_policy()
            source = create_camera_source(camera)
            self.camera_source = source
            if not bool(source.start()):
                reason = getattr(source, "last_start_error", "")
                raise RuntimeError("selected camera did not start" + (f": {str(reason)[:400]}" if reason else ""))
            from hardware_source.synthetic_camera_source import SyntheticFrameSource
            if isinstance(source, SyntheticFrameSource):
                panel = self.shell.prepare_page.channel_alignment
                source.configure_scene(video_path=panel.video_path.text().strip(),
                                       rotation_degrees=panel.rotation.value())
                panel.scene_applied()
            self._preview_session_id = str(uuid4())
            # Require the concrete adapter to opt in. Reusable camera buffers
            # (including unverified subclasses) must still be detached.
            independent = vars(type(source)).get("independent_frame_storage") is True
            hub = FrameHub(source, max_buffer_size=40, copy_on_read=False,
                           copy_on_capture=not independent)
            self.frame_hub = hub
            if not hub.start():
                raise RuntimeError("FrameHub did not start")
            # Validate the camera's live identity before opening the pressure
            # controller.  A camera metadata/identity failure must not touch
            # the pressure path.
            camera_evidence = self._camera_evidence(camera, source.get_info())
            self._discovery_stage = "pressure"
            opened_controller = create_live_pump_controller(
                Config, adapter_selection=pressure
            )
            controller = opened_controller
            self.pressure_controller = controller
            pressure_evidence = self._pressure_evidence(pressure, opened_controller)
            if opened_controller.emergency_stop_all() is False:
                raise RuntimeError("Pressure stop was not confirmed")
            self._discovered_camera_selection = camera
            self._discovered_pressure_selection = pressure
        except Exception as exc:
            pending = getattr(exc, "pending_pressure_controller", None)
            if pending is not None:
                self.pressure_controller = pending
            try:
                self._teardown_live_resources()
            except Exception as cleanup_error:  # noqa: BLE001 - retain both startup and cleanup evidence
                exc.add_note(f"Discover cleanup pending: {cleanup_error}")
            raise
        self.camera_source = source
        self.frame_hub = hub
        self.pressure_controller = controller
        self.camera_evidence = camera_evidence
        self.pressure_evidence = pressure_evidence
        for row, item in ((self.shell.prepare_page.camera_adapter, camera_evidence),
                          (self.shell.prepare_page.pressure_adapter, pressure_evidence)):
            row.set_connection_status(
                ("SIMULATED · " if item.origin.value == "sim_fixture" else "OPEN · ") + item.adapter_id,
                item.evidence_reference,
            )
        self._frame_timer.start()
        self._runtime_timer.start()
        if self.frontend.boundary is not None:
            self.frontend.boundary.replace_dispatcher(
                "live_flow", self._dispatch_live_flow
            )
            self.frontend.boundary.replace_dispatcher(
                "pressure_editor", self._dispatch_pressure_editor
            )
        self.frontend.providers.replace(
            ProviderPort(
                "camera",
                "admitted camera adapter descriptor and command port",
                ProviderState.SIM if _is_sim(camera.adapter_id) else ProviderState.BOUND,
                camera.adapter_id,
            )
        )
        self.frontend.providers.replace(
            ProviderPort(
                "pressure",
                "admitted pressure adapter descriptor and command port",
                ProviderState.SIM if _is_sim(pressure.adapter_id) else ProviderState.BOUND,
                pressure.adapter_id,
            )
        )
        return {"camera": camera_evidence, "pressure": pressure_evidence}

    def _apply_live_runtime_policy(self) -> None:
        """Retain main.py's CPU/timer policies before starting Live workers."""
        if self.live_runtime_policy.get("active"):
            return
        opencv = configure_live_opencv_threads(
            int(getattr(Config, "OPENCV_LIVE_NUM_THREADS", 0) or 0)
        )
        self.live_runtime_policy = {"active": True, "opencv": opencv}
        if bool(getattr(Config, "WINDOWS_ALWAYS_HONOR_TIMER_RESOLUTION", True)):
            # This process policy does not itself request a timer period. The
            # camera still owns its paired timeBeginPeriod/timeEndPeriod calls.
            timer = request_always_honor_timer_resolution()
        else:
            timer = {"applied": False, "policy": "system_managed", "error": ""}
        self.live_runtime_policy["timer_resolution"] = timer
        print(f"[Live runtime] {self.live_runtime_policy}")

    def _restore_live_runtime_policy(self) -> None:
        """Restore the previous OpenCV budget only after all Live workers stop.

        Offline shares this process, unlike the old separate main.py entry.
        A failed cleanup must keep the Live budget until cleanup can be retried.
        """
        if not self.live_runtime_policy.get("active"):
            return
        opencv = self.live_runtime_policy["opencv"]
        if opencv["applied"]:
            self.live_runtime_policy["opencv_restored"] = configure_live_opencv_threads(
                int(opencv["before"])
            )
        self.live_runtime_policy["active"] = False

    def _plan_edit_block_reason(self) -> str:
        service = self.production_service
        if service.assembled or service.owns_resources:
            if not service._sequence_template_load_eligible():
                if service.flow is not None and service.flow.auto_state == STATE_AUTO_SEQUENCE_PREVIEW:
                    return "Plan is read-only during sequence preview. Cancel preview before editing."
                return "Plan is read-only for this Live run. End Live and finish cleanup before editing."
        return ""

    def _load_session_plan(self, path: str | Path | None = None, *, reload: bool = False) -> None:
        selected = str(path or self.frontend.session.draft.pressure_template_path).strip()
        if not selected:
            self._loaded_plan = None
            self._loaded_plan_path = ""
            return
        if not reload and selected == self._loaded_plan_path and self._loaded_plan is not None:
            return
        document = load_pressure_plan_for_studio(Path(selected))
        self._loaded_plan = compile_pressure_plan_document(document)
        self._loaded_plan_path = selected

    def _dispatch_pressure_editor(
        self,
        action: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        if kwargs or action != "load_template" or len(args) != 1:
            raise RuntimeError(f"pressure_editor.{action} is not admitted here")
        reason = self._plan_edit_block_reason()
        if reason:
            raise RuntimeError(reason)
        path = Path(str(args[0]))
        self._load_session_plan(path, reload=True)
        draft = self.frontend.session.draft
        self.frontend.session.update(
            output_root=draft.output_root,
            channel_width_um=draft.channel_width_um,
            channel_height_um=draft.channel_height_um,
            generation_direction=draft.generation_direction,
            pressure_template_path=str(path),
            physical_channels=draft.physical_channels,
            pressure_envelope_mbar=draft.pressure_envelope_mbar,
            checklist=draft.checklist,
            hardware_adapters=draft.hardware_adapters,
        )
        self._publish_live_snapshot()
        return {
            "accepted": True,
            "plan_id": self._loaded_plan.plan_id if self._loaded_plan else "",
            "template_path": str(path),
            "execution": "loaded_only",
        }

    def _publish_live_snapshot(self) -> None:
        if self.production_service.assembled:
            self.production_service._publish_snapshot()
            return
        configuration = self.frontend.session.draft.channel_configuration
        if configuration is None or self.pressure_evidence is None:
            return
        self._load_session_plan()
        plan = self._loaded_plan
        steps = [] if plan is None else [step.to_dict() for step in plan.steps]
        targets = {"oil": None, "water": None}
        progress = (
            None
            if self.engineering_session is None
            else self.engineering_session.workflow.latest_progress
        )
        if progress is not None:
            targets = {
                "oil": float(progress.target_pressure_mbar),
                "water": float(progress.target_pressure_mbar),
            }
        camera_info = (
            {}
            if self.camera_source is None
            else dict(self.camera_source.get_info())
        )
        acquisition_info = self.frame_hub.get_info() if self.frame_hub is not None else {}
        builder = ProductionLiveRunSnapshotBuilder(
            run_id="db-engineering-live",
            output_root=self.frontend.session.draft.output_root,
            pressure_template_path=self._loaded_plan_path,
            channel_configuration=configuration,
            physical_channels=self.frontend.session.draft.physical_channels,
            pump_mode=(
                "SIM FIXTURE"
                if self.pressure_evidence.origin is CapabilityEvidenceOrigin.SIM_FIXTURE
                else "LIVE READBACK"
            ),
            pressure_channel_descriptors=self.pressure_evidence.pump_channels,
        )
        snapshot = builder.build(
            {
                "state": 0,
                "workflow_state": {
                    "state_value": 0,
                    "state_name": "CONNECTED_IDLE",
                },
                "intake_mode": "MANUAL",
                "automation_status": "AUTO NOT ADMITTED IN ENGINEERING E2E",
                "status_message": "Current camera and pressure readback",
                "camera_source": (
                    ""
                    if self.camera_evidence is None
                    or self.camera_evidence.descriptor is None
                    else self.camera_evidence.descriptor.device_id
                ),
                "camera_fps": camera_info.get("delivery_fps"),
                "camera_info": camera_info,
                "acquisition_fps": acquisition_info.get("framehub_acquisition_fps"),
                "fps": None,
                "real_o": self._pressure_actuals["oil"],
                "real_w": self._pressure_actuals["water"],
                "target_o": targets["oil"],
                "target_w": targets["water"],
                "pump_is_offline": self.pressure_controller is None or any(value is None for value in self._pressure_actuals.values()),
                "pressure_sequence": {
                    "plan_id": "" if plan is None else plan.plan_id,
                    "active": False,
                    "execution_phase": "empty" if plan is None else "loaded",
                    "queued_steps": len(steps),
                    "total_steps": len(steps),
                    "schema_version": None if plan is None else plan.schema_version,
                    "current_step": None,
                    "next_step": None if not steps else steps[0],
                    "steps": steps,
                    "can_load_template": True,
                    "basis_confirmation_required": False,
                    "basis_reconfirm_allowed": False,
                    "basis_confirmed": False,
                    "basis_oil_mbar": None if plan is None else plan.basis_oil_mbar,
                    "basis_water_mbar": None if plan is None else plan.basis_water_mbar,
                    "auto_advance_enabled": False,
                },
                "calibration_workspace": {
                    **self._calibration_status,
                    'context_id': self._preview_session_id,
                    'prepare_width_um': self.frontend.session.draft.channel_width_um,
                },
                "generation_state": {"phase": "unavailable"},
                "runtime_status": {
                    "acquisition": {
                        "running": self.frame_hub.is_running() if self.frame_hub is not None else False,
                        "fps": acquisition_info.get("framehub_acquisition_fps"),
                        "stale": acquisition_info.get("framehub_is_stale"),
                        "health_state": acquisition_info.get("framehub_health_state"),
                        "frame_age_sec": acquisition_info.get("framehub_latest_frame_age_sec"),
                    },
                    "vision": {"running": False},
                    "recording": {},
                },
            },
            operator_controls={
                "manual_capture_eligible": True,
                "sequence_load_eligible": not self._plan_edit_block_reason(),
                "emergency_stop": {"eligible": True, "cover_armed": False},
            },
        )
        current = getattr(self.shell, "snapshot", None)
        current_rev = int(getattr(current, "revision", 0) or 0)
        # Live ticks publish through ProductionRuntimeService with a higher
        # revision than this host counter. After END LIVE SESSION, Discover
        # must not republish a stale revision or the shell rejects it and the
        # frame timer raises on the GUI thread.
        self._live_revision = max(self._live_revision, current_rev) + 1
        snapshot["revision"] = self._live_revision
        if self.camera_evidence is not None and self.camera_evidence.descriptor is not None:
            snapshot["hardware"]["camera"].update(
                {
                    "device_identity": self.camera_evidence.descriptor.device_id,
                    "health_state": self.camera_evidence.origin.value,
                    "reason": self.camera_evidence.evidence_reference,
                }
            )
        snapshot["hardware"]["pump"]["reason"] = (
            self.pressure_evidence.evidence_reference
        )
        for command in snapshot["commands"]:
            command_id = str(command.get("command_id") or "")
            if command_id in {
                "plan.confirm_startup_basis",
                "plan.start_auto",
                "plan.terminate_sequence",
                "run.select_generation_label",
                "run.confirm_generation_label",
                "run.cancel_generation_switch",
                "run.request_early_completion",
                "run.request_timed_observation",
                "run.submit_completion_tag",
            }:
                command["available"] = False
                command["reason"] = "Not admitted until Confirm for this run assembles Live"
        if not self.shell.apply_snapshot(snapshot):
            raise RuntimeError("current live runtime snapshot was rejected")

    def _dispatch_live_flow(
        self,
        action: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        if args or (kwargs and action != "request_calibration_workspace"):
            raise TypeError(f"{action} accepts no payload in engineering mode")
        if action == "start_manual_capture_from_ui":
            result = self.capture_current_frame()
            self._publish_live_snapshot()
            return result
        if action == "request_calibration_workspace":
            result = self.run_automatic_calibration_roundtrip(**kwargs)
            self._calibration_status.update(
                {
                    "phase": "idle",
                    "geometry_ready": True,
                    "active_snapshot_id": result["calibration_id"],
                    "active_snapshot_json": result["active_snapshot_json"],
                    "active_um_per_pixel": result["um_per_pixel"],
                    "candidate_available": False,
                    "action_available": True,
                    "reason": "Current FrameHub calibration committed",
                }
            )
            self._publish_live_snapshot()
            return result
        if action == "request_emergency_stop":
            if self.pressure_controller is None:
                raise RuntimeError("pressure controller is NOT BOUND")
            self.pressure_controller.emergency_stop_all()
            self._pressure_actuals = {"oil": 0.0, "water": 0.0}
            self._publish_live_snapshot()
            return {"accepted": True, "zero_requested": True}
        raise RuntimeError(f"live_flow.{action} is not admitted in engineering mode")

    def capture_current_frame(self) -> dict[str, Any]:
        if self.frame_hub is None:
            raise RuntimeError("camera FrameHub is NOT BOUND")
        frame, frame_id, timestamp = self.frame_hub.get_latest_frame()
        if frame is None:
            raise RuntimeError("no current frame is available")
        output = Path(self.frontend.session.draft.output_root)
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"engineering_capture_frame_{frame_id}.npy"
        import numpy as np

        np.save(path, frame, allow_pickle=False)
        return {
            "accepted": True,
            "artifact": str(path),
            "frame_id": frame_id,
            "captured_monotonic_sec": timestamp,
            "scope": "non-scientific single-frame engineering capture",
        }

    def run_automatic_calibration_roundtrip(self, options=None) -> dict[str, Any]:
        if self.frame_hub is None:
            raise RuntimeError("camera FrameHub is NOT BOUND")
        options = dict(options or {})
        frames = [item[2] for item in self.frame_hub.get_recent_frames(max_count=30)]
        if len(frames) < (1 if options.get("snapshot") else 30):
            raise RuntimeError("calibration requires 30 current FrameHub frames")
        from data_module.calibration_snapshot_store import CalibrationSnapshotStore
        from runtime_module.calibration_workspace import CalibrationWorkspace
        from vision_module.calibration.channel_calibrator import ChannelCalibrator

        draft = self.frontend.session.draft
        calibrator = ChannelCalibrator(
            real_width_um=options.get("real_width_um", float(draft.channel_width_um)),
            junction_pos=str(draft.generation_direction),
            measurement_mode=options.get("measurement_mode", "physical"),
        )
        workspace = CalibrationWorkspace(
            calibrator,
            CalibrationSnapshotStore(Path(draft.output_root)),
            frame_binding=dict(self._calibration_status.get('frame_binding') or {}),
        )
        payload = options.get('snapshot')
        if payload:
            from runtime_module.calibration_selection import compatible_geometry
            from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
            selected = CalibrationSnapshot.from_dict(payload)
            if not compatible_geometry(selected, workspace.frame_binding):
                raise ValueError('Calibration does not match the current camera frame')
            candidate = workspace.select_snapshot(selected)
        else:
            candidate = workspace.begin()
            candidate.auto_calibrate(frames)
        if not workspace.mark_preview(bool(candidate.geometry_ready)):
            raise RuntimeError("automatic calibration did not produce a valid candidate")
        snapshot = workspace.commit(
            evidence={
                "calibration_frame_count": len(frames),
                "source": "single-window FrameHub",
            }
        )
        return {
            "accepted": True,
            "calibration_id": snapshot.calibration_id,
            "active_snapshot_json": json.dumps(snapshot.to_dict()),
            "frame_count": len(frames),
            "um_per_pixel": calibrator.um_per_pixel,
        }

    @staticmethod
    def _camera_evidence(
        selection: ConfirmedAdapterSelection,
        info: Mapping[str, Any],
    ) -> PrepareCapabilityEvidence:
        simulated = _is_sim(selection.adapter_id)
        raw_actual = info.get("actual")
        raw_requested = info.get("requested")
        actual: Mapping[str, Any] = (
            raw_actual if isinstance(raw_actual, Mapping) else {}
        )
        requested: Mapping[str, Any] = (
            raw_requested if isinstance(raw_requested, Mapping) else {}
        )
        raw_readback_value = info.get("raw_readback")
        raw_readback: Mapping[str, Any] = (
            raw_readback_value
            if isinstance(raw_readback_value, Mapping)
            else {}
        )
        reported_device = str(
            info.get("serial_number")
            or info.get("device_id")
            or info.get("device")
            or raw_readback.get("device")
            or ""
        ).strip()
        selected_device_id = requested.get("device_id")
        if reported_device and selected_device_id is not None:
            identity = f"{reported_device}:device-{selected_device_id}"
        else:
            identity = reported_device or ("synthetic-camera-0" if simulated else "")
        if not identity:
            raise RuntimeError("live camera readback omitted current device identity")
        descriptor = DeviceDescriptor(
            backend_id=selection.adapter_id,
            device_class=DeviceClass.SIMULATOR if simulated else DeviceClass.CAMERA,
            vendor="Dataset Builder" if simulated else str(info.get("vendor") or "Not reported"),
            model=str(info.get("model") or info.get("source") or selection.adapter_id),
            device_id=identity,
            adapter_version=selection.adapter_version,
            transport="in_memory" if simulated else str(info.get("transport") or "admitted COMPONENT"),
            lifecycle_state=DeviceLifecycleState.ACTIVE,
            runtime_available=True,
            capabilities=(),
            serial_number=None if simulated else str(info.get("serial_number") or "") or None,
        )
        dimensions = (
            f"{actual.get('width') or requested.get('width')}x"
            f"{actual.get('height') or requested.get('height')}"
        )
        identity_evidence = ""
        if raw_readback.get("device"):
            identity_evidence = (
                f" · device command={raw_readback['device']}"
                f" · selected device_id={selected_device_id}"
            )
        return PrepareCapabilityEvidence(
            origin=(
                CapabilityEvidenceOrigin.SIM_FIXTURE
                if simulated
                else CapabilityEvidenceOrigin.LIVE_READBACK
            ),
            descriptor=descriptor,
            observed_at_utc=_utc_now(),
            evidence_reference=(
                f"current source.get_info readback · {dimensions}{identity_evidence}"
                + (" · COMPONENT: " + json.dumps(info["component_load_info"], ensure_ascii=True) if info.get("component_load_info") else "")
            ),
        )

    @staticmethod
    def _pressure_evidence(selection, controller):
        from hardware_module.pressure_discovery import pressure_capability_evidence
        return pressure_capability_evidence(selection, controller)

    @QtCore.Slot(int)
    def _offline_queue_running(self) -> bool:
        page = self.shell.offline_page
        for panel in (getattr(page, "single_panel", None), getattr(page, "batch_panel", None)):
            if panel is None:
                continue
            worker = getattr(panel.offline_controller_panel, "_queue_is_running", None)
            if callable(worker) and worker():
                return True
        return False

    @QtCore.Slot(int)
    def _release_idle_offline_lease(self, row: int) -> None:
        if self.shell.route_id_at(row) == "offline":
            return
        if self._offline_queue_running():
            return
        self._release_offline_occupancy()
        self._refresh_occupancy()

    @QtCore.Slot(int)
    def _diagnostics_route_selected(self, row: int) -> None:
        if self.shell.route_id_at(row) == "diagnostics_maintenance":
            self._ensure_engineering_diagnostics()

    def _bind_camera_probe(self) -> None:
        page = getattr(self, "_camera_probe_page", None)
        if page is None:
            return
        camera = self.frontend.session.draft.hardware_adapters.get("camera")
        adapter_id = str(getattr(camera, "adapter_id", "") or "")
        page.bind(
            adapter_id=adapter_id,
            live_source_getter=lambda: self.camera_source,
        )
        self._install_camera_probe_page(page)
        self._configure_device_reports()

    def _install_camera_probe_page(self, page: Any) -> None:
        current = self.shell.diagnostics_maintenance_page
        installer = getattr(current, "install_camera_probe", None)
        bound = bool(getattr(page, "_adapter_id", ""))
        status = "BOUND" if bound else "NOT BOUND"
        reason = (
            "COMPONENT parameter catalog from the admitted camera adapter"
            if bound
            else "Discover a camera before probing COMPONENT ranges."
        )
        if callable(installer):
            installer(
                page,
                status=status,
                summary="Inspect camera settings and limits",
                reason=reason,
            )
            return
        from ui_module.engineering_pressure_check_qt import (
            build_camera_probe_diagnostics,
        )

        self.shell.install_runtime_diagnostics_page(
            build_camera_probe_diagnostics(page)
        )

    def _configure_device_reports(self):
        configure = getattr(self.shell.diagnostics_maintenance_page, 'configure_device_reports', None)
        if callable(configure):
            configure(Path(self.shell.settings.fileName()).parent / 'diagnostic_reports',
                      lambda: self.pressure_evidence or self._retained_pressure_evidence,
                      trace=getattr(self.frontend, 'run_trace', None),
                      activity_getter=lambda: getattr(getattr(self, 'trace_bridge', None), 'live_id', ''))

    def _confirm_cleaning_mapping(self) -> None:
        page = self.shell.prepare_page
        try:
            if self.cleaning_session.active or self.production_service.assembled:
                raise RuntimeError('End the active run before changing maintenance mapping')
            page.sync_for_maintenance()
            draft = self.frontend.session.draft
            mapping = dict(draft.preparation_channels)
            config = draft.channel_configuration
            evidence = self.pressure_evidence
            if config is None or not {c.channel_id for c in config.channels}.issubset(mapping):
                raise ValueError('Select every configured channel in Prepare')
            if not 1 <= len(mapping) <= 4 or len(set(mapping.values())) != len(mapping):
                raise ValueError('Confirm one to four distinct channels')
            if evidence is None or self.camera_source is None or self.pressure_controller is None:
                raise RuntimeError('Discover the selected devices first')
            if not set(mapping.values()).issubset({c.physical_index for c in evidence.pump_channels}):
                raise ValueError('Mapping refers to undiscovered channels')
            for role, discovered in [('pressure',self._discovered_pressure_selection),('camera',self._discovered_camera_selection)]:
                selected = draft.hardware_adapters.get(role)
                if selected is None or discovered is None or any(getattr(selected,k)!=getattr(discovered,k) for k in ('device_class','adapter_id','adapter_version','component_path')):
                    raise RuntimeError('Device selection changed; repeat discovery')
            self._confirmed_pressure_mapping = mapping
            self._retained_pressure_evidence = evidence
            self._retained_camera_evidence = self.camera_evidence
            page.discovery_status.setText('CLEANING MAPPING CONFIRMED · End Live to release devices, then open Cleaning')
        except Exception as exc:
            self._confirmed_pressure_mapping = {}
            page.discovery_status.setText(f'Cleaning mapping blocked: {exc}')

    def _cleaning_binding(self):
        from application_module.production_cleaning import CleaningBinding
        from runtime_module.chip_cleaner_workflow import CleanerPhysicalChannel
        if not self._live_session_ended or self.production_service.owns_resources or self.camera_source is not None or self.pressure_controller is not None:
            raise RuntimeError("End Live and confirm device release before cleaning")
        if self.engineering_session is not None and self.engineering_session.controller_bound:
            raise RuntimeError("Release Pump Tester before cleaning")
        evidence = self._retained_pressure_evidence
        self.shell.prepare_page.sync_for_maintenance()
        selection = self.frontend.session.draft.hardware_adapters.get("pressure")
        if evidence is None or evidence.descriptor is None or selection is None:
            raise RuntimeError("Discover the intended pressure device in Prepare, then END LIVE")
        if selection.adapter_id != evidence.descriptor.backend_id:
            raise RuntimeError("Pressure selection changed; repeat Discover and END LIVE")
        discovered = self._discovered_pressure_selection
        if discovered is None or any(getattr(selection, key) != getattr(discovered, key)
                for key in ('device_class', 'adapter_id', 'adapter_version', 'component_path')):
            raise RuntimeError("Pressure adapter or COMPONENT path changed; repeat Discover and END LIVE")
        self._require_installation_ready(selection)
        camera_selection = self.frontend.session.draft.hardware_adapters.get('camera')
        camera_evidence = self._retained_camera_evidence
        if camera_selection is None or self._discovered_camera_selection is None or any(getattr(camera_selection,k)!=getattr(self._discovered_camera_selection,k) for k in ('device_class','adapter_id','adapter_version','component_path')) or camera_evidence is None or camera_evidence.descriptor is None:
            raise RuntimeError('Cleaning camera selection changed or is unconfirmed; repeat discovery')
        self._require_installation_ready(camera_selection)
        expected_camera_id = camera_evidence.descriptor.device_id
        def camera_factory():
            source = create_camera_source(camera_selection)
            from hardware_source.synthetic_camera_source import SyntheticFrameSource
            if isinstance(source, SyntheticFrameSource):
                panel = self.shell.prepare_page.channel_alignment
                source.configure_scene(video_path=panel.video_path.text().strip(), rotation_degrees=panel.rotation.value())
            return source
        def validate_camera(source):
            actual = self._camera_evidence(camera_selection, source.get_info())
            if actual.descriptor is None or actual.descriptor.device_id != expected_camera_id:
                raise RuntimeError('Cleaning camera identity changed; repeat discovery')
        mapping = dict(self.frontend.session.draft.preparation_channels)
        if (not self._confirmed_pressure_mapping or mapping != self._confirmed_pressure_mapping
                or any(mapping.get(k)!=v for k,v in self.frontend.session.draft.physical_channels.items())):
            raise RuntimeError("Channel mapping is not confirmed or has changed; confirm it in Prepare, then END LIVE")
        if len(set(mapping.values())) != len(mapping):
            raise RuntimeError("Confirmed cleaning channels must be distinct")
        expected_device_id = evidence.descriptor.device_id
        def validate(controller):
            actual = self._pressure_evidence(selection, controller)
            if actual.descriptor is None or actual.descriptor.device_id != expected_device_id:
                raise RuntimeError("Cleaning device identity changed; repeat discovery")
            expected_channels = {c.physical_index: (c.controller_id, c.channel_id) for c in evidence.pump_channels}
            actual_channels = {c.physical_index: (c.controller_id, c.channel_id) for c in actual.pump_channels}
            if actual_channels != expected_channels:
                raise RuntimeError("Cleaning physical channel identity or mapping changed; repeat discovery")
        return CleaningBinding(
            channels=tuple(CleanerPhysicalChannel(c.physical_index, c.display_name, c.channel_id, c.controller_id or "") for c in evidence.pump_channels if c.physical_index is not None and c.physical_index in mapping.values()),
            output_root=Path(self.frontend.session.draft.output_root),
            identity={"adapter_id": selection.adapter_id, "device_id": evidence.descriptor.device_id, "component_path": selection.component_path, "channel_mapping": mapping, "channel_configuration": self.frontend.session.draft.channel_configuration.to_dict() if self.frontend.session.draft.channel_configuration else {}, "camera_device_id": expected_camera_id, "camera_adapter": camera_selection.adapter_id, "camera_component_path": camera_selection.component_path, "experiment_identity": dict(self.frontend.session.draft.experiment_identity)},
            factory=lambda: create_live_pump_controller(Config, adapter_selection=selection),
            validate_controller=validate,
            camera_factory=camera_factory,
            validate_camera=validate_camera,
        )

    def _clear_engineering_binding(self) -> None:
        """An unbound tester still holds its old channel map and controller factory."""
        if self.engineering_session is None:
            return
        from ui_module.engineering_pressure_check_qt import build_camera_probe_diagnostics
        self.shell.install_runtime_diagnostics_page(build_camera_probe_diagnostics(self._camera_probe_page))
        self.engineering_session = self.frontend.engineering_session = None
        self._engineering_binding = None
        self._configure_device_reports()

    def _ensure_engineering_diagnostics(self) -> None:
        self._bind_camera_probe()
        evidence = self.pressure_evidence or self._retained_pressure_evidence
        draft = self.frontend.session.draft
        mapping = dict(draft.physical_channels)
        selection = draft.hardware_adapters.get("pressure")
        binding = (id(evidence), selection, tuple(sorted(mapping.items())))
        if self.engineering_session is not None:
            if self.engineering_session.controller_bound or self._engineering_binding == binding:
                return
            self._clear_engineering_binding()
        if (evidence is None or evidence.descriptor is None or self._cleanup_pending
                or selection is None or self._discovered_pressure_selection is None
                or any(getattr(selection, key) != getattr(self._discovered_pressure_selection, key)
                       for key in ("device_class", "adapter_id", "adapter_version", "component_path"))):
            return
        if set(mapping) != {"oil", "water"}:
            placeholder = getattr(
                self.shell.diagnostics_maintenance_page, "set_unavailable_reason", None
            )
            if callable(placeholder):
                placeholder(
                    "Diagnostics Pump Tester needs an exact Oil/Water mapping "
                    f"from Discover; got {sorted(mapping) or 'none'}"
                )
            return
        pressure_selection = draft.hardware_adapters.get("pressure")
        if not isinstance(pressure_selection, ConfirmedAdapterSelection):
            return
        by_index = {
            channel.physical_index: channel
            for channel in evidence.pump_channels
            if channel.physical_index is not None
        }
        try:
            logical_to_channel_id = {
                logical: by_index[raw_index].channel_id
                for logical, raw_index in mapping.items()
            }
        except KeyError:
            return
        descriptor = evidence.descriptor
        provider = EngineeringPressureProvider(
            provider_id=f"{descriptor.backend_id}.single_window_runtime",
            descriptor=descriptor,
            channels=evidence.pump_channels,
            logical_to_channel_id=logical_to_channel_id,
            pressure_ceiling_mbar=120.0,
            admission_evidence_ref="Discover descriptor and Prepare mapping",
            controller_factory=lambda sel=pressure_selection: create_live_pump_controller(
                Config, adapter_selection=sel
            ),
        )
        session = EngineeringPressureCheckSession(
            provider, self.frontend.operation_coordinator
        )
        from ui_module.engineering_pressure_check_qt import (
            build_production_pressure_diagnostics,
        )

        self.shell.install_runtime_diagnostics_page(
            build_production_pressure_diagnostics(
                session, camera_probe=self._camera_probe_page
            )
        )
        self._configure_device_reports()
        self._engineering_binding = binding
        self.engineering_session = session
        self.frontend.engineering_session = session
        current = self.frontend.routes.by_id()["diagnostics_maintenance"]
        self.frontend.routes.replace(
            RouteDefinition(
                route_id=current.route_id,
                label=current.label,
                position=current.position,
                provider_mode=current.provider_mode,
                provider_id=provider.provider_id,
                available=True,
            )
        )

    @QtCore.Slot(bool)
    def _prepare_confirmation_changed(self, confirmed: bool) -> None:
        if self.trace_bridge is not None and self._last_trace_confirmation != confirmed:
            self._last_trace_confirmation = confirmed
            self.trace_bridge.trace.event('prepare', 'confirmation_changed', confirmed=confirmed)
        try:
            self._assemble_confirmed_prepare(confirmed)
        except Exception as exc:  # noqa: BLE001 - report assembly failure to Prepare
            if self.trace_bridge is not None:
                self.trace_bridge.trace.event('live', 'assembly_failed',
                    activity_id=self.trace_bridge.live_id, error=f'{type(exc).__name__}: {exc}')
            details = [f"{type(exc).__name__}: {exc}"]
            retry_cleanup = False
            try:
                self._teardown_live_resources()
            except Exception as cleanup_error:  # noqa: BLE001 - retain unresolved ownership
                service = self.production_service
                if service.end_phase == "releasing":
                    service.end_phase = "release_failed"
                    service.end_error = str(cleanup_error)
                    service._end_event("release_failed", reason=service.end_error)
                retry_cleanup = service.manual_pressure is None or service.end_phase == "release_failed"
                action = "RETRY CLEANUP" if retry_cleanup else "END LIVE"
                details.append(f"Cleanup pending: {cleanup_error}. Use {action}.")
            else:
                self.production_service = ProductionRuntimeService(self.frontend)
            self._bind_unbound_live_dispatchers()
            self.shell.prepare_page.report_assemble_blocked("\n".join(details))
            if retry_cleanup:
                self._offer_cleanup_retry()
            elif self.production_service.owns_resources:
                self.shell.prepare_page.set_runtime_configuration_locked(True)
                self.shell.prepare_page.confirmation_banner.setText(
                    "LIVE CLEANUP PENDING - use END LIVE before editing"
                )

    def _assemble_confirmed_prepare(self, confirmed: bool) -> None:
        if not confirmed or self.production_service.assembled:
            return
        self.require_stop_reason_clear(reload=True)
        geometry = self.shell.prepare_page.channel_alignment.require_confirmed()
        draft = self.frontend.session.draft
        if self.camera_source is not None and self.pressure_controller is not None:
            for role, opened in (("camera", self._discovered_camera_selection), ("pressure", self._discovered_pressure_selection)):
                selected = draft.hardware_adapters.get(role)
                if opened is None or selected is None or (opened.adapter_id, opened.component_path) != (selected.adapter_id, selected.component_path):
                    self.shell.prepare_page.report_assemble_blocked("Adapter or COMPONENT path changed; END LIVE and discover the selected devices again")
                    return
        if self.camera_source is None or self.pressure_controller is None:
            draft = self.frontend.session.draft
            camera_selection = draft.hardware_adapters.get("camera")
            pressure_selection = draft.hardware_adapters.get("pressure")
            if not isinstance(camera_selection, ConfirmedAdapterSelection) or not isinstance(
                pressure_selection, ConfirmedAdapterSelection
            ):
                return
            try:
                self._open_selected(camera_selection, pressure_selection)
            except Exception as exc:  # noqa: BLE001 - keep Confirm failures on Prepare
                self.shell.prepare_page.report_assemble_blocked(str(exc))
                self._report_discovery_failure(exc)
                return
        if self.pressure_controller is None or self.pressure_evidence is None:
            self.shell.prepare_page.report_assemble_blocked(
                "camera/pressure are not connected"
            )
            return
        self._apply_offline_prepare_geometry()
        descriptor = self.pressure_evidence.descriptor
        if descriptor is None:
            self.shell.prepare_page.report_assemble_blocked(
                "pressure descriptor is missing after Discover"
            )
            return
        mapping = dict(self.frontend.session.draft.physical_channels)
        configuration = self.frontend.session.draft.channel_configuration
        if configuration is None or set(mapping) != {row.channel_id for row in configuration.channels}:
            self.shell.prepare_page.report_assemble_blocked('Confirm every participating template channel in Prepare')
            return
        assign_channel = getattr(self.pressure_controller, "assign_channel", None)
        if not callable(assign_channel):
            raise TypeError("pressure controller has no admitted channel assignment port")
        for logical, raw_index in mapping.items():
            assign_channel(logical, raw_index)
        draft = self.frontend.session.draft
        configuration = draft.channel_configuration
        if configuration is None:
            raise RuntimeError("Prepare confirmation omitted logical channel configuration")
        camera_selection = draft.hardware_adapters["camera"]
        pressure_selection = draft.hardware_adapters["pressure"]
        if camera_selection is None or pressure_selection is None:
            raise RuntimeError("Prepare confirmation omitted adapter selections")
        if self._occupancy_lease is None:
            self._occupancy_lease = self.frontend.operation_coordinator.acquire_live(
                "seven-route-live"
            )
        if self.trace_bridge is not None:
            self.trace_bridge.prepare(self.production_service, geometry)
        self.storage_guard.admit_session([draft.output_root, Path(self.shell.settings.fileName()).parent])
        # Build optional diagnostic controls before recording can start. A first
        # visit during UI recording must not block presentation while constructing
        # the entire workbench. This prepares controls, not another device session.
        try:
            self._ensure_engineering_diagnostics()
        except Exception as exc:  # optional tools must not become a Live admission gate
            report = getattr(self.shell.diagnostics_maintenance_page, 'set_unavailable_reason', None)
            if callable(report):
                report(f'Diagnostics preparation failed: {type(exc).__name__}: {exc}')
        self.production_service.assemble(
            live_lease=self._occupancy_lease,
            camera_source=self.camera_source,
            frame_hub=self.frame_hub,
            pump=self.pressure_controller,
            camera_selection=camera_selection,
            pressure_selection=pressure_selection,
            mapping=mapping,
            channel_configuration=configuration,
            template_path=str(draft.pressure_template_path or ""),
            output_dir=str(draft.output_root),
            channel_width_um=float(draft.channel_width_um),
            channel_height_um=float(draft.channel_height_um),
            generation_direction=str(draft.generation_direction),
            simulated=_is_sim(str(descriptor.backend_id)),
            pressure_envelope_mbar=draft.pressure_envelope_mbar,
            confirmed_analysis_roi=geometry,
            experiment_identity=dict(draft.experiment_identity),
        )
        self._confirmed_pressure_mapping = dict(draft.preparation_channels)
        if self.trace_bridge is not None:
            self.trace_bridge.attached_live(self.production_service, self.camera_source, self.pressure_controller)
        self._live_session_ended = False
        self.shell.prepare_page.set_runtime_configuration_locked(True)
        self._refresh_occupancy()

    @QtCore.Slot()
    def _advance_runtime(self) -> None:
        started = time.perf_counter()
        metrics = self.production_service._timings
        if self._last_runtime_dispatch is not None:
            metrics.record("host_dispatch_interval_ms", (started - self._last_runtime_dispatch) * 1000)
        self._last_runtime_dispatch = started
        try:
            if not self.continuity.checkpoint():
                # Stop advancement, not the command channel used by End Live/Exit.
                # The service dispatchers reject all non-stop commands while locked.
                boundary = self.frontend.boundary
                if boundary is not None:
                    self.shell.apply_command_outcomes(boundary.drain(max_commands=16, time_budget_sec=0.01))
                return
            metrics.record("host_before_tick_ms", (time.perf_counter() - started) * 1000)
            self.production_service.tick()
        finally:
            metrics.record("host_dispatch_ms", (time.perf_counter() - started) * 1000)

    @QtCore.Slot()
    def _tick_manual_pressure(self) -> None:
        started = time.perf_counter()
        try:
            healthy = self.continuity.checkpoint()
            control = self.production_service.manual_pressure
            if control is not None:
                control.tick()
            self.production_service.advance_live_end()
            if not healthy:
                self.production_service._publish_snapshot(cadence_limited=True)
                self.continuity.checkpoint()
            chain = self.production_service.liquid_chain
            if healthy and chain is not None and self.production_service.end_phase == 'idle':
                chain.tick()
        finally:
            self.production_service._timings.record("host_manual_ms", (time.perf_counter() - started) * 1000)

    def _tick_cleaning(self) -> None:
        started = time.perf_counter()
        try:
            self.continuity.checkpoint()
            self.cleaning_run.tick()
        finally:
            self.production_service._timings.record("host_cleaning_ms", (time.perf_counter() - started) * 1000)

    def _project_latest_frame(self) -> None:
        started = time.perf_counter()
        try:
            interval = presentation_interval_ms(self.production_service.recorder_ui)
            if self._frame_timer.interval() != interval:
                self._frame_timer.setInterval(interval)
            if not self.continuity.checkpoint():
                return
            if self.production_service.assembled:
                self.production_service.present_latest()
                # The same acquisition feed serves the read-only Prepare/ROI preview.
                # Never open a second camera or alter the analysis geometry here.
                panel = self.shell.prepare_page.channel_alignment
                if self.frame_hub is not None and panel.canvas.isVisible():
                    frame, frame_id, _timestamp = self.frame_hub.get_latest_frame()
                    if frame is not None and frame_id != getattr(self, '_alignment_frame_id', None):
                        self._alignment_frame_id = frame_id
                        panel.set_frame(_frame_to_qimage(frame), panel.source_id,
                                        simulated=panel.simulation.isVisible())
                return
            if self.frame_hub is None:
                return
            frame, _frame_id, _timestamp = self.frame_hub.get_latest_frame()
            if frame is not None:
                self.shell.set_video_image(_frame_to_qimage(frame))
                height, width = frame.shape[:2]
                self._calibration_status['frame_binding'] = dict(
                    self.shell.prepare_page.channel_alignment.confirmed or
                    dict(frame_shape=[height, width], rect=[0, 0, width, height],
                         generation_direction=str(self.frontend.session.draft.generation_direction)))
                info = self.camera_source.get_info() if self.camera_source is not None else {}
                source_id = self._preview_session_id + ":" + str(info.get("source", "camera")) + ":" + str(info.get("video_path", "")) + ":" + str(info.get("rotation_degrees", 0))
                self.shell.prepare_page.channel_alignment.set_frame(
                    _frame_to_qimage(frame), source_id, simulated=bool(info.get("synthetic", False)),
                )
            now = time.monotonic()
            if now - self._last_pressure_poll < 0.25:
                return
            self._last_pressure_poll = now
            if (
                self.pressure_controller is not None
                and self.frontend.session.confirmed_for_this_run
            ):
                try:
                    self._pressure_actuals = {
                        "oil": float(self.pressure_controller.get_pressure("oil")),
                        "water": float(self.pressure_controller.get_pressure("water")),
                    }
                except (RuntimeError, TypeError, ValueError):
                    self._pressure_actuals = {"oil": None, "water": None}
            try:
                self._publish_live_snapshot()
            except RuntimeError:
                return
        finally:
            self.production_service._timings.record("host_presentation_ms", (time.perf_counter() - started) * 1000)

    def _teardown_live_resources(self) -> None:
        self.production_service.prepare_pressure_release()
        self._frame_timer.stop()
        self._runtime_timer.stop()
        self._last_runtime_dispatch = None
        if self.camera_evidence is not None:
            self._retained_camera_evidence = self.camera_evidence
        if self.pressure_evidence is not None:
            self._retained_pressure_evidence = self.pressure_evidence
        service_owned = self.production_service.owns_resources or self.production_service.closed
        if service_owned:
            self.production_service.safe_close()
        else:
            # Preserve each reference on failure so a second close can retry it.
            errors = []
            for attribute, methods in (
                ("pressure_controller", ("emergency_stop_all", "close")),
                ("frame_hub", ("stop",)),
                ("camera_source", ("close",)),
            ):
                resource = getattr(self, attribute)
                if resource is None:
                    continue
                if attribute == "camera_source" and self.frame_hub is not None:
                    errors.append("camera_source: waiting for FrameHub to stop")
                    continue
                try:
                    for method in methods:
                        if getattr(resource, method)() is False:
                            raise RuntimeError(f"{method} did not confirm completion")
                except Exception as exc:  # noqa: BLE001 - aggregate independent cleanup failures
                    errors.append(f"{attribute}: {exc}")
                else:
                    setattr(self, attribute, None)
            if errors:
                raise RuntimeError("; ".join(errors))
        # Discovery, rejected assembly, End Live and exit converge here only
        # after all acquired resources have actually been released.
        if self.production_service.storage_fault:
            self.storage_retained_service = self.production_service
        if self.storage_guard.session_owned:
            try:
                self.storage_guard.finish()
            except OSError as exc:
                self.storage_guard.fault(exc)
        self._restore_live_runtime_policy()
        self._release_occupancy_lease()
        if getattr(self, "_capture_guard", None) is not None:
            self._capture_guard.__exit__(None, None, None)
            self._capture_guard = None
        self.shell.set_video_image(None)
        self.pressure_controller = None
        self.pressure_evidence = None
        self.camera_evidence = None
        self._pressure_actuals = {"oil": None, "water": None}
        self.frame_hub = None
        self.camera_source = None
        self.shell.prepare_page.set_runtime_configuration_locked(False)
        self.shell.prepare_page.channel_alignment.release_preview()
        if self._cleanup_pending:
            self._cleanup_pending = False
            self.shell.prepare_page.cleanup_retry.hide()
            self.shell.prepare_page.discover_hardware.setEnabled(True)
        self.shell.prepare_page.camera_adapter.set_connection_status("CLOSED")
        self.shell.prepare_page.pressure_adapter.set_connection_status("CLOSED")
        self.shell.prepare_page.discovery_status.setText(
            "DISCONNECTED · Live resources released; last descriptors retained"
        )
        self.frontend.session.invalidate_confirmation()
        self.shell.prepare_page._show_pending_state(changed=True)
        self._refresh_occupancy()

    def _bind_unbound_live_dispatchers(self) -> None:
        boundary = self.frontend.boundary
        if boundary is None:
            return

        def unbound(source: str):
            def dispatch(
                action: str, _args: tuple[Any, ...], _kwargs: dict[str, Any]
            ) -> object:
                raise RuntimeError(
                    f"{source}.{action} is NOT BOUND after END LIVE SESSION"
                )

            return dispatch

        boundary.replace_dispatcher("live_flow", unbound("live_flow"))
        boundary.replace_dispatcher("pressure_editor", unbound("pressure_editor"))

    def _publish_ended_snapshot(self, final_evidence: Mapping[str, Any] | None = None) -> None:
        current = getattr(self.shell, "snapshot", None)
        if current is None:
            return
        payload: dict[str, Any] = {
            key: _thaw(current.payload[key])
            if key in current.payload
            else ({} if key != "commands" and key != "faults" else [])
            for key in current.payload
        }
        identity = dict(payload.get("identity") or {})
        identity["effective_mode"] = "LIVE ENDED"
        payload["identity"] = identity
        workflow = dict(payload.get("workflow") or {})
        workflow["state_name"] = "ENDED"
        workflow["status_message"] = "Live ended"
        payload["workflow"] = workflow
        # Cleanup has completed; retained observations must not look live.
        payload["captured_monotonic_sec"] = time.monotonic()
        payload["captured_wall_time_local"] = datetime.now().astimezone().isoformat()
        hardware = payload.get("hardware", {})
        hardware.get("camera", {}).update(running=False, health_state="closed")
        hardware.get("pump", {}).update(connected=False, offline=True)
        for channel in hardware.get("pump", {}).get("channels", ()):
            if channel.get("actual") is not None:
                channel["last_actual"] = channel["actual"]
            channel["actual"] = None
            channel["target"] = None
        payload.get("acquisition", {}).update(acquisition_fps=None, main_consumed_fps=None, frame_age_sec=None)
        vision = payload.get("vision", {})
        vision.update(running=False, analysis_fps=None)
        vision.get("measurement", {}).update(available=False)
        for recorder in payload.get("recording", {}).values():
            if isinstance(recorder, dict):
                recorder.update(active=False, state="closed")
        plan = payload.get("plan", {})
        plan.update(active=False, entered=False, execution_phase="ended",
                    decision_waiting=False, decision_wait_elapsed_sec=None,
                    decision_hold_targets={})
        plan.update(auto_advance_enabled=False, manual_priming_confirmed=False,
                    startup_block_reason="Live ended; confirm a new Prepare configuration")
        plan.get("basis", {}).update(confirmed=False, pressure_ready=False)
        plan["pressure_condition_clock"] = {}
        plan['live_end'] = dict(phase='ended', message='Devices released; Live ended')
        payload['faults'] = [f for f in payload.get('faults', [])
                             if f.get('source') not in {'Live end', 'Storage'}]
        if getattr(self, 'storage_guard', None) is not None and self.storage_guard.pending:
            payload['faults'].append(dict(source='Storage', severity='warning', blocking=True,
                message='Devices released. Review incomplete evidence in Settings > Safety & Storage before starting Live again.'))
        vision.get("generation_label", {}).update(phase="ended", timed_remaining_sec=None, data_accepted=False)
        raw_status = payload.get("runtime_status", {})
        raw_status.get("acquisition", {}).update(running=False, fps=None, frame_age_sec=None)
        raw_status.get("vision", {}).update(running=False, fps=None)
        raw_status.get("recording", {}).update(ui_active=False, raw_active=False,
                                               ui_status_scope="last_recording", raw_status_scope="last_recording")
        self.shell.run_page.roi_diagnostics.setText("ROI · Live ended")
        if final_evidence is not None:
            experiment_identity = dict(payload.get("evidence", {}).get("experiment_identity") or {})
            payload["evidence"] = dict(final_evidence)
            payload["evidence"]["experiment_identity"] = experiment_identity
        health = dict(payload.get("presentation_health") or {})
        health.update(ui_fps=None, surface_state='idle', stalls=0)
        notice = dict(health.get("ep_runtime_notice") or {})
        notice["visible"] = False
        health["ep_runtime_notice"] = notice
        payload["presentation_health"] = health
        commands = []
        for raw in payload.get("commands") or ():
            item = dict(raw)
            command_id = str(item.get("command_id") or "")
            if command_id == "application.request_controlled_exit":
                item["available"] = True
                item["reason"] = "Close the application"
            else:
                item["available"] = False
                item["reason"] = "Live session already ended"
            commands.append(item)
        payload["commands"] = commands
        current_rev = int(getattr(current, "revision", 0) or 0)
        self._live_revision = max(self._live_revision, current_rev) + 1
        payload["revision"] = self._live_revision
        self.shell.apply_snapshot(payload)

    def end_live_session(self, *, expected_phase: str | None = None) -> dict[str, Any]:
        """Request zero, then explicitly release after real-time observation."""

        if not self._stop_reason_allows_close():
            raise RuntimeError("Emergency-stop recording tail is still being finalized; wait before ending Live")
        service = self.production_service
        if expected_phase is not None and expected_phase != service.end_phase:
            return {"accepted": True, "live_ended": False, "phase": service.end_phase}
        if service.manual_pressure is not None and service.end_phase not in {'observing', 'release_failed'}:
            service.request_live_end()
            service._publish_snapshot()
            return {"accepted": True, "live_ended": False, "phase": service.end_phase}
        try:
            self._teardown_live_resources()
        except Exception as exc:
            if service.end_phase == 'releasing':
                service.end_phase = 'release_failed'
            elif service.manual_pressure is not None and service.manual_pressure.snapshot().state == 'fault':
                service.end_phase = 'zero_failed'
            service.end_error = str(exc)
            service._end_event('release_failed', reason=str(exc))
            if service.assembled:
                self._frame_timer.start()
                self._runtime_timer.start()
                service._publish_snapshot()
            elif self.shell.snapshot is not None:
                self.shell.set_video_image(None)
                payload = _thaw(self.shell.snapshot.payload)
                service._project_end_snapshot(payload)
                payload['revision'] = self.shell.snapshot.revision + 1
                self.shell.apply_snapshot(payload)
            self.shell.run_page.console.set_feedback(str(exc), failed=True)
            return {"accepted": False, "live_ended": False, "reason": str(exc)}
        self._live_session_ended = True
        self._closed = False
        final_evidence = self.production_service.final_terminal_evidence
        self.production_service = ProductionRuntimeService(self.frontend)
        self._bind_unbound_live_dispatchers()
        self._publish_ended_snapshot(final_evidence)
        self._refresh_occupancy()
        request = getattr(service, "run_request", None)
        callback = getattr(self, "post_session", None)
        if callback and request and not service.storage_fault:
            QtCore.QTimer.singleShot(0, self.shell, lambda: callback(Path(request.output_dir)))
        return {"accepted": True, "live_ended": True}

    def _release_offline_occupancy(self) -> None:
        self.shell.offline_page.release_occupancy()

    def safe_close(self) -> bool | None:
        if self._closed:
            return
        if not self._stop_reason_allows_close():
            return False
        if not self.shell.offline_page.prepare_close():
            return False
        if self.cleaning_session.active:
            self.cleaning_page.safe_close()
        service = self.production_service
        if service.manual_pressure is not None and not service.closed:
            if service.end_phase in {'idle', 'zero_failed', 'recording_failed'}:
                service.request_live_end()
            service.advance_live_end()
            if service.end_phase == 'zeroing':
                return False  # Lifecycle retries without another operator confirmation.
            if service.end_phase in {'zero_failed', 'recording_failed'}:
                raise RuntimeError(service.end_error or 'Live ending requires retry')
        self._teardown_live_resources()
        session = self.engineering_session
        if session is not None and session.controller_bound:
            receipt = session.safe_close()
            if not receipt.accepted:
                raise RuntimeError("Engineering pressure resources are still pending cleanup")
        self._closed = True
        self.continuity.close()

    def _stop_reason_allows_close(self) -> bool:
        flow = self.production_service.flow
        if flow is None:
            return True
        return not bool(flow.control_stop_context.get("action_code") == "emergency_stop")


__all__ = ["ProductionRuntimeHost"]
