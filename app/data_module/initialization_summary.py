"""Read recorded initialization evidence; point files are dated projections only."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from data_module.point_layout import dataset_path, write_json

LABELS = {'junction_droplets_started': 'Droplets started at junction',
          'junction_coalescence_stopped': 'Coalescence stopped at junction'}


def initialization_summary(root: Path, reference: str) -> dict:
    path = dataset_path(root, reference)
    errors = []
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        state = {}
        errors.append(f'Cannot read the original initialization record: {type(exc).__name__}: {exc}')
    events_path = path.with_name('events.jsonl')
    events = []
    try:
        for number, line in enumerate(events_path.read_text(encoding='utf-8').splitlines(), 1):
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError as exc:
                    errors.append(f'Cannot read initialization event line {number}: read error: {exc}')
    except OSError as exc:
        errors.append(f'Cannot read initialization events: {type(exc).__name__}: {exc}')
    observations = state.get('observations') or {}
    warnings = []
    first = observations.get('junction_droplets_started', {}).get('observed_elapsed_sec')
    last = observations.get('junction_coalescence_stopped', {}).get('observed_elapsed_sec')
    if isinstance(first, (int, float)) and isinstance(last, (int, float)) and last < first:
        warnings.append('The recorded end of coalescence precedes the start of droplet generation. Check observation and click delays; original values are unchanged.')
    return {'schema_version': 'initialization-summary-v1', 'generated_utc': datetime.now(timezone.utc).isoformat(),
            'source_ref': reference, 'events_ref': events_path.relative_to(root.resolve()).as_posix(),
            'source_event_ids': [event.get('event_id') for event in events],
            'state': state, 'events': events, 'warnings': warnings, 'read_errors': errors}


def summary_lines(snapshot: dict) -> list[str]:
    state = snapshot.get('state') or {}
    lines = ['Initialization: ' + str(state.get('initialization_id') or 'Not recorded'),
             'Time origin: request time of the first successfully issued nonzero pressure command, not the time pressure reached its target.',
             'Source: ' + str(snapshot.get('source_ref') or 'Not recorded')]
    if not state.get('pressure_origin'):
        lines.append('Pressure timing origin: Not recorded; not estimated.')
    for name, label in LABELS.items():
        observation = (state.get('observations') or {}).get(name)
        if not observation:
            lines.append(label + ': Not recorded')
            continue
        source = 'Retrospective revision' if observation.get('source') == 'operator_retrospective_revision' else 'Manual click'
        lines.append(f"{label}: {observation['observed_elapsed_sec']:.3f} s ({source}); Recorded at {observation.get('clicked_utc', 'Not recorded')}")
        for event in snapshot.get('events', []):
            if event.get('event') == name or (event.get('event') == 'observation_corrected' and event.get('observation') == name):
                lines.append(f"  History {event.get('event_id')}: {event.get('observed_elapsed_sec')} s; {event.get('clicked_utc')}; {event.get('reason', 'Original click')}; Evidence {event.get('evidence_ref', 'Manual observation at the setup')}")
    for note in state.get('observation_notes') or []:
        lines.append('Additional observation: ' + LABELS.get(note.get('observation'), 'Unknown event') + ' · ' + str(note.get('status')) + ' · ' + str(note.get('reason')))
    if state.get('timing_interruption'):
        lines.append('Timing interrupted: ' + str(state['timing_interruption']))
    lines.extend(snapshot.get('warnings', []))
    lines.extend(snapshot.get('read_errors', []))
    lines.append('This summary reflects its generation time. See the referenced initialization record and event history for later corrections.')
    return lines


def write_point_initialization_summary(root, directory, metadata):
    reference = metadata.get('initialization_ref')
    if not reference:
        return
    snapshot = initialization_summary(Path(root).resolve(), reference)
    snapshot['point_id'] = metadata.get('point_id')
    snapshot['is_first_initialization_attempt'] = metadata.get('is_first_initialization_attempt')
    snapshot['is_first_initialization_complete'] = metadata.get('is_first_initialization_complete')
    directory = Path(directory)
    write_json(directory / 'initialization_summary.json', snapshot)
    (directory / 'initialization_summary.txt').write_text('\n'.join(summary_lines(snapshot)), encoding='utf-8')
