"""Review's run history. Filesystem work stays off the presentation thread."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from PySide6 import QtCore, QtWidgets

from data_module.run_trace_review import list_sessions, legacy_sessions, summary, support_preview, export_preview, display_state
from runtime_module.run_traceability import atomic_json


def install_review_tabs(review: QtWidgets.QWidget, records: QtWidgets.QWidget) -> QtWidgets.QTabWidget:
    """Move the session content and its widget ownership into a tab page."""
    outer = review.layout()
    # Keep the common page heading above both tabs, with the same outer inset.
    first = outer.itemAt(0)
    heading = outer.takeAt(0) if first is not None and first.layout() is not None else None
    session = QtWidgets.QWidget()
    session.setObjectName('reviewSessionPage')
    content = QtWidgets.QVBoxLayout(session)
    content.setContentsMargins(16, 12, 16, 12)
    content.setSpacing(14)
    while outer.count():
        item = outer.takeAt(0)
        widget = item.widget()
        nested = item.layout()
        if widget is not None:
            content.addWidget(widget)
        elif nested is not None:
            content.addLayout(nested)
        else:
            content.addItem(item)
    tabs = QtWidgets.QTabWidget()
    tabs.setObjectName('reviewTabs')
    tabs.addTab(records, 'Run records')
    tabs.addTab(session, 'Current session / Offline')
    if heading is not None:
        outer.addItem(heading)
    outer.addWidget(tabs)
    return tabs


class _Result(QtCore.QObject):
    ready = QtCore.Signal(object, str)


class _ReadJob(QtCore.QRunnable):
    def __init__(self, function, receiver):
        super().__init__()
        self.function, self.receiver = function, receiver

    def run(self):
        try:
            self.receiver.ready.emit(self.function(), '')
        except Exception as exc:
            self.receiver.ready.emit(None, f'{type(exc).__name__}: {exc}')


class RunTraceReviewPage(QtWidgets.QWidget):
    def __init__(self, trace: Any, settings_root: Path, parent=None):
        super().__init__(parent)
        self.setObjectName('runTraceReview')
        self.trace, self.settings_root = trace, settings_root
        self.records: list[dict] = []
        self._busy = False
        self._legacy = False
        self._callback = None
        self._result = _Result(self)
        self._result.ready.connect(self._completed)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        self.health = QtWidgets.QLabel()
        self.health.setWordWrap(True)
        layout.addWidget(self.health)
        row = QtWidgets.QHBoxLayout()
        self.root = QtWidgets.QLineEdit(str(trace.root))
        self.root.setObjectName('traceRoot')
        browse = QtWidgets.QPushButton('Browse records...')
        browse.setObjectName('traceBrowse')
        browse.clicked.connect(self._browse)
        self.save_root = QtWidgets.QPushButton('Use on next launch')
        self.save_root.setObjectName('traceSaveRoot')
        self.save_root.clicked.connect(self._save_root)
        row.addWidget(self.root, 1); row.addWidget(browse); row.addWidget(self.save_root)
        layout.addLayout(row)
        search = QtWidgets.QHBoxLayout()
        self.query = QtWidgets.QLineEdit()
        self.query.setObjectName('traceQuery')
        self.query.setPlaceholderText('Search date, run ID, build ID or experiment identity')
        self.refresh = QtWidgets.QPushButton('Refresh / Search')
        self.refresh.setObjectName('traceRefresh')
        self.refresh.clicked.connect(self.reload)
        self.query.returnPressed.connect(self.reload)
        self.same_build = QtWidgets.QPushButton('Same build')
        self.same_build.setObjectName('traceSameBuild')
        self.same_build.clicked.connect(self._same_build)
        legacy = QtWidgets.QPushButton('Browse legacy data...')
        legacy.clicked.connect(self._browse_legacy)
        search.addWidget(self.query, 1); search.addWidget(self.refresh); search.addWidget(self.same_build); search.addWidget(legacy)
        layout.addLayout(search)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setObjectName('traceHistory')
        self.table.setHorizontalHeaderLabels(['Session ID', 'Version / Build', 'End status', 'Evidence status'])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.table, 1)
        self.detail = QtWidgets.QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setObjectName('traceSummary')
        layout.addWidget(self.detail, 2)
        actions = QtWidgets.QHBoxLayout()
        self.redacted = QtWidgets.QCheckBox('Redact paths and identities')
        self.redacted.setChecked(True)
        self.events = QtWidgets.QCheckBox('Include events (4 MB limit; truncation marked)')
        self.preview = QtWidgets.QPushButton('Preview export...')
        self.preview.setObjectName('tracePreviewExport')
        self.preview.clicked.connect(self._preview)
        actions.addWidget(self.redacted); actions.addWidget(self.events); actions.addStretch(); actions.addWidget(self.preview)
        layout.addLayout(actions)
        self.message = QtWidgets.QLabel('Read-only view. Record status and scientific validity are assessed separately.')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._health)
        self._timer.start()
        self._health()

    def _health(self):
        state = self.trace.status()
        self.health.setText(f"Current trace: {display_state(state['evidence_state'])} · Queued {state['queue_depth']} · Rejected {state['rejected']}\nCurrent directory: {state['root']}" +
            ('\nTrace errors: ' + '; '.join(state['errors']) if state['errors'] else ''))

    def _work(self, fn, callback):
        if self._busy:
            return
        self._busy = True
        self._callback = callback
        self.message.setText('Reading or saving in the background...')
        QtCore.QThreadPool.globalInstance().start(_ReadJob(fn, self._result))

    @QtCore.Slot(object, str)
    def _completed(self, value, error):
        self._busy = False
        callback, self._callback = self._callback, None
        self.message.setText(error or 'Done. Missing historical information remains unknown; filenames and times are not used to infer it.')
        if not error and callback:
            callback(value)

    def reload(self):
        root, query = Path(self.root.text()).expanduser(), self.query.text()
        legacy = self._legacy
        self._work(lambda: legacy_sessions(root) if legacy else list_sessions(root, query), self._rows)

    def _rows(self, records):
        self.records = records
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            software = record.get('software', {})
            values = [record.get('session_id'), software.get('product_version', 'Unknown') + ' / ' + software.get('build_id', 'Unknown')[:12],
                display_state(record.get('state', 'Unknown')), display_state(record.get('evidence_state', 'Unknown'))]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QtWidgets.QTableWidgetItem(str(value)))
        if records:
            self.table.selectRow(0)
            # Reload may keep row 0 selected, so Qt emits no selection change.
            self._selected()
        else:
            self.detail.setPlainText('No records match this directory or query. This does not mean the run passed.')

    def _record(self):
        row = self.table.currentRow()
        return self.records[row] if 0 <= row < len(self.records) else None

    def _selected(self):
        record = self._record()
        self.detail.setPlainText(summary(record) if record else '')

    def _same_build(self):
        record = self._record()
        build = (record or {}).get('software', {}).get('build_id')
        if build and build != 'unknown':
            self.query.setText(build)
            self.reload()
        else:
            self.message.setText('This record has no build identity; a reliable build lookup is unavailable.')

    def _browse(self):
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select run record directory', self.root.text())
        if chosen:
            self.root.setText(chosen); self._legacy = False; self.reload()

    def _browse_legacy(self):
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, 'Browse legacy data (original files unchanged)', self.root.text())
        if chosen:
            self.root.setText(chosen); self._legacy = True; self.reload()

    def _save_root(self):
        path = Path(self.root.text()).expanduser()
        if not path.is_absolute():
            self.message.setText('Enter an absolute directory path or use Browse.'); return
        if QtWidgets.QMessageBox.question(self, 'Change the record directory for the next launch',
                f'Next launch will record to: {path}\nThe current run keeps its directory. Historical files will not be moved.') != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._work(lambda: atomic_json(self.settings_root / 'run_trace_preferences.json', {'root': str(path)}), lambda _: None)

    def _preview(self):
        record = self._record()
        if record:
            redacted, events = self.redacted.isChecked(), self.events.isChecked()
            self._work(lambda: support_preview(record, redacted=redacted, include_events=events), self._show_preview)

    def _show_preview(self, files):
        dialog = QtWidgets.QDialog(self)
        dialog.setObjectName('traceExportDialog')
        dialog.setWindowTitle('Diagnostic preview (save displayed content; no upload)')
        dialog.resize(900, 620)
        layout = QtWidgets.QVBoxLayout(dialog)
        tabs = QtWidgets.QTabWidget()
        for name, content in files.items():
            view = QtWidgets.QPlainTextEdit(content)
            view.setReadOnly(True)
            tabs.addTab(view, name)
        layout.addWidget(tabs)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            chosen = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select export parent directory', self.root.text())
            if chosen:
                self._work(lambda: export_preview(Path(chosen), files),
                           lambda path: self.message.setText('Exported: ' + str(path)))
