"""Business service for explicit, provenance-safe offline supplementation."""

from __future__ import annotations

from data_module.point_layout import metadata_paths

import csv
import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from uuid import uuid4

from data_module.dataset_v2_writer import DATASET_V2_INDEX_HEADER, SCHEMA_VERSION
from data_module.dataset_writer_activity import (
    acquire_supplement_link_lock,
    inspect_dataset_writer_activity,
)
from data_module.offline_supplement_contract import (
    FORMAL_SUPPLEMENT,
    LivePointTarget,
    OfflineSupplementContext,
    SupplementLinkResult,
)


LINEAGE_FILENAME = "offline_supplement_lineage.json"
CANDIDATE_FILENAME = "formal_supplement_candidate.json"
TRANSACTION_DIR = "offline_supplement_transactions"


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_csv(path: Path, header: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=header, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_json(path: Path) -> dict:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        return {}


def _read_csv(path: Path) -> tuple[list[str], list[dict]]:
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def _sha256_file(path: str | os.PathLike) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _stable_hash(payload: object) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _optional_float(value):
    if value in (None, ""):
        return None
    return float(value)


def _required_float(value, label: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"live point has invalid {label}") from exc


class OfflineSupplementService:
    """Discover, confirm and link formal offline supplement candidates."""

    def __init__(self):
        self.transaction_fault_hook = None

    def discover_live_points(self, dataset_root: str | os.PathLike) -> list[LivePointTarget]:
        root = Path(dataset_root).expanduser().resolve()
        index_path = root / "dataset_index_v2.csv"
        if not index_path.is_file():
            raise ValueError(f"live Dataset v2 index not found: {index_path}")
        header, rows = _read_csv(index_path)
        missing = [field for field in DATASET_V2_INDEX_HEADER if field not in header]
        if missing:
            raise ValueError(
                "live dataset schema is incompatible; run a separate schema migration: "
                + ", ".join(missing)
            )
        if any(str(row.get("schema_version") or "") != SCHEMA_VERSION for row in rows):
            raise ValueError(
                f"live dataset must already use schema {SCHEMA_VERSION}; linkage will not upgrade it"
            )
        dataset_identity = _stable_hash(
            {"resolved_dataset_root": os.path.normcase(str(root)), "schema": SCHEMA_VERSION}
        )
        targets = []
        seen = set()
        for row in rows:
            identity = (
                str(row.get("run_id") or ""),
                str(row.get("point_id") or ""),
                str(row.get("seq_id") or ""),
            )
            if not all(identity):
                raise ValueError("live Dataset v2 contains a row without run_id/point_id/seq_id")
            if identity in seen:
                raise ValueError(f"duplicate live point identity: {identity}")
            seen.add(identity)
            metadata_path, metadata = self._find_point_metadata(root, identity)
            target_payload = self._target_fingerprint_payload(row, metadata)
            targets.append(
                LivePointTarget(
                    dataset_root=str(root),
                    dataset_identity=dataset_identity,
                    run_id=identity[0],
                    point_id=identity[1],
                    seq_id=identity[2],
                    target_fingerprint=_stable_hash(target_payload),
                    point_metadata_path=str(metadata_path),
                    oil_before_mbar=_optional_float(row.get("oil_target_before_mbar")),
                    oil_after_mbar=_required_float(
                        row.get("oil_target_after_mbar"), "oil_target_after_mbar"
                    ),
                    water_before_mbar=_optional_float(row.get("water_target_before_mbar")),
                    water_after_mbar=_required_float(
                        row.get("water_target_after_mbar"), "water_target_after_mbar"
                    ),
                    generation_state_sequence=str(
                        row.get("droplet_generation_state_sequence") or ""
                    ),
                    vision_recipe_sequence=str(row.get("vision_recipe_sequence") or ""),
                    source_video_ref=str(metadata.get("source_video_ref") or ""),
                    existing_supplement_path=str(
                        row.get("offline_supplement_path") or ""
                    ),
                )
            )
        return targets

    def confirm_context(
        self,
        *,
        dataset_root: str | os.PathLike,
        run_id: str,
        point_id: str,
        seq_id: str,
        offline_source_path: str | os.PathLike,
        operator_confirmed: bool,
    ) -> OfflineSupplementContext:
        if not operator_confirmed:
            raise ValueError("formal supplement target requires final operator confirmation")
        source = Path(offline_source_path).expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"offline source video not found: {source}")
        matches = [
            target
            for target in self.discover_live_points(dataset_root)
            if target.run_id == str(run_id)
            and target.point_id == str(point_id)
            and target.seq_id == str(seq_id)
        ]
        if len(matches) != 1:
            raise ValueError("formal supplement target is missing or ambiguous")
        return OfflineSupplementContext(
            mode=FORMAL_SUPPLEMENT,
            target=matches[0],
            operator_confirmed=True,
            offline_source_path=str(source),
            offline_source_sha256=_sha256_file(source),
        )

    def link_committed_offline_point(
        self,
        context: OfflineSupplementContext,
        commit_result: dict | None,
    ) -> SupplementLinkResult:
        if not context.is_formal:
            return SupplementLinkResult(status="ordinary_no_link")
        if not context.operator_confirmed or context.target is None:
            return SupplementLinkResult(status="rejected", reason="unconfirmed target")
        try:
            candidate, sidecar = self._build_candidate(context, commit_result)
        except (OSError, TypeError, ValueError) as exc:
            return SupplementLinkResult(status="rejected", reason=str(exc))
        _atomic_json(sidecar, candidate)
        target = context.target
        try:
            with acquire_supplement_link_lock(target.dataset_root):
                recovered = self.recover_incomplete_transactions(target.dataset_root)
                if any(
                    item.get("stage") == "RECONCILIATION_REQUIRED"
                    for item in recovered
                ) or self._has_reconciliation_required(target.dataset_root):
                    return self._pending(
                        candidate,
                        sidecar,
                        "an earlier supplement transaction requires reconciliation",
                    )
                activity = inspect_dataset_writer_activity(target.dataset_root)
                if activity["active"]:
                    return self._pending(candidate, sidecar, "live dataset writer is active")
                current = self._reload_exact_target(target)
                if current.target_fingerprint != target.target_fingerprint:
                    return self._pending(candidate, sidecar, "live target changed after confirmation")
                return self._publish_authority(current, candidate, sidecar)
        except Exception as exc:
            return self._pending(candidate, sidecar, str(exc))

    def recover_incomplete_transactions(self, dataset_root: str | os.PathLike) -> list[dict]:
        transaction_root = Path(dataset_root).resolve() / "migration_reports" / TRANSACTION_DIR
        recovered = []
        if not transaction_root.exists():
            return recovered
        for journal_path in transaction_root.glob("*/transaction.json"):
            journal = _read_json(journal_path)
            if journal.get("stage") not in {"PREPARED", "APPLYING"}:
                continue
            try:
                self._restore_transaction(journal)
                journal["stage"] = "ROLLED_BACK_AFTER_RESTART"
            except OSError as exc:
                journal["stage"] = "RECONCILIATION_REQUIRED"
                journal["recovery_error"] = f"{type(exc).__name__}: {exc}"
            _atomic_json(journal_path, journal)
            recovered.append(journal)
        return recovered

    @staticmethod
    def _has_reconciliation_required(dataset_root: str | os.PathLike) -> bool:
        transaction_root = (
            Path(dataset_root).resolve() / "migration_reports" / TRANSACTION_DIR
        )
        return any(
            _read_json(path).get("stage") == "RECONCILIATION_REQUIRED"
            for path in transaction_root.glob("*/transaction.json")
        ) if transaction_root.exists() else False

    def _build_candidate(self, context, commit_result):
        result = dict(commit_result or {})
        required = [
            "run_id",
            "point_id",
            "seq_id",
            "transaction_id",
            "point_dir",
            "point_metadata_path",
        ]
        missing = [field for field in required if not str(result.get(field) or "")]
        if missing or not result.get("durably_committed"):
            raise ValueError("offline point is not durably committed: " + ", ".join(missing))
        point_dir = Path(result["point_dir"]).resolve()
        metadata_path = Path(result["point_metadata_path"]).resolve()
        metadata = _read_json(metadata_path)
        if (
            metadata.get("run_id") != result["run_id"]
            or metadata.get("point_id") != result["point_id"]
            or metadata.get("transaction_id") != result["transaction_id"]
        ):
            raise ValueError("offline commit identity does not match point metadata")
        target = context.target
        supplement_id = "SUP_" + _stable_hash(
            {
                "dataset_identity": target.dataset_identity,
                "live_point_id": target.point_id,
                "offline_run_id": result["run_id"],
                "offline_point_id": result["point_id"],
                "offline_transaction_id": result["transaction_id"],
            }
        )[:20]
        candidate = {
            "schema_version": "offline-supplement-candidate-v1",
            "supplement_id": supplement_id,
            "status": "EVIDENCE_COMMITTED",
            "created_unix_sec": time.time(),
            "live_target": target.to_dict(),
            "offline_evidence": {
                "run_id": result["run_id"],
                "point_id": result["point_id"],
                "seq_id": result["seq_id"],
                "transaction_id": result["transaction_id"],
                "point_dir": str(point_dir),
                "point_metadata_path": str(metadata_path),
                "source_video_path": context.offline_source_path,
                "source_video_sha256": context.offline_source_sha256,
            },
            "operator_confirmation": {
                "confirmed": True,
                "machine_source_identity_match": "not_proven",
            },
        }
        return candidate, point_dir / CANDIDATE_FILENAME

    def _publish_authority(self, target, candidate, sidecar):
        root = Path(target.dataset_root)
        v2_path = root / "dataset_index_v2.csv"
        v2_header, v2_rows = _read_csv(v2_path)
        matches = [
            row
            for row in v2_rows
            if row.get("run_id") == target.run_id
            and row.get("point_id") == target.point_id
            and row.get("seq_id") == target.seq_id
        ]
        if len(matches) != 1:
            return self._pending(candidate, sidecar, "live target identity became ambiguous")
        authoritative_path = candidate["offline_evidence"]["point_dir"]
        matches[0]["offline_supplemented"] = "true"
        matches[0]["offline_supplement_path"] = authoritative_path

        metadata_path = Path(target.point_metadata_path)
        metadata = _read_json(metadata_path)
        metadata["offline_supplemented"] = True
        metadata["offline_supplement_path"] = authoritative_path

        lineage_path = metadata_path.parent / LINEAGE_FILENAME
        lineage = _read_json(lineage_path) or {
            "schema_version": "offline-supplement-lineage-v1",
            "live_target": {
                "dataset_identity": target.dataset_identity,
                "run_id": target.run_id,
                "point_id": target.point_id,
                "seq_id": target.seq_id,
            },
            "authoritative_supplement_id": "",
            "candidates": [],
        }
        existing_path = str(target.existing_supplement_path or "")
        if existing_path and not lineage.get("candidates"):
            lineage["candidates"] = [
                {
                    "supplement_id": "LEGACY_" + _stable_hash(existing_path)[:16],
                    "status": "SUPERSEDED",
                    "offline_evidence": {"point_dir": existing_path},
                    "provenance": "pre-lineage authority imported without rewrite",
                }
            ]
        candidates = []
        for item in list(lineage.get("candidates") or []):
            stored = dict(item)
            if stored.get("status") == "AUTHORITATIVE":
                stored["status"] = "SUPERSEDED"
                stored["superseded_by"] = candidate["supplement_id"]
            if stored.get("supplement_id") != candidate["supplement_id"]:
                candidates.append(stored)
        authoritative_candidate = dict(candidate)
        authoritative_candidate["status"] = "AUTHORITATIVE"
        authoritative_candidate["linked_unix_sec"] = time.time()
        candidates.append(authoritative_candidate)
        lineage["candidates"] = candidates
        lineage["authoritative_supplement_id"] = candidate["supplement_id"]

        payloads = [(v2_path, ("csv", v2_header, v2_rows)), (metadata_path, ("json", metadata)), (lineage_path, ("json", lineage))]
        legacy_path = root / "dataset_index.csv"
        legacy_note = "legacy index absent"
        if legacy_path.is_file():
            legacy_header, legacy_rows = _read_csv(legacy_path)
            legacy_matches = [row for row in legacy_rows if row.get("seq_id") == target.seq_id]
            if len(legacy_matches) == 1 and all(
                field in legacy_header
                for field in ("offline_supplemented", "offline_supplement_path")
            ):
                legacy_matches[0]["offline_supplemented"] = "true"
                legacy_matches[0]["offline_supplement_path"] = authoritative_path
                payloads.append((legacy_path, ("csv", legacy_header, legacy_rows)))
                legacy_note = "updated exact unique seq projection"
            else:
                legacy_note = "not updated: missing fields or non-unique seq_id"

        try:
            self._commit_transaction(root, candidate["supplement_id"], payloads)
        except Exception as exc:
            return self._pending(
                candidate,
                sidecar,
                f"link transaction rolled back: {type(exc).__name__}: {exc}",
            )
        candidate.update(
            {
                "status": "AUTHORITATIVE",
                "linked_unix_sec": time.time(),
                "authoritative_path": authoritative_path,
                "legacy_projection": legacy_note,
            }
        )
        _atomic_json(sidecar, candidate)
        return SupplementLinkResult(
            status="authoritative",
            supplement_id=candidate["supplement_id"],
            authoritative_path=authoritative_path,
            candidate_sidecar_path=str(sidecar),
        )

    def _commit_transaction(self, root: Path, supplement_id: str, payloads):
        txn_dir = root / "migration_reports" / TRANSACTION_DIR / supplement_id
        txn_dir.mkdir(parents=True, exist_ok=True)
        journal_path = txn_dir / "transaction.json"
        entries = []
        for index, (target, payload) in enumerate(payloads):
            target = Path(target)
            backup = txn_dir / f"{index:02d}.backup"
            prepared = txn_dir / f"{index:02d}.prepared"
            existed = target.exists()
            if existed:
                shutil.copy2(target, backup)
            kind = payload[0]
            if kind == "json":
                _atomic_json(prepared, payload[1])
            else:
                _atomic_csv(prepared, payload[1], payload[2])
            entries.append(
                {
                    "target": str(target),
                    "backup": str(backup),
                    "prepared": str(prepared),
                    "existed": existed,
                }
            )
        journal = {
            "schema_version": "offline-supplement-link-transaction-v1",
            "supplement_id": supplement_id,
            "stage": "PREPARED",
            "entries": entries,
        }
        _atomic_json(journal_path, journal)
        try:
            journal["stage"] = "APPLYING"
            _atomic_json(journal_path, journal)
            for index, entry in enumerate(entries):
                os.replace(entry["prepared"], entry["target"])
                if callable(self.transaction_fault_hook):
                    self.transaction_fault_hook(index, entry["target"])
            journal["stage"] = "COMMITTED"
            journal["committed_unix_sec"] = time.time()
            _atomic_json(journal_path, journal)
        except Exception:
            try:
                self._restore_transaction(journal)
                journal["stage"] = "ROLLED_BACK"
            except OSError as recovery_error:
                journal["stage"] = "RECONCILIATION_REQUIRED"
                journal["recovery_error"] = str(recovery_error)
            _atomic_json(journal_path, journal)
            raise

    @staticmethod
    def _restore_transaction(journal: dict) -> None:
        for entry in reversed(list(journal.get("entries") or [])):
            target = Path(entry["target"])
            backup = Path(entry["backup"])
            if entry.get("existed"):
                if not backup.is_file():
                    raise OSError(f"missing transaction backup: {backup}")
                shutil.copy2(backup, target)
            else:
                target.unlink(missing_ok=True)

    def _reload_exact_target(self, expected: LivePointTarget) -> LivePointTarget:
        matches = [
            target
            for target in self.discover_live_points(expected.dataset_root)
            if target.run_id == expected.run_id
            and target.point_id == expected.point_id
            and target.seq_id == expected.seq_id
        ]
        if len(matches) != 1:
            raise RuntimeError("confirmed live target no longer resolves exactly")
        if matches[0].dataset_identity != expected.dataset_identity:
            raise RuntimeError("live dataset identity changed after confirmation")
        return matches[0]

    @staticmethod
    def _pending(candidate: dict, sidecar: Path, reason: str) -> SupplementLinkResult:
        candidate["status"] = "PENDING_LINK"
        candidate["pending_reason"] = str(reason)
        candidate["updated_unix_sec"] = time.time()
        _atomic_json(sidecar, candidate)
        return SupplementLinkResult(
            status="pending_link",
            supplement_id=str(candidate.get("supplement_id") or ""),
            candidate_sidecar_path=str(sidecar),
            reason=str(reason),
        )

    @staticmethod
    def _find_point_metadata(root: Path, identity: tuple[str, str, str]):
        matches = []
        for path in metadata_paths(root):
            metadata = _read_json(path)
            if (
                str(metadata.get("run_id") or "") == identity[0]
                and str(metadata.get("point_id") or "") == identity[1]
                and str(metadata.get("seq_id") or "") == identity[2]
            ):
                matches.append((path, metadata))
        if len(matches) != 1:
            raise ValueError(f"point metadata is missing or ambiguous: {identity}")
        return matches[0]

    @staticmethod
    def _target_fingerprint_payload(row: dict, metadata: dict) -> dict:
        return {
            "index": {field: row.get(field, "") for field in DATASET_V2_INDEX_HEADER},
            "metadata": {
                key: metadata.get(key, "")
                for key in (
                    "schema_version",
                    "run_id",
                    "point_id",
                    "seq_id",
                    "transaction_id",
                    "source_video_ref",
                    "record_status",
                    "offline_supplemented",
                    "offline_supplement_path",
                )
            },
        }
