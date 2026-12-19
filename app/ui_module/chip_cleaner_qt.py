"""Device-free Diagnostics/Maintenance and Channel Cleaner Qt projections."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from runtime_module.camera_probe_workflow import (
    CameraProbeWorkflow,
    CameraSettingSnapshot,
    FakeCameraProbeAdapter,
)
from runtime_module.chip_cleaner_workflow import (
    ChipCleanerWorkflow,
    CleanerAdmission,
    CleanerCommandReceipt,
    CleanerHumanChecklist,
    CleanerPhysicalChannel,
)
from runtime_module.diagnostics_readonly_projection import (
    EvidenceIndex,
    EvidenceRecord,
    RuntimeHealthProjection,
    build_evidence_index,
    project_runtime_health,
)
from runtime_module.diagnostics_simulation_workflow import (
    DiagnosticsAdmission,
    DiagnosticsSimulationWorkflow,
)
from runtime_module.pump_tester_workflow import (
    DeterministicClock,
    PumpTesterWorkflow,
    SimulatedPumpController,
)
from ui_module.pump_tester_qt import PumpTesterSimulationWorkbench
from ui_module.desktop_ui_controls import (
    CollapsibleSection,
    DirectNumericInput,
    ResponsiveColumn,
    install_responsive_columns,
    physical_channel_identity_text,
)

TOOL_IDS = (
    "overview",
    "channel_cleaner",
    "pump_tester",
    "camera_probe",
    "runtime_health",
    "evidence_history",
)

TOOL_LABELS = {
    "overview": "Overview",
    "channel_cleaner": "Channel Cleaner",
    "pump_tester": "Pump Tester",
    "camera_probe": "Camera Probe",
    "runtime_health": "Runtime Health",
    "evidence_history": "Evidence & History",
}

TOOL_REASONS = {
    "overview": "Read-only device-free route summary",
    "channel_cleaner": "SIM contract available; real pump, camera and fluid remain unavailable",
    "pump_tester": "Injected SIM runner available; real pump/driver/COMPONENT is not bound",
    "camera_probe": (
        "Injected fake contract available; no registered real adapter, COMPONENT or camera is bound"
    ),
    "runtime_health": (
        "Read-only plain-data projection; entering the page starts no producer"
    ),
    "evidence_history": (
        "Read-only retained-evidence index; verifier execution is prohibited"
    ),
}

TOOL_GROUPS = (
    ("OVERVIEW", ("overview",)),
    ("MAINTENANCE", ("channel_cleaner",)),
    ("DIAGNOSTICS", ("pump_tester", "camera_probe", "pump_probe")),
    ("MONITORING", ("runtime_health", "evidence_history")),
)

TOOL_SUMMARIES = {
    "overview": "Device-free summary",
    "channel_cleaner": "Fluid checkpoint required",
    "pump_tester": "Injected simulator",
    "camera_probe": "Injected fake · real not bound",
    "runtime_health": "Read-only · no producer",
    "evidence_history": "Read-only · retained index",
}

TOOL_STATUSES = {
    "overview": "READ-ONLY",
    "channel_cleaner": "SIM",
    "pump_tester": "SIM",
    "camera_probe": "SIM",
    "runtime_health": "READ-ONLY",
    "evidence_history": "READ-ONLY",
}

TOOL_SYMBOLS = {
    "overview": "overview",
    "channel_cleaner": "channel_cleaner",
    "pump_tester": "pump_tester",
    "camera_probe": "camera_probe",
    "runtime_health": "runtime_health",
    "evidence_history": "evidence_history",
}

DEFAULT_EVIDENCE_RECORDS = (
)


DEFAULT_SIM_CLEANER_CHANNELS = tuple(
    CleanerPhysicalChannel(
        index,
        f"Injected SIM pump channel {index}",
        channel_id=f"sim-channel-{index}",
        controller_id="injected-sim-cleaner",
    )
    for index in range(4)
)


@dataclass
class SimulatedPhysicalCleanerPump:
    """Injected physical-index pump used only by the device-free preview."""

    physical_channels: tuple[CleanerPhysicalChannel, ...]

    def __post_init__(self) -> None:
        self.pressures = {
            channel.physical_index: 0.0 for channel in self.physical_channels
        }
        self.log: list[tuple[str, object]] = []

    def set_pressure(self, physical_channel: int, pressure_mbar: float) -> None:
        if physical_channel not in self.pressures:
            raise KeyError(f"unknown physical channel: {physical_channel}")
        self.pressures[physical_channel] = float(pressure_mbar)
        self.log.append(("set", (physical_channel, float(pressure_mbar))))

    def get_pressure(self, physical_channel: int) -> float:
        return self.pressures[physical_channel]

    def emergency_stop_all(self) -> None:
        for physical_channel in self.pressures:
            self.pressures[physical_channel] = 0.0
        self.log.append(("zero", None))

    def close(self) -> None:
        self.log.append(("close", None))


class AspectRatioObservation(QtWidgets.QLabel):
    """Reserve the same 4:3 observation geometry as the Run video surface."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setObjectName("videoSurface")
        self.setMinimumSize(480, 360)
        policy = QtWidgets.QSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(self.minimumHeight(), round(int(width) * 3 / 4))

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(640, 480)


