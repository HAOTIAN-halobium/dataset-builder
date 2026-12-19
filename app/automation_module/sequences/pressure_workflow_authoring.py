"""Studio-only authoring metadata and commands for pressure workflows.

This module deliberately keeps visual groups and edit locks separate from the
runtime ``group_id`` / ``locked_group`` contract used by pressure execution.
"""

from __future__ import annotations

import copy
from typing import Any

from .pressure_plan_commands import rewire_linear_pressure_plan
from .pressure_plan_document import PressurePlanDocument, PressurePlanNode

STUDIO_METADATA_KEY = "pressure_workflow_studio"
STUDIO_METADATA_VERSION = 1

PressureWorkflowClipboard = dict[str, Any]


def _default_state() -> dict[str, Any]:
    return {
        "version": STUDIO_METADATA_VERSION,
        "phase_locks": {},
        "groups": [],
    }


def _state_ref(document: PressurePlanDocument) -> dict[str, Any]:
    raw = document.metadata.get(STUDIO_METADATA_KEY)
    if raw is None:
        raw = _default_state()
        document.metadata[STUDIO_METADATA_KEY] = raw
    if not isinstance(raw, dict):
        raise TypeError(f"{STUDIO_METADATA_KEY} metadata must be an object")
    if int(raw.get("version", STUDIO_METADATA_VERSION)) != STUDIO_METADATA_VERSION:
        raise ValueError("unsupported Pressure Workflow Studio metadata version")
    raw.setdefault("version", STUDIO_METADATA_VERSION)
    raw.setdefault("phase_locks", {})
    raw.setdefault("groups", [])
    if not isinstance(raw["phase_locks"], dict) or not isinstance(raw["groups"], list):
        raise TypeError("malformed Pressure Workflow Studio metadata")
    return raw


def pressure_workflow_studio_state(document: PressurePlanDocument) -> dict[str, Any]:
    """Return a normalized copy without exposing mutable document internals."""

    raw = document.metadata.get(STUDIO_METADATA_KEY)
    if raw is None:
        return _default_state()
    probe = copy.deepcopy(raw)
    wrapper = PressurePlanDocument(metadata={STUDIO_METADATA_KEY: probe})
    return copy.deepcopy(_state_ref(wrapper))


def _groups_ref(document: PressurePlanDocument) -> list[dict[str, Any]]:
    return _state_ref(document)["groups"]


def _group_map(document: PressurePlanDocument) -> dict[str, dict[str, Any]]:
    return {
        str(group.get("studio_group_id") or ""): group
        for group in _groups_ref(document)
        if isinstance(group, dict) and str(group.get("studio_group_id") or "")
    }


def studio_group(document: PressurePlanDocument, group_id: str) -> dict[str, Any] | None:
    group = _group_map(document).get(str(group_id))
    return copy.deepcopy(group) if group is not None else None


def phase_edit_locked(document: PressurePlanDocument, node_id: str) -> bool:
    state = pressure_workflow_studio_state(document)
    return bool(state["phase_locks"].get(str(node_id), False))


def set_phase_edit_locked(
    document: PressurePlanDocument,
    node_id: str,
    *,
    locked: bool,
) -> PressurePlanNode:
    node = document.find_node(str(node_id))
    if node is None:
        raise ValueError("Select a valid phase before changing its author lock")
    locks = _state_ref(document)["phase_locks"]
    if locked:
        locks[node.node_id] = True
    else:
        locks.pop(node.node_id, None)
    return node


def _child_groups(
    document: PressurePlanDocument,
    parent_group_id: str | None,
) -> list[dict[str, Any]]:
    parent = str(parent_group_id or "")
    return [
        group
        for group in _groups_ref(document)
        if str(group.get("parent_group_id") or "") == parent
    ]


