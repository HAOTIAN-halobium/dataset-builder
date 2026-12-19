"""Local diagnostics, explicit excerpt selection, and exact export preview."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6 import QtCore, QtWidgets
from runtime_module import adapter_diagnostics as diagnostics


class AssistancePreview(QtWidgets.QDialog):
    def __init__(self, report: dict, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("adapterHelpPreview")
        self.setProperty("shellFormSurface", True)
        self.setWindowTitle("Preview assistance materials")
        self.resize(820, 620)
        self.report = report
        self.excerpts: list[str] = []
        self.editors: dict[str, QtWidgets.QPlainTextEdit] = {}
        self.selections: dict[str, QtWidgets.QCheckBox] = {}
        box = QtWidgets.QVBoxLayout(self)
        note = QtWidgets.QLabel("Local export only. Review and remove private details before sharing; automatic redaction cannot recognize every secret. Edits below are saved exactly as previewed.")
        note.setWordWrap(True)
        box.addWidget(note)
        self.redaction = QtWidgets.QCheckBox("Redact local paths, user/device identifiers and common credentials")
        self.redaction.setChecked(True)
        self.redaction.setObjectName("helpRedact")
        box.addWidget(self.redaction)
        row = QtWidgets.QHBoxLayout()
        self.attach = QtWidgets.QPushButton("Add selected source / log excerpt…")
        self.attach.setObjectName("helpAttach")
        self.first = QtWidgets.QSpinBox(); self.first.setRange(1, 1_000_000); self.first.setPrefix("First line: ")
        self.count = QtWidgets.QSpinBox(); self.count.setRange(1, 80); self.count.setValue(40); self.count.setPrefix("Lines: ")
        row.addWidget(self.attach); row.addWidget(self.first); row.addWidget(self.count)
        box.addLayout(row)
        self.tabs = QtWidgets.QTabWidget()
        box.addWidget(self.tabs, 1)
        self.status = QtWidgets.QLabel("No COMPONENT or log files are attached by default. Changing redaction or adding an excerpt resets preview edits.")
        self.status.setWordWrap(True); self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        box.addWidget(self.status)
        buttons = QtWidgets.QHBoxLayout()
        cancel = QtWidgets.QPushButton("Cancel"); cancel.clicked.connect(self.reject)
        self.save = QtWidgets.QPushButton("Save selected materials…")
        self.save.setObjectName("helpSave"); self.save.clicked.connect(self._save)
        buttons.addStretch(); buttons.addWidget(cancel); buttons.addWidget(self.save)
        box.addLayout(buttons)
        self.attach.clicked.connect(self._attach)
        self.redaction.toggled.connect(self._render)
        self._render()

    def _render(self) -> None:
        selected = {name: control.isChecked() for name, control in self.selections.items()}
        while self.tabs.count():
            widget = self.tabs.widget(0); self.tabs.removeTab(0)
            if widget is not None:
                widget.deleteLater()
        self.editors.clear(); self.selections.clear()
        for name, text in diagnostics.assistance_files(self.report, tuple(self.excerpts), redacted=self.redaction.isChecked()).items():
            page = QtWidgets.QWidget(); layout = QtWidgets.QVBoxLayout(page)
            choose = QtWidgets.QCheckBox("Include " + name); choose.setChecked(selected.get(name, True))
            choose.setObjectName("include_" + name)
            edit = QtWidgets.QPlainTextEdit(text); edit.setObjectName("preview_" + name)
            layout.addWidget(choose); layout.addWidget(edit, 1)
            self.editors[name] = edit; self.selections[name] = choose
            self.tabs.addTab(page, name)

    def _attach(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Select a minimal source or log excerpt", "",
            "Text / source (*.py *.h *.hpp *.c *.cpp *.txt *.log *.md)")
        if not path:
            return
        try:
            if len(self.excerpts) >= 3:
                raise ValueError("At most three excerpts; use a new export for different context.")
            self.excerpts.append(diagnostics.attachment_excerpt(path, self.first.value(), self.count.value()))
            self._render()
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
            self.status.setText("Selected excerpt added and redacted. Review its contents before saving.")
        except (OSError, ValueError, UnicodeError) as exc:
            self.status.setText(str(exc))

    def _save(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Save materials in a new subfolder")
        if not folder:
            return
        try:
            files = {name: editor.toPlainText() for name, editor in self.editors.items() if self.selections[name].isChecked()}
            result = diagnostics.export_preview(folder, files)
            self.status.setText(f"Saved exactly as previewed: {result}\nNothing uploaded. No adapter enabled.")
        except (OSError, ValueError) as exc:
            self.status.setText(f"Not saved: {exc}")


class AdapterDiagnosticsPanel(QtWidgets.QGroupBox):
    def __init__(self, source: Callable[[], str], parent: QtWidgets.QWidget) -> None:
        super().__init__("CHECKED SCOPE / MISSING ITEMS / NEXT STEP", parent)
        self.source = source
        self.report: dict = {}
        self.history: list[dict] = []
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.candidate = QtWidgets.QLineEdit(); self.candidate.setObjectName("diagnosticCandidate")
        self.candidate.setPlaceholderText("Optional: candidate folder to recheck after edits")
        browse = QtWidgets.QPushButton("Browse…"); browse.setObjectName("diagnosticBrowse")
        row.addWidget(QtWidgets.QLabel("Candidate folder (optional)")); row.addWidget(self.candidate, 1); row.addWidget(browse)
        layout.addLayout(row)
        self.summary = QtWidgets.QLabel("Identify a COMPONENT or select a candidate and recheck. Files only; no device connection.")
        self.summary.setWordWrap(True); self.summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.summary)
        self.detail = QtWidgets.QPlainTextEdit(); self.detail.setReadOnly(True)
        self.detail.setObjectName("diagnosticDetails"); self.detail.setMaximumHeight(170)
        layout.addWidget(self.detail)
        actions = QtWidgets.QHBoxLayout()
        self.recheck = QtWidgets.QPushButton("Recheck current files"); self.recheck.setObjectName("diagnosticRecheck")
        self.export = QtWidgets.QPushButton("Preview / export assistance…"); self.export.setObjectName("diagnosticExport")
        self.export.setEnabled(False)
        actions.addWidget(self.recheck); actions.addWidget(self.export); layout.addLayout(actions)
        browse.clicked.connect(self._browse)
        self.candidate.textChanged.connect(self.invalidate)
        self.recheck.clicked.connect(self.refresh)
        self.export.clicked.connect(self._export)

    def _browse(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Select candidate folder", self.candidate.text())
        if path:
            self.candidate.setText(path)

    def invalidate(self) -> None:
        self.export.setEnabled(False)
        self.summary.setText("Inputs changed. Recheck before exporting current conclusions.")
        self.detail.clear()

    def refresh(self) -> None:
        self.export.setEnabled(False)
        try:
            current = diagnostics.diagnose(self.source(), self.candidate.text(), self.report)
            if self.report:
                self.history.append(self.report)
            self.report = current
            stages = current["stages"]
            # Source/mapping work comes before the separate runtime installation check.
            pending = next(f for f in current["findings"]
                           if f["status"] in {"pending", "failed", "not_run"}
                           and f["id"] != "installation")
            self.summary.setText(f"Files: {stages['files']} · Fake COMPONENT: not run · Hardware: not run · Production: not enabled by this tool\nNext: {pending['needed']}")
            ordered = sorted(current["findings"], key=lambda f: (
                f["id"] == "installation", f["status"] not in {"pending", "failed", "not_run"}))
            self.detail.setPlainText("\n\n".join(
                f"{f['title']} · {f['category'].replace('_', ' ')} / {f['status'].replace('_', ' ')}\nNext: {f['needed']}"
                for f in ordered) + "\n\n" + diagnostics.readable(current))
            self.export.setEnabled(True)
        except Exception as exc:
            self.summary.setText(f"Diagnostic could not complete: {exc}. Correct the selected paths and recheck.")

    def _export(self) -> None:
        if self.report and self.export.isEnabled():
            # Earlier snapshots are retained within the structured report, never overwritten.
            report = dict(self.report)
            report["previous_snapshots"] = self.history
            AssistancePreview(report, self).exec()
