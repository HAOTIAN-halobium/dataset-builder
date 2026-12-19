from __future__ import annotations

from data_module.fixed_point_payload import representative_records
from data_module.point_layout import metadata_paths, point_directory

import csv
import hashlib
import json
import math
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from data_module.human_label_contract import (
    HUMAN_LABEL_FIELDS,
    empty_human_label_fields,
)
from data_module.dataset_writer_activity import (
    DATASET_INDEX_MUTATION_LOCK,
    inspect_dataset_writer_activity,
)
from data_module.point_commit_transaction import (
    append_csv_row_idempotent,
    write_jsonl_atomic,
)

SCHEMA_VERSION = "2.3.0"
CONTRACT_PATH = Path(__file__).resolve().parent / "contracts" / "dataset_v2_contract.json"
CONTRACT_V2_1_EXTENSION_PATH = (
    Path(__file__).resolve().parent / "contracts" / "dataset_v2_1_extension.json"
)
CONTRACT_V2_2_EXTENSION_PATH = (
    Path(__file__).resolve().parent / "contracts" / "dataset_v2_2_extension.json"
)
CONTRACT_V2_3_EXTENSION_PATH = (
    Path(__file__).resolve().parent / "contracts" / "dataset_v2_3_extension.json"
)
DATASET_V2_INDEX_FILENAME = "dataset_index_v2.csv"


def _load_contract() -> dict[str, Any]:
    base = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    v2_1 = json.loads(CONTRACT_V2_1_EXTENSION_PATH.read_text(encoding="utf-8"))
    v2_2 = json.loads(CONTRACT_V2_2_EXTENSION_PATH.read_text(encoding="utf-8"))
    v2_3 = json.loads(CONTRACT_V2_3_EXTENSION_PATH.read_text(encoding="utf-8"))
    if v2_1.get("extends") != base.get("schema_version"):
        raise ValueError("Dataset v2.1 extension does not match frozen v2 base")
    if v2_2.get("extends") != v2_1.get("schema_version"):
        raise ValueError("Dataset v2.2 extension does not match frozen v2.1 extension")
    if v2_3.get("extends") != v2_2.get("schema_version"):
        raise ValueError("Dataset v2.3 extension does not match frozen v2.2 extension")
    merged = dict(base)
    merged["fields"] = dict(base.get("fields") or {})
    assets = {key: list(value) for key, value in dict(base.get("assets") or {}).items()}
    for extension in (v2_1, v2_2, v2_3):
        merged["schema_version"] = extension["schema_version"]
        merged["status"] = extension["status"]
        merged["fields"].update(dict(extension.get("fields") or {}))
        for asset, fields in dict(extension.get("asset_extensions") or {}).items():
            target = assets.setdefault(asset, [])
            for field in fields:
                if field not in target:
                    target.append(field)
    merged["assets"] = assets
    return merged


_CONTRACT = _load_contract()
DATASET_V2_INDEX_HEADER = list(_CONTRACT["assets"]["dataset_index"])
DATASET_V2_DROPLET_HEADER = list(_CONTRACT["assets"]["droplets"])
if DATASET_V2_INDEX_HEADER[-1:] != ["steady_state_trigger_source"]:
    raise RuntimeError("Dataset v2.3 index contract is not an append-only v2.2 extension")
DATASET_V2_2_INDEX_HEADER = DATASET_V2_INDEX_HEADER[:-1]
DATASET_V2_2_SCHEMA_VERSION = "2.2.0"


class DatasetSchemaMigrationRequired(RuntimeError):
    """Raised by the read-only startup preflight before hardware is opened."""

    def __init__(self, details: Mapping[str, Any]):
        self.details = dict(details)
        super().__init__(
            "dataset_index_v2.csv requires explicit v2.2 -> v2.3 migration"
        )