def group_descendant_node_ids(
    document: PressurePlanDocument,
    group_id: str,
) -> list[str]:
    groups = _group_map(document)
    ordered_ids = document.ordered_node_ids()
    collected: set[str] = set()
    visiting: set[str] = set()

    def visit(current_id: str) -> None:
        if current_id in visiting:
            raise ValueError("Studio group hierarchy contains a cycle")
        group = groups.get(current_id)
        if group is None:
            raise ValueError(f"unknown Studio group: {current_id}")
        visiting.add(current_id)
        collected.update(str(item) for item in group.get("direct_node_ids") or [])
        for child in _child_groups(document, current_id):
            visit(str(child["studio_group_id"]))
        visiting.remove(current_id)

    visit(str(group_id))
    return [node_id for node_id in ordered_ids if node_id in collected]


def direct_parent_group_id(
    document: PressurePlanDocument,
    node_id: str,
) -> str | None:
    for group in _groups_ref(document):
        if str(node_id) in [str(item) for item in group.get("direct_node_ids") or []]:
            return str(group.get("studio_group_id") or "") or None
    return None


def studio_group_depth(document: PressurePlanDocument, group_id: str) -> int:
    groups = _group_map(document)
    depth = 0
    seen: set[str] = set()
    current = groups.get(str(group_id))
    while current is not None and current.get("parent_group_id"):
        current_id = str(current["studio_group_id"])
        if current_id in seen:
            raise ValueError("Studio group hierarchy contains a cycle")
        seen.add(current_id)
        depth += 1
        current = groups.get(str(current.get("parent_group_id")))
    return depth


def _group_has_locked_descendant(document: PressurePlanDocument, group_id: str) -> bool:
    groups = _group_map(document)
    group_ids = {str(group_id)}
    changed = True
    while changed:
        changed = False
        for candidate in groups.values():
            parent = str(candidate.get("parent_group_id") or "")
            candidate_id = str(candidate.get("studio_group_id") or "")
            if parent in group_ids and candidate_id not in group_ids:
                group_ids.add(candidate_id)
                changed = True
    if any(bool(groups[item].get("locked", False)) for item in group_ids):
        return True
    for node_id in group_descendant_node_ids(document, group_id):
        node = document.find_node(node_id)
        if phase_edit_locked(document, node_id) or (node is not None and node.locked_group):
            return True
    return False


def validate_pressure_workflow_studio_state(document: PressurePlanDocument) -> None:
    from .pressure_template_input import validate_groups
    state = pressure_workflow_studio_state(document)
    validate_groups(state, "$.metadata.pressure_workflow_studio")
    node_ids = document.ordered_node_ids()
    node_set = set(node_ids)
    groups = state["groups"]
    ids = [str(group.get("studio_group_id") or "") for group in groups]
    if any(not group_id for group_id in ids) or len(ids) != len(set(ids)):
        raise ValueError("Studio group IDs must be present and unique")
    group_map = {str(group["studio_group_id"]): group for group in groups}
    direct_owner: dict[str, str] = {}
    for group in groups:
        group_id = str(group["studio_group_id"])
        if not str(group.get("name") or "").strip():
            raise ValueError("Studio group names cannot be empty")
        parent_id = str(group.get("parent_group_id") or "")
        if parent_id and parent_id not in group_map:
            raise ValueError(f"unknown parent Studio group: {parent_id}")
        direct_ids = [str(item) for item in group.get("direct_node_ids") or []]
        if len(direct_ids) != len(set(direct_ids)):
            raise ValueError(f"Studio group '{group_id}' repeats a phase")
        for node_id in direct_ids:
            if node_id not in node_set:
                raise ValueError(f"Studio group '{group_id}' references an unknown phase")
            if node_id in direct_owner:
                raise ValueError(f"phase '{node_id}' belongs directly to multiple groups")
            direct_owner[node_id] = group_id
    for group_id in ids:
        seen: set[str] = set()
        current = group_map[group_id]
        while current.get("parent_group_id"):
            current_id = str(current["studio_group_id"])
            if current_id in seen:
                raise ValueError("Studio group hierarchy contains a cycle")
            seen.add(current_id)
            current = group_map[str(current["parent_group_id"])]
        descendants = group_descendant_node_ids(document, group_id)
        if not descendants:
            raise ValueError(f"Studio group '{group_id}' cannot be empty")
        positions = [node_ids.index(node_id) for node_id in descendants]
        if positions != list(range(min(positions), max(positions) + 1)):
            raise ValueError(f"Studio group '{group_id}' must cover a contiguous phase span")
    unknown_locks = set(state["phase_locks"]) - node_set
    if unknown_locks:
        raise ValueError("Studio phase locks reference unknown phases")


