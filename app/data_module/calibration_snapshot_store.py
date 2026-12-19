"""Atomic persistence for immutable calibration snapshots and active pointers."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from vision_module.calibration.calibration_snapshot import CalibrationSnapshot


ACTIVE_CALIBRATION_POINTER_SCHEMA = "active_calibration_pointer_v1"


def export_calibration(snapshot: CalibrationSnapshot, path: str | Path) -> None:
    """Export a validated snapshot without replacing an active run pointer."""
    validated = CalibrationSnapshot.from_dict(snapshot.to_dict())
    CalibrationSnapshotStore._write_json_atomic(Path(path), validated.to_dict())


class CalibrationSnapshotStore:
    def __init__(self, dataset_root: str | Path):
        self.root = Path(dataset_root) / "calibrations"
        self.snapshots_dir = self.root / "snapshots"
        self.active_pointer_path = self.root / "active_calibration.json"

    def persist_snapshot(self, snapshot: CalibrationSnapshot) -> Path:
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        path = self.snapshots_dir / f"{snapshot.calibration_id}.json"
        payload = snapshot.to_dict()
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, dict):
                raise RuntimeError(
                    f"Immutable calibration payload is invalid: {snapshot.calibration_id}"
                )
            existing_snapshot = CalibrationSnapshot.from_dict(existing)
            if (
                existing_snapshot.calibration_id != snapshot.calibration_id
                or existing_snapshot.state != snapshot.state
                or existing_snapshot.evidence != snapshot.evidence
            ):
                raise RuntimeError(
                    f"Immutable calibration ID collision: {snapshot.calibration_id}"
                )
            return path
        self._write_json_atomic(path, payload)
        return path

    def read_active_pointer(self) -> dict[str, Any] | None:
        if not self.active_pointer_path.exists():
            return None
        value = json.loads(self.active_pointer_path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None

    def write_active_pointer(self, snapshot: CalibrationSnapshot) -> Path:
        payload = {
            "schema_version": ACTIVE_CALIBRATION_POINTER_SCHEMA,
            "calibration_id": snapshot.calibration_id,
            "snapshot_file": str(
                (Path("snapshots") / f"{snapshot.calibration_id}.json").as_posix()
            ),
        }
        self._write_json_atomic(self.active_pointer_path, payload)
        return self.active_pointer_path

    def load_active_snapshot(self) -> CalibrationSnapshot | None:
        """Load and validate the snapshot referenced by the active pointer."""

        pointer = self.read_active_pointer()
        if pointer is None:
            return None
        if str(pointer.get("schema_version") or "") != ACTIVE_CALIBRATION_POINTER_SCHEMA:
            raise ValueError("Unsupported active calibration pointer schema")
        calibration_id = str(pointer.get("calibration_id") or "")
        relative = str(pointer.get("snapshot_file") or "")
        if not calibration_id or not relative:
            raise ValueError("Active calibration pointer is incomplete")
        snapshot_path = (self.root / relative).resolve()
        root = self.root.resolve()
        if not snapshot_path.is_relative_to(root):
            raise ValueError("Active calibration pointer escapes the calibration root")
        payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Calibration snapshot payload is not an object")
        snapshot = CalibrationSnapshot.from_dict(payload)
        if snapshot.calibration_id != calibration_id:
            raise ValueError("Active calibration pointer identity mismatch")
        return snapshot

    def restore_active_pointer(self, pointer: dict[str, Any] | None) -> None:
        if pointer is None:
            self.active_pointer_path.unlink(missing_ok=True)
            return
        self._write_json_atomic(self.active_pointer_path, pointer)

    @staticmethod
    def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_temp = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        temp_path = Path(raw_temp)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)
