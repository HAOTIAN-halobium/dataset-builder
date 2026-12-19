# -*- coding: utf-8 -*-

from __future__ import annotations

from collections.abc import Mapping

"""
Offline session coordination layer.

Does not perform vision detection itself. Responsibilities:
- Manage which droplets are formally accepted
- Roll back scouting-phase history when required
- Prepare statistics for the offline UI and final data writing
"""

import os
from data_module.measurement_units import event_value, pixel_event

import numpy as np

from automation_module.judgers import DropletStateObservation
from data_module.steady_state_provenance import (
    STEADY_OUTCOME_COMPLETE,
    STEADY_OUTCOME_INCOMPLETE,
    STEADY_TRIGGER_AUTOMATIC,
    STEADY_TRIGGER_NOT_TRIGGERED,
    scientific_steady_state_claim,
)
from runtime_module.presentation_helpers import measurement_display_from_result


def rewind_offline_history(display_buffer, writer, detector, keep_tags):
    """
    Reconcile scouting-phase history using the labels to retain.

    Roll back all three state stores:
    - display_buffer used by the UI and statistics
    - The writer's internal buffer
    - The steady detector's historical inputs
    """
    keep_tags = {
        str(tag or "").upper() for tag in (keep_tags or ()) if str(tag or "").strip()
    }
    original_count = len(list(display_buffer or []))
    original_rows = list(display_buffer or [])
    keep_mask = [
        len(row) >= 4 and str(row[3]).upper() in keep_tags
        for row in original_rows
    ]
    filtered_rows = [
        list(row) for row, keep in zip(original_rows, keep_mask) if keep
    ]

    rebuilt_rows = []
    previous_time = None
    for drop_index, row in enumerate(filtered_rows, start=1):
        video_time = round(float(row[1]), 3)
        diameter_um = round(float(row[2]), 2)
        flow_tag = str(row[3])
        inst_hz = 0.0
        if previous_time is not None:
            delta_t = video_time - previous_time
            if delta_t > 0:
                inst_hz = 1.0 / delta_t
        rebuilt_rows.append(
            [
                int(drop_index),
                video_time,
                diameter_um,
                flow_tag,
                round(inst_hz, 2),
            ]
        )
        previous_time = video_time

    v2_buffer = getattr(writer, "v2_buffer", None)
    original_v2 = []
    if isinstance(v2_buffer, list):
        original_v2 = list(v2_buffer)
        if len(original_v2) != len(keep_mask):
            raise RuntimeError(
                "Offline history rewind refused to truncate mismatched v1/v2 "
                f"buffers: v1={len(keep_mask)}, v2={len(original_v2)}"
            )

    display_buffer[:] = rebuilt_rows
    writer.buffer = [list(row) for row in rebuilt_rows]
    writer.last_drop_time = rebuilt_rows[-1][1] if rebuilt_rows else None
    if isinstance(v2_buffer, list):
        writer.v2_buffer = [
            row for row, keep in zip(original_v2, keep_mask) if keep
        ]
        observations = getattr(writer, "measurement_observations", None)
        if isinstance(observations, list):
            retained_ids = {row["droplet_id"] for row in writer.v2_buffer}
            observations[:] = [row for row in observations if row.get("droplet_id") in retained_ids]

    detector.reset()
    for row in rebuilt_rows:
        detector.update(row[2], row[1])

    return {
        "removed_count": max(0, original_count - len(rebuilt_rows)),
        "first_drop_time": rebuilt_rows[0][1] if rebuilt_rows else None,
        "last_drop_time": rebuilt_rows[-1][1] if rebuilt_rows else None,
    }


def _bind_droplet_sink(writer):
    """Choose the supported Python signature before any side-effecting call."""
    from inspect import signature

    callback = writer.log_droplet
    declared = signature(callback)
    try:
        declared.bind(0.0, 0.0, "", droplet=None, frame_id=None,
                      pressure_context=None, provenance_context=None)
    except TypeError:
        declared.bind(0.0, 0.0, "")

        def legacy(video_time, diameter, tag, **_context):
            return callback(video_time, diameter, tag)

        return legacy
    return callback


