"""Durable, idempotent helpers for one dataset-point commit.

The journal is supplementary audit evidence. It does not extend the frozen
measurement-v2 index schema and it never decides scientific validity.
"""

from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path

from data_module.write_retry_policy import append_csv_row_with_retry


STAGE_PREPARED = "PREPARED"
STAGE_EVIDENCE_COMMITTED = "EVIDENCE_COMMITTED"
STAGE_INDEX_COMMITTED = "INDEX_COMMITTED"
STAGE_COMMITTED = "COMMITTED"
STAGE_RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"

TERMINAL_STAGES = {STAGE_COMMITTED, STAGE_RECONCILIATION_REQUIRED}
TRANSACTION_DIRNAME = "point_transactions"


class PointCommitJournal:
    """Own atomic lifecycle records for cross-file point persistence."""

    def __init__(self, dataset_root):
        self.dataset_root = Path(dataset_root)
        self.root = self.dataset_root / TRANSACTION_DIRNAME
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, transaction_id):
        return self.root / f"{_safe_token(transaction_id)}.json"

    def read(self, transaction_id):
        path = self.path_for(transaction_id)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def begin(self, transaction_id, *, run_id, point_id, seq_id, details=None):
        existing = self.read(transaction_id)
        if existing is not None:
            self._assert_identity(existing, run_id=run_id, point_id=point_id, seq_id=seq_id)
            if existing.get("stage") == STAGE_COMMITTED:
                return existing
        payload = {
            **dict(existing or {}),
            "transaction_id": str(transaction_id),
            "run_id": str(run_id),
            "point_id": str(point_id),
            "seq_id": str(seq_id),
            "stage": STAGE_PREPARED,
            "details": {**dict((existing or {}).get("details") or {}), **dict(details or {})},
            "last_error": "",
        }
        payload.setdefault("created_utc_ns", time.time_ns())
        payload.setdefault("history", [])
        return self._write_transition(payload, STAGE_PREPARED, "commit_begin_or_retry")

    def update(self, transaction_id, stage, *, details=None, error=""):
        payload = self.read(transaction_id)
        if payload is None:
            raise FileNotFoundError(f"point transaction is not prepared: {transaction_id}")
        payload["stage"] = str(stage)
        if details:
            payload["details"] = {
                **dict(payload.get("details") or {}),
                **dict(details),
            }
        payload["last_error"] = str(error or "")
        return self._write_transition(payload, str(stage), str(error or "stage_update"))

    def mark_reconciliation_required(self, transaction_id, *, details=None, error=""):
        return self.update(
            transaction_id,
            STAGE_RECONCILIATION_REQUIRED,
            details=details,
            error=error or "explicit_reconciliation_required",
        )

    def quarantine_incomplete_after_restart(self):
        changed = []
        for path in sorted(self.root.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if payload.get("stage") not in {STAGE_PREPARED, STAGE_EVIDENCE_COMMITTED, STAGE_INDEX_COMMITTED}:
                continue
            payload["stage"] = STAGE_RECONCILIATION_REQUIRED
            payload["last_error"] = "process_restart_before_terminal_commit"
            self._write_transition(
                payload,
                STAGE_RECONCILIATION_REQUIRED,
                "process_restart_before_terminal_commit",
            )
            changed.append(str(payload.get("transaction_id") or path.stem))
        return changed

    def next_seq_number(self):
        maximum = 0
        for path in self.root.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                maximum = max(
                    maximum,
                    int(str(payload.get("seq_id") or "").split("_")[-1]),
                )
            except (OSError, ValueError, TypeError):
                continue
        return maximum + 1

    def _write_transition(self, payload, stage, reason):
        payload["updated_utc_ns"] = time.time_ns()
        history = list(payload.get("history") or [])
        history.append(
            {
                "stage": str(stage),
                "timestamp_utc_ns": payload["updated_utc_ns"],
                "reason": str(reason or ""),
            }
        )
        payload["history"] = history[-100:]
        _write_json_atomic(self.path_for(payload["transaction_id"]), payload)
        return payload

    @staticmethod
    def _assert_identity(payload, *, run_id, point_id, seq_id):
        expected = {
            "run_id": str(run_id),
            "point_id": str(point_id),
            "seq_id": str(seq_id),
        }
        for field, value in expected.items():
            if str(payload.get(field) or "") != value:
                raise ValueError(
                    f"transaction identity conflict for {field}: "
                    f"{payload.get(field)!r} != {value!r}"
                )


def append_csv_row_idempotent(
    target_path,
    header,
    row_data,
    *,
    key_field,
    retry_policy=None,
    writer_label="Writer",
    append_fn=None,
):
    """Append once by a stable key and reject conflicting duplicate content."""

    target = Path(target_path)
    columns = [str(item) for item in header]
    if key_field not in columns:
        raise ValueError(f"idempotency key is absent from CSV header: {key_field}")
    normalized = ["" if item is None else str(item) for item in row_data]
    if len(normalized) != len(columns):
        raise ValueError("CSV row does not match active header length")
    key_index = columns.index(key_field)
    key_value = normalized[key_index]
    if not key_value:
        raise ValueError(f"idempotency key must not be blank: {key_field}")

    if target.exists() and target.stat().st_size:
        with target.open("r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            existing_header = next(reader, [])
            if existing_header != columns:
                raise ValueError(f"CSV header changed before idempotent append: {target}")
            for existing in reader:
                if len(existing) > key_index and existing[key_index] == key_value:
                    padded = list(existing) + [""] * max(0, len(columns) - len(existing))
                    if padded[: len(columns)] != normalized:
                        raise ValueError(
                            f"conflicting row already exists for {key_field}={key_value}"
                        )
                    return False

    selected_append = append_fn or append_csv_row_with_retry
    selected_append(
        target,
        row_data,
        retry_policy=retry_policy,
        writer_label=writer_label,
    )
    return True


def write_csv_atomic(path, header, rows):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def write_jsonl_atomic(path, rows):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def _write_json_atomic(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def _safe_token(value):
    source = str(value)
    safe = "".join(char if char.isalnum() or char in "_-" else "_" for char in source)
    return safe.strip("_") or "UNKNOWN"
