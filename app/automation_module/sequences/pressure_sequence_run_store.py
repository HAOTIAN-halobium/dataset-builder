# -*- coding: utf-8 -*-

"""Run-scoped storage helpers for pressure-sequence plans and audit evidence."""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional


RUNS_DIRNAME = "pressure_sequence_runs"
CURRENT_RUN_POINTER = "pressure_sequence_current_run.json"


@dataclass(frozen=True)
class PressureSequenceRunPaths:
    """All authoritative files owned by one program run."""

    run_id: str
    run_dir: Path
    plan_path: Path
    audit_path: Path
    transition_metadata_path: Path


def create_run_paths(output_dir: str | Path, run_id: Optional[str] = None) -> PressureSequenceRunPaths:
    output = Path(output_dir)
    resolved_run_id = str(run_id or _new_run_id())
    run_dir = output / RUNS_DIRNAME / resolved_run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return PressureSequenceRunPaths(
        run_id=resolved_run_id,
        run_dir=run_dir,
        plan_path=run_dir / "pressure_sequence_plan.json",
        audit_path=run_dir / "pressure_sequence_audit.jsonl",
        transition_metadata_path=run_dir / "pressure_transition_metadata.json",
    )


def list_saved_runs(output_dir: str | Path) -> List[Dict[str, object]]:
    """Return run candidates without opening or mutating their plan files."""

    root = Path(output_dir) / RUNS_DIRNAME
    if not root.exists():
        return []
    rows: List[Dict[str, object]] = []
    for run_dir in root.iterdir():
        if not run_dir.is_dir():
            continue
        plan_path = run_dir / "pressure_sequence_plan.json"
        load_status = "missing"
        load_error = ""
        if plan_path.is_file():
            try:
                payload = json.loads(plan_path.read_text(encoding="utf-8"))
                load_status = "ok" if isinstance(payload, dict) else "corrupt"
                if not isinstance(payload, dict):
                    load_error = "plan root is not a JSON object"
            except Exception as exc:
                load_status = "corrupt"
                load_error = f"{type(exc).__name__}: {exc}"
        rows.append(
            {
                "run_id": run_dir.name,
                "run_dir": str(run_dir),
                "plan_path": str(plan_path),
                "has_plan": plan_path.is_file(),
                "modified_time": plan_path.stat().st_mtime if plan_path.exists() else 0.0,
                "load_status": load_status,
                "load_error": load_error,
            }
        )
    rows.sort(
        key=lambda item: float(str(item.get("modified_time", 0.0))),
        reverse=True,
    )
    return rows


def write_current_run_pointer(output_dir: str | Path, paths: PressureSequenceRunPaths) -> Path:
    """Atomically publish a convenience pointer; the run directory stays authoritative."""

    target = Path(output_dir) / CURRENT_RUN_POINTER
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = json.dumps(
        {
            "run_id": paths.run_id,
            "run_dir": str(paths.run_dir),
            "plan_path": str(paths.plan_path),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
        ensure_ascii=False,
        indent=2,
    )
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def archive_legacy_root_files(output_dir: str | Path) -> Optional[Path]:
    """Copy pre-run-scoped root files once, preserving them before a new-run mirror is written."""

    output = Path(output_dir)
    candidates = [
        output / "pressure_sequence_plan.json",
        output / "pressure_sequence_audit.jsonl",
        output / "pressure_transition_metadata.json",
    ]
    existing = [path for path in candidates if path.exists()]
    if not existing:
        return None
    archive_root = output / RUNS_DIRNAME
    archive_root.mkdir(parents=True, exist_ok=True)
    marker = archive_root / ".legacy_root_archived"
    if marker.exists():
        return None
    archive_dir = archive_root / f"legacy_root_{time.strftime('%Y%m%d_%H%M%S')}"
    archive_dir.mkdir(parents=True, exist_ok=False)
    for source in existing:
        shutil.copy2(source, archive_dir / source.name)
    marker.write_text(str(archive_dir), encoding="utf-8")
    return archive_dir


def quarantine_corrupt_plan(plan_path: str | Path) -> Path:
    """Copy corrupt evidence to a quarantine file; callers must invoke this explicitly."""

    source = Path(plan_path)
    if not source.is_file():
        raise FileNotFoundError(source)
    target = source.with_name(
        f"{source.stem}.quarantine_{time.strftime('%Y%m%d_%H%M%S')}{source.suffix}"
    )
    shutil.copy2(source, target)
    return target


def _new_run_id() -> str:
    return f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
