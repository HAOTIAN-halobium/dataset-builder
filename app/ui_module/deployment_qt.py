"""Launch choices and on-demand diagnostics outside the acquisition loop."""
from PySide6 import QtWidgets, QtCore
from runtime_module.deployment import DEMO_POINT_SECONDS, EXAMPLE, environment_report


def welcome():
    dialog = QtWidgets.QDialog()
    dialog.setWindowTitle("DATASET BUILDER")
    box = QtWidgets.QVBoxLayout(dialog)
    box.setContentsMargins(24, 22, 24, 22)
    box.setSpacing(12)
    box.addWidget(QtWidgets.QLabel("<h2>Start with DATASET BUILDER</h2>"))
    for index, text in enumerate(("Simulate an experiment", "Prepare laboratory devices", "Analyze a recording"), 1):
        button = QtWidgets.QPushButton(text)
        button.setMinimumSize(300, 40)
        button.clicked.connect(lambda checked=False, n=index: dialog.done(n))
        box.addWidget(button)
    return {1: "demo", 2: "lab", 3: "offline"}.get(dialog.exec())


def configure_workspace(window, mode, profile, host=None):
    if host:
        from ui_module.project_controls import attach
        attach(window, profile, host)
    tabs = window.settings_page.settings_sections
    panel = QtWidgets.QWidget()
    box = QtWidgets.QVBoxLayout(panel)
    info = QtWidgets.QPlainTextEdit()
    info.setReadOnly(True)
    info.setPlainText("Check local versions and paths without connecting devices.")
    box.addWidget(info)
    refresh = QtWidgets.QPushButton("Check environment")
    def update():
        try:
            info.setPlainText(environment_report())
        except Exception as exc:
            info.setPlainText(str(exc))
    refresh.clicked.connect(update)
    box.addWidget(refresh)
    box.addWidget(QtWidgets.QLabel("To choose another startup mode, restart with DatasetBuilder.cmd --projects"))
    tabs.addTab(panel, "Environment")
    if mode != "demo":
        from runtime_module.deployment import vision_label
        window.prepare_page.setToolTip(f"Vision · {vision_label()}")
    if mode == "demo":
        page = window.prepare_page
        for row, ident in ((page.camera_adapter, "synthetic"), (page.pressure_adapter, "simulated_pressure")):
            combo = row.adapter
            if combo.findData(ident) < 0:
                raise RuntimeError(f"Restore the built-in {ident} adapter.")
            combo.setCurrentIndex(combo.findData(ident))
            combo.setEnabled(False)
        if not EXAMPLE.is_file():
            raise ValueError(f"Restore the simulation template: {EXAMPLE}")
        page.channel_alignment.video_path.clear()
        page.channel_alignment.video_path.setEnabled(False)
        badge = QtWidgets.QLabel(f"SIMULATION · CAPTURE {DEMO_POINT_SECONDS}s · UI + RAW")
        badge.setObjectName("sectionTitle")
        window.header.layout().insertWidget(1, badge)
        window.setWindowTitle("DATASET BUILDER · Simulation")
    if mode:
        window.select_route("offline" if mode == "offline" else "prepare")
