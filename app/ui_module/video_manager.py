"""Manual and opt-in post-session processing of the project's UI recordings."""
from __future__ import annotations

from pathlib import Path

from PySide6 import QtCore, QtWidgets

from runtime_module.deferred_ui_video_compressor import (
    INSTALL_HINT,
    QUEUE_FILENAME,
    RETRYABLE_STATUSES,
    DeferredUiVideoCompressor,
    check_tools,
)


_active = False


def is_compressing() -> bool:
    return _active


class _Worker(QtCore.QThread):
    progress = QtCore.Signal(dict)

    def __init__(self, parent, queue, job_ids, replace):
        super().__init__(parent)
        self.queue = queue
        self.job_ids = job_ids
        self.replace = replace
        self.message = ""

    def run(self):
        try:
            if self.job_ids is None:
                ffmpeg, ffprobe = check_tools()
                self.message = f"FFmpeg, libx264 and ffprobe available.\n{ffmpeg}\n{ffprobe}"
                return
            processor = DeferredUiVideoCompressor(
                queue_path=self.queue,
                progress_callback=self.progress.emit,
                replace_original=self.replace,
                cancel_requested=self.isInterruptionRequested,
            )
            results = processor.compress_pending(job_ids=self.job_ids)
            passed = sum(item["status"] == "passed" for item in results)
            failed = len(results) - passed
            self.message = f"{passed} verified · {failed} failed"
            if self.isInterruptionRequested():
                self.message += " · Stopped. Remaining videos stay queued."
            if failed:
                self.message += " · Review the error and retry."
                if any("ffmpeg" in str(r.get("error")).lower() or "ffprobe" in str(r.get("error")).lower()
                       or "libx264" in str(r.get("error")) for r in results):
                    self.message += "\n" + INSTALL_HINT
        except Exception as exc:
            self.message = str(exc)
            if self.job_ids is None:
                self.message += "\n" + INSTALL_HINT


