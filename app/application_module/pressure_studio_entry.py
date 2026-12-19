"""Standalone host for the same Qt editor embedded by the production Plan page."""

import argparse
from pathlib import Path
import sys

from config.application_paths import SETTINGS_ROOT, product_path_text


def main(argv: list[str] | None = None) -> int:
    from config.user_storage import writable_path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings-root", type=Path, default=SETTINGS_ROOT)
    args = parser.parse_args(argv)
    args.settings_root = writable_path(product_path_text(args.settings_root))
    from config.application_paths import is_application_resource
    if is_application_resource(args.settings_root):
        parser.error("Choose a settings folder outside app/.")

    from PySide6 import QtCore, QtWidgets
    from config.pressure_studio_settings import pressure_studio_settings
    from runtime_module.exclusive_application_mode import ExclusiveApplicationMode
    from ui_module.pressure_workflow_studio_qt import PressureWorkflowQtWindow
    from ui_module.window_placement import position_frontend_window

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([Path(sys.argv[0]).name])
    from ui_module.product_identity import configure_application_identity
    configure_application_identity(app, 'studio')
    application_mode = ExclusiveApplicationMode("pressure_workflow_studio")
    if not application_mode.acquire():
        QtWidgets.QMessageBox.warning(None, "Application already open",
            "Close the production frontend or the other Pressure Workflow Studio window first. "
            "The Plan page in the production frontend uses the same editor.")
        return 2
    try:
        settings = pressure_studio_settings(args.settings_root)
        window = PressureWorkflowQtWindow(acquire_lock=False, settings=settings)
        geometry = settings.value("standalone/geometry")
        if not isinstance(geometry, QtCore.QByteArray) or not window.restoreGeometry(geometry):
            position_frontend_window(window)
        window.show()
        result = int(app.exec())
        settings.setValue("standalone/geometry", window.saveGeometry())
        settings.sync()
        return result
    except (OSError, ValueError, RuntimeError) as exc:
        QtWidgets.QMessageBox.critical(None, "Pressure Workflow Studio", str(exc))
        return 2
    finally:
        application_mode.release()
