"""Pending stop reasons for one operator settings root, with explicit sources.

The dataset event remains authoritative. A small recovery journal preserves a
pending event even if its dataset is temporarily unavailable. No backup scan.
"""
from pathlib import Path
import json
import time
from runtime_module.run_traceability import atomic_json


class StopReasonGate:
    def __init__(self, settings_root):
        self.path = Path(settings_root) / 'pending_stop_reasons.json'
        self.entries = {}
        self.unsaved = {}
        self.load_error = ''
        try:
            self.reload()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.load_error = str(exc)

    def reload(self):
        self.load_error = 'Pending-stop recovery has not completed'
        if self.path.exists():
            value = json.loads(self.path.read_text(encoding='utf-8'))
            recovered = dict(value['events'])
            recovered.update(self.entries)
            recovered.update(self.unsaved)
            self.entries = recovered
        for event_id, entry in self.entries.items():
            if event_id in self.unsaved:
                continue
            source = Path(entry['source'])
            if source.is_file():
                record = json.loads(source.read_text(encoding='utf-8'))
                if record.get('event_id') != event_id:
                    raise ValueError('Emergency-stop source identity mismatch: ' + str(source))
                entry['record'] = record
        self.load_error = ''

    def include_dataset(self, output_root):
        directory = Path(output_root) / 'run_evidence' / 'emergency_stops'
        changed = False
        for source in sorted(directory.glob('*.json')):
            record = json.loads(source.read_text(encoding='utf-8'))
            if record.get('reason_state') != 'pending':
                continue
            event_id = str(record['event_id'])
            existing = self.entries.get(event_id)
            if existing and Path(existing['source']).resolve() != source.resolve():
                raise ValueError('Duplicate stop event identity at different sources: ' + event_id)
            if event_id in self.unsaved:
                continue
            self.entries[event_id] = {'source': str(source.resolve()), 'record': record}
            changed = True
        if changed:
            self._save_index()

    def _save_index(self):
        atomic_json(self.path, {'schema': 'pending-stop-reasons-v1', 'events': self.entries})

    def persist(self, record, source):
        event_id = str(record['event_id'])
        source = Path(source).resolve()
        # First save the pending recovery record; a crash during source write
        # must not erase the obligation. Recorded reasons only commit at source.
        entry = {'source': str(source), 'record': dict(record)}
        if record['reason_state'] == 'pending':
            self.entries[event_id] = entry
            self.unsaved[event_id] = entry
            try:
                self._save_index()
            except OSError:
                pass  # Still attempt the authoritative dataset event below.
        try:
            atomic_json(source, record)
        except OSError as exc:
            pending = self.entries[event_id]
            pending['record']['save_error'] = str(exc)
            self.unsaved[event_id] = pending
            try:
                self._save_index()
            except OSError:
                pass
            raise
        self.entries[event_id] = {'source': str(source), 'record': dict(record)}
        try:
            self._save_index()
        except OSError:
            self.unsaved[event_id] = self.entries[event_id]
            raise
        self.unsaved.pop(event_id, None)

    def pending(self):
        return [dict(entry['record'], source=entry['source'])
                for entry in self.entries.values() if entry['record'].get('reason_state') == 'pending']

    def submit(self, event_id, code, note):
        from runtime_module.live_flow_controller import EARLY_FINALIZE_TAGS
        code, note = str(code).strip(), str(note).strip()
        if code not in EARLY_FINALIZE_TAGS or (code == 'CUSTOM' and not note):
            raise ValueError('Select a reason; CUSTOM requires an operator note')
        entry = self.entries[event_id]
        record = dict(entry['record'])
        if record.get('reason_state') != 'pending':
            raise RuntimeError('This stop reason has already been recorded')
        record.update(reason_state='recorded', reason_code=code, operator_note=note,
                      recorded_wall_time=time.time())
        record.pop('save_error', None)
        self.persist(record, entry['source'])
        return record


def recording_busy(service):
    """Use current writer ownership, never a historical failure receipt."""
    for name in ('recorder_ui', 'recorder_raw'):
        recorder = getattr(service, name, None)
        if recorder is not None and (recorder.is_recording or getattr(recorder, 'writer', None) is not None):
            return True
    flow = getattr(service, 'flow', None)
    for name in ('initialization_recording', 'control_recording'):
        evidence = getattr(flow, name, None)
        if evidence is not None and evidence.owned and (evidence.selection.ui or evidence.selection.raw):
            return True
    return bool(getattr(service, '_recording_start_depth', 0))
