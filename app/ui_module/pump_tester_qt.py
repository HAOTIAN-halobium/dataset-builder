"""Device-free Qt projection for the typed Pump Tester workflow."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from application_module.engineering_pressure_check import (
    ENGINEERING_PRESSURE_COMMAND_SOURCE,
    EngineeringPressureCheckSession,
    EngineeringPressureProvider,
)
from runtime_module.pump_tester_workflow import (
    PumpTestArtifacts,
    PumpTesterState,
    PumpTesterWorkflow,
    PumpTestProfile,
    PumpTestProgress,
    PumpTestReceipt,
    PumpTestSample,
    PumpTestSummary,
    SimulatedPumpController,
)
from ui_module.desktop_ui_controls import (
    AtomicTextField,
    CollapsibleSection,
    DirectNumericInput,
    FiniteIntCombo,
    ResponsiveColumn,
    ResponsiveFormController,
    install_responsive_columns,
    physical_channel_identity_text,
)

LEGACY_PRESSURE_STEPS = (20.0, 40.0, 60.0, 80.0, 100.0, 120.0)
LEGACY_STEP_DURATION_SEC = 300.0
LEGACY_SAMPLING_RATE_HZ = 10.0
SIM_PUMP_CONTROLLER_ID = "injected-deterministic-sim-pump"


def _apply_sim_channel_identity(combo: FiniteIntCombo) -> None:
    """Label the explicit SIM selector without inventing live descriptors."""

    for index in range(combo.count()):
        physical_index = int(combo.itemData(index))
        described = physical_index in {0, 1}
        compact, complete = physical_channel_identity_text(
            physical_index=physical_index,
            display_name=(
                f"Injected SIM pump channel {physical_index}" if described else ""
            ),
            channel_id=(f"sim-pump-channel-{physical_index}" if described else ""),
            controller_id=SIM_PUMP_CONTROLLER_ID if described else "",
        )
        combo.setItemText(index, compact)
        combo.setItemData(index, complete, QtCore.Qt.ItemDataRole.ToolTipRole)


class _VerticalRailLabel(QtWidgets.QWidget):
    """Paint one compact, theme-aware vertical panel title."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text
        self.setAccessibleName(text)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )

    def sizeHint(self) -> QtCore.QSize:
        metrics = self.fontMetrics()
        return QtCore.QSize(metrics.height() + 12, metrics.horizontalAdvance(self._text) + 24)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.Text))
        painter.translate(0, self.height())
        painter.rotate(-90)
        painter.drawText(
            QtCore.QRect(0, 0, self.height(), self.width()),
            QtCore.Qt.AlignmentFlag.AlignCenter,
            self._text,
        )


