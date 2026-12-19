"""Frozen contracts for ordinary analysis and formal offline supplements."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional


ORDINARY = "ordinary"
FORMAL_SUPPLEMENT = "formal_supplement"


@dataclass(frozen=True)
class LivePointTarget:
    dataset_root: str
    dataset_identity: str
    run_id: str
    point_id: str
    seq_id: str
    target_fingerprint: str
    point_metadata_path: str
    oil_before_mbar: Optional[float]
    oil_after_mbar: float
    water_before_mbar: Optional[float]
    water_after_mbar: float
    generation_state_sequence: str = ""
    vision_recipe_sequence: str = ""
    source_video_ref: str = ""
    existing_supplement_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class OfflineSupplementContext:
    mode: str = ORDINARY
    target: Optional[LivePointTarget] = None
    operator_confirmed: bool = False
    offline_source_path: str = ""
    offline_source_sha256: str = ""

    @classmethod
    def ordinary(cls) -> "OfflineSupplementContext":
        return cls()

    @property
    def is_formal(self) -> bool:
        return self.mode == FORMAL_SUPPLEMENT

    def to_point_metadata(self) -> dict:
        payload = {
            "offline_analysis_mode": self.mode,
            "formal_supplement_operator_confirmed": bool(self.operator_confirmed),
        }
        if self.target is not None:
            payload.update(
                {
                    "formal_supplement_target_dataset_identity": self.target.dataset_identity,
                    "formal_supplement_target_run_id": self.target.run_id,
                    "formal_supplement_target_point_id": self.target.point_id,
                    "formal_supplement_target_seq_id": self.target.seq_id,
                    "formal_supplement_target_fingerprint": self.target.target_fingerprint,
                    "formal_supplement_source_sha256": self.offline_source_sha256,
                }
            )
        return payload


@dataclass(frozen=True)
class SupplementLinkResult:
    status: str
    supplement_id: str = ""
    authoritative_path: str = ""
    candidate_sidecar_path: str = ""
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
