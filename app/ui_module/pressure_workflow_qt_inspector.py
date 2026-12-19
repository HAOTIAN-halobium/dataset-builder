from __future__ import annotations

from typing import Any

from PySide6 import QtCore, QtWidgets

from automation_module.sequences.pressure_channel_configuration import (
    PressureChannelConfiguration,
    default_channel_configuration,
)
from automation_module.sequences.pressure_plan_document import PressurePlanNode
from automation_module.sequences.pressure_recording_authoring import (
    acquisition_recording_selection, node_recording_selection,
)
from contracts_module.recording_selection import (
    PAIRED, UI_ONLY, RAW_ONLY, NONE, selection_for_policy, with_recording_selection,
)
from automation_module.sequences.pressure_sequence import (
    ACQUISITION_DATASET_POINT,
    ACQUISITION_EVIDENCE_ONLY,
    COMPLETION_FIXED_DURATION,
    COMPLETION_OPERATOR,
    COMPLETION_PRESSURE_READY,
    COMPLETION_STEADY_STATE,
    STEP_PURPOSE_BASIS_WAIT,
    STEP_PURPOSE_CONDITIONING,
    STEP_PURPOSE_MEASUREMENT,
    STEP_PURPOSE_TERMINAL_BASIS,
)
from ui_module.pressure_workflow_inspector import node_patch_from_values