class PumpTesterSimulationWorkbench(QtWidgets.QWidget):
    """Render one injected SIM runner without discovering or constructing hardware."""

    stateChanged = QtCore.Signal()

    def __init__(self, workflow: PumpTesterWorkflow) -> None:
        super().__init__()
        self.workflow = workflow
        self.setObjectName("workflowPage")
        self._build()
        self._render(None)

    def _build(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.title_label = QtWidgets.QLabel("Pump Tester")
        self.title_label.setObjectName("productTitle")
        self.scope_label = QtWidgets.QLabel(
            "INJECTED SIM PUMP · legacy values are compatibility defaults, not "
            "scientific or safety standards"
        )
        self.scope_label.setObjectName("pageLead")
        self.scope_label.setWordWrap(True)
        outer.addWidget(self.title_label)
        outer.addWidget(self.scope_label)

        self.command_shelf = QtWidgets.QFrame()
        self.command_shelf.setObjectName("pumpCommandShelf")
        command_layout = QtWidgets.QGridLayout(self.command_shelf)
        command_layout.setContentsMargins(0, 6, 0, 8)
        command_layout.setHorizontalSpacing(8)
        command_layout.setVerticalSpacing(6)
        self.state = QtWidgets.QLabel()
        self.state.setObjectName("pageLead")
        self.state.setWordWrap(True)
        command_layout.addWidget(self.state, 0, 0, 1, 5)
        self.preflight_button = QtWidgets.QPushButton("1  Build SIM preflight")
        self.confirm_button = QtWidgets.QPushButton("2  Confirm profile")
        self.run_button = QtWidgets.QPushButton("3  Run compressed SIM")
        self.close_button = QtWidgets.QPushButton("Safe close")
        self.stop_button = QtWidgets.QPushButton("Emergency zero")
        self.stop_button.setProperty("semanticRole", "danger")
        self.close_button.setObjectName("secondaryCommand")
        command_layout.addWidget(self.preflight_button, 1, 0)
        command_layout.addWidget(self.confirm_button, 1, 1)
        command_layout.addWidget(self.run_button, 1, 2)
        command_layout.setColumnStretch(2, 1)
        command_layout.addWidget(self.close_button, 1, 3)
        command_layout.addWidget(self.stop_button, 1, 4)
        outer.addWidget(self.command_shelf)

        content = QtWidgets.QHBoxLayout()
        content.setSpacing(22)
        self.profile_panel = QtWidgets.QWidget()
        self.profile_panel.setObjectName("pumpProfilePanel")
        self.profile_panel.setProperty("profileExpanded", True)
        profile_panel_layout = QtWidgets.QHBoxLayout(self.profile_panel)
        profile_panel_layout.setContentsMargins(0, 0, 0, 0)
        profile_panel_layout.setSpacing(6)
        self.profile_body = QtWidgets.QWidget()
        self.profile_body.setObjectName("pumpProfileBody")
        profile_body_layout = QtWidgets.QVBoxLayout(self.profile_body)
        profile_body_layout.setContentsMargins(0, 0, 0, 0)
        profile_body_layout.setSpacing(8)

        self.profile_scroll = QtWidgets.QScrollArea()
        self.profile_scroll.setObjectName("pumpProfileScroll")
        self.profile_scroll.setWidgetResizable(True)
        self.profile_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.profile_scroll.setSizeAdjustPolicy(
            QtWidgets.QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored
        )
        self.profile_scroll.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self.profile_scroll.setMinimumHeight(0)
        self.profile_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.profile_scroll.setMinimumWidth(500)
        self.profile_scroll.setMaximumWidth(720)
        profile_host = QtWidgets.QWidget()
        profile_host.setObjectName("pumpProfileContent")
        profile_host.setMinimumWidth(0)
        profile_host.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        profile_layout = QtWidgets.QVBoxLayout(profile_host)
        profile_layout.setContentsMargins(0, 0, 8, 0)
        profile_heading = QtWidgets.QLabel("PROFILE AND EXPLICIT CONFIRMATION")
        profile_heading.setObjectName("sectionTitle")
        profile_layout.addWidget(profile_heading)
        self.pump_source = QtWidgets.QComboBox()
        self.pump_source.addItem("Injected deterministic SIM pump")
        self.pump_source.setToolTip("Injected deterministic SIM pump")
        self.pump_source.setAccessibleName("Pump binding")
        self.pump_source.setAccessibleDescription("Injected deterministic SIM pump")
        self.pump_source.setEnabled(False)
        self.hardware_status = QtWidgets.QLabel("NOT BOUND")
        self.hardware_status.setObjectName("statusWarning")
        self.hardware_status.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.hardware_reason = AtomicTextField(
            "Real pump unavailable: no admitted controller/driver/COMPONENT is bound",
            read_only=True,
            accessible_name="Hardware availability reason",
        )
        self.hardware_reason.setCursorPosition(0)
        hardware_host = QtWidgets.QWidget()
        hardware_layout = QtWidgets.QHBoxLayout(hardware_host)
        hardware_layout.setContentsMargins(0, 0, 0, 0)
        hardware_layout.setSpacing(8)
        hardware_layout.addWidget(self.hardware_status)
        hardware_layout.addWidget(self.hardware_reason, 1)
        self.output_dir = AtomicTextField(accessible_name="Output directory")
        self.output_dir.setPlaceholderText("required engineering output directory")
        self.oil_channel = FiniteIntCombo((0, 1))
        self.water_channel = FiniteIntCombo((0, 1))
        self.oil_channel.setRange(0, 255)
        self.water_channel.setRange(0, 255)
        _apply_sim_channel_identity(self.oil_channel)
        _apply_sim_channel_identity(self.water_channel)
        self.water_channel.setValue(1)
        self.ceiling = DirectNumericInput(unit="mbar")
        self.ceiling.setRange(0.0, 100000.0)
        self.ceiling.setSuffix(" mbar")
        self.targets = AtomicTextField(
            ", ".join(f"{value:g}" for value in LEGACY_PRESSURE_STEPS),
            accessible_name="Ordered targets",
        )
        self.duration = DirectNumericInput(unit="s/step")
        self.duration.setRange(0.001, 86400.0)
        self.duration.setDecimals(3)
        self.duration.setValue(LEGACY_STEP_DURATION_SEC)
        self.duration.setSuffix(" s/step")
        self.sampling_rate = DirectNumericInput(unit="Hz")
        self.sampling_rate.setRange(0.001, 10000.0)
        self.sampling_rate.setDecimals(3)
        self.sampling_rate.setValue(LEGACY_SAMPLING_RATE_HZ)
        self.sampling_rate.setSuffix(" Hz")
        self.admission_ref = AtomicTextField(accessible_name="Admission evidence")
        self.admission_ref.setPlaceholderText("external admission evidence reference")
        self.exclusive_lease = AtomicTextField(accessible_name="Exclusive lease")
        self.exclusive_lease.setPlaceholderText("injected SIM exclusive lease reference")
        self.confirmation_ref = AtomicTextField(accessible_name="Confirmation evidence")
        self.confirmation_ref.setPlaceholderText("explicit profile confirmation reference")
        self.run_ended = QtWidgets.QCheckBox("Run ended")
        self.devices_released = QtWidgets.QCheckBox("Devices released")
        self.safe_range = QtWidgets.QCheckBox("Mapping and safe range confirmed")
        self.operator_present = QtWidgets.QCheckBox("Operator present for stop")
        self.profile_confirmed = QtWidgets.QCheckBox(
            "Profile, output and targets; duration and sampling explicitly confirmed"
        )
        self.profile_confirmed.setToolTip(
            "Profile, output, targets, duration and sampling explicitly confirmed"
        )
        self.profile_sections: dict[str, CollapsibleSection] = {}
        self.profile_forms: dict[str, QtWidgets.QFormLayout] = {}
        self.profile_form_controllers: list[ResponsiveFormController] = []

        def add_form_section(
            key: str,
            title_text: str,
            rows: tuple[tuple[str, QtWidgets.QWidget], ...],
            *,
            expanded: bool = True,
        ) -> QtWidgets.QFormLayout:
            section = CollapsibleSection(title_text, expanded=expanded)
            section.setObjectName("pumpProfileSection")
            section.setMinimumWidth(0)
            section.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Preferred,
            )
            section.content.setMinimumWidth(0)
            section.content.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Preferred,
            )
            section_form = QtWidgets.QFormLayout()
            section_form.setFieldGrowthPolicy(
                QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
            )
            section_form.setRowWrapPolicy(
                QtWidgets.QFormLayout.RowWrapPolicy.DontWrapRows
            )
            section_form.setFormAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop
            )
            section_form.setLabelAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter
            )
            section_form.setVerticalSpacing(8)
            for label, field in rows:
                section_form.addRow(label, field)
            section.content_layout.addLayout(section_form)
            profile_layout.addWidget(section)
            self.profile_sections[key] = section
            self.profile_forms[key] = section_form
            self.profile_form_controllers.append(
                ResponsiveFormController(
                    section.content,
                    section_form,
                    minimum_field_characters=18,
                )
            )
            return section_form

        self.binding_form = add_form_section(
            "binding",
            "BINDING & AVAILABILITY",
            (
                ("Pump binding", self.pump_source),
                ("Hardware availability", hardware_host),
                ("Oil role → pump physical channel", self.oil_channel),
                ("Water role → pump physical channel", self.water_channel),
            ),
        )
        self.profile_form = add_form_section(
            "profile",
            "TEST PROFILE",
            (
                ("Output directory", self.output_dir),
                ("Admitted pressure ceiling", self.ceiling),
                ("Ordered targets (mbar)", self.targets),
                ("Step duration", self.duration),
                ("Sampling frequency", self.sampling_rate),
            ),
        )
        self.evidence_form = add_form_section(
            "evidence",
            "EVIDENCE",
            (
                ("Admission evidence", self.admission_ref),
                ("Exclusive lease", self.exclusive_lease),
                ("Confirmation evidence", self.confirmation_ref),
            ),
            expanded=False,
        )
        confirmation_section = CollapsibleSection("HUMAN CONFIRMATION", expanded=True)
        confirmation_section.setObjectName("pumpProfileSection")
        confirmation_section.setMinimumWidth(0)
        confirmation_section.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        confirmation_section.content.setMinimumWidth(0)
        confirmation_section.content.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        for checkbox in (
            self.run_ended,
            self.devices_released,
            self.safe_range,
            self.operator_present,
            self.profile_confirmed,
        ):
            confirmation_section.content_layout.addWidget(checkbox)
        profile_layout.addWidget(confirmation_section)
        self.profile_sections["confirmation"] = confirmation_section
        self.profile_form_controller = self.profile_form_controllers[1]
        profile_layout.addStretch(1)
        self.profile_scroll.setWidget(profile_host)
        profile_body_layout.addWidget(self.profile_scroll, 1)
        # Compatibility alias for older bounded verifiers; commands now live in
        # the fixed shelf outside the collapsible/scrolling profile surface.
        self.profile_actions = self.command_shelf

        self.profile_rail = QtWidgets.QWidget()
        self.profile_rail.setObjectName("pumpProfileRail")
        rail_layout = QtWidgets.QVBoxLayout(self.profile_rail)
        rail_layout.setContentsMargins(2, 0, 2, 0)
        rail_layout.setSpacing(4)
        self.profile_toggle = QtWidgets.QToolButton()
        self.profile_toggle.setObjectName("sectionDisclosure")
        self.profile_toggle.setArrowType(QtCore.Qt.ArrowType.LeftArrow)
        self.profile_toggle.setToolTip("Collapse preflight and confirmation panel")
        self.profile_toggle.setAccessibleName("Collapse Pump Tester preflight panel")
        self.profile_toggle.setFixedSize(32, 32)
        self.profile_rail_label = _VerticalRailLabel("PREFLIGHT")
        self.profile_rail_label.setObjectName("sectionTitle")
        rail_layout.addWidget(self.profile_toggle, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        rail_layout.addWidget(self.profile_rail_label, 1)
        profile_panel_layout.addWidget(self.profile_body, 1)
        profile_panel_layout.addWidget(self.profile_rail)

        self.result_host = QtWidgets.QWidget()
        self.result_host.setObjectName("pumpResultSurface")
        result_layout = QtWidgets.QVBoxLayout(self.result_host)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_heading = QtWidgets.QLabel("PROGRESS, READBACK AND RECEIPTS")
        result_heading.setObjectName("sectionTitle")
        self.progress = QtWidgets.QLabel("No engineering samples recorded")
        self.progress.setWordWrap(True)
        self.readback = QtWidgets.QLabel("Target/readback: unavailable")
        self.readback.setWordWrap(True)
        self.artifacts = QtWidgets.QLabel("Raw/summary artifacts: unavailable")
        self.artifacts.setWordWrap(True)
        result_layout.addWidget(result_heading)
        result_layout.addWidget(self.progress)
        result_layout.addWidget(self.readback)
        result_layout.addWidget(self.artifacts)
        summary_heading = QtWidgets.QLabel("DESCRIPTIVE SAMPLE SUMMARY · NO VERDICT")
        summary_heading.setObjectName("sectionTitle")
        result_layout.addWidget(summary_heading)
        self.summaries = QtWidgets.QTableWidget(0, 6)
        self.summaries.setHorizontalHeaderLabels(
            ("Target", "Samples", "Oil mean/std", "Oil min/max", "Water mean/std", "Water min/max")
        )
        self.summary_columns = install_responsive_columns(
            self.summaries,
            (
                ResponsiveColumn("compact", maximum=110),
                ResponsiveColumn("compact", maximum=110),
                ResponsiveColumn("content", minimum=130, maximum=220),
                ResponsiveColumn("content", minimum=130, maximum=220),
                ResponsiveColumn("content", minimum=145, maximum=230),
                ResponsiveColumn("elastic", minimum=145, weight=2),
            ),
        )
        self.summaries.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        result_layout.addWidget(self.summaries)
        receipt_heading = QtWidgets.QLabel("ORDERED RECEIPTS")
        receipt_heading.setObjectName("sectionTitle")
        result_layout.addWidget(receipt_heading)
        self.receipts = QtWidgets.QTableWidget(0, 5)
        self.receipts.setHorizontalHeaderLabels(("#", "Action", "Accepted", "State", "Detail"))
        self.receipt_columns = install_responsive_columns(
            self.receipts,
            (
                ResponsiveColumn("compact", maximum=70),
                ResponsiveColumn("content", maximum=180),
                ResponsiveColumn("compact", maximum=110),
                ResponsiveColumn("content", maximum=180),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        self.receipts.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        result_layout.addWidget(self.receipts, 1)

        content.addWidget(self.profile_panel, 5)
        content.addWidget(self.result_host, 1)
        outer.addLayout(content, 1)
        self.profile_toggle.clicked.connect(self.toggle_profile_panel)
        self.preflight_button.clicked.connect(self._preflight)
        self.confirm_button.clicked.connect(self._confirm)
        self.run_button.clicked.connect(self._run)
        self.stop_button.clicked.connect(self._stop)
        self.close_button.clicked.connect(self._close)
        self.set_profile_expanded(True)

    @QtCore.Slot()
    def toggle_profile_panel(self) -> None:
        self.set_profile_expanded(not self.profile_expanded)

    def set_profile_expanded(self, expanded: bool) -> None:
        """Change presentation only; fields and workflow objects remain intact."""

        self.profile_expanded = bool(expanded)
        self.profile_body.setVisible(self.profile_expanded)
        self.profile_rail_label.setVisible(not self.profile_expanded)
        self.profile_panel.setProperty("profileExpanded", self.profile_expanded)
        if self.profile_expanded:
            self.profile_panel.setMinimumWidth(540)
            self.profile_panel.setMaximumWidth(770)
            self.profile_panel.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Preferred,
                QtWidgets.QSizePolicy.Policy.Expanding,
            )
            self.profile_toggle.setArrowType(QtCore.Qt.ArrowType.LeftArrow)
            self.profile_toggle.setToolTip("Collapse preflight and confirmation panel")
            self.profile_toggle.setAccessibleName("Collapse Pump Tester preflight panel")
        else:
            self.profile_panel.setFixedWidth(38)
            self.profile_panel.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Fixed,
                QtWidgets.QSizePolicy.Policy.Expanding,
            )
            self.profile_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
            self.profile_toggle.setToolTip("Expand preflight and confirmation panel")
            self.profile_toggle.setAccessibleName("Expand Pump Tester preflight panel")
        self.profile_panel.style().unpolish(self.profile_panel)
        self.profile_panel.style().polish(self.profile_panel)
        self.profile_panel.updateGeometry()

    def _profile(self) -> PumpTestProfile | None:
        output_text = self.output_dir.text().strip()
        if not output_text:
            self.state.setText("Preflight rejected: output directory is required")
            return None
        try:
            targets = tuple(
                float(value.strip())
                for value in self.targets.text().replace("，", ",").split(",")
                if value.strip()
            )
        except ValueError:
            self.state.setText("Preflight rejected: ordered targets are not numeric")
            return None
        return PumpTestProfile(
            output_dir=Path(output_text),
            channel_mapping={
                "oil": self.oil_channel.value(),
                "water": self.water_channel.value(),
            },
            pressure_ceiling_mbar=self.ceiling.value(),
            pressure_steps_mbar=targets,
            step_duration_sec=self.duration.value(),
            sampling_rate_hz=self.sampling_rate.value(),
            admission_evidence_ref=self.admission_ref.text(),
            exclusive_lease_id=self.exclusive_lease.text(),
            acquisition_inactive=True,
            run_ended=self.run_ended.isChecked(),
            devices_released=self.devices_released.isChecked(),
            safe_range_confirmed=self.safe_range.isChecked(),
            operator_present_for_stop=self.operator_present.isChecked(),
        )

    @QtCore.Slot()
    def _preflight(self) -> None:
        profile = self._profile()
        self._render(None if profile is None else self.workflow.preflight(profile))

    @QtCore.Slot()
    def _confirm(self) -> None:
        reference = self.confirmation_ref.text() if self.profile_confirmed.isChecked() else ""
        self._render(self.workflow.confirm(reference))

    @QtCore.Slot()
    def _run(self) -> None:
        self._render(self.workflow.run(progress=self._show_progress))

    @QtCore.Slot()
    def _stop(self) -> None:
        self._render(self.workflow.emergency_zero("simulated frontend stop"))

    @QtCore.Slot()
    def _close(self) -> None:
        self._render(self.workflow.safe_close())

    def _show_progress(self, progress: PumpTestProgress) -> None:
        self.progress.setText(
            f"Step {progress.step_index}/{progress.step_count} · sample "
            f"{progress.sample_index}/{progress.sample_count} · simulated "
            f"step time {progress.elapsed_step_sec:.3f} s"
        )
        self.readback.setText(
            f"Target {progress.target_pressure_mbar:.3f} mbar · "
            f"oil {progress.oil_readback_mbar:.4f} mbar · "
            f"water {progress.water_readback_mbar:.4f} mbar"
        )

    def _render(self, latest: PumpTestReceipt | None) -> None:
        detail = latest.detail if latest is not None else "awaiting typed SIM preflight"
        self.state.setText(
            f"State: {self.workflow.state.value} · {detail} · contract_tested SIM only"
        )
        self._project_command_state()
        if latest is not None and latest.action == "preflight" and not latest.accepted:
            self._expand_rejected_group(latest.detail)
        if latest is not None and latest.artifacts is not None:
            self.artifacts.setText(
                f"Raw: {latest.artifacts.raw_csv}\nSummary CSV: "
                f"{latest.artifacts.summary_csv}\nSummary JSON: {latest.artifacts.summary_json}"
            )
        self.summaries.setRowCount(len(self.workflow.summaries))
        for row, summary in enumerate(self.workflow.summaries):
            values = (
                f"{summary.target_pressure_mbar:.3f}",
                summary.sample_count,
                f"{summary.oil_mean_mbar:.4f} / {summary.oil_std_mbar:.4f}",
                f"{summary.oil_min_mbar:.4f} / {summary.oil_max_mbar:.4f}",
                f"{summary.water_mean_mbar:.4f} / {summary.water_std_mbar:.4f}",
                f"{summary.water_min_mbar:.4f} / {summary.water_max_mbar:.4f}",
            )
            for column, value in enumerate(values):
                self.summaries.setItem(row, column, QtWidgets.QTableWidgetItem(str(value)))
        self.receipts.setRowCount(len(self.workflow.receipts))
        for row, receipt in enumerate(self.workflow.receipts):
            values = (
                receipt.sequence,
                receipt.action,
                receipt.accepted,
                receipt.state.value,
                receipt.detail,
            )
            for column, value in enumerate(values):
                self.receipts.setItem(row, column, QtWidgets.QTableWidgetItem(str(value)))
        self.stateChanged.emit()

    def _project_command_state(self) -> None:
        state = self.workflow.state
        self.preflight_button.setEnabled(
            state not in (PumpTesterState.RUNNING, PumpTesterState.STOPPING)
        )
        self.confirm_button.setEnabled(state is PumpTesterState.AWAITING_CONFIRMATION)
        self.run_button.setEnabled(state is PumpTesterState.ADMITTED_EXCLUSIVE)
        current = (
            self.confirm_button
            if state is PumpTesterState.AWAITING_CONFIRMATION
            else self.run_button
            if state is PumpTesterState.ADMITTED_EXCLUSIVE
            else self.preflight_button
        )
        for button in (self.preflight_button, self.confirm_button, self.run_button):
            button.setObjectName(
                "primaryCommand" if button is current else "secondaryCommand"
            )
            style = button.style()
            style.unpolish(button)
            style.polish(button)
            button.update()

    def _expand_rejected_group(self, detail: str) -> None:
        lowered = detail.casefold()
        if "run must end" in lowered or "operator stop" in lowered or "safe range" in lowered:
            key = "confirmation"
        elif "lease" in lowered or "admission evidence" in lowered:
            key = "evidence"
        elif "mapping" in lowered or "physical channels" in lowered:
            key = "binding"
        else:
            key = "profile"
        self.profile_sections[key].set_expanded(True)
        self.profile_scroll.ensureWidgetVisible(self.profile_sections[key], 0, 24)

    def apply_snapshot(self, _snapshot: object) -> None:
        """This view never converts a live shell snapshot into admission."""

        return


class EngineeringPressureCheckWorkbench(PumpTesterSimulationWorkbench):
    """Production-bound single-point Oil/Water engineering check."""

    def apply_command_outcomes(self, _outcomes: object) -> None:
        return

    def __init__(self, session: EngineeringPressureCheckSession) -> None:
        self.session = session
        super().__init__(session.workflow)
        provider = session.provider
        self.setObjectName("engineeringPressureCheckWorkbench")
        self.title_label.setText("Engineering Pressure Check")
        self.scope_label.setText(
            "PRODUCTION PRESSURE PROVIDER · single-point engineering readback · "
            "no AUTO, recording, Offline processing or scientific verdict"
        )
        self.preflight_button.setText("1  Build pressure preflight")
        self.confirm_button.setText("2  Confirm and bind controller")
        self.run_button.setText("3  Run single-point check")

        descriptor = provider.descriptor
        binding_text = (
            f"{descriptor.vendor} {descriptor.model} · {provider.provider_id} · "
            f"device {descriptor.device_id}"
        )
        self.pump_source.clear()
        self.pump_source.addItem(binding_text)
        self.pump_source.setToolTip(binding_text)
        self.pump_source.setAccessibleDescription(binding_text)
        self.hardware_status.setText("BOUND")
        self.hardware_status.setObjectName("confirmationReady")
        self.hardware_reason.setText(
            f"Admitted descriptor {descriptor.backend_id}; controller is opened only "
            "after explicit confirmation"
        )
        self.hardware_reason.setCursorPosition(0)

        for logical, combo in (("oil", self.oil_channel), ("water", self.water_channel)):
            channel = provider.channel_for(logical)
            physical_index = channel.physical_index
            assert physical_index is not None
            combo.clear()
            compact, complete = physical_channel_identity_text(
                physical_index=physical_index,
                display_name=channel.display_name,
                channel_id=channel.channel_id,
                controller_id=channel.controller_id,
            )
            combo.addItem(compact, physical_index)
            combo.setItemData(0, complete, QtCore.Qt.ItemDataRole.ToolTipRole)
            combo.setEnabled(False)

        old_targets = self.targets
        self.target_pressure = DirectNumericInput(unit="mbar")
        self.target_pressure.setRange(0.0, provider.pressure_ceiling_mbar)
        self.target_pressure.setDecimals(3)
        self.target_pressure.setValue(0.0)
        self.target_pressure.setSuffix(" mbar")
        self.target_pressure.setAccessibleName("Single Oil and Water target pressure")
        self.profile_form.replaceWidget(old_targets, self.target_pressure)
        old_targets.hide()
        old_targets.deleteLater()
        label_item = self.profile_form.labelForField(self.target_pressure)
        if isinstance(label_item, QtWidgets.QLabel):
            label_item.setText("Oil + Water target")

        self.ceiling.setRange(0.0, provider.pressure_ceiling_mbar)
        self.ceiling.setValue(provider.pressure_ceiling_mbar)
        self.ceiling.setReadOnly(True)
        self.admission_ref.setText(provider.admission_evidence_ref)
        self.admission_ref.setReadOnly(True)
        self.exclusive_lease.setText(
            "independent of LIVE/Offline lease · blocked while Live occupies"
        )
        self.exclusive_lease.setReadOnly(True)
        self.duration.setValue(5.0)
        self._render(None)

    def _profile(self) -> PumpTestProfile | None:
        output_text = self.output_dir.text().strip()
        if not output_text:
            self.state.setText("Preflight rejected: output directory is required")
            return None
        if not self.target_pressure.hasAcceptableInput():
            self.state.setText("Preflight rejected: target pressure is invalid")
            return None
        provider = self.session.provider
        return PumpTestProfile(
            output_dir=Path(output_text),
            channel_mapping=provider.channel_mapping,
            pressure_ceiling_mbar=provider.pressure_ceiling_mbar,
            pressure_steps_mbar=(self.target_pressure.value(),),
            step_duration_sec=self.duration.value(),
            sampling_rate_hz=self.sampling_rate.value(),
            admission_evidence_ref=provider.admission_evidence_ref,
            exclusive_lease_id="unified-operation-lease",
            acquisition_inactive=True,
            run_ended=self.run_ended.isChecked(),
            devices_released=self.devices_released.isChecked(),
            safe_range_confirmed=self.safe_range.isChecked(),
            operator_present_for_stop=self.operator_present.isChecked(),
        )

    @QtCore.Slot()
    def _preflight(self) -> None:
        profile = self._profile()
        if profile is None:
            return
        self._invoke(lambda: self.session.preflight(profile))

    @QtCore.Slot()
    def _confirm(self) -> None:
        reference = self.confirmation_ref.text() if self.profile_confirmed.isChecked() else ""
        self._invoke(lambda: self.session.confirm(reference))

    @QtCore.Slot()
    def _run(self) -> None:
        self._invoke(lambda: self.session.run(progress=self._show_progress))

    @QtCore.Slot()
    def _stop(self) -> None:
        answer = QtWidgets.QMessageBox.question(
            self,
            "Confirm emergency zero",
            "Immediately request zero pressure on every bound channel?",
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if answer is QtWidgets.QMessageBox.StandardButton.Yes:
            self._invoke(
                lambda: self.session.emergency_zero("operator-confirmed emergency zero")
            )

    @QtCore.Slot()
    def _close(self) -> None:
        self._invoke(self.session.safe_close)

    def _invoke(self, command: object) -> None:
        try:
            receipt = command()  # type: ignore[operator]
        except Exception as exc:  # noqa: BLE001 - project truthful provider failure
            self.state.setText(f"Command rejected: {type(exc).__name__}: {exc}")
            self._project_command_state()
            return
        self._render(receipt)

    def _show_progress(self, progress: PumpTestProgress) -> None:
        self.progress.setText(
            f"Sample {progress.sample_index}/{progress.sample_count} · "
            f"elapsed {progress.elapsed_step_sec:.3f} s"
        )
        self.readback.setText(
            f"Target {progress.target_pressure_mbar:.3f} mbar · "
            f"Oil {progress.oil_readback_mbar:.4f} mbar · "
            f"Water {progress.water_readback_mbar:.4f} mbar"
        )

    def _render(self, latest: PumpTestReceipt | None) -> None:
        super()._render(latest)
        detail = latest.detail if latest is not None else "awaiting typed production preflight"
        self.state.setText(
            f"State: {self.workflow.state.value} · {detail} · "
            f"provider {self.session.provider.provider_id}"
        )

    def _project_command_state(self) -> None:
        super()._project_command_state()
        pending = bool(self.session.pending_action)
        if pending:
            for button in (
                self.preflight_button,
                self.confirm_button,
                self.run_button,
                self.close_button,
                self.stop_button,
            ):
                button.setEnabled(False)
            return
        bound = self.session.controller_bound
        self.close_button.setEnabled(bound)
        self.stop_button.setEnabled(bound)


class _RemoteSessionView:
    def __init__(self, provider: EngineeringPressureProvider) -> None:
        self.provider = provider
        self.workflow = PumpTesterWorkflow(SimulatedPumpController())
        self.pending_action = ""
        self.controller_bound = False


class RemoteEngineeringPressureCheckWorkbench(EngineeringPressureCheckWorkbench):
    """Presentation-only Pump Tester whose authority remains in the parent."""

    def __init__(
        self,
        provider: EngineeringPressureProvider,
        submitter: Callable[..., Any],
    ) -> None:
        if not callable(submitter):
            raise TypeError("remote engineering pressure submitter must be callable")
        self._remote_submitter = submitter
        self._remote_pending: dict[int, str] = {}
        self._remote_session = _RemoteSessionView(provider)
        super().__init__(cast(EngineeringPressureCheckSession, self._remote_session))
        self.setObjectName("remoteEngineeringPressureCheckWorkbench")
        self.scope_label.setText(
            "PARENT-OWNED PRODUCTION PRESSURE · bounded IPC command/readback · "
            "the Qt child owns no COMPONENT handle"
        )
        self.hardware_reason.setText(
            "Admitted descriptor is projected from the parent; controller binding "
            "occurs only after explicit confirmation"
        )
        self.hardware_reason.setCursorPosition(0)
        self._render(None)

    @staticmethod
    def _profile_mapping(profile: PumpTestProfile) -> dict[str, Any]:
        return {
            "output_dir": str(profile.output_dir),
            "channel_mapping": dict(profile.channel_mapping),
            "pressure_ceiling_mbar": profile.pressure_ceiling_mbar,
            "pressure_steps_mbar": list(profile.pressure_steps_mbar),
            "step_duration_sec": profile.step_duration_sec,
            "sampling_rate_hz": profile.sampling_rate_hz,
            "admission_evidence_ref": profile.admission_evidence_ref,
            "exclusive_lease_id": profile.exclusive_lease_id,
            "acquisition_inactive": profile.acquisition_inactive,
            "run_ended": profile.run_ended,
            "devices_released": profile.devices_released,
            "safe_range_confirmed": profile.safe_range_confirmed,
            "operator_present_for_stop": profile.operator_present_for_stop,
        }

    def _submit_remote(self, action: str, **kwargs: Any) -> None:
        if self._remote_pending:
            self.state.setText(
                "Command rejected: command_pending:"
                + next(iter(self._remote_pending.values()))
            )
            return
        try:
            raw = self._remote_submitter(
                ENGINEERING_PRESSURE_COMMAND_SOURCE,
                action,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - truthful IPC rejection
            self.state.setText(f"Command rejected: {type(exc).__name__}: {exc}")
            return
        accepted = bool(getattr(raw, "accepted", bool(raw)))
        command_id = getattr(raw, "command_id", None)
        if not accepted or not isinstance(command_id, int):
            self.state.setText(
                "Command rejected: "
                + str(getattr(raw, "reason", "parent mailbox rejected command"))
            )
            return
        self._remote_pending[command_id] = action
        self._remote_session.pending_action = action
        self.state.setText(f"Pending parent command #{command_id} · {action}")
        self._project_command_state()

    @QtCore.Slot()
    def _preflight(self) -> None:
        profile = self._profile()
        if profile is not None:
            self._submit_remote("preflight", profile=self._profile_mapping(profile))

    @QtCore.Slot()
    def _confirm(self) -> None:
        reference = (
            self.confirmation_ref.text() if self.profile_confirmed.isChecked() else ""
        )
        self._submit_remote("confirm", confirmation_ref=reference)

    @QtCore.Slot()
    def _run(self) -> None:
        self._submit_remote("run")

    @QtCore.Slot()
    def _stop(self) -> None:
        answer = QtWidgets.QMessageBox.question(
            self,
            "Confirm emergency zero",
            "Immediately request zero pressure on every parent-bound channel?",
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if answer is QtWidgets.QMessageBox.StandardButton.Yes:
            self._submit_remote(
                "emergency_zero", reason="operator-confirmed emergency zero"
            )

    @QtCore.Slot()
    def _close(self) -> None:
        self._submit_remote("safe_close")

    def apply_command_outcomes(self, outcomes: Sequence[Any]) -> None:
        for outcome in outcomes:
            command_id = getattr(outcome, "command_id", None)
            if not isinstance(command_id, int) or command_id not in self._remote_pending:
                continue
            self._remote_pending.pop(command_id, None)
            self._remote_session.pending_action = ""
            if not bool(getattr(outcome, "succeeded", False)):
                self.state.setText(
                    "Parent command failed: "
                    + str(getattr(outcome, "error", "unknown parent failure"))
                )
                self._project_command_state()
                continue
            result = getattr(outcome, "result", None)
            if not isinstance(result, Mapping):
                self.state.setText("Parent command failed: invalid result projection")
                self._project_command_state()
                continue
            self._apply_parent_projection(result)

    def _apply_parent_projection(self, value: Mapping[str, Any]) -> None:
        if str(value.get("schema_version") or "") != (
            "db.engineering-pressure-session.v1"
        ):
            raise ValueError("unsupported parent pressure session projection")
        workflow = self.workflow
        workflow.state = PumpTesterState(str(value.get("state") or "created"))
        workflow.receipts = [
            self._receipt_from_mapping(item)
            for item in value.get("receipts") or ()
            if isinstance(item, Mapping)
        ]
        workflow.samples = [
            PumpTestSample(
                elapsed_total_sec=float(item.get("elapsed_total_sec") or 0.0),
                elapsed_step_sec=float(item.get("elapsed_step_sec") or 0.0),
                target_pressure_mbar=float(item.get("target_pressure_mbar") or 0.0),
                oil_real_mbar=float(item.get("oil_real_mbar") or 0.0),
                water_real_mbar=float(item.get("water_real_mbar") or 0.0),
            )
            for item in value.get("samples") or ()
            if isinstance(item, Mapping)
        ]
        workflow.summaries = [
            PumpTestSummary(
                target_pressure_mbar=float(item.get("target_pressure_mbar") or 0.0),
                sample_count=int(item.get("sample_count") or 0),
                oil_mean_mbar=float(item.get("oil_mean_mbar") or 0.0),
                oil_std_mbar=float(item.get("oil_std_mbar") or 0.0),
                oil_min_mbar=float(item.get("oil_min_mbar") or 0.0),
                oil_max_mbar=float(item.get("oil_max_mbar") or 0.0),
                water_mean_mbar=float(item.get("water_mean_mbar") or 0.0),
                water_std_mbar=float(item.get("water_std_mbar") or 0.0),
                water_min_mbar=float(item.get("water_min_mbar") or 0.0),
                water_max_mbar=float(item.get("water_max_mbar") or 0.0),
            )
            for item in value.get("summaries") or ()
            if isinstance(item, Mapping)
        ]
        self._remote_session.controller_bound = bool(value.get("controller_bound"))
        latest_raw = value.get("latest_receipt")
        latest = (
            self._receipt_from_mapping(latest_raw)
            if isinstance(latest_raw, Mapping)
            else None
        )
        if workflow.samples:
            sample = workflow.samples[-1]
            self.progress.setText(
                f"Parent samples {len(workflow.samples)} · elapsed "
                f"{sample.elapsed_total_sec:.3f} s"
            )
            self.readback.setText(
                f"Target {sample.target_pressure_mbar:.3f} mbar · "
                f"Oil {sample.oil_real_mbar:.4f} mbar · "
                f"Water {sample.water_real_mbar:.4f} mbar"
            )
        self._render(latest)

    @staticmethod
    def _receipt_from_mapping(value: Mapping[str, Any]) -> PumpTestReceipt:
        raw_artifacts = value.get("artifacts")
        artifacts = (
            PumpTestArtifacts(
                raw_csv=Path(str(raw_artifacts.get("raw_csv") or "")),
                summary_csv=Path(str(raw_artifacts.get("summary_csv") or "")),
                summary_json=Path(str(raw_artifacts.get("summary_json") or "")),
            )
            if isinstance(raw_artifacts, Mapping)
            else None
        )
        return PumpTestReceipt(
            sequence=int(value.get("sequence") or 0),
            action=str(value.get("action") or ""),
            accepted=bool(value.get("accepted")),
            state=PumpTesterState(str(value.get("state") or "created")),
            detail=str(value.get("detail") or ""),
            zero_requested=cast(bool | None, value.get("zero_requested")),
            release_succeeded=cast(bool | None, value.get("release_succeeded")),
            artifacts=artifacts,
        )

    def _render(self, latest: PumpTestReceipt | None) -> None:
        PumpTesterSimulationWorkbench._render(self, latest)
        detail = latest.detail if latest is not None else "awaiting parent command"
        self.state.setText(
            f"State: {self.workflow.state.value} · {detail} · "
            f"parent provider {self._remote_session.provider.provider_id}"
        )

    def _project_command_state(self) -> None:
        EngineeringPressureCheckWorkbench._project_command_state(self)
        if self._remote_pending:
            for button in (
                self.preflight_button,
                self.confirm_button,
                self.run_button,
                self.close_button,
                self.stop_button,
            ):
                button.setEnabled(False)


__all__ = [
    "LEGACY_PRESSURE_STEPS",
    "LEGACY_SAMPLING_RATE_HZ",
    "LEGACY_STEP_DURATION_SEC",
    "EngineeringPressureCheckWorkbench",
    "PumpTesterSimulationWorkbench",
    "RemoteEngineeringPressureCheckWorkbench",
]
