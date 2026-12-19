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
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)


class DropletDistanceWatershedPlugin(VersionedVisionCartridgeBase):
    plugin_name = "droplet_distance_watershed"
    plugin_version = "0.1.0"
    cartridge_family = "traditional_watershed"
    cartridge_variant = "distance_transform"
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
            "help_text": "Minimum segmented-area filter.",
        },
    ]

    def _default_params(self):
        return {
            "threshold_mode": "adaptive",
            "adaptive_block_size": 11,
            "adaptive_c": 2,
            "invert": True,
            "morph_open_iter": 1,
            "morph_close_iter": 0,
            "dilate_iter": 2,
            "distance_mask_size": 5,
            "sure_fg_ratio": 0.5,
            "min_area": 300,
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
            frame = cv2.resize(
                frame,
                (0, 0),
                fx=self.process_scale,
                fy=self.process_scale,
            )
        frame_bgr, gray = self._prepare_frame_pair(frame)
        output = frame_bgr.copy()
        work = apply_standard_preprocessing(gray, self.params)
        binary = threshold_gray(work, self.params)
        if self.params.get("use_channel_mask", True):
            binary = apply_channel_mask(
                binary,
                calibrator_view.get_mask_points(*binary.shape),
                binary.shape,
            )
        opening = apply_morphology(
            binary,
            {"morph_open_iter": self.params.get("morph_open_iter", 1)},
        )
        kernel = np.ones((3, 3), np.uint8)
        sure_bg = cv2.dilate(
            opening,
            kernel,
            iterations=int(self.params.get("dilate_iter", 2)),
        )
        dist_transform = cv2.distanceTransform(
            opening,
            cv2.DIST_L2,
            int(self.params.get("distance_mask_size", 5)),
        )
        _, sure_fg = cv2.threshold(
            dist_transform,
            float(self.params.get("sure_fg_ratio", 0.5)) * dist_transform.max(),
            255,
            0,
        )
        sure_fg = sure_fg.astype(np.uint8, copy=False)
        unknown = cv2.subtract(sure_bg, sure_fg)
        _, markers = cv2.connectedComponents(sure_fg)
        markers = markers + 1
        markers[unknown == 255] = 0
        markers = cv2.watershed(output.copy(), markers)
        segmented = np.zeros_like(gray)
        segmented[markers > 1] = 255
        for contour in extract_external_contours(segmented):
            if cv2.contourArea(contour) < float(self.params.get("min_area", 300)):
                continue
            detection = make_detection_from_contour(
                contour,
                source="cartridge_distance_watershed",
                analysis_context=analysis_context,
                calibrator_view=calibrator_view,
                frame_shape=output.shape[:2],
                confidence=None,
                meta={"area_type": "watershed_mask"},
                runtime_recommendation=self.runtime_recommendation,
                algorithm_group="traditional",
            )
            if detection is None:
                continue
            detection["meta"]["area_type"] = "watershed_mask"
            append_detection(self.last_detections, detection, output)
        return output

