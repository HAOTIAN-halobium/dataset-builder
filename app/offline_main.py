# -*- coding: utf-8 -*-

"""
Offline application entry point.

Organizes offline video, vision cartridges, calibration, UI replay, and data writing into a
repeatable offline analysis workflow. It handles:
- Reading video and analysis parameters
- Invoking registered offline cartridges
- Coordinating calibration, frame-by-frame analysis, result replay, and final saving

It does not implement vision algorithms or the underlying table structures.
"""

from pathlib import Path
import os
import time
from pathlib import Path
import numpy as np
import re
from collections import deque

# Suppress low-level logs.
os.environ["OPENCV_LOG_LEVEL"] = "FATAL"

import cv2

try:
    from config import Config, get_offline_state_assessor_name, get_offline_vision_recipe_id
    from automation_module.judgers import create_state_assessor
    from automation_module.droplet_generation_state import (
        DropletGenerationStateSelector,
    )
    from automation_module.steady_state import create_steady_state_cartridge
    from data_module.write_retry_policy import resolve_write_retry_policy
    from data_module.offline_supplement_contract import OfflineSupplementContext
    from data_module.video_frame_timeline_sidecar import (
        read_video_frame_timeline,
        video_frame_timeline_path,
    )
    from vision_module.calibration.channel_calibrator import ChannelCalibrator
    from vision_module.geometry.cardinal_frame import CardinalFrame
    from vision_module.rendering.cardinal_projection import project_result_to_source, project_count_markers
    from vision_module.core.plugin_readiness import (
        ASSET_BLOCKED,
        CONSTRUCTION_FAILED,
        DEPENDENCY_BLOCKED,
        preflight_plugin_instance,
    )
    from vision_module.core.plugin_runtime_config import build_runtime_plugin_config
    from vision_module.core.plugin_registry import create_default_registry
    # 🚀 Import the newly decoupled standalone writer.
    from data_module.offline_dataset_writer import OfflineDatasetWriter
    from runtime_module.offline_session_runner import (
        OfflineSessionRunner,
        rewind_offline_history,
    )
    from runtime_module.offline_generation_state_controller import (
        OfflineGenerationStateController,
        OfflineReplayClock,
    )
    from runtime_module.presentation_helpers import (
        age_count_flash_markers,
        collect_count_flash_markers_from_result,
        snapshot_count_flash_markers,
    )
    from runtime_module.ui_context_builder import build_offline_ui_context
    from runtime_module.pressure_telemetry import create_offline_pressure_source
    from runtime_module.timeline_synchronizer import (
        TimelineSynchronizer,
        VideoMonotonicClockAnchor,
    )
    from runtime_module.vision_admission_gate import VisionAdmissionGate
    from runtime_module.offline_pressure_provenance import (
        build_pressure_transition_provenance,
        parse_optional_pressure_pair,
    )
    from measurement_module import (
        build_physical_measurement_runtime_config,
        request_remembered_channel_height,
    )
    from ui_module import (
        DisplayComposer,
        DropletGenerationStateSelectorWindow,
        OfflineVideoSelectionError,
        choose_offline_video_file,
        choose_offline_supplement_context,
        normalize_offline_video_path,
        render_vision_result_for_display,
    )
    from vision_module.geometry import (
        GENERATION_DIRECTION_INPUT_PROMPT,
        GENERATION_DIRECTION_PROMPT_OPTIONS,
        GENERATION_DIRECTION_PROMPT_TITLE,
        normalize_generation_direction,
    )
except ImportError as e:
    print(f"❌ 导入失败: {e}")
    exit()

OFFLINE_HISTORY_LIMIT = 200
OFFLINE_DATASET_DEFAULT_DIR = str(
    getattr(Config, "OFFLINE_DATASET_DEFAULT_DIR", "offline_datasets")
)


def create_offline_plugin(junction_pos, plugin_name=None, plugin_config=None):
    """Resolve and create an offline vision cartridge using the current offline-mode configuration."""
    selected_plugin_name = str(plugin_name or get_offline_vision_recipe_id())
    merged_config = build_runtime_plugin_config(
        junction_pos=junction_pos,
        plugin_config=plugin_config,
    )
    registry = create_default_registry()
    return registry.create_for_runtime_mode(
        selected_plugin_name,
        runtime_mode="offline",
        config=merged_config,
    )


def extract_plugin_record_metadata(plugin):
    """Extract the cartridge identity fields to store in the index."""
    plugin_name = str(getattr(plugin, "plugin_name", "unknown"))
    algorithm_name = str(getattr(plugin, "wrapped_plugin_name", plugin_name))
    recipe_snapshot = dict(getattr(plugin, "resolved_recipe_snapshot", {}) or {})
    from data_module.algorithm_provenance import algorithm_snapshot
    return {
        "actual_algorithm": algorithm_snapshot(plugin),
        "plugin_name": plugin_name,
        "algorithm_version": str(getattr(plugin, "plugin_version", "")),
        "algorithm_name": algorithm_name,
        "cartridge_family": str(getattr(plugin, "cartridge_family", "")),
        "cartridge_variant": str(getattr(plugin, "cartridge_variant", "")),
        "declared_runtime_mode": str(getattr(plugin, "runtime_mode", "")),
        "execution_mode": str(
            getattr(
                plugin,
                "execution_mode",
                "native_offline" if str(getattr(plugin, "runtime_mode", "")).lower() == "offline" else "",
            )
        ),
        "vision_recipe_snapshot": recipe_snapshot,
        "vision_recipe_snapshot_sha256": str(
            getattr(plugin, "recipe_snapshot_sha256", "")
        ),
    }