class ChannelCleanerSimulationWorkbench(QtWidgets.QWidget):
    """Compact physical-channel cleaner over an injected pump contract."""

    stateChanged = QtCore.Signal()

    def __init__(
        self,
        workflow: ChipCleanerWorkflow,
        physical_channels: Iterable[CleanerPhysicalChannel] = DEFAULT_SIM_CLEANER_CHANNELS,
    ) -> None:
        super().__init__()
        self.workflow = workflow
        self.physical_channels = tuple(physical_channels)
        self._channel_checks: dict[int, QtWidgets.QCheckBox] = {}
        self._active_timed_channel: int | None = None
        self.setObjectName("workflowPage")
        self.setProperty("shellFormSurface", True)
        self._build()
        self._render(None)

    def _build(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        title = QtWidgets.QLabel("Channel Cleaner")
        title.setObjectName("productTitle")
        scope = QtWidgets.QLabel(
            "SIM CONTRACT · physical pump channels come only from supplied descriptors"
        )
        scope.setObjectName("pageLead")
        scope.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(scope)
        self.live_capability = QtWidgets.QLabel(
            (
                f"SIM FIXTURE · {len(self.physical_channels)} described channels\n"
                if self.physical_channels
                else ""
            )
            + "LIVE COMPONENT/ADAPTER · NOT BOUND · channel count and mapping UNKNOWN"
        )
        self.live_capability.setObjectName("statusWarning")
        self.live_capability.setWordWrap(True)
        outer.addWidget(self.live_capability)

        content = QtWidgets.QHBoxLayout()
        content.setSpacing(22)
        control_column = QtWidgets.QWidget()
        control_column.setMinimumWidth(360)
        control_column.setMaximumWidth(540)
        control_column_layout = QtWidgets.QVBoxLayout(control_column)
        control_column_layout.setContentsMargins(0, 0, 0, 0)
        control_column_layout.setSpacing(7)
        self.control_scroll = QtWidgets.QScrollArea()
        self.control_scroll.setObjectName("cleanerVariableScroll")
        self.control_scroll.setWidgetResizable(True)
        self.control_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.control_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        variable_host = QtWidgets.QWidget()
        variable_host.setObjectName("cleanerVariableContent")
        variable_layout = QtWidgets.QVBoxLayout(variable_host)
        variable_layout.setContentsMargins(0, 0, 8, 0)
        variable_layout.setSpacing(8)

        self.binding_section = CollapsibleSection("PUMP CHANNEL BINDING")
        channel_note = QtWidgets.QLabel(
            "Select the physical channels bound for this cleaning operation. "
            "No oil/water role is assigned here."
        )
        channel_note.setObjectName("secondaryText")
        channel_note.setWordWrap(True)
        self.binding_section.content_layout.addWidget(channel_note)
        for descriptor in self.physical_channels:
            compact, complete = physical_channel_identity_text(
                physical_index=descriptor.physical_index,
                display_name=descriptor.display_name,
                channel_id=descriptor.channel_id,
                controller_id=descriptor.controller_id,
            )
            checkbox = QtWidgets.QCheckBox(compact)
            checkbox.setToolTip(complete)
            checkbox.setAccessibleDescription(complete)
            checkbox.setProperty("physicalChannel", descriptor.physical_index)
            checkbox.toggled.connect(self._sync_control_channels)
            checkbox.toggled.connect(self._refresh_section_counts)
            self._channel_checks[descriptor.physical_index] = checkbox
            self.binding_section.content_layout.addWidget(checkbox)
        if not self.physical_channels:
            unavailable = QtWidgets.QLabel(
                "NOT BOUND · no adapter-reported physical channels were supplied"
            )
            unavailable.setObjectName("statusWarning")
            unavailable.setWordWrap(True)
            self.binding_section.content_layout.addWidget(unavailable)
        variable_layout.addWidget(self.binding_section)

        self.operation_section = CollapsibleSection("OPERATION")
        settings = QtWidgets.QFormLayout()
        settings.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        settings.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.channel = QtWidgets.QComboBox()
        self.channel.setEnabled(False)
        self.target = DirectNumericInput(unit="mbar")
        self.target.setRange(0.0, 100000.0)
        self.target.setDecimals(2)
        self.target.setSuffix(" mbar")
        self.fixed_time = QtWidgets.QCheckBox("Use fixed duration")
        self.duration = DirectNumericInput(unit="s")
        self.duration.setRange(0.0, 86400.0)
        self.duration.setDecimals(1)
        self.duration.setSuffix(" s")
        self.duration.setSpecialValueText("not set")
        self.duration.setEnabled(False)
        self.fixed_time.toggled.connect(self.duration.setEnabled)
        settings.addRow("Control channel", self.channel)
        settings.addRow("Target pressure", self.target)
        settings.addRow(self.fixed_time, self.duration)
        self.operation_section.content_layout.addLayout(settings)
        operation_tip = QtWidgets.QLabel(
            "Manual control · PRESSURIZE: apply a higher target. DEPRESSURIZE: "
            "apply a lower target or STOP / ZERO SELECTED. PULSE: enable fixed "
            "duration to return the selected channel to zero automatically. "
            "EMERGENCY: use the red click-only EMERGENCY ZERO control. No "
            "dynamic multi-channel shortcut is assigned."
        )
        operation_tip.setObjectName("secondaryText")
        operation_tip.setWordWrap(True)
        self.operation_section.content_layout.addWidget(operation_tip)
        variable_layout.addWidget(self.operation_section)

        self.confirmation_section = CollapsibleSection("HUMAN CONFIRMATION")
        self.run_ended = QtWidgets.QCheckBox("Run has ended")
        self.devices_released = QtWidgets.QCheckBox("Run devices have been released")
        self.confirmation_section.content_layout.addWidget(self.run_ended)
        self.confirmation_section.content_layout.addWidget(self.devices_released)
        self.human_checks: dict[str, QtWidgets.QCheckBox] = {}
        checklist = (
            ("reservoir", "Reservoir liquid replaced"),
            ("waste_tube_sample", "Waste, tubing and sample path checked"),
            ("mapping", "Selected pump channels and names confirmed"),
            ("safe_range", "Entered target and admitted range confirmed"),
            ("observer", "On-site observer ready"),
        )
        for key, label in checklist:
            checkbox = QtWidgets.QCheckBox(label)
            self.human_checks[key] = checkbox
            self.confirmation_section.content_layout.addWidget(checkbox)
        for checkbox in (self.run_ended, self.devices_released, *self.human_checks.values()):
            checkbox.toggled.connect(self._refresh_section_counts)
        variable_layout.addWidget(self.confirmation_section)
        variable_layout.addStretch(1)
        self.control_scroll.setWidget(variable_host)
        control_column_layout.addWidget(self.control_scroll, 1)

        self.start_button = QtWidgets.QPushButton("CONFIRM + START / APPLY TARGET")
        self.zero_button = QtWidgets.QPushButton("STOP / ZERO SELECTED")
        self.stop_button = QtWidgets.QPushButton("EMERGENCY ZERO")
        self.close_button = QtWidgets.QPushButton("SAFE CLOSE")
        self.stop_button.setProperty("semanticRole", "danger")
        self.start_button.setEnabled(bool(self.physical_channels))
        self.zero_button.setEnabled(bool(self.physical_channels))
        control_column_layout.addWidget(self.start_button)
        stop_row = QtWidgets.QHBoxLayout()
        stop_row.addWidget(self.zero_button)
        stop_row.addWidget(self.stop_button)
        stop_row.addWidget(self.close_button)
        control_column_layout.addLayout(stop_row)

        observation_host = QtWidgets.QWidget()
        observation_layout = QtWidgets.QVBoxLayout(observation_host)
        observation_layout.setContentsMargins(0, 0, 0, 0)
        observation_heading = QtWidgets.QLabel("LIVE CAMERA OBSERVATION · 4:3")
        observation_heading.setObjectName("sectionTitle")
        observation_layout.addWidget(observation_heading)
        self.camera_observation = AspectRatioObservation(
            "Camera observation NOT BOUND\n"
            "The 4:3 surface is reserved for the admitted live presentation source"
        )
        observation_layout.addWidget(self.camera_observation)
        self.state = QtWidgets.QLabel()
        self.state.setObjectName("pageLead")
        self.state.setWordWrap(True)
        observation_layout.addWidget(self.state)
        receipt_heading = QtWidgets.QLabel("COMMAND RECEIPTS")
        receipt_heading.setObjectName("sectionTitle")
        observation_layout.addWidget(receipt_heading)
        self.receipts = QtWidgets.QTableWidget(0, 5)
        self.receipts.setHorizontalHeaderLabels(
            ("#", "Action", "Pump channel", "State", "Detail")
        )
        self.receipt_columns = install_responsive_columns(
            self.receipts,
            (
                ResponsiveColumn("compact", maximum=70),
                ResponsiveColumn("content", maximum=190),
                ResponsiveColumn("content", minimum=130, maximum=210),
                ResponsiveColumn("content", maximum=170),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        self.receipts.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        observation_layout.addWidget(self.receipts, 1)

        content.addWidget(control_column)
        content.addWidget(observation_host, 1)
        outer.addLayout(content, 1)

        self.fixed_timer = QtCore.QTimer(self)
        self.fixed_timer.setSingleShot(True)
        self.fixed_timer.timeout.connect(self._finish_fixed_duration)
        self.start_button.clicked.connect(self._start)
        self.zero_button.clicked.connect(self._zero_selected)
        self.stop_button.clicked.connect(self._stop)
        self.close_button.clicked.connect(self._close)
        self._refresh_section_counts()

    @QtCore.Slot()
    def _refresh_section_counts(self) -> None:
        selected = sum(checkbox.isChecked() for checkbox in self._channel_checks.values())
        self.binding_section.set_summary(
            "PUMP CHANNEL BINDING",
            selected,
            1 if self._channel_checks else 0,
        )
        self.operation_section.set_summary(
            "OPERATION",
            int(self.channel.currentData() is not None),
            1,
        )
        confirmations = (self.run_ended, self.devices_released, *self.human_checks.values())
        self.confirmation_section.set_summary(
            "HUMAN CONFIRMATION",
            sum(checkbox.isChecked() for checkbox in confirmations),
            len(confirmations),
        )

    def _selected_channels(self) -> tuple[CleanerPhysicalChannel, ...]:
        selected = {
            index
            for index, checkbox in self._channel_checks.items()
            if checkbox.isChecked()
        }
        return tuple(
            channel
            for channel in self.physical_channels
            if channel.physical_index in selected
        )

    @QtCore.Slot()
    def _sync_control_channels(self) -> None:
        previous = self.channel.currentData()
        self.channel.clear()
        for descriptor in self._selected_channels():
            compact, complete = physical_channel_identity_text(
                physical_index=descriptor.physical_index,
                display_name=descriptor.display_name,
                channel_id=descriptor.channel_id,
                controller_id=descriptor.controller_id,
            )
            self.channel.addItem(
                compact,
                descriptor.physical_index,
            )
            self.channel.setItemData(
                self.channel.count() - 1,
                complete,
                QtCore.Qt.ItemDataRole.ToolTipRole,
            )
        previous_index = self.channel.findData(previous)
        if previous_index >= 0:
            self.channel.setCurrentIndex(previous_index)
        self.channel.setEnabled(self.channel.count() > 0)
        self._refresh_section_counts()

    @QtCore.Slot()
    def _start(self) -> None:
        selected = self._selected_channels()
        if not selected or self.channel.currentData() is None:
            self.state.setText("Select at least one adapter-reported physical channel")
            return
        latest: CleanerCommandReceipt | None = None
        if self.workflow.state.value == "created":
            latest = self.workflow.admit(
                CleanerAdmission(
                    acquisition_inactive=True,
                    physical_channels=selected,
                    pressure_ceiling_mbar=None,
                    admission_evidence_ref="device-free preview explicit start",
                    run_ended=self.run_ended.isChecked(),
                    devices_released=self.devices_released.isChecked(),
                    exclusive_lease_id="device-free preview lease",
                )
            )
            if not latest.accepted:
                self._render(latest)
                return
        if self.workflow.state.value == "waiting_for_fluid_change":
            latest = self.workflow.confirm_fluid_change(
                checklist=CleanerHumanChecklist(
                    reservoir_changed=self.human_checks["reservoir"].isChecked(),
                    waste_tube_sample_checked=self.human_checks[
                        "waste_tube_sample"
                    ].isChecked(),
                    physical_mapping_confirmed=self.human_checks[
                        "mapping"
                    ].isChecked(),
                    safe_range_confirmed=self.human_checks["safe_range"].isChecked(),
                    onsite_observer_ready=self.human_checks["observer"].isChecked(),
                    checkpoint_ref="Channel Cleaner visible human checklist",
                )
            )
            if not latest.accepted:
                self._render(latest)
                return
        duration = self.duration.value() if self.fixed_time.isChecked() else None
        if duration is not None and duration <= 0:
            self.state.setText("Enter a positive fixed duration or disable fixed time")
            return
        physical_channel = int(self.channel.currentData())
        latest = self.workflow.set_pressure(
            physical_channel,
            self.target.value(),
            duration_sec=duration,
        )
        if latest.accepted and duration is not None:
            self._active_timed_channel = physical_channel
            self.fixed_timer.start(round(duration * 1000))
        self._render(latest)

    @QtCore.Slot()
    def _finish_fixed_duration(self) -> None:
        physical_channel = self._active_timed_channel
        self._active_timed_channel = None
        if physical_channel is not None:
            self._render(self.workflow.set_pressure(physical_channel, 0.0))

    @QtCore.Slot()
    def _zero_selected(self) -> None:
        self.fixed_timer.stop()
        self._active_timed_channel = None
        physical_channel = self.channel.currentData()
        if physical_channel is None:
            self.state.setText("Select an admitted physical channel to stop")
            return
        self._render(self.workflow.set_pressure(int(physical_channel), 0.0))

    @QtCore.Slot()
    def _stop(self) -> None:
        self.fixed_timer.stop()
        self._active_timed_channel = None
        self._render(self.workflow.emergency_stop(reason="simulated frontend stop"))

    @QtCore.Slot()
    def _close(self) -> None:
        self.fixed_timer.stop()
        self._active_timed_channel = None
        self._render(self.workflow.close())

    def _render(self, latest: CleanerCommandReceipt | None) -> None:
        detail = latest.detail if latest is not None else "awaiting explicit start"
        self.state.setText(
            f"State: {self.workflow.state.value} · {detail} · "
            "contract_tested SIM only"
        )
        if latest is not None and not latest.accepted:
            if latest.action in {"admit", "confirm_fluid_change"}:
                self.confirmation_section.set_expanded(True)
                self.confirmation_section.toggle.setFocus()
            else:
                self.operation_section.set_expanded(True)
                self.operation_section.toggle.setFocus()
        self.receipts.setRowCount(len(self.workflow.receipts))
        for row_index, receipt in enumerate(self.workflow.receipts):
            values = (
                receipt.sequence,
                receipt.action,
                "—" if receipt.physical_channel is None else receipt.physical_channel,
                receipt.state.value,
                receipt.detail,
            )
            for column, value in enumerate(values):
                self.receipts.setItem(
                    row_index,
                    column,
                    QtWidgets.QTableWidgetItem(str(value)),
                )
        self.stateChanged.emit()

    def apply_snapshot(self, _snapshot: object) -> None:
        """Maintenance admission never derives authority from a run snapshot."""

        return


@dataclass(frozen=True)
class InstrumentToolEntry:
    tool_id: str
    label: str
    summary: str
    status: str
    symbol: str
    reason: str


class _InstrumentGlyph(QtWidgets.QWidget):
    """Paint one dependency-free instrument glyph from the inherited palette."""

    def __init__(self, symbol: str) -> None:
        super().__init__()
        self.symbol = symbol
        self.setObjectName("instrumentGlyph")
        self.setFixedSize(20, 20)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        color = self.palette().color(QtGui.QPalette.ColorRole.WindowText)
        pen = QtGui.QPen(color, 1.7)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        side = float(min(self.width(), self.height()))
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.scale(side / 24.0, side / 24.0)
        self._draw(painter)

    def _draw(self, painter: QtGui.QPainter) -> None:
        if self.symbol == "overview":
            for x, y in ((-8.0, -8.0), (1.0, -8.0), (-8.0, 1.0), (1.0, 1.0)):
                painter.drawRect(QtCore.QRectF(x, y, 7, 7))
            return
        if self.symbol == "channel_cleaner":
            tube = QtGui.QPainterPath()
            tube.moveTo(-9, -6)
            tube.lineTo(-3, -6)
            tube.cubicTo(2, -6, -1, 2, 4, 2)
            painter.drawPath(tube)
            drop = QtGui.QPainterPath()
            drop.moveTo(7, -2)
            drop.cubicTo(10, 2, 10, 5, 7, 7)
            drop.cubicTo(4, 5, 4, 2, 7, -2)
            painter.drawPath(drop)
            return
        if self.symbol == "pump_tester":
            painter.drawEllipse(QtCore.QRectF(-8, -8, 16, 16))
            painter.drawLine(QtCore.QPointF(0, 0), QtCore.QPointF(5, -4))
            painter.drawLine(QtCore.QPointF(-5, 5), QtCore.QPointF(5, 5))
            painter.drawPoint(QtCore.QPointF(0, 0))
            return
        if self.symbol == "camera_probe":
            painter.drawEllipse(QtCore.QRectF(-8, -8, 12, 12))
            painter.drawEllipse(QtCore.QRectF(-4.5, -4.5, 5, 5))
            painter.drawLine(QtCore.QPointF(3, 3), QtCore.QPointF(9, 9))
            painter.drawLine(QtCore.QPointF(6, 9), QtCore.QPointF(9, 9))
            return
        if self.symbol == "runtime_health":
            painter.drawPolyline(
                QtGui.QPolygonF(
                    (
                        QtCore.QPointF(-10, 1),
                        QtCore.QPointF(-6, 1),
                        QtCore.QPointF(-3, -5),
                        QtCore.QPointF(1, 7),
                        QtCore.QPointF(4, -2),
                        QtCore.QPointF(7, 1),
                        QtCore.QPointF(10, 1),
                    )
                )
            )
            return
        if self.symbol == "evidence_history":
            painter.drawRect(QtCore.QRectF(-8, -8, 11, 14))
            painter.drawLine(QtCore.QPointF(-5, -4), QtCore.QPointF(0, -4))
            painter.drawLine(QtCore.QPointF(-5, 0), QtCore.QPointF(-1, 0))
            painter.drawEllipse(QtCore.QRectF(0, 0, 9, 9))
            painter.drawLine(QtCore.QPointF(4.5, 4.5), QtCore.QPointF(4.5, 1.5))
            painter.drawLine(QtCore.QPointF(4.5, 4.5), QtCore.QPointF(7, 5.5))
            return
        painter.drawEllipse(QtCore.QRectF(-7, -7, 14, 14))


class InstrumentToolItem(QtWidgets.QFrame):
    activated = QtCore.Signal(str)

    def __init__(self, entry: InstrumentToolEntry) -> None:
        super().__init__()
        self.entry = entry
        self._original_summary = entry.summary
        self._original_status = entry.status
        self.setObjectName("instrumentToolItem")
        self.setProperty("selected", False)
        self.setProperty("fault", False)
        self.setMinimumHeight(52)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Minimum,
        )
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover)
        self.setToolTip(entry.reason)
        self.setAccessibleName(entry.label)
        self.setAccessibleDescription(f"{entry.status}. {entry.summary}. {entry.reason}")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(9, 4, 8, 4)
        layout.setSpacing(9)
        self.glyph = _InstrumentGlyph(entry.symbol)
        labels = QtWidgets.QVBoxLayout()
        labels.setContentsMargins(0, 0, 0, 0)
        labels.setSpacing(0)
        heading = QtWidgets.QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(6)
        self.name_label = QtWidgets.QLabel(entry.label)
        self.name_label.setObjectName("instrumentToolName")
        self.name_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        self.status_label = QtWidgets.QLabel(entry.status)
        self.status_label.setObjectName("instrumentToolStatus")
        self.status_label.setProperty("statusKey", entry.status.replace("-", "_"))
        self.status_label.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        self.status_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        heading.addWidget(self.name_label, 1)
        heading.addWidget(self.status_label)
        self.summary_label = QtWidgets.QLabel(entry.summary)
        self.summary_label.setObjectName("instrumentToolSummary")
        self.summary_label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.summary_label.setWordWrap(True)
        labels.addLayout(heading)
        labels.addWidget(self.summary_label)
        layout.addWidget(self.glyph)
        layout.addLayout(labels, 1)
        for child in self.findChildren(QtWidgets.QWidget):
            child.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def sizeHint(self) -> QtCore.QSize:
        base = super().sizeHint()
        name_width = self.name_label.fontMetrics().horizontalAdvance(
            self.name_label.text()
        )
        status_width = self.status_label.fontMetrics().horizontalAdvance(
            self.status_label.text()
        )
        required_width = 9 + self.glyph.sizeHint().width() + 9 + name_width + 6 + status_width + 12
        summary_height = self.summary_label.fontMetrics().height()
        required_height = max(52, 8 + self.name_label.fontMetrics().height() + summary_height)
        return QtCore.QSize(max(base.width(), required_width), max(base.height(), required_height))

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        ):
            self.updateGeometry()

    def set_selected(self, selected: bool) -> None:
        if bool(self.property("selected")) == selected:
            return
        self.setProperty("selected", selected)
        self._refresh_style(self)
        self._refresh_style(self.glyph)
        self._refresh_style(self.name_label)

    def apply_entry(self, entry: InstrumentToolEntry) -> None:
        self.entry = entry
        self._original_summary = entry.summary
        self._original_status = entry.status
        self.name_label.setText(entry.label)
        self._refresh_style(self.name_label)
        self.status_label.setText(entry.status)
        self.status_label.setProperty("statusKey", entry.status.replace("-", "_"))
        self.summary_label.setText(entry.summary)
        self.setToolTip(entry.reason)
        self.setAccessibleName(entry.label)
        self.setAccessibleDescription(f"{entry.status}. {entry.summary}. {entry.reason}")
        self._refresh_style(self)
        self._refresh_style(self.status_label)
        self._refresh_style(self.summary_label)

    def set_fault(self, active: bool, summary: str = "") -> None:
        self.setProperty("fault", active)
        self.summary_label.setText(summary.strip() if active and summary.strip() else self._original_summary)
        status = "FAULT" if active else self._original_status
        self.status_label.setText(status)
        self.status_label.setProperty("statusKey", status.replace("-", "_"))
        self.setAccessibleDescription(
            f"{status}. {self.summary_label.text()}. {self.entry.reason}"
        )
        self._refresh_style(self)
        self._refresh_style(self.status_label)

    @staticmethod
    def _refresh_style(widget: QtWidgets.QWidget) -> None:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() is QtCore.Qt.MouseButton.LeftButton:
            self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
            self.activated.emit(self.entry.tool_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Space):
            self.activated.emit(self.entry.tool_id)
            event.accept()
            return
        super().keyPressEvent(event)


