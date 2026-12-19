"""Application path helpers; filesystem permissions are managed by Windows.

No global write interception or process-wide temporary/cache directory override.
User-selected output locations may be on any available drive.
"""
from pathlib import Path

from config.application_paths import CACHE_ROOT, SETTINGS_ROOT

RUNTIME_ROOT = CACHE_ROOT


def writable_path(value):
    """Normalize a selected destination without imposing a drive allowlist."""
    return Path(value).expanduser().resolve()


def local_settings(filename):
    from PySide6 import QtCore
    root = SETTINGS_ROOT
    root.mkdir(parents=True, exist_ok=True)
    return QtCore.QSettings(str(root / filename), QtCore.QSettings.Format.IniFormat)