def get_new_droplets(result):
    """Retain only new-droplet events in the current frame that pass the production structured-result checks."""
    event_droplets = [
        event.droplet
        for event in result.events
        if (
            event.event_type == "new_droplet_detected"
            and event.droplet is not None
            and bool(getattr(event.droplet, "measurement_valid", False))
            and getattr(event.droplet, "channel_valid", None) is True
        )
    ]
    droplets_by_id = {}
    for droplet in result.droplets:
        droplet_id = getattr(droplet, "id", None)
        if droplet_id is None:
            continue
        if droplet_id in droplets_by_id:
            raise ValueError(f"Duplicate structured droplet id in one frame: {droplet_id}")
        droplets_by_id[droplet_id] = droplet

    accepted = []
    accepted_ids = set()
    for event_droplet in event_droplets:
        droplet_id = getattr(event_droplet, "id", None)
        if droplet_id is None:
            if any(event_droplet is item for item in result.droplets):
                accepted.append(event_droplet)
            continue
        if droplet_id in accepted_ids:
            continue
        structured = droplets_by_id.get(droplet_id)
        if structured is not None:
            # Presence in this frame admits the event; its representative
            # measurement must not be replaced with current display geometry.
            accepted.append(event_droplet)
            accepted_ids.add(droplet_id)
    return accepted


class _TransientOfflineWriter:
    """In-memory writer used when the caller explicitly disables data persistence."""

    def __init__(self):
        self.run_id = "OFFLINE_VIDEO_ONLY"
        self.current_point_id = "OFFLINE_VIDEO_ONLY_POINT"
        self.current_seq_id = "SEQ_VIDEO_ONLY"
        self.index_file = ""
        self.buffer = []
        self.last_drop_time = None
        self.last_commit_result = {}


def _load_video_frame_timeline(video_path):
    """Return validated per-frame timing evidence, or None for legacy videos."""

    sidecar_path = video_frame_timeline_path(video_path)
    if not sidecar_path.is_file():
        return None
    rows = read_video_frame_timeline(sidecar_path)
    parsed = []
    previous_time = -1.0
    for expected_index, row in enumerate(rows):
        try:
            video_frame_index = int(row["video_frame_index"])
            video_time_sec = float(row["video_time_sec"])
            source_text = str(row.get("source_frame_id") or "").strip()
            source_frame_id = int(source_text) if source_text else None
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid video-frame timeline row {expected_index}: {row!r}"
            ) from exc
        if video_frame_index != expected_index:
            raise ValueError(
                "Non-contiguous video-frame timeline: "
                f"expected {expected_index}, got {video_frame_index}"
            )
        if not np.isfinite(video_time_sec) or video_time_sec < previous_time:
            raise ValueError(
                f"Non-monotonic video time at frame {video_frame_index}: {video_time_sec}"
            )
        previous_time = video_time_sec
        parsed.append(
            {
                "source_frame_id": source_frame_id,
                "video_time_sec": video_time_sec,
                "timestamp_monotonic_ns": (
                    int(row["timestamp_monotonic_ns"])
                    if str(row.get("timestamp_monotonic_ns") or "").strip() else None
                ),
            }
        )
    if not parsed:
        raise ValueError(f"Empty video-frame timeline: {sidecar_path}")
    return parsed


def _unique_output_path(path):
    """Keep repeated offline runs from overwriting an existing UI video."""

    candidate = Path(path)
    if not candidate.exists():
        return str(candidate)
    for suffix_index in range(1, 10_000):
        numbered = candidate.with_name(
            f"{candidate.stem}_{suffix_index:02d}{candidate.suffix}"
        )
        if not numbered.exists():
            return str(numbered)
    raise RuntimeError(f"Unable to allocate a unique output path for: {candidate}")


def create_offline_ui_video_writer(
    output_path,
    fps,
    frame_size,
    *,
    codec="mp4v",
    video_writer_factory=None,
    fourcc_factory=None,
):
    """Create the offline UI replay video writer and explicitly check availability before starting."""
    fourcc_factory = fourcc_factory or getattr(cv2, "VideoWriter_fourcc")
    video_writer_factory = video_writer_factory or cv2.VideoWriter
    fourcc = fourcc_factory(*str(codec))
    writer = video_writer_factory(output_path, fourcc, float(fps), tuple(frame_size))
    if writer is None or not writer.isOpened():
        raise RuntimeError(f"无法创建离线 UI 录像文件: {output_path}")
    return writer

# ==========================================
# Core processing engine exposed to pipeline scheduling
# ==========================================
from runtime_module.opencv_runtime_policy import offline_thread_budget

