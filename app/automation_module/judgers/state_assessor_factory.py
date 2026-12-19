# -*- coding: utf-8 -*-

from __future__ import annotations

from .legacy_rule_based_state_assessor import LegacyRuleBasedStateAssessor


def create_state_assessor(assessor_name=None):
    """
    Minimal factory boundary for the state assessor.

    The default remains the legacy rule-based implementation, but the main workflow no longer
    depends directly on that inline logic.
    Future model-based state assessors should continue to use this factory boundary.
    """

    normalized = str(assessor_name or "legacy_rule_based").strip().lower()
    if normalized in {"", "legacy_rule_based", "legacy"}:
        return LegacyRuleBasedStateAssessor()

    raise ValueError(f"Unknown droplet state assessor: {normalized}")
