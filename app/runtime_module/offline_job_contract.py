"""Typed Offline Main contracts shared by Single Analysis and Smart Batch.

The module is COMPONENT-free and media-passive.  Catalog discovery occurs only when
``discover`` is explicitly called and never opens a media stream.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from runtime_module.offline_batch_workflow import (
    AnalysisProfileRef,
    BatchItemState,
    GeometryCalibrationRef,
    OfflineBatchItem,
    OfflineBatchRequest,
    is_raw_live_media,
)

_SEQ_PATTERN = re.compile(r"SEQ_(\d+)", re.IGNORECASE)


class OfflineMode(StrEnum):
    SINGLE = "single"
    SMART_BATCH = "smart_batch"


@dataclass(frozen=True)
class OfflineSourceIdentity:
    path: Path
    run_id: str = ""
    point_id: str = ""
    media_id: str = ""
    sequence: int | None = None

    @property
    def stable_id(self) -> str:
        if self.media_id.strip():
            return f"media:{self.media_id.strip()}"
        if self.run_id.strip() and self.point_id.strip():
            return f"run:{self.run_id.strip()}/point:{self.point_id.strip()}"
        sequence = "unknown" if self.sequence is None else str(self.sequence)
        return f"seq:{sequence}/file:{self.path.name}"


@dataclass(frozen=True)
class OfflinePressureContext:
    targets_mbar: tuple[tuple[str, float], ...]
    provenance: str
    source_ref: str
    transition_from_mbar: tuple[tuple[str, float], ...] = ()

    def target_map(self) -> dict[str, float]:
        result = dict(self.targets_mbar)
        if len(result) != len(self.targets_mbar):
            raise ValueError("pressure context contains duplicate channel IDs")
        return result

    def require_legacy_oil_water(self) -> tuple[float, float]:
        targets = self.target_map()
        if set(targets) != {"oil", "water"}:
            raise ValueError(
                "legacy process_video requires the explicit Oil/Water compatibility profile"
            )
        return float(targets["oil"]), float(targets["water"])


@dataclass(frozen=True)
class OfflineJobSpec:
    job_id: str
    mode: OfflineMode
    source: OfflineSourceIdentity
    output_dir: Path
    profile: AnalysisProfileRef
    geometry: GeometryCalibrationRef
    pressure: OfflinePressureContext
    analysis_parameters: Mapping[str, object] = field(default_factory=dict)
    save_data: bool = True
    selected: bool = True
    compatibility_profile: str = ""

    def validate(self) -> None:
        source = self.source.path.resolve()
        output = self.output_dir.resolve()
        if not source.is_file():
            raise ValueError("offline source must be an existing file")
        if not output.is_dir():
            raise ValueError("offline output must be an existing directory")
        if source.parent == output or source.parent in output.parents:
            raise ValueError("offline output must be separate from the source directory")
        if not self.job_id.strip():
            raise ValueError("offline job_id is required")
        if not self.profile.profile_id.strip() or not self.profile.version.strip():
            raise ValueError("analysis profile ID and version are required")
        if self.geometry.channel_width_um <= 0 or self.geometry.channel_height_um <= 0:
            raise ValueError("positive geometry is required")
        if self.geometry.calibration_strategy != "automatic_per_media":
            raise ValueError(
                "legacy process_video calibration must be automatic_per_media"
            )
        if not self.pressure.provenance.strip() or not self.pressure.source_ref.strip():
            raise ValueError("pressure provenance and source reference are required")
        self.pressure.target_map()

    def require_legacy_process_video(self) -> tuple[float, float]:
        if self.compatibility_profile != "legacy-oil-water-v1":
            raise ValueError(
                "process_video binding requires compatibility_profile=legacy-oil-water-v1"
            )
        return self.pressure.require_legacy_oil_water()


@dataclass(frozen=True)
class OfflineSourceCatalog:
    source_dir: Path
    items: tuple[OfflineSourceIdentity, ...]

    @classmethod
    def discover(cls, source_dir: str | Path) -> OfflineSourceCatalog:
        root = Path(source_dir).resolve()
        if not root.is_dir():
            raise ValueError("source_dir must be an existing directory")
        items: list[OfflineSourceIdentity] = []
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if not is_raw_live_media(path):
                continue
            match = _SEQ_PATTERN.search(path.name)
            items.append(
                OfflineSourceIdentity(
                    path=path.resolve(),
                    sequence=None if match is None else int(match.group(1)),
                )
            )
        return cls(source_dir=root, items=tuple(items))

    def select_sequences(self, sequences: Iterable[int]) -> tuple[OfflineSourceIdentity, ...]:
        requested = tuple(int(value) for value in sequences)
        counts = Counter(item.sequence for item in self.items if item.sequence is not None)
        ambiguous = sorted(value for value in set(requested) if counts[value] > 1)
        if ambiguous:
            rendered = ", ".join(str(value) for value in ambiguous)
            raise ValueError(f"SEQ selection is ambiguous: {rendered}")
        missing = sorted(value for value in set(requested) if counts[value] == 0)
        if missing:
            rendered = ", ".join(str(value) for value in missing)
            raise ValueError(f"SEQ selection was not found: {rendered}")
        selected = set(requested)
        return tuple(item for item in self.items if item.sequence in selected)


def ensure_unique_source_identity(items: Iterable[OfflineSourceIdentity]) -> None:
    identities = [item.stable_id for item in items]
    duplicate = sorted(key for key, count in Counter(identities).items() if count > 1)
    if duplicate:
        raise ValueError(f"duplicate offline source identity: {', '.join(duplicate)}")


def adapt_legacy_batch_request(
    request: OfflineBatchRequest,
    items: Iterable[OfflineBatchItem],
    *,
    pressure_by_sequence: Mapping[int, OfflinePressureContext],
    mode: OfflineMode,
    compatibility_profile: str,
) -> tuple[OfflineJobSpec, ...]:
    """Adapt the retained CLI/controller queue without inventing provenance."""

    jobs: list[OfflineJobSpec] = []
    for item in items:
        pressure = pressure_by_sequence.get(item.sequence)
        if pressure is None:
            raise ValueError(
                f"complete pressure context is missing for SEQ {item.sequence}"
            )
        source = OfflineSourceIdentity(
            path=item.video_path.resolve(),
            sequence=item.sequence,
        )
        jobs.append(
            OfflineJobSpec(
                job_id=source.stable_id.replace("/", "__"),
                mode=mode,
                source=source,
                output_dir=request.output_dir,
                profile=request.analysis_profile,
                geometry=request.geometry,
                pressure=pressure,
                analysis_parameters=request.analysis_parameters,
                save_data=request.save_data,
                selected=item.state is not BatchItemState.SKIPPED,
                compatibility_profile=compatibility_profile,
            )
        )
    ensure_unique_source_identity(job.source for job in jobs)
    return tuple(jobs)


__all__ = [
    "OfflineJobSpec",
    "OfflineMode",
    "OfflinePressureContext",
    "OfflineSourceCatalog",
    "OfflineSourceIdentity",
    "adapt_legacy_batch_request",
    "ensure_unique_source_identity",
]