class InstrumentToolTrack(QtWidgets.QFrame):
    currentToolChanged = QtCore.Signal(str)

    def __init__(self, entries: tuple[InstrumentToolEntry, ...], *, extra_groups: tuple[tuple[str, tuple[str, ...]], ...] = ()) -> None:
        super().__init__()
        self.setObjectName("instrumentToolTrack")
        self.setMinimumWidth(240)
        self.setMaximumWidth(340)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self._entries = {entry.tool_id: entry for entry in entries}
        self._groups = tuple(
            (name, tuple(tool for tool in ids if tool in self._entries))
            for name, ids in (*TOOL_GROUPS, *extra_groups)
            if any(tool in self._entries for tool in ids)
        )
        self.items: dict[str, InstrumentToolItem] = {}
        self.current_tool_id = ""
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(2)
        first_group = True
        for group, tool_ids in self._groups:
            if not first_group:
                layout.addSpacing(8)
            first_group = False
            heading = QtWidgets.QLabel(group)
            heading.setObjectName("instrumentToolGroup")
            heading.setContentsMargins(12, 0, 0, 0)
            layout.addWidget(heading)
            for tool_id in tool_ids:
                item = InstrumentToolItem(self._entries[tool_id])
                item.activated.connect(self.set_current_tool)
                self.items[tool_id] = item
                layout.addWidget(item)
        layout.addStretch(1)

    def sizeHint(self) -> QtCore.QSize:
        base = super().sizeHint()
        item_width = max(
            (item.sizeHint().width() for item in self.items.values()),
            default=240,
        )
        return QtCore.QSize(min(340, max(240, item_width)), base.height())

    @property
    def tool_ids(self) -> tuple[str, ...]:
        return tuple(tool_id for _group, ids in self._groups for tool_id in ids)

    @QtCore.Slot(str)
    def set_current_tool(self, tool_id: str) -> bool:
        if tool_id not in self.items:
            return False
        for candidate, item in self.items.items():
            item.set_selected(candidate == tool_id)
        changed = self.current_tool_id != tool_id
        self.current_tool_id = tool_id
        if changed:
            self.currentToolChanged.emit(tool_id)
        return True

    def set_tool_fault(self, tool_id: str, active: bool, summary: str = "") -> bool:
        item = self.items.get(tool_id)
        if item is None:
            return False
        item.set_fault(active, summary)
        return True

    def update_tool(
        self,
        tool_id: str,
        *,
        status: str | None = None,
        summary: str | None = None,
        reason: str | None = None,
    ) -> bool:
        current = self._entries.get(tool_id)
        item = self.items.get(tool_id)
        if current is None or item is None:
            return False
        updated = InstrumentToolEntry(
            tool_id=current.tool_id,
            label=current.label,
            summary=current.summary if summary is None else summary,
            status=current.status if status is None else status,
            symbol=current.symbol,
            reason=current.reason if reason is None else reason,
        )
        self._entries[tool_id] = updated
        item.apply_entry(updated)
        return True


