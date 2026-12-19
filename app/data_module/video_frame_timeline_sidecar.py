from __future__ import annotations

import csv
from pathlib import Path


VIDEO_FRAME_TIMELINE_HEADER = [
    "video_frame_index",
    "source_frame_id",
    "timestamp_monotonic_ns",
    "video_time_sec",
]


def video_frame_timeline_path(video_path) -> Path:
    return Path(video_path).with_suffix(".frames.csv")


def ensure_video_frame_timeline(video_path) -> Path:
    target = video_frame_timeline_path(video_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size == 0:
        with target.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerow(VIDEO_FRAME_TIMELINE_HEADER)
    return target


def read_video_frame_timeline(path):
    target = Path(path)
    if not target.exists():
        return []
    with target.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return []
        missing = [
            field for field in VIDEO_FRAME_TIMELINE_HEADER
            if field not in reader.fieldnames
        ]
        if missing:
            raise ValueError("Incompatible video-frame timeline: " + ", ".join(missing))
        return [dict(row) for row in reader]


def move_video_frame_timeline(old_video_path, new_video_path) -> Path | None:
    old_sidecar = video_frame_timeline_path(old_video_path)
    if not old_sidecar.exists():
        return None
    new_sidecar = video_frame_timeline_path(new_video_path)
    if old_sidecar == new_sidecar:
        return old_sidecar
    if new_sidecar.exists():
        raise FileExistsError(f"video frame timeline already exists: {new_sidecar}")
    old_sidecar.rename(new_sidecar)
    return new_sidecar

