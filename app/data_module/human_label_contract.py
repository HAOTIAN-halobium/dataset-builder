from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable, Optional


HUMAN_LABEL_SCHEMA_VERSION = "1.0.0"
UNANNOTATED = "unannotated"
DRAFT = "draft"
CONFIRMED = "confirmed"
HUMAN_LABEL_CONFIRMATION_STATES = (UNANNOTATED, DRAFT, CONFIRMED)

HUMAN_LABEL_FIELDS = [
    "manual_droplet_generation_state_label",
    "manual_label_confirmation_state",
    "manual_label_provenance",
    "manual_label_note",
    "manual_label_schema_version",
    "manual_label_evidence_refs",
]


@dataclass(frozen=True)
class HumanLabelRecord:
    """Reserved human label only; it contains no inferred model verdict."""

    droplet_generation_state_label: Optional[str] = None
    confirmation_state: str = UNANNOTATED
    provenance: Optional[str] = None
    note: Optional[str] = None
    schema_version: str = HUMAN_LABEL_SCHEMA_VERSION
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self):
        state = str(self.confirmation_state or "").strip().lower()
        if state not in HUMAN_LABEL_CONFIRMATION_STATES:
            raise ValueError(f"unsupported human label confirmation state: {state}")
        label = str(self.droplet_generation_state_label or "").strip()
        if state == UNANNOTATED and label:
            raise ValueError("unannotated records cannot contain a state label")
        if state == CONFIRMED and not label:
            raise ValueError("confirmed records require a human state label")
        object.__setattr__(self, "confirmation_state", state)
        object.__setattr__(self, "droplet_generation_state_label", label or None)
        object.__setattr__(self, "provenance", _optional_text(self.provenance))
        object.__setattr__(self, "note", _optional_text(self.note))
        object.__setattr__(
            self,
            "evidence_refs",
            tuple(str(item).strip() for item in self.evidence_refs if str(item).strip()),
        )

    def to_storage(self) -> dict:
        return {
            "manual_droplet_generation_state_label": (
                self.droplet_generation_state_label or ""
            ),
            "manual_label_confirmation_state": self.confirmation_state,
            "manual_label_provenance": self.provenance or "",
            "manual_label_note": self.note or "",
            "manual_label_schema_version": self.schema_version,
            "manual_label_evidence_refs": (
                json.dumps(list(self.evidence_refs), ensure_ascii=True, separators=(",", ":"))
                if self.evidence_refs
                else ""
            ),
        }


def empty_human_label_fields() -> dict:
    return HumanLabelRecord().to_storage()


def confirmed_human_label(
    label,
    *,
    provenance=None,
    note=None,
    evidence_refs: Iterable[str] = (),
) -> HumanLabelRecord:
    return HumanLabelRecord(
        droplet_generation_state_label=str(label),
        confirmation_state=CONFIRMED,
        provenance=provenance,
        note=note,
        evidence_refs=tuple(evidence_refs),
    )


def _optional_text(value):
    text = str(value or "").strip()
    return text or None
