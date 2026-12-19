"""Headless production runtime owned by the eight-page DatasetBuilder frontend."""

from __future__ import annotations

import time
import threading
from collections import deque
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6 import QtCore

from automation_module import create_auto_module
from automation_module.droplet_generation_state import DropletGenerationStateSelector
from automation_module.steady_state import create_steady_state_cartridge
import os
from config import Config, get_live_vision_recipe_id
from data_module.calibration_snapshot_store import CalibrationSnapshotStore
from data_module.dataset_writer import DatasetWriter
from hardware_module.live_pump_runtime_policy import LivePumpRuntimePolicy
from hardware_module.pump_factory import configure_pump_channels
from hardware_module.pump_transition_manager import PumpTransitionManager
from measurement_module import build_physical_measurement_runtime_config
from quality_module.post_commit_listener import BackgroundQcPostCommitListener
from recording_module.video_recorder import VideoRecorder
from runtime_module.async_video_recorder_adapter import AsyncVideoRecorderAdapter
from runtime_module.calibration_workspace import CalibrationWorkspace
from runtime_module.deferred_ui_video_compressor import DeferredUiVideoCompressor
from runtime_module.dual_recording_transaction import DualRecordingStartTransaction
from runtime_module.live_flow_controller import (
    COMPLETION_STEADY_STATE,
    STATE_AUTO_SEQUENCE_PREVIEW,
    STATE_AUTO_RECOVERY_REQUIRED,
    STATE_CALIBRATING,
    STATE_CAMERA_ERROR,
    STATE_CONFIRM_BALANCE,
    STATE_CONFIRM_CALIBRATION,
    STATE_MANUAL_BALANCE,
    STATE_MANUAL_CAPTURE_READY,
    STATE_MANUAL_RECORDING,
    STATE_OPERATOR_FINALIZING,
    STATE_PROMPT_NEXT,
    STATE_PUMP_ERROR,
    STATE_RECORDING_STEADY,
    STATE_STARTUP_BASIS_HOLD,
    STATE_WAIT_HARDWARE,
    STATE_WAIT_MICRO_STEADY,
    LiveFlowController,
)
from runtime_module.live_frame_consumer import LiveFrameConsumer
from runtime_module.live_runtime_lifecycle import (
    LiveLifecycleState,
    LiveRuntimeLifecycleService,
)
from runtime_module.live_runtime_status import (
    collect_live_runtime_status,
    current_recording_health_status,
)
from runtime_module.live_session_builder import LiveRunRequest, LiveSessionBuilder
from runtime_module.live_tick_phases import LiveTickPhases
from runtime_module.live_ui_event_boundary import dispatch_named_methods
from runtime_module.offline_execution import LeaseMode
from runtime_module.presentation_helpers import (
    age_count_flash_markers,
    collect_count_flash_markers_from_result,
    measurement_display_from_result,
    snapshot_count_flash_markers,
)
from runtime_module.pressure_channel_mapping import PressureChannelMappingSelection
from runtime_module.pressure_telemetry import (
    LivePumpPressureTelemetrySource,
    RunPressureTelemetryRecorder,
    SimulatedPressureTelemetrySource,
)
from runtime_module.raw_record_worker import RawRecordWorker
from runtime_module import route_timing_trace
from runtime_module.storage_protection import StorageWriteError, retry_recorder_metadata
from runtime_module.run_receipt_evidence import collect_run_receipt_evidence
from runtime_module.runtime_builder import AcquisitionRuntime
from runtime_module.runtime_observability import MainLoopObservability, StageMetrics
from runtime_module.desktop_production_bridge import ProductionLiveRunSnapshotBuilder
from runtime_module.terminal_receipt import (
    ArtifactDeclaration,
    TerminalKind,
    TerminalReceiptSession,
)
from runtime_module.timeline_synchronizer import TimelineSynchronizer
from runtime_module.ui_context_builder import build_live_ui_context
from runtime_module.vision_host_capabilities import collect_vision_host_capabilities
from runtime_module.vision_recipe_dispatcher import VisionRecipeDispatcher
from runtime_module.vision_worker import VisionWorker
from ui_module import DisplayComposer, render_vision_result_for_display
from ui_module.frame_image import frame_to_qimage as _frame_to_qimage, recording_bgr
from vision_module.calibration.channel_calibrator import ChannelCalibrator
from vision_module.core.plugin_readiness import (
    ASSET_BLOCKED,
    CONSTRUCTION_FAILED,
    DEPENDENCY_BLOCKED,
    preflight_plugin_instance,
)
from vision_module.core.plugin_runtime_config import build_runtime_plugin_config

FLOW_ACTIONS = {
    "cancel_operator_covers",
    "restore_run_preparation",
    "set_status_message",
    "submit_operator_finalize_tag",
    "submit_emergency_stop_reason",
    "select_generation_state",
    "confirm_generation_state_selection",
    "cancel_generation_state_switch",
    "open_early_finalize_cover",
    "close_early_finalize_cover",
    "request_operator_early_finalize",
    "retry_operator_finalize_persistence",
    "open_timed_fallback_cover",
    "close_timed_fallback_cover",
    "request_operator_timed_observation",
    "confirm_current_sequence_step",
    "start_manual_capture_from_ui",
    "request_calibration_workspace",
    "confirm_calibration_from_ui",
    "cancel_calibration_from_ui",
    "terminate_sequence",
    "arm_emergency_stop",
    "request_emergency_stop",
}
REQUIRED_FLOW = FLOW_ACTIONS - {
    "cancel_operator_covers",
    "set_status_message",
    "close_early_finalize_cover",
    "close_timed_fallback_cover",
}
EDITOR_ACTIONS = {
    "load_template",
    "flush",
    "confirm_startup_basis",
    "confirm_manual_priming",
    "set_auto_advance_enabled",
    "update",
}

