import math
import time
from abc import abstractmethod
from collections import deque
from typing import Any, Dict, Optional

import cv2
import numpy as np

from measurement_module import (
    PhysicalMeasurementInput,
    PhysicalMeasurementResult,
    create_default_physical_measurement_registry,
)
from vision_module.core.analysis_context import AnalysisContext, LegacyAnalysisContextView
from vision_module.core.host_capability import VisionHostCapability
from vision_module.core.plugin_base import VisionPluginBase
from vision_module.core.tuning_capability import (
    VisionTuningCapability,
    VisionTuningSchemaCapability,
)
from vision_module.core.vision_result import (
    ChannelResult,
    DropletResult,
    OverlayPrimitive,
    VisionEvent,
    VisionMetrics,
    VisionResult,
)
from vision_module.geometry import (
    StaticChannelGeometry,
    build_counting_geometry,
    build_directional_analysis_roi,
    detection_in_analysis_roi,
)
from vision_module.measurement import measure_projected_geometry
from vision_module.geometry.analysis_roi import build_analysis_roi_from_region
from vision_module.geometry.chip_geometry_profile import RoiRegion
from vision_module.postprocessing import apply_candidate_filter_profile
from vision_module.tracking import (
    SharedCountingPipeline,
    normalize_candidate_detections,
    validate_vision_result_semantics,
)


