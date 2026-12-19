"""Explicit physical initialization identity; never inferred from a date or run."""
from __future__ import annotations

import json
from contextlib import contextmanager
from copy import deepcopy
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from typing import Any

from data_module.point_layout import write_json

KINDS = {"real_first_setup", "existing_path_simulation", "continuous_production"}
OBSERVATIONS = {"junction_droplets_started", "junction_coalescence_stopped"}
COMPLETE_STATUSES = {"committed", "fixed_duration_complete", "operator_complete"}


class InitializationRecord:
    def __init__(self, root, context, *, clock=time.monotonic_ns):
        self.root = Path(root)
        self.context = dict(context)
        self.clock = clock
        self.clock_domain_id = "MONO_" + uuid4().hex
        self.state: dict[str, Any] | None = None
        self._origin_in_this_process = False
        self.origin_recording_failed = False
        self.timing_armed = False
        self._lock = threading.RLock()

    @contextmanager
    def _transaction(self):
        # Append-only events remain evidence of attempts; published state changes
        # only after the state file is saved successfully.
        with self._lock:
            previous = deepcopy(self.state)
            previous_origin = self._origin_in_this_process
            previous_armed = self.timing_armed
            try:
                yield
            except Exception:
                self.state = previous
                self._origin_in_this_process = previous_origin
                self.timing_armed = previous_armed
                raise

    @property
    def reference(self):
        return f"initializations/{self.state['initialization_id']}/initialization.json" if self.state else ""

    def _event(self, event, **payload):
        record = {"event_id": uuid4().hex, "event": event,
                  "clicked_utc": datetime.now(timezone.utc).isoformat(),
                  "monotonic_ns": self.clock(), "clock_domain_id": self.clock_domain_id,
                  "recording_refs": list((self.state or {}).get("recording_refs", [])), **payload}
        path = self.root / self.reference
        path.parent.mkdir(parents=True, exist_ok=True)
        with (path.parent / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
        return record

    def _save(self):
        write_json(self.root / self.reference, self.state)

    def begin(self, kind):
        if kind not in KINDS:
            raise ValueError("Select the physical initialization condition explicitly")
        with self._transaction():
            self.state = dict(schema_version="initialization-v1", initialization_id="INIT_" + uuid4().hex,
                              kind=kind, context=self.context, pressure_origin=None,
                              preceding_initialization_id=self.state["initialization_id"] if self.state else None,
                              first_attempt_point_id=None, first_complete_point_id=None, attempts=[], observations={})
            self._origin_in_this_process = True
            self.timing_armed = False
            self._event("operator_declared_initialization", kind=kind, context=self.context)
            self._save()
            self.origin_recording_failed = False

    def resume(self, initialization_id, *, physical_continuity_confirmed):
        if not physical_continuity_confirmed:
            raise ValueError("Physical continuity must be confirmed by the operator")
        from data_module.point_layout import _token
        path = self.root / "initializations" / _token(initialization_id) / "initialization.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["context"] != self.context:
            raise ValueError("Device, mapping or experimental identity changed; cannot reuse this initialization")
        with self._transaction():
            self.state = state
            self._origin_in_this_process = False
            self.timing_armed = False
            self._event("operator_confirmed_continuity")

    def arm_timing(self, *, targets, source):
        """Declare intent before pressure; the next accepted command supplies t0."""
        with self._transaction():
            if source not in {'operator_manual', 'automatic_template'}:
                raise ValueError('Unknown initialization timing source')
            if not self.state or self.state['kind'] == 'continuous_production' or not self._origin_in_this_process:
                raise ValueError('Declare a new physical initialization in Run Preparation first')
            if self.state.get('pressure_origin') or self.state.get('timing_interruption'):
                raise ValueError('This initialization already has an origin or interrupted timing')
            if not targets or any(not math.isfinite(float(value)) or float(value) != 0 for value in targets.values()):
                raise ValueError('Pressure is already applied or unknown. An earlier initialization start cannot be reconstructed.')
            event = self._event('initialization_timing_armed', source=source)
            self.state['timing_arm'] = event
            self._save()
            self.timing_armed = True

    def pressure_command(self, channel, target, requested_ns, *, accepted):
        with self._transaction():
            if not self.state or not self.timing_armed or self.state["kind"] == "continuous_production" or not self._origin_in_this_process or self.origin_recording_failed or self.state["pressure_origin"] is not None or target <= 0:
                return
            try:
                event = self._event("initial_pressure_command", channel=channel, target_mbar=target,
                                    command_requested_monotonic_ns=requested_ns, accepted=accepted)
                if accepted:
                    self.state["pressure_origin"] = {"monotonic_ns": requested_ns, "event_id": event["event_id"],
                                                      "clock_domain_id": self.clock_domain_id,
                                                      "basis": "first_accepted_nonzero_command_request"}
                    self._save()
                    self.timing_armed = False
            except Exception:
                # A later command must never replace the true, unrecorded onset.
                if accepted:
                    self.origin_recording_failed = True
                raise

    def invalidate_clock(self, reason):
        # Revocation is immediate even when evidence storage is unavailable.
        with self._lock:
            self._origin_in_this_process = False
            self.timing_armed = False
            if self.state:
                self.state['timing_interruption'] = str(reason)
                self._event('initialization_timing_interrupted', reason=str(reason))
                self._save()

    def attach_recording(self, reference):
        with self._transaction():
            if not self.state:
                raise ValueError("Declare initialization before recording")
            self.state.setdefault("recording_refs", []).append(reference)
            self._event("initialization_recording_attached", recording_ref=reference)
            self._save()

    def observe(self, event_name):
        with self._transaction():
            if event_name not in OBSERVATIONS or not self.state or not self.state["pressure_origin"] or not self._origin_in_this_process:
                raise ValueError("Declare initialization before pressure starts; a recorded pressure origin is required")
            if event_name in self.state["observations"]:
                raise ValueError("Event already recorded; use Correct observation to preserve the original click")
            elapsed = (self.clock() - self.state["pressure_origin"]["monotonic_ns"]) / 1e9
            event = self._event(event_name, observed_elapsed_sec=elapsed, source="operator_live_click")
            self.state["observations"][event_name] = event
            self._save()

    def correct(self, event_name, observed_elapsed_sec, reason, evidence_ref):
        with self._transaction():
            if not self.state or event_name not in self.state["observations"]:
                raise ValueError("Record the original observation first")
            seconds = float(observed_elapsed_sec)
            if not math.isfinite(seconds) or seconds < 0 or not reason.strip() or not evidence_ref.strip():
                raise ValueError("A finite elapsed time, correction reason and evidence source are required")
            previous = self.state["observations"][event_name]
            event = self._event("observation_corrected", observation=event_name,
                                supersedes_event_id=previous["event_id"], observed_elapsed_sec=seconds,
                                reason=reason, evidence_ref=evidence_ref, source="operator_retrospective_revision")
            self.state["observations"][event_name] = event
            self._save()

    def annotate(self, event_name, status, reason, evidence_ref):
        if event_name not in OBSERVATIONS or status not in {'not_observed', 'uncertain', 'coalescence_resumed'}:
            raise ValueError('Select an explicit observation status')
        if status == 'coalescence_resumed' and event_name != 'junction_coalescence_stopped':
            raise ValueError('Recurrence belongs to the coalescence observation')
        if not reason.strip() or not evidence_ref.strip():
            raise ValueError('An observation note and source are required')
        with self._transaction():
            if self.state is None:
                raise ValueError('Declare initialization before adding an observation note')
            event = self._event('observation_annotation', observation=event_name, status=status,
                                reason=reason, evidence_ref=evidence_ref, source='operator_note')
            self.state.setdefault('observation_notes', []).append(event)
            self._save()

    def begin_point(self, point_id):
        with self._transaction():
            if not self.state:
                return {"initialization_kind": "unknown", "initialization_ref": ""}
            attempts = self.state["attempts"]
            if point_id not in attempts:
                previous = attempts[-1] if attempts else None
                self._event("point_attempt_started", point_id=point_id, preceding_attempt_point_id=previous)
                attempts.append(point_id)
                if self.state["first_attempt_point_id"] is None:
                    self.state["first_attempt_point_id"] = point_id
                self._save()
            return {"initialization_id": self.state["initialization_id"], "initialization_kind": self.state["kind"],
                    "initialization_ref": self.reference,
                    "initialization_events_ref": str(Path(self.reference).with_name("events.jsonl")).replace("\\", "/"),
                    "is_first_initialization_attempt": point_id == self.state["first_attempt_point_id"],
                    "preceding_attempt_point_id": attempts[attempts.index(point_id)-1] if attempts.index(point_id) else None}

    def committed(self, point_id, status):
        with self._transaction():
            if not self.state or point_id not in self.state["attempts"]:
                return {}
            if status in COMPLETE_STATUSES and self.state["first_complete_point_id"] is None:
                self._event("first_complete_point_committed", point_id=point_id, record_status=status)
                self.state["first_complete_point_id"] = point_id
                self._save()
            return {"is_first_initialization_complete": point_id == self.state["first_complete_point_id"]}