@offline_thread_budget
def process_video(
    video_path,
    output_dir=OFFLINE_DATASET_DEFAULT_DIR,
    real_width=100.0,
    p_oil=0.0,
    p_water=0.0,
    junction_pos='R',
    save_data=True,
    *,
    channel_height=100.0,
    plugin_name=None,
    plugin_config=None,
    show_window=True,
    output_stem=None,
    assessor_name=None,
    max_frames=None,
    writer_retry_policy=None,
    pressure_trace_path=None,
    timeline_clock_anchor=None,
    enable_state_selector=None,
    unsteady_review_callback=None,
    transition_from=None,
    pressure_transition_provenance="unknown",
    pressure_transition_source_ref="",
    supplement_context=None,
    should_stop=None,
    preview_callback=None,
    preview_frame_callback=None,
    channel_pressure_context=None,
    write_ui_video=True,
    opencv_threads=None,
    calibration_selection=None,
    measurement_mode="physical",
):
    """
    Offline processing entry point for one video.

    Responsibilities:
    - Read the video
    - Run cartridge preflight checks
    - Perform automatic calibration
    - Analyze each frame and generate UI replay
    - Save results to the offline dataset when requested
    """
    if not isinstance(write_ui_video, bool):
        raise TypeError("write_ui_video must be a boolean")
    video_path = os.path.abspath(os.fspath(video_path))
    channel_context = dict(channel_pressure_context or {})
    if channel_context:
        from automation_module.sequences.pressure_channel_configuration import PressureChannelConfiguration, normalized_pressure_map
        configuration = PressureChannelConfiguration.from_dict(channel_context['pressure_channel_configuration'])
        channel_context['pressure_targets_mbar'] = normalized_pressure_map(channel_context['pressure_targets_mbar'], configuration=configuration, label="offline pressure")
        channel_context['pressure_data_profile'] = 'channels-v1'
        p_oil = p_water = float('nan')
    supplement_context = supplement_context or OfflineSupplementContext.ordinary()
    if not isinstance(supplement_context, OfflineSupplementContext):
        raise TypeError("supplement_context must be OfflineSupplementContext")
    transition_metadata = build_pressure_transition_provenance(
        transition_from,
        source=pressure_transition_provenance,
        source_ref=pressure_transition_source_ref,
    )
    print(f"\n========================================")
    print(f" ▶️ 正在处理: {os.path.basename(video_path)}")
    print(f" ⚙️ 参数: 通道宽度={real_width} um, 油压={p_oil} mbar, 水压={p_water} mbar")
    if plugin_name:
        print(f" 🧠 指定卡带: {plugin_name}")
    print(f"========================================")

    summary = {
        "status": "not_started",
        "video_path": video_path,
        "output_dir": output_dir,
        "plugin_name_requested": str(plugin_name or get_offline_vision_recipe_id()),
        "plugin_name_resolved": "",
        "algorithm_name": "",
        "cartridge_family": "",
        "cartridge_variant": "",
        "declared_runtime_mode": "",
        "execution_mode": "",
        "index_file": "",
        "micro_csv_path": "",
        "ui_video_path": "",
        "bad_frame_count": 0,
        "intercepted_count": 0,
        "total_droplets": 0,
        "mean_dia_um": 0.0,
        "std_dia_um": 0.0,
        "seq_hz": 0.0,
        "um_per_pixel": None,
        "offline_analysis_mode": supplement_context.mode,
        "supplement_link": {},
        "show_window": bool(show_window),
        "save_data": bool(save_data),
        "write_ui_video": write_ui_video,
        "opencv_threads": cv2.getNumThreads(),
        **transition_metadata,
        "stopped_early": False,
        "preflight_status": "",
        "preflight_reason": "",
        "pressure_trace_path": str(pressure_trace_path or ""),
        "pressure_source_status": {},
        "timeline_status": {},
    }



    pressure_source = create_offline_pressure_source(pressure_trace_path)
    summary["pressure_source_status"] = pressure_source.get_status()

    frame_timeline = _load_video_frame_timeline(video_path)
    cap = cv2.VideoCapture(video_path)
    vid_writer = None
    generation_window = None
    # Startup can fail before the first frame; every opened media handle still closes.
    try:
        if not cap.isOpened():
            print(f"❌ 无法打开视频文件，请检查路径或文件格式: {video_path}")
            summary["status"] = "video_open_failed"
            return summary
        
        video_fps = cap.get(cv2.CAP_PROP_FPS)
        if not np.isfinite(video_fps) or video_fps <= 0.0:
            video_fps = 30.0
    
        # Spatiotemporal synchronization gate
        # RealFPS is acquisition evidence carried by both AVI and MP4 filenames.
        # Matching the token rather than one container keeps offline timing honest.
        fps_match = re.search(r"_RealFPS_([0-9.]+)(?:\.[^.\\/]+)?$", video_path, re.IGNORECASE)
        if fps_match:
            filename_fps = float(fps_match.group(1))
            if np.isfinite(filename_fps) and filename_fps > 0.0:
                video_fps = filename_fps
                print(f"[Time Sync] 🎯 自动检测到物理帧率: {video_fps} FPS，时空已校准！")
            else:
                print("[Time Sync] ⚠️ 文件名中的 RealFPS 无效，继续使用容器 FPS。")

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if frame_timeline is not None and total_frames > 0 and len(frame_timeline) != total_frames:
            raise ValueError(
                "Video-frame timeline length does not match the video: "
                f"timeline={len(frame_timeline)}, video={total_frames}"
            )
        display_composer = DisplayComposer(
            canvas_width=1500,
            canvas_height=900,
            panel_width=380,
        )
        count_flash_markers = []
        seen_count_flash_event_keys = deque(maxlen=256)
        ui_record_size = display_composer.get_output_size()

        calibrator = ChannelCalibrator(real_width_um=real_width, junction_pos=junction_pos, measurement_mode=measurement_mode)
        resolved_plugin_config = dict(plugin_config or {})
        resolved_plugin_config.setdefault(
            "physical_measurement",
            build_physical_measurement_runtime_config(Config, channel_height),
        )
        vision_plugin = create_offline_plugin(
            junction_pos=junction_pos,
            plugin_name=plugin_name,
            plugin_config=resolved_plugin_config,
        )
        # Keep the current Hough's complete measurement pipeline in its R basis.
        # Cardinal rotation is a pixel permutation, not an interpolated image.
        canonical_hough = getattr(vision_plugin, "cartridge_family", "") == "traditional_hough"
        analysis_direction = "R" if canonical_hough else junction_pos
        orientation = CardinalFrame(
            junction_pos if canonical_hough else "R",
            int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
        )
        if canonical_hough and orientation.source_direction != "R":
            resolved_plugin_config = orientation.config_to_r(resolved_plugin_config)
            vision_plugin = create_offline_plugin(analysis_direction, plugin_name, resolved_plugin_config)
            calibrator = ChannelCalibrator(real_width_um=real_width, junction_pos=analysis_direction, measurement_mode=measurement_mode)
        summary["source_generation_direction"] = junction_pos
        summary["analysis_coordinate_direction"] = analysis_direction
        plugin_metadata = extract_plugin_record_metadata(vision_plugin)
        summary.update(plugin_metadata)
        summary["plugin_name_resolved"] = plugin_metadata["plugin_name"]
        preflight = preflight_plugin_instance(vision_plugin)
        summary["preflight_status"] = str(preflight.get("status", ""))
        summary["preflight_reason"] = str(preflight.get("reason", ""))
        if preflight.get("status") in {
            ASSET_BLOCKED,
            DEPENDENCY_BLOCKED,
            CONSTRUCTION_FAILED,
        }:
            print(
                "❌ 当前选中的离线视觉卡带暂时无法运行："
                f"{summary['preflight_status']} | {summary['preflight_reason']}"
            )
            summary["status"] = str(preflight.get("status"))
            summary["error"] = summary["preflight_reason"]
            return summary
        detector_config = Config.get_steady_state_cartridge_config()
        detector_cartridge = detector_config.pop("cartridge_name", "window_streak_core")
        detector = create_steady_state_cartridge(detector_cartridge, **detector_config)
        detector_label = getattr(detector, "name", detector_cartridge)
        detector_status = getattr(detector, "status", "")
        print(
            "[Offline] 当前稳态判断卡带: "
            f"{detector_label} "
            f"({detector_status or 'unknown'})"
        )
        pressure_samples = getattr(pressure_source, "get_samples", lambda: [])()
        source_run_id = str(pressure_samples[0].get("run_id") or "") if pressure_samples else ""
        physical_settings = dict(resolved_plugin_config.get("physical_measurement") or {})
        if save_data:
            from quality_module import QcPostCommitListener

            from data_module.point_layout import source_point_context
            source_identity = source_point_context(pressure_transition_source_ref)
            writer = OfflineDatasetWriter(
                output_dir=output_dir,
                retry_policy=resolve_write_retry_policy(writer_retry_policy),
                run_metadata={
                "algorithm_cartridge_id": plugin_metadata.get("plugin_name", "unknown"),
                "algorithm_profile_id": plugin_metadata.get("cartridge_variant", ""),
                "algorithm_version": plugin_metadata.get("algorithm_version", ""),
                "vision_recipe_snapshot": plugin_metadata.get(
                    "vision_recipe_snapshot", {}
                ),
                "vision_recipe_snapshot_sha256": plugin_metadata.get(
                    "vision_recipe_snapshot_sha256", ""
                ),
                "channel_height_um": physical_settings.get("channel_height_um", channel_height),
                "channel_cross_section_profile": physical_settings.get(
                    "channel_cross_section_profile", "rectangular_sharp_corner"
                ),
                "water_phase_wetting": physical_settings.get("water_phase_wetting", "unknown"),
                "source_video_ref": os.path.basename(video_path),
                "source_video_path": str(Path(video_path).resolve()),
                "source_point_context": source_identity,
                "source_generation_direction": junction_pos,
                "analysis_coordinate_direction": analysis_direction,
                "source_pressure_run_id": source_run_id,
                **transition_metadata,
                **channel_context,
                },
                commit_observer=QcPostCommitListener(),
            )
        else:
            writer = _TransientOfflineWriter()
        summary["index_file"] = str(getattr(writer, "index_file", ""))

        selector_enabled = bool(show_window) if enable_state_selector is None else bool(
            enable_state_selector
        )
        replay_clock = OfflineReplayClock()
        generation_controller = None
        generation_window = None
        if selector_enabled:
            selector = DropletGenerationStateSelector.from_config(
                dict(getattr(Config, "DROPLET_GENERATION_STATE_SELECTOR", {}) or {}),
                clock=replay_clock,
                runtime_mode="offline",
            )
            generation_controller = OfflineGenerationStateController(
                selector=selector,
                initial_plugin=vision_plugin,
                plugin_factory=lambda recipe_id: create_offline_plugin(
                    junction_pos=analysis_direction,
                    plugin_name=recipe_id,
                    plugin_config=resolved_plugin_config,
                ),
            )
            generation_controller.begin_point(writer.current_point_id)
            generation_window = DropletGenerationStateSelectorWindow(
                generation_controller.get_view_model,
                generation_controller.select,
                generation_controller.confirm,
                generation_controller.cancel_switch,
                notice_callback=lambda message: print(f"[Offline selector] {message}"),
                show_operator_controls=False,
                update_hz=10.0,
            )

        base_name = os.path.splitext(os.path.basename(video_path))[0]
        resolved_output_stem = str(output_stem or plugin_metadata["plugin_name"] or base_name)
        data_output_stem = resolved_output_stem
        ui_output_stem = str(
            output_stem
            or ("offline_state_selected" if selector_enabled else resolved_output_stem)
        )
        anchor = None
        if isinstance(timeline_clock_anchor, VideoMonotonicClockAnchor):
            anchor = timeline_clock_anchor
        elif isinstance(timeline_clock_anchor, dict):
            try:
                anchor = VideoMonotonicClockAnchor(
                    video_time_sec=float(timeline_clock_anchor["video_time_sec"]),
                    timestamp_monotonic_ns=int(timeline_clock_anchor["timestamp_monotonic_ns"]),
                )
            except (KeyError, TypeError, ValueError):
                anchor = None
        timeline_point_id = str(
            getattr(writer, "current_point_id", f"OFFLINE_{resolved_output_stem}_{base_name}")
        )
        timeline_synchronizer = None
        if save_data:
            timeline_synchronizer = TimelineSynchronizer(
                output_dir,
                run_id=str(getattr(writer, "run_id", source_run_id or f"OFFLINE_{base_name}")),
                pressure_samples_provider=lambda: pressure_samples,
                pressure_trace_ref=str(pressure_trace_path or ""),
                video_clock_anchor=anchor,
            )
        summary["timeline_status"] = {
            "enabled": bool(timeline_synchronizer is not None),
            "point_id": timeline_point_id,
            "clock_aligned": bool(anchor is not None),
            "pressure_available": bool(pressure_source.get_status().get("available", False)),
            "video_frame_time_source": (
                "frame_timeline_sidecar" if frame_timeline is not None else "fps_fallback"
            ),
            "video_frame_timeline_path": (
                str(video_frame_timeline_path(video_path))
                if frame_timeline is not None
                else ""
            ),
            "video_frame_timeline_rows": (
                len(frame_timeline) if frame_timeline is not None else 0
            ),
        }
        ts = time.strftime("%H%M%S")
        out_vid_name = (
            f"processed_UI_{writer.current_seq_id}_{ui_output_stem}_{base_name}_{ts}.mp4"
        )
        out_vid_path = ""
        if write_ui_video:
            media_dir = output_dir
            if isinstance(writer, OfflineDatasetWriter) and writer.point_location:
                media_dir = os.path.join(writer.seq_dir, 'media')
                os.makedirs(media_dir, exist_ok=True)
            out_vid_path = _unique_output_path(os.path.join(media_dir, out_vid_name))
            summary["ui_video_path"] = out_vid_path
            try:
                vid_writer = create_offline_ui_video_writer(
                    out_vid_path,
                    video_fps,
                    ui_record_size,
                )
            except RuntimeError as exc:
                print(f"❌ {exc}")
                summary["status"] = "ui_video_writer_failed"
                summary["error"] = str(exc)
                return summary

        window_name = "Offline Dataset Builder"
        if show_window:
            cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
            cv2.resizeWindow(window_name, ui_record_size[0], ui_record_size[1])
            cv2.setWindowProperty(window_name, cv2.WND_PROP_TOPMOST, 1) 
            cv2.setWindowProperty(window_name, cv2.WND_PROP_TOPMOST, 0) 

        # --- Phase 1: Automatically extract initial frames for calibration ---
        print("\n[Phase 1] 正在提取起始画面并自动标定通道...")
        calib_frames = []
        while len(calib_frames) < 30 and calibration_selection is None:
            if callable(should_stop) and should_stop():
                summary['status'] = 'stopped'
                return summary
            ret, frame = cap.read()
            if not ret: break
            calib_frames.append(orientation.to_r(frame))
            if show_window:
                ui_ctx = build_offline_ui_context(
                    is_calibrating=True,
                    calib_progress=len(calib_frames),
                    is_finished=False,
                    is_steady=False,
                    frame_current=len(calib_frames),
                    frame_total=total_frames,
                    video_time=0.0,
                    video_fps=video_fps,
                    p_oil=p_oil,
                    p_water=p_water,
                    channel_pressure_context=channel_context,
                    real_width=real_width,
                    junction_pos=junction_pos,
                    metrics_total=0,
                    current_tag="NONE",
                    metrics_mean=0.0,
                    metrics_std=0.0,
                    metrics_unit="px",
                    scale_um_per_px=None,
                    seq_hz=0.0,
                    is_paused=False,
                    save_data=save_data,
                    write_ui_video=write_ui_video,
                    intercepted_count=0,
                    count_flash_markers=[],
                    steady_state_cartridge=detector_label,
                    steady_state_status=detector_status,
                )
                display_frame = display_composer.compose_offline(frame.copy(), ui_ctx)
                if show_window:
                    cv2.imshow(window_name, display_frame)
                    cv2.waitKey(1)

        binding = dict((plugin_config or {}).get('confirmed_analysis_roi') or {})
        binding.setdefault('frame_shape', [orientation.source_height, orientation.source_width])
        binding.setdefault('generation_direction', junction_pos)
        binding.setdefault('rect', [0, 0, orientation.source_width, orientation.source_height])
        if calibration_selection is not None:
            from runtime_module.calibration_selection import selection_for_analysis
            try:
                calibrator.apply_state(selection_for_analysis(calibration_selection, binding, orientation))
            except ValueError as exc:
                summary.update(status='needs_calibration', error=str(exc))
                return summary
        elif calib_frames:
            calibrator.auto_calibrate(calib_frames)
        if not calibrator.geometry_ready:
            summary.update(status='needs_calibration', error='Automatic calibration failed; awaiting manual calibration')
            return summary
        if callable(should_stop) and should_stop():
            summary['status'] = 'stopped'
            return summary
        from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
        from runtime_module.calibration_selection import rotate_calibration_state
        snapshot = (CalibrationSnapshot.from_dict(calibration_selection) if calibration_selection is not None else
            CalibrationSnapshot.from_state(rotate_calibration_state(calibrator.export_state(), orientation, to_source=True),
                evidence=dict(method='automatic', frame_binding=binding, calibration_frame_count=len(calib_frames))))
        summary['calibration'] = snapshot.to_dict()
        summary['calibration_id'] = snapshot.calibration_id
        if save_data:
            from data_module.calibration_snapshot_store import CalibrationSnapshotStore
            summary['calibration_ref'] = str(CalibrationSnapshotStore(output_dir).persist_snapshot(snapshot))
        if not calibrator.is_calibrated:
            from runtime_module.calibration_condition_units import require_pixel_condition_support
            require_pixel_condition_support(detector)
        summary['measurement_mode'] = calibrator.measurement_mode
        real_width = calibrator.real_width_um
        print('[Calibration] Confirmed channel geometry; unit: ' + ('um' if calibrator.is_calibrated else 'px'))
            
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0) 
    
        # --- Phase 2: Fully automatic processing pipeline ---
        print(f"\n[Phase 2] 开始逐帧分析视频，并生成回放与结果数据...")
        detector.reset()
        is_paused = False
        is_finished = False
        current_frame_idx = 0
        next_preview_at = 0.0
        bad_frame_count = 0
        termination_reason = "running"


        state_assessor = create_state_assessor(
            assessor_name or get_offline_state_assessor_name()
        )

        last_processed_frame = None
        ui_ctx = build_offline_ui_context(
            is_calibrating=False,
            calib_progress=0,
            is_finished=False,
            is_steady=False,
            frame_current=0,
            frame_total=total_frames,
            video_time=0.0,
            video_fps=video_fps,
            p_oil=p_oil,
            p_water=p_water,
            channel_pressure_context=channel_context,
            real_width=real_width,
            junction_pos=junction_pos,
            metrics_total=0,
            current_tag="NONE",
            metrics_mean=0.0,
            metrics_std=0.0,
            metrics_unit="px",
            scale_um_per_px=None,
            seq_hz=0.0,
            is_paused=False,
            save_data=save_data,
            write_ui_video=write_ui_video,
            intercepted_count=0,
            count_flash_markers=[],
            steady_state_cartridge=detector_label,
            steady_state_status=detector_status,
        )
        session = OfflineSessionRunner(
            writer=writer,
            detector=detector,
            state_assessor=state_assessor,
            save_data=save_data,
            history_limit=OFFLINE_HISTORY_LIMIT,
            timeline_synchronizer=timeline_synchronizer,
            timeline_point_id=timeline_point_id,
            provenance_provider=(
                generation_controller.current_context
                if generation_controller is not None
                else None
            ),
            accepted_event_callback=(
                generation_controller.selector.mark_first_accepted_event
                if generation_controller is not None
                else None
            ),
        )
        # History cleanup remains routed through rewind_offline_history(...) inside OfflineSessionRunner.
        admission_config = dict(
            getattr(Config, "VISION_ADMISSION_QUARANTINE", {}) or {}
        )
        admission_delay_sec = (
            float(admission_config.get("delay_sec", 0.0))
            if bool(admission_config.get("enabled", False))
            and bool(admission_config.get("apply_offline", True))
            else 0.0
        )
        visual_admission_gate = VisionAdmissionGate(
            delay_sec=admission_delay_sec,
            clock_domain="video_time",
        )
        visual_admission_gate.start(0.0)
        admission_suppressed_frame_count = 0
        admission_reset_count = 0
        admission_release_frame_id = None
        admission_release_video_time = None
        summary["vision_admission"] = visual_admission_gate.snapshot(0.0)

        if generation_window is not None and generation_controller is not None:
            print("[Offline] 请在流态选择窗口确认当前生成状态后开始回放。")
            generation_window.show()
            while str(generation_controller.get_view_model().get("phase") or "") not in {
                "active",
                "timed_observation",
            }:
                generation_window.process_events()
                if generation_window.close_requested:
                    summary["status"] = "state_selection_cancelled"
                    summary["termination_reason"] = "selector_window_closed"
                    return summary
                if show_window and (cv2.waitKey(20) & 0xFF) in {ord("q"), ord("Q")}:
                    summary["status"] = "state_selection_cancelled"
                    return summary
                time.sleep(0.01)
            if generation_controller.measurement_enabled():
                vision_plugin = generation_controller.plugin
                plugin_metadata = extract_plugin_record_metadata(vision_plugin)
                summary.update(plugin_metadata)
                summary["plugin_name_resolved"] = plugin_metadata["plugin_name"]
                if output_stem is None:
                    data_output_stem = str(
                        plugin_metadata["plugin_name"] or base_name
                    )
            else:
                summary["plugin_name_resolved"] = ""
                if output_stem is None:
                    data_output_stem = "offline_no_applicable_recipe"

        active_generation = (
            generation_controller.generation if generation_controller is not None else 0
        )
        while True:
            if callable(should_stop) and should_stop():
                termination_reason = "operator_stop"
                summary["status"] = "stopped"
                summary["stopped_early"] = True
                is_finished = True
                break
            if not is_paused and not is_finished:
                ret, raw_frame = cap.read()
                current_frame_idx += 1
                
                if not ret:
                    termination_reason = "natural_eof"
                    is_finished = True
                    break

                if max_frames is not None and current_frame_idx > int(max_frames):
                    termination_reason = "max_frames"
                    summary["stopped_early"] = True
                    is_finished = True
                    break

                processed_frame = orientation.to_r(raw_frame).copy()
                analysis_frame_id = current_frame_idx
                if frame_timeline is not None:
                    timeline_row = frame_timeline[current_frame_idx - 1]
                    video_time = float(timeline_row["video_time_sec"])
                    if channel_context and timeline_synchronizer is not None:
                        source_ns = timeline_row.get('timestamp_monotonic_ns')
                        timeline_synchronizer.video_clock_anchor = (
                            VideoMonotonicClockAnchor(video_time, int(source_ns)) if source_ns is not None else None)
                    if timeline_row["source_frame_id"] is not None:
                        analysis_frame_id = int(timeline_row["source_frame_id"])
                else:
                    video_time = (current_frame_idx - 1) / video_fps
                replay_clock.set(video_time)
                if generation_controller is not None:
                    generation_controller.update_frame_context(
                        current_frame_idx, video_time
                    )
                if generation_window is not None:
                    generation_window.process_events()
                if (
                    generation_controller is not None
                    and generation_controller.generation != active_generation
                ):
                    active_generation = generation_controller.generation
                    session.reset_steady_gate()
                    if generation_controller.measurement_enabled():
                        vision_plugin = generation_controller.plugin
                        plugin_metadata = extract_plugin_record_metadata(vision_plugin)
                        summary.update(plugin_metadata)
                        summary["plugin_name_resolved"] = plugin_metadata["plugin_name"]
                        print(
                            "[Offline] 已切换离线视觉 recipe: "
                            f"{plugin_metadata['plugin_name']}"
                        )
                    else:
                        summary["plugin_name_resolved"] = ""
                        print("[Offline] 当前流态无适用 recipe；停止正式识别与液滴计数。")
                if visual_admission_gate.advance(video_time):
                    resetter = getattr(vision_plugin, "reset_counting_state", None)
                    if callable(resetter):
                        resetter()
                    elif vision_plugin is not None:
                        vision_plugin.reset()
                    session.reset_steady_gate()
                    admission_reset_count += 1
                    admission_release_frame_id = analysis_frame_id
                    admission_release_video_time = video_time

                admission_open = visual_admission_gate.allows_measurement()
                if admission_open:
                    session.advance_time(video_time)
                else:
                    admission_suppressed_frame_count += 1

                measurement_enabled = (
                    admission_open
                    and (
                        generation_controller is None
                        or generation_controller.measurement_enabled()
                    )
                )
                preview_now = time.monotonic()
                preview_due = (callable(preview_callback) or callable(preview_frame_callback)) and preview_now >= next_preview_at
                render_due = write_ui_video or show_window or preview_due
                result = None
                if measurement_enabled and vision_plugin is None:
                    raise RuntimeError(
                        "当前流态允许测量，但没有可用的离线视觉卡带。"
                    )
                if measurement_enabled:
                    active_plugin = vision_plugin
                    assert active_plugin is not None
                    result = active_plugin.analyze_frame(
                        processed_frame,
                        calibrator=calibrator,
                        frame_id=analysis_frame_id,
                        timestamp=video_time,
                    )
                    # Coordinates remain in the canonical analysis frame. Record
                    # the lossless rotation needed to locate them in source video.
                    for event in result.events:
                        if event.droplet is not None:
                            event.droplet.meta['clock_domain'] = 'video_time_sec'
                            context = event.droplet.meta.get('representative_source_context')
                            if context is not None:
                                event.droplet.meta['representative_source_context'] = dict(context,
                                    source_video_width_px=orientation.source_width,
                                    source_video_height_px=orientation.source_height,
                                    source_generation_direction=orientation.source_direction,
                                    source_to_analysis_rotation_quarters_ccw={'R': 0, 'L': 2, 'T': 3, 'B': 1}[orientation.source_direction])
                    if result.bad_frame:
                        bad_frame_count += 1
                        warning_text = ", ".join(result.warning_flags or []) or "bad_frame"
                        print(
                            f"[Offline] ⚠️ 第 {current_frame_idx} 帧分析失败，已跳过该帧: "
                            f"{warning_text}"
                        )
                        if render_due:
                            processed_frame = render_vision_result_for_display(raw_frame, None)
                    else:
                        if render_due:
                            processed_frame = render_vision_result_for_display(raw_frame, project_result_to_source(result, orientation))
                        collect_count_flash_markers_from_result(
                            result,
                            count_flash_markers,
                            seen_count_flash_event_keys,
                        )
                elif render_due:
                    processed_frame = render_vision_result_for_display(raw_frame, None)
                if render_due:
                    last_processed_frame = processed_frame.copy()

                new_droplets = (
                    []
                    if result is None or result.bad_frame or not measurement_enabled
                    else get_new_droplets(result)
                )
                for message in session.consume_new_droplets(
                    new_droplets,
                    video_time,
                    frame_id=analysis_frame_id,
                ):
                    print(message)

                # Structured metrics now flow through shared helpers instead of an
                # inline get_measurement_display(result) block.
                if render_due:
                    display_metrics = session.build_display_metrics(result)
                    ui_ctx = build_offline_ui_context(
                        is_calibrating=False,
                        calib_progress=0,
                        is_finished=False,
                        is_steady=detector.is_steady,
                        frame_current=current_frame_idx,
                        frame_total=total_frames,
                        video_time=video_time,
                        video_fps=video_fps,
                        p_oil=p_oil,
                        p_water=p_water,
                        real_width=real_width,
                        junction_pos=junction_pos,
                        metrics_total=display_metrics["metrics_total"],
                        current_tag=display_metrics["current_tag"],
                        metrics_mean=display_metrics["metrics_mean"],
                        metrics_std=display_metrics["metrics_std"],
                        metrics_unit=display_metrics["metrics_unit"],
                        scale_um_per_px=display_metrics["scale_um_per_px"],
                        seq_hz=display_metrics["seq_hz"],
                        is_paused=is_paused,
                        save_data=save_data,
                        write_ui_video=write_ui_video,
                        intercepted_count=session.intercepted_count,
                        count_flash_markers=project_count_markers(snapshot_count_flash_markers(count_flash_markers), orientation),
                        steady_state_cartridge=detector_label,
                        steady_state_status=detector_status,
                        generation_state=(
                            generation_controller.get_view_model()
                            if generation_controller is not None
                            else {}
                        ),
                    )
                
                    if show_window or vid_writer is not None or (preview_due and callable(preview_callback)):
                        display_frame = display_composer.compose_offline(processed_frame, ui_ctx)
                        if show_window:
                            cv2.imshow(window_name, display_frame)
                        if vid_writer is not None:
                            vid_writer.write(display_frame)
                    # Presentation only: sample after analysis without changing frame admission.
                    if preview_due:
                        if callable(preview_callback):
                            preview_callback(display_frame, current_frame_idx, total_frames)
                        if callable(preview_frame_callback):
                            preview_frame_callback(
                                {"frame": processed_frame, "metrics": dict(ui_ctx)},
                                current_frame_idx, total_frames,
                            )
                        next_preview_at = preview_now + 0.2
                age_count_flash_markers(count_flash_markers)

            elif is_finished:
                ui_ctx['is_finished'] = True
                base_frame = last_processed_frame if last_processed_frame is not None else None
                if show_window:
                    display_frame = display_composer.compose_offline(base_frame, ui_ctx)
                    cv2.imshow(window_name, display_frame)
                    cv2.waitKey(500) 
                break

            if show_window:
                delay = int(1000 / video_fps) if not is_paused else 30
                key = cv2.waitKey(delay) & 0xFF 
                if key != 255:
                    if key in [ord('q'), ord('Q')]:
                        termination_reason = "operator_quit"
                        is_finished = True 
                    elif key == ord(' '):
                        is_paused = not is_paused
                        if is_paused:
                            ui_ctx['is_paused'] = True
                            base_frame = last_processed_frame if last_processed_frame is not None else None
                            display_frame = display_composer.compose_offline(base_frame, ui_ctx)
                            cv2.imshow(window_name, display_frame)

            if generation_window is not None:
                generation_window.process_events()

        # 🚀 Destroy the window immediately after leaving the loop to prevent an apparent hang after pressing Q.
        if show_window:
            cv2.destroyAllWindows() 

        # --- Phase 3: Package and save results ---
        print("\n[Phase 3] 视频读取完毕，准备封包数据...")

        # 🛡️ Print physical-filter statistics.
        if bad_frame_count > 0:
            print(f"⚠️ 离线处理期间共跳过 {bad_frame_count} 个 bad_frame。")
        summary["bad_frame_count"] = int(bad_frame_count)
        summary["termination_reason"] = termination_reason
        unsteady_suspect = None
        if (
            save_data
            and session.steady_onset_drop_index is None
            and termination_reason == "natural_eof"
            and (show_window or callable(unsteady_review_callback))
        ):
            if callable(unsteady_review_callback):
                review_answer = unsteady_review_callback()
                unsteady_suspect = None if review_answer is None else bool(review_answer)
                if callable(should_stop) and should_stop():
                    termination_reason = "operator_stop"
                    summary["termination_reason"] = termination_reason
            elif generation_window is not None:
                unsteady_suspect = generation_window.ask_yes_no(
                    "离线稳态复核",
                    "视频结束时稳态判断器仍未放行。\n是否将当前工况标记为“未稳态可疑工况”？",
                )
        point_metadata = (
            generation_controller.close_point_metadata()
            if generation_controller is not None
            else {}
        )
        admission_evidence = {
            "vision_admission_policy_id": "transition_visual_admission_quarantine_v1",
            "vision_admission_delay_sec": float(admission_delay_sec),
            "vision_admission_clock_domain": "video_time",
            "vision_admission_release_frame_id": (
                admission_release_frame_id
                if admission_release_frame_id is not None
                else ""
            ),
            "vision_admission_release_video_time_sec": (
                admission_release_video_time
                if admission_release_video_time is not None
                else ""
            ),
            "vision_admission_suppressed_frame_count": int(
                admission_suppressed_frame_count
            ),
            "vision_admission_counting_reset_count": int(admission_reset_count),
            "vision_admission_raw_retained_from_t0": True,
            "vision_admission_ui_retained_from_t0": write_ui_video,
            "vision_admission_pressure_retained_from_t0": True,
            "structured_measurements_available_before_release": False,
            "vision_admission_engineering_limit": (
                "operator-approved delay; not a universal clearing-time claim"
            ),
        }
        point_metadata["processed_ui_video_ref"] = str(Path(out_vid_path).resolve()) if out_vid_path else ""
        point_metadata["offline_ui_video_requested"] = write_ui_video
        point_metadata.update(admission_evidence)
        point_metadata.update(transition_metadata)
        point_metadata.update(supplement_context.to_point_metadata())
        summary["vision_admission"] = {
            **visual_admission_gate.snapshot(
                admission_release_video_time
                if admission_release_video_time is not None
                else 0.0
            ),
            **admission_evidence,
        }
        summary, final_messages = session.finalize_summary(
            summary=summary,
            video_name=video_path,
            p_oil=p_oil,
            p_water=p_water,
            calibrator=calibrator,
            out_vid_path=out_vid_path,
            file_stem_prefix=data_output_stem,
            unsteady_suspect=unsteady_suspect,
            point_metadata=point_metadata,
            transition_from=transition_from,
        )
        if callable(preview_callback) and last_processed_frame is not None:
            final_ui_ctx = {**ui_ctx, "is_finished": True}
            preview_callback(
                display_composer.compose_offline(last_processed_frame, final_ui_ctx),
                int(final_ui_ctx.get("frame_current", 0)), total_frames,
            )
        if callable(preview_frame_callback) and last_processed_frame is not None:
            final_ui_ctx = {**ui_ctx, "is_finished": True}
            preview_frame_callback(
                {"frame": last_processed_frame, "metrics": final_ui_ctx},
                int(final_ui_ctx.get("frame_current", 0)), total_frames,
            )
        for message in final_messages:
            print(message)

        if supplement_context.is_formal:
            from data_module.offline_supplement_service import OfflineSupplementService

            link_result = OfflineSupplementService().link_committed_offline_point(
                supplement_context,
                writer.last_commit_result,
            )
            summary["supplement_link"] = link_result.to_dict()
            if link_result.status == "authoritative":
                print(
                    "✅ 正式离线补录已安全链接到实时数据点: "
                    f"{link_result.authoritative_path}"
                )
            else:
                print(
                    "⚠️ 离线结果已独立落盘，但实时链接未发布: "
                    f"{link_result.status} | {link_result.reason}"
                )

        if termination_reason == "operator_stop":
            summary["status"] = "stopped"
            summary["stopped_early"] = True
        return summary

    finally:
        cap.release()
        if vid_writer is not None:
            vid_writer.release()
        if show_window:
            cv2.destroyAllWindows()
        if generation_window is not None:
            generation_window.close()
        print(f"👋 视频处理结束。")

