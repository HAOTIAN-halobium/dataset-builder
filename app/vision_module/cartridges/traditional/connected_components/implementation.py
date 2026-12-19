import time

import cv2
import numpy as np

from vision_module.plugins.utils.droplet_detection_contract import (
    append_detection,
    make_detection_from_contour,
)
from vision_module.plugins.utils.droplet_preprocessing import (
    apply_channel_mask,
    apply_morphology,
    apply_standard_preprocessing,
    extract_external_contours,
    threshold_gray,
)
from vision_module.plugins.utils.process_scale_coordinate_space import (
    build_scaled_analysis_context,
    build_scaled_context_view,
    restore_detection_to_source_space,
)
from vision_module.plugins.utils.local_elastic_channel import (
    apply_local_elastic_channel_support,
)
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)


class DropletConnectedComponentsPlugin(VersionedVisionCartridgeBase):
    plugin_name = "droplet_connected_components"
    plugin_version = "0.1.0"
    cartridge_family = "traditional_connected_components"
    cartridge_variant = "opencv"
    runtime_mode = "live"
    runtime_recommendation = "live_recommended"
    max_history = 200
    _TUNING_PARAM_MAP = {
        "dust_filter": "min_area",
    }
    _TUNING_SCHEMA = [
        {
            "key": "dust_filter",
            "label": "Min area",
            "min": 50,
            "max": 500,
            "step": 50,
            "default": 300,
            "help_text": "Minimum connected-area filter.",
        },
    ]

    def _default_params(self):
        return {
            "threshold_mode": "adaptive",
            "adaptive_block_size": 11,
            "adaptive_c": 2,
            "invert": True,
            "min_area": 300,
            "max_area": 999999,
            "connectivity": 8,
            "morph_open_iter": 1,
            "morph_close_iter": 1,
            "use_channel_mask": True,
            "process_scale": 1.0,
            "gate_line_ratio": 0.3,
            "track_max_age": 20,
            "analysis_roi_enabled": True,
            "analysis_roi_junction_exclusion_ratio": 0.20,
            "analysis_roi_exit_margin_ratio": 0.05,
            "analysis_roi_profile_name": "traditional_main_channel_guard",
            "use_clahe": True,
            "blur_ksize": 5,
            "local_elastic_channel_enabled": False,
        }

    def _initialize_cartridge_state(self) -> None:
        pass

    def _run_detection(self, *, frame, analysis_context, calibrator_view):
        stage_timings = {}
        stage_started = time.perf_counter()
        self.last_detections = []
        source_frame_bgr, _ = self._prepare_frame_pair(frame)
        output = source_frame_bgr.copy()
        processing_context = build_scaled_analysis_context(
            analysis_context,
            self.process_scale,
        )
        processing_view = build_scaled_context_view(
            analysis_context,
            self.process_scale,
        )
        if self.process_scale != 1.0:
            frame = cv2.resize(frame, (0, 0), fx=self.process_scale, fy=self.process_scale)
        frame_bgr, gray = self._prepare_frame_pair(frame)
        work = apply_standard_preprocessing(gray, self.params)
        binary = threshold_gray(work, self.params)
        stage_timings["preprocess_and_threshold_ms"] = (
            time.perf_counter() - stage_started
        ) * 1000.0

        support_started = time.perf_counter()
        elastic_metadata = {
            "enabled": False,
            "reason": "channel_mask_disabled",
            "trigger_count": 0,
            "extension_px": 0,
        }
        if self.params.get("use_channel_mask", True):
            if self.params.get("local_elastic_channel_enabled", False):
                binary, elastic_metadata = apply_local_elastic_channel_support(
                    binary,
                    getattr(processing_context, "channel_polygon", None),
                    getattr(processing_context, "channel_width_px", None),
                    self.params,
                )
            else:
                binary = apply_channel_mask(
                    binary,
                    processing_view.get_mask_points(*binary.shape),
                    binary.shape,
                )
        stage_timings["elastic_channel_support_ms"] = (
            time.perf_counter() - support_started
        ) * 1000.0

        component_started = time.perf_counter()
        binary = apply_morphology(binary, self.params)
        area_scale = float(self.process_scale) * float(self.process_scale)
        effective_min_area = max(1.0, float(self.params.get("min_area", 300)) * area_scale)
        effective_max_area = max(
            effective_min_area,
            float(self.params.get("max_area", 999999)) * area_scale,
        )
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(
            binary,
            connectivity=int(self.params.get("connectivity", 8)),
        )
        stage_timings["component_labeling_ms"] = (
            time.perf_counter() - component_started
        ) * 1000.0
        candidate_started = time.perf_counter()
        for label in range(1, num_labels):
            area = float(stats[label, cv2.CC_STAT_AREA])
            if area < effective_min_area or area > effective_max_area:
                continue
            component_mask = np.where(labels == label, 255, 0).astype(np.uint8)
            contours = extract_external_contours(component_mask)
            if not contours:
                continue
            contour = max(contours, key=cv2.contourArea)
            detection = make_detection_from_contour(
                contour,
                source="cartridge_connected_components",
                analysis_context=processing_context,
                calibrator_view=processing_view,
                frame_shape=frame_bgr.shape[:2],
                confidence=None,
                meta={
                    "component_label": int(label),
                    "area_type": "connected_component",
                    "local_elastic_channel": dict(elastic_metadata),
                },
                area_mode="raw_contour",
                runtime_recommendation=self.runtime_recommendation,
                algorithm_group="traditional",
            )
            if detection is None:
                continue
            detection = restore_detection_to_source_space(
                detection,
                self.process_scale,
            )
            if detection is None:
                continue
            detection_meta = detection.setdefault("meta", {})
            if isinstance(detection_meta, dict):
                detection_meta["area_type"] = "connected_component"
            append_detection(self.last_detections, detection, output, draw=False)
        stage_timings["candidate_construction_ms"] = (
            time.perf_counter() - candidate_started
        ) * 1000.0
        stage_timings["elastic_trigger_count"] = int(
            elastic_metadata.get("trigger_count", 0)
        )
        self._last_detector_stage_timings_ms = stage_timings
        return output
