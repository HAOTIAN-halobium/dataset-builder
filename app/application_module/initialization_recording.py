"""Own initialization video independently of scientific point transactions."""
from __future__ import annotations

import time
from uuid import uuid4

from application_module.evidence_recording import EvidenceRecording


class InitializationRecording(EvidenceRecording):
    def __init__(self, record, ui, raw, start_selected, *, clock=time.monotonic):
        super().__init__(record.root, ui, raw, start_selected, clock=clock, clock_ns=record.clock)
        self.record = record
        self.expected_initialization = ''

    def validate(self, steps):
        selected = any(s.recording.ui or s.recording.raw for s in steps)
        if selected and not self.record.state:
            raise ValueError('Declare the initialization identity before confirming a recording template')
        if self.owned:
            raise RuntimeError('Finish initialization recording before confirming another run')
        self.expected_initialization = self.record.reference if selected else ''

    def start(self, chain_id, step):
        if self.owned:
            raise RuntimeError('Previous initialization recording still owns the recorders')
        if not (step.recording.ui or step.recording.raw):
            return
        if not self.expected_initialization or self.record.reference != self.expected_initialization:
            raise RuntimeError('Initialization identity changed; preview and confirm both templates again')
        folder = (self.record.root / self.record.reference).parent / 'media' / ('VIDEO_' + uuid4().hex)
        self.begin(folder, step.recording, dict(schema_version='initialization-recording-v1',
            recording_scope='initialization', timer_origin=getattr(step, 'timer_origin', 'from_command'), initialization_id=self.record.state['initialization_id'],
            chain_id=chain_id, step_id=step.step_id, clock_domain_id=self.record.clock_domain_id),
            attach=self.record.attach_recording)
