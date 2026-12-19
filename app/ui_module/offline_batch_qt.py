"""Bounded offscreen-testable Review/Offline batch projection."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from runtime_module.offline_batch_controller import (
    OfflineBatchController,
    OfflineBatchViewState,
)
from runtime_module.offline_execution import OfflineWorkerEvent, WorkerEventKind
from ui_module.desktop_ui_controls import (
    DirectNumericInput,
    ResponsiveColumn,
    install_responsive_columns,
)
from ui_module.directory_memory import DirectoryKey, semantic_default_directory


class _UnsteadyReviewReply:
    """One explicit UI answer; closing/stopping releases a waiting worker too."""

    def __init__(self) -> None:
        self.ready = Event()
        self.accepted: bool | None = None

    def resolve(self, accepted: bool | None) -> None:
        if not self.ready.is_set():
            self.accepted = accepted
            self.ready.set()


class _OfflineQueueWorker(QtCore.QObject):
    """Run one queue action off the GUI thread; it never touches widgets."""

    finished = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    workerEvent = QtCore.Signal(object)
    progressObserved = QtCore.Signal(object, str)
    preview = QtCore.Signal(object, str, int, int, object)
    unsteadyReviewRequested = QtCore.Signal(object)

    def request_unsteady_review(self) -> bool | None:
        reply = _UnsteadyReviewReply()
        self.unsteadyReviewRequested.emit(reply)
        reply.ready.wait()
        return reply.accepted

    def report_event(self, kind: str, identity: str, detail: str) -> None:
        self.workerEvent.emit(OfflineWorkerEvent(WorkerEventKind(kind), "offline-queue", identity, detail))
        if self._state_supplier is not None:
            self.progressObserved.emit(self._state_supplier(), f"{kind} · {identity}")

    def report_preview(self, frame: Any, current: int, total: int, identity: str) -> None:
        from ui_module.frame_image import frame_to_qimage as _frame_to_qimage

        metrics = {}
        if isinstance(frame, dict):
            metrics = dict(frame.get('metrics') or {})
            frame = frame['frame']
        # The Live video stage owns aspect/DPI scaling. Do not embed a legacy
        # screen or shrink a full-resolution frame before it reaches that stage.
        image = _frame_to_qimage(frame)
        self.preview.emit(image, identity, current, total, metrics)

    def __init__(self, action: Callable[[], object], state_supplier: Callable[[], OfflineBatchViewState] | None = None) -> None:
        super().__init__()
        self._action = action
        self._state_supplier = state_supplier

    @QtCore.Slot()
    def run(self) -> None:
        try:
            state = self._action()
        except Exception as exc:  # noqa: BLE001 - surface in the panel status
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.finished.emit(state)


class _DisclosureSection(QtWidgets.QWidget):
    """One local disclosure; it never owns route or workflow state."""

    def __init__(self, title: str, *, expanded: bool = True) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.toggle = QtWidgets.QToolButton()
        self.toggle.setObjectName("sectionDisclosure")
        self.toggle.setProperty("offlineDisclosure", True)
        self.toggle.setText(title)
        self.toggle.setCheckable(True)
        self.toggle.setChecked(expanded)
        self.toggle.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.toggle.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.body = QtWidgets.QWidget()
        self.form = QtWidgets.QFormLayout(self.body)
        self.form.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.form.setRowWrapPolicy(
            QtWidgets.QFormLayout.RowWrapPolicy.WrapAllRows
        )
        self.form.setContentsMargins(8, 2, 4, 8)
        self.form.setHorizontalSpacing(10)
        self.form.setVerticalSpacing(6)
        layout.addWidget(self.toggle)
        layout.addWidget(self.body)
        self.toggle.toggled.connect(self._set_expanded)
        self._set_expanded(expanded)

    @QtCore.Slot(bool)
    def _set_expanded(self, expanded: bool) -> None:
        self.body.setVisible(expanded)
        self.toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if expanded
            else QtCore.Qt.ArrowType.RightArrow
        )


class _ResponsiveCommandShelf(QtWidgets.QWidget):
    """Measured presentation for one ordered set of workflow commands."""

    def __init__(self, buttons: tuple[QtWidgets.QPushButton, ...]) -> None:
        super().__init__()
        self.setObjectName("offlineWorkflowCommandShelf")
        self._buttons = buttons
        self._columns = 0
        self._layout = QtWidgets.QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(6)
        self._layout.setVerticalSpacing(6)
        self._layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetNoConstraint)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        for button in self._buttons:
            button.setMinimumWidth(0)
            button.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )
            button.installEventFilter(self)
        QtCore.QTimer.singleShot(0, self._reflow)

    @property
    def column_count(self) -> int:
        return self._columns

    def _button_width(self, button: QtWidgets.QPushButton) -> int:
        button.ensurePolished()
        text_width = button.fontMetrics().horizontalAdvance(button.text())
        hint_padding = max(28, button.sizeHint().width() - text_width)
        return text_width + hint_padding

    def required_width(self, columns: int) -> int:
        widths = [self._button_width(button) for button in self._buttons]
        spacing = max(0, self._layout.horizontalSpacing())
        if columns >= 3:
            return sum(widths) + spacing * 2
        if columns == 2:
            return max(widths[0] + widths[1] + spacing, widths[2])
        return max(widths, default=0)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched in self._buttons and event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
            QtCore.QEvent.Type.LayoutRequest,
        }:
            self._schedule_reflow()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._schedule_reflow()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            self._schedule_reflow()

    def _schedule_reflow(self) -> None:
        QtCore.QTimer.singleShot(0, self._reflow)

    @QtCore.Slot()
    def _reflow(self) -> None:
        try:
            available = self.contentsRect().width()
        except RuntimeError:
            return
        if available <= 0:
            return
        minimum_single_column = self.required_width(1)
        if self.minimumWidth() != minimum_single_column:
            self.setMinimumWidth(minimum_single_column)
            available = max(available, minimum_single_column)
        if available >= self.required_width(3):
            columns = 3
        elif available >= self.required_width(2):
            columns = 2
        else:
            columns = 1
        if columns == self._columns:
            return
        while self._layout.count():
            self._layout.takeAt(0)
        widths = [self._button_width(button) for button in self._buttons]
        for column in range(3):
            self._layout.setColumnStretch(column, 0)
            self._layout.setColumnMinimumWidth(column, 0)
        if columns == 3:
            for column, button in enumerate(self._buttons):
                self._layout.addWidget(button, 0, column)
                self._layout.setColumnStretch(column, 1)
                self._layout.setColumnMinimumWidth(column, widths[column])
        elif columns == 2:
            self._layout.addWidget(self._buttons[0], 0, 0)
            self._layout.addWidget(self._buttons[1], 0, 1)
            self._layout.addWidget(self._buttons[2], 1, 0, 1, 2)
            self._layout.setColumnStretch(0, 1)
            self._layout.setColumnStretch(1, 1)
            self._layout.setColumnMinimumWidth(0, widths[0])
            self._layout.setColumnMinimumWidth(1, widths[1])
        else:
            for row, button in enumerate(self._buttons):
                self._layout.addWidget(button, row, 0)
            self._layout.setColumnStretch(0, 1)
            self._layout.setColumnMinimumWidth(0, max(widths, default=0))
        self._columns = columns
        self.setProperty("responsiveColumns", columns)
        self._layout.invalidate()
        self.updateGeometry()


class _ResponsiveQueueHeader(QtWidgets.QWidget):
    """Keep the recovery command complete beside or below its section title."""

    def __init__(
        self,
        title: QtWidgets.QLabel,
        recovery: QtWidgets.QPushButton,
    ) -> None:
        super().__init__()
        self.setObjectName("offlineQueueHeader")
        self._title = title
        self._recovery = recovery
        self._stacked: bool | None = None
        self._layout = QtWidgets.QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(8)
        self._layout.setVerticalSpacing(4)
        self._layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetNoConstraint)
        self._title.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._recovery.setMinimumWidth(0)
        self._recovery.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._title.installEventFilter(self)
        self._recovery.installEventFilter(self)
        QtCore.QTimer.singleShot(0, self._reflow)

    def _required_inline_width(self) -> int:
        title_width = self._title.fontMetrics().horizontalAdvance(self._title.text())
        recovery_width = self._recovery.fontMetrics().horizontalAdvance(
            self._recovery.text()
        )
        recovery_padding = max(28, self._recovery.sizeHint().width() - recovery_width)
        return title_width + recovery_width + recovery_padding + 8

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched in (self._title, self._recovery) and event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
            QtCore.QEvent.Type.LayoutRequest,
        }:
            QtCore.QTimer.singleShot(0, self._reflow)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        QtCore.QTimer.singleShot(0, self._reflow)

    @QtCore.Slot()
    def _reflow(self) -> None:
        try:
            available = self.contentsRect().width()
        except RuntimeError:
            return
        if available <= 0:
            return
        stacked = available < self._required_inline_width()
        if stacked == self._stacked:
            return
        while self._layout.count():
            self._layout.takeAt(0)
        if stacked:
            self._layout.addWidget(self._title, 0, 0)
            self._layout.addWidget(self._recovery, 1, 0)
        else:
            self._layout.addWidget(self._title, 0, 0)
            self._layout.addWidget(self._recovery, 0, 1)
            self._layout.setColumnStretch(0, 1)
        self._stacked = stacked
        self.setProperty("responsiveStacked", stacked)
        self._layout.invalidate()
        self.updateGeometry()


class OfflineBatchSimulationPanel(QtWidgets.QWidget):
    queueChanged = QtCore.Signal(int)

    """Synchronous bounded panel for an explicitly named processor binding."""

    queueFinished = QtCore.Signal(object)
    workerEvent = QtCore.Signal(object)
    previewFrame = QtCore.Signal(object, str, int, int, object)
    previewInvalidated = QtCore.Signal()
    statusChanged = QtCore.Signal(str)

    def __init__(
        self,
        controller: OfflineBatchController,
        *,
        scope_text: str = "SIMULATION / OFFSCREEN TECHNICAL BOUNDARY",
        run_text: str = "Run simulated processor",
        run_complete_text: str = "Simulated queue complete",
        binding_id: str = "simulation_only",
    ) -> None:
        super().__init__()
        self.controller = controller
        self._scope_text = str(scope_text)
        self._run_complete_text = str(run_complete_text)
        self._binding_id = str(binding_id)
        self._run_thread: QtCore.QThread | None = None
        self._run_worker: _OfflineQueueWorker | None = None
        self._review_reply: _UnsteadyReviewReply | None = None
        self._review_dialog: QtWidgets.QMessageBox | None = None
        self._live_busy_getter: Callable[[], bool] | None = None
        self._occupancy_reason_getter: Callable[[], str] | None = None
        self._lease_coordinator: Any = None
        self._offline_lease = None
        self.prepare_geometry: tuple[float, float] | None = None
        self.geometry_overridden = False
        self.direction_overridden = False
        self.confirmed_analysis_roi: dict[str, Any] | None = None
        self._completion_message = ""
        self._background_state: OfflineBatchViewState | None = None
        self._background_failure = ""
        self.setObjectName("workflowPage")
        self.setWindowTitle("Offline batch")
        self.setProperty("shellFormSurface", True)
        self._build()
        self.run_button.setText(str(run_text))
        self._render(controller.view_state(), "Not configured")
        self.channel_width.valueChanged.connect(self._mark_geometry_overridden)
        self.channel_height.valueChanged.connect(self._mark_geometry_overridden)
        for field in (self.source, self.output, self.sequences, self.profile_id,
                      self.profile_version):
            field.textChanged.connect(self.invalidate_configuration)
        self.confirmation_ref.textChanged.connect(self._confirmation_edited)
        self.channel_width.valueChanged.connect(self.invalidate_configuration)
        self.channel_height.valueChanged.connect(self.invalidate_configuration)
        self.save_data.toggled.connect(self.invalidate_configuration)
        self.write_ui_video.toggled.connect(self.invalidate_configuration)
        self.opencv_threads.valueChanged.connect(self.invalidate_configuration)
        self.generation_direction.currentIndexChanged.connect(self._direction_changed)
        self.use_prepare_roi.toggled.connect(self.invalidate_configuration)

    def _confirmation_edited(self, *_args: object) -> None:
        if not self._queue_is_running():
            self._render(self.controller.invalidate_confirmation(), "Confirmation reference changed")

    def _direction_changed(self, *_args: object) -> None:
        self.direction_overridden = True
        self.invalidate_configuration()

    def invalidate_configuration(self, *_args: object) -> None:
        if self._queue_is_running():
            return
        self.release_occupancy()
        self.previewInvalidated.emit()
        self._render(self.controller.invalidate(), "Configuration changed; Preflight required")

    def _mark_geometry_overridden(self, *_args: object) -> None:
        last = self.prepare_geometry
        current = (float(self.channel_width.value()), float(self.channel_height.value()))
        if last is not None and current != last:
            self.geometry_overridden = True

    def set_live_busy_getter(self, getter: Callable[[], bool] | None) -> None:
        self._live_busy_getter = getter

    def set_occupancy_reason_getter(self, getter: Callable[[], str] | None) -> None:
        self._occupancy_reason_getter = getter

    def set_lease_coordinator(self, coordinator: object | None) -> None:
        self._lease_coordinator = coordinator

    def _build(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.scope = QtWidgets.QLabel(self._scope_text)
        self.scope.setObjectName("pageLead")
        self.status = QtWidgets.QLabel()
        self.status.setObjectName("offlineCurrentTruth")
        self.status.setWordWrap(True)

        self.source = QtWidgets.QLineEdit()
        self.output = QtWidgets.QLineEdit()
        self.sequences = QtWidgets.QLineEdit()
        self.sequences.setPlaceholderText("e.g. 1, 3; blank selects all RAW SEQ files")
        self.profile_id = QtWidgets.QLineEdit()
        self.profile_id.setPlaceholderText("required analysis profile id")
        self.profile_version = QtWidgets.QLineEdit()
        self.profile_version.setPlaceholderText("required profile version")
        self.profile_version.setReadOnly(True)
        self.profile_choice = QtWidgets.QComboBox()
        self.profile_choice.setObjectName('offlineAnalysisProfile')
        from runtime_module.offline_profile_matching import SOURCE_LIVE_PROFILE
        self.profile_choice.addItem('Match source Live analysis profile', SOURCE_LIVE_PROFILE)
        self.profile_catalog_note = QtWidgets.QLabel()
        self.profile_catalog_note.setWordWrap(True)
        from vision_module.recipes.loader import VisionRecipeLoader
        self._profile_loader = VisionRecipeLoader()
        errors = []
        seen = set()
        try:
            aliases = self._profile_loader.list_aliases()
        except (OSError, ValueError) as exc:
            aliases = []
            errors.append(str(exc))
        for alias in aliases:
            try:
                recipe = self._profile_loader.resolve(alias)
                if recipe.runtime_mode != 'offline' or recipe.recipe_id in seen:
                    continue
                seen.add(recipe.recipe_id)
                self.profile_choice.addItem(recipe.recipe_id.replace('_', ' '), recipe)
            except (OSError, ValueError) as exc:
                errors.append(f'{alias}: {exc}')
        self.profile_choice.currentIndexChanged.connect(self._select_profile)
        self.profile_catalog_note.setText(
            'No usable Offline profiles found. Restore the installed recipe assets before analysis.'
            if not seen else ('Some profiles are unavailable; see details.' if errors else ''))
        self.profile_catalog_note.setVisible(bool(errors) or not seen)
        self.profile_catalog_note.setToolTip('\n'.join(errors))
        self._select_profile(0)
        self.channel_width = DirectNumericInput(unit="µm")
        self.channel_width.setRange(0.01, 100000.0)
        # Same program default as PrepareConfigurationSession (300 × 100 µm).
        self.channel_width.setValue(300.0)
        self.channel_height = DirectNumericInput(unit="µm")
        self.channel_height.setRange(0.01, 100000.0)
        self.channel_height.setValue(100.0)
        self.generation_direction = QtWidgets.QComboBox()
        self.generation_direction.addItems(["R", "L", "T", "B"])
        self.calibration_strategy = QtWidgets.QLabel(
            "Automatic per media · first 30 frames"
        )
        self.calibration_strategy.setObjectName("offlineCalibrationStrategy")
        self.calibration_strategy.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.calibration_result = QtWidgets.QLabel(
            "Not run yet. Calibration results are saved with each analysis."
        )
        self.calibration_result.setObjectName("offlineCalibrationResult")
        self.calibration_result.setWordWrap(True)
        self.confirmation_ref = QtWidgets.QLineEdit()
        self.confirmation_ref.setPlaceholderText("Enter a note identifying this analysis request")
        self.save_data = QtWidgets.QCheckBox("Save analysis data")
        self.save_data.setChecked(True)
        self.write_ui_video = QtWidgets.QCheckBox("Write UI replay video")
        self.write_ui_video.setObjectName("offlineWriteUiVideo")
        self.write_ui_video.setChecked(True)
        self.write_ui_video.setToolTip("Off: analyze every frame and save results; preview remains available.")
        self.opencv_threads = QtWidgets.QSpinBox()
        self.opencv_threads.setObjectName("offlineOpenCvThreads")
        self.opencv_threads.setRange(1, 256)
        from config import Config
        self.opencv_threads.setValue(Config.OPENCV_OFFLINE_NUM_THREADS)

        self.configuration_scroll = QtWidgets.QScrollArea()
        self.configuration_scroll.setObjectName("offlineConfigurationScroll")
        self.configuration_scroll.setWidgetResizable(True)
        self.configuration_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.configuration_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        configuration = QtWidgets.QWidget()
        configuration.setObjectName("offlineConfigurationBody")
        configuration.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        configuration_layout = QtWidgets.QVBoxLayout(configuration)
        configuration_layout.setContentsMargins(0, 0, 0, 0)
        configuration_layout.setSpacing(4)
        self.input_section = _DisclosureSection("Input", expanded=True)
        self.input_section.form.addRow("Dataset directory", self._directory_field(self.source, DirectoryKey.OFFLINE_SOURCE))
        self.sequences.hide()  # Retained attribute for old integration callers; UI selection uses row identities.
        self.input_section.form.addRow(QtWidgets.QLabel("Check inputs, then select points in the Queue drawer."))
        self.analysis_section = _DisclosureSection("Analysis", expanded=True)
        self.analysis_section.form.addRow("Analysis profile", self.profile_choice)
        self.analysis_section.form.addRow(self.profile_catalog_note)
        self.profile_id.hide()
        self.analysis_section.form.addRow("Profile revision", self.profile_version)
        self.analysis_section.form.addRow("Channel width", self.channel_width)
        self.analysis_section.form.addRow("Channel height", self.channel_height)
        self.analysis_section.form.addRow("Generation from side (R/L/T/B)", self.generation_direction)
        self.use_prepare_roi = QtWidgets.QCheckBox("Use Prepare ROI")
        self.use_prepare_roi.setToolTip("Use the confirmed Prepare ROI only for the same frame size and direction.")
        self.use_prepare_roi.setEnabled(False)
        self.analysis_section.form.addRow("Detection ROI", self.use_prepare_roi)
        self.analysis_section.form.addRow(
            "Calibration strategy", self.calibration_strategy
        )
        self.analysis_section.form.addRow(
            "Calibration result", self.calibration_result
        )
        self.output_section = _DisclosureSection("Output", expanded=True)
        self.output_section.form.addRow("Output directory", self._directory_field(self.output, DirectoryKey.OFFLINE_OUTPUT))
        self.output_section.form.addRow("Output mode", self.save_data)
        self.output_section.form.addRow("Replay", self.write_ui_video)
        self.output_section.form.addRow("Offline OpenCV threads", self.opencv_threads)
        self.evidence_section = _DisclosureSection("Confirmation", expanded=True)
        self.evidence_section.form.addRow("Confirmation", self.confirmation_ref)
        for section in (
            self.input_section,
            self.analysis_section,
            self.output_section,
            self.evidence_section,
        ):
            configuration_layout.addWidget(section)
        configuration_layout.addStretch(1)
        for label in configuration.findChildren(QtWidgets.QLabel):
            label.setWordWrap(True)
        self.configuration_scroll.setWidget(configuration)

        self.preflight_button = QtWidgets.QPushButton("1. Check inputs")
        self.confirm_button = QtWidgets.QPushButton("2. Confirm selection")
        self.run_button = QtWidgets.QPushButton("Run simulated processor")
        self.retry_button = QtWidgets.QPushButton("Retry failed")
        self.stop_button = QtWidgets.QPushButton("Stop")
        for button in (
            self.preflight_button,
            self.confirm_button,
            self.run_button,
            self.retry_button,
            self.stop_button,
        ):
            button.setProperty("offlineCommand", True)
        self.preflight_button.setProperty("commandRole", "workflow")
        self.confirm_button.setProperty("commandRole", "workflow")
        self.run_button.setProperty("commandRole", "workflow")
        self.retry_button.setProperty("commandRole", "recovery")
        self.stop_button.setProperty("commandRole", "stop")
        self.stop_button.setText("Stop analysis")
        self.stop_button.setToolTip(
            "Requests a cooperative stop at the next frame boundary, then finalizes output."
        )
        self.workflow_shelf = _ResponsiveCommandShelf(
            (
                self.preflight_button,
                self.confirm_button,
                self.run_button,
            )
        )
        from ui_module.next_action_guidance import GuidanceLabel, NextActionGuidance
        self.guidance_label = GuidanceLabel(parent=self)
        self.guidance_label.hide()
        self.guidance = NextActionGuidance(self, self.guidance_label)
        for button in (self.preflight_button, self.confirm_button, self.run_button, self.retry_button):
            button.installEventFilter(self)
        self.fixed_command_layer = QtWidgets.QWidget()
        self.fixed_command_layer.setObjectName("offlineFixedCommandLayer")
        # The status can wrap independently; a full-width stop row remains
        # readable with large fonts and a narrow Offline pane.
        fixed_commands = QtWidgets.QVBoxLayout(self.fixed_command_layer)
        fixed_commands.setContentsMargins(0, 0, 0, 0)
        fixed_commands.setSpacing(8)
        fixed_commands.addWidget(self.status)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setObjectName("offlinePointQueue")
        from ui_module.offline_queue_projection import OfflineQueueProjection
        self.queue_projection = OfflineQueueProjection(self.table)
        self.table.setHorizontalHeaderLabels(("Use", "SEQ", "Point / RAW source", "State", "Attempts", "Error"))
        self.table.setColumnHidden(4, True)
        self.table.setColumnHidden(5, True)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        # Keep selectable rows visible even when the configuration pane is tall.
        self.table.setMinimumHeight(120)
        self.table.itemChanged.connect(self._point_selection_changed)
        self.table.itemSelectionChanged.connect(self._show_item_details)
        self.queue_filter = QtWidgets.QComboBox()
        self.queue_filter.setAccessibleName('Filter analysis queue')
        self._queue_groups = (
            ('All points', None), ('Processing', {'running'}),
            ('Pending', {'pending'}), ('Completed', {'passed'}),
            ('Needs attention', {'failed', 'stopped'}), ('Not selected / skipped', {'skipped'}),
            ('Awaiting calibration', {'needs_calibration'}),
        )
        for name, _states in self._queue_groups:
            self.queue_filter.addItem(name)
        self.queue_filter.currentIndexChanged.connect(self._filter_queue)
        self.item_details = QtWidgets.QPlainTextEdit()
        self.item_details.setReadOnly(True)
        self.item_details.setPlaceholderText('Select a point to see its source, status and error details.')
        self.item_details.setMaximumHeight(110)
        self.item_details.setAccessibleName('Selected point details')
        self.supplement_button = QtWidgets.QPushButton('Set formal supplement target…')
        self.supplement_button.setObjectName('offlineFormalSupplement')
        self.supplement_button.clicked.connect(self._choose_supplement)
        self.clear_supplement_button = QtWidgets.QPushButton('Use ordinary analysis')
        self.clear_supplement_button.clicked.connect(lambda: self._choose_supplement(clear=True))
        self.table_columns = install_responsive_columns(
            self.table,
            (
                ResponsiveColumn("compact", maximum=60),
                ResponsiveColumn("compact", maximum=85),
                ResponsiveColumn("detail", minimum=180, weight=3),
                ResponsiveColumn("content", maximum=140),
                ResponsiveColumn("compact", maximum=110),
                ResponsiveColumn("detail", minimum=160, weight=2),
            ),
        )
        self.scope.hide()
        header = self.table.horizontalHeader()
        for column in (0, 1, 3):
            header.setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.status.setToolTip(self._scope_text)
        layout.addWidget(self.fixed_command_layer)
        layout.addWidget(self.workflow_shelf)
        configuration_queue = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        configuration_queue.setChildrenCollapsible(False)
        self.configuration_scroll.setMinimumHeight(140)
        configuration_queue.addWidget(self.configuration_scroll)
        queue = self.queue_widget = QtWidgets.QWidget()
        queue_layout = QtWidgets.QVBoxLayout(queue)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        queue_layout.setSpacing(6)
        self.queue_title = QtWidgets.QLabel("Analysis queue")
        self.queue_title.setObjectName("sectionTitle")
        self.queue_header = _ResponsiveQueueHeader(
            self.queue_title,
            self.retry_button,
        )
        queue_layout.addWidget(self.queue_header)
        queue_layout.addWidget(self.queue_filter)
        queue_layout.addWidget(self.table, 1)
        self.source_notes = QtWidgets.QLabel()
        self.source_notes.setWordWrap(True)
        self.source_notes.setAccessibleName('Points without video')
        self.source_notes.hide()
        queue_layout.addWidget(self.source_notes)
        queue_layout.addWidget(self.item_details)
        queue_layout.addWidget(self.supplement_button)
        queue_layout.addWidget(self.clear_supplement_button)
        queue_layout.addWidget(self.stop_button)
        queue_layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        configuration_queue.addWidget(queue)
        configuration_queue.setStretchFactor(0, 3)
        configuration_queue.setStretchFactor(1, 2)
        layout.addWidget(configuration_queue, 1)
        self.preflight_button.clicked.connect(self._preflight)
        self.confirm_button.clicked.connect(self._confirm)
        self.run_button.clicked.connect(self._run)
        self.retry_button.clicked.connect(self._retry)
        self.stop_button.clicked.connect(self._stop)

    def _directory_field(self, field: QtWidgets.QLineEdit, key: DirectoryKey) -> QtWidgets.QWidget:
        row = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        browse = QtWidgets.QPushButton("Browse…")
        browse.setAccessibleName("Browse source directory" if key == DirectoryKey.OFFLINE_SOURCE else "Browse output directory")
        def choose() -> None:
            if self._queue_is_running():
                return
            current = Path(field.text().strip()).expanduser() if field.text().strip() else semantic_default_directory(key)
            while not current.is_dir() and current != current.parent:
                current = current.parent
            selected = QtWidgets.QFileDialog.getExistingDirectory(self, browse.accessibleName(), str(current))
            if selected:
                field.setText(selected)
        browse.clicked.connect(choose)
        layout.addWidget(field, 1)
        layout.addWidget(browse)
        return row

    def _select_profile(self, index):
        recipe = self.profile_choice.itemData(index)
        from runtime_module.offline_profile_matching import SOURCE_LIVE_PROFILE, SOURCE_LIVE_VERSION
        if recipe == SOURCE_LIVE_PROFILE:
            self.profile_id.setText(SOURCE_LIVE_PROFILE)
            self.profile_version.setText(SOURCE_LIVE_VERSION)
            self.profile_version.setToolTip('Resolved per RAW item from saved Live settings; inspect the queue details.')
            return
        self.profile_id.setText(recipe.plugin_name if recipe else '')
        # Revision belongs to the complete resolved configuration; the actual
        # algorithm version is separately recorded by the processing engine.
        self.profile_version.setText('recipe:' + recipe.snapshot_sha256 if recipe else '')
        self.profile_version.setToolTip('Resolved recipe revision (algorithm, parameters, filters and tracking).')

    @QtCore.Slot()
    def _preflight(self) -> None:
        if self._queue_is_running():
            return
        self.release_occupancy()
        self.controller.invalidate()
        self.previewInvalidated.emit()
        try:
            self._check_start_occupancy()
            self.controller.configure(
                source_dir=self.source.text(),
                output_dir=self.output.text(),
                sequence_text="",
                save_data=self.save_data.isChecked(),
                profile_id=self.profile_id.text(),
                profile_version=self.profile_version.text(),
                channel_width_um=self.channel_width.value(),
                channel_height_um=self.channel_height.value(),
                calibration_strategy="automatic_per_media",
                analysis_parameters={
                    "binding": self._binding_id,
                    "write_ui_video": self.write_ui_video.isChecked(),
                    "opencv_threads": self.opencv_threads.value(),
                    "generation_direction": self.generation_direction.currentText(),
                    "plugin_config": {"confirmed_analysis_roi": self.confirmed_analysis_roi}
                    if self.use_prepare_roi.isChecked() else {},
                },
                live_run_active=bool(
                    self._live_busy_getter() if self._live_busy_getter is not None else False
                ),
                include_unselected=self.property("offlineMode") != "single",
                single_item=self.property("offlineMode") == "single",
            )
            state = self.controller.preflight()
            self._acquire_offline_lease()
        except Exception as exc:  # noqa: BLE001 - keep processor errors inside the panel
            self._render(self.controller.invalidate(), f"Blocked: {type(exc).__name__}: {exc}")
            self.release_occupancy()
            return
        self._background_failure = ""
        self._render(state, "Preflight complete")

    @QtCore.Slot()
    def _confirm(self) -> None:
        self._apply(
            lambda: self.controller.confirm(self.confirmation_ref.text()),
            "Batch request confirmed",
        )

    @QtCore.Slot()
    def _run(self) -> None:
        self._start_background(self.controller.run, self._run_complete_text)

    @QtCore.Slot()
    def _retry(self) -> None:
        self._start_background(
            self.controller.retry_failed, "Failed-only retry complete"
        )

    @QtCore.Slot()
    def _stop(self) -> None:
        self._apply(self.controller.request_stop, "Stop recorded")
        self._cancel_unsteady_review()

    @QtCore.Slot(object)
    def _request_unsteady_review(self, reply: _UnsteadyReviewReply) -> None:
        state = self.controller.view_state()
        if state.receipt is not None and state.receipt.stopped:
            reply.resolve(None)
            return
        dialog = QtWidgets.QMessageBox(self)
        dialog.setObjectName("offlineUnsteadyReview")
        dialog.setWindowTitle("Offline steady-state review")
        dialog.setText('The video ended before the current steady-state gate admitted this point.')
        dialog.setInformativeText('Mark this point as suspect because steady state was not reached?\nConfirmation records the suspect status only; it does not change the steady-state rules.')
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
        self._review_reply, self._review_dialog = reply, dialog

        def answered(result: int) -> None:
            answer = (True if result == QtWidgets.QMessageBox.StandardButton.Yes else
                      False if result == QtWidgets.QMessageBox.StandardButton.No else None)
            reply.resolve(answer)
            self._review_reply, self._review_dialog = None, None
            dialog.deleteLater()

        dialog.finished.connect(answered)
        dialog.open()

    def _cancel_unsteady_review(self) -> None:
        if self._review_reply is not None:
            self._review_reply.resolve(None)
        if self._review_dialog is not None:
            self._review_dialog.reject()

    def _apply(self, action, message: str) -> None:
        try:
            state = action()
        except Exception as exc:  # noqa: BLE001 - keep processor errors inside the panel
            self._set_status(f"Blocked: {type(exc).__name__}: {exc}")
            return
        self._render(state, message)

    def _set_status(self, message: str) -> None:
        self.status.setText(message)
        self.statusChanged.emit(message)

    def _queue_is_running(self) -> bool:
        # Retain ownership until the queued thread-finished handler has run.
        return self._run_thread is not None or bool(getattr(self, 'calibration_busy', False))

    def _check_start_occupancy(self) -> None:
        reason = str(self._occupancy_reason_getter() or "") if self._occupancy_reason_getter else ""
        if reason:
            raise RuntimeError(reason)
        if self._live_busy_getter is not None and self._live_busy_getter():
            raise RuntimeError("Live resources are still occupied")

    def _start_background(self, action: Callable[[], object], message: str) -> None:
        if self._queue_is_running():
            self._set_status("Blocked: scientific Offline is already running")
            return
        try:
            # Drop only this idle reservation, then recheck discovered devices too.
            self.release_occupancy()
            self._check_start_occupancy()
            state = self.controller.view_state()
            if not state.confirmed:
                raise RuntimeError("Preflight and confirmation are required")
            self._acquire_offline_lease()
        except Exception as exc:  # noqa: BLE001 - keep lease conflicts in the panel
            self._set_status(f"Blocked: {type(exc).__name__}: {exc}")
            return
        thread = QtCore.QThread(self)
        worker = _OfflineQueueWorker(action, self.controller.view_state)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self.previewInvalidated.emit()
        self._completion_message = message
        self._background_state = None
        self._background_failure = ""
        self.controller.set_observers(worker.report_event, worker.report_preview, worker.request_unsteady_review)
        worker.unsteadyReviewRequested.connect(self._request_unsteady_review)
        worker.workerEvent.connect(self._relay_worker_event)
        worker.progressObserved.connect(self._render)
        worker.preview.connect(self._relay_preview)
        worker.finished.connect(self._finish_background)
        worker.failed.connect(self._fail_background)
        worker.finished.connect(thread.quit, QtCore.Qt.ConnectionType.DirectConnection)
        worker.failed.connect(thread.quit, QtCore.Qt.ConnectionType.DirectConnection)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._clear_background)
        self._run_thread = thread
        self._run_worker = worker
        self.run_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.preflight_button.setEnabled(False)
        self.confirm_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self._set_status(
            "Scientific Offline running · the application stays usable"
        )
        self.configuration_scroll.setEnabled(False)
        self.workerEvent.emit(OfflineWorkerEvent(WorkerEventKind.SESSION_STARTED, "offline-queue"))
        thread.start()

    @QtCore.Slot(object)
    def _relay_worker_event(self, event: object) -> None:
        self.workerEvent.emit(event)

    @QtCore.Slot(object, str, int, int, object)
    def _relay_preview(self, image: object, identity: str, current: int, total: int, metrics=None) -> None:
        self.previewFrame.emit(image, identity, current, total, metrics or {})

    @QtCore.Slot(object)
    def _finish_background(self, state: OfflineBatchViewState) -> None:
        self._background_state = state

    @QtCore.Slot(str)
    def _fail_background(self, detail: str) -> None:
        self._background_failure = detail
        self._completion_message = f"Blocked: {detail}"
        self._background_state = self.controller.view_state()
        self.workerEvent.emit(OfflineWorkerEvent(WorkerEventKind.SESSION_FAILED, "offline-queue", detail=detail))

    def _acquire_offline_lease(self) -> None:
        if self._offline_lease is not None:
            return
        coordinator = self._lease_coordinator
        if coordinator is None:
            return
        active = coordinator.current()
        if active is not None:
            raise RuntimeError(
                f"{active.mode.value} ({active.owner_id}) is using shared resources. "
                "Finish or stop that operation, then check inputs again."
            )
        mode = self.property('offlineMode') or 'analysis'
        self._offline_lease = coordinator.acquire_offline(f"offline-{mode}")

    def release_occupancy(self) -> None:
        if self._queue_is_running():
            return
        lease = self._offline_lease
        coordinator = self._lease_coordinator
        if lease is None or coordinator is None:
            return
        coordinator.release(lease)
        self._offline_lease = None

    @QtCore.Slot()
    def _clear_background(self) -> None:
        thread = self._run_thread
        if thread is not None and not thread.wait(0):
            # finished can arrive before native/thread-local teardown is done.
            # Keep both wrappers alive until a nonblocking join confirms exit.
            QtCore.QTimer.singleShot(10, self._clear_background)
            return
        self._run_thread = None
        self._run_worker = None
        if thread is not None:
            thread.deleteLater()
        self.controller.set_observers()
        self.release_occupancy()
        self.configuration_scroll.setEnabled(True)
        state = self._background_state or self.controller.view_state()
        self._render(state, self._completion_message)
        receipt = state.receipt
        kind = WorkerEventKind.SESSION_COMPLETED
        if self._background_failure:
            kind = WorkerEventKind.SESSION_FAILED
        elif receipt is not None and receipt.stopped:
            kind = WorkerEventKind.SESSION_STOPPED
        elif receipt is not None and receipt.failed:
            kind = WorkerEventKind.SESSION_FAILED
        detail = self.status.text()
        if kind is WorkerEventKind.SESSION_FAILED:
            failures = [] if receipt is None else [
                str(row.get('error') or row.get('result_detail') or '')
                for row in receipt.item_details if row.get('state') == 'failed'
            ]
            failures = [reason for reason in failures if reason]
            if failures:
                detail = failures[0]
                if len(failures) > 1:
                    detail += f" ({len(failures)} items failed; see Queue for each reason.)"
            elif self._background_failure:
                detail = str(self._background_failure)
        self.workerEvent.emit(OfflineWorkerEvent(kind, "offline-queue", detail=detail))
        self.queueFinished.emit(state)

    def prepare_close(self) -> bool:
        dialog = getattr(self, '_supplement_dialog', None)
        if dialog is not None:
            if dialog.worker is not None:
                self._set_status('Waiting for supplement source verification to finish')
                return False
            dialog.reject()
        if getattr(self, 'calibration_busy', False):
            self.calibration_task.cancel_action()
            self._set_status('Stopping calibration; waiting for the current file operation')
            return False
        if self._queue_is_running():
            self.controller.request_stop()
            self._cancel_unsteady_review()
            self._set_status("Stopping Offline; waiting for output finalization")
            return False
        self.release_occupancy()
        return True

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self.prepare_close():
            event.ignore()
            QtCore.QTimer.singleShot(100, self.close)
            return
        super().closeEvent(event)

    def _filter_queue(self, *_args):
        groups = self._queue_groups
        wanted = groups[max(0, self.queue_filter.currentIndex())][1]
        counts = {key: 0 for _label, values in groups if values for key in values}
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 3)
            state = cell.data(QtCore.Qt.ItemDataRole.UserRole) if cell else ''
            counts[state] = counts.get(state, 0) + 1
            self.table.setRowHidden(row, wanted is not None and state not in wanted)
        with QtCore.QSignalBlocker(self.queue_filter):
            for i, (label, values) in enumerate(groups):
                count = self.table.rowCount() if values is None else sum(counts.get(k, 0) for k in values)
                self.queue_filter.setItemText(i, f'{label} ({count})')
        self.queueChanged.emit(self.table.rowCount())

    def _show_item_details(self):
        row = self.table.currentRow()
        cell = self.table.item(row, 2) if row >= 0 else None
        if cell is None:
            self.item_details.clear()
            return
        state = self.table.item(row, 3)
        error = self.table.item(row, 5)
        attempts = self.table.item(row, 4)
        self.item_details.setPlainText(
            cell.text() + '\n' + cell.toolTip() + '\nStatus: ' + (state.text() if state else '')
            + '\nAttempts: ' + (attempts.text() if attempts else '')
            + ('\nError: ' + error.text() if error and error.text() else '')
        )
        receipt = self.controller.view_state().receipt
        key_cell = self.table.item(row, 0)
        key = key_cell.data(QtCore.Qt.ItemDataRole.UserRole) if key_cell else None
        if key != getattr(self, '_preview_selection_key', None):
            self._preview_selection_key = key
            if not self._queue_is_running():
                self.previewInvalidated.emit()
        detail = next((entry for entry in receipt.item_details if entry['item_key'] == key), {}) if receipt else {}
        match = detail.get('profile_match') or {}
        if match:
            self.item_details.appendPlainText('Analysis profile: ' + match.get('message', ''))
        supplement = detail.get('supplement') or {}
        if supplement:
            self.item_details.appendPlainText('Formal target: ' + str(supplement.get('formal_supplement_target_point_id', '')))
        result = detail.get('result') or {}
        if result.get('supplement_link'):
            self.item_details.appendPlainText('Supplement link: ' + str(result['supplement_link']))

    def _choose_supplement(self, _checked=False, *, clear=False):
        if self._queue_is_running():
            return
        receipt = self.controller.view_state().receipt
        selected = [] if receipt is None else [row for row in receipt.item_details
            if row['state'] in {'pending', 'needs_calibration'}]
        if self.property('offlineMode') != 'single' or len(selected) != 1 or not self.save_data.isChecked():
            self._set_status('Blocked: select one pending RAW item in Single Analysis and enable Save analysis data.')
            return
        row = selected[0]
        context = None
        if not clear:
            from ui_module.offline_supplement_qt import OfflineSupplementDialog
            dialog = OfflineSupplementDialog(row['source_path'], self)
            self._supplement_dialog = dialog
            try:
                if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
                    return
                context = dialog.context
            finally:
                self._supplement_dialog = None
                dialog.deleteLater()
        self._apply(lambda: self.controller.apply_supplement(row['item_key'], context),
                    'Ordinary analysis selected' if clear else 'Formal supplement target confirmed; confirm selection before running')

    def _point_selection_changed(self, item):
        if item.column() != 0 or self._queue_is_running():
            return
        receipt = self.controller.view_state().receipt
        if receipt is not None and any(row['attempts'] for row in receipt.item_details):
            self._set_status('Checked pending items are calibration targets; completed results are unchanged.')
            return
        keys = []
        for row in range(self.table.rowCount()):
            candidate = self.table.item(row, 0)
            if candidate is not None and candidate.checkState() == QtCore.Qt.CheckState.Checked:
                keys.append(candidate.data(QtCore.Qt.ItemDataRole.UserRole))
        if self.property('offlineMode') == 'single' and item.checkState() == QtCore.Qt.CheckState.Checked:
            keys = [item.data(QtCore.Qt.ItemDataRole.UserRole)]
        self._apply(lambda: self.controller.select_items(tuple(keys)), 'Point selection changed; confirm before running')

    def _render(self, state: OfflineBatchViewState, message: str) -> None:
        self.source_notes.setText('\n'.join(state.source_notes))
        self.source_notes.setVisible(bool(state.source_notes))
        receipt = state.receipt
        rows = () if receipt is None else receipt.item_details
        selected_profile_notes = [row.get('profile_match', {}).get('message', '')
                                  for row in rows if row['state'] != 'skipped']
        if selected_profile_notes:
            self.profile_catalog_note.setText('\n'.join(dict.fromkeys(selected_profile_notes)))
            self.profile_catalog_note.setVisible(True)
        if self.queue_projection.update(rows, running=self._queue_is_running()):
            self._filter_queue()
            self._show_item_details()
        else:
            # Whole-session state (for example stop requested) may change
            # without a row change. Keep workspace status subscribers current.
            self.queueChanged.emit(len(rows))
        summary = "Check inputs to create a queue"
        if receipt is not None:
            summary = (
                f"{receipt.selected} selected · {receipt.passed} completed · "
                f"{receipt.pending} pending · {receipt.failed} failed · {receipt.needs_calibration} awaiting calibration"
                + (" · Stopped" if receipt.stopped else "")
            )
        short_message = message
        for prefix, label in (('item_started', 'Processing'), ('item_passed', 'Point completed'),
                              ('item_failed', 'Point failed; open Queue for details'),
                              ('session_stopped', 'Analysis stopped')):
            if message.startswith(prefix):
                short_message = label
                break
        if state.source_notes:
            summary += f' · {len(state.source_notes)} point(s) without video; see Queue'
        self._set_status(f"{short_message} — {summary}")
        self.status.setToolTip('\n'.join((message, *state.source_notes)))
        stopped = bool(receipt is not None and receipt.stopped)
        pending = 0 if receipt is None else receipt.pending
        failed = 0 if receipt is None else receipt.failed
        confirm_available = receipt is not None and receipt.selected > 0 and not state.confirmed
        run_available = state.confirmed and pending > 0 and not stopped
        retry_available = state.confirmed and failed > 0 and not stopped
        stop_available = receipt is not None and not stopped
        running = self._queue_is_running()
        single = self.property('offlineMode') == 'single'
        self.supplement_button.setVisible(single)
        self.clear_supplement_button.setVisible(single)
        self.supplement_button.setEnabled(not running and receipt is not None)
        self.clear_supplement_button.setEnabled(not running and receipt is not None)
        if receipt is None:
            calibration_phase = "Not started"
        elif running:
            calibration_phase = "Processing"
        elif self._background_failure or receipt.failed:
            calibration_phase = "Processing failed; inspect item errors"
        elif receipt.stopped:
            calibration_phase = "Processing stopped"
        elif receipt.passed:
            calibration_phase = "Processing finished"
        else:
            calibration_phase = "Not started"
        self.calibration_result.setText(
            f"{calibration_phase}. See saved calibration results for each video."
        )
        self.preflight_button.setEnabled(not running)
        confirm_available = confirm_available and not running
        run_available = run_available and not running
        retry_available = retry_available and not running
        stop_available = running and not stopped
        self.confirm_button.setEnabled(confirm_available)
        self.run_button.setEnabled(run_available)
        self.retry_button.setEnabled(retry_available)
        self.stop_button.setEnabled(stop_available)
        if receipt is None:
            current = self.preflight_button
        elif confirm_available:
            current = self.confirm_button
        elif retry_available:
            current = self.retry_button
        elif run_available:
            current = self.run_button
        else:
            current = None
        for button in (
            self.preflight_button,
            self.confirm_button,
            self.run_button,
            self.retry_button,
        ):
            value = "secondary"
            if button.property("commandState") == value:
                continue
            button.setProperty("commandState", value)
            button.style().unpolish(button)
            button.style().polish(button)
        messages = {
            self.preflight_button: "Next step: check inputs.",
            self.confirm_button: "Next step: confirm the selected points.",
            self.run_button: "Next step: start analysis.",
            self.retry_button: "Next step: review errors, then retry failed points.",
        }
        self._guidance_action = current
        self._guidance_message = messages.get(current, "")
        self.sync_guidance()

    def sync_guidance(self):
        current = getattr(self, '_guidance_action', None)
        self.guidance.set_targets([current] if current else [], getattr(self, '_guidance_message', ''))

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Show:
            # Layout/reparenting can reveal the action after the initial state render.
            QtCore.QTimer.singleShot(0, self.sync_guidance)
        return super().eventFilter(watched, event)


__all__ = ["OfflineBatchSimulationPanel"]
