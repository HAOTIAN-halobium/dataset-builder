import math
import statistics
from dataclasses import replace
from typing import Any, Dict, List, Optional, Tuple

from vision_module.core.vision_result import DropletResult, VisionEvent


_REPRESENTATIVE_GEOMETRY_FIELDS = (
    "projected_area_px2",
    "projected_area_um2",
    "projected_equivalent_diameter_px",
    "projected_equivalent_diameter_um",
    "projected_major_axis_px",
    "projected_minor_axis_px",
    "projected_major_axis_um",
    "projected_minor_axis_um",
    "projected_orientation_deg",
    "projected_circularity",
    "geometry_source",
    "geometry_valid",
    "geometry_invalid_reason",
    "estimated_volume_um3",
    "volume_equivalent_diameter_estimate_um",
    "physical_estimator_cartridge_id",
    "physical_estimator_version",
    "estimate_validity",
    "estimate_reason",
)


class SharedCountingPipeline:
    """Shared post-recognition tracking and gate-counting policy."""

    def __init__(
        self,
        *,
        gate_line_ratio: float = 0.3,
        track_max_age: int = 5,
        max_history: int = 200,
        transverse_distance_weight: float = 10.0,
        direction_jitter_ratio: float = 0.3,
        direction_penalty: float = 5000.0,
        dynamic_radius_min_px: float = 50.0,
        association_policy: str = "greedy_nearest_v1",
        diameter_continuity_weight: float = 0.0,
        min_confirmed_upstream_frames: int = 1,
        upstream_margin_ratio: float = 0.0,
        representative_measurement_policy: str = "track_max_v1",
        representative_observation_limit: int = 64,
        measurement_diagnostics_enabled: bool = False,
    ):
        self.gate_line_ratio = float(gate_line_ratio)
        self.track_max_age = int(track_max_age)
        self.max_history = int(max_history)
        self.transverse_distance_weight = float(transverse_distance_weight)
        self.direction_jitter_ratio = float(direction_jitter_ratio)
        self.direction_penalty = float(direction_penalty)
        self.dynamic_radius_min_px = float(dynamic_radius_min_px)
        self.association_policy = str(association_policy or "greedy_nearest_v1")
        self.diameter_continuity_weight = max(
            0.0, float(diameter_continuity_weight)
        )
        self.min_confirmed_upstream_frames = max(
            1, int(min_confirmed_upstream_frames)
        )
        self.upstream_margin_ratio = max(0.0, float(upstream_margin_ratio))
        self.representative_measurement_policy = str(
            representative_measurement_policy or "track_max_v1"
        )
        self.representative_observation_limit = max(
            1, int(representative_observation_limit)
        )
        self.measurement_diagnostics_enabled = bool(
            measurement_diagnostics_enabled
        )
        self.reset()

    def reset(self) -> None:
        self.active_tracks: List[Dict[str, Any]] = []
        self.recent_measurements: List[Dict[str, Any]] = []
        self.total_count = 0
        self.next_track_id = 1
        self.global_vx_ema = 0.0
        self.global_vy_ema = 0.0
        self.total_tracks_created = 0
        self.total_tracks_expired = 0
        self.total_associations = 0
        self.total_direction_penalties = 0
        self.total_ineligible_crossings = 0
        self.total_ordered_association_frames = 0

    def process_frame(
        self,
        droplets: List[DropletResult],
        *,
        geometry,
        frame_id: Optional[int],
        timestamp: float,
    ) -> Tuple[List[VisionEvent], Dict[str, Any]]:
        if (
            geometry is None
            or not geometry.supports_counting()
        ):
            self.active_tracks = []
            return [], self.get_metrics_snapshot()

        tracking_candidates = [
            droplet
            for droplet in droplets
            if getattr(droplet, "channel_valid", None) is True
            and droplet.center_x is not None
            and droplet.center_y is not None
        ]

        if not tracking_candidates:
            self._age_unmatched_tracks()
            return [], self.get_metrics_snapshot()

        gate_pos = float(geometry.gate_position)
        channel_width_px = float(geometry.channel_width_px)
        flow_direction = str(geometry.flow_direction)
        is_horizontal = bool(geometry.is_horizontal)

        max_speed_px = max(channel_width_px * 2.5, 1.0)
        max_radius = max(channel_width_px * 2.0, 25.0)

        for track in self.active_tracks:
            frames_passed = track["age"] + 1
            safe_vx = max(-max_speed_px, min(max_speed_px, track.get("vx", 0.0)))
            safe_vy = max(-max_speed_px, min(max_speed_px, track.get("vy", 0.0)))
            track["pred_cx"] = track["cx"] + safe_vx * frames_passed
            track["pred_cy"] = track["cy"] + safe_vy * frames_passed

        assignment_by_track_id: Dict[int, DropletResult] = {}
        if self.association_policy == "axial_monotonic_dp_v1":
            assignment_by_track_id = self._associate_axial_monotonic(
                tracks=self.active_tracks,
                droplets=tracking_candidates,
                channel_width_px=channel_width_px,
                max_radius=max_radius,
                is_horizontal=is_horizontal,
                flow_direction=flow_direction,
            )
            self.total_ordered_association_frames += 1
        assigned_detection_ids = {
            id(droplet) for droplet in assignment_by_track_id.values()
        }
        unmatched = [
            droplet
            for droplet in tracking_candidates
            if id(droplet) not in assigned_detection_ids
        ]
        self.active_tracks.sort(key=lambda item: item["age"])
        new_active_tracks = []
        events: List[VisionEvent] = []

        for track in self.active_tracks:
            droplet = assignment_by_track_id.get(int(track["id"]))
            if self.association_policy != "axial_monotonic_dp_v1":
                best_drop_idx = -1
                min_dist = float("inf")
                dynamic_radius = self._dynamic_association_radius(
                    track, channel_width_px, max_radius
                )
                for index, candidate in enumerate(unmatched):
                    dist = self._score_candidate(
                        track=track,
                        droplet=candidate,
                        channel_width_px=channel_width_px,
                        is_horizontal=is_horizontal,
                        flow_direction=flow_direction,
                    )
                    if dist < min_dist and dist < dynamic_radius:
                        min_dist = dist
                        best_drop_idx = index
                if best_drop_idx != -1:
                    droplet = unmatched.pop(best_drop_idx)

            if droplet is None:
                track["age"] += 1
                if track["age"] <= self.track_max_age:
                    new_active_tracks.append(track)
                else:
                    self.total_tracks_expired += 1
                continue

            self.total_associations += 1
            old_cx, old_cy = track["cx"], track["cy"]
            new_cx, new_cy = self._center_xy(droplet)
            self._assign_track_identity(droplet, track["id"])
            track["observed_frames"] = int(track.get("observed_frames", 1)) + 1
            if self._is_upstream_with_margin(
                position_value=new_cx if is_horizontal else new_cy,
                gate_pos=gate_pos,
                flow_direction=flow_direction,
                channel_width_px=channel_width_px,
            ):
                track["confirmed_upstream_frames"] = int(
                    track.get("confirmed_upstream_frames", 0)
                ) + 1
            track["count_eligible"] = bool(
                int(track.get("confirmed_upstream_frames", 0))
                >= self.min_confirmed_upstream_frames
            )

            crossed_now = self._crossed_gate(
                old_value=old_cx if is_horizontal else old_cy,
                new_value=new_cx if is_horizontal else new_cy,
                gate_pos=gate_pos,
                flow_direction=flow_direction,
            )
            self._update_track_measurement(
                track,
                droplet,
                frame_id=frame_id,
                include_representative_observation=(
                    not crossed_now
                    or self.representative_measurement_policy != "pre_crossing_median_v1"
                ),
            )

            if (
                crossed_now
                and not bool(track.get("crossed", False))
                and bool(track.get("count_eligible", False))
            ):
                counted_droplet = self._make_counted_droplet(
                    droplet=droplet,
                    track=track,
                    timestamp=timestamp,
                )
                self.total_count += 1
                self._append_measurement(counted_droplet)
                track["crossed"] = True
                events.append(
                    VisionEvent(
                        event_type="new_droplet_detected",
                        timestamp=float(timestamp),
                        frame_id=frame_id,
                        droplet=counted_droplet,
                        severity="info",
                        message="New droplet crossed the shared counting gate.",
                        meta={
                            "source": "shared_counting_pipeline",
                            "track_id": track["id"],
                            "measurement_valid": bool(counted_droplet.measurement_valid),
                            "pixel_measurement_valid": True,
                            "channel_valid": True,
                        },
                    )
                )
            elif crossed_now and not bool(track.get("crossed", False)):
                track["crossed"] = True
                self.total_ineligible_crossings += 1

            frames_passed = track["age"] + 1
            inst_vx = max(
                -max_speed_px,
                min(max_speed_px, (new_cx - old_cx) / max(frames_passed, 1)),
            )
            inst_vy = max(
                -max_speed_px,
                min(max_speed_px, (new_cy - old_cy) / max(frames_passed, 1)),
            )
            alpha = 0.6
            track["vx"] = alpha * inst_vx + (1 - alpha) * track.get("vx", 0.0)
            track["vy"] = alpha * inst_vy + (1 - alpha) * track.get("vy", 0.0)
            self.global_vx_ema = 0.2 * inst_vx + 0.8 * self.global_vx_ema
            self.global_vy_ema = 0.2 * inst_vy + 0.8 * self.global_vy_ema
            track.update({"cx": new_cx, "cy": new_cy, "age": 0})
            new_active_tracks.append(track)

        for droplet in unmatched:
            new_track = self._make_new_track(
                droplet=droplet,
                gate_pos=gate_pos,
                channel_width_px=channel_width_px,
                flow_direction=flow_direction,
                is_horizontal=is_horizontal,
                frame_id=frame_id,
            )
            self._assign_track_identity(droplet, new_track["id"])
            self.total_tracks_created += 1
            new_active_tracks.append(new_track)

        self.active_tracks = new_active_tracks
        return events, self.get_metrics_snapshot()

    def get_metrics_snapshot(self) -> Dict[str, Any]:
        history_px = [
            float(item["diameter_px"])
            for item in self.recent_measurements
            if item.get("diameter_px") is not None
        ]
        history_um = [
            float(item["diameter_um"])
            for item in self.recent_measurements
            if item.get("diameter_um") is not None
        ]
        timestamps = [
            float(item["timestamp"])
            for item in self.recent_measurements
            if item.get("timestamp") is not None
        ]

        recent_hz = 0.0
        if len(timestamps) >= 2:
            dt_total = timestamps[-1] - timestamps[0]
            if dt_total > 0:
                recent_hz = (len(timestamps) - 1) / dt_total

        return {
            "total_count": int(self.total_count),
            "recent_mean_px": self._mean(history_px),
            "recent_std_px": self._std(history_px),
            "recent_mean_um": self._mean(history_um),
            "recent_std_um": self._std(history_um),
            "recent_hz": round(recent_hz, 2),
            "active_track_count": len(self.active_tracks),
            "tracks_created": int(self.total_tracks_created),
            "tracks_expired": int(self.total_tracks_expired),
            "association_count": int(self.total_associations),
            "direction_penalty_count": int(self.total_direction_penalties),
            "association_policy": self.association_policy,
            "ordered_association_frame_count": int(
                self.total_ordered_association_frames
            ),
            "ineligible_crossing_count": int(self.total_ineligible_crossings),
            "min_confirmed_upstream_frames": int(
                self.min_confirmed_upstream_frames
            ),
            "representative_measurement_policy": str(
                self.representative_measurement_policy
            ),
        }

    def _make_new_track(
        self,
        *,
        droplet: DropletResult,
        gate_pos: float,
        channel_width_px: float,
        flow_direction: str,
        is_horizontal: bool,
        frame_id: Optional[int],
    ) -> Dict[str, Any]:
        init_vx = self.global_vx_ema if is_horizontal else 0.0
        init_vy = self.global_vy_ema if not is_horizontal else 0.0
        # Channel width is geometry, not evidence of displacement per frame.
        # Keep observed (including slow/zero) motion; without observations the
        # zero-initialized EMA starts association at the detection itself.
        if self.association_policy == "axial_monotonic_dp_v1" and abs(init_vx) < 5.0 and abs(init_vy) < 5.0:
            # Preserve the existing ordered-association profile's bootstrap.
            init_vx = init_vy = 0.0

        center_x, center_y = self._center_xy(droplet)
        position_value = center_x if is_horizontal else center_y
        confirmed_upstream_frames = int(
            self._is_upstream_with_margin(
                position_value=position_value,
                gate_pos=gate_pos,
                flow_direction=flow_direction,
                channel_width_px=channel_width_px,
            )
        )
        track = {
            "id": self.next_track_id,
            "cx": center_x,
            "cy": center_y,
            "vx": float(init_vx),
            "vy": float(init_vy),
            "age": 0,
            "observed_frames": 1,
            "confirmed_upstream_frames": confirmed_upstream_frames,
            "count_eligible": bool(
                confirmed_upstream_frames >= self.min_confirmed_upstream_frames
            ),
            "crossed": self._is_past_gate(
                position_value=position_value,
                gate_pos=gate_pos,
                flow_direction=flow_direction,
            ),
        }
        self.next_track_id += 1
        self._update_track_measurement(track, droplet, frame_id=frame_id)
        return track

    def _update_track_measurement(
        self,
        track: Dict[str, Any],
        droplet: DropletResult,
        *,
        frame_id: Optional[int] = None,
        include_representative_observation: bool = True,
    ) -> None:
        association_diameter_px = self._association_diameter_px(droplet)
        if association_diameter_px is not None:
            track["last_diameter_px"] = association_diameter_px

        diameter_value = getattr(droplet, "projected_equivalent_diameter_px", None)
        if diameter_value is None:
            diameter_value = droplet.diameter_px
        diameter_px = float(diameter_value) if diameter_value is not None else None
        snapshot = self._measurement_snapshot(
            droplet,
            frame_id=frame_id,
            sequence_index=int(track.get("measurement_sequence", 0)),
        )
        track["measurement_sequence"] = int(track.get("measurement_sequence", 0)) + 1

        if self.representative_measurement_policy == "pre_crossing_median_v1":
            if include_representative_observation and diameter_px is not None:
                observations = track.setdefault("representative_observations", [])
                observations.append(snapshot)
                if len(observations) > self.representative_observation_limit:
                    del observations[:-self.representative_observation_limit]
            return

        current_max_px = track.get("max_diameter_px")
        if diameter_px is not None and (
            current_max_px is None or diameter_px > current_max_px
        ):
            track["max_diameter_px"] = diameter_px
            track["max_diameter_um"] = (
                float(droplet.diameter_um) if droplet.diameter_um is not None else None
            )
            track["tag"] = droplet.tag
            track["representative_geometry"] = {
                field_name: getattr(droplet, field_name, None)
                for field_name in _REPRESENTATIVE_GEOMETRY_FIELDS
            }
            track["representative_measurement_timestamp"] = droplet.timestamp
            track["representative_snapshot"] = snapshot

    def _make_counted_droplet(
        self,
        *,
        droplet: DropletResult,
        track: Dict[str, Any],
        timestamp: float,
    ) -> DropletResult:
        # The representative measurement can come from an earlier frame. Keep
        # its event payload separate from the current-frame display geometry.
        counted = replace(droplet)
        counted.timestamp = float(timestamp)
        representative = self._select_representative_snapshot(track, droplet)
        counted.diameter_px = representative.get("diameter_px", counted.diameter_px)
        counted.diameter_um = representative.get("diameter_um", counted.diameter_um)
        counted.tag = str(representative.get("tag", counted.tag))
        if representative.get("bbox") is not None:
            counted.bbox = tuple(representative["bbox"])
        representative_geometry = dict(representative.get("geometry") or {})
        for field_name, value in representative_geometry.items():
            setattr(counted, field_name, value)
        counted.measurement_valid = counted.diameter_um is not None
        counted.pixel_measurement_valid = counted.diameter_px is not None
        counted.channel_valid = True
        counted.coordinate_space = "pixel"
        counted.meta = dict(counted.meta or {})
        counted.meta.update(
            {
                "measurement_valid": bool(counted.measurement_valid),
                "pixel_measurement_valid": bool(counted.pixel_measurement_valid),
                "channel_valid": True,
                "coordinate_space": "pixel",
                "source": "shared_counting_pipeline",
                "track_id": track["id"],
                "representative_measurement_policy": str(
                    self.representative_measurement_policy
                ),
                "representative_measurement_timestamp": representative.get(
                    "timestamp"
                ),
                "representative_measurement_frame_id": representative.get(
                    "frame_id"
                ),
                "representative_source_context": representative.get("source_context"),
                "representative_algorithm": representative.get("actual_algorithm"),
                "representative_observation_count": len(
                    track.get("representative_observations") or []
                ),
            }
        )
        if self.measurement_diagnostics_enabled:
            counted.meta["representative_observation_history"] = [
                dict(item)
                for item in (track.get("representative_observations") or [])
            ]
        return counted

    def _select_representative_snapshot(
        self,
        track: Dict[str, Any],
        droplet: DropletResult,
    ) -> Dict[str, Any]:
        if self.representative_measurement_policy == "pre_crossing_median_v1":
            observations = list(track.get("representative_observations") or [])
            usable = [
                item
                for item in observations
                if item.get("diameter_px") is not None
            ]
            if usable:
                target = statistics.median(
                    float(item["diameter_px"]) for item in usable
                )
                return min(
                    usable,
                    key=lambda item: (
                        abs(float(item["diameter_px"]) - target),
                        -int(item.get("sequence_index", 0)),
                    ),
                )
        snapshot = track.get("representative_snapshot")
        if isinstance(snapshot, dict):
            return dict(snapshot)
        return self._measurement_snapshot(
            droplet,
            frame_id=None,
            sequence_index=int(track.get("measurement_sequence", 0)),
        )

    @staticmethod
    def _measurement_snapshot(
        droplet: DropletResult,
        *,
        frame_id: Optional[int],
        sequence_index: int,
    ) -> Dict[str, Any]:
        diameter_px = getattr(droplet, "projected_equivalent_diameter_px", None)
        if diameter_px is None:
            diameter_px = droplet.diameter_px
        diameter_um = getattr(droplet, "projected_equivalent_diameter_um", None)
        if diameter_um is None:
            diameter_um = droplet.diameter_um
        return {
            "diameter_px": diameter_px,
            "diameter_um": diameter_um,
            "tag": droplet.tag,
            "bbox": tuple(droplet.bbox) if droplet.bbox is not None else None,
            "timestamp": droplet.timestamp,
            "frame_id": frame_id,
            "sequence_index": int(sequence_index),
            "source_context": (droplet.meta or {}).get("source_context"),
            "actual_algorithm": (droplet.meta or {}).get("actual_algorithm"),
            "geometry": {
                field_name: getattr(droplet, field_name, None)
                for field_name in _REPRESENTATIVE_GEOMETRY_FIELDS
            },
        }

    def _append_measurement(self, droplet: DropletResult) -> None:
        self.recent_measurements.append(
            {
                "diameter_px": droplet.diameter_px,
                "diameter_um": droplet.diameter_um,
                "timestamp": droplet.timestamp,
                "tag": droplet.tag,
            }
        )
        if len(self.recent_measurements) > self.max_history:
            del self.recent_measurements[:-self.max_history]

    def _assign_track_identity(self, droplet: DropletResult, track_id: int) -> None:
        droplet.id = int(track_id)
        droplet.meta = dict(droplet.meta or {})
        droplet.meta["track_id"] = int(track_id)

    def _age_unmatched_tracks(self) -> None:
        new_active_tracks = []
        for track in self.active_tracks:
            track["age"] += 1
            if track["age"] <= self.track_max_age:
                new_active_tracks.append(track)
            else:
                self.total_tracks_expired += 1
        self.active_tracks = new_active_tracks

    def _score_candidate(
        self,
        *,
        track: Dict[str, Any],
        droplet: DropletResult,
        channel_width_px: float,
        is_horizontal: bool,
        flow_direction: str,
    ) -> float:
        center_x, center_y = self._center_xy(droplet)
        dx = center_x - track["pred_cx"]
        dy = center_y - track["pred_cy"]
        if is_horizontal:
            dist = math.hypot(dx, dy * self.transverse_distance_weight)
        else:
            dist = math.hypot(dx * self.transverse_distance_weight, dy)

        jitter_tol = max(15.0, channel_width_px * self.direction_jitter_ratio)
        penalized = False
        if is_horizontal:
            if flow_direction == "L2R" and center_x < track["cx"] - jitter_tol:
                dist += self.direction_penalty
                penalized = True
            if flow_direction == "R2L" and center_x > track["cx"] + jitter_tol:
                dist += self.direction_penalty
                penalized = True
        else:
            if flow_direction == "T2B" and center_y < track["cy"] - jitter_tol:
                dist += self.direction_penalty
                penalized = True
            if flow_direction == "B2T" and center_y > track["cy"] + jitter_tol:
                dist += self.direction_penalty
                penalized = True
        if penalized:
            self.total_direction_penalties += 1
        previous_diameter = track.get("last_diameter_px")
        current_diameter = self._droplet_diameter_px(droplet)
        if (
            self.diameter_continuity_weight > 0.0
            and previous_diameter is not None
            and current_diameter is not None
            and float(previous_diameter) > 0.0
            and float(current_diameter) > 0.0
        ):
            log_ratio = abs(math.log(float(current_diameter) / float(previous_diameter)))
            dist += (
                log_ratio
                * channel_width_px
                * self.diameter_continuity_weight
            )
        return dist

    def _associate_axial_monotonic(
        self,
        *,
        tracks: List[Dict[str, Any]],
        droplets: List[DropletResult],
        channel_width_px: float,
        max_radius: float,
        is_horizontal: bool,
        flow_direction: str,
    ) -> Dict[int, DropletResult]:
        """Maximum-cardinality, minimum-cost monotonic sequence matching."""

        ordered_tracks = sorted(
            tracks,
            key=lambda track: self._signed_axis_value(
                track["pred_cx"] if is_horizontal else track["pred_cy"],
                flow_direction,
            ),
        )
        ordered_droplets = sorted(
            droplets,
            key=lambda droplet: self._signed_axis_value(
                self._center_xy(droplet)[0 if is_horizontal else 1],
                flow_direction,
            ),
        )
        track_count = len(ordered_tracks)
        droplet_count = len(ordered_droplets)
        scores: List[List[float | None]] = [
            [None for _ in range(droplet_count)] for _ in range(track_count)
        ]
        for track_index, track in enumerate(ordered_tracks):
            radius = self._dynamic_association_radius(
                track, channel_width_px, max_radius
            )
            for droplet_index, droplet in enumerate(ordered_droplets):
                score = self._score_candidate(
                    track=track,
                    droplet=droplet,
                    channel_width_px=channel_width_px,
                    is_horizontal=is_horizontal,
                    flow_direction=flow_direction,
                )
                if score < radius:
                    scores[track_index][droplet_index] = score

        best = [[(0, 0.0) for _ in range(droplet_count + 1)] for _ in range(track_count + 1)]
        back: List[List[str | None]] = [
            [None for _ in range(droplet_count + 1)]
            for _ in range(track_count + 1)
        ]
        for index in range(1, track_count + 1):
            back[index][0] = "skip_track"
        for index in range(1, droplet_count + 1):
            back[0][index] = "skip_detection"

        def better(left, right):
            return left[0] > right[0] or (
                left[0] == right[0] and left[1] < right[1]
            )

        for track_index in range(1, track_count + 1):
            for droplet_index in range(1, droplet_count + 1):
                choice = best[track_index - 1][droplet_index]
                action = "skip_track"
                skip_detection = best[track_index][droplet_index - 1]
                if better(skip_detection, choice):
                    choice = skip_detection
                    action = "skip_detection"
                score = scores[track_index - 1][droplet_index - 1]
                if score is not None:
                    previous = best[track_index - 1][droplet_index - 1]
                    matched = (previous[0] + 1, previous[1] + float(score))
                    if better(matched, choice):
                        choice = matched
                        action = "match"
                best[track_index][droplet_index] = choice
                back[track_index][droplet_index] = action

        assignments: Dict[int, DropletResult] = {}
        track_index, droplet_index = track_count, droplet_count
        while track_index > 0 or droplet_index > 0:
            action = back[track_index][droplet_index]
            if action == "match":
                track = ordered_tracks[track_index - 1]
                assignments[int(track["id"])] = ordered_droplets[droplet_index - 1]
                track_index -= 1
                droplet_index -= 1
            elif action == "skip_track":
                track_index -= 1
            else:
                droplet_index -= 1
        return assignments

    def _dynamic_association_radius(
        self, track: Dict[str, Any], channel_width_px: float, max_radius: float
    ) -> float:
        speed = math.hypot(track.get("vx", 0.0), track.get("vy", 0.0))
        return min(
            max(
                max(channel_width_px * 1.5, speed * 2.5),
                self.dynamic_radius_min_px,
            ),
            max_radius * 1.5,
        )

    @staticmethod
    def _signed_axis_value(value: float, flow_direction: str) -> float:
        return float(value) if flow_direction in {"L2R", "T2B"} else -float(value)

    def _is_upstream_with_margin(
        self,
        *,
        position_value: float,
        gate_pos: float,
        flow_direction: str,
        channel_width_px: float,
    ) -> bool:
        margin = channel_width_px * self.upstream_margin_ratio
        signed_position = self._signed_axis_value(position_value, flow_direction)
        signed_gate = self._signed_axis_value(gate_pos, flow_direction)
        return signed_position <= signed_gate - margin

    @staticmethod
    def _droplet_diameter_px(droplet: DropletResult) -> Optional[float]:
        return SharedCountingPipeline._association_diameter_px(droplet)

    @staticmethod
    def _association_diameter_px(droplet: DropletResult) -> Optional[float]:
        meta = dict(getattr(droplet, "meta", None) or {})
        value = meta.get("association_diameter_px")
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
        value = getattr(droplet, "projected_equivalent_diameter_px", None)
        if value is None:
            value = droplet.diameter_px
        return float(value) if value is not None else None

    @staticmethod
    def _center_xy(droplet: DropletResult) -> Tuple[float, float]:
        """Return the center after enforcing the tracking-candidate invariant."""
        if droplet.center_x is None or droplet.center_y is None:
            raise ValueError("tracking candidate is missing its center")
        return float(droplet.center_x), float(droplet.center_y)

    def _is_past_gate(self, *, position_value: float, gate_pos: float, flow_direction: str) -> bool:
        if flow_direction in {"L2R", "T2B"}:
            return position_value > gate_pos
        return position_value < gate_pos

    def _crossed_gate(
        self,
        *,
        old_value: float,
        new_value: float,
        gate_pos: float,
        flow_direction: str,
    ) -> bool:
        if flow_direction in {"L2R", "T2B"}:
            return old_value <= gate_pos < new_value
        return old_value >= gate_pos > new_value

    def _mean(self, values: List[float]) -> Optional[float]:
        if not values:
            return None
        return round(sum(values) / len(values), 4)

    def _std(self, values: List[float]) -> Optional[float]:
        if not values:
            return None
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / len(values)
        return round(math.sqrt(variance), 4)