class VideoManagerDialog(QtWidgets.QDialog):
    """Run a selected batch while the shell is idle. Replacement is never saved."""

    def __init__(self, output_dir, parent=None, *, is_idle, auto_enabled=False, on_auto_changed=None):
        super().__init__(parent)
        self.setWindowTitle("UI video compression")
        self.resize(790, 475)
        self.setProperty("shellFormSurface", True)
        self.is_idle = is_idle
        self.queue = Path(output_dir) / QUEUE_FILENAME if output_dir else None
        self.worker = None
        self.automatic = False
        self.jobs = []
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        header = QtWidgets.QHBoxLayout()
        layout.addLayout(header)
        self.count = QtWidgets.QLabel()
        self.count.setObjectName("sectionTitle")
        header.addWidget(self.count, 1)
        self.check = QtWidgets.QPushButton("Check tools")
        self.check.clicked.connect(lambda: self._start(None))
        header.addWidget(self.check)
        self.refresh = QtWidgets.QPushButton("Refresh")
        self.refresh.clicked.connect(self.reload)
        header.addWidget(self.refresh)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["UI recording", "Status", "Attempts", "Output or error"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 260)
        self.table.setColumnWidth(2, 85)
        self.table.itemSelectionChanged.connect(self._selection)
        layout.addWidget(self.table, 1)
        self.auto = QtWidgets.QCheckBox("Compress queued UI videos after a session ends · Keep originals")
        self.auto.setChecked(bool(auto_enabled))
        if on_auto_changed is not None:
            self.auto.toggled.connect(on_auto_changed)
        else:
            self.auto.hide()
        layout.addWidget(self.auto)
        self.replace = QtWidgets.QCheckBox("Replace originals after verification for this batch only")
        layout.addWidget(self.replace)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.progress = QtWidgets.QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        actions = QtWidgets.QHBoxLayout()
        layout.addLayout(actions)
        self.all = QtWidgets.QPushButton("Select pending and failed")
        self.all.clicked.connect(self.table.selectAll)
        actions.addWidget(self.all)
        actions.addStretch()
        self.run = QtWidgets.QPushButton("Compress selected")
        self.run.clicked.connect(self._run_selected)
        actions.addWidget(self.run)
        self.close_button = QtWidgets.QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        self.reload()

    def reload(self):
        self.table.setRowCount(0)
        self.jobs = []
        try:
            if self.queue is None or not self.queue.parent.is_dir():
                raise ValueError("Open an existing project to review its recordings.")
            processor = DeferredUiVideoCompressor(queue_path=self.queue)
            if self.queue.exists():
                self.jobs = processor.queue_snapshot()["jobs"]
            self.jobs.sort(key=lambda job: job.get("enqueued_at_utc", ""), reverse=True)
            self.table.setRowCount(len(self.jobs))
            for row, job in enumerate(self.jobs):
                last = job.get("last_result") or {}
                path = Path(job["source_path"])
                status = job["status"]
                detail = last.get("error") or last.get("metadata_update_error") or last.get("output_path", "")
                if status == "passed" and last.get("replaced_original"):
                    detail = "Replaced original · " + detail
                for column, text in enumerate((path.name, status.title(), job.get("attempt_count", 0), detail)):
                    item = QtWidgets.QTableWidgetItem(str(text))
                    item.setToolTip(str(path) if column == 0 else str(text))
                    if status not in RETRYABLE_STATUSES:
                        item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsSelectable)
                    self.table.setItem(row, column, item)
            self.status.setText(
                "Save verified copies beside the originals as *_H264.mp4."
                if self.jobs else "Completed UI recordings will appear here."
            )
        except Exception as exc:
            self.jobs = []
            self.table.setRowCount(0)
            self.status.setText(str(exc))
        pending = sum(job["status"] in RETRYABLE_STATUSES for job in self.jobs)
        self.count.setText(f"UI videos  ·  {pending} queued  /  {len(self.jobs)} total")
        self.all.setEnabled(bool(pending))
        self._selection()

    def _selected(self):
        return [self.jobs[index.row()] for index in self.table.selectionModel().selectedRows()
                if index.row() < len(self.jobs) and self.jobs[index.row()]["status"] in RETRYABLE_STATUSES]

    def _selection(self):
        selected = self._selected()
        self.replace.setChecked(False)
        self.replace.setEnabled(bool(selected))
        self.run.setEnabled(bool(selected))
        label = "Retry" if selected and all(j["status"] == "failed" for j in selected) else "Compress"
        self.run.setText(f"{label} selected ({len(selected)})")

    def _run_selected(self):
        selected = {job["job_id"] for job in self._selected()}
        if selected:
            self._start(selected)

    def _start(self, job_ids):
        global _active
        if _active or not self.is_idle():
            self.status.setText("Wait for capture and processing to finish before continuing.")
            return False
        self.worker = _Worker(self, self.queue, job_ids, self.replace.isChecked() and not self.automatic)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finished)
        for control in (self.check, self.table, self.refresh, self.auto, self.replace, self.all, self.run):
            control.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText("Checking tools…" if job_ids is None else "Preparing UI videos…")
        self.close_button.setText("Stop after current file")
        self.close_button.setEnabled(job_ids is not None)
        _active = True
        self.worker.start()
        return True

    def _progress(self, event):
        if event["phase"] == "file_start":
            self.progress.setRange(0, event["total"])
            self.progress.setValue(event["current"] - 1)
            self.status.setText(f"{event['current']} / {event['total']}  ·  {event['filename']}")
        elif event["phase"] == "file_done":
            self.progress.setValue(event["current"])

    def _finished(self):
        global _active
        self.worker.wait()
        message = self.worker.message
        self.worker.deleteLater()
        self.worker = None
        _active = False
        self.progress.hide()
        if self.automatic:
            self.status.setText(message)
            self.accept()
            return
        for control in (self.check, self.table, self.refresh, self.auto, self.close_button):
            control.setEnabled(True)
        self.close_button.setText("Close")
        self.reload()
        self.status.setText(message)

    def reject(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.close_button.setEnabled(False)
            self.close_button.setText("Stopping…")
            return
        super().reject()

    def done(self, result):
        if self.worker is None:
            super().done(result)

    def exec(self):
        try:
            return super().exec()
        finally:
            if self.worker is not None:
                # Even application shutdown must join the worker before releasing the dialog.
                self.worker.requestInterruption()
                self.worker.wait()
                self._finished()


def start_auto_compression(output_dir, parent, *, is_idle, on_finished=None) -> bool:
    """Call only after capture cleanup and an explicit opt-in from the user."""
    if is_compressing() or not is_idle():
        return False
    dialog = VideoManagerDialog(output_dir, parent, is_idle=is_idle)
    try:
        ids = {job["job_id"] for job in dialog.jobs if job["status"] in RETRYABLE_STATUSES}
        if not ids:
            if on_finished:
                on_finished(dialog.status.text())
            return False
        dialog.automatic = True
        dialog.replace.hide()
        if not dialog._start(ids):
            return False
        dialog.exec()
        if on_finished:
            on_finished(dialog.status.text())
        return True
    finally:
        dialog.deleteLater()
