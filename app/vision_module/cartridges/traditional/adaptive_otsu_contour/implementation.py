import cv2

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
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)


class DropletAdaptiveOtsuContourPlugin(VersionedVisionCartridgeBase):
    plugin_name = "droplet_adaptive_otsu_contour"
    plugin_version = "0.1.0"
    cartridge_family = "traditional_threshold_contour"
    cartridge_variant = "adaptive_otsu"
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
            "help_text": "Minimum contour area filter.",
        },
    ]

    def _default_params(self):
        return {
            "threshold_mode": "adaptive",
            "adaptive_block_size": 11,
            "adaptive_c": 2,
            "fixed_threshold": 127,
            "invert": True,
            "min_area": 300,
            "max_area": 999999,
            "morph_open_iter": 1,
            "morph_close_iter": 0,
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
        }

    def _initialize_cartridge_state(self) -> None:
        pass

    def _run_detection(self, *, frame, analysis_context, calibrator_view):
        self.last_detections = []
        if self.process_scale != 1.0:
            frame = cv2.resize(frame, (0, 0), fx=self.process_scale, fy=self.process_scale)
        frame_bgr, gray = self._prepare_frame_pair(frame)
        output = frame_bgr.copy()
        work = apply_standard_preprocessing(gray, self.params)
        binary = threshold_gray(work, self.params)
        if self.params.get("use_channel_mask", True):
            binary = apply_channel_mask(binary, calibrator_view.get_mask_points(*binary.shape), binary.shape)
        binary = apply_morphology(binary, self.params)
        for contour in extract_external_contours(binary):
            if cv2.contourArea(contour) < float(self.params.get("min_area", 300)):
                continue
            detection = make_detection_from_contour(
                contour,
                source="cartridge_adaptive_otsu_contour",
                analysis_context=analysis_context,
                calibrator_view=calibrator_view,
                frame_shape=output.shape[:2],
                confidence=None,
                meta={"threshold_mode": self.params.get("threshold_mode", "adaptive")},
                runtime_recommendation=self.runtime_recommendation,
                algorithm_group="traditional",
            )
            if detection is None or detection["area"] > float(self.params.get("max_area", 999999)):
                continue
            append_detection(self.last_detections, detection, output)
        return output