class PressureWorkflowQtInspector(QtWidgets.QWidget):
    applyRequested = QtCore.Signal(dict)
    pendingChanged = QtCore.Signal(bool)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workflowInspector")
        self.setMinimumWidth(340)
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("PHASE INSPECTOR")
        heading.setObjectName("inspectorHeading")
        layout.addWidget(heading)
        self.instruction = QtWidgets.QLabel("Select one phase to edit.")
        self.instruction.setObjectName("inspectorInstruction")
        self.instruction.setWordWrap(True)
        layout.addWidget(self.instruction)

        self.form_scroll = QtWidgets.QScrollArea()
        self.form_scroll.setObjectName("inspectorScroll")
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.form_scroll.viewport().setObjectName('inspectorViewport')
        self.form_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        form_host = QtWidgets.QWidget()
        form_host.setObjectName('inspectorForm')
        form_layout = QtWidgets.QVBoxLayout(form_host)
        form_layout.setContentsMargins(0, 0, 8, 0)
        form = QtWidgets.QFormLayout()
        form.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.fields: dict[
            str,
            QtWidgets.QLineEdit | QtWidgets.QComboBox,
        ] = {}
        self._add_line(form, "Phase name", "title")
        self.pressure_host = QtWidgets.QWidget()
        self.pressure_layout = QtWidgets.QFormLayout(self.pressure_host)
        self.pressure_layout.setContentsMargins(0, 0, 0, 0)
        self.pressure_layout.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.pressure_layout.setRowWrapPolicy(
            QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows
        )
        self.pressure_fields: dict[str, QtWidgets.QLineEdit] = {}
        self._configuration = default_channel_configuration()
        pressure_heading = QtWidgets.QLabel("PRESSURE TARGETS")
        pressure_heading.setObjectName("inspectorHeading")
        form.addRow(pressure_heading)
        form.addRow(self.pressure_host)
        self.set_channel_configuration(self._configuration)
        completion_heading = QtWidgets.QLabel('COMPLETION')
        completion_heading.setObjectName('inspectorHeading')
        form.addRow(completion_heading)
        self._add_combo(
            form,
            "Completion",
            "completion_policy",
            [
                COMPLETION_STEADY_STATE,
                COMPLETION_FIXED_DURATION,
                COMPLETION_OPERATOR,
                COMPLETION_PRESSURE_READY,
            ],
        )
        self._add_line(form, "Duration (s)", "condition_duration_sec")
        recording_heading = QtWidgets.QLabel('RECORDING')
        recording_heading.setObjectName('inspectorHeading')
        form.addRow(recording_heading)
        self._add_combo(
            form,
            "Phase purpose",
            "step_purpose",
            [
                STEP_PURPOSE_MEASUREMENT,
                STEP_PURPOSE_CONDITIONING,
                STEP_PURPOSE_BASIS_WAIT,
                STEP_PURPOSE_TERMINAL_BASIS,
            ],
        )
        self.data_record = QtWidgets.QLabel()
        self.data_record.setWordWrap(True)
        self.data_record.setToolTip('Data record type follows the phase purpose; video is selected separately.')
        form.addRow("Data record", self.data_record)
        self._add_combo(form, "Video", "video_policy", [PAIRED, UI_ONLY, RAW_ONLY, NONE])
        self._retained_outlet = ""
        self._add_line(form, "Note", "note")
        form_layout.addLayout(form)

        self.confirm = QtWidgets.QCheckBox("Manual checkpoint before this step")
        self.confirm.setToolTip(
            "Wait before applying this step's pressures, even when automatic transitions "
            "are enabled. The current target is retained; startup and completed return groups may first return to the basis pressure. Continue applies the next target; fault and stop rules still apply."
        )
        form_layout.addWidget(self.confirm)
        self._checkpoint_help = self.confirm.toolTip()
        self.apply_button = QtWidgets.QPushButton("Apply phase changes")
        self.apply_button.clicked.connect(self._apply)
        form_layout.addStretch(1)
        self.form_scroll.setWidget(form_host)
        layout.addWidget(self.form_scroll, 1)
        layout.addWidget(self.apply_button)
        self._baseline_values: dict[str, Any] = {}
        self._loading = False
        for control in self.fields.values():
            if isinstance(control, QtWidgets.QComboBox):
                control.currentTextChanged.connect(self._report_pending_state)
            else:
                control.textChanged.connect(self._report_pending_state)
        self.confirm.toggled.connect(self._report_pending_state)
        self.load_node(None)

    def set_channel_configuration(
        self, configuration: PressureChannelConfiguration
    ) -> None:
        self._configuration = configuration
        while self.pressure_layout.rowCount():
            self.pressure_layout.removeRow(0)
        self.pressure_fields = {}
        for channel in configuration.channels:
            control = QtWidgets.QLineEdit()
            control.setMinimumWidth(132)
            control.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )
            control.setObjectName(f"pressureTarget_{channel.channel_id}")
            control.setStyleSheet(
                f"QLineEdit {{ border-left: 4px solid {channel.color}; }}"
            )
            self.pressure_layout.addRow(f"{channel.display_name} (mbar)", control)
            self.pressure_fields[channel.channel_id] = control
            control.textChanged.connect(self._report_pending_state)

    def _add_line(self, form: QtWidgets.QFormLayout, label: str, key: str) -> None:
        control = QtWidgets.QLineEdit()
        self.fields[key] = control
        form.addRow(label, control)

    def _add_combo(
        self,
        form: QtWidgets.QFormLayout,
        label: str,
        key: str,
        values: list[str],
    ) -> None:
        control = QtWidgets.QComboBox()
        if key == 'completion_policy':
            control.setObjectName('workflowCompletion')
            # Use item-view styling for disabled rows, including native menu styles.
            control.setItemDelegate(QtWidgets.QStyledItemDelegate(control))
        labels = {'steady_state': 'Condition gate', 'fixed_duration': 'Fixed duration',
                  'operator': 'Manual completion', 'pressure_ready': 'Pressure ready',
                  'measurement': 'Measurement', 'conditioning': 'Preparation',
                  'basis_wait': 'Base pressure wait', 'terminal_basis': 'Final base pressure',
                  'dataset_point': 'Measurement point', 'evidence_only': 'Control step',
                  PAIRED: 'UI + RAW video', UI_ONLY: 'UI video only',
                  RAW_ONLY: 'RAW video only', NONE: 'No video'}
        for value in values:
            control.addItem(labels.get(value, value), value)
        self.fields[key] = control
        form.addRow(label, control)

    def _set_value(self, key: str, value: Any) -> None:
        control = self.fields[key]
        text = "" if value is None else str(value)
        if isinstance(control, QtWidgets.QComboBox):
            index = control.findData(text)
            control.setCurrentIndex(max(0, index))
        elif isinstance(control, QtWidgets.QLineEdit):
            control.setText(text)
            control.setCursorPosition(0)

    def load_node(
        self,
        node: PressurePlanNode | None,
        *,
        author_locked: bool = False,
        selection_count: int = 1,
        target_pressures: dict[str, float] | None = None,
    ) -> None:
        self._loading = True
        values = node.to_dict() if node is not None else {}
        self._retained_metadata = dict(values.get('advanced_metadata') or {})
        self._retained_outlet = values.get("expected_outlet_id", "")
        for key in self.fields:
            self._set_value(key, values.get(key, ""))
        video = self.fields['video_policy']
        invalid = video.findData('invalid')
        if invalid >= 0:
            video.removeItem(invalid)
        try:
            policy = node_recording_selection(node).policy if node is not None else NONE
        except ValueError:
            policy = 'invalid'
            video.addItem('Conflicting video settings', policy)
            video.model().item(video.count() - 1).setEnabled(False)
        self._set_value('video_policy', policy)
        self.confirm.setChecked(
            bool(values.get("requires_operator_confirmation", True))
        )
        targets = dict(target_pressures or {})
        for channel_id, control in self.pressure_fields.items():
            value = targets.get(channel_id, "")
            control.setText("" if value == "" else str(value))
            control.setCursorPosition(0)
        locked = bool(node is None or author_locked or selection_count != 1)
        if node is None:
            message = "Select one phase to edit."
        elif selection_count != 1:
            message = f"{selection_count} units selected. Inspector editing requires one phase."
        elif author_locked:
            message = "This phase is author-locked. Unlock it to edit."
        else:
            message = ""
        self.instruction.setText(message)
        self.instruction.setVisible(bool(message))
        for control in [
            *self.fields.values(),
            *self.pressure_fields.values(),
            self.confirm,
            self.apply_button,
        ]:
            control.setEnabled(not locked)
            control.setToolTip(message if locked else "")
        self.confirm.setToolTip((message + "\n" if locked else "") + self._checkpoint_help)
        self._locked = locked
        self._sync_applicability()
        self._baseline_values = self._values()
        self._loading = False
        self.pendingChanged.emit(False)

    def _values(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, control in self.fields.items():
            if isinstance(control, QtWidgets.QComboBox):
                result[key] = control.currentData()
            else:
                result[key] = control.text()
        result["expected_outlet_id"] = self._retained_outlet
        result['acquisition_policy'] = (ACQUISITION_DATASET_POINT
            if result['step_purpose'] == STEP_PURPOSE_MEASUREMENT else ACQUISITION_EVIDENCE_ONLY)
        if not self._video_supported():
            result['video_policy'] = NONE
        if result["completion_policy"] != COMPLETION_FIXED_DURATION:
            result["condition_duration_sec"] = ""
        result["requires_operator_confirmation"] = self.confirm.isChecked()
        result["pressure_targets_mbar"] = {
            channel_id: control.text()
            for channel_id, control in self.pressure_fields.items()
        }
        return result

    def has_pending_changes(self) -> bool:
        return bool(not getattr(self, "_locked", True) and self._values() != self._baseline_values)

    def build_patch(self) -> dict[str, Any]:
        values = self._values()
        patch = node_patch_from_values(values)
        # Changing phase purpose can change the implicit video default even
        # when the visible video choice did not change. Persist that choice.
        try:
            resulting_policy = acquisition_recording_selection(
                self._retained_metadata, values['acquisition_policy']).policy
        except ValueError:
            resulting_policy = 'invalid'
        if (values['video_policy'] != self._baseline_values.get('video_policy')
                or values['video_policy'] != resulting_policy):
            patch['advanced_metadata'] = with_recording_selection(
                self._retained_metadata, selection_for_policy(values['video_policy']))
        return patch

    def _video_supported(self) -> bool:
        purpose = self.fields['step_purpose'].currentData()
        return purpose == STEP_PURPOSE_MEASUREMENT or (
            purpose == STEP_PURPOSE_CONDITIONING
            and self.fields['completion_policy'].currentData() == COMPLETION_FIXED_DURATION)

    def mark_applied(self) -> None:
        self._baseline_values = self._values()
        self.pendingChanged.emit(False)

    def _sync_applicability(self):
        locked = getattr(self, '_locked', True)
        purpose = self.fields['step_purpose'].currentData()
        completion = self.fields['completion_policy']
        allowed = ({COMPLETION_STEADY_STATE, COMPLETION_FIXED_DURATION, COMPLETION_OPERATOR}
                   if purpose == STEP_PURPOSE_MEASUREMENT else
                   {COMPLETION_PRESSURE_READY} if purpose == STEP_PURPOSE_TERMINAL_BASIS else
                   {COMPLETION_FIXED_DURATION, COMPLETION_PRESSURE_READY})
        for index in range(completion.count()):
            completion.model().item(index).setEnabled(completion.itemData(index) in allowed)
        # Do not silently choose a new scientific completion policy on purpose changes.
        valid = completion.currentData() in allowed
        self.data_record.setText('Measurement point' if purpose == STEP_PURPOSE_MEASUREMENT else 'Control step')
        video = self.fields['video_policy']
        video.setEnabled(not locked and self._video_supported())
        video.setToolTip('UI: video with overlays. RAW: original frames. No video keeps analysis records but cannot be reanalysed from video.'
                        if self._video_supported() else 'Video is unavailable for this completion method and phase purpose.')
        duration = self.fields['condition_duration_sec']
        duration.setEnabled(not locked and completion.currentData() == COMPLETION_FIXED_DURATION)
        duration.setToolTip('Used only with Fixed duration; ignored for other completion methods.')
        self.apply_button.setEnabled(not locked and valid)
        if not locked:
            self.instruction.setText('' if valid else 'Choose an allowed completion method for this phase purpose.')
            self.instruction.setVisible(not valid)

    def _report_pending_state(self, *_args: object) -> None:
        if not self._loading:
            self._sync_applicability()
            self.pendingChanged.emit(self.has_pending_changes())

    def _apply(self) -> None:
        try:
            patch = self.build_patch()
        except (TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Invalid phase", str(exc))
            return
        self.applyRequested.emit(patch)


__all__ = ["PressureWorkflowQtInspector"]
