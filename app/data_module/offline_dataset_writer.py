"""
Data writer used by the offline application.

Like the live writer, it maintains a condition-level index and per-droplet time-series tables; the
input comes from offline video replay rather than live events.
"""

from config.application_paths import OFFLINE_ROOT
import os
from data_module.measurement_units import pixel_event, pixel_summary, micro_rows, blank_physical_index
from pathlib import Path
import csv
import math
import time

from data_module.dataset_index_schema import (
    build_index_row,
    ensure_index_header,
    with_manual_label_fields,
)
from data_module.dataset_v2_writer import (
    DatasetV2PointStore,
    build_v2_droplet_record,
)
from data_module.point_commit_transaction import (
    PointCommitJournal,
    STAGE_COMMITTED,
    STAGE_EVIDENCE_COMMITTED,
    STAGE_INDEX_COMMITTED,
    append_csv_row_idempotent,
    write_csv_atomic,
)
from data_module.write_retry_policy import append_csv_row_with_retry
from data_module.commit_event import DatasetCommitEvent
from runtime_module.fault_contract import FaultTracker
from data_module.point_record_contract import unique_point_droplet_id, legacy_point_evidence


INDEX_METADATA_FIELDS = [
    "plugin_name",
    "algorithm_name",
    "cartridge_family",
    "cartridge_variant",
    "declared_runtime_mode",
    "execution_mode",
    "droplet_generation_state_sequence",
    "vision_recipe_sequence",
    "measurement_availability",
    "record_status",
    "interruption_reason",
    "steady_state_outcome",
]
OFFLINE_INDEX_BASE_HEADER = [
    "video_name",
    "p_oil_mbar",
    "p_water_mbar",
    "mean_dia_um",
    "std_dia_um",
    "seq_hz",
    "total_droplets",
    "um_per_pixel",
    "micro_csv_file",
    "timestamp",
    *INDEX_METADATA_FIELDS,
]
OFFLINE_INDEX_HEADER = with_manual_label_fields(OFFLINE_INDEX_BASE_HEADER)


