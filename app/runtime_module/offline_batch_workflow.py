"""Deterministic, UI-neutral queue contract for offline batch analysis."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

_SEQ_PATTERN = re.compile(r"SEQ_(\d+)", re.IGNORECASE)
_RAW_MEDIA_SUFFIXES = {".avi", ".mp4"}


def is_raw_live_media(path: Path) -> bool:
    """Admit retained RAW_live media; UI overlay recordings are not a source."""

    if not path.is_file() or path.suffix.lower() not in _RAW_MEDIA_SUFFIXES:
        return False
    name = path.name.upper()
    return "_RAW_" in name and "_UI_" not in name


class BatchItemState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    SKIPPED = "skipped"
    FAILED = "failed"
    STOPPED = "stopped"
    NEEDS_CALIBRATION = "needs_calibration"


@dataclass(frozen=True)
class AnalysisProfileRef:
    profile_id: str
    version: str


@dataclass(frozen=True)
class GeometryCalibrationRef:
    channel_width_um: float
    channel_height_um: float
    calibration_id: str = ""
    calibration_version: str = ""
    calibration_strategy: str = "automatic_per_media"
    measurement_mode: str = "physical"


@dataclass(frozen=True)
class OfflineBatchRequest:
    source_dir: Path
    output_dir: Path
    selected_sequences: tuple[int, ...]
    save_data: bool
    analysis_profile: AnalysisProfileRef
    geometry: GeometryCalibrationRef
    analysis_parameters: Mapping[str, object] = field(default_factory=dict)
    live_run_active: bool = False
    allow_source_overwrite: bool = False
    include_unselected: bool = True
    should_stop: Callable[[], bool] | None = None
    single_item: bool = False
    on_event: Callable[[str, str, str], None] | None = None
    on_preview: Callable[[object, int, int, str], None] | None = None
    on_unsteady_review: Callable[[], bool | None] | None = None


@dataclass
class OfflineBatchItem:
    sequence: int
    video_path: Path
    state: BatchItemState = BatchItemState.PENDING
    attempts: int = 0
    error: str | None = None
    result_detail: str = ""
    result_evidence: dict = field(default_factory=dict)
    point_id: str = ""
    item_key: str = ""
    calibration_selection: dict | None = None
    supplement_context: object | None = None
    profile_match: dict = field(default_factory=dict)


@dataclass(frozen=True)
class OfflineBatchReceipt:
    discovered: int
    selected: int
    passed: int
    skipped: int
    failed: int
    pending: int
    stopped: bool
    confirmed: bool
    confirmation_ref: str
    profile_identity: tuple[str, str]
    geometry_identity: tuple[float, float, str, str]
    calibration_strategy: str
    item_states: tuple[tuple[int, str, int, str | None], ...]
    item_details: tuple[dict, ...] = ()
    needs_calibration: int = 0


class BatchProcessorResult(StrEnum):
    PASSED = "passed"
    SKIPPED = "skipped"
    STOPPED = "stopped"
    NEEDS_CALIBRATION = "needs_calibration"


BatchProcessor = Callable[
    [OfflineBatchItem, OfflineBatchRequest], BatchProcessorResult | None
]


@dataclass
class OfflineBatchWorkflow:
    request: OfflineBatchRequest
    items: list[OfflineBatchItem] = field(default_factory=list)
    stopped: bool = False
    discovered_count: int = 0
    selected_count: int = 0
    confirmed: bool = False
    confirmation_ref: str = ""
    source_notes: list[str] = field(default_factory=list)

    def preflight(self) -> tuple[OfflineBatchItem, ...]:
        source = self.request.source_dir.resolve()
        output = self.request.output_dir.resolve()
        if not source.is_dir():
            raise ValueError("source_dir must be an existing directory")
        if not output.is_dir():
            raise ValueError("output_dir must be an existing directory")
        if source == output or source in output.parents:
            raise ValueError("output_dir must be separate from and outside source_dir")
        if self.request.allow_source_overwrite:
            raise ValueError("raw/source overwrite is prohibited")
        if self.request.live_run_active:
            raise RuntimeError("offline batch is unavailable while Run is active")
        profile = self.request.analysis_profile
        if not profile.profile_id.strip() or not profile.version.strip():
            raise ValueError("analysis profile identity and version are required")
        geometry = self.request.geometry
        if geometry.measurement_mode not in {"physical", "pixel"}:
            raise ValueError("Unknown measurement mode")
        if geometry.measurement_mode == "physical" and (geometry.channel_width_um <= 0 or geometry.channel_height_um <= 0):
            raise ValueError("positive channel geometry is required")
        if geometry.calibration_strategy != "automatic_per_media":
            raise ValueError(
                "legacy offline calibration strategy must be automatic_per_media"
            )
        selected = set(self.request.selected_sequences)
        if self.request.single_item and selected and len(self.request.selected_sequences) != 1:
            raise ValueError("Single Analysis requires exactly one SEQ selection")
        if any(sequence < 0 for sequence in selected):
            raise ValueError("selected SEQ values must be non-negative")

        discovered: list[OfflineBatchItem] = []
        from data_module.point_layout import metadata_paths, dataset_path
        import json
        candidates = {}
        source_profiles = {}
        self.source_notes = []
        for metadata_path in metadata_paths(source):
            metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
            streams = metadata.get('recording_streams') or {}
            if streams.get('ui') is False and streams.get('raw') is False:
                identity = str(metadata.get('seq_id') or metadata.get('point_id') or metadata_path.parent.name)
                self.source_notes.append(f'{identity}: No video was requested; video reanalysis is unavailable.')
                continue
            recording = metadata.get('recording_result') or {}
            raw = recording.get('raw') or {}
            if 'raw' in recording:
                references = [raw['file']] if raw.get('requested') and raw.get('file') else []
            else:
                # Older live points explicitly list analysis sources but have no
                # per-stream result. Preserve their existing RAW eligibility rule;
                # never infer a point join from the filename or use UI as RAW.
                references = list((metadata.get('assets') or {}).get('source_video_refs') or [])
                references = [ref for ref in references if is_raw_live_media(dataset_path(source, ref))]
                if metadata.get('execution_mode') == 'offline':
                    references = []
            for reference in references:
                path = dataset_path(source, reference)
                seq_id = str(metadata.get('seq_id', ''))
                match = re.fullmatch(r'SEQ_(\d+)', seq_id)
                if match is None:
                    raise ValueError('Point metadata has no valid sequence identity: ' + str(metadata_path))
                if path in candidates:
                    raise ValueError('Multiple points reference the same RAW media: ' + str(path))
                if not path.is_file():
                    raise ValueError('Declared RAW media is missing: ' + str(path))
                candidates[path] = (int(match.group(1)), str(metadata['point_id']))
                source_profiles[path] = dict(actual_algorithm=metadata.get('actual_algorithm') or {},
                    vision_recipe_sequence=metadata.get('vision_recipe_sequence') or '')
        for path in sorted(source.iterdir(), key=lambda item: item.name.casefold()):
            if not is_raw_live_media(path):
                continue
            match = _SEQ_PATTERN.search(path.name)
            if match is None:
                continue
            candidates.setdefault(path.resolve(), (int(match.group(1)), ''))
        for path, (sequence, point_id) in sorted(candidates.items(), key=lambda item: (item[1][0], str(item[0]))):
            if selected and sequence not in selected:
                if not self.request.include_unselected:
                    continue
                state = BatchItemState.SKIPPED
            else:
                state = BatchItemState.PENDING
            discovered.append(
                OfflineBatchItem(sequence=sequence, video_path=path, state=state, point_id=point_id,
                    item_key=("point:" + point_id) if point_id else "legacy:" + path.relative_to(source).as_posix())
            )
        self.discovered_count = len(discovered)
        from runtime_module.offline_profile_matching import match_source_profile, SOURCE_LIVE_PROFILE
        from vision_module.recipes.loader import VisionRecipeLoader
        loader = VisionRecipeLoader()
        for item in discovered:
            item.profile_match = match_source_profile(source_profiles.get(item.video_path, {}), loader)
            if self.request.analysis_profile.profile_id != SOURCE_LIVE_PROFILE:
                selected_recipe = self.request.analysis_profile.profile_id
                try:
                    selected_recipe = loader.resolve(selected_recipe).recipe_id
                except (ValueError, OSError):
                    pass
                if item.profile_match.get('recipe_id') != selected_recipe:
                    item.profile_match['message'] = ('Explicit profile: ' + selected_recipe +
                        '. This differs from the source Live recipe or source equivalence is unverified. ' +
                        item.profile_match['message'])
        duplicate_sequences = sorted(
            sequence
            for sequence, count in Counter(item.sequence for item in discovered).items()
            if count > 1
        )
        keys = [item.item_key for item in discovered]
        if len(keys) != len(set(keys)):
            raise ValueError('Point identity references multiple RAW assets; explicit asset disambiguation is required')
        ambiguous = [seq for seq in duplicate_sequences if selected or
                     any(not item.point_id for item in discovered if item.sequence == seq)]
        if ambiguous:
            rendered = ", ".join(str(value) for value in ambiguous)
            raise ValueError(f"SEQ identity is ambiguous: {rendered}; select explicit point identities")
        self.items = discovered
        self.selected_count = sum(
            item.state is not BatchItemState.SKIPPED for item in self.items
        )
        if self.request.single_item and self.selected_count != 1:
            if selected:
                self.items = []
                raise ValueError("Single Analysis requires exactly one matching RAW file")
            for item in self.items:
                item.state = BatchItemState.SKIPPED
            self.selected_count = 0
        self.stopped = False
        self.confirmed = False
        self.confirmation_ref = ""
        return tuple(self.items)

    def select_items(self, keys: tuple[str, ...]) -> OfflineBatchReceipt:
        if any(item.attempts for item in self.items):
            raise RuntimeError('Preflight a new queue before changing an executed selection')
        known = {item.item_key for item in self.items}
        if len(keys) != len(set(keys)) or not set(keys).issubset(known):
            raise ValueError('Unknown or duplicate point/asset selection')
        if self.request.single_item and len(keys) > 1:
            raise ValueError('Single Analysis requires one selected point')
        for item in self.items:
            item.state = BatchItemState.PENDING if item.item_key in keys else BatchItemState.SKIPPED
        self.selected_count = len(keys)
        self.confirmed = False
        self.confirmation_ref = ''
        return self.receipt()

    def confirm(self, confirmation_ref: str) -> OfflineBatchReceipt:
        if not self.items and self.discovered_count == 0:
            raise RuntimeError("offline batch must be preflighted before confirmation")
        if self.selected_count == 0 or (self.request.single_item and self.selected_count != 1):
            raise ValueError("Select one point for Single Analysis, or at least one point for Batch")
        if not confirmation_ref.strip():
            raise ValueError("explicit human confirmation reference is required")
        if self.request.live_run_active:
            raise RuntimeError("offline batch cannot be confirmed while Run is active")
        from runtime_module.offline_profile_matching import SOURCE_LIVE_PROFILE
        if self.request.analysis_profile.profile_id == SOURCE_LIVE_PROFILE:
            unresolved = [item for item in self.items if item.state is BatchItemState.PENDING
                          and item.profile_match.get('status') != 'matched']
            if unresolved:
                raise ValueError('Source Live profile unresolved for ' + unresolved[0].video_path.name
                                 + '. ' + unresolved[0].profile_match.get('message', 'Select a profile explicitly.'))
        self.confirmed = True
        self.confirmation_ref = confirmation_ref.strip()
        return self.receipt()

    def run(self, processor: BatchProcessor) -> OfflineBatchReceipt:
        if not self.confirmed:
            raise RuntimeError("offline batch requires explicit confirmation")
        self.request = replace(
            self.request,
            should_stop=lambda: bool(self.stopped),
        )
        for item in self.items:
            if self.stopped:
                break
            if item.state is not BatchItemState.PENDING:
                continue
            self._run_item(item, processor)
        # Deferred media are listed together after the normal pass, never retried blindly.
        self.items.sort(key=lambda item: item.state is BatchItemState.NEEDS_CALIBRATION)
        return self.receipt()

    def resolve_calibration(self, item_key, snapshot):
        from copy import deepcopy
        from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
        payload = CalibrationSnapshot.from_dict(snapshot).to_dict()
        item = next((item for item in self.items if item.item_key == item_key), None)
        if item is None or item.state is not BatchItemState.NEEDS_CALIBRATION:
            raise ValueError('Select an item awaiting manual calibration')
        if any(entry.state is BatchItemState.RUNNING for entry in self.items):
            raise RuntimeError('Wait until the current item finishes')
        item.calibration_selection = deepcopy(payload)
        item.state = BatchItemState.PENDING
        item.error = None
        return self.receipt()

    def retry_failed(self, processor: BatchProcessor) -> OfflineBatchReceipt:
        if self.stopped:
            return self.receipt()
        for item in self.items:
            if item.state is BatchItemState.FAILED:
                item.state = BatchItemState.PENDING
                item.error = None
        return self.run(processor)

    def request_stop(self) -> OfflineBatchReceipt:
        self.stopped = True
        return self.receipt()

    def receipt(self) -> OfflineBatchReceipt:
        counts = {state: 0 for state in BatchItemState}
        for item in self.items:
            counts[item.state] += 1
        return OfflineBatchReceipt(
            discovered=self.discovered_count,
            selected=self.selected_count,
            passed=counts[BatchItemState.PASSED],
            skipped=counts[BatchItemState.SKIPPED],
            failed=counts[BatchItemState.FAILED],
            needs_calibration=counts[BatchItemState.NEEDS_CALIBRATION],
            pending=counts[BatchItemState.PENDING] + counts[BatchItemState.RUNNING],
            stopped=self.stopped,
            confirmed=self.confirmed,
            confirmation_ref=self.confirmation_ref,
            profile_identity=(
                self.request.analysis_profile.profile_id,
                self.request.analysis_profile.version,
            ),
            geometry_identity=(
                self.request.geometry.channel_width_um,
                self.request.geometry.channel_height_um,
                self.request.geometry.calibration_id,
                self.request.geometry.calibration_version,
            ),
            calibration_strategy=self.request.geometry.calibration_strategy,
            item_details=tuple(dict(item_key=item.item_key, point_id=item.point_id,
                sequence=item.sequence, source_path=str(item.video_path), state=item.state.value,
                attempts=item.attempts, error=item.error, result_detail=item.result_detail,
                result=dict(item.result_evidence),
                profile_match=dict(item.profile_match),
                supplement=(item.supplement_context.to_point_metadata() if item.supplement_context else {})) for item in self.items),
            item_states=tuple(
                (item.sequence, item.state.value, item.attempts, item.error)
                for item in self.items
            ),
        )

    def _run_item(self, item: OfflineBatchItem, processor: BatchProcessor) -> None:
        item.state = BatchItemState.RUNNING
        item.result_detail = ""
        item.result_evidence = {}
        item.attempts += 1
        if self.request.on_event is not None:
            self.request.on_event("item_started", item.item_key, str(item.video_path))
        try:
            result = processor(item, self.request)
        except Exception as exc:  # noqa: BLE001 - isolate arbitrary processor failures
            item.state = BatchItemState.FAILED
            item.error = f"{type(exc).__name__}: {exc}"
        else:
            if result is BatchProcessorResult.SKIPPED:
                item.state = BatchItemState.SKIPPED
            elif result is BatchProcessorResult.NEEDS_CALIBRATION:
                item.state = BatchItemState.NEEDS_CALIBRATION
            elif result is BatchProcessorResult.STOPPED:
                item.state = BatchItemState.STOPPED
            else:
                item.state = BatchItemState.PASSED
            item.error = None
        if self.request.on_event is not None:
            kind = "session_stopped" if item.state is BatchItemState.STOPPED else f"item_{item.state.value}"
            self.request.on_event(kind, item.item_key, item.error or item.result_detail)


__all__ = [
    "is_raw_live_media",
    "AnalysisProfileRef",
    "BatchItemState",
    "BatchProcessor",
    "BatchProcessorResult",
    "GeometryCalibrationRef",
    "OfflineBatchItem",
    "OfflineBatchReceipt",
    "OfflineBatchRequest",
    "OfflineBatchWorkflow",
]
