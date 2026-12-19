# config/system_settings.py
# -*- coding: utf-8 -*-

from config.application_paths import OFFLINE_ROOT, PRESSURE_TEMPLATES_ROOT, PRODUCT_ROOT, SETTINGS_ROOT
import os
from pathlib import Path
from typing import ClassVar


class BaseDefaults:
    CAMERA_SOURCE = ""
    CAMERA_CONFIGS = {}
    PUMP_HARDWARE_MODE = ""
    PATHS = {}
    MANUAL = {}


Defaults = BaseDefaults

class Config(Defaults):
    """
    Global runtime configuration for the microfluidic closed-loop automation system.
    Change this file to select underlying module implementations while avoiding changes to workflow
    logic where possible.
    """

    # ==========================================
    # 👁️ Vision Cartridge Configuration
    # Select the cartridge first, then select its live/offline version.
    # ==========================================
    VISION_CARTRIDGE = "legacy"



    # legacy rollback; these overrides make the actual default unambiguous.
    VISION_RECIPE_OVERRIDE = {
        "live": "hough_standard_live",
        "offline": "hough_standard_offline_replay",
    }

    # OpenCV CPU thread budget for live vision. The current Windows/OpenCV environment starts

    # alongside acquisition and display threads. Fixed-frame A/B checks confirmed that four threads
    # preserve detection, filtering, tracking, and counting while greatly reducing latency. Set 0 to retain the current OpenCV default; Offline is unaffected.
    OPENCV_LIVE_NUM_THREADS: int = 4
    OPENCV_OFFLINE_NUM_THREADS: int = 4


    # The host still applies global channel-geometry constraints and rejects the currently unsupported
    # SQUEEZED/PLUG geometry labels. Both constraints apply equally to live and offline processing.
    # Keep compatibility filtering inside the legacy detector for now, followed by the same host label gate.
    VISION_HOST_ADMISSION_FILTER = {
        "enabled": True,
        "runtime_modes": ["live", "offline"],
        "profile": "postprocessing/profiles/shape_squeeze_plug_tag_lock_v1.json",
        "disable_recipe_filter_stage": False,
        "preserve_legacy_internal_filter": True,
        "transition_note": "recipe_filter_then_global_geometry_and_squeeze_plug_lock",
    }

    # Cartridges such as Hough can retain bounded per-frame measurement diagnostics for each track. Disabled by default
    # to avoid extra point sidecars, memory use, and disk writes during production acquisition. When enabled,
    # each track remains subject to a limit, and diagnostics are saved separately for each data point.
    VISION_MEASUREMENT_DIAGNOSTICS = {
        "enabled": False,
        "max_observations_per_track": 64,
        "sidecar_filename": "measurement_observations.jsonl",
    }

    # Register all vision cartridges here.
    # The outer key identifies the cartridge family; inner entries distinguish live and offline execution paths.
    # Each path declares a default version and maps versions to actual plugin names.
    VISION_CARTRIDGE_CONFIGS = {'legacy': {'label': 'Legacy contour-based cartridge',
            'live': {'version': 'beta',
                     'plugins': {'beta': 'legacy_beta',
                                 'stable': 'legacy_stable'}},
            'offline': {'version': 'beta',
                        'plugins': {'beta': 'legacy_offline_beta',
                                    'stable': 'legacy_offline_stable'}}},
 'candidate_traditional': {'label': 'Candidate traditional live cartridges',
                           'live': {'version': 'connected_components',
                                    'plugins': {'adaptive_otsu': 'droplet_adaptive_otsu_contour',
                                                'canny_sobel_ellipse': 'droplet_canny_sobel_ellipse',
                                                'connected_components': 'droplet_connected_components',
                                                'distance_watershed': 'droplet_distance_watershed',
                                                'hough_circle': 'droplet_hough_circle'}},
                           'offline': {'version': 'connected_components',
                                       'plugins': {'adaptive_otsu': 'droplet_adaptive_otsu_contour_offline_replay',
                                                   'canny_sobel_ellipse': 'droplet_canny_sobel_ellipse_offline_replay',
                                                   'connected_components': 'droplet_connected_components_offline_replay',
                                                   'distance_watershed': 'droplet_distance_watershed_offline_replay',
                                                   'hough_circle': 'droplet_hough_circle_offline_replay'}}}}

    # Legacy fields: new code should prefer VISION_CARTRIDGE_CONFIGS and the resolution helpers.
    REALTIME_VISION_VERSION = VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["live"]["version"].upper()
    OFFLINE_VISION_VERSION = VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["offline"]["version"].upper()
    REALTIME_VISION_ALGORITHM = VISION_CARTRIDGE
    OFFLINE_VISION_ALGORITHM = VISION_CARTRIDGE
    LIVE_VISION_PLUGIN_NAME = (
        VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["live"]["plugins"][
            VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["live"]["version"]
        ]
    )
    OFFLINE_VISION_PLUGIN_NAME = (
        VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["offline"]["plugins"][
            VISION_CARTRIDGE_CONFIGS[VISION_CARTRIDGE]["offline"]["version"]
        ]
    )

    # The offline flow-state assessor still defaults to the legacy rules, but the application should not
    # hard-code them in workflow logic. Future model-based assessors should be selected here or through the corresponding helper.
    OFFLINE_STATE_ASSESSOR_NAME = "legacy_rule_based"

    # Store offline supplementary results under a separate root from live data to avoid mixing their assets.
    # This path is only the offline application's default; callers may explicitly supply another directory.
    OFFLINE_DATASET_DEFAULT_DIR = (
        str(OFFLINE_ROOT)
    )

    # ==========================================
    # 📐 Physical Measurement Cartridge
    # ==========================================
    # This cartridge does not overwrite projected geometry measured directly from microscopy images. It only adds
    # 3D volume and volume-equivalent diameter estimates with provenance and applicability declarations.
    CHANNEL_HEIGHT_UM = 100.0
    PHYSICAL_MEASUREMENT_ENABLED = True
    PHYSICAL_MEASUREMENT_CARTRIDGE = "musterd_2015_rectangular_elongated"
    PHYSICAL_MEASUREMENT_ASSUMPTIONS = {
        "channel_cross_section_profile": "rectangular_sharp_corner",
        "water_phase_wetting": "non_wetting_confirmed",

        # The following three conditions require confirmation from experimental conditions or subsequent calculations; an available formula does not establish them.
        # If unconfirmed, the cartridge returns not_applicable rather than unsupported values.
        "confinement_confirmed": False,
        "quasi_static_confirmed": False,
        "thin_film_confirmed": False,
    }

    # ==========================================
    # 🤖 Semiautomatic Pressure Sequence Entry Point (Automation Module)
    # ==========================================
    # The application still starts in MANUAL. The pressure-sequence prototype is entered only when
    # the operator presses A or clicks the UI button.
    AUTOMATION_MODULE = "pressure_sequence"

    # ==========================================
    # 🏷️ Droplet Generation State Selection and Vision Recipe Mapping
    # ==========================================




    # as explicit fallback metadata; no silent runtime fallback occurs. Mild, moderate, and severe plug states remain
    # no_applicable and enter the six-minute timed-observation path.
    DROPLET_GENERATION_STATE_SELECTOR = {
        "schema_version": "1.0.0",
        "timed_observation_sec": 6 * 60,
        # Model/cartridge preparation may take longer, but must not block the current condition indefinitely. The actual switch must
        # finish within a short VisionWorker safe frame boundary.
        "recipe_prepare_timeout_sec": 120.0,
        "recipe_activation_timeout_sec": 5.0,
        # Allow at most one old blocked constructor and one current retry to coexist, preventing unlimited growth of
        # threads and native resources when third-party model loading remains permanently blocked.
        "recipe_max_live_prepare_threads": 2,
        "states": [
            {
                "state_id": "interdigitated_boundary_sphere",
                "display_name_zh": "交错边界球状液滴",
                "short_alias": "交错球",
                "display_order": 10,
                "enabled": True,
                "mapping": {
                    "kind": "recipe",
                    "recipe_id": "hough_standard_live",
                    "offline_recipe_id": "hough_standard_offline_replay",
                    "fallback_recipe_id": "standard_series_l03_c03_live",
                    "offline_fallback_recipe_id": "processed_series_l03_c03_offline_replay",
                },
            },
            {
                "state_id": "dense_overlap_sphere",
                "display_name_zh": "高密度/重叠球状液滴",
                "short_alias": "密集重叠",
                "display_order": 20,
                "enabled": True,
                "mapping": {
                    "kind": "recipe",
                    "recipe_id": "hough_standard_live",
                    "offline_recipe_id": "hough_standard_offline_replay",
                    "fallback_recipe_id": "standard_series_l01_c01_live",
                    "offline_fallback_recipe_id": "processed_series_l01_c01_offline_replay",
                },
            },
            {
                "state_id": "dense_near_channel_width_sphere",
                "display_name_zh": "高密度且直径接近通道宽度球状液滴",
                "short_alias": "密集近壁",
                "display_order": 30,
                "enabled": True,
                "mapping": {
                    "kind": "recipe",
                    "recipe_id": "hough_standard_live",
                    "offline_recipe_id": "hough_standard_offline_replay",
                    "fallback_recipe_id": "wall_series_l02_c01_live",
                    "offline_fallback_recipe_id": "wall_series_l02_c01_offline_replay",
                },
            },
            {
                "state_id": "interdigitated_near_channel_width",
                "display_name_zh": "交错边界且直径接近通道宽度液滴",
                "short_alias": "交错近壁",
                "display_order": 40,
                "enabled": True,
                "mapping": {
                    "kind": "recipe",
                    "recipe_id": "hough_standard_live",
                    "offline_recipe_id": "hough_standard_offline_replay",
                    "fallback_recipe_id": "contour_r4_quality_sup_l04_c03_live",
                    "offline_fallback_recipe_id": "contour_r4_quality_sup_l04_c03_offline_replay",
                },
            },
            {
                "state_id": "slightly_elongated_plug",
                "display_name_zh": "轻度拉长栓状液滴",
                "short_alias": "轻度栓状",
                "display_order": 50,
                "enabled": True,
                "mapping": {"kind": "no_applicable", "recipe_id": ""},
            },
            {
                "state_id": "moderately_elongated_plug",
                "display_name_zh": "中度拉长栓状液滴",
                "short_alias": "中度栓状",
                "display_order": 60,
                "enabled": True,
                "mapping": {"kind": "no_applicable", "recipe_id": ""},
            },
            {
                "state_id": "severely_elongated_plug",
                "display_name_zh": "重度拉长栓状液滴",
                "short_alias": "重度栓状",
                "display_order": 70,
                "enabled": True,
                "mapping": {"kind": "no_applicable", "recipe_id": ""},
            },
            {
                "state_id": "positive_sample_sphere",
                "display_name_zh": "标准正样本球状液滴",
                "short_alias": "标准球",
                "display_order": 80,
                "enabled": True,
                "mapping": {
                    "kind": "recipe",
                    "recipe_id": "hough_standard_live",
                    "offline_recipe_id": "hough_standard_offline_replay",
                    "fallback_recipe_id": "wall_series_l07_c01_live",
                    "offline_fallback_recipe_id": "wall_series_l07_c01_offline_replay",
                },
            },
        ],
    }

    # After a pressure transition starts, video and pressure evidence are saved in full from t=0, but structured
    # vision measurements are not accepted for the first two seconds to avoid residual droplets from the previous pressure group. This is an engineering setting
    # for the current experimental workflow, not a validated universal clearance time.
    VISION_ADMISSION_QUARANTINE = {
        "enabled": True,
        "delay_sec": 2.0,
        "apply_live": True,
        "apply_offline": True,
    }

    # Reusable pressure-sequence template directory. Templates do not store a particular run's done/applied state;
    # the application copies the loaded template into the current run's own pressure_sequence_plan.json.
    PRESSURE_SEQUENCE_TEMPLATE_DIR = str(PRESSURE_TEMPLATES_ROOT)

    # ==========================================
    # 🧭 Platform Startup Profile
    # ==========================================
    # System-level fallback configuration for the reusable platform startup workflow. Runtime operator input takes precedence
    # over the selected profile, which takes precedence over these defaults. The default file deliberately supplies no validated
    # baseline hold duration, so that an empirical value for this platform is not mistaken for a universal conclusion.
    PLATFORM_STARTUP_PROFILE_PATH = (
        "pressure_sequence_templates/platform_startup_profiles/"
        "default_platform_startup_profile.json"
    )

    @classmethod
    def get_legacy_builder_config_path(cls) -> Path:
        return SETTINGS_ROOT / "legacy_main_builder_config.json"

    @classmethod
    def get_pressure_sequence_template_dir(cls) -> Path:
        """Return the project-owned template directory used by file pickers."""

        target = Path(str(cls.PRESSURE_SEQUENCE_TEMPLATE_DIR))
        if not target.is_absolute():
            target = PRODUCT_ROOT / target
        target.mkdir(parents=True, exist_ok=True)
        return target

    @classmethod
    def get_platform_startup_profile_path(cls) -> Path:
        """Return the configured reusable platform-startup profile path."""

        target = Path(str(cls.PLATFORM_STARTUP_PROFILE_PATH))
        if not target.is_absolute():
            target = Path(__file__).resolve().parents[1] / target
        return target

    # Do not load a template automatically by default. Set a template JSON path to reuse a template.

    # a run plan with existing steps is not overwritten by a template.
    PRESSURE_SEQUENCE_TEMPLATE_PATH = ""

    # Reminder interval for checking fluid reservoirs and consumables during a run.
    # This nonblocking UI reminder does not change state or pressure, or stop recording.
    EP_TUBE_TIME_LIMIT_SEC = 40 * 60

    # Fallback table of manual vision-tuning mappings.
    # It does not override algorithm self-description; it provides a stable manual registration point for
    # cartridges or algorithms that cannot declare their parameters, consumed through the tuning broker.
    # Current production cartridges already declare their own tuning schemas.
    # Keep this fallback only for future integrations that have not yet declared their parameters.
    VISION_TUNING_PROFILE_OVERRIDES = {}

    # ==========================================
    # 🧪 Steady-State Detector Cartridge Configuration
    # ==========================================

    # a practical starting core for subsequent real-acquisition testing, not a finalized scientific threshold.
    STEADY_STATE_CARTRIDGE = "window_streak_core"
    STEADY_STATE_CARTRIDGE_VERSION = "default"

    STEADY_STATE_CARTRIDGES = {
        "window_streak_core": {
            "cartridge_name": "window_streak_core",
            "version": "default",
            "window_size": 30,
            "dead_time_sec": 30.0,
            "timeout_sec": 300.0,
            "candidate_consecutive_windows": 3,
            "candidate_mean_delta_ratio_threshold": 0.03,
            "candidate_slope_ratio_threshold": 0.0005,


            # so use window CV as a constraint that can be computed in real time, and identify it explicitly in detector stats.
            "candidate_cv_threshold": 0.03,
            "status": "window_default_practice_core",
        },
        "legacy_cv_drift": {
            "cartridge_name": "legacy_cv_drift",
            "version": "legacy",
            "window_size": 30,
            "dead_time_sec": 30.0,
            "timeout_sec": 300.0,
            "cv_dia_threshold": 0.03,
            "drift_threshold": 0.02,
            "status": "deprecated_legacy_fallback",
        },
        "stability_candidate": {

            "alias_for": "window_streak_core",
            "cartridge_name": "stability_candidate",
            "version": "stability_alias",
            "status": "compatibility_alias_for_window_streak_core",
        },
    }

    # ==========================================
    # Optional dated evidence consumed by Qt Prepare before device construction.
    # Empty means capability remains unavailable; adapter names are not evidence.
    CAMERA_CAPABILITY_EVIDENCE_PATH = ""


    # until an operator-approved Dataset Builder chip profile is configured;
    # historical coordinates must not become a production default.
    CHIP_ROI_PREFLIGHT_ENABLED = False
    CHIP_GEOMETRY_PROFILE_PATH = ""

    # Centralize low-level parameters for all camera sources here.
    # Extend this configuration when adding a camera, rather than adding more scattered top-level constants.
    CAMERA_CONFIGS = {
        **Defaults.CAMERA_CONFIGS,
        "synthetic": {

            "width": 1024,
            "height": 768,
            "fps": 90.0,
            "output_mode": "gray",
            "pattern": "channel_droplets",
            "realtime_pacing": True,
            "droplet_count": 6,
            "speed_px_per_frame": 3.0,
        },
    }


    # FrameHub marks the source STALE if the camera delivers no new frame within this interval.
    # A frame stall only pauses recording/workflow and waits for operator recovery; it does not automatically change pump pressure.
    CAMERA_STALL_TIMEOUT_SEC = 1.0


    # the current production path. ``process_candidate`` is explicit opt-in
    # and keeps the camera adapter/COMPONENT in a spawned child with three bounded
    # latest-frame shared-memory slots; it is not yet a production default.
    ACQUISITION_EXECUTION_MODE = "thread"
    ACQUISITION_PROCESS_SHARED_SLOT_COUNT = 3
    ACQUISITION_PROCESS_STARTUP_TIMEOUT_SEC = 10.0
    ACQUISITION_PROCESS_STOP_TIMEOUT_SEC = 5.0
    ACQUISITION_PROCESS_FORCED_TERMINATE_TIMEOUT_SEC = 1.0
    ACQUISITION_PROCESS_MAX_FRAME_BYTES = 64 * 1024 * 1024
    ACQUISITION_PROCESS_INGEST_WAIT_SEC = 0.01


    # queue/fault counters remain active. Per-stage distributions and GC timing
    # are diagnostic-only and default off so normal acquisition semantics and
    # scheduling are unchanged.
    RUNTIME_OBSERVABILITY_DETAILED_ENABLED = False
    RUNTIME_OBSERVABILITY_SAMPLE_CAPACITY = 512
    RUNTIME_OBSERVABILITY_SAMPLE_EVERY = 1
    RUNTIME_HEARTBEAT_STALL_THRESHOLD_SEC = 0.25
    RUNTIME_OBSERVABILITY_GC_ENABLED = False

    # Generic live diagnostic evidence is opt-in and remains completely off in
    # ordinary runs. The diagnostic launcher enables this bounded 1 Hz JSONL
    # sidecar without changing frame selection, pacing, queues or algorithms.
    RUNTIME_DIAGNOSTIC_SIDECAR_ENABLED = False
    RUNTIME_DIAGNOSTIC_INTERVAL_SEC = 1.0
    RUNTIME_DIAGNOSTIC_QUEUE_CAPACITY = 64
    RUNTIME_DIAGNOSTIC_MAX_RECORD_BYTES = 4 * 1024 * 1024
    RUNTIME_DIAGNOSTIC_DIRECTORY_NAME = "runtime_diagnostics"
    RUNTIME_DIAGNOSTIC_PROCESS_STATS_ENABLED = True
    # Presented frames already pump HighGUI input through waitKey(1) at the
    # 25-FPS UI cadence. Avoid redundant pollKey calls between presentations;
    # native focus/move loops can otherwise block Main for seconds.
    IDLE_HIGHGUI_POLL_ENABLED = False

    LIVE_TK_UI_PROCESS_ENABLED = True
    LIVE_UI_BACKEND = "highgui"
    LIVE_TK_UI_PROCESS_START_TIMEOUT_SEC = 8.0
    LIVE_TK_UI_PROCESS_CLOSE_TIMEOUT_SEC = 3.0

    # fully occludes the application. This changes neither thread priority nor
    # the execution-speed power policy. Unsupported systems continue normally.
    WINDOWS_ALWAYS_HONOR_TIMER_RESOLUTION = True
    # Explicit diagnostic launches may request a bounded quiet run that exits
    # through the ordinary cleanup owner. Zero keeps production behavior
    # unchanged and never creates a timer in ordinary runs.
    RUNTIME_DIAGNOSTIC_AUTO_EXIT_SEC = 0.0
    # Diagnostic launcher only: inject one catchable Main-loop exception after
    # the requested elapsed time. Zero disables it. Real-pump mode rejects it.
    RUNTIME_DIAGNOSTIC_CATCHABLE_EXCEPTION_AFTER_SEC = 0.0

    # Nominal FPS of the UI recording file.
    # UI recordings support manual review; they do not target 90 FPS.
    RECORDING_FPS = 25

    # UI videos are converted to H.264 after the entire live session exits safely. Compression stays outside the per-frame
    # acquisition, vision, and recording paths, so it does not compete for real-time throughput during the experiment. Transcoding strictly
    # preserves the UI video's own 25 FPS; it does not represent it as the roughly 90 FPS RAW-live stream.
    # Live recording only enqueues completed UI videos. Compression is owned by
    # tools/process_ui_video_queue.py and never runs in the main exit path.
    UI_VIDEO_POST_COMPRESSION_ENABLED = True
    UI_VIDEO_POST_COMPRESSION_CRF = 24
    UI_VIDEO_POST_COMPRESSION_PRESET = "medium"
    UI_VIDEO_POST_COMPRESSION_THREADS = 1

    # ==========================================
    # 🎥 RAW-live Normal Recording Configuration
    # ==========================================
    # Target write FPS for RawRecordWorker.
    # This is the target RAW-live video container FPS, not the camera COMPONENT FPS.
    RAW_LIVE_RECORDING_FPS = 90.0

    # AVI + MJPG is recommended for RAW-live.
    # MJPG compresses individual frames and is better suited than mp4v to subsequent frame-by-frame vision inspection.
    RAW_LIVE_RECORDING_CODEC = "MJPG"

    # Size of the internal RawRecordWorker write queue.
    # One 1024x768 grayscale frame is approximately 0.75 MB; 512 frames occupy about 384 MB.
    RAW_LIVE_RECORDING_QUEUE_SIZE = 512

    # Whether RAW-live strictly preserves the original frame dimensions.
    # True prevents silent resizing; mismatched dimensions are recorded as rejected/dropped.
    RAW_LIVE_STRICT_SIZE = True


    # ==========================================
    # ⚙️ Other Reserved Configuration
    # ==========================================
    # Canonical declarative adapter selection. PUMP_HARDWARE_MODE remains only
    # as an explicit REAL/SIMULATED compatibility input for older launchers.
    PRESSURE_ADAPTER_ID = ""
    PRESSURE_ADAPTER_COMPONENT_PATHS: ClassVar[dict[str, str]] = {
        **Defaults.PATHS,
        "simulated_pressure": "",
    }
    PRESSURE_CAPABILITY_EVIDENCE_PATH = ""
    # Explicit per-pump/per-channel pulse preferences. None means unconfigured,
    # never permission to reuse the legacy U/I pulse defaults. Operator values
    # live under the selected settings root, not in this Python source file.
    PRESSURE_MANUAL_SETTINGS_FILE = "pressure_manual_settings.json"
    PRESSURE_MANUAL_CONFIGS: ClassVar[dict[str, dict]] = {
        # devices[discovered_device_id] = {identity: binding_identity(...),
        # channels: {role: {increment_mbar: approved_value, duration_sec: approved_value}}}
        # Empty registration deliberately leaves every pulse unconfigured.
        **Defaults.MANUAL,
        "simulated_pressure": {"devices": {}},
    }
    PUMP_SMOOTHNESS = 15
    # With an established liquid path, connecting or mapping a pump must not zero pressure automatically; X retains forced emergency zeroing with a second operator confirmation.
    PUMP_ZERO_ON_CONNECT = False
    # Only approximate near-zero measured pressure as a UI control target; never rewrite raw telemetry.
    PUMP_INITIAL_TARGET_ZERO_SNAP_MBAR = 1.0
    # The post-warmup physical-zero gate is separate from normal pressure-arrival admission: both channels must continuously read near zero,
    # otherwise startup fails closed instead of locking residual warmup pressure as the runtime target.
    PUMP_WARMUP_ZERO_TOLERANCE_MBAR = 1.0
    PUMP_WARMUP_ZERO_SAMPLING_HZ = 2.0
    PUMP_WARMUP_ZERO_CONSECUTIVE_SAMPLES = 10
    PUMP_WARMUP_ZERO_TIMEOUT_SEC = 180.0
    SIMULATED_PUMP_CHANNEL_COUNT = 4

    # The run-wide two-phase pressure trace is independent of camera FPS and the recording lifecycle of individual points.

    PRESSURE_TELEMETRY_SAMPLING_HZ = 2.0

    # Pressure-target convergence gate: checks sustained arrival of measured pump pressure, not droplet steady state.
    # Both measured pressures require 10 consecutive new samples at 2 Hz, each within +/-4 mbar of its target.
    PRESSURE_READY_SAMPLING_HZ = 2.0
    PRESSURE_READY_CONSECUTIVE_SAMPLES = 10
    PRESSURE_READY_TOLERANCE_MBAR = 4.0
    PRESSURE_TRANSITION_TIMEOUT_SEC = 180.0

    # X always forces emergency zeroing; controlled endings such as G use the fallback baseline defined here.
    # This value is an empirical setting for the current system, not a universal physical constant across chips or platforms.
    CONTROLLED_STOP_RETURN_BASIS_MBAR = (60.0, 60.0)

    # At startup, the operator may enter a narrower pressure envelope for the current run only.
    # If left blank, only the global safety lock based on hardware range times the safety factor applies.
    PUMP_RUN_PRESSURE_ENVELOPE_PROMPT_ENABLED = True

    # Pump hardware safety lock.
    # At runtime, first query the hardware range of the current pump channel, then use
    # hardware maximum pressure times the safety factor as the highest target pressure the software may issue.
    # This does not establish chip or tubing safety; it only prevents commands from approaching the pump channel's range limit.
    PUMP_PRESSURE_SAFETY_ENABLED = True
    PUMP_PRESSURE_SAFETY_FACTOR = 0.80

    # A simulated pump has no physical hardware range to query, so this deterministic range supports hardware-free tests.
    SIMULATED_PUMP_PRESSURE_RANGE_MBAR = (0.0, 1000.0)
    # LLM_AGENT_BACKEND = "GEMINI_PRO"

    @classmethod
    def get_camera_config(cls, source_name=None):
        # Return a copy of the selected camera source configuration so callers cannot modify global settings directly.
        source_key = str(source_name or cls.CAMERA_SOURCE).strip().lower()
        configs = getattr(cls, "CAMERA_CONFIGS", {})
        config = configs.get(source_key, {})
        return dict(config) if isinstance(config, dict) else {}

    @classmethod
    def get_pressure_sequence_template_path(cls):
        # Return the operator's preset pressure-sequence template path; an empty string starts this run with an empty plan.
        value = str(getattr(cls, "PRESSURE_SEQUENCE_TEMPLATE_PATH", "") or "").strip()
        return value or None

    @classmethod
    def get_steady_state_cartridge_config(cls, cartridge_name=None):
        # Return a copy of the steady-state detector cartridge configuration, merging alias parameters into the target cartridge parameters.
        cartridge_key = str(
            cartridge_name or getattr(cls, "STEADY_STATE_CARTRIDGE", "window_streak_core")
        ).strip().lower()
        cartridges = getattr(cls, "STEADY_STATE_CARTRIDGES", {})
        if cartridge_key not in cartridges:
            available = ", ".join(sorted(cartridges.keys())) or "<none>"
            raise ValueError(
                f"Unknown STEADY_STATE_CARTRIDGE: {cartridge_key}. Available: {available}"
            )

        raw_config = cartridges[cartridge_key]
        config = dict(raw_config) if isinstance(raw_config, dict) else {}
        alias_for = str(config.get("alias_for", "") or "").strip().lower()
        if alias_for:
            if alias_for not in cartridges:
                raise ValueError(
                    f"Unknown steady-state cartridge alias target: {alias_for}"
                )
            base = dict(cartridges[alias_for])
            base.update(config)
            config = base

        config["cartridge_name"] = cartridge_key
        config["profile_name"] = cartridge_key
        return config

    @classmethod
    def get_vision_cartridge_config(cls, cartridge_name=None):
        # Return the current cartridge-family configuration; reject invalid names explicitly instead of silently falling back.
        cartridge_key = str(cartridge_name or cls.VISION_CARTRIDGE).strip().lower()
        configs = getattr(cls, "VISION_CARTRIDGE_CONFIGS", {})
        if cartridge_key not in configs:
            available = ", ".join(sorted(configs.keys())) or "<none>"
            raise ValueError(
                f"Unknown VISION_CARTRIDGE: {cartridge_key}. Available: {available}"
            )
        config = configs[cartridge_key]
        return dict(config) if isinstance(config, dict) else {}

    @classmethod
    def get_live_vision_plugin_name(cls):
        # Resolve the vision plugin name to load in the live application.
        return cls._resolve_vision_plugin_name(mode="live")

    @classmethod
    def get_live_vision_recipe_id(cls):
        # recipe ID currently preserves historical plugin strings as aliases.
        return cls._resolve_vision_recipe_id(mode="live")

    @classmethod
    def get_offline_vision_plugin_name(cls):
        # Resolve the vision plugin name to load in the offline analysis application.
        return cls._resolve_vision_plugin_name(mode="offline")

    @classmethod
    def get_offline_vision_recipe_id(cls):
        return cls._resolve_vision_recipe_id(mode="offline")

    @classmethod
    def get_live_vision_version(cls):
        # Return the selected live-path version label for the UI and logs.
        return cls._resolve_vision_version(mode="live")

    @classmethod
    def get_offline_vision_version(cls):
        # Return the selected offline-path version label.
        return cls._resolve_vision_version(mode="offline")

    @classmethod
    def _resolve_vision_plugin_name(cls, mode):
        # Two-stage resolution:
        # 1. Find the current cartridge family.
        # 2. Use the version in live/offline mode to obtain the final plugin name.
        cartridge = cls.get_vision_cartridge_config()
        mode_config = cartridge.get(mode, {})
        if not isinstance(mode_config, dict):
            raise ValueError(f"Vision cartridge mode config must be dict: {mode}")

        version = str(mode_config.get("version", "")).strip().lower()
        plugins = mode_config.get("plugins", {})
        if not isinstance(plugins, dict):
            raise ValueError(f"Vision cartridge plugins must be dict: {mode}")
        if version not in plugins:
            available = ", ".join(sorted(plugins.keys())) or "<none>"
            raise ValueError(
                f"Unknown {mode} vision version: {version}. Available: {available}"
            )
        return str(plugins[version])

    @classmethod
    def _resolve_vision_recipe_id(cls, mode):
        override = getattr(cls, "VISION_RECIPE_OVERRIDE", {}).get(mode)
        if override is not None and str(override).strip():
            return str(override).strip()
        return cls._resolve_vision_plugin_name(mode)

    @classmethod
    def _resolve_vision_version(cls, mode):
        # Return uppercase version labels for compatibility with historical UI and log conventions.
        cartridge = cls.get_vision_cartridge_config()
        mode_config = cartridge.get(mode, {})
        if not isinstance(mode_config, dict):
            raise ValueError(f"Vision cartridge mode config must be dict: {mode}")
        return str(mode_config.get("version", "")).strip().upper()
