"""Immutable resource paths and per-user storage. Resolving paths creates nothing."""
from pathlib import Path
import os
import db_projects

APP_ROOT = Path(__file__).resolve().parents[1]
PRODUCT_ROOT = APP_ROOT.parent
USER_ROOT = (Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
             / "DatasetBuilder"/"Public").resolve()
def frontend_ini(root):
    return root/"dataset_builder.ini"

def storage_root(product: Path, user: Path, explicit: str = "") -> Path:
    if explicit:
        root = Path(explicit).expanduser()
        if not root.is_absolute():
            raise ValueError("DB_HOME must be an absolute directory")
        if root.resolve().is_relative_to((product / "app").resolve()):
            raise ValueError("DB_HOME cannot be inside application resources")
        return root.resolve()
    if (product / "db.portable").is_file():
        return product
    # In-place installations keep their settings, templates and historical defaults.
    if any((product / "settings" / n).exists() for n in
           ("dataset_builder.ini", "builder_config.json", "pressure_studio.ini", "legacy_prepare.ini")):
        return product
    return user


PROJECT_ROOT = db_projects.active
STATE_ROOT = PROJECT_ROOT or storage_root(PRODUCT_ROOT, USER_ROOT, os.getenv("DB_HOME", ""))
SETTINGS_ROOT = STATE_ROOT / "settings"
TEMPLATES_ROOT = STATE_ROOT / "templates"
ROI_TEMPLATES_ROOT = TEMPLATES_ROOT / "roi"
PRESSURE_TEMPLATES_ROOT = TEMPLATES_ROOT / "pressure"
CALIBRATIONS_ROOT = STATE_ROOT / "calibrations"
ACQUISITION_ROOT = PROJECT_ROOT / "acquisition" if PROJECT_ROOT else STATE_ROOT / "data" / "acquisition"
OFFLINE_ROOT = PROJECT_ROOT / "analysis" if PROJECT_ROOT else STATE_ROOT / "data" / "offline"
LOGS_ROOT = STATE_ROOT / "logs"
CACHE_ROOT = (USER_ROOT if PROJECT_ROOT else STATE_ROOT) / "cache"


def product_path_text(value: str | Path | None) -> str:
    """Resolve operator paths against the product; an empty field stays empty."""
    text = str(value or "").strip()
    if not text:
        return ""
    path = Path(text).expanduser()
    return str(path if path.is_absolute() else PRODUCT_ROOT / path)


def roi_templates_for_settings(settings_root: Path) -> Path:
    """Keep explicitly isolated settings profiles isolated, including templates."""
    if settings_root.resolve() == SETTINGS_ROOT.resolve():
        return ROI_TEMPLATES_ROOT
    return settings_root / "roi_templates"


def is_application_resource(path: str | Path) -> bool:
    """Editors must save user copies outside the shipped application tree."""
    return Path(product_path_text(path)).resolve().is_relative_to(APP_ROOT.resolve())


def ensure_operator_directories() -> None:
    """Create only the application's documented writable directories at startup."""
    for directory in (
        SETTINGS_ROOT, ROI_TEMPLATES_ROOT, PRESSURE_TEMPLATES_ROOT,
        CALIBRATIONS_ROOT, ACQUISITION_ROOT, OFFLINE_ROOT, LOGS_ROOT, CACHE_ROOT,
    ):
        directory.mkdir(parents=True, exist_ok=True)
