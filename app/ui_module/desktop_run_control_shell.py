"""Desktop-S5 device-free Run controls over the shared UI command boundary.

This module owns presentation, command availability and queue/outcome feedback
only.  It does not import or call pumps, cameras, recorders, writers, pressure
executors or the production main loop.
"""

from __future__ import annotations

import html
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets
from config.user_storage import local_settings

from automation_module.sequences.pressure_plan_document import (
    PressurePlanDocument,
)
from runtime_module.prepare_configuration import PrepareConfigurationSession
from ui_module.directory_memory import DirectoryKey, DirectoryMemoryService
from ui_module.live_run_snapshot import LiveRunSnapshot
from ui_module.desktop_plan_shell import DesktopPlanShell
from ui_module.desktop_readonly_shell import STAGE_LABELS, STAGES, RunPage
from ui_module.desktop_ui_controls import (
    ResponsiveColumn,
    install_responsive_columns,
    physical_channel_identity_text,
)

COMMAND_ROUTES: dict[str, tuple[str, str]] = {
    "run.cancel_operator_covers": ("live_flow", "cancel_operator_covers"),
    "run.submit_emergency_stop_reason": ("live_flow", "submit_emergency_stop_reason"),
    "run.confirm_calibration": ("live_flow", "confirm_calibration_from_ui"),
    "run.cancel_calibration": ("live_flow", "cancel_calibration_from_ui"),
    "application.request_controlled_exit": ("application", "request_controlled_exit"),
    "run.end_live_session": ("application", "end_live_session"),
    "run.dismiss_ep_runtime_notice": ("live_flow", "dismiss_ep_runtime_notice"),
    "plan.load_pressure_sequence": ("pressure_editor", "load_template"),
    "plan.continue_template_queue": ("pressure_editor", "continue_template_queue"),
    "plan.confirm_startup_basis": ("pressure_editor", "confirm_startup_basis"),
    "plan.confirm_manual_priming": ("pressure_editor", "confirm_manual_priming"),
    "plan.set_auto_advance_enabled": ("pressure_editor", "set_auto_advance_enabled"),
    "plan.start_auto": ("pressure_editor", "confirm_plan"),
    "plan.cancel_preview": ("pressure_editor", "cancel_preview"),
    "run.restore_preparation": ("live_flow", "restore_run_preparation"),
    "plan.confirm_current_step": ("live_flow", "confirm_current_sequence_step"),
    "plan.terminate_sequence": ("live_flow", "terminate_sequence"),
    "run.start_manual_capture": ("live_flow", "start_manual_capture_from_ui"),
    "run.open_calibration_workspace": (
        "live_flow",
        "request_calibration_workspace",
    ),
    "run.select_generation_label": ("live_flow", "select_generation_state"),
    "run.confirm_generation_label": (
        "live_flow",
        "confirm_generation_state_selection",
    ),
    "run.cancel_generation_switch": (
        "live_flow",
        "cancel_generation_state_switch",
    ),
    "run.emergency_stop": ("live_flow", "request_emergency_stop"),
    "run.submit_completion_tag": (
        "live_flow",
        "submit_operator_finalize_tag",
    ),
    "run.retry_completion_persistence": (
        "live_flow",
        "retry_operator_finalize_persistence",
    ),
}

GUARDED_COMMAND_ROUTES: dict[str, tuple[str, str, str]] = {
    "run.request_early_completion": (
        "live_flow",
        "open_early_finalize_cover",
        "request_operator_early_finalize",
    ),
    "run.request_timed_observation": (
        "live_flow",
        "open_timed_fallback_cover",
        "request_operator_timed_observation",
    ),
    "run.emergency_stop": (
        "live_flow",
        "arm_emergency_stop",
        "request_emergency_stop",
    ),
}


@dataclass(frozen=True)
class RunCommandState:
    command_id: str
    available: bool
    reason: str
    guard_state: str
    pending_command_id: int | None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> RunCommandState:
        from ui_module.live_run_snapshot import validate_command_state
        validate_command_state(value)
        raw_pending = value.get("pending_command_id")
        pending = (
            int(raw_pending)
            if isinstance(raw_pending, int) and not isinstance(raw_pending, bool)
            else None
        )
        return cls(
            command_id=str(value.get("command_id") or "").strip(),
            available=bool(value.get("available", False)),
            reason=str(value.get("reason") or "").strip(),
            guard_state=str(value.get("guard_state") or "none").strip().lower(),
            pending_command_id=pending,
        )


@dataclass(frozen=True)
class CommandDispatchReceipt:
    command_name: str
    accepted: bool
    command_id: int | None
    queue_depth: int
    reason: str


@dataclass(frozen=True)
class RunPressureChannelProjection:
    channel_id: str
    display_name: str
    color: str
    physical_index: int | None
    physical_name: str
    execution_supported: bool
    physical_channel_id: str = ""
    controller_id: str = ""

    @property
    def mapping_label(self) -> str:
        compact, _complete = physical_channel_identity_text(
            physical_index=self.physical_index,
            display_name=self.physical_name,
            channel_id=self.physical_channel_id,
            controller_id=self.controller_id,
        )
        return compact

    @property
    def mapping_detail(self) -> str:
        _compact, complete = physical_channel_identity_text(
            physical_index=self.physical_index,
            display_name=self.physical_name,
            channel_id=self.physical_channel_id,
            controller_id=self.controller_id,
        )
        return complete


@dataclass(frozen=True)
class RunPressurePointProjection:
    raw: Mapping[str, Any]
    targets_mbar: tuple[tuple[str, float | None], ...]


@dataclass(frozen=True)
class RunPressureProjection:
    channels: tuple[RunPressureChannelProjection, ...]
    basis_targets_mbar: tuple[tuple[str, float | None], ...]
    points: tuple[RunPressurePointProjection, ...]
    execution_supported: bool
    blocking_reason: str

    def basis_value(self, channel_id: str) -> float | None:
        return dict(self.basis_targets_mbar).get(channel_id)


_PRESSURE_FORWARD_COMMANDS = (
    "plan.confirm_startup_basis",
    "plan.start_auto",
    "plan.confirm_current_step",
)


