# -*- coding: utf-8 -*-

from __future__ import annotations

from collections import deque
import math
import time
from typing import Any, Dict, List, TypedDict, NotRequired, cast


_UI_STATUS_TRANSLATIONS = (
    (
        "再次按 X 确认急停",
        "Press X again to confirm emergency stop. Pressure returns to basis; videos stop after 2s.",
    ),
    (
        "已执行人工急停",
        "Emergency stop executed. Pressure returned to basis; point marked interrupted.",
    ),
    (
        "再次按 G 确认坏点废弃",
        "Press G again to discard this bad point. Videos stop after 2s and assets are deleted.",
    ),
    (
        "已取消坏点废弃",
        "Bad-point discard cancelled.",
    ),
    (
        "已废弃坏点",
        "Bad point discarded; current video assets were deleted.",
    ),
    (
        "压力序列已因泵连接异常暂停",
        "Pressure sequence paused because the pump connection failed.",
    ),
    (
        "泵已重连",
        "Pump reconnected. Sequence is paused; confirm before continuing.",
    ),
    (
        "请按 ENTER 开始手动稳态录制",
        "Press ENTER to start manual steady-gated capture. F works only while waiting for steady state.",
    ),
    (
        "当前卡带没有提供",
        "Current cartridge does not provide the required counting capture capability.",
    ),
    (
        "已取消压力序列执行",
        "Pressure sequence cancelled; manual capture remains ready.",
    ),
    (
        "已退出压力序列模式",
        "Exited pressure-sequence mode; manual workflow remains active.",
    ),
    (
        "已从已施压序列工况",
        "Started capture from an already-applied sequence step.",
    ),
    (
        "压力序列没有可确认的下一步",
        "Pressure sequence has no confirmable next step.",
    ),
    (
        "已确认并启动序列工况",
        "Sequence step confirmed and started.",
    ),
    (
        "启动模式当前点完成",
        "Startup-mode point completed. Returned to runtime basis; confirm before next point.",
    ),
    (
        "仅可在待命或手动状态下切入 AUTO 模式",
        "AUTO mode can only be entered from standby/manual states.",
    ),
    (
        "无可用压力序列",
        "No available pressure sequence; manual capture remains ready.",
    ),
    (
        "AUTO 模式已就绪",
        "AUTO mode is ready. Confirm the sequence to start.",
    ),
)


def _is_cv_ascii_safe(text: str) -> bool:
    return all(ch in "\n\r\t" or 32 <= ord(ch) <= 126 for ch in text)


def _ui_safe_status_message(message: Any) -> str:
    """
    Convert operator notices to text OpenCV's Hershey renderer can draw.

    The controller keeps Chinese messages for terminal logs/tests, but the
    OpenCV overlay cannot render CJK glyphs and otherwise shows question marks.
    """
    text = str(message or "").strip()
    if not text:
        return ""
    if _is_cv_ascii_safe(text):
        return text
    for needle, replacement in _UI_STATUS_TRANSLATIONS:
        if needle in text:
            return replacement
    return "Status updated; see terminal for details."


class LiveUiContext(TypedDict, total=False):
    state: int
    workflow_state: Dict[str, Any]
    intake_mode: str
    automation_status: str
    status_message: str
    fps: float
    acquisition_fps: float
    frame_id: int
    camera_fps: float
    camera_source: str
    real_o: float
    real_w: float
    target_o: float
    target_w: float
    is_pulsing_oil: bool
    is_pulsing_water: bool
    drops_count: int
    target_count: int
    is_recording: bool
    video_recording: bool
    ui_recording: bool
    raw_recording: bool
    buffer_recording: bool
    is_marking: bool
    calib_progress: int
    calibration_available: bool
    calibration_workspace: Dict[str, Any]
    metrics_total: int
    metrics_mean: float
    metrics_std: float
    metrics_unit: str
    scale_um_per_px: float
    metrics_hz: float
    fixed_measurement: Dict[str, Any] | None
    current_tag: str
    vision_counting_available: bool
    vision_regime_available: bool
    vision_tuning_available: bool
    vision_tuning_schema: List[Dict[str, Any]]
    vision_tuning_state: Dict[str, Any]
    runtime_status: Dict[str, Any]
    pressure_sequence: Dict[str, Any]
    ep_runtime_notice: Dict[str, Any]
    count_flash_markers: List[Dict[str, Any]]
    steady_state_cartridge: str
    steady_state_status: str
    generation_state: Dict[str, Any]
    pump_is_offline: bool


