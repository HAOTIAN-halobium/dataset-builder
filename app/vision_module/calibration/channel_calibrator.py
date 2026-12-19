import cv2
import numpy as np
import math
import threading

from vision_module.core.vision_result import OverlayPrimitive
from vision_module.geometry.generation_direction import (
    derive_flow_direction,
    is_horizontal_generation,
    normalize_generation_direction,
)


def _locked_calibration_state(method):
    """Keep one geometry/render call on a coherent calibration snapshot."""

    def wrapped(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)

    return wrapped


class ChannelCalibrator:
    """
    Standalone microfluidic vision calibration module (V3.1, enhanced temporal aggregation).
    Uses Temporal Static Edges to filter dynamic interference directly from videos of moving
    droplets and extract stationary microfluidic channel walls for high-precision calibration.
    """
    def __init__(self, real_width_um=100.0, junction_pos='R', measurement_mode='physical'):
        self._state_lock = threading.RLock()
        if measurement_mode not in {'physical', 'pixel'}:
            raise ValueError('Unknown measurement mode')
        self.measurement_mode = measurement_mode
        self._geometry_confirmed = False
        self.real_width_um = float(real_width_um) if measurement_mode == 'physical' else None
        self.junction_pos = normalize_generation_direction(junction_pos)
        self.is_horizontal = is_horizontal_generation(self.junction_pos)
        self.flow_direction = derive_flow_direction(self.junction_pos)
        
        self.is_calibrated = False
        self.um_per_pixel = 1.0 if measurement_mode == 'physical' else None
        self.final_px_dist = 100.0
        self.calib_slope = 0.0          
        self.calib_wall_center = 0.0    
        self.calib_slice_pos = 0        
        self.calib_theta = 0.0          

    @property
    def geometry_ready(self):
        return bool(self.is_calibrated or self._geometry_confirmed)

    def reset(self):
        """Clear the calibration state."""
        with self._state_lock:
            self.is_calibrated = False
            self._geometry_confirmed = False

    def export_state(self):
        """Return one coherent calibration state for workers and persistence."""
        with self._state_lock:
            return {
                "real_width_um": float(self.real_width_um) if self.real_width_um is not None else None,
                "measurement_mode": self.measurement_mode,
                "geometry_ready": self.geometry_ready,
                "junction_pos": str(self.junction_pos),
                "is_horizontal": bool(self.is_horizontal),
                "flow_direction": str(self.flow_direction),
                "is_calibrated": bool(self.is_calibrated),
                "um_per_pixel": float(self.um_per_pixel) if self.um_per_pixel is not None else None,
                "final_px_dist": float(self.final_px_dist),
                "calib_slope": float(self.calib_slope),
                "calib_wall_center": float(self.calib_wall_center),
                "calib_slice_pos": float(self.calib_slice_pos),
                "calib_theta": float(self.calib_theta),
            }

    def apply_state(self, state):
        """Replace all calibration fields under one lock after validation."""
        required = set(self.export_state()) - {'measurement_mode', 'geometry_ready'}
        missing = required.difference(state)
        if missing:
            raise ValueError(f"Calibration state missing fields: {sorted(missing)}")
        with self._state_lock:
            self.measurement_mode = state.get("measurement_mode", "physical")
            self._geometry_confirmed = bool(state.get("geometry_ready", state["is_calibrated"]))
            self.real_width_um = float(state["real_width_um"]) if state["real_width_um"] is not None else None
            self.junction_pos = normalize_generation_direction(state["junction_pos"])
            self.is_horizontal = bool(state["is_horizontal"])
            self.flow_direction = str(state["flow_direction"])
            self.um_per_pixel = float(state["um_per_pixel"]) if state["um_per_pixel"] is not None else None
            self.final_px_dist = float(state["final_px_dist"])
            self.calib_slope = float(state["calib_slope"])
            self.calib_wall_center = float(state["calib_wall_center"])
            self.calib_slice_pos = float(state["calib_slice_pos"])
            self.calib_theta = float(state["calib_theta"])
            self.is_calibrated = bool(state["is_calibrated"])

    def auto_calibrate(self, frames_list):
        """
        Fully automatic calibration using temporal aggregation.
        :param frames_list: Video frames acquired at different times, usually containing moving
        droplets.
        """
        self.is_calibrated = False
        self._geometry_confirmed = False
        if not frames_list or len(frames_list) < 5: 
            print("[Calibrator] 提供用于标定的帧数过少。")
            return

        h, w = frames_list[0].shape[:2]

        # ==================================================
        # Core algorithm 1: Temporal Static Edges
        # ==================================================
        edge_accum = np.zeros((h, w), dtype=np.float32)
        
        for frame in frames_list:
            if len(frame.shape) == 3:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            else:
                gray = frame
                
            # Basic denoising and contrast enhancement
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            blurred = cv2.GaussianBlur(clahe.apply(gray), (5, 5), 0)
            
            # Use permissive Canny settings to extract all edges, including channel walls and dark droplet boundaries.
            edges = cv2.Canny(blurred, 30, 100)
            edge_accum += edges
            
        # Compute the mean.
        edge_accum = edge_accum / len(frames_list)
        
        # Filter dynamic interference: treat edges fixed at the same position in more than 80% of frames as channel walls (255 * 0.8 ≈ 204).
        _, static_edges = cv2.threshold(edge_accum.astype(np.uint8), 200, 255, cv2.THRESH_BINARY)

        # ==================================================
        # Core algorithm 2: Geometric feature extraction and peak-based slices
        # ==================================================
        slice_w = 0.05 
        
        # Use the droplet generation direction to place the sampling slice in a stable, straight region away from the generation source.
        if self.junction_pos == 'R':
            p1_start, p2_start = int(w * 0.15), int(w * 0.40)
        elif self.junction_pos == 'L':
            p1_start, p2_start = int(w * 0.60), int(w * 0.85)
        elif self.junction_pos == 'B':
            p1_start, p2_start = int(h * 0.15), int(h * 0.40)
        elif self.junction_pos == 'T':
            p1_start, p2_start = int(h * 0.60), int(h * 0.85)
        else:
            print(f"[Calibrator] 不支持的液滴生成方向: {self.junction_pos!r}")
            return
            
        p1_end = int(p1_start + (w if self.is_horizontal else h) * slice_w)
        p2_end = int(p2_start + (w if self.is_horizontal else h) * slice_w)

        try:
            if self.is_horizontal:
                margin, mask_range = int(h * 0.10), int(h * 0.08)
                
                # Project the static edges in the slice region and locate maxima for the upper and lower channel walls.
                prof1 = cv2.GaussianBlur(np.sum(static_edges[:, p1_start:p1_end], axis=1).astype(float).reshape(-1, 1), (5, 1), 0).flatten()
                prof1[:margin] = 0; prof1[-margin:] = 0
                if np.max(prof1) < 50: return # Insufficient edge strength detected
                peak1_a = int(np.argmax(prof1))
                
                prof1_temp = prof1.copy()
                prof1_temp[max(0, peak1_a - mask_range) : min(h, peak1_a + mask_range)] = 0
                if np.max(prof1_temp) < 50: return
                peak2_a = int(np.argmax(prof1_temp))
                
                top_a, bot_a = min(peak1_a, peak2_a), max(peak1_a, peak2_a)
                pos_a = (p1_start + p1_end) / 2.0
                
                prof2 = cv2.GaussianBlur(np.sum(static_edges[:, p2_start:p2_end], axis=1).astype(float).reshape(-1, 1), (5, 1), 0).flatten()
                prof2[:margin] = 0; prof2[-margin:] = 0
                if np.max(prof2) < 50: return
                peak1_b = int(np.argmax(prof2))
                
                prof2_temp = prof2.copy()
                prof2_temp[max(0, peak1_b - mask_range) : min(h, peak1_b + mask_range)] = 0
                if np.max(prof2_temp) < 50: return
                peak2_b = int(np.argmax(prof2_temp))
                
                top_b, bot_b = min(peak1_b, peak2_b), max(peak1_b, peak2_b)
                pos_b = (p2_start + p2_end) / 2.0
                
            else: # Vertical-channel logic
                margin, mask_range = int(w * 0.10), int(w * 0.08)
                prof1 = cv2.GaussianBlur(np.sum(static_edges[p1_start:p1_end, :], axis=0).astype(float).reshape(-1, 1), (5, 1), 0).flatten()
                prof1[:margin] = 0; prof1[-margin:] = 0
                if np.max(prof1) < 50: return
                peak1_a = int(np.argmax(prof1))
                
                prof1_temp = prof1.copy()
                prof1_temp[max(0, peak1_a - mask_range) : min(w, peak1_a + mask_range)] = 0
                if np.max(prof1_temp) < 50: return
                peak2_a = int(np.argmax(prof1_temp))
                
                top_a, bot_a = min(peak1_a, peak2_a), max(peak1_a, peak2_a) 
                pos_a = (p1_start + p1_end) / 2.0 
                
                prof2 = cv2.GaussianBlur(np.sum(static_edges[p2_start:p2_end, :], axis=0).astype(float).reshape(-1, 1), (5, 1), 0).flatten()
                prof2[:margin] = 0; prof2[-margin:] = 0
                if np.max(prof2) < 50: return
                peak1_b = int(np.argmax(prof2))
                
                prof2_temp = prof2.copy()
                prof2_temp[max(0, peak1_b - mask_range) : min(w, peak1_b + mask_range)] = 0
                if np.max(prof2_temp) < 50: return
                peak2_b = int(np.argmax(prof2_temp))
                
                top_b, bot_b = min(peak1_b, peak2_b), max(peak1_b, peak2_b)
                pos_b = (p2_start + p2_end) / 2.0

            # ==================================================
            # Core algorithm 3: Result validation and storage
            # ==================================================
            slope1 = (top_b - top_a) / (pos_b - pos_a)
            slope2 = (bot_b - bot_a) / (pos_b - pos_a)

            # Check 1: upper/lower or left/right channel walls must be approximately parallel.
            if abs(slope1 - slope2) > 0.15: return 
            
            avg_slope = (slope1 + slope2) / 2.0
            angle_rad = math.atan(avg_slope)
            px_distance = (bot_a - top_a) * math.cos(angle_rad)
            
            # Check 2: the detected channel width must be plausible.
            if px_distance < (h if self.is_horizontal else w) * 0.05: return 
            
            # Update the state machine.
            self.calib_slice_pos = pos_a 
            self.final_px_dist = px_distance
            self.calib_slope = avg_slope
            self.calib_wall_center = (top_a + bot_a) / 2.0
            self.calib_theta = angle_rad
            self.um_per_pixel = (self.real_width_um / self.final_px_dist
                                 if self.measurement_mode == "physical" else None)
            self._geometry_confirmed = True
            self.is_calibrated = self.measurement_mode == "physical"

        except Exception as e:
            print(f"[Calibrator] 标定计算异常: {e}")
            self.is_calibrated = False
            self._geometry_confirmed = False

    @_locked_calibration_state
    def get_wall_lines(self, h, w):
        """Return calibrated channel wall lines without drawing them."""
        if not self.geometry_ready:
            return []

        if self.is_horizontal:
            avg_top_y = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_bot_y = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))

            return [
                (
                    (0, int(avg_top_y + self.calib_slope * (0 - self.calib_slice_pos))),
                    (w, int(avg_top_y + self.calib_slope * (w - self.calib_slice_pos))),
                ),
                (
                    (0, int(avg_bot_y + self.calib_slope * (0 - self.calib_slice_pos))),
                    (w, int(avg_bot_y + self.calib_slope * (w - self.calib_slice_pos))),
                ),
            ]

        avg_left_x = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
        avg_right_x = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))

        return [
            (
                (int(avg_left_x + self.calib_slope * (0 - self.calib_slice_pos)), 0),
                (int(avg_left_x + self.calib_slope * (h - self.calib_slice_pos)), h),
            ),
            (
                (int(avg_right_x + self.calib_slope * (0 - self.calib_slice_pos)), 0),
                (int(avg_right_x + self.calib_slope * (h - self.calib_slice_pos)), h),
            ),
        ]

    @_locked_calibration_state
    def get_width_measurement_line(self, h, w):
        """Return the legacy red channel-width measurement line without drawing it."""
        if not self.geometry_ready:
            return None

        if self.is_horizontal:
            avg_top_y = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            xp1 = int(w * 0.4) if self.flow_direction == 'L2R' else int(w * 0.2)
            yp1 = int(avg_top_y + self.calib_slope * (xp1 - self.calib_slice_pos))
            xp2 = int(xp1 - self.final_px_dist * math.sin(self.calib_theta))
            yp2 = int(yp1 + self.final_px_dist * math.cos(self.calib_theta))
            return ((xp1, yp1), (xp2, yp2))

        avg_left_x = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
        yp1 = int(h * 0.4) if self.flow_direction == 'T2B' else int(h * 0.2)
        xp1 = int(avg_left_x + self.calib_slope * (yp1 - self.calib_slice_pos))
        xp2 = int(xp1 + self.final_px_dist * math.cos(self.calib_theta))
        yp2 = int(yp1 - self.final_px_dist * math.sin(self.calib_theta))
        return ((xp1, yp1), (xp2, yp2))

    @_locked_calibration_state
    def get_calibration_geometry(self, h, w):
        """Export calibration state and frame-dependent geometry without drawing."""
        state = self.export_state()
        channel_points = self.get_channel_points(h, w)
        channel_polygon = (
            [tuple(int(value) for value in point) for point in channel_points.tolist()]
            if channel_points is not None
            else None
        )
        mask_points = self.get_mask_points(h, w)
        mask_polygon = (
            [tuple(int(value) for value in point) for point in mask_points.tolist()]
            if mask_points is not None
            else None
        )

        return {
            "is_calibrated": bool(state["is_calibrated"]),
            "geometry_ready": bool(state["geometry_ready"]),
            "measurement_mode": state["measurement_mode"],
            "real_width_um": state["real_width_um"],
            "junction_pos": state["junction_pos"],
            "flow_direction": state["flow_direction"],
            "is_horizontal": bool(state["is_horizontal"]),
            "channel_width_px": float(state["final_px_dist"]) if state["geometry_ready"] else None,
            "um_per_pixel": float(state["um_per_pixel"]) if state["is_calibrated"] else None,
            "channel_polygon": channel_polygon,
            "mask_polygon": mask_polygon,
            "wall_lines": self.get_wall_lines(h, w),
            "width_measurement_line": self.get_width_measurement_line(h, w),
            "scale_bar": self.get_scale_bar_geometry(h, w),
            "calibration_slice_pos": float(state["calib_slice_pos"]) if state["geometry_ready"] else None,
            "wall_center": float(state["calib_wall_center"]) if state["geometry_ready"] else None,
            "slope": float(state["calib_slope"]) if state["geometry_ready"] else None,
            "theta_rad": float(state["calib_theta"]) if state["geometry_ready"] else None,
        }

    @_locked_calibration_state
    def get_scale_bar_geometry(self, h, w):
        if not self.is_calibrated:
            return None

        bar_len = int(self.final_px_dist)
        start_pt = (20, h - 30)
        end_pt = (20 + bar_len, h - 30)
        text = f"{self.real_width_um} um" if self.is_calibrated else f"{self.final_px_dist:.1f} px"
        text_x = max(20, start_pt[0] + (bar_len // 2) - 40)
        return {
            "line_start": start_pt,
            "line_end": end_pt,
            "left_tick": ((start_pt[0], start_pt[1] - 5), (start_pt[0], start_pt[1] + 5)),
            "right_tick": ((end_pt[0], end_pt[1] - 5), (end_pt[0], end_pt[1] + 5)),
            "text": text,
            "text_position": (text_x, h - 40),
            "real_width_um": self.real_width_um,
        }

    @_locked_calibration_state
    def get_overlay_primitives(self, h, w):
        """Export calibration overlays for a future UI renderer."""
        geometry = self.get_calibration_geometry(h, w)
        if not geometry["geometry_ready"]:
            return []

        overlays = [
            OverlayPrimitive(
                primitive_type="line",
                points=list(line),
                color=(0, 255, 0),
                thickness=1,
                label="channel_wall",
                meta={"source": "channel_calibrator"},
            )
            for line in geometry["wall_lines"]
        ]

        width_line = geometry["width_measurement_line"]
        if width_line is not None:
            overlays.append(
                OverlayPrimitive(
                    primitive_type="line",
                    points=list(width_line),
                    color=(0, 0, 255),
                    thickness=2,
                    label="channel_width",
                    meta={
                        "source": "channel_calibrator",
                        "real_width_um": self.real_width_um,
                    },
                )
            )

        if geometry["mask_polygon"] is not None:
            overlays.append(
                OverlayPrimitive(
                    primitive_type="polygon",
                    points=geometry["mask_polygon"],
                    color=(0, 255, 0),
                    thickness=1,
                    label="channel_mask",
                    meta={
                        "source": "channel_calibrator",
                        "fill": False,
                        "official_display_visible": False,
                    },
                )
            )

        scale_bar = geometry.get("scale_bar")
        if scale_bar is not None:
            overlays.append(
                OverlayPrimitive(
                    primitive_type="line",
                    points=[scale_bar["line_start"], scale_bar["line_end"]],
                    color=(0, 0, 255),
                    thickness=3,
                    label="scale_bar",
                    meta={"source": "channel_calibrator"},
                )
            )
            overlays.append(
                OverlayPrimitive(
                    primitive_type="line",
                    points=list(scale_bar["left_tick"]),
                    color=(0, 0, 255),
                    thickness=2,
                    label="scale_bar_tick",
                    meta={"source": "channel_calibrator"},
                )
            )
            overlays.append(
                OverlayPrimitive(
                    primitive_type="line",
                    points=list(scale_bar["right_tick"]),
                    color=(0, 0, 255),
                    thickness=2,
                    label="scale_bar_tick",
                    meta={"source": "channel_calibrator"},
                )
            )
            overlays.append(
                OverlayPrimitive(
                    primitive_type="text",
                    points=[scale_bar["text_position"]],
                    text=scale_bar["text"],
                    color=(0, 0, 255),
                    thickness=2,
                    label="scale_bar_text",
                    meta={"source": "channel_calibrator"},
                )
            )

        return overlays

    @_locked_calibration_state
    def draw_calibration_ui(self, frame):
        # ... (Unchanged from the original implementation.) ...
        if not self.geometry_ready: return frame
        h, w = frame.shape[:2]
        
        if self.is_horizontal:
            # Horizontal channel: the tracking line is horizontal.
            avg_top_y = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_bot_y = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
            
            y_top_start = int(avg_top_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_top_end = int(avg_top_y + self.calib_slope * (w - self.calib_slice_pos))
            y_bot_start = int(avg_bot_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_bot_end = int(avg_bot_y + self.calib_slope * (w - self.calib_slice_pos))
            
            cv2.line(frame, (0, y_top_start), (w, y_top_end), (0, 255, 0), 1, cv2.LINE_AA)
            cv2.line(frame, (0, y_bot_start), (w, y_bot_end), (0, 255, 0), 1, cv2.LINE_AA)
            
            # The red line connects the upper and lower channel walls.
            xp1 = int(w * 0.4) if self.flow_direction == 'L2R' else int(w * 0.2)
            yp1 = int(avg_top_y + self.calib_slope * (xp1 - self.calib_slice_pos))
            xp2 = int(xp1 - self.final_px_dist * math.sin(self.calib_theta))
            yp2 = int(yp1 + self.final_px_dist * math.cos(self.calib_theta))
            cv2.line(frame, (xp1, yp1), (xp2, yp2), (0, 0, 255), 2, cv2.LINE_AA)
            
        else:
            # Vertical channel: the tracking line is vertical.
            avg_left_x = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_right_x = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
            
            x_left_start = int(avg_left_x + self.calib_slope * (0 - self.calib_slice_pos))
            x_left_end = int(avg_left_x + self.calib_slope * (h - self.calib_slice_pos))
            x_right_start = int(avg_right_x + self.calib_slope * (0 - self.calib_slice_pos))
            x_right_end = int(avg_right_x + self.calib_slope * (h - self.calib_slice_pos))
            
            cv2.line(frame, (x_left_start, 0), (x_left_end, h), (0, 255, 0), 1, cv2.LINE_AA)
            cv2.line(frame, (x_right_start, 0), (x_right_end, h), (0, 255, 0), 1, cv2.LINE_AA)
            
            # The red line connects the left and right channel walls.
            yp1 = int(h * 0.4) if self.flow_direction == 'T2B' else int(h * 0.2)
            xp1 = int(avg_left_x + self.calib_slope * (yp1 - self.calib_slice_pos))
            xp2 = int(xp1 + self.final_px_dist * math.cos(self.calib_theta))
            yp2 = int(yp1 - self.final_px_dist * math.sin(self.calib_theta))
            cv2.line(frame, (xp1, yp1), (xp2, yp2), (0, 0, 255), 2, cv2.LINE_AA)

        # Scale bar at the lower left
        bar_len = int(self.final_px_dist)
        start_pt = (20, h - 30)
        end_pt = (20 + bar_len, h - 30)
        for line_start, line_end in (
            (start_pt, end_pt),
            ((start_pt[0], start_pt[1]-5), (start_pt[0], start_pt[1]+5)),
            ((end_pt[0], end_pt[1]-5), (end_pt[0], end_pt[1]+5)),
        ):
            cv2.line(frame, line_start, line_end, (32, 32, 32), 3, cv2.LINE_AA)
            cv2.line(frame, line_start, line_end, (235, 235, 235), 1, cv2.LINE_AA)
        
        text = f"{self.real_width_um} um" if self.is_calibrated else f"{self.final_px_dist:.1f} px"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 0.55
        thickness = 1
        (text_width, _), _ = cv2.getTextSize(text, font, font_scale, thickness)
        text_x = max(20, start_pt[0] + (bar_len - text_width) // 2)
        cv2.putText(frame, text, (text_x, h - 40), font, font_scale, (32, 32, 32), 2, cv2.LINE_AA)
        cv2.putText(frame, text, (text_x, h - 40), font, font_scale, (0, 0, 255), thickness, cv2.LINE_AA)

        return frame

    @_locked_calibration_state
    def get_channel_points(self, h, w):
        """Return the actual wall-to-wall polygon from this run's calibration."""
        if not self.geometry_ready:
            return None

        if self.is_horizontal:
            avg_top_y = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_bot_y = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
            y_top_start = int(avg_top_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_top_end = int(avg_top_y + self.calib_slope * (w - self.calib_slice_pos))
            y_bot_start = int(avg_bot_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_bot_end = int(avg_bot_y + self.calib_slope * (w - self.calib_slice_pos))
            return np.array(
                [[0, y_top_start], [w, y_top_end], [w, y_bot_end], [0, y_bot_start]],
                np.int32,
            )

        avg_left_x = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
        avg_right_x = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
        x_left_start = int(avg_left_x + self.calib_slope * (0 - self.calib_slice_pos))
        x_left_end = int(avg_left_x + self.calib_slope * (h - self.calib_slice_pos))
        x_right_start = int(avg_right_x + self.calib_slope * (0 - self.calib_slice_pos))
        x_right_end = int(avg_right_x + self.calib_slope * (h - self.calib_slice_pos))
        return np.array(
            [[x_left_start, 0], [x_left_end, h], [x_right_end, h], [x_right_start, 0]],
            np.int32,
        )

    @_locked_calibration_state
    def get_mask_points(self, h, w):
        # Compatibility support polygon used by cartridges that have not opted

        if not self.geometry_ready:
            return None
        margin = int(self.final_px_dist * 0.1)
        
        if self.is_horizontal:
            avg_top_y = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_bot_y = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
            y_top_start = int(avg_top_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_top_end = int(avg_top_y + self.calib_slope * (w - self.calib_slice_pos))
            y_bot_start = int(avg_bot_y + self.calib_slope * (0 - self.calib_slice_pos))
            y_bot_end = int(avg_bot_y + self.calib_slope * (w - self.calib_slice_pos))
            return np.array([[0, y_top_start - margin], [w, y_top_end - margin], [w, y_bot_end + margin], [0, y_bot_start + margin]], np.int32)
        else:
            avg_left_x = self.calib_wall_center - self.final_px_dist / (2 * math.cos(self.calib_theta))
            avg_right_x = self.calib_wall_center + self.final_px_dist / (2 * math.cos(self.calib_theta))
            x_left_start = int(avg_left_x + self.calib_slope * (0 - self.calib_slice_pos))
            x_left_end = int(avg_left_x + self.calib_slope * (h - self.calib_slice_pos))
            x_right_start = int(avg_right_x + self.calib_slope * (0 - self.calib_slice_pos))
            x_right_end = int(avg_right_x + self.calib_slope * (h - self.calib_slice_pos))
            return np.array([[x_left_start - margin, 0], [x_left_end - margin, h], [x_right_end + margin, h], [x_right_start + margin, 0]], np.int32)
