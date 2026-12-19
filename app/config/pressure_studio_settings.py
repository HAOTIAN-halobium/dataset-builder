"""Shared editor preferences, with explicit isolation from operator settings."""

from pathlib import Path

from PySide6 import QtCore

from config.application_paths import PRESSURE_TEMPLATES_ROOT, SETTINGS_ROOT, product_path_text

LEGACY_KEYS = (
    "paths/last_pressure_plan_directory",
    "channels/last_configuration_json",
    "view/theme",
    "directories/pressure_template",
    "directories/pressure_channel_profile",
    "directories/pressure_export",
)


def migrate_legacy_preferences(
    settings: QtCore.QSettings, legacy: QtCore.QSettings
) -> None:
    """Copy only missing editor preferences; never remove or overwrite old values."""
    for key in LEGACY_KEYS:
        if not settings.contains(key) and legacy.contains(key):
            settings.setValue(key, legacy.value(key))


def pressure_studio_settings(settings_root: Path = SETTINGS_ROOT) -> QtCore.QSettings:
    from config.user_storage import writable_path
    root = writable_path(product_path_text(settings_root))
    root.mkdir(parents=True, exist_ok=True)
    settings = QtCore.QSettings(str(root / "pressure_studio.ini"), QtCore.QSettings.Format.IniFormat)
    if root == SETTINGS_ROOT.resolve():
        # Keep the current file-based preferences; no legacy settings migration.
        default_directory = PRESSURE_TEMPLATES_ROOT
    else:
        # A test/operator profile must not borrow the machine's registry preferences.
        default_directory = root / "pressure_templates"
    default_directory.mkdir(parents=True, exist_ok=True)
    legacy_directory = str(settings.value("paths/last_pressure_plan_directory", "") or "").strip()
    for kind in ("pressure_template", "pressure_channel_profile", "pressure_export"):
        key = f"directories/{kind}"
        if not settings.contains(key):
            settings.setValue(key, legacy_directory if kind == "pressure_template" and legacy_directory else str(default_directory))
    settings.sync()
    if settings.status() != QtCore.QSettings.Status.NoError:
        raise OSError(f"Cannot persist pressure editor settings: {settings.fileName()}")
    return settings
