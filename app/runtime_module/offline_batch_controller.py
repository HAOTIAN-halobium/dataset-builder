"""Shared controller for CLI and Qt projections of offline batch analysis."""

from __future__ import annotations

from config.application_paths import product_path_text

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from runtime_module.offline_batch_workflow import (
    AnalysisProfileRef,
    BatchProcessor,
    GeometryCalibrationRef,
    OfflineBatchReceipt,
    OfflineBatchRequest,
    OfflineBatchWorkflow,
)


def parse_sequence_selection(value: str) -> tuple[int, ...]:
    normalized = value.strip().replace("，", ",")
    if not normalized:
        return ()
    parsed = tuple(int(part.strip()) for part in normalized.split(",") if part.strip())
    if any(sequence < 0 for sequence in parsed):
        raise ValueError("SEQ values must be non-negative")
    return parsed


@dataclass(frozen=True)
class OfflineBatchViewState:
    configured: bool
    receipt: OfflineBatchReceipt | None
    source_dir: str
    output_dir: str
    selected_sequences: tuple[int, ...]
    save_data: bool
    profile_id: str
    profile_version: str
    channel_width_um: float
    channel_height_um: float
    calibration_id: str
    calibration_version: str
    calibration_strategy: str
    confirmed: bool
    source_notes: tuple[str, ...] = ()


