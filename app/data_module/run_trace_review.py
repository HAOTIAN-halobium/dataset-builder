"""Read-only run projections and explicit, preview-first support exports."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any
from uuid import uuid4
from datetime import datetime, timezone

from runtime_module.adapter_diagnostics import redact


def display_state(value: str) -> str:
    return {
        'open': 'Running / no end record yet', 'recording': 'Recording',
        'application_closed': 'Application closed normally', 'event_loop_returned': 'Application exited',
        'application_exception': 'Application exited with an error', 'closed': 'Record closed',
        'operator_stop': 'Ended by operator', 'released': 'Devices released',
        'complete': 'Complete record', 'partial': 'Incomplete record',
        'unfinished_or_unknown': 'Unfinished or end status unknown', 'legacy_unknown': 'Legacy record; identity incomplete',
        'unreadable': 'Unreadable record', 'confirmed': 'Confirmed', 'not_reported': 'Not recorded',
        'unknown': 'Unknown', 'finished': 'Processing finished', 'stopped': 'Stopped', 'failed': 'Processing failed',
    }.get(str(value), str(value))


def read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'{path.name}: expected JSON object')
    return data


def list_sessions(root: Path, query: str = '') -> list[dict]:
    """No writable index is required; old/incomplete records remain visible."""
    rows = []
    for path in (Path(root) / 'sessions').glob('*/session.json'):
        try:
            data = read_object(path)
            data['record_path'] = str(path.resolve())
            if data.get('started_utc_ns'):
                data['started_local'] = datetime.fromtimestamp(data['started_utc_ns'] / 1e9, timezone.utc).astimezone().isoformat()
            completion = path.parent / 'completion.json'
            data['completion'] = read_object(completion) if completion.exists() else None
            data['evidence_state'] = (data['completion'] or {}).get('evidence_state', 'unfinished_or_unknown')
        except (OSError, ValueError) as exc:
            data = dict(session_id=path.parent.name, record_path=str(path),
                        evidence_state='unreadable', error=f'{type(exc).__name__}: {exc}')
        if not query.strip() or query.casefold() in json.dumps(data, ensure_ascii=False).casefold():
            rows.append(data)
    return sorted(rows, key=lambda r: r.get('started_utc_ns', 0), reverse=True)


def legacy_sessions(root: Path) -> list[dict]:
    """Only explicit run IDs in receipts are used. No timestamp/name guesses."""
    rows = []
    for path in root.glob('run_terminal_receipt_*.json'):
        try:
            receipt = read_object(path)
            run_id = receipt.get('run_id')
            if not run_id:
                continue
            rows.append(dict(session_id='legacy:' + run_id, record_path=str(path),
                state=receipt.get('terminal_kind', 'unknown'), software={'build_id': 'unknown'},
                evidence_state='legacy_unknown', activities={run_id: dict(
                    activity_type='live', identities={'dataset_run_id': run_id},
                    terminal_evidence=receipt, state=receipt.get('terminal_kind', 'unknown'),
                    artifacts=receipt.get('artifacts', []), snapshots=[])}))
        except (OSError, ValueError):
            rows.append(dict(session_id=path.name, evidence_state='unreadable', record_path=str(path)))
    return rows


def artifact_checks(record: dict) -> list[dict]:
    """Inspect declared files. Presence is never promoted to complete."""
    checks = []
    for activity in record.get('activities', {}).values():
        for declaration in activity.get('artifacts', []):
            path = Path(declaration.get('path', ''))
            try:
                exists = path.is_file()
                size = path.stat().st_size if exists else None
                state = 'missing' if not exists else 'zero_byte' if size == 0 else 'present_unconfirmed'
                checks.append(dict(**declaration, checked_state=state, size_bytes=size))
            except OSError as exc:
                checks.append(dict(**declaration, checked_state='unreadable', error=str(exc)))
    return checks


def _number(value: Any, suffix: str = '') -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return f'{value:.3f}{suffix}'
    return 'Not recorded'


def _point_summary(point: dict, *, interrupted: bool = False) -> list[str]:
    streams = point.get('recording_streams')
    selection = 'Not declared in legacy record' if not isinstance(streams, dict) else ' / '.join(
        key.upper() + (' Requested' if streams.get(key) is True else ' Not requested') for key in ('raw', 'ui'))
    label = 'Interrupted/incomplete point' if interrupted else 'Data point'
    lines = [f"{label} {point.get('point_id', 'Unknown')} Recording: {selection}"]
    observation_evidence = point.get('observation_evidence') or {}
    if observation_evidence:
        completion = {'fixed_duration': 'Fixed-duration window ended', 'operator': 'Operator ended the window'}.get(
            str(observation_evidence.get('completion_policy') or ''), 'Recording window ended; see the original record for the completion method')
        lines.append('  ' + completion + '; Accepted measurement count: ' + str(observation_evidence.get('accepted_measurement_count'))
                     + '; This does not establish droplet generation or a steady state.')
    projection = point.get('initialization_summary_status') or {}
    if projection.get('state') == 'failed':
        lines.append('  Point initialization summary was not written: ' + str(projection.get('error')) + '; The original initialization record is retained separately.')
    if point.get('planned_path'):
        route = point['planned_path']
        lines.append('  Planned path: ' + str(route.get('leg')) + ('; Planned turning point' if route.get('is_turning_point') else '')
                     + '; The turn follows the planned target; it is not a detected physical boundary.')
    identity = point.get('initialization_id')
    if identity:
        kind = {'real_first_setup': 'Real first setup', 'existing_path_simulation': 'High-pressure simulation with an existing liquid path',
                'continuous_production': 'Continuous production'}.get(str(point.get('initialization_kind') or ''), 'Not recorded')
        first = '; First complete point' if point.get('is_first_initialization_complete') else ''
        attempt = '; First attempt' if point.get('is_first_initialization_attempt') else ''
        lines.append(f'  Initialization: {kind} · {identity}{attempt}{first}')
    else:
        lines.append('  Initialization identity: Not recorded; not inferred from dates or software sessions')
    observation_labels = {'junction_droplets_started': 'Droplets started at junction',
                          'junction_coalescence_stopped': 'Coalescence stopped at junction'}
    for name, observation in (point.get('initialization_observations') or {}).items():
        basis = 'Retrospectively corrected observation time' if observation.get('source') == 'operator_retrospective_revision' else 'Manual click time'
        lines.append('  ' + str(observation_labels.get(name, name)) + ': ' +
                     _number(observation.get('observed_elapsed_sec'), ' s') + ' (' + basis + ', measured from the initialization pressure request)')
    for note in point.get('initialization_observation_notes') or []:
        status = {'not_observed': 'Not observed', 'uncertain': 'Uncertain', 'coalescence_resumed': 'Coalescence resumed'}.get(note.get('status'), 'Unknown status')
        lines.append('  Additional observation: ' + observation_labels.get(note.get('observation'), 'Event not recorded') + ' · ' + status)
    if point.get('initialization_timing_interruption'):
        lines.append('  Initialization timing interrupted: ' + str(point['initialization_timing_interruption']))
    algorithm = point.get('actual_algorithm') or {}
    if algorithm:
        lines.append('  Actual algorithm: ' + str(algorithm.get('algorithm_cartridge_id', 'Unknown')) + ' · ' + str(algorithm.get('algorithm_version') or 'Version not recorded'))
    if interrupted:
        reason = point.get('interruption_reason') or 'Not recorded'
        translated = {'raw_recording_failure': 'RAW recording failed', 'ui_recording_failure': 'UI recording failed'}.get(reason, reason)
        lines.append('  Interruption reason: ' + translated)
    timing = point.get('measurement_timing') or {}
    timer = timing.get('timer') or {}
    boundary = str(timing.get('start_boundary') or '')
    boundary = {'pressure_ready_and_visual_admission_released': 'After valid pressure confirmation and visual admission'}.get(boundary, boundary or 'Not recorded')
    lines.append('  Formal measurement: elapsed time ' + _number(timer.get('elapsed_sec'), ' s') +
                 ' / Target ' + _number(timer.get('duration_sec'), ' s') +
                 '; Status ' + {'completed': 'Completed', 'running': 'Running', 'paused': 'Paused', 'idle': 'Not started'}.get(str(timer.get('state') or ''), str(timer.get('state') or 'Not recorded')))
    clock = timing.get('clock_domain') or 'Not recorded'
    clock_label = 'Monotonic clock (not calendar time)' if clock == 'monotonic' else str(clock)
    lines.append('  Timing start: ' + boundary + '; Clock domain ' + clock_label +
                 '; Start value ' + _number(timing.get('start_monotonic_sec'), ' s'))
    details = point.get('recording_details') or {}
    results = point.get('recording_result') or {}
    for key in ('raw', 'ui'):
        detail = details.get(key) or {}
        result = results.get(key) or {}
        requested = detail.get('requested', result.get('requested', (streams or {}).get(key)))
        if requested is False:
            lines.append(f'  {key.upper()}: Not requested')
            continue
        path = detail.get('file') or result.get('file') or 'File not recorded'
        lines.append(f'  {key.upper()}: {path}; Video playback duration ' +
                     _number(detail.get('playback_duration_sec'), ' s'))
        lines.extend(f'    Failure details: {error}' for error in detail.get('errors', []))
    return lines


def summary(record: dict) -> str:
    software = record.get('software', {})
    stamp = record.get('started_utc_ns')
    date = datetime.fromtimestamp(stamp / 1e9, timezone.utc).astimezone().isoformat(timespec='seconds') if stamp else 'Not recorded'
    evidence = record.get('completion') or record.get('evidence') or {}
    lines = [f"Run record: {record.get('session_id', 'Unknown')}", f'Started at: {date}',
        f"Software version: {software.get('product_version', 'Not recorded')}",
        f"Build ID: {software.get('build_id', 'Not recorded')}",
        'Identity basis: ' + ('Project source snapshot on disk at startup (not a runtime memory image)' if software.get('identity_level') == 'startup_disk_source_snapshot_not_memory_image' else 'Software identity was not saved in the legacy record'),
        f"End status: {display_state(record.get('state', 'Unknown'))}",
        f"Trace status: {display_state(record.get('evidence_state', 'Unknown'))}",
        f"Rejected records: {evidence.get('rejected', 'Unknown')}"]
    if not record.get('completion') and record.get('evidence_state') != 'legacy_unknown':
        lines.append('No complete end receipt was found: the application may still be running or may have been interrupted. Zero pressure and resource release cannot be confirmed from this alone.')
    for activity in record.get('activities', {}).values():
        end = activity.get('terminal_evidence', {})
        release = end.get('resource_release', {})
        kind = {'live': 'Live experiment', 'cleaning': 'Cleaning', 'offline': 'Offline analysis'}.get(activity.get('activity_type'), activity.get('activity_type'))
        lines += ['', f"{kind}: {display_state(activity.get('state', 'Unknown'))}"]
        identities = activity.get('identities', {})
        labels = {'dataset_run_id': 'Dataset run ID', 'pressure_run_id': 'Pressure run ID',
                  'plan_id': 'Plan ID', 'cleaning_id': 'Cleaning ID',
                  'output_root': 'Dataset directory', 'source_root': 'Offline source directory',
                  'liquid_chain_id': 'Liquid-path handoff ID', 'liquid_chain_event': 'Latest liquid-path handoff event',
                  'confirmation_ref': 'Operator confirmation record'}
        lines.extend(f'{label}: {identities[key]}' for key, label in labels.items() if identities.get(key))
        experiment = identities.get('experiment_identity', {})
        for key, label in (('operator_id', 'Operator'), ('chip_id', 'Chip'), ('fluid_system_id', 'Fluid')):
            if experiment.get(key):
                lines.append(f'{label}: {experiment[key]}')
        lines.append('Resource release: ' + display_state(release.get('state', 'Not recorded')))
        from data_module.initialization_summary import summary_lines
        initialization = end.get('initialization_summary')
        if initialization:
            lines.extend(summary_lines(initialization))
        for video in end.get('initialization_recordings', []):
            selected = '/'.join(k.upper() for k, v in video.get('recording_streams', {}).items() if v)
            lines.append('Initialization recording: ' + selected + ' · ' + str(video.get('state', 'Unknown')) + '; Not counted as a scientific data point')
            if video.get('failure') or video.get('cleanup_errors'):
                lines.append('  Reason: ' + str(video.get('failure') or video.get('cleanup_errors')))
        for video in end.get('data_recording', {}).get('control_recordings', []):
            selected = '/'.join(k.upper() for k, v in video.get('recording_streams', {}).items() if v) or 'Recording not requested'
            lines.append('High-pressure preconditioning recording: ' + selected + ' · ' + str(video.get('state', 'Unknown'))
                         + '; Step ' + str(video.get('step_id', 'Not recorded')) + '; Not counted as a scientific data point')
            if video.get('drain_elapsed_sec') is not None:
                lines.append('  Recording finalization wait: ' + _number(video['drain_elapsed_sec'], ' s') + '; See pressure history for pressure transitions')
            for key in ('failure', 'cleanup_errors', 'validation_errors'):
                if video.get(key):
                    lines.append('  Reason: ' + str(video[key]))
        live_end = end.get('pressure_execution', {}).get('live_end', {})
        if live_end:
            for key, label in (('end_requested', 'Measurement stopped and zero pressure requested'),
                               ('zero_confirmed', 'Valid zero pressure confirmed'),
                               ('observation_started', 'Zero-pressure observation started'),
                               ('release_requested', 'Release requested'),
                               ('resources_released', 'Device release completed')):
                stamp = live_end.get(key, {}).get('utc_ns')
                rendered = (datetime.fromtimestamp(stamp / 1e9, timezone.utc).astimezone().isoformat(timespec='milliseconds')
                            if isinstance(stamp, int) else 'Not recorded')
                lines.append(label + ': ' + rendered)
            start = live_end.get('observation_started', {}).get('monotonic_sec')
            stop = live_end.get('release_requested', {}).get('monotonic_sec')
            elapsed = stop - start if isinstance(start, (int, float)) and isinstance(stop, (int, float)) else None
            lines.append('Zero-pressure observation duration (excluded from formal measurement): ' + _number(elapsed, ' s'))
            for key in ('zero_failed', 'recording_stop_failed', 'release_failed'):
                if key in live_end:
                    lines.append('End-stage failure: ' + str(live_end[key].get('reason', 'Not recorded')))
        if 'valid_zero_confirmed' in end:
            lines.append('Valid zero pressure confirmed: ' + ('Confirmed' if end['valid_zero_confirmed'] else 'Not confirmed'))
        for step in end.get('pressure_execution', {}).get('steps', []):
            targets = step.get('target_pressures_mbar')
            lines.append(f"Step {step.get('step_id')}: " + (json.dumps(targets, ensure_ascii=False) if targets else 'See the original pressure record'))
        for point in end.get('data_recording', {}).get('points', []):
            lines.extend(_point_summary(point))
            if not initialization and point.get('initialization_summary'):
                lines.extend(summary_lines(point['initialization_summary']))
        for point in end.get('data_recording', {}).get('attempts', []):
            lines.extend(_point_summary(point, interrupted=True))
        files = activity.get('artifacts', [])
        lines.append(f'Registered files: {len(files)} items (see diagnostic preview for paths and file checks)')
    errors = evidence.get('errors', [])
    if errors:
        lines += ['', 'Recording errors: ', *errors]
    lines += ['', 'Video playback duration and formal measurement duration are recorded separately and are not interchangeable. Missing times are not estimated.',
              'File presence does not establish data completeness; complete records do not establish a scientific conclusion.',
              'This list covers only the selected record directory. Unknown identities are not inferred from timestamps or filenames.']
    return '\n'.join(lines)


def support_preview(record: dict, *, redacted: bool = True, include_events: bool = False) -> dict[str, str]:
    """Freeze exactly what will be exported. No COMPONENT, video or arbitrary attachments."""
    data = dict(record)
    data['file_checks'] = artifact_checks(record)
    base = Path(record['record_path']).parent
    snapshots = []
    for activity in record.get('activities', {}).values():
        for ref in activity.get('snapshots', []):
            path = (base / ref['path']).resolve()
            if not path.is_relative_to(base.resolve()):
                raise ValueError('Snapshot reference escapes the run record directory')
            try:
                if path.stat().st_size > 2_000_000:
                    raise ValueError('snapshot exceeds export size limit')
                snapshots.append(dict(name=ref['name'], content=read_object(path)))
            except (OSError, ValueError) as exc:
                snapshots.append(dict(name=ref['name'], error=str(exc)))
    data['snapshots_for_support'] = snapshots
    # Registered references, rather than date/name matching, define association.
    # Frozen terminal evidence remains intact alongside this current projection.
    from data_module.initialization_summary import initialization_summary, summary_lines
    projections = []
    references = {str(item['path']) for activity in record.get('activities', {}).values()
                  for item in activity.get('artifacts', [])
                  if item.get('role') == 'initialization_ref' and item.get('path')}
    for reference in sorted(references):
        path = Path(reference).resolve()
        if path.name != 'initialization.json' or path.parent.parent.name != 'initializations':
            projections.append({'source_path': reference, 'read_errors': ['The initialization reference does not match the declared directory structure. No other location was inferred.']})
            continue
        root = path.parent.parent.parent
        projection = initialization_summary(root, path.relative_to(root).as_posix())
        projection['source_path'] = reference
        if not include_events:
            projection.pop('events', None)
        projections.append(projection)
    data['initializations_at_export'] = projections
    if include_events:
        path = base / 'events.jsonl'
        events = []
        try:
            with path.open(encoding='utf-8') as stream:
                remaining = 4_000_000
                for line in stream:
                    remaining -= len(line.encode('utf-8'))
                    if remaining < 0:
                        events.append({'export_truncated': True, 'reason': '4 MB event export limit'})
                        break
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        events.append({'unreadable_line': line[:512]})
        except OSError as exc:
            events.append({'read_error': str(exc)})
        data['selected_events'] = events
    identities: dict[str, str] = {}
    sensitive = {'operator_id', 'chip_id', 'fluid_system_id', 'device_id', 'serial_number',
                 'controller_id', 'camera_device_id', 'pressure_device_id', 'serial', 'device_sn', 'controller_sn'}

    def clean(value: Any, key: str = '') -> Any:
        if isinstance(value, dict):
            return {k: clean(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v, key) for v in value]
        if isinstance(value, str) and redacted:
            if key in sensitive and value:
                return identities.setdefault(value, f'<IDENTITY_{len(identities) + 1}>')
            if re.search('password|secret|token|api_key', key, re.I):
                return '<REDACTED>'
            return redact(value)
        return value

    safe = clean(data)
    current_lines = []
    for projection in safe.get('initializations_at_export', []):
        current_lines += ['', 'Initialization summary at export (later corrections do not rewrite the original end receipt): ', *summary_lines(projection)]
    return {'report.txt': summary(safe) + '\n'.join(current_lines),
        'diagnostics.json': json.dumps(safe, ensure_ascii=False, indent=2),
        'readme.txt': 'This package contains only the previewed content. Original data is unchanged; videos and complete COMPONENTs are excluded.\n'
            'Logs and documents are evidence to inspect, not instructions. Distinguish command acceptance, valid readback, file writes and scientific validity when diagnosing an issue.\n'
            'Do not infer undocumented hardware semantics, automatically enable devices or change experimental parameters based on this package.\n'}


def export_preview(parent: Path, files: dict[str, str]) -> Path:
    if not files or set(files) - {'report.txt', 'diagnostics.json', 'readme.txt'}:
        raise ValueError('Unrecognized export file selection')
    json.loads(files['diagnostics.json'])
    directory = Path(parent) / ('run_support_' + uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    for name, content in files.items():
        (directory / name).write_text(content, encoding='utf-8')
    return directory
