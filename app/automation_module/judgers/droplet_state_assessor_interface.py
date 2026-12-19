# -*- coding: utf-8 -*-

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class DropletStateObservation:
    """
    Minimal input contract for one droplet observation.

    Retains only general fields likely to be useful across future models and rules, avoiding an
    interface tied to a legacy algorithm's private data structures.
    """

    tag: str
    diameter_um: Optional[float] = None
    timestamp: Optional[float] = None
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DropletStateAssessment:
    """
    Unified output of droplet-state assessment.

    accepted:
        Whether this droplet may enter the downstream data flow.

    should_cleanup_history:
        Whether the caller should perform a one-time cleanup of the scouting-phase history buffer.
        Supports the legacy rule that removes earlier misclassified records after locking into pure-
        droplet mode.
    """

    assessment_label: str
    accepted: bool
    is_locked: bool
    confidence: Optional[float] = None
    reason: str = ""
    should_cleanup_history: bool = False
    cleanup_keep_tags: Tuple[str, ...] = ()
    meta: Dict[str, Any] = field(default_factory=dict)


class DropletStateAssessorInterface(ABC):
    """
    Minimal boundary for future droplet-state assessment modules.

    the state assessor only extracts the current rules from the main workflow. It introduces no actual automated
    acquisition strategy and does not require future models to produce any particular scientific
    conclusion.
    """

    assessor_id = "unknown"

    @abstractmethod
    def reset(self) -> None:
        """Clear the internal assessment state."""

    @abstractmethod
    def assess_observation(
        self,
        observation: DropletStateObservation,
    ) -> DropletStateAssessment:
        """Consume a droplet observation and return the current assessment result."""

    @abstractmethod
    def get_status_snapshot(self) -> Dict[str, Any]:
        """Return a data-only state snapshot for debugging and the UI."""
