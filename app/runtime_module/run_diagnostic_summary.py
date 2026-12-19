"""Per-activity diagnostic summaries, written only by the existing trace worker."""
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4
import zipfile


def update_diagnostics(directory, manifest, record, cache, write_json):
    kind = record['kind']
    activity_id = record.get('activity_id', '')
    payload = record.get('payload') or {}
    event = record.get('event', '')
    is_device = kind == 'event' and event == 'device_diagnostic'
    if not activity_id:
        if is_device:
            report = dict(payload['report'], association='standalone', activity_id='',
                          session_id=manifest['session_id'])
            write_json(directory / 'diagnostics' / f'device_check_{record["sequence"]:08d}.json', report)
        return False
    activity = manifest['activities'].get(activity_id)
    if activity is None or kind not in {'begin', 'bind', 'finish', 'event'}:
        return False
    if kind == 'event' and event not in {'health_sample', 'fault_changed', 'device_diagnostic'}:
        return False
    summary = cache.setdefault(activity_id, {
        'schema_version': 'run-diagnostics-v1', 'tool': 'Run diagnostics',
        'created_at': datetime.fromtimestamp(record['timestamp_utc_ns'] / 1e9, timezone.utc).isoformat(),
        'session_id': manifest['session_id'], 'activity_id': activity_id,
        'activity_type': activity['activity_type'], 'fault_history': {},
        'health_sample_count': 0, 'device_reports': [],
    })
    summary.update(identities=dict(activity['identities']), status=activity['state'],
                   last_saved_event=record['sequence'], updated_utc_ns=record['timestamp_utc_ns'])
    evidence = manifest.get('evidence', {})
    summary['recording_evidence'] = {
        'state': 'partial' if evidence.get('errors') or evidence.get('rejected') else 'saved_through_event',
        'session_errors': list(evidence.get('errors', [])),
        'session_rejected_events': evidence.get('rejected', 0),
    }
    if event == 'health_sample':
        summary['health_sample_count'] += 1
        summary['latest_health'] = payload.get('status', {})
    if event in {'health_sample', 'fault_changed'}:
        faults = payload.get('faults', payload.get('status', {}).get('faults', []))
        summary['active_faults'] = faults
        for fault in faults:
            if isinstance(fault, dict):
                key = str(fault.get('fault_id') or (str(fault.get('source')) + ':' + str(fault.get('code'))))
                summary['fault_history'][key] = fault
    if is_device:
        ref = f'activities/{activity_id}/device_check_{record["sequence"]:08d}.json'
        report = dict(payload['report'], association='run', activity_id=activity_id,
                      session_id=manifest['session_id'], identities=dict(activity['identities']))
        write_json(directory / ref, report)
        summary['device_reports'].append(ref)
    if kind == 'finish':
        summary['terminal_evidence'] = record.get('evidence', {})
        summary['ended_utc_ns'] = record['timestamp_utc_ns']
    summary['persistence'] = 'Saved through this event; later queued events may not yet be on disk.'
    write_json(directory / 'activities' / activity_id / 'diagnostics.json', summary)
    return kind in {'begin', 'bind', 'finish'} or event in {'health_sample', 'fault_changed', 'device_diagnostic'}


def read_diagnostic_report(path):
    """Include later session saving failures without rewriting retained reports."""
    path = Path(path)
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or not all(k in value for k in ('tool', 'status', 'created_at')):
        raise ValueError('invalid diagnostic report')
    if value.get('schema_version') == 'run-diagnostics-v1':
        session_path = path.parents[2] / 'session.json'
        if session_path.exists():
            session = json.loads(session_path.read_text(encoding='utf-8'))
            if not isinstance(session, dict) or not isinstance(session.get('evidence', {}), dict):
                raise ValueError('invalid session diagnostic evidence')
            evidence = session.get('evidence', {})
            errors = evidence.get('errors', [])
            rejected = evidence.get('rejected', 0)
            if (not isinstance(errors, list) or not all(isinstance(error, str) for error in errors)
                    or type(rejected) is not int or rejected < 0):
                raise ValueError('invalid session diagnostic saving status')
            if errors or rejected:
                retained = value.setdefault('recording_evidence', {})
                if (not isinstance(retained, dict)
                        or not isinstance(retained.get('session_errors', []), list)
                        or not all(isinstance(error, str) for error in retained.get('session_errors', []))
                        or type(retained.get('session_rejected_events', 0)) is not int):
                    raise ValueError('invalid retained diagnostic saving status')
                retained['state'] = 'partial'
                retained['session_errors'] = list(dict.fromkeys(
                    [*retained.get('session_errors', []), *errors]))
                retained['session_rejected_events'] = max(retained.get('session_rejected_events', 0), rejected)
    return value


def list_diagnostic_reports(device_root, trace_root=None):
    paths = list(Path(device_root).glob('device_check_*.json')) if device_root else []
    if trace_root:
        sessions = Path(trace_root) / 'sessions'
        paths += list(sessions.glob('*/activities/*/diagnostics.json'))
        paths += list(sessions.glob('*/diagnostics/device_check_*.json'))
    records, failures = [], []
    for path in paths:
        try:
            value = read_diagnostic_report(path)
            records.append((path, value))
        except (OSError, ValueError) as exc:
            failures.append(f'{path.name}: {exc}')
    records.sort(key=lambda item: str(item[1]['created_at']), reverse=True)
    return records, failures


def export_diagnostic_report(source, destination):
    """Export one retained run, without reading any referenced scientific data."""
    source, destination = Path(source), Path(destination)
    value = read_diagnostic_report(source)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / ('diagnostics_' + uuid4().hex + '.zip')
    temporary = target.with_suffix('.zip.partial')
    created = False
    try:
        with temporary.open('xb') as archive:
            created = True
            with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr('report.json', json.dumps(value, indent=2, ensure_ascii=False))
                if value.get('schema_version') == 'run-diagnostics-v1':
                    session_dir = source.parents[2]
                    aid = value['activity_id']
                    with bundle.open('events.jsonl', 'w') as output:
                        with (session_dir / 'events.jsonl').open('r', encoding='utf-8') as events:
                            for line in events:
                                try:
                                    row = json.loads(line)
                                except ValueError:
                                    # The tail may be interrupted or currently being written.
                                    continue
                                if row.get('activity_id') == aid and row.get('sequence', 0) <= value['last_saved_event']:
                                    output.write(line.encode('utf-8'))
                    for ref in value.get('device_reports', []):
                        path = (session_dir / ref).resolve()
                        if not path.is_relative_to(source.parent.resolve()):
                            raise ValueError('Device report must belong to the selected activity')
                        bundle.write(path, 'device_reports/' + path.name)
        temporary.replace(target)
    except Exception as exc:
        if created:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as cleanup_error:
                exc.add_note(f'Incomplete diagnostic export retained at {temporary}: {cleanup_error}')
        raise
    return target