class _UnavailableToolPage(QtWidgets.QWidget):
    def __init__(self, title: str, reason: str) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("productTitle")
        status = QtWidgets.QLabel("UNAVAILABLE IN THIS DEVICE-FREE SLICE")
        status.setObjectName("pageLead")
        detail = QtWidgets.QLabel(reason)
        detail.setWordWrap(True)
        boundary = QtWidgets.QLabel(
            "Selecting this tool performs no COMPONENT import, device discovery, "
            "construction or hardware action."
        )
        boundary.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(status)
        layout.addWidget(detail)
        layout.addWidget(boundary)
        layout.addStretch(1)


class CameraProbeFakeWorkbench(QtWidgets.QWidget):
    """Run one explicit fake transaction while preserving the real-device gate."""

    def __init__(self, workflow: CameraProbeWorkflow | None = None) -> None:
        super().__init__()
        self.workflow = workflow or CameraProbeWorkflow(FakeCameraProbeAdapter())
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("Camera Probe")
        heading.setObjectName("productTitle")
        status = QtWidgets.QLabel("NOT BOUND · INJECTED FAKE CONTRACT AVAILABLE")
        status.setObjectName("pageLead")
        detail = QtWidgets.QLabel(TOOL_REASONS["camera_probe"])
        detail.setWordWrap(True)
        boundary = QtWidgets.QLabel(
            "The button below invokes only the injected fake adapter. Real descriptor "
            "inspection and every device-changing probe remain blocked until a registered "
            "adapter, known COMPONENT semantics and separate live admission are supplied."
        )
        boundary.setWordWrap(True)
        self.fields = QtWidgets.QTableWidget(0, 3)
        self.fields.setHorizontalHeaderLabels(("Contract field", "State", "Evidence"))
        self.fields.verticalHeader().setVisible(False)
        self.field_columns = install_responsive_columns(
            self.fields,
            (
                ResponsiveColumn("content", minimum=120, maximum=210),
                ResponsiveColumn("compact", minimum=95, maximum=145),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        self.fields.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fields.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.run_fake = QtWidgets.QPushButton("Run injected fake transaction")
        self.run_fake.setObjectName("secondaryCommand")
        self.run_fake.clicked.connect(self._run_fake_transaction)
        self._set_rows(
            (
                ("Real adapter", "NOT BOUND", "No discovery or construction"),
                ("Vendor COMPONENT semantics", "UNKNOWN", "COMPONENT/native loading prohibited"),
                ("Fake descriptor", "PENDING", "No adapter call on page entry"),
                ("Original settings", "PENDING", "Snapshot occurs inside fake transaction"),
                ("Restore / close", "PENDING", "Checked on every fake terminal path"),
            )
        )
        layout.addWidget(heading)
        layout.addWidget(status)
        layout.addWidget(detail)
        layout.addWidget(boundary)
        layout.addWidget(self.run_fake)
        layout.addWidget(self.fields, 1)

    def _run_fake_transaction(self) -> None:
        requested = CameraSettingSnapshot((("fake.setting", "candidate"),))
        receipt = self.workflow.run(requested)
        descriptor = receipt.descriptor
        self._set_rows(
            (
                ("Real adapter", "NOT BOUND", "No discovery or construction"),
                ("Vendor COMPONENT semantics", "UNKNOWN", "COMPONENT/native loading prohibited"),
                (
                    "Fake descriptor",
                    "READ" if descriptor is not None else "FAILED",
                    descriptor.adapter_id if descriptor is not None else receipt.detail,
                ),
                (
                    "Original settings",
                    "SNAPSHOT" if receipt.original is not None else "FAILED",
                    str(receipt.original.values) if receipt.original is not None else receipt.detail,
                ),
                (
                    "Restore / close",
                    "PASS" if receipt.restored and receipt.closed else "FAULT",
                    f"restored={receipt.restored}; closed={receipt.closed}; {receipt.detail}",
                ),
            )
        )
        self.run_fake.setEnabled(False)

    def _set_rows(self, rows: tuple[tuple[str, str, str], ...]) -> None:
        self.fields.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.fields.setItem(row, column, QtWidgets.QTableWidgetItem(value))


class RuntimeHealthReadOnlyPage(QtWidgets.QWidget):
    """Render injected plain-data health without starting a live producer."""

    def __init__(self, status: object = None) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("System health")
        heading.setObjectName("productTitle")
        lead = QtWidgets.QLabel("View reported performance and device health.")
        lead.setObjectName("pageLead")
        self.source_state = QtWidgets.QLabel()
        self.source_state.setWordWrap(True)
        self.fault_summary = QtWidgets.QLabel("Fault status has not been reported.")
        self.fault_summary.setWordWrap(True)
        self.metrics = QtWidgets.QTableWidget(0, 4)
        self.metrics.setHorizontalHeaderLabels(
            ("Group", "Metric", "Retained value", "Availability")
        )
        self.metrics.verticalHeader().setVisible(False)
        self.metric_columns = install_responsive_columns(
            self.metrics,
            (
                ResponsiveColumn("compact", minimum=95, maximum=145),
                ResponsiveColumn("content", minimum=130, maximum=230),
                ResponsiveColumn("elastic", minimum=150, weight=2),
                ResponsiveColumn("content", minimum=120, maximum=190),
            ),
        )
        self.metrics.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.metrics.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.boundary = QtWidgets.QLabel()
        self.boundary.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(lead)
        layout.addWidget(self.source_state)
        layout.addWidget(self.fault_summary)
        layout.addWidget(self.metrics, 1)
        layout.addWidget(self.boundary)
        self.apply_projection(project_runtime_health(status))

    def apply_status(self, status: object) -> None:
        self.apply_projection(project_runtime_health(status))
        from collections.abc import Mapping
        import json
        payload = status if isinstance(status, Mapping) else {}
        runtime = payload.get('runtime_status', payload)
        runtime = runtime if isinstance(runtime, Mapping) else {}
        faults = payload.get('faults', runtime.get('faults'))
        if not isinstance(faults, (list, tuple)):
            self.fault_summary.setText('Fault status has not been reported.')
            self.fault_summary.setToolTip('')
        elif faults:
            self.fault_summary.setText('Reported faults: ' + '; '.join(
                f"{item.get('source', 'Unknown')}: {item.get('message') or item.get('code', 'Details unavailable')}"
                for item in faults if isinstance(item, Mapping)))
            self.fault_summary.setToolTip(json.dumps(faults, indent=2, default=str))
        else:
            self.fault_summary.setText('No faults in the latest report.')
            self.fault_summary.setToolTip('')

    def apply_projection(self, projection: RuntimeHealthProjection) -> None:
        self.source_state.setText(
            "No health report available." if projection.source_state == 'MISSING' else
            "Invalid health report received." if projection.source_state == 'MALFORMED' else
            "Partial health information; unreported values are unknown." if 'PARTIAL' in projection.source_state else
            "Latest reported health information"
        )
        if self.metrics.rowCount() != len(projection.rows):
            self.metrics.setRowCount(len(projection.rows))
        for row, item in enumerate(projection.rows):
            for column, value in enumerate(
                (item.group, item.metric, item.value, item.availability)
            ):
                cell = self.metrics.item(row, column)
                if cell is None:
                    self.metrics.setItem(row, column, QtWidgets.QTableWidgetItem(value))
                elif cell.text() != value:
                    cell.setText(value)
        self.boundary.setText("Details")
        self.boundary.setToolTip(" · ".join(projection.limitations))


class EvidenceHistoryReadOnlyPage(QtWidgets.QWidget):
    """Render an injected offline evidence index without executing references."""

    def __init__(self, evidence: EvidenceIndex) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("Evidence & History")
        heading.setObjectName("productTitle")
        lead = QtWidgets.QLabel("Saved diagnostic reports and their locations.")
        lead.setObjectName("pageLead")
        self.source_state = QtWidgets.QLabel()
        self.source_state.setWordWrap(True)
        self.records = QtWidgets.QTableWidget(0, 4)
        self.records.setHorizontalHeaderLabels(
            ("Evidence", "Level", "Source path", "Summary")
        )
        self.records.verticalHeader().setVisible(False)
        self.record_columns = install_responsive_columns(
            self.records,
            (
                ResponsiveColumn("content", minimum=130, maximum=220),
                ResponsiveColumn("compact", minimum=95, maximum=145),
                ResponsiveColumn("elastic", minimum=180, weight=2),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        self.records.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.records.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.boundary = QtWidgets.QLabel()
        self.boundary.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(lead)
        layout.addWidget(self.source_state)
        layout.addWidget(self.records, 1)
        layout.addWidget(self.boundary)
        self.apply_index(evidence)

    def apply_records(
        self,
        values: Iterable[object] | None,
    ) -> None:
        self.apply_index(build_evidence_index(values))

    def apply_index(self, evidence: EvidenceIndex) -> None:
        self.source_state.setText(
            f"{len(evidence.records)} saved reports" if evidence.records else "No diagnostic reports available. Open Review for acquisition run records."
        )
        self.records.setRowCount(len(evidence.records))
        for row, item in enumerate(evidence.records):
            values = (
                item.label,
                item.evidence_level,
                item.source_path,
                item.summary,
            )
            for column, value in enumerate(values):
                self.records.setItem(
                    row,
                    column,
                    QtWidgets.QTableWidgetItem(value),
                )
        self.boundary.setText("Report details")
        self.boundary.setToolTip(evidence.interpretation_boundary)


class _DiagnosticsOverviewPage(QtWidgets.QWidget):
    def __init__(
        self,
        workflow: ChipCleanerWorkflow,
        pump_tester: PumpTesterWorkflow,
    ) -> None:
        super().__init__()
        self.workflow = workflow
        self.pump_tester = pump_tester
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("Diagnostics / Maintenance")
        heading.setObjectName("productTitle")
        lead = QtWidgets.QLabel(
            "Advanced workbenches · route selection is device-free and side-effect free"
        )
        lead.setObjectName("pageLead")
        self.admission_summary = QtWidgets.QLabel()
        self.admission_summary.setWordWrap(True)
        self.tools = QtWidgets.QTableWidget(0, 4)
        self.tools.setHorizontalHeaderLabels(("Workbench", "Kind", "Status", "Reason"))
        self.tool_columns = install_responsive_columns(
            self.tools,
            (
                ResponsiveColumn("content", minimum=145, maximum=230),
                ResponsiveColumn("compact", minimum=100, maximum=150),
                ResponsiveColumn("content", minimum=120, maximum=190),
                ResponsiveColumn("detail", minimum=200, weight=3),
            ),
        )
        self.tools.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tools.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(heading)
        layout.addWidget(lead)
        layout.addWidget(self.admission_summary)
        layout.addWidget(self.tools, 1)
        self.refresh()

    def refresh(self) -> None:
        self.admission_summary.setText(
            "Run state: not bound · devices released: not bound · "
            "exclusive lease: not bound · entering this page acquires nothing\n"
            f"Channel Cleaner SIM state: {self.workflow.state.value} · "
            f"latest receipts: {len(self.workflow.receipts)}\n"
            f"Pump Tester SIM state: {self.pump_tester.state.value} · "
            f"latest receipts: {len(self.pump_tester.receipts)}"
        )
        rows = (
            ("Channel Cleaner", "Maintenance", "SIM available", TOOL_REASONS["channel_cleaner"]),
            ("Pump Tester", "Diagnostics", "SIM available", TOOL_REASONS["pump_tester"]),
            ("Camera Probe", "Diagnostics", "SIM / REAL NOT BOUND", TOOL_REASONS["camera_probe"]),
            ("Runtime Health", "Read-only", "READ-ONLY", TOOL_REASONS["runtime_health"]),
            ("Evidence & History", "Read-only", "READ-ONLY", TOOL_REASONS["evidence_history"]),
        )
        self.tools.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column, value in enumerate(values):
                self.tools.setItem(
                    row_index,
                    column,
                    QtWidgets.QTableWidgetItem(value),
                )


class DiagnosticsMaintenanceWorkbenchPage(QtWidgets.QWidget):
    """Tool shell with SIM actions and bounded read-only projections."""

    def __init__(
        self,
        workflow: ChipCleanerWorkflow,
        diagnostics: DiagnosticsSimulationWorkflow | None = None,
        pump_tester: PumpTesterWorkflow | None = None,
        cleaner_channels: Iterable[
            CleanerPhysicalChannel
        ] = DEFAULT_SIM_CLEANER_CHANNELS,
        runtime_status: object = None,
        evidence_records: Iterable[object] | None = DEFAULT_EVIDENCE_RECORDS,
    ) -> None:
        super().__init__()
        self.workflow = workflow
        self.diagnostics = diagnostics or DiagnosticsSimulationWorkflow()
        self.pump_tester = pump_tester or PumpTesterWorkflow(
            SimulatedPumpController(),
            DeterministicClock(),
        )
        self.setObjectName("workflowPage")
        self.setProperty("diagnosticsMaintenance", True)
        self.setProperty("shellFormSurface", True)
        self.setMinimumSize(0, 0)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Ignored,
        )
        entries = tuple(
            InstrumentToolEntry(
                tool_id=tool_id,
                label=TOOL_LABELS[tool_id],
                summary=TOOL_SUMMARIES[tool_id],
                status=TOOL_STATUSES[tool_id],
                symbol=TOOL_SYMBOLS[tool_id],
                reason=TOOL_REASONS[tool_id],
            )
            for tool_id in TOOL_IDS
        )
        self.tool_selector = InstrumentToolTrack(entries)
        self.tool_stack = QtWidgets.QStackedWidget()
        self.tool_stack.setObjectName("diagnosticsToolStack")
        self.tool_stack.setMinimumSize(0, 0)
        self.tool_stack.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Ignored,
        )
        self.overview_page = _DiagnosticsOverviewPage(workflow, self.pump_tester)
        self.channel_cleaner_page = ChannelCleanerSimulationWorkbench(
            workflow,
            cleaner_channels,
        )
        self.pump_tester_page = PumpTesterSimulationWorkbench(self.pump_tester)
        self.camera_probe_page = CameraProbeFakeWorkbench()
        self.runtime_health_page = RuntimeHealthReadOnlyPage(runtime_status)
        self.evidence_history_page = EvidenceHistoryReadOnlyPage(
            build_evidence_index(evidence_records)
        )
        pages: dict[str, QtWidgets.QWidget] = {
            "overview": self.overview_page,
            "channel_cleaner": self.channel_cleaner_page,
            "pump_tester": self.pump_tester_page,
            "camera_probe": self.camera_probe_page,
            "runtime_health": self.runtime_health_page,
            "evidence_history": self.evidence_history_page,
        }
        for tool_id in TOOL_IDS:
            page = pages.get(tool_id) or _UnavailableToolPage(
                TOOL_LABELS[tool_id], TOOL_REASONS[tool_id]
            )
            pages[tool_id] = page
            page.setMinimumSize(0, 0)
            page.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Ignored,
            )
            self.tool_stack.addWidget(page)
        self.page_by_tool = pages
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(22)
        layout.addWidget(self.tool_selector)
        layout.addWidget(self.tool_stack, 1)
        self.tool_selector.currentToolChanged.connect(self._select_tool)
        self.channel_cleaner_page.stateChanged.connect(self.overview_page.refresh)
        self.pump_tester_page.stateChanged.connect(self.overview_page.refresh)
        self.tool_selector.set_current_tool("overview")

    @property
    def tool_ids(self) -> tuple[str, ...]:
        return TOOL_IDS

    def tool_reason(self, tool_id: str) -> str:
        return TOOL_REASONS[tool_id]

    def set_current_tool(self, tool_id: str) -> bool:
        return self.tool_selector.set_current_tool(tool_id)

    def apply_runtime_health_status(self, status: object) -> None:
        """Apply already supplied plain data without polling or device access."""

        self.runtime_health_page.apply_status(status)

    def apply_command_outcomes(self, _outcomes: object) -> None:
        return

    def apply_evidence_records(
        self,
        values: Iterable[object] | None,
    ) -> None:
        """Replace the in-memory retained-reference index without execution."""

        self.evidence_history_page.apply_records(values)

    @QtCore.Slot(str)
    def _select_tool(self, tool_id: str) -> None:
        page = self.page_by_tool.get(tool_id)
        if page is not None:
            self.tool_stack.setCurrentWidget(page)
            self.overview_page.refresh()

    def set_tool_fault(self, tool_id: str, active: bool, summary: str = "") -> bool:
        """Project an externally supplied fault without changing tool authority."""

        return self.tool_selector.set_tool_fault(tool_id, active, summary)

    def install_camera_probe(
        self,
        page: QtWidgets.QWidget,
        *,
        status: str = "BOUND",
        summary: str = "COMPONENT parameter catalog",
        reason: str = "COMPONENT parameter catalog from the admitted camera adapter",
    ) -> None:
        old = self.page_by_tool.get("camera_probe")
        if old is page:
            self.tool_selector.update_tool(
                "camera_probe", status=status, summary=summary, reason=reason
            )
            return
        index = self.tool_stack.indexOf(old) if old is not None else -1
        if old is not None:
            self.tool_stack.removeWidget(old)
            old.setParent(None)
        page.setMinimumSize(0, 0)
        page.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Ignored,
        )
        self.camera_probe_page = page
        self.page_by_tool["camera_probe"] = page
        if index >= 0:
            self.tool_stack.insertWidget(index, page)
        else:
            self.tool_stack.addWidget(page)
        self.tool_selector.update_tool(
            "camera_probe", status=status, summary=summary, reason=reason
        )

    def apply_snapshot(self, _snapshot: object) -> None:
        """Route projection never converts a live snapshot into admission."""

        return


