"""Locate old Prepare preferences without mixing them with DatasetBuilder settings."""

from __future__ import annotations

from config.application_paths import APP_ROOT, PRODUCT_ROOT, SETTINGS_ROOT

import shutil
from pathlib import Path


def legacy_prepare_settings_path(application_root: str | Path) -> Path:
    root = Path(application_root)
    destination = (SETTINGS_ROOT if root.resolve() in (APP_ROOT.resolve(), PRODUCT_ROOT.resolve()) else root / "settings") / "legacy_prepare.ini"
    return destination
