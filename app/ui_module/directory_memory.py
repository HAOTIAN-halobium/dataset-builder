"""Semantic, persisted starting directories for DatasetBuilder file pickers."""

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT, OFFLINE_ROOT, CALIBRATIONS_ROOT, PRODUCT_ROOT

from enum import StrEnum
from pathlib import Path

from config.system_settings import Config
from PySide6 import QtCore

DATASET_BUILDER_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PRODUCT_ROOT


class DirectoryKey(StrEnum):
    PRESSURE_TEMPLATE = "pressure_template"
    PRESSURE_CHANNEL_PROFILE = "pressure_channel_profile"
    PRESSURE_EXPORT = "pressure_export"
    LIVE_OUTPUT = "live_output"
    OFFLINE_SOURCE = "offline_source"
    OFFLINE_OUTPUT = "offline_output"
    REVIEW_EVIDENCE = "review_evidence"
    CALIBRATION_GEOMETRY = "calibration_geometry"
    CAMERA_COMPONENT = "camera_component"
    PRESSURE_COMPONENT = "pressure_component"


def semantic_default_directory(key: str | DirectoryKey) -> Path:
    value = str(key)
    defaults = {
        DirectoryKey.PRESSURE_TEMPLATE.value: Config.get_pressure_sequence_template_dir(),
        DirectoryKey.PRESSURE_CHANNEL_PROFILE.value: Config.get_pressure_sequence_template_dir(),
        DirectoryKey.PRESSURE_EXPORT.value: Config.get_pressure_sequence_template_dir(),
        DirectoryKey.LIVE_OUTPUT.value: ACQUISITION_ROOT,
        DirectoryKey.OFFLINE_SOURCE.value: ACQUISITION_ROOT,
        DirectoryKey.OFFLINE_OUTPUT.value: OFFLINE_ROOT,
        DirectoryKey.REVIEW_EVIDENCE.value: OFFLINE_ROOT,
        DirectoryKey.CALIBRATION_GEOMETRY.value: CALIBRATIONS_ROOT,
        DirectoryKey.CAMERA_COMPONENT.value: Path.home(),
        DirectoryKey.PRESSURE_COMPONENT.value: Path.home(),
    }
    candidate = defaults.get(value, PRODUCT_ROOT)
    return _nearest_existing_directory(candidate)


def _nearest_existing_directory(path: Path) -> Path:
    candidate = path.expanduser()
    if candidate.is_file():
        candidate = candidate.parent
    while not candidate.is_dir() and candidate.parent != candidate:
        candidate = candidate.parent
    return candidate if candidate.is_dir() else DATASET_BUILDER_ROOT


class DirectoryMemoryService:
    """One QSettings-backed directory memory shared by reachable Qt pickers."""

    def __init__(self, settings: QtCore.QSettings) -> None:
        self.settings = settings

    @staticmethod
    def _settings_key(key: str | DirectoryKey) -> str:
        return f"directories/{key!s}"

    def directory(self, key: str | DirectoryKey) -> Path:
        remembered = str(self.settings.value(self._settings_key(key), "") or "").strip()
        if remembered:
            candidate = Path(remembered).expanduser()
            if candidate.is_dir():
                return candidate.resolve()
        return semantic_default_directory(key).resolve()

    def start_path(
        self,
        key: str | DirectoryKey,
        *,
        filename: str = "",
    ) -> str:
        directory = self.directory(key)
        return str(directory / filename) if filename else str(directory)

    def remember(
        self,
        key: str | DirectoryKey,
        selection: str | Path,
        *,
        selected_file: bool,
    ) -> None:
        raw = str(selection or "").strip()
        if not raw:
            return
        candidate = Path(raw).expanduser()
        directory = candidate.parent if selected_file else candidate
        directory = _nearest_existing_directory(directory).resolve()
        self.settings.setValue(self._settings_key(key), str(directory))
        self.settings.sync()


__all__ = [
    "DATASET_BUILDER_ROOT",
    "DirectoryKey",
    "DirectoryMemoryService",
    "semantic_default_directory",
]
