"""Point locations are explicit; dates never reconstruct scientific identity."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LAYOUT_VERSION = "point-date-v1"
CATALOG = "point_catalog.jsonl"


def _token(value: str) -> str:
    if not value or value in {".", ".."} or any(c in value for c in '/\\:*?"<>|'):
        raise ValueError("Invalid stable point identity")
    return value


def catalog_records(root):
    path = Path(root) / CATALOG
    if not path.exists():
        return []
    records = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                records.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"Incomplete point catalog at line {number}") from exc
    return records


def dataset_path(root, reference):
    root = Path(root).resolve()
    path = (root / reference).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Point location escapes dataset root")
    return path


def point_directory(root, point_id):
    """Read either layout without creating or guessing a date."""
    point_id = _token(str(point_id))
    matches = {str(r["point_path"]) for r in catalog_records(root)
               if r.get("point_id") == point_id}
    if len(matches) > 1:
        raise ValueError(f"Ambiguous location for point {point_id}")
    if matches:
        return dataset_path(root, matches.pop())
    return Path(root) / "points" / point_id


def metadata_paths(root):
    paths = set((Path(root) / "points").glob("*/point_metadata.json"))
    for record in catalog_records(root):
        path = dataset_path(root, record["point_path"]) / "point_metadata.json"
        if path.is_file():
            paths.add(path)
    return sorted(paths)


def reserve_point(root, point_id, *, started_at=None, seq_id=None,
                  date_basis="point_acquisition_started_event", date_source_ref=None):
    """Reserve at acquisition start, before recorders open. Never date old points."""
    root = Path(root)
    point_id = _token(str(point_id))
    if any(r.get("point_id") == point_id for r in catalog_records(root)):
        raise FileExistsError(f"Point already reserved: {point_id}")
    started = started_at or datetime.now().astimezone()
    if started.tzinfo is None or started.utcoffset() is None:
        raise ValueError("Acquisition start requires an explicit timezone")
    relative = Path("sequence") / started.date().isoformat() / point_id
    folder = root / relative
    folder.mkdir(parents=True, exist_ok=False)
    record = {
        "layout_version": LAYOUT_VERSION,
        "point_id": point_id,
        "seq_id": seq_id,
        "point_path": relative.as_posix(),
        "acquisition_started_local": started.isoformat(),
        "acquisition_started_utc": started.astimezone(timezone.utc).isoformat(),
        "acquisition_timezone": str(started.tzinfo),
        "acquisition_date_basis": date_basis,
        **({"acquisition_date_source_ref": date_source_ref} if date_source_ref else {}),
    }
    write_json(folder / "acquisition.json", record)
    with (root / CATALOG).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stream.flush()
    layout = root / "dataset_layout.json"
    if not layout.exists():
        write_json(layout, {"layout_version": LAYOUT_VERSION, "point_catalog": CATALOG})
    return record


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_sequence_table(root, seq_id):
    """Legacy QC lookup: new paths require matching point metadata, never basename."""
    matches = []
    for path in metadata_paths(root):
        metadata = json.loads(path.read_text(encoding="utf-8"))
        if metadata.get("seq_id") == seq_id:
            ref = metadata.get("legacy_micro_ref")
            if ref:
                matches.append(dataset_path(root, ref))
    if len(matches) > 1:
        raise ValueError(f"Ambiguous sequence {seq_id}; select the stable point ID")
    return matches[0] if matches else None


def source_point_context(index_reference):
    """Read only an explicit index::point join, not video names or file dates."""
    reference = str(index_reference or '')
    if '::' not in reference:
        return {}
    index, point_id = reference.rsplit('::', 1)
    root = Path(index).parent
    path = point_directory(root, point_id) / 'point_metadata.json'
    if not path.is_file():
        raise ValueError('Explicit source point metadata is missing: ' + str(path))
    metadata = json.loads(path.read_text(encoding='utf-8'))
    keys = ('acquisition_started_local', 'acquisition_started_utc', 'acquisition_timezone',
            'acquisition_date_basis', 'acquisition_date_source_ref', 'initialization_id', 'initialization_kind',
            'is_first_initialization_attempt', 'is_first_initialization_complete')
    result = {key: metadata[key] for key in keys if key in metadata}
    result.update(source_point_id=point_id, source_point_metadata_ref=str(path.resolve()))
    for key in ('initialization_ref', 'initialization_events_ref'):
        if metadata.get(key):
            result[key] = str((root / metadata[key]).resolve())
    return result
