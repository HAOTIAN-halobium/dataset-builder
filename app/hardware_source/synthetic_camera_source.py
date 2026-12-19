# -*- coding: utf-8 -*-

"""Deterministic, COMPONENT-free frame source for software integration tests."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Mapping, Optional, Tuple

import cv2
import numpy as np


class SyntheticFrameSource:
    """Generate a repeatable microchannel-like scene at a bounded frame rate.

    The source only supplies image frames. It does not simulate pump hardware,
    structured vision events, or dataset decisions; those belong to the analysis layer.
    """

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        values = dict(config or {})
        self.width = int(values.get("width", 1024))
        self.height = int(values.get("height", 768))
        self.target_fps = float(values.get("fps", 90.0))
        self.output_mode = str(values.get("output_mode", "gray")).strip().lower()
        self.pattern = str(values.get("pattern", "channel_droplets")).strip().lower()
        self.realtime_pacing = bool(values.get("realtime_pacing", True))
        self.droplet_count = int(values.get("droplet_count", 6))
        self.speed_px_per_frame = float(values.get("speed_px_per_frame", 3.0))
        self._scene_lock = threading.RLock()
        self._video: cv2.VideoCapture | None = None
        self.video_path = ""
        self.rotation_degrees = 0
        self._scene_size = (self.width, self.height)

        if self.width <= 0 or self.height <= 0:
            raise ValueError("Synthetic camera width and height must be positive")
        if self.target_fps <= 0:
            raise ValueError("Synthetic camera fps must be positive")
        if self.output_mode not in {"gray", "bgr"}:
            raise ValueError("Synthetic camera output_mode must be 'gray' or 'bgr'")
        if self.pattern != "channel_droplets":
            raise ValueError(f"Unknown synthetic camera pattern: {self.pattern}")
        if self.droplet_count < 0:
            raise ValueError("Synthetic camera droplet_count must not be negative")

        # The channel and illumination field are static. Cache them once so
        # the synthetic source spends each frame only on moving droplets.
        self._base_frame, self._channel_center, self._droplet_radius = (
            self._build_static_background()
        )
        self._droplet_spacing = max(
            self._droplet_radius * 3,
            self.width // max(self.droplet_count + 1, 2),
        )
        self._droplet_cycle = (
            self.width
            + 2 * self._droplet_radius
            + max(self._droplet_spacing, 1)
        )

        self._started = False
        self._frame_index = 0
        self._start_time = 0.0
        self._last_delivery_time = 0.0
        self._next_deadline = 0.0
        self._measured_fps = 0.0

    def start(self) -> bool:
        """Start a new deterministic stream; repeated calls are harmless."""
        if self._started:
            return True

        now = time.perf_counter()
        self._started = True
        self._frame_index = 0
        self._start_time = now
        self._last_delivery_time = 0.0
        self._next_deadline = now
        self._measured_fps = 0.0
        print(
            "[SyntheticCamera] 软件合成帧源已启动："
            f"{self.width}x{self.height} @ {self.target_fps:.1f} FPS；未连接真实相机。"
        )
        return True

    # Render and video paths both return independent pixels on each read.
    independent_frame_storage = True

    def get_frame(self) -> Optional[np.ndarray]:
        """Return the next frame, respecting the configured target rate."""
        if not self._started:
            return None

        interval = 1.0 / self.target_fps
        if self.realtime_pacing:
            now = time.perf_counter()
            remaining = self._next_deadline - now
            if remaining > 0:
                time.sleep(remaining)

        delivered_at = time.perf_counter()
        if self._last_delivery_time > 0:
            instantaneous = 1.0 / max(delivered_at - self._last_delivery_time, 1e-9)
            if self._measured_fps <= 0:
                self._measured_fps = instantaneous
            else:
                self._measured_fps = 0.85 * self._measured_fps + 0.15 * instantaneous
        self._last_delivery_time = delivered_at

        # If a consumer stalls, resume from the current time rather than trying
        # to emit a burst of overdue frames.
        if delivered_at - self._next_deadline > interval * 4.0:
            self._next_deadline = delivered_at
        self._next_deadline += interval

        with self._scene_lock:
            if not self._started:
                return None
            if self._video is None:
                frame = self._render_frame(self._frame_index)
            else:
                ok, frame = self._video.read()
                if not ok:
                    self._video.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = self._video.read()
                if not ok or frame is None:
                    raise RuntimeError("Simulated camera video cannot provide a frame")
                if self.output_mode == "gray":
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            self._frame_index += 1
            angle = self.rotation_degrees % 360
            if angle % 90 == 0:
                # Exact cardinal transforms preserve pixels and time ordering.
                return np.ascontiguousarray(np.rot90(frame, -(angle // 90)))
            h, w = frame.shape[:2]
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
            return cv2.warpAffine(frame, matrix, (w, h), borderValue=(205, 205, 205))

    def configure_scene(self, *, video_path: str = "", rotation_degrees: int = 0) -> None:
        """Change only the simulated optical input, before run confirmation."""
        with self._scene_lock:
            if video_path != self.video_path:
                replacement = None
                size = (self.width, self.height)
                if video_path:
                    replacement = cv2.VideoCapture(video_path)
                    if not replacement.isOpened():
                        replacement.release()
                        raise ValueError("Cannot open simulated camera video")
                    ok, frame = replacement.read()
                    if not ok or frame is None:
                        replacement.release()
                        raise ValueError("Simulated camera video has no readable frame")
                    size = (frame.shape[1], frame.shape[0])
                    replacement.set(cv2.CAP_PROP_POS_FRAMES, 0)
                if self._video is not None:
                    self._video.release()
                self._video = replacement
                self.video_path = video_path
                self._scene_size = size
            self.rotation_degrees = int(rotation_degrees) % 360

    def get_frame_size(self) -> Tuple[int, int]:
        with self._scene_lock:
            w, h = self._scene_size
            return (h, w) if self.rotation_degrees % 180 == 90 else (w, h)

    def get_info(self) -> Dict[str, Any]:
        return {
            "source": "synthetic",
            "synthetic": True,
            "hardware_attached": False,
            "video_path": self.video_path,
            "rotation_degrees": self.rotation_degrees,
            "started": bool(self._started),
            "requested": {
                "width": self.width,
                "height": self.height,
                "fps": self.target_fps,
                "output_mode": self.output_mode,
                "pattern": self.pattern,
                "realtime_pacing": self.realtime_pacing,
            },
            "actual": {
                "width": self.get_frame_size()[0],
                "height": self.get_frame_size()[1],
                "fps": round(float(self._measured_fps), 2),
                "output_mode": self.output_mode,
            },
            "frame_count": int(self._frame_index),
        }

    def close(self) -> None:
        """Stop frame generation; repeated calls are safe."""
        with self._scene_lock:
            self._started = False
            self._next_deadline = 0.0
            if self._video is not None:
                self._video.release()
                self._video = None
            self.video_path = ""
            self._scene_size = (self.width, self.height)

    def _render_frame(self, frame_index: int) -> np.ndarray:
        frame = self._base_frame.copy()

        for index in range(self.droplet_count):
            phase = (
                index * self._droplet_spacing
                + frame_index * self.speed_px_per_frame
            )
            center_x = int(round((phase % self._droplet_cycle) - self._droplet_radius))
            self._draw_droplet_ring(
                frame,
                center_x,
                self._channel_center,
                self._droplet_radius,
            )

        if self.output_mode == "bgr":
            return np.repeat(frame[:, :, None], 3, axis=2)
        return frame

    def _build_static_background(self) -> tuple[np.ndarray, int, int]:
        x_gradient = np.linspace(0.0, 22.0, self.width, dtype=np.float32)
        frame = np.broadcast_to(x_gradient, (self.height, self.width)).copy()
        frame += 205.0

        channel_center = int(round(self.height * 0.58))
        channel_half_height = max(12, int(round(self.height * 0.105)))
        upper_wall = max(1, channel_center - channel_half_height)
        lower_wall = min(self.height - 2, channel_center + channel_half_height)
        wall_thickness = max(2, self.height // 256)

        frame[max(0, upper_wall - wall_thickness):upper_wall + wall_thickness + 1, :] = 35
        frame[max(0, lower_wall - wall_thickness):lower_wall + wall_thickness + 1, :] = 35

        np.clip(frame, 0, 255, out=frame)
        radius = max(6, int(round(channel_half_height * 0.56)))
        return frame.astype(np.uint8), channel_center, radius

    @staticmethod
    def _draw_droplet_ring(
        frame: np.ndarray,
        center_x: int,
        center_y: int,
        radius: int,
    ) -> None:
        height, width = frame.shape
        x0 = max(0, center_x - radius - 2)
        x1 = min(width, center_x + radius + 3)
        y0 = max(0, center_y - radius - 2)
        y1 = min(height, center_y + radius + 3)
        if x0 >= x1 or y0 >= y1:
            return

        yy, xx = np.ogrid[y0:y1, x0:x1]
        distance_sq = (xx - center_x) ** 2 + (yy - center_y) ** 2
        outer = distance_sq <= radius ** 2
        inner_radius = max(1, radius - max(3, radius // 5))
        inner = distance_sq <= inner_radius ** 2
        patch = frame[y0:y1, x0:x1]
        patch[outer] = 45
        patch[inner] = 225


SyntheticCameraSource = SyntheticFrameSource
