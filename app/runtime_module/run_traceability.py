"""Bounded, observational run trace. Never owns hardware or scientific data.

All storage and source inventory work belongs to one worker. Public submissions
detach small payloads and never wait for disk; failure is visible in status().
An accepted event is queued, not a promise of durable persistence.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import queue
import sys
import threading
import time
import traceback
from typing import Any
from uuid import uuid4
import zipfile

from config.product_version import PRODUCT_VERSION
from runtime_module.runtime_diagnostic_sidecar import _normalize_payload


SCHEMA = 'run-trace-v1'


def configured_root(settings_root: Path) -> Path:
    path = settings_root / 'run_trace_preferences.json'
    try:
        value = json.loads(path.read_text(encoding='utf-8')).get('root', '')
        if value:
            from config.user_storage import writable_path
            return writable_path(Path(value).expanduser())
    except (OSError, ValueError, AttributeError):
        pass
    import db_projects
    if db_projects.active and settings_root == db_projects.active/"settings":
        return db_projects.active/"run_records"
    return settings_root / 'run_records' 


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers may briefly deny replacement. All callers run this on
        # storage workers; a bounded retry neither blocks Live nor hides failure.
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(.02 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def software_identity(app_root: Path, builds_root: Path) -> dict:
    """Archive project source once by content; no COMPONENT import or admission gate."""
    excluded = {'__pycache__', 'external_adapters'}
    source: list[tuple[str, bytes]] = []
    for path in sorted(app_root.rglob('*.py')):
        if not excluded.intersection(path.relative_to(app_root).parts):
            source.append((path.relative_to(app_root).as_posix(), path.read_bytes()))
    entry = app_root.parent / 'main.py'
    if entry.is_file():
        source.append(('../main.py', entry.read_bytes()))
    digest = hashlib.sha256()
    for name, data in source:
        digest.update(name.encode() + b'\0' + data + b'\0')
    build_id = digest.hexdigest()
    directory = builds_root / build_id
    directory.mkdir(parents=True, exist_ok=True)
    versions = {}
    for package in ('PySide6', 'numpy', 'opencv-python', 'scipy'):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = 'unknown'
    identity = dict(build_id=build_id, product_version=PRODUCT_VERSION,
        source_scope='project Python source, excludes vendor COMPONENTs and external adapters',
        identity_level='startup_disk_source_snapshot_not_memory_image',
        source_file_count=len(source), python=sys.version, platform=platform.platform(),
        installed_distribution_versions=versions,
        limits='Runtime imports, native libraries, assets and environment are recorded separately; this is not a reproducible environment archive.')
    archive = directory / 'project_source.zip'
    if not archive.exists():
        temp = directory / (uuid4().hex + '.zip')
        try:
            with zipfile.ZipFile(temp, 'x', zipfile.ZIP_DEFLATED) as bundle:
                for name, data in source:
                    bundle.writestr('entry/main.py' if name.startswith('../') else 'app/' + name, data)
            os.replace(temp, archive)
        finally:
            temp.unlink(missing_ok=True)
    # Per-session environment is retained even when identical source has existed.
    if not (directory / 'software.json').exists():
        atomic_json(directory / 'software.json', identity)
    return identity


def loaded_device_identity(device: Any, selection: Any = None) -> dict:
    """Inspect existing objects only. No describe/read/version COMPONENT calls here."""
    if device is None:
        return {'state': 'not_loaded'}
    cls = type(device)
    module = sys.modules.get(cls.__module__)
    result = dict(adapter_class=cls.__module__ + '.' + cls.__qualname__,
        implementation_file=str(getattr(module, '__file__', '') or 'unknown'),
        component=getattr(device, 'component_load_info', None) or {'state': 'not_reported'},
        selected_adapter=str(getattr(selection, 'adapter_id', '') or 'unknown'),
        selected_component_path=str(getattr(selection, 'component_path', '') or ''))
    return result


class RunTrace:
    def __init__(self, root: Path, app_root: Path, *, queue_capacity: int = 512):
        self.root = Path(root).resolve()
        self.session_id = 'SESSION_' + time.strftime('%Y%m%dT%H%M%S') + '_' + uuid4().hex[:12]
        self.directory = self.root / 'sessions' / self.session_id
        self._queue: queue.Queue = queue.Queue(maxsize=queue_capacity)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._sequence = 0
        self._written = 0
        self._rejected = 0
        self._errors: list[str] = []
        self._closed = False
        self._accepting = True
        self._outcome = 'unknown'
        self._build_id = ''
        self._diagnostic_summaries = {}
        self._app_root = Path(app_root)
        self._started_utc_ns = time.time_ns()
        self._started_monotonic_ns = time.monotonic_ns()
        self._thread = threading.Thread(target=self._worker, name='RunTraceWriter', daemon=True)
        self._thread.start()

    def _error(self, text: str) -> None:
        with self._lock:
            if text not in self._errors and len(self._errors) < 20:
                self._errors.append(text)

    def mark_incomplete(self, reason: str) -> None:
        self._error(reason)

    def _offer(self, kind: str, **payload: Any) -> bool:
        try:
            detached = _normalize_payload(payload, remaining_nodes=[16384])
            with self._lock:
                if not self._accepting:
                    self._rejected += 1
                    return False
                self._sequence += 1
                record = dict(schema_version=SCHEMA, session_id=self.session_id,
                    sequence=self._sequence, timestamp_utc_ns=time.time_ns(),
                    timestamp_monotonic_ns=time.monotonic_ns(), kind=kind, **detached)
                self._queue.put_nowait(record)
            return True
        except Exception as exc:
            with self._lock:
                self._rejected += 1
            self._error(f'{type(exc).__name__}: {exc}' or 'queue full')
            return False

    def event(self, source: str, event: str, *, activity_id: str = '', **payload: Any) -> bool:
        return self._offer('event', source=source, event=event, activity_id=activity_id, payload=payload)

    def begin(self, kind: str, *, identities: dict | None = None, parent_id: str = '') -> str:
        activity_id = kind.upper() + '_' + uuid4().hex[:16]
        self._offer('begin', activity_id=activity_id, activity_type=kind,
                    identities=identities or {}, parent_id=parent_id)
        return activity_id

    def bind(self, activity_id: str, **identities: Any) -> bool:
        return self._offer('bind', activity_id=activity_id, identities=identities)

    def snapshot(self, activity_id: str, name: str, payload: Any) -> bool:
        return self._offer('snapshot', activity_id=activity_id, name=name, payload=payload)

    def artifact(self, activity_id: str, path: str | Path, *, role: str,
                 producer_state: str = 'unconfirmed') -> bool:
        return self._offer('artifact', activity_id=activity_id, path=str(path),
            role=role, producer_state=producer_state)

    def finish(self, activity_id: str, *, outcome: str, evidence: dict) -> bool:
        return self._offer('finish', activity_id=activity_id, outcome=outcome, evidence=evidence)

    def status(self) -> dict:
        with self._lock:
            return dict(session_id=self.session_id, root=str(self.root), build_id=self._build_id,
                offered=self._sequence, written=self._written, rejected=self._rejected,
                queue_depth=self._queue.qsize(), errors=list(self._errors), closed=self._closed,
                evidence_state='partial' if self._errors or self._rejected else 'closed' if self._closed else 'recording')

    def close(self, outcome: str = 'application_closed', *, timeout: float = 2.0) -> bool:
        with self._lock:
            if self._closed:
                return True
            self._accepting = False
            self._outcome = outcome
        self._stop.set()
        self._thread.join(timeout=max(0, timeout))
        if self._thread.is_alive():
            self._error('writer_close_timeout')
            return False
        return self._closed

    def _worker(self) -> None:
        manifest: dict[str, Any] = dict(schema_version=SCHEMA, session_id=self.session_id,
            started_utc_ns=self._started_utc_ns, started_monotonic_ns=self._started_monotonic_ns,
            process_id=os.getpid(), activities={}, state='open', software={})
        try:
            self.directory.mkdir(parents=True, exist_ok=False)
            atomic_json(self.directory / 'session.json', manifest)
            try:
                manifest['software'] = software_identity(self._app_root, self.root / 'builds')
                with self._lock:
                    self._build_id = manifest['software']['build_id']
            except Exception:
                self._error('software_identity_failed: ' + traceback.format_exc())
            atomic_json(self.directory / 'session.json', manifest)
            with (self.directory / 'events.jsonl').open('x', encoding='utf-8') as stream:
                while not self._stop.is_set() or not self._queue.empty():
                    try:
                        record = self._queue.get(timeout=.1)
                    except queue.Empty:
                        continue
                    try:
                        stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
                        stream.flush()
                        if record['kind'] in {'begin', 'bind', 'finish'} or record.get('event') in {'health_sample', 'fault_changed', 'device_diagnostic'}:
                            os.fsync(stream.fileno())
                        self._apply(manifest, record)
                        manifest['evidence'] = self.status()
                        from runtime_module.run_diagnostic_summary import update_diagnostics
                        update_diagnostics(self.directory, manifest, record, self._diagnostic_summaries, atomic_json)
                        with self._lock:
                            self._written += 1
                    except Exception:
                        self._error('trace_write_failed: ' + traceback.format_exc())
                    finally:
                        self._queue.task_done()
            # The event stream is closed and drained here. Publish that final
            # state in receipts; only acknowledge in memory after both writes.
            final_status = {**self.status(), 'closed': True}
            final_status['evidence_state'] = 'partial' if final_status['errors'] or final_status['rejected'] else 'closed'
            manifest.update(state=self._outcome, ended_utc_ns=time.time_ns(), evidence=final_status)
            atomic_json(self.directory / 'session.json', manifest)
            completion: dict[str, Any] = dict(schema_version=SCHEMA, outcome=self._outcome,
                ended_utc_ns=time.time_ns(), **final_status)
            completion['unclosed_activity_ids'] = [key for key, value in manifest['activities'].items()
                                                   if value['state'] == 'open']
            completion['evidence_state'] = 'partial' if (
                completion['errors'] or completion['rejected'] or completion['unclosed_activity_ids']) else 'complete'
            atomic_json(self.directory / 'completion.json', completion)
            with self._lock:
                self._closed = True
        except Exception:
            self._error('trace_worker_failed: ' + traceback.format_exc())

    def _apply(self, manifest: dict, record: dict) -> None:
        kind = record['kind']
        if kind == 'event':
            return
        activity_id = record['activity_id']
        activities = manifest['activities']
        if kind == 'begin':
            activities[activity_id] = dict(activity_id=activity_id, activity_type=record['activity_type'],
                parent_id=record['parent_id'], identities=record['identities'],
                started_utc_ns=record['timestamp_utc_ns'], state='open', snapshots=[], artifacts=[])
        else:
            activity = activities[activity_id]
            if kind == 'bind':
                activity['identities'].update(record['identities'])
            elif kind == 'snapshot':
                name = ''.join(c if c.isalnum() or c in '_-' else '_' for c in record['name'])
                ref = f'activities/{activity_id}/{record["sequence"]:08d}_{name}.json'
                atomic_json(self.directory / ref, {'captured_utc_ns': record['timestamp_utc_ns'], 'payload': record['payload']})
                activity['snapshots'].append(dict(name=record['name'], path=ref))
            elif kind == 'artifact':
                path = Path(record['path']).resolve()
                row = dict(path=str(path), role=record['role'], producer_state=record['producer_state'])
                output_root = activity['identities'].get('output_root')
                if output_root:
                    root = Path(output_root).resolve()
                    if path.is_relative_to(root):
                        row.update(root=str(root), relative_path=path.relative_to(root).as_posix())
                if row not in activity['artifacts']:
                    activity['artifacts'].append(row)
            elif kind == 'finish':
                activity.update(state=record['outcome'], ended_utc_ns=record['timestamp_utc_ns'],
                    terminal_evidence=record['evidence'])
        manifest['evidence'] = self.status()
        atomic_json(self.directory / 'session.json', manifest)


def notify(observer: Any, event: str, payload: dict) -> None:
    """Observational hooks cannot turn an accepted zero into a control failure."""
    if observer is not None:
        try:
            observer(event, payload)
        except Exception:
            # RunTrace reports its own failures. Third-party observers are isolated.
            import logging
            logging.getLogger(__name__).exception('Run trace observer failed')
