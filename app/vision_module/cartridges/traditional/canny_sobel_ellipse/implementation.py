import time

import cv2

from vision_module.plugins.utils.droplet_detection_contract import (
    append_detection,
    classify_geometry_tag,
    make_detection_from_contour,
)
from vision_module.plugins.utils.droplet_preprocessing import (
    apply_channel_mask,
    apply_morphology,
    apply_standard_preprocessing,
    extract_external_contours,
)
from vision_module.plugins.utils.local_elastic_channel import (
    apply_local_elastic_channel_support,
    select_outer_concentric_contours,
)
from vision_module.plugins.utils.seeded_physical_boundary import (
    resolve_seeded_physical_boundaries,
)
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)


class DropletCannySobelEllipsePlugin(VersionedVisionCartridgeBase):
    plugin_name = "droplet_canny_sobel_ellipse"
    plugin_version = "0.1.0"
    cartridge_family = "traditional_edge_contour"
    cartridge_variant = "canny_sobel_ellipse"
    runtime_mode = "live"
    runtime_recommendation = "live_conditional"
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
            "help_text": "Minimum contour-area filter after edge extraction.",
        },
    ]

    def _default_params(self):
        return {
            "edge_mode": "canny",
            "canny_low": 50,
            "canny_high": 150,
            "sobel_ksize": 3,
            "morph_close_iter": 1,
            "min_area": 300,
            "fit_ellipse_min_points": 5,
            "use_channel_mask": True,
            "process_scale": 1.0,
            "gate_line_ratio": 0.3,
            "track_max_age": 20,
            "use_clahe": True,
            "blur_ksize": 5,
            "local_elastic_channel_enabled": False,
            "resolve_concentric_outer_contour": False,
            "resolve_seeded_physical_boundary": False,
        }

    def _initialize_cartridge_state(self) -> None:
        pass

    def _edge_map(self, gray):
        mode = str(self.params.get("edge_mode", "canny")).lower()
        if mode == "sobel":
            ksize = int(self.params.get("sobel_ksize", 3))
            grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=ksize)
            grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=ksize)
            magnitude = cv2.magnitude(grad_x, grad_y)
            magnitude = cv2.convertScaleAbs(magnitude)
            _, edges = cv2.threshold(
                magnitude,
                0,
                255,
                cv2.THRESH_BINARY | cv2.THRESH_OTSU,
            )
            return edges
        return cv2.Canny(
            gray,
            int(self.params.get("canny_low", 50)),
            int(self.params.get("canny_high", 150)),
        )

    def _run_detection(self, *, frame, analysis_context, calibrator_view):
        stage_timings = {}
        stage_started = time.perf_counter()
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
        edges = self._edge_map(work)
        stage_timings["preprocess_and_edges_ms"] = (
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
                edges, elastic_metadata = apply_local_elastic_channel_support(
                    edges,
                    getattr(analysis_context, "channel_polygon", None),
                    getattr(analysis_context, "channel_width_px", None),
                    self.params,
                )
            else:
                edges = apply_channel_mask(
                    edges,
                    calibrator_view.get_mask_points(*edges.shape),
                    edges.shape,
                )
        stage_timings["elastic_channel_support_ms"] = (
            time.perf_counter() - support_started
        ) * 1000.0

        contour_started = time.perf_counter()
        edges = apply_morphology(edges, self.params)
        contour_metadata = {
            "input_count": 0,
            "kept_count": 0,
            "suppressed_inner_count": 0,
        }
        boundary_records = []
        uncertain_contours = []
        boundary_metadata = {
            "enabled": False,
            "reason": "profile_disabled",
            "resolved_count": 0,
            "uncertain_count": 0,
            "suppressed_duplicate_count": 0,
        }
        if self.params.get("resolve_seeded_physical_boundary", False):
            contours, _ = cv2.findContours(
                edges,
                cv2.RETR_TREE,
                cv2.CHAIN_APPROX_SIMPLE,
            )
            resolver_started = time.perf_counter()
            boundary_records, uncertain_contours, boundary_metadata = (
                resolve_seeded_physical_boundaries(
                    work,
                    contours,
                    getattr(analysis_context, "channel_polygon", None),
                    getattr(analysis_context, "channel_width_px", None),
                    self.params,
                )
            )
            if not boundary_metadata.get("enabled", False):
                raise RuntimeError(
                    "Seeded physical-boundary resolution requires runtime "
                    "channel calibration and channel width."
                )
            stage_timings["physical_boundary_resolver_ms"] = (
                time.perf_counter() - resolver_started
            ) * 1000.0
            contours = [item["contour"] for item in boundary_records]
            contour_metadata.update(
                {
                    "input_count": int(boundary_metadata["input_contour_count"]),
                    "kept_count": len(contours),
                }
            )
        elif self.params.get("resolve_concentric_outer_contour", False):
            contours, _ = cv2.findContours(
                edges,
                cv2.RETR_TREE,
                cv2.CHAIN_APPROX_SIMPLE,
            )
            contours, contour_metadata = select_outer_concentric_contours(
                contours,
                center_distance_ratio=float(
                    self.params.get("concentric_center_distance_ratio", 0.25)
                ),
                minimum_outer_area_ratio=float(
                    self.params.get("concentric_min_outer_area_ratio", 1.10)
                ),
            )
        else:
            contours = extract_external_contours(edges)
            contour_metadata.update(
                {
                    "input_count": len(contours),
                    "kept_count": len(contours),
                }
            )
        stage_timings["contour_resolution_ms"] = (
            time.perf_counter() - contour_started
        ) * 1000.0

        if self.params.get("physical_boundary_render_uncertain", False):
            cv2.drawContours(
                output,
                uncertain_contours,
                -1,
                (0, 165, 255),
                1,
                cv2.LINE_AA,
            )

        candidate_started = time.perf_counter()
        for boundary_index, contour in enumerate(contours):
            if cv2.contourArea(contour) < float(self.params.get("min_area", 300)):
                continue
            boundary_evidence = (
                boundary_records[boundary_index]
                if boundary_index < len(boundary_records)
                else None
            )
            detection = make_detection_from_contour(
                contour,
                source="cartridge_canny_sobel_ellipse",
                analysis_context=analysis_context,
                calibrator_view=calibrator_view,
                frame_shape=output.shape[:2],
                confidence=None,
                meta={
                    "edge_mode": self.params.get("edge_mode", "canny"),
                    "ellipse_fitted": False,
                    "local_elastic_channel": dict(elastic_metadata),
                    "concentric_resolution": dict(contour_metadata),
                    "physical_boundary_resolution": (
                        {
                            "method": boundary_evidence["method"],
                            "score": float(boundary_evidence["score"]),
                            "coverage": float(boundary_evidence["coverage"]),
                        }
                        if boundary_evidence is not None
                        else dict(boundary_metadata)
                    ),
                },
                runtime_recommendation=self.runtime_recommendation,
                algorithm_group="traditional",
            )
            if detection is None:
                continue
            if len(contour) >= int(self.params.get("fit_ellipse_min_points", 5)):
                ellipse = cv2.fitEllipse(contour)
                major_axis = max(ellipse[1])
                minor_axis = max(1.0, min(ellipse[1]))
                aspect_ratio = float(major_axis / minor_axis)
                detection["aspect_ratio"] = aspect_ratio
                detection["tag"] = classify_geometry_tag(aspect_ratio)
                detection["meta"]["ellipse_fitted"] = True
            append_detection(self.last_detections, detection, output, draw=False)
        stage_timings["candidate_construction_ms"] = (
            time.perf_counter() - candidate_started
        ) * 1000.0
        stage_timings["elastic_trigger_count"] = int(
            elastic_metadata.get("trigger_count", 0)
        )
        stage_timings["concentric_suppressed_count"] = int(
            contour_metadata.get("suppressed_inner_count", 0)
        )
        stage_timings["physical_boundary_resolved_count"] = int(
            boundary_metadata.get("resolved_count", 0)
        )
        stage_timings["physical_boundary_uncertain_count"] = int(
            boundary_metadata.get("uncertain_count", 0)
        )
        stage_timings["physical_boundary_duplicate_count"] = int(
            boundary_metadata.get("suppressed_duplicate_count", 0)
        )
        self._last_detector_stage_timings_ms = stage_timings
        return output