class OfflineSessionRunner:
    """Manage droplet acceptance, statistics, and final result saving for an offline analysis session."""
    def __init__(
        self,
        *,
        writer,
        detector,
        state_assessor,
        save_data,
        history_limit=200,
        timeline_synchronizer=None,
        timeline_point_id="OFFLINE_POINT",
        provenance_provider=None,
        accepted_event_callback=None,
        final_capture_target=150,
    ):
        self.writer = writer
        self.detector = detector
        self.state_assessor = state_assessor
        self.save_data = bool(save_data)
        self._log_droplet = _bind_droplet_sink(writer) if self.save_data else None
        self.history_limit = int(history_limit)
        self.display_buffer = []
        self.first_drop_time = None
        self.last_drop_time = None
        self.intercepted_count = 0
        self.timeline_synchronizer = timeline_synchronizer
        self.timeline_point_id = str(timeline_point_id)
        self.provenance_provider = provenance_provider
        self.accepted_event_callback = accepted_event_callback
        self.final_capture_target = max(1, int(final_capture_target))
        self.final_capture_buffer = []
        self.steady_onset_drop_index = None
        self.steady_onset_video_time = None

    def advance_time(self, video_time):
        """Advance timeout/dead-time state even when no droplet event occurs."""

        tick = getattr(self.detector, "tick", None)
        if callable(tick):
            tick(float(video_time))

    def reset_steady_gate(self):
        """Start a fresh steady decision after an operator recipe switch."""

        self.detector.reset()
        self.final_capture_buffer.clear()
        self.steady_onset_drop_index = None
        self.steady_onset_video_time = None

    def consume_new_droplets(self, new_droplets, video_time, frame_id=None):
        """Accept new droplets from the current frame and store accepted results in the session buffer."""
        messages = []
        for droplet in list(new_droplets or []):
            dia = event_value(droplet)
            if dia is None:
                continue
            self.measurement_unit = 'px' if pixel_event(droplet) else 'um' 
            tag = droplet.tag

            assessment = self.state_assessor.assess_observation(
                DropletStateObservation(
                    tag=tag,
                    diameter_um=droplet.diameter_um,
                    timestamp=video_time,
                )
            )
            assessment_meta = dict(assessment.meta or {})
            self.intercepted_count = int(
                assessment_meta.get("intercepted_count", self.intercepted_count)
            )

            if assessment.reason in {
                "locked_pure_sphere_mode",
                "locked_mixed_flow_mode",
            }:
                sphere_ratio = float(assessment.confidence or 0.0)
                is_pure_mode = bool(
                    assessment_meta.get("is_pure_sphere_mode", False)
                )
                messages.append(
                    "\n🔒 [流态判断] 当前流态已锁定。纯滴流模式: "
                    f"{is_pure_mode} (初始 SPHERE 占比: {sphere_ratio*100:.1f}%)"
                )

            if assessment.should_cleanup_history:
                history_state = rewind_offline_history(
                    self.display_buffer,
                    self.writer,
                    self.detector,
                    assessment.cleanup_keep_tags,
                )
                self.first_drop_time = history_state["first_drop_time"]
                self.last_drop_time = history_state["last_drop_time"]
                self.final_capture_buffer.clear()
                self.steady_onset_drop_index = None
                self.steady_onset_video_time = None
                raw_removed = history_state.get("removed_count", 0)
                removed = int(raw_removed) if raw_removed is not None else 0
                if removed > 0:
                    messages.append(
                        f"🧹 [物理防线] 已清理侦查期误判数据 {removed} 个，仅保留 SPHERE。"
                    )

            if not assessment.accepted:
                continue

            self._append_accepted_droplet(
                video_time=video_time,
                dia=dia,
                tag=tag,
                droplet=droplet,
                frame_id=frame_id,
            )

        return messages

    def build_display_metrics(self, result):
        """Build the statistics to display for the current frame in the offline UI."""
        valid_count = len(self.display_buffer)
        display = measurement_display_from_result(result)
        display_scale = display["scale_um_per_px"]
        if valid_count > 0:
            valid_history = (
                self.display_buffer[-self.history_limit :]
                if valid_count > self.history_limit
                else self.display_buffer
            )
            valid_dias = [row[2] for row in valid_history]
            display_mean = round(float(np.mean(valid_dias)), 2)
            display_std = round(float(np.std(valid_dias)), 2)
            display_tag = self.display_buffer[-1][3]
            display_metric_unit = getattr(self, "measurement_unit", "um")
        else:
            display_mean = display["metrics_mean"]
            display_std = display["metrics_std"]
            display_metric_unit = display["metrics_unit"]
            display_tag = "NONE"

        if (
            self.first_drop_time is not None
            and self.last_drop_time is not None
            and self.last_drop_time > self.first_drop_time
            and valid_count > 1
        ):
            seq_hz = round(
                (valid_count - 1) / (self.last_drop_time - self.first_drop_time),
                2,
            )
        else:
            seq_hz = 0.0

        return {
            "metrics_total": valid_count,
            "current_tag": display_tag,
            "metrics_mean": display_mean,
            "metrics_std": display_std,
            "metrics_unit": display_metric_unit,
            "scale_um_per_px": display_scale,
            "seq_hz": seq_hz,
        }

    def finalize_summary(
        self,
        *,
        summary,
        video_name,
        p_oil,
        p_water,
        calibrator,
        out_vid_path,
        file_stem_prefix,
        unsteady_suspect=None,
        point_metadata=None,
        transition_from=None,
    ):
        """Produce the final summary and save results when video processing ends."""
        updated_summary = dict(summary or {})
        updated_summary["intercepted_count"] = int(self.intercepted_count)
        updated_summary["total_droplets"] = int(len(self.display_buffer))
        updated_summary["um_per_pixel"] = getattr(calibrator, "um_per_pixel", None)

        messages = []
        if self.intercepted_count > 0:
            messages.append(
                "🛡️ 物理流态安检生效：成功拦截并抹除了 "
                f"{self.intercepted_count} 个串联粘连误判！"
            )

        if not self.save_data:
            messages.append("⏭️ 已跳过数据落盘。")
            if out_vid_path:
                messages.append(f"✅ 录像保存成功: {out_vid_path}")
            updated_summary["status"] = "video_only" if out_vid_path else "analysis_only"
            return updated_summary, messages

        record_target_count = self.final_capture_target
        if self.steady_onset_drop_index is not None:
            valid_buffer = list(self.final_capture_buffer[:record_target_count])
            steady_outcome = (
                STEADY_OUTCOME_COMPLETE
                if len(valid_buffer) >= record_target_count
                else STEADY_OUTCOME_INCOMPLETE
            )
            record_status = (
                "committed"
                if len(valid_buffer) >= record_target_count
                else "steady_final150_incomplete"
            )
            interruption_reason = (
                ""
                if len(valid_buffer) >= record_target_count
                else "VIDEO_ENDED_DURING_FINAL_WINDOW"
            )
            measurement_availability = (
                "available"
                if len(valid_buffer) >= record_target_count
                else "partial_incomplete_final_window"
            )
            formal_measurement_policy = "post_steady_trigger_next_n_v1"
        else:
            valid_buffer = (
                self.display_buffer[-record_target_count :]
                if len(self.display_buffer) >= record_target_count
                else self.display_buffer
            )
            if unsteady_suspect is True:
                steady_outcome = "unsteady_suspect"
                record_status = "unsteady_suspect_operator_confirmed"
                interruption_reason = "UNSTEADY_SUSPECT"
                measurement_availability = "available_unsteady_suspect"
            elif unsteady_suspect is False:
                steady_outcome = "unsteady_operator_declined"
                record_status = "unsteady_suspect_operator_declined"
                interruption_reason = ""
                measurement_availability = "available_unsteady_flag_declined"
            else:
                steady_outcome = "unsteady_review_pending"
                record_status = "unsteady_review_pending"
                interruption_reason = "UNSTEADY_REVIEW_PENDING"
                measurement_availability = "review_pending"
            formal_measurement_policy = (
                "tail_up_to_n_without_steady_v1"
                if valid_buffer
                else "no_accepted_droplets_v1"
            )
            if not valid_buffer:
                configured_availability = str(
                    dict(point_metadata or {}).get("measurement_availability") or ""
                )
                measurement_availability = (
                    configured_availability
                    if configured_availability.startswith("unavailable")
                    else "unavailable_no_accepted_droplets"
                )
                messages.append(
                    "⚠️ 视频中未截获任何液滴；仍保留人工复核状态和空测量证据。"
                )
        updated_summary.update(dict(point_metadata or {}))
        steady_trigger_source = (
            STEADY_TRIGGER_AUTOMATIC
            if self.steady_onset_drop_index is not None
            else str(
                updated_summary.get("steady_state_trigger_source")
                or STEADY_TRIGGER_NOT_TRIGGERED
            )
        )
        updated_summary["steady_state_trigger_source"] = steady_trigger_source
        updated_summary["steady_state_outcome"] = steady_outcome
        updated_summary["scientific_steady_state_claim"] = scientific_steady_state_claim(
            steady_trigger_source, steady_outcome
        )
        updated_summary["record_status"] = record_status
        updated_summary["interruption_reason"] = interruption_reason
        updated_summary["measurement_availability"] = measurement_availability
        updated_summary["steady_onset_drop_index"] = (
            "" if self.steady_onset_drop_index is None else self.steady_onset_drop_index
        )
        updated_summary["steady_onset_video_time_sec"] = (
            "" if self.steady_onset_video_time is None else self.steady_onset_video_time
        )
        updated_summary["final_capture_count"] = len(valid_buffer)
        updated_summary["formal_measurement_policy"] = formal_measurement_policy
        updated_summary["formal_measurement_start_drop_index"] = (
            valid_buffer[0][0] if valid_buffer else ""
        )
        updated_summary["formal_measurement_end_drop_index"] = (
            valid_buffer[-1][0] if valid_buffer else ""
        )
        updated_summary["formal_measurement_count"] = len(valid_buffer)

        if len(valid_buffer) > 1:
            self.writer.buffer = self.display_buffer.copy()
            self.writer.last_drop_time = self.display_buffer[-1][1]

            final_dias = [row[2] for row in valid_buffer]
            final_mean = float(np.mean(final_dias))
            final_std = float(np.std(final_dias))
            first_time = valid_buffer[0][1]
            last_time = valid_buffer[-1][1]
            total_dt = last_time - first_time
            final_hz = (len(valid_buffer) - 1) / total_dt if total_dt > 0 else 0.0
        elif valid_buffer:
            final_mean = valid_buffer[0][2]
            final_std = 0.0
            final_hz = 0.0
        else:
            final_mean = ""
            final_std = ""
            final_hz = 0.0

        self.writer.measurement_unit = 'um' if calibrator.is_calibrated else 'px'
        updated_summary['measurement_unit'] = self.writer.measurement_unit
        saved_path = self.writer.save_and_commit(
            video_name=os.path.basename(video_name),
            p_oil=p_oil,
            p_water=p_water,
            mean_dia=final_mean,
            std_dia=final_std,
            seq_hz=final_hz,
            um_per_pixel=calibrator.um_per_pixel,
            file_stem_prefix=file_stem_prefix,
            index_metadata=updated_summary,
            transition_from=transition_from,
            point_metadata={
                **dict(point_metadata or {}),
                'calibration': updated_summary.get('calibration'),
                'calibration_id': updated_summary.get('calibration_id', ''),
                'calibration_ref': updated_summary.get('calibration_ref', ''),
                "steady_state_trigger_source": steady_trigger_source,
                "scientific_steady_state_claim": updated_summary["scientific_steady_state_claim"],
            },
        )
        messages.append(f"✅ 微观数据保存成功: {saved_path}")
        if out_vid_path:
            messages.append(f"✅ 录像保存成功: {out_vid_path}")
        updated_summary["micro_csv_path"] = saved_path or ""
        updated_summary["mean_dia_um"] = (
            "" if final_mean == "" else round(float(final_mean), 2)
        )
        updated_summary["std_dia_um"] = (
            "" if final_std == "" else round(float(final_std), 2)
        )
        if not calibrator.is_calibrated:
            for key in ('mean_dia_um', 'std_dia_um'):
                updated_summary[key[:-2] + 'px'] = updated_summary[key]
                updated_summary[key] = ''
        updated_summary["seq_hz"] = round(float(final_hz), 2)
        if not saved_path:
            updated_summary["status"] = "write_failed"
        elif record_status == "committed":
            updated_summary["status"] = "success"
        else:
            updated_summary["status"] = record_status
        return updated_summary, messages

    def _append_accepted_droplet(self, *, video_time, dia, tag, droplet=None, frame_id=None):
        """Append an accepted droplet to the display buffer, writer buffer, and steady-state detector."""
        display_drop_idx = len(self.display_buffer) + 1
        inst_hz = 0.0
        if self.display_buffer:
            delta_t = video_time - self.display_buffer[-1][1]
            if delta_t > 0:
                inst_hz = 1.0 / delta_t

        self.display_buffer.append(
            [
                display_drop_idx,
                round(video_time, 3),
                round(dia, 2),
                tag,
                round(inst_hz, 2),
            ]
        )

        pressure_context = {}
        align_droplet = getattr(self.timeline_synchronizer, "align_droplet", None)
        if callable(align_droplet):
            droplet_id = getattr(droplet, "id", None)
            resolve_id = getattr(self.writer, "next_point_droplet_id", None)
            if self.save_data and callable(resolve_id):
                droplet_id = resolve_id(droplet)
            alignment = align_droplet(
                point_id=self.timeline_point_id,
                droplet_id=droplet_id if droplet_id is not None else display_drop_idx,
                frame_id=frame_id,
                video_time_sec=video_time,
            )
            to_writer_context = getattr(alignment, "to_legacy_writer_context", None)
            if callable(to_writer_context):
                writer_context = to_writer_context()
                if isinstance(writer_context, Mapping):
                    pressure_context.update(writer_context)

        provenance_context = {}
        if callable(self.provenance_provider):
            supplied = self.provenance_provider()
            if isinstance(supplied, Mapping):
                provenance_context.update(supplied)
        if callable(self.accepted_event_callback):
            self.accepted_event_callback(frame_id, video_time)

        if self.save_data:
            if self._log_droplet is None:
                raise RuntimeError("Offline writer was not bound")
            self._log_droplet(
                    video_time,
                    dia,
                    tag,
                    droplet=droplet,
                    frame_id=frame_id,
                    pressure_context=pressure_context,
                    provenance_context=provenance_context,
                )

        was_latched = self.steady_onset_drop_index is not None
        became_steady = bool(self.detector.update(dia, video_time))
        if not was_latched and became_steady:
            self.steady_onset_drop_index = display_drop_idx
            self.steady_onset_video_time = float(video_time)
        elif was_latched and len(self.final_capture_buffer) < self.final_capture_target:
            self.final_capture_buffer.append(list(self.display_buffer[-1]))
        if self.first_drop_time is None:
            self.first_drop_time = video_time
        self.last_drop_time = video_time
