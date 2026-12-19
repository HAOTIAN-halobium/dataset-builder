"""Neutral notification emitted after authoritative point persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class DatasetCommitEvent:
    execution_mode: str
    output_dir: str
    index_filename: str
    run_id: str
    point_id: str
    seq_id: str
    transaction_id: str
    stage: str = "COMMITTED"

    def to_dict(self) -> dict:
        return asdict(self)

