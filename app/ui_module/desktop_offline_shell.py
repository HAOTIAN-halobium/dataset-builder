"""Device-free Offline Main page for the Desktop actual preview.

Construction and mode switching are presentation-only. No directory is
scanned and no processor is invoked until an explicit action is requested.
"""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial

from PySide6 import QtCore, QtGui, QtWidgets

from runtime_module.offline_batch_controller import OfflineBatchController
from runtime_module.offline_batch_legacy_adapter import (
    LegacyPressureContext,
    build_legacy_process_video_processor,
)
from runtime_module.offline_batch_workflow import (
    BatchProcessorResult,
    OfflineBatchItem,
    OfflineBatchRequest,
)
from runtime_module.offline_execution import OfflineWorkerEvent
from runtime_module.offline_job_contract import OfflineMode
from runtime_module.offline_pressure_provenance import resolve_v2_transition_for_video
from ui_module.offline_batch_qt import OfflineBatchSimulationPanel
from ui_module.desktop_readonly_shell import LandscapeVideoStage
from ui_module.desktop_ui_controls import SemanticThemeSplitter


@dataclass(frozen=True)
class OfflinePreviewFrameEvent:
    """Injected presentation event; it is not a processor or media receipt."""

    image: QtGui.QImage | None
    state: str
    item_identity: str = ""
    detail: str = ""
    current: int | None = None
    total: int | None = None
    source_truth: str = "FAKE PREVIEW"
    metrics: Mapping | None = None


class _OfflineModePage(QtWidgets.QWidget):
    offline_work_surface: SemanticThemeSplitter
    offline_terminal: QtWidgets.QPlainTextEdit
    offline_replay_stage: LandscapeVideoStage
    offline_replay_state: QtWidgets.QLabel
    offline_rail_toggle: QtWidgets.QToolButton
    offline_controller_panel: OfflineBatchSimulationPanel


def _injected_fake_processor(
    _item: OfflineBatchItem,
    _request: OfflineBatchRequest,
) -> BatchProcessorResult:
    """Deterministic F2 port; it never opens the media path."""

    return BatchProcessorResult.PASSED


def _scientific_process_video_processor(
    item: OfflineBatchItem,
    request: OfflineBatchRequest,
) -> BatchProcessorResult:
    """Bind Offline to the retained process_video service without copy-only projection."""

    from offline_main import process_video

    def resolve_pressure(current: OfflineBatchItem) -> LegacyPressureContext:
        resolved = resolve_v2_transition_for_video(
            request.source_dir, current.video_path
        )
        if resolved is None:
            raise RuntimeError(
                'Offline replay requires pressure provenance in the source dataset; oil/water defaults are not assumed'
            )
        if resolved.get('pressure_data_profile') == 'channels-v1':
            return LegacyPressureContext(float('nan'), float('nan'), None, 'dataset_point_channels',
                str(resolved['source_ref']), dict(resolved['channel_pressure_context']))
        after = resolved.get("transition_after")
        if not isinstance(after, tuple) or len(after) != 2:
            raise RuntimeError(
                'Offline replay requires complete oil/water after-pressure in the source dataset'
            )
        return LegacyPressureContext(
            oil_mbar=float(after[0]),
            water_mbar=float(after[1]),
            transition_from=resolved.get("transition_from"),
            provenance="dataset_index_v2",
            source_ref=str(resolved.get("source_ref") or ""),
        )

    processor = build_legacy_process_video_processor(process_video, resolve_pressure)
    summary = processor(item, request)
    status = ""
    if isinstance(summary, Mapping):
        item.result_evidence = dict(summary)
        status = str(summary.get("status") or "")
        link = summary.get('supplement_link') or {}
        if link:
            item.result_detail = ('Offline evidence saved; supplement link: ' + str(link.get('status'))
                                  + (' · ' + str(link['reason']) if link.get('reason') else ''))
    if status == 'needs_calibration':
        item.result_detail = str(summary.get('error') or 'Awaiting manual calibration')
        return BatchProcessorResult.NEEDS_CALIBRATION
    if status == "stopped":
        return BatchProcessorResult.STOPPED
    if status in {"unsteady_suspect_operator_confirmed", "unsteady_suspect_operator_declined"}:
        item.result_detail = f"Processing completed with explicit review: {status}; no scientific steady-state claim"
        return BatchProcessorResult.PASSED
    if status == "steady_final150_incomplete":
        count = summary.get('final_capture_count', 'unknown')
        onset = summary.get('steady_onset_video_time_sec', 'unknown')
        reason = (
            f"Video ended before the required post-steady window was complete: "
            f"{count} drops collected after steady-state onset at {onset} s."
        )
        if summary.get('micro_csv_path'):
            reason += " Partial measurements were saved."
        if item.result_detail:
            reason += " " + item.result_detail
        item.result_detail = reason
        raise RuntimeError(reason)
    if status not in {"success", "video_only", "analysis_only"}:
        raise RuntimeError(
            "process_video did not complete scientifically: "
            f"status={status or 'missing'}"
        )
    return BatchProcessorResult.PASSED


