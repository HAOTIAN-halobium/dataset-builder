from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable, Mapping


TIMELINE_DIRNAME = "timelines"
TIMELINE_HEADER = [
    "schema_version",
    "run_id",
    "point_id",
    "frame_id",
    "droplet_id",
    "pressure_sample_id",
    "review_id",
    "timestamp_utc_ns",
    "timestamp_monotonic_ns",
    "video_time_sec",
    "clock_domain",
]


def point_timeline_path(output_dir, point_id) -> Path:
    safe_point_id = _safe_token(point_id or "POINT_UNKNOWN")
    return Path(output_dir) / TIMELINE_DIRNAME / f"{safe_point_id}_timeline.csv"


def append_timeline_record(output_dir, point_id, record: Mapping[str, object]) -> Path:
    target = point_timeline_path(output_dir, point_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size == 0:
        _write_rows(target, [TIMELINE_HEADER])
    with target.open("a", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow(
            [record.get(field, "") for field in TIMELINE_HEADER]
        )
    return target


def read_timeline_records(path):
    target = Path(path)
    if not target.exists():
        return []
    with target.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return []
        missing = [field for field in TIMELINE_HEADER if field not in reader.fieldnames]
        if missing:
            raise ValueError("Incompatible timeline sidecar: " + ", ".join(missing))
        return [dict(row) for row in reader]


def _safe_token(value):
    return str(value).strip().replace("/", "_").replace("\\", "_").replace(":", "_")


def _write_rows(path: Path, rows: Iterable[Iterable[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows([list(row) for row in rows])