def _next_group_id(document: PressurePlanDocument, stem: str = "studio_group") -> str:
    existing = set(_group_map(document))
    index = 1
    while f"{stem}_{index:03d}" in existing:
        index += 1
    return f"{stem}_{index:03d}"


def _assert_parent_structure_editable(
    document: PressurePlanDocument,
    parent_group_id: str | None,
) -> None:
    if not parent_group_id:
        return
    parent = _group_map(document).get(str(parent_group_id))
    if parent is None:
        raise ValueError("unknown parent Studio group")
    if bool(parent.get("locked", False)):
        raise ValueError("The parent group is locked; its direct members cannot change")


def create_studio_group(
    document: PressurePlanDocument,
    *,
    node_ids: list[str],
    group_ids: list[str] | None = None,
    name: str,
) -> dict[str, Any]:
    selected_nodes = list(dict.fromkeys(str(item) for item in node_ids))
    selected_groups = list(dict.fromkeys(str(item) for item in (group_ids or [])))
    groups = _group_map(document)
    for group_id in selected_groups:
        if group_id not in groups:
            raise ValueError(f"unknown Studio group: {group_id}")
    selected_leaf_ids = set(selected_nodes)
    for group_id in selected_groups:
        selected_leaf_ids.update(group_descendant_node_ids(document, group_id))
    if len(selected_nodes) + len(selected_groups) < 2:
        raise ValueError("Select at least two phases or groups before grouping")
    if not selected_leaf_ids:
        raise ValueError("The group selection is empty")
    parents = {direct_parent_group_id(document, node_id) for node_id in selected_nodes}
    parents.update(
        str(groups[group_id].get("parent_group_id") or "") or None
        for group_id in selected_groups
    )
    if len(parents) != 1:
        raise ValueError("Grouped units must share the same direct parent")
    parent_group_id = next(iter(parents))
    _assert_parent_structure_editable(document, parent_group_id)
    for group_id in selected_groups:
        descendants = set(group_descendant_node_ids(document, group_id))
        if descendants.intersection(selected_nodes):
            raise ValueError("Do not select both a group and one of its descendants")
    ordered_ids = document.ordered_node_ids()
    positions = sorted(ordered_ids.index(node_id) for node_id in selected_leaf_ids)
    if positions != list(range(min(positions), max(positions) + 1)):
        raise ValueError("A visual group must cover one contiguous phase range")
    group_id = _next_group_id(document)
    new_group = {
        "studio_group_id": group_id,
        "name": str(name or "").strip() or "Group",
        "parent_group_id": parent_group_id,
        "direct_node_ids": [node_id for node_id in ordered_ids if node_id in selected_nodes],
        "locked": False,
    }
    state_groups = _groups_ref(document)
    if parent_group_id:
        parent = groups[parent_group_id]
        parent["direct_node_ids"] = [
            item for item in parent.get("direct_node_ids") or [] if str(item) not in selected_nodes
        ]
    for selected_group_id in selected_groups:
        groups[selected_group_id]["parent_group_id"] = group_id
    state_groups.append(new_group)
    validate_pressure_workflow_studio_state(document)
    return copy.deepcopy(new_group)


def set_studio_group_locked(
    document: PressurePlanDocument,
    group_id: str,
    *,
    locked: bool,
) -> dict[str, Any]:
    group = _group_map(document).get(str(group_id))
    if group is None:
        raise ValueError("unknown Studio group")
    group["locked"] = bool(locked)
    runtime_group_id = str(group.get("runtime_group_id") or "")
    if runtime_group_id:
        for node in document.nodes:
            if str(node.group_id or "") == runtime_group_id:
                node.locked_group = bool(locked)
    return copy.deepcopy(group)


