"""Static checks only. Never enumerate devices, import optional backends or download assets."""
from importlib import metadata, util
from pathlib import Path
import os
import shutil
import sys

from config.application_paths import APP_ROOT, PRODUCT_ROOT, STATE_ROOT

DEMO_POINT_SECONDS = 10
EXAMPLE = APP_ROOT / "examples" / "db_simulation.json"
def precheck_live():
    from config import get_live_vision_recipe_id
    from vision_module.recipes.loader import get_default_recipe_loader
    recipe = get_default_recipe_loader().resolve(get_live_vision_recipe_id())
    module = recipe.implementation.split(":")[0]
    if not module.startswith("vision_module."):
        return  # external factories validate themselves during assembly
    code = APP_ROOT.joinpath(*module.split(".")).with_suffix(".py")
    if not code.is_file() and not (code.with_suffix("") / "__init__.py").is_file():
        raise ValueError(f"Install the selected cartridge {module} before Discover.")


def package_status(name, expected=""):
    try:
        found = metadata.version(name)
    except metadata.PackageNotFoundError:
        return "Not installed"
    except Exception as error:
        return f"Metadata unavailable: {error}"
    return found if not expected or expected == found else f"{found} (tested: {expected})"


def environment_report():
    from config import get_live_vision_recipe_id, get_offline_vision_recipe_id
    lines = [f"Python {sys.version.split()[0]} · {sys.executable}", f"Data: {STATE_ROOT}",
             "", "Base packages"]
    lock = PRODUCT_ROOT / "requirements" / "base-win-py311.txt"
    if lock.is_file():
        for item in lock.read_text(encoding="utf-8-sig").splitlines():
            if "==" in item:
                name, version = item.split()[0].split("==", 1)
                lines.append(f"{name}: {package_status(name, version)}")
    else:
        lines.append("Missing version list. Restore requirements before repair.")
    lines += ["", "Optional components · installation metadata only"]
    for name in ("scipy",):
        lines.append(f"{name}: {package_status(name)}")
    for tool in ("ffmpeg", "ffprobe"):
        lines.append(f"{tool} on PATH: {shutil.which(tool) or 'Not found'}")
    lines += ["Models: " + (os.getenv("DB_MODEL_ROOT") or "Cartridge defaults"),
              "", "Device COMPONENTs: Prepare → select adapter → Validate. No devices opened here."]
    for label, lookup in (("Live", get_live_vision_recipe_id), ("Offline", get_offline_vision_recipe_id)):
        try:
            from vision_module.recipes.loader import get_default_recipe_loader
            name = lookup()
            get_default_recipe_loader().resolve(name)
            if label == "Live":
                precheck_live()
            lines.append(f"{label} recipe: {name}")
        except Exception as error:
            lines.append(f"{label} unavailable: {error}")
    return "\n".join(lines)


# Human-readable families. Existing aliases remain resolvable in historical data.
VISION_PRESETS = {
    "hough": ("Hough Circle", "hough_standard_live", "hough_standard_offline_replay"),
    "ellipse": ("Edge-based Ellipse", "droplet_canny_sobel_ellipse", "droplet_canny_sobel_ellipse_offline_replay"),
    "otsu": ("Adaptive Contour", "droplet_adaptive_otsu_contour", "droplet_adaptive_otsu_contour_offline_replay"),
    "components": ("Connected Components", "droplet_connected_components", "droplet_connected_components_offline_replay"),
    "watershed": ("Distance Watershed", "droplet_distance_watershed", "droplet_distance_watershed_offline_replay"),
    "legacy": ("Watershed (classic)", "legacy_beta", "legacy_beta_offline_replay"),
}


def select_vision(name):
    from config import Config
    from vision_module.recipes.loader import get_default_recipe_loader
    label, live, offline = VISION_PRESETS[name]
    loader = get_default_recipe_loader()
    for mode, alias in (("live", live), ("offline", offline)):
        if loader.resolve(alias).runtime_mode != mode:
            raise ValueError(f"Invalid {mode} configuration for {label}")
    Config.VISION_RECIPE_OVERRIDE = dict(live=live, offline=offline)


def vision_label():
    from config import get_live_vision_recipe_id, get_offline_vision_recipe_id
    selected = get_live_vision_recipe_id(), get_offline_vision_recipe_id()
    return next((label for label, live, offline in VISION_PRESETS.values() if (live, offline) == selected),
                " / ".join(selected))
