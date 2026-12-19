"""Small file and CSV helpers for conservative QC scanning."""

from __future__ import annotations

import csv
import os
import re
from pathlib import Path


SEQ_ID_PATTERN = re.compile(r"(SEQ_\d+)", re.IGNORECASE)


def read_csv_rows(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    """Read a UTF-8/UTF-8-BOM CSV file as dictionaries."""
    target = Path(path)
    with target.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def read_csv_header(path: str | Path) -> list[str]:
    """Read only the first row of a CSV file."""
    target = Path(path)
    with target.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        return next(reader, [])


def extract_seq_id(*values: object, fallback: str = "") -> str:
    """Find a SEQ_xxx token in common filename/index fields."""
    for value in values:
        match = SEQ_ID_PATTERN.search(str(value or ""))
        if match:
            return match.group(1).upper()
    return fallback


def split_asset_references(value: object) -> list[str]:
    """Split semicolon-delimited asset references from index fields."""
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(";") if part.strip()]


def resolve_dataset_asset(dataset_dir: str | Path, reference: str) -> Path:
    """Resolve a listed asset path against the dataset folder.

    Existing absolute paths are returned directly. Relative paths are first
    interpreted under the dataset root, then by basename as a compatibility
    fallback for older index rows.
    """
    dataset_root = Path(dataset_dir)
    ref_path = Path(str(reference))
    if ref_path.is_absolute():
        return ref_path

    direct = dataset_root / ref_path
    if direct.exists() or (dataset_root / 'point_catalog.jsonl').exists() or str(reference).replace('\\', '/').startswith('sequence/'):
        return direct
    return dataset_root / os.path.basename(str(reference))
