"""
Data writer used by the live application.

Maintains two result layers:
- Condition-level index: one row per condition
- Per-droplet time-series table: one row per droplet

This module handles file writing only; it does not decide which droplets to accept.
"""

from data_module.measurement_units import pixel_event, pixel_summary, micro_rows, blank_physical_index
from config.application_paths import ACQUISITION_ROOT
from data_module.point_record_contract import unique_point_droplet_id as _unique_point_droplet_id
from data_module.point_layout import reserve_point, point_directory
from data_module.initialization_record import InitializationRecord
import os
import csv
import json
import math
import logging
import statistics
import time
from pathlib import Path
from typing import Any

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
from data_module.dataset_writer_activity import DatasetWriterActivityLease
from runtime_module.fault_contract import FaultTracker


LIVE_INDEX_BASE_HEADER = [
    "seq_id",
    "p_oil_mbar",
    "p_water_mbar",
    "mean_dia_um",
    "std_dia_um",
    "freq_hz",
    "total_droplets",
    "um_per_pixel",
    "video_file",
    "marked_events",
    "timestamp",
    "pressure_sequence_mode",
]
LIVE_INDEX_HEADER = with_manual_label_fields(LIVE_INDEX_BASE_HEADER)

PRESSURE_WINDOW_SEC = 2.0
MICRO_DROPLET_BASE_HEADER = [
    "drop_index",
    "timestamp",
    "diameter_um",
    "flow_tag",
    "inst_hz",
]
MICRO_DROPLET_PRESSURE_HEADER = [
    "oil_target_at_drop_mbar",
    "water_target_at_drop_mbar",
    "oil_real_at_drop_mbar",
    "water_real_at_drop_mbar",
    "pressure_window_sec",
    "pressure_window_sample_count",
    "pressure_window_valid",
    "oil_real_window_mean_mbar",
    "oil_real_window_min_mbar",
    "oil_real_window_max_mbar",
    "oil_real_window_std_mbar",
    "water_real_window_mean_mbar",
    "water_real_window_min_mbar",
    "water_real_window_max_mbar",
    "water_real_window_std_mbar",
    "pressure_trace_file",
]
MICRO_DROPLET_HEADER = [
    *MICRO_DROPLET_BASE_HEADER,
    *MICRO_DROPLET_PRESSURE_HEADER,
    "droplet_generation_state_label",
    "vision_recipe_id",
    "vision_epoch_id",
]