class OfflineUiContext(TypedDict, total=False):
    write_ui_video: bool
    is_calibrating: bool
    calib_progress: int
    is_finished: bool
    is_steady: bool
    frame_current: int
    frame_total: int
    video_time: float
    video_fps: float
    channel_pressure_context: NotRequired[dict[str, Any]]
    p_oil: float
    p_water: float
    real_width: float | None
    junction_pos: str
    metrics_total: int
    current_tag: str
    metrics_mean: float
    metrics_std: float
    metrics_unit: str
    scale_um_per_px: float
    seq_hz: float
    is_paused: bool
    save_data: bool
    intercepted_count: int
    count_flash_markers: List[Dict[str, Any]]
    steady_state_cartridge: str
    steady_state_status: str
    generation_state: Dict[str, Any]


class FixedWindowDisplay:
    """Read each accepted writer row once. Keep the scientific buffer intact."""

    RECENT_SEC = 5

    def __init__(self):
        self._transaction = None
        self._cursor = self._before = self._timed = 0
        self._recent: deque[tuple[float, float]] = deque()
        self._sum = self._squares = 0.0

    def project(self, writer, sequence, now):
        if sequence.get("condition_completion_policy") != "fixed_duration":
            return None
        metadata = getattr(writer, "current_point_metadata", {})
        transaction = metadata.get("transaction_id")
        if not transaction:
            return None
        rows = writer.current_buffer
        observations = writer.current_transition_observations
        timer = sequence.get("condition_timer") or {}
        start = metadata.get("condition_timer_start_monotonic_sec")
        duration = timer.get("duration_sec")
        running = timer.get("state") == "running" and start is not None
        cutoff = now - self.RECENT_SEC
        if transaction != self._transaction or len(rows) < self._cursor:
            self._transaction = transaction
            self._cursor = self._before = self._timed = 0
            self._recent.clear()
            self._sum = self._squares = 0.0
        while self._recent and (not running or self._recent[0][0] <= cutoff):
            _, diameter = self._recent.popleft()
            self._sum -= diameter
            self._squares -= diameter * diameter
        if not self._recent:
            self._sum = self._squares = 0.0
        # A queued event can arrive after the timer starts with a pre-start
        # frame timestamp. Use both the capture time and recorded clock state.
        for i in range(self._cursor, min(len(rows), len(observations))):
            observation = observations[i]
            state = observation["condition_clock_state"]
            timestamp, diameter = rows[i][1:3]
            self._cursor = i + 1
            if state == "idle" or (start is not None and timestamp < start):
                self._before += 1
                continue
            if (state != "running" or start is None or not duration
                    or observation["condition_clock_elapsed_sec"] >= duration):
                continue
            self._timed += 1
            if running and timestamp > cutoff:
                self._recent.append((timestamp, diameter))
                self._sum += diameter
                self._squares += diameter * diameter
        n = len(self._recent)
        span = self._recent[-1][0] - self._recent[0][0] if n else 0
        mean = self._sum / n if n else None
        suppressed = (metadata.get("production_experience") or {}).get("measurement_suppressed")
        return {
            "before_count": None if suppressed else self._before,
            "timed_count": None if suppressed or start is None else self._timed,
            "recent_sec": self.RECENT_SEC,
            "recent_count": n,
            "running": running and not suppressed,
            "frequency_hz": (n - 1) / span if span > 0 else None,
            "mean": mean,
            "std": (
                math.sqrt(max(0.0, self._squares / n - mean * mean))
                if mean is not None else None
            ),
            "unit": writer.measurement_unit,
        }


