"""Compact parameters -> draft preview -> explicit document generation dialog."""
from __future__ import annotations
from typing import Any

from PySide6 import QtCore, QtWidgets
from automation_module.sequences.pressure_plan_document import PressurePlanDocument
from automation_module.sequences.pressure_workflow_generator import GenerationDraft, generate_workflow_draft


class PressureWorkflowGeneratorDialog(QtWidgets.QDialog):
    def __init__(self, document: PressurePlanDocument, kind: str, parent=None):
        super().__init__(parent)
        self.setObjectName('pressureGeneratorDialog')
        self.setWindowTitle('Generate pressure workflow')
        self.document = document
        self.draft: GenerationDraft | None = None
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.parameters = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.parameters)
        form.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        form.setContentsMargins(0, 0, 0, 0)
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName('generatorKind')
        for label, key in [('Startup scan · return to basis after each point', 'startup'),
                           ('Staircase · consecutive pressure points', 'staircase'),
                           ('Planned return · fixed-duration points', 'planned_return'),
                           ('Closed hysteresis · operator-defined boundary', 'hysteresis')]:
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(max(0, self.kind.findData(kind)))
        form.addRow('Generate', self.kind)
        self.scan = QtWidgets.QComboBox()
        self.scan.setObjectName('generatorScanChannel')
        channels = document.channel_configuration().channels
        for channel in channels:
            self.scan.addItem(channel.display_name, channel.channel_id)
        form.addRow('Vary this channel', self.scan)
        self.channels = QtWidgets.QTableWidget(len(channels), 3)
        self.channels.setObjectName('generatorChannelTable')
        self.channels.setHorizontalHeaderLabels(['Channel', 'Fixed target (mbar)', 'Run basis (mbar)'])
        self.channels.verticalHeader().hide()
        self.channels.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.channels.setMinimumWidth(560)
        self.fixed: dict[str, QtWidgets.QLineEdit] = {}
        self.basis: dict[str, QtWidgets.QLineEdit] = {}
        basis = document.basis_pressures()
        for row, channel in enumerate(channels):
            item = QtWidgets.QTableWidgetItem(channel.display_name)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            item.setToolTip('Stable channel ID: ' + channel.channel_id)
            self.channels.setItem(row, 0, item)
            fixed = QtWidgets.QLineEdit()
            fixed.setObjectName('generatorFixed_' + channel.channel_id)
            fixed.setPlaceholderText('Required')
            fixed.installEventFilter(self)
            self.fixed[channel.channel_id] = fixed
            base = QtWidgets.QLineEdit(f'{basis[channel.channel_id]:g}')
            base.setObjectName('generatorBasis_' + channel.channel_id)
            base.installEventFilter(self)
            self.basis[channel.channel_id] = base
            self.channels.setCellWidget(row, 1, fixed)
            self.channels.setCellWidget(row, 2, base)
        form.addRow(self.channels)
        self.fields: dict[str, QtWidgets.QLineEdit] = {}
        for key, label in [('start_mbar', 'Start pressure (mbar)'), ('end_mbar', 'End / closure upper target (mbar)'),
                           ('step_mbar', 'Step magnitude (mbar)'), ('safe_min_mbar', 'Descent lower bound (mbar)'),
                           ('duration_sec', 'Hold duration (s)')]:
            field = QtWidgets.QLineEdit()
            field.setObjectName('generator_' + key)
            field.setPlaceholderText('Required when applicable')
            self.fields[key] = field
            form.addRow(label, field)
        self.completion = QtWidgets.QComboBox()
        self.completion.setObjectName('generatorCompletion')
        for label, value in [('Select completion…', ''), ('Fixed duration', 'fixed_duration'),
                             ('Condition gate', 'steady_state'), ('Operator completion', 'operator')]:
            self.completion.addItem(label, value)
        form.addRow('Complete each point by', self.completion)
        layout.addWidget(self.parameters)
        self.preview = QtWidgets.QTableWidget()
        self.preview.setObjectName('generatorPreview')
        self.preview.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.setMinimumWidth(850)
        self.preview.setMaximumHeight(340)
        self.preview.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.preview.hide()
        layout.addWidget(self.preview)
        self.description = QtWidgets.QLabel()
        self.description.setObjectName('generatorDescription')
        self.description.setWordWrap(True)
        self.description.setMaximumWidth(850)
        layout.addWidget(self.description)
        self.error = QtWidgets.QLabel()
        self.error.setObjectName('generatorError')
        self.error.setWordWrap(True)
        self.error.setMaximumWidth(700)
        layout.addWidget(self.error)
        buttons = QtWidgets.QHBoxLayout()
        self.back = QtWidgets.QPushButton('Back to parameters')
        self.back.setObjectName('generatorBack')
        self.back.clicked.connect(self._back)
        self.back.hide()
        buttons.addWidget(self.back)
        buttons.addStretch(1)
        cancel = QtWidgets.QPushButton('Cancel')
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.next = QtWidgets.QPushButton('Preview draft')
        self.next.setObjectName('generatorNext')
        self.next.clicked.connect(self._next)
        buttons.addWidget(self.next)
        layout.addLayout(buttons)
        self.kind.currentIndexChanged.connect(self._refresh)
        self.scan.currentIndexChanged.connect(self._refresh)
        self.completion.currentIndexChanged.connect(self._refresh)
        self._refresh()
        QtCore.QTimer.singleShot(0, self._fit_channel_inputs)

    def _fit_channel_inputs(self):
        # Cell widgets do not enlarge QTableWidget's default rows. Use their
        # styled size hints so the text fits at the current font and DPI.
        for row, channel in enumerate(self.document.channel_configuration().channels):
            editors = (self.fixed[channel.channel_id], self.basis[channel.channel_id])
            for editor in editors:
                editor.ensurePolished()
            self.channels.setRowHeight(row, max(editor.sizeHint().height() for editor in editors) + 1)
        height = (
            self.channels.horizontalHeader().sizeHint().height()
            + sum(self.channels.rowHeight(row) for row in range(self.channels.rowCount()))
            + 2 * self.channels.frameWidth()
        )
        self.channels.setFixedHeight(height)
        form = self.parameters.layout()
        if form is not None:
            form.invalidate()
            form.activate()
        self.parameters.updateGeometry()
        outer = self.layout()
        if outer is not None:
            outer.invalidate()
            outer.activate()
        # adjustSize caps top-level windows at two thirds of the screen, which
        # can squeeze a scaled form below its wrapped-content size hint.
        self.resize(self.sizeHint())

    def eventFilter(self, watched, event):
        # Parent styles can change the cell font without changing the dialog's
        # own font. Refit after those inherited styles have settled as well.
        if event.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            QtCore.QTimer.singleShot(0, self._fit_channel_inputs)
        return super().eventFilter(watched, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            if hasattr(self, 'basis'):
                QtCore.QTimer.singleShot(0, self._fit_channel_inputs)

    def _refresh(self, *_):
        dynamic = self.kind.currentData() == 'hysteresis'
        planned = self.kind.currentData() == 'planned_return'
        self.completion.setEnabled(not dynamic and not planned)
        if planned and self.completion.currentData() != 'fixed_duration':
            self.completion.setCurrentIndex(self.completion.findData('fixed_duration'))
        if dynamic and self.completion.currentData() != 'steady_state':
            self.completion.setCurrentIndex(self.completion.findData('steady_state'))
        form = self.parameters.layout()
        assert isinstance(form, QtWidgets.QFormLayout)
        form.setRowVisible(self.fields['safe_min_mbar'], dynamic)
        form.setRowVisible(self.fields['duration_sec'], self.completion.currentData() == 'fixed_duration')
        for channel_id, field in self.fixed.items():
            enabled = channel_id != self.scan.currentData()
            field.setEnabled(enabled)
            field.setPlaceholderText('Required' if enabled else 'Scan values')
        self.description.setText(
            'One channel changes; every other channel stays at its specified target. '
            'Basis values are explicit return targets. No pressure is applied here. '
            + ('Dynamic hysteresis requires an empty workflow and keeps the configured condition-gate and manual-boundary rules.'
               if dynamic else 'Planned return uses End as the turning target, then returns to Start; it needs an empty workflow and an explicit duration.'
               if planned else 'Startup scans require an empty workflow; a staircase may append to a custom workflow.')
        )

    def _back(self):
        self.draft = None
        self.preview.hide()
        self.parameters.show()
        self.back.hide()
        self.next.setText('Preview draft')
        self.error.clear()
        self._refresh()
        self.resize(self.sizeHint())

    def _next(self):
        if self.draft is not None:
            self.accept()
            return
        params: dict[str, Any] = {key: field.text() for key, field in self.fields.items()}
        params.update(kind=self.kind.currentData(), scan_channel_id=self.scan.currentData(),
            completion_policy=self.completion.currentData(),
            fixed_pressures_mbar={key: field.text() for key, field in self.fixed.items() if key != self.scan.currentData()},
            basis_pressures_mbar={key: field.text() for key, field in self.basis.items()})
        try:
            draft = generate_workflow_draft(self.document, params)
        except (ValueError, TypeError, KeyError) as exc:
            self.error.setText('Cannot generate: ' + str(exc))
            return
        self.draft = draft
        channels = self.document.channel_configuration().channels
        self.preview.setColumnCount(len(channels) + 3)
        self.preview.setHorizontalHeaderLabels(['Step'] + [c.display_name + ' (mbar)' for c in channels] + ['Completion', 'Manual check'])
        self.preview.setRowCount(len(draft.preview_rows))
        self.preview.setFixedHeight(min(340, 52 + 30 * len(draft.preview_rows)))
        for row, item in enumerate(draft.preview_rows):
            end = {
                'fixed_duration': 'Fixed time',
                'steady_state': 'Condition gate',
                'operator': 'Operator ends point',
                'pressure_ready + operator confirmation': 'Pressure ready + confirm',
            }.get(str(item['completion']), str(item['completion']))
            if item.get('duration_sec') is not None:
                end += f" · {item['duration_sec']:g} s"
            values = [item['label']] + [f"{item['targets'][c.channel_id]:g}" for c in channels] + [end, 'Required' if item['confirmation'] else 'No']
            for column, value in enumerate(values):
                self.preview.setItem(row, column, QtWidgets.QTableWidgetItem(value))
        self.parameters.hide()
        self.preview.show()
        self.back.show()
        self.next.setText('Confirm generation')
        self.description.setText(draft.explanation + ' Confirm to update the document; use File > Save to save the template. Run admission remains separate.')
        self.error.clear()
        self.resize(self.sizeHint())
