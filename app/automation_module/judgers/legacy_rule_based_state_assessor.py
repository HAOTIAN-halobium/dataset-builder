# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .droplet_state_assessor_interface import (
    DropletStateAssessment,
    DropletStateAssessorInterface,
    DropletStateObservation,
)


class LegacyRuleBasedStateAssessor(DropletStateAssessorInterface):
    """
    Current legacy rule-based droplet-state assessor.

    Preserves the original offline workflow behavior:
    1. Collect the first N droplet labels.
    2. Use the SPHERE fraction to decide whether to lock into pure-droplet mode.
    3. Once locked, reject subsequent PLUG/SQUEEZED observations.
    """

    assessor_id = "legacy_rule_based"

    def __init__(
        self,
        *,
        initial_window_size: int = 13,
        sphere_ratio_threshold: float = 0.6,
        pure_state_tag: str = "SPHERE",
        rejected_tags_after_pure_lock: Optional[List[str]] = None,
    ):
        self.initial_window_size = max(1, int(initial_window_size))
        self.sphere_ratio_threshold = float(sphere_ratio_threshold)
        self.pure_state_tag = str(pure_state_tag or "SPHERE").upper()
        rejected = rejected_tags_after_pure_lock or ["PLUG", "SQUEEZED"]
        self.rejected_tags_after_pure_lock = tuple(
            str(tag or "").upper() for tag in rejected if str(tag or "").strip()
        )
        self.reset()

    def reset(self) -> None:
        self._init_buffer: List[str] = []
        self._is_locked = False
        self._is_pure_sphere_mode = False
        self._last_sphere_ratio: Optional[float] = None
        self._intercepted_count = 0

    def assess_observation(
        self,
        observation: DropletStateObservation,
    ) -> DropletStateAssessment:
        tag = str(observation.tag or "UNKNOWN").upper()
        if not self._is_locked:
            return self._assess_during_initialization(tag)
        return self._assess_after_lock(tag)

    def get_status_snapshot(self) -> Dict[str, Any]:
        return {
            "assessor_id": self.assessor_id,
            "is_locked": self._is_locked,
            "is_pure_sphere_mode": self._is_pure_sphere_mode,
            "initial_window_size": self.initial_window_size,
            "observed_init_count": len(self._init_buffer),
            "sphere_ratio_threshold": self.sphere_ratio_threshold,
            "sphere_ratio": self._last_sphere_ratio,
            "intercepted_count": self._intercepted_count,
        }

    def _assess_during_initialization(self, tag: str) -> DropletStateAssessment:
        self._init_buffer.append(tag)
        sphere_count = sum(1 for item in self._init_buffer if item == self.pure_state_tag)
        sphere_ratio = sphere_count / len(self._init_buffer)
        self._last_sphere_ratio = sphere_ratio

        if len(self._init_buffer) < self.initial_window_size:
            return DropletStateAssessment(
                assessment_label="INITIALIZING",
                accepted=True,
                is_locked=False,
                confidence=sphere_ratio,
                reason="collecting_initial_droplet_window",
                meta=self.get_status_snapshot(),
            )

        self._is_locked = True
        self._is_pure_sphere_mode = sphere_ratio > self.sphere_ratio_threshold
        label = "PURE_SPHERE_LOCKED" if self._is_pure_sphere_mode else "MIXED_FLOW_LOCKED"
        reason = "locked_pure_sphere_mode" if self._is_pure_sphere_mode else "locked_mixed_flow_mode"

        return DropletStateAssessment(
            assessment_label=label,
            accepted=True,
            is_locked=True,
            confidence=sphere_ratio,
            reason=reason,
            should_cleanup_history=self._is_pure_sphere_mode,
            cleanup_keep_tags=(self.pure_state_tag,) if self._is_pure_sphere_mode else (),
            meta=self.get_status_snapshot(),
        )

    def _assess_after_lock(self, tag: str) -> DropletStateAssessment:
        label = "PURE_SPHERE_LOCKED" if self._is_pure_sphere_mode else "MIXED_FLOW_LOCKED"
        if self._is_pure_sphere_mode and tag in self.rejected_tags_after_pure_lock:
            self._intercepted_count += 1
            return DropletStateAssessment(
                assessment_label=label,
                accepted=False,
                is_locked=True,
                confidence=self._last_sphere_ratio,
                reason="rejected_non_sphere_after_pure_lock",
                meta=self.get_status_snapshot(),
            )

        return DropletStateAssessment(
            assessment_label=label,
            accepted=True,
            is_locked=True,
            confidence=self._last_sphere_ratio,
            reason="accepted_after_lock",
            meta=self.get_status_snapshot(),
        )
