import time

import cv2
import numpy as np

from vision_module.cartridges.traditional.hough_circle.outer_boundary_evidence import (
    measure_directional_outer_boundary_evidence,
)

from vision_module.plugins.utils.droplet_detection_contract import (
    append_detection,
    make_detection_from_circle,
)
from vision_module.plugins.utils.droplet_preprocessing import (
    apply_standard_preprocessing,
)
from vision_module.plugins.utils.process_scale_coordinate_space import (
    build_scaled_analysis_context,
    build_scaled_context_view,
    restore_detection_to_source_space,
)
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)


class DropletHoughCirclePlugin(VersionedVisionCartridgeBase):
    plugin_name = "droplet_hough_circle"
    plugin_version = "0.1.0"
    cartridge_family = "traditional_hough"
    cartridge_variant = "circle"
    runtime_mode = "live"
    runtime_recommendation = "live_conditional"
    max_history = 200
    _TUNING_PARAM_MAP = {
        "circle_vote": "param2",
    }
    _TUNING_SCHEMA = [
        {
            "key": "circle_vote",
            "label": "Circle vote",
            "min": 10,
            "max": 60,
            "step": 5,
            "default": 30,
            "help_text": "Minimum Hough-circle vote threshold.",
        },
    ]

    def _default_params(self):
        return {
            "dp": 1.2,
            "min_dist_ratio": 0.8,
            "param1": 100,
            "param2": 30,
            "min_radius_px": 5,
            "max_radius_px": 100,
            "process_scale": 1.0,
            "gate_line_ratio": 0.3,
            "track_max_age": 20,
            "use_clahe": True,
            "blur_ksize": 5,
            "hough_outer_evidence_enabled": False,
        }

    def _initialize_cartridge_state(self) -> None:
        pass

    def _run_detection(self, *, frame, analysis_context, calibrator_view):
        self.last_detections = []
        stage_started = time.perf_counter()
        source_frame_bgr, source_gray = self._prepare_frame_pair(frame)
        frame_prepare_ms = (time.perf_counter() - stage_started) * 1000.0
        output = source_frame_bgr.copy()
        stage_started = time.perf_counter()
        processing_context = build_scaled_analysis_context(
            analysis_context,
            self.process_scale,
        )
        processing_view = build_scaled_context_view(
            analysis_context,
            self.process_scale,
        )
        if self.process_scale != 1.0:
            frame = cv2.resize(
                frame,
                (0, 0),
                fx=self.process_scale,
                fy=self.process_scale,
            )
            frame_bgr, gray = self._prepare_frame_pair(frame)
        else:
            frame_bgr, gray = source_frame_bgr, source_gray
        scale_prepare_ms = (time.perf_counter() - stage_started) * 1000.0
        stage_started = time.perf_counter()
        work = apply_standard_preprocessing(gray, self.params)
        preprocessing_ms = (time.perf_counter() - stage_started) * 1000.0
        channel_width = getattr(processing_context, "channel_width_px", None) or (
            20.0 * float(self.process_scale)
        )
        min_dist = max(
            20.0 * float(self.process_scale),
            float(channel_width) * float(self.params.get("min_dist_ratio", 0.8)),
        )
        effective_min_radius = max(
            1,
            int(round(float(self.params.get("min_radius_px", 5)) * float(self.process_scale))),
        )
        effective_max_radius = max(
            effective_min_radius,
            int(round(float(self.params.get("max_radius_px", 100)) * float(self.process_scale))),
        )
        stage_started = time.perf_counter()
        circles = cv2.HoughCircles(
            work,
            cv2.HOUGH_GRADIENT,
            dp=float(self.params.get("dp", 1.2)),
            minDist=min_dist,
            param1=float(self.params.get("param1", 100)),
            param2=float(self.params.get("param2", 30)),
            minRadius=effective_min_radius,
            maxRadius=effective_max_radius,
        )
        hough_vote_ms = (time.perf_counter() - stage_started) * 1000.0
        evidence_enabled = bool(self.params.get("hough_outer_evidence_enabled", False))
        evidence_elapsed_ms = 0.0
        evidence_candidate_count = 0
        candidate_build_ms = 0.0
        if circles is None:
            self._last_detector_stage_timings_ms = {
                "hough_frame_prepare_ms": float(frame_prepare_ms),
                "hough_scale_prepare_ms": float(scale_prepare_ms),
                "hough_preprocessing_ms": float(preprocessing_ms),
                "hough_circle_vote_ms": float(hough_vote_ms),
                "hough_outer_evidence_ms": 0.0,
                "hough_outer_evidence_candidate_count": 0,
                "hough_candidate_build_ms": 0.0,
                "hough_raw_candidate_count": 0,
            }
            return output
        safe_process_scale = max(float(self.process_scale), 1e-9)
        for raw_cx, raw_cy, raw_radius in circles[0, :].astype(float):
            # Keep the historical integer candidate for ROI/filter/tracking identity.
            # The raw Hough circle is carried separately and is only consumed after
            # all admission filters have accepted this candidate.
            cx, cy, radius = np.round(
                [raw_cx, raw_cy, raw_radius]
            ).astype(float)
            source_raw_cx = float(raw_cx) / safe_process_scale
            source_raw_cy = float(raw_cy) / safe_process_scale
            source_raw_radius = float(raw_radius) / safe_process_scale
            candidate_meta = {
                "detector": "cv2.HoughCircles",
                "hough_radius_px": float(radius),
                "post_filter_measurement_override": {
                    "schema_version": "hough-float-circle-v1",
                    "center_x": source_raw_cx,
                    "center_y": source_raw_cy,
                    "radius_px": source_raw_radius,
                    "diameter_px": source_raw_radius * 2.0,
                    "area_px2": float(np.pi * source_raw_radius * source_raw_radius),
                    "bbox_xywh": [
                        source_raw_cx - source_raw_radius,
                        source_raw_cy - source_raw_radius,
                        source_raw_radius * 2.0,
                        source_raw_radius * 2.0,
                    ],
                },
            }
            if evidence_enabled and processing_context is not None:
                evidence_started = time.perf_counter()
                candidate_meta["hough_outer_evidence"] = (
                    measure_directional_outer_boundary_evidence(
                        work,
                        center_x=cx,
                        center_y=cy,
                        radius_px=radius,
                        is_horizontal=processing_context.is_horizontal,
                        angular_samples_per_side=int(
                            self.params.get(
                                "hough_outer_evidence_angular_samples_per_side", 8
                            )
                        ),
                        sector_half_angle_deg=float(
                            self.params.get(
                                "hough_outer_evidence_sector_half_angle_deg", 32.0
                            )
                        ),
                        radial_offset_px=float(
                            self.params.get("hough_outer_evidence_radial_offset_px", 3.0)
                        )
                        * float(self.process_scale),
                        radial_band_samples=int(
                            self.params.get("hough_outer_evidence_radial_band_samples", 2)
                        ),
                        radial_band_step_px=float(
                            self.params.get(
                                "hough_outer_evidence_radial_band_step_px", 2.0
                            )
                        )
                        * float(self.process_scale),
                        min_contrast=float(
                            self.params.get("hough_outer_evidence_min_contrast", 6.0)
                        ),
                    )
                )
                evidence_elapsed_ms += (
                    time.perf_counter() - evidence_started
                ) * 1000.0
                evidence_candidate_count += 1
            candidate_started = time.perf_counter()
            detection = make_detection_from_circle(
                cx,
                cy,
                radius,
                source="cartridge_hough_circle",
                analysis_context=processing_context,
                calibrator_view=processing_view,
                frame_shape=frame_bgr.shape[:2],
                confidence=None,
                meta=candidate_meta,
                runtime_recommendation=self.runtime_recommendation,
                algorithm_group="traditional",
            )
            detection = restore_detection_to_source_space(
                detection,
                self.process_scale,
            )
            append_detection(self.last_detections, detection, output)
            candidate_build_ms += (
                time.perf_counter() - candidate_started
            ) * 1000.0
        self._last_detector_stage_timings_ms = {
            "hough_frame_prepare_ms": float(frame_prepare_ms),
            "hough_scale_prepare_ms": float(scale_prepare_ms),
            "hough_preprocessing_ms": float(preprocessing_ms),
            "hough_circle_vote_ms": float(hough_vote_ms),
            "hough_outer_evidence_ms": float(evidence_elapsed_ms),
            "hough_outer_evidence_candidate_count": int(evidence_candidate_count),
            "hough_candidate_build_ms": float(candidate_build_ms),
            "hough_raw_candidate_count": int(len(circles[0, :])),
        }
        return output