def _finite_pressure(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _strict_pressure_map(
    value: Mapping[str, Any],
    channel_ids: tuple[str, ...],
    *,
    label: str,
) -> tuple[dict[str, float | None], str]:
    raw = {str(key): item for key, item in value.items()}
    expected = set(channel_ids)
    present = set(raw)
    missing = [channel_id for channel_id in channel_ids if channel_id not in present]
    extra = sorted(present - expected)
    if missing or extra:
        detail = []
        if missing:
            detail.append("missing " + ", ".join(missing))
        if extra:
            detail.append("extra " + ", ".join(extra))
        reason = f"{label} channel mismatch: {'; '.join(detail)}"
    else:
        reason = ""
    result = {
        channel_id: _finite_pressure(raw.get(channel_id))
        for channel_id in channel_ids
    }
    invalid = [
        channel_id for channel_id, number in result.items() if number is None
    ]
    if invalid and not reason:
        reason = f"{label} has non-numeric pressure: {', '.join(invalid)}"
    return result, reason


def _record_pressure_map(
    value: Any,
    channel_ids: tuple[str, ...],
    *,
    label: str,
) -> tuple[dict[str, float | None], str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return (
            {channel_id: None for channel_id in channel_ids},
            f"{label} is missing its complete channel map",
        )
    raw: dict[str, Any] = {}
    duplicate = ""
    for item in value:
        if not isinstance(item, Mapping):
            continue
        channel_id = str(item.get("channel_id") or item.get("logical_id") or "")
        if not channel_id:
            continue
        if channel_id in raw:
            duplicate = channel_id
            continue
        raw[channel_id] = item.get("value")
    result, reason = _strict_pressure_map(raw, channel_ids, label=label)
    if duplicate:
        reason = f"{label} contains duplicate channel {duplicate}"
    return result, reason


def _step_pressure_map(
    step: Mapping[str, Any],
    channel_ids: tuple[str, ...],
    *,
    exact_legacy_pair: bool,
) -> tuple[dict[str, float | None], str]:
    step_id = str(step.get("step_id") or "unnamed step")
    direct = step.get("target_pressures_mbar")
    if isinstance(direct, Mapping):
        return _strict_pressure_map(
            direct,
            channel_ids,
            label=f"pressure targets for {step_id}",
        )
    metadata = step.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    metadata_targets = metadata.get("pressure_targets_mbar")
    if isinstance(metadata_targets, Mapping):
        return _strict_pressure_map(
            metadata_targets,
            channel_ids,
            label=f"pressure targets for {step_id}",
        )
    if exact_legacy_pair:
        return _strict_pressure_map(
            {
                "oil": step.get("target_oil_mbar"),
                "water": step.get("target_water_mbar"),
            },
            channel_ids,
            label=f"legacy pressure targets for {step_id}",
        )
    return (
        {channel_id: None for channel_id in channel_ids},
        f"pressure targets for {step_id} are missing a complete channel map",
    )


def build_run_pressure_projection(snapshot: LiveRunSnapshot) -> RunPressureProjection:
    """Build a complete presentation map without generalizing the executor."""

    hardware = snapshot.section("hardware")
    pump = hardware.get("pump")
    pump = pump if isinstance(pump, Mapping) else {}
    raw_channels = pump.get("channels")
    raw_channels = (
        raw_channels
        if isinstance(raw_channels, Sequence)
        and not isinstance(raw_channels, (str, bytes, bytearray))
        else ()
    )
    channels: list[RunPressureChannelProjection] = []
    descriptor_reason = ""
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_channels):
        if not isinstance(raw, Mapping):
            if not descriptor_reason:
                descriptor_reason = f"pressure channel descriptor {index + 1} is invalid"
            continue
        channel_id = str(raw.get("channel_id") or raw.get("logical_id") or "").strip()
        display_name = str(raw.get("display_name") or "").strip()
        color = str(raw.get("color") or "").strip()
        if not channel_id and not descriptor_reason:
            descriptor_reason = f"pressure channel descriptor {index + 1} has no channel_id"
        if channel_id in seen_ids and not descriptor_reason:
            descriptor_reason = f"duplicate pressure channel_id: {channel_id}"
        seen_ids.add(channel_id)
        if not display_name and not descriptor_reason:
            descriptor_reason = f"pressure channel {channel_id or index + 1} has no display_name"
        if not QtGui.QColor.isValidColor(color):
            if not descriptor_reason:
                descriptor_reason = f"pressure channel {channel_id or index + 1} has no valid color"
            color = "#8b949e"
        raw_physical = raw.get("physical_index")
        physical_index = (
            int(raw_physical)
            if isinstance(raw_physical, int)
            and not isinstance(raw_physical, bool)
            and raw_physical >= 0
            else None
        )
        channels.append(
            RunPressureChannelProjection(
                channel_id=channel_id,
                display_name=display_name or channel_id or f"Channel {index + 1}",
                color=color,
                physical_index=physical_index,
                physical_name=str(
                    raw.get("physical_name")
                    or raw.get("adapter_channel_name")
                    or ""
                ).strip(),
                physical_channel_id=str(
                    raw.get("physical_channel_id") or ""
                ).strip(),
                controller_id=str(raw.get("controller_id") or "").strip(),
                execution_supported=bool(raw.get("execution_supported", False)),
            )
        )

    if not descriptor_reason and not 1 <= len(channels) <= 4:
        descriptor_reason = "pressure sequence must declare one to four channels"
    channel_ids = tuple(channel.channel_id for channel in channels)
    mapping_reason = ""
    if channels and not bool(pump.get("mapping_confirmed")):
        mapping_reason = "pressure channel mapping is NOT BOUND"
    elif channels and any(channel.physical_index is None for channel in channels):
        mapping_reason = "pressure channel mapping is incomplete"
    else:
        physical_indices = [
            channel.physical_index
            for channel in channels
            if channel.physical_index is not None
        ]
        if len(physical_indices) != len(set(physical_indices)):
            mapping_reason = "pressure channel mapping contains duplicate physical channels"

    exact_legacy_pair = len(channels) == 2 and set(channel_ids) == {"oil", "water"}
    runtime_reason = ""
    if channels and not all(channel.execution_supported for channel in channels):
        runtime_reason = "one or more confirmed channels are not executable in this snapshot"

    plan = snapshot.section("plan")
    basis = plan.get("basis")
    basis = basis if isinstance(basis, Mapping) else {}
    basis_map_raw = basis.get("target_pressures_mbar")
    if isinstance(basis_map_raw, Mapping):
        basis_map, basis_reason = _strict_pressure_map(
            basis_map_raw,
            channel_ids,
            label="startup basis",
        )
    else:
        basis_map, basis_reason = _record_pressure_map(
            basis.get("targets"),
            channel_ids,
            label="startup basis",
        )

    raw_steps = plan.get("steps")
    raw_steps = (
        raw_steps
        if isinstance(raw_steps, Sequence)
        and not isinstance(raw_steps, (str, bytes, bytearray))
        else ()
    )
    points: list[RunPressurePointProjection] = []
    point_reason = ""
    for raw_step in raw_steps:
        if not isinstance(raw_step, Mapping):
            if not point_reason:
                point_reason = "pressure point is not a mapping"
            continue
        targets, reason = _step_pressure_map(
            raw_step,
            channel_ids,
            exact_legacy_pair=exact_legacy_pair,
        )
        if reason and not point_reason:
            point_reason = reason
        points.append(
            RunPressurePointProjection(
                raw=raw_step,
                targets_mbar=tuple(
                    (channel_id, targets.get(channel_id))
                    for channel_id in channel_ids
                ),
            )
        )
    if int(plan.get("total_steps") or 0) > 0 and not points and not point_reason:
        point_reason = "pressure sequence has no projected pressure points"

    reason = next(
        (
            item
            for item in (
                descriptor_reason,
                mapping_reason,
                runtime_reason,
                basis_reason,
                point_reason,
            )
            if item
        ),
        "",
    )
    return RunPressureProjection(
        channels=tuple(channels),
        basis_targets_mbar=tuple(
            (channel_id, basis_map.get(channel_id)) for channel_id in channel_ids
        ),
        points=tuple(points),
        execution_supported=not reason,
        blocking_reason=reason,
    )


def _require_page_port(page: QtWidgets.QWidget, name: str) -> None:
    if not callable(getattr(page, name, None)):
        raise TypeError(f"{type(page).__name__} is missing {name}()")


class DesktopCommandRouter:
    """Map catalog IDs to the existing bounded source/action mailbox."""

    def __init__(self, submitter: Callable[..., Any]) -> None:
        if not callable(submitter):
            raise TypeError("command submitter must be callable")
        self._submitter = submitter
        self._pending_names: dict[int, str] = {}

    @classmethod
    def from_boundary(cls, boundary: Any) -> DesktopCommandRouter:
        submit = getattr(boundary, "submit", None)
        if not callable(submit):
            raise TypeError("command boundary does not expose submit")
        return cls(submit)

    def submit(
        self,
        command_name: str,
        *,
        guard_state: str = "none",
        args: Sequence[Any] = (),
        kwargs: Mapping[str, Any] | None = None,
    ) -> CommandDispatchReceipt:
        name = str(command_name or "").strip()
        existing_id = self.pending_command_id(name)
        if existing_id is not None:
            return CommandDispatchReceipt(
                name,
                False,
                existing_id,
                len(self._pending_names),
                "command_pending",
            )
        if name in GUARDED_COMMAND_ROUTES:
            source, open_action, confirm_action = GUARDED_COMMAND_ROUTES[name]
            action = (
                confirm_action
                if str(guard_state).lower() in {"armed", "open", "confirm"}
                else open_action
            )
        elif name in COMMAND_ROUTES:
            source, action = COMMAND_ROUTES[name]
        else:
            return CommandDispatchReceipt(name, False, None, 0, "unknown_command")
        payload = dict(kwargs or {})
        try:
            raw = self._submitter(source, action, *tuple(args), **payload)
        except Exception as exc:  # noqa: BLE001 - surface boundary failure to UI
            return CommandDispatchReceipt(
                name,
                False,
                None,
                0,
                f"{type(exc).__name__}: {exc}",
            )
        accepted = bool(getattr(raw, "accepted", bool(raw)))
        raw_id = getattr(raw, "command_id", None)
        command_id = (
            int(raw_id)
            if isinstance(raw_id, int) and not isinstance(raw_id, bool)
            else None
        )
        queue_depth = int(getattr(raw, "queue_depth", 0) or 0)
        reason = str(getattr(raw, "reason", "") or "")
        if accepted and command_id is not None:
            self._pending_names[command_id] = name
        return CommandDispatchReceipt(
            name,
            accepted,
            command_id,
            queue_depth,
            reason,
        )

    def pending_command_id(self, command_name: str) -> int | None:
        name = str(command_name or "").strip()
        return next(
            (
                command_id
                for command_id, pending_name in self._pending_names.items()
                if pending_name == name
            ),
            None,
        )

    def pending_commands(self) -> dict[str, int]:
        return {
            name: command_id
            for command_id, name in self._pending_names.items()
        }

    def describe_outcome(self, outcome: Any) -> tuple[str, bool, str] | None:
        raw_id = getattr(outcome, "command_id", None)
        if not isinstance(raw_id, int) or isinstance(raw_id, bool):
            return None
        name = self._pending_names.pop(raw_id, "")
        if not name:
            return None
        succeeded = bool(getattr(outcome, "succeeded", False))
        error = str(getattr(outcome, "error", "") or "")
        message = (
            f"Completed · {name.rsplit('.', 1)[-1].replace('_', ' ')}"
            if succeeded and not error
            else f"Failed · {name.rsplit('.', 1)[-1].replace('_', ' ')} · {error or 'request not accepted'}"
        )
        return name, succeeded and not error, message


class GuardedRunButton(QtWidgets.QPushButton):
    def __init__(self, label: str, semantic: str) -> None:
        super().__init__(label)
        self._base_label = label
        self._semantic = semantic
        self._guard_armed = False
        self._guard_progress = 0.0
        self._pending = False
        self._panel_colour = QtGui.QColor("#ffffff")
        self._cover_colour = QtGui.QColor("#eef1f4")
        self._border_colour = QtGui.QColor("#718090")
        self._disabled_colour = QtGui.QColor("#929ca7")
        self._semantic_colour = QtGui.QColor("#1769aa")
        self._guard_animation = QtCore.QVariantAnimation(self)
        self._guard_animation.setDuration(80)
        self._guard_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._guard_animation.valueChanged.connect(self._guard_tick)
        self.setObjectName("runGuardedCommand")
        self.setProperty("semantic", semantic)
        side = 112 if semantic == "emergency" else 72
        self.setFixedSize(side, side)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{label} guarded action")

    def set_theme(self, theme: Any) -> None:
        semantic_colour = {
            "early": theme.warning,
            "observe": theme.info,
            "emergency": theme.danger,
        }.get(self._semantic, theme.focus)
        self._panel_colour = QtGui.QColor(theme.panel)
        self._cover_colour = QtGui.QColor("#ffffff")
        self._cover_colour.setAlpha(
            176 if str(getattr(theme, "key", "")).endswith("_dark") else 208
        )
        self._border_colour = QtGui.QColor(theme.border_strong)
        self._disabled_colour = QtGui.QColor(theme.text_disabled)
        self._semantic_colour = QtGui.QColor(semantic_colour)
        self.update()

    def set_action_label(self, label: str) -> None:
        value = str(label or "").strip()
        if not value:
            return
        self._base_label = value
        self.setAccessibleName(f"{value} guarded action")
        self.update()

    @QtCore.Slot(object)
    def _guard_tick(self, value: object) -> None:
        if not isinstance(value, (int, float)):
            return
        self._guard_progress = float(value)
        self.update()

    def apply_state(self, state: RunCommandState | None) -> None:
        available = state is not None and state.available
        guard = state.guard_state if state is not None else "none"
        pending = state is not None and state.pending_command_id is not None
        armed = guard in {"armed", "open", "confirm"}
        if armed != self._guard_armed:
            self._guard_animation.stop()
            self._guard_animation.setStartValue(self._guard_progress)
            self._guard_animation.setEndValue(1.0 if armed else 0.0)
            self._guard_animation.start()
        self._guard_armed = armed
        self._pending = pending
        self.setText(self._base_label)
        self.setEnabled(bool(available and not pending))
        self.setToolTip(
            state.reason
            if state is not None and state.reason
            else "Guard state is controlled by the runtime snapshot."
        )
        self.setProperty("armed", armed)
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        side = max(0., min(self.width(), self.height()) - 15.)
        rect = QtCore.QRectF((self.width()-side)/2, (self.height()-side)/2, side, side)
        semantic = QtGui.QColor(
            self._semantic_colour if self.isEnabled() else self._disabled_colour
        )
        action_fill = QtGui.QColor(semantic)
        action_fill.setAlpha(224 if self._guard_armed else 38)
        painter.setPen(QtGui.QPen(semantic, 1.4))
        painter.setBrush(action_fill)
        painter.drawEllipse(rect)
        action_font = painter.font()
        font_size = 12 if self._semantic == "emergency" else 10
        action_font.setPixelSize(round(font_size * float(getattr(self.window(), "font_scale", 1.0))))
        action_font.setBold(True)
        painter.setFont(action_font)
        painter.setPen(QtGui.QColor("#ffffff") if self._guard_armed else semantic)
        if self._guard_progress >= 0.92:
            painter.drawText(
                rect,
                QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap,
                "PENDING" if self._pending else self._base_label,
            )

        cover = QtCore.QRectF(rect)
        cover.translate(0.0, -(cover.height() + 10.0) * self._guard_progress)
        painter.fillRect(cover, self._cover_colour)
        painter.setPen(QtGui.QPen(self._border_colour, 1.0))
        painter.drawRect(cover)
        if self._guard_progress < 0.92:
            painter.drawLine(cover.topLeft(), cover.bottomRight())
            painter.drawLine(cover.bottomLeft(), cover.topRight())
            painter.setPen(self._disabled_colour)
            painter.drawText(
                cover,
                QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap,
                self._base_label + "\nCOVER",
            )
        painter.end()


class _UpwardLabelComboBox(QtWidgets.QComboBox):
    def showPopup(self) -> None:
        super().showPopup()
        popup = self.view().window()
        anchor = self.mapToGlobal(QtCore.QPoint(0, 0))
        screen = self.screen().availableGeometry()
        popup.move(max(screen.left(), min(anchor.x(), screen.right() - popup.width() + 1)),
                   max(screen.top(), anchor.y() - popup.height()))


class RunCommandConsole(QtWidgets.QFrame):
    commandRequested = QtCore.Signal(str, object)

    def __init__(self, settings: QtCore.QSettings | None = None) -> None:
        super().__init__()
        self.directory_memory = DirectoryMemoryService(
            settings or local_settings('directories.ini')
        )
        self._pressure_projection = RunPressureProjection((), (), (), False, "")
        self._basis_signature: tuple[tuple[Any, ...], ...] = ()
        self._basis_plan_key = ""
        self._pressure_items: list[
            tuple[QtWidgets.QTreeWidgetItem, QtWidgets.QLabel, tuple[str, ...]]
        ] = []
        self.basis_inputs: dict[str, QtWidgets.QLineEdit] = {}
        self.basis_primary_labels: dict[str, QtWidgets.QLabel] = {}
        self.basis_secondary_labels: dict[str, QtWidgets.QLabel] = {}
        # Compatibility aliases are rebound only when an exact legacy pair is
        # present. These hidden defaults never create visible Oil/Water rows.
        self._legacy_basis_oil_placeholder = QtWidgets.QLineEdit()
        self._legacy_basis_water_placeholder = QtWidgets.QLineEdit()
        self.basis_oil = self._legacy_basis_oil_placeholder
        self.basis_water = self._legacy_basis_water_placeholder
        self.setObjectName("runCommandConsole")
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        outer.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        heading = QtWidgets.QLabel("RUN PREPARATION")
        heading.setObjectName("runHudEyebrow")
        outer.addWidget(heading)

        self.sequence_toggle = QtWidgets.QPushButton("PRESSURE POINT  v")
        self.sequence_toggle.setObjectName("runDisclosureToggle")
        self.sequence_toggle.setCheckable(True)
        self.sequence_toggle.setChecked(True)
        self.sequence_toggle.setToolTip(
            "Show the current basis, current point and next-point confirmation"
        )
        outer.addWidget(self.sequence_toggle)

        self.sequence_panel = QtWidgets.QFrame()
        self.sequence_panel.setObjectName("runSequenceConfirmationPanel")
        sequence_panel_layout = QtWidgets.QVBoxLayout(self.sequence_panel)
        sequence_panel_layout.setContentsMargins(8, 7, 0, 8)
        sequence_panel_layout.setSpacing(4)
        self.sequence_identity = QtWidgets.QLabel("No executable workflow")
        self.sequence_identity.setObjectName("runCommandPrimary")
        self.sequence_identity.setWordWrap(True)
        self.load_sequence = QtWidgets.QPushButton("LOAD PRESSURE SEQUENCE")
        self.load_sequence.setObjectName("runCompactCommand")
        self.build_queue = QtWidgets.QPushButton("BUILD TEMPLATE QUEUE...")
        self.build_queue.setObjectName("runTemplateQueue")
        self.build_queue.clicked.connect(self._choose_template_queue)
        self.queue_status = QtWidgets.QLabel('')
        self.queue_status.setWordWrap(True)
        self.queue_continue = QtWidgets.QPushButton('CONTINUE TO NEXT TEMPLATE')
        self.queue_continue.setObjectName('continueTemplateQueue')
        self.queue_continue.clicked.connect(lambda: self._emit('plan.continue_template_queue'))
        self.queue_continue.hide()
        self.sequence_source = QtWidgets.QLabel("No pressure sequence loaded")
        self.sequence_source.setObjectName("runCommandSecondary")
        self.sequence_source.setWordWrap(True)
        self.sequence_context = QtWidgets.QLabel("—")
        self.sequence_context.setObjectName("runCommandSecondary")
        self.sequence_context.setWordWrap(True)
        self.sequence_basis = QtWidgets.QLabel("LIVE BASIS · unavailable")
        self.sequence_basis.setObjectName("runCommandSecondary")
        self.sequence_basis.setWordWrap(True)
        sequence_panel_layout.addWidget(self.sequence_identity)
        sequence_panel_layout.addWidget(self.load_sequence)
        sequence_panel_layout.addWidget(self.build_queue)
        sequence_panel_layout.addWidget(self.queue_status)
        sequence_panel_layout.addWidget(self.queue_continue)
        sequence_panel_layout.addWidget(self.sequence_source)
        sequence_panel_layout.addWidget(self.sequence_context)
        sequence_panel_layout.addWidget(self.sequence_basis)

        self.basis_gate = QtWidgets.QLabel(
            "AUTO BLOCKED · load a sequence, then confirm this live session's basis"
        )
        self.basis_gate.setObjectName("runBasisGate")
        self.basis_gate.setWordWrap(True)
        sequence_panel_layout.addWidget(self.basis_gate)
        self.basis_rows = QtWidgets.QWidget()
        self.basis_rows.setObjectName("runBasisRows")
        self.basis_rows_layout = QtWidgets.QVBoxLayout(self.basis_rows)
        self.basis_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.basis_rows_layout.setSpacing(4)
        sequence_panel_layout.addWidget(self.basis_rows)
        self.confirm_basis = QtWidgets.QPushButton("CONFIRM LIVE BASIS")
        self.confirm_basis.setObjectName("runCompactCommand")
        sequence_panel_layout.addWidget(self.confirm_basis)
        self.priming_status = QtWidgets.QLabel()
        self.priming_status.setWordWrap(True)
        self.confirm_priming = QtWidgets.QPushButton("CONFIRM LIQUID PATH READY")
        self.confirm_priming.setObjectName("confirmManualPriming")
        self.confirm_priming.setToolTip("Record your observation for this run; this does not apply pressure")
        self.auto_advance = QtWidgets.QCheckBox("Allow automatic transitions for this run")
        self.auto_advance.setObjectName("authorizeAutoAdvance")
        self.auto_advance.setToolTip("Does not start pressure. Steps requiring operator confirmation still wait.")
        sequence_panel_layout.addWidget(self.priming_status)
        sequence_panel_layout.addWidget(self.confirm_priming)
        sequence_panel_layout.addWidget(self.auto_advance)

        self.sequence_steps = QtWidgets.QTreeWidget()
        self.sequence_steps.setObjectName("runSequenceSteps")
        self.sequence_steps.setHeaderLabels(("Step", "Channel targets", "Completion / gate", "State"))
        self.sequence_steps.setRootIsDecorated(False)
        self.sequence_steps.setAlternatingRowColors(False)
        self.sequence_steps.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.sequence_steps.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.NoSelection
        )
        self.sequence_steps.setMinimumHeight(180)
        self.sequence_steps.setMaximumHeight(320)
        self.sequence_columns = install_responsive_columns(
            self.sequence_steps,
            (
                ResponsiveColumn("compact", minimum=88, maximum=135),
                ResponsiveColumn("elastic", minimum=190, weight=4),
                ResponsiveColumn("compact", minimum=92, maximum=150),
                ResponsiveColumn("compact", minimum=100, maximum=150),
            ),
        )
        self.steps_toggle = QtWidgets.QPushButton("PRESSURE SEQUENCE  ▾")
        self.steps_toggle.setCheckable(True)
        self.steps_toggle.setObjectName("runDisclosureToggle")
        self.steps_toggle.toggled.connect(self.sequence_steps.setVisible)
        self.steps_toggle.toggled.connect(
            lambda opened: self.steps_toggle.setText("PRESSURE SEQUENCE  ▾" if opened else "PRESSURE SEQUENCE  ▸")
        )
        sequence_panel_layout.addWidget(self.steps_toggle)
        sequence_panel_layout.addWidget(self.sequence_steps)
        self.steps_toggle.setChecked(True)
        self._sequence_render_key: object = None
        self._sequence_last_current = ""
        self._sequence_preview_open = False
        self.sequence_next_label = QtWidgets.QLabel("No pressure sequence loaded")
        self.sequence_next_label.setWordWrap(True)

        sequence_actions = QtWidgets.QHBoxLayout()
        sequence_actions.setContentsMargins(0, 0, 0, 0)
        sequence_actions.setSpacing(5)
        self.confirm_step = QtWidgets.QPushButton("CONFIRM NEXT POINT")
        self.confirm_step.setObjectName("runCompactCommand")
        self.start_auto = QtWidgets.QPushButton("PREVIEW SEQUENCE")
        self.start_auto.setObjectName("runCompactCommand")
        self.terminate_sequence = QtWidgets.QPushButton("END SEQUENCE")
        self.terminate_sequence.setObjectName("runCompactCommand")
        self.end_live_session = QtWidgets.QPushButton("END LIVE SESSION")
        self.end_live_session.setObjectName("endLiveCommand")
        self.end_live_session.setToolTip(
            "End this Live session: camera and pump close. The application "
            "stays open for Offline."
        )
        sequence_actions.addWidget(self.start_auto)
        sequence_actions.addWidget(self.terminate_sequence)
        sequence_panel_layout.addLayout(sequence_actions)
        self.cancel_preview = QtWidgets.QPushButton("CANCEL PREVIEW")
        self.cancel_preview.setObjectName("runCompactCommand")
        self.cancel_preview.clicked.connect(lambda: self._emit("plan.cancel_preview"))
        sequence_panel_layout.addWidget(self.cancel_preview)
        self.restore_preparation = QtWidgets.QPushButton("RECHECK / RESTORE PREPARATION")
        self.restore_preparation.setObjectName("runCompactCommand")
        self.restore_preparation.clicked.connect(lambda: self._emit("run.restore_preparation"))
        sequence_panel_layout.addWidget(self.restore_preparation)
        outer.addWidget(self.sequence_panel)

        self.point_panel = QtWidgets.QWidget()
        self.point_panel.setObjectName("currentPointPanel")
        outer.addWidget(self.point_panel)
        outer = QtWidgets.QVBoxLayout(self.point_panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(3)
        outer.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.point_panel.setAccessibleName("Current data point controls")
        self.point_heading = QtWidgets.QLabel("CURRENT DATA POINT")
        self.point_heading.setObjectName("runHudEyebrow")
        self.point_heading.setParent(self.point_panel)
        self.point_heading.hide()

        self.capture = QtWidgets.QPushButton("CAPTURE")
        self.capture.setObjectName("runCompactCommand")

        self.generation_row = QtWidgets.QWidget()
        generation_layout = QtWidgets.QHBoxLayout(self.generation_row)
        generation_layout.setContentsMargins(0, 0, 0, 0)
        generation_layout.setSpacing(5)
        self.generation_choice = _UpwardLabelComboBox()
        self.generation_choice.setPlaceholderText("Select droplet state")
        self.generation_choice.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.generation_choice.setMinimumContentsLength(8)
        self.generation_choice.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.generation_choice.setObjectName("typedInput")
        self._generation_choice_context: tuple[str, str, str] | None = None
        self.generation_select = QtWidgets.QPushButton("SET")
        self.generation_select.setObjectName("runCompactCommand")
        self.generation_confirm = QtWidgets.QPushButton("CONFIRM")
        self.generation_confirm.setObjectName("runCompactCommand")
        self.generation_cancel = QtWidgets.QPushButton("CANCEL")
        self.generation_cancel.setObjectName("runCompactCommand")
        self.generation_cancel.setToolTip("Cancel the pending generation switch")
        self.generation_cancel.hide()
        generation_layout.addWidget(self.generation_choice, 1)
        self.generation_select.hide()
        generation_layout.addWidget(self.generation_confirm)
        generation_layout.addWidget(self.generation_cancel)
        outer.addWidget(self.generation_row)
        self.generation_legend = QtWidgets.QLabel()
        self.generation_legend.setObjectName("runCommandSecondary")
        self.generation_legend.setWordWrap(True)
        self.generation_status = QtWidgets.QLabel()
        self.generation_status.setObjectName("runGenerationStatus")
        self.generation_status.setWordWrap(True)
        outer.addWidget(self.generation_legend)
        outer.addWidget(self.generation_status)
        self.generation_legend.hide()
        self.generation_status.hide()

        self.early = GuardedRunButton("EARLY", "early")
        self.observe = GuardedRunButton("VIDEO\nONLY", "observe")
        self.observe.hide()
        self.emergency = GuardedRunButton("STOP", "emergency")
        generation_layout.addWidget(self.early)
        generation_layout.addWidget(self.observe)
        generation_layout.addWidget(self.capture)
        self.guard_caption = QtWidgets.QLabel(
            "Point actions: open COVER, then press. STOP lives in SAFETY."
        )
        self.guard_caption.setObjectName("runCommandSecondary")
        self.guard_caption.setWordWrap(True)
        outer.addWidget(self.guard_caption)
        self.guard_caption.hide()

        self.finalize_panel = QtWidgets.QFrame()
        self.finalize_panel.setObjectName("runFinalizePanel")
        finalize_layout = QtWidgets.QVBoxLayout(self.finalize_panel)
        finalize_layout.setContentsMargins(0, 4, 0, 0)
        finalize_layout.setSpacing(5)
        self.finalize_heading = QtWidgets.QLabel("RETAINED DATA · TAG REQUIRED")
        self.finalize_heading.setObjectName("runHudEyebrow")
        finalize_layout.addWidget(self.finalize_heading)
        self.finalize_tag = QtWidgets.QComboBox()
        self.finalize_tag.setObjectName("typedInput")
        self.finalize_tag.setPlaceholderText("Select the primary reason")
        self.finalize_note = QtWidgets.QLineEdit()
        self.finalize_note.setObjectName("typedInput")
        self.finalize_note.setPlaceholderText("Operator note · required for CUSTOM")
        finalize_layout.addWidget(self.finalize_tag)
        finalize_layout.addWidget(self.finalize_note)
        finalize_actions = QtWidgets.QVBoxLayout()
        finalize_actions.setContentsMargins(0, 0, 0, 0)
        finalize_actions.setSpacing(5)
        self.finalize_submit = QtWidgets.QPushButton("CONFIRM TAG")
        self.finalize_submit.setObjectName("runCompactCommand")
        self.finalize_retry = QtWidgets.QPushButton("RETRY SAFE PERSISTENCE")
        self.finalize_retry.setObjectName("runCompactCommand")
        finalize_actions.addWidget(self.finalize_submit)
        finalize_actions.addWidget(self.finalize_retry)
        finalize_layout.addLayout(finalize_actions)
        outer.addWidget(self.finalize_panel)
        self.finalize_panel.hide()
        self.emergency_reason_button = QtWidgets.QPushButton("STOP REASON")
        self.emergency_reason_button.setObjectName("runCompactCommand")
        self.emergency_reason_button.hide()
        self.emergency_reason_dialog = QtWidgets.QDialog(self)
        self.emergency_reason_dialog.setWindowTitle("Emergency-stop reason")
        self.emergency_reason_dialog.setModal(False)
        reason_layout = QtWidgets.QVBoxLayout(self.emergency_reason_dialog)
        self.emergency_reason_status = QtWidgets.QLabel()
        self.emergency_reason_status.setWordWrap(True)
        self.emergency_reason_choice = QtWidgets.QComboBox()
        self.emergency_reason_choice.setObjectName("typedInput")
        self.emergency_reason_note = QtWidgets.QLineEdit()
        self.emergency_reason_note.setObjectName("typedInput")
        self.emergency_reason_note.setPlaceholderText("Operator note · required for CUSTOM")
        self.emergency_reason_submit = QtWidgets.QPushButton("SAVE REASON")
        for widget in (self.emergency_reason_status, self.emergency_reason_choice,
                       self.emergency_reason_note, self.emergency_reason_submit):
            reason_layout.addWidget(widget)
        self._emergency_reason_shown_id = ""
        self._emergency_reason_pending = False
        self._emergency_reason_validation = ""
        self.emergency_reason_button.clicked.connect(self._open_emergency_reason)
        self.emergency_reason_submit.clicked.connect(self._submit_emergency_reason)
        # The floating bar follows visible content height; no surplus-height spacer.

        self.feedback = QtWidgets.QLabel("Command path idle")
        self.feedback.setObjectName("runCommandFeedback")
        self.feedback.setWordWrap(True)
        self.feedback.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Minimum,
        )

        self.confirm_step.clicked.connect(
            lambda: self._emit("plan.confirm_current_step")
        )
        self.load_sequence.clicked.connect(self._choose_sequence)
        self.confirm_basis.clicked.connect(self._confirm_run_basis)
        self.confirm_priming.clicked.connect(lambda: self._emit("plan.confirm_manual_priming"))
        self.auto_advance.clicked.connect(
            lambda checked: self._emit("plan.set_auto_advance_enabled", args=(bool(checked),))
        )
        self.start_auto.clicked.connect(lambda: self._emit("plan.start_auto"))
        self.sequence_toggle.toggled.connect(self._set_sequence_panel_open)
        self.terminate_sequence.clicked.connect(
            lambda: self._emit("plan.terminate_sequence")
        )
        self.end_live_session.clicked.connect(self._request_end_live)
        self.skip_end_live_prompt = (
            os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"
        )
        self.capture.clicked.connect(lambda: self._emit("run.start_manual_capture"))
        self.generation_select.clicked.connect(self._request_generation_label)
        self.generation_choice.activated.connect(self._request_generation_label)
        self.generation_confirm.clicked.connect(
            lambda: self._emit("run.confirm_generation_label")
        )
        self.generation_cancel.clicked.connect(
            lambda: self._emit("run.cancel_generation_switch")
        )
        self.early.clicked.connect(
            lambda: self._emit("run.request_early_completion")
        )
        self.observe.clicked.connect(
            lambda: self._emit("run.request_timed_observation")
        )
        self.emergency.clicked.connect(lambda: self._emit("run.emergency_stop"))
        self.finalize_submit.clicked.connect(self._submit_finalize_tag)
        self.finalize_retry.clicked.connect(
            lambda: self._emit("run.retry_completion_persistence")
        )
        self.finalize_tag.currentIndexChanged.connect(
            self._update_finalize_submit_state
        )
        self.finalize_note.textChanged.connect(self._update_finalize_submit_state)
        self._states: dict[str, RunCommandState] = {}
        self._base_states: dict[str, RunCommandState] = {}
        self._local_pending_commands: dict[str, int] = {}
        # Keep the console scrollable at its natural extent. The minimum is
        # refreshed on font/style changes so 125% text is not frozen at the
        # 100% geometry, without creating a scroll-area relayout feedback loop.
        outer.activate()
        self.setMinimumHeight(self.sizeHint().height())

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            layout = self.layout()
            if layout is not None:
                layout.activate()
            self.setMinimumHeight(self.sizeHint().height())

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refresh_sequence_pressure_layout()

    @QtCore.Slot()
    def _choose_sequence(self) -> None:
        start = str(self.sequence_source.toolTip() or "").strip()
        if not start:
            start = self.directory_memory.start_path(DirectoryKey.PRESSURE_TEMPLATE)
        selected, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Load pressure sequence",
            start,
            "Pressure sequence JSON (*.json);;All files (*)",
        )
        if selected:
            if self.sequence_source.toolTip() and QtWidgets.QMessageBox.question(
                self,
                "Replace pressure sequence",
                "Replace the plan that has not started?\n"
                "The new plan requires fresh basis, liquid-path and automatic-transition confirmations.",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            ) != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            self.directory_memory.remember(
                DirectoryKey.PRESSURE_TEMPLATE,
                selected,
                selected_file=True,
            )
            self._emit("plan.load_pressure_sequence", args=(selected,))

    def _choose_template_queue(self) -> None:
        from ui_module.template_queue_qt import choose_template_queue
        selected = choose_template_queue(self, self.directory_memory.start_path(DirectoryKey.PRESSURE_TEMPLATE))
        if selected:
            self._emit("plan.load_pressure_sequence", args=(selected,))

    def _request_end_live(self) -> None:
        # Pending paperwork gates the next start, never safe zero / release.
        # The host still waits for the real emergency recording tail.
        if not self.skip_end_live_prompt:
            box = QtWidgets.QMessageBox(self)
            box.setObjectName("endLiveSessionConfirm")
            box.setWindowTitle("End Live session")
            box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            releasing = self.end_live_session.property('endPhase') in {'observing', 'release_failed'}
            box.setText("End observation and release devices?" if releasing else "Stop this Live session and request zero pressure?")
            box.setInformativeText(
                "Current zero pressure will be checked again. The application stays open."
                if releasing else "Measurement and recording will stop. The camera stays open for zero-pressure observation; release it when observation is complete."
            )
            box.setStandardButtons(
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.No
            )
            box.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
            if box.exec() != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        self._emit("run.end_live_session")

    @QtCore.Slot()
    def _confirm_run_basis(self) -> None:
        if not self._pressure_projection.execution_supported:
            self.set_feedback(
                "Rejected · "
                + (
                    self._pressure_projection.blocking_reason
                    or "pressure execution is not admitted"
                ),
                failed=True,
            )
            return
        if self.basis_inputs:
            try:
                values = {name: float(editor.text().strip()) for name,editor in self.basis_inputs.items()}
                if not values or not all(math.isfinite(value) for value in values.values()):
                    raise ValueError
            except ValueError:
                self.set_feedback('Rejected · enter a finite basis value for every participating channel', failed=True)
                return
            recovery = getattr(self, '_pause_basis_reconfirmation', False)
            if recovery and QtWidgets.QMessageBox.question(self, 'Reconfirm recovery basis',
                    'Retain the original run basis shown here?\nThe pump remains at zero for refill. '
                    'This confirms the planned basis, not current pressure readiness. '
                    'The selected preparation path must still reach its targets.') != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            self._emit('plan.confirm_startup_basis', args=(values,),
                       kwargs={'override_out_of_tolerance': True} if recovery else {})
            return
        self.set_feedback('Rejected ? no confirmed basis channels are available', failed=True)

    @QtCore.Slot(bool)
    def _set_sequence_panel_open(self, opened: bool) -> None:
        self.sequence_panel.setVisible(bool(opened))
        self.sequence_toggle.setText(
            "PRESSURE POINT  v" if opened else "PRESSURE POINT  >"
        )
        self.sequence_toggle.setToolTip(
            "Hide the current basis and next-point confirmation"
            if opened
            else "Show the current basis and next-point confirmation"
        )

    def _emit(self, command_id: str, **payload: Any) -> None:
        state = self._states.get(command_id)
        data = dict(payload)
        data["guard_state"] = state.guard_state if state is not None else "none"
        self.commandRequested.emit(command_id, data)

    def _request_generation_label(self) -> None:
        state_id = self.generation_choice.currentData()
        if state_id is None:
            return
        self._emit("run.select_generation_label", args=(str(state_id),))

    def _submit_finalize_tag(self) -> None:
        tag_code = self.finalize_tag.currentData()
        if tag_code is None:
            return
        self._emit(
            "run.submit_completion_tag",
            args=(str(tag_code), self.finalize_note.text()),
        )

    def _open_emergency_reason(self) -> None:
        self.emergency_reason_dialog.show()
        self.emergency_reason_dialog.raise_()
        self.emergency_reason_dialog.activateWindow()

    def _submit_emergency_reason(self) -> None:
        code = str(self.emergency_reason_choice.currentData() or "")
        note = self.emergency_reason_note.text().strip()
        if not code or (code == "CUSTOM" and not note):
            self._emergency_reason_validation = "Select a reason; CUSTOM requires an operator note."
            self.emergency_reason_status.setText(self._emergency_reason_validation)
            return
        self._emergency_reason_validation = ""
        submitter = getattr(self, 'emergency_reason_submitter', None)
        if submitter is not None:
            try:
                submitter(code, note)
            except Exception as exc:
                self.emergency_reason_status.setText('Reason not saved: ' + str(exc))
            return
        self._emit("run.submit_emergency_stop_reason", args=(code, note))

    def _render_emergency_reason(self, plan: Mapping[str, Any]) -> None:
        reason = plan.get("emergency_stop_reason") or {}
        projection = getattr(self, 'emergency_reason_projection', None)
        if projection is not None:
            reason = projection()
        pending = bool(reason.get("pending"))
        self._emergency_reason_pending = pending
        self.emergency_reason_button.setVisible(pending)
        if not pending:
            self.emergency_reason_dialog.hide()
            return
        event_id = str(reason.get("event_id") or "")
        self.emergency_reason_status.setText(
            ("Zero-pressure command sent. " if reason.get("zero_command_accepted") else "Zero-pressure command failed; inspect the pressure fault. ")
            + "Select why this run was stopped. Closing this dialog leaves the reason pending."
            + ("\nSave failed: " + str(reason["save_error"]) if reason.get("save_error") else "")
            + ("\n" + self._emergency_reason_validation if self._emergency_reason_validation else "")
            + ('\nRun: ' + str(reason.get('run_id', '')) + '\nSource: ' + str(reason.get('source', 'current Live')) if projection else '')
        )
        state = self._states.get("run.submit_emergency_stop_reason")
        self._apply_button_state(self.emergency_reason_submit, state)
        if projection is not None:
            self.emergency_reason_submit.setEnabled(pending)
        if event_id != self._emergency_reason_shown_id:
            self._emergency_reason_shown_id = event_id
            self._emergency_reason_validation = ""
            self.emergency_reason_choice.clear()
            self.emergency_reason_choice.addItem("Select a reason", "")
            for code, label in dict(reason.get("tag_options") or {}).items():
                self.emergency_reason_choice.addItem(str(label), str(code))
            self.emergency_reason_note.clear()
            self._open_emergency_reason()

    def _update_finalize_submit_state(self) -> None:
        state = self._states.get("run.submit_completion_tag")
        tag_code = str(self.finalize_tag.currentData() or "")
        note = self.finalize_note.text().strip()
        valid_tag = bool(tag_code)
        if tag_code == "CUSTOM":
            valid_tag = bool(note)
        self.finalize_submit.setEnabled(
            bool(
                state
                and state.available
                and state.pending_command_id is None
                and valid_tag
            )
        )

    def _apply_button_state(
        self,
        button: QtWidgets.QAbstractButton,
        state: RunCommandState | None,
    ) -> None:
        projection = getattr(self, 'emergency_reason_projection', None)
        if button is getattr(self, 'emergency_reason_submit', None) and projection is not None:
            button.setEnabled(bool(projection().get('pending')))
            return
        available = state is not None and state.available
        pending = state is not None and state.pending_command_id is not None
        button.setEnabled(bool(available and not pending))
        reason = state.reason if state is not None and state.reason else ""
        if button.toolTip() != reason:
            button.setToolTip(reason)

    def _apply_local_pending_projection(self) -> None:
        self._states = dict(self._base_states)
        for command_id, pending_id in self._local_pending_commands.items():
            state = self._states.get(command_id)
            if state is not None:
                self._states[command_id] = replace(
                    state,
                    pending_command_id=pending_id,
                )

    def set_local_pending_commands(self, pending: Mapping[str, int]) -> None:
        self._local_pending_commands = {
            str(command_id): int(pending_id)
            for command_id, pending_id in pending.items()
        }
        self._apply_local_pending_projection()
        self._refresh_command_controls()

    def _refresh_command_controls(self) -> None:
        for button, command_id in (
            (self.load_sequence, "plan.load_pressure_sequence"),
            (self.build_queue, "plan.load_pressure_sequence"),
            (self.confirm_basis, "plan.confirm_startup_basis"),
            (self.confirm_priming, "plan.confirm_manual_priming"),
            (self.auto_advance, "plan.set_auto_advance_enabled"),
            (self.start_auto, "plan.start_auto"),
            (self.cancel_preview, "plan.cancel_preview"),
            (self.restore_preparation, "run.restore_preparation"),
            (self.confirm_step, "plan.confirm_current_step"),
            (self.terminate_sequence, "plan.terminate_sequence"),
            (self.end_live_session, "run.end_live_session"),
            (self.capture, "run.start_manual_capture"),
            (self.generation_select, "run.select_generation_label"),
            (self.generation_confirm, "run.confirm_generation_label"),
            (self.generation_cancel, "run.cancel_generation_switch"),
            (self.finalize_retry, "run.retry_completion_persistence"),
            (self.emergency_reason_submit, "run.submit_emergency_stop_reason"),
        ):
            self._apply_button_state(button, self._states.get(command_id))
        select_state = self._states.get("run.select_generation_label")
        self.generation_choice.setEnabled(
            bool(
                select_state
                and select_state.available
                and select_state.pending_command_id is None
                and self.generation_choice.count()
            )
        )
        self.early.apply_state(self._states.get("run.request_early_completion"))
        self.observe.apply_state(self._states.get("run.request_timed_observation"))
        self.emergency.apply_state(self._states.get("run.emergency_stop"))
        self._update_finalize_submit_state()

    @staticmethod
    def _completion_text(step: Mapping[str, Any]) -> str:
        policy = str(step.get("completion_policy") or "operator")
        duration = step.get("condition_duration_sec")
        if policy == "fixed_duration" and duration is not None:
            try:
                return f"{float(duration):g} s"
            except (TypeError, ValueError):
                return "fixed time"
        return {
            "steady_state": "steady-state judger",
            "pressure_ready": "pressure ready",
            "operator": "operator",
        }.get(policy, policy.replace("_", " "))

    @property
    def pressure_projection(self) -> RunPressureProjection:
        return self._pressure_projection

    @staticmethod
    def _channel_value_text(
        channel: RunPressureChannelProjection,
        value: float | None,
    ) -> str:
        rendered = "—" if value is None else f"{value:g}"
        number = '-' if channel.physical_index is None else str(channel.physical_index + 1)
        return f"CH {number} ({channel.display_name}) {rendered} mbar"

    def _clear_basis_rows(self) -> None:
        while self.basis_rows_layout.count():
            item = self.basis_rows_layout.takeAt(0)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.basis_inputs.clear()
        self.basis_primary_labels.clear()
        self.basis_secondary_labels.clear()

    def _sync_basis_rows(
        self,
        projection: RunPressureProjection,
        *,
        plan_key: str,
    ) -> None:
        signature = tuple(
            (
                channel.channel_id,
                channel.display_name,
                channel.color,
                channel.physical_index,
                channel.physical_name,
                channel.physical_channel_id,
                channel.controller_id,
            )
            for channel in projection.channels
        )
        rebuild = signature != self._basis_signature or plan_key != self._basis_plan_key
        previous = (
            {
                channel_id: editor.text()
                for channel_id, editor in self.basis_inputs.items()
            }
            if not rebuild
            else {}
        )
        if rebuild:
            self._clear_basis_rows()
            for channel in projection.channels:
                row = QtWidgets.QFrame()
                row.setObjectName("runBasisChannelRow")
                row_layout = QtWidgets.QVBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(3)
                identity_row = QtWidgets.QHBoxLayout()
                identity_row.setContentsMargins(0, 0, 0, 0)
                identity_row.setSpacing(6)
                accent = QtWidgets.QFrame()
                accent.setObjectName("runChannelAccent")
                accent.setFixedWidth(3)
                accent.setStyleSheet(f"background: {channel.color}; border: none;")
                labels = QtWidgets.QWidget()
                labels_layout = QtWidgets.QVBoxLayout(labels)
                labels_layout.setContentsMargins(0, 0, 0, 0)
                labels_layout.setSpacing(0)
                primary = QtWidgets.QLabel(channel.display_name)
                primary.setObjectName("runBasisChannelName")
                primary.setWordWrap(True)
                secondary = QtWidgets.QLabel(channel.mapping_label)
                secondary.setObjectName("runBasisChannelMapping")
                secondary.setWordWrap(True)
                secondary.setToolTip(channel.mapping_detail)
                secondary.setAccessibleDescription(channel.mapping_detail)
                labels_layout.addWidget(primary)
                labels_layout.addWidget(secondary)
                identity_row.addWidget(accent)
                identity_row.addWidget(labels, 1)
                row_layout.addLayout(identity_row)
                value_row = QtWidgets.QHBoxLayout()
                value_row.setContentsMargins(9, 0, 0, 0)
                value_row.setSpacing(6)
                editor = QtWidgets.QLineEdit()
                editor.setObjectName("typedInput")
                editor.setValidator(QtGui.QDoubleValidator(editor))
                editor.setPlaceholderText("Basis pressure")
                editor.setAccessibleName(
                    f"{channel.display_name} startup basis pressure in mbar"
                )
                unit = QtWidgets.QLabel("mbar")
                unit.setObjectName("runCommandSecondary")
                value_row.addWidget(editor, 1)
                value_row.addWidget(unit)
                row_layout.addLayout(value_row)
                self.basis_rows_layout.addWidget(row)
                self.basis_inputs[channel.channel_id] = editor
                self.basis_primary_labels[channel.channel_id] = primary
                self.basis_secondary_labels[channel.channel_id] = secondary
            self._basis_signature = signature
            self._basis_plan_key = plan_key
        for channel in projection.channels:
            editor = self.basis_inputs.get(channel.channel_id)
            if editor is None:
                continue
            value = projection.basis_value(channel.channel_id)
            if not editor.hasFocus() and (rebuild or not editor.isModified()):
                editor.setText("" if value is None else f"{value:g}")
                editor.setModified(False)
            elif channel.channel_id in previous and not editor.text():
                editor.setText(previous[channel.channel_id])
            editor.setEnabled(projection.execution_supported)
            editor.setToolTip(
                ""
                if projection.execution_supported
                else projection.blocking_reason
            )
        self.basis_oil = self.basis_inputs.get(
            "oil", self._legacy_basis_oil_placeholder
        )
        self.basis_water = self.basis_inputs.get(
            "water", self._legacy_basis_water_placeholder
        )

    def _block_pressure_forward_commands(self, reason: str) -> None:
        for command_id in _PRESSURE_FORWARD_COMMANDS:
            state = self._states.get(command_id)
            if state is None:
                continue
            self._states[command_id] = RunCommandState(
                command_id=state.command_id,
                available=False,
                reason=reason,
                guard_state=state.guard_state,
                pending_command_id=state.pending_command_id,
            )

    def _refresh_sequence_pressure_layout(
        self,
        available_width: int | None = None,
    ) -> None:
        if not self._pressure_items:
            return
        width = (
            self.sequence_steps.viewport().width()
            if available_width is None
            else int(available_width)
        )
        narrow = width < 560
        separator = "<br/>" if narrow else "&nbsp;&nbsp;·&nbsp;&nbsp;"
        for item, label, values in self._pressure_items:
            escaped = []
            for channel, value in zip(
                self._pressure_projection.channels,
                values,
                strict=True,
            ):
                escaped.append(
                    f'<span style="color:{html.escape(channel.color)}">●</span> '
                    + html.escape(value)
                )
            label.setText(separator.join(escaped) or "—")
            label.setToolTip("\n".join(values) or "—")
            plain = "\n".join(values) if narrow else " · ".join(values)
            item.setText(1, "")
            item.setData(1, QtCore.Qt.ItemDataRole.UserRole, plain or "—")
            text_width = max(80, self.sequence_steps.header().sectionSize(1) - 10)
            document = QtGui.QTextDocument()
            document.setDefaultFont(label.font())
            document.setDocumentMargin(0)
            document.setHtml(label.text())
            document.setTextWidth(text_width)
            minimum_height = max(
                label.fontMetrics().lineSpacing() + 8,
                math.ceil(document.size().height()) + 8,
            )
            label.setMinimumHeight(minimum_height)
            item.setSizeHint(1, QtCore.QSize(0, minimum_height))

    def _render_sequence_steps(
        self,
        points: Sequence[RunPressurePointProjection],
        *,
        current_step_id: str,
        waiting_step_id: str = "",
        active_state: str = "Running",
    ) -> None:
        render_key = (self._pressure_projection.channels, current_step_id, waiting_step_id, active_state, tuple(
            (str(point.raw.get("step_id")), str(point.raw.get("name")),
             str(point.raw.get("step_purpose")), str(point.raw.get("status")),
             self._completion_text(point.raw), bool(point.raw.get("requires_operator_confirmation", True)),
             tuple(point.targets_mbar)) for point in points
        ))
        if render_key == self._sequence_render_key:
            return
        self._sequence_render_key = render_key
        scroll_position = self.sequence_steps.verticalScrollBar().value()
        self.sequence_steps.clear()
        self._pressure_items.clear()
        current_item: QtWidgets.QTreeWidgetItem | None = None
        colours = {
            "done": QtGui.QColor("#5da271"),
            "operator_finalized": QtGui.QColor("#5da271"),
            "active": QtGui.QColor("#2f9ee5"),
            "pending": QtGui.QColor("#8b949e"),
            "excluded": QtGui.QColor("#8b949e"),
            "interrupted": QtGui.QColor("#d15b66"),
            "terminated": QtGui.QColor("#d15b66"),
        }
        if self.sequence_steps.property('operationPalette'):
            colours['done'] = colours['operator_finalized'] = QtGui.QColor('#7898ad')
        markers = {
            "done": "✓",
            "operator_finalized": "✓",
            "active": "▶",
            "pending": "○",
            "excluded": "–",
            "interrupted": "!",
            "terminated": "!",
        }
        for number, point in enumerate(points, 1):
            step = point.raw
            step_id = str(step.get("step_id") or "")
            status = str(step.get("status") or "pending").lower()
            if step_id and step_id == current_step_id and status not in {"done", "operator_finalized", "interrupted", "terminated"}:
                status = "active"
            phase = str(
                step.get("name")
                or step.get("step_purpose")
                or step.get("mode")
                or step_id
                or "phase"
            ).replace("_", " ")
            item = QtWidgets.QTreeWidgetItem(
                (
                    f"{number}. {phase}",
                    "",
                    self._completion_text(step) + ("\nManual checkpoint before start" if step.get("requires_operator_confirmation", True) else ""),
                    "Awaiting decision" if step_id == waiting_step_id else active_state if status == "active" else status.replace("_", " ").title(),
                )
            )
            brush = QtGui.QBrush(colours.get(status, colours["pending"]))
            item.setForeground(0, brush)
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, status)
            values = tuple(
                self._channel_value_text(channel, dict(point.targets_mbar).get(channel.channel_id))
                for channel in self._pressure_projection.channels
            )
            details = (
                f"Step ID: {step_id or '—'}\n"
                f"State: {status}\n"
                f"Pressure mapping: {'; '.join(channel.mapping_detail for channel in self._pressure_projection.channels) or '—'}\n"
                f"Completion: {self._completion_text(step)}"
            )
            for column in range(4):
                item.setToolTip(column, details)
            self.sequence_steps.addTopLevelItem(item)
            target_label = QtWidgets.QLabel()
            target_label.setObjectName("runPressureTargetGrid")
            target_label.setFont(self.sequence_steps.font())
            target_label.setTextFormat(QtCore.Qt.TextFormat.RichText)
            target_label.setWordWrap(True)
            target_label.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter
            )
            self.sequence_steps.setItemWidget(item, 1, target_label)
            self._pressure_items.append((item, target_label, values))
            if status == "active":
                current_item = item
        self._refresh_sequence_pressure_layout()
        self.sequence_columns.schedule()
        if current_item is not None and current_step_id != self._sequence_last_current:
            self.sequence_steps.scrollToItem(
                current_item,
                QtWidgets.QAbstractItemView.ScrollHint.PositionAtCenter,
            )
        else:
            self.sequence_steps.verticalScrollBar().setValue(scroll_position)
        self._sequence_last_current = current_step_id

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        self._states = {
            state.command_id: state
            for raw in snapshot.sequence("commands")
            if isinstance(raw, Mapping)
            for state in (RunCommandState.from_mapping(raw),)
            if state.command_id
        }
        plan = snapshot.section("plan")
        self.guidance_plan = dict(plan)
        template_queue = plan.get('template_queue_execution') or {}
        self.queue_status.setText(str(template_queue.get('message','')))
        self.queue_continue.setVisible(template_queue.get('state')=='waiting')
        self.queue_continue.setEnabled(template_queue.get('state')=='waiting')
        pause = plan.get('operator_pause') or {}
        self._pause_basis_reconfirmation = pause.get('phase') == 'continued' and not (plan.get('basis') or {}).get('confirmed')
        self._render_emergency_reason(plan)
        projection = build_run_pressure_projection(snapshot)
        self._pressure_projection = projection
        if not projection.execution_supported:
            self._block_pressure_forward_commands(
                projection.blocking_reason or "pressure execution is not admitted"
            )
        self._base_states = dict(self._states)
        self._apply_local_pending_projection()
        ending = plan.get('live_end')
        ending = ending if isinstance(ending, Mapping) else {}
        phase = str(ending.get('phase') or 'idle')
        self.end_live_session.setProperty('endPhase', phase)
        end_text = {
            'stop_tail': 'FINISHING STOP…',
            'zeroing': 'ZEROING…', 'observing': 'END OBSERVATION AND RELEASE',
            'releasing': 'RELEASING…', 'zero_failed': 'RETRY ZERO',
            'recording_failed': 'RETRY FINALIZATION', 'release_failed': 'RETRY RELEASE',
        }.get(phase, 'END LIVE SESSION')
        if self.end_live_session.property('compactDrawerAction'):
            end_text = {'END LIVE SESSION': 'END LIVE\nSESSION',
                        'END OBSERVATION AND RELEASE': 'END OBSERVATION\nAND RELEASE'}.get(end_text, end_text)
        self.end_live_session.setText(end_text)
        current = plan.get("current_step")
        current = current if isinstance(current, Mapping) else {}
        plan_id = str(plan.get("plan_id") or "No executable workflow")
        self.sequence_identity.setText(plan_id)
        template_path = str(plan.get("template_path") or "").strip()
        self.sequence_source.setText(
            Path(template_path).name
            if template_path
            else "No pressure sequence loaded"
        )
        self.sequence_source.setToolTip(template_path)
        template_warning = str(plan.get("template_load_warning") or "")
        if template_warning:
            self.sequence_source.setText(self.sequence_source.text() + "\nWARNING: " + template_warning)
        queued = plan.get("queued_steps")
        total = plan.get("total_steps")
        steps = [item for item in plan.get("steps", ()) if isinstance(item, Mapping)]
        index = next((i for i, item in enumerate(steps, 1) if item.get("step_id") == current.get("step_id")), None)
        done = sum(item.get("status") in {"done", "operator_finalized"} for item in steps)
        progress = (
            f"ENDED · completed {done}/{total}" if plan.get("execution_phase") == "ended"
            else f"STEP {index}/{total}" if index is not None
            else f"COMPLETED {done}/{total}" if total and done == total
            else f"Completed {done}/{total}" if plan.get("decision_waiting")
            else f"READY · {total} steps" if total else "No steps loaded"
        )
        self.sequence_context.setText(progress)
        basis = plan.get("basis")
        basis = basis if isinstance(basis, Mapping) else {}
        rendered_targets = [
            self._channel_value_text(
                channel,
                projection.basis_value(channel.channel_id),
            )
            for channel in projection.channels
        ]
        basis_values = "\n".join(rendered_targets) or "targets unavailable"
        basis_confirmed = bool(basis.get("confirmed"))
        basis_state = "CONFIRMED" if basis_confirmed else "NOT CONFIRMED" if plan.get("basis_confirmation_required") else "TEMPLATE BASIS - NO EXTRA CONFIRMATION"
        self.sequence_basis.setText(
            f"BASIS TARGETS · {len(projection.channels)} channel(s) · {basis_state}"
        )
        self.sequence_basis.setToolTip(basis_values + '\nDevice/channel mapping and run-basis confirmation are separate. A newly loaded template requires its own basis confirmation.')
        plan_key = "|".join(
            (
                str(plan.get("plan_id") or ""),
                str(plan.get("template_path") or ""),
            )
        )
        self._sync_basis_rows(projection, plan_key=plan_key)
        basis_required = bool(plan.get("basis_confirmation_required"))
        self.basis_rows.setVisible(basis_required)
        self.confirm_basis.setVisible(basis_required)
        priming_required = bool(plan.get("manual_priming_required"))
        priming_confirmed = bool(plan.get("manual_priming_confirmed"))
        automatic_liquid = bool(plan.get("automatic_liquid_path"))
        self.priming_status.setText(
            "Liquid path: automatic template completed" if automatic_liquid else
            "Liquid path: confirmed for this run" if priming_confirmed
            else "Liquid path: operator confirmation required" if priming_required
            else "Liquid path: no confirmation required by this template"
        )
        self.confirm_priming.setVisible(priming_required and not priming_confirmed and not automatic_liquid)
        blocker = QtCore.QSignalBlocker(self.auto_advance)
        self.auto_advance.setChecked(bool(plan.get("auto_advance_enabled")))
        del blocker
        self._apply_button_state(self.confirm_priming, self._states.get("plan.confirm_manual_priming"))
        self._apply_button_state(self.auto_advance, self._states.get("plan.set_auto_advance_enabled"))
        auto_ready = bool(
            self._states.get("plan.start_auto")
            and self._states["plan.start_auto"].available
        )
        preview = self._states.get("plan.cancel_preview")
        self.basis_gate.setText(
            f"AUTO BLOCKED · {projection.blocking_reason}"
            if not projection.execution_supported
            else "SEQUENCE COMPLETE · select END SEQUENCE to return to manual standby"
            if plan.get("active") and total and queued == 0
            else "SEQUENCE RUNNING"
            if plan.get("active")
            else "PREVIEW READY · confirm and start; pressure has not started"
            if preview and preview.available
            else "READY FOR SEQUENCE PREVIEW - pressure has not started"
            if auto_ready
            else "NOT READY · " + str(plan.get("startup_block_reason"))
            if plan.get("startup_block_reason")
            else "AUTO BLOCKED · confirm this live session's basis after loading the sequence"
            if basis_required and not basis_confirmed
            else "AUTO BLOCKED · load a pressure sequence"
        )
        if self.basis_gate.property("ready") != auto_ready:
            self.basis_gate.setProperty("ready", auto_ready)
            self.basis_gate.style().unpolish(self.basis_gate)
            self.basis_gate.style().polish(self.basis_gate)

        self._render_sequence_steps(
            projection.points,
            current_step_id=str(current.get("step_id") or ""),
            waiting_step_id=str((plan.get("next_step") or {}).get("step_id") or "") if plan.get("decision_waiting") else "",
            active_state=str(snapshot.section("workflow").get("state_name") or "Running").replace("STATE_", "").replace("_", " ").title(),
        )
        self._apply_button_state(
            self.load_sequence,
            self._states.get("plan.load_pressure_sequence"),
        )
        self._apply_button_state(
            self.confirm_basis,
            self._states.get("plan.confirm_startup_basis"),
        )
        self._apply_button_state(
            self.start_auto,
            self._states.get("plan.start_auto"),
        )
        self._apply_button_state(
            self.confirm_step, self._states.get("plan.confirm_current_step")
        )
        preview = self._states.get("plan.cancel_preview")
        preview_open = bool(preview and preview.available)
        if preview_open and not self._sequence_preview_open:
            self.steps_toggle.setChecked(True)
        self._sequence_preview_open = preview_open
        self.cancel_preview.setVisible(bool(preview and preview.available))
        self._apply_button_state(self.cancel_preview, preview)
        recovery = self._states.get("run.restore_preparation")
        self.restore_preparation.setVisible(bool(recovery and recovery.available))
        self._apply_button_state(self.restore_preparation, recovery)
        next_step = plan.get("next_step")
        next_step = next_step if isinstance(next_step, Mapping) else {}
        next_number = next((i for i, item in enumerate(steps, 1) if item.get("step_id") == next_step.get("step_id")), None)
        self.confirm_step.setText("CONFIRM BASIS / CONTINUE" if plan.get("basis_hold") else "CONFIRM AND START" if preview_open else f"CONTINUE TO STEP {next_number}" if next_number else "NEXT STEP")
        next_point = next((point for point in projection.points if point.raw.get("step_id") == next_step.get("step_id")), None)
        next_values = "; ".join(self._channel_value_text(channel, dict(next_point.targets_mbar).get(channel.channel_id)) for channel in projection.channels) if next_point else ""
        wait_elapsed = plan.get("decision_wait_elapsed_sec")
        wait_text = f" · waited {float(wait_elapsed):.1f} s" if isinstance(wait_elapsed, (int, float)) else ""
        self.sequence_next_label.setText(
            f"{progress} · Awaiting your decision{wait_text}\nPrevious pressure targets remain applied. Next: {next_values}"
            if plan.get("decision_waiting") else f"{progress}\nNext: {next_values}" if next_values else progress
        )
        self.sequence_next_label.setToolTip('Next target pressures. Channel mapping details are available in SEQUENCE DETAILS.')
        self.sequence_steps.setProperty('mappingDetails', '\n'.join(
            f'{channel.display_name}: {channel.mapping_detail}' for channel in projection.channels))
        if phase != 'idle':
            self.sequence_next_label.setText(str(ending.get('message') or phase))
        self._apply_button_state(
            self.terminate_sequence, self._states.get("plan.terminate_sequence")
        )
        self._apply_button_state(
            self.capture, self._states.get("run.start_manual_capture")
        )
        self.capture.setText("PREPARE NEXT POINT" if plan.get("manual_capture_rearm") else "START POINT")
        self.capture.setToolTip(
            "Prepare next capture" if plan.get("manual_capture_rearm")
            else self.capture.toolTip()
        )
        self.early.apply_state(self._states.get("run.request_early_completion"))
        self.observe.apply_state(self._states.get("run.request_timed_observation"))
        observation = self._states.get("run.request_timed_observation")
        self.observe.setVisible(bool(self.observe.property('liveCornerAction') or
                                     (observation and observation.available)))
        self.guard_caption.setText(
            "VIDEO ONLY: " + str(plan.get("timed_observation_sec", 360)) + " s; formal measurements unavailable. Open COVER, then confirm."
            if observation and observation.available else "EARLY: open COVER, then confirm. STOP lives in SAFETY."
            if self._states.get("run.request_early_completion") and self._states["run.request_early_completion"].available
            else "Current point controls follow the active end condition. STOP lives in SAFETY."
        )
        self.observe.setToolTip(self.guard_caption.text())
        self.early.setToolTip(self.early.toolTip() + "\nEARLY: open COVER, then confirm.")
        self.emergency.apply_state(self._states.get("run.emergency_stop"))

        finalize = plan.get("operator_finalize")
        finalize = finalize if isinstance(finalize, Mapping) else {}
        label = str(finalize.get("button_label") or "End current point")
        self.early.set_action_label(label)
        dynamic_action = "hysteresis" in str(finalize.get("mode_label") or "").lower()
        self.guard_caption.setVisible(dynamic_action)
        if dynamic_action:
            targets = dict(finalize.get("action_targets_mbar") or {})
            target_text = "; ".join(
                f"{channel.display_name}: {targets[channel.channel_id]:g} mbar"
                if channel.channel_id in targets else f"{channel.display_name}: —"
                for channel in projection.channels
            )
            self.early.set_action_label(label.replace('Confirm no droplets', 'NO DROP').replace('Start ascending','TURN UP').replace('Continue ascending','NEXT UP').replace('Finish loop','END LOOP'))
            self.guard_caption.setText(label.replace("\n", " · ") + ". Open COVER, then confirm and record the observation.\n"
                                       + (str(finalize.get('action_target_error')) if finalize.get('action_target_error') else 'Action targets: ' + target_text))
            self.early.setToolTip(self.guard_caption.text())
        tag_options = finalize.get("tag_options")
        tag_options = (
            tag_options
            if isinstance(tag_options, Sequence)
            and not isinstance(tag_options, (str, bytes))
            else ()
        )
        previous_tag = str(self.finalize_tag.currentData() or "")
        self.finalize_tag.clear()
        restored_tag_index = -1
        for option in tag_options:
            if not isinstance(option, Mapping):
                continue
            tag_code = str(option.get("tag_code") or "").strip()
            if not tag_code:
                continue
            label = str(option.get("display_name_zh") or tag_code)
            self.finalize_tag.addItem(f"{label}  [{tag_code}]", tag_code)
            if tag_code == previous_tag:
                restored_tag_index = self.finalize_tag.count() - 1
        self.finalize_tag.setCurrentIndex(restored_tag_index)
        retry_state = self._states.get("run.retry_completion_persistence")
        awaiting_tag = bool(finalize.get("awaiting_tag"))
        recovery = bool(finalize.get("recovery"))
        pending_finalize = bool(finalize.get("pending"))
        self.finalize_panel.setVisible(
            bool(awaiting_tag or recovery or pending_finalize)
        )
        self.finalize_heading.setText(
            "PERSISTENCE RECOVERY"
            if recovery
            else "RETAINED DATA · TAG REQUIRED"
            if awaiting_tag
            else "RETAINED DATA · FINALIZING"
        )
        self.finalize_tag.setVisible(awaiting_tag and not recovery)
        self.finalize_note.setVisible(awaiting_tag and not recovery)
        self.finalize_submit.setVisible(awaiting_tag and not recovery)
        self._apply_button_state(self.finalize_retry, retry_state)
        self.finalize_retry.setVisible(recovery)
        self._update_finalize_submit_state()

        generation = snapshot.path("vision", "generation_label", default={})
        generation = generation if isinstance(generation, Mapping) else {}
        duration_sec = generation.get("timed_observation_sec")
        try:
            duration_minutes = (
                float(duration_sec) / 60.0 if duration_sec is not None else 6.0
            )
        except (TypeError, ValueError):
            duration_minutes = 6.0
        duration_label = (
            str(round(duration_minutes))
            if abs(duration_minutes - round(duration_minutes)) < 1e-9
            else f"{duration_minutes:g}"
        )
        self.observe.set_action_label(f"VIDEO ONLY\n{duration_label} MIN")
        options = generation.get("options")
        options = (
            options
            if isinstance(options, Sequence) and not isinstance(options, (str, bytes))
            else ()
        )
        selected = str(generation.get("selected_state_id") or "")
        label_only = bool(generation.get("label_only_mode", False))
        choice_context = (
            str(snapshot.path("identity", "run_id", default="")),
            str(generation.get("point_id") or ""),
            selected,
        )
        # Keep the local draft until the selection is confirmed. Rebuilding the combo on
        # each frame otherwise closes its popup and silently resets the choice.
        choices = []
        for option in options:
            if not isinstance(option, Mapping):
                continue
            state_id = str(option.get("state_id") or "").strip()
            if not state_id:
                continue
            warning = bool(option.get("warning", False)) and not label_only
            # Translate built-in option labels at display time. Keep stored labels,
            # state IDs and operator-defined names unchanged.
            builtin_states = {
                "interdigitated_boundary_sphere", "dense_overlap_sphere",
                "dense_near_channel_width_sphere", "interdigitated_near_channel_width",
                "slightly_elongated_plug", "moderately_elongated_plug",
                "severely_elongated_plug", "positive_sample_sphere",
            }
            label = (
                state_id.replace("_", " ").capitalize()
                if state_id in builtin_states
                else str(option.get("short_alias") or option.get("display_name_zh") or state_id)
            )
            if warning:
                label += " !"
            mapping = option.get("mapping")
            mapping = mapping if isinstance(mapping, Mapping) else {}
            tooltip = (
                    f"{label}\n"
                    f"state_id={state_id}\n"
                    f"mapping={mapping.get('kind') or 'unselected'}\n"
                    f"completion={mapping.get('completion_policy') or '—'}"
            )
            choices.append((state_id, label, tooltip))
        existing_choices = [
            (self.generation_choice.itemData(i), self.generation_choice.itemText(i),
             self.generation_choice.itemData(i, QtCore.Qt.ItemDataRole.ToolTipRole))
            for i in range(self.generation_choice.count())
        ]
        context_changed = choice_context != self._generation_choice_context
        draft = selected if context_changed else self.generation_choice.currentData()
        if choices != existing_choices:
            blocker = QtCore.QSignalBlocker(self.generation_choice)
            self.generation_choice.clear()
            for state_id, label, tooltip in choices:
                self.generation_choice.addItem(label, state_id)
                self.generation_choice.setItemData(
                    self.generation_choice.count() - 1, tooltip,
                    QtCore.Qt.ItemDataRole.ToolTipRole,
                )
            del blocker
        if context_changed or choices != existing_choices:
            draft_index = self.generation_choice.findData(draft)
            self.generation_choice.setCurrentIndex(draft_index)
        self._generation_choice_context = choice_context
        select_state = self._states.get("run.select_generation_label")
        confirm_state = self._states.get("run.confirm_generation_label")
        cancel_state = self._states.get("run.cancel_generation_switch")
        generation_visible = bool(
            options or select_state or confirm_state or cancel_state
        )
        self.generation_row.setVisible(True)
        self.generation_choice.setEnabled(
            bool(select_state and select_state.available and options)
        )
        self._apply_button_state(self.generation_select, select_state)
        self._apply_button_state(self.generation_confirm, confirm_state)
        self._apply_button_state(self.generation_cancel, cancel_state)
        self.generation_confirm.setToolTip(
            self.generation_confirm.toolTip()
            + ("\nConfirm label" if label_only else "\nConfirm and apply generation switch")
        )
        self.generation_confirm.setText("CONFIRM")
        self.generation_cancel.setVisible(
            bool(
                not label_only
                and ((cancel_state and cancel_state.available) or generation.get("can_cancel_switch"))
            )
        )
        self.generation_legend.setVisible(generation_visible and generation.get("phase") == "timed_observation")
        self.generation_legend.setText(
            "Video-only observation · formal measurements unavailable. Labels do not resume measurement."
            if generation.get("phase") == "timed_observation"
            else "Operator label only · the active vision recipe is unchanged."
            if label_only
            else "State strategy · ! marks a state without an applicable recipe."
        )
        self.generation_choice.setToolTip(self.generation_legend.text())
        phase = str(generation.get("phase") or "unavailable")
        active_state = str(generation.get("active_state_id") or "—")
        active_recipe = str(
            generation.get("active_recipe_id")
            or generation.get("runtime_recipe_id")
            or "—"
        )
        remaining = generation.get("timed_remaining_sec")
        remaining_text = (
            ""
            if remaining is None
            else f" · remaining {float(remaining):.1f} s"
        )
        failure = str(generation.get("failure") or "")
        status_message = str(
            generation.get("selection_status_message") or ""
        )
        self.generation_status.setToolTip(
            f"{status_message}\n"
            f"{phase} · state {active_state} · recipe {active_recipe}"
            f"{remaining_text}"
            + (f"\nERROR · {failure}" if failure else "")
        )
        self.generation_status.setText(
            (f"ERROR · {failure}" if failure else status_message) + remaining_text
        )
        self.generation_status.setVisible(
            generation_visible and bool(
                failure or remaining is not None or phase == "awaiting_selection"
                or (status_message and phase not in {"idle", "unavailable"})
            )
        )
        attention = phase == "awaiting_selection"
        style_changed = self.generation_status.property("attention") != attention or self.generation_status.property("failed") != bool(failure)
        self.generation_status.setProperty("attention", attention)
        self.generation_status.setProperty("failed", bool(failure))
        if style_changed:
            self.generation_status.style().unpolish(self.generation_status)
            self.generation_status.style().polish(self.generation_status)

    def generation_attention_required(self) -> bool:
        return bool(self.generation_status.property("attention"))

    def set_feedback(self, message: str, *, failed: bool = False) -> None:
        self.feedback.setText(message)
        self.feedback.setProperty("failed", failed)
        self.feedback.style().unpolish(self.feedback)
        self.feedback.style().polish(self.feedback)

    def command_state(self, command_id: str) -> RunCommandState | None:
        return self._states.get(command_id)


