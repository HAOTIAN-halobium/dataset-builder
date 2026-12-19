"""Authoritative F1 command declarations for the Desktop frontend."""

from __future__ import annotations

from runtime_module.operator_command_registry import (
    CommandRegistry,
    CommandSafety,
    CommandScope,
    CommandSpec,
    RemapPolicy,
    TextFocusPolicy,
)

_PLAN_SCOPE = CommandScope(route="Plan", tool="Pressure Workflow Studio")
_RUN_SCOPE = CommandScope(route="Live")
_CLEANER_SCOPE = CommandScope(
    route="Diagnostics/Maintenance",
    tool="Channel Cleaner",
)


def _plan(
    action_id: str,
    name: str,
    description: str,
    *bindings: str,
    text_focus: TextFocusPolicy = TextFocusPolicy.BLOCK,
) -> CommandSpec:
    return CommandSpec(
        command_id=f"plan.pressure_workflow.{action_id}",
        provider="pressure_workflow_studio",
        name=name,
        description=description,
        category="Pressure plan editing",
        scope=_PLAN_SCOPE,
        safety=CommandSafety.ORDINARY,
        remap_policy=RemapPolicy.EDITABLE_LATER,
        default_bindings=tuple(bindings),
        text_focus_policy=text_focus,
        required_capabilities=("pressure_workflow_document",),
    )


