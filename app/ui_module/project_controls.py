"""Profile and project operations are restricted to an idle desktop."""
import json
import os
import platform
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path

from PySide6 import QtCore, QtWidgets as W, QtGui
import db_projects as projects
from config.application_paths import CACHE_ROOT, STATE_ROOT, PRESSURE_TEMPLATES_ROOT, CALIBRATIONS_ROOT
from config.product_version import PRODUCT_VERSION


def public_report(operation, error_code):
    """Closed vocabulary. No diagnostic dictionaries, paths or exception text."""
    packages = {}
    for package in ("numpy", "opencv-python", "PySide6", "psutil"):
        try:
            version = metadata.version(package)
        except Exception:
            version = None
        packages[package] = version if isinstance(version,str) and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){1,3}",version) else "unknown"
    return json.dumps({
        "product":"DATASET BUILDER", "version":PRODUCT_VERSION,
        "os":{"win32":"Windows","darwin":"macOS","linux":"Linux"}.get(sys.platform,"other"),
        "python":platform.python_version(), "packages":packages,
        "operation":operation if type(operation) is str and operation in OPERATIONS else "Other",
        "issue":error_code if type(error_code) is str and error_code in ISSUES else "Other"
    }, indent=2)


OPERATIONS = ("Startup","Prepare","Capture","Analysis","Video compression","Other")
ISSUES = ("Missing dependency","Access denied","Invalid input","Timeout","Unexpected exit","Other")


def preview(parent):
    dlg = W.QDialog(parent)
    dlg.setWindowTitle("Public diagnostic report · preview")
    layout = W.QVBoxLayout(dlg)
    op, issue = W.QComboBox(), W.QComboBox()
    op.addItems(OPERATIONS)
    issue.addItems(ISSUES)
    body = W.QPlainTextEdit()
    body.setReadOnly(True)
    body.setMinimumSize(430,330)
    def update():
        body.setPlainText(public_report(op.currentText(),issue.currentText()))
    def save():
        path,_ = W.QFileDialog.getSaveFileName(dlg,"Save locally","diagnostics.json","JSON (*.json)")
        if path:
            try:
                with Path(path).open("x", encoding="utf-8",newline="\n") as f:
                    f.write(body.toPlainText())
                dlg.accept()
            except OSError as exc:
                W.QMessageBox.warning(dlg,"Choose a new file",str(exc))
    op.currentIndexChanged.connect(update)
    issue.currentIndexChanged.connect(update)
    button = W.QPushButton("Save locally…")
    button.clicked.connect(save)
    for w in (op,issue,body,button):
        layout.addWidget(w)
    update()
    dlg.exec()


def attach(window, profile, host):
    page = W.QWidget()
    tabs = window.settings_page.settings_sections
    tabs.addTab(page, "Project")
    box = W.QVBoxLayout(page)
    title = W.QLabel()
    title.setTextFormat(QtCore.Qt.TextFormat.PlainText)
    title.setWordWrap(True)
    title.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    box.addWidget(title)
    from runtime_module.deployment import vision_label
    box.addWidget(W.QLabel(f"Vision · {vision_label()}"))
    status = W.QLabel()
    status.setWordWrap(True)
    status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
    prefs = QtCore.QSettings(str(profile/"media.ini"),QtCore.QSettings.Format.IniFormat)
    def idle():
        return not (host.occupancy_reason() or host._offline_queue_running() or host.storage_guard.session_owned)
    def output():
        from config.application_paths import product_path_text
        text = window.prepare_page.output_root.text().strip()
        if not text:
            raise ValueError("Choose an output folder in Prepare.")
        return Path(product_path_text(text))
    def refresh():
        path = output()
        volume = next((p for p in [path,*path.parents] if p.is_dir()),None)
        if volume is None:
            raise ValueError(f"Output unavailable: {path}")
        space = shutil.disk_usage(volume).free
        title.setText(f"Profile   {profile}\nOutput   {path}\nFree   {space/2**30:.1f} GiB\nCache   {CACHE_ROOT}")
    def browse(path):
        if not path.is_dir() or not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path))):
            raise OSError(f"Folder unavailable: {path}")
    def action(text, fn):
        def run():
            try:
                if not idle():
                    raise RuntimeError("Finish active operations first.")
                status.clear()
                fn()
            except Exception as exc:
                status.setText(str(exc))
        button = W.QPushButton(text)
        button.clicked.connect(run)
        box.addWidget(button)
    def switch():
        choice = projects.choose_project(window)
        if not choice:
            return
        mode, root = choice
        if not idle():
            raise RuntimeError("Finish active operations first.")
        if window.close():
            projects.restart = ("--project",str(root)) if root else (mode,)
    def manage():
        from ui_module.video_manager import VideoManagerDialog
        path = output()
        if not path.is_dir():
            raise ValueError("Output folder not available. Check Prepare.")
        VideoManagerDialog(path,window,is_idle=idle,auto_enabled=prefs.value("auto",False,type=bool),
                           on_auto_changed=lambda value:prefs.setValue("auto",bool(value))).exec()
    def auto(path):
        if prefs.value("auto",False,type=bool) and idle():
            from ui_module.video_manager import start_auto_compression
            try:
                start_auto_compression(path,window,is_idle=idle,on_finished=status.setText)
            except Exception as exc:
                status.setText(str(exc))
    host.post_session = auto
    def clear():
        QtGui.QPixmapCache.clear()
        status.setText("Image memory cache cleared. No files were removed.")
    action("New, open or recent project…",switch)
    action("Check storage",refresh)
    action("Open results",lambda:browse(output()))
    action("Pressure templates",lambda:browse(PRESSURE_TEMPLATES_ROOT))
    action("Calibrations",lambda:browse(CALIBRATIONS_ROOT))
    action("Open local cache",lambda:browse(CACHE_ROOT))
    action("Clear image memory cache",clear)
    action("UI video compression…",manage)
    action("Preview public diagnostic report…",lambda:preview(window))
    box.addWidget(status)
    box.addStretch()
    try:
        if projects.active:
            projects.remember(projects.active)
            window.setWindowTitle("DATASET BUILDER · "+projects.active.name)
        refresh()
    except (ValueError,OSError) as exc:
        status.setText(str(exc))