class VersionedVisionCartridgeBase(
    VisionPluginBase,
    VisionHostCapability,
    VisionTuningCapability,
    VisionTuningSchemaCapability,
):
    """
    Extensible production vision cartridge base class.

    Design goals:
    - Allow variants such as `beta/stable` within a cartridge family.
    - Expose the production VisionPlugin contract to the host, rather than a legacy algorithm
    forwarding wrapper.
    - Reuse only host wrapping and structured-result logic within the current family, not legacy
    engine objects.
    """

    plugin_name: str = "versioned_cartridge"
    plugin_version: str = "0.1.0"
    cartridge_family: str = "unknown_family"
    cartridge_variant: str = "stable"
    runtime_mode: str = "live"

    _TUNING_PARAM_MAP = {}
    _TUNING_SCHEMA = []

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config=config)
        self.cartridge_kwargs = dict(
            self.config.get("cartridge_kwargs", self.config.get("engine_kwargs", {}))
        )
        self.params = dict(self._default_params())

        # Legacy config remains available through cartridge_kwargs for compatibility.
        self.params.update(dict(self.config.get("recipe_parameter_values") or {}))
        self.recipe_tracking_values = dict(
            self.config.get("recipe_tracking_values") or {}
        )
        # Keep the two historical diagnostic fields visible without flattening
        # tracking-only metadata such as the policy identifier into params.
        for compatibility_key in ("gate_line_ratio", "track_max_age"):
            if compatibility_key in self.recipe_tracking_values:
                self.params[compatibility_key] = self.recipe_tracking_values[
                    compatibility_key
                ]
        self.recipe_filter_values = dict(
            self.config.get("recipe_filter_values") or {}
        )
        self.host_admission_filter_values = dict(
            self.config.get("host_admission_filter_values") or {}
        )
        self.host_admission_filter_profile_id = str(
            self.config.get("host_admission_filter_profile_id") or ""
        )
        self.host_disable_recipe_filter_stage = bool(
            self.config.get("host_disable_recipe_filter_stage", False)
        )
        self.host_admission_transition = dict(
            self.config.get("host_admission_transition") or {}
        )
        self.active_generation_state_id = str(
            self.config.get("active_generation_state_id") or ""
        )
        self.resolved_recipe_snapshot = dict(
            self.config.get("resolved_recipe_snapshot") or {}
        )
        self.recipe_snapshot_sha256 = str(
            self.resolved_recipe_snapshot.get("snapshot_sha256", "")
        )
        self.last_detections = []
        self._fps_start_time = time.time()
        self._fps_frame_count = 0
        self._analysis_fps = 0.0
        self._last_context_calibrated: Optional[bool] = None
        self._physical_measurement_config = dict(
            self.config.get("physical_measurement") or {}
        )
        self._measurement_diagnostics_config = dict(
            self.config.get("measurement_diagnostics") or {}
        )
        self._physical_measurement_cartridge = None
        if bool(self._physical_measurement_config.get("enabled", False)):
            registry = create_default_physical_measurement_registry()
            self._physical_measurement_cartridge = registry.create(
                self._physical_measurement_config.get(
                    "cartridge_id", "musterd_2015_rectangular_elongated"
                )
            )
        self._shared_counting = SharedCountingPipeline(
            gate_line_ratio=float(
                self.recipe_tracking_values.get(
                    "gate_line_ratio", self.params.get("gate_line_ratio", 0.3)
                )
            ),
            track_max_age=int(
                self.recipe_tracking_values.get(
                    "track_max_age", self.params.get("track_max_age", 5)
                )
            ),
            max_history=int(getattr(self, "max_history", 200)),
            transverse_distance_weight=float(
                self.recipe_tracking_values.get("transverse_distance_weight", 10.0)
            ),
            direction_jitter_ratio=float(
                self.recipe_tracking_values.get("direction_jitter_ratio", 0.3)
            ),
            direction_penalty=float(
                self.recipe_tracking_values.get("direction_penalty", 5000.0)
            ),
            dynamic_radius_min_px=float(
                self.recipe_tracking_values.get("dynamic_radius_min_px", 50.0)
            ),
            association_policy=str(
                self.recipe_tracking_values.get(
                    "association_policy", "greedy_nearest_v1"
                )
            ),
            diameter_continuity_weight=float(
                self.recipe_tracking_values.get(
                    "diameter_continuity_weight", 0.0
                )
            ),
            min_confirmed_upstream_frames=int(
                self.recipe_tracking_values.get(
                    "min_confirmed_upstream_frames", 1
                )
            ),
            upstream_margin_ratio=float(
                self.recipe_tracking_values.get("upstream_margin_ratio", 0.0)
            ),
            representative_measurement_policy=str(
                self.recipe_tracking_values.get(
                    "representative_measurement_policy", "track_max_v1"
                )
            ),
            representative_observation_limit=int(
                self.recipe_tracking_values.get(
                    "representative_observation_limit",
                    self._measurement_diagnostics_config.get(
                        "max_observations_per_track", 64
                    ),
                )
            ),
            measurement_diagnostics_enabled=bool(
                self._measurement_diagnostics_config.get("enabled", False)
            ),
        )
        self.process_scale = 1.0
        self._analysis_roi = None
        self._last_roi_filter_metadata = {}
        self._last_filter_metadata = {}
        self._last_recipe_filter_metadata = {}
        self._last_detector_stage_timings_ms = {}
        self._latency_history_ms = deque(maxlen=180)
        self._stage_latency_history_ms = {}
        self._initialize_cartridge_state()
        self._apply_common_runtime_settings()
        self.is_initialized = True

    def _default_params(self) -> Dict[str, Any]:
        return {
            "min_area": 300,
            "gate_line_ratio": 0.3,
            "track_max_age": 5,
            "analysis_roi_enabled": False,
            "analysis_roi_junction_exclusion_ratio": 0.20,
            "analysis_roi_exit_margin_ratio": 0.05,
            "analysis_roi_profile_name": "directional_main_channel",
        }

    def get_tuning_state(self) -> Dict[str, Any]:
        state = {}
        for tuning_key, param_key in self._TUNING_PARAM_MAP.items():
            if param_key in self.params:
                state[tuning_key] = self.params.get(param_key)
        return state

    def get_tuning_schema(self):
        return [dict(item) for item in self._TUNING_SCHEMA]

    def get_host_capabilities(self) -> Dict[str, Any]:
        return {
            "counting": {"available": True, "source": "shared_counting_pipeline"},
            "regime_label": {"available": True, "source": "structured_droplet_tag"},
            "tuning": {"available": bool(self.get_tuning_schema()), "source": "tuning_schema"},
        }

    def set_tuning_value(self, key: str, value: Any) -> bool:
        param_key = self._TUNING_PARAM_MAP.get(str(key))
        if param_key is None or param_key not in self.params:
            return False
        try:
            current_value = self.params.get(param_key)
            if isinstance(current_value, bool):
                self.params[param_key] = bool(value)
            elif isinstance(current_value, int) and not isinstance(current_value, bool):
                self.params[param_key] = int(round(float(value)))
            elif isinstance(current_value, float):
                self.params[param_key] = float(value)
            else:
                self.params[param_key] = value
        except (TypeError, ValueError):
            return False
        return True

    def reset(self) -> None:
        self.last_detections.clear()
        self._shared_counting.reset()
        self._fps_start_time = time.time()
        self._fps_frame_count = 0
        self._analysis_fps = 0.0
        self._last_context_calibrated = None
        self._analysis_roi = None
        self._last_filter_metadata = {}
        self._last_recipe_filter_metadata = {}
        self._last_detector_stage_timings_ms = {}
        self._latency_history_ms.clear()
        self._stage_latency_history_ms.clear()
        self._apply_common_runtime_settings()
        self._reset_cartridge_state()

    def reset_counting_state(self) -> None:
        """Reset only recipe tracking/counting at a point-admission boundary."""

        self.last_detections.clear()
        self._shared_counting.reset()

    def analyze_frame(
        self,
        frame: np.ndarray,
        calibrator=None,
        frame_id: Optional[int] = None,
        timestamp: Optional[float] = None,
    ) -> VisionResult:
        if timestamp is None:
            timestamp = time.time()

        frame_shape = getattr(frame, "shape", None)
        analysis_context = self._build_analysis_context(calibrator, frame_shape)
        self._handle_context_transition((analysis_context.has_geometry, analysis_context.is_calibrated))
        calibrator_view = self._build_legacy_context_view(analysis_context, calibrator)

        t0 = time.perf_counter()
        stage_latency_ms = {}
        self._last_detector_stage_timings_ms = {}
        try:
            stage_started = time.perf_counter()
            annotated_frame = self._run_detection(
                frame=frame,
                analysis_context=analysis_context,
                calibrator_view=calibrator_view,
            )
            stage_latency_ms["detector_total_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0
            detector_stage_evidence = dict(self._last_detector_stage_timings_ms)
            self._update_analysis_fps()

            stage_started = time.perf_counter()
            static_geometry = StaticChannelGeometry.from_analysis_context(analysis_context)
            result_frame_shape = getattr(annotated_frame, "shape", frame.shape)
            self._analysis_roi = self._build_analysis_roi_contract(
                result_frame_shape,
                analysis_context,
            )
            normalized_detections = self._apply_analysis_roi_filter(
                self._normalize_candidate_detections(timestamp),
                self._analysis_roi,
            )
            stage_latency_ms["analysis_roi_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0

            stage_started = time.perf_counter()
            recipe_filter_id = str(
                self.resolved_recipe_snapshot.get("filter_profile_id") or ""
            )
            if self.host_disable_recipe_filter_stage:
                self._last_recipe_filter_metadata = {
                    "profile_id": recipe_filter_id,
                    "application": "disabled_by_unified_host_policy",
                    "frozen_asset_preserved": True,
                }
            else:
                recipe_filter_batch = apply_candidate_filter_profile(
                    normalized_detections,
                    self.recipe_filter_values,
                    static_geometry=static_geometry,
                    analysis_roi=self._analysis_roi,
                    profile_id=recipe_filter_id,
                )
                self._last_recipe_filter_metadata = recipe_filter_batch.to_metadata()
                normalized_detections = recipe_filter_batch.kept
            stage_latency_ms["recipe_filter_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0

            stage_started = time.perf_counter()
            if self.host_admission_filter_values:
                host_filter_batch = apply_candidate_filter_profile(
                    normalized_detections,
                    self.host_admission_filter_values,
                    static_geometry=static_geometry,
                    analysis_roi=self._analysis_roi,
                    profile_id=self.host_admission_filter_profile_id,
                )
                self._last_filter_metadata = host_filter_batch.to_metadata()
                normalized_detections = host_filter_batch.kept
            else:
                self._last_filter_metadata = dict(self._last_recipe_filter_metadata)
            stage_latency_ms["host_admission_filter_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0

            stage_started = time.perf_counter()
            droplets = self._build_current_droplets(
                normalized_detections=normalized_detections,
                static_geometry=static_geometry,
            )
            stage_latency_ms["formal_droplet_build_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0

            stage_started = time.perf_counter()
            counting_geometry = build_counting_geometry(
                static_geometry,
                result_frame_shape,
                self.params.get("gate_line_ratio"),
            )
            # Metadata only: source-space geometry and the actual parameters used
            # travel with the selected observation, not with a later counting frame.
            from data_module.algorithm_provenance import algorithm_snapshot
            source_roi = self._analysis_roi.to_rect() if self._analysis_roi else None
            source_context = {
                'image_width_px': int(frame.shape[1]), 'image_height_px': int(frame.shape[0]),
                'coordinate_system': 'analysis_input_full_frame_pixels',
                'roi_rect_xywh': list(source_roi) if source_roi is not None else None,
                'bbox_origin_offset_px': [0, 0], 'detector_process_scale': self.process_scale,
            }
            algorithm = algorithm_snapshot(self) if droplets else None
            for droplet in droplets:
                droplet.meta['source_context'] = source_context
                droplet.meta['actual_algorithm'] = algorithm
            events, shared_metrics = self._shared_counting.process_frame(
                droplets,
                geometry=counting_geometry,
                frame_id=frame_id,
                timestamp=float(timestamp),
            )
            stage_latency_ms["shared_counting_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0

            stage_started = time.perf_counter()
            metrics = self._build_metrics(
                metrics_dict=self._safe_get_metrics(),
                droplets=droplets,
                analysis_context=analysis_context,
                shared_metrics=shared_metrics,
            )
            channel = self._build_channel_result(
                analysis_context,
                static_geometry=static_geometry,
                counting_geometry=counting_geometry,
                analysis_roi=self._analysis_roi,
            )
            overlay_primitives = self._build_overlay_primitives(
                counting_geometry,
                calibrator,
                result_frame_shape,
            )
            stage_latency_ms["result_geometry_and_overlay_ms"] = (
                time.perf_counter() - stage_started
            ) * 1000.0
            latency_ms = (time.perf_counter() - t0) * 1000.0
            stage_latency_ms["pipeline_total_ms"] = latency_ms
            latency_summary = self._record_latency_sample(stage_latency_ms)

            result = VisionResult(
                frame_id=frame_id,
                timestamp=timestamp,
                algorithm_name=self.plugin_name,
                analysis_fps=self._analysis_fps,
                latency_ms=latency_ms,
                frame_gap_count=0,
                droplets=droplets,
                channel=channel,
                metrics=metrics,
                events=events,
                annotated_frame=annotated_frame,
                overlay_primitives=overlay_primitives,
                bad_frame=False,
                warning_flags=[],
                meta={
                    "cartridge_family": self.cartridge_family,
                    "cartridge_variant": self.cartridge_variant,
                    "runtime_mode": self.runtime_mode,
                    "analysis_context": analysis_context.metadata,
                    "shared_counting_pipeline": dict(shared_metrics),
                    "physical_measurement": self._physical_measurement_runtime_metadata(),
                    "recipe_id": self.resolved_recipe_snapshot.get("recipe_id"),
                    "recipe_snapshot_sha256": self.recipe_snapshot_sha256 or None,
                    "filter_profile_id": self.resolved_recipe_snapshot.get(
                        "filter_profile_id"
                    ),
                    "tracking_profile_id": self.resolved_recipe_snapshot.get(
                        "tracking_profile_id"
                    ),
                    "candidate_filter": dict(self._last_filter_metadata),
                    "analysis_roi_filter": dict(self._last_roi_filter_metadata),
                    "recipe_filter_application": dict(
                        self._last_recipe_filter_metadata
                    ),
                    "host_admission_filter_id": (
                        self.host_admission_filter_profile_id or None
                    ),
                    "host_admission_transition": dict(
                        self.host_admission_transition
                    ),
                    "active_generation_state_id": (
                        self.active_generation_state_id or None
                    ),
                    "stage_latency_ms": dict(stage_latency_ms),
                    "detector_stage_evidence": detector_stage_evidence,
                    "latency_window_summary_ms": latency_summary,
                },
            )
            validate_vision_result_semantics(result)
            if latency_ms > 11.1:
                result.warning_flags.append("vision_latency_over_90fps_budget")
            return result
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            self._update_analysis_fps()
            return VisionResult(
                frame_id=frame_id,
                timestamp=timestamp,
                algorithm_name=self.plugin_name,
                analysis_fps=self._analysis_fps,
                latency_ms=latency_ms,
                frame_gap_count=0,
                droplets=[],
                channel=self._build_channel_result(
                    analysis_context,
                    static_geometry=StaticChannelGeometry.from_analysis_context(
                        analysis_context
                    ),
                ),
                metrics=VisionMetrics(),
                events=[
                    VisionEvent(
                        event_type="bad_frame",
                        timestamp=timestamp,
                        frame_id=frame_id,
                        severity="error",
                        message=f"Versioned cartridge failed: {exc}",
                        meta={"exception_type": type(exc).__name__},
                    )
                ],
                annotated_frame=None,
                bad_frame=True,
                warning_flags=["vision_exception"],
                meta={
                    "cartridge_family": self.cartridge_family,
                    "cartridge_variant": self.cartridge_variant,
                    "runtime_mode": self.runtime_mode,
                    "exception": repr(exc),
                    "physical_measurement": self._physical_measurement_runtime_metadata(),
                    "recipe_id": self.resolved_recipe_snapshot.get("recipe_id"),
                    "recipe_snapshot_sha256": self.recipe_snapshot_sha256 or None,
                },
            )

    def get_real_time_metrics(self) -> Dict[str, Any]:
        return {}

    @abstractmethod
    def _initialize_cartridge_state(self) -> None:
        raise NotImplementedError

    def _reset_cartridge_state(self) -> None:
        pass

    def _apply_common_runtime_settings(self) -> None:
        default_scale = self.params.get("process_scale", 1.0)
        self.process_scale = float(
            self.cartridge_kwargs.get("process_scale", default_scale)
        )
        self._shared_counting.gate_line_ratio = float(
            self.recipe_tracking_values.get(
                "gate_line_ratio",
                self.params.get(
                    "gate_line_ratio", self._shared_counting.gate_line_ratio
                ),
            )
        )
        self._shared_counting.track_max_age = int(
            self.recipe_tracking_values.get(
                "track_max_age",
                self.params.get("track_max_age", self._shared_counting.track_max_age),
            )
        )
        self._shared_counting.transverse_distance_weight = float(
            self.recipe_tracking_values.get("transverse_distance_weight", 10.0)
        )
        self._shared_counting.direction_jitter_ratio = float(
            self.recipe_tracking_values.get("direction_jitter_ratio", 0.3)
        )
        self._shared_counting.direction_penalty = float(
            self.recipe_tracking_values.get("direction_penalty", 5000.0)
        )
        self._shared_counting.dynamic_radius_min_px = float(
            self.recipe_tracking_values.get("dynamic_radius_min_px", 50.0)
        )
        self._shared_counting.representative_measurement_policy = str(
            self.recipe_tracking_values.get(
                "representative_measurement_policy", "track_max_v1"
            )
        )

    def _build_analysis_roi_contract(self, frame_shape, analysis_context):
        junction_pos = getattr(analysis_context, "junction_pos", None)
        explicit = self.config.get("confirmed_analysis_roi")
        if explicit is not None:
            if list(frame_shape[:2]) != list(explicit["frame_shape"]):
                raise ValueError("Confirmed ROI frame size changed; confirm geometry again")
            if junction_pos != explicit["generation_direction"]:
                raise ValueError("Confirmed ROI direction does not match calibration")
            x, y, width, height = explicit["rect"]
            return build_analysis_roi_from_region(
                frame_shape, RoiRegion(roi_id="operator_confirmed", role="main_detection",
                                       x=x, y=y, width=width, height=height),
                profile_name="operator_confirmed",
            )
        return build_directional_analysis_roi(
            frame_shape,
            junction_pos,
            enabled=bool(self.params.get("analysis_roi_enabled", False)),
            junction_exclusion_ratio=float(
                self.params.get("analysis_roi_junction_exclusion_ratio", 0.20)
            ),
            exit_margin_ratio=float(
                self.params.get("analysis_roi_exit_margin_ratio", 0.05)
            ),
            profile_name=str(
                self.params.get("analysis_roi_profile_name", "directional_main_channel")
            ),
        )

    def _apply_analysis_roi_filter(self, detections, analysis_roi):
        detections = list(detections or [])
        if not analysis_roi or not getattr(analysis_roi, "enabled", False):
            self._last_roi_filter_metadata = {"input_count": len(detections),
                                              "kept_count": len(detections), "outside_roi_count": 0}
            return detections

        kept = []
        for detection in list(detections or []):
            if detection_in_analysis_roi(detection, analysis_roi):
                meta = dict(detection.get("meta") or {})
                meta["analysis_roi_profile"] = analysis_roi.profile_name
                detection["meta"] = meta
                kept.append(detection)
        self._last_roi_filter_metadata = {
            "input_count": len(detections), "kept_count": len(kept),
            "outside_roi_count": len(detections) - len(kept),
            "reason": "candidate_center_outside_confirmed_or_directional_roi",
            "rect": analysis_roi.to_rect(), "profile": analysis_roi.profile_name,
        }
        return kept

    @abstractmethod
    def _run_detection(
        self,
        *,
        frame: np.ndarray,
        analysis_context: AnalysisContext,
        calibrator_view: LegacyAnalysisContextView,
    ) -> np.ndarray:
        raise NotImplementedError

    def _build_analysis_context(self, calibrator, frame_shape) -> AnalysisContext:
        return AnalysisContext.from_calibrator(calibrator, frame_shape=frame_shape)

    def _build_legacy_context_view(self, analysis_context: AnalysisContext, calibrator):
        return LegacyAnalysisContextView(analysis_context, calibrator_delegate=calibrator)

    def _handle_context_transition(self, is_calibrated: bool) -> None:
        if self._last_context_calibrated is None:
            self._last_context_calibrated = is_calibrated
            return
        if self._last_context_calibrated != is_calibrated:
            self._shared_counting.reset()
            self._reset_cartridge_state()
            self._last_context_calibrated = is_calibrated

    def _safe_get_metrics(self) -> Dict[str, Any]:
        metrics = self.get_real_time_metrics()
        return dict(metrics) if isinstance(metrics, dict) else {}

    def _build_metrics(
        self,
        *,
        metrics_dict: Dict[str, Any],
        droplets,
        analysis_context: AnalysisContext,
        shared_metrics: Dict[str, Any],
    ) -> VisionMetrics:
        droplet_px_values = [
            float(droplet.diameter_px)
            for droplet in droplets
            if droplet.diameter_px is not None
        ]
        mean_px = float(np.mean(droplet_px_values)) if droplet_px_values else None
        std_px = float(np.std(droplet_px_values)) if droplet_px_values else None

        if analysis_context.has_geometry:
            recent_mean_px = self._to_optional_float(shared_metrics.get("recent_mean_px"))
            recent_std_px = self._to_optional_float(shared_metrics.get("recent_std_px"))
            recent_mean_um = self._to_optional_float(shared_metrics.get("recent_mean_um"))
            recent_std_um = self._to_optional_float(shared_metrics.get("recent_std_um"))
        else:
            recent_mean_px = mean_px
            recent_std_px = std_px
            recent_mean_um = None
            recent_std_um = None

        return VisionMetrics(
            total_count=int(shared_metrics.get("total_count", 0)),
            recent_mean_px=recent_mean_px,
            recent_std_px=recent_std_px,
            recent_mean_um=recent_mean_um,
            recent_std_um=recent_std_um,
            recent_hz=self._to_optional_float(shared_metrics.get("recent_hz")),
            current_flow_state=str(metrics_dict.get("current_flow_state", "unknown")),
            measurement_unit="um" if analysis_context.is_calibrated else "px",
            meta={
                "algorithm_metrics": metrics_dict,
                "shared_counting": dict(shared_metrics),
                "measurement_valid": bool(
                    analysis_context.is_calibrated and analysis_context.mask_polygon
                ),
            },
        )

    def _normalize_candidate_detections(self, fallback_timestamp: float):
        return normalize_candidate_detections(
            self.last_detections,
            fallback_timestamp=float(fallback_timestamp),
        )

    def _build_current_droplets(
        self,
        *,
        normalized_detections,
        static_geometry: StaticChannelGeometry,
    ):
        droplets = []
        for detection in normalized_detections:
            meta = dict(detection.get("meta") or {})
            association_geometry = measure_projected_geometry(detection)
            measurement_detection, measurement_bbox = (
                self._build_post_filter_measurement_detection(detection, meta)
            )
            bbox = measurement_bbox or self._to_optional_bbox(detection.get("bbox"))
            channel_valid = self._compute_channel_valid(detection, static_geometry)
            measurement_valid = bool(static_geometry.is_calibrated and channel_valid)
            meta.update(
                {
                    "measurement_valid": measurement_valid,
                    "channel_valid": channel_valid,
                    "coordinate_space": "pixel",
                    "association_diameter_px": (
                        association_geometry.equivalent_diameter_px
                    ),
                }
            )
            projected_geometry = measure_projected_geometry(
                measurement_detection,
                um_per_pixel=(
                    static_geometry.um_per_pixel if measurement_valid else None
                ),
            )
            diameter_px = projected_geometry.equivalent_diameter_px
            if diameter_px is None:
                diameter_px = self._to_optional_float(detection.get("diameter_px"))
            diameter_um = projected_geometry.equivalent_diameter_um
            if diameter_um is None and measurement_valid:
                diameter_um = self._to_optional_float(detection.get("diameter_um"))
            if not measurement_valid:
                diameter_um = None
            physical_result = self._estimate_physical_measurement(
                projected_geometry=projected_geometry,
                static_geometry=static_geometry,
                regime_label=str(detection.get("tag") or "unknown"),
            )
            meta["physical_measurement"] = dict(physical_result.metadata)
            droplets.append(
                DropletResult(
                    id=self._to_optional_int(detection.get("id")),
                    center_x=self._to_optional_float(detection.get("center_x")),
                    center_y=self._to_optional_float(detection.get("center_y")),
                    diameter_px=diameter_px,
                    diameter_um=diameter_um,
                    projected_area_px2=projected_geometry.area_px2,
                    projected_area_um2=projected_geometry.area_um2,
                    projected_equivalent_diameter_px=projected_geometry.equivalent_diameter_px,
                    projected_equivalent_diameter_um=projected_geometry.equivalent_diameter_um,
                    projected_major_axis_px=projected_geometry.major_axis_px,
                    projected_minor_axis_px=projected_geometry.minor_axis_px,
                    projected_major_axis_um=projected_geometry.major_axis_um,
                    projected_minor_axis_um=projected_geometry.minor_axis_um,
                    projected_orientation_deg=projected_geometry.orientation_deg,
                    projected_circularity=projected_geometry.circularity,
                    geometry_source=projected_geometry.source,
                    geometry_valid=projected_geometry.valid,
                    geometry_invalid_reason=projected_geometry.invalid_reason,
                    estimated_volume_um3=physical_result.estimated_volume_um3,
                    volume_equivalent_diameter_estimate_um=(
                        physical_result.volume_equivalent_diameter_estimate_um
                    ),
                    physical_estimator_cartridge_id=physical_result.cartridge_id,
                    physical_estimator_version=physical_result.cartridge_version,
                    estimate_validity=physical_result.validity,
                    estimate_reason=physical_result.reason,
                    bbox=bbox,
                    contour=detection.get("contour"),
                    confidence=self._to_optional_float(detection.get("confidence")),
                    tag=str(detection.get("tag") or "unknown"),
                    timestamp=self._to_optional_float(detection.get("timestamp")),
                    measurement_valid=measurement_valid,
                    pixel_measurement_valid=bool(channel_valid and diameter_px is not None),
                    channel_valid=channel_valid,
                    coordinate_space="pixel",
                    meta=meta,
                )
            )
        return droplets

    def _build_post_filter_measurement_detection(self, detection, meta):
        """Apply detector measurement evidence only after all filters accepted it."""

        override = meta.get("post_filter_measurement_override")
        if not isinstance(override, dict):
            return detection, None
        try:
            center_x = float(override["center_x"])
            center_y = float(override["center_y"])
            radius_px = float(override["radius_px"])
            diameter_px = float(override["diameter_px"])
            area_px2 = float(override["area_px2"])
            bbox_float = tuple(float(item) for item in override["bbox_xywh"])
        except (KeyError, TypeError, ValueError):
            return detection, None
        if (
            radius_px <= 0.0
            or diameter_px <= 0.0
            or area_px2 <= 0.0
            or len(bbox_float) != 4
            or not all(math.isfinite(item) for item in bbox_float)
        ):
            return detection, None

        x, y, width, height = bbox_float
        left = math.floor(x)
        top = math.floor(y)
        right = math.ceil(x + width)
        bottom = math.ceil(y + height)
        bbox = (left, top, max(1, right - left), max(1, bottom - top))
        measurement_meta = dict(meta)
        measurement_meta["area_type"] = "hough_circle"
        measurement_meta["measurement_evidence_schema"] = str(
            override.get("schema_version") or "hough-float-circle-v1"
        )
        measurement_meta["measurement_bbox_float_xywh"] = list(bbox_float)
        measurement_detection = dict(detection)
        measurement_detection.update(
            {
                "center_x": center_x,
                "center_y": center_y,
                "radius_px": radius_px,
                "diameter_px": diameter_px,
                "area": area_px2,
                "bbox": bbox,
                "meta": measurement_meta,
            }
        )
        meta["measurement_evidence_schema"] = measurement_meta[
            "measurement_evidence_schema"
        ]
        meta["measurement_bbox_float_xywh"] = list(bbox_float)
        return measurement_detection, bbox

    def _estimate_physical_measurement(
        self,
        *,
        projected_geometry,
        static_geometry: StaticChannelGeometry,
        regime_label: str,
    ) -> PhysicalMeasurementResult:
        cartridge = self._physical_measurement_cartridge
        if cartridge is None:
            return PhysicalMeasurementResult(
                validity="not_applicable",
                reason="physical_measurement_disabled",
            )
        config = self._physical_measurement_config
        measurement = PhysicalMeasurementInput(
            projected_major_axis_um=projected_geometry.major_axis_um,
            projected_minor_axis_um=projected_geometry.minor_axis_um,
            channel_width_um=static_geometry.real_width_um,
            channel_height_um=config.get("channel_height_um"),
            channel_cross_section_profile=str(
                config.get("channel_cross_section_profile", "unknown")
            ),
            water_phase_wetting=str(config.get("water_phase_wetting", "unknown")),
            calibration_valid=bool(static_geometry.is_calibrated),
            geometry_valid=bool(projected_geometry.valid),
            confinement_confirmed=bool(config.get("confinement_confirmed", False)),
            quasi_static_confirmed=bool(config.get("quasi_static_confirmed", False)),
            thin_film_confirmed=bool(config.get("thin_film_confirmed", False)),
            regime_label=str(regime_label),
        )
        return cartridge.estimate(measurement)

    def _physical_measurement_runtime_metadata(self):
        config = self._physical_measurement_config
        return {
            "enabled": bool(config.get("enabled", False)),
            "cartridge_id": (
                getattr(self._physical_measurement_cartridge, "cartridge_id", None)
            ),
            "cartridge_version": (
                getattr(self._physical_measurement_cartridge, "cartridge_version", None)
            ),
            "channel_height_um": self._to_optional_float(
                config.get("channel_height_um")
            ),
            "channel_cross_section_profile": str(
                config.get("channel_cross_section_profile", "unknown")
            ),
            "water_phase_wetting": str(config.get("water_phase_wetting", "unknown")),
            "confinement_confirmed": bool(config.get("confinement_confirmed", False)),
            "quasi_static_confirmed": bool(config.get("quasi_static_confirmed", False)),
            "thin_film_confirmed": bool(config.get("thin_film_confirmed", False)),
        }

    def _build_channel_result(
        self,
        analysis_context: AnalysisContext,
        *,
        static_geometry: Optional[StaticChannelGeometry] = None,
        counting_geometry=None,
        analysis_roi=None,
    ) -> ChannelResult:
        static_geometry = static_geometry or StaticChannelGeometry.from_analysis_context(
            analysis_context
        )
        if analysis_context.calibration_status == "missing":
            return ChannelResult(calibration_status="missing")

        return ChannelResult(
            junction_pos=static_geometry.junction_pos,
            roi=analysis_roi.to_rect() if analysis_roi is not None else None,
            channel_width_px=static_geometry.channel_width_px,
            um_per_pixel=static_geometry.um_per_pixel,
            calibration_status=analysis_context.calibration_status,
            meta={
                **analysis_context.metadata,
                "measurement_valid": bool(static_geometry.is_calibrated),
                "strict_channel_geometry_available": bool(static_geometry.mask_polygon),
                "analysis_roi_enabled": bool(
                    analysis_roi is not None and getattr(analysis_roi, "enabled", False)
                ),
                "analysis_roi_profile": (
                    getattr(analysis_roi, "profile_name", None)
                    if analysis_roi is not None
                    else None
                ),
            },
            real_width_um=static_geometry.real_width_um,
            flow_direction=static_geometry.flow_direction,
            is_horizontal=static_geometry.is_horizontal,
            mask_polygon=static_geometry.mask_polygon,
            wall_lines=list(static_geometry.wall_lines),
            calibration_slice_pos=self._to_optional_float(
                static_geometry.calibration_slice_pos
            ),
            calibration_geometry={
                "mask_polygon": static_geometry.mask_polygon,
                "wall_lines": list(static_geometry.wall_lines),
                "width_measurement_line": static_geometry.width_measurement_line,
                "scale_bar": static_geometry.scale_bar,
                "counting_gate": (
                    {
                        "line_ratio": counting_geometry.gate_line_ratio,
                        "gate_position": counting_geometry.gate_position,
                        "gate_points": counting_geometry.gate_points,
                    }
                    if counting_geometry is not None
                    else None
                ),
            },
        )

    def _build_overlay_primitives(self, counting_geometry, calibrator, frame_shape):
        overlays = []
        if frame_shape is None or len(frame_shape) < 2:
            return overlays
        h, w = int(frame_shape[0]), int(frame_shape[1])
        roi_rect = self._analysis_roi.to_rect() if self._analysis_roi is not None else None
        if roi_rect is not None and self._analysis_roi is not None:
            x, y, width, height = roi_rect
            overlays.append(OverlayPrimitive(
                primitive_type="rectangle", points=[(x, y), (x + width - 1, y + height - 1)],
                color=(207, 224, 0), thickness=2, label="analysis_roi",
                meta={"source": self._analysis_roi.profile_name},
            ))
        if calibrator is not None and hasattr(calibrator, "get_overlay_primitives"):
            try:
                overlays.extend(calibrator.get_overlay_primitives(h, w) or [])
            except Exception:
                pass
        if (
            counting_geometry is not None
            and counting_geometry.supports_counting()
        ):
            overlays.append(
                OverlayPrimitive(
                    primitive_type="line",
                    points=[
                        (int(round(x)), int(round(y)))
                        for x, y in counting_geometry.gate_points
                    ],
                    color=(255, 0, 0),
                    thickness=1,
                    label="counting_gate",
                    meta={"source": "counting_geometry_contract"},
                )
            )
        return overlays

    def _record_latency_sample(self, stage_latency_ms):
        total = self._to_optional_float(stage_latency_ms.get("pipeline_total_ms"))
        if total is not None:
            self._latency_history_ms.append(total)

        for name, value in dict(stage_latency_ms or {}).items():
            if not str(name).endswith("_ms"):
                continue
            numeric = self._to_optional_float(value)
            if numeric is None:
                continue
            history = self._stage_latency_history_ms.setdefault(
                str(name),
                deque(maxlen=180),
            )
            history.append(numeric)

        summary = {
            "sample_count": len(self._latency_history_ms),
            "pipeline": self._percentile_summary(self._latency_history_ms),
            "stages": {},
        }
        for name, history in self._stage_latency_history_ms.items():
            summary["stages"][name] = self._percentile_summary(history)
        return summary

    @staticmethod
    def _percentile_summary(values):
        samples = np.asarray(list(values or []), dtype=np.float64)
        if samples.size == 0:
            return {"p50": None, "p95": None, "p99": None}
        return {
            "p50": float(np.percentile(samples, 50)),
            "p95": float(np.percentile(samples, 95)),
            "p99": float(np.percentile(samples, 99)),
        }

    def _update_analysis_fps(self) -> None:
        self._fps_frame_count += 1
        elapsed = time.time() - self._fps_start_time
        if elapsed >= 1.0:
            self._analysis_fps = self._fps_frame_count / elapsed
            self._fps_frame_count = 0
            self._fps_start_time = time.time()

    def _compute_channel_valid(
        self,
        detection: Dict[str, Any],
        static_geometry: StaticChannelGeometry,
    ) -> Optional[bool]:
        center_x = self._to_optional_float(detection.get("center_x"))
        center_y = self._to_optional_float(detection.get("center_y"))
        if center_x is None or center_y is None:
            return None
        if not static_geometry.has_geometry or not static_geometry.mask_polygon:
            return False
        return bool(static_geometry.contains_point((center_x, center_y)))

    def _prepare_frame_pair(self, frame):
        if frame is None:
            raise ValueError("Input frame is None.")
        if frame.dtype != np.uint8:
            frame = np.clip(frame, 0, 255).astype(np.uint8)
        if frame.ndim == 2:
            gray = frame
            frame_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            return frame_bgr, gray
        if frame.ndim == 3 and frame.shape[2] == 1:
            gray = frame[:, :, 0]
            frame_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            return frame_bgr, gray
        if frame.ndim == 3 and frame.shape[2] == 3:
            frame_bgr = frame
            gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
            return frame_bgr, gray
        if frame.ndim == 3 and frame.shape[2] == 4:
            frame_bgr = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
            gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
            return frame_bgr, gray
        raise ValueError(f"Unsupported frame shape: {frame.shape}")

    def _to_optional_float(self, value):
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _to_optional_int(self, value):
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _to_optional_bbox(self, value):
        if value is None:
            return None
        try:
            x, y, w, h = value
            return (int(x), int(y), int(w), int(h))
        except (TypeError, ValueError):
            return None
