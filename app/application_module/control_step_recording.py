"""Run-scoped video evidence for conditioning; never reserves a Dataset point."""
from __future__ import annotations

from uuid import uuid4

from application_module.evidence_recording import EvidenceRecording
from contracts_module.recording_selection import RecordingSelection, recording_selection


class ControlStepRecording(EvidenceRecording):
    def __init__(self, root, dataset_run_id, ui, raw, start_selected, *, initialization):
        super().__init__(root, ui, raw, start_selected)
        self.dataset_run_id = dataset_run_id
        self.initialization = initialization

    def start_step(self, step, sequence):
        metadata = dict(step.metadata or {})
        selected = (recording_selection(metadata) if any(key in metadata for key in
            ('recording_streams', 'video_recording_policy', 'ui_recording_required', 'raw_recording_required'))
            else RecordingSelection(False, False))
        if step.step_purpose != 'conditioning' or step.acquisition_policy != 'evidence_only':
            raise ValueError('Control video belongs to evidence-only conditioning')
        recording_id = 'VIDEO_' + uuid4().hex
        folder = self.root / 'runs' / self.dataset_run_id / 'control_recordings' / recording_id
        self.begin(folder, selected, dict(schema_version='control-recording-v1',
            recording_scope='conditioning', dataset_run_id=self.dataset_run_id,
            pressure_run_id=sequence.get('run_id', ''), plan_id=sequence.get('plan_id', ''),
            step_id=step.step_id, group_id=step.group_id, recording_id=recording_id,
            initialization_ref=self.initialization.reference,
            initialization_id=(self.initialization.state or {}).get('initialization_id'),
            clock_domain_id=self.initialization.clock_domain_id,
            step_snapshot=step.to_dict(), scientific_point=False,
            timer_origin='actual_pressure_ready_effective_dwell'))