class RunControlPage(RunPage):
    commandRequested = QtCore.Signal(str, object)
    DRAWER_WIDTH = 600
    POINT_DRAWER_WIDTH = 560
    SAFETY_DRAWER_WIDTH = 220
    DRAWER_MS = 120

    def _sync_priming_shortcut(self):
        source = self.console.confirm_priming
        self.priming_shortcut.setVisible(not source.isHidden() and not getattr(self, 'automatic_liquid_selected', False))
        self.priming_shortcut.setEnabled(source.isEnabled())
        self.priming_shortcut.setToolTip(source.toolTip())

    def __init__(self, settings: QtCore.QSettings | None = None) -> None:
        super().__init__()
        self.instrument_rail.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents,
            False,
        )
        self.console_toggle = QtWidgets.QPushButton("LIVE CONTROL  >")
        self.console_toggle.setObjectName("runControlToggle")
        self.console_toggle.setCheckable(True)
        self.console_toggle.setChecked(False)
        self.console_toggle.setToolTip("Open the compact live-control drawer")
        self.console = RunCommandConsole(settings=settings)
        self.sequence_action_bar = QtWidgets.QFrame()
        self.sequence_action_bar.setObjectName("liveSequenceActions")
        action_layout = QtWidgets.QHBoxLayout(self.sequence_action_bar)
        action_layout.setContentsMargins(8, 5, 8, 5)
        action_layout.addWidget(self.console.sequence_next_label, 1)
        action_layout.addWidget(self.console.confirm_step)
        self.preparation_bar = QtWidgets.QWidget()
        self.preparation_controls = QtWidgets.QHBoxLayout(self.preparation_bar)
        self.preparation_controls.setContentsMargins(0, 0, 0, 0)
        self.preparation_controls.setSpacing(6)
        self.priming_shortcut = QtWidgets.QPushButton('CONFIRM LIQUID PATH READY')
        self.priming_shortcut.setObjectName('confirmManualPrimingMain')
        self.priming_shortcut.clicked.connect(self.console.confirm_priming.click)
        self.preparation_controls.addWidget(self.priming_shortcut)
        self.footer = QtWidgets.QWidget()
        self.footer_controls = QtWidgets.QHBoxLayout(self.footer)
        self.footer_controls.setContentsMargins(0, 0, 0, 0)
        self.footer_controls.setSpacing(10)
        self.footer_controls.addWidget(self.console.end_live_session)
        self._priming_sync = QtCore.QTimer(self)
        self._priming_sync.setInterval(200)
        self._priming_sync.timeout.connect(self._sync_priming_shortcut)
        self._priming_sync.start()
        video_layout = self.video_column.layout()
        if video_layout is not None:
            video_layout.addWidget(self.sequence_action_bar)
            video_layout.addWidget(self.preparation_bar)
            video_layout.addWidget(self.footer)
        self.console_drawer = QtWidgets.QFrame(self)
        self.console_drawer.setObjectName("runCommandDrawer")
        self.console_drawer.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_StyledBackground,
            True,
        )
        drawer_layout = QtWidgets.QVBoxLayout(self.console_drawer)
        drawer_layout.setContentsMargins(18, 16, 14, 16)
        self.console_close = self._make_drawer_close(
            self.console_drawer, self.console_toggle, "closeRunPreparationDrawer", "Close run preparation", "‹"
        )
        self.console_scroll = QtWidgets.QScrollArea()
        self.console_scroll.setObjectName("runCommandScroll")
        self.console_scroll.setWidgetResizable(True)
        self.console_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.console_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.console_scroll.setWidget(self.console)
        drawer_layout.addWidget(self.console_scroll)
        drawer_layout.addWidget(self.console.feedback)
        self._drawer_progress = 0.0
        self._drawer_animation = QtCore.QVariantAnimation(self)
        self._drawer_animation.setDuration(self.DRAWER_MS)
        self._drawer_animation.setEasingCurve(
            QtCore.QEasingCurve.Type.OutCubic
        )
        self._drawer_animation.valueChanged.connect(self._drawer_tick)
        self._drawer_animation.finished.connect(self._drawer_finished)
        self.console_drawer.hide()
        insertion_index = max(0, self.rail_layout.count() - 1)
        self.rail_layout.insertWidget(insertion_index, self.console_toggle)
        self.point_toggle = QtWidgets.QPushButton("CURRENT DATA POINT  >")
        self.point_toggle.setObjectName("currentPointToggle")
        self.point_toggle.setCheckable(True)
        self.rail_layout.insertWidget(insertion_index + 1, self.point_toggle)
        self.point_drawer = QtWidgets.QFrame(self)
        self.point_drawer.setObjectName("runCommandDrawer")
        self.point_drawer.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        point_layout = QtWidgets.QVBoxLayout(self.point_drawer)
        point_layout.setContentsMargins(8, 6, 36, 6)
        point_layout.setSpacing(3)
        self.point_close = self._make_drawer_close(
            self.point_drawer, self.point_toggle, "closeCurrentDataPointDrawer", "Close current data point", "‹"
        )
        self.point_scroll = QtWidgets.QScrollArea()
        self.point_scroll.setWidgetResizable(True)
        self.point_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.point_scroll.setMinimumSize(0, 0)
        self.point_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.point_scroll.setWidget(self.console.point_panel)
        point_layout.addWidget(self.point_scroll)
        self.point_feedback = QtWidgets.QLabel()
        self.point_feedback.setWordWrap(True)
        self.point_feedback.hide()
        point_layout.addWidget(self.point_feedback)
        self.point_drawer.hide()
        self.point_toggle.toggled.connect(self._set_point_open)
        self.safety_toggle = QtWidgets.QPushButton("SAFETY STOP  >")
        self.safety_toggle.setObjectName("runSafetyToggle")
        self.safety_toggle.setCheckable(True)
        self.safety_toggle.setChecked(False)
        self.safety_toggle.setToolTip("Open safety stop; application stays open")
        self.rail_layout.insertWidget(insertion_index + 2, self.safety_toggle)
        self.roi_diagnostics = QtWidgets.QLabel("ROI · awaiting calibrated detection")
        self.roi_diagnostics.setObjectName("liveRoiDiagnostics")
        self.roi_diagnostics.setWordWrap(True)
        self.rail_layout.insertWidget(insertion_index + 3, self.roi_diagnostics)
        self.safety_drawer = QtWidgets.QFrame(self)
        self.safety_drawer.setObjectName("runSafetyDrawer")
        self.safety_drawer.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_StyledBackground, True
        )
        safety_layout = QtWidgets.QVBoxLayout(self.safety_drawer)
        safety_layout.setContentsMargins(14, 14, 14, 14)
        self.safety_close = self._make_drawer_close(
            self.safety_drawer, self.safety_toggle, "closeSafetyDrawer", "Close safety stop", "›"
        )
        safety_layout.setSpacing(10)
        safety_heading = QtWidgets.QLabel("SAFETY STOP")
        safety_heading.setObjectName("runHudEyebrow")
        safety_layout.addWidget(safety_heading)
        safety_layout.addWidget(self.console.emergency, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        safety_layout.addWidget(self.console.emergency_reason_button)
        safety_note = QtWidgets.QLabel("Stop pressure safely and retain the interrupted-run record.\nThe application stays open.")
        safety_note.setWordWrap(True)
        safety_layout.addWidget(safety_note)
        self._safety_progress = 0.0
        self._safety_animation = QtCore.QVariantAnimation(self)
        self._safety_animation.setDuration(self.DRAWER_MS)
        self._safety_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._safety_animation.valueChanged.connect(self._safety_tick)
        self._safety_animation.finished.connect(self._safety_finished)
        self.safety_drawer.hide()
        self.safety_toggle.toggled.connect(self._set_safety_open)
        self.console.commandRequested.connect(self.commandRequested)
        self.observation_strip.calibrationRequested.connect(
            lambda: self.commandRequested.emit(
                "run.open_calibration_workspace", {"guard_state": "none", 'kwargs': {'options': self._calibration_ui_options()}}
            )
        )
        self.observation_strip.calibrationConfirmed.connect(
            lambda: self.commandRequested.emit("run.confirm_calibration", {"guard_state": "none"})
        )
        self.observation_strip.calibrationCancelled.connect(
            lambda: self.commandRequested.emit("run.cancel_calibration", {"guard_state": "none"})
        )
        self.console_toggle.toggled.connect(self._set_drawer_open)
        self.console_toggle.setChecked(True)
        self.ep_notice.dismissed.connect(
            lambda: self.commandRequested.emit(
                "run.dismiss_ep_runtime_notice", {"guard_state": "none"}
            )
        )

    def _calibration_ui_options(self):
        dock = getattr(self, 'operation_dock', None)
        if dock is None:
            return {}
        editor = dock.calibration_editor
        return dict(measurement_mode='pixel' if editor.mode.currentIndex() else 'physical',
                    real_width_um=editor.width.value())

    @staticmethod
    def _make_drawer_close(drawer, toggle, name: str, description: str, arrow: str):
        button = QtWidgets.QToolButton(drawer)
        button.setObjectName(name)
        button.setProperty("drawerDismiss", True)
        # A style-drawn arrow is centred geometrically, independent of font glyph metrics.
        button.setArrowType(QtCore.Qt.ArrowType.LeftArrow if arrow == "‹" else QtCore.Qt.ArrowType.RightArrow)
        button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setToolTip(description)
        button.setAccessibleName(description)
        button.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        button.clicked.connect(lambda: toggle.setChecked(False))
        return button

    def _position_drawer_close(self, drawer, button) -> None:
        scale = max(1.0, float(getattr(self.window(), "font_scale", 1.0)))
        width, height = round(24 * scale), round(28 * scale)
        # Share the heading row instead of reserving an empty column beside all content.
        button.setGeometry(max(0, drawer.width() - width - 4), 8, width, height)
        button.setIconSize(QtCore.QSize(round(10 * scale), round(10 * scale)))
        button.raise_()

    @QtCore.Slot(bool)
    def _set_drawer_open(self, opened: bool) -> None:
        dock = getattr(self, 'operation_dock', None)
        if dock is not None:
            if opened and dock.left_active != 'setup':
                dock.open_left('setup')
            elif not opened and dock.left_active == 'setup':
                dock.close_left()
            return
        if opened:
            self.point_toggle.setChecked(False)
            self.safety_toggle.setChecked(False)
        self.console_toggle.setText(
            "RUN PREPARATION  <" if opened else "RUN PREPARATION  >"
        )
        self.console_toggle.setToolTip(
            "Close the compact live-control drawer"
            if opened
            else "Open the compact live-control drawer"
        )
        self._drawer_animation.stop()
        self._drawer_animation.setStartValue(self._drawer_progress)
        self._drawer_animation.setEndValue(1.0 if opened else 0.0)
        if opened:
            self.console_drawer.show()
            self.console_drawer.raise_()
        self._drawer_animation.start()

    @QtCore.Slot(object)
    def _drawer_tick(self, value: object) -> None:
        if not isinstance(value, (int, float)):
            return
        self._drawer_progress = float(value)
        self._position_console_drawer()

    @QtCore.Slot()
    def _drawer_finished(self) -> None:
        if self._drawer_progress <= 0.0 and not self.console_toggle.isChecked():
            self.console_drawer.hide()

    def _position_console_drawer(self) -> None:
        if hasattr(self, 'operation_dock'):
            return
        if not hasattr(self, "console_drawer"):
            return
        video_origin = self.video_stage.mapTo(self, QtCore.QPoint(0, 0))
        video_left = video_origin.x()
        maximum_width = max(0, self.width() - video_left - 18)
        scale = max(1.0, float(getattr(self.window(), "font_scale", 1.0)))
        target_width = round(self.DRAWER_WIDTH * scale)
        width = round(min(target_width, maximum_width) * self._drawer_progress)
        self.console_drawer.setGeometry(
            video_left,
            video_origin.y(),
            width,
            self.video_stage.geometry().height(),
        )
        if width > 0:
            self.console_drawer.raise_()
        self._position_drawer_close(self.console_drawer, self.console_close)

    @QtCore.Slot(bool)
    def _set_safety_open(self, opened: bool) -> None:
        dock = getattr(self, 'operation_dock', None)
        if dock is not None:
            if opened and dock.left_active != 'safety':
                dock.open_left('safety')
            elif not opened and dock.left_active == 'safety':
                dock.close_left()
            return
        if opened:
            self.point_toggle.setChecked(False)
            self.console_toggle.setChecked(False)
        self.safety_toggle.setText("SAFETY STOP  <" if opened else "SAFETY STOP  >")
        self.safety_toggle.setToolTip(
            "Close safety stop"
            if opened
            else "Open safety stop"
        )
        self._safety_animation.stop()
        self._safety_animation.setStartValue(self._safety_progress)
        self._safety_animation.setEndValue(1.0 if opened else 0.0)
        if opened:
            self.safety_drawer.show()
            self.safety_drawer.raise_()
        self._safety_animation.start()

    @QtCore.Slot(object)
    def _safety_tick(self, value: object) -> None:
        if not isinstance(value, (int, float)):
            return
        self._safety_progress = float(value)
        self._position_safety_drawer()

    @QtCore.Slot()
    def _safety_finished(self) -> None:
        if self._safety_progress <= 0.0 and not self.safety_toggle.isChecked():
            self.safety_drawer.hide()

    def _position_safety_drawer(self) -> None:
        if hasattr(self, 'operation_dock'):
            return
        if not hasattr(self, "safety_drawer"):
            return
        video_origin = self.video_stage.mapTo(self, QtCore.QPoint(0, 0))
        video_right = video_origin.x() + self.video_stage.width()
        scale = max(1.0, float(getattr(self.window(), "font_scale", 1.0)))
        margin = round(12 * scale)
        target_width = min(round(self.SAFETY_DRAWER_WIDTH * scale),
                           max(0, self.video_stage.width() - 2 * margin))
        target_height = min(self.safety_drawer.sizeHint().height(),
                            max(0, self.video_stage.height() - 2 * margin))
        width = round(target_width * self._safety_progress)
        self.safety_drawer.setGeometry(
            video_right - margin - width,
            video_origin.y() + self.video_stage.height() - margin - target_height,
            width,
            target_height,
        )
        if width > 0:
            self.safety_drawer.raise_()
        self._position_drawer_close(self.safety_drawer, self.safety_close)
        self._position_ep_notice()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_console_drawer()
        self._position_safety_drawer()
        self._position_point_drawer()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.FontChange:
            self._position_console_drawer()
            self._position_safety_drawer()
            self._position_point_drawer()

    def _position_point_drawer(self) -> None:
        if hasattr(self, 'operation_dock'):
            return
        if not hasattr(self, "point_drawer"):
            return
        origin = self.video_stage.mapTo(self, QtCore.QPoint(0, 0))
        scale = max(1.0, float(getattr(self.window(), "font_scale", 1.0)))
        width = min(round(self.POINT_DRAWER_WIDTH * scale), max(0, self.width() - origin.x() - 18))
        drawer_layout = self.point_drawer.layout()
        content_layout = self.console.point_panel.layout()
        if drawer_layout is None or content_layout is None:
            return
        margins = drawer_layout.contentsMargins()
        content_width = max(1, width - margins.left() - margins.right()
                            - self.point_scroll.verticalScrollBar().sizeHint().width())
        content_height = (content_layout.totalHeightForWidth(content_width)
                          if content_layout.hasHeightForWidth() else content_layout.sizeHint().height())
        feedback_height = (self.point_feedback.heightForWidth(content_width)
                           if not self.point_feedback.isHidden() else 0)
        height = min(self.video_stage.height(), max(0, content_height) + max(0, feedback_height)
                     + margins.top() + margins.bottom() + drawer_layout.spacing() + 8)
        self.point_drawer.setGeometry(origin.x(), origin.y() + self.video_stage.height() - height, width, height)
        self._position_drawer_close(self.point_drawer, self.point_close)

    def _set_point_open(self, opened: bool) -> None:
        dock = getattr(self, 'operation_dock', None)
        if dock is not None:
            if opened and dock.left_active != 'observe':
                dock.open_left('observe')
            elif not opened and dock.left_active == 'observe':
                dock.close_left()
            return
        if opened:
            self.console_toggle.setChecked(False)
            self.safety_toggle.setChecked(False)
        self.point_toggle.setText("CURRENT DATA POINT  <" if opened else "CURRENT DATA POINT  >")
        self._position_point_drawer()
        self.point_drawer.setVisible(opened)
        if opened:
            self.point_drawer.raise_()

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        super().apply_snapshot(snapshot)
        dock = getattr(self, 'operation_dock', None)
        if dock is not None:
            dock.calibration_editor.apply_runtime_context(
                snapshot.path('vision', 'calibration', default={}))
        self.console.apply_snapshot(snapshot)
        if self.safety_drawer.isVisible():
            self._position_safety_drawer()
        self.point_feedback.setText(self.console.feedback.text())
        self.point_feedback.setVisible(bool(self.point_feedback.text()) and self.point_feedback.text() != "Command path idle")
        if self.point_drawer.isVisible():
            self._position_point_drawer()
        attention = self.console.generation_attention_required()
        if self.point_toggle.property("attention") != attention:
            self.point_toggle.setProperty("attention", attention)
            self.point_toggle.style().unpolish(self.point_toggle)
            self.point_toggle.style().polish(self.point_toggle)

    def set_local_pending_commands(self, pending: Mapping[str, int]) -> None:
        self.console.set_local_pending_commands(pending)
        self.observation_strip.set_pending_command_id(
            pending.get("run.open_calibration_workspace")
            or pending.get("run.confirm_calibration")
            or pending.get("run.cancel_calibration")
        )


class DesktopRunControlShell(DesktopPlanShell):
    """S5 candidate: Qt Run commands through a supplied shared command sink."""

    def __init__(
        self,
        session: PrepareConfigurationSession,
        *,
        command_router: DesktopCommandRouter,
        plan_document: PressurePlanDocument | None = None,
        plan_document_path: str | Path | None = None,
        settings: QtCore.QSettings | None = None,
        studio_settings: QtCore.QSettings | None = None,
        offline_page_factory: Callable[[], QtWidgets.QWidget] | None = None,
        diagnostics_page_factory: Callable[[], QtWidgets.QWidget] | None = None,
        defer_pages: bool = False,
    ) -> None:
        self.command_router = command_router
        # Hidden construction is one theme transaction; apply after all pages exist.
        self._building_pages = True
        super().__init__(
            session,
            plan_document=plan_document,
            plan_document_path=plan_document_path,
            settings=settings,
            studio_settings=studio_settings,
            defer_pages=defer_pages,
        )
        if not defer_pages:
            self._build_run_page(offline_page_factory, diagnostics_page_factory)

    def _build_run_page(self, offline_page_factory, diagnostics_page_factory):
        for _stage in self._build_run_page_steps(offline_page_factory, diagnostics_page_factory):
            pass

    def _build_run_page_steps(self, offline_page_factory, diagnostics_page_factory):
        """Same construction order, with GUI event-loop boundaries for startup."""
        yield "Preparing Live page"
        self.setObjectName("desktopRunControlShell")
        self.run_page = RunControlPage(settings=self.settings)
        self.run_page.commandRequested.connect(self._dispatch_command)
        self.page_by_stage["run"] = self.run_page
        self.replace_route_host("run", self.run_page)
        if offline_page_factory is not None:
            yield "Preparing Offline page"
            self._install_offline_page(offline_page_factory())
        if diagnostics_page_factory is not None:
            yield "Preparing diagnostic tools"
            self._install_diagnostics_maintenance_page(
                diagnostics_page_factory()
            )
        self.global_stop.setText("CONTROLLED EXIT")
        self.global_stop.setObjectName("controlledExitCommand")
        self.global_stop.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.global_stop.hide()
        self.setWindowTitle("Dataset Builder — Seven-route technical preview")
        yield "Applying interface theme"
        self._building_pages = False
        self._apply_theme()

    def _navigate_to_row(self, row: int) -> None:
        if not 0 <= row < self.pages.count():
            return
        self._set_page_index(row)
        self._refresh_occupancy_visibility()
        stage = self.route_id_at(row)
        messages = {
            "prepare": "Configure devices and prepare a run",
            "plan": "Plan authoring · Pressure Workflow Studio",
            "run": "Live acquisition and recording",
            "cleaning": "Cleaning · End Live, then confirm the cleaning setup",
            "offline": "Offline analysis · End Live before processing saved videos",
            "review": "Review saved results and run records",
            "settings": "Application settings",
            "diagnostics_maintenance": (
                "Tools · Select a tool to view setup and device requirements"
            ),
        }
        self.statusBar().showMessage(
            messages.get(stage, f"Viewing {STAGE_LABELS[stage]}"),
            2200,
        )

    def _install_offline_page(self, page: QtWidgets.QWidget) -> None:
        if not isinstance(page, QtWidgets.QWidget):
            raise TypeError("offline_page_factory must return a QWidget")
        _require_page_port(page, "set_live_busy_getter")
        _require_page_port(page, "set_lease_coordinator")
        _require_page_port(page, "apply_prepare_geometry")
        _require_page_port(page, "release_occupancy")
        route_host = self._replace_route_with_fixed_host(
            "offline",
            page,
            object_name="offlineRouteHost",
            scroll_owner="offline_local_regions",
        )
        self.offline_page_host = route_host
        self.offline_page = page
        self.page_by_stage["offline"] = page

    def _install_diagnostics_maintenance_page(
        self,
        page: QtWidgets.QWidget,
    ) -> None:
        """Install Diagnostics in a genuinely non-scrolling route host."""

        if not isinstance(page, QtWidgets.QWidget):
            raise TypeError("diagnostics_page_factory must return a QWidget")
        _require_page_port(page, "apply_runtime_health_status")
        _require_page_port(page, "apply_command_outcomes")
        route_host = self._replace_route_with_fixed_host(
            "diagnostics_maintenance",
            page,
            object_name="diagnosticsRouteHost",
            scroll_owner="selected_tool_local",
        )
        self.diagnostics_maintenance_host = route_host
        self.diagnostics_maintenance_page = page
        self.page_by_stage["diagnostics_maintenance"] = page

    def _replace_route_with_fixed_host(
        self,
        route_id: str,
        page: QtWidgets.QWidget,
        *,
        object_name: str,
        scroll_owner: str,
    ) -> QtWidgets.QFrame:
        previous_host = self.route_host(route_id)
        if isinstance(previous_host, QtWidgets.QScrollArea):
            previous_page = previous_host.takeWidget()
            if previous_page is not None:
                previous_page.deleteLater()
        route_host = QtWidgets.QFrame()
        route_host.setObjectName(object_name)
        route_host.setProperty("routeScrollOwner", scroll_owner)
        route_host.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        route_host.setMinimumSize(0, 0)
        route_layout = QtWidgets.QVBoxLayout(route_host)
        route_layout.setContentsMargins(0, 0, 0, 0)
        route_layout.setSpacing(0)
        page.setMinimumSize(0, 0)
        page.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Ignored,
        )
        route_layout.addWidget(page)
        self.replace_route_host(route_id, route_host)
        return route_host

    def install_runtime_cleaning_page(self, page: QtWidgets.QWidget) -> None:
        self._replace_route_with_fixed_host("cleaning", page, object_name="cleaningRouteHost", scroll_owner="none")
        self.cleaning_page = page
        self.page_by_stage["cleaning"] = page

    def install_runtime_offline_page(self, page: QtWidgets.QWidget) -> None:
        self._install_offline_page(page)

    def install_runtime_diagnostics_page(self, page: QtWidgets.QWidget) -> None:
        self._install_diagnostics_maintenance_page(page)
        signal = getattr(page, 'cleaningRequested', None)
        if signal is not None:
            signal.connect(lambda: self.select_route('cleaning'))

    def _theme_stylesheet_extra(self) -> str:
        theme = self._theme
        return f"""
            QFrame#runCommandConsole {{ background: transparent; border: none; }}
            QFrame#runCommandDrawer, QFrame#runSafetyDrawer {{
                background: {theme.panel}; border: 1px solid {theme.border_strong};
            }}
            QPushButton#runControlToggle, QPushButton#currentPointToggle, QPushButton#runSafetyToggle {{
                background: transparent; color: {theme.text_primary};
                border: 1px solid {theme.border}; padding: 6px 8px;
                font-size: {round(12 * self.font_scale)}px; font-weight: 700; text-align: left;
            }}
            QPushButton#runControlToggle:hover,
            QPushButton#runControlToggle:checked,
            QPushButton#currentPointToggle:hover, QPushButton#currentPointToggle:checked,
            QPushButton#runSafetyToggle:hover, QPushButton#runSafetyToggle:checked {{
                border-color: {theme.focus}; color: {theme.focus};
            }}
            QPushButton#runControlToggle[attention="true"] {{
                color: {theme.warning}; border-color: {theme.warning};
            }}
            QLabel#runCommandPrimary {{ color: {theme.text_primary}; font-weight: 700; }}
            QLabel#runCommandSecondary {{ color: {theme.text_secondary}; font-size: {round(11 * self.font_scale)}px; }}
            QLabel#runBasisChannelName {{
                color: {theme.text_primary}; font-size: {round(10 * self.font_scale)}px; font-weight: 700;
            }}
            QLabel#runBasisChannelMapping {{
                color: {theme.text_secondary}; font-size: {round(9 * self.font_scale)}px;
            }}
            QLabel#runPressureTargetGrid {{
                color: {theme.text_primary}; background: transparent;
                padding: 2px 3px; font-size: {round(10 * self.font_scale)}px;
            }}
            QLabel#runBasisGate {{
                color: {theme.warning}; font-size: {round(10 * self.font_scale)}px; font-weight: 750;
                border-left: 3px solid {theme.warning}; padding: 4px 6px;
            }}
            QLabel#runBasisGate[ready="true"] {{
                color: {theme.success}; border-left-color: {theme.success};
            }}
            QTreeWidget#runSequenceSteps {{
                background: {theme.editor}; color: {theme.text_primary};
                border: 1px solid {theme.border}; gridline-color: {theme.border};
                outline: none; font-size: {round(10 * self.font_scale)}px;
            }}
            QTreeWidget#runSequenceSteps QHeaderView::section {{
                background: {theme.panel}; color: {theme.text_secondary};
                border: none; border-bottom: 1px solid {theme.border};
                padding: 3px 5px; font-size: {round(9 * self.font_scale)}px; font-weight: 700;
            }}
            QScrollArea#runCommandScroll {{
                background: transparent; border: none;
            }}
            QFrame#runSequenceConfirmationPanel {{
                background: {theme.elevated}; border: 1px solid {theme.border};
            }}
            QPushButton#runDisclosureToggle {{
                background: transparent; color: {theme.text_primary};
                border: none; border-left: 3px solid {theme.focus};
                padding: 5px 7px; font-size: {round(10 * self.font_scale)}px; font-weight: 700;
                text-align: left;
            }}
            QPushButton#runDisclosureToggle:hover {{
                background: {theme.elevated}; color: {theme.focus};
            }}
            QPushButton#runDisclosureToggle:focus {{
                border: 1px solid {theme.focus}; border-left-width: 3px;
            }}
            QLabel#runGenerationStatus {{
                color: {theme.text_secondary}; font-size: {round(10 * self.font_scale)}px;
            }}
            QLabel#runGenerationStatus[attention="true"] {{
                color: {theme.warning}; font-weight: 700;
            }}
            QLabel#runGenerationStatus[failed="true"] {{
                color: {theme.danger}; font-weight: 700;
            }}
            QLabel#runCommandFeedback {{
                background: {theme.elevated}; color: {theme.text_secondary};
                border: 1px solid {theme.border}; padding: 6px 8px;
                font-size: {round(10 * self.font_scale)}px;
            }}
            QLabel#runCommandFeedback[failed="true"] {{ color: {theme.danger}; font-weight: 700; }}
            QFrame#liveObservationStrip {{
                background: {theme.panel}; border: 1px solid {theme.border};
            }}
            QLabel#liveObservationPrimary,
            QLabel#liveObservationClock {{
                color: {theme.text_secondary}; background: transparent;
                border: none; font-size: {round(10 * self.font_scale)}px;
            }}
            QLabel#liveObservationClock[ready="true"] {{
                color: {theme.success}; font-weight: 700;
            }}
            QPushButton#liveCalibrationCommand {{
                background: {theme.control}; color: {theme.text_primary};
                border: 1px solid {theme.border}; padding: 4px 8px;
                font-size: {round(10 * self.font_scale)}px; font-weight: 700;
            }}
            QPushButton#liveCalibrationCommand:hover {{ border-color: {theme.focus}; }}
            QPushButton#liveCalibrationCommand:disabled {{ color: {theme.text_disabled}; }}
            QPushButton#runCompactCommand {{
                background: transparent; color: {theme.text_primary};
                border: 1px solid {theme.border}; padding: 4px 5px;
                font-size: {round(10 * self.font_scale)}px; font-weight: 650;
            }}
            QPushButton#runCompactCommand:hover {{ border-color: {theme.focus}; }}
            QPushButton#runCompactCommand:disabled {{ color: {theme.text_disabled}; }}
            QPushButton#endLiveCommand {{
                background: transparent; color: {theme.danger};
                border: 1px solid {theme.danger}; padding: 4px 5px;
                font-size: {round(10 * self.font_scale)}px; font-weight: 700;
            }}
            QPushButton#endLiveCommand:hover {{ background: {theme.elevated}; }}
            QPushButton#endLiveCommand:disabled {{ color: {theme.text_disabled}; border-color: {theme.border}; }}
            QPushButton#runGuardedCommand {{
                background: transparent; border: none; padding: 0px;
            }}
            QPushButton#runGuardedCommand[semantic="early"] {{ color: {theme.warning}; }}
            QPushButton#runGuardedCommand[semantic="observe"] {{ color: {theme.info}; }}
            QPushButton#runGuardedCommand[semantic="emergency"] {{ color: {theme.danger}; }}
            QPushButton#runGuardedCommand[armed="true"] {{ background: {theme.elevated}; }}
            QPushButton#runGuardedCommand:disabled {{ color: {theme.text_disabled}; }}
            QPushButton#controlledExitCommand {{
                background: transparent; color: {theme.danger};
                border: 1px solid {theme.danger}; padding: 6px 10px;
                font-weight: 700;
            }}
            """

    def _apply_theme(self) -> None:
        super()._apply_theme()
        theme = self._theme
        dock = getattr(self.run_page, 'operation_dock', None)
        if dock is not None:
            dock.set_theme(theme)
        if hasattr(self, "run_page") and isinstance(self.run_page, RunControlPage):
            scale = max(1.0, float(getattr(self, "font_scale", 1.0)))
            self.run_page.instrument_rail.setFixedWidth(round(292 * min(scale, 1.15)))
            self.run_page.instrument_scroll.setFixedWidth(
                self.run_page.instrument_rail.width()
                + self.run_page.instrument_scroll.verticalScrollBar().sizeHint().width()
            )
            feedback = self.run_page.console.feedback
            feedback_metrics = feedback.fontMetrics()
            feedback.setMinimumHeight(feedback_metrics.lineSpacing() * 2 + 14)
            for button in (
                self.run_page.console.early,
                self.run_page.console.observe,
                self.run_page.console.emergency,
            ):
                side = 112 if button is self.run_page.console.emergency else 72
                if dock is not None:
                    side = 96 if button is self.run_page.console.early else 104
                button.setFixedSize(round(side * scale), round(side * scale))
                button.set_theme(theme)
        if hasattr(self, "global_stop"):
            controlled_exit_metrics = self.global_stop.fontMetrics()
            self.global_stop.setMinimumWidth(
                controlled_exit_metrics.horizontalAdvance(
                    self.global_stop.text()
                )
                + 28
            )
            self.global_stop.setMinimumHeight(
                controlled_exit_metrics.height() + 16
            )

    @QtCore.Slot(str, object)
    def _dispatch_command(self, command_id: str, payload: object) -> None:
        details = dict(payload) if isinstance(payload, Mapping) else {}
        self.run_page.console.feedback.setToolTip(command_id)
        state = self.run_page.console.command_state(command_id)
        if command_id in {"application.request_controlled_exit", "run.end_live_session"}:
            state = self._effective_command_state(command_id)
        if state is None or not state.available:
            reason = state.reason if state is not None else "command_not_advertised"
            self.run_page.console.set_feedback(
                f"Cannot start this action: {reason}", failed=True
            )
            return
        args = details.get("args", ())
        receipt = self.command_router.submit(
            command_id,
            guard_state=str(details.get("guard_state") or state.guard_state),
            args=args if isinstance(args, Sequence) else (),
            kwargs=({'override_out_of_tolerance': True}
                    if command_id == 'plan.confirm_startup_basis'
                    and getattr(self.run_page.console, '_pause_basis_reconfirmation', False)
                    and (details.get('kwargs') or {}).get('override_out_of_tolerance') is True else
                    {'options': (details.get('kwargs') or {}).get('options')}
                    if command_id == 'run.open_calibration_workspace' else None),
        )
        self.run_page.console.feedback.setToolTip(f"{command_id} · request #{receipt.command_id} · {receipt.reason or 'queued'}")
        if receipt.accepted:
            self._refresh_pending_projection()
            self.run_page.console.set_feedback(
                f"Request queued · {command_id.rsplit('.', 1)[-1].replace('_', ' ')}"
            )
        else:
            self.run_page.console.set_feedback(
                f"Request not accepted: {receipt.reason or 'please try again'}",
                failed=True,
            )

    def _command_state(self, command_id: str) -> RunCommandState | None:
        if self.snapshot is None:
            return None
        for raw in self.snapshot.sequence("commands"):
            if not isinstance(raw, Mapping):
                continue
            state = RunCommandState.from_mapping(raw)
            if state.command_id == command_id:
                return state
        return None

    def _effective_command_state(self, command_id: str) -> RunCommandState | None:
        state = self._command_state(command_id)
        if state is None and command_id in {"application.request_controlled_exit", "run.end_live_session"}:
            # Closing the application cannot depend on having a Live snapshot;
            # a partially prepared camera still needs the normal cleanup path.
            state = RunCommandState(command_id, True, "Release resources through the application lifecycle", "none", None)
        pending_id = self.command_router.pending_command_id(command_id)
        if state is not None and pending_id is not None:
            return replace(state, pending_command_id=pending_id)
        return state

    def _refresh_global_stop(self) -> None:
        exit_state = self._effective_command_state(
            "application.request_controlled_exit"
        )
        button = getattr(self.run_page, "controlled_exit", self.global_stop)
        pending = exit_state is not None and exit_state.pending_command_id is not None
        button.setEnabled(
            bool(
                exit_state
                and exit_state.available
                and exit_state.pending_command_id is None
            )
        )
        button.setText("CONTROLLED EXIT PENDING" if pending else "CONTROLLED EXIT")
        button.setToolTip(exit_state.reason if exit_state is not None else "")
        self.global_stop.hide()

    def _refresh_pending_projection(self) -> None:
        self.run_page.set_local_pending_commands(
            self.command_router.pending_commands()
        )
        self._refresh_global_stop()

    def apply_snapshot(self, payload: Mapping[str, Any]) -> bool:
        accepted = super().apply_snapshot(payload)
        if not accepted:
            return False
        self._refresh_pending_projection()
        apply_health = getattr(self.diagnostics_maintenance_page, "apply_runtime_health_status", None)
        if callable(apply_health):
            apply_health(payload)
        return True

    def apply_command_outcomes(self, outcomes: Sequence[Any]) -> None:
        apply_outcomes = getattr(self.diagnostics_maintenance_page, "apply_command_outcomes", None)
        if callable(apply_outcomes):
            apply_outcomes(outcomes)
        for outcome in outcomes:
            described = self.command_router.describe_outcome(outcome)
            if described is None:
                continue
            _name, succeeded, message = described
            self.run_page.console.feedback.setToolTip(f"{_name} · request #{getattr(outcome, 'command_id', '')}")
            self._refresh_pending_projection()
            self.run_page.console.set_feedback(message, failed=not succeeded)
            self.statusBar().showMessage(message, 5000)


__all__ = [
    "COMMAND_ROUTES",
    "GUARDED_COMMAND_ROUTES",
    "RunCommandConsole",
    "RunCommandState",
    "RunControlPage",
    "RunPressureChannelProjection",
    "RunPressurePointProjection",
    "RunPressureProjection",
    "DesktopCommandRouter",
    "DesktopRunControlShell",
    "build_run_pressure_projection",
]