class DatasetWriter:
    """
    Decoupled two-level microfluidic dataset writer.
    Maintains the condition-level index (dataset_index.csv) and the per-droplet time-series feature
    table (SEQ_xxx.csv).
    """
    def __init__(
        self,
        output_dir=str(ACQUISITION_ROOT),
        retry_policy=None,
        *,
        run_id=None,
        run_metadata=None,
        commit_observer=None,
    ):
        self.output_dir = output_dir
        self.seq_dir = os.path.join(self.output_dir, "sequences")
        self.index_file = os.path.join(self.output_dir, "dataset_index.csv")
        self.retry_policy = retry_policy
        self.run_metadata = dict(run_metadata or {})
        self.initialization_record: InitializationRecord | None = None
        self.commit_observer = commit_observer
        self.last_commit_observer_status = {}
        self._fault_tracker = FaultTracker("writer.live")
        
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.seq_dir, exist_ok=True)
        self._activity_lease = DatasetWriterActivityLease(
            self.output_dir,
            run_id=str(run_id or ""),
        )
        try:
            self._finish_initialization(run_id=run_id)
        except BaseException as initialization_error:  # noqa: BLE001
            lease = self._activity_lease
            try:
                lease.close()
            except BaseException as rollback_error:  # noqa: BLE001
                if hasattr(initialization_error, "add_note"):
                    initialization_error.add_note(
                        "DatasetWriter activity-lease rollback also failed: "
                        f"{rollback_error!r}"
                    )
            else:
                self._activity_lease = None
            raise

    def _finish_initialization(self, *, run_id=None):
        self.index_header = ensure_index_header(self.index_file, LIVE_INDEX_BASE_HEADER)
        self.v2_store = DatasetV2PointStore(
            self.output_dir,
            run_id=run_id,
            run_metadata=self.run_metadata,
        )
        self.run_id = self.v2_store.run_id
        activity_lease = self._activity_lease
        if activity_lease is None:
            raise RuntimeError("DatasetWriter activity lease was lost during startup")
        activity_lease.update_run_id(self.run_id)
        self.v2_index_file = str(self.v2_store.index_path)
        self.commit_journal = PointCommitJournal(self.output_dir)
        self.recovered_point_transactions = (
            self.commit_journal.quarantine_incomplete_after_restart()
        )
        self.transaction_fault_hook = None
                
        # 🚀 Use an in-memory registry: read the actual maximum ID during initialization.
        legacy_next = self._init_max_seq_num()
        v2_next = int(self.v2_store.next_seq_id().split("_")[-1])
        transaction_next = self.commit_journal.next_seq_number()
        from data_module.point_layout import catalog_records
        reserved_numbers = [int(r['seq_id'].split('_')[1]) for r in catalog_records(self.output_dir) if r.get('seq_id')]
        self.current_seq_num = max(legacy_next, v2_next, transaction_next, max(reserved_numbers, default=0) + 1)
        self.current_seq_id = f"SEQ_{self.current_seq_num:03d}"
        self.current_point_id = self.v2_store.make_point_id(self.current_seq_id)
        self.current_transaction_id = self._make_transaction_id()
        
        self.current_buffer = []    
        self.current_v2_droplets = []
        self._formatted_rows = None
        self.current_videos = []    
        self.current_marks = []     
        self.current_p_oil: Any = 0.0
        self.current_p_water: Any = 0.0
        self.current_transition_from = None
        self.current_point_metadata = self._point_metadata_defaults()
        self.current_transition_observations = []
        self.current_measurement_observations = []
        self._used_v2_droplet_ids = set()

    def _init_max_seq_num(self):
        """
        Core fix: obtain the global maximum sequence number from dataset_index.csv, including
        positive and negative samples.
        This avoids missing negative-sample IDs when only the sequences directory is scanned.
        """
        max_num = 0
        if os.path.exists(self.index_file):
            try:
                with open(self.index_file, mode='r', encoding='utf-8') as f:
                    reader = csv.reader(f)
                    next(reader, None) # Skip the header.
                    for row in reader:
                        if row and row[0].startswith("SEQ_"):
                            try:
                                num = int(row[0].split("_")[1])
                                if num > max_num: max_num = num
                            except ValueError: pass
            except Exception as e:
                print(f"[Writer] 警告：读取索引文件查找最大序号失败 ({e})")
        
        # Fallback: scan directories if the condition-level index is corrupt or empty.
        if max_num == 0 and os.path.exists(self.seq_dir):
            existing_seqs = [f for f in os.listdir(self.seq_dir) if f.startswith("SEQ_") and f.endswith(".csv")]
            for seq in existing_seqs:
                try:
                    num = int(seq.split("_")[1].split(".")[0])
                    if num > max_num: max_num = num
                except ValueError: pass
                
        return max_num + 1

    def _increment_seq_id(self):
        """Increment IDs strictly in memory to prevent collisions during a run."""
        self.current_seq_num += 1
        self.current_seq_id = f"SEQ_{self.current_seq_num:03d}"
        self.current_point_id = self.v2_store.make_point_id(self.current_seq_id)
        self.current_transaction_id = self._make_transaction_id()

    # ... (Keep start_new_sequence, link_video, mark_event, and log_droplet unchanged.) ...
    def start_new_sequence(
        self,
        p_oil,
        p_water,
        *,
        transition_from=None,
        point_metadata=None,
    ):
        """Prepare a sequence for a new condition; the previous unfinished point must first be saved or retained as interrupted evidence."""
        if self.current_point_metadata.get('point_path'):
            raise RuntimeError('Previous point still owns evidence; finish commit or interruption recovery first')
        self._formatted_rows = None
        self.current_buffer.clear()
        self.current_v2_droplets.clear()
        self.current_videos.clear() 
        self.current_marks.clear()  
        self.current_p_oil = float(p_oil)
        self.current_p_water = float(p_water)
        self.current_transition_observations.clear()
        self.current_measurement_observations.clear()
        self._used_v2_droplet_ids.clear()
        self.current_transition_from = _coerce_pressure_pair(transition_from)
        self.current_point_metadata = {
            **self._point_metadata_defaults(),
            **dict(point_metadata or {}),
        }
        if self.current_point_metadata.get('pressure_data_profile') == 'channels-v1':
            self.current_p_oil = self.current_p_water = ''
        self.current_point_id = self.v2_store.make_point_id(self.current_seq_id)
        # Capture date belongs to acquisition start, not final save or first drop.
        from uuid import uuid4
        if point_directory(self.output_dir, self.current_point_id).exists():
            self.current_point_id += "_" + uuid4().hex[:12]
        self.current_transaction_id = self._make_transaction_id()
        self.current_point_metadata["transaction_id"] = self.current_transaction_id
        location = reserve_point(self.output_dir, self.current_point_id, seq_id=self.current_seq_id)
        self.current_point_metadata.update(location)
        self.seq_dir = str(point_directory(self.output_dir, self.current_point_id))
        if self.initialization_record is not None:
            self.current_point_metadata.update(self.initialization_record.begin_point(self.current_point_id))
            self._write_initialization_summary(self.seq_dir, self.current_point_metadata)
        if self.current_point_metadata.get('pressure_data_profile') == 'channels-v1':
            configuration = self.current_point_metadata.get('pressure_channel_configuration') or {}
            targets = self.current_point_metadata.get('pressure_targets_mbar') or {}
            names = {
                channel['channel_id']: channel.get('display_name') or channel['channel_id']
                for channel in configuration.get('channels', ())
            }
            channel_ids = dict.fromkeys((*names, *targets))
            summary = '; '.join(
                f"{names.get(channel_id, channel_id)} [{channel_id}] = "
                + (f"{targets[channel_id]} mbar" if targets.get(channel_id) is not None else 'unavailable')
                for channel_id in channel_ids
            )
            print(f"[Writer] Created sequence {self.current_seq_id} (pressure targets: {summary or 'unavailable'})")
        else:
            print(f"[Writer] 📝 已为当前工况创建新序列 {self.current_seq_id} (油压:{p_oil}, 水压:{p_water})")

    def update_current_point_metadata(self, values):
        """Merge late operator/runtime evidence before the current point commits."""

        self.current_point_metadata.update(dict(values or {}))
    
    def video_reference(self, filename):
        path = Path(filename)
        if not path.is_absolute():
            path = Path(self.seq_dir) / "media" / path if path.parent == Path(".") else Path(self.output_dir) / path
        return path.resolve().relative_to(Path(self.output_dir).resolve()).as_posix()

    def link_video(self, filename):
        reference = self.video_reference(filename)
        if reference not in self.current_videos:
            self.current_videos.append(reference)

    def mark_event(self, event_str):
        self.current_marks.append(event_str)

    def next_point_droplet_id(self, droplet=None):
        """Resolve identity before alignment; reserving it remains part of writing."""
        return _unique_point_droplet_id(
            getattr(droplet, "id", None), len(self.current_buffer) + 1, self._used_v2_droplet_ids
        )

    def log_droplet(
        self,
        timestamp,
        dia_um,
        flow_tag='SPHERE',
        pressure_context=None,
        event_context=None,
        provenance_context=None,
    ):
        droplet = getattr(event_context, 'droplet', None)
        if pixel_event(droplet):
            self.measurement_unit = 'px'
        pressure_context = dict(pressure_context or {})
        provenance_context = dict(provenance_context or {})
        drop_idx = len(self.current_buffer) + 1
        inst_hz = 0.0
        if drop_idx > 1:
            last_timestamp = self.current_buffer[-1][1] 
            dt = timestamp - last_timestamp
            if dt > 0: inst_hz = 1.0 / dt
        pressure_values = self._build_pressure_window_values(
            timestamp,
            pressure_context if isinstance(pressure_context, dict) else {},
        )
        self.current_buffer.append([
            drop_idx,
            timestamp,
            round(dia_um, 2),
            flow_tag,
            round(inst_hz, 2),
            *pressure_values,
            str(provenance_context.get("droplet_generation_state_label") or ""),
            str(provenance_context.get("vision_recipe_id") or ""),
            str(provenance_context.get("vision_epoch_id") or ""),
        ])
        droplet = getattr(event_context, "droplet", None)
        frame_id = getattr(event_context, "frame_id", None)
        structured_id = getattr(droplet, "id", None)
        v2_droplet_id = _unique_point_droplet_id(
            structured_id,
            drop_idx,
            self._used_v2_droplet_ids,
        )
        self._used_v2_droplet_ids.add(v2_droplet_id)
        self.current_v2_droplets.append(
            build_v2_droplet_record(
                run_id=self.run_id,
                point_id=self.current_point_id,
                droplet_id=v2_droplet_id,
                diameter_um=None if pixel_event(droplet) else dia_um,
                timestamp_monotonic_sec=timestamp,
                frame_id=frame_id,
                droplet=droplet,
                pressure_context=pressure_context,
                provenance_context=provenance_context,
            )
        )
        droplet_meta = dict(getattr(droplet, "meta", None) or {})
        representative_policy = str(
            droplet_meta.get("representative_measurement_policy") or ""
        )
        if representative_policy:
            self.current_point_metadata.setdefault(
                "representative_measurement_policy", representative_policy
            )
        for observation in list(
            droplet_meta.get("representative_observation_history") or []
        ):
            record = dict(observation)
            record.update(
                {
                    "schema_version": "hough-measurement-observation-v1",
                    "run_id": self.run_id,
                    "point_id": self.current_point_id,
                    "droplet_id": v2_droplet_id,
                    "track_id": droplet_meta.get("track_id", ""),
                }
            )
            self.current_measurement_observations.append(record)
        assignment = str(
            pressure_context.get("pressure_group_assignment")
            or "current_pressure_group_unclassified"
        )
        self.current_transition_observations.append(
            {
                "schema_version": "2.0.0",
                "droplet_id": v2_droplet_id,
                "pressure_group_assignment": assignment,
                "assignment_reason": str(
                    pressure_context.get("pressure_group_assignment_reason") or ""
                ),
                "transition_elapsed_sec": _round_or_blank(
                    pressure_context.get("transition_elapsed_sec", ""), 6
                ),
                "condition_clock_elapsed_sec": _round_or_blank(
                    pressure_context.get("condition_clock_elapsed_sec", ""), 6
                ),
                "condition_clock_state": str(
                    pressure_context.get("condition_clock_state") or ""
                ),
                "condition_clock_duration_sec": _round_or_blank(
                    pressure_context.get("condition_clock_duration_sec", ""), 6
                ),
            }
        )

    def commit_sequence(self, mean_dia, std_dia, seq_hz, um_per_pixel):
        """Atomically publish one positive point across legacy and v2 assets."""
        if not self.current_buffer:
            print("[Writer] ⚠️ 警告：当前序列缓存为空，放弃封包。")
            return False

        seq_filename = f"{self.current_seq_id}.csv"
        total_drops = len(self.current_buffer)
        row_data = build_index_row(self.index_header, LIVE_INDEX_BASE_HEADER, [
            self.current_seq_id, self.current_p_oil, self.current_p_water,
            round(mean_dia, 2), round(std_dia, 2), round(seq_hz, 2),
            total_drops, _round_or_blank(um_per_pixel),
            ";".join(self.current_videos), ";".join(self.current_marks),
            time.strftime("%Y-%m-%d %H:%M:%S"),
            self._pressure_sequence_mode(),
        ], extra_values=self._provenance_index_fields())
        self._commit_point_transaction(
            row_data=row_data,
            micro_filename=seq_filename,
            um_per_pixel=um_per_pixel,
            record_status="committed",
            summary={
                "mean_projected_diameter_um": round(mean_dia, 2),
                "std_projected_diameter_um": round(std_dia, 2),
                "droplet_frequency_hz": round(seq_hz, 2),
                "total_droplets": total_drops,
            },
        )
        print(f"[Writer] ✅ 当前工况写入完成。微观表: {seq_filename}；宏观索引表已同步更新。")
        self._finish_committed_sequence()
        return True

    def format_fixed_batch(self):
        """Amortize serialization over measurement; authoritative rows stay intact."""
        size = len(self.current_buffer)
        if size < 256 or size % 16:
            return
        payload = self.prepare_fixed_rows()
        if payload is not None:
            payload.advance(self, budget_sec=0.002)
            self._formatted_rows = payload

    def prepare_fixed_rows(self):
        """Small or nonstandard points keep the existing synchronous path."""
        size = len(self.current_buffer)
        if (size < 256 or size != len(self.current_v2_droplets)
                or size != len(self.current_transition_observations)
                or self.current_point_metadata.get("pressure_data_profile") == "channels-v1"):
            return None
        cached = self._formatted_rows
        if cached is not None and cached.unit == getattr(self, "measurement_unit", "um"):
            cached.extend(self)
            return cached
        from data_module.fixed_point_payload import FixedPointPayload
        from data_module.dataset_v2_writer import DATASET_V2_DROPLET_HEADER, SCHEMA_VERSION
        return FixedPointPayload(self, MICRO_DROPLET_HEADER, DATASET_V2_DROPLET_HEADER, SCHEMA_VERSION)

    def commit_fixed_duration_sequence(self, um_per_pixel=0.0, *, prepared_rows=None):
        """Commit the admitted fixed-time window without claiming steady state."""

        return self._commit_nonsteady_admitted_window(
            um_per_pixel=um_per_pixel,
            prepared_rows=prepared_rows,
            policy="fixed_duration",
            outcome="fixed_duration_complete",
            measurement_policy="fixed_duration_admitted_window_v1",
        )

    def commit_operator_completed_sequence(self, um_per_pixel=0.0):
        """Commit an operator-ended admitted window without claiming steady state."""

        return self._commit_nonsteady_admitted_window(
            um_per_pixel=um_per_pixel,
            policy="operator",
            outcome="operator_complete",
            measurement_policy="operator_completed_admitted_window_v1",
        )

    def _commit_nonsteady_admitted_window(
        self,
        *,
        um_per_pixel=0.0,
        policy,
        outcome,
        measurement_policy,
        prepared_rows=None,
    ):
        """Persist one admitted observation window with an explicit non-steady claim."""

        diameters = [float(row[2]) for row in self.current_buffer]
        timestamps = [float(row[1]) for row in self.current_buffer]
        total_drops = len(diameters)
        self.current_point_metadata['observation_evidence'] = {
            'record_window_completed': True, 'completion_policy': policy, 'accepted_measurement_count': total_drops,
            'diameter_summary_present': bool(total_drops), 'physical_state': 'not_inferred',
            'count_threshold_applied': False}
        suppressed = bool((self.current_point_metadata.get('production_experience') or {}).get('measurement_suppressed'))
        if suppressed:
            if total_drops:
                raise RuntimeError('Suppressed measurement point contains unexpected accepted events')
            self.current_point_metadata['measurement_availability'] = 'unavailable_cartridge_unsupported'
            self.current_point_metadata['campaign_eligible'] = False
            self.current_point_metadata['observation_evidence']['physical_state'] = 'empirical_rule_inferred_not_manual_label'
            total_drops = None
        elif total_drops == 0:
            self.current_point_metadata['measurement_availability'] = 'unavailable_no_measurements'
        mean_dia = statistics.fmean(diameters) if diameters else None
        std_dia = statistics.pstdev(diameters) if len(diameters) > 1 else (
            0.0 if diameters else None
        )
        seq_hz = None
        if len(timestamps) > 1:
            elapsed = timestamps[-1] - timestamps[0]
            if elapsed > 0.0 and math.isfinite(elapsed):
                seq_hz = (len(timestamps) - 1) / elapsed

        self.current_point_metadata.update(
            {
                "condition_completion_policy": str(policy),
                "condition_completion_outcome": str(outcome),
                "scientific_steady_state_claim": False,
                "formal_measurement_policy": str(measurement_policy),
            }
        )
        seq_filename = f"{self.current_seq_id}.csv" if self.current_buffer else None
        row_data = build_index_row(
            self.index_header,
            LIVE_INDEX_BASE_HEADER,
            [
                self.current_seq_id,
                self.current_p_oil,
                self.current_p_water,
                "" if mean_dia is None else round(mean_dia, 2),
                "" if std_dia is None else round(std_dia, 2),
                "" if seq_hz is None else round(seq_hz, 2),
                total_drops,
                round(float(um_per_pixel or 0.0), 4),
                ";".join(self.current_videos),
                ";".join(self.current_marks),
                time.strftime("%Y-%m-%d %H:%M:%S"),
                self._pressure_sequence_mode(),
            ],
            extra_values=self._provenance_index_fields(),
        )
        self._commit_point_transaction(
            row_data=row_data,
            micro_filename=seq_filename,
            um_per_pixel=um_per_pixel,
            record_status=str(outcome),
            prepared_rows=prepared_rows,
            summary={
                "mean_projected_diameter_um": (
                    "" if mean_dia is None else round(mean_dia, 2)
                ),
                "std_projected_diameter_um": (
                    "" if std_dia is None else round(std_dia, 2)
                ),
                "droplet_frequency_hz": "" if seq_hz is None else round(seq_hz, 2),
                "total_droplets": total_drops,
                "condition_completion_policy": str(policy),
                "condition_completion_outcome": str(outcome),
                "scientific_steady_state_claim": False,
            },
        )
        self._finish_committed_sequence()
        return True

    def commit_timed_observation_sequence(self, um_per_pixel=0.0):
        """Commit a no-recipe observation without fabricated measurements."""

        seq_filename = f"{self.current_seq_id}.csv"
        raw_timed_override = self.current_point_metadata.get(
            "operator_timed_observation_override"
        )
        timed_override = (
            dict(raw_timed_override) if isinstance(raw_timed_override, dict) else {}
        )
        measurement_availability = (
            "unavailable_operator_timed_fallback"
            if timed_override
            else "unavailable_no_vision_recipe"
        )
        self.current_point_metadata["measurement_availability"] = measurement_availability
        self.current_point_metadata["nonmeasurement_audit_droplet_count"] = len(
            self.current_buffer
        )
        row_data = build_index_row(
            self.index_header,
            LIVE_INDEX_BASE_HEADER,
            [
                self.current_seq_id,
                self.current_p_oil,
                self.current_p_water,
                "",
                "",
                "",
                "",
                round(float(um_per_pixel or 0.0), 4),
                ";".join(self.current_videos),
                ";".join(self.current_marks),
                time.strftime("%Y-%m-%d %H:%M:%S"),
                self._pressure_sequence_mode(),
            ],
            extra_values=self._provenance_index_fields(),
        )
        self._commit_point_transaction(
            row_data=row_data,
            micro_filename=seq_filename,
            um_per_pixel=um_per_pixel,
            record_status="timed_observation_unmeasured",
            summary={
                "mean_projected_diameter_um": "",
                "std_projected_diameter_um": "",
                "droplet_frequency_hz": "",
                "total_droplets": "",
                "measurement_availability": measurement_availability,
            },
            legacy_micro_rows=[],
            v2_droplets=[],
            audit_droplets=list(self.current_v2_droplets),
        )
        self._finish_committed_sequence()
        return True

    def _commit_unsupported_interruption(self, remark, um_per_pixel):
        self.current_point_metadata.update(
            measurement_availability='unavailable_cartridge_unsupported', campaign_eligible=False,
            interruption_reason=str(remark), scientific_steady_state_claim=False,
            observation_evidence={'record_window_completed': False, 'accepted_measurement_count': 0,
                                  'diameter_summary_present': False, 'physical_state': 'empirical_rule_inferred'})
        row_data = build_index_row(self.index_header, LIVE_INDEX_BASE_HEADER, [
            self.current_seq_id, self.current_p_oil, self.current_p_water,
            '', '', '', '', round(float(um_per_pixel or 0.0), 4),
            ';'.join(self.current_videos), ';'.join(self.current_marks),
            time.strftime('%Y-%m-%d %H:%M:%S'), self._pressure_sequence_mode(),
        ], extra_values=self._provenance_index_fields())
        self._commit_point_transaction(row_data=row_data, micro_filename=None,
            um_per_pixel=um_per_pixel, record_status='interrupted_unmeasured', interruption_reason=remark,
            summary={'mean_projected_diameter_um': '', 'std_projected_diameter_um': '',
                     'droplet_frequency_hz': '', 'total_droplets': None},
            legacy_micro_rows=[], v2_droplets=[], audit_droplets=list(self.current_v2_droplets))
        self._finish_committed_sequence()
        return True

    def commit_no_drop_sequence(self, remark="REGIME:NO_DROP_OR_UNSTABLE", um_per_pixel=0.0):
        """Record the current condition as a negative sample, such as no droplets or unstable flow."""
        current_time_str = time.strftime("%Y-%m-%d %H:%M:%S")
        self._append_mark_once(remark)
        if (self.current_point_metadata.get('production_experience') or {}).get('measurement_suppressed'):
            return self._commit_unsupported_interruption(remark, um_per_pixel)
        marks_str = ";".join(self.current_marks)
        video_files_str = ";".join(self.current_videos)
        self.current_point_metadata["interruption_reason"] = str(remark or "")

        row_data = build_index_row(self.index_header, LIVE_INDEX_BASE_HEADER, [
            self.current_seq_id, self.current_p_oil, self.current_p_water,
            0.0, 0.0, 0.0, 0, _round_or_blank(um_per_pixel),
            video_files_str, marks_str, current_time_str,
            self._pressure_sequence_mode(),
        ], extra_values=self._provenance_index_fields())

        self._commit_point_transaction(
            row_data=row_data,
            micro_filename=None,
            um_per_pixel=um_per_pixel,
            record_status="no_drop",
            interruption_reason=remark,
            summary={
                "mean_projected_diameter_um": 0.0,
                "std_projected_diameter_um": 0.0,
                "droplet_frequency_hz": 0.0,
                "total_droplets": 0,
            },
        )
        print(f"\n[Writer] 🚫 已记录负样本工况。索引表新增: {self.current_seq_id} (标记: {remark})")
        self._finish_committed_sequence()
        return True

    def commit_operator_finalized_sequence(
        self,
        *,
        tag_code,
        operator_note="",
        mean_dia=0.0,
        std_dia=0.0,
        seq_hz=0.0,
        um_per_pixel=0.0,
        transaction_id="",
        record_status="operator_early_finalized",
    ):
        """Retain a partial/zero point without presenting it as normal completion."""

        tag = str(tag_code or "").strip()
        if not tag:
            raise ValueError("operator-finalized point requires a tag code")
        note = str(operator_note or "").strip()
        self.current_point_metadata["interruption_reason"] = tag
        self.current_point_metadata["operator_finalize_tag"] = tag
        self.current_point_metadata["operator_finalize_note"] = note
        outcome_marker = "OUTCOME:OPERATOR_EARLY_FINALIZED"
        self._append_mark_once(outcome_marker)
        self._append_mark_once(f"TAG:{tag}")
        transaction = str(transaction_id or "").strip()
        if transaction:
            self.current_transaction_id = transaction
            self.current_point_metadata["transaction_id"] = transaction
            self._append_mark_once(f"FINALIZE_TXN:{transaction}")
        if note:
            self._append_mark_once(f"NOTE:{note}")

        if (self.current_point_metadata.get('production_experience') or {}).get('measurement_suppressed'):
            return self._commit_unsupported_interruption(tag, um_per_pixel)
        committed_seq_id = str(self.current_seq_id)
        committed_point_id = str(self.current_point_id)
        seq_filename = f"{self.current_seq_id}.csv" if self.current_buffer else ""

        total_drops = len(self.current_buffer)
        row_data = build_index_row(self.index_header, LIVE_INDEX_BASE_HEADER, [
            self.current_seq_id,
            self.current_p_oil,
            self.current_p_water,
            round(float(mean_dia), 2),
            round(float(std_dia), 2),
            round(float(seq_hz), 2),
            total_drops,
            _round_or_blank(um_per_pixel),
            ";".join(self.current_videos),
            ";".join(self.current_marks),
            time.strftime("%Y-%m-%d %H:%M:%S"),
            self._pressure_sequence_mode(),
        ], extra_values=self._provenance_index_fields())
        self._commit_point_transaction(
            row_data=row_data,
            micro_filename=seq_filename or None,
            um_per_pixel=um_per_pixel,
            record_status=str(record_status or "operator_early_finalized"),
            interruption_reason=tag,
            summary={
                "mean_projected_diameter_um": round(float(mean_dia), 2),
                "std_projected_diameter_um": round(float(std_dia), 2),
                "droplet_frequency_hz": round(float(seq_hz), 2),
                "total_droplets": total_drops,
                "operator_tag": tag,
                "operator_note": note,
            },
        )
        self._finish_committed_sequence()
        print(
            f"[Writer] Operator-finalized point saved: {seq_filename or 'zero-droplet index only'} "
            f"(tag={tag}, droplets={total_drops})."
        )
        return {
            "seq_id": committed_seq_id,
            "point_id": committed_point_id,
            "micro_filename": seq_filename,
            "transaction_id": transaction,
            "record_status": str(record_status or "operator_early_finalized"),
        }

    def _commit_point_transaction(
        self,
        *,
        row_data,
        micro_filename,
        um_per_pixel,
        record_status,
        interruption_reason="",
        summary=None,
        legacy_micro_rows=None,
        v2_droplets=None,
        audit_droplets=None,
        prepared_rows=None,
    ):
        if prepared_rows is not None:
            prepared_rows.validate(self)
            if prepared_rows.offset != len(self.current_buffer) or record_status != "fixed_duration_complete":
                raise RuntimeError("Incomplete fixed-duration payload")
        if getattr(self, 'measurement_unit', 'um') == 'px':
            row_data = blank_physical_index(self.index_header, row_data)
            summary = pixel_summary(summary)
            um_per_pixel = None
            self.current_point_metadata.update(measurement_unit='px', physical_scale_available=False)
        transaction_id = str(self.current_transaction_id)
        existing = self.commit_journal.read(transaction_id)
        durable_row = list(row_data)
        if existing is not None:
            stored_row = (existing.get("details") or {}).get("legacy_index_row")
            if isinstance(stored_row, list):
                durable_row = stored_row

        details = {
            "record_status": str(record_status),
            "legacy_index_file": os.path.relpath(self.index_file, self.output_dir),
            "legacy_index_row": durable_row,
            "legacy_micro_file": (
                "" if not micro_filename else Path(self.seq_dir, micro_filename).relative_to(self.output_dir).as_posix()
            ),
            "video_refs": list(self.current_videos),
            "interruption_reason": str(interruption_reason or ""),
            "operator_finalize_tag": str(
                self.current_point_metadata.get("operator_finalize_tag", "") or ""
            ),
            "operator_finalize_note": str(
                self.current_point_metadata.get("operator_finalize_note", "") or ""
            ),
        }
        self.current_point_metadata["transaction_id"] = transaction_id
        self.current_point_metadata["legacy_micro_ref"] = details["legacy_micro_file"]
        unresolved_count = sum(
            1
            for item in self.current_transition_observations
            if item.get("pressure_group_assignment") == "unresolved_transition_origin"
        )
        self.current_point_metadata.update(
            {
                "transition_capture_policy": "preserve_all_no_origin_formula_v1",
                "unresolved_transition_origin_count": unresolved_count,
                "confirmed_current_group_count": max(
                    0, len(self.current_transition_observations) - unresolved_count
                ),
            }
        )

        try:
            prepared = self.commit_journal.begin(
                transaction_id,
                run_id=self.run_id,
                point_id=self.current_point_id,
                seq_id=self.current_seq_id,
                details=details,
            )
            if prepared.get("stage") == STAGE_COMMITTED:
                self._emit_commit_event()
                prepared_details = prepared.get("details")
                return dict(prepared_details) if isinstance(prepared_details, dict) else {}
            self._transaction_checkpoint("PREPARED")

            evidence_paths = []
            if micro_filename:
                micro_path = os.path.join(self.seq_dir, micro_filename)
                rows = self.current_buffer if legacy_micro_rows is None else legacy_micro_rows
                if prepared_rows is None:
                    header, rows = micro_rows(MICRO_DROPLET_HEADER, rows, getattr(self, "measurement_unit", "um"))
                    write_csv_atomic(micro_path, header, rows)
                else:
                    prepared_rows.legacy.publish(micro_path)
                evidence_paths.append(os.path.relpath(micro_path, self.output_dir))

            v2_result = self._commit_v2_point(
                um_per_pixel=um_per_pixel,
                record_status=record_status,
                interruption_reason=interruption_reason,
                summary=summary,
                transaction_id=transaction_id,
                publish_index=False,
                droplets=v2_droplets,
                prepared_rows=prepared_rows,
                audit_droplets=audit_droplets,
            )
            evidence_paths.extend(
                [
                    str(v2_result.get("droplet_ref") or ""),
                    str(v2_result.get("point_metadata_ref") or ""),
                    str(v2_result.get("transition_evidence_ref") or ""),
                    str(v2_result.get("nonmeasurement_audit_ref") or ""),
                ]
            )
            self.commit_journal.update(
                transaction_id,
                STAGE_EVIDENCE_COMMITTED,
                details={
                    "evidence_paths": [item for item in evidence_paths if item],
                    "unresolved_transition_origin_count": unresolved_count,
                },
            )
            self._transaction_checkpoint("EVIDENCE_COMMITTED")

            append_csv_row_idempotent(
                self.index_file,
                self.index_header,
                durable_row,
                key_field="seq_id",
                retry_policy=self.retry_policy,
                writer_label="Writer",
                append_fn=append_csv_row_with_retry,
            )
            self.v2_store.commit_index(v2_result["index_row"])
            self.commit_journal.update(
                transaction_id,
                STAGE_INDEX_COMMITTED,
                details={"legacy_index_key": self.current_seq_id},
            )
            self._transaction_checkpoint("INDEX_COMMITTED")

            terminal = self.commit_journal.update(
                transaction_id,
                STAGE_COMMITTED,
                details={"authoritative_commit": True},
            )
            self._transaction_checkpoint("COMMITTED")
            self._fault_tracker.clear()
            self._emit_commit_event()
            return dict(terminal.get("details") or {})
        except Exception as exc:
            self._fault_tracker.report(
                "dataset_commit_failed",
                f"{type(exc).__name__}: {exc}",
                affected_point_id=str(self.current_point_id),
                evidence_status="reconciliation_required",
                recovery_owner="dataset_runtime",
            )
            current = self.commit_journal.read(transaction_id)
            if current is not None and current.get("stage") != STAGE_COMMITTED:
                self.commit_journal.mark_reconciliation_required(
                    transaction_id,
                    details={"retry_is_idempotent": True},
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise

    def _write_initialization_summary(self, directory, metadata, metadata_path=None):
        """An auxiliary projection failure cannot reverse a scientific commit."""
        from data_module.initialization_summary import write_point_initialization_summary
        from data_module.point_layout import write_json
        try:
            write_point_initialization_summary(self.output_dir, directory, metadata)
            status = {'state': 'written' if metadata.get('initialization_ref') else 'not_applicable'}
        except Exception as exc:
            logging.getLogger(__name__).exception('Point initialization summary failed: %s', self.current_point_id)
            status = {'state': 'failed', 'error': f'{type(exc).__name__}: {exc}'}
        metadata['initialization_summary_status'] = status
        self.current_point_metadata['initialization_summary_status'] = status
        if metadata_path is not None:
            try:
                write_json(metadata_path, metadata)
            except Exception:
                logging.getLogger(__name__).exception('Could not persist auxiliary summary status: %s', metadata_path)

    def _emit_commit_event(self):
        if self.initialization_record is not None:
            from data_module.point_layout import write_json
            path = point_directory(self.output_dir, self.current_point_id) / "point_metadata.json"
            metadata = json.loads(path.read_text(encoding="utf-8"))
            labels = self.initialization_record.committed(self.current_point_id, metadata.get("record_status"))
            if labels:
                metadata.update(labels)
                write_json(path, metadata)
            self._write_initialization_summary(path.parent, metadata, path)
        observer = self.commit_observer
        if not callable(observer):
            self.last_commit_observer_status = {"configured": False}
            return False
        event = DatasetCommitEvent(
            execution_mode="live",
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
                "[Writer] Warning: post-commit observer failed; "
                f"source commit kept. ({exc})"
            )
            return False

    def quarantine_current_sequence(self, reason, *, evidence=None):
        """Reserve the point ID and retain partial evidence for reconciliation."""
        if not self.current_point_metadata.get('point_path'):
            return {}

        transaction_id = str(self.current_transaction_id)
        attempt_receipt = self.record_sequence_attempt_outcome(
            reason,
            evidence={"quarantined": True, **dict(evidence or {})},
        )
        self.commit_journal.begin(
            transaction_id,
            run_id=self.run_id,
            point_id=self.current_point_id,
            seq_id=self.current_seq_id,
            details={
                "record_status": "interrupted_partial",
                "video_refs": list(self.current_videos),
                "point_metadata": dict(self.current_point_metadata),
                "attempt_receipt": str(attempt_receipt),
            },
        )
        self.commit_journal.mark_reconciliation_required(
            transaction_id,
            details={"retained_evidence": dict(evidence or {})},
            error=str(reason or "runtime_interruption"),
        )
        quarantined = {
            "transaction_id": transaction_id,
            "point_id": self.current_point_id,
            "seq_id": self.current_seq_id,
        }
        self._increment_seq_id()
        self._clear_sequence_buffers()
        return quarantined

    def record_sequence_attempt_outcome(self, reason, *, evidence=None):
        """Persist an aborted/interrupted attempt without publishing a v2 point row."""
        if not self.current_point_metadata.get('point_path'):
            return None

        attempt_dir = Path(self.output_dir) / "point_attempts"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        transaction_id = str(self.current_transaction_id)
        target = attempt_dir / f"{transaction_id}.json"
        retained = {}
        # A completed timer can still be interrupted before its commit. Keep
        # its rows outside the published index even on End Live or quarantine.
        if self.current_buffer and self.current_point_metadata.get("condition_completion_policy") == "fixed_duration":
            from data_module.point_commit_transaction import write_jsonl_atomic
            partial = attempt_dir / f"{transaction_id}.rows.jsonl"
            write_jsonl_atomic(partial, self.current_v2_droplets)
            retained["interrupted_rows_ref"] = partial.relative_to(self.output_dir).as_posix()
        payload = {
            **retained,
            "schema_version": "dataset_builder_point_attempt_v1",
            "run_id": str(self.run_id),
            "point_id": str(self.current_point_id),
            "seq_id": str(self.current_seq_id),
            "transaction_id": transaction_id,
            "record_status": "aborted_or_interrupted_attempt",
            "interruption_reason": str(reason or "runtime_interruption"),
            "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "point_metadata": dict(self.current_point_metadata),
            "video_refs": list(self.current_videos),
            "buffered_droplet_count": len(self.current_buffer),
            "evidence": dict(evidence or {}),
        }
        temporary = target.with_name(target.name + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, default=str)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def _transaction_checkpoint(self, stage):
        hook = self.transaction_fault_hook
        if callable(hook):
            hook(str(stage))

    def _make_transaction_id(self):
        return f"POINT_TXN_{self.current_point_id}"

    def _append_mark_once(self, value):
        text = str(value)
        if text not in self.current_marks:
            self.current_marks.append(text)

    def _finish_committed_sequence(self):
        self._increment_seq_id()
        self._clear_sequence_buffers()

    def _clear_sequence_buffers(self):
        self._formatted_rows = None
        self.current_buffer.clear()
        self.current_v2_droplets.clear()
        self.current_marks.clear()
        self.current_videos.clear()
        self.current_transition_observations.clear()
        self.current_measurement_observations.clear()
        self._used_v2_droplet_ids.clear()
        self.current_point_metadata = self._point_metadata_defaults()

    def abort_sequence(self):
        """Retain interrupted evidence before retiring this point; failure keeps buffers."""
        transaction = self.commit_journal.read(self.current_transaction_id)
        if transaction and transaction.get('stage') == STAGE_COMMITTED:
            # A failed post-commit identity update cannot turn a durable point
            # into an aborted attempt. Retry its remaining metadata first.
            self._emit_commit_event()
            self._finish_committed_sequence()
            return
        if self.current_point_metadata.get("point_path"):
            self.record_sequence_attempt_outcome(self.current_point_metadata.get("interruption_reason") or "sequence_aborted")
            # Preserve partial rows outside the scientific index.
            from data_module.point_layout import write_json
            write_json(Path(self.seq_dir) / "interrupted_attempt.json", {
                "point_id": self.current_point_id, "record_status": "interrupted_partial",
                "point_metadata": self.current_point_metadata,
                "droplets": self.current_v2_droplets, "video_refs": self.current_videos})
            self._increment_seq_id()
            self.current_point_metadata = self._point_metadata_defaults()
        self._clear_sequence_buffers()
        print(f"[Writer] 🗑️ 当前未提交记录已取消，缓存数据已清空。")

    def _commit_v2_point(
        self,
        *,
        um_per_pixel,
        record_status,
        interruption_reason="",
        summary=None,
        transaction_id="",
        publish_index=True,
        droplets=None,
        audit_droplets=None,
        prepared_rows=None,
    ):
        before = self.current_transition_from
        oil_before = before[0] if before is not None else None
        water_before = before[1] if before is not None else None
        alignment = {}
        formal_droplets = self.current_v2_droplets if droplets is None else list(droplets)
        if formal_droplets:
            alignment = formal_droplets[0]
        metadata = {
            **self.current_point_metadata,
            "um_per_pixel": _round_or_blank(um_per_pixel),
            "summary": dict(summary or {}),
            "marked_events": list(self.current_marks),
        }
        pressure_trace_ref = str(
            alignment.get("pressure_trace_ref")
            or self.current_point_metadata.get("pressure_trace_ref")
            or "pressure_trace_v2.csv"
        )
        timeline_ref = str(
            alignment.get("timeline_ref")
            or self.current_point_metadata.get("timeline_ref")
            or ""
        )
        return self.v2_store.write_point(
            seq_id=self.current_seq_id,
            point_id=self.current_point_id,
            oil_target_before_mbar=oil_before,
            oil_target_after_mbar=self.current_p_oil,
            water_target_before_mbar=water_before,
            water_target_after_mbar=self.current_p_water,
            droplets=formal_droplets,
            audit_droplets=([] if audit_droplets is None else list(audit_droplets)),
            point_metadata=metadata,
            source_video_refs=self.current_videos,
            pressure_trace_ref=pressure_trace_ref,
            timeline_ref=timeline_ref,
            record_status=record_status,
            interruption_reason=interruption_reason,
            transaction_id=transaction_id,
            transition_observations=self.current_transition_observations,
            measurement_observations=self.current_measurement_observations,
            publish_index=publish_index,
            prepared_rows=prepared_rows,
        )

    def _point_metadata_defaults(self):
        return {
            **{key: self.run_metadata[key] for key in ('simulation', 'source_mode', 'pressure_data_profile', 'pressure_channel_configuration',
                'physical_pressure_channels', 'channel_pressure_trace_ref', 'channel_command_ref') if key in self.run_metadata},
            "algorithm_cartridge_id": self.run_metadata.get(
                "algorithm_cartridge_id", "unknown"
            ),
            "algorithm_profile_id": self.run_metadata.get(
                "algorithm_profile_id", ""
            ),
            "algorithm_version": self.run_metadata.get("algorithm_version", ""),
            "actual_algorithm": self.run_metadata.get("actual_algorithm"),
            "pressure_trace_ref": self.run_metadata.get(
                "pressure_trace_ref", "pressure_trace_v2.csv"
            ),
            "offline_supplemented": False,
            "offline_supplement_path": "",
            "steady_state_trigger_source": "not_recorded",
        }

    def _pressure_sequence_mode(self):
        return str(self.current_point_metadata.get("pressure_sequence_mode") or "")

    def _provenance_index_fields(self):
        return {
            "manual_droplet_state_label": str(
                self.current_point_metadata.get(
                    "manual_droplet_generation_state_label", ""
                )
                or ""
            ),
            "manual_preferred_vision_cartridge": "",
            "droplet_generation_state_sequence": str(
                self.current_point_metadata.get(
                    "droplet_generation_state_sequence", ""
                )
                or ""
            ),
            "vision_recipe_sequence": str(
                self.current_point_metadata.get("vision_recipe_sequence", "")
                or ""
            ),
            "vision_epoch_trace_ref": str(
                self.current_point_metadata.get("vision_epoch_trace_ref", "")
                or ""
            ),
            "measurement_availability": str(
                self.current_point_metadata.get("measurement_availability", "available")
                or "available"
            ),
            "interruption_reason": str(
                self.current_point_metadata.get("interruption_reason", "") or ""
            ),
            "offline_supplemented": str(
                _truthy_bool(
                    self.current_point_metadata.get("offline_supplemented", False)
                )
            ).lower(),
            "offline_supplement_path": str(
                self.current_point_metadata.get("offline_supplement_path", "") or ""
            ),
        }

    def _build_pressure_window_values(self, droplet_timestamp, pressure_context):
        timeline_alignment = pressure_context.get("timeline_alignment")
        if isinstance(timeline_alignment, dict):
            valid = bool(timeline_alignment.get("valid", False))
            return [
                _round_or_blank(pressure_context.get("oil_target_mbar", self.current_p_oil)),
                _round_or_blank(pressure_context.get("water_target_mbar", self.current_p_water)),
                _round_or_blank(pressure_context.get("oil_real_mbar", "")),
                _round_or_blank(pressure_context.get("water_real_mbar", "")),
                _round_or_blank(timeline_alignment.get("window_sec", PRESSURE_WINDOW_SEC), 3),
                int(timeline_alignment.get("sample_count", 0) or 0),
                "TRUE" if valid else "FALSE",
                _round_or_blank(timeline_alignment.get("oil_mean", "")),
                _round_or_blank(timeline_alignment.get("oil_min", "")),
                _round_or_blank(timeline_alignment.get("oil_max", "")),
                _round_or_blank(timeline_alignment.get("oil_std", "")),
                _round_or_blank(timeline_alignment.get("water_mean", "")),
                _round_or_blank(timeline_alignment.get("water_min", "")),
                _round_or_blank(timeline_alignment.get("water_max", "")),
                _round_or_blank(timeline_alignment.get("water_std", "")),
                str(timeline_alignment.get("pressure_trace_file") or ""),
            ]

        # A missing synchronizer is explicit unavailable evidence. The retired

        return [
            _round_or_blank(pressure_context.get("oil_target_mbar", self.current_p_oil)),
            _round_or_blank(pressure_context.get("water_target_mbar", self.current_p_water)),
            _round_or_blank(pressure_context.get("oil_real_mbar", "")),
            _round_or_blank(pressure_context.get("water_real_mbar", "")),
            round(PRESSURE_WINDOW_SEC, 3),
            0,
            "FALSE",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ]

    def get_status(self):
        return {
            "point_id": str(self.current_point_id),
            "transaction_id": str(self.current_transaction_id),
            "fault": self._fault_tracker.snapshot(),
            "post_commit_observer": dict(self.last_commit_observer_status),
        }

    def close(self):
        """Release the dataset-root activity marker owned by this writer."""

        lease = getattr(self, "_activity_lease", None)
        if lease is not None:
            lease.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def _float_or_none(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round_or_blank(value, digits=4):
    parsed = _float_or_none(value)
    if parsed is None:
        return ""
    return round(parsed, digits)


def _truthy_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def _coerce_pressure_pair(value):
    if value is None:
        return None
    try:
        oil, water = value
        return float(oil), float(water)
    except (TypeError, ValueError):
        raise ValueError("transition_from must be a two-value pressure pair")