def build_live_ui_context(
    *,
    flow,
    frame_id,
    current_fps,
    framehub_info,
    camera_info,
    current_set_o,
    current_set_w,
    metrics,
    current_tag,
    host_vision,
    cached_tuning_schema,
    cached_tuning_state,
    cached_runtime_status,
    record_target_count,
    recorder_ui,
    recorder_raw,
    buffer_recording_in_progress,
    count_flash_markers,
    fallback_camera_source,
    current_time=None,
    ep_runtime_notice=None,
    unicode_status=False,
    fixed_window: FixedWindowDisplay | None = None,
) -> LiveUiContext:
    normalized_camera_info = camera_info if isinstance(camera_info, dict) else {}
    generation_state_getter = getattr(flow, "get_generation_state_view_model", None)
    generation_state = (
        generation_state_getter()
        if callable(generation_state_getter)
        else {"phase": "unavailable"}
    )
    if not isinstance(generation_state, dict):
        generation_state = {"phase": "unavailable"}
    pressure_sequence_getter = getattr(flow, "get_pressure_sequence_status", None)
    pressure_sequence_status = (
        pressure_sequence_getter() if callable(pressure_sequence_getter) else {}
    )
    if not isinstance(pressure_sequence_status, dict):
        pressure_sequence_status = {}
    detector = getattr(flow, "detector", None)
    calibration_workspace_getter = getattr(
        flow, "get_calibration_workspace_view_model", None
    )
    calibration_workspace = (
        calibration_workspace_getter()
        if callable(calibration_workspace_getter)
        else {}
    )
    workspace_view = (
        dict(calibration_workspace)
        if isinstance(calibration_workspace, dict)
        else {}
    )
    active_scale = _resolve_active_scale_um_per_px(
        metrics,
        workspace_view,
        authoritative=callable(calibration_workspace_getter),
    )
    state_snapshot_getter = getattr(flow, "get_workflow_state_snapshot", None)
    state_snapshot = (
        state_snapshot_getter() if callable(state_snapshot_getter) else {}
    )
    if not isinstance(state_snapshot, dict):
        state_snapshot = {}
    return cast(LiveUiContext, cast(object, {
        "state": state_snapshot.get("state_value", flow.auto_state),
        "workflow_state": state_snapshot,
        "intake_mode": flow.get_intake_mode_label(),
        "automation_status": flow.get_automation_status_label(),
        "status_message": (
            str(flow.get_active_status_message(current_time) or "")
            if unicode_status else _ui_safe_status_message(flow.get_active_status_message(current_time))
        ),
        "fps": current_fps,
        "acquisition_fps": framehub_info.get("framehub_acquisition_fps", 0.0),
        "frame_id": frame_id,
        "camera_fps": normalized_camera_info.get("delivery_fps", None),
        "camera_source": normalized_camera_info.get("source", fallback_camera_source),
        "channel_targets_mbar": dict(getattr(flow, 'scientific_targets', {})),
        "channel_actual_mbar": dict(getattr(flow, 'scientific_actual', {})),
        "real_o": flow.real_p_oil,
        "real_w": flow.real_p_water,
        "target_o": current_set_o,
        "target_w": current_set_w,
        "is_pulsing_oil": flow.pulse_oil_end_time > 0,
        "is_pulsing_water": flow.pulse_water_end_time > 0,
        "drops_count": flow.recorded_drops_count,
        "target_count": record_target_count,
        "is_recording": recorder_ui.is_recording or recorder_raw.is_recording,
        "video_recording": recorder_ui.is_recording or recorder_raw.is_recording,
        "ui_recording": recorder_ui.is_recording,
        "raw_recording": recorder_raw.is_recording,
        "buffer_recording": bool(buffer_recording_in_progress),
        "is_marking": flow.is_marking_event,
        "calib_progress": len(flow.calibration_frames),
        "calibration_available": bool(
            getattr(getattr(flow, "calibrator", None), "geometry_ready",
                    getattr(getattr(flow, "calibrator", None), "is_calibrated", False))
        ),
        "calibration_workspace": workspace_view,
        "metrics_total": (
            flow.total_droplets
            if generation_state.get("phase") not in {"unavailable", "idle"}
            else metrics["total_count"]
        ),
        "metrics_mean": metrics["recent_mean_value"],
        "metrics_std": metrics["recent_std_value"],
        "metrics_unit": metrics["measurement_unit"],
        "scale_um_per_px": active_scale,
        "metrics_hz": metrics["recent_hz"],
        **({
            "fixed_measurement": fixed_window.project(
                getattr(flow, "writer", None), pressure_sequence_status,
                time.monotonic() if current_time is None else current_time,
            ),
        } if fixed_window is not None else {}),
        "current_tag": current_tag,
        "vision_counting_available": host_vision["counting_declared"],
        "vision_regime_available": host_vision["regime_declared"],
        "vision_tuning_available": host_vision["tuning_declared"],
        "vision_tuning_schema": cached_tuning_schema,
        "vision_tuning_state": cached_tuning_state,
        "runtime_status": cached_runtime_status,
        "pressure_sequence": pressure_sequence_status,
        "generation_state": generation_state,
        "ep_runtime_notice": ep_runtime_notice if isinstance(ep_runtime_notice, dict) else {},
        "count_flash_markers": count_flash_markers,
        "steady_state_cartridge": str(getattr(detector, "name", "-") or "-"),
        "steady_state_status": str(getattr(detector, "status", "") or ""),
    }))


