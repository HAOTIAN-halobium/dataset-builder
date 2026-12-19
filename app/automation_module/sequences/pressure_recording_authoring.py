"""Atomic video-choice edits; no changes to pressure or scientific step purpose."""
from contracts_module.recording_selection import (
    RecordingSelection, recording_selection, with_recording_selection,
)
from .pressure_plan_document import PressurePlanDocument
from .pressure_workflow_authoring import (
    direct_parent_group_id, group_descendant_node_ids, phase_edit_locked, studio_group,
)


def recording_node(node):
    return node.acquisition_policy == "dataset_point" or (
        node.acquisition_policy == "evidence_only" and node.step_purpose == "conditioning"
        and node.completion_policy == "fixed_duration")


def acquisition_recording_selection(metadata, acquisition_policy):
    """Resolve the same implicit video choice before and after an authoring edit."""
    if acquisition_policy == "evidence_only" and not any(key in metadata for key in (
            "recording_streams", "video_recording_policy", "ui_recording_required", "raw_recording_required")):
        return RecordingSelection(False, False)
    return recording_selection(metadata)


def node_recording_selection(node):
    return acquisition_recording_selection(node.advanced_metadata, node.acquisition_policy)


def group_recording_nodes(document, group_id):
    return [node for node_id in group_descendant_node_ids(document, group_id)
            if (node := document.find_node(node_id)) is not None
            and recording_node(node)]


def recording_edit_error(document, nodes) -> str:
    if not nodes:
        return "Select a measurement or fixed-duration conditioning step."
    # Existing group accessors normalize missing metadata in place. Validate on
    # a copy so a rejected edit cannot dirty the original document.
    probe = PressurePlanDocument.from_dict(document.to_dict())
    for node in nodes:
        if not recording_node(node):
            return "Only measurement and fixed-duration conditioning steps support video."
        if node.locked_group or phase_edit_locked(document, node.node_id):
            return f"Unlock step {node.title or node.node_id} before changing recording."
        group_id = direct_parent_group_id(probe, node.node_id)
        while group_id:
            group = studio_group(probe, group_id)
            if not group:
                break
            if group.get("locked"):
                return f"Unlock group {group.get('name', group_id)} before changing recording."
            group_id = str(group.get("parent_group_id") or "")
        try:
            node_recording_selection(node)
        except ValueError as exc:
            return f"{node.title or node.node_id}: {exc}"
    return ""


def set_recording_stream(document, nodes, stream: str, enabled: bool) -> None:
    if stream not in {"raw", "ui"} or type(enabled) is not bool:
        raise ValueError("Select RAW or UI and a boolean recording state")
    reason = recording_edit_error(document, nodes)
    if reason:
        raise ValueError(reason)
    # Validate the complete selection before committing even its first member.
    updates = []
    for node in nodes:
        flags = node_recording_selection(node).to_dict()
        flags[stream] = enabled
        updates.append((node, with_recording_selection(node.advanced_metadata, RecordingSelection(**flags))))
    for node, metadata in updates:
        node.advanced_metadata = metadata