class ProductionRuntimeService:
    """Own one production object graph and project it into the eight-page shell."""

    def __init__(self, frontend: Any) -> None:
        self.frontend = frontend
        self.shell = frontend.shell
        self.cleanup_guard = LiveRuntimeLifecycleService()
        self.run_request: LiveRunRequest | None = None
        self.terminal_receipt_session: TerminalReceiptSession | None = None
        self.terminal_observer: Any = None
        self.trace_activity_id = ''
        self._last_trace_health = 0.0
        self.final_terminal_evidence: dict[str, Any] | None = None
        self.flow: LiveFlowController | None = None
        self.template_queue = None
        self.camera: Any | None = None
        self.frame_hub: Any | None = None
        self.pump: Any | None = None
        self.vision_worker: Any | None = None
        self.recorder_ui: Any | None = None
        self.recorder_raw: Any | None = None
        self.auto_module: Any | None = None
        self.editor_service: Any | None = None
        self.snapshot_builder: ProductionLiveRunSnapshotBuilder | None = None
        self.raw_frame: Any | None = None
        self.assembled = False
        self.owns_resources = False
        self._closed = False
        self._in_tick = False
        self._latest_frame_poll: Any | None = None
        self._pending_presentation: tuple[Any, dict[str, Any]] | None = None
        self._last_panel_publish = 0.0
        self._timings = StageMetrics(
            ("frame_poll_ms", "flow_ms", "presentation_ms", "live_record_render_ms", "snapshot_ms", "tick_ms",
             "host_dispatch_interval_ms", "host_dispatch_ms", "host_before_tick_ms",
             "host_manual_ms", "host_cleaning_ms", "host_presentation_ms", "host_activity_ms"),
            enabled=True, sample_capacity=128, sample_every=8,
        )
        self._live_lease = None
        self._admission_lease = None
        self._overlay_proven = False
        self.display_frame_id: int | None = None
        self.display_result_frame_id: int | None = None
        self._cached_metrics = {
            "total_count": 0,
            "recent_mean_value": 0.0,
            "recent_std_value": 0.0,
            "measurement_unit": "px",
            "scale_um_per_px": None,
            "recent_hz": 0.0,
        }
        self._cached_current_tag = ""
        self._measurement_point_id: str | None = None
        self._measurement_frame_id: int | None = None
        self._measurement_generation: int | None = None
        self._measurement_accepted = False
        self._cached_host_vision: dict[str, Any] = {}
        self._cached_runtime_status: dict[str, Any] = {}
        self._last_status_sample: float | None = None
        self._count_flash_markers: list[Any] = []
        self._seen_flash_keys: deque[Any] = deque(maxlen=256)
        self._ep_notice_visible = False
        self.manual_pressure = None
        self.liquid_chain = None
        self.interruption_reason = ''
        self._channel_shutdown_requested = False
        self._recording_start_depth = 0
        self.storage_guard = None
        self.storage_fault = ''
        self._pending_queue_save = False
        self._storage_point_aborted = False
        self.storage_evidence_errors = []
        self._storage_finalize_attempted = False
        self._storage_retained_flow = None
        self._storage_terminal_pending = False
        self._storage_owner_thread = threading.get_ident()
        self._pending_storage_failure = None
        self.end_phase = 'idle'
        self.end_error = ''
        self.end_evidence: dict[str, Any] = {}
        self._recording_end_fault = ""
        self._end_recording_finalized = False
        self._end_recording_result: dict[str, Any] | None = None
        self._end_point_interrupted = False
        self._end_drain_started = 0.0
        self._ep_notice_next_due = 0.0
        self._ep_notice_text = "Runtime check: 40 min elapsed. Check reservoir."

    @property
    def closed(self) -> bool:
        return self._closed

    @staticmethod
    def _zero_owned_channels(pump, mapping):
        """A confirmed zero must never be followed by a positive landing step."""
        import math
        failures = []
        owned = dict(mapping)
        owned.update(getattr(pump, 'active_channels', {}) or {})
        validate = getattr(pump, 'validate_pressure_readback', None)
        for name in owned:
            try:
                pump.set_pressure(name, 0.0)
            except Exception as exc:
                failures.append(f'{name}: {exc}')
        for name in owned:
            try:
                actual = float(pump.get_pressure(name))
                if callable(validate):
                    validate(name, actual)
                if not math.isfinite(actual) or abs(actual) > float(Config.PUMP_WARMUP_ZERO_TOLERANCE_MBAR):
                    raise RuntimeError('valid zero readback not confirmed')
            except Exception as exc:
                failures.append(f'{name}: {exc}')
        if failures:
            raise RuntimeError('; '.join(failures))

    def assemble(self, **kwargs: Any) -> None:
        """Adopt discovered devices before any fallible assembly work."""
        if self.assembled or self.owns_resources or self._closed:
            raise RuntimeError("production resources must be closed before assembly")
        host = getattr(self.frontend, "runtime_host", None)
        self.storage_guard = getattr(host, "storage_guard", None)
        self.camera = kwargs["camera_source"]
        self.frame_hub = kwargs["frame_hub"]
        self.pump = kwargs["pump"]
        self.owns_resources = True
        runtime = AcquisitionRuntime(
            frame_source=kwargs["camera_source"], frame_hub=self.frame_hub, raw_record_worker=None,
        )
        runtime.adopt_already_started()
        self.cleanup_guard.set_pump(self.pump)
        mapping = kwargs.get("mapping")
        if mapping:
            self.cleanup_guard.pump_shutdown = lambda: self._zero_owned_channels(self.pump, mapping)
        self.cleanup_guard.set_runtime(runtime)
        try:
            self._verify_live_lease(kwargs.pop("live_lease", None))
            self._assemble(**kwargs)
        except Exception as exc:
            try:
                self.safe_close()
            except Exception as cleanup_error:  # noqa: BLE001 - preserve assembly failure and cleanup evidence
                exc.add_note(f"Assembly cleanup pending: {cleanup_error}")
            raise

    def _assemble(
        self,
        *,
        camera_source: Any,
        frame_hub: Any,
        pump: Any,
        camera_selection: Any,
        pressure_selection: Any,
        mapping: Mapping[str, int],
        channel_configuration: Any,
        template_path: str,
        output_dir: str,
        channel_width_um: float,
        channel_height_um: float,
        generation_direction: str,
        simulated: bool,
        pressure_envelope_mbar: tuple[float, float] | None = None,
        confirmed_analysis_roi: dict[str, Any] | None = None,
        experiment_identity: Mapping[str, str] | None = None,
    ) -> None:
        if self.assembled:
            raise RuntimeError("production runtime is already assembled")
        from config.user_storage import writable_path
        output = writable_path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        self.pump = pump
        configure_pump_channels(pump, dict(mapping), initialize_to_zero=False)
        if pressure_envelope_mbar is not None:
            setter = getattr(pump, "set_run_pressure_envelope", None)
            if not callable(setter):
                raise RuntimeError("pressure controller cannot enforce the confirmed run envelope")
            if setter(*pressure_envelope_mbar, source="prepare_confirmation") is False:
                raise RuntimeError("pressure controller rejected the confirmed run envelope")
        preview_size = tuple(getattr(Config, "PREVIEW_SIZE", (1024, 768)))
        run_request = LiveRunRequest(
            channel_width_um=float(channel_width_um),
            channel_height_um=float(channel_height_um),
            generation_direction=str(generation_direction),
            output_dir=str(output),
            pump_mode="SIMULATED" if simulated else "LIVE READBACK",
            diagnostic_auto_exit_sec=0.0,
            diagnostic_catchable_exception_sec=0.0,
            idle_highgui_poll_enabled=False,
            isolated_tk_ui_enabled=False,
            acquisition_execution_mode="thread",
            record_target_count=int(getattr(Config, "RECORD_TARGET_COUNT", 150)),
            ep_tube_time_limit_sec=int(getattr(Config, "EP_TUBE_TIME_LIMIT_SEC", 40 * 60)),
            recording_fps=float(getattr(Config, "RECORDING_FPS", 25)),
            preview_size=(preview_size[0], preview_size[1]),
            camera_adapter_selection=camera_selection,
            pressure_adapter_selection=pressure_selection,
            chip_main_roi_rect=(tuple(confirmed_analysis_roi["rect"]) if confirmed_analysis_roi else None),
        ).with_pump_selection(dict(mapping), pressure_envelope_mbar)
        self.run_request = run_request
        started_local = datetime.now().astimezone()
        terminal = TerminalReceiptSession(
            str(output),
            endpoint_scope="seven-route production session through resource cleanup",
            planned_phases=("admission", "hardware_startup", "acquisition", "live_operation", "finalization"),
            started_utc=datetime.now(timezone.utc).isoformat(),
            started_local=started_local.isoformat(),
            local_timezone=str(started_local.tzname() or ""),
            started_monotonic=time.monotonic(),
            run_id="db-production-live",
        )
        self.terminal_receipt_session = terminal
        self.cleanup_guard.set_terminal_receipt_session(terminal)
        terminal.complete_phase("admission", stage="prepare_confirmed")
        session_builder = LiveSessionBuilder(self.cleanup_guard, run_request)
        self.cleanup_guard.set_pump(pump)
        recorder_raw = RawRecordWorker(
            frame_hub=frame_hub,
            output_dir=str(output),
            default_resize_policy="strict",
            write_metadata=True,
            name="RAWLiveWorker",
        )
        runtime = self.cleanup_guard.runtime
        runtime.raw_record_worker = recorder_raw
        session_builder.claim_resource("runtime", runtime, lambda _value: None)
        session_builder.claim_resource(
            "recorder_raw",
            recorder_raw,
            lambda value: self.cleanup_guard.set_recording_resources(recorder_raw=value),
        )
        self.cleanup_guard.adopt_started_acquisition()
        terminal.complete_phase("hardware_startup", stage="acquisition_runtime_started")
        terminal.complete_phase("acquisition", stage="frame_acquisition_started")
        self.camera = camera_source
        self.frame_hub = frame_hub
        self.recorder_raw = recorder_raw
        from automation_module.sequences.pressure_channel_configuration import legacy_oil_water_configuration
        generic_channels = not legacy_oil_water_configuration(channel_configuration)
        source_type = SimulatedPressureTelemetrySource if simulated else LivePumpPressureTelemetrySource
        telemetry_source = source_type(pump, channels=tuple(mapping) if generic_channels else None)
        telemetry_recorder = session_builder.build_resource(
            "pressure_telemetry_recorder",
            RunPressureTelemetryRecorder,
            self.cleanup_guard.set_pressure_telemetry_recorder,
            str(output),
            sampling_hz=float(getattr(Config, "PRESSURE_TELEMETRY_SAMPLING_HZ", 2.0)),
            channel_configuration=channel_configuration.to_dict() if generic_channels else None,
            physical_channels=dict(mapping) if generic_channels else None,
        )
        terminal.update_run_id(telemetry_recorder.run_id)
        terminal.declare_artifact(
            ArtifactDeclaration("pressure_trace", str(telemetry_recorder.path), producer_state="unconfirmed")
        )
        if generic_channels:
            terminal.declare_artifact(ArtifactDeclaration("channel_pressure_trace", str(telemetry_recorder.channel_path), producer_state="unconfirmed"))
            terminal.declare_artifact(ArtifactDeclaration("channel_pressure_commands", str(telemetry_recorder.path.with_name('channel_commands_v1.jsonl')), producer_state="unconfirmed"))
        pump_runtime_policy = LivePumpRuntimePolicy(
            telemetry_source=telemetry_source,
            telemetry_recorder=telemetry_recorder,
            pressure_ready_sample_interval_sec=(
                1.0 / max(0.1, float(getattr(Config, "PRESSURE_READY_SAMPLING_HZ", 2.0)))
            ),
        )
        timeline_synchronizer = TimelineSynchronizer(
            str(output),
            run_id=telemetry_recorder.run_id,
            pressure_samples_provider=telemetry_recorder.get_samples,
            pressure_window_provider=telemetry_recorder.get_causal_samples,
            pressure_trace_ref=telemetry_recorder.trace_ref,
        )
        calibrator = ChannelCalibrator(
            real_width_um=run_request.channel_width_um,
            junction_pos=run_request.generation_direction,
        )
        calibration_workspace = CalibrationWorkspace(
            calibrator,
            CalibrationSnapshotStore(run_request.output_dir),
            frame_binding=confirmed_analysis_roi,
        )
        live_plugin_config = build_runtime_plugin_config(
            junction_pos=run_request.generation_direction,
            plugin_config={
                "confirmed_analysis_roi": confirmed_analysis_roi,
                "physical_measurement": build_physical_measurement_runtime_config(
                    Config,
                    run_request.channel_height_um,
                )
            },
        )
        vision_worker = session_builder.build_resource(
            "vision_worker",
            VisionWorker.create_transactional,
            self.cleanup_guard.set_vision_worker,
            frame_hub=frame_hub,
            plugin_name=get_live_vision_recipe_id(),
            plugin_config=live_plugin_config,
            plugin_runtime_mode="live",
            calibrator=calibrator,
        )
        preflight = preflight_plugin_instance(vision_worker.plugin)
        if preflight.get("status") in {ASSET_BLOCKED, DEPENDENCY_BLOCKED, CONSTRUCTION_FAILED}:
            raise RuntimeError(
                "current live vision cartridge cannot start: "
                f"{preflight.get('status')} | {preflight.get('reason')}"
            )
        vision_worker.start()
        self.vision_worker = vision_worker
        from automation_module.production_experience import load as load_experience, selector_config
        experience_document = load_experience(self.shell.settings, Config.DROPLET_GENERATION_STATE_SELECTOR)
        generation_state_selector = DropletGenerationStateSelector.from_config(
            selector_config(Config.DROPLET_GENERATION_STATE_SELECTOR, experience_document)
        )
        vision_recipe_dispatcher = session_builder.build_resource(
            "vision_recipe_dispatcher",
            VisionRecipeDispatcher,
            lambda value: self.cleanup_guard.set_generation_state_resources(dispatcher=value),
            vision_worker,
            plugin_config=live_plugin_config,
        )
        detector_config = Config.get_steady_state_cartridge_config()
        detector_cartridge = detector_config.pop("cartridge_name", "window_streak_core")
        detector = create_steady_state_cartridge(detector_cartridge, **detector_config)
        physical_settings = build_physical_measurement_runtime_config(Config, run_request.channel_height_um)
        qc_listener = BackgroundQcPostCommitListener()
        from data_module.write_retry_policy import FailFastWriteRetryPolicy
        from runtime_module.manual_pressure_pulse import keyboard_binding_snapshot
        from data_module.algorithm_provenance import algorithm_snapshot
        writer = session_builder.build_resource(
            "writer",
            DatasetWriter,
            lambda value: self.cleanup_guard.set_recording_resources(writer=value),
            output_dir=run_request.output_dir,
            retry_policy=FailFastWriteRetryPolicy(),
            run_id=telemetry_recorder.run_id,
            run_metadata={
                **({"simulation": True, "source_mode": "db_demo"} if os.getenv("DB_DEMO") == "1" else {}),
                "experiment_identity": dict(experiment_identity or {}),
                "actual_algorithm": algorithm_snapshot(vision_worker.plugin),
                "algorithm_version": str(getattr(vision_worker.plugin, "plugin_version", "")),
                **({'pressure_data_profile':'channels-v1', 'pressure_channel_configuration':channel_configuration.to_dict(),
                    'physical_pressure_channels':dict(mapping), 'channel_pressure_trace_ref':telemetry_recorder.channel_trace_ref,
                    'pressure_keyboard_bindings':keyboard_binding_snapshot(mapping),
                    'channel_command_ref':str(Path(telemetry_recorder.trace_ref).with_name('channel_commands_v1.jsonl'))}
                   if generic_channels else {}),
                "algorithm_cartridge_id": str(
                    getattr(vision_worker.plugin, "plugin_name", get_live_vision_recipe_id())
                ),
                "channel_height_um": run_request.channel_height_um,
                "pressure_trace_ref": telemetry_recorder.trace_ref,
                "channel_cross_section_profile": physical_settings.get(
                    "channel_cross_section_profile", "rectangular_sharp_corner"
                ),
            },
            commit_observer=qc_listener,
        )
        terminal.declare_artifact(
            ArtifactDeclaration("dataset_index", str(writer.index_file), producer_state="unconfirmed")
        )
        ui_video_compressor = DeferredUiVideoCompressor(
            enabled=bool(getattr(Config, "UI_VIDEO_POST_COMPRESSION_ENABLED", True)),
            crf=int(getattr(Config, "UI_VIDEO_POST_COMPRESSION_CRF", 24)),
            preset=str(getattr(Config, "UI_VIDEO_POST_COMPRESSION_PRESET", "medium")),
            threads=int(getattr(Config, "UI_VIDEO_POST_COMPRESSION_THREADS", 1)),
            queue_path=Path(run_request.output_dir) / "ui_video_postprocessing_queue.json",
        )
        recorder_ui = session_builder.build_resource(
            "recorder_ui",
            AsyncVideoRecorderAdapter,
            lambda value: self.cleanup_guard.set_recording_resources(recorder_ui=value),
            output_dir=run_request.output_dir,
            default_resize_policy="resize",
            write_metadata=True,
            name="UIWriter",
            presentation_clock=True,
            completed_callback=ui_video_compressor.enqueue,
        )
        self.recorder_ui = recorder_ui
        recorder_buffer = VideoRecorder(
            output_dir=run_request.output_dir,
            default_resize_policy="strict",
            write_metadata=True,
        )
        display_composer = DisplayComposer(canvas_width=1500, canvas_height=900, panel_width=380)
        ui_record_size = display_composer.get_output_size()
        auto_module = create_auto_module(getattr(Config, "AUTOMATION_MODULE", "unavailable"))
        configure_output_dir = getattr(auto_module, "configure_output_dir", None)
        if callable(configure_output_dir):
            configure_output_dir(
                run_request.output_dir,
                template_path=template_path or None,
                start_new_run=True,
                pressure_trace_reference=telemetry_recorder.trace_ref,
            )
        self.auto_module = auto_module
        def receipt_evidence():
            evidence = collect_run_receipt_evidence(
                auto_module=auto_module, output_dir=run_request.output_dir,
                dataset_run_id=telemetry_recorder.run_id)
            evidence['pressure_execution']['live_end'] = dict(self.end_evidence)
            return evidence
        terminal.set_run_evidence_provider(receipt_evidence)
        def get_camera_info() -> dict[str, Any]:
            info = camera_source.get_info()
            if not isinstance(info, dict):
                raise TypeError("camera get_info must return a dict")
            return info

        def get_raw_frame_size_safe(fallback_frame: Any) -> tuple[int, int]:
            getter = getattr(camera_source, "get_frame_size", None)
            if callable(getter):
                try:
                    raw_size = getter()
                    if isinstance(raw_size, (tuple, list)) and len(raw_size) == 2 and int(raw_size[0]) > 0 and int(raw_size[1]) > 0:
                        return (int(raw_size[0]), int(raw_size[1]))
                except Exception:
                    pass
            height, width = fallback_frame.shape[:2]
            return (int(width), int(height))

        def prepare_point_media(directory=None):
            if self.storage_guard is not None:
                self.storage_guard.require_recording([run_request.output_dir, directory or writer.seq_dir])
            if directory is None and not writer.current_point_metadata.get('point_path'):
                raise RuntimeError('A point must be reserved before recording starts')
            directory = Path(directory) if directory is not None else Path(writer.seq_dir) / 'media'
            directory.mkdir(exist_ok=True)
            for recorder in (recorder_ui, recorder_raw):
                if recorder.is_recording or getattr(recorder, 'writer', None) is not None:
                    raise RuntimeError('Previous recording still owns the writer')
                recorder.output_dir = directory

        def admitted_recording_start(start):
            from functools import wraps
            @wraps(start)
            def guarded(*args, **kwargs):
                host = self.frontend.runtime_host
                host.require_stop_reason_clear()
                self._recording_start_depth = getattr(self, '_recording_start_depth', 0) + 1
                host._refresh_activity()
                try:
                    return start(*args, **kwargs)
                finally:
                    self._recording_start_depth -= 1
                    host._refresh_activity()
            return guarded

        @admitted_recording_start
        def start_dual_recording(ui_filename, raw_filename, frame_for_size, recording_role, *, directory=None, evidence=None):
            prepare_point_media(directory)
            camera_info = get_camera_info()
            raw_frame_size = get_raw_frame_size_safe(frame_for_size)
            transaction = DualRecordingStartTransaction(recorder_ui, recorder_raw, defer_rollback=evidence is not None)
            return transaction.start(
                lambda: recorder_ui.start(
                    ui_filename,
                    run_request.recording_fps,
                    ui_record_size,
                    mode="ui",
                    resize_policy="resize",
                    metadata={"recording_role": f"{recording_role}_human_replay_ui", "camera_info": camera_info, **(evidence or {})},
                ),
                lambda: recorder_raw.start(
                    raw_filename,
                    float(getattr(Config, "RAW_LIVE_RECORDING_FPS", 90.0)),
                    raw_frame_size,
                    mode="raw_live",
                    evidence_cursor=vision_worker.raw_evidence_cursor() if evidence is None else None,
                    resize_policy="strict",
                    codec=str(getattr(Config, "RAW_LIVE_RECORDING_CODEC", "MJPG")),
                    source_fps=(camera_info.get("actual") or {}).get("fps"),
                    metadata={"recording_role": f"{recording_role}_raw_live_preview", "camera_info": camera_info, **(evidence or {})},
                ),
            )

        @admitted_recording_start
        def start_raw_only_recording(raw_filename, frame_for_size, recording_role, recording_policy, *, directory=None, evidence=None):
            prepare_point_media(directory)
            camera_info = get_camera_info()
            transaction = DualRecordingStartTransaction(recorder_ui, recorder_raw, defer_rollback=evidence is not None)
            return transaction.start_raw_only(
                lambda: recorder_raw.start(
                    raw_filename,
                    float(getattr(Config, "RAW_LIVE_RECORDING_FPS", 90.0)),
                    get_raw_frame_size_safe(frame_for_size),
                    mode="raw_live", resize_policy="strict",
                    evidence_cursor=vision_worker.raw_evidence_cursor() if evidence is None else None,
                    codec=str(getattr(Config, "RAW_LIVE_RECORDING_CODEC", "MJPG")),
                    source_fps=(camera_info.get("actual") or {}).get("fps"),
                    metadata={"recording_role": f"{recording_role}_raw_live_preview", "camera_info": camera_info,
                              "video_recording_policy": recording_policy, **(evidence or {})},
                ), recording_policy=recording_policy,
            )

        @admitted_recording_start
        def start_ui_only_recording(ui_filename, frame_for_size, recording_role, recording_policy, *, directory=None, evidence=None):
            prepare_point_media(directory)
            del frame_for_size
            camera_info = get_camera_info()
            transaction = DualRecordingStartTransaction(recorder_ui, recorder_raw, defer_rollback=evidence is not None)
            return transaction.start_ui_only(
                lambda: recorder_ui.start(
                    ui_filename,
                    run_request.recording_fps,
                    ui_record_size,
                    mode="ui",
                    resize_policy="resize",
                    metadata={"recording_role": f"{recording_role}_human_replay_ui", "camera_info": camera_info, **(evidence or {})},
                ),
                recording_policy=str(recording_policy),
            )

        try:
            initial_targets = {name: float(pump.get_pressure(name)) for name in mapping}
            initial_targets = {name: 0.0 if abs(value) <= float(Config.PUMP_INITIAL_TARGET_ZERO_SNAP_MBAR) else value
                               for name, value in initial_targets.items()}
        except Exception:
            if generic_channels:
                raise
            initial_targets = {"oil": 0.0, "water": 0.0}
        flow = LiveFlowController(
            pump=pump,
            writer=writer,
            recorder_ui=recorder_ui,
            recorder_raw=recorder_raw,
            vision_worker=vision_worker,
            calibrator=calibrator,
            detector=detector,
            transition_manager=PumpTransitionManager(
                tolerance_mbar=float(getattr(Config, "PRESSURE_READY_TOLERANCE_MBAR", 4.0)),
                timeout_sec=float(getattr(Config, "PRESSURE_TRANSITION_TIMEOUT_SEC", 180.0)),
                required_consecutive_samples=int(getattr(Config, "PRESSURE_READY_CONSECUTIVE_SAMPLES", 10)),
            ),
            auto_module=auto_module,
            record_target_count=run_request.record_target_count,
            start_dual_recording=start_dual_recording,
            request_next_targets=lambda: None,
            start_ui_only_recording=start_ui_only_recording,
            start_raw_only_recording=start_raw_only_recording,
            timeline_synchronizer=timeline_synchronizer,
            pump_command_fault_handler=pump_runtime_policy.handle_command_failure,
            generation_state_selector=generation_state_selector,
            vision_recipe_dispatcher=vision_recipe_dispatcher,
            generation_state_label_only=True,
            experiment_identity=dict(experiment_identity or {}),
            calibration_workspace=calibration_workspace,
            controlled_stop_basis_oil_mbar=float(tuple(getattr(Config, "CONTROLLED_STOP_RETURN_BASIS_MBAR", (60.0, 60.0)))[0]),
            controlled_stop_basis_water_mbar=float(tuple(getattr(Config, "CONTROLLED_STOP_RETURN_BASIS_MBAR", (60.0, 60.0)))[1]),
            manual_p_oil=float(initial_targets.get("oil", 0.0)),
            manual_p_water=float(initial_targets.get("water", 0.0)),
            scientific_channel_configuration=channel_configuration.to_dict() if generic_channels else {},
            scientific_mapping=dict(mapping) if generic_channels else {},
            scientific_targets=dict(initial_targets) if generic_channels else {},
            pressure_command_path=str(telemetry_recorder.path.with_name('channel_commands_v1.jsonl')) if generic_channels else '',

        )
        if os.getenv("DB_DEMO") == "1":
            from runtime_module.deployment import DEMO_POINT_SECONDS
            flow.simulation_point_seconds = DEMO_POINT_SECONDS
        flow.production_experience_rules = experience_document
        self.flow = flow
        flow.storage_failure_handler = self.handle_storage_failure
        flow.stop_reason_gate = self.frontend.runtime_host.stop_reason_gate
        from application_module.live_manual_pressure import LiveManualPressure
        from runtime_module.manual_pressure_pulse import binding_identity
        preparation = dict(self.frontend.session.draft.preparation_channels)
        if not 1 <= len(preparation) <= 4:
            raise ValueError('Live preparation supports one to four configured channels')
        def manual_eligible(*, initialization_owned=False):
            return (self.assembled and not self._channel_shutdown_requested and flow.auto_state in {STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY}
                    and not (getattr(flow, 'sequence_pause', None) and flow.sequence_pause.blocking)
                    and not flow.emergency_stop_reason_pending and not flow.control_stop_context
                    and not flow.get_pressure_sequence_status().get('active')
                    and ((initialization_owned and getattr(flow, "initialization_recording", None) is not None
                          and flow.initialization_recording.owned)
                         or (not recorder_ui.is_recording and not recorder_raw.is_recording)))
        def invalidate_priming():
            flow.invalidate_liquid_path_confirmation()
            if self.liquid_chain is not None and self.liquid_chain.state == 'confirmed':
                self.liquid_chain.invalidate()
        def sync_manual(targets):
            flow.update_preparation_targets(targets)
        manual_pressure = LiveManualPressure(pump, preparation, output/'manual_pressure_events.jsonl',
            lambda: manual_eligible(initialization_owned=True), invalidate_priming, sync_manual,
            current_targets=flow.current_channel_targets, scientific_channels=tuple(mapping), independent_deadlines=True)
        self.manual_pressure = manual_pressure
        manual_pressure.storage_failure_handler = self.handle_storage_failure
        from data_module.initialization_record import InitializationRecord
        self.initialization_record = InitializationRecord(output, {
            'experiment_identity': dict(experiment_identity or {}),
            'pressure_adapter': pressure_selection.adapter_id,
            'device_id': str(pressure_selection.capability_evidence.descriptor.device_id),
            'channel_mapping': preparation,
        })
        writer.initialization_record = self.initialization_record
        manual_pressure.initialization_record = self.initialization_record
        manual_pressure.continuity_check = self.frontend.runtime_host.continuity.monitor.require_healthy
        identity = binding_identity(pressure_selection.adapter_id,
            str(pressure_selection.capability_evidence.descriptor.device_id), pressure_selection.component_path, preparation)
        self.frontend.runtime_host.live_pressure_panel.bind(self.manual_pressure,identity, labels={c.channel_id:c.display_name for c in channel_configuration.channels})
        self._cached_host_vision = collect_vision_host_capabilities(vision_worker, None)
        flow.update_vision_host_capabilities(self._cached_host_vision)
        editor_factory = getattr(auto_module, "create_editor_service", None)
        if callable(editor_factory):
            self.editor_service = editor_factory(
                pressure_pair_validator=None if generic_channels else flow.validate_pressure_pair_for_editor,
                safety_limits_getter=flow.get_pressure_limits_for_editor,
                current_pressure_getter=lambda: dict(flow.scientific_actual) if generic_channels else {"oil_mbar": flow.real_p_oil, "water_mbar": flow.real_p_water},
                platform_startup_profile_path=Config.get_platform_startup_profile_path(),
            )
        boundary = self.frontend.boundary
        if boundary is None:
            raise RuntimeError("production frontend is missing its command boundary")
        live_flow_dispatch = dispatch_named_methods(flow, FLOW_ACTIONS)

        def dispatch_live_flow(action: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
            self.frontend.runtime_host.continuity.checkpoint()
            pause = getattr(flow, 'sequence_pause', None)
            if pause is not None and pause.blocking and action in {
                    'restore_run_preparation', 'start_manual_capture_from_ui',
                    'confirm_current_sequence_step', 'request_sequence_preview', 'request_operator_timed_observation'}:
                raise RuntimeError('Sequence paused; use refill/recovery controls before starting production')
            if action in {'restore_run_preparation', 'start_manual_capture_from_ui',
                          'confirm_current_sequence_step', 'request_sequence_preview',
                          'request_operator_timed_observation'}:
                self.frontend.runtime_host.require_stop_reason_clear()
            if self.liquid_chain is not None and self.liquid_chain.busy and action not in {
                    'arm_emergency_stop', 'request_emergency_stop', 'submit_emergency_stop_reason', 'set_status_message'}:
                raise RuntimeError('Automatic liquid path owns pressure control; stop it before another operation')
            if self._channel_shutdown_requested and action not in {"request_emergency_stop", "submit_emergency_stop_reason"}:
                raise RuntimeError("End Live is pending; wait for zero confirmation and retry exit")
            if action in {'start_manual_capture_from_ui','confirm_current_sequence_step'}:
                manual_pressure.require_handoff()
            if action == 'request_emergency_stop':
                if args or kwargs:
                    raise TypeError('request_emergency_stop accepts no UI payload')
                accepted = False
                def accepted_stop():
                    nonlocal accepted
                    accepted = True
                    manual_pressure.cancel_pulses()
                try:
                    return flow.request_emergency_stop(on_accepted=accepted_stop)
                finally:
                    if accepted:
                        manual_pressure.stop('Emergency stop')
            if action == "dismiss_ep_runtime_notice":
                if args or kwargs:
                    raise TypeError("dismiss_ep_runtime_notice accepts no UI payload")
                self.dismiss_ep_runtime_notice()
                self._publish_snapshot()
                return True
            if action in {"confirm_current_sequence_step", "start_manual_capture_from_ui"}:
                if args or kwargs:
                    raise TypeError(f"{action} accepts no UI payload")
                result = getattr(flow, action)(self.raw_frame)
            else:
                result = live_flow_dispatch(action, args, kwargs)
            if action in REQUIRED_FLOW and result is not True:
                raise RuntimeError(f"live flow rejected UI action: {action}")
            return result

        def dispatch_pressure_editor(action: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
            if action == 'continue_template_queue':
                if self.template_queue is None:raise RuntimeError('No template queue')
                self.template_queue.advance()
                self._publish_snapshot()
                return {'accepted':True}
            if self._channel_shutdown_requested:
                raise RuntimeError('Control interrupted; zero and release before editing a new run')
            if self.liquid_chain is not None and self.liquid_chain.busy:
                raise RuntimeError('Stop the automatic liquid path before changing production setup')
            if self.liquid_chain is not None and self.liquid_chain.state == 'confirmed':
                self.liquid_chain.invalidate()
            if self._channel_shutdown_requested:
                raise RuntimeError("End Live is pending; finish zero confirmation and retry exit")
            if action in {'confirm_manual_priming','request_preview','confirm_plan','load_template'}:
                manual_pressure.require_handoff()
            editor = self.editor_service
            if editor is None:
                raise RuntimeError("pressure sequence editor is NOT BOUND")
            edits_plan = action == "update" or (action == "confirm_plan" and bool(kwargs.get("edit_payload")))
            if edits_plan and not self._sequence_template_load_eligible():
                raise RuntimeError("Cancel preview or end Live before editing the pressure plan")
            if action == "cancel_preview":
                if flow.auto_state != STATE_AUTO_SEQUENCE_PREVIEW:
                    raise RuntimeError("No sequence preview is open")
                flow.cancel_sequence_preview()
                self._publish_snapshot()
                return {"accepted": True, "state": "capture_standby"}
            if action == "load_template":
                if not self._sequence_template_load_eligible():
                    raise RuntimeError("Return to idle Live preparation before loading a pressure template")
                path = args[0] if args else kwargs.get("path")
                if isinstance(path,dict):
                    if self.template_queue is None:raise RuntimeError('Template queue is not ready')
                    for selected in path.get('paths',[]):editor._preflight_template(selected)
                    result=self.template_queue.configure(path.get('paths',[]),path.get('handoffs',[]))
                    self._publish_snapshot()
                    return {'accepted':True,'queue':result}
                from automation_module.sequences.pressure_sequence import PressureSequencePlan
                from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata
                candidate = PressureSequencePlan.load_json(str(path or ""))
                if candidate.metadata.get('template_queue'):
                    raise RuntimeError('Merged queue files are retired. Build a queue from the separate source templates.')
                if channel_configuration_from_metadata(candidate.metadata).to_dict() != channel_configuration.to_dict():
                    raise RuntimeError('Channel configuration changed: End Live and confirm channels in Prepare before loading this template')
                loaded = editor.load_template(path)
                if self.template_queue is not None:self.template_queue.stop('Replaced by an explicitly selected standalone template')
                self._publish_snapshot()
                if not loaded or loaded.get("loaded") is not True:
                    raise RuntimeError(str((loaded or {}).get("message") or "Pressure template was not loaded"))
                return {"accepted": True, "execution": "pressure_sequence_auto_module", **dict(loaded or {})}
            if action in {"request_preview", "confirm_plan"}:
                if action == "confirm_plan" and kwargs.get("edit_payload"):
                    edit = dict(kwargs["edit_payload"])
                    step_id = str(edit.pop("step_id"))
                    editor.update(step_id, **edit)
                    editor.flush()
                    self._publish_snapshot()
                    return {"accepted": True, "state": "plan_updated_confirmation_required"}
                admission = flow.get_operator_control_view_model().get("sequence_preview", {})
                if not admission.get("eligible"):
                    raise RuntimeError(str(admission.get("reason") or "Sequence preview is unavailable"))
                flow.request_sequence_preview()
                self._publish_snapshot()
                if flow.auto_state != STATE_AUTO_SEQUENCE_PREVIEW:
                    reason = flow.get_pressure_sequence_status().get("startup_block_reason")
                    raise RuntimeError(str(reason or "Cannot enter sequence preview in the current Live state"))
                return {"accepted": True, "state": "sequence_preview"}
            result = dispatch_named_methods(editor, EDITOR_ACTIONS)(action, args, kwargs)
            if action == 'confirm_startup_basis' and isinstance(result, dict) and result.get('confirmed') is False:
                raise RuntimeError('Basis was not confirmed. Check the entered channel values against current pressure readback; '
                                   f"deviation {result.get('deviation_mbar', '?')} mbar, allowed {result.get('tolerance_mbar', '?')} mbar. "
                                   'No pressure or tolerance was changed.')
            self._publish_snapshot()
            return result

        from application_module.liquid_path_chain import LiquidPathChain
        liquid_production_controller = None
        def chain_controller():
            from automation_module.pressure_sequence_auto_module import PressureSequenceAutoModule
            if not isinstance(auto_module, PressureSequenceAutoModule) or auto_module.controller is None:
                raise RuntimeError('Automatic liquid setup requires the production pressure-sequence controller')
            return auto_module.controller
        def chain_editor():
            if self.editor_service is None:
                raise RuntimeError('Pressure editor is unavailable')
            return self.editor_service
        def load_chain_production(path):
            nonlocal liquid_production_controller
            if not self._sequence_template_load_eligible():
                raise RuntimeError('Return to idle Live before selecting the two templates')
            from automation_module.sequences.pressure_sequence import PressureSequencePlan
            from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata
            candidate = PressureSequencePlan.load_json(path)
            if self.template_queue is not None and self.template_queue.state=='ready':
                entry=self.template_queue.entries[0]
                if candidate.to_dict()!=PressureSequencePlan.load_json(entry['snapshot_path']).to_dict():
                    raise RuntimeError('Automatic initialization must select the first template in the queue')
            if channel_configuration_from_metadata(candidate.metadata).to_dict() != channel_configuration.to_dict():
                raise RuntimeError('Production channels differ from Prepare; End Live and reconfirm mapping')
            chain_editor().load_template(path)
            liquid_production_controller = chain_controller()
            if self.template_queue is not None and self.template_queue.state=='ready':
                self.template_queue.reloaded_first(path)
            self._publish_snapshot()
        def chain_basis(plan):
            from automation_module.sequences.pressure_channel_configuration import basis_pressures_from_metadata, channel_configuration_from_metadata
            return basis_pressures_from_metadata(plan.metadata, channel_configuration_from_metadata(plan.metadata),
                fallback_oil=plan.basis_oil_mbar, fallback_water=plan.basis_water_mbar)
        def preflight_chain_production(path, final_targets):
            from automation_module.sequences.pressure_sequence import PressureSequencePlan
            from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata
            candidate = PressureSequencePlan.load_json(path)
            if channel_configuration_from_metadata(candidate.metadata).to_dict() != channel_configuration.to_dict():
                raise RuntimeError('Production channels differ from Prepare; reconfirm the device mapping')
            chain_editor()._preflight_template(path)
            # The initialization owns its final target. The first production step
            # owns the next command; its basis is not an initialization target.
            if not set(mapping).issubset(final_targets):
                raise RuntimeError('Initialization final targets omit production channels')
        def chain_check(pending_liquid):
            self.frontend.runtime_host.require_stop_reason_clear()
            if self._channel_shutdown_requested or not self.assembled or self.flow is None:
                raise RuntimeError('Live is ending or unavailable')
            if not manual_eligible(initialization_owned=True):
                raise RuntimeError('Finish the current recording or production operation first')
            if (not flow.calibrator.geometry_ready or self.raw_frame is None or flow.camera_is_stale
                    or flow.camera_stall_latched or flow.pump_is_offline or flow.recording_failure_latched):
                raise RuntimeError('Confirm calibration and restore camera, pressure and recording health first')
            controller = chain_controller()
            reason = controller.startup_execution_block_reason(pending_automatic_liquid=pending_liquid)
            if reason:
                raise RuntimeError(reason)
            # Static target validation belongs to confirmation/start, not every
            # 25 ms health poll while an immutable liquid snapshot is running.
            if self.liquid_chain is None or not self.liquid_chain.busy:
                flow._preflight_pressure_sequence_targets(flow.get_pressure_sequence_status())
        def start_chain_production(evidence):
            chain_check(True)
            final = evidence.get('initialization_final_targets_mbar') or {}
            if not set(mapping).issubset(final):
                raise RuntimeError('Initialization handoff has no complete final target snapshot')
            targets = {name: float(final[name]) for name in mapping}
            actual = {name: float(pump.get_pressure(name)) for name in targets}
            tolerance = chain_editor()._ports.basis_tolerance_mbar
            import math
            if any(not math.isfinite(actual[name]) or abs(value-actual[name]) > tolerance for name,value in targets.items()):
                raise RuntimeError('Initialization final target has no matching valid pressure readback')
            basis = chain_basis(chain_controller().plan)
            basis_matches = all(name in actual and abs(value-actual[name]) <= tolerance for name,value in basis.items())
            evidence = dict(evidence, handoff_readback_verified=True,
                            handoff_targets_mbar=targets, handoff_actual_mbar=actual,
                            handoff_verified_monotonic_sec=time.monotonic(),
                            basis_readback_verified=basis_matches,
                            basis_targets_mbar=basis, basis_actual_mbar=actual)
            chain_controller().record_automatic_liquid_path(evidence)
            chain_check(False)
            flow.request_sequence_preview()
            if flow.auto_state != STATE_AUTO_SEQUENCE_PREVIEW:
                raise RuntimeError(flow.status_message or 'Production preview rejected after liquid-path completion')
            first = next((step for step in chain_controller().plan.steps if step.is_active_queue_item()), None)
            if first is None:
                raise RuntimeError('Production template has no executable step')
            if not first.requires_operator_confirmation:
                flow.confirm_current_sequence_step(self.raw_frame, confirmation_source='joint_liquid_chain_authorization')
        from application_module.initialization_recording import InitializationRecording
        def start_initialization_video(directory, selected, evidence):
            if self.raw_frame is None:
                raise RuntimeError('A current camera frame is required for initialization recording')
            if selected.ui and selected.raw:
                return start_dual_recording('initialization_UI.mp4', 'initialization_RAW_live.avi',
                    self.raw_frame, 'initialization', directory=directory, evidence=evidence)
            if selected.ui:
                return start_ui_only_recording('initialization_UI.mp4', self.raw_frame,
                    'initialization', selected.policy, directory=directory, evidence=evidence)
            return start_raw_only_recording('initialization_RAW_live.avi', self.raw_frame,
                'initialization', selected.policy, directory=directory, evidence=evidence)
        initialization_video = InitializationRecording(self.initialization_record, recorder_ui, recorder_raw, start_initialization_video)
        flow.initialization_recording = initialization_video
        from application_module.control_step_recording import ControlStepRecording
        def start_control_video(directory, selected, evidence):
            if self.raw_frame is None:
                raise RuntimeError('A current camera frame is required for conditioning recording')
            if selected.ui and selected.raw:
                return start_dual_recording('conditioning_UI.mp4', 'conditioning_RAW_live.avi',
                    self.raw_frame, 'conditioning', directory=directory, evidence=evidence)
            if selected.ui:
                return start_ui_only_recording('conditioning_UI.mp4', self.raw_frame,
                    'conditioning', selected.policy, directory=directory, evidence=evidence)
            return start_raw_only_recording('conditioning_RAW_live.avi', self.raw_frame,
                'conditioning', selected.policy, directory=directory, evidence=evidence)
        flow.control_recording = ControlStepRecording(output, writer.run_id,
            recorder_ui, recorder_raw, start_control_video, initialization=self.initialization_record)
        def prepare_initialization_timing():
            record = self.initialization_record
            from automation_module.sequences.template_queue import require_fresh_startup_identity
            require_fresh_startup_identity(chain_controller().plan, record.state,
                                          origin_in_this_process=record._origin_in_this_process)
            if (record.state and record.state['kind'] != 'continuous_production'
                    and record._origin_in_this_process and not record.state.get('pressure_origin')
                    and not record.state.get('timing_interruption')):
                record.arm_timing(targets=flow.current_channel_targets(), source='automatic_template')
        self.liquid_chain = LiquidPathChain(manual_pressure, output / 'liquid_path_chains',
            prepare_timing=prepare_initialization_timing,
            recording=initialization_video,
            load_production=load_chain_production,
            production_snapshot=lambda: chain_controller().plan.to_dict(),
            check=chain_check, start_production=start_chain_production,
            invalidate_liquid=invalidate_priming,
            production_status=lambda: dict(liquid_production_controller.summary() if liquid_production_controller is not None else {}, recovery_required=(
                flow.auto_state in {STATE_AUTO_RECOVERY_REQUIRED, STATE_CAMERA_ERROR, STATE_PUMP_ERROR}
                or flow.emergency_stop_reason_pending or bool(flow.control_stop_context))),
            preflight_production=preflight_chain_production,
            authorize=lambda: chain_editor().set_auto_advance_enabled(True),
            cancel_production=self.cancel_liquid_initialization,
            abort_production=lambda error: flow._enter_auto_recovery('automatic_liquid_path', error))
        self.liquid_chain.prepare_template_path = template_path or ''
        self.frontend.runtime_host.liquid_chain_panel.bind(self.liquid_chain, self.initialization_record, manual_eligible)
        self.frontend.runtime_host.live_pressure_panel.chain = self.liquid_chain
        from application_module.sequence_pause import SequencePause
        def check_pause_resume():
            self.frontend.runtime_host.require_stop_reason_clear()
            if (self.end_phase != 'idle' or self.storage_fault or self._channel_shutdown_requested
                    or flow.pump_is_offline or flow.camera_is_stale or flow.camera_stall_latched
                    or flow.recording_failure_latched or not flow.calibrator.geometry_ready
                    or flow.control_stop_context or self.raw_frame is None):
                raise RuntimeError('Restore device, storage, recording and calibration health before resuming')
        flow.sequence_pause = SequencePause(chain_controller(), flow, manual_pressure,
            check_resume=check_pause_resume, fault=lambda exc: flow._enter_auto_recovery('operator_pause', exc),
            available=lambda: self.assembled and self.end_phase == 'idle' and not self._channel_shutdown_requested)
        self.frontend.runtime_host.live_operation_dock.pause_controls.bind(flow.sequence_pause)
        from application_module.pressure_template_queue import PressureTemplateQueue
        def queue_failure():
            if self.end_phase!='idle' or self._channel_shutdown_requested:return 'Live ending; queue stopped'
            if (flow.auto_state in {STATE_AUTO_RECOVERY_REQUIRED,STATE_CAMERA_ERROR,STATE_PUMP_ERROR}
                    or flow.emergency_stop_reason_pending
                    or (flow.control_stop_context and not flow.sequence_pause.blocking)
                    or self.storage_fault):
                return 'Acquisition interrupted; later templates will not start'
            return ''
        def load_queue_entry(entry, subsequent):
            path=Path(entry['snapshot_path'])
            chain_editor()._preflight_template(path)
            from automation_module.sequences.pressure_sequence import PressureSequencePlan
            from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata
            candidate=PressureSequencePlan.load_json(path)
            if channel_configuration_from_metadata(candidate.metadata).to_dict()!=channel_configuration.to_dict():
                raise RuntimeError('Queue template channels differ from Prepare')
            if subsequent:
                old=chain_controller()
                if old.active or not old.plan.metadata.get('completed_at'):
                    raise RuntimeError('Previous template has not finished saving')
                if flow.control_recording.owned or recorder_ui.is_recording or recorder_raw.is_recording:
                    raise RuntimeError('Wait for both recordings to finish before template handoff')
                from automation_module.pressure_sequence_auto_module import PressureSequenceAutoModule
                if not isinstance(auto_module,PressureSequenceAutoModule):raise RuntimeError('Pressure sequence module required')
                # Completion ends the controller, but preview ownership remains
                # entered until explicitly released. Release that completed run
                # before replacing it; keep new_run's active-run guard intact.
                auto_module.exit()
                auto_module.new_run()
            chain_editor().load_template(path)
            flow.sequence_pause.controller=chain_controller()
            flow.sequence_pause.zero_checked_here=False
            flow.sequence_pause.closed_here=False
            flow.sequence_pause.last_error=''
        def start_queue_entry(previous, handoff):
            check_pause_resume()
            if (flow.control_recording.owned or recorder_ui.is_recording or recorder_raw.is_recording):
                raise RuntimeError('Wait for both recordings to finish before template handoff')
            controller=chain_controller()
            PressureTemplateQueue.confirm_handoff(previous, controller,
                read_pressure=pump.get_pressure, tolerance=chain_editor()._ports.basis_tolerance_mbar,
                handoff=handoff, initialization_id=(self.initialization_record.state or {}).get('initialization_id'))
            flow.request_sequence_preview()
            if flow.auto_state!=STATE_AUTO_SEQUENCE_PREVIEW:
                raise RuntimeError(flow.status_message or 'Next template preview rejected')
            flow.confirm_current_sequence_step(self.raw_frame,confirmation_source='operator' if handoff=='manual' else 'template_queue_authorization')
        self.template_queue=PressureTemplateQueue(output,load_entry=load_queue_entry,current_controller=chain_controller,
            start_entry=start_queue_entry,failure_reason=queue_failure,
            pause_active=lambda:flow.sequence_pause.blocking or flow.sequence_pause.record.get('phase') in {'requested','closing'})
        def tick_template_queue():
            try:
                if self.template_queue is not None:self.template_queue.tick()
            except Exception as exc:
                flow._enter_auto_recovery('template_queue',exc)
        boundary.replace_dispatcher("live_flow", dispatch_live_flow)
        boundary.replace_dispatcher("pressure_editor", dispatch_pressure_editor)
        main_observability = MainLoopObservability(
            detailed_enabled=False,
            sample_capacity=64,
            sample_every=1,
            heartbeat_stall_threshold_sec=0.25,
        )
        self._live_tick_phases = LiveTickPhases(
            pump_tick=lambda current_time, runtime_frame: (
                pump_runtime_policy.process_runtime_cycle(flow, runtime_frame, current_time),
                flow.advance_pressure_condition_clock(current_time),
                flow.advance_wait_hardware(),
            ),
            event_tick=lambda current_time: (
                self.shell.apply_command_outcomes(boundary.drain(max_commands=16, time_budget_sec=0.01)),
                flow.poll_generation_state_runtime(current_time) if self.end_phase == 'idle' else None,
            ),
            health_tick=lambda current_time: self._refresh_health(
                current_time, frame_hub, vision_worker, recorder_ui, recorder_raw, pump_runtime_policy, writer, qc_listener, main_observability
            ),
            stop_tail_tick=lambda current_time: (
                self._advance_ep_notice(current_time),
                flow.sequence_pause.tick(),
                flow.advance_control_stop(current_time),
                flow.advance_visual_admission(current_time),
                flow.advance_operator_finalize(current_time) if not flow.camera_stall_latched else None,
                flow.advance_condition_runtime(current_time) if not flow.camera_stall_latched else None,
                flow.advance_steady_state_timeout(current_time) if not flow.camera_stall_latched else None,
                tick_template_queue(),
            ),
            frame_tick=self._run_frame_state_tick,
            measurement_tick=self._consume_steady_measurements_before_deadline,
            continue_work=lambda: self.end_phase == 'idle',
        )
        self._frame_consumer = LiveFrameConsumer(frame_hub, main_observability)

        self._main_observability = main_observability
        mapping_selection = PressureChannelMappingSelection(
            configuration=channel_configuration,
            physical_channels=dict(mapping),
            source="seven_route_prepare_confirmed",
            reused_previous=False,
        )
        current = getattr(self.shell, "snapshot", None)
        current_revision = 0 if current is None else int(getattr(current, "revision", 0) or 0)
        self.snapshot_builder = ProductionLiveRunSnapshotBuilder(
            run_id="db-production-live",
            output_root=run_request.output_dir,
            pressure_template_path=template_path or "",
            channel_configuration=mapping_selection.configuration,
            physical_channels=dict(mapping),
            pump_mode=run_request.pump_mode,
            pressure_channel_descriptors=tuple(pressure_selection.capability_evidence.pump_channels),
            initial_revision=current_revision,
        )
        self._verify_live_lease(self._admission_lease)
        self.assembled = True
        self._reset_ep_notice_timer(time.monotonic())
        terminal.complete_phase("live_operation", stage="live_ui_ready")
        self._publish_snapshot()

    def _sequence_template_load_eligible(self) -> bool:
        return bool(
            self.flow is not None
            and self.editor_service is not None
            and not self.editor_service._template_load_block_reason()
            and self.flow.auto_state in {STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY}
            and not any(
                recorder is not None and recorder.is_active()
                for recorder in (self.recorder_ui, self.recorder_raw)
            )
        )

    def _refresh_health(self, current_time, frame_hub, vision_worker, recorder_ui, recorder_raw, pump_runtime_policy, writer, qc_listener, main_observability) -> None:
        sample_due = self._last_status_sample is None or current_time - self._last_status_sample >= 0.033
        fast = getattr(frame_hub, "get_live_health", None)
        info = frame_hub.get_info() if sample_due or not callable(fast) else fast()
        if not isinstance(info, dict):
            raise TypeError("FrameHub health must be a mapping")
        # Detailed queue/distribution snapshots belong to the existing 33 ms
        # status cadence, not every 4 ms flow poll. Live health/activity below is
        # still consumed on each poll, including polls without a new image.
        if sample_due:
            self._last_status_sample = current_time
            self._cached_runtime_status = collect_live_runtime_status(
                frame_hub, vision_worker, recorder_ui, recorder_raw, pump_runtime_policy, writer, qc_listener,
                framehub_status_override=info,
            )
            self._cached_runtime_status["main"] = main_observability.snapshot(current_time)
            trace = getattr(self.frontend, 'run_trace', None)
            faults = self._cached_runtime_status.get('faults', [])
            signature = [(f.get('fault_id'), f.get('state'), f.get('code'), f.get('message')) for f in faults]
            if trace is not None and self.trace_activity_id and signature != getattr(self, '_last_diagnostic_faults', None):
                if trace.event('diagnostics', 'fault_changed', activity_id=self.trace_activity_id, faults=faults):
                    self._last_diagnostic_faults = signature
            if trace is not None and current_time - self._last_trace_health >= 1.0:
                self._last_trace_health = current_time
                from runtime_module.runtime_observability import process_memory_sample
                self._cached_runtime_status["main"].setdefault("context", {}).update(process_memory_sample())
                trace.event('performance', 'health_sample', activity_id=self.trace_activity_id,
                    status={**self._cached_runtime_status, "presentation": self.shell.presentation_health()},
                    workflow_state=self.flow.auto_state if self.flow is not None else None,
                    end_phase=self.end_phase,
                    manual_pressure_state=self.manual_pressure.state if self.manual_pressure is not None else None,
                    timing=self.runtime_timing_snapshot())
        # Health is consumed on every tick, including ticks with no new frame.
        if self.flow is not None:
            self.flow.update_camera_health(
                bool(info.get("framehub_is_stale", False) or
                     info.get("framehub_health_state") == "STOPPED"),
                info.get("framehub_health_state", "camera_frame_stale"),
            )
            recording_status = current_recording_health_status(
                self._cached_runtime_status.get("recording", {}), recorder_ui, recorder_raw)
            initialization_video = self.flow.initialization_recording
            control_video = self.flow.control_recording
            if control_video is not None and control_video.owned:
                failure = control_video.health(recording_status)
                if failure:
                    self.flow._enter_auto_recovery('control_recording_health', RuntimeError(failure))
            elif initialization_video is not None and initialization_video.owned:
                failure = initialization_video.health(recording_status)
                if failure and self.liquid_chain is not None:
                    self.liquid_chain.fail(RuntimeError(failure))
            else:
                self.flow.update_recording_health(recording_status)

    def _run_frame_state_tick(self, frame_poll: Any) -> dict[str, Any]:
        flow = self.flow
        vision_worker = self.vision_worker
        if flow is None or vision_worker is None:
            raise RuntimeError("production runtime tick ran before assembly")
        raw_frame_for_tick = frame_poll.frame
        flow.update_generation_frame_context(frame_poll.frame_id, frame_poll.frame_timestamp)
        # Preview has no dataset consumer. Do not let a long manual setup
        # evict events or carry a backlog into the next admitted window.
        if flow.auto_state in {STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY} and not flow.recording_expected_active:
            vision_worker.drain_preview_events()
        latest_result = vision_worker.get_latest_result()
        generation_view = flow.get_generation_state_view_model()
        measurement_point_id = str(generation_view.get("point_id") or "")
        generation_phase = str(generation_view.get("phase") or "unavailable")
        generation_data_accepted = bool(
            generation_phase in {"unavailable", "idle"} or generation_view.get("data_accepted")
        )
        if generation_data_accepted:
            collect_count_flash_markers_from_result(latest_result, self._count_flash_markers, self._seen_flash_keys)
        else:
            self._count_flash_markers.clear()
        display_overlay_result = None
        draw_calibration_confirm_ui = False
        if flow.auto_state in {
            STATE_MANUAL_BALANCE, STATE_CONFIRM_BALANCE, STATE_MANUAL_CAPTURE_READY,
            STATE_AUTO_SEQUENCE_PREVIEW, STATE_STARTUP_BASIS_HOLD, STATE_OPERATOR_FINALIZING,
            STATE_PROMPT_NEXT, STATE_PUMP_ERROR, STATE_CAMERA_ERROR,
        }:
            if latest_result is not None:
                display_overlay_result = latest_result
        elif flow.auto_state == STATE_CALIBRATING:
            flow.consume_calibration_frame(raw_frame_for_tick)
        elif flow.auto_state == STATE_CONFIRM_CALIBRATION:
            draw_calibration_confirm_ui = True
        elif flow.auto_state in {STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY, STATE_RECORDING_STEADY, STATE_MANUAL_RECORDING}:
            if latest_result is not None and generation_data_accepted:
                display_overlay_result = latest_result
            # Fixed-duration and other policies retain their original deadline
            # before measurement order; only steady-state waiting needs the drain.
            if flow.active_completion_policy != COMPLETION_STEADY_STATE:
                self._consume_pending_measurements(time.monotonic())
        flow.advance_auto_sequence_runtime(raw_frame_for_tick)
        return {
            "latest_vision_result": latest_result,
            "measurement_point_id": measurement_point_id,
            "generation_data_accepted": generation_data_accepted,
            "display_overlay_result": display_overlay_result,
            "draw_calibration_confirm_ui": draw_calibration_confirm_ui,
        }

    def _consume_steady_measurements_before_deadline(self, current_time: float) -> None:
        if self.flow is not None and self.flow.active_completion_policy == COMPLETION_STEADY_STATE:
            self._consume_pending_measurements(current_time)

    def _consume_pending_measurements(self, _current_time: float) -> None:
        flow, worker = self.flow, self.vision_worker
        if flow is None or worker is None:
            return
        if flow.auto_state in {
            STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY, STATE_MANUAL_RECORDING,
        }:
            events = [event for event in worker.get_new_events()
                      if event.event_type == "new_droplet_detected" and event.droplet is not None]
            flow.consume_droplet_events(events)

    def runtime_timing_snapshot(self) -> dict[str, Any]:
        return self._timings.snapshot()

    def tick(self) -> None:
        """Advance production once; rendering belongs to present_latest()."""
        if not self.assembled or self._closed or self.flow is None or self._in_tick:
            return
        if self._pending_storage_failure is not None:
            error, self._pending_storage_failure = self._pending_storage_failure, None
            self.handle_storage_failure(error)
        if self.end_phase != 'idle':
            self._tick_ending()
            return
        if self.storage_guard is not None:
            try:
                self.storage_guard.monitor(self.storage_guard.record.get("output_paths") or
                    ([self.run_request.output_dir] if self.run_request is not None else []))
            except OSError as exc:
                self.handle_storage_failure(exc)
                return
        self._in_tick = True
        route_timing_trace.set_recording(
            ui=bool(self.recorder_ui is not None and self.recorder_ui.is_recording),
            raw=bool(self.recorder_raw is not None and self.recorder_raw.is_recording),
        )
        trace_tick = route_timing_trace.begin()
        started = time.perf_counter()
        try:
            frame_poll = self._frame_consumer.poll()
            polled = time.perf_counter()
            self._latest_frame_poll = frame_poll
            if frame_poll.frame is not None:
                self.raw_frame = frame_poll.frame
                workspace = self.flow.calibration_workspace
                if workspace is not None and workspace.frame_binding is None:
                    height, width = self.raw_frame.shape[:2]
                    workspace.frame_binding = dict(frame_shape=[height, width], rect=[0, 0, width, height],
                        generation_direction=self.flow.calibrator.junction_pos)
            frame_phase = self._live_tick_phases.run_tick(time.monotonic(), self.raw_frame, frame_poll)
            if self.assembled and frame_phase is not None:
                # Replace, never queue: presentation must not build a backlog.
                self._pending_presentation = (frame_poll, frame_phase)
            self._timings.record("frame_poll_ms", (polled - started) * 1000)
            self._timings.record("flow_ms", (time.perf_counter() - polled) * 1000)
        except OSError as exc:
            self.handle_storage_failure(exc)
        finally:
            route_timing_trace.end("production_tick", trace_tick)
            self._timings.record("tick_ms", (time.perf_counter() - started) * 1000)
            self._in_tick = False

    def _measurement_context_valid(self, point_id: str | None, generation: int | None) -> bool:
        if self.flow is None or self.vision_worker is None or generation is None:
            return False
        view = self.flow.get_generation_state_view_model()
        status = self.vision_worker.get_status()
        return bool(
            point_id == str(view.get("point_id") or "")
            and generation == status.get("generation")
            and status.get("is_running") and status.get("analysis_enabled")
            and status.get("latest_result_available") and not status.get("last_error")
            and view.get("data_accepted", True) and not self.flow.camera_is_stale
        )

    def present_latest(self) -> None:
        """Render at the UI cadence without advancing the production workflow."""
        if not self.assembled or self._closed or self.flow is None or self._in_tick:
            return
        self.shell.set_live_recording_surface_active(
            self.recorder_ui is not None and self.recorder_ui.is_active()
        )
        started = time.perf_counter()
        pending = self._pending_presentation
        self._pending_presentation = None
        if pending is None:
            self._publish_snapshot(frame_poll=self._latest_frame_poll, cadence_limited=True)
            return
        frame_poll, frame_phase = pending
        display_source = self.raw_frame
        overlay_used = False
        previous_display = (self.display_frame_id, self.display_result_frame_id)
        self.display_frame_id = frame_poll.frame_id
        self.display_result_frame_id = None
        display_timestamp = frame_poll.frame_timestamp
        if frame_phase is not None:
            latest_vision_result = frame_phase["latest_vision_result"]
            generation_data_accepted = frame_phase["generation_data_accepted"]
            display_overlay_result = frame_phase["display_overlay_result"]
            draw_calibration_confirm_ui = frame_phase["draw_calibration_confirm_ui"]
            result_generation = (latest_vision_result.meta.get("vision_worker", {}).get("generation")
                                 if latest_vision_result is not None else None)
            self._measurement_accepted = bool(
                latest_vision_result is not None and generation_data_accepted
                and self._measurement_context_valid(frame_phase["measurement_point_id"], result_generation)
            )
            if not self._measurement_accepted:
                display_overlay_result = None
            if self._measurement_accepted and latest_vision_result is not None:
                roi_info = latest_vision_result.meta.get("analysis_roi_filter", {})
                if roi_info:
                    self.shell.run_page.roi_diagnostics.setText(
                        f"ROI {roi_info.get('rect')}\n"
                        f"Candidates {roi_info.get('input_count', 0)} · "
                        f"outside ROI {roi_info.get('outside_roi_count', 0)} · "
                        f"after ROI {roi_info.get('kept_count', 0)}\n"
                        f"After channel / recipe: {len(latest_vision_result.droplets)}"
                    )
            else:
                self.shell.run_page.roi_diagnostics.setText("ROI · no current accepted detection")
            overlay_source = frame_poll.frame if frame_poll.frame is not None else self.raw_frame
            if display_overlay_result is not None:
                result_id = display_overlay_result.frame_id
                matched = self.frame_hub.get_frame_by_id(result_id, copy_frame=False) if result_id is not None and self.frame_hub is not None else None
                if matched is None:
                    # Match the retained main.py contract: never overlay a result
                    # on a newer capture when its own frame has left the buffer.
                    display_overlay_result = None
                else:
                    overlay_source = matched
                    self.display_frame_id = self.display_result_frame_id = result_id
                    display_timestamp = display_overlay_result.timestamp
            if (previous_display[0] is not None and self.display_frame_id is not None
                    and self.display_frame_id < previous_display[0]):
                # Switching from an unlabelled raw preview to paired detection
                # must not rewind either the screen or the UI recording. Hold
                # the visible frame until analysis catches up; flow keeps ticking.
                self.display_frame_id, self.display_result_frame_id = previous_display
                self._publish_snapshot(frame_poll=frame_poll, overlay_used=previous_display[1] is not None, cadence_limited=True)
                self._timings.record("presentation_ms", (time.perf_counter() - started) * 1000)
                return
            if latest_vision_result is not None and self._measurement_accepted:
                self._measurement_point_id = frame_phase["measurement_point_id"]
                self._measurement_generation = result_generation
                self._measurement_frame_id = latest_vision_result.frame_id
                measurement_display = measurement_display_from_result(latest_vision_result)
                self._cached_host_vision = collect_vision_host_capabilities(self.vision_worker, latest_vision_result)
                self.flow.update_vision_host_capabilities(self._cached_host_vision)
                self._cached_metrics = {
                    "total_count": self._cached_host_vision["total_count"] if self._cached_host_vision["counting_declared"] else "UNAVAILABLE",
                    "recent_mean_value": measurement_display["metrics_mean"],
                    "recent_std_value": measurement_display["metrics_std"],
                    "measurement_unit": measurement_display["metrics_unit"],
                    "scale_um_per_px": measurement_display["scale_um_per_px"],
                    "recent_hz": latest_vision_result.metrics.recent_hz or 0.0,
                }
                self._cached_current_tag = self._cached_host_vision["regime_label"]
            if display_overlay_result is not None and overlay_source is not None:
                workspace = self.flow.calibration_workspace
                display_source = render_vision_result_for_display(
                    overlay_source, display_overlay_result,
                    guides_confirmed=bool(
                        workspace is not None
                        and workspace.active_snapshot_id
                        and workspace.phase == "idle"
                    ),
                )
                # The Qt video path bypasses DisplayComposer's legacy frame area.
                # Reuse its event-only flash drawing on the paired display copy.
                DisplayComposer.draw_count_flash_markers(
                    display_source,
                    {"count_flash_markers": snapshot_count_flash_markers(self._count_flash_markers)},
                    px=0, py=0, scale=1.0,
                )
                overlay_used = True
            elif draw_calibration_confirm_ui and overlay_source is not None:
                display_source = self.flow.get_calibration_preview_calibrator().draw_calibration_ui(
                    render_vision_result_for_display(overlay_source, None)
                )
                overlay_used = True
            age_count_flash_markers(self._count_flash_markers)
        if display_source is not None:
            trace_image = route_timing_trace.begin()
            self.shell.set_video_image(_frame_to_qimage(display_source))
            route_timing_trace.end("video_image_scale", trace_image)
            if overlay_used:
                self._overlay_proven = True
        self._publish_snapshot(frame_poll=frame_poll, overlay_used=overlay_used, cadence_limited=True)
        if self.recorder_ui is not None and self.recorder_ui.is_active() and display_source is not None:
            trace_record = route_timing_trace.begin()
            record_started = time.perf_counter()
            live_image = self.shell.run_page.recording_image(
                QtCore.QSize(*self.recorder_ui.frame_size)
            )
            frame = recording_bgr(live_image)
            submit = getattr(self.recorder_ui, "write_owned_frame", self.recorder_ui.write_frame)
            submit(frame, frame_id=self.display_frame_id, timestamp=display_timestamp)
            route_timing_trace.end("live_record_total", trace_record)
            self._timings.record("live_record_render_ms", (time.perf_counter() - record_started) * 1000)
        self._timings.record("presentation_ms", (time.perf_counter() - started) * 1000)

    def _ep_period_sec(self) -> int:
        request = self.run_request
        if request is None:
            return 40 * 60
        return max(1, int(getattr(request, "ep_tube_time_limit_sec", 40 * 60)))

    def _reset_ep_notice_timer(self, current_time: float | None = None) -> None:
        now = time.monotonic() if current_time is None else float(current_time)
        self._ep_notice_visible = False
        self._ep_notice_next_due = now + self._ep_period_sec()

    def _advance_ep_notice(self, current_time: float) -> None:
        if not self._ep_notice_visible and float(current_time) >= self._ep_notice_next_due:
            self._ep_notice_visible = True

    def dismiss_ep_runtime_notice(self) -> bool:
        self._reset_ep_notice_timer()
        flow = self.flow
        if flow is not None:
            flow.acknowledge_reservoir_check()
        return True

    def _ep_notice_payload(self) -> dict[str, Any]:
        minutes = max(1, int(round(self._ep_period_sec() / 60.0)))
        return {
            "visible": bool(self._ep_notice_visible),
            "title": "RESERVOIR CHECK",
            "detail": (
                f"{minutes} min since Live started or the last reminder was dismissed. Check the reservoir."
            ),
            "period_sec": self._ep_period_sec(),
        }

    def _publish_snapshot(self, *, frame_poll: Any | None = None, overlay_used: bool = False,
                          cadence_limited: bool = False) -> None:
        if self.flow is None or self.snapshot_builder is None or self.run_request is None:
            return
        now = time.monotonic()
        # Status panels need not rebuild the full plan on every camera frame.
        # Commands bypass this limit; recording retains per-frame panel updates.
        recording = self.recorder_ui is not None and self.recorder_ui.is_active()
        if cadence_limited and not recording and now - self._last_panel_publish < 0.1:
            return
        self._last_panel_publish = now
        trace_snapshot = route_timing_trace.begin()
        started = time.perf_counter()
        camera_info: dict[str, Any] = {}
        if self.camera is not None:
            info = self.camera.get_info()
            if not isinstance(info, dict):
                raise TypeError("camera get_info must return a dict")
            camera_info = info
        route_timing_trace.sample_camera(camera_info)
        framehub_info = self.frame_hub.get_info() if self.frame_hub is not None else {}
        current_time = time.monotonic()
        ui_context = dict(build_live_ui_context(
            fixed_window=getattr(self.snapshot_builder, 'fixed_window', None),
            flow=self.flow,
            frame_id=0 if frame_poll is None else int(frame_poll.frame_id or 0),
            current_fps=0.0 if frame_poll is None else float(frame_poll.consumed_rate_fps or 0.0),
            framehub_info=framehub_info,
            camera_info=camera_info,
            current_set_o=self.flow.manual_p_oil,
            current_set_w=self.flow.manual_p_water,
            metrics=self._cached_metrics,
            current_tag=self._cached_current_tag,
            host_vision=self._cached_host_vision,
            cached_tuning_schema={},
            cached_tuning_state={},
            cached_runtime_status=self._cached_runtime_status,
            record_target_count=self.run_request.record_target_count,
            recorder_ui=self.recorder_ui,
            recorder_raw=self.recorder_raw,
            buffer_recording_in_progress=False,
            count_flash_markers=snapshot_count_flash_markers(self._count_flash_markers),
            fallback_camera_source=Config.CAMERA_SOURCE,
            current_time=current_time,
            ep_runtime_notice=self._ep_notice_payload(),
            unicode_status=True,
        ))
        from contracts_module.recording_selection import selection_for_policy
        ui_context["recording_streams"] = selection_for_policy(self.flow.active_video_recording_policy).to_dict()
        generation = self.flow.get_generation_state_view_model()
        ui_context["measurement_available"] = bool(
            self._measurement_accepted
            and self._measurement_context_valid(self._measurement_point_id, self._measurement_generation)
        )
        ui_context["measurement_frame_id"] = self._measurement_frame_id
        ui_context["camera_stale"] = self.flow.camera_is_stale
        ui_context["camera_info"] = camera_info
        if not ui_context["measurement_available"]:
            self.shell.run_page.roi_diagnostics.setText("ROI · no current accepted detection")
        ui_context["pump_is_offline"] = bool(self.flow.pump_is_offline)
        ui_context["vision_overlay_active"] = bool(overlay_used or self._overlay_proven)
        controls = dict(self.flow.get_operator_control_view_model() or {})
        controls.update(
            {
                "sequence_load_eligible": self._sequence_template_load_eligible(),
                "sequence_confirm_eligible": bool(
                    str(self.flow.intake_mode or "").upper() == "AUTO"
                    and self.flow.auto_state in {STATE_AUTO_SEQUENCE_PREVIEW, STATE_PROMPT_NEXT, STATE_STARTUP_BASIS_HOLD}
                    and (self.flow.auto_state != STATE_STARTUP_BASIS_HOLD or self.flow.basis_pressure_ready)
                    and (self.flow.auto_state == STATE_AUTO_SEQUENCE_PREVIEW or bool(self.flow.get_pressure_sequence_status().get("active")))
                    and self.raw_frame is not None
                ),
                "sequence_terminate_eligible": bool(
                    str(self.flow.intake_mode or "").upper() == "AUTO"
                    and self.flow.auto_state in {
                        STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY, STATE_AUTO_SEQUENCE_PREVIEW, STATE_PROMPT_NEXT
                    }
                ),
                "manual_capture_eligible": bool(
                    (self.flow.auto_state == STATE_MANUAL_CAPTURE_READY or self.flow.manual_capture_can_rearm())
                    and self.raw_frame is not None
                ),
            }
        )
        receipt = {} if self.terminal_receipt_session is None else self.terminal_receipt_session.get_live_status()
        snapshot = self.snapshot_builder.build(
            ui_context,
            operator_controls=controls,
            receipt_status=receipt,
            lifecycle_status=self.cleanup_guard.get_status(),
            presentation_health=self.shell.presentation_health(),
        )
        snapshot["evidence"]["experiment_identity"] = dict(self.flow.experiment_identity)
        if self.template_queue is not None:
            snapshot['plan']['template_queue_execution']=self.template_queue.view()
            snapshot['commands'].append(dict(command_id='plan.continue_template_queue',
                available=self.template_queue.state=='waiting',reason=self.template_queue.message,guard_state='none'))
        pause = getattr(self.flow, 'sequence_pause', None)
        if pause is not None:
            snapshot['plan']['operator_pause'] = pause.view()
        if self.liquid_chain is not None and self.liquid_chain.busy and self.manual_pressure is not None:
            snapshot['plan']['pressure_condition_clock'] = self.manual_pressure.template_pressure_clock.snapshot()
            snapshot['workflow']['status_message'] = self.liquid_chain.message
        if self.storage_guard is not None and self.end_phase == 'idle':
            if any(s['free_gib'] < self.storage_guard.limits.warning_gib for s in self.storage_guard.samples):
                snapshot.setdefault('faults', []).append(dict(source='Storage', severity='warning',
                    blocking=False, message='Low disk space: new recordings are blocked. '
                    'Acquisition will stop at the configured stop reserve.'))
        if self.end_phase != 'idle':
            self._project_end_snapshot(snapshot)
        elif self.flow.control_stop_context.get("action_code") == "emergency_stop":
            # Match the host's close gate until the recording tail is finalized.
            for command in snapshot["commands"]:
                if command.get("command_id") == "run.end_live_session":
                    command.update(available=False, reason="Finishing emergency-stop recording. Wait for End Live to become available.")
            snapshot["plan"]["live_end"] = dict(phase="stop_tail", message="Finishing emergency-stop recording")
        if self.interruption_reason:
            for stream in ('ui', 'raw'):
                snapshot['recording'][stream].update(active=False, state='interrupted')
            snapshot['plan']['pressure_condition_clock'] = dict(
                state='interrupted', command_elapsed_sec=None, ready_elapsed_sec=None, pressure_ready=False)
            manual = self.manual_pressure
            if manual is not None:
                view = manual.snapshot()
                fresh = time.monotonic() - view.last_poll <= 1.0 / float(Config.PRESSURE_READY_SAMPLING_HZ) + .1
                for channel in snapshot.get('hardware', {}).get('pump', {}).get('channels', []):
                    name = channel.get('logical_id')
                    channel['last_actual'] = channel.get('actual')
                    channel['actual'] = view.readbacks.get(name) if fresh else None
                    channel['target'] = view.targets.get(name)
            snapshot['acquisition']['main_consumed_fps'] = 0.0
        if not self.shell.apply_snapshot(snapshot):
            reason = str(self.shell.fault_status.text() or "unknown snapshot rejection")
            raise RuntimeError(f"current live runtime snapshot was rejected: {reason}")
        self._timings.record("snapshot_ms", (time.perf_counter() - started) * 1000)
        route_timing_trace.end("snapshot_publish", trace_snapshot)

    def overlay_is_active(self) -> bool:
        return bool(self._overlay_proven)

    def _verify_live_lease(self, receipt) -> None:
        """Validate the exact owner token. The acquiring caller keeps release responsibility."""
        coordinator = getattr(self.frontend, "operation_coordinator", None)
        if coordinator is None:
            return
        if receipt is None:
            receipt = self._live_lease = coordinator.acquire_live("seven-route-live")
        if (receipt.mode is not LeaseMode.LIVE or receipt.owner_id != "seven-route-live"
                or coordinator.current() != receipt):
            raise RuntimeError("Live ownership changed during startup. Check device occupancy.")

        self._admission_lease = receipt

    def _release_live_lease(self) -> None:
        lease = self._live_lease
        coordinator = getattr(self.frontend, "operation_coordinator", None)
        if lease is None or coordinator is None:
            return
        coordinator.release(lease)
        self._live_lease = None

    def handle_storage_failure(self, error) -> None:
        """Latch before callbacks; zero precedes journal and evidence work."""
        if threading.get_ident() != self._storage_owner_thread:
            # The independent pressure deadline may report a failed event log.
            # Zero locally now; Qt and flow transitions belong to the owner tick.
            if self._pending_storage_failure is None and not self.storage_fault:
                self._pending_storage_failure = error
                if self.manual_pressure is not None:
                    try:
                        self.manual_pressure.stop('Storage failure during pressure preparation')
                    except Exception:
                        pass  # The pressure controller retains its actual zero failure.
            return
        if self.storage_fault:
            return
        self.storage_fault = str(error)
        self._storage_retained_flow = self.flow
        self.request_live_end()
        if self.storage_guard is not None:
            self.storage_guard.fault(error, point_id=str(getattr(getattr(self.flow, 'writer', None), 'current_point_id', '')))
        self.shell.run_page.console.set_feedback(
            'Storage failure: acquisition stopped. Observe valid zero, then confirm release. '
            'Incomplete evidence is retained; review Settings > Safety & Storage.', failed=True)

    def _advance_storage_end(self) -> None:
        if self.manual_pressure is None:
            return
        if self.end_phase not in {'zeroing', 'zero_failed', 'recording_failed', 'observing'}:
            return
        view = self.manual_pressure.snapshot()
        ready = all(r is None or r.stop_ready() for r in (self.recorder_ui, self.recorder_raw))
        if not ready:
            if time.monotonic() - self._end_drain_started >= 3.0:
                self.end_phase = 'recording_failed'
                self.end_error = 'Writer still owns resources; retry End Live. Storage recovery remains pending.'
            return
        if not self._storage_finalize_attempted:
            self._storage_finalize_attempted = True
            self.retry_storage_evidence()
        if view.state == 'fault':
            self.end_phase, self.end_error = 'zero_failed', view.message
        elif view.state == 'complete' and view.handoff_complete:
            self.end_phase = 'observing'
            self.end_error = 'Storage failure · observe zero, then confirm release; evidence may be incomplete'
            if 'zero_confirmed' not in self.end_evidence:
                self._end_event('zero_confirmed', actual_mbar=view.readbacks, targets_mbar=view.targets)
                self._end_event('observation_started', evidence_complete=not self.storage_evidence_errors)
        else:
            self.end_phase = 'zeroing'

    def retry_storage_evidence(self) -> bool:
        """One operator retry, never a timer loop or a resumed scientific point."""
        errors = []
        if self._pending_queue_save:
            queue = self.template_queue
            if queue is None:
                errors.append('Queue stop: pending queue unavailable')
            else:
                try:
                    queue.save()
                    self._pending_queue_save = False
                except OSError as exc:
                    errors.append(f'Queue stop: {exc}')
        flow = self.flow or self._storage_retained_flow
        if flow is not None and not self._end_recording_finalized:
            # Queue or receipt retries must never reopen a completed recording.
            prior_errors = len(errors)
            for recorder in (self.recorder_ui, self.recorder_raw):
                if recorder is not None:
                    try:
                        retry_recorder_metadata(recorder)
                    except OSError as exc:
                        errors.append(str(exc))
            try:
                self._end_recording_result = flow.stop_active_recording()
            except Exception as exc:
                errors.append('Recording finalization: ' + str(exc))
            try:
                # Both stream stop attempts precede partial point persistence.
                if all(r is None or r.stop_ready() for r in (self.recorder_ui, self.recorder_raw)):
                    if (not self._storage_point_aborted and not flow.non_point_control_active
                            and getattr(flow, 'storage_commit_uncertain', False) is not True):
                        flow.writer.update_current_point_metadata({'interruption_reason': 'storage_failure'})
                        flow.writer.abort_sequence()
                        self._storage_point_aborted = True
                        flow.auto_recovery_cleanup_pending = False
                else:
                    errors.append('Recording drain still pending')
            except Exception as exc:
                errors.append('Partial point evidence: ' + str(exc))
            self._end_recording_finalized = len(errors) == prior_errors
        if self._storage_terminal_pending:
            try:
                finalized = self.cleanup_guard.finalize_terminal_receipt()
                if finalized is None:
                    raise RuntimeError("No terminal receipt was saved")
                self._publish_terminal_receipt(finalized)
                self._storage_terminal_pending = False
            except Exception as exc:
                errors.append('Terminal receipt: ' + str(exc))
        self.storage_evidence_errors = errors
        return not errors

    def prepare_pressure_release(self) -> None:
        if self.closed or (self.end_phase in {'releasing', 'release_failed'} and self.cleanup_guard.pump is None):
            return  # A successful pump close is final; retry only retained resources.
        if self.manual_pressure is None:
            return  # Discovery-only cleanup has no admitted scientific run.
        self.request_live_end()
        self.advance_live_end()
        if self.end_phase not in {'observing', 'releasing', 'release_failed'}:
            raise RuntimeError(self.end_error or 'Waiting for valid zero pressure and recording finalization')
        self.manual_pressure.require_current_zero()
        if self.end_phase != 'releasing':
            self.end_phase = 'releasing'
            view = self.manual_pressure.snapshot()
            self._end_event('release_requested', actual_mbar=view.readbacks,
                            targets_mbar=view.targets, read_monotonic_sec=view.last_poll)

    def _end_event(self, action: str, **detail: Any) -> None:
        stamp = dict(monotonic_sec=time.monotonic(), utc_ns=time.time_ns(), **detail)
        if action in {"end_retry", "zero_failed", "recording_stop_failed"}:
            # Keep the existing last-value fields plus a bounded retry history.
            history = self.end_evidence.setdefault("recovery_history", [])
            history.append(dict(action=action, **stamp))
            del history[:-16]
        if action in {'end_requested', 'zero_confirmed', 'observation_started', 'release_requested'}:
            self.end_evidence.setdefault(action, stamp)
        else:
            self.end_evidence[action] = stamp
        trace = getattr(self.frontend, 'run_trace', None)
        if trace is not None:
            try:
                trace.event('live_end', action, activity_id=self.trace_activity_id, **stamp)
            except Exception:
                import logging
                logging.getLogger(__name__).exception('End Live evidence could not be recorded')

    def cancel_liquid_initialization(self) -> None:
        """Use the normal zero/observe/release lifecycle, without a fake point."""
        if self.end_phase != 'idle':
            return
        try:
            self.request_live_end()
        finally:
            # A reason is required for a later start, never for zero or release.
            if self.flow is not None:
                state = self.initialization_record.state if self.initialization_record else None
                self.flow._begin_emergency_stop_record(self.end_phase != 'zero_failed',
                    initialization_id=str((state or {}).get('initialization_id') or ''))
                self.flow._show_legacy_emergency_stop_reason()
            if self.liquid_chain is not None:
                self.liquid_chain.state = 'cancelled'
                self.liquid_chain.message = 'Initialization cancelled; observe zero pressure, then confirm release.'

    def request_live_end(self) -> None:
        """One ending transaction, shared by oil/water and generic channels."""
        if self.manual_pressure is None or self.end_phase not in {'idle', 'zero_failed', 'recording_failed'}:
            return
        first_request = self.end_phase == 'idle'
        self._recording_end_fault = ""
        self.end_phase = 'zeroing'
        self.end_error = ''
        self._channel_shutdown_requested = True
        self._pending_presentation = None
        self._measurement_accepted = False
        flow = self.flow
        if first_request and flow is not None:
            flow.condition_timer.pause()
            self.end_evidence['measurement_timer_at_request'] = flow.condition_timer.snapshot()
            self._end_point_interrupted = flow.auto_state in {
                STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY, STATE_RECORDING_STEADY,
                STATE_MANUAL_RECORDING, STATE_OPERATOR_FINALIZING}
            pause = getattr(flow, 'sequence_pause', None)
            if pause is not None and pause.blocking and pause.closed_here:
                self._end_point_interrupted = False
            flow.prepare_channel_shutdown()
        if self.liquid_chain is not None:
            self.liquid_chain.state = 'fault'
            self.liquid_chain.message = 'Live ending; automatic continuation cancelled'
        self.manual_pressure.monitor_zero = True
        try:
            # Attempt every owned channel before recorder or evidence I/O.
            self.manual_pressure.stop('End Live: checking all owned channels at zero')
        except Exception as exc:
            self.end_phase = 'zero_failed'
            self.end_error = str(exc)
        self._end_event('end_requested' if first_request else 'end_retry',
                        zero_error=self.end_error, mapping=dict(self.manual_pressure.mapping))
        if first_request and flow is not None:
            flow._set_worker_analysis_enabled(False, reason='live_ending')
        self._end_drain_started = time.monotonic()
        for recorder in (self.recorder_ui, self.recorder_raw):
            if recorder is not None:
                try:
                    recorder.request_stop()
                except Exception as exc:
                    self.end_error = str(exc)
                    self._end_event('recording_stop_failed', reason=str(exc))

        # The owner tick cannot schedule another entry once end_phase changes.
        # Queue persistence can fail on the same volume as the interrupted point.
        if self.template_queue is not None:
            try:
                self.template_queue.stop('End Live requested')
            except OSError as exc:
                self._pending_queue_save = True
                self.storage_evidence_errors.append(f'Queue stop: {exc}')
                self.handle_storage_failure(exc)

    def advance_live_end(self) -> None:
        if self.storage_fault:
            self._advance_storage_end()
            return
        if self.end_phase not in {'zeroing', 'observing', 'zero_failed', 'recording_failed'}:
            return
        manual = self.manual_pressure
        if manual is None:
            return
        view = manual.snapshot()
        if view.state == 'complete' and view.handoff_complete and 'zero_confirmed' not in self.end_evidence:
            self._end_event('zero_confirmed', actual_mbar=view.readbacks, targets_mbar=view.targets)
        if view.state == 'fault':
            if self.end_phase != 'zero_failed':
                self._end_event('zero_failed', reason=view.message)
            self.end_phase = 'zero_failed'
            self.end_error = view.message + " | Check pressure readback, then retry End Live."
            if self._recording_end_fault:
                self.end_error += " | Recording also pending: " + self._recording_end_fault
        elif view.state != 'complete' and self.end_phase == 'observing':
            self.end_phase = 'zeroing'
        if not self._end_recording_finalized and not self._recording_end_fault and self.end_phase != 'recording_failed':
            try:
                ready = all(recorder is None or recorder.stop_ready()
                            for recorder in (self.recorder_ui, self.recorder_raw))
                if ready:
                    if self.flow is not None:
                        if self._end_recording_result is None:
                            self._end_recording_result = self.flow.stop_active_recording()
                        if getattr(self.flow, 'auto_recovery_cleanup_pending', False):
                            # A failed recorder drain must not advance the point ID.
                            # Retry its original abort only after final video metadata
                            # is attached; keep the flag if evidence persistence fails.
                            if not self.flow.non_point_control_active:
                                self.flow.writer.abort_sequence()
                            self.flow.auto_recovery_cleanup_pending = False
                        if self._end_point_interrupted:
                            self.flow.writer.update_current_point_metadata({
                                'condition_timer': self.end_evidence['measurement_timer_at_request']})
                            self.flow.mark_sequence_interrupted('operator_end_live')
                            self.flow._finalize_generation_provenance('operator_end_live')
                        self._end_event('recording_finalized', streams=self._end_recording_result)
                    self._end_recording_finalized = True
                elif time.monotonic() - self._end_drain_started >= 3.0:
                    raise RuntimeError('Recording drain pending after ownership timeout; retry finalization')
            except Exception as exc:
                if isinstance(exc, OSError) and self.storage_guard is not None:
                    self.handle_storage_failure(exc)
                self._recording_end_fault = str(exc) or type(exc).__name__
                self._end_event('recording_stop_failed', reason=self._recording_end_fault)
                if self.end_phase == 'zero_failed':
                    self.end_error += f" | Recording also pending: {exc}"
                else:
                    self.end_error = f"{exc} | Retry End Live to finalize recordings."
                    self.end_phase = 'recording_failed'
        if view.state == 'complete' and view.handoff_complete and self.end_phase == 'zeroing' and self._end_recording_finalized:
            self.end_phase = 'observing'
            self.end_error = ''
            self._end_event('observation_started', actual_mbar=view.readbacks, targets_mbar=view.targets)

    def _tick_ending(self) -> None:
        """Only commands, zero monitoring and camera presentation may continue."""
        boundary = self.frontend.boundary
        if boundary is not None:
            self.shell.apply_command_outcomes(boundary.drain(max_commands=16, time_budget_sec=0.01))
        self.advance_live_end()
        if self.frame_hub is not None:
            info = self.frame_hub.get_info()
            self._cached_runtime_status['acquisition'] = info
        frame_poll = self._frame_consumer.poll()
        if frame_poll.frame is not None:
            self.raw_frame = frame_poll.frame
        self._latest_frame_poll = frame_poll
        if frame_poll.is_new:
            self._pending_presentation = (frame_poll, dict(latest_vision_result=None,
                measurement_point_id='', generation_data_accepted=False,
                display_overlay_result=None, draw_calibration_confirm_ui=False))

    def _project_end_snapshot(self, snapshot: dict[str, Any]) -> None:
        labels = {'zeroing': 'ZEROING…', 'observing': 'ZERO-PRESSURE OBSERVATION',
                  'releasing': 'RELEASING…', 'zero_failed': 'ZERO FAILED',
                  'recording_failed': 'RECORDING FINALIZATION PENDING', 'release_failed': 'RELEASE FAILED'}
        snapshot['plan']['live_end'] = dict(phase=self.end_phase, message=self.end_error or labels.get(self.end_phase, self.end_phase))
        if self.storage_fault:
            snapshot['plan']['live_end']['message'] += ' · STORAGE FAULT — incomplete evidence retained; review Safety & Storage after release'
        snapshot['plan']['pressure_condition_clock'] = {}
        snapshot['plan'].update(auto_advance_enabled=False, decision_waiting=False, active=False)
        snapshot['workflow'].update(state_name=labels.get(self.end_phase, self.end_phase), status_message=self.end_error)
        if self.end_error:
            snapshot.setdefault('faults', []).append(dict(source='Live end', severity='error',
                                                        blocking=True, message=self.end_error))
        if self.frame_hub is not None:
            info = self.frame_hub.get_info()
            stale = bool(info.get('framehub_is_stale', False))
            snapshot['hardware']['camera'].update(running=bool(info.get('running', True)),
                                                  health_state='stale' if stale else 'running')
            if stale:
                snapshot['plan']['live_end']['message'] += ' · CAMERA STALE — last frame only'
        snapshot['vision']['measurement']['available'] = False
        for stream, recorder in (('ui', self.recorder_ui), ('raw', self.recorder_raw)):
            snapshot['recording'][stream].update(active=False,
                state='stopped' if self._end_recording_finalized else 'stopping')
        snapshot.get('runtime_status', {}).get('recording', {}).update(ui_active=False, raw_active=False)
        for command in snapshot.get('commands', []):
            command['available'] = command.get('command_id') in {
                'application.request_controlled_exit', 'run.end_live_session',
                'run.emergency_stop', 'run.submit_emergency_stop_reason'}
            if command.get('command_id') == 'run.end_live_session':
                command['available'] = self.end_phase in {'observing', 'zero_failed', 'recording_failed', 'release_failed'}
            command['reason'] = 'Live ending; pressure increases and sequence advancement are disabled'
        if self.manual_pressure is not None:
            view = self.manual_pressure.snapshot()
            fresh = time.monotonic() - view.last_poll <= 1.0 / float(Config.PRESSURE_READY_SAMPLING_HZ) + .1
            for channel in snapshot['hardware']['pump']['channels']:
                key = channel.get('logical_id')
                channel['target'] = view.targets.get(key)
                channel['actual'] = view.readbacks.get(key) if fresh and view.state != 'fault' else None
        if not self.assembled:
            # A partial close is not a live observation, even if a last image exists.
            snapshot['hardware']['camera'].update(running=False, health_state='release_pending')
            snapshot['acquisition'].update(acquisition_fps=None, main_consumed_fps=None, frame_age_sec=None)
            snapshot['vision'].update(running=False, analysis_fps=None)
            snapshot.get('runtime_status', {}).get('acquisition', {}).update(running=False, fps=None)
            snapshot['plan']['live_end']['message'] += ' · PREVIEW STOPPED — RELEASE PENDING'
            if self.cleanup_guard.pump is None:
                snapshot['hardware']['pump'].update(connected=False, offline=True)
                for channel in snapshot['hardware']['pump']['channels']:
                    channel.update(actual=None, target=None)

    def interrupt_runtime(self, reason: str) -> None:
        """Revoke future work and request zero before any recorder or log work."""
        if self.interruption_reason:
            return
        self.interruption_reason = reason
        self._channel_shutdown_requested = True
        self._pending_presentation = None
        self._measurement_accepted = False
        failures = []
        if self.flow is not None:
            try:
                self.flow.prepare_channel_shutdown()
            except Exception as exc:
                failures.append(f'freeze: {type(exc).__name__}: {exc}')
        if self.liquid_chain is not None:
            self.liquid_chain.state = 'fault'
            self.liquid_chain.message = reason + '; automatic continuation cancelled'
        if self.manual_pressure is not None:
            try:
                self.manual_pressure.stop(reason)
            except Exception as exc:
                failures.append(f'zero: {type(exc).__name__}: {exc}')
        queue = getattr(self, 'template_queue', None)
        if queue is not None:
            try:
                queue.stop(reason)
            except Exception as exc:
                failures.append(f'queue stop evidence: {type(exc).__name__}: {exc}')
        initialization = getattr(self, 'initialization_record', None)
        if initialization is not None:
            try:
                initialization.invalidate_clock(reason)
            except Exception as exc:
                failures.append(f'initialization evidence: {type(exc).__name__}: {exc}')
        if self.terminal_receipt_session is not None:
            try:
                self.terminal_receipt_session.set_terminal(
                    TerminalKind.CONTROLLED_STOP, reason,
                    root_fault={'source': 'runtime_continuity', 'reason': reason})
            except Exception as exc:
                failures.append(f'terminal evidence: {type(exc).__name__}: {exc}')
        for recorder in (self.recorder_ui, self.recorder_raw):
            sink = getattr(recorder, 'writer', None)
            if sink is not None:
                try:
                    sink.abort_presentation(reason)
                except Exception as exc:
                    failures.append(f'recording abort: {type(exc).__name__}: {exc}')
        if self.flow is not None:
            try:
                self.flow.mark_sequence_interrupted(reason)
            except Exception as exc:
                failures.append(f'point evidence: {type(exc).__name__}: {exc}')
            finally:
                try:
                    self.flow.prepare_channel_shutdown()
                except Exception as exc:
                    failures.append(f'freeze: {type(exc).__name__}: {exc}')
            self.flow.invalidate_liquid_path_confirmation()
            self.flow.set_status_message(reason + '; zero / release and prepare again')
        self.shell.run_page.console.set_feedback(reason + '; ' + '; '.join(failures), failed=True)
        self._publish_snapshot()

    def _publish_terminal_receipt(self, finalized) -> None:
        if finalized is not None:
            receipt, paths = finalized
            data = receipt.to_dict()
            self.final_terminal_evidence = {
                "terminal_state": data["terminal_kind"],
                "terminal_receipt_path": paths.json_path,
                "human_receipt_path": paths.text_path,
                "structured_evidence_path": data["structured_evidence_ref"],
                "completed_phases": data["completed_phases"],
                "last_completed_stage": data["last_completed_stage"],
                "resource_release_state": data["resource_release"]["state"],
                "owned_resources": data["resource_release"]["pending_resources"],
                "artifacts": [{**item, "kind": item["artifact_id"]} for item in data["artifacts"]],
            }
            from runtime_module.run_traceability import notify
            notify(self.terminal_observer, 'live_finalized', {
                **data, 'receipt_paths': [paths.json_path, paths.text_path]})

    def safe_close(self) -> None:
        if self._closed:
            return
        self.prepare_pressure_release()
        admitted = self.assembled
        self.assembled = False
        self._reset_ep_notice_timer()
        self._pending_presentation = None
        terminal = self.terminal_receipt_session
        if admitted and terminal is not None and terminal.terminal_kind is TerminalKind.ADMISSION_REJECTION:
            terminal.set_terminal(TerminalKind.OPERATOR_STOP, "Operator ended the admitted Live session")
        try:
            self.cleanup_guard.cleanup()
        finally:
            if self.cleanup_guard.pump is None and self.manual_pressure is not None:
                self.manual_pressure.monitor_zero = False
        if self.cleanup_guard.state is not LiveLifecycleState.CLOSED:
            raise RuntimeError("Live resource cleanup is still pending")
        self._end_event('resources_released')
        try:
            finalized = self.cleanup_guard.finalize_terminal_receipt()
        except OSError as exc:
            self._storage_terminal_pending = True
            self.handle_storage_failure(exc)
            self.storage_evidence_errors.append('Terminal receipt: ' + str(exc))
            finalized = None
            self.final_terminal_evidence = {'terminal_state': 'storage_fault',
                'resource_release_state': 'confirmed', 'evidence_complete': False,
                'errors': list(self.storage_evidence_errors)}
        self._release_live_lease()
        self._publish_terminal_receipt(finalized)
        self._closed = True
        self.owns_resources = False
        if self.storage_fault:
            self._storage_retained_flow = self.flow
        self.flow = None
        self.vision_worker = None
        self.frame_hub = None
        self.camera = None
        self.pump = None
        self.shell.set_live_recording_surface_active(False)
        self.shell.set_video_image(None)
        self.shell.run_page.roi_diagnostics.setText("ROI · session ended")
        if self.frontend.runtime_host is not None:
            self.frontend.runtime_host.live_pressure_panel.unbind()
            self.frontend.runtime_host.liquid_chain_panel.bind(None)
            self.liquid_chain = None


__all__ = ["ProductionRuntimeService"]
