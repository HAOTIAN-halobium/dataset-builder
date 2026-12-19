# -*- coding: utf-8 -*-

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT

import json
from runtime_module.storage_protection import persist_recorder_metadata
import os
import re
import time
from pathlib import Path

from runtime_module.async_video_writer import AsyncVideoWriter
from data_module.video_frame_timeline_sidecar import move_video_frame_timeline


class AsyncVideoRecorderAdapter:
    """
    Compatibility wrapper around AsyncVideoWriter.

    It keeps the old VideoRecorder-like API used by main.py:
        start(...)
        write_frame(...)
        stop()
        is_recording
    """

    def __init__(
        self,
        output_dir=str(ACQUISITION_ROOT / "videos"),
        *,
        default_resize_policy="resize",
        write_metadata=True,
        name="AsyncVideoRecorder",
        completed_callback=None,
        detailed_profiling=False,
        observability_sample_capacity=512,
        observability_sample_every=1,
        heartbeat_stall_threshold_sec=0.5,
        presentation_clock=False,
    ):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.default_resize_policy = str(default_resize_policy).lower()
        self.write_metadata = bool(write_metadata)
        self.name = str(name)
        self.completed_callback = completed_callback
        self.detailed_profiling = bool(detailed_profiling)
        self.observability_sample_capacity = int(observability_sample_capacity)
        self.observability_sample_every = int(observability_sample_every)
        self.heartbeat_stall_threshold_sec = float(heartbeat_stall_threshold_sec)
        self.presentation_clock = bool(presentation_clock)

        self.writer = None
        self.is_recording = False

        self.current_filename = ""
        self.current_filepath = ""
        self.mode = "generic"
        self.target_fps = 0.0
        self.frame_size = (0, 0)
        self.resize_policy = self.default_resize_policy
        self.source_fps = None
        self.extra_metadata = {}
        self.add_real_fps_suffix = True
        self.start_time = 0.0
        self.last_recording_status = {}
        self.last_completed_callback_status = {}

    def start(
        self,
        filename,
        target_fps,
        frame_size,
        *,
        mode="generic",
        resize_policy=None,
        codec="mp4v",
        source_fps=None,
        metadata=None,
        add_real_fps_suffix=True,
        overwrite=False,
    ):
        if getattr(self, 'pending_metadata', None):
            raise RuntimeError('Previous video metadata is pending; review storage recovery before recording again')
        if self.is_recording or self.writer is not None:
            self.stop()

        target_w, target_h = int(frame_size[0]), int(frame_size[1])
        if target_w <= 0 or target_h <= 0:
            raise ValueError(f"Invalid frame_size: {frame_size}")

        filename = self._sanitize_filename(filename)
        filepath = self.output_dir / filename
        if not overwrite:
            filepath = self._make_unique_path(filepath)

        policy = str(resize_policy or self.default_resize_policy).lower()
        if policy not in ["resize", "strict"]:
            raise ValueError(
                f"AsyncVideoRecorderAdapter only supports resize/strict, got: {policy}"
            )

        queue_size = 128 if policy == "resize" else 512

        writer = AsyncVideoWriter(
            output_path=str(filepath),
            fps=float(target_fps),
            frame_size=(target_w, target_h),
            is_color=True,
            fourcc=codec,
            max_queue_size=queue_size,
            resize_mode=policy,
            drop_policy="drop_new",
            name=f"{self.name}-{mode}",
            detailed_profiling=self.detailed_profiling,
            observability_sample_capacity=self.observability_sample_capacity,
            observability_sample_every=self.observability_sample_every,
            heartbeat_stall_threshold_sec=self.heartbeat_stall_threshold_sec,
            presentation_clock=self.presentation_clock,
        )
        self.current_filename = filepath.name
        self.current_filepath = str(filepath)
        self.mode = str(mode)
        self.target_fps = float(target_fps)
        self.frame_size = (target_w, target_h)
        self.resize_policy = policy
        self.source_fps = float(source_fps) if source_fps is not None else None
        self.extra_metadata = dict(metadata or {})
        self.add_real_fps_suffix = bool(add_real_fps_suffix)
        self.start_time = time.time()
        self.last_recording_status = {}
        self.last_completed_callback_status = {}
        self.writer = writer

        evidence_owned = self.extra_metadata.get("recording_scope") in {"initialization", "conditioning"}
        try:
            if evidence_owned:
                writer.start(timeout=3.0, defer_cleanup=True)
            else:
                writer.start(timeout=3.0)
        except Exception:
            if evidence_owned:
                # The pressure owner must request zero before any blocking drain.
                self.is_recording = False
                raise
            stopped_cleanly = writer.stop(wait=True, timeout=1.0)
            self.last_recording_status = writer.get_status()
            if stopped_cleanly:
                self.writer = None
            self.is_recording = False
            raise

        self.is_recording = bool(writer.is_ready())
        if not self.is_recording:
            raise RuntimeError(f"Async recorder did not become ready: {filepath}")

        print(
            f"\n[AsyncRecorder] 🔴 开始异步录制: {filepath}\n"
            f"                mode={self.mode} | container_fps={self.target_fps:.2f} | "
            f"frame_size={self.frame_size} | policy={self.resize_policy}"
        )

        return str(filepath)

    def write_frame(self, frame, frame_id=None, timestamp=None):
        writer = self.writer
        if not self.is_active() or writer is None:
            return False
        return writer.write(frame, frame_id=frame_id, timestamp=timestamp)

    def write_owned_frame(self, frame, frame_id=None, timestamp=None):
        writer = self.writer
        if not self.is_active() or writer is None:
            return False
        return writer.write_owned(frame, frame_id, timestamp)

    def is_active(self):
        return bool(
            self.is_recording
            and self.writer is not None
            and self.writer.is_ready()
        )

    def request_stop(self):
        """Stop accepting frames and drain in the writer thread, without waiting."""
        if self.writer is not None:
            self.writer.stop(wait=False)

    def stop_ready(self):
        return self.writer is None or self.writer.stop(wait=False)

    def stop(self):
        if self.writer is None:
            return None

        writer = self.writer
        old_path = Path(self.current_filepath)

        stopped_cleanly = writer.stop(wait=True, timeout=3.0)
        status = writer.get_status()
        status["stopped_cleanly"] = bool(stopped_cleanly)
        status["recording_outcome"] = self._recording_outcome(status)
        self.last_recording_status = dict(status)

        if not stopped_cleanly:
            raise RuntimeError(
                "Async video writer did not stop within the ownership timeout; "
                "the active writer handle and original path were preserved"
            )

        final_path = old_path
        raw_real_fps = status.get("effective_write_fps", 0.0)
        real_fps = (
            float(raw_real_fps) if isinstance(raw_real_fps, (int, float)) else 0.0
        )

        if self.add_real_fps_suffix and old_path.exists():
            stem = re.sub(r"_RealFPS_[0-9.]+$", "", old_path.stem)
            candidate = old_path.with_name(
                f"{stem}_RealFPS_{real_fps:.1f}{old_path.suffix}"
            )
            candidate = self._make_unique_path(candidate)
            try:
                old_path.rename(candidate)
                final_path = candidate
            except Exception as exc:
                print(f"[AsyncRecorder] ⚠️ 文件重命名失败，保留原文件名: {exc}")
                final_path = old_path

        try:
            frame_timeline_path = move_video_frame_timeline(old_path, final_path)
            if frame_timeline_path is not None:
                status["frame_timeline_path"] = str(frame_timeline_path)
        except Exception as exc:
            print(f"[AsyncRecorder] ⚠️ 帧时间轴重命名失败，保留原 sidecar: {exc}")

        if self.write_metadata:
            metadata = {
                "record_type": "async_mp4_stream",
                "created_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": self.mode,
                "filename": final_path.name,
                "path": str(final_path),
                "container_fps": self.target_fps,
                "source_fps": self.source_fps,
                "frame_size": list(self.frame_size),
                "resize_policy": self.resize_policy,
                "timing_note": (
                    "media time uses presentation monotonic clock; repeated images retain original FrameHub IDs and timestamps"
                    if self.presentation_clock else "written-frame mapping uses FrameHub monotonic timestamps"
                ),
                "frame_timeline_path": status.get("frame_timeline_path", ""),
                "async_writer_status": status,
                "extra": self.extra_metadata,
            }
            self.writer = None
            self.is_recording = False
            self.current_filename = final_path.name
            self.current_filepath = str(final_path)
            persist_recorder_metadata(self, final_path.with_suffix(".metadata.json"), metadata)

        self.writer = None
        self.is_recording = False
        self.current_filename = final_path.name
        self.current_filepath = str(final_path)

        print(
            f"[AsyncRecorder] ⏹️ 异步录制结束: {final_path.name}\n"
            f"                written={status.get('written_count')} | "
            f"submitted={status.get('submitted_count')} | "
            f"dropped={status.get('dropped_count')} | "
            f"rejected_size={status.get('rejected_size_count')} | "
            f"effective_write_fps={real_fps:.2f}\n"
        )

        if (
            status.get("recording_outcome") == "completed"
            and final_path.is_file()
            and callable(self.completed_callback)
        ):
            try:
                callback_result = self.completed_callback(final_path)
                self.last_completed_callback_status = {
                    "configured": True,
                    "completed": True,
                    "returned": bool(callback_result),
                }
            except Exception as exc:
                self.last_completed_callback_status = {
                    "configured": True,
                    "completed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                print(f"[AsyncRecorder] ⚠️ 完成回调失败，录像文件仍保留: {exc}")
            self.last_recording_status["completed_callback_status"] = dict(
                self.last_completed_callback_status
            )
            self._persist_completed_callback_status(final_path)

        return final_path.name

    def get_status(self):
        writer_status = self.writer.get_status() if self.writer is not None else {}
        return {
            "name": self.name,
            "is_recording": self.is_active(),
            "current_filepath": self.current_filepath,
            "writer_status": writer_status,
            "last_recording_status": dict(self.last_recording_status),
            "completed_callback_status": dict(self.last_completed_callback_status),
        }

    def _persist_completed_callback_status(self, final_path):
        """Keep enqueue success/failure visible after the recorder process exits."""

        metadata_path = Path(final_path).with_suffix(".metadata.json")
        if not metadata_path.is_file():
            return
        temporary = metadata_path.with_name(metadata_path.name + ".callback.tmp")
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["completed_callback_status"] = dict(
                self.last_completed_callback_status
            )
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(metadata, handle, ensure_ascii=False, indent=4)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, metadata_path)
        except Exception as exc:
            print(f"[AsyncRecorder] ⚠️ 完成回调状态写入失败: {exc}")
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _recording_outcome(status):
        if bool(status.get("failed")) or int(status.get("error_count", 0)) > 0:
            return "failed_partial"
        if int(status.get("written_count", 0)) <= 0:
            return "empty"
        return "completed"

    def _sanitize_filename(self, filename):
        filename = str(filename or "").strip() or "recording.mp4"
        return filename.replace("\\", "_").replace("/", "_")

    def _make_unique_path(self, path):
        candidate = Path(path)
        if not candidate.exists():
            return candidate

        stem = candidate.stem
        suffix = candidate.suffix
        parent = candidate.parent
        index = 1
        while True:
            alt = parent / f"{stem}_{index}{suffix}"
            if not alt.exists():
                return alt
            index += 1
