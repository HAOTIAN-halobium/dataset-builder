"""Single profile-driven implementation for the four active legacy recipes."""

from __future__ import annotations

import math
import time

import cv2
import numpy as np

from vision_module.geometry import (
    derive_flow_direction,
    is_horizontal_generation,
    normalize_generation_direction,
)
from vision_module.plugins.versioned_vision_cartridge_base import (
    VersionedVisionCartridgeBase,
)
from vision_module.plugins.utils.local_elastic_channel import (
    apply_local_elastic_channel_support,
)
from vision_module.postprocessing.legacy_compat import (
    accept_legacy_candidate,
    legacy_flow_tag,
)


class LegacyWatershedCartridge(VersionedVisionCartridgeBase):
    plugin_name = "legacy_beta"
    plugin_version = "0.2.0"
    cartridge_family = "legacy_watershed"
    cartridge_variant = "beta"
    runtime_mode = "live"
    max_history = 200
    _TUNING_PARAM_MAP = {"dust_filter": "min_area"}
    _TUNING_SCHEMA = [
        {
            "key": "dust_filter",
            "label": "Dust area",
            "min": 50,
            "max": 500,
            "step": 50,
            "default": 300,
            "help_text": "Minimum contour-area filter used to reject small artifacts.",
        }
    ]

    def __init__(self, config=None):
        snapshot = dict((config or {}).get("resolved_recipe_snapshot") or {})
        recipe_id = str(snapshot.get("recipe_id", "legacy_beta"))
        replay_source = {
            "legacy_beta_offline_replay": "legacy_beta",
            "legacy_stable_offline_replay": "legacy_stable",
            "optional_legacy_overlap_sensitive_offline_replay": "legacy_beta",
            "processed_series_l02_c01_offline_replay": "legacy_beta",
            "processed_series_l03_c02_offline_replay": "legacy_beta",
            "standard_series_l02_c01_live": "legacy_beta",
            "wall_series_l02_c01_live": "legacy_beta",
            "wall_series_l02_c01_offline_replay": "legacy_beta",
        }
        source_id = replay_source.get(recipe_id, recipe_id)
        identity = {
            "legacy_beta": ("legacy_beta", "live", "beta"),
            "legacy_stable": ("legacy_stable", "live", "stable"),
            "legacy_offline_beta": ("legacy_offline_beta", "offline", "beta"),
            "legacy_offline_stable": ("legacy_offline_stable", "offline", "stable"),
        }.get(source_id)
        if identity is None:
            raise ValueError(f"Unsupported legacy watershed recipe: {recipe_id}.")
        self.plugin_name, self.runtime_mode, self.cartridge_variant = identity
        super().__init__(config=config)

    def _default_params(self):
        return {
            "min_area": 300,
            "gate_line_ratio": 0.3,
            "track_max_age": 20,
            "analysis_roi_enabled": True,
            "analysis_roi_junction_exclusion_ratio": 0.20,
            "analysis_roi_exit_margin_ratio": 0.05,
            "analysis_roi_profile_name": "legacy_main_channel_guard",
            "clahe_clip_limit": 2.0,
            "clahe_tile_size": 8,
            "gaussian_kernel": 5,
            "adaptive_block_size": 11,
            "adaptive_c": 2,
            "channel_mask_shrink_ratio": 0.04,
            "foreground_distance_ratio": 0.5,
            "morph_open_iter": 1,
            "background_dilate_iter": 2,
            "raw_min_area": 10,
            "local_elastic_channel_enabled": False,
        }

    def _initialize_cartridge_state(self) -> None:
        self.junction_pos = normalize_generation_direction(
            self.cartridge_kwargs.get("junction_pos", "R")
        )
        self.is_horizontal = is_horizontal_generation(self.junction_pos)
        self.flow_direction = derive_flow_direction(self.junction_pos)
        print("[Vision] Legacy watershed recipe ready for a new condition.")

    def _run_detection(self, *, frame, analysis_context, calibrator_view):
        stage_timings = {}
        stage_started = time.perf_counter()
        self.last_detections = []
        if self.process_scale != 1.0:
            frame = cv2.resize(
                frame, (0, 0), fx=self.process_scale, fy=self.process_scale
            )

        frame_bgr, gray = self._prepare_frame_pair(frame)
        output = frame_bgr.copy()
        tile_size = int(self.params["clahe_tile_size"])
        clahe = cv2.createCLAHE(
            clipLimit=float(self.params["clahe_clip_limit"]),
            tileGridSize=(tile_size, tile_size),
        )
        kernel_size = int(self.params["gaussian_kernel"])
        blurred = cv2.GaussianBlur(clahe.apply(gray), (kernel_size, kernel_size), 0)
        height, width = output.shape[:2]
        channel_width = (
            float(analysis_context.channel_width_px)
            if analysis_context.channel_width_px is not None
            else 100.0
        )
        thresh = cv2.adaptiveThreshold(
            blurred,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            int(self.params["adaptive_block_size"]),
            float(self.params["adaptive_c"]),
        )
        stage_timings["preprocess_and_threshold_ms"] = (
            time.perf_counter() - stage_started
        ) * 1000.0

        support_started = time.perf_counter()
        strict_channel_mask = calibrator_view.get_mask_points(height, width)
        elastic_metadata = {
            "enabled": False,
            "reason": "profile_disabled",
            "trigger_count": 0,
            "extension_px": 0,
        }
        if (
            analysis_context.has_geometry
            and self.params.get("local_elastic_channel_enabled", False)
        ):
            thresh, elastic_metadata = apply_local_elastic_channel_support(
                thresh,
                getattr(analysis_context, "channel_polygon", None),
                getattr(analysis_context, "channel_width_px", None),
                self.params,
            )
        elif analysis_context.has_geometry and strict_channel_mask is not None:
            mask = np.zeros((height, width), dtype=np.uint8)
            cv2.fillPoly(mask, [strict_channel_mask], (255,))
            shrink = max(
                3,
                int(channel_width * float(self.params["channel_mask_shrink_ratio"])),
            )
            kx, ky = (1, shrink * 2) if self.is_horizontal else (shrink * 2, 1)
            strict_mask = cv2.erode(
                mask, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky))
            )
            thresh = cv2.bitwise_and(thresh, strict_mask)
        stage_timings["elastic_channel_support_ms"] = (
            time.perf_counter() - support_started
        ) * 1000.0

        segmentation_started = time.perf_counter()
        kernel = np.ones((3, 3), np.uint8)
        opening = cv2.morphologyEx(
            thresh,
            cv2.MORPH_OPEN,
            kernel,
            iterations=max(0, int(self.params["morph_open_iter"])),
        )
        sure_bg = cv2.dilate(
            opening,
            kernel,
            iterations=max(0, int(self.params["background_dilate_iter"])),
        )
        distance = cv2.distanceTransform(opening, cv2.DIST_L2, 5)
        _, sure_fg = cv2.threshold(
            distance,
            float(self.params["foreground_distance_ratio"]) * distance.max(),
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
        contours, _ = cv2.findContours(
            segmented, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        stage_timings["watershed_segmentation_ms"] = (
            time.perf_counter() - segmentation_started
        ) * 1000.0

        profile = self.recipe_filter_values
        candidate_started = time.perf_counter()
        is_horizontal = (
            bool(analysis_context.is_horizontal)
            if analysis_context.is_horizontal is not None
            else self.is_horizontal
        )
        for contour_source in contours:
            raw_area = cv2.contourArea(contour_source)
            if raw_area < float(self.params["raw_min_area"]):
                continue
            hull = cv2.convexHull(contour_source)
            hull_area = cv2.contourArea(hull)
            rect = cv2.minAreaRect(hull)
            rect_width, rect_height = rect[1]
            if hull_area <= 0 or rect_width == 0 or rect_height == 0:
                continue

            minor_axis = min(rect_width, rect_height)
            major_axis = max(rect_width, rect_height)
            aspect_ratio = major_axis / minor_axis
            solidity = raw_area / hull_area
            extent = hull_area / (rect_width * rect_height)
            box = cv2.boxPoints(rect)
            d1 = math.hypot(box[0][0] - box[1][0], box[0][1] - box[1][1])
            d2 = math.hypot(box[1][0] - box[2][0], box[1][1] - box[2][1])
            dx, dy = (
                (box[0][0] - box[1][0], box[0][1] - box[1][1])
                if d1 > d2
                else (box[1][0] - box[2][0], box[1][1] - box[2][1])
            )
            angle = math.degrees(math.atan2(abs(dy), abs(dx)))
            parallel_tolerance = float(profile.get("parallel_tolerance_deg", 10.0))
            is_parallel = (
                angle < parallel_tolerance
                if is_horizontal
                else angle > 90.0 - parallel_tolerance
            )

            moments = cv2.moments(hull)
            if moments["m00"] == 0:
                continue
            center_x = int(moments["m10"] / moments["m00"])
            center_y = int(moments["m01"] / moments["m00"])
            parallel_position = center_x if is_horizontal else center_y
            parallel_length = width if is_horizontal else height
            edge_ratio = float(profile.get("edge_zone_ratio", 0.15))
            in_edge_zone = bool(
                parallel_position < parallel_length * edge_ratio
                or parallel_position > parallel_length * (1.0 - edge_ratio)
            )
            facts = {
                "hull_area": hull_area,
                "solidity": solidity,
                "extent": extent,
                "minor_axis": minor_axis,
                "major_axis": major_axis,
                "aspect_ratio": aspect_ratio,
                "channel_width": channel_width,
                "calibrated": analysis_context.has_geometry,
                "is_parallel": is_parallel,
                "frame_parallel_length": parallel_length,
                "in_edge_zone": in_edge_zone,
            }
            if not accept_legacy_candidate(
                facts, profile, min_area_override=float(self.params["min_area"])
            ):
                continue

            center_in_channel = True
            if strict_channel_mask is not None:
                center_in_channel = (
                    cv2.pointPolygonTest(
                        strict_channel_mask,
                        (float(center_x), float(center_y)),
                        False,
                    )
                    >= 0
                )
            elif analysis_context.has_geometry:
                center_in_channel = False

            um_per_pixel = (
                float(analysis_context.um_per_pixel)
                if analysis_context.um_per_pixel is not None
                else 1.0
            )
            diameter_px = 2 * np.sqrt(hull_area / np.pi)
            self.last_detections.append(
                {
                    "center_x": float(center_x),
                    "center_y": float(center_y),
                    "diameter_px": float(diameter_px),
                    "diameter_um": float(diameter_px * um_per_pixel),
                    "bbox": tuple(int(value) for value in cv2.boundingRect(hull)),
                    "contour": np.int32(box).copy(),
                    "tag": legacy_flow_tag(aspect_ratio, profile),
                    "area": float(hull_area),
                    "aspect_ratio": float(aspect_ratio),
                    "confidence": None,
                    "meta": {
                        "source": f"cartridge_{self.plugin_name}",
                        "area_type": "convex_hull",
                        "channel_valid_hint": bool(center_in_channel),
                        "filter_profile_id": self.resolved_recipe_snapshot.get(
                            "filter_profile_id"
                        ),
                        "local_elastic_channel": dict(elastic_metadata),
                    },
                }
            )
        stage_timings["candidate_construction_ms"] = (
            time.perf_counter() - candidate_started
        ) * 1000.0
        stage_timings["elastic_trigger_count"] = int(
            elastic_metadata.get("trigger_count", 0)
        )
        self._last_detector_stage_timings_ms = stage_timings
        return output