def hydrate_runtime_groups_as_studio_groups(
    document: PressurePlanDocument,
) -> None:
    """Expose legacy schema-v3 locked groups through the canonical group UI.

    Existing Studio metadata is authoritative.  Hydration only fills the
    missing presentation model for older templates and retains the flat runtime
    group ID as an explicit compatibility projection.
    """

    if _groups_ref(document):
        return
    ordered_ids = document.ordered_node_ids()
    grouped: dict[str, list[str]] = {}
    for node_id in ordered_ids:
        node = document.find_node(node_id)
        if node is None or not node.locked_group or not node.group_id:
            continue
        grouped.setdefault(str(node.group_id), []).append(node.node_id)
    state = _state_ref(document)
    for runtime_group_id, node_ids in grouped.items():
        positions = [ordered_ids.index(node_id) for node_id in node_ids]
        if positions != list(range(min(positions), max(positions) + 1)):
            continue
        state["groups"].append(
            {
                "studio_group_id": _next_group_id(document, "runtime_group"),
                "name": runtime_group_id,
                "parent_group_id": None,
                "direct_node_ids": list(node_ids),
                "locked": True,
                "runtime_group_id": runtime_group_id,
            }
        )
    if state["groups"]:
        validate_pressure_workflow_studio_state(document)


def rename_studio_group(
    document: PressurePlanDocument,
    group_id: str,
    *,
    name: str,
) -> dict[str, Any]:
    group = _group_map(document).get(str(group_id))
    if group is None:
        raise ValueError("unknown Studio group")
    normalized = str(name or "").strip()
    if not normalized:
        raise ValueError("Group name cannot be empty")
    group["name"] = normalized
    return copy.deepcopy(group)


def ungroup_studio_group(document: PressurePlanDocument, group_id: str) -> None:
    groups = _group_map(document)
    group = groups.get(str(group_id))
    if group is None:
        raise ValueError("unknown Studio group")
    if bool(group.get("locked", False)):
        raise ValueError("Unlock the group before ungrouping it")
    parent_id = str(group.get("parent_group_id") or "") or None
    _assert_parent_structure_editable(document, parent_id)
    if parent_id:
        parent = groups[parent_id]
        parent.setdefault("direct_node_ids", []).extend(group.get("direct_node_ids") or [])
    for child in _child_groups(document, str(group_id)):
        child["parent_group_id"] = parent_id
    _state_ref(document)["groups"] = [
        item
        for item in _groups_ref(document)
        if str(item.get("studio_group_id") or "") != str(group_id)
    ]
    validate_pressure_workflow_studio_state(document)


def _selected_leaf_ids(
    document: PressurePlanDocument,
    node_ids: list[str],
    group_ids: list[str],
) -> list[str]:
    selected = {str(item) for item in node_ids}
    for group_id in group_ids:
        selected.update(group_descendant_node_ids(document, group_id))
    return [node_id for node_id in document.ordered_node_ids() if node_id in selected]


