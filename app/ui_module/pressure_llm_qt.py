"""Shared Studio draft import and pressure-review dialogs."""
from copy import deepcopy
import json
from pathlib import Path

from PySide6 import QtWidgets
from automation_module.sequences.pressure_llm import draft_specification, inspect_draft
from automation_module.sequences.pressure_review import REVIEW_KEY, expected_bounds, review_pressures, review_text


class PressureDraftDialog(QtWidgets.QDialog):
    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import LLM draft")
        self.setObjectName("pressureDraftDialog")
        self.resize(820, 660)
        self.document = deepcopy(document)
        self.candidate = None
        self.report = {}
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.copy_requirements = QtWidgets.QPushButton("Copy generation requirements")
        self.load_file = QtWidgets.QPushButton("Open draft JSON…")
        row.addWidget(self.copy_requirements)
        row.addWidget(self.load_file)
        layout.addLayout(row)
        self.input = QtWidgets.QPlainTextEdit()
        self.input.setPlaceholderText("Paste the JSON draft from your LLM")
        layout.addWidget(self.input, 2)
        row = QtWidgets.QHBoxLayout()
        self.check = QtWidgets.QPushButton("Check draft")
        self.copy_feedback = QtWidgets.QPushButton("Copy feedback")
        self.copy_feedback.setEnabled(False)
        row.addWidget(self.check)
        row.addWidget(self.copy_feedback)
        row.addStretch()
        layout.addLayout(row)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("Step preview, pressure statistics and any issues appear here")
        layout.addWidget(self.preview, 3)
        self.reviewed = QtWidgets.QCheckBox("I reviewed the steps, pressures and warnings.")
        layout.addWidget(self.reviewed)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.import_button = buttons.addButton("Import draft", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.import_button.setEnabled(False)
        layout.addWidget(buttons)
        self.input.textChanged.connect(self.invalidate)
        self.reviewed.toggled.connect(lambda _: self.import_button.setEnabled(self.candidate is not None and self.reviewed.isChecked()))
        self.copy_requirements.clicked.connect(self._copy_requirements)
        self.load_file.clicked.connect(self.open_file)
        self.check.clicked.connect(self.check_draft)
        self.copy_feedback.clicked.connect(self._copy_feedback)
        buttons.rejected.connect(self.reject)
        self.import_button.clicked.connect(self.accept)

    def _copy_requirements(self):
        QtWidgets.QApplication.clipboard().setText(json.dumps(draft_specification(self.document), ensure_ascii=False, indent=2))

    def _copy_feedback(self):
        QtWidgets.QApplication.clipboard().setText(json.dumps(self.report, ensure_ascii=False, indent=2))

    def invalidate(self):
        self.candidate, self.report = None, {}
        self.preview.clear()
        self.copy_feedback.setEnabled(False)
        self.reviewed.setChecked(False)
        self.import_button.setEnabled(False)

    def open_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open LLM draft", "", "JSON (*.json)")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            self.invalidate()
            self.preview.setPlainText(f"Open failed: {exc}")
            return
        self.input.setPlainText(text)
        self.check_draft()

    def check_draft(self):
        self.reviewed.setChecked(False)
        self.candidate, self.report = inspect_draft(self.input.toPlainText())
        self.copy_feedback.setEnabled(True)
        self.import_button.setEnabled(False)
        lines = []
        if self.report["valid"]:
            lines = self.report["preview"] + ["", self.report["summary"], "", "Run admission checks are still required."]
        lines += [f"{i['severity'].upper()} {i.get('path', '')}: {i['message']}" for i in self.report["issues"]]
        self.preview.setPlainText("\n".join(lines))

    def accept(self):
        if self.candidate is not None and self.reviewed.isChecked():
            super().accept()


class PressureReviewDialog(QtWidgets.QDialog):
    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pressure review")
        self.setObjectName("pressureReviewDialog")
        self.resize(830, 480)
        self.document = deepcopy(document)
        self.result_metadata = None
        self.fields = {}
        layout = QtWidgets.QVBoxLayout(self)
        label = QtWidgets.QLabel("Expected ranges are review reminders. Device safety limits remain enforced.")
        label.setWordWrap(True)
        layout.addWidget(label)
        grid = QtWidgets.QGridLayout()
        for col, text in enumerate(("Channel", "Expected minimum (mbar)", "Expected maximum (mbar)")):
            grid.addWidget(QtWidgets.QLabel(text), 0, col)
        try:
            bounds = expected_bounds(document)
        except ValueError:
            bounds = {}
        for row, c in enumerate(document.channel_configuration().channels, 1):
            grid.addWidget(QtWidgets.QLabel(c.display_name), row, 0)
            fields = []
            for col, key in enumerate(("min", "max"), 1):
                field = QtWidgets.QLineEdit()
                field.setPlaceholderText("Not set")
                if c.channel_id in bounds:
                    field.setText(f"{bounds[c.channel_id][key]:g}")
                grid.addWidget(field, row, col)
                fields.append(field)
            self.fields[c.channel_id] = fields
        layout.addLayout(grid)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 1)
        self.error = QtWidgets.QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.apply_button = buttons.addButton("Apply ranges", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.rejected.connect(self.reject)
        self.apply_button.clicked.connect(self.accept)
        layout.addWidget(buttons)
        for fields in self.fields.values():
            for field in fields:
                field.textChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.result_metadata = None
        self.apply_button.setEnabled(False)
        try:
            bounds = {}
            for channel, (low, high) in self.fields.items():
                values = (low.text().strip(), high.text().strip())
                if not any(values):
                    continue
                if not all(values):
                    raise ValueError(f"{channel}: enter both minimum and maximum, or leave both empty")
                bounds[channel] = dict(min=float(values[0]), max=float(values[1]))
            self.document.metadata[REVIEW_KEY] = dict(version=1, expected_bounds_mbar=bounds)
            report = review_pressures(self.document)
        except (ValueError, TypeError, KeyError) as exc:
            self.preview.clear()
            self.error.setText(str(exc))
            return
        self.error.clear()
        self.preview.setPlainText(review_text(report) + "\n\n" + "\n".join(i["message"] for i in report["warnings"]))
        self.result_metadata = deepcopy(self.document.metadata[REVIEW_KEY])
        self.apply_button.setEnabled(True)

    def accept(self):
        if self.result_metadata is not None:
            super().accept()