class OfflineDatasetWriter:
    """Writer specialized for offline video, saving the analysis results of a video as a final dataset record."""
    def __init__(
        self,
        output_dir=str(OFFLINE_ROOT),
        retry_policy=None,
        *,
        run_id=None,
        run_metadata=None,
        commit_observer=None,
    ):
        self.run_metadata = dict(run_metadata or {})
        self.source_point_context = dict(self.run_metadata.get("source_point_context") or {})
        self.channel_context = dict(run_metadata or {}) if dict(run_metadata or {}).get("pressure_data_profile") == "channels-v1" else {}
        self.output_dir = output_dir
        self.seq_dir = os.path.join(self.output_dir, "sequences")
        self.index_file = os.path.join(self.output_dir, "corrected_dataset_index.csv")
        self.retry_policy = retry_policy
        self.commit_observer = commit_observer
        self.last_commit_observer_status = {}
        self._fault_tracker = FaultTracker("writer.offline")
        
        # Initialize directories.
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.seq_dir, exist_ok=True)
        

        self.index_header = ensure_index_header(self.index_file, OFFLINE_INDEX_BASE_HEADER)
        self.v2_store = DatasetV2PointStore(
            self.output_dir,
            run_id=run_id,
            run_metadata=run_metadata,
        )
        self.run_id = self.v2_store.run_id
        self.v2_index_file = str(self.v2_store.index_path)
        self.commit_journal = PointCommitJournal(self.output_dir)
        self.recovered_point_transactions = (
            self.commit_journal.quarantine_incomplete_after_restart()
        )
        v2_next = int(self.v2_store.next_seq_id().split("_")[-1])
        transaction_next = self.commit_journal.next_seq_number()
        self.current_seq_id = f"SEQ_{max(v2_next, transaction_next):03d}"
        self.current_point_id = self.v2_store.make_point_id(self.current_seq_id)
        self.current_transaction_id = f"POINT_TXN_{self.current_point_id}"
        self.point_location = {}
        if self.source_point_context.get('acquisition_started_local'):
            from datetime import datetime
            from data_module.point_layout import reserve_point, point_directory
            self.point_location = reserve_point(self.output_dir, self.current_point_id,
                started_at=datetime.fromisoformat(self.source_point_context['acquisition_started_local']),
                seq_id=self.current_seq_id, date_basis='source_point_acquisition_record',
                date_source_ref=self.source_point_context.get('source_point_metadata_ref'))
            self.seq_dir = str(point_directory(self.output_dir, self.current_point_id))
        self.transaction_fault_hook = None
        self.last_commit_result = None
        
        self.buffer = []
        self.v2_buffer = []
        self._used_v2_droplet_ids: set[int] = set()
        self.measurement_observations = []
        self.representative_measurement_policy = ""
        self.last_drop_time = None
        
    def _ensure_point_location(self):
        if self.point_location or not self.source_point_context.get('acquisition_started_local'):
            return
        from datetime import datetime
        from data_module.point_layout import reserve_point, point_directory
        self.point_location = reserve_point(self.output_dir, self.current_point_id,
            started_at=datetime.fromisoformat(self.source_point_context['acquisition_started_local']),
            seq_id=self.current_seq_id, date_basis='source_point_acquisition_record',
                date_source_ref=self.source_point_context.get('source_point_metadata_ref'))
        self.seq_dir = str(point_directory(self.output_dir, self.current_point_id))

    def next_point_droplet_id(self, droplet=None):
        """Resolve the ID used by both the pressure link and the next committed row."""
        return unique_point_droplet_id(
            getattr(droplet, "id", None), len(self.buffer) + 1, self._used_v2_droplet_ids
        )

    def log_droplet(
        self,
        video_time,
        dia_um,
        flow_tag,
        *,
        droplet=None,
        frame_id=None,
        pressure_context=None,
        provenance_context=None,
    ):
        """Record one droplet in the in-memory buffer."""
        self._ensure_point_location()
        if pixel_event(droplet):
            self.measurement_unit = "px"
        drop_idx = len(self.buffer) + 1
        inst_hz = 0.0
        
        if self.last_drop_time is not None:
            dt = video_time - self.last_drop_time
            if dt > 0: inst_hz = 1.0 / dt
                
        point_droplet_id = self.next_point_droplet_id(droplet)
        v2_record = build_v2_droplet_record(
                run_id=self.run_id,
                point_id=self.current_point_id,
                droplet_id=point_droplet_id,
                diameter_um=None if pixel_event(droplet) else dia_um,
                video_time_sec=video_time,
                frame_id=frame_id,
                droplet=droplet,
                pressure_context=pressure_context,
                provenance_context=provenance_context,
            )
        droplet_meta = dict(getattr(droplet, "meta", None) or {})
        representative_policy = str(
            droplet_meta.get("representative_measurement_policy") or ""
        )
        observations = []
        for observation in list(
            droplet_meta.get("representative_observation_history") or []
        ):
            record = dict(observation)
            record.update(
                {
                    "schema_version": "hough-measurement-observation-v1",
                    "run_id": self.run_id,
                    "point_id": self.current_point_id,
                    "droplet_id": point_droplet_id,
                    "track_id": droplet_meta.get("track_id", ""),
                }
            )
            observations.append(record)
        # Prepare both representations before changing either buffer.
        row = [drop_idx, round(video_time, 3), round(dia_um, 2), flow_tag, round(inst_hz, 2)]
        self.buffer.append(row)
        self.v2_buffer.append(v2_record)
        self._used_v2_droplet_ids.add(point_droplet_id)
        self.measurement_observations.extend(observations)
        self.last_drop_time = video_time
        if representative_policy:
            self.representative_measurement_policy = representative_policy
        
    def save_and_commit(
        self,
        video_name,
        p_oil,
        p_water,
        mean_dia,
        std_dia,
        seq_hz,
        um_per_pixel,
        *,
        file_stem_prefix=None,
        index_metadata=None,
        transition_from=None,
        point_metadata=None,
    ):
        """Save the current offline buffer as final results and return the generated per-droplet table path."""
        self._ensure_point_location()
        ts = time.strftime("%H%M%S")
        base_stem = os.path.splitext(str(video_name))[0]
        identity_prefix = str(self.current_seq_id)
        if str(file_stem_prefix or "").strip():
            csv_name = (
                f"{identity_prefix}_{file_stem_prefix}_{base_stem}_{ts}.csv"
            )
        else:
            csv_name = f"{identity_prefix}_{base_stem}_{ts}.csv"
        csv_path = os.path.join(self.seq_dir, csv_name)
        micro_reference = Path(os.path.relpath(csv_path, self.output_dir)).as_posix() if self.point_location else csv_name
        
        # Prepare the condition-level index row; record um_per_pixel to four decimal places to preserve precision.
        current_time_str = time.strftime("%Y-%m-%d %H:%M:%S")
        total_drops = len(self.buffer)
        metadata = dict(index_metadata or {})
        if self.channel_context:
            p_oil = p_water = ""
        record_status = str(metadata.get("record_status") or "committed")
        interruption_reason = str(metadata.get("interruption_reason") or "")
        metadata["record_status"] = record_status
        mean_value = _blank_if_nonfinite(mean_dia)
        std_value = _blank_if_nonfinite(std_dia)
        frequency_value = _blank_if_nonfinite(seq_hz)
        scale_value = _blank_if_nonfinite(um_per_pixel)
        row_data = build_index_row(self.index_header, OFFLINE_INDEX_BASE_HEADER, [
            video_name, p_oil, p_water,
            _round_or_blank(mean_value, 2), _round_or_blank(std_value, 2),
            _round_or_blank(frequency_value, 2), total_drops,
            _round_or_blank(scale_value, 4), micro_reference, current_time_str,
            *[metadata.get(field, "") for field in INDEX_METADATA_FIELDS],
        ])

        before = _coerce_pressure_pair(transition_from)
        oil_before = before[0] if before is not None else None
        water_before = before[1] if before is not None else None
        timeline_ref = ""
        pressure_trace_ref = ""
        if self.v2_buffer:
            timeline_ref = str(self.v2_buffer[0].get("timeline_ref") or "")
            pressure_trace_ref = str(self.v2_buffer[0].get("pressure_trace_ref") or "")
        point_metadata = {
            **legacy_point_evidence(metadata),
            **self.source_point_context,
            **self.point_location,
            "legacy_micro_ref": Path(os.path.relpath(csv_path, self.output_dir)).as_posix(),
            **dict(point_metadata or {}),
            "algorithm_cartridge_id": metadata.get("plugin_name", "unknown"),
            "actual_algorithm": metadata.get("actual_algorithm"),
            "algorithm_profile_id": metadata.get("cartridge_variant", ""),
            "algorithm_version": metadata.get("algorithm_version", ""),
            "execution_mode": metadata.get("execution_mode", "offline"),
            "droplet_generation_state_sequence": metadata.get(
                "droplet_generation_state_sequence", ""
            ),
            "vision_recipe_sequence": metadata.get("vision_recipe_sequence", ""),
            "vision_epoch_records": list(metadata.get("vision_epoch_records") or []),
            "measurement_availability": metadata.get(
                "measurement_availability", "available"
            ),
            "interruption_reason": interruption_reason,
            "steady_state_outcome": metadata.get(
                "steady_state_outcome", "not_recorded"
            ),
            "formal_measurement_policy": metadata.get(
                "formal_measurement_policy", ""
            ),
            "formal_measurement_start_drop_index": metadata.get(
                "formal_measurement_start_drop_index", ""
            ),
            "formal_measurement_end_drop_index": metadata.get(
                "formal_measurement_end_drop_index", ""
            ),
            "formal_measurement_count": metadata.get(
                "formal_measurement_count", ""
            ),
            "representative_measurement_policy": (
                self.representative_measurement_policy
            ),
            "pressure_transition_provenance": metadata.get(
                "pressure_transition_provenance", "unknown"
            ),
            "pressure_transition_source_ref": metadata.get(
                "pressure_transition_source_ref", ""
            ),
            "um_per_pixel": _round_or_blank(scale_value, 4),
            "summary": {
                "mean_projected_diameter_um": _round_or_blank(mean_value, 2),
                "std_projected_diameter_um": _round_or_blank(std_value, 2),
                "droplet_frequency_hz": _round_or_blank(frequency_value, 2),
                "total_droplets": total_drops,
            },
        }
        if getattr(self, 'measurement_unit', 'um') == 'px':
            row_data = blank_physical_index(self.index_header, row_data)
            point_metadata['summary'] = pixel_summary(point_metadata['summary'])
            point_metadata.update(measurement_unit='px', physical_scale_available=False, um_per_pixel='')
        if self.channel_context:
            point_metadata.update(self.channel_context)
        for droplet_row in self.v2_buffer:
            if droplet_row.get("oil_target_mbar", "") == "":
                droplet_row["oil_target_mbar"] = p_oil
            if droplet_row.get("water_target_mbar", "") == "":
                droplet_row["water_target_mbar"] = p_water
        transaction_id = self.current_transaction_id
        existing = self.commit_journal.read(transaction_id)
        if existing is not None:
            details = dict(existing.get("details") or {})
            csv_name = str(details.get("micro_csv_file") or csv_name)
            csv_path = os.path.join(self.seq_dir, csv_name)
            stored_row = details.get("legacy_index_row")
            if isinstance(stored_row, list):
                row_data = stored_row
        v2_result = None
        try:
            prepared = self.commit_journal.begin(
                transaction_id,
                run_id=self.run_id,
                point_id=self.current_point_id,
                seq_id=self.current_seq_id,
                details={
                    "record_status": record_status,
                    "micro_csv_file": csv_name,
                    "legacy_index_row": list(row_data),
                    "source_video_ref": str(video_name),
                },
            )
            if prepared.get("stage") != STAGE_COMMITTED:
                self._transaction_checkpoint("PREPARED")
                header, rows = micro_rows(
                    ["drop_index", "video_time_sec", "diameter_um", "flow_tag", "inst_hz"],
                    self.buffer, getattr(self, 'measurement_unit', 'um'))
                write_csv_atomic(csv_path, header, rows)
                v2_result = self.v2_store.write_point(
                    seq_id=self.current_seq_id,
                    point_id=self.current_point_id,
                    oil_target_before_mbar=oil_before,
                    oil_target_after_mbar=p_oil,
                    water_target_before_mbar=water_before,
                    water_target_after_mbar=p_water,
                    droplets=self.v2_buffer,
                    point_metadata={**point_metadata, "transaction_id": transaction_id},
                    source_video_refs=[str(self.run_metadata.get("source_video_path") or video_name)],
                    pressure_trace_ref=pressure_trace_ref,
                    timeline_ref=timeline_ref,
                    record_status=record_status,
                    interruption_reason=interruption_reason,
                    transaction_id=transaction_id,
                    measurement_observations=self.measurement_observations,
                    publish_index=False,
                )
                self.commit_journal.update(
                    transaction_id,
                    STAGE_EVIDENCE_COMMITTED,
                    details={
                        "evidence_paths": [
                            os.path.relpath(csv_path, self.output_dir),
                            v2_result.get("droplet_ref", ""),
                            v2_result.get("point_metadata_ref", ""),
                        ]
                    },
                )
                self._transaction_checkpoint("EVIDENCE_COMMITTED")
                append_csv_row_idempotent(
                    self.index_file,
                    self.index_header,
                    row_data,
                    key_field="micro_csv_file",
                    retry_policy=self.retry_policy,
                    writer_label="OfflineWriter",
                    append_fn=append_csv_row_with_retry,
                )
                self.v2_store.commit_index(v2_result["index_row"])
                self.commit_journal.update(
                    transaction_id,
                    STAGE_INDEX_COMMITTED,
                    details={"legacy_index_key": csv_name},
                )
                self._transaction_checkpoint("INDEX_COMMITTED")
                self.commit_journal.update(
                    transaction_id,
                    STAGE_COMMITTED,
                    details={"authoritative_commit": True},
                )
                self._transaction_checkpoint("COMMITTED")
            self._fault_tracker.clear()
            self._emit_commit_event()
        except Exception as exc:
            self._fault_tracker.report(
                "offline_dataset_commit_failed",
                f"{type(exc).__name__}: {exc}",
                affected_point_id=str(self.current_point_id),
                evidence_status="reconciliation_required",
                recovery_owner="offline_dataset_runtime",
            )
            current = self.commit_journal.read(transaction_id)
            if current is not None and current.get("stage") != STAGE_COMMITTED:
                self.commit_journal.mark_reconciliation_required(
                    transaction_id,
                    details={"retry_is_idempotent": True},
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise
                
        committed_point_id = str(self.current_point_id)
        committed_seq_id = str(self.current_seq_id)
        committed_transaction_id = str(transaction_id)
        from data_module.point_layout import point_directory
        point_dir = str(point_directory(self.output_dir, committed_point_id))
        point_metadata_path = os.path.join(point_dir, "point_metadata.json")
        droplet_path = ""
        if isinstance(v2_result, dict):
            point_dir = str(v2_result.get("point_dir") or point_dir)
            point_metadata_path = str(
                v2_result.get("point_metadata_path") or point_metadata_path
            )
            droplet_path = str(v2_result.get("droplet_path") or "")
        elif os.path.isdir(point_dir):
            candidates = [
                os.path.join(point_dir, name)
                for name in os.listdir(point_dir)
                if name.endswith("_droplets.csv")
            ]
            droplet_path = candidates[0] if len(candidates) == 1 else ""
        self.last_commit_result = {
            "durably_committed": True,
            "run_id": str(self.run_id),
            "point_id": committed_point_id,
            "seq_id": committed_seq_id,
            "transaction_id": committed_transaction_id,
            "point_dir": point_dir,
            "point_metadata_path": point_metadata_path,
            "droplet_path": droplet_path,
            "micro_csv_path": str(csv_path),
            "output_dir": str(self.output_dir),
        }

        # Clear the buffer after writing.
        self.buffer.clear()
        self.v2_buffer.clear()
        self._used_v2_droplet_ids.clear()
        self.measurement_observations.clear()
        self.representative_measurement_policy = ""
        self.last_drop_time = None
        v2_next = int(self.v2_store.next_seq_id().split("_")[-1])
        transaction_next = self.commit_journal.next_seq_number()
        self.current_seq_id = f"SEQ_{max(v2_next, transaction_next):03d}"
        self.current_point_id = self.v2_store.make_point_id(self.current_seq_id)
        self.current_transaction_id = f"POINT_TXN_{self.current_point_id}"
        self.point_location = {}
            
        return csv_path

    def _emit_commit_event(self):
        observer = self.commit_observer
        if not callable(observer):
            self.last_commit_observer_status = {"configured": False}
            return False
        event = DatasetCommitEvent(
            execution_mode="offline",
            output_dir=str(self.output_dir),
            index_filename=os.path.basename(self.index_file),
            run_id=str(self.run_id),
            point_id=str(self.current_point_id),
            seq_id=str(self.current_seq_id),
            transaction_id=str(self.current_transaction_id),
        )
        try:
            succeeded = bool(observer(event))
            self.last_commit_observer_status = {
                "configured": True,
                "succeeded": succeeded,
            }
            return succeeded
        except Exception as exc:
            self.last_commit_observer_status = {
                "configured": True,
                "succeeded": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            print(
                "[OfflineWriter] Warning: post-commit observer failed; "
                f"source commit kept. ({exc})"
            )
            return False

    def get_status(self):
        return {
            "point_id": str(self.current_point_id),
            "transaction_id": str(self.current_transaction_id),
            "fault": self._fault_tracker.snapshot(),
            "post_commit_observer": dict(self.last_commit_observer_status),
            "last_commit_result": dict(self.last_commit_result or {}),
        }

    def _transaction_checkpoint(self, stage):
        hook = self.transaction_fault_hook
        if callable(hook):
            hook(str(stage))


def _coerce_pressure_pair(value):
    if value is None:
        return None
    try:
        oil, water = value
        pair = float(oil), float(water)
        if not all(math.isfinite(item) for item in pair):
            raise ValueError
        return pair
    except (TypeError, ValueError):
        raise ValueError(
            "transition_from must be a two-value finite pressure pair"
        )


def _blank_if_nonfinite(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return ""
    return parsed if math.isfinite(parsed) else ""


def _round_or_blank(value, digits):
    return "" if value == "" else round(float(value), int(digits))
