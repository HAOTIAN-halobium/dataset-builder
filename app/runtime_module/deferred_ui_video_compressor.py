"""Durable, independent postprocessing for completed UI-video files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Iterator, Optional
from uuid import uuid4

import cv2

from data_module.dataset_writer_activity import inspect_dataset_writer_activity


QUEUE_SCHEMA_VERSION = "ui_video_postprocessing_queue_v1"
QUEUE_FILENAME = "ui_video_postprocessing_queue.json"
RETRYABLE_STATUSES = {"pending", "processing", "failed"}
INSTALL_HINT = (
    "Install FFmpeg with libx264 and ffprobe separately. Add the bin folder to "
    "PATH, restart the application and select Check tools. https://ffmpeg.org/download.html"
)
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@contextmanager
def capture_guard(output_dir: str | Path | None) -> Iterator[None]:
    """Exclude capture and encoding across projects, without waiting for the owner."""
    if os.name != "nt":
        lock = Path(tempfile.gettempdir()) / f"dataset-builder-media-{os.getuid()}.lock"
        with _exclusive_file_lock(lock):
            yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    ctypes.set_last_error(0)
    event = kernel.CreateEventW(None, True, False, r"Local\DatasetBuilder.CaptureOrCompression")
    error = ctypes.get_last_error()
    if not event:
        raise ctypes.WinError(error)
    try:
        if error == 183:  # ERROR_ALREADY_EXISTS
            raise RuntimeError("Capture or UI video compression is busy. Try again when idle.")
        yield
    finally:
        kernel.CloseHandle(event)


def check_tools(executable: str = "ffmpeg") -> tuple[str, str]:
    """Check the actual external programs without opening a capture device."""
    ffmpeg = shutil.which(executable)
    if not ffmpeg:
        raise FileNotFoundError(f"ffmpeg not found: {executable}")
    ffprobe = _resolve_ffprobe(ffmpeg)
    options = dict(check=True, capture_output=True, timeout=10, creationflags=_HIDDEN)
    encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], **options).stdout
    if not re.search(rb"(?m)^\s*V\S+\s+libx264\s", encoders):
        raise RuntimeError("This FFmpeg build does not include the libx264 encoder.")
    subprocess.run([ffprobe, "-version"], **options)
    return ffmpeg, ffprobe


def _checked(path: Path) -> Path:
    """Reject links, junctions, alternate streams and parent traversal before resolving."""
    if ".." in path.parts or any(":" in part for part in path.parts if part != path.anchor):
        raise ValueError(f"Unsafe video queue path: {path}")
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise ValueError(f"Links are not allowed in video queues: {part}")
    return path


def _ui_source(path: Path, queue: Path | None) -> Path:
    path = path.absolute()
    if queue is not None and not path.is_relative_to(queue.parent):
        raise ValueError("UI video is outside the queue directory")
    tokens = re.split(r"[_. -]+", path.stem.casefold())
    if (path.suffix.lower() != ".mp4" or "ui" not in tokens or "raw" in path.stem.lower()
            or path.name.startswith(".") or path.stem.lower().endswith("_h264")):
        raise ValueError("Only original UI MP4 recordings are accepted")
    _checked(path)
    metadata_path = _checked(path.with_suffix(".metadata.json"))
    if metadata_path.is_file():
        info = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        writer = info.get("async_writer_status") or {}
        if (info.get("mode") not in ("ui", "generic")
                or "raw" in str((info.get("extra") or {}).get("recording_role", "")).lower()
                or info.get("filename", path.name) != path.name
                or writer.get("recording_outcome", "completed") != "completed"
                or not writer.get("stopped_cleanly", True)):
            raise ValueError("Metadata does not identify a completed UI video")
    return path


class DeferredUiVideoCompressor:
    """Enqueue in the live process; compress only in an independent process."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        executable: str = "ffmpeg",
        crf: int = 24,
        preset: str = "medium",
        threads: int = 1,
        process_timeout_sec: float = 7200.0,
        queue_path: str | Path | None = None,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        replace_original: bool = False,
        cancel_requested: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.executable = str(executable or "ffmpeg")
        self.crf = int(crf)
        self.preset = str(preset or "medium")
        self.threads = max(1, int(threads))
        self.process_timeout_sec = max(0.001, float(process_timeout_sec))
        self.queue_path = (
            _checked(Path(queue_path)) if queue_path is not None else None
        )
        self.replace_original = replace_original is True
        self.cancel_requested = cancel_requested
        self.progress_callback = progress_callback
        self._pending: list[tuple[Path, dict[str, Any]]] = []
        self._pending_keys: set[str] = set()
        self._lock = Lock()
        self.last_results: list[dict[str, Any]] = []

    def enqueue(self, path: str | Path | None) -> bool:
        """Atomically append one identity-specific job; never probe or encode."""

        if not self.enabled or not path:
            return False
        try:
            candidate = _ui_source(Path(path), self.queue_path)
        except (OSError, ValueError, AttributeError) as exc:
            print(f"[UICompression] Rejected recording: {exc}")
            return False
        if not candidate.is_file():
            print(f"[UICompression] 入队失败，UI 视频不存在: {candidate}")
            return False
        identity = _source_identity(candidate)
        job_id = _job_id(identity)

        if self.queue_path is None:
            with self._lock:
                if job_id in self._pending_keys:
                    return False
                self._pending.append((candidate, identity))
                self._pending_keys.add(job_id)
            return True

        with _exclusive_file_lock(self._queue_lock_path()):
            self._ensure_queue_manifest_unlocked()
            job_path = _checked(self._job_path(job_id))
            if job_path.is_file():
                return False
            _write_json_atomic(
                job_path,
                {
                    "schema_version": QUEUE_SCHEMA_VERSION,
                    "job_id": job_id,
                    "source_path": str(candidate),
                    "metadata_path": str(candidate.with_suffix(".metadata.json")),
                    "source_identity_at_enqueue": identity,
                    "status": "pending",
                    "attempt_count": 0,
                    "recovery_count": 0,
                    "enqueued_at_utc": _utc_now(),
                    "attempts": [],
                },
            )
        return True

    def pending_count(self) -> int:
        if self.queue_path is None:
            with self._lock:
                return len(self._pending)
        snapshot = self.queue_snapshot()
        return sum(
            str(job.get("status") or "pending") in RETRYABLE_STATUSES
            for job in snapshot["jobs"]
        )

    def queue_snapshot(self) -> dict[str, Any]:
        """Return a read-only copy of the durable queue."""

        if self.queue_path is None:
            with self._lock:
                paths = list(self._pending)
            return {
                "schema_version": QUEUE_SCHEMA_VERSION,
                "jobs": [
                    {
                        "job_id": _job_id(identity),
                        "source_path": str(path),
                        "status": "pending",
                    }
                    for path, identity in paths
                ],
            }
        with _exclusive_file_lock(self._queue_lock_path()):
            queue = self._load_queue_unlocked()
        return json.loads(json.dumps(queue, ensure_ascii=False))

    def is_enabled(self) -> bool:
        return bool(self.enabled)

    def set_enabled(self, enabled: bool) -> bool:
        """Toggle future enqueue only; existing durable jobs are never discarded."""

        self.enabled = bool(enabled)
        return self.enabled

    def compress_pending(self, *, job_ids: set[str] | None = None) -> list[dict[str, Any]]:
        """Process retryable jobs synchronously in an independent postprocessor."""

        root = self.queue_path.parent if self.queue_path else None
        with capture_guard(root):
            if root is None:
                return self._compress_in_memory_pending()
            _checked(root / ".dataset_writer_active.json")
            if inspect_dataset_writer_activity(root)["active"]:
                raise RuntimeError("A dataset writer is active. Try again when idle.")
            return self._process_queue(job_ids)

    def _process_queue(self, job_ids: set[str] | None) -> list[dict[str, Any]]:
        with _exclusive_file_lock(self._processor_lock_path()):
            with _exclusive_file_lock(self._queue_lock_path()):
                self._ensure_queue_manifest_unlocked()
                queue = self._load_queue_unlocked()
                recovered_jobs = []
                for job in queue["jobs"]:
                    if job.get("status") == "processing":
                        job["status"] = "pending"
                        job["recovery_count"] = int(job.get("recovery_count") or 0) + 1
                        job["last_recovered_at_utc"] = _utc_now()
                        recovered_jobs.append(job)
                candidate_ids = [
                    str(job["job_id"])
                    for job in queue["jobs"]
                    if str(job.get("status") or "pending") in {"pending", "failed"}
                    and (job_ids is None or job["job_id"] in job_ids)
                ]
                for job in recovered_jobs:
                    _write_json_atomic(self._job_path(str(job["job_id"])), job)

            if not candidate_ids:
                self.last_results = []
                return []

            total = len(candidate_ids)
            results: list[dict[str, Any]] = []
            self._emit_progress("start", current=0, total=total, filename="")
            try:
                for index, job_id in enumerate(candidate_ids, start=1):
                    if self.cancel_requested and self.cancel_requested():
                        break
                    job, attempt_number = self._mark_processing(job_id)
                    if job is None:
                        continue
                    path = Path(str(job["source_path"]))
                    print(f"[UICompression] 正在处理 {index}/{total}: {path.name}")
                    self._emit_progress(
                        "file_start", current=index, total=total, filename=path.name
                    )
                    result = self._compress_one(
                        path,
                        expected_identity=dict(job.get("source_identity_at_enqueue") or {}),
                        job_id=job_id,
                        attempt_number=attempt_number,
                    )
                    self._record_result(job_id, result)
                    if result["status"] == "passed":
                        self._prepared_receipt_path(job_id).unlink(missing_ok=True)
                    results.append(result)
                    self._emit_progress(
                        "file_done",
                        current=index,
                        total=total,
                        filename=path.name,
                        status=str(result.get("status") or "failed"),
                    )
            finally:
                passed = sum(item.get("status") == "passed" for item in results)
                self._emit_progress(
                    "done",
                    current=len(results),
                    total=total,
                    filename="",
                    status=f"{passed}/{total}",
                )
            self.last_results = list(results)
            passed = sum(item.get("status") == "passed" for item in results)
            print(
                "[UICompression] 独立后处理完成: "
                f"{passed}/{total} 个文件通过；失败文件保留原始视频并可重试。"
            )
            return results

    def _compress_in_memory_pending(self) -> list[dict[str, Any]]:
        """Compatibility path for callers that did not configure durable storage."""

        with self._lock:
            pending = list(self._pending)
            self._pending.clear()
            self._pending_keys.clear()
        results = []
        total = len(pending)
        if total:
            self._emit_progress("start", current=0, total=total, filename="")
        for index, (path, identity) in enumerate(pending, start=1):
            self._emit_progress(
                "file_start", current=index, total=total, filename=path.name
            )
            result = self._compress_one(
                path,
                expected_identity=identity,
                job_id=_job_id(identity),
                attempt_number=1,
            )
            results.append(result)
            if result["status"] != "passed":
                with self._lock:
                    self._pending.append((path, identity))
                    self._pending_keys.add(_job_id(identity))
            self._emit_progress(
                "file_done",
                current=index,
                total=total,
                filename=path.name,
                status=str(result.get("status") or "failed"),
            )
        if total:
            passed = sum(item.get("status") == "passed" for item in results)
            self._emit_progress(
                "done",
                current=len(results),
                total=total,
                filename="",
                status=f"{passed}/{total}",
            )
        self.last_results = list(results)
        return results

    def _read_job_unlocked(self, job_id: str) -> dict[str, Any] | None:
        job_path = _checked(self._job_path(job_id))
        if not job_path.exists():
            return _find_job(self._load_queue_unlocked(), job_id)
        job = json.loads(job_path.read_text(encoding="utf-8"))
        if job.get("job_id") != job_id or job.get("schema_version") != QUEUE_SCHEMA_VERSION:
            raise ValueError("Invalid UI video job")
        return job

    def _mark_processing(self, job_id: str) -> tuple[dict[str, Any] | None, int]:
        with _exclusive_file_lock(self._queue_lock_path()):
            job = self._read_job_unlocked(job_id)
            if job is None or str(job.get("status") or "") not in {"pending", "failed"}:
                return None, 0
            attempt_number = int(job.get("attempt_count") or 0) + 1
            job["attempt_count"] = attempt_number
            job["status"] = "processing"
            job["processing_started_at_utc"] = _utc_now()
            _write_json_atomic(self._job_path(job_id), job)
            return json.loads(json.dumps(job, ensure_ascii=False)), attempt_number

    def _record_result(self, job_id: str, result: dict[str, Any]) -> None:
        with _exclusive_file_lock(self._queue_lock_path()):
            job = self._read_job_unlocked(job_id)
            if job is None:
                raise RuntimeError(f"postprocessing job disappeared: {job_id}")
            result_copy = json.loads(json.dumps(result, ensure_ascii=False))
            job.setdefault("attempts", []).append(result_copy)
            job["last_result"] = result_copy
            job["status"] = str(result.get("status") or "failed")
            job["completed_at_utc"] = _utc_now()
            _write_json_atomic(self._job_path(job_id), job)

    def _recover_output(self, path: Path, job_id: str) -> dict[str, Any] | None:
        """Reconcile a committed video when queue bookkeeping was interrupted."""
        if self.queue_path is None:
            return None
        receipt = _checked(self._prepared_receipt_path(job_id))
        if not receipt.is_file():
            return None
        prepared = json.loads(receipt.read_text(encoding="utf-8"))
        if (prepared.get("schema_version") != QUEUE_SCHEMA_VERSION
                or prepared.get("job_id") != job_id):
            raise ValueError("Invalid video preparation receipt")
        result = dict(prepared["result"])
        # Old interrupted replacements may have a missing original. Only restore
        # its known local backup, never move a file named by an external receipt.
        backup = path.with_name(f".{path.stem}.{job_id[:12]}.source_backup{path.suffix}")
        if not path.exists() and _checked(backup).is_file():
            if _sha256_file(backup) != prepared["source_sha256"]:
                raise RuntimeError("Source backup has changed. Verify the recording.")
            _move_new(backup, path)
            return None
        replace = result.get("replaced_original", True)
        output = _checked(path if replace else _copy_path(path))
        if not output.is_file() or _sha256_file(output) != prepared["replacement_sha256"]:
            return None
        if not replace and _sha256_file(path) != prepared["source_sha256"]:
            raise RuntimeError("Source changed after compression")
        _, ffprobe = check_tools(self.executable)
        timing = _probe_packet_timing(output, ffprobe, timeout_sec=min(self.process_timeout_sec, 600.0))
        probe = _probe_video(output)
        _validate_preserved_video(prepared["before_probe"], probe)
        if result.get("before_packet_timing"):
            _validate_packet_timing(result["before_packet_timing"], timing, probe)
        result.update(
            status="passed", output_path=str(output), replaced_original=replace,
            after_probe=probe, after_packet_timing=timing, after_size_bytes=output.stat().st_size,
            recovered_after_process_interruption=True,
        )
        return result

    def _emit_progress(self, phase: str, **payload: Any) -> None:
        if not callable(self.progress_callback):
            return
        try:
            self.progress_callback({"phase": str(phase), **payload})
        except Exception as exc:
            print(f"[UICompression] 进度提示不可用，继续终端模式: {exc}")

    def _compress_one(
        self,
        path: Path,
        *,
        expected_identity: dict[str, Any],
        job_id: str,
        attempt_number: int,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        result: dict[str, Any] = {
            "path": str(path),
            "job_id": str(job_id),
            "attempt_number": int(attempt_number),
            "status": "failed",
            "started_at_utc": _utc_now(),
            "source_identity_at_enqueue": dict(expected_identity),
        }
        temporary = None
        try:
            if not path.is_absolute() or _job_id(expected_identity) != job_id:
                raise ValueError("Invalid video job identity")
            path = _ui_source(path, self.queue_path)
            if os.path.normcase(str(path)) != expected_identity.get("resolved_path"):
                raise ValueError("UI recording path changed since enqueue")
            recovered = self._recover_output(path, job_id)
            if recovered is not None:
                result.update(recovered, path=str(path), job_id=job_id, attempt_number=attempt_number)
                metadata_error = self._update_metadata(path, result)
                if metadata_error:
                    result["metadata_update_error"] = metadata_error
                return result
            if not path.is_file():
                raise FileNotFoundError(f"UI video not found: {path}")
            actual_identity = _source_identity(path)
            if actual_identity != expected_identity:
                raise RuntimeError(
                    "source identity changed since enqueue; refusing replacement"
                )
            output = _checked(path if self.replace_original else _copy_path(path))
            if not self.replace_original and output.exists():
                raise FileExistsError(f"Keep the existing copy or move it before retrying: {output}")
            executable, ffprobe = check_tools(self.executable)

            before_packet_timing = _probe_packet_timing(
                path, ffprobe, timeout_sec=min(self.process_timeout_sec, 600.0)
            )
            before = _probe_video(path)
            before_size = path.stat().st_size
            source_hash = _sha256_file(path)
            temporary = path.with_name(f".{uuid4().hex}.ui_h264_tmp.mp4")
            command = [
                executable,
                "-n",
                "-nostdin",
                "-xerror",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                self.preset,
                "-crf",
                str(self.crf),
                "-threads",
                str(self.threads),
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(temporary),
            ]
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
                timeout=self.process_timeout_sec,
                creationflags=_HIDDEN,
            )
            _checked(temporary)
            after = _probe_video(temporary)
            after_packet_timing = _probe_packet_timing(
                temporary, ffprobe, timeout_sec=min(self.process_timeout_sec, 600.0)
            )
            _validate_preserved_video(before, after)
            _validate_packet_timing(before_packet_timing, after_packet_timing, before)
            replacement_hash = _sha256_file(temporary)
            prepared_result = {
                **result,
                "codec": "h264",
                "output_path": str(output),
                "replaced_original": self.replace_original,
                "crf": self.crf,
                "preset": self.preset,
                "threads": self.threads,
                "before_size_bytes": before_size,
                "source_sha256": source_hash,
                "replacement_sha256": replacement_hash,
                "before_probe": before,
                "after_probe": after,
                "before_packet_timing": before_packet_timing,
                "after_packet_timing": after_packet_timing,
            }
            if self.queue_path is not None:
                _write_json_atomic(
                    self._prepared_receipt_path(job_id),
                    {
                        "schema_version": QUEUE_SCHEMA_VERSION,
                        "phase": "replacement_prepared",
                        "job_id": job_id,
                        "source_sha256": source_hash,
                        "replacement_sha256": replacement_hash,
                        "before_probe": before,
                        "after_probe": after,
                        "result": prepared_result,
                    },
                )
            _ui_source(path, self.queue_path)
            if _source_identity(path) != expected_identity or _sha256_file(path) != source_hash:
                raise RuntimeError("source changed during encode; refusing promotion")
            after_size = _checked(temporary).stat().st_size
            if self.replace_original:
                os.replace(temporary, path)
            else:
                _move_new(temporary, output)
            temporary = None
            result.update(
                {
                    **prepared_result,
                    "status": "passed",
                    "after_size_bytes": after_size,
                    "compression_ratio": (
                        round(after_size / before_size, 6) if before_size else None
                    ),
                }
            )
            metadata_error = self._update_metadata(path, result)
            if metadata_error:
                result["metadata_update_error"] = metadata_error
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                result["error"] += f" {str(exc.stderr).strip()[-500:]}"
            print(f"[UICompression] 压缩失败，保留原文件 {path.name}: {exc}")
        finally:
            if temporary is not None:
                try:
                    _checked(temporary).unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
            result["runtime_sec"] = round(time.perf_counter() - started, 6)
            result["completed_at_utc"] = _utc_now()
            self._write_result_receipts(job_id, attempt_number, result)
        return result

    def _write_result_receipts(
        self, job_id: str, attempt_number: int, result: dict[str, Any]
    ) -> None:
        if self.queue_path is None:
            return
        receipt_dir = _checked(self._receipt_dir())
        receipt_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": QUEUE_SCHEMA_VERSION,
            "job_id": job_id,
            "attempt_number": int(attempt_number),
            "result": dict(result),
        }
        _write_json_atomic(receipt_dir / f"{job_id}.json", payload)
        _write_json_atomic(
            receipt_dir / f"{job_id}.attempt_{attempt_number:04d}.json", payload
        )

    @staticmethod
    def _update_metadata(path: Path, compression: dict[str, Any]) -> str:
        metadata_path = path.with_suffix(".metadata.json")
        if not metadata_path.is_file():
            return ""
        try:
            with _checked(metadata_path).open("r", encoding="utf-8-sig") as handle:
                metadata = json.load(handle)
            metadata["independent_ui_video_postprocessing"] = dict(compression)
            # Keep the legacy key readable for downstream consumers.
            metadata["post_session_ui_compression"] = dict(compression)
            _write_json_atomic(metadata_path, metadata)
            return ""
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            print(f"[UICompression] metadata 更新失败，视频仍有效: {message}")
            return message

    def _load_queue_unlocked(self) -> dict[str, Any]:
        assert self.queue_path is not None
        if not _checked(self.queue_path).is_file():
            return {
                "schema_version": QUEUE_SCHEMA_VERSION,
                "created_at_utc": _utc_now(),
                "updated_at_utc": _utc_now(),
                "jobs": [],
            }
        manifest = json.loads(self.queue_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != QUEUE_SCHEMA_VERSION:
            raise ValueError(f"unsupported UI-video queue schema: {self.queue_path}")
        legacy_jobs = manifest.get("jobs", [])
        if not isinstance(legacy_jobs, list):
            raise ValueError(f"invalid UI-video queue jobs: {self.queue_path}")
        jobs_by_id = {
            str(job.get("job_id") or ""): dict(job)
            for job in legacy_jobs
            if str(job.get("job_id") or "")
        }
        if self._job_dir().is_dir():
            for path in sorted(self._job_dir().glob("*.json")):
                job = json.loads(_checked(path).read_text(encoding="utf-8"))
                job_id = str(job.get("job_id") or "")
                if path.stem != job_id or job.get("schema_version") != QUEUE_SCHEMA_VERSION:
                    raise ValueError(f"invalid UI-video spool job: {path}")
                jobs_by_id[job_id] = job
        for job_id in jobs_by_id:
            _validate_job_id(job_id)
        return {**manifest, "jobs": list(jobs_by_id.values())}

    def _write_queue_unlocked(self, queue: dict[str, Any]) -> None:
        assert self.queue_path is not None
        self._ensure_queue_manifest_unlocked()
        for job in queue.get("jobs", []):
            job["schema_version"] = QUEUE_SCHEMA_VERSION
            _write_json_atomic(self._job_path(str(job["job_id"])), job)

    def _ensure_queue_manifest_unlocked(self) -> None:
        assert self.queue_path is not None
        if _checked(self.queue_path).is_file():
            manifest = json.loads(self.queue_path.read_text(encoding="utf-8"))
            if manifest.get("schema_version") != QUEUE_SCHEMA_VERSION:
                raise ValueError(f"unsupported UI-video queue schema: {self.queue_path}")
            if manifest.get("storage") == "per_job_spool_v1":
                self._job_dir().mkdir(parents=True, exist_ok=True)
                return
            # One-time conversion of the short-lived embedded-json queue format.
            legacy_jobs = self._load_queue_unlocked()["jobs"]
            self._job_dir().mkdir(parents=True, exist_ok=True)
            for job in legacy_jobs:
                job["schema_version"] = QUEUE_SCHEMA_VERSION
                _write_json_atomic(self._job_path(str(job["job_id"])), job)
        else:
            self._job_dir().mkdir(parents=True, exist_ok=True)
            manifest = {"created_at_utc": _utc_now()}
        _write_json_atomic(
            self.queue_path,
            {
                "schema_version": QUEUE_SCHEMA_VERSION,
                "storage": "per_job_spool_v1",
                "job_directory": self._job_dir().name,
                "created_at_utc": str(manifest.get("created_at_utc") or _utc_now()),
            },
        )

    def _job_dir(self) -> Path:
        assert self.queue_path is not None
        return _checked(self.queue_path.with_name(self.queue_path.name + ".jobs"))

    def _job_path(self, job_id: str) -> Path:
        _validate_job_id(job_id)
        return self._job_dir() / f"{job_id}.json"

    def _queue_lock_path(self) -> Path:
        assert self.queue_path is not None
        return self.queue_path.with_name(self.queue_path.name + ".lock")

    def _processor_lock_path(self) -> Path:
        assert self.queue_path is not None
        return self.queue_path.with_name(self.queue_path.name + ".processor.lock")

    def _receipt_dir(self) -> Path:
        assert self.queue_path is not None
        return self.queue_path.parent / "ui_video_postprocessing_receipts"

    def _prepared_receipt_path(self, job_id: str) -> Path:
        if self.queue_path is None:
            return Path(os.devnull)
        return self._receipt_dir() / f"{job_id}.prepared.json"


def _validate_job_id(job_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", job_id):
        raise ValueError("Invalid UI video job ID")


def _copy_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}_H264.mp4")


def _move_new(source: Path, output: Path) -> None:
    """Publish without replacing any existing destination."""
    if os.name == "nt":
        os.rename(source, output)
    else:
        os.link(source, output)
        source.unlink()


def _find_job(queue: dict[str, Any], job_id: str) -> dict[str, Any] | None:
    for job in queue.get("jobs", []):
        if str(job.get("job_id") or "") == str(job_id):
            return job
    return None


def _source_identity(path: Path) -> dict[str, Any]:
    resolved = path.resolve(strict=True)
    stat = resolved.stat()
    return {
        "resolved_path": os.path.normcase(str(resolved)),
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _job_id(identity: dict[str, Any]) -> str:
    payload = json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_ffprobe(ffmpeg_executable: str) -> str:
    ffmpeg_path = Path(ffmpeg_executable)
    sibling_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    sibling = ffmpeg_path.with_name(sibling_name)
    if sibling.is_file():
        return str(sibling)
    executable = shutil.which("ffprobe")
    if executable is None:
        raise FileNotFoundError("ffprobe not found; timing verification is required")
    return executable


def _probe_packet_timing(
    path: Path, ffprobe_executable: str, *, timeout_sec: float
) -> dict[str, Any]:
    command = [
        ffprobe_executable,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        "mov",
        "-show_entries",
        "frame=best_effort_timestamp_time,pkt_duration_time,duration_time:stream=codec_name,codec_type",
        "-of",
        "csv=p=1",
        str(path),
    ]
    completed = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        creationflags=_HIDDEN,
        timeout=max(1.0, float(timeout_sec)),
    )
    if completed.stderr.strip():
        raise RuntimeError(f"Video decoding error: {completed.stderr.strip()[-500:]}")
    pts_values: list[float] = []
    duration_values: list[float] = []
    streams = []
    for raw_line in completed.stdout.splitlines():
        columns = [item.strip() for item in raw_line.split(",")]
        if columns[0] == "stream":
            streams.append(columns[1:3])
        if columns[0] != "frame" or len(columns) < 2 or columns[1] in ("", "N/A"):
            continue
        pts_values.append(float(columns[1]))
        if len(columns) > 2 and columns[2] not in ("", "N/A"):
            duration_values.append(float(columns[2]))
    if len(streams) != 1 or streams[0][-1:] != ["video"]:
        raise RuntimeError("UI recordings must contain exactly one video stream and no other streams")
    if not pts_values:
        raise RuntimeError(f"ffprobe returned no video presentation timestamps: {path}")
    monotonic = all(
        current + 1e-9 >= previous
        for previous, current in zip(pts_values, pts_values[1:])
    )
    return {
        "codec": streams[0][0],
        "packet_count": len(pts_values),
        "first_pts_sec": pts_values[0],
        "last_pts_sec": pts_values[-1],
        "duration_sum_sec": round(sum(duration_values), 9),
        "pts_monotonic": monotonic,
        "pts_sequence_sha256": hashlib.sha256(
            "\n".join(f"{value:.9f}" for value in pts_values).encode("ascii")
        ).hexdigest(),
    }


def _validate_packet_timing(
    before: dict[str, Any], after: dict[str, Any], video_probe: dict[str, Any]
) -> None:
    if after.get("codec") != "h264":
        raise RuntimeError("Encoded video is not H.264")
    if not bool(before.get("pts_monotonic")) or not bool(after.get("pts_monotonic")):
        raise RuntimeError("video presentation timestamps are not monotonic")
    if int(before.get("packet_count") or 0) != int(after.get("packet_count") or 0):
        raise RuntimeError(
            f"packet count changed: {before.get('packet_count')} -> {after.get('packet_count')}"
        )
    if int(before["packet_count"]) != int(video_probe["frame_count"]):
        raise RuntimeError("Decoded frame count differs from the recording")
    if before.get("pts_sequence_sha256") != after.get("pts_sequence_sha256"):
        raise RuntimeError("Frame presentation timestamps changed")
    tolerance = max(0.002, 1.0 / max(float(video_probe.get("fps") or 0.0), 1.0))
    for field in ("first_pts_sec", "last_pts_sec", "duration_sum_sec"):
        if abs(float(after.get(field) or 0.0) - float(before.get(field) or 0.0)) > tolerance:
            raise RuntimeError(
                f"packet timing changed for {field}: {before.get(field)} -> {after.get(field)}"
            )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    _checked(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _exclusive_file_lock(path: Path) -> Iterator[None]:
    """Cross-process one-byte lock; the OS releases it after a crash."""

    _checked(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"UI-video postprocessing queue is busy: {path}") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _probe_video(path: Path) -> dict[str, Any]:
    capture = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    try:
        if not capture.isOpened():
            raise RuntimeError(f"video is not decodable: {path}")
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(round(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0))
        width = int(round(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0.0))
        height = int(round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0.0))
        if min(fps, frame_count, width, height) <= 0:
            raise RuntimeError(f"Video has incomplete stream information: {path}")
        return {
            "fps": fps,
            "frame_count": frame_count,
            "width": width,
            "height": height,
            "duration_sec": frame_count / fps if fps > 0 else 0.0,
        }
    finally:
        capture.release()


def _validate_preserved_video(before: dict[str, Any], after: dict[str, Any]) -> None:
    if int(after["frame_count"]) != int(before["frame_count"]):
        raise RuntimeError(
            f"frame count changed: {before['frame_count']} -> {after['frame_count']}"
        )
    if (int(after["width"]), int(after["height"])) != (
        int(before["width"]),
        int(before["height"]),
    ):
        raise RuntimeError("frame dimensions changed")
    fps_tolerance = max(0.001, float(before["fps"]) * 0.001)
    if abs(float(after["fps"]) - float(before["fps"])) > fps_tolerance:
        raise RuntimeError(f"FPS changed: {before['fps']} -> {after['fps']}")
    duration_tolerance = max(0.05, 1.0 / max(float(before["fps"]), 1.0))
    if abs(float(after["duration_sec"]) - float(before["duration_sec"])) > duration_tolerance:
        raise RuntimeError(
            "duration changed: "
            f"{before['duration_sec']} -> {after['duration_sec']}"
        )
