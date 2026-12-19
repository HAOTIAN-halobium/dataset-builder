"""Explicit observation wiring for the production graph; no device commands."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import sys
from typing import Any

from runtime_module.run_traceability import loaded_device_identity
from functools import wraps


def observational(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            import traceback
            self.trace.mark_incomplete(method.__name__ + ': ' + traceback.format_exc())
    return call


class ProductionTraceBridge:
    def __init__(self, frontend: Any):
        self.frontend = frontend
        self.trace = frontend.run_trace
        self.live_id = ''
        self.previous_live_id = ''
        self._live_handoff_identity: dict = {}
        self.cleaning_id = ''
        self.offline_ids: dict[int, str] = {}

    @observational
    def command(self, event: str, payload: dict) -> None:
        self.trace.event('operator', event, activity_id=self.live_id, evidence=payload)

    @observational
    def prepare(self, service: Any, geometry: dict) -> None:
        draft = self.frontend.session.draft
        self.live_id = self.trace.begin('live', identities={'output_root': str(draft.output_root)})
        service.trace_activity_id = self.live_id
        service.terminal_observer = self.finished_live
        receipt = self.frontend.session.confirmed_receipt
        payload = receipt.to_dict() if receipt else {'state': 'missing_confirmation'}
        # Do not reuse the receipt fingerprint for this final ROI-inclusive snapshot.
        payload = dict(prepare_receipt=payload, confirmed_analysis_roi=geometry)
        self.trace.snapshot(self.live_id, 'confirmed_prepare_with_roi', payload)

    @observational
    def attached_live(self, service: Any, camera: Any, pump: Any) -> None:
        activity_id = self.live_id
        trace = self.trace
        draft = self.frontend.session.draft
        run_id = service.terminal_receipt_session.run_id
        pressure_selection = draft.hardware_adapters['pressure']
        camera_selection = draft.hardware_adapters['camera']
        self._live_handoff_identity = dict(
            channel_mapping=dict(draft.preparation_channels),
            adapter_id=pressure_selection.adapter_id, component_path=pressure_selection.component_path,
            device_id=pressure_selection.capability_evidence.descriptor.device_id,
            camera_adapter=camera_selection.adapter_id,
            camera_device_id=camera_selection.capability_evidence.descriptor.device_id,
            camera_component_path=camera_selection.component_path,
            experiment_identity=dict(draft.experiment_identity))
        controller = service.auto_module.controller
        trace.bind(activity_id, dataset_run_id=run_id, pressure_run_id=controller.run_id,
                   plan_id=controller.plan.plan_id, experiment_identity=dict(draft.experiment_identity))
        trace.snapshot(activity_id, 'actual_devices', {
            'camera': loaded_device_identity(camera, draft.hardware_adapters.get('camera')),
            'pressure': loaded_device_identity(pump, draft.hardware_adapters.get('pressure'))})
        trace.snapshot(activity_id, 'effective_run_request', service.run_request.to_context())
        from config import Config
        trace.snapshot(activity_id, 'effective_configuration', {
            name: value for name, value in vars(Config).items()
            if name.isupper() and isinstance(value, (str, int, float, bool, dict, list, tuple, type(None)))})
        trace.snapshot(activity_id, 'initial_execution_plan', controller.plan.to_dict())
        trace.snapshot(activity_id, 'loaded_dependencies', {
            name: {'file': str(getattr(sys.modules.get(name), '__file__', '') or 'unknown'),
                   'version': str(getattr(sys.modules.get(name), '__version__', '') or 'unknown')}
            for name in ('numpy', 'cv2', 'scipy', 'PySide6')})

        def sequence_event(event, payload):
            trace.event('pressure_sequence', event, activity_id=activity_id, evidence=payload)
            if 'template' in event or event in {'plan_loaded', 'auto_started'}:
                trace.bind(activity_id, plan_id=controller.plan.plan_id)
                trace.snapshot(activity_id, 'accepted_plan_' + event, controller.plan.to_dict())
        controller.audit_logger.event_observer = sequence_event
        def preparation_event(event, payload):
            trace.event('live_manual', event, activity_id=activity_id, **payload)
            if event.startswith('liquid_chain_'):
                trace.bind(activity_id, liquid_chain_id=payload.get('chain_id', ''),
                           liquid_chain_event=event)
            if event == 'liquid_chain_confirmed':
                folder = Path(payload['snapshot_directory'])
                for name in ('liquid_template', 'production_template'):
                    trace.artifact(activity_id, folder / (name + '.json'), role=name)
                trace.snapshot(activity_id, 'confirmed_liquid_chain', payload)
        service.manual_pressure.event_observer = preparation_event
        writer = service.flow.writer
        previous = writer.commit_observer
        def committed(event):
            trace.event('dataset', 'point_committed', activity_id=activity_id, **asdict(event))
            return previous(event) if previous else True
        writer.commit_observer = committed
        root = Path(draft.output_root)
        for path, role in ((root / 'runs' / run_id / 'run_metadata.json', 'run_metadata'),
                (controller.plan_path, 'execution_plan'),
                (controller.audit_logger.path, 'pressure_audit'),
                (root / 'manual_pressure_events.jsonl', 'shared_manual_log')):
            trace.artifact(activity_id, path, role=role)
        trace.event('live', 'assembled', activity_id=activity_id)

    @observational
    def finished_live(self, event: str, payload: dict) -> None:
        if not self.live_id:
            return
        for artifact in payload.get('artifacts', []):
            self.trace.artifact(self.live_id, artifact['path'], role=artifact['artifact_id'],
                                producer_state=artifact.get('producer_state', 'unconfirmed'))
        for path in payload.get('receipt_paths', []):
            self.trace.artifact(self.live_id, path, role='terminal_receipt')
        root = Path(self.frontend.session.draft.output_root)
        for name in ('dataset_layout.json', 'point_catalog.jsonl'):
            path = root / name
            if path.exists():
                self.trace.artifact(self.live_id, path, role='dataset_location_index')
        initialization = getattr(self.frontend.runtime_host.production_service, 'initialization_record', None)
        if initialization is not None and initialization.reference:
            path = root / initialization.reference
            self.trace.artifact(self.live_id, path, role='initialization_ref')
            self.trace.artifact(self.live_id, path.with_name('events.jsonl'), role='initialization_events_ref')
            payload['initialization'] = dict(initialization.state or {})
            from data_module.initialization_summary import initialization_summary
            payload['initialization_summary'] = initialization_summary(root.resolve(), initialization.reference)
            payload['initialization_recordings'] = []
            for reference in (initialization.state or {}).get('recording_refs', []):
                import json
                manifest = root / reference
                self.trace.artifact(self.live_id, manifest, role='initialization_recording')
                recording = json.loads(manifest.read_text(encoding='utf-8'))
                payload['initialization_recordings'].append(recording)
                for stream in recording.get('streams', {}).values():
                    for ref in ([stream['file']] if stream.get('file') else []) + stream.get('companions', []):
                        self.trace.artifact(self.live_id, root / ref, role='initialization_video_asset')
        recording = payload.get('data_recording', {})
        for control in recording.get('control_recordings', []):
            if control.get('manifest_ref'):
                self.trace.artifact(self.live_id, root / control['manifest_ref'], role='conditioning_recording')
            for stream in control.get('streams', {}).values():
                for ref in ([stream['file']] if stream.get('file') else []) + stream.get('companions', []):
                    self.trace.artifact(self.live_id, root / ref, role='conditioning_video_asset')
        for point in (*recording.get('points', []), *recording.get('attempts', [])):
            if point.get('point_metadata_ref'):
                metadata_path = root / point['point_metadata_ref']
                for filename in ('initialization_summary.json', 'initialization_summary.txt'):
                    summary_path = metadata_path.with_name(filename)
                    if summary_path.is_file():
                        self.trace.artifact(self.live_id, summary_path, role='point_initialization_summary')
            for name in ('point_metadata_ref', 'attempt_ref', 'droplet_table_ref', 'pressure_trace_ref', 'timeline_ref', 'initialization_ref', 'initialization_events_ref', 'representative_measurements_ref', 'algorithm_snapshots_ref'):
                if point.get(name):
                    path = Path(point[name])
                    self.trace.artifact(self.live_id, path if path.is_absolute() else root / path, role=name)
            for ref in point.get('video_refs', []):
                path = Path(ref)
                video_path = path if path.is_absolute() else root / path
                self.trace.artifact(self.live_id, video_path, role='recorded_video')
                for suffix, role in (('.metadata.json', 'video_metadata'), ('.frames.csv', 'video_frame_timeline')):
                    companion = video_path.with_suffix(suffix)
                    if companion.exists():
                        self.trace.artifact(self.live_id, companion, role=role)
        self.trace.finish(self.live_id, outcome=payload['terminal_kind'], evidence=payload)
        self.previous_live_id = self.live_id
        self.live_id = ''

    @observational
    def cleaning_event(self, event: str, payload: dict) -> None:
        session = self.frontend.runtime_host.cleaning_session
        if event == 'admission_requested':
            identity = payload.get('identity', {})
            inherited = self._live_handoff_identity and all(
                identity.get(key) == value for key, value in self._live_handoff_identity.items())
            self.cleaning_id = self.trace.begin('cleaning',
                identities={'cleaning_id': session.output.name, 'output_root': str(session.output)},
                parent_id=self.previous_live_id if inherited else '')
            self.trace.snapshot(self.cleaning_id, 'confirmed_cleaning', payload)
            self.trace.artifact(self.cleaning_id, session.output / 'cleaning_events.jsonl', role='cleaning_events')
        self.trace.event('cleaning', event, activity_id=self.cleaning_id, **payload)
        if event == 'admitted':
            self.trace.snapshot(self.cleaning_id, 'actual_devices', {
                'pressure': loaded_device_identity(session.controller),
                'camera': loaded_device_identity(session.camera)})
        if event == 'auto_start':
            self.trace.artifact(self.cleaning_id, payload['snapshot_path'], role='cleaning_plan_snapshot')
        if event == 'released':
            self.trace.finish(self.cleaning_id, outcome='released', evidence={
                **payload, 'resource_release': {'state': 'confirmed'}})
            self.cleaning_id = ''

    @observational
    def offline_event(self, panel: Any, event: Any) -> None:
        key = id(panel)
        if key not in self.offline_ids:
            self.offline_ids[key] = self.trace.begin('offline', identities={
                'reported_session_id': event.session_id, 'identity_source': 'offline worker'})
            state = panel.controller.view_state()
            self.trace.bind(self.offline_ids[key], output_root=str(state.output_dir),
                            source_root=str(state.source_dir))
            self.trace.snapshot(self.offline_ids[key], 'confirmed_offline_request', asdict(state))
            self.trace.snapshot(self.offline_ids[key], 'offline_sources_and_parameters', panel.controller.trace_context())
        self.trace.event('offline', str(event.kind), activity_id=self.offline_ids[key],
                         evidence=asdict(event))

    @observational
    def offline_finished(self, panel: Any, state: Any) -> None:
        activity_id = self.offline_ids.pop(id(panel), '')
        if not activity_id:
            activity_id = self.trace.begin('offline')
        receipt = state.receipt
        self.trace.bind(activity_id, output_root=str(state.output_dir),
            confirmation_ref=str(getattr(receipt, 'confirmation_ref', '') or 'unknown'))
        self.trace.snapshot(activity_id, 'offline_receipt', asdict(receipt) if receipt else {})
        context = panel.controller.trace_context()
        self.trace.snapshot(activity_id, 'offline_processor_results', context)
        for item in context['items']:
            for field in ('index_file', 'micro_csv_path', 'ui_video_path'):
                path = item['result'].get(field)
                if path:
                    self.trace.artifact(activity_id, path, role='offline_' + field,
                                        producer_state=item['result'].get('status', 'unknown'))
        outcome = ('stopped' if receipt.stopped else 'failed' if receipt.failed else 'finished') if receipt else 'unknown'
        # queueFinished is emitted only after the worker joined and lease released.
        released = panel._run_thread is None and panel._offline_lease is None
        self.trace.finish(activity_id, outcome=outcome,
            evidence={'receipt': asdict(receipt) if receipt else {},
                      'resource_release': {'state': 'confirmed' if released else 'not_reported'}})
