"""Toolkit-neutral editing commands for linear pressure-plan documents."""

from __future__ import annotations

import copy
from typing import Any

from .pressure_plan_document import PressurePlanDocument, PressurePlanNode

PressurePhaseClipboard = dict[str, Any]


def rewire_linear_pressure_plan(document: PressurePlanDocument) -> None:
    for index, node in enumerate(document.nodes):
        node.next_node_id = (
            document.nodes[index + 1].node_id
            if index + 1 < len(document.nodes)
            else None
        )
    document.entry_node_id = document.nodes[0].node_id if document.nodes else ""


def copy_pressure_phase(
    document: PressurePlanDocument,
    node_id: str,
) -> PressurePhaseClipboard:
    node = document.find_node(node_id)
    if node is None:
        raise ValueError("Select a phase before copying")
    if node.locked_group:
        raise ValueError("Locked group phases cannot be copied individually")
    payload = copy.deepcopy(node.to_dict())
    payload["next_node_id"] = None
    payload.pop("created_at", None)
    return payload


def _next_copy_node_id(document: PressurePlanDocument, source_node_id: str) -> str:
    stem = str(source_node_id or "phase").strip() or "phase"
    candidate = f"{stem}_copy"
    existing = {node.node_id for node in document.nodes}
    suffix = 2
    while candidate in existing:
        candidate = f"{stem}_copy_{suffix}"
        suffix += 1
    return candidate


def paste_pressure_phase_after(
    document: PressurePlanDocument,
    clipboard: PressurePhaseClipboard,
    after_node_id: str,
) -> PressurePlanNode:
    if not isinstance(clipboard, dict) or not clipboard:
        raise ValueError("The phase clipboard is empty")
    target = document.find_node(after_node_id)
    if document.nodes and target is None:
        raise ValueError("Select a valid phase before pasting")
    if target is not None and target.locked_group:
        raise ValueError("Cannot paste into a locked group boundary")
    pasted = PressurePlanNode.from_dict(copy.deepcopy(clipboard))
    if pasted.locked_group:
        raise ValueError("Locked group phases cannot be pasted individually")
    pasted.node_id = _next_copy_node_id(document, pasted.node_id)
    pasted.next_node_id = None
    insert_at = document.nodes.index(target) + 1 if target is not None else 0
    document.nodes.insert(insert_at, pasted)
    rewire_linear_pressure_plan(document)
    return pasted


def duplicate_pressure_phase(
    document: PressurePlanDocument,
    node_id: str,
) -> PressurePlanNode:
    return paste_pressure_phase_after(
        document,
        copy_pressure_phase(document, node_id),
        node_id,
    )


def set_pressure_phase_locked(
    document: PressurePlanDocument,
    node_id: str,
    *,
    locked: bool,
) -> PressurePlanNode:
    """Set the existing schema lock without changing selection or topology."""

    node = document.find_node(node_id)
    if node is None:
        raise ValueError("Select a valid phase before changing its lock")
    node.locked_group = bool(locked)
    return node


__all__ = [
    "PressurePhaseClipboard",
    "copy_pressure_phase",
    "duplicate_pressure_phase",
    "paste_pressure_phase_after",
    "rewire_linear_pressure_plan",
    "set_pressure_phase_locked",
]