class DatasetV2PointStore:
    """Canonical versioned point-owned persistence shared by live and offline writers."""

    def __init__(self, output_dir, *, run_id=None, run_metadata=None):
        self.output_dir = Path(output_dir)
        self.points_dir = self.output_dir / "points"
        self.runs_dir = self.output_dir / "runs"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.points_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.output_dir / DATASET_V2_INDEX_FILENAME
        self.run_id = str(run_id or _new_run_id())
        self._ensure_index(repair_values=False)
        self._write_run_metadata(dict(run_metadata or {}))

    @classmethod
    def inspect_index_schema(cls, output_dir) -> dict[str, Any]:
        """Inspect the v2 index without creating directories, files, or runs."""

        index_path = Path(output_dir) / DATASET_V2_INDEX_FILENAME
        result: dict[str, Any] = {
            "index_path": str(index_path.resolve()),
            "required_schema_version": SCHEMA_VERSION,
            "status": "new_root",
            "found_schema_version": "",
            "row_count": 0,
            "reason": "index_absent",
        }
        if not index_path.exists():
            return result
        if not index_path.is_file() or index_path.stat().st_size == 0:
            result.update(
                status="incompatible_or_corrupt",
                reason="index_missing_regular_nonempty_file",
            )
            return result
        try:
            with index_path.open("r", newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
        except (OSError, UnicodeError, csv.Error) as exc:
            result.update(
                status="incompatible_or_corrupt",
                reason=f"index_read_failed:{type(exc).__name__}",
            )
            return result
        if not rows:
            result.update(status="incompatible_or_corrupt", reason="index_has_no_header")
            return result
        header = rows[0]
        data_rows = rows[1:]
        result["row_count"] = len(data_rows)
        if header == DATASET_V2_INDEX_HEADER:
            expected_width = len(DATASET_V2_INDEX_HEADER)
            expected_version = SCHEMA_VERSION
            success_status = "current_v23"
        elif header == DATASET_V2_2_INDEX_HEADER:
            expected_width = len(DATASET_V2_2_INDEX_HEADER)
            expected_version = DATASET_V2_2_SCHEMA_VERSION
            success_status = "migration_required_v22"
        else:
            result.update(
                status="incompatible_or_corrupt",
                reason="header_is_not_exact_v22_or_v23",
            )
            return result
        for row_number, row in enumerate(data_rows, start=2):
            if len(row) != expected_width:
                result.update(
                    status="incompatible_or_corrupt",
                    reason=(
                        f"row_{row_number}_width_{len(row)}_expected_{expected_width}"
                    ),
                )
                return result
            found_version = str(row[0])
            if found_version != expected_version:
                result.update(
                    status="incompatible_or_corrupt",
                    found_schema_version=found_version,
                    reason=(
                        f"row_{row_number}_schema_{found_version!r}_expected_"
                        f"{expected_version!r}"
                    ),
                )
                return result
        result.update(
            status=success_status,
            found_schema_version=expected_version,
            reason="schema_valid",
        )
        return result

    @classmethod
    def require_compatible_index(cls, output_dir) -> dict[str, Any]:
        """Fail read-only before hardware setup when an index is not writable."""

        details = cls.inspect_index_schema(output_dir)
        if details["status"] in {"new_root", "current_v23"}:
            return details
        if details["status"] == "migration_required_v22":
            raise DatasetSchemaMigrationRequired(details)
        raise ValueError(
            "dataset_index_v2.csv is incompatible or corrupt: "
            f"{details['index_path']} ({details['reason']})"
        )

    @classmethod
    def migrate_v22_index_to_v23(
        cls,
        output_dir,
        *,
        expected_source_sha256: str | None = None,
    ) -> Path:
        """Narrow migration preserving every old field except schema_version."""

        root = Path(output_dir).resolve()
        index_path = root / DATASET_V2_INDEX_FILENAME
        if not root.is_dir():
            raise FileNotFoundError(f"dataset root does not exist: {root}")
        activity = inspect_dataset_writer_activity(root)
        if activity["active"]:
            raise RuntimeError("dataset writer is active; stop it before migration")
        details = cls.inspect_index_schema(root)
        if details["status"] != "migration_required_v22":
            raise RuntimeError(
                "narrow v2.2 -> v2.3 migration requires an exact, valid v2.2 index; "
                f"found {details['status']} ({details['reason']})"
            )
        source_sha256 = _file_sha256(index_path)
        expected_hash = str(expected_source_sha256 or "").strip().lower()
        if expected_hash and source_sha256.lower() != expected_hash:
            raise RuntimeError(
                "dataset index changed after review; expected SHA256 "
                f"{expected_hash}, found {source_sha256}"
            )

        lock_path = root / DATASET_INDEX_MUTATION_LOCK
        try:
            lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise RuntimeError("dataset v2 index migration is already running") from exc
        backup_path: Path | None = None
        replaced = False
        stamp = time.strftime("%Y%m%d_%H%M%S")
        try:
            with os.fdopen(lock_fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "pid": os.getpid(),
                        "operation": "narrow_v22_to_v23_index_migration",
                        "source_sha256": source_sha256,
                    },
                    handle,
                )
                handle.flush()
                os.fsync(handle.fileno())
            activity = inspect_dataset_writer_activity(root)
            if activity["active"]:
                raise RuntimeError("dataset writer became active during migration startup")
            locked_details = cls.inspect_index_schema(root)
            locked_sha256 = _file_sha256(index_path)
            if locked_details["status"] != "migration_required_v22":
                raise RuntimeError("dataset index schema changed during migration startup")
            if locked_sha256 != source_sha256:
                raise RuntimeError("dataset index content changed during migration startup")

            with index_path.open("r", newline="", encoding="utf-8-sig") as handle:
                source_rows = list(csv.reader(handle))
            report_dir = root / "migration_reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            backup_path = report_dir / (
                "dataset_index_v2.pre_schema_2_3_"
                f"{stamp}_{uuid.uuid4().hex}.csv"
            )
            shutil.copy2(index_path, backup_path)
            _fsync_file(backup_path)
            backup_sha256 = _file_sha256(backup_path)
            if backup_sha256 != source_sha256:
                raise RuntimeError("migration backup hash does not match the source index")

            migrated_rows = [DATASET_V2_INDEX_HEADER]
            for source_row in source_rows[1:]:
                migrated_rows.append(
                    [SCHEMA_VERSION, *source_row[1:], "not_recorded_legacy"]
                )
            _write_csv_rows_atomic(index_path, migrated_rows)
            replaced = True
            verification = _verify_narrow_v22_to_v23_preservation(
                backup_path,
                index_path,
            )
            report = {
                "operation": "narrow_dataset_v22_to_v23_index_migration",
                "target_schema_version": SCHEMA_VERSION,
                "timestamp_local": stamp,
                "index_path": str(index_path),
                "backup_path": str(backup_path),
                "before_sha256": source_sha256,
                "backup_sha256": backup_sha256,
                "after_sha256": _file_sha256(index_path),
                "writer_activity_checked": True,
                "existing_value_preservation": verification,
            }
            _write_json_atomic(
                report_dir / f"dataset_v22_to_v23_migration_{stamp}_{uuid.uuid4().hex}.json",
                report,
            )
            return index_path
        except BaseException as exc:
            if replaced and backup_path is not None and backup_path.exists():
                _restore_file_atomic(backup_path, index_path)
                if _file_sha256(index_path) != source_sha256:
                    raise RuntimeError(
                        "migration failed and automatic restoration could not be verified"
                    ) from exc
            raise
        finally:
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass

    @classmethod
    def upgrade_existing_index(cls, output_dir) -> Path:
        """Apply an explicit, backed-up index repair without creating a run."""

        store = cls.__new__(cls)
        store.output_dir = Path(output_dir)
        store.points_dir = store.output_dir / "points"
        store.index_path = store.output_dir / DATASET_V2_INDEX_FILENAME
        store.output_dir.mkdir(parents=True, exist_ok=True)
        report_dir = store.output_dir / "migration_reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        lock_path = report_dir / ".dataset_v2_index_migration.lock"
        try:
            lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise RuntimeError("dataset v2 index migration is already running") from exc
        try:
            os.close(lock_fd)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            backup_path = ""
            before_hash = _file_sha256(store.index_path)
            if store.index_path.exists():
                version_token = SCHEMA_VERSION.replace(".", "_")
                backup = report_dir / (
                    f"dataset_index_v2.pre_schema_{version_token}_{stamp}.csv"
                )
                shutil.copy2(store.index_path, backup)
                backup_path = str(backup)
            store._ensure_index(repair_values=True)
            report = {
                "operation": "explicit_dataset_v2_index_projection_repair",
                "target_schema_version": SCHEMA_VERSION,
                "timestamp_local": stamp,
                "index_path": str(store.index_path),
                "backup_path": backup_path,
                "before_sha256": before_hash,
                "after_sha256": _file_sha256(store.index_path),
                "operator_precondition": "run only while dataset writers are stopped",
                "migration_lock": str(lock_path),
            }
            _write_json_atomic(
                report_dir / f"dataset_v2_index_repair_{stamp}.json", report
            )
            return store.index_path
        finally:
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass

    def next_seq_id(self) -> str:
        maximum = 0
        if self.index_path.exists():
            with self.index_path.open("r", newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    seq_id = str(row.get("seq_id") or "")
                    try:
                        maximum = max(maximum, int(seq_id.split("_")[-1]))
                    except (TypeError, ValueError):
                        continue
        for metadata_path in metadata_paths(self.output_dir):
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                maximum = max(
                    maximum,
                    int(str(metadata.get("seq_id") or "").split("_")[-1]),
                )
            except (OSError, ValueError, TypeError):
                continue
        return f"SEQ_{maximum + 1:03d}"

    def make_point_id(self, seq_id) -> str:
        safe_seq = _safe_token(seq_id or "SEQ_UNKNOWN")
        return f"{_safe_token(self.run_id)}_{safe_seq}"

    def write_point(
        self,
        *,
        seq_id,
        point_id,
        oil_target_after_mbar,
        water_target_after_mbar,
        oil_target_before_mbar=None,
        water_target_before_mbar=None,
        droplets: Iterable[Mapping[str, object]] = (),
        point_metadata=None,
        source_video_refs=(),
        pressure_trace_ref="",
        timeline_ref="",
        record_status="committed",
        interruption_reason="",
        transaction_id="",
        transition_observations=(),
        measurement_observations=(),
        audit_droplets: Iterable[Mapping[str, object]] = (),
        publish_index=True,
        prepared_rows=None,
    ) -> dict[str, Any]:
        point_id = str(point_id)
        seq_id = str(seq_id)
        point_dir = point_directory(self.output_dir, point_id)
        if (point_dir / "point_metadata.json").exists():
            result = self._load_published_point(
                point_dir,
                point_id=point_id,
                seq_id=seq_id,
                transaction_id=transaction_id,
                record_status=record_status,
            )
            if publish_index:
                self.commit_index(result["index_row"])
            result["index_published"] = bool(publish_index)
            return result

        from uuid import uuid4
        staging_dir = point_dir.parent / f".{_safe_token(point_id)}.{uuid4().hex}.staging"
        staging_dir.mkdir(parents=True, exist_ok=False)

        generic = (point_metadata or {}).get('pressure_data_profile') == 'channels-v1'
        if generic:
            from automation_module.sequences.pressure_channel_configuration import PressureChannelConfiguration, normalized_pressure_map
            channel_metadata = dict(point_metadata or {})
            configuration = PressureChannelConfiguration.from_dict(channel_metadata['pressure_channel_configuration'])
            normalized_pressure_map(channel_metadata['pressure_targets_mbar'], configuration, label='point targets')
            if channel_metadata.get('pressure_before_mbar'):
                normalized_pressure_map(channel_metadata['pressure_before_mbar'], configuration, label='point before pressures')
        before_oil = None if generic else _finite_or_none(oil_target_before_mbar)
        before_water = None if generic else _finite_or_none(water_target_before_mbar)
        after_oil = None if generic else _required_finite(oil_target_after_mbar, "oil_target_after_mbar")
        after_water = None if generic else _required_finite(water_target_after_mbar, "water_target_after_mbar")
        unknown_ordinal = self._next_unknown_ordinal() if not generic and (before_oil is None or before_water is None) else None
        stem = _safe_token(seq_id) + '_channels' if generic else build_pressure_aware_stem(
            seq_id, before_oil, after_oil, before_water, after_water, unknown_ordinal=unknown_ordinal)
        droplets = list(droplets)
        audit_droplets = list(audit_droplets)
        channel_evidence_ref = ''
        if generic:
            channel_path = staging_dir / 'droplet_pressure_channels_v1.jsonl'
            with channel_path.open('x', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(schema_version='droplet-pressure-channels-1', kind='configuration',
                    run_id=self.run_id, point_id=point_id, seq_id=seq_id,
                    channel_configuration=(point_metadata or {}).get('pressure_channel_configuration'),
                    targets_mbar=(point_metadata or {}).get('pressure_targets_mbar')),
                    ensure_ascii=False) + '\n')
                for category, rows in (('measurement', droplets), ('nonmeasurement', audit_droplets)):
                    for source in rows:
                        stream.write(json.dumps(dict(schema_version='droplet-pressure-channels-1', kind=category,
                            run_id=self.run_id, point_id=point_id, seq_id=seq_id,
                            droplet_id=source.get('droplet_id'), frame_id=source.get('frame_id'),
                            timestamp_monotonic_ns=source.get('timestamp_monotonic_ns'),
                            pressure_trace_ref=source.get('pressure_trace_ref'),
                            channels=source.get('_channel_alignment', {})), ensure_ascii=False) + '\n')
            channel_evidence_ref = _dataset_relative(self.output_dir, point_dir / channel_path.name)
        droplet_name = f"{stem}_droplets.csv"
        droplet_path = staging_dir / droplet_name
        metadata_path = staging_dir / "point_metadata.json"
        published_droplet_path = point_dir / droplet_name
        published_metadata_path = point_dir / "point_metadata.json"

        if prepared_rows is None:
            _write_csv_atomic(droplet_path, DATASET_V2_DROPLET_HEADER, (
                dict(row, schema_version=SCHEMA_VERSION, run_id=self.run_id, point_id=point_id)
                for row in droplets))
        else:
            prepared_rows.droplets.publish(droplet_path)

        normalized_audit_droplets = []
        for source in audit_droplets:
            row = {field: source.get(field, "") for field in DATASET_V2_DROPLET_HEADER}
            row.update({"schema_version": SCHEMA_VERSION, "run_id": self.run_id, "point_id": point_id})
            normalized_audit_droplets.append(row)
        nonmeasurement_audit_ref = ""
        if normalized_audit_droplets:
            audit_path = staging_dir / "nonmeasurement_droplet_events.csv"
            _write_csv_atomic(
                audit_path,
                DATASET_V2_DROPLET_HEADER,
                normalized_audit_droplets,
            )
            nonmeasurement_audit_ref = _dataset_relative(
                self.output_dir,
                point_dir / audit_path.name,
            )

        representative_path = staging_dir / 'representative_measurements.jsonl'
        representative_ref = ''
        algorithm_snapshots: list = []
        records = []
        if prepared_rows is None:
            for category, rows in (('measurement', droplets), ('nonmeasurement', audit_droplets)):
                records.extend(representative_records(rows, point_id, category, algorithm_snapshots))
        else:
            algorithm_snapshots = prepared_rows.snapshots
        algorithm_ref = ''
        if algorithm_snapshots:
            from data_module.point_layout import write_json
            write_json(staging_dir / 'algorithm_snapshots.json', {
                'schema_version': 'actual-algorithm-snapshots-v1',
                'snapshots': {'A' + str(i+1): value for i, value in enumerate(algorithm_snapshots)}})
            algorithm_ref = _dataset_relative(self.output_dir, point_dir / 'algorithm_snapshots.json')
        if records or (prepared_rows is not None and prepared_rows.representatives.data):
            if prepared_rows is not None:
                prepared_rows.representatives.publish(representative_path)
            else:
                write_jsonl_atomic(representative_path, records)
            representative_ref = _dataset_relative(self.output_dir, point_dir / representative_path.name)
        video_refs = [str(item) for item in source_video_refs if str(item or "").strip()]
        metadata_source = dict(point_metadata or {})
        human_labels = empty_human_label_fields()
        human_labels.update(
            {
                field: metadata_source[field]
                for field in HUMAN_LABEL_FIELDS
                if field in metadata_source
            }
        )
        observations = (list(transition_observations) if prepared_rows is None else prepared_rows.transitions.data)
        transition_evidence_ref = ""
        if observations:
            transition_path = staging_dir / "transition_observations.jsonl"
            if prepared_rows is None:
                write_jsonl_atomic(transition_path, observations)
            else:
                prepared_rows.transitions.publish(transition_path)
            transition_evidence_ref = _dataset_relative(
                self.output_dir,
                point_dir / transition_path.name,
            )
        measurement_records = [dict(item) for item in measurement_observations]
        measurement_observation_ref = ""
        if measurement_records:
            measurement_path = staging_dir / "measurement_observations.jsonl"
            write_jsonl_atomic(measurement_path, measurement_records)
            measurement_observation_ref = _dataset_relative(
                self.output_dir,
                point_dir / measurement_path.name,
            )
        epoch_records = [dict(item) for item in metadata_source.pop("vision_epoch_records", [])]
        epoch_trace_ref = str(metadata_source.get("vision_epoch_trace_ref") or "")
        if epoch_records:
            epoch_path = staging_dir / "vision_epochs.jsonl"
            write_jsonl_atomic(epoch_path, epoch_records)
            epoch_trace_ref = _dataset_relative(
                self.output_dir,
                point_dir / epoch_path.name,
            )

        metadata = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "point_id": point_id,
            "seq_id": seq_id,
            "algorithm_cartridge_id": str(metadata_source.get("algorithm_cartridge_id") or "unknown"),
            "algorithm_profile_id": str(metadata_source.get("algorithm_profile_id") or ""),
            "algorithm_version": str(metadata_source.get("algorithm_version") or ""),
            "source_video_ref": ";".join(video_refs),
            "pressure_trace_ref": str(pressure_trace_ref or ""),
            "timeline_ref": str(timeline_ref or ""),
            "record_status": str(record_status),
            "interruption_reason": str(interruption_reason or ""),
            "transaction_id": str(transaction_id or ""),
            "transition_evidence_ref": transition_evidence_ref,
            "measurement_observation_ref": measurement_observation_ref,
            "nonmeasurement_audit_ref": nonmeasurement_audit_ref,
            **human_labels,
            "droplet_generation_state_sequence": str(
                metadata_source.get("droplet_generation_state_sequence") or ""
            ),
            "vision_recipe_sequence": str(
                metadata_source.get("vision_recipe_sequence") or ""
            ),
            "vision_epoch_trace_ref": epoch_trace_ref,
            "measurement_availability": str(
                metadata_source.get("measurement_availability") or "available"
            ),
            "steady_state_outcome": str(
                metadata_source.get("steady_state_outcome") or "not_recorded"
            ),
            "steady_state_trigger_source": str(
                metadata_source.get("steady_state_trigger_source") or "not_recorded"
            ),
            "offline_supplemented": _truthy_bool(
                metadata_source.get("offline_supplemented", False)
            ),
            "offline_supplement_path": str(
                metadata_source.get("offline_supplement_path") or ""
            ),
            **({'channel_pressure_evidence_ref': channel_evidence_ref} if generic else {}),
            "assets": {
                "representative_measurements_ref": representative_ref,
                "algorithm_snapshots_ref": algorithm_ref,
                **({'channel_pressure_evidence_ref': channel_evidence_ref} if generic else {}),
                "droplet_table_ref": _dataset_relative(
                    self.output_dir, published_droplet_path
                ),
                "source_video_refs": video_refs,
                "transition_observation_ref": transition_evidence_ref,
                "measurement_observation_ref": measurement_observation_ref,
                "nonmeasurement_droplet_events_ref": nonmeasurement_audit_ref,
            },
            "transition": _transition_values(before_oil, after_oil, before_water, after_water),
        }
        for key, value in metadata_source.items():
            if key not in {
                "schema_version",
                "run_id",
                "point_id",
                "seq_id",
                "vision_epoch_trace_ref",
            }:
                metadata[str(key)] = value
        _write_json_atomic(metadata_path, metadata)

        index_row = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "point_id": point_id,
            "seq_id": seq_id,
            **_transition_values(before_oil, after_oil, before_water, after_water),
            "record_status": str(record_status),
            **human_labels,
            "droplet_generation_state_sequence": metadata[
                "droplet_generation_state_sequence"
            ],
            "vision_recipe_sequence": metadata["vision_recipe_sequence"],
            "vision_epoch_trace_ref": epoch_trace_ref,
            "measurement_availability": metadata["measurement_availability"],
            "interruption_reason": metadata["interruption_reason"],
            "steady_state_outcome": metadata["steady_state_outcome"],
            "offline_supplemented": str(
                _truthy_bool(metadata["offline_supplemented"])
            ).lower(),
            "offline_supplement_path": metadata["offline_supplement_path"],
            "steady_state_trigger_source": metadata["steady_state_trigger_source"],
        }
        # Media may already be open in the reserved point directory. Publish
        # metadata last without moving the directory or deleting failed stages.
        point_dir.mkdir(parents=True, exist_ok=True)
        for item in staging_dir.iterdir():
            if item.name != "point_metadata.json":
                item.replace(point_dir / item.name)
        metadata_path.replace(published_metadata_path)
        staging_dir.rmdir()
        if publish_index:
            self.commit_index(index_row)
        return {
            "point_dir": str(point_dir),
            "droplet_path": str(published_droplet_path),
            "point_metadata_path": str(published_metadata_path),
            "point_metadata_ref": _dataset_relative(
                self.output_dir, published_metadata_path
            ),
            "droplet_ref": _dataset_relative(self.output_dir, published_droplet_path),
            "transition_evidence_ref": transition_evidence_ref,
            "measurement_observation_ref": measurement_observation_ref,
            "nonmeasurement_audit_ref": nonmeasurement_audit_ref,
            "index_row": index_row,
            "index_published": bool(publish_index),
        }

    def commit_index(self, index_row, *, retry_policy=None) -> bool:
        """Publish one frozen-v2 index row idempotently by point identity."""

        row = [index_row.get(field, "") for field in DATASET_V2_INDEX_HEADER]
        return append_csv_row_idempotent(
            self.index_path,
            DATASET_V2_INDEX_HEADER,
            row,
            key_field="point_id",
            retry_policy=retry_policy,
            writer_label="DatasetV2",
        )

    def _load_published_point(
        self,
        point_dir,
        *,
        point_id,
        seq_id,
        transaction_id,
        record_status,
    ) -> dict[str, Any]:
        metadata_path = point_dir / "point_metadata.json"
        if not metadata_path.exists():
            raise RuntimeError(
                f"published v2 point lacks metadata and requires reconciliation: {point_dir}"
            )
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if str(metadata.get("point_id") or "") != point_id or str(
            metadata.get("seq_id") or ""
        ) != seq_id:
            raise ValueError(f"published v2 point identity conflict: {point_dir}")
        expected_transaction = str(transaction_id or "")
        if expected_transaction and str(metadata.get("transaction_id") or "") != expected_transaction:
            raise ValueError(f"published v2 point transaction conflict: {point_dir}")
        if str(metadata.get("record_status") or "") != str(record_status or ""):
            raise ValueError(f"published v2 point status conflict: {point_dir}")
        transition = dict(metadata.get("transition") or {})
        index_row: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "point_id": point_id,
            "seq_id": seq_id,
            **{
                field: transition.get(field, "")
                for field in (
                    "oil_target_before_mbar",
                    "oil_target_after_mbar",
                    "oil_target_step_mbar",
                    "water_target_before_mbar",
                    "water_target_after_mbar",
                    "water_target_step_mbar",
                )
            },
            "record_status": str(metadata.get("record_status") or ""),
            **{
                field: metadata.get(field, "")
                for field in HUMAN_LABEL_FIELDS
            },
            "droplet_generation_state_sequence": str(
                metadata.get("droplet_generation_state_sequence") or ""
            ),
            "vision_recipe_sequence": str(metadata.get("vision_recipe_sequence") or ""),
            "vision_epoch_trace_ref": str(metadata.get("vision_epoch_trace_ref") or ""),
            "measurement_availability": str(
                metadata.get("measurement_availability") or "not_recorded_legacy"
            ),
            "interruption_reason": str(metadata.get("interruption_reason") or ""),
            "steady_state_outcome": str(
                metadata.get("steady_state_outcome") or "not_recorded_legacy"
            ),
            "offline_supplemented": str(
                _truthy_bool(metadata.get("offline_supplemented", False))
            ).lower(),
            "offline_supplement_path": str(
                metadata.get("offline_supplement_path") or ""
            ),
            "steady_state_trigger_source": str(
                metadata.get("steady_state_trigger_source") or "not_recorded_legacy"
            ),
        }
        droplet_paths = sorted(point_dir.glob("*_droplets.csv"))
        if len(droplet_paths) != 1:
            raise RuntimeError(
                f"published v2 point has ambiguous droplet assets: {point_dir}"
            )
        droplet_path = droplet_paths[0]
        return {
            "point_dir": str(point_dir),
            "droplet_path": str(droplet_path),
            "point_metadata_path": str(metadata_path),
            "point_metadata_ref": _dataset_relative(self.output_dir, metadata_path),
            "droplet_ref": _dataset_relative(self.output_dir, droplet_path),
            "transition_evidence_ref": str(
                metadata.get("transition_evidence_ref") or ""
            ),
            "nonmeasurement_audit_ref": str(
                metadata.get("nonmeasurement_audit_ref") or ""
            ),
            "index_row": index_row,
        }

    def _ensure_index(self, *, repair_values=False) -> None:
        if not self.index_path.exists() or self.index_path.stat().st_size == 0:
            _write_csv_atomic(self.index_path, DATASET_V2_INDEX_HEADER, [])
            return
        with self.index_path.open("r", newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.reader(handle))
        header = rows[0] if rows else []
        active_rows = rows
        header_changed = header != DATASET_V2_INDEX_HEADER
        if header_changed:
            if [field for field in DATASET_V2_INDEX_HEADER if field in header] != header:
                raise ValueError(
                    "dataset_index_v2.csv header is not an append-only prefix of "
                    f"v{SCHEMA_VERSION}"
                )
            if not repair_values:
                raise RuntimeError(
                    "dataset_index_v2.csv requires explicit migration; stop all "
                    "writers and call DatasetV2PointStore.upgrade_existing_index(...)"
                )
            defaults = {
                **empty_human_label_fields(),
                "droplet_generation_state_sequence": "",
                "vision_recipe_sequence": "",
                "vision_epoch_trace_ref": "",
                "measurement_availability": "not_recorded_legacy",
                "interruption_reason": "",
                "steady_state_outcome": "not_recorded_legacy",
                "offline_supplemented": "false",
                "offline_supplement_path": "",
                "steady_state_trigger_source": "not_recorded_legacy",
            }
            upgraded_rows = [DATASET_V2_INDEX_HEADER]
            for source_row in rows[1:]:
                row_map = dict(zip(header, source_row))
                # Append extension fields without overwriting operator-confirmed values.
                # that may already exist in a partially upgraded index.
                for field, default in defaults.items():
                    row_map.setdefault(field, default)
                row_map["schema_version"] = SCHEMA_VERSION
                if not str(row_map.get("interruption_reason") or "").strip():
                    row_map["interruption_reason"] = self._point_metadata_value(
                        row_map.get("point_id"),
                        "interruption_reason",
                        expected_run_id=row_map.get("run_id"),
                        expected_seq_id=row_map.get("seq_id"),
                    )
                upgraded_rows.append(
                    [row_map.get(field, "") for field in DATASET_V2_INDEX_HEADER]
                )
            active_rows = upgraded_rows

        values_changed = False
        if repair_values:
            repaired_rows = [DATASET_V2_INDEX_HEADER]
            for source_row in active_rows[1:]:
                row_map = dict(zip(DATASET_V2_INDEX_HEADER, source_row))
                if str(row_map.get("schema_version") or "") != SCHEMA_VERSION:
                    row_map["schema_version"] = SCHEMA_VERSION
                    values_changed = True
                metadata_value = self._point_metadata_value(
                    row_map.get("point_id"),
                    "interruption_reason",
                    expected_run_id=row_map.get("run_id"),
                    expected_seq_id=row_map.get("seq_id"),
                )
                if not str(row_map.get("interruption_reason") or "").strip():
                    if metadata_value:
                        row_map["interruption_reason"] = metadata_value
                        values_changed = True
                repaired_rows.append(
                    [row_map.get(field, "") for field in DATASET_V2_INDEX_HEADER]
                )
            active_rows = repaired_rows

        if header_changed or values_changed:
            _write_csv_rows_atomic(self.index_path, active_rows)

    def _point_metadata_value(
        self,
        point_id,
        field,
        *,
        expected_run_id=None,
        expected_seq_id=None,
    ) -> str:
        """Read one point-owned value for append-only index projection repair."""

        if not str(point_id or "").strip():
            return ""
        metadata_path = point_directory(self.output_dir, point_id) / "point_metadata.json"
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return ""
        expected = {
            "point_id": str(point_id or ""),
            "run_id": str(expected_run_id or ""),
            "seq_id": str(expected_seq_id or ""),
        }
        for identity_field, expected_value in expected.items():
            if expected_value and str(metadata.get(identity_field) or "") != expected_value:
                raise ValueError(
                    "point metadata identity mismatch during index repair: "
                    f"{identity_field} expected {expected_value!r}"
                )
        return str(metadata.get(field) or "")

    def _write_run_metadata(self, supplied: Mapping[str, Any]) -> None:
        run_dir = self.runs_dir / _safe_token(self.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        target = run_dir / "run_metadata.json"
        existing = {}
        if target.exists():
            existing = json.loads(target.read_text(encoding="utf-8"))
        metadata = {
            **existing,
            **supplied,
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
        }
        metadata.setdefault("timestamp_utc_ns", time.time_ns())
        metadata.setdefault("timestamp_monotonic_ns", time.monotonic_ns())
        metadata.setdefault("channel_height_um", "")
        metadata.setdefault("channel_cross_section_profile", "rectangular_sharp_corner")
        metadata.setdefault("water_phase_wetting", "unknown")
        _write_json_atomic(target, metadata)

    def _next_unknown_ordinal(self) -> int:
        count = 0
        with self.index_path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                if not str(row.get("oil_target_before_mbar") or "").strip() or not str(
                    row.get("water_target_before_mbar") or ""
                ).strip():
                    count += 1
        return count + 1


def build_v2_droplet_record(
    *,
    run_id,
    point_id,
    droplet_id,
    diameter_um,
    timestamp_monotonic_sec=None,
    video_time_sec=None,
    frame_id=None,
    droplet=None,
    pressure_context=None,
    provenance_context=None,
) -> dict[str, Any]:
    pressure_context = dict(pressure_context or {})
    alignment = dict(pressure_context.get("timeline_alignment") or {})
    provenance_context = dict(provenance_context or {})
    mono_ns = ""
    if timestamp_monotonic_sec is not None:
        mono_ns = int(round(float(timestamp_monotonic_sec) * 1_000_000_000.0))
    elif pressure_context.get('channel_event_monotonic_ns') is not None:
        mono_ns = int(pressure_context['channel_event_monotonic_ns'])

    def attr(name: str, default: Any = "") -> Any:
        value = getattr(droplet, name, default) if droplet is not None else default
        return "" if value is None else value

    equivalent_um = attr("projected_equivalent_diameter_um", "")
    if equivalent_um == "":
        equivalent_um = _blank_if_nonfinite(diameter_um)
    equivalent_px = attr("projected_equivalent_diameter_px", "")
    if equivalent_px == "":
        equivalent_px = attr("diameter_px", "")

    geometry_source = str(attr("geometry_source", "") or "bbox_proxy")
    geometry_valid = bool(attr("geometry_valid", False))
    geometry_invalid_reason = attr("geometry_invalid_reason", "")
    if droplet is None and not geometry_invalid_reason:
        geometry_invalid_reason = "structured_geometry_unavailable"
    bbox = getattr(droplet, "bbox", None) if droplet is not None else None
    bbox_x = bbox_y = bbox_width = bbox_height = ""
    try:
        if bbox is not None:
            bbox_x = int(bbox[0])
            bbox_y = int(bbox[1])
            bbox_width = int(bbox[2])
            bbox_height = int(bbox[3])
    except (IndexError, TypeError, ValueError):
        bbox_x = bbox_y = bbox_width = bbox_height = ""

    record = {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(run_id),
        "point_id": str(point_id),
        "droplet_id": int(droplet_id),
        "frame_id": "" if frame_id is None else int(frame_id),
        "timestamp_utc_ns": "",
        "timestamp_monotonic_ns": mono_ns,
        "video_time_sec": "" if video_time_sec is None else float(video_time_sec),
        "projected_area_px2": attr("projected_area_px2"),
        "projected_area_um2": attr("projected_area_um2"),
        "projected_equivalent_diameter_px": equivalent_px,
        "projected_equivalent_diameter_um": equivalent_um,
        "projected_major_axis_px": attr("projected_major_axis_px"),
        "projected_minor_axis_px": attr("projected_minor_axis_px"),
        "projected_major_axis_um": attr("projected_major_axis_um"),
        "projected_minor_axis_um": attr("projected_minor_axis_um"),
        "projected_orientation_deg": attr("projected_orientation_deg"),
        "projected_circularity": attr("projected_circularity"),
        "geometry_source": geometry_source,
        "geometry_valid": _csv_bool(geometry_valid),
        "geometry_invalid_reason": geometry_invalid_reason,
        "estimated_volume_um3": attr("estimated_volume_um3"),
        "volume_equivalent_diameter_estimate_um": attr(
            "volume_equivalent_diameter_estimate_um"
        ),
        "physical_estimator_cartridge_id": attr("physical_estimator_cartridge_id"),
        "physical_estimator_version": attr("physical_estimator_version"),
        "estimate_validity": str(attr("estimate_validity", "") or "not_applicable"),
        "estimate_reason": attr("estimate_reason"),
        **({'_channel_alignment': dict(pressure_context['channel_alignment'])} if 'channel_alignment' in pressure_context else {}),
        "pressure_sample_id": alignment.get("pressure_sample_id", ""),
        "oil_target_mbar": _blank_if_nonfinite(pressure_context.get("oil_target_mbar")),
        "water_target_mbar": _blank_if_nonfinite(pressure_context.get("water_target_mbar")),
        "oil_actual_mbar": _blank_if_nonfinite(pressure_context.get("oil_real_mbar")),
        "water_actual_mbar": _blank_if_nonfinite(pressure_context.get("water_real_mbar")),
        "pressure_trace_ref": alignment.get("pressure_trace_file", ""),
        "pressure_window_start_monotonic_ns": alignment.get("window_start_monotonic_ns", ""),
        "pressure_window_end_monotonic_ns": alignment.get("window_end_monotonic_ns", ""),
        "pressure_window_sample_count": int(alignment.get("sample_count", 0) or 0),
        "pressure_window_valid": _csv_bool(bool(alignment.get("valid", False))),
        "oil_actual_window_mean_mbar": alignment.get("oil_mean", ""),
        "oil_actual_window_std_mbar": alignment.get("oil_std", ""),
        "water_actual_window_mean_mbar": alignment.get("water_mean", ""),
        "water_actual_window_std_mbar": alignment.get("water_std", ""),
        "timeline_ref": alignment.get("timeline_ref", ""),
        "droplet_generation_state_label": str(
            provenance_context.get("droplet_generation_state_label") or ""
        ),
        "vision_recipe_id": str(provenance_context.get("vision_recipe_id") or ""),
        "vision_epoch_id": str(provenance_context.get("vision_epoch_id") or ""),
        "bbox_x_px": bbox_x,
        "bbox_y_px": bbox_y,
        "bbox_width_px": bbox_width,
        "bbox_height_px": bbox_height,
    }
    result = {field: record.get(field, "") for field in DATASET_V2_DROPLET_HEADER}
    if "_channel_alignment" in record:
        result["_channel_alignment"] = record["_channel_alignment"]
    from data_module.algorithm_provenance import representative_record
    result['_representative_measurement'] = representative_record(
        droplet, point_id=point_id, droplet_id=droplet_id, counting_frame_id=frame_id,
        counting_timestamp=timestamp_monotonic_sec, video_time=video_time_sec)
    return result


def build_pressure_aware_stem(
    seq_id,
    oil_before,
    oil_after,
    water_before,
    water_after,
    *,
    unknown_ordinal=None,
) -> str:
    ordinal = int(unknown_ordinal or 1)
    unknown = f"UNK{ordinal:02d}"
    oil_from = unknown if oil_before is None else _format_pressure_token(oil_before)
    water_from = unknown if water_before is None else _format_pressure_token(water_before)
    return (
        f"{_safe_token(seq_id)}_oil_{oil_from}to{_format_pressure_token(oil_after)}_"
        f"water_{water_from}to{_format_pressure_token(water_after)}"
    )


def _transition_values(
    oil_before, oil_after, water_before, water_after
) -> dict[str, Any]:
    return {
        "oil_target_before_mbar": "" if oil_before is None else oil_before,
        "oil_target_after_mbar": "" if oil_after is None else oil_after,
        "oil_target_step_mbar": "" if oil_before is None or oil_after is None else oil_after - oil_before,
        "water_target_before_mbar": "" if water_before is None else water_before,
        "water_target_after_mbar": "" if water_after is None else water_after,
        "water_target_step_mbar": "" if water_before is None or water_after is None else water_after - water_before,
    }


def _new_run_id() -> str:
    stamp = time.strftime("%Y%m%dT%H%M%S")
    return f"RUN_{stamp}_{uuid.uuid4().hex[:8]}"


def _format_pressure_token(value) -> str:
    parsed = _required_finite(value, "pressure")
    sign = "N" if parsed < 0 else ""
    magnitude = abs(parsed)
    if magnitude.is_integer():
        body = str(int(magnitude))
    else:
        body = f"{magnitude:.4f}".rstrip("0").rstrip(".").replace(".", "p")
    return f"{sign}{body}"


def _finite_or_none(value) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _required_finite(value, label) -> float:
    parsed = _finite_or_none(value)
    if parsed is None:
        raise ValueError(f"{label} must be finite")
    return parsed


def _blank_if_nonfinite(value):
    parsed = _finite_or_none(value)
    return "" if parsed is None else parsed


def _csv_bool(value) -> str:
    return "TRUE" if _truthy_bool(value) else "FALSE"


def _truthy_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def _safe_token(value) -> str:
    source = str(value)
    safe = "".join(char if char.isalnum() or char in "_-" else "_" for char in source)
    return safe.strip("_") or "UNKNOWN"


def _dataset_relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _file_sha256(path: Path) -> str:
    if not path.exists():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_file(path: Path) -> None:
    with path.open("r+b") as handle:
        os.fsync(handle.fileno())


def _verify_narrow_v22_to_v23_preservation(
    backup_path: Path,
    migrated_path: Path,
) -> dict[str, Any]:
    with backup_path.open("r", newline="", encoding="utf-8-sig") as handle:
        before_rows = list(csv.reader(handle))
    with migrated_path.open("r", newline="", encoding="utf-8-sig") as handle:
        after_rows = list(csv.reader(handle))
    if not before_rows or before_rows[0] != DATASET_V2_2_INDEX_HEADER:
        raise RuntimeError("migration verification found an invalid v2.2 backup header")
    if not after_rows or after_rows[0] != DATASET_V2_INDEX_HEADER:
        raise RuntimeError("migration verification found an invalid v2.3 target header")
    if len(before_rows) != len(after_rows):
        raise RuntimeError("migration verification found a row-count change")
    for row_number, (before, after) in enumerate(
        zip(before_rows[1:], after_rows[1:]),
        start=2,
    ):
        if len(before) != len(DATASET_V2_2_INDEX_HEADER):
            raise RuntimeError(f"migration backup row {row_number} has invalid width")
        if len(after) != len(DATASET_V2_INDEX_HEADER):
            raise RuntimeError(f"migrated row {row_number} has invalid width")
        if after[0] != SCHEMA_VERSION:
            raise RuntimeError(f"migrated row {row_number} has the wrong schema version")
        if before[1:] != after[1:-1]:
            raise RuntimeError(
                f"migration changed an existing field in row {row_number}"
            )
        if after[-1] != "not_recorded_legacy":
            raise RuntimeError(
                f"migrated row {row_number} has the wrong legacy trigger source"
            )
    return {
        "verified": True,
        "source_header_exact_v22": True,
        "target_header_exact_v23": True,
        "data_row_count": max(0, len(before_rows) - 1),
        "preserved_existing_fields_except_schema_version": True,
        "schema_version_change": f"{DATASET_V2_2_SCHEMA_VERSION}->{SCHEMA_VERSION}",
        "appended_field": "steady_state_trigger_source",
        "appended_value": "not_recorded_legacy",
    }


def _restore_file_atomic(source: Path, target: Path) -> None:
    temporary = target.with_suffix(target.suffix + f".{uuid.uuid4().hex}.restore.tmp")
    try:
        shutil.copy2(source, temporary)
        _fsync_file(temporary)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_csv_atomic(path: Path, header, rows) -> None:
    temporary = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(header), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def _write_csv_rows_atomic(path: Path, rows) -> None:
    temporary = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _append_csv_row(path: Path, header, row) -> None:
    with path.open("a", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow([row.get(field, "") for field in header])


def _write_json_atomic(path: Path, payload) -> None:
    temporary = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
