"""Explicit Qt intent/identity review over the existing supplement service."""
from pathlib import Path
from PySide6 import QtCore, QtWidgets
from data_module.offline_supplement_service import OfflineSupplementService


class _ConfirmSource(QtCore.QThread):
    resolved = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, service, arguments, parent):
        super().__init__(parent)
        self.service, self.arguments = service, arguments

    def run(self):
        try:
            self.resolved.emit(self.service.confirm_context(**self.arguments))
        except Exception as exc:
            self.failed.emit(str(exc))


class OfflineSupplementDialog(QtWidgets.QDialog):
    def __init__(self, source, parent=None, *, service=None):
        super().__init__(parent)
        self.service = service or OfflineSupplementService()
        self.source = str(Path(source).resolve())
        self.context = None
        self.worker = None
        self.setWindowTitle('Review formal Offline supplement')
        self.resize(940, 580)
        layout = QtWidgets.QVBoxLayout(self)
        explanation = QtWidgets.QLabel(
            'Save separate Offline evidence, then link it to the confirmed Live point.')
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        layout.addWidget(QtWidgets.QLabel('RAW source'))
        self.source_display = QtWidgets.QPlainTextEdit(self.source)
        self.source_display.setReadOnly(True)
        self.source_display.setAccessibleName('RAW source path')
        self.source_display.setMaximumHeight(self.fontMetrics().lineSpacing() * 3 + 16)
        layout.addWidget(self.source_display)
        self.browse = QtWidgets.QPushButton('Choose target Live dataset…')
        self.browse.clicked.connect(self.choose_dataset)
        layout.addWidget(self.browse)
        self.targets = QtWidgets.QTableWidget(0, 5)
        self.targets.setHorizontalHeaderLabels(['Run / point', 'SEQ', 'Oil / Water (mbar)', 'Generation label', 'Existing supplement'])
        self.targets.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.targets.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.targets.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.targets.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.targets.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.targets.horizontalHeader().setStretchLastSection(True)
        self.targets.verticalHeader().setMinimumSectionSize(68)
        self.targets.setTextElideMode(QtCore.Qt.TextElideMode.ElideNone)
        layout.addWidget(self.targets, 1)
        self.verified = QtWidgets.QCheckBox('I verified that this RAW video belongs to the selected Live point.')
        layout.addWidget(self.verified)
        self.status = QtWidgets.QLabel('Choose a dataset and review the source and exact point identity.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.targets.itemSelectionChanged.connect(self._selection_changed)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText('Confirm supplement target')
        self.buttons.accepted.connect(self.confirm_target)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def choose_dataset(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select target Live dataset')
        if folder:
            self.load_dataset(folder)

    def load_dataset(self, folder):
        self.verified.setChecked(False)
        self.targets.setRowCount(0)
        try:
            targets = self.service.discover_live_points(folder)
            for target in targets:
                row = self.targets.rowCount()
                self.targets.insertRow(row)
                values = [f'{target.run_id}\n{target.point_id}', target.seq_id,
                          f'{target.oil_before_mbar} → {target.oil_after_mbar} / {target.water_before_mbar} → {target.water_after_mbar}',
                          target.generation_state_sequence, target.existing_supplement_path or 'None']
                for column, value in enumerate(values):
                    cell = QtWidgets.QTableWidgetItem(value)
                    cell.setToolTip(value)
                    if column == 0:
                        cell.setData(QtCore.Qt.ItemDataRole.UserRole, target)
                    self.targets.setItem(row, column, cell)
            self.targets.resizeRowsToContents()
            self.status.setText(f'{len(targets)} target(s). Select the exact point; no link has been written.')
        except Exception as exc:
            self.status.setText('Cannot use this dataset: ' + str(exc))

    def confirm_target(self):
        cell = self.targets.item(self.targets.currentRow(), 0)
        if cell is None or not self.verified.isChecked():
            self.status.setText('Select a target and confirm the RAW source correspondence first.')
            return
        target = cell.data(QtCore.Qt.ItemDataRole.UserRole)
        arguments = dict(dataset_root=target.dataset_root, run_id=target.run_id,
            point_id=target.point_id, seq_id=target.seq_id, offline_source_path=self.source,
            operator_confirmed=True)
        self.worker = _ConfirmSource(self.service, arguments, self)
        self.worker.resolved.connect(self._resolved)
        self.worker.failed.connect(lambda error: self.status.setText('Source verification failed: ' + error))
        self.worker.finished.connect(self._finished)
        for widget in (self.buttons, self.targets, self.verified, self.browse):
            widget.setEnabled(False)
        self.status.setText('Verifying source identity; please wait…')
        self.worker.start()

    def _selection_changed(self):
        self.verified.setChecked(False)
        cell = self.targets.item(self.targets.currentRow(), 0)
        target = cell.data(QtCore.Qt.ItemDataRole.UserRole) if cell else None
        self.status.setText(
            'This point already has a supplement. A successful new link replaces its active reference; previous evidence remains in the lineage.'
            if target and target.existing_supplement_path else
            'Verify the RAW source, target identity and pressures, then confirm.')

    def _resolved(self, context):
        self.context = context

    def _finished(self):
        if not self.worker.wait(0):
            QtCore.QTimer.singleShot(10, self._finished)
            return
        self.worker.deleteLater()
        self.worker = None
        for widget in (self.buttons, self.targets, self.verified, self.browse):
            widget.setEnabled(True)
        if self.context is not None:
            self.accept()

    def reject(self):
        if self.worker is None:
            super().reject()