# ==========================================
# Terminal interaction entry point for single-video tests
# ==========================================
def main():
    print("========================================")
    print(" 📼 离线数据集构建器（单视频模式）")
    print("========================================")
    video_path = None
    try:
        video_path = choose_offline_video_file()
    except Exception as exc:
        print(f"⚠️ 无法打开文件选择器，将使用路径输入: {exc}")
    if video_path is None:
        pasted_path = input("请输入待处理视频的完整路径（留空取消）: ")
        try:
            video_path = normalize_offline_video_path(pasted_path)
        except OfflineVideoSelectionError as exc:
            print(f"❌ {exc}")
            return
    supplement_context = choose_offline_supplement_context(video_path)
    if supplement_context is None:
        print("已取消本次离线分析。")
        return
    formal_target_point_id = ""
    try:
        real_width = float(input("请输入主通道真实宽度（单位：微米，默认 100.0）: ") or 100.0)
        if supplement_context.is_formal:
            target = supplement_context.target
            if target is None:
                raise ValueError("正式补录上下文缺少已确认目标")
            formal_target_point_id = target.point_id
            p_oil = float(target.oil_after_mbar)
            p_water = float(target.water_after_mbar)
            transition_from = (
                (float(target.oil_before_mbar), float(target.water_before_mbar))
                if target.oil_before_mbar is not None
                and target.water_before_mbar is not None
                else None
            )
            print(
                "[正式补录] 压力身份取自已确认实时点："
                f"O {target.oil_before_mbar}->{p_oil}, "
                f"W {target.water_before_mbar}->{p_water} mbar"
            )
        else:
            p_oil = float(input("请输入本次工况的油压（单位：mbar，默认 0.0）: ") or 0.0)
            p_water = float(input("请输入本次工况的水压（单位：mbar，默认 0.0）: ") or 0.0)
            transition_from = parse_optional_pressure_pair(
                input("请输入跃迁前油压,水压（例如 90,90；未知请留空）: ")
            )
    except ValueError:
        print("❌ 检测到无效数值输入，本次离线处理未启动。")
        return

    channel_height = request_remembered_channel_height(
        str(Config.get_legacy_builder_config_path()),
        default_height_um=float(getattr(Config, "CHANNEL_HEIGHT_UM", 100.0)),
    )

    print(f"\n[设置] {GENERATION_DIRECTION_PROMPT_TITLE}")
    for option_line in GENERATION_DIRECTION_PROMPT_OPTIONS:
        print(option_line)
    junction_pos = normalize_generation_direction(input(GENERATION_DIRECTION_INPUT_PROMPT))

    process_video(
        video_path,
        output_dir=OFFLINE_DATASET_DEFAULT_DIR,
        real_width=real_width,
        channel_height=channel_height,
        p_oil=p_oil,
        p_water=p_water,
        junction_pos=junction_pos,
        transition_from=transition_from,
        pressure_transition_provenance=(
            "formal_live_target"
            if supplement_context.is_formal
            else ("operator_manual" if transition_from is not None else "unknown")
        ),
        pressure_transition_source_ref=(
            formal_target_point_id if supplement_context.is_formal else ""
        ),
        supplement_context=supplement_context,
    )

# Backend processor module only.  The operator entry is main.py.
