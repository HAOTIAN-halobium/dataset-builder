"""Saved device checks and descriptor-only pump inspection."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from PySide6 import QtCore, QtGui, QtWidgets


class DeviceDiagnosticReportsPage(QtWidgets.QWidget):
    persistenceChanged = QtCore.Signal(str, str)

    def __init__(self):
        super().__init__()
        self.root = None
        self.trace = None
        self.activity_getter = None
        self._busy = False
        self._job = None
        self._last_report_state = None
        self._last_persistence = None
        self.records = []
        self.setProperty('shellFormSurface', True)
        layout = QtWidgets.QVBoxLayout(self)
        title = QtWidgets.QLabel('Diagnostic reports')
        title.setObjectName('productTitle')
        layout.addWidget(title)
        layout.addWidget(QtWidgets.QLabel('Diagnostics for each run, plus standalone device checks.'))
        self.writer_status = QtWidgets.QLabel('')
        self.writer_status.setWordWrap(True)
        layout.addWidget(self.writer_status)
        self.status = QtWidgets.QLabel('Report folder has not been configured.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        commands = QtWidgets.QHBoxLayout()
        refresh = QtWidgets.QPushButton('Refresh reports')
        refresh.clicked.connect(self.refresh)
        self.open_folder = QtWidgets.QPushButton('Open report folder')
        self.open_folder.clicked.connect(self._open_folder)
        commands.addWidget(refresh)
        commands.addWidget(self.open_folder)
        self.export_button = QtWidgets.QPushButton('Export selected report…')
        self.export_button.clicked.connect(self._export)
        self.export_button.setEnabled(False)
        commands.addWidget(self.export_button)
        layout.addLayout(commands)
        self.query = QtWidgets.QLineEdit()
        self.query.setPlaceholderText('Filter by run ID, date or device check')
        self.query.textChanged.connect(self._filter)
        layout.addWidget(self.query)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName('diagnosticReportList')
        self.list.currentRowChanged.connect(self._select)
        self.detail = QtWidgets.QPlainTextEdit()
        self.detail.setObjectName('diagnosticReportDetail')
        self.detail.setReadOnly(True)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.detail, 2)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def configure_trace(self, trace, activity_getter=None):
        self.trace, self.activity_getter = trace, activity_getter

    def _poll(self):
        if not self.isVisible() or self.trace is None:
            return
        status = self.update_writer_status()
        report_state = (status.get('session_id'), status.get('written'), status.get('closed'),
                        status.get('rejected'), tuple(status.get('errors', [])))
        if not self._busy and report_state != self._last_report_state:
            self._last_report_state = report_state
            self.refresh()

    def update_writer_status(self):
        if self.trace is None:
            return {}
        status = self.trace.status()
        errors = status.get('errors', [])
        self.writer_status.setText(
            'Diagnostic saving incomplete: ' + '; '.join(errors) if errors or status.get('rejected') else
            f"Saved events: {status.get('written', 0)} · pending: {status.get('queue_depth', 0)}")
        state = 'SAVE FAILED' if errors or status.get('rejected') else 'SAVING' if status.get('queue_depth') else 'AVAILABLE'
        if state != self._last_persistence:
            self._last_persistence = state
            self.persistenceChanged.emit(state, self.writer_status.text())
        return status

    def configure(self, root):
        root = Path(root)
        if root != self.root:
            self.root = root
            self.refresh()

    def record(self, report):
        value = {'created_at': datetime.now(timezone.utc).isoformat(), **report}
        if self.trace is not None:
            activity_id = self.activity_getter() if self.activity_getter else ''
            accepted = self.trace.event('diagnostics', 'device_diagnostic', activity_id=activity_id, report=value)
            self.status.setText('Report queued for saving.' if accepted else 'Report could not be queued; check diagnostic saving status.')
            return accepted
        try:
            if self.root is None:
                raise OSError('Report folder has not been configured')
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / ('device_check_' + uuid4().hex + '.json')
            from runtime_module.run_traceability import atomic_json
            value['association'] = 'standalone'
            atomic_json(path, json.loads(json.dumps(value, default=str)))
            self.refresh()
            self.status.setText(f'Report saved: {path.name}')
            return True
        except (OSError, TypeError, ValueError) as exc:
            self.status.setText(f'Report not saved: {exc}')
            self.detail.setPlainText(json.dumps(value, indent=2, default=str))
            return False

    def refresh(self):
        if self._busy:
            return
        if self.trace is not None:
            from runtime_module.run_diagnostic_summary import list_diagnostic_reports
            self._start_job(lambda: list_diagnostic_reports(self.root, self.trace.root), self._read_completed)
            return
        from runtime_module.run_diagnostic_summary import list_diagnostic_reports
        self._read_completed(list_diagnostic_reports(self.root), '')

    def _read_completed(self, result, error):
        if error:
            self.status.setText('Reports could not be read: ' + error)
            return
        selected = self.records[self.list.currentRow()][0] if 0 <= self.list.currentRow() < len(self.records) else None
        self.list.clear()
        self.detail.clear()
        self.records, failures = result
        for _, value in self.records:
            identity = value.get('identities', {}).get('dataset_run_id') or value.get('activity_id') or 'Standalone device check'
            state = 'End not recorded' if value['status'] == 'open' else value['status']
            if self.activity_getter and value.get('activity_id') == self.activity_getter() and value['status'] == 'open':
                state = 'Running · latest saved snapshot'
            if value.get('recording_evidence', {}).get('state') == 'partial':
                state += ' · Recording incomplete'
            self.list.addItem(f"{value['created_at']} · {identity} · {state} · {value['tool']}")
        self.status.setText('\n'.join(failures) if failures else
                            f'{len(self.records)} saved report(s)' if self.records else 'No device reports saved yet.')
        self.open_folder.setEnabled(bool(self.records or (self.root and self.root.is_dir())))
        if self.records:
            index = next((i for i, (path, _) in enumerate(self.records) if path == selected), 0)
            self.list.setCurrentRow(index)
        self._filter()

    def _filter(self):
        query = self.query.text().casefold().strip()
        for row in range(self.list.count()):
            self.list.item(row).setHidden(query not in self.list.item(row).text().casefold())

    def _start_job(self, function, callback):
        from ui_module.run_trace_review_qt import _ReadJob, _Result
        self._busy = True
        self._callback = callback
        self._result = _Result()
        self._result.ready.connect(self._job_completed)
        self._result.ready.connect(self._result.deleteLater)
        self._job = _ReadJob(function, self._result)
        QtCore.QThreadPool.globalInstance().start(self._job)

    def _job_completed(self, result, error):
        self._busy = False
        callback = self._callback
        callback(result, error)

    def _export(self):
        row = self.list.currentRow()
        if self._busy or not 0 <= row < len(self.records):
            return
        target = QtWidgets.QFileDialog.getExistingDirectory(self, 'Export diagnostic report')
        if target:
            from runtime_module.run_diagnostic_summary import export_diagnostic_report
            source = self.records[row][0]
            self._start_job(lambda: export_diagnostic_report(source, target), self._export_completed)

    def _export_completed(self, result, error):
        self.status.setText('Export failed: ' + error if error else f'Exported: {result}')

    def _select(self, row):
        self.export_button.setEnabled(0 <= row < len(self.records))
        if 0 <= row < len(self.records):
            path, value = self.records[row]
            self.detail.setPlainText(str(path) + '\n\n' + json.dumps(value, indent=2, ensure_ascii=False))

    def _open_folder(self):
        row = self.list.currentRow()
        folder = self.records[row][0].parent if 0 <= row < len(self.records) else self.root
        if folder and folder.is_dir():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder)))


class PumpProbePage(QtWidgets.QWidget):
    reportReady = QtCore.Signal(object)
    adapterRequested = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self._evidence_getter = None
        layout = QtWidgets.QVBoxLayout(self)
        title = QtWidgets.QLabel('Pump Probe')
        title.setObjectName('productTitle')
        layout.addWidget(title)
        lead = QtWidgets.QLabel('Inspect the capabilities retained by Discover. Repeat Discover to refresh the device information.')
        lead.setWordWrap(True)
        layout.addWidget(lead)
        self.status = QtWidgets.QLabel('Discover a pressure controller in Prepare first.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.read_button = QtWidgets.QPushButton('Read discovered capabilities')
        self.read_button.clicked.connect(self.probe)
        self.read_button.setEnabled(False)
        layout.addWidget(self.read_button)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(('Channel', 'Capability', 'Access', 'Unit', 'Range', 'Source'))
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.setWordWrap(True)
        layout.addWidget(self.table, 1)
        prepare = QtWidgets.QPushButton('Prepare a pump adapter from COMPONENT files…')
        prepare.clicked.connect(self.adapterRequested.emit)
        layout.addWidget(prepare)
        from ui_module.component_source_probe_qt import ComponentSourceProbePanel
        device_page = QtWidgets.QWidget()
        device_layout = QtWidgets.QVBoxLayout(device_page)
        while layout.count() > 1:
            item = layout.takeAt(1)
            device_layout.addWidget(item.widget(), 1 if item.widget() is self.table else 0)
        self.tabs = QtWidgets.QTabWidget()
        self.component_probe = ComponentSourceProbePanel('Pump Probe')
        self.component_probe.reportReady.connect(self.reportReady.emit)
        self.tabs.addTab(self.component_probe, 'COMPONENT files')
        self.tabs.addTab(device_page, 'Device capabilities')
        layout.addWidget(self.tabs, 1)

    def bind(self, getter):
        self._evidence_getter = getter
        self.read_button.setEnabled(True)

    def probe(self):
        self.table.setRowCount(0)
        evidence = self._evidence_getter() if self._evidence_getter else None
        if evidence is None or evidence.descriptor is None:
            self.status.setText('No discovered pump information. Discover the selected controller in Prepare first.')
            return
        descriptor = evidence.descriptor
        capabilities = {c.canonical_key: c for c in descriptor.capabilities}
        rows = []
        for channel in evidence.pump_channels:
            for label, key in (('Target pressure', channel.setpoint_capability_key), ('Actual pressure', channel.actual_readback_capability_key)):
                if key is None:
                    rows.append((channel.display_name, 'Actual pressure', 'Not declared', 'Unknown', 'Unknown', 'Discover descriptor'))
                    continue
                cap = capabilities.get(key)
                rows.append((channel.display_name, f'{label} ({key})',
                    ('Unavailable' if not cap.available else '/'.join(s for s, yes in (('Read', cap.readable), ('Write', cap.writable)) if yes)) if cap else 'Not declared',
                    cap.unit or 'Unknown' if cap else 'Unknown',
                    f'{cap.minimum if cap.minimum is not None else "Unknown"} … {cap.maximum if cap.maximum is not None else "Unknown"}' if cap else 'Unknown',
                    cap.constraint_provenance or 'Not declared' if cap else 'Not declared'))
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                cell = QtWidgets.QTableWidgetItem(str(text))
                cell.setToolTip(str(text))
                self.table.setItem(i, j, cell)
        self.table.resizeRowsToContents()
        self.status.setText(f'{descriptor.vendor} {descriptor.model} · {len(evidence.pump_channels)} channel(s) · retained discovery information')
        self.reportReady.emit({'tool': 'Pump Probe', 'status': 'Capabilities read',
            'source': 'retained Discover descriptor; no device command issued',
            'descriptor': asdict(descriptor), 'channels': [asdict(c) for c in evidence.pump_channels]})