def copy_pressure_workflow_units(
    document: PressurePlanDocument,
    *,
    node_ids: list[str],
    group_ids: list[str] | None = None,
) -> PressureWorkflowClipboard:
    selected_groups = list(dict.fromkeys(str(item) for item in (group_ids or [])))
    leaf_ids = _selected_leaf_ids(document, node_ids, selected_groups)
    if not leaf_ids:
        raise ValueError("Select at least one phase or group before copying")
    selected_set = set(leaf_ids)
    runtime_groups = {
        str(node.group_id): {
            item.node_id
            for item in document.nodes
            if item.locked_group and str(item.group_id or "") == str(node.group_id or "")
        }
        for node in document.nodes
        if node.locked_group and node.group_id
    }
    for group_id, members in runtime_groups.items():
        if selected_set.intersection(members) and not members.issubset(selected_set):
            raise ValueError(
                f"Runtime-locked group '{group_id}' must be copied as a complete unit"
            )
    groups = _group_map(document)
    included_group_ids: set[str] = set()
    pending = list(selected_groups)
    while pending:
        group_id = pending.pop()
        if group_id in included_group_ids:
            continue
        if group_id not in groups:
            raise ValueError(f"unknown Studio group: {group_id}")
        included_group_ids.add(group_id)
        pending.extend(
            str(child["studio_group_id"])
            for child in _child_groups(document, group_id)
        )
    payload_groups = []
    for source_group in _groups_ref(document):
        group_id = str(source_group.get("studio_group_id") or "")
        if group_id not in included_group_ids:
            continue
        group = copy.deepcopy(groups[group_id])
        if str(group.get("parent_group_id") or "") not in included_group_ids:
            group["parent_group_id"] = None
        payload_groups.append(group)
    locks = pressure_workflow_studio_state(document)["phase_locks"]
    return {
        "kind": "pressure_workflow_units",
        "version": 1,
        "nodes": [
            copy.deepcopy(node.to_dict())
            for node_id in leaf_ids
            if (node := document.find_node(node_id)) is not None
        ],
        "phase_locks": {
            node_id: True for node_id in leaf_ids if bool(locks.get(node_id, False))
        },
        "groups": payload_groups,
    }


def _next_node_id(existing: set[str], source_id: str) -> str:
    stem = str(source_id or "phase").strip() or "phase"
    candidate = f"{stem}_copy"
    suffix = 2
    while candidate in existing:
        candidate = f"{stem}_copy_{suffix}"
        suffix += 1
    existing.add(candidate)
    return candidate


def _target_parent_and_index(
    document: PressurePlanDocument,
    *,
    after_node_id: str = "",
    after_group_id: str = "",
) -> tuple[str | None, int]:
    ordered_ids = document.ordered_node_ids()
    if after_group_id:
        group = _group_map(document).get(str(after_group_id))
        if group is None:
            raise ValueError("unknown paste target group")
        members = group_descendant_node_ids(document, after_group_id)
        return (
            str(group.get("parent_group_id") or "") or None,
            max(ordered_ids.index(node_id) for node_id in members) + 1,
        )
    node = document.find_node(str(after_node_id))
    if node is None:
        raise ValueError("Select a valid phase or group before pasting")
    return direct_parent_group_id(document, node.node_id), ordered_ids.index(node.node_id) + 1


