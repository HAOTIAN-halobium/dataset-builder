"""Validated runtime semantics shared by reusable pressure workflows."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

WORKFLOW_CONTRACT_KEY = "workflow_execution_contract"
WORKFLOW_CONTRACT_VERSION = 1

TERMINAL_RELEASE_STARTUP_GATE = "release_startup_gate"
TERMINAL_RETURN_MANUAL_READY = "return_manual_ready"
TERMINAL_CONTINUE_PLAN = "continue_plan"
TERMINAL_NONE = "none"
TERMINAL_ACTIONS = {
    TERMINAL_RELEASE_STARTUP_GATE,
    TERMINAL_RETURN_MANUAL_READY,
    TERMINAL_CONTINUE_PLAN,
    TERMINAL_NONE,
}

_SAFE_NAMESPACE = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$")


@dataclass(frozen=True)
class WorkflowExecutionContract:
    """Typed subset of metadata that is allowed to change runtime behavior."""

    workflow_kind: str
    profile_id: str
    evidence_namespace: str
    claim_boundary: str
    restart_anchor_purpose: str
    terminal_action: str
    manual_priming_required: bool = False
    campaign_eligible: bool = False
    version: int = WORKFLOW_CONTRACT_VERSION

    def __post_init__(self) -> None:
        if int(self.version) != WORKFLOW_CONTRACT_VERSION:
            raise ValueError(
                f"unsupported workflow contract version: {self.version}"
            )
        if not str(self.workflow_kind or "").strip():
            raise ValueError("workflow_kind is required")
        if not str(self.profile_id or "").strip():
            raise ValueError("profile_id is required")
        namespace = str(self.evidence_namespace or "").strip()
        if not _SAFE_NAMESPACE.fullmatch(namespace):
            raise ValueError(
                "evidence_namespace must be a relative lowercase slug without '..'"
            )
        if self.terminal_action not in TERMINAL_ACTIONS:
            raise ValueError(f"unsupported terminal_action: {self.terminal_action}")
        if not str(self.restart_anchor_purpose or "").strip():
            raise ValueError("restart_anchor_purpose is required")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": int(self.version),
            "workflow_kind": self.workflow_kind,
            "profile_id": self.profile_id,
            "evidence_namespace": self.evidence_namespace,
            "claim_boundary": self.claim_boundary,
            "restart_anchor_purpose": self.restart_anchor_purpose,
            "terminal_action": self.terminal_action,
            "manual_priming_required": bool(self.manual_priming_required),
            "campaign_eligible": bool(self.campaign_eligible),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> WorkflowExecutionContract:
        source = dict(value or {})
        return cls(
            version=int(source.get("version", WORKFLOW_CONTRACT_VERSION)),
            workflow_kind=str(source.get("workflow_kind") or ""),
            profile_id=str(source.get("profile_id") or ""),
            evidence_namespace=str(source.get("evidence_namespace") or ""),
            claim_boundary=str(source.get("claim_boundary") or ""),
            restart_anchor_purpose=str(
                source.get("restart_anchor_purpose") or "conditioning"
            ),
            terminal_action=str(source.get("terminal_action") or TERMINAL_NONE),
            manual_priming_required=bool(source.get("manual_priming_required", False)),
            campaign_eligible=bool(source.get("campaign_eligible", False)),
        )


def contract_from_metadata(
    metadata: Mapping[str, Any] | None,
) -> WorkflowExecutionContract | None:
    payload = dict(metadata or {}).get(WORKFLOW_CONTRACT_KEY)
    if payload is None:
        return None
    if not isinstance(payload, Mapping):
        raise TypeError("workflow_execution_contract must be an object")
    return WorkflowExecutionContract.from_mapping(payload)


def canonical_plan_sha256(plan_or_payload: Any) -> str:
    """Hash a plan snapshot without making a generic layer import an experiment."""

    payload = (
        plan_or_payload.to_dict()
        if hasattr(plan_or_payload, "to_dict")
        else dict(plan_or_payload)
    )
    metadata = dict(payload.get("metadata") or {})
    metadata.pop("canonical_plan_sha256", None)
    payload["metadata"] = metadata
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
