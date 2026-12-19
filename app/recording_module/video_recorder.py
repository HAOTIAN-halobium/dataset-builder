# recording_module/video_recorder.py
# -*- coding: utf-8 -*-

"""
Video recording utilities for Chat Droplet / Dataset_builder.

This module supports two different evidence paths:

1. Live/UI MP4 recording
   - Used for human replay and experiment auditing.
   - Time base is the Python delivery/write loop.
   - A RealFPS suffix can be added at stop().

2. High-speed frame-sequence recording

   - Stores raw frames as .npy plus metadata.json.
   - Optional MP4 preview can be exported from the frame sequence.
   - Time base is usually COMPONENT FPS assumed unless hardware timestamps are available.

Important design rule:
    RAW scientific evidence should not be silently resized.
    UI replay video may be resized to a fixed display canvas.
"""

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np


class VideoRecorder:
    """
    Robust video / frame-sequence recorder.

    Backward-compatible methods:
        start(filename, target_fps, frame_size)
        write_frame(frame)
        stop()

    New features:
        - strict or resize size policy
        - gray/BGRA/BGR frame normalization
        - VideoWriter open check
        - metadata sidecar JSON

    """

    def __init__(
        self,
        output_dir: str = str(ACQUISITION_ROOT / "videos"),
        *,
        default_resize_policy: str = "resize",
        write_metadata: bool = True,
    ):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.default_resize_policy = default_resize_policy
        self.write_metadata = bool(write_metadata)

        self.writer = None
        self.is_recording = False

        self.start_time = 0.0
        self.end_time = 0.0
        self.frame_count = 0
        self.none_frame_count = 0
        self.resized_frame_count = 0
        self.dropped_frame_count = 0
        self.failed_write_count = 0

        self.current_filename = ""
        self.current_filepath = ""
        self.frame_size = (0, 0)
        self.target_fps = 0.0
        self.source_fps = None
        self.mode = "generic"
        self.resize_policy = default_resize_policy
        self.add_real_fps_suffix = True
        self.extra_metadata: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Live / UI MP4 recording API
    # ------------------------------------------------------------------
    def start(
        self,
        filename: str,
        target_fps: float,
        frame_size: Tuple[int, int],
        *,
        mode: str = "generic",
        resize_policy: Optional[str] = None,
        codec: str = "mp4v",
        source_fps: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        add_real_fps_suffix: bool = True,
        overwrite: bool = False,
    ) -> str:
        """
        Start MP4 recording.

        Parameters
        ----------
        filename:
            Output video filename.

        target_fps:
            FPS written into the MP4 container.
            For live preview, this is not necessarily the camera sensor FPS.

        frame_size:
            OpenCV VideoWriter size in (width, height).

        mode:
            Human-readable recording mode, e.g. "ui", "raw_live", "offline_ui".

        resize_policy:
            "resize":
                Resize frame to target frame_size when mismatched.
                Suitable for UI canvas recording.

            "strict":
                Drop mismatched frames and report warning.
                Suitable for RAW scientific evidence.

            "error":
                Raise ValueError on mismatched frames.

        source_fps:
            Optional physical/source FPS estimate, e.g. camera COMPONENT FPS.

        metadata:
            Extra metadata to write into sidecar JSON on stop().

        add_real_fps_suffix:
            Whether stop() renames file with _RealFPS_x.x.

        overwrite:
            Whether to overwrite existing file. Default False creates a safe unique name.

        Returns
        -------
        str:
            Final initial filepath before stop-time RealFPS rename.
        """

        if self.is_recording:
            self.stop()

        if len(frame_size) != 2:
            raise ValueError(f"frame_size must be (width, height), got {frame_size}")

        target_w, target_h = int(frame_size[0]), int(frame_size[1])
        if target_w <= 0 or target_h <= 0:
            raise ValueError(f"Invalid frame_size: {frame_size}")

        filename = self._sanitize_filename(filename)
        filepath = self.output_dir / filename
        if not overwrite:
            filepath = self._make_unique_path(filepath)

        fourcc = getattr(cv2, "VideoWriter_fourcc")(*codec)

        from config.user_storage import writable_path
        filepath = writable_path(filepath)
        self.writer = cv2.VideoWriter(str(filepath), fourcc, float(target_fps), (target_w, target_h))
        if self.writer is None or not self.writer.isOpened():
            self.writer = None
            raise RuntimeError(
                f"VideoWriter failed to open: {filepath}\n"
                f"codec={codec}, fps={target_fps}, frame_size={(target_w, target_h)}"
            )

        self.is_recording = True
        self.start_time = time.time()
        self.end_time = 0.0

        self.frame_count = 0
        self.none_frame_count = 0
        self.resized_frame_count = 0
        self.dropped_frame_count = 0
        self.failed_write_count = 0

        self.current_filename = filepath.name
        self.current_filepath = str(filepath)
        self.frame_size = (target_w, target_h)
        self.target_fps = float(target_fps)
        self.source_fps = float(source_fps) if source_fps is not None else None
        self.mode = str(mode)
        self.resize_policy = str(resize_policy or self.default_resize_policy).lower()
        self.add_real_fps_suffix = bool(add_real_fps_suffix)
        self.extra_metadata = dict(metadata or {})

        print(
            f"\n[Recorder] 🔴 开始录制: {filepath}\n"
            f"            mode={self.mode} | container_fps={self.target_fps:.2f} | "
            f"frame_size={self.frame_size} | policy={self.resize_policy}"
        )

        return str(filepath)

    def write_frame(self, frame: Optional[np.ndarray]) -> bool:
        """
        Write one frame to the active MP4 file.

        Returns True if the frame was actually written.
        Returns False if it was ignored/dropped.
        """
        if not self.is_recording or self.writer is None:
            return False

        if frame is None:
            self.none_frame_count += 1
            return False

        try:
            frame_bgr = self._prepare_frame_for_video(frame)
        except Exception as e:
            self.failed_write_count += 1
            print(f"[Recorder] ⚠️ 帧预处理失败，已跳过: {e}")
            return False

        if frame_bgr is None:
            return False

        self.writer.write(frame_bgr)
        self.frame_count += 1
        return True

    def stop(self) -> Optional[str]:
        """
        Stop MP4 recording.

        Returns
        -------
        str | None:
            Final filename, not full path.
            Keeps compatibility with DatasetWriter.link_video(final_raw_name).
        """
        if not self.is_recording or self.writer is None:
            return None

        self.end_time = time.time()

        try:
            self.writer.release()
        finally:
            self.writer = None
            self.is_recording = False

        duration = self.end_time - self.start_time
        real_fps = self.frame_count / duration if duration > 0 else 0.0

        old_path = Path(self.current_filepath)
        final_path = old_path

        if self.add_real_fps_suffix and old_path.exists():
            stem = re.sub(r"_RealFPS_[0-9.]+$", "", old_path.stem)
            final_path = old_path.with_name(f"{stem}_RealFPS_{real_fps:.1f}{old_path.suffix}")
            final_path = self._make_unique_path(final_path)

            try:
                old_path.rename(final_path)
            except Exception as e:
                print(f"[Recorder] ⚠️ 文件重命名失败，保留原文件名: {e}")
                final_path = old_path

        metadata = self._build_live_metadata(final_path, duration, real_fps)
        if self.write_metadata:
            self._write_json_sidecar(final_path, metadata)

        self.current_filename = final_path.name
        self.current_filepath = str(final_path)

        print(
            f"[Recorder] ⏹️ 录制结束: {final_path.name}\n"
            f"            duration={duration:.2f}s | written={self.frame_count} | "
            f"real_write_fps={real_fps:.2f} | resized={self.resized_frame_count} | "
            f"dropped={self.dropped_frame_count} | none={self.none_frame_count}\n"
        )

        return final_path.name

    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    def save_frame_sequence(
        self,
        frames: np.ndarray,
        basename: str,
        metadata: Optional[Dict[str, Any]] = None,
        *,
        save_npy: bool = True,
        save_preview_mp4: bool = True,
        preview_fps: Optional[float] = None,
        preview_resize_policy: str = "strict",
        preview_extension: str = ".mp4",
        preview_codec: str = "mp4v",
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        """


        Parameters
        ----------
        frames:
            ndarray with shape:
                (N, H, W)
                (N, H, W, 1)
                (N, H, W, 3)
                (N, H, W, 4)

        basename:
            Base filename without extension.

        metadata:


        save_npy:
            Save raw ndarray to .npy.

        save_preview_mp4:
            Export an MP4 preview for quick human inspection.

        preview_fps:
            FPS for preview MP4.
            If None, use metadata["fps"] when present, otherwise 30.

        preview_resize_policy:
            "strict" is recommended because buffer frames should be consistent.

        preview_extension:
            Preview video suffix, e.g. ".mp4" or ".avi".

        preview_codec:
            OpenCV fourcc codec, e.g. "mp4v" for MP4 or "MJPG" for AVI.

        Returns
        -------
        dict:
            Paths and summary metadata.
        """

        if frames is None:
            raise ValueError("frames is None.")

        frames = np.asarray(frames)

        if frames.ndim not in [3, 4]:
            raise ValueError(
                "frames must have shape (N,H,W), (N,H,W,1), (N,H,W,3), or (N,H,W,4). "
                f"Got {frames.shape}"
            )

        frame_count = int(frames.shape[0])
        if frame_count <= 0:
            raise ValueError("frames contains no frame.")

        basename = self._sanitize_stem(basename)
        base_path = self.output_dir / basename
        if not overwrite:
            base_path = self._make_unique_base_path(base_path)

        metadata = dict(metadata or {})
        height = int(frames.shape[1])
        width = int(frames.shape[2])

        if frames.dtype != np.uint8:
            frames_to_save = np.clip(frames, 0, 255).astype(np.uint8)
        else:
            frames_to_save = frames

        npy_path = base_path.with_suffix(".npy")
        json_path = base_path.with_suffix(".metadata.json")
        preview_extension = self._normalize_video_extension(preview_extension)
        preview_path = base_path.with_suffix(preview_extension)

        result: Dict[str, Any] = {
            "basename": base_path.name,
            "frame_count": frame_count,
            "frame_size": [width, height],
            "dtype": str(frames_to_save.dtype),
            "shape": list(frames_to_save.shape),
            "npy_path": None,
            "metadata_path": str(json_path),
            "preview_video_path": None,
            "preview_mp4_path": None,
        }

        if save_npy:
            np.save(str(npy_path), frames_to_save)
            result["npy_path"] = str(npy_path)

        fps_for_preview = preview_fps
        if fps_for_preview is None:
            fps_for_preview = metadata.get("fps", 30.0)

        try:
            fps_for_preview = float(fps_for_preview)
        except (TypeError, ValueError):
            fps_for_preview = 30.0

        if fps_for_preview <= 0:
            fps_for_preview = 30.0

        if save_preview_mp4:
            self._write_sequence_preview_video(
                frames_to_save,
                preview_path,
                fps=fps_for_preview,
                frame_size=(width, height),
                resize_policy=preview_resize_policy,
                codec=preview_codec,
            )
            result["preview_video_path"] = str(preview_path)
            if preview_path.suffix.lower() == ".mp4":
                result["preview_mp4_path"] = str(preview_path)

        sequence_metadata = {
            "record_type": "frame_sequence",
            "created_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "basename": base_path.name,
            "frame_count": frame_count,
            "width": width,
            "height": height,
            "dtype": str(frames_to_save.dtype),
            "shape": list(frames_to_save.shape),
            "preview_fps": float(fps_for_preview),
            "preview_extension": str(preview_extension),
            "preview_codec": str(preview_codec),
            "timing_note": metadata.get(
                "timing_status",
                "unknown_timing_no_hardware_timestamp"
            ),
            "source_metadata": metadata,
            "outputs": {
                "npy": result["npy_path"],
                "metadata_json": result["metadata_path"],
                "preview_video": result["preview_video_path"],
                "preview_mp4": result["preview_mp4_path"],
            },
        }

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(sequence_metadata, f, ensure_ascii=False, indent=4)

        print(
            f"[Recorder] 💾 高速帧序列已保存: {base_path.name}\n"
            f"            frames={frame_count} | size={width}x{height} | "
            f"npy={bool(result['npy_path'])} | preview_video={bool(result['preview_video_path'])}"
        )

        result["metadata"] = sequence_metadata
        return result


    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _normalize_video_extension(self, extension: str) -> str:
        """
        Normalize preview video extension.

        Examples:
            "avi"  -> ".avi"
            ".AVI" -> ".avi"
            "mp4"  -> ".mp4"
        """
        ext = str(extension or ".mp4").strip().lower()

        if not ext:
            ext = ".mp4"

        if not ext.startswith("."):
            ext = "." + ext

        allowed = {".mp4", ".avi"}
        if ext not in allowed:
            raise ValueError(
                f"Unsupported preview video extension: {extension}. "
                f"Allowed: {sorted(allowed)}"
            )

        return ext

    def _prepare_frame_for_video(self, frame: np.ndarray) -> Optional[np.ndarray]:
        frame_bgr = self._ensure_uint8_bgr(frame)

        h, w = frame_bgr.shape[:2]
        target_w, target_h = self.frame_size

        if (w, h) == (target_w, target_h):
            return frame_bgr

        policy = self.resize_policy

        if policy == "resize":
            self.resized_frame_count += 1
            return cv2.resize(frame_bgr, (target_w, target_h), interpolation=cv2.INTER_AREA)

        if policy == "strict":
            self.dropped_frame_count += 1
            if self.dropped_frame_count <= 5:
                print(
                    f"[Recorder] ⚠️ 尺寸不匹配，已跳过帧: got={(w, h)}, "
                    f"expected={(target_w, target_h)}"
                )
            return None

        if policy == "error":
            raise ValueError(
                f"Frame size mismatch: got={(w, h)}, expected={(target_w, target_h)}"
            )

        raise ValueError(f"Unknown resize_policy: {policy}")

    def _ensure_uint8_bgr(self, frame: np.ndarray) -> np.ndarray:
        arr = np.asarray(frame)

        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)

        if arr.ndim == 2:
            return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)

        if arr.ndim == 3 and arr.shape[2] == 1:
            return cv2.cvtColor(arr[:, :, 0], cv2.COLOR_GRAY2BGR)

        if arr.ndim == 3 and arr.shape[2] == 3:
            return arr

        if arr.ndim == 3 and arr.shape[2] == 4:
            return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)

        raise ValueError(f"Unsupported frame shape: {arr.shape}")

    def _write_sequence_preview_video(
        self,
        frames: np.ndarray,
        filepath: Path,
        *,
        fps: float,
        frame_size: Tuple[int, int],
        resize_policy: str,
        codec: str,
    ) -> None:
        filepath = Path(filepath)
        filepath.parent.mkdir(parents=True, exist_ok=True)

        fourcc = getattr(cv2, "VideoWriter_fourcc")(*str(codec))
        from config.user_storage import writable_path
        filepath = writable_path(filepath)
        writer = cv2.VideoWriter(str(filepath), fourcc, float(fps), frame_size)

        if writer is None or not writer.isOpened():
            raise RuntimeError(
                f"VideoWriter failed to open preview video: {filepath}, "
                f"codec={codec}, fps={fps}, frame_size={frame_size}"
            )

        old_state = {
            "frame_size": self.frame_size,
            "resize_policy": self.resize_policy,
        }

        try:
            self.frame_size = frame_size
            self.resize_policy = resize_policy

            for i in range(frames.shape[0]):
                frame = self._prepare_frame_for_video(frames[i])
                if frame is not None:
                    writer.write(frame)

        finally:
            writer.release()
            self.frame_size = old_state["frame_size"]
            self.resize_policy = old_state["resize_policy"]

    def _build_live_metadata(self, final_path: Path, duration: float, real_fps: float) -> Dict[str, Any]:
        metadata = {
            "record_type": "mp4_stream",
            "created_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": self.mode,
            "filename": final_path.name,
            "path": str(final_path),
            "container_fps": self.target_fps,
            "source_fps": self.source_fps,
            "real_write_fps": real_fps,
            "duration_sec": duration,
            "frame_count": self.frame_count,
            "none_frame_count": self.none_frame_count,
            "resized_frame_count": self.resized_frame_count,
            "dropped_frame_count": self.dropped_frame_count,
            "failed_write_count": self.failed_write_count,
            "frame_size": list(self.frame_size),
            "resize_policy": self.resize_policy,
            "timing_note": "wall_clock_write_loop_fps_not_sensor_timestamp",
            "extra": self.extra_metadata,
        }
        return metadata

    def _write_json_sidecar(self, video_path: Path, metadata: Dict[str, Any]) -> None:
        json_path = video_path.with_suffix(".metadata.json")
        try:
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(metadata, f, ensure_ascii=False, indent=4)
        except Exception as e:
            print(f"[Recorder] ⚠️ metadata 写入失败: {e}")

    def _sanitize_filename(self, filename: str) -> str:
        filename = str(filename).strip()
        if not filename:
            filename = f"recording_{time.strftime('%H%M%S')}.mp4"

        stem, ext = os.path.splitext(filename)
        if not ext:
            ext = ".mp4"

        return self._sanitize_stem(stem) + ext

    def _sanitize_stem(self, stem: str) -> str:
        stem = str(stem).strip()
        stem = re.sub(r"[\\/:*?\"<>|]+", "_", stem)
        stem = re.sub(r"\s+", "_", stem)
        stem = stem.strip("._")
        if not stem:
            stem = f"recording_{time.strftime('%H%M%S')}"
        return stem

    def _make_unique_path(self, path: Path) -> Path:
        path = Path(path)
        if not path.exists():
            return path

        stem = path.stem
        suffix = path.suffix
        parent = path.parent

        for i in range(1, 10000):
            candidate = parent / f"{stem}_{i:03d}{suffix}"
            if not candidate.exists():
                return candidate

        raise RuntimeError(f"Unable to create unique filename for {path}")

    def _make_unique_base_path(self, base_path: Path) -> Path:
        base_path = Path(base_path)

        related = [
            base_path.with_suffix(".npy"),
            base_path.with_suffix(".metadata.json"),
            base_path.with_suffix(".mp4"),
            base_path.with_suffix(".avi"),
        ]

        if not any(p.exists() for p in related):
            return base_path

        for i in range(1, 10000):
            candidate = base_path.with_name(f"{base_path.name}_{i:03d}")
            related = [
                candidate.with_suffix(".npy"),
                candidate.with_suffix(".metadata.json"),
                candidate.with_suffix(".mp4"),
                candidate.with_suffix(".avi"),
            ]
            if not any(p.exists() for p in related):
                return candidate

        raise RuntimeError(f"Unable to create unique basename for {base_path}")

    def __del__(self):
        if self.is_recording and self.writer is not None:
            try:
                self.writer.release()
            except Exception:
                pass
            self.is_recording = False
            print("[Recorder] 🧹 触发底层清理，强制释放未完成的视频写入器。")