PRESSURE_WORKFLOW_COMMANDS = (
    _plan("generate_startup", "Generate startup scan", "Preview points that return to the run basis."),
    _plan("generate_staircase", "Generate staircase", "Preview one varying channel and explicit fixed targets."),
    _plan("generate_hysteresis", "Generate closed hysteresis", "Preview an operator-supervised dynamic boundary group."),
    _plan("new", "New workflow", "Create a new pressure workflow.", "Ctrl+N"),
    _plan("open", "Open workflow", "Open an existing pressure workflow.", "Ctrl+O"),
    _plan("save", "Save workflow", "Save the active pressure workflow.", "Ctrl+S"),
    _plan(
        "save_as",
        "Save workflow as",
        "Save the workflow to a new path.",
        "Ctrl+Shift+S",
    ),
    _plan(
        "export",
        "Export schema v3",
        "Compile and export the accepted schema.",
        "Ctrl+Shift+E",
    ),
    _plan("close", "Close workflow", "Close the Pressure Workflow Studio.", "Ctrl+W"),
    _plan(
        "undo",
        "Undo",
        "Undo the active field or workflow edit.",
        "Ctrl+Z",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan(
        "redo",
        "Redo",
        "Redo the active field or workflow edit.",
        "Ctrl+Y",
        "Ctrl+Shift+Z",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan(
        "cut",
        "Cut",
        "Cut the active field or selected phases.",
        "Ctrl+X",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan(
        "copy",
        "Copy",
        "Copy the active field or selected phases.",
        "Ctrl+C",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan(
        "paste",
        "Paste after",
        "Paste into the active field or after the selection.",
        "Ctrl+V",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan(
        "duplicate", "Duplicate selection", "Duplicate the selected phases.", "Ctrl+D"
    ),
    _plan(
        "select_all",
        "Select all",
        "Select all text or workflow phases.",
        "Ctrl+A",
        text_focus=TextFocusPolicy.ALLOW_STANDARD_EDIT,
    ),
    _plan("deselect", "Deselect all", "Clear the workflow selection.", "Escape"),
    _plan(
        "select_previous",
        "Select previous phase",
        "Move selection to the previous phase.",
        "Alt+Up",
    ),
    _plan(
        "select_next",
        "Select next phase",
        "Move selection to the next phase.",
        "Alt+Down",
    ),
    _plan("group", "Group selection", "Group selected phases.", "Ctrl+G"),
    _plan(
        "ungroup", "Ungroup selection", "Ungroup the selected group.", "Ctrl+Shift+G"
    ),
    _plan("rename_group", "Rename group", "Rename the selected group.", "F2"),
    _plan("delete", "Delete selection", "Delete the selected phases.", "Delete"),
    _plan("left", "Move left", "Move selected phases left.", "Alt+Left"),
    _plan("right", "Move right", "Move selected phases right.", "Alt+Right"),
    _plan(
        "validate",
        "Validate / Preview",
        "Validate and preview the active workflow.",
        "F5",
    ),
    _plan("zoom_reset", "Zoom to 100%", "Reset the workflow zoom.", "Ctrl+0"),
    _plan(
        "fit_workflow",
        "Fit workflow",
        "Fit the complete workflow in view.",
        "Ctrl+Alt+0",
    ),
    _plan(
        "fit_selection",
        "Fit selection",
        "Fit the selected phases in view.",
        "Ctrl+Alt+Shift+0",
    ),
)


RUN_COMMANDS = (
    CommandSpec(
        command_id="run.open_calibration_workspace",
        provider="run_control",
        name="Open calibration workspace",
        description=(
            "Calibrate the image. Current calibration remains active until you confirm the new result."
        ),
        category="Live observation",
        scope=_RUN_SCOPE,
        safety=CommandSafety.GUARDED,
        remap_policy=RemapPolicy.EDITABLE_LATER,
        required_capabilities=("calibration_workspace",),
    ),
    CommandSpec(
        command_id="run.emergency_stop",
        provider="run_control",
        name="Emergency stop",
        description="Use the on-screen emergency stop control. No keyboard shortcut is assigned.",
        category="Safety",
        scope=_RUN_SCOPE,
        safety=CommandSafety.EMERGENCY,
        remap_policy=RemapPolicy.POINTER_ONLY,
        required_capabilities=("live_command_boundary",),
    ),
)


CHANNEL_CLEANER_COMMANDS = tuple(
    CommandSpec(
        command_id=f"diagnostics.channel_cleaner.{action_id}_selected",
        provider="channel_cleaner",
        name=name,
        description=description,
        category="Physical-channel maintenance",
        scope=_CLEANER_SCOPE,
        safety=(
            CommandSafety.EMERGENCY
            if action_id == "emergency_zero"
            else CommandSafety.GUARDED
        ),
        remap_policy=(
            RemapPolicy.POINTER_ONLY
            if action_id == "emergency_zero"
            else RemapPolicy.EDITABLE_LATER
        ),
        required_capabilities=(
            "admitted_pump_adapter_descriptor",
            "selected_physical_channel",
        ),
    )
    for action_id, name, description in (
        (
            "pressurize",
            "Pressurize selected channel",
            "Apply the entered target to the selected adapter-reported physical channel.",
        ),
        (
            "depressurize",
            "Depressurize selected channel",
            "Reduce the selected physical channel through the admitted command path.",
        ),
        (
            "pulse",
            "Pulse selected channel",
            "Apply the admitted timed pulse to the selected physical channel.",
        ),
        (
            "emergency_zero",
            "Emergency zero",
            "Use the persistent visible emergency-zero control.",
        ),
    )
)


_PLAN_BY_ACTION = {
    spec.command_id.rsplit(".", 1)[-1]: spec for spec in PRESSURE_WORKFLOW_COMMANDS
}


def pressure_workflow_command_spec(action_id: str) -> CommandSpec | None:
    return _PLAN_BY_ACTION.get(action_id)


def build_desktop_command_registry() -> CommandRegistry:
    registry = CommandRegistry()
    registry.register_provider("pressure_workflow_studio", PRESSURE_WORKFLOW_COMMANDS)
    registry.register_provider("run_control", RUN_COMMANDS)
    registry.register_provider("channel_cleaner", CHANNEL_CLEANER_COMMANDS)
    return registry


__all__ = [
    "CHANNEL_CLEANER_COMMANDS",
    "PRESSURE_WORKFLOW_COMMANDS",
    "RUN_COMMANDS",
    "build_desktop_command_registry",
    "pressure_workflow_command_spec",
]
