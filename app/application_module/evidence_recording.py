"""Shared ownership and finalization for videos that are not scientific points."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from contracts_module.recording_selection import RecordingSelection
from data_module.point_layout import write_json
from runtime_module.video_recording_policy import recording_health_failure


class EvidenceRecording:
    def __init__(self, root, ui, raw, start_selected, *, clock=time.monotonic, clock_ns=time.monotonic_ns):
        self.root = Path(root)
        self.recorders = {'ui': ui, 'raw': raw}
        self.start_selected = start_selected
        self.clock = clock
        self.clock_ns = clock_ns
        self.owned = False
        self.selection = RecordingSelection(False, False)
        self.document: dict[str, Any] = {}
        self.path: Path | None = None
        self.stop_started = None

    def begin(self, folder, selection, evidence, *, attach=None):
        if self.owned:
            raise RuntimeError('Previous evidence recording still owns the recorders')
        if any(r.is_recording or getattr(r, 'writer', None) is not None for r in self.recorders.values()):
            raise RuntimeError('Another recording still owns the recorders')
        folder.mkdir(parents=True, exist_ok=False)
        manifest = folder / 'recording.json'
        self.path = manifest
        self.selection = selection
        self.document = dict(evidence, recording_streams=selection.to_dict(), state='starting',
            requested_utc=datetime.now(timezone.utc).isoformat(), requested_monotonic_ns=self.clock_ns(),
            streams={key: dict(requested=getattr(selection, key), file=None,
                               state='pending' if getattr(selection, key) else 'not_requested')
                     for key in ('ui', 'raw')})
        write_json(self.path, self.document)
        if attach is not None:
            attach(manifest.relative_to(self.root).as_posix())
        self.owned = True
        self.stop_started = None
        try:
            if selection.ui or selection.raw:
                self.start_selected(folder, selection, dict(self.document))
            self.document['state'] = 'recording' if selection.ui or selection.raw else 'not_requested'
            write_json(self.path, self.document)
        except Exception as exc:
            self.document.update(state='start_failed', failure=f'{type(exc).__name__}: {exc}')
            # The caller must request zero before cleanup or persistence retries.
            raise

    def boundary(self, event, payload):
        self.document.setdefault('boundaries', []).append(dict(event=event,
            monotonic_ns=self.clock_ns(), **payload))
        if self.path is not None:
            write_json(self.path, self.document)

    def health(self, status):
        if not self.owned or not (self.selection.ui or self.selection.raw):
            return ''
        if self.stop_started is not None:
            return next((key + '_recording_failure' for key in ('ui', 'raw')
                         if getattr(self.selection, key) and status.get(key + '_failed')), '')
        return recording_health_failure(self.selection.policy, status, recording_expected_active=True)

    def request_stop(self, reason):
        if not self.owned:
            return
        self.document['stop_reason'] = reason
        if self.stop_started is None:
            self.stop_started = self.clock()
            self.document['stop_requested_monotonic_ns'] = self.clock_ns()
            self.document['stop_requested_utc'] = datetime.now(timezone.utc).isoformat()
        errors = []
        for stream, recorder in self.recorders.items():
            if getattr(self.selection, stream):
                try:
                    recorder.request_stop()
                except Exception as exc:
                    errors.append(f'{stream}: {type(exc).__name__}: {exc}')
        if errors:
            raise RuntimeError('; '.join(errors))

    def poll_stop(self):
        if not self.owned:
            return True
        ready = all(not getattr(self.selection, key) or value.stop_ready()
                    for key, value in self.recorders.items())
        if ready:
            self.stop(self.document.get('stop_reason', 'step_completed'))
            return True
        if self.stop_started is not None and self.clock() - self.stop_started >= 3.0:
            raise RuntimeError('Evidence video drain timed out; ownership retained for retry')
        return False

    def stop(self, reason='interrupted'):
        """Attempt both streams, retain ownership on any cleanup/evidence failure."""
        if not self.owned:
            return {}
        self.document['stop_reason'] = reason
        errors = []
        streams = self.document['streams']
        validation_errors = []
        for key, recorder in self.recorders.items():
            if not getattr(self.selection, key):
                streams[key] = dict(requested=False, file=None, state='not_requested')
                continue
            result = streams.setdefault(key, dict(requested=True, file=None))
            try:
                path = str(getattr(recorder, 'current_filepath', '') or '')
                if recorder.is_recording or getattr(recorder, 'writer', None) is not None:
                    final = recorder.stop()
                    if final:
                        path = str(Path(recorder.output_dir) / final)
                if path and Path(path).is_file() and self.path and Path(path).parent == self.path.parent:
                    result['file'] = Path(path).relative_to(self.root).as_posix()
                    result['companions'] = [p.relative_to(self.root).as_posix()
                        for suffix in ('.frames.csv', '.metadata.json')
                        if (p := Path(path).with_suffix(suffix)).is_file()]
                result['status'] = recorder.get_status()
                result['state'] = 'finalized' if result.get('file') else 'no_file'
                final_status = result['status'].get('last_recording_status') or result['status'].get('writer_status') or {}
                if (not result.get('file') or len(result.get('companions', [])) != 2
                        or final_status.get('recording_outcome') != 'completed'
                        or final_status.get('failed') or final_status.get('timeline_error_count', 0)
                        or final_status.get('written_count', 0) <= 0):
                    result['state'] = 'failed_or_incomplete'
                    validation_errors.append(key + ': recording or companion files did not finalize completely')
            except Exception as exc:
                errors.append(f'{key}: {type(exc).__name__}: {exc}')
                result['state'] = 'cleanup_pending'
        self.document.update(state='cleanup_pending' if errors else (
            'completed' if reason == 'step_completed' and not self.document.get('failure') and not validation_errors else 'interrupted'),
            ended_utc=datetime.now(timezone.utc).isoformat(), ended_monotonic_ns=self.clock_ns(),
            cleanup_errors=errors, validation_errors=validation_errors,
            drain_elapsed_sec=(None if self.stop_started is None else max(0.0, self.clock()-self.stop_started)))
        if self.path is None:
            raise RuntimeError('Evidence recording has no manifest path')
        write_json(self.path, self.document)
        if errors:
            raise RuntimeError('; '.join(errors))
        self.owned = False
        if validation_errors and reason == 'step_completed':
            raise RuntimeError('; '.join(validation_errors))
        return {'scope': self.document.get('recording_scope', 'initialization'),
                'manifest_ref': self.path.relative_to(self.root).as_posix(), 'paths': [str(self.root / s['file'])
                for s in streams.values() if s.get('file')],
                'ui_status': streams.get('ui'), 'raw_status': streams.get('raw')}