def build_device_free_diagnostics_workbench() -> DiagnosticsMaintenanceWorkbenchPage:
    """Build the bounded production-shell projection with injected SIMs only."""

    cleaner_sim_pump = SimulatedPhysicalCleanerPump(
        DEFAULT_SIM_CLEANER_CHANNELS
    )
    tester_sim_pump = SimulatedPumpController()
    page = DiagnosticsMaintenanceWorkbenchPage(
        ChipCleanerWorkflow(cleaner_sim_pump),
        DiagnosticsSimulationWorkflow(),
        PumpTesterWorkflow(tester_sim_pump, DeterministicClock()),
        DEFAULT_SIM_CLEANER_CHANNELS,
    )
    page.setProperty("migrationBoundary", "device-free-controlled")
    page.setProperty("realHardwareBound", False)
    return page


class MaintenanceDiagnosticsSimulationPanel(QtWidgets.QWidget):
    """Retained Batch-E compatibility surface over cleaner and diagnostics SIMs."""

    def __init__(
        self,
        workflow: ChipCleanerWorkflow,
        diagnostics: DiagnosticsSimulationWorkflow | None = None,
    ) -> None:
        super().__init__()
        self.workflow = workflow
        self.diagnostics = diagnostics or DiagnosticsSimulationWorkflow()
        self.setObjectName("workflowPage")
        self.setWindowTitle("Maintenance / Diagnostics — retained SIM acceptance")
        self.setProperty("shellFormSurface", True)
        self.diagnostics_lease = QtWidgets.QLineEdit()
        self.diagnostics_evidence = QtWidgets.QLineEdit()
        self.diagnostics_adapter = QtWidgets.QLineEdit()
        self.diagnostics_samples = QtWidgets.QLineEdit("0,0,0")
        self.diagnostics_admit = QtWidgets.QPushButton("Admit diagnostics SIM")
        self.diagnostics_camera = QtWidgets.QPushButton(
            "Record camera descriptor SIM"
        )
        self.diagnostics_pressure = QtWidgets.QPushButton(
            "Record pressure samples SIM"
        )
        self.diagnostics_stop = QtWidgets.QPushButton("Stop diagnostics SIM")
        self.diagnostics_close = QtWidgets.QPushButton("Close diagnostics SIM")
        self.diagnostics_state = QtWidgets.QLabel()
        layout = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        self.cleaner_page = ChannelCleanerSimulationWorkbench(workflow)
        self.tabs.addTab(self.cleaner_page, "Channel Cleaner")
        self.tabs.addTab(self._build_diagnostics_page(), "Legacy diagnostics SIM")
        layout.addWidget(self.tabs)
        self.run_ended = self.cleaner_page.run_ended
        self.devices_released = self.cleaner_page.devices_released
        self.human_checks = self.cleaner_page.human_checks
        self.channel = self.cleaner_page.channel
        self.target = self.cleaner_page.target
        self.fixed_time = self.cleaner_page.fixed_time
        self.duration = self.cleaner_page.duration
        self.channel_checks = self.cleaner_page._channel_checks
        self.start_button = self.cleaner_page.start_button
        self.zero_button = self.cleaner_page.zero_button
        self.stop_button = self.cleaner_page.stop_button
        self.close_button = self.cleaner_page.close_button
        self.state = self.cleaner_page.state
        self.receipts = self.cleaner_page.receipts
        self._render_diagnostics()

    def _build_diagnostics_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(page)
        actions = QtWidgets.QHBoxLayout()
        for button in (
            self.diagnostics_admit,
            self.diagnostics_camera,
            self.diagnostics_pressure,
            self.diagnostics_stop,
            self.diagnostics_close,
        ):
            actions.addWidget(button)
        form.addRow("Exclusive lease", self.diagnostics_lease)
        form.addRow("Admission evidence", self.diagnostics_evidence)
        form.addRow("Simulated camera adapter", self.diagnostics_adapter)
        form.addRow("Simulated pressure samples", self.diagnostics_samples)
        form.addRow(actions)
        form.addRow("State", self.diagnostics_state)
        self.diagnostics_admit.clicked.connect(self._admit_diagnostics)
        self.diagnostics_camera.clicked.connect(self._record_camera_diagnostics)
        self.diagnostics_pressure.clicked.connect(self._record_pressure_diagnostics)
        self.diagnostics_stop.clicked.connect(self._stop_diagnostics)
        self.diagnostics_close.clicked.connect(self._close_diagnostics)
        return page

    @QtCore.Slot()
    def _admit_diagnostics(self) -> None:
        self.diagnostics.admit(
            DiagnosticsAdmission(
                acquisition_inactive=True,
                devices_released=self.devices_released.isChecked(),
                exclusive_lease_id=self.diagnostics_lease.text(),
                evidence_ref=self.diagnostics_evidence.text(),
            )
        )
        self._render_diagnostics()

    @QtCore.Slot()
    def _record_camera_diagnostics(self) -> None:
        self.diagnostics.record_camera_probe(self.diagnostics_adapter.text())
        self._render_diagnostics()

    @QtCore.Slot()
    def _record_pressure_diagnostics(self) -> None:
        try:
            samples = tuple(
                float(value.strip())
                for value in self.diagnostics_samples.text().split(",")
                if value.strip()
            )
        except ValueError:
            samples = ()
        self.diagnostics.record_pressure_samples("sim-channel", samples)
        self._render_diagnostics()

    @QtCore.Slot()
    def _stop_diagnostics(self) -> None:
        self.diagnostics.stop("simulated frontend stop")
        self._render_diagnostics()

    @QtCore.Slot()
    def _close_diagnostics(self) -> None:
        self.diagnostics.close()
        self._render_diagnostics()

    def _render_diagnostics(self) -> None:
        accepted = sum(receipt.accepted for receipt in self.diagnostics.receipts)
        self.diagnostics_state.setText(
            f"{self.diagnostics.state.value} · receipts={len(self.diagnostics.receipts)} "
            f"· accepted={accepted} · no stability conclusion"
        )

    def apply_snapshot(self, _snapshot: object) -> None:
        return


__all__ = [
    "DEFAULT_EVIDENCE_RECORDS",
    "TOOL_GROUPS",
    "TOOL_IDS",
    "TOOL_LABELS",
    "TOOL_REASONS",
    "TOOL_STATUSES",
    "TOOL_SUMMARIES",
    "TOOL_SYMBOLS",
    "CameraProbeFakeWorkbench",
    "ChannelCleanerSimulationWorkbench",
    "DiagnosticsMaintenanceWorkbenchPage",
    "EvidenceHistoryReadOnlyPage",
    "InstrumentToolEntry",
    "InstrumentToolItem",
    "InstrumentToolTrack",
    "MaintenanceDiagnosticsSimulationPanel",
    "RuntimeHealthReadOnlyPage",
    "build_device_free_diagnostics_workbench",
]
