import time
from typing import Any, Dict, Mapping, Optional, Tuple, cast

import cv2
import numpy as np

from runtime_module.workflow_state import WorkflowState

from vision_module.rendering import render_vision_overlay


def render_vision_result_for_display(
    source_frame: np.ndarray,
    result: Any,
    *,
    guides_confirmed: bool = False,
) -> np.ndarray:
    """
    Prepare a vision frame for UI composition without mutating input frames.

    Official UI rendering always starts from the unmodified source frame and
    overlays only structured presentation data. `annotated_frame` remains
    available on VisionResult for non-UI compatibility callers.
    """
    return render_vision_overlay(source_frame, result, copy=True, guides_confirmed=guides_confirmed)


class DisplayComposer:
    """
    Compose final UI display for Chat Droplet / Dataset Builder.

    Responsibilities:
        - Build a fixed-size display canvas.
        - Draw an independent dashboard panel on the left.
        - Place the camera / vision frame on the right.

    This class does NOT:
        - Control pumps.
        - Run vision algorithms.
        - Decide steady/non-steady state.
        - Write datasets.
        - Handle keyboard input.
    """

    STATE_MANUAL_BALANCE = WorkflowState.MANUAL_BALANCE
    STATE_CONFIRM_BALANCE = WorkflowState.CONFIRM_BALANCE
    STATE_PRE_CALIBRATION = WorkflowState.PRE_CALIBRATION
    STATE_CALIBRATING = WorkflowState.CALIBRATING
    STATE_CONFIRM_CALIBRATION = WorkflowState.CONFIRM_CALIBRATION
    STATE_MANUAL_CAPTURE_READY = WorkflowState.MANUAL_CAPTURE_READY
    STATE_WAIT_HARDWARE = WorkflowState.WAIT_HARDWARE
    STATE_WAIT_MICRO_STEADY = WorkflowState.WAIT_MICRO_STEADY
    STATE_RECORDING_STEADY = WorkflowState.RECORDING_STEADY
    STATE_MANUAL_RECORDING = WorkflowState.MANUAL_RECORDING
    STATE_PROMPT_NEXT = WorkflowState.PROMPT_NEXT
    STATE_AUTO_SEQUENCE_PREVIEW = WorkflowState.AUTO_SEQUENCE_PREVIEW
    STATE_AUTO_RECOVERY_REQUIRED = WorkflowState.AUTO_RECOVERY_REQUIRED
    STATE_STARTUP_BASIS_HOLD = WorkflowState.STARTUP_BASIS_HOLD
    STATE_OPERATOR_FINALIZING = WorkflowState.OPERATOR_FINALIZING
    STATE_CAMERA_ERROR = WorkflowState.CAMERA_ERROR
    STATE_PUMP_ERROR = WorkflowState.PUMP_ERROR

    def __init__(self, canvas_width: int = 1500, canvas_height: int = 900, panel_width: int = 380):
        self.canvas_width = int(canvas_width)
        self.canvas_height = int(canvas_height)
        self.panel_width = int(panel_width)

        if self.panel_width >= self.canvas_width:
            raise ValueError("panel_width must be smaller than canvas_width.")

        self.frame_area_width = self.canvas_width - self.panel_width
        self.frame_area_height = self.canvas_height

        self.font = cv2.FONT_HERSHEY_SIMPLEX

        self.color_bg = (20, 20, 20)
        self.color_panel = (36, 36, 36)
        self.color_header = (52, 52, 52)
        self.color_frame_bg = (8, 8, 8)
        self.color_text = (235, 235, 235)
        self.color_muted = (165, 165, 165)
        self.color_line = (85, 85, 85)
        self.color_good = (80, 220, 120)
        self.color_warn = (60, 210, 255)
        self.color_bad = (70, 70, 255)
        self.color_oil = (0, 165, 255)
        self.color_water = (255, 255, 0)
        self.color_text_outline_dark = (12, 12, 12)
        self.color_text_outline_light = (245, 245, 245)

        self._last_compose_time = time.perf_counter()
        self._compose_fps = 0.0

        # Mouse-draggable CV tuning slider.
        self._active_tuning_slider = None
        self._rendered_tuning_controls = []
        self._rendered_action_controls = []
        self.live_status_band_height = 128

    def get_output_size(self) -> Tuple[int, int]:
        """
        Return OpenCV VideoWriter-compatible frame size: (width, height).
        """
        return self.canvas_width, self.canvas_height

    def compose(self, frame: Optional[np.ndarray], ui_context: Optional[Mapping[str, Any]] = None, pump_is_offline: bool = False) -> np.ndarray:
        context = {} if ui_context is None else cast(Dict[str, Any], ui_context)

        self._update_compose_fps()

        canvas = np.zeros((self.canvas_height, self.canvas_width, 3), dtype=np.uint8)
        canvas[:, :] = self.color_bg

        panel = canvas[:, 0:self.panel_width]
        panel[:, :] = self.color_panel

        frame_area = canvas[:, self.panel_width:self.canvas_width]
        frame_area[:, :] = self.color_frame_bg

        self._rendered_action_controls = []
        self._draw_panel(panel, context, pump_is_offline)
        self._draw_frame_area(
            canvas,
            frame,
            context,
            reserved_bottom=self.live_status_band_height,
        )
        self._draw_runtime_status_panel(canvas, context)
        self._draw_ep_runtime_notice(canvas, context)

        if pump_is_offline:
            self._draw_offline_banner(canvas)

        return canvas


    def compose_offline(self, frame: Optional[np.ndarray], ui_context: Optional[Mapping[str, Any]] = None) -> np.ndarray:
        """
        Compose display canvas for offline video processing / replay.

        Offline mode is intentionally separated from live mode because it has
        different UI concepts: video progress, calibration progress, pause,
        finished state, and clean-buffer statistics.
        """
        context = {} if ui_context is None else cast(Dict[str, Any], ui_context)

        self._update_compose_fps()

        canvas = np.zeros((self.canvas_height, self.canvas_width, 3), dtype=np.uint8)
        canvas[:, :] = self.color_bg

        panel = canvas[:, 0:self.panel_width]
        panel[:, :] = self.color_panel

        frame_area = canvas[:, self.panel_width:self.canvas_width]
        frame_area[:, :] = self.color_frame_bg

        self._draw_offline_panel(panel, context)
        self._draw_frame_area(canvas, frame, context)

        if self._get(context, "is_paused", False):
            self._draw_center_banner(canvas, "PAUSED", self.color_bad)

        if self._get(context, "is_finished", False):
            self._draw_center_banner(canvas, "FINISHED", self.color_good)

        return canvas

    def _draw_offline_panel(self, panel: np.ndarray, ctx: Dict[str, Any]) -> None:
        h, w = panel.shape[:2]

        cv2.rectangle(panel, (0, 0), (w, 74), self.color_header, -1)
        self._put_text(panel, "Chat Droplet", 22, 32, scale=0.78, color=self.color_text, thickness=2)
        self._put_text(panel, "Offline Dataset Builder", 22, 58, scale=0.48, color=self.color_muted, thickness=1)

        y = 102
        y = self._draw_section_title(panel, "OFFLINE STATE", y)
        y = self._draw_offline_state_block(panel, ctx, y)

        y += 10
        y = self._draw_section_title(panel, "VIDEO", y)
        frame_current = self._get(ctx, "frame_current", 0)
        frame_total = self._get(ctx, "frame_total", 0)
        y = self._draw_key_value(panel, "Progress", f"{frame_current} / {frame_total}", y)
        y = self._draw_key_value(panel, "Percent", self._fmt_percent(frame_current, frame_total), y)
        y = self._draw_key_value(panel, "Video time", self._fmt_seconds(self._get(ctx, "video_time", None)), y)
        y = self._draw_key_value(panel, "Video FPS", self._fmt_number(self._get(ctx, "video_fps", None), 2), y)

        y += 10
        y = self._draw_section_title(panel, "EXPERIMENT META", y)
        channel_context = self._get(ctx, 'channel_pressure_context', {})
        if channel_context:
            definitions = channel_context.get('pressure_channel_configuration', {}).get('channels', [])
            labels = {row['channel_id']: row.get('display_name', row['channel_id']) for row in definitions}
            for name, target in channel_context.get('pressure_targets_mbar', {}).items():
                y = self._draw_key_value(panel, str(labels.get(name, name)), self._fmt_pressure(target), y)
        else:
            y = self._draw_key_value(panel, "Oil pressure", self._fmt_pressure(self._get(ctx, "p_oil", None)), y, value_color=self.color_oil)
            y = self._draw_key_value(panel, "Water pressure", self._fmt_pressure(self._get(ctx, "p_water", None)), y, value_color=self.color_water)
        y = self._draw_key_value(panel, "Channel width", self._fmt_um(self._get(ctx, "real_width", None)), y)
        y = self._draw_key_value(panel, "Junction", self._get(ctx, "junction_pos", "-"), y)

        y += 10
        y = self._draw_section_title(panel, "DROPLET", y)
        y = self._draw_key_value(panel, "Detector", "STEADY" if self._get(ctx, "is_steady", False) else "ANALYZING", y, value_color=self.color_good if self._get(ctx, "is_steady", False) else self.color_bad)
        y = self._draw_key_value(panel, "Steady core", self._get(ctx, "steady_state_cartridge", "-"), y)
        generation_state = self._get(ctx, "generation_state", {})
        if isinstance(generation_state, Mapping) and generation_state:
            state_value = generation_state.get("active_state_id") or generation_state.get("selected_state_id") or "PENDING"
            recipe_value = generation_state.get("active_recipe_id") or "-"
            y = self._draw_key_value(panel, "Flow state", state_value, y)
            y = self._draw_key_value(panel, "Vision recipe", recipe_value, y)
        counting_available = bool(self._get(ctx, "vision_counting_available", True))
        regime_available = bool(self._get(ctx, "vision_regime_available", True))
        offline_total_text = self._get(
            ctx,
            "metrics_total",
            0 if counting_available else "UNAVAILABLE",
        )
        offline_regime_text = self._get(
            ctx,
            "current_tag",
            "NONE" if regime_available else "UNAVAILABLE",
        )
        y = self._draw_key_value(
            panel,
            "Valid drops",
            offline_total_text,
            y,
            value_color=self.color_text if counting_available else self.color_muted,
        )
        y = self._draw_key_value(
            panel,
            "Regime",
            offline_regime_text,
            y,
            value_color=self._tag_color(offline_regime_text) if regime_available else self.color_muted,
        )
        metrics_unit = self._get(ctx, "metrics_unit", "um")
        y = self._draw_key_value(panel, "Mean dia", self._fmt_measurement(self._get(ctx, "metrics_mean", None), metrics_unit), y)
        y = self._draw_key_value(panel, "STD dia", self._fmt_measurement(self._get(ctx, "metrics_std", None), metrics_unit), y)
        y = self._draw_key_value(panel, "Unit", metrics_unit, y)
        y = self._draw_key_value(panel, "Scale", self._fmt_scale(self._get(ctx, "scale_um_per_px", None)), y)
        y = self._draw_key_value(panel, "Seq rate", self._fmt_hz(self._get(ctx, "seq_hz", None)), y)
        if int(self._get(ctx, "intercepted_count", 0)) > 0:
            y = self._draw_key_value(panel, "Filtered", self._get(ctx, "intercepted_count", 0), y, value_color=self.color_warn)

        y += 10
        y = self._draw_section_title(panel, "OUTPUT", y)
        y = self._draw_key_value(panel, "Save data", self._on_off(self._get(ctx, "save_data", True)), y)
        requested = bool(self._get(ctx, "write_ui_video", False))
        y = self._draw_key_value(panel, "UI video", "Requested" if requested else "OFF", y,
                                 value_color=self.color_text if requested else self.color_muted)
        y = self._draw_key_value(panel, "UI FPS", self._fmt_number(self._compose_fps, 1), y)

        self._draw_offline_footer(panel)

    def _draw_offline_state_block(self, panel: np.ndarray, ctx: Dict[str, Any], y: int) -> int:
        if self._get(ctx, "is_calibrating", False):
            title = "STEP 1: AUTO CALIBRATING"
            lines = [f"Extracting frames: {self._get(ctx, 'calib_progress', 0)} / 30"]
            color = self.color_oil
        elif self._get(ctx, "is_finished", False):
            title = "STEP 3: FINISHED"
            lines = ["Video ended.", "Check Queue for saved outputs."]
            color = self.color_good
        else:
            title = "STEP 2: DATASET BUILDING"
            lines = ["Analyzing video and writing clean buffer."]
            if self._get(ctx, "is_steady", False):
                lines.append("Detector: steady state achieved.")
            else:
                lines.append("Detector: analyzing stability.")
            color = self.color_warn

        self._put_text(panel, title, 22, y, scale=0.54, color=color, thickness=2)
        y += 26
        for line in lines:
            y = self._draw_wrapped_text(panel, line, 22, y, max_width=panel.shape[1] - 44, line_height=21, color=self.color_text)
        return y

    def _draw_offline_footer(self, panel: np.ndarray) -> None:
        h, w = panel.shape[:2]
        cv2.line(panel, (0, h - 104), (w, h - 104), self.color_line, 1)
        self._put_text(panel, "OFFLINE KEYS", 22, h - 78, scale=0.45, color=self.color_warn, thickness=1)
        self._put_text(panel, "Q: quit", 22, h - 52, scale=0.43, color=self.color_muted, thickness=1)
        self._put_text(panel, "SPACE: pause / resume", 22, h - 30, scale=0.43, color=self.color_muted, thickness=1)

    def _draw_center_banner(self, canvas: np.ndarray, text: str, color: Tuple[int, int, int]) -> None:
        x0 = self.panel_width
        area_w = self.frame_area_width
        area_h = self.frame_area_height
        center_x = x0 + area_w // 2
        center_y = area_h // 2

        box_w = 420
        box_h = 92
        x1 = center_x - box_w // 2
        y1 = center_y - box_h // 2
        x2 = center_x + box_w // 2
        y2 = center_y + box_h // 2

        overlay = canvas.copy()
        cv2.rectangle(overlay, (x1, y1), (x2, y2), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.70, canvas, 0.30, 0, canvas)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

        text_size = cv2.getTextSize(text, self.font, 1.15, 3)[0]
        tx = center_x - text_size[0] // 2
        ty = center_y + text_size[1] // 2
        self._put_text(canvas, text, tx, ty, scale=1.15, color=color, thickness=3)

    def _update_compose_fps(self) -> None:
        now = time.perf_counter()
        dt = now - self._last_compose_time
        self._last_compose_time = now

        if dt <= 1e-6:
            return

        instant_fps = 1.0 / dt
        if self._compose_fps <= 0:
            self._compose_fps = instant_fps
        else:
            self._compose_fps = 0.90 * self._compose_fps + 0.10 * instant_fps

    def _draw_panel(self, panel: np.ndarray, ctx: Dict[str, Any], pump_is_offline: bool) -> None:
        h, w = panel.shape[:2]
        state = int(self._get(ctx, "state", -1))
        tuning_controls = self._resolve_tuning_controls(ctx)
        footer_layout = self._footer_layout(h, len(tuning_controls))
        footer_top = footer_layout["footer_top"]

        cv2.rectangle(panel, (0, 0), (w, 74), self.color_header, -1)
        self._put_text(panel, "Chat Droplet", 22, 32, scale=0.78, color=self.color_text, thickness=2)
        self._put_text(panel, "Dataset Builder UI", 22, 58, scale=0.48, color=self.color_muted, thickness=1)

        self._draw_recording_badge(panel, ctx)

        y = 102
        y = self._draw_section_title(panel, "STATE", y)
        y = self._draw_state_block(panel, state, ctx, y)

        y += 8
        y = self._draw_section_title(panel, "PRESSURE", y)
        y = self._draw_key_value(panel, "Oil target", self._fmt_pressure(self._get(ctx, "target_o", None)), y, value_color=self.color_oil)
        y = self._draw_key_value(panel, "Oil real", self._fmt_pressure(self._get(ctx, "real_o", None)), y, value_color=self.color_oil)
        y = self._draw_key_value(panel, "Water target", self._fmt_pressure(self._get(ctx, "target_w", None)), y, value_color=self.color_water)
        y = self._draw_key_value(panel, "Water real", self._fmt_pressure(self._get(ctx, "real_w", None)), y, value_color=self.color_water)

        if self._get(ctx, "is_pulsing_oil", False):
            y = self._draw_alert_line(panel, "OIL PULSING (+100)", y, self.color_oil)
        if self._get(ctx, "is_pulsing_water", False):
            y = self._draw_alert_line(panel, "WATER PULSING (+100)", y, self.color_water)

        y += 8
        y = self._draw_section_title(panel, "DROPLET", y)
        counting_available = bool(self._get(ctx, "vision_counting_available", True))
        regime_available = bool(self._get(ctx, "vision_regime_available", True))
        counting_active = state in [
            self.STATE_WAIT_HARDWARE,
            self.STATE_WAIT_MICRO_STEADY,
            self.STATE_RECORDING_STEADY,
            self.STATE_MANUAL_RECORDING,
        ]
        total_drops_text = (
            self._get(ctx, "metrics_total", "-")
            if counting_available and counting_active
            else ("IDLE" if counting_available else "UNAVAILABLE")
        )
        regime_text = self._get(
            ctx,
            "current_tag",
            "NONE" if regime_available else "UNAVAILABLE",
        )
        y = self._draw_key_value(
            panel,
            "Total drops",
            total_drops_text,
            y,
            value_color=self.color_text if counting_available and counting_active else self.color_muted,
        )
        y = self._draw_key_value(
            panel,
            "Regime",
            regime_text,
            y,
            value_color=self._tag_color(regime_text) if regime_available else self.color_muted,
        )
        metrics_unit = self._get(ctx, "metrics_unit", "um")
        y = self._draw_key_value(panel, "Mean dia", self._fmt_measurement(self._get(ctx, "metrics_mean", None), metrics_unit), y)
        y = self._draw_key_value(panel, "STD dia", self._fmt_measurement(self._get(ctx, "metrics_std", None), metrics_unit), y)
        y = self._draw_key_value(panel, "Unit", metrics_unit, y)
        y = self._draw_key_value(panel, "Scale", self._fmt_scale(self._get(ctx, "scale_um_per_px", None)), y)
        y = self._draw_key_value(panel, "Rate", self._fmt_hz(self._get(ctx, "metrics_hz", None)), y)

        y += 8
        y = self._draw_section_title(panel, "SYSTEM", y)
        pump_mode = "OFFLINE" if pump_is_offline else self._pump_mode_label(state)
        y = self._draw_key_value(panel, "Pump", pump_mode, y, value_color=self.color_bad if pump_is_offline else self.color_good)
        y = self._draw_key_value(panel, "Mode", self._get(ctx, "intake_mode", "MANUAL"), y)
        y = self._draw_key_value(
            panel,
            "Auto mod",
            self._get(ctx, "automation_status", "UNAVAILABLE"),
            y,
            value_color=self.color_warn if self._get(ctx, "automation_status", "UNAVAILABLE") == "READY" else self.color_muted,
        )
        y = self._draw_key_value(panel, "Steady", self._get(ctx, "steady_state_cartridge", "-"), y)
        y = self._draw_key_value(
            panel,
            "Main consumed FPS",
            self._fmt_number(self._get(ctx, "fps", None), 1),
            y,
        )
        y = self._draw_key_value(panel, "UI FPS", self._fmt_number(self._compose_fps, 1), y)
        y = self._draw_key_value(panel, "Camera", self._get(ctx, "camera_source", "-"), y)
        y = self._draw_key_value(panel, "Acq FPS", self._fmt_number(self._get(ctx, "camera_fps", None), 1), y)

        y += 8
        y = self._draw_section_title(panel, "RECORDING", y)

        is_ui_recording = bool(self._get(ctx, "ui_recording", False))
        is_raw_recording = bool(self._get(ctx, "raw_recording", False))
        is_video_recording = bool(
            self._get(ctx, "video_recording", self._get(ctx, "is_recording", False))
        )
        is_buffer_recording = bool(self._get(ctx, "buffer_recording", False))

        recording_section_room = footer_top - y
        if recording_section_room >= 72:
            y = self._draw_key_value(
                panel,
                "UI video",
                self._on_off(is_ui_recording or is_video_recording),
                y,
                value_color=self.color_bad if (is_ui_recording or is_video_recording) else self.color_text,
            )
            y = self._draw_key_value(
                panel,
                "RAW live",
                self._on_off(is_raw_recording),
                y,
                value_color=self.color_bad if is_raw_recording else self.color_text,
            )
            y = self._draw_key_value(
                panel,
                "Buffer",
                self._on_off(is_buffer_recording),
                y,
                value_color=self.color_bad if is_buffer_recording else self.color_text,
            )
        else:
            recording_summary = (
                f"UI {self._on_off(is_ui_recording or is_video_recording)} | "
                f"RAW {self._on_off(is_raw_recording)} | "
                f"BUF {self._on_off(is_buffer_recording)}"
            )
            self._draw_wrapped_text(
                panel,
                recording_summary,
                22,
                y,
                max_width=panel.shape[1] - 44,
                line_height=18,
                color=self.color_text,
                scale=0.40,
            )
        
        self._draw_footer(panel, ctx, tuning_controls=tuning_controls, layout=footer_layout)

    def _draw_recording_badge(self, panel: np.ndarray, ctx: Dict[str, Any]) -> None:
        """
        Draw a red REC badge in the panel header.

        This function only reads ui_context flags.
        It does not control recording.
        """
        h, w = panel.shape[:2]

        is_video_recording = bool(
            self._get(ctx, "video_recording", self._get(ctx, "is_recording", False))
        )
        is_ui_recording = bool(self._get(ctx, "ui_recording", False))
        is_raw_recording = bool(self._get(ctx, "raw_recording", False))
        is_buffer_recording = bool(self._get(ctx, "buffer_recording", False))

        if not (is_video_recording or is_ui_recording or is_raw_recording or is_buffer_recording):
            return

        cv2.circle(panel, (w - 42, 32), 8, self.color_bad, -1)
        self._put_text(panel, "REC", w - 92, 38, scale=0.58, color=self.color_bad, thickness=2)

        tags = []

        if is_ui_recording:
            tags.append("UI")

        if is_raw_recording:
            tags.append("RAW")

        if is_buffer_recording:
            tags.append("BUFFER")

        if not tags and is_video_recording:
            tags.append("VIDEO")

        tag_text = "+".join(tags)
        self._put_text(panel, tag_text, w - 118, 62, scale=0.40, color=self.color_warn, thickness=1)

    def _draw_state_block(self, panel: np.ndarray, state: int, ctx: Dict[str, Any], y: int) -> int:
        title, lines, color = self._state_text(state, ctx)

        self._put_text(panel, title, 22, y, scale=0.54, color=color, thickness=2)
        y += 26

        for line in lines:
            y = self._draw_wrapped_text(panel, line, 22, y, max_width=panel.shape[1] - 44, line_height=21, color=self.color_text)

        status_message = str(self._get(ctx, "status_message", "")).strip()
        if status_message:
            y += 2
            y = self._draw_wrapped_text(
                panel,
                f"Notice: {status_message}",
                22,
                y,
                max_width=panel.shape[1] - 44,
                line_height=20,
                color=self.color_warn,
                scale=0.40,
            )

        return y

    def _state_text(self, state: int, ctx: Dict[str, Any]) -> Tuple[str, list, Tuple[int, int, int]]:
        if state == self.STATE_MANUAL_BALANCE:
            return (
                "Step 1: MANUAL BALANCE",
                [
                    "Adjust pressure to hydrodynamic balance point.",
                    "Oil: o/l +/-10, O/L +/-5",
                    "Water: w/s +/-10, W/S +/-5",
                    "ENTER: next | A: auto | Z: no drop | R: record",
                ],
                self.color_warn,
            )

        if state == self.STATE_CONFIRM_BALANCE:
            return (
                "Step 2: CONFIRM BALANCE",
                ["Are fluids balanced at junction?", "ENTER: yes | C: go back"],
                self.color_good,
            )

        if state == self.STATE_PRE_CALIBRATION:
            calibration_available = bool(self._get(ctx, "calibration_available", False))
            return (
                "Step 3: PRE-CALIBRATION",
                [
                    (
                        "Existing calibration is available."
                        if calibration_available
                        else "Focus microscope clearly on channel walls."
                    ),
                    (
                        "ENTER: keep calibration | SPACE: recalibrate | C: back"
                        if calibration_available
                        else "SPACE: start calibration | C: go back"
                    ),
                ],
                self.color_warn,
            )

        if state == self.STATE_CALIBRATING:
            return (
                "CALIBRATING",
                [f"Progress: {self._get(ctx, 'calib_progress', 0)} / 30"],
                self.color_oil,
            )

        if state == self.STATE_CONFIRM_CALIBRATION:
            return (
                "Step 4: CONFIRM CALIBRATION",
                [
                    "Are green lines tracking the walls?",
                    "ENTER: manual steady capture | A: pressure sequence",
                    "SPACE: keep calibration only | C: redo calibration",
                ],
                self.color_good,
            )

        if state == self.STATE_MANUAL_CAPTURE_READY:
            return (
                "Step 5: MANUAL ADJUST / CAPTURE READY",
                [
                    "Calibration kept. Adjust pressure or start capture.",
                    "ENTER: start steady capture | A: pressure sequence",
                    "X: emergency stop | G: discard bad point",
                    "Oil/Water keys: adjust | C: recalibrate | Z: no drop",
                ],
                self.color_good,
            )

        if state == self.STATE_AUTO_SEQUENCE_PREVIEW:
            sequence_status = self._get(ctx, "pressure_sequence", {})
            current_step = sequence_status.get("current_step") if isinstance(sequence_status, dict) else None
            if isinstance(current_step, dict):
                target = (
                    f"Current: {current_step.get('step_id', '-')} "
                    f"O/W {float(current_step.get('target_oil_mbar', 0.0)):.0f}/"
                    f"{float(current_step.get('target_water_mbar', 0.0)):.0f} mbar"
                )
            else:
                target = "No usable pressure step."
            return (
                "AUTO: CONFIRM SEQUENCE",
                [target, "ENTER: start current sequence | C/ESC: cancel"],
                self.color_warn,
            )

        if state == self.STATE_AUTO_RECOVERY_REQUIRED:
            return (
                "AUTO: RECOVERY REQUIRED",
                ["A required sequence operation failed.", "Data/files are retained; inspect the terminal before recovery."],
                self.color_bad,
            )

        if state == self.STATE_STARTUP_BASIS_HOLD:
            sequence_status = self._get(ctx, "pressure_sequence", {})
            basis_ready = bool(
                isinstance(sequence_status, dict)
                and sequence_status.get("basis_pressure_ready")
            )
            return (
                "STARTUP: BASIS HOLD",
                (
                    [
                        "Runtime basis passed the global pressure-ready gate.",
                        "ENTER: confirm and continue the next pressure point.",
                    ]
                    if basis_ready
                    else [
                        "Returning to the confirmed runtime basis.",
                        "Waiting for the global pressure-ready gate; ENTER is locked.",
                    ]
                ),
                self.color_warn,
            )

        if state == self.STATE_OPERATOR_FINALIZING:
            return (
                "STARTUP: KEEPING PARTIAL POINT",
                ["Returning to basis and retaining the recorded data.", "Complete the reason tag dialog; this action does not discard data."],
                self.color_bad,
            )

        if state == self.STATE_WAIT_HARDWARE:
            mode = str(self._get(ctx, "intake_mode", "AUTO") or "AUTO").upper()
            return (
                f"{mode}: HARDWARE BUFFERING",
                [
                    "Recording pressure transition; waiting for hardware.",
                    self._generation_state_status_line(ctx),
                    "X: emergency stop | G: discard bad point",
                ],
                self.color_oil,
            )

        if state == self.STATE_WAIT_MICRO_STEADY:
            mode = str(self._get(ctx, "intake_mode", "AUTO") or "AUTO").upper()
            sequence = self._coerce_dict(self._get(ctx, "pressure_sequence", {}))
            policy = str(sequence.get("condition_completion_policy") or "steady_state")
            if policy == "fixed_duration":
                timer = self._coerce_dict(sequence.get("condition_timer"))
                return (
                    f"{mode}: FIXED-TIME CONDITION",
                    [
                        f"Condition time: {self._fmt_number(timer.get('elapsed_sec'), 0)} / "
                        f"{self._fmt_number(timer.get('duration_sec'), 0)} s",
                        "Completion is time-based; no steady-state claim.",
                        "X: emergency stop | G: discard bad point",
                    ],
                    self.color_warn,
                )
            if policy == "operator":
                return (
                    f"{mode}: OPERATOR-COMPLETED CONDITION",
                    [
                        "Observation is active; completion requires operator F.",
                        "F: finish without steady claim | X: emergency | G: discard",
                    ],
                    self.color_warn,
                )
            return (
                f"{mode}: WAITING DROPLET STEADY",
                [
                    "Analyzing droplet stability.",
                    self._generation_state_status_line(ctx),
                    "F: force final-150 | X: emergency | G: discard",
                ],
                self.color_warn,
            )

        if state == self.STATE_RECORDING_STEADY:
            mode = str(self._get(ctx, "intake_mode", "AUTO") or "AUTO").upper()
            return (
                f"{mode}: RECORDING FINAL",
                [
                    f"Final progress: {self._get(ctx, 'drops_count', 0)} / {self._get(ctx, 'target_count', '-')}",
                    self._generation_state_status_line(ctx),
                    "X: emergency stop | G: discard bad point",
                ],
                self.color_bad,
            )

        if state == self.STATE_MANUAL_RECORDING:
            return (
                "MANUAL: RECORDING",
                [f"Valid droplets: {self._get(ctx, 'drops_count', 0)} / {self._get(ctx, 'target_count', '-')}"],
                self.color_bad,
            )

        if state == self.STATE_PROMPT_NEXT:
            mode = str(self._get(ctx, "intake_mode", "MANUAL") or "MANUAL").upper()
            if mode == "AUTO":
                return (
                    "POINT COMPLETED / MARKED",
                    [
                        "Calibration kept.",
                        "ENTER: continue next sequence point",
                        "M: exit AUTO to manual adjust | T: terminate AUTO",
                    ],
                    self.color_good,
                )
            return (
                "POINT COMPLETED / MARKED",
                ["Calibration kept.", "ENTER: ready current pressure", "T: next pressure | A: auto | M: rebalance"],
                self.color_good,
            )

        if state == self.STATE_PUMP_ERROR:
            return (
                "PUMP CONNECTION LOST",
                ["Trying auto-reconnection via COMPONENT.", "Stop recording and protect current sequence."],
                self.color_bad,
            )

        if state == self.STATE_CAMERA_ERROR:
            return (
                "CAMERA FRAME STALE",
                [
                    "Recording stopped; pressure target is held.",
                    "Restore camera frames, then press ENTER to acknowledge.",
                ],
                self.color_bad,
            )

        return ("UNKNOWN STATE", [f"state = {state}"], self.color_muted)

    def _generation_state_status_line(self, ctx):
        status = self._get(ctx, "generation_state", {})
        if not isinstance(status, dict) or status.get("phase") in {None, "unavailable", "idle"}:
            return "State recipe: legacy compatibility path"
        state_id = status.get("active_state_id") or status.get("selected_state_id") or "SELECT REQUIRED"
        recipe_id = status.get("active_recipe_id") or "NO ACTIVE RECIPE"
        phase = str(status.get("phase") or "-").upper()
        remaining = status.get("timed_remaining_sec")
        timer = "" if remaining is None else f" | {float(remaining):.0f}s"
        acceptance = "" if status.get("data_accepted") else " | DATA NOT ACCEPTED"
        return f"State: {state_id} | Recipe: {recipe_id} | {phase}{timer}{acceptance}"

    def _draw_frame_area(
        self,
        canvas: np.ndarray,
        frame: Optional[np.ndarray],
        ctx: Optional[Dict[str, Any]] = None,
        *,
        reserved_bottom: int = 0,
    ) -> None:
        x0 = self.panel_width
        y0 = 0
        area_w = self.frame_area_width
        reserved = max(0, min(int(reserved_bottom), self.frame_area_height - 80))
        area_h = self.frame_area_height - reserved

        if frame is None:
            self._put_text(canvas, "NO FRAME", x0 + 40, 60, scale=0.75, color=self.color_bad, thickness=2)
            return

        frame_bgr = self._ensure_bgr(frame)
        resized, scale = self._resize_keep_aspect(frame_bgr, area_w, area_h)

        rh, rw = resized.shape[:2]
        px = x0 + (area_w - rw) // 2
        py = y0 + (area_h - rh) // 2

        canvas[py:py + rh, px:px + rw] = resized
        self.draw_count_flash_markers(canvas, ctx, px=px, py=py, scale=scale)

        cv2.rectangle(canvas, (x0, 0), (self.canvas_width - 1, area_h - 1), self.color_line, 1)
        info_text = f"display scale: {scale:.3f} | source: {frame_bgr.shape[1]}x{frame_bgr.shape[0]}"
        self._put_text(canvas, info_text, x0 + 16, area_h - 16, scale=0.45, color=self.color_muted, thickness=1)

    @staticmethod
    def draw_count_flash_markers(
        canvas: np.ndarray,
        ctx: Optional[Dict[str, Any]],
        *,
        px: int,
        py: int,
        scale: float,
    ) -> None:
        if not isinstance(ctx, dict):
            return
        markers = ctx.get("count_flash_markers", [])
        if not isinstance(markers, list):
            return

        for marker in markers:
            if not isinstance(marker, dict):
                continue
            center_x = marker.get("center_x")
            center_y = marker.get("center_y")
            if center_x is None or center_y is None:
                continue
            try:
                draw_x = int(round(px + float(center_x) * float(scale)))
                draw_y = int(round(py + float(center_y) * float(scale)))
            except (TypeError, ValueError, OverflowError):
                continue

            radius = marker.get("radius", 10)
            thickness = marker.get("thickness", 1)
            try:
                scaled_radius = max(3, int(round(float(radius) * float(scale))))
            except (TypeError, ValueError, OverflowError):
                scaled_radius = 8
            try:
                draw_thickness = max(1, int(thickness))
            except (TypeError, ValueError, OverflowError):
                draw_thickness = 1

            cv2.circle(
                canvas,
                (draw_x, draw_y),
                scaled_radius,
                (255, 255, 255),
                draw_thickness,
                cv2.LINE_AA,
            )

    def _draw_runtime_status_panel(self, canvas: np.ndarray, ctx: Dict[str, Any]) -> None:
        runtime_status = self._get(ctx, "runtime_status", {})
        sequence_status = self._get(ctx, "pressure_sequence", {})
        if not isinstance(runtime_status, dict):
            runtime_status = {}
        if not isinstance(sequence_status, dict):
            sequence_status = {}
        if not runtime_status and not sequence_status:
            return

        acquisition = self._runtime_group(runtime_status, "acquisition")
        vision = self._runtime_group(runtime_status, "vision")
        recording = self._runtime_group(runtime_status, "recording")

        x0 = self.panel_width
        x1 = self.canvas_width - 1
        y0 = self.canvas_height - self.live_status_band_height
        y1 = self.canvas_height - 1

        overlay = canvas.copy()
        cv2.rectangle(overlay, (x0, y0), (x1, y1), (12, 12, 12), -1)
        cv2.addWeighted(overlay, 0.84, canvas, 0.16, 0, canvas)
        cv2.rectangle(canvas, (x0, y0), (x1, y1), self.color_line, 1)

        text_x = x0 + 6
        y = y0 + 22
        self._put_text(canvas, "RUNTIME STATUS", text_x, y, scale=0.48, color=self.color_warn, thickness=1)
        y += 24

        acquisition_state = self._runtime_state_label(
            acquisition.get("running"),
            acquisition.get("paused"),
        )
        vision_state = self._runtime_state_label(vision.get("running"))
        col1 = text_x
        # Keep the runtime groups compact and left-biased so the independent
        # pressure-sequence block has enough horizontal breathing room.
        col2 = text_x + 280
        col3 = text_x + 540
        self._draw_runtime_line(canvas, col1, y, "Workers", f"ACQ {acquisition_state} | VIS {vision_state}")
        self._draw_runtime_line(
            canvas,
            col2,
            y,
            "FPS",
            f"ACQ {self._fmt_number(acquisition.get('fps'), 1)} | VIS {self._fmt_number(vision.get('fps'), 1)}",
        )
        self._draw_runtime_line(
            canvas,
            col3,
            y,
            "Buffer",
            self._fmt_runtime_ratio(acquisition.get("buffer_size"), acquisition.get("buffer_capacity")),
        )
        y += 28
        self._draw_runtime_line(
            canvas,
            col1,
            y,
            "Errors",
            (
                f"ACQ {self._fmt_runtime_count(acquisition.get('exceptions'))} | "
                f"VIS {self._fmt_runtime_count(vision.get('exceptions'))} | "
                f"REC {self._fmt_runtime_sum(recording, 'ui_errors', 'raw_errors', 'raw_worker_exceptions')}"
            ),
        )
        self._draw_runtime_line(
            canvas,
            col2,
            y,
            "Queues",
            (
                f"UI {self._fmt_runtime_count(recording.get('ui_queue'))} | "
                f"RAW {self._fmt_runtime_count(recording.get('raw_queue'))}"
            ),
        )
        self._draw_runtime_line(
            canvas,
            col3,
            y,
            "Dropped",
            (
                f"UI {self._fmt_runtime_count(recording.get('ui_dropped'))} | "
                f"RAW {self._fmt_runtime_count(recording.get('raw_dropped'))}"
            ),
        )
        notice = str(self._get(ctx, "status_message", "") or "").strip()
        self._draw_pressure_sequence_status(
            canvas, sequence_status, y0, y1, notice, ui_context=ctx
        )

    def _draw_runtime_line(self, img: np.ndarray, x: int, y: int, key: str, value: Any) -> int:
        self._put_text(img, key, x, y, scale=0.42, color=self.color_muted, thickness=1)
        self._put_text(img, value, x + 82, y, scale=0.42, color=self.color_text, thickness=1)
        return y + 24

    def _draw_ep_runtime_notice(self, canvas: np.ndarray, ctx: Dict[str, Any]) -> None:
        notice = self._get(ctx, "ep_runtime_notice", {})
        if not isinstance(notice, dict) or not bool(notice.get("visible")):
            return

        text = str(
            notice.get("text")
            or "Runtime check: 40 min elapsed. Check reservoir."
        )
        x1 = self.canvas_width - 22
        y0 = 18
        box_w = 430
        box_h = 62
        x0 = max(self.panel_width + 12, x1 - box_w)
        y1 = y0 + box_h
        bg = (0, 128, 255)  # orange in BGR; warning-only and non-blocking.

        cv2.rectangle(canvas, (x0, y0), (x1, y1), bg, -1)
        cv2.rectangle(canvas, (x0, y0), (x1, y1), (255, 255, 255), 1)
        self._put_text(canvas, text, x0 + 16, y0 + 28, scale=0.46, color=(255, 255, 255), thickness=1)
        self._put_text(canvas, "Click X to dismiss", x0 + 16, y0 + 50, scale=0.34, color=(255, 255, 255), thickness=1)

        close_size = 24
        close_x0 = x1 - close_size - 10
        close_y0 = y0 + 10
        close_x1 = x1 - 10
        close_y1 = y0 + 10 + close_size
        cv2.rectangle(canvas, (close_x0, close_y0), (close_x1, close_y1), (255, 255, 255), 1)
        self._put_text(canvas, "X", close_x0 + 7, close_y1 - 6, scale=0.45, color=(255, 255, 255), thickness=1)
        self._rendered_action_controls.append(
            {
                "type": "ep_notice_dismiss",
                "x0": close_x0,
                "y0": close_y0,
                "x1": close_x1,
                "y1": close_y1,
            }
        )

    def _draw_pressure_sequence_status(
        self,
        canvas: np.ndarray,
        sequence_status: Dict[str, Any],
        y0: int,
        y1: int,
        notice: str = "",
        ui_context: Dict[str, Any] | None = None,
    ) -> None:
        x = self.canvas_width - 370
        title_y = y0 + 22
        if sequence_status:
            entered = "AUTO ON" if sequence_status.get("entered") else "READY"
            phase = str(sequence_status.get("execution_phase") or "-").upper()
            queued = self._fmt_runtime_count(sequence_status.get("queued_steps"))
            total = self._fmt_runtime_count(sequence_status.get("total_steps"))
            excluded = self._fmt_runtime_count(sequence_status.get("excluded_steps"))
            current_step = self._coerce_dict(sequence_status.get("current_step"))
            next_step = self._coerce_dict(sequence_status.get("next_step"))
            shown_step = current_step or next_step
            step_id = (
                sequence_status.get("current_step_id")
                or shown_step.get("step_id")
                or "-"
            )
            compact_step_id = self._compact_step_id(step_id)
            mode = str(shown_step.get("mode") or "-").upper()
            target = self._fmt_pressure_pair(
                shown_step.get("target_oil_mbar"),
                shown_step.get("target_water_mbar"),
            )
            label = "cur" if current_step else "next"
            metadata = self._coerce_dict(shown_step.get("metadata"))
            action_hint = "ENTER apply" if (
                sequence_status.get("entered")
                and shown_step
                and metadata.get("pressure_applied") is not True
            ) else f"q {queued}/{total}"
            basis = self._fmt_pressure_pair(
                sequence_status.get("basis_oil_mbar"),
                sequence_status.get("basis_water_mbar"),
            )
            next_target = self._fmt_pressure_pair(
                next_step.get("target_oil_mbar"),
                next_step.get("target_water_mbar"),
            )
            next_id = self._compact_step_id(next_step.get("step_id") or "-")
            source_note = self._pressure_sequence_source_label(sequence_status)
            next_line = f"next {next_id} {next_target}"
            if source_note and not current_step:
                next_line = f"src {source_note}"
            self._put_text(canvas, "PRESSURE SEQ", x, title_y, scale=0.45, color=self.color_warn, thickness=1)
            if notice:
                self._put_text(
                    canvas,
                    self._clip_text(notice, 24),
                    x + 120,
                    title_y,
                    scale=0.30,
                    color=self.color_warn,
                    thickness=1,
                )
            self._put_text(canvas, f"{entered} | {phase} | q {queued}/{total} x{excluded}", x, title_y + 22, scale=0.34, color=self.color_text, thickness=1)
            self._put_text(canvas, f"basis {basis}", x + 178, title_y + 22, scale=0.31, color=self.color_muted, thickness=1)
            step_line = f"{label} {compact_step_id} {mode} {target}"
            if not current_step:
                step_line = next_line
            self._put_text(canvas, self._clip_text(step_line, 39), x, title_y + 42, scale=0.34, color=self.color_muted, thickness=1)
            final_line = next_line if current_step else f"{action_hint}"
            condition_timer = self._coerce_dict(
                sequence_status.get("condition_timer")
            )
            if condition_timer.get("state") in {"running", "paused", "completed"}:
                elapsed = self._fmt_number(condition_timer.get("elapsed_sec"), 0)
                duration = self._fmt_number(condition_timer.get("duration_sec"), 0)
                final_line = f"time {elapsed}/{duration}s | {next_line}"
            if source_note:
                final_line = f"{final_line} | {source_note}"
            self._put_text(canvas, self._clip_text(final_line, 39), x, title_y + 62, scale=0.34, color=self.color_muted, thickness=1)
        else:
            self._put_text(canvas, "PRESSURE SEQ", x, title_y, scale=0.45, color=self.color_warn, thickness=1)
            self._put_text(canvas, "A or click START to enter", x, title_y + 25, scale=0.38, color=self.color_muted, thickness=1)

        button_x0 = self.canvas_width - 130
        button_y0 = y1 - 34
        button_x1 = self.canvas_width - 18
        button_y1 = y1 - 9

        # The calibration action is rendered from presentation-only context;
        # the controller rechecks safety when the intent is received.
        calibration = self._coerce_dict(
            (ui_context or {}).get("calibration_workspace")
        )
        scale_value = calibration.get("active_um_per_pixel")
        calibration_x0 = button_x0 - 240
        calibration_x1 = button_x0 - 128
        calibration_color = (
            self.color_good
            if bool(calibration.get("action_available"))
            else self.color_line
        )
        cv2.rectangle(
            canvas,
            (calibration_x0, button_y0),
            (calibration_x1, button_y1),
            calibration_color,
            1,
        )
        if isinstance(scale_value, (int, float)):
            calibration_label = f"CALIB {float(scale_value):.3f}"
        else:
            calibration_label = "CALIB --"
        self._put_text(
            canvas,
            calibration_label,
            calibration_x0 + 8,
            button_y1 - 7,
            scale=0.30,
            color=calibration_color,
            thickness=1,
        )
        self._rendered_action_controls.append(
            {
                "type": "calibration_workspace_open",
                "x0": calibration_x0,
                "y0": button_y0,
                "x1": calibration_x1,
                "y1": button_y1,
            }
        )

        pressure_clock = self._coerce_dict(
            sequence_status.get("pressure_condition_clock")
        )
        clock_x1 = calibration_x0 - 8
        clock_x0 = clock_x1 - 170
        clock_color = (
            self.color_good
            if pressure_clock.get("pressure_ready")
            else self.color_warn
        )
        command_time = self._fmt_clock_seconds(
            pressure_clock.get("command_elapsed_sec")
        )
        ready_time = self._fmt_clock_seconds(
            pressure_clock.get("ready_elapsed_sec")
        )
        clock_label = f"COND C {command_time} | R {ready_time}"
        cv2.rectangle(
            canvas,
            (clock_x0, button_y0),
            (clock_x1, button_y1),
            clock_color,
            1,
        )
        self._put_text(
            canvas,
            clock_label,
            clock_x0 + 6,
            button_y1 - 7,
            scale=0.27,
            color=clock_color,
            thickness=1,
        )

        finalize_attention = bool(
            sequence_status.get("early_finalize_eligible")
            or sequence_status.get("early_finalize_pending")
            or sequence_status.get("early_finalize_recovery")
        )
        if finalize_attention:
            action_x0 = button_x0 - 120
            cover_armed = bool(sequence_status.get("early_finalize_cover_armed"))
            if sequence_status.get("early_finalize_recovery"):
                fill = (70, 45, 110)
                control_label = "OPEN CONTROL: RECOVERY"
            elif sequence_status.get("early_finalize_pending"):
                fill = (0, 110, 220)
                control_label = "OPEN CONTROL: TAG"
            elif cover_armed:
                fill = (20, 20, 180)
                control_label = "CONTROL ARMED"
            else:
                fill = (75, 75, 75)
                control_label = "OPEN RUN CONTROL"
            cv2.rectangle(canvas, (action_x0, button_y0), (button_x1, button_y1), fill, -1)
            cv2.rectangle(canvas, (action_x0, button_y0), (button_x1, button_y1), (255, 255, 255), 1)
            self._put_text(canvas, control_label, action_x0 + 18, button_y1 - 7, scale=0.31, color=(255, 255, 255), thickness=1)
            self._rendered_action_controls.append(
                {
                    "type": "generation_state_control_open",
                    "x0": action_x0,
                    "y0": button_y0,
                    "x1": button_x1,
                    "y1": button_y1,
                }
            )
            return

        # Keep the label-only selector inspectable while there is no active
        # data point.  The controller continues to disable selection/confirm
        # and supplies the truthful idle reason; this control only opens the
        # existing non-modal window.
        labels_x1 = clock_x0 - 8
        labels_x0 = max(8, labels_x1 - 112)
        cv2.rectangle(
            canvas,
            (labels_x0, button_y0),
            (labels_x1, button_y1),
            self.color_muted,
            1,
        )
        self._put_text(
            canvas,
            "LABELS",
            labels_x0 + 25,
            button_y1 - 7,
            scale=0.34,
            color=self.color_text,
            thickness=1,
        )
        self._rendered_action_controls.append(
            {
                "type": "generation_state_control_open",
                "x0": labels_x0,
                "y0": button_y0,
                "x1": labels_x1,
                "y1": button_y1,
            }
        )

        cv2.rectangle(canvas, (button_x0, button_y0), (button_x1, button_y1), self.color_warn, 1)
        button_label = "AUTO ON" if sequence_status.get("entered") else "START A"
        self._put_text(canvas, button_label, button_x0 + 10, button_y1 - 7, scale=0.36, color=self.color_warn, thickness=1)
        self._rendered_action_controls.append(
            {
                "type": "pressure_sequence_start",
                "x0": button_x0,
                "y0": button_y0,
                "x1": button_x1,
                "y1": button_y1,
            }
        )

        edit_x0 = button_x0 - 120
        edit_x1 = button_x0 - 8
        cv2.rectangle(canvas, (edit_x0, button_y0), (edit_x1, button_y1), self.color_muted, 1)
        self._put_text(canvas, "EDIT", edit_x0 + 33, button_y1 - 7, scale=0.36, color=self.color_text, thickness=1)
        self._rendered_action_controls.append(
            {
                "type": "pressure_sequence_edit",
                "x0": edit_x0,
                "y0": button_y0,
                "x1": edit_x1,
                "y1": button_y1,
            }
        )

    def _runtime_group(self, runtime_status: Dict[str, Any], key: str) -> Dict[str, Any]:
        value = runtime_status.get(key, {})
        return value if isinstance(value, dict) else {}

    def _coerce_dict(self, value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def _fmt_pressure_pair(self, oil: Any, water: Any) -> str:
        try:
            oil_text = f"{float(oil):.0f}"
            water_text = f"{float(water):.0f}"
        except (TypeError, ValueError, OverflowError):
            return "O/W -/-"
        return f"O/W {oil_text}/{water_text}"

    def _clip_text(self, text: Any, max_chars: int) -> str:
        value = str(text or "")
        limit = max(4, int(max_chars))
        if len(value) <= limit:
            return value
        return value[: limit - 3] + "..."

    def _compact_step_id(self, step_id: Any) -> str:
        value = str(step_id or "-")
        return value.replace("_runtime_", "_")

    def _pressure_sequence_source_label(self, sequence_status: Dict[str, Any]) -> str:
        open_status = str(sequence_status.get("template_open_status") or "").strip()
        if open_status.startswith("rejected"):
            return "tpl blocked"
        template_name = str(sequence_status.get("template_name") or "").strip()
        if template_name:
            return f"tpl {template_name}"
        source_path = str(sequence_status.get("source_template_path") or "").strip()
        if source_path:
            leaf = source_path.replace("\\", "/").split("/")[-1]
            return f"tpl {leaf}"
        source = str(sequence_status.get("plan_source") or "").strip()
        if source == "pressure_sequence_template":
            return "tpl loaded"
        return ""

    def _runtime_state_label(self, running: Any, paused: Any = False) -> str:
        if paused is True:
            return "PAUSED"
        if running is True:
            return "RUN"
        if running is False:
            return "STOP"
        return "-"

    def _fmt_runtime_count(self, value: Any) -> str:
        if isinstance(value, bool):
            return "-"
        try:
            return str(int(value))
        except (TypeError, ValueError, OverflowError):
            return "-"

    @staticmethod
    def _fmt_clock_seconds(value: Any) -> str:
        try:
            seconds = max(0, int(float(value)))
        except (TypeError, ValueError, OverflowError):
            return "--:--"
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def _fmt_runtime_ratio(self, current: Any, capacity: Any) -> str:
        return f"{self._fmt_runtime_count(current)} / {self._fmt_runtime_count(capacity)}"

    def _fmt_runtime_sum(self, values: Dict[str, Any], *keys: str) -> str:
        total = 0
        found = False
        for key in keys:
            value = values.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                total += int(value)
                found = True
            except (TypeError, ValueError, OverflowError):
                continue
        return str(total) if found else "-"

    def _draw_offline_banner(self, canvas: np.ndarray) -> None:
        x0 = self.panel_width
        cv2.rectangle(canvas, (x0, 0), (self.canvas_width, 86), self.color_bad, -1)
        self._put_text(canvas, "CRITICAL: PUMP DISCONNECTED!", x0 + 22, 38, scale=1.05, color=(255, 255, 255), thickness=3)
        self._put_text(canvas, "Restart pump, then press [T] for new auto point or [M] for manual mode.", x0 + 22, 70, scale=0.62, color=(255, 255, 255), thickness=2)

    def _ensure_bgr(self, frame: np.ndarray) -> np.ndarray:
        if frame.ndim == 2:
            return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        if frame.ndim == 3 and frame.shape[2] == 1:
            return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        if frame.ndim == 3 and frame.shape[2] == 3:
            return frame
        if frame.ndim == 3 and frame.shape[2] == 4:
            return cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        raise ValueError(f"Unsupported frame shape: {frame.shape}")

    def _resize_keep_aspect(self, frame: np.ndarray, max_w: int, max_h: int) -> Tuple[np.ndarray, float]:
        h, w = frame.shape[:2]
        if h <= 0 or w <= 0:
            raise ValueError("Invalid frame size.")

        scale = min(max_w / w, max_h / h)
        new_w = max(1, int(w * scale))
        new_h = max(1, int(h * scale))
        interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        resized = cv2.resize(frame, (new_w, new_h), interpolation=interpolation)
        return resized, scale

    def _draw_section_title(self, img: np.ndarray, title: str, y: int) -> int:
        self._put_text(img, title, 22, y, scale=0.48, color=self.color_warn, thickness=1)
        cv2.line(img, (22, y + 7), (img.shape[1] - 22, y + 7), self.color_line, 1)
        return y + 27

    def _draw_key_value(self, img: np.ndarray, key: str, value: Any, y: int, value_color: Optional[Tuple[int, int, int]] = None) -> int:
        if value_color is None:
            value_color = self.color_text
        self._put_text(img, str(key), 22, y, scale=0.45, color=self.color_muted, thickness=1)
        self._put_text(img, str(value), 170, y, scale=0.47, color=value_color, thickness=1)
        return y + 21

    def _draw_alert_line(self, img: np.ndarray, text: str, y: int, color: Tuple[int, int, int]) -> int:
        self._put_text(img, text, 22, y, scale=0.48, color=color, thickness=2)
        return y + 21

    def _draw_wrapped_text(
        self,
        img: np.ndarray,
        text: str,
        x: int,
        y: int,
        max_width: int,
        line_height: int,
        color: Tuple[int, int, int],
        scale: float = 0.43,
    ) -> int:
        words = str(text).split()
        if not words:
            return y

        current = ""
        for word in words:
            trial = word if current == "" else current + " " + word
            text_size = cv2.getTextSize(trial, self.font, float(scale), 1)[0]
            if text_size[0] <= max_width:
                current = trial
            else:
                self._put_text(img, current, x, y, scale=scale, color=color, thickness=1)
                y += line_height
                current = word

        if current:
            self._put_text(img, current, x, y, scale=scale, color=color, thickness=1)
            y += line_height

        return y

    def _draw_footer(
        self,
        panel: np.ndarray,
        ctx: Dict[str, Any],
        *,
        tuning_controls=None,
        layout=None,
    ) -> None:
        h, w = panel.shape[:2]
        controls = (
            list(tuning_controls)
            if isinstance(tuning_controls, list)
            else self._resolve_tuning_controls(ctx)
        )
        layout = layout or self._footer_layout(h, len(controls))

        footer_top = layout["footer_top"]

        # Clear the bottom tuning region so RECORDING text above it does not show through or overlap.
        cv2.rectangle(panel, (0, footer_top), (w, h), self.color_panel, -1)
        cv2.line(panel, (0, footer_top), (w, footer_top), self.color_line, 1)

        self._put_text(
            panel,
            "VISION TUNING",
            22,
            layout["title_y"],
            scale=0.45,
            color=self.color_warn,
            thickness=1,
        )

        self._rendered_tuning_controls = []
        if controls:
            for index, control in enumerate(controls):
                rendered_control = dict(control)
                rendered_control["y"] = layout["control_ys"][index]
                self._rendered_tuning_controls.append(rendered_control)
                self._draw_tuning_slider(
                    panel,
                    control=rendered_control,
                    y=layout["control_ys"][index],
                )
        else:
            self._put_text(
                panel,
                "No live tuning controls for current cartridge.",
                22,
                layout["empty_y"],
                scale=0.39,
                color=self.color_muted,
                thickness=1,
            )

        self._put_text(
            panel,
            "Drag | A auto | Q quit | R rec | B buf",
            22,
            layout["help_y"],
            scale=0.35,
            color=self.color_muted,
            thickness=1,
        )

    def _draw_tuning_slider(self, panel: np.ndarray, control: Dict[str, Any], y: int) -> None:
        presets = list(control.get("presets", []) or [])
        if not presets:
            return
        key = str(control.get("key", "")).strip()
        label = str(control.get("label") or key).strip() or key
        value_int = self._nearest_preset(presets, control.get("value"))
        idx = presets.index(value_int)
        max_idx = max(1, len(presets) - 1)

        x0, x1 = self._tuning_slider_x_range(panel)
        bar_y = y - 5
        value_x = self._tuning_value_x()

        self._put_text(panel, label, 22, y, scale=0.42, color=self.color_muted, thickness=1)
        self._put_text(panel, f"{value_int}", value_x, y, scale=0.42, color=self.color_text, thickness=1)

        cv2.line(panel, (x0, bar_y), (x1, bar_y), self.color_line, 3, cv2.LINE_AA)

        filled_x = int(x0 + (x1 - x0) * idx / max_idx)
        cv2.line(panel, (x0, bar_y), (filled_x, bar_y), self.color_warn, 3, cv2.LINE_AA)

        for i in range(len(presets)):
            tick_x = int(x0 + (x1 - x0) * i / max_idx)
            cv2.line(panel, (tick_x, bar_y - 4), (tick_x, bar_y + 4), self.color_muted, 1, cv2.LINE_AA)

        knob_color = self.color_bad if self._active_tuning_slider == key else self.color_warn
        cv2.circle(panel, (filled_x, bar_y), 7, knob_color, -1, cv2.LINE_AA)

    def handle_mouse_event(self, event: int, x: int, y: int, flags: int) -> Optional[Dict[str, Any]]:
        """
        Convert main-window mouse events into tuning actions.

        Returns:
            None
        or:
            {
                "type": "vision_tuning",
                "key": "edge_sensitivity" / "dust_filter",
                "value": 10/20/.../100,
                "index": 0-9
            }

        DisplayComposer only maps UI coordinates. Actual changes to vision.params still occur in
        main.py.
        """
        if x < 0:
            return None

        if x >= self.panel_width:
            if event == cv2.EVENT_LBUTTONUP:
                self._active_tuning_slider = None
            if event == cv2.EVENT_LBUTTONDOWN:
                return self._hit_test_action_control(x, y)
            return None

        if event == cv2.EVENT_LBUTTONDOWN:
            key = self._hit_test_tuning_slider(y)
            self._active_tuning_slider = key

            if key is None:
                return None

            return self._mouse_to_tuning_action(key, x)

        if event == cv2.EVENT_MOUSEMOVE:
            if self._active_tuning_slider is None:
                return None

            if not (flags & cv2.EVENT_FLAG_LBUTTON):
                return None

            return self._mouse_to_tuning_action(self._active_tuning_slider, x)

        if event == cv2.EVENT_LBUTTONUP:
            key = self._active_tuning_slider
            self._active_tuning_slider = None

            if key is None:
                return None

            return self._mouse_to_tuning_action(key, x)

        return None

    def _hit_test_action_control(self, x: int, y: int) -> Optional[Dict[str, Any]]:
        for control in self._rendered_action_controls:
            if (
                int(control.get("x0", -1)) <= int(x) <= int(control.get("x1", -1))
                and int(control.get("y0", -1)) <= int(y) <= int(control.get("y1", -1))
            ):
                return {"type": str(control.get("type"))}
        return None

    def _hit_test_tuning_slider(self, y: int) -> Optional[str]:
        for control in self._rendered_tuning_controls:
            if abs(int(y) - int(control.get("y", -9999))) <= 16:
                return str(control.get("key", "")).strip() or None
        return None

    def _mouse_to_tuning_action(self, key: str, x: int) -> Dict[str, Any]:
        x0, x1 = self._tuning_slider_x_range_from_width(self.panel_width)
        x_clamped = min(max(int(x), x0), x1)

        control = self._find_rendered_tuning_control(key)
        presets = list(control.get("presets", []) or [])
        if not presets:
            return {}
        max_idx = max(1, len(presets) - 1)

        ratio = (x_clamped - x0) / max(1, (x1 - x0))
        idx = int(round(ratio * max_idx))
        idx = min(max(idx, 0), max_idx)

        return {
            "type": "vision_tuning",
            "key": key,
            "label": control.get("label", key),
            "value": presets[idx],
            "index": int(idx),
        }

    def _tuning_slider_x_range(self, panel: np.ndarray) -> Tuple[int, int]:
        return self._tuning_slider_x_range_from_width(panel.shape[1])

    def _tuning_slider_x_range_from_width(self, width: int) -> Tuple[int, int]:
        return self._tuning_value_x() + 46, int(width) - 38

    def _tuning_value_x(self) -> int:
        return 112

    def _nearest_preset(self, presets, value: Any):
        try:
            value_float = float(value)
        except (TypeError, ValueError):
            return presets[0]

        return min(presets, key=lambda p: abs(float(p) - value_float))

    def _put_text(
        self,
        img: np.ndarray,
        text: str,
        x: int,
        y: int,
        scale: float = 0.5,
        color: Tuple[int, int, int] = (255, 255, 255),
        thickness: int = 1,
    ) -> None:
        text_color = (int(color[0]), int(color[1]), int(color[2]))
        text_scale = float(scale)
        text_thickness = max(1, int(thickness))
        outline_color = self._text_outline_color(text_color)
        outline_thickness = text_thickness + 1
        origin = (int(x), int(y))
        cv2.putText(
            img,
            str(text),
            origin,
            self.font,
            text_scale,
            outline_color,
            outline_thickness,
            cv2.LINE_8,
        )
        cv2.putText(
            img,
            str(text),
            origin,
            self.font,
            text_scale,
            text_color,
            text_thickness,
            cv2.LINE_AA,
        )

    def _footer_layout(self, panel_height: int, control_count: int = 0) -> Dict[str, Any]:
        count = max(0, int(control_count))
        if count <= 0:
            footer_height = 88
        elif count <= 2:
            footer_height = 112
        else:
            footer_height = 112 + (count - 2) * 28
        footer_top = int(panel_height) - footer_height
        control_ys = [footer_top + 49 + index * 27 for index in range(count)]
        return {
            "footer_top": footer_top,
            "title_y": footer_top + 22,
            "control_ys": control_ys,
            "empty_y": footer_top + 54,
            "help_y": footer_top + footer_height - 12,
        }

    def _resolve_tuning_controls(self, ctx: Dict[str, Any]):
        raw_schema = self._get(ctx, "vision_tuning_schema", [])
        raw_state = self._get(ctx, "vision_tuning_state", {})
        if not isinstance(raw_schema, list):
            return []
        if not isinstance(raw_state, dict):
            raw_state = {}

        controls = []
        for item in raw_schema:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key", "")).strip()
            presets = list(item.get("presets", []) or [])
            if not key or not presets:
                continue
            value = raw_state.get(key, item.get("default", presets[0]))
            controls.append(
                {
                    "key": key,
                    "label": str(item.get("label") or key).strip() or key,
                    "presets": presets,
                    "value": value,
                    "default": item.get("default", presets[0]),
                    "help_text": str(item.get("help_text") or "").strip(),
                }
            )
        return controls

    def _find_rendered_tuning_control(self, key: str) -> Dict[str, Any]:
        for control in self._rendered_tuning_controls:
            if str(control.get("key", "")).strip() == str(key).strip():
                return control
        return {}

    def _text_outline_color(self, color: Tuple[int, int, int]) -> Tuple[int, int, int]:
        blue, green, red = (int(c) for c in color)
        luminance = 0.114 * blue + 0.587 * green + 0.299 * red
        if luminance < 72:
            return self.color_text_outline_light
        return self.color_text_outline_dark

    def _get(self, ctx: Dict[str, Any], key: str, default: Any) -> Any:
        value = ctx.get(key, default)
        return default if value is None else value

    def _fmt_number(self, value: Any, digits: int = 1) -> str:
        try:
            return f"{float(value):.{digits}f}"
        except (TypeError, ValueError):
            return "-"

    def _fmt_pressure(self, value: Any) -> str:
        try:
            return f"{float(value):.1f} mbar"
        except (TypeError, ValueError):
            return "-"

    def _fmt_um(self, value: Any) -> str:
        try:
            return f"{float(value):.2f} um"
        except (TypeError, ValueError):
            return "-"

    def _fmt_measurement(self, value: Any, unit: Any) -> str:
        unit_text = str(unit or "px").strip().lower()
        try:
            value_text = f"{float(value):.2f}"
        except (TypeError, ValueError):
            return "-"

        if unit_text == "um":
            return f"{value_text} um"
        return f"{value_text} px"

    def _fmt_scale(self, value: Any) -> str:
        try:
            return f"{float(value):.4f} um/px"
        except (TypeError, ValueError):
            return "not calibrated"

    def _fmt_hz(self, value: Any) -> str:
        try:
            return f"{float(value):.2f} Hz"
        except (TypeError, ValueError):
            return "-"


    def _fmt_seconds(self, value: Any) -> str:
        try:
            return f"{float(value):.2f} s"
        except (TypeError, ValueError):
            return "-"

    def _fmt_percent(self, current: Any, total: Any) -> str:
        try:
            current_f = float(current)
            total_f = float(total)
            if total_f <= 0:
                return "-"
            return f"{100.0 * current_f / total_f:.1f}%"
        except (TypeError, ValueError, ZeroDivisionError):
            return "-"

    def _on_off(self, value: Any) -> str:
        return "ON" if bool(value) else "OFF"

    def _pump_mode_label(self, state: int) -> str:
        if state in [self.STATE_WAIT_HARDWARE, self.STATE_WAIT_MICRO_STEADY, self.STATE_RECORDING_STEADY]:
            return "RUNNING (AUTO)"
        if state == self.STATE_MANUAL_RECORDING:
            return "RUNNING (MANUAL)"
        if state == self.STATE_PUMP_ERROR:
            return "ERROR"
        if state == self.STATE_CAMERA_ERROR:
            return "CAMERA HOLD"
        return "MANUAL OVERRIDE"

    def _tag_color(self, tag: Any) -> Tuple[int, int, int]:
        tag = str(tag).upper()
        if tag == "SPHERE":
            return self.color_good
        if tag == "SQUEEZED":
            return self.color_warn
        if tag == "PLUG":
            return self.color_bad
        return self.color_text
