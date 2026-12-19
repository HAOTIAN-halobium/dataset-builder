"""Atomic JSON storage for named ROI templates, separate from calibration snapshots."""
from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from vision_module.geometry.roi_template import RoiTemplate

DEFAULT_TEMPLATE = RoiTemplate("current_hough_default", "Current Hough default")


class RoiTemplateStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.errors: list[str] = []
        if not (self.root / "current_hough_default.json").exists():
            self._write(DEFAULT_TEMPLATE)

    def templates(self) -> tuple[RoiTemplate, ...]:
        values = [DEFAULT_TEMPLATE]
        self.errors.clear()
        for path in sorted(self.root.glob("*.json")):
            if path.stem == DEFAULT_TEMPLATE.template_id:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload["schema_version"] != 1 or payload["canonical_direction"] != "R":
                    raise ValueError("Unsupported template version or canonical direction")
                if payload["kind"] != "normalized_roi" or not re.fullmatch(r"[a-f0-9]{32}", path.stem):
                    raise ValueError("Invalid template identity or geometry kind")
                raw = payload["bounds_r"]
                if not isinstance(raw, list) or len(raw) != 4:
                    raise ValueError("Expected four normalized bounds")
                a, b, c, d = (float(v) for v in raw)
                values.append(RoiTemplate(path.stem, str(payload["name"]), (a, b, c, d)))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.errors.append(f"{path.name}: {exc}")
        return tuple(values)

    def save(self, template: RoiTemplate, *, overwrite_id: str | None = None) -> RoiTemplate:
        if template.bounds_r is None:
            raise ValueError("The built-in default cannot be overwritten")
        if overwrite_id is not None and not re.fullmatch(r"[a-f0-9]{32}", overwrite_id):
            raise ValueError("Invalid saved template identity")
        saved = replace(template, template_id=overwrite_id or uuid4().hex)
        self._write(saved)
        return saved

    def _write(self, template: RoiTemplate) -> None:
        target = self.root / (template.template_id + ".json")
        temporary = target.with_suffix("." + uuid4().hex + ".tmp")
        payload = {"schema_version": 1, "template_id": template.template_id, "name": template.name,
            "canonical_direction": "R", "kind": "current_hough_default" if template.bounds_r is None else "normalized_roi",
            "bounds_r": template.bounds_r}
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