def paste_pressure_workflow_units_after(
    document: PressurePlanDocument,
    clipboard: PressureWorkflowClipboard,
    *,
    after_node_id: str = "",
    after_group_id: str = "",
) -> tuple[list[str], list[str]]:
    if clipboard.get("kind") != "pressure_workflow_units" or not clipboard.get("nodes"):
        raise ValueError("The Pressure Workflow clipboard is empty")
    parent_group_id, insert_at = _target_parent_and_index(
        document,
        after_node_id=after_node_id,
        after_group_id=after_group_id,
    )
    _assert_parent_structure_editable(document, parent_group_id)
    existing_node_ids = {node.node_id for node in document.nodes}
    node_map: dict[str, str] = {}
    pasted_nodes: list[PressurePlanNode] = []
    for payload in list(clipboard.get("nodes") or []):
        source_id = str(payload.get("node_id") or "phase")
        copied = copy.deepcopy(payload)
        copied.pop("created_at", None)
        copied["next_node_id"] = None
        copied["node_id"] = _next_node_id(existing_node_ids, source_id)
        node_map[source_id] = copied["node_id"]
        pasted_nodes.append(PressurePlanNode.from_dict(copied))
    existing_runtime_group_ids = {
        str(node.group_id) for node in document.nodes if node.group_id
    }
    runtime_group_map: dict[str, str] = {}
    for node in pasted_nodes:
        if not node.group_id:
            continue
        source_group_id = str(node.group_id)
        if source_group_id not in runtime_group_map:
            candidate = f"{source_group_id}_copy"
            suffix = 2
            while candidate in existing_runtime_group_ids:
                candidate = f"{source_group_id}_copy_{suffix}"
                suffix += 1
            existing_runtime_group_ids.add(candidate)
            runtime_group_map[source_group_id] = candidate
        node.group_id = runtime_group_map[source_group_id]
    document.nodes[insert_at:insert_at] = pasted_nodes
    state = _state_ref(document)
    for source_id, locked in dict(clipboard.get("phase_locks") or {}).items():
        if locked and source_id in node_map:
            state["phase_locks"][node_map[source_id]] = True
    existing_group_ids = set(_group_map(document))
    group_map: dict[str, str] = {}
    payload_groups = [
        copy.deepcopy(item)
        for item in list(clipboard.get("groups") or [])
        if isinstance(item, dict)
    ]
    for group in payload_groups:
        source_group_id = str(group.get("studio_group_id") or "studio_group")
        candidate = source_group_id
        suffix = 2
        while candidate in existing_group_ids:
            candidate = f"{source_group_id}_copy_{suffix}"
            suffix += 1
        existing_group_ids.add(candidate)
        group_map[source_group_id] = candidate
    pasted_group_ids: list[str] = []
    for group in payload_groups:
        source_group_id = str(group.get("studio_group_id") or "")
        source_parent = str(group.get("parent_group_id") or "")
        copied_group_id = group_map[source_group_id]
        copied_group = {
            "studio_group_id": copied_group_id,
            "name": str(group.get("name") or "Group"),
            "parent_group_id": group_map.get(source_parent, parent_group_id),
            "direct_node_ids": [
                node_map[str(node_id)]
                for node_id in group.get("direct_node_ids") or []
                if str(node_id) in node_map
            ],
            "locked": bool(group.get("locked", False)),
        }
        state["groups"].append(copied_group)
        pasted_group_ids.append(copied_group_id)
    if parent_group_id:
        parent = _group_map(document)[parent_group_id]
        grouped_pasted_nodes = {
            node_id
            for group in payload_groups
            for node_id in group.get("direct_node_ids") or []
        }
        parent.setdefault("direct_node_ids", []).extend(
            node_map[source_id]
            for source_id in node_map
            if source_id not in grouped_pasted_nodes
        )
    rewire_linear_pressure_plan(document)
    validate_pressure_workflow_studio_state(document)
    return [node.node_id for node in pasted_nodes], pasted_group_ids


