"""Standalone pressure-template editor; device execution stays in the frontend."""

from pathlib import Path
import sys

_PRODUCT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(_PRODUCT_ROOT / "app"))
sys.dont_write_bytecode = True
from config.application_paths import CACHE_ROOT
sys.pycache_prefix = str(CACHE_ROOT / "pycache")
from application_module.pressure_studio_entry import main

if __name__ == "__main__":
    raise SystemExit(main())