class OfflineMainPage(QtWidgets.QWidget):
    """Single-entry Offline skeleton with isolated Single and Batch drafts."""

    def __init__(
        self,
        *,
        processor: Callable[
            [OfflineBatchItem, OfflineBatchRequest], BatchProcessorResult | None
        ] = _injected_fake_processor,
        evidence_level: str = "SIM",
        lead_text: str = "Analyze existing data · injected fake processor · no media is opened",
        truth_text: str = (
            "SIM ONLY · processor, retained media and scientific equivalence are NOT BOUND"
        ),
        scope_text: str = "SIMULATION / OFFSCREEN TECHNICAL BOUNDARY",
        run_text: str = "Run simulated processor",
        run_complete_text: str = "Simulated queue complete",
        binding_id: str = "simulation_only",
    ) -> None:
        super().__init__()
        self.processor = processor
        self._live_busy_getter = None
        self.setObjectName("workflowPage")
        self.setProperty("shellFormSurface", True)
        self.setProperty("evidenceLevel", evidence_level)
        self.setProperty("bindingId", binding_id)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(10)

        self.modes = QtWidgets.QTabWidget()
        self.modes.setObjectName("offlineModes")
        self.single_controller = OfflineBatchController(processor)
        self.batch_controller = OfflineBatchController(processor)
        panel_options = {
            "scope_text": scope_text,
            "run_text": run_text,
            "run_complete_text": run_complete_text,
            "binding_id": binding_id,
        }
        self.single_panel = self._panel(
            self.single_controller, single=True, panel_options=panel_options
        )
        self.batch_panel = self._panel(
            self.batch_controller, single=False, panel_options=panel_options
        )
        self.terminals = {
            OfflineMode.SINGLE: self.single_panel.offline_terminal,
            OfflineMode.SMART_BATCH: self.batch_panel.offline_terminal,
        }
        self.replay_stages = {
            OfflineMode.SINGLE: self.single_panel.offline_replay_stage,
            OfflineMode.SMART_BATCH: self.batch_panel.offline_replay_stage,
        }
        self.replay_states = {
            OfflineMode.SINGLE: self.single_panel.offline_replay_state,
            OfflineMode.SMART_BATCH: self.batch_panel.offline_replay_state,
        }
        for mode, page in ((OfflineMode.SINGLE, self.single_panel),
                           (OfflineMode.SMART_BATCH, self.batch_panel)):
            panel = page.offline_controller_panel
            panel.workerEvent.connect(partial(self._worker_event, mode))
            panel.previewFrame.connect(partial(self._worker_preview, mode))
            panel.previewInvalidated.connect(partial(self.clear_preview, mode))
        self.modes.addTab(self.single_panel, "Single Analysis")
        self.modes.addTab(self.batch_panel, "Batch Analysis")
        self.modes.setAccessibleName("Offline analysis mode")
        layout.addWidget(self.modes, 1)

    @staticmethod
    def _panel(
        controller: OfflineBatchController,
        *,
        single: bool,
        panel_options: dict[str, str],
    ) -> _OfflineModePage:
        host = _OfflineModePage()
        host.setProperty("shellFormSurface", True)
        box = QtWidgets.QVBoxLayout(host)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        replay_host = QtWidgets.QWidget()
        replay_layout = QtWidgets.QVBoxLayout(replay_host)
        replay_layout.setContentsMargins(0, 0, 0, 0)
        replay_layout.setSpacing(6)
        replay_stage = LandscapeVideoStage()
        replay_stage.setObjectName("offlineReplaySurface")
        replay_stage.setMinimumSize(0, 0)
        replay_stage.video.setMinimumSize(0, 0)
        replay_stage.video.set_empty_text("Select inputs and start analysis to preview frames")
        replay_state = QtWidgets.QLabel("No preview available yet")
        replay_state.setObjectName("offlineReplayState")
        replay_state.setWordWrap(True)
        terminal = QtWidgets.QPlainTextEdit("No analysis started.")
        terminal.setObjectName("offlineReadOnlyTerminal")
        terminal.setReadOnly(True)
        terminal.setMaximumBlockCount(500)
        terminal.setMinimumHeight(78)
        terminal.setMaximumHeight(126)
        terminal.setAccessibleName("Offline worker terminal")
        replay_layout.addWidget(replay_stage, 1)
        replay_layout.addWidget(replay_state)
        progress = QtWidgets.QProgressBar()
        progress.setObjectName('offlineProgress')
        progress.setTextVisible(False)
        progress.setMaximumHeight(10)
        progress.setAccessibleName('Current video progress')
        progress.setRange(0, 100)
        progress.setValue(0)
        progress.setFormat('Waiting for analysis')
        replay_layout.addWidget(progress)

        from ui_module.offline_workspace_qt import OfflineWorkspace
        panel = OfflineBatchSimulationPanel(controller, **panel_options)
        panel.setStyleSheet("")
        panel.setProperty("shellFormSurface", True)
        panel.setProperty("offlineMode", "single" if single else "batch")
        workspace = OfflineWorkspace(replay_host, panel, terminal)
        box.addWidget(workspace, 1)
        # Keep Qt/Python wrappers alive while the worker owns callbacks.
        host.offline_work_surface = workspace.splitter
        host.offline_workspace = workspace
        host.offline_terminal = terminal
        host.offline_replay_stage = replay_stage
        host.offline_replay_state = replay_state
        host.offline_progress = progress
        host.offline_rail_toggle = workspace.buttons[0]
        host.offline_controller_panel = panel
        return host

    def set_live_busy_getter(self, getter: Callable[[], bool] | None) -> None:
        self._live_busy_getter = getter
        for panel in (self.single_panel, self.batch_panel):
            panel.offline_controller_panel.set_live_busy_getter(getter)

    def set_occupancy_reason_getter(self, getter: Callable[[], str] | None) -> None:
        for panel in (self.single_panel, self.batch_panel):
            panel.offline_controller_panel.set_occupancy_reason_getter(getter)

    def set_lease_coordinator(self, coordinator: object | None) -> None:
        for panel in (self.single_panel, self.batch_panel):
            panel.offline_controller_panel.set_lease_coordinator(coordinator)

    def release_occupancy(self) -> None:
        for panel in (self.single_panel, self.batch_panel):
            panel.offline_controller_panel.release_occupancy()

    def prepare_close(self) -> bool:
        # Ask both modes to stop even if the first one is still finishing.
        results = [page.offline_controller_panel.prepare_close()
                   for page in (self.single_panel, self.batch_panel)]
        return all(results)

    def _worker_event(self, mode: OfflineMode, event: OfflineWorkerEvent) -> None:
        self.append_worker_events(mode, (event,))

    def _worker_preview(
        self, mode: OfflineMode, image: QtGui.QImage, identity: str, current: int, total: int, metrics=None,
    ) -> None:
        self.apply_preview_frame(mode, OfflinePreviewFrameEvent(
            image, "processing", identity, current=current, total=total,
            source_truth="PROCESSOR PREVIEW" if self.property("evidenceLevel") != "SIM" else "FAKE PREVIEW",
            metrics=metrics,
        ))

    def apply_prepare_geometry(
        self, width_um: float, height_um: float, generation_direction: str = "R",
        confirmed_analysis_roi: dict | None = None,
    ) -> None:
        """Copy Prepare geometry only when the Offline draft was not edited."""

        for panel in (self.single_panel, self.batch_panel):
            controller_panel = panel.offline_controller_panel
            if controller_panel._queue_is_running():
                continue
            changed = False
            if controller_panel.confirmed_analysis_roi != confirmed_analysis_roi:
                controller_panel.confirmed_analysis_roi = confirmed_analysis_roi
                controller_panel.use_prepare_roi.setEnabled(confirmed_analysis_roi is not None)
                controller_panel.use_prepare_roi.setChecked(confirmed_analysis_roi is not None)
                controller_panel.use_prepare_roi.setToolTip(str(confirmed_analysis_roi or "No confirmed Prepare ROI"))
                changed = True
            if not controller_panel.geometry_overridden:
                for widget, value in ((controller_panel.channel_width, width_um),
                                      (controller_panel.channel_height, height_um)):
                    changed = changed or widget.value() != float(value)
                    with QtCore.QSignalBlocker(widget):
                        widget.setValue(float(value))
                controller_panel.prepare_geometry = (float(width_um), float(height_um))
            if not controller_panel.direction_overridden:
                direction = controller_panel.generation_direction
                changed = changed or direction.currentText() != generation_direction
                with QtCore.QSignalBlocker(direction):
                    direction.setCurrentText(generation_direction)
            if changed:
                controller_panel.invalidate_configuration()

    def apply_snapshot(self, _snapshot: object) -> None:
        """Offline state is independent from the LIVE snapshot projection."""

        return

    def append_worker_events(
        self,
        mode: OfflineMode,
        events: tuple[OfflineWorkerEvent, ...],
    ) -> None:
        terminal = self.terminals[mode]
        if terminal is None:
            raise RuntimeError("Offline read-only terminal is missing")
        replay_state = self.replay_states[mode]
        replay_stage = self.replay_stages[mode]
        if not isinstance(replay_state, QtWidgets.QLabel):
            raise TypeError("Offline replay state label is missing")
        if not isinstance(replay_stage, LandscapeVideoStage):
            raise TypeError("Offline replay stage is missing")
        for event in events:
            identity = f" · {event.job_id}" if event.job_id else ""
            detail = f" · {event.detail}" if event.detail else ""
            terminal.appendPlainText(f"{event.kind.value}{identity}{detail}")
            kind = event.kind.value
            label = kind.replace('_', ' ').capitalize()
            if kind in {'session_failed', 'item_failed'} and event.detail:
                label += ': ' + event.detail
            replay_state.setText(label)
            replay_state.setToolTip(f"{kind}{identity}{detail}")
            page = self.single_panel if mode is OfflineMode.SINGLE else self.batch_panel
            bar = page.offline_progress
            if kind in {'session_started', 'item_started'}:
                bar.setRange(0, 0)
                bar.setFormat('Processing')
            elif kind in {'session_stopped', 'session_completed', 'session_failed', 'item_failed', 'item_passed'}:
                if bar.maximum() == 0:
                    bar.setRange(0, 100)
                    bar.setValue(0)
                bar.setFormat(kind.replace('_', ' ').capitalize())

    def apply_preview_frame(
        self,
        mode: OfflineMode,
        event: OfflinePreviewFrameEvent,
    ) -> None:
        """Apply one injected frame without opening media or changing a job."""

        stage = self.replay_stages[mode]
        state_label = self.replay_states[mode]
        if not isinstance(stage, LandscapeVideoStage) or not isinstance(
            state_label, QtWidgets.QLabel
        ):
            raise TypeError("Offline replay work surface is missing")
        image = event.image
        if image is None or image.isNull():
            stage.set_image(None)
            stage.setProperty("previewSourceTruth", "no source")
            state_label.setText("No preview available yet")
            page = self.single_panel if mode is OfflineMode.SINGLE else self.batch_panel
            page.offline_progress.setRange(0, 100)
            page.offline_progress.setValue(0)
            page.offline_workspace.update_progress(None, None)
            page.offline_workspace.update_measurements(None)
            return
        stage.set_image(image)
        page = self.single_panel if mode is OfflineMode.SINGLE else self.batch_panel
        bar = page.offline_progress
        page.offline_workspace.update_progress(event.current, event.total)
        page.offline_workspace.update_measurements(event.metrics)
        if event.current is not None and event.total is not None and event.total > 0:
            bar.setRange(0, event.total)
            bar.setValue(event.current)
            bar.setFormat('%v / %m frames (%p%)')
        else:
            bar.setRange(0, 0)
            bar.setFormat('Processing')
        stage.setProperty("previewSourceTruth", event.source_truth)
        progress = ""
        if event.current is not None and event.total is not None:
            progress = f" · {event.current}/{event.total}"
        identity = f" · {event.item_identity}" if event.item_identity else ""
        detail = f" · {event.detail}" if event.detail else ""
        state_label.setText(
            f"{event.state.replace('_', ' ').capitalize()}{identity}{progress} frames"
        )
        state_label.setToolTip(f"{event.state}{identity}{progress}{detail} · {event.source_truth}")

    def clear_preview(self, mode: OfflineMode) -> None:
        self.apply_preview_frame(mode, OfflinePreviewFrameEvent(None, "no source"))


def build_device_free_offline_main() -> OfflineMainPage:
    return OfflineMainPage()


def build_production_offline_projection_main() -> OfflineMainPage:
    return OfflineMainPage(
        processor=_scientific_process_video_processor,
        evidence_level="SCIENTIFIC_PROCESS_VIDEO",
        lead_text="Analyze saved videos and review results.",
        truth_text=(
            "Choose Single Analysis for one point, or Batch Analysis for multiple points."
        ),
        scope_text="Analyze every source frame; original recordings remain unchanged.",
        run_text="3. Start analysis",
        run_complete_text="Analysis queue finished",
        binding_id="process_video_service",
    )


__all__ = [
    "OfflineMainPage",
    "OfflinePreviewFrameEvent",
    "build_device_free_offline_main",
    "build_production_offline_projection_main",
]