class OfflineBatchController:
    """Own one queue while leaving scientific processing as an injected port."""

    def __init__(self, processor: BatchProcessor) -> None:
        self._processor = processor
        self._workflow: OfflineBatchWorkflow | None = None

    def configure(
        self,
        *,
        source_dir: str | Path,
        output_dir: str | Path,
        sequence_text: str,
        save_data: bool,
        profile_id: str,
        profile_version: str,
        channel_width_um: float,
        channel_height_um: float,
        calibration_id: str = "",
        calibration_version: str = "",
        calibration_strategy: str = "automatic_per_media",
        analysis_parameters: Mapping[str, object] | None = None,
        live_run_active: bool = False,
        include_unselected: bool = True,
        single_item: bool = False,
    ) -> OfflineBatchViewState:
        if not str(source_dir).strip() or not str(output_dir).strip():
            raise ValueError("Source and output directories are required")
        request = OfflineBatchRequest(
            source_dir=Path(product_path_text(source_dir)),
            output_dir=Path(product_path_text(output_dir)),
            selected_sequences=parse_sequence_selection(sequence_text),
            save_data=bool(save_data),
            analysis_profile=AnalysisProfileRef(profile_id, profile_version),
            geometry=GeometryCalibrationRef(
                float(channel_width_um),
                float(channel_height_um),
                calibration_id,
                calibration_version,
                calibration_strategy,
            ),
            analysis_parameters=dict(analysis_parameters or {}),
            live_run_active=bool(live_run_active),
            include_unselected=bool(include_unselected),
            single_item=bool(single_item),
        )
        self._workflow = OfflineBatchWorkflow(request)
        return self.view_state()

    def invalidate_confirmation(self) -> OfflineBatchViewState:
        if self._workflow is not None:
            self._workflow.confirmed = False
            self._workflow.confirmation_ref = ""
        return self.view_state()

    def invalidate(self) -> OfflineBatchViewState:
        self._workflow = None
        return self.view_state()

    def set_observers(
        self,
        on_event: Callable[[str, str, str], None] | None = None,
        on_preview: Callable[[object, int, int, str], None] | None = None,
        on_unsteady_review: Callable[[], bool | None] | None = None,
    ) -> None:
        workflow = self._require_workflow()
        workflow.request = replace(workflow.request, on_event=on_event, on_preview=on_preview,
                                   on_unsteady_review=on_unsteady_review)

    def preflight(self) -> OfflineBatchViewState:
        workflow = self._require_workflow()
        workflow.preflight()
        return self.view_state()

    def run(self) -> OfflineBatchViewState:
        self._require_workflow().run(self._processor)
        return self.view_state()

    def apply_calibration(self, keys, payload):
        from copy import deepcopy
        from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
        from runtime_module.offline_batch_workflow import BatchItemState
        snapshot = CalibrationSnapshot.from_dict(payload)
        workflow = self._require_workflow()
        if any(item.state is BatchItemState.RUNNING for item in workflow.items):
            raise RuntimeError('Wait until analysis finishes before changing calibration')
        selected = [item for item in workflow.items if item.item_key in keys]
        if len(selected) != len(set(keys)) or not selected:
            raise ValueError('Unknown queue selection')
        if any(item.state not in {BatchItemState.PENDING, BatchItemState.NEEDS_CALIBRATION} for item in selected):
            raise ValueError('Calibration can only be assigned to pending or deferred items')
        for item in selected:
            item.calibration_selection = deepcopy(snapshot.to_dict())
            item.state = BatchItemState.PENDING
            item.error = None
        workflow.confirmed = False
        workflow.confirmation_ref = ''
        return self.view_state()

    def select_items(self, keys: tuple[str, ...]) -> OfflineBatchViewState:
        self._require_workflow().select_items(keys)
        return self.view_state()

    def apply_supplement(self, item_key, context) -> OfflineBatchViewState:
        from data_module.offline_supplement_contract import OfflineSupplementContext
        from runtime_module.offline_batch_workflow import BatchItemState
        workflow = self._require_workflow()
        if not workflow.request.single_item or not workflow.request.save_data:
            raise ValueError('Formal supplementation requires Single Analysis with Save analysis data enabled')
        if any(item.state is BatchItemState.RUNNING for item in workflow.items):
            raise RuntimeError('Wait until analysis finishes before changing its purpose')
        item = next((item for item in workflow.items if item.item_key == item_key), None)
        if item is None or item.state not in {BatchItemState.PENDING, BatchItemState.NEEDS_CALIBRATION}:
            raise ValueError('Select one pending RAW item first')
        if context is not None:
            if not isinstance(context, OfflineSupplementContext) or not context.is_formal or not context.operator_confirmed or context.target is None:
                raise ValueError('An explicitly confirmed target is required')
            if Path(context.offline_source_path).resolve() != item.video_path.resolve():
                raise ValueError('Confirmed RAW source does not match this queue item')
            target_root = Path(context.target.dataset_root).resolve()
            output_root = workflow.request.output_dir.resolve()
            if target_root == output_root or target_root in output_root.parents or output_root in target_root.parents:
                raise ValueError('Save Offline evidence separately from the target Live dataset')
        item.supplement_context = context
        return self.invalidate_confirmation()

    def confirm(self, confirmation_ref: str) -> OfflineBatchViewState:
        self._require_workflow().confirm(confirmation_ref)
        return self.view_state()

    def retry_failed(self) -> OfflineBatchViewState:
        self._require_workflow().retry_failed(self._processor)
        return self.view_state()

    def request_stop(self) -> OfflineBatchViewState:
        self._require_workflow().request_stop()
        return self.view_state()

    def view_state(self) -> OfflineBatchViewState:
        workflow = self._workflow
        if workflow is None:
            return OfflineBatchViewState(
                False,
                None,
                "",
                "",
                (),
                True,
                "",
                "",
                0.0,
                0.0,
                "",
                "",
                "automatic_per_media",
                False,
            )
        request = workflow.request
        receipt = workflow.receipt() if workflow.items or workflow.discovered_count else None
        return OfflineBatchViewState(
            configured=True,
            receipt=receipt,
            source_dir=str(request.source_dir),
            output_dir=str(request.output_dir),
            selected_sequences=request.selected_sequences,
            save_data=request.save_data,
            profile_id=request.analysis_profile.profile_id,
            profile_version=request.analysis_profile.version,
            channel_width_um=request.geometry.channel_width_um,
            channel_height_um=request.geometry.channel_height_um,
            calibration_id=request.geometry.calibration_id,
            calibration_version=request.geometry.calibration_version,
            calibration_strategy=request.geometry.calibration_strategy,
            confirmed=workflow.confirmed,
            source_notes=tuple(workflow.source_notes),
        )

    def _require_workflow(self) -> OfflineBatchWorkflow:
        if self._workflow is None:
            raise RuntimeError("offline batch is not configured")
        return self._workflow

    def trace_context(self) -> dict:
        """Return declared sources and processor evidence; never scan outputs."""
        workflow = self._require_workflow()
        return {
            'analysis_parameters': dict(workflow.request.analysis_parameters),
            'items': [dict(item_key=item.item_key, point_id=item.point_id, sequence=item.sequence, source_path=str(item.video_path),
                           state=item.state.value, attempts=item.attempts,
                           result=dict(item.result_evidence)) for item in workflow.items],
        }


__all__ = ["OfflineBatchController", "OfflineBatchViewState", "parse_sequence_selection"]
