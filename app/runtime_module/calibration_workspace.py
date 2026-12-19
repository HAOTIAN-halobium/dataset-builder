"""Candidate calibration lifecycle isolated from the active runtime geometry."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Callable, cast
from uuid import uuid4

from vision_module.calibration.calibration_snapshot import CalibrationSnapshot


@dataclass(frozen=True)
class CalibrationWorkspaceView:
    phase: str
    active_snapshot_id: str
    active_um_per_pixel: float | None
    candidate_available: bool
    action_available: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "active_snapshot_id": self.active_snapshot_id,
            "active_um_per_pixel": self.active_um_per_pixel,
            "candidate_available": self.candidate_available,
            "action_available": self.action_available,
            "reason": self.reason,
        }


class CalibrationWorkspace:
    def __init__(self, active_calibrator: Any, store: Any, *, frame_binding: dict[str, Any] | None = None):
        self.active_calibrator = active_calibrator
        self.store = store
        self.candidate_calibrator: Any | None = None
        self.active_snapshot_id = ""
        self._active_snapshot_json = ""
        self.context_id = uuid4().hex
        self.candidate_attempt_id = ""
        self.phase = "idle"
        self.last_reason = ""
        # This run owns direction and scale; a saved snapshot cannot replace them.
        self._requested_state = active_calibrator.export_state()
        self.frame_binding = None if frame_binding is None else dict(frame_binding)
        self._restore_persisted_active_snapshot()

    def _restore_persisted_active_snapshot(self) -> None:
        """Keep the in-memory authority and durable active pointer coherent."""

        loader = getattr(self.store, "load_active_snapshot", None)
        if not callable(loader):
            return
        try:
            snapshot = cast(CalibrationSnapshot | None, loader())
            if snapshot is None:
                return
            explicit_choice = (snapshot.evidence.get('selection_contract') == 'calibration_selection_v1'
                               and self.frame_binding is not None)
            match_fields = ('junction_pos',) if explicit_choice else ('junction_pos', 'real_width_um')
            if any(snapshot.state[key] != self._requested_state[key]
                   for key in match_fields) or (
                self.frame_binding is not None
                and snapshot.evidence.get("frame_binding") != self.frame_binding
            ):
                self.last_reason = "saved_calibration_incompatible_recalibrate"
                return
            self.active_calibrator.apply_state(snapshot.state)
            self.active_snapshot_id = snapshot.calibration_id
            self._active_snapshot_json = json.dumps(snapshot.to_dict())
            self.last_reason = "restored_active_snapshot"
        except Exception as exc:
            # A stale/corrupt pointer must not claim authority over a fresh
            # in-memory calibrator. The immutable snapshot itself is retained.
            restore_pointer = getattr(self.store, "restore_active_pointer", None)
            if callable(restore_pointer):
                restore_pointer(None)
            self.active_snapshot_id = ""
            self.last_reason = f"active_snapshot_restore_failed:{type(exc).__name__}"

    def begin(self, *, measurement_mode=None, real_width_um=None) -> Any:
        state = dict(self._requested_state)
        if measurement_mode is not None:
            state['measurement_mode'] = measurement_mode
        if real_width_um is not None:
            state['real_width_um'] = real_width_um
        options = {}
        if state.get("measurement_mode") == "pixel":
            options["measurement_mode"] = "pixel"
        candidate = self.active_calibrator.__class__(
            real_width_um=state["real_width_um"],
            junction_pos=str(state["junction_pos"]),
            **options,
        )
        self.candidate_calibrator = candidate
        self.candidate_attempt_id = f"CALATTEMPT_{uuid4().hex}"
        self.candidate_evidence = {}
        self.phase = "collecting"
        self.last_reason = ""
        return candidate

    def select_snapshot(self, snapshot):
        candidate = self.begin(measurement_mode=snapshot.state.get('measurement_mode', 'physical'),
                               real_width_um=snapshot.state['real_width_um'])
        candidate.apply_state(snapshot.state)
        self.candidate_evidence = dict(snapshot.evidence)
        self.phase = 'preview'
        return candidate

    def mark_preview(self, calibrated: bool) -> bool:
        candidate = self.candidate_calibrator
        if candidate is None or not bool(calibrated):
            self.cancel("candidate_calibration_failed")
            return False
        self.phase = "preview"
        return True

    def cancel(self, reason: str = "operator_cancelled") -> None:
        self.candidate_calibrator = None
        self.candidate_attempt_id = ""
        self.phase = "idle"
        self.last_reason = str(reason)

    def commit(self, *, evidence: dict[str, Any] | None = None) -> CalibrationSnapshot:
        candidate = self.candidate_calibrator
        if candidate is None or not bool(getattr(candidate, "geometry_ready", getattr(candidate, "is_calibrated", False))):
            raise RuntimeError("No confirmed channel geometry is available for commit")

        old_state = self.active_calibrator.export_state()
        old_pointer = self.store.read_active_pointer()
        bound_evidence = {**getattr(self, "candidate_evidence", {}), **dict(evidence or {})}
        if self.frame_binding is not None:
            bound_evidence["frame_binding"] = dict(self.frame_binding)
        bound_evidence["calibration_attempt_id"] = self.candidate_attempt_id
        bound_evidence["selection_contract"] = "calibration_selection_v1"
        bound_evidence["measurement_mode"] = getattr(candidate, "measurement_mode", "physical")
        snapshot = CalibrationSnapshot.from_state(
            candidate.export_state(), evidence=bound_evidence
        )
        self.store.persist_snapshot(snapshot)
        try:
            self.active_calibrator.apply_state(snapshot.state)
            self.store.write_active_pointer(snapshot)
        except Exception:
            self.active_calibrator.apply_state(old_state)
            self.store.restore_active_pointer(old_pointer)
            raise

        self.active_snapshot_id = snapshot.calibration_id
        self._active_snapshot_json = json.dumps(snapshot.to_dict())
        self.candidate_calibrator = None
        self.candidate_attempt_id = ""
        self.phase = "idle"
        self.last_reason = "committed"
        return snapshot

    def view(self, *, action_available: bool, reason: str = "") -> dict[str, Any]:
        active_scale = None
        if self.active_snapshot_id and bool(
            getattr(self.active_calibrator, "is_calibrated", False)
        ):
            active_scale = float(
                getattr(self.active_calibrator, "um_per_pixel", 0.0) or 0.0
            )
        result = CalibrationWorkspaceView(
            phase=self.phase,
            active_snapshot_id=self.active_snapshot_id,
            active_um_per_pixel=active_scale,
            candidate_available=self.candidate_calibrator is not None,
            action_available=bool(action_available),
            reason=str(reason or self.last_reason),
        ).to_dict()
        result['geometry_ready'] = bool(getattr(self.active_calibrator, 'geometry_ready', False))
        result['measurement_mode'] = getattr(self.active_calibrator, 'measurement_mode', 'physical')
        result['frame_binding'] = self.frame_binding
        # Cached only after durable commit/restore; never export a candidate as active.
        result['active_snapshot_json'] = self._active_snapshot_json
        result['context_id'] = self.context_id
        result['prepare_width_um'] = self._requested_state['real_width_um']
        return result
