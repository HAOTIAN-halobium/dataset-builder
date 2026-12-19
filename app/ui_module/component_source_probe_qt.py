"""Shared, import-free COMPONENT source inspection for camera and pressure tools."""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets
from runtime_module.adapter_source_inspection import inspect_component_sources


class _InspectionSignals(QtCore.QObject):
    finished = QtCore.Signal(object, str)


class _InspectionJob(QtCore.QRunnable):
    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self.signals = _InspectionSignals()

    def run(self):
        try:
            result = inspect_component_sources(self.path)
        except Exception as exc:
            self.signals.finished.emit(None, str(exc))
        else:
            self.signals.finished.emit(result, '')


class ComponentSourceProbePanel(QtWidgets.QWidget):
    """List source declarations; never promote them to measured capabilities."""
    reportReady = QtCore.Signal(object)

    def __init__(self, tool: str, parent=None):
        super().__init__(parent)
        self.tool = tool
        self._job = None
        self.inspection = None
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        lead = QtWidgets.QLabel('Select COMPONENT files to list Python interfaces. No device connection is required.')
        lead.setWordWrap(True)
        layout.addWidget(lead)
        self.path = QtWidgets.QLineEdit()
        self.path.setPlaceholderText('COMPONENT source file or folder')
        self.path.setObjectName('componentProbePath')
        layout.addWidget(self.path)
        actions = QtWidgets.QHBoxLayout()
        self.file_button = QtWidgets.QPushButton('Choose file…')
        self.folder_button = QtWidgets.QPushButton('Choose folder…')
        self.inspect_button = QtWidgets.QPushButton('Inspect files')
        self.inspect_button.setObjectName('componentProbeInspect')
        for button in (self.file_button, self.folder_button, self.inspect_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QtWidgets.QLabel('No COMPONENT files inspected.')
        self.status.setWordWrap(True)
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.details = QtWidgets.QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setObjectName('componentProbeDetails')
        layout.addWidget(self.details, 1)
        boundary = QtWidgets.QLabel(
            'Parsed: Python function signatures and source locations. Headers, documents and libraries are listed only.\n'
            'Not established: units, safe ranges, return codes or supported devices.\n'
            'Device verification pending: availability, current values and operating limits. '
            'Use Device capabilities for driver-reported information; source declarations are not measurements.')
        boundary.setWordWrap(True)
        layout.addWidget(boundary)
        self.file_button.clicked.connect(self._choose_file)
        self.folder_button.clicked.connect(self._choose_folder)
        self.inspect_button.clicked.connect(self.inspect)
        self.path.textChanged.connect(self._invalidate)

    def _choose_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Select COMPONENT source file', self.path.text(),
            'COMPONENT material (*.py *.h *.hpp *.c *.cpp *.md *.txt *.pdf );;All files (*)')
        if path:
            self.path.setText(path)

    def _choose_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select COMPONENT source folder', self.path.text())
        if path:
            self.path.setText(path)

    def _invalidate(self):
        self.inspection = None
        self.details.clear()
        self.status.setText('Selection changed. Inspect files to update the results.')

    def inspect(self):
        if self._job is not None:
            return
        path = self.path.text().strip()
        if not path:
            self.status.setText('Choose an COMPONENT source file or folder first.')
            return
        self._invalidate()
        self.status.setText('Inspecting source files…')
        for control in (self.path, self.file_button, self.folder_button, self.inspect_button):
            control.setEnabled(False)
        self._job = _InspectionJob(path)
        self._job.signals.finished.connect(self._finished)
        QtCore.QThreadPool.globalInstance().start(self._job)

    @QtCore.Slot(object, str)
    def _finished(self, result, error):
        self._job = None
        for control in (self.path, self.file_button, self.folder_button, self.inspect_button):
            control.setEnabled(True)
        if error or not result['source_available']:
            message = error or 'The selected path is unavailable.'
            self.status.setText('Inspection failed: ' + message)
            self.reportReady.emit(dict(tool=self.tool, status='Failed', source='offline COMPONENT files',
                                      source_path=self.path.text(), error=message))
            return
        self.inspection = result
        lines = []
        failed = 0
        for file in result['files']:
            if file['parse_error']:
                failed += 1
                lines.append(f"NOT PARSED — {file['path']}: {file['parse_error']}")
            elif not file['definitions']:
                lines.append(f"PARSED — {file['path']}: no function declarations")
            for entry in file['definitions']:
                lines.append(f"{file['path']}:{entry['line']}  {entry['symbol']}({entry['signature']})")
        for key, label in (('documents', 'DOCUMENT — not parsed'), ('native_files', 'LIBRARY — not loaded')):
            lines.extend(f'{label}: {path}' for path in result[key])
        self.details.setPlainText('\n'.join(lines) or 'No supported source declarations found.')
        self.status.setText(f"Parsed {len(result['files']) - failed} Python file(s); {failed} could not be parsed. "
                            'Device verification pending.')
        self.reportReady.emit(dict(tool=self.tool, status='Partial' if failed else 'Files inspected',
            source='offline COMPONENT files', evidence_level='static_observed', device_verified=False, inspection=result))
