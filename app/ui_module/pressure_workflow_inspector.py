
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from automation_module.sequences.pressure_plan_document import PressurePlanNode
from automation_module.sequences.pressure_sequence import (
    ACQUISITION_DATASET_POINT,
    ACQUISITION_EVIDENCE_ONLY,
    COMPLETION_FIXED_DURATION,
    COMPLETION_OPERATOR,
    COMPLETION_PRESSURE_READY,
    COMPLETION_STEADY_STATE,
    STEP_PURPOSE_BASIS_WAIT,
    STEP_PURPOSE_CONDITIONING,
    STEP_PURPOSE_MEASUREMENT,
    STEP_PURPOSE_TERMINAL_BASIS,
)
from ui_module.pressure_workflow_design_system import DESIGN_TOKENS


def node_patch_from_values(values: dict[str, Any]) -> dict[str, Any]:
    duration_text = str(values.get("condition_duration_sec") or "").strip()
    result = {
        "title": str(values.get("title") or "Untitled phase").strip(),
        "completion_policy": str(values.get("completion_policy") or ""),
        "condition_duration_sec": (
            round(float(duration_text), 1) if duration_text else None
        ),
        "step_purpose": str(values.get("step_purpose") or ""),
        "acquisition_policy": str(values.get("acquisition_policy") or ""),
        "requires_operator_confirmation": bool(
            values.get("requires_operator_confirmation", True)
        ),
        "expected_outlet_id": str(values.get("expected_outlet_id") or "").strip(),
        "note": str(values.get("note") or "").strip(),
    }
    channel_values = values.get("pressure_targets_mbar")
    if isinstance(channel_values, dict):
        result["pressure_targets_mbar"] = {
            str(channel_id): round(float(str(value)), 1)
            for channel_id, value in channel_values.items()
        }
    else:
        result["target_oil_mbar"] = round(
            float(str(values.get("target_oil_mbar") or "")), 1
        )
        result["target_water_mbar"] = round(
            float(str(values.get("target_water_mbar") or "")), 1
        )
    return result


class PressureWorkflowInspector:
    def __init__(
        self,
        parent: Any,
        *,
        on_apply: Callable[[dict[str, Any]], None],
    ) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.widget = ttk.Frame(parent, padding=14, style="Studio.TFrame")
        self._on_apply = on_apply
        self._editable_controls: list[tuple[Any, bool]] = []
        self._instruction_var = tk.StringVar(
            value="Edit the selected phase. Runtime validation remains authoritative."
        )
        self._vars = {
            "title": tk.StringVar(),
            "target_oil_mbar": tk.StringVar(),
            "target_water_mbar": tk.StringVar(),
            "completion_policy": tk.StringVar(value=COMPLETION_STEADY_STATE),
            "condition_duration_sec": tk.StringVar(),
            "step_purpose": tk.StringVar(value=STEP_PURPOSE_MEASUREMENT),
            "acquisition_policy": tk.StringVar(value=ACQUISITION_DATASET_POINT),
            "requires_operator_confirmation": tk.BooleanVar(value=True),
            "expected_outlet_id": tk.StringVar(),
            "note": tk.StringVar(),
        }
        ttk.Label(
            self.widget,
            text="PHASE INSPECTOR",
            style="Studio.TLabel",
            font=(DESIGN_TOKENS.typography.family, 12, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 2))
        ttk.Label(
            self.widget,
            textvariable=self._instruction_var,
            style="StudioSecondary.TLabel",
            wraplength=280,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))
        rows = [
            ("Phase name", "title", None),
            ("Oil pressure (mbar)", "target_oil_mbar", None),
            ("Water pressure (mbar)", "target_water_mbar", None),
            (
                "Completion",
                "completion_policy",
                [
                    COMPLETION_STEADY_STATE,
                    COMPLETION_FIXED_DURATION,
                    COMPLETION_OPERATOR,
                    COMPLETION_PRESSURE_READY,
                ],
            ),
            ("Duration (s)", "condition_duration_sec", None),
            (
                "Phase purpose",
                "step_purpose",
                [
                    STEP_PURPOSE_MEASUREMENT,
                    STEP_PURPOSE_CONDITIONING,
                    STEP_PURPOSE_BASIS_WAIT,
                    STEP_PURPOSE_TERMINAL_BASIS,
                ],
            ),
            (
                "Recording policy",
                "acquisition_policy",
                [ACQUISITION_DATASET_POINT, ACQUISITION_EVIDENCE_ONLY],
            ),
            ("Expected outlet (observation)", "expected_outlet_id", None),
            ("Note", "note", None),
        ]
        row_offset = 2
        for row, (label, key, choices) in enumerate(rows, start=row_offset):
            ttk.Label(self.widget, text=label, style="Studio.TLabel").grid(
                row=row, column=0, sticky="w", pady=4, padx=(0, 8)
            )
            if choices is None:
                control = ttk.Entry(
                    self.widget,
                    textvariable=self._vars[key],
                    width=34,
                    style="Studio.TEntry",
                )
            else:
                control = ttk.Combobox(
                    self.widget,
                    textvariable=self._vars[key],
                    values=choices,
                    state="readonly",
                    width=31,
                    style="Studio.TCombobox",
                )
            control.grid(row=row, column=1, sticky="ew", pady=4)
            self._editable_controls.append((control, choices is not None))
        confirm_row = len(rows) + row_offset
        confirm_control = ttk.Checkbutton(
            self.widget,
            text="Require operator confirmation",
            variable=self._vars["requires_operator_confirmation"],
            style="Studio.TCheckbutton",
        )
        confirm_control.grid(
            row=confirm_row, column=0, columnspan=2, sticky="w", pady=7
        )
        apply_control = ttk.Button(
            self.widget,
            text="Apply phase changes",
            command=self._apply,
            style="StudioAccent.TButton",
        )
        apply_control.grid(
            row=confirm_row + 1, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        self._editable_controls.extend(
            ((confirm_control, False), (apply_control, False))
        )
        self.widget.columnconfigure(1, weight=1)

    def load_node(
        self,
        node: PressurePlanNode | None,
        *,
        author_locked: bool = False,
        selection_count: int = 1,
    ) -> None:
        values = node.to_dict() if node is not None else {}
        for key, variable in self._vars.items():
            value = values.get(key, "")
            if key == "requires_operator_confirmation":
                variable.set(bool(value if node is not None else True))
            else:
                variable.set("" if value is None else str(value))
        if int(selection_count) > 1:
            self.set_locked(
                True,
                message=(
                    f"{int(selection_count)} phases selected — use the context menu "
                    "for group operations."
                ),
            )
            return
        if node is not None and node.locked_group:
            self.set_locked(
                True,
                message="Runtime-locked phase — individual property edits are disabled.",
            )
            return
        self.set_locked(node is None or bool(author_locked))

    def set_locked(self, locked: bool, *, message: str = "") -> None:
        self._instruction_var.set(
            message
            or "Locked phase — click its lock block to enable editing."
            if locked
            else "Edit the selected phase. Runtime validation remains authoritative."
        )
        for control, readonly_when_enabled in self._editable_controls:
            if locked:
                control.state(["disabled"])
            elif readonly_when_enabled:
                control.state(["!disabled", "readonly"])
            else:
                control.state(["!disabled"])

    def _apply(self) -> None:
        values = {key: variable.get() for key, variable in self._vars.items()}
        self._on_apply(node_patch_from_values(values))


__all__ = ["PressureWorkflowInspector", "node_patch_from_values"]
