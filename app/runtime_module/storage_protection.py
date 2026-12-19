"""Engineering storage admission; no device commands or scientific decisions."""
from dataclasses import dataclass, asdict
from pathlib import Path
import json
import math
import os
import shutil
import time


class StorageWriteError(OSError, RuntimeError):
    """Persistence failed, independently of device communication."""


def atomic_document(path, value):
    import db_projects
    path = Path(path)
    if db_projects.active:
        try:
            db_projects.open_project(db_projects.active)
        except ValueError as exc:
            raise OSError(str(exc)) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.pending')
    # Retain an unsuccessful temporary: it may be the only recovery copy.
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


@dataclass(frozen=True)
class StorageLimits:
    warning_gib: float = 5.0
    stop_gib: float = 2.0
    check_sec: float = 2.0

    def validate(self):
        if not all(math.isfinite(v) for v in asdict(self).values()):
            raise ValueError('Storage limits must be finite numbers')
        if not 0 < self.stop_gib < self.warning_gib:
            raise ValueError('Require warning / start reserve > stop reserve > 0 GiB')
        if not 0 < self.check_sec <= 2.0:
            raise ValueError('Check interval must be greater than 0 and at most 2 seconds')
        return self


class StorageProtection:
    """One settings-root journal; an unclosed session requires explicit review.

    The active marker is saved *before* admission, so failing to write a later
    fault does not turn a restart into silent success. It is not a data backup.
    """
    def __init__(self, settings_root, *, disk_usage=shutil.disk_usage, clock=time.monotonic):
        self.root = Path(settings_root)
        self.path = self.root / 'storage_recovery.json'
        self.config_path = self.root / 'storage_protection.json'
        self.disk_usage, self.clock = disk_usage, clock
        self.limits = StorageLimits()
        self.record = {}
        self.error = ''
        self.session_owned = False
        self.last_check = None
        self.samples = []
        try:
            if self.config_path.exists():
                self.limits = StorageLimits(**json.loads(self.config_path.read_text(encoding='utf-8'))).validate()
            if self.path.exists():
                self.record = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(self.record, dict) or self.record.get('state') not in {'active', 'fault', 'closed', 'reviewed'}:
                    raise ValueError('Unrecognized storage recovery record')
        except (OSError, ValueError, TypeError) as exc:
            self.error = str(exc)

    @property
    def pending(self):
        return bool(self.error or self.record.get('state') in {'active', 'fault'})

    def save_limits(self, limits):
        limits.validate()
        atomic_document(self.config_path, asdict(limits))
        self.limits = limits

    def sample(self, paths):
        import db_projects
        if db_projects.active:
            db_projects.open_project(db_projects.active)
        samples, volumes = [], set()
        for text in paths:
            path = Path(text).resolve()
            while not path.exists() and path.parent != path:
                path = path.parent
            device = path.stat().st_dev
            if device in volumes:
                continue
            volumes.add(device)
            usage = self.disk_usage(path)
            samples.append({'path': str(path), 'free_bytes': int(usage.free), 'free_gib': usage.free / 2**30})
        if not samples:
            raise StorageWriteError('No output volume was supplied')
        self.samples = samples
        return samples

    def require_capacity(self, paths):
        try:
            samples = self.sample(paths)
        except (OSError, ValueError) as exc:
            raise StorageWriteError('Cannot inspect output capacity: ' + str(exc)) from exc
        if any(s['free_gib'] < self.limits.warning_gib for s in samples):
            raise StorageWriteError(f'New recording blocked: require at least {self.limits.warning_gib:g} GiB free on every output volume')
        return samples

    def admit_session(self, paths):
        if self.pending:
            raise StorageWriteError('Review the previous storage / unclosed-session record in Settings > Safety & Storage before starting Live')
        self.require_capacity(paths)
        record = {'state': 'active', 'started_at': time.time(), 'output_paths': [str(p) for p in paths], 'limits': asdict(self.limits)}
        if self.record:
            atomic_document(self.root / 'storage_history' / (str(time.time_ns()) + '.json'), self.record)
        atomic_document(self.path, record)
        self.record = record
        self.session_owned = True
        self.last_check = None

    def require_recording(self, paths):
        if self.error or self.record.get('state') == 'fault' or (self.pending and not self.session_owned):
            raise StorageWriteError('Storage recovery is pending; finish Live and review the retained evidence')
        self.require_capacity(paths)

    def monitor(self, paths):
        now = self.clock()
        if self.last_check is not None and now - self.last_check < self.limits.check_sec:
            return
        self.last_check = now
        try:
            samples = self.sample(paths)
        except (OSError, ValueError) as exc:
            raise StorageWriteError('Output capacity monitoring failed: ' + str(exc)) from exc
        if any(s['free_gib'] < self.limits.stop_gib for s in samples):
            raise StorageWriteError(f'Output space below {self.limits.stop_gib:g} GiB; acquisition must stop')

    def fault(self, error, **details):
        if self.record.get('state') == 'fault':
            return
        self.record.update(state='fault', fault_at=time.time(), reason=str(error), **details)
        try:
            atomic_document(self.path, self.record)
        except OSError as exc:
            self.error = 'Fault record not saved; active marker retained: ' + str(exc)

    def finish(self):
        if not self.session_owned:
            return  # A restarted viewer cannot close the previous session.
        self.session_owned = False
        if self.record.get('state') == 'active':
            record = dict(self.record, state='closed', closed_at=time.time())
            atomic_document(self.path, record)
            self.record = record

    def acknowledge(self):
        if self.session_owned:
            raise RuntimeError('Finish Live and release resources before reviewing recovery')
        if self.error and not self.record:
            raise RuntimeError('Recovery record cannot be read; preserve it for diagnosis: ' + self.error)
        self.require_capacity(self.record.get('output_paths', []))
        # Keep the previous record as history, never relabel its data as complete.
        record = dict(self.record, state='reviewed', previous_state=self.record.get('state'),
                      reviewed_at=time.time(), review_meaning='operator reviewed incomplete evidence; no data repaired')
        atomic_document(self.path, record)
        self.record, self.error = record, ''


def persist_recorder_metadata(recorder, path, payload):
    """Keep failed sidecar payload for explicit retry; encoding ownership is separate."""
    recorder.pending_metadata = (str(path), payload)
    try:
        atomic_document(path, payload)
    except OSError as exc:
        recorder.last_recording_status['metadata_error'] = str(exc)
        recorder.last_recording_status['metadata_saved'] = False
        raise StorageWriteError('Video stopped, metadata pending: ' + str(path) + ': ' + str(exc)) from exc
    recorder.pending_metadata = None
    recorder.last_recording_status['metadata_saved'] = True
    recorder.last_recording_status.pop('metadata_error', None)


def retry_recorder_metadata(recorder):
    pending = getattr(recorder, 'pending_metadata', None)
    if isinstance(pending, tuple) and len(pending) == 2:
        persist_recorder_metadata(recorder, *pending)
