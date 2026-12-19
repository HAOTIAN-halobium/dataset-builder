# -*- coding: utf-8 -*-

"""Remember the last entered startup basis without treating it as confirmed."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Dict


class StartupBasisPreferenceStore:
    """Small run-root preference file; every new startup plan still needs confirmation."""

    def __init__(self, output_dir: str | Path):
        self.path = Path(output_dir) / "pressure_sequence_startup_basis_preference.json"

    def read(self) -> Dict[str, object]:
        if not self.path.is_file():
            return {"available": False, "oil_mbar": None, "water_mbar": None}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            return {
                "available": True,
                "oil_mbar": float(payload["oil_mbar"]),
                "water_mbar": float(payload["water_mbar"]),
            }
        except Exception as exc:
            return {
                "available": False,
                "oil_mbar": None,
                "water_mbar": None,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def write(self, oil_mbar: float, water_mbar: float) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(
            {"oil_mbar": float(oil_mbar), "water_mbar": float(water_mbar)},
            ensure_ascii=False,
            indent=2,
        )
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return self.path