def duplicate_pressure_workflow_units(
    document: PressurePlanDocument,
    *,
    node_ids: list[str],
    group_ids: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    selected_groups = list(group_ids or [])
    clipboard = copy_pressure_workflow_units(
        document,
        node_ids=node_ids,
        group_ids=selected_groups,
    )
    leaf_ids = _selected_leaf_ids(document, node_ids, selected_groups)
    ordered_ids = document.ordered_node_ids()
    if selected_groups:
        last_group_id = max(
            selected_groups,
            key=lambda group_id: max(
                ordered_ids.index(node_id)
                for node_id in group_descendant_node_ids(document, group_id)
            ),
        )
        return paste_pressure_workflow_units_after(
            document,
            clipboard,
            after_group_id=last_group_id,
        )
    last_node_id = max(leaf_ids, key=ordered_ids.index)
    return paste_pressure_workflow_units_after(
        document,
        clipboard,
        after_node_id=last_node_id,
    )


def delete_pressure_workflow_units(
    document: PressurePlanDocument,
    *,
    node_ids: list[str],
    group_ids: list[str] | None = None,
) -> None:
    error = pressure_workflow_units_deletion_error(
        document,
        node_ids=node_ids,
        group_ids=group_ids,
    )
    if error:
        raise ValueError(error)
    selected_groups = list(dict.fromkeys(str(item) for item in (group_ids or [])))
    selected_nodes = set(_selected_leaf_ids(document, node_ids, selected_groups))
    groups = _group_map(document)
    removed_group_ids: set[str] = set()
    for group_id in selected_groups:
        removed_group_ids.add(group_id)
        changed = True
        while changed:
            changed = False
            for candidate in groups.values():
                candidate_id = str(candidate.get("studio_group_id") or "")
                if (
                    str(candidate.get("parent_group_id") or "") in removed_group_ids
                    and candidate_id not in removed_group_ids
                ):
                    removed_group_ids.add(candidate_id)
                    changed = True
    document.nodes = [node for node in document.nodes if node.node_id not in selected_nodes]
    state = _state_ref(document)
    state["phase_locks"] = {
        key: value
        for key, value in state["phase_locks"].items()
        if key not in selected_nodes
    }
    state["groups"] = [
        group
        for group in state["groups"]
        if str(group.get("studio_group_id") or "") not in removed_group_ids
    ]
    for group in state["groups"]:
        group["direct_node_ids"] = [
            node_id
            for node_id in group.get("direct_node_ids") or []
            if str(node_id) not in selected_nodes
        ]
    rewire_linear_pressure_plan(document)
    if document.nodes:
        validate_pressure_workflow_studio_state(document)


def pressure_workflow_units_deletion_error(
    document: PressurePlanDocument,
    *,
    node_ids: list[str],
    group_ids: list[str] | None = None,
) -> str:
    """Return why a selection cannot be deleted, without mutating the document."""

    selected_groups = list(dict.fromkeys(str(item) for item in (group_ids or [])))
    try:
        selected_nodes = set(_selected_leaf_ids(document, node_ids, selected_groups))
    except ValueError as exc:
        return str(exc)
    if not selected_nodes and not selected_groups:
        return "Select at least one phase or group before deleting"
    groups = _group_map(document)
    for group_id in selected_groups:
        group = groups.get(group_id)
        if group is None:
            return "unknown Studio group"
        parent_id = str(group.get("parent_group_id") or "") or None
        try:
            _assert_parent_structure_editable(document, parent_id)
        except ValueError as exc:
            return str(exc)
        if _group_has_locked_descendant(document, group_id):
            return "Locked units cannot be deleted"
    for node_id in selected_nodes:
        node = document.find_node(node_id)
        if node is None:
            continue
        if phase_edit_locked(document, node_id) or node.locked_group:
            return "Locked units cannot be deleted"
        parent_id = direct_parent_group_id(document, node_id)
        if parent_id and parent_id not in selected_groups:
            try:
                _assert_parent_structure_editable(document, parent_id)
            except ValueError as exc:
                return str(exc)
    removed_group_ids: set[str] = set(selected_groups)
    changed = True
    while changed:
        changed = False
        for candidate in groups.values():
            candidate_id = str(candidate.get("studio_group_id") or "")
            if (
                str(candidate.get("parent_group_id") or "") in removed_group_ids
                and candidate_id not in removed_group_ids
            ):
                removed_group_ids.add(candidate_id)
                changed = True
    for group_id in groups:
        if group_id in removed_group_ids:
            continue
        remaining = set(group_descendant_node_ids(document, group_id)) - selected_nodes
        if not remaining:
            return "Deleting this selection would leave a visual group empty"
    return ""


__all__ = [
    "STUDIO_METADATA_KEY",
    "STUDIO_METADATA_VERSION",
    "PressureWorkflowClipboard",
    "copy_pressure_workflow_units",
    "create_studio_group",
    "delete_pressure_workflow_units",
    "direct_parent_group_id",
    "duplicate_pressure_workflow_units",
    "group_descendant_node_ids",
    "hydrate_runtime_groups_as_studio_groups",
    "paste_pressure_workflow_units_after",
    "phase_edit_locked",
    "pressure_workflow_studio_state",
    "pressure_workflow_units_deletion_error",
    "rename_studio_group",
    "set_phase_edit_locked",
    "set_studio_group_locked",
    "studio_group",
    "studio_group_depth",
    "ungroup_studio_group",
    "validate_pressure_workflow_studio_state",
]