def _resolve_active_scale_um_per_px(
    metrics,
    calibration_workspace,
    *,
    authoritative=True,
):
    """Prefer committed calibration authority over cached vision metrics."""

    workspace = (
        dict(calibration_workspace)
        if isinstance(calibration_workspace, dict)
        else {}
    )
    if authoritative:
        value = workspace.get("active_um_per_pixel")
        return None if value is None else float(value)
    value = dict(metrics or {}).get("scale_um_per_px")
    return None if value is None else float(value)


def build_offline_ui_context(
    *,
    is_calibrating,
    calib_progress,
    is_finished,
    is_steady,
    frame_current,
    frame_total,
    video_time,
    video_fps,
    p_oil,
    p_water,
    real_width,
    junction_pos,
    metrics_total,
    current_tag,
    metrics_mean,
    metrics_std,
    metrics_unit,
    scale_um_per_px,
    seq_hz,
    is_paused,
    save_data,
    write_ui_video=True,
    intercepted_count,
    count_flash_markers,
    steady_state_cartridge="-",
    steady_state_status="",
    generation_state=None,
    channel_pressure_context=None,
) -> OfflineUiContext:
    return {
        "is_calibrating": bool(is_calibrating),
        "calib_progress": int(calib_progress),
        "is_finished": bool(is_finished),
        "is_steady": bool(is_steady),
        "frame_current": int(frame_current),
        "frame_total": int(frame_total),
        "video_time": float(video_time),
        "video_fps": float(video_fps),
        "channel_pressure_context": dict(channel_pressure_context or {}),
        "p_oil": float(p_oil),
        "p_water": float(p_water),
        "real_width": float(real_width) if real_width is not None else None,
        "junction_pos": str(junction_pos),
        "metrics_total": metrics_total,
        "current_tag": str(current_tag),
        "metrics_mean": metrics_mean,
        "metrics_std": metrics_std,
        "metrics_unit": str(metrics_unit),
        "scale_um_per_px": scale_um_per_px,
        "seq_hz": float(seq_hz),
        "is_paused": bool(is_paused),
        "save_data": bool(save_data),
        "write_ui_video": bool(write_ui_video),
        "intercepted_count": int(intercepted_count),
        "count_flash_markers": list(count_flash_markers or []),
        "steady_state_cartridge": str(steady_state_cartridge or "-"),
        "steady_state_status": str(steady_state_status or ""),
        "generation_state": dict(generation_state or {}),
    }
