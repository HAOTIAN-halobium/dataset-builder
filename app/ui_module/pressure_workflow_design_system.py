"""Presentation-only design contracts for Pressure Workflow Studio.

The values and view models in this module do not own pressure-plan behavior.
Tk-specific rendering remains an adapter in ``pressure_workflow_canvas``.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass
from typing import Any, Protocol

from automation_module.sequences.pressure_plan_document import (
    PressurePlanDocument,
    PressurePlanNode,
)


@dataclass(frozen=True)
class PressureWorkflowPalette:
    key: str = "light"
    label: str = "Pressure Workflow Light"
    is_dark: bool = False
    app_background: str = "#f6f7f9"
    surface: str = "#ffffff"
    surface_raised: str = "#f8fafc"
    editor: str = "#ffffff"
    control: str = "#f8fafc"
    control_disabled: str = "#eef1f4"
    surface_hover: str = "#f1f6fb"
    surface_selected: str = "#dceeff"
    border: str = "#8b96a5"
    border_hover: str = "#5f7f9f"
    text_primary: str = "#17202a"
    text_secondary: str = "#52606d"
    text_muted: str = "#7b8794"
    text_disabled: str = "#929ca7"
    accent: str = "#1976d2"
    success: str = "#2e8b57"
    warning: str = "#d58a20"
    danger: str = "#c74646"
    oil: str = "#e6a24d"
    water: str = "#55bfe7"
    measurement: str = "#9f86e8"
    conditioning: str = "#e7b05f"
    basis_wait: str = "#58a6df"
    terminal: str = "#63c692"
    connector: str = "#607080"
    shadow: str = "#d7dee7"
    group: str = "#7030a0"
    group_surface: str = "#f4edf8"
    lock_tile: str = "#000000"


@dataclass(frozen=True)
class PressureWorkflowTypography:
    family: str = "Segoe UI"
    mono_family: str = "Consolas"
    title: tuple[str, int, str] = ("Segoe UI", 15, "bold")
    pressure: tuple[str, int, str] = ("Segoe UI", 17, "bold")
    label: tuple[str, int, str] = ("Segoe UI", 9, "bold")
    body: tuple[str, int] = ("Segoe UI", 10)
    caption: tuple[str, int] = ("Segoe UI", 9)
    micro: tuple[str, int, str] = ("Segoe UI", 8, "bold")
    purpose: tuple[str, int, str] = ("Segoe UI", 10, "bold")
    index: tuple[str, int, str] = ("Times New Roman", 32, "normal")
    index_compact: tuple[str, int, str] = ("Times New Roman", 24, "normal")
    group_name: tuple[str, int, str] = ("Times New Roman", 16, "bold")


@dataclass(frozen=True)
class PressureWorkflowGeometry:
    card_width: int = 312
    card_height: int = 190
    card_gap: int = 164
    canvas_margin: int = 54
    corner_radius: int = 13
    accent_height: int = 5
    group_corner_radius: int = 32
    group_band_height: int = 42
    group_band_min_width: int = 150
    group_band_text_left_padding: int = 18
    group_band_text_right_padding: int = 8
    group_band_surface_overlap: int = 3
    group_nested_band_gap: int = 14
    group_underlay_height: int = 32
    group_outline_width: int = 2
    group_selected_outline_width: int = 5


@dataclass(frozen=True)
class PressureWorkflowMotion:
    hover_debounce_ms: int = 24
    tooltip_delay_ms: int = 420
    pulse_step_ms: int = 90
    pulse_steps: int = 4
    selection_step_ms: int = 20
    selection_steps: int = 4
    selection_angle_degrees: float = -45.0

    @property
    def pulse_duration_ms(self) -> int:
        return self.pulse_step_ms * self.pulse_steps

    @property
    def selection_duration_ms(self) -> int:
        return self.selection_step_ms * self.selection_steps


@dataclass(frozen=True)
class PressureWorkflowDesignTokens:
    palette: PressureWorkflowPalette = PressureWorkflowPalette()
    typography: PressureWorkflowTypography = PressureWorkflowTypography()
    geometry: PressureWorkflowGeometry = PressureWorkflowGeometry()
    motion: PressureWorkflowMotion = PressureWorkflowMotion()


DESIGN_TOKENS = PressureWorkflowDesignTokens()

PRESSURE_WORKFLOW_LIGHT = "light"
PRESSURE_WORKFLOW_DARK = "dark"

PRESSURE_WORKFLOW_DARK_PALETTE = PressureWorkflowPalette(
    key=PRESSURE_WORKFLOW_DARK,
    label="Pressure Workflow Dark",
    is_dark=True,
    app_background="#1e1e1e",
    surface="#252526",
    surface_raised="#2d2d30",
    editor="#1f1f1f",
    control="#313131",
    control_disabled="#252526",
    surface_hover="#2a2d2e",
    surface_selected="#094771",
    border="#3c3c3c",
    border_hover="#565656",
    text_primary="#d4d4d4",
    text_secondary="#b3b3b3",
    text_muted="#7a7a7a",
    text_disabled="#7a7a7a",
    accent="#007acc",
    success="#65c28b",
    warning="#e6a746",
    danger="#ef6a73",
    oil="#e6a24d",
    water="#55bfe7",
    measurement="#b29cf0",
    conditioning="#e7b05f",
    basis_wait="#63b4ea",
    terminal="#71d09d",
    connector="#565656",
    shadow="#252526",
    group="#9d65c9",
    group_surface="#252526",
    lock_tile="#000000",
)

PRESSURE_WORKFLOW_THEME_PALETTES = {
    PRESSURE_WORKFLOW_LIGHT: DESIGN_TOKENS.palette,
    PRESSURE_WORKFLOW_DARK: PRESSURE_WORKFLOW_DARK_PALETTE,
}


def pressure_workflow_design_tokens(theme_key: str) -> PressureWorkflowDesignTokens:
    """Resolve a curated presentation theme without changing shared behavior."""

    key = str(theme_key or PRESSURE_WORKFLOW_LIGHT)
    try:
        palette = PRESSURE_WORKFLOW_THEME_PALETTES[key]
    except KeyError as exc:
        raise ValueError(f"unknown Pressure Workflow theme: {key}") from exc
    return PressureWorkflowDesignTokens(
        palette=palette,
        typography=DESIGN_TOKENS.typography,
        geometry=DESIGN_TOKENS.geometry,
        motion=DESIGN_TOKENS.motion,
    )


@dataclass(frozen=True)
class PressureChannelCardView:
    channel_id: str
    display_name: str
    pressure_mbar: float
    color: str
    icon_id: str


@dataclass(frozen=True)
class PressurePhaseCardView:
    node_id: str
    index_label: str
    title: str
    purpose_label: str
    purpose_color: str
    channels: tuple[PressureChannelCardView, ...]
    completion_label: str
    completion_icon_id: str
    completion_heading: str
    completion_detail_label: str
    acquisition_label: str
    acquisition_icon_id: str
    requires_operator_confirmation: bool
    author_locked: bool
    runtime_locked: bool
    runtime_group_id: str
    recording_ui: bool = False
    recording_raw: bool = False
    recording_editable: bool = False
    recording_error: str = ""


_PURPOSE_LABELS = {
    "measurement": "MEASUREMENT",
    "conditioning": "CONDITIONING",
    "basis_wait": "BASIS WAIT",
    "terminal_basis": "TERMINAL BASIS",
}

_COMPLETION_PRESENTATION = {
    "fixed_duration": ("FIXED DURATION", "timer"),
    "steady_state": ("CONDITION GATE", "steady"),
    "operator": ("OPERATOR", "operator"),
    "pressure_ready": ("PRESSURE READY", "pressure_ready"),
}

_ACQUISITION_PRESENTATION = {
    "dataset_point": ("DATASET POINT", "dataset"),
    "evidence_only": ("EVIDENCE ONLY", "evidence"),
}


class TextMeasure(Protocol):
    def __call__(self, value: str) -> int: ...


def normalize_card_text(value: str) -> str:
    return " ".join(str(value or "").split())


def clip_card_text(value: str, max_chars: int) -> str:
    """Character fallback retained for non-Tk callers.

    The canvas uses :func:`fit_card_text` with the active rendered font.
    """

    text = normalize_card_text(value)
    limit = max(4, int(max_chars))
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}…"


def fit_card_text(value: str, max_width: int, measure: TextMeasure) -> str:
    """Fit one line to a rendered pixel width and append an ellipsis if needed."""

    text = normalize_card_text(value)
    width = max(0, int(max_width))
    if not text or measure(text) <= width:
        return text
    ellipsis = "…"
    if measure(ellipsis) > width:
        return ""
    low = 0
    high = len(text)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = f"{text[:middle].rstrip()}{ellipsis}"
        if measure(candidate) <= width:
            low = middle
        else:
            high = middle - 1
    return f"{text[:low].rstrip()}{ellipsis}"


def phase_index_font(index_label: str) -> tuple[str, int, str]:
    """Keep three-digit phase indices inside the fixed white number tile."""

    if len(str(index_label).strip()) >= 3:
        return DESIGN_TOKENS.typography.index_compact
    return DESIGN_TOKENS.typography.index


def _format_completion_duration(duration_sec: float | None) -> str:
    if duration_sec is None:
        return "TIME NOT SET"
    seconds = max(0.0, float(duration_sec))
    if seconds >= 60.0 and seconds % 60.0 == 0.0:
        return f"{seconds / 60.0:g} min"
    return f"{seconds:g} s"


def lighten_hex(color: str, white_ratio: float = 0.78) -> str:
    """Return a light presentation tint without changing semantic colour IDs."""

    value = str(color).lstrip("#")
    if len(value) != 6:
        raise ValueError("colour must use #RRGGBB")
    ratio = max(0.0, min(1.0, float(white_ratio)))
    channels = [int(value[index : index + 2], 16) for index in (0, 2, 4)]
    mixed = [round(channel + (255 - channel) * ratio) for channel in channels]
    return "#" + "".join(f"{channel:02x}" for channel in mixed)


def blend_hex(foreground: str, background: str, foreground_ratio: float) -> str:
    """Blend two presentation colours without modifying stored colour values."""

    values = []
    for raw in (foreground, background):
        value = str(raw).lstrip("#")
        if len(value) != 6:
            raise ValueError("colour must use #RRGGBB")
        values.append([int(value[index : index + 2], 16) for index in (0, 2, 4)])
    ratio = max(0.0, min(1.0, float(foreground_ratio)))
    mixed = [
        round(foreground_channel * ratio + background_channel * (1.0 - ratio))
        for foreground_channel, background_channel in zip(values[0], values[1])
    ]
    return "#" + "".join(f"{channel:02x}" for channel in mixed)


def visual_group_color(index: int) -> str:
    """Return a dark rainbow colour, starting at purple, for a visual group.

    A completed seven-colour pass restarts with a small hue offset so later
    groups remain distinguishable without adding colour to the plan schema.
    """

    rainbow_hues = (275.0, 230.0, 190.0, 135.0, 48.0, 27.0, 355.0)
    normalized_index = max(0, int(index))
    cycle, position = divmod(normalized_index, len(rainbow_hues))
    hue = (rainbow_hues[position] + cycle * 11.0) % 360.0
    red, green, blue = colorsys.hls_to_rgb(hue / 360.0, 0.37, 0.68)
    return f"#{round(red * 255):02x}{round(green * 255):02x}{round(blue * 255):02x}"


def build_phase_card_view(
    node: PressurePlanNode,
    index: int,
    *,
    author_locked: bool = False,
    document: PressurePlanDocument | None = None,
    tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
) -> PressurePhaseCardView:
    purpose_key = str(node.step_purpose)
    purpose_label = _PURPOSE_LABELS.get(
        purpose_key,
        str(node.step_purpose or "PHASE").replace("_", " ").upper(),
    )
    purpose_color = {
        "measurement": tokens.palette.measurement,
        "conditioning": tokens.palette.conditioning,
        "basis_wait": tokens.palette.basis_wait,
        "terminal_basis": tokens.palette.terminal,
    }.get(purpose_key, tokens.palette.accent)
    completion_label, completion_icon_id = _COMPLETION_PRESENTATION.get(
        str(node.completion_policy),
        (
            str(node.completion_policy or "COMPLETION").replace("_", " ").upper(),
            "steady",
        ),
    )
    acquisition_label, acquisition_icon_id = _ACQUISITION_PRESENTATION.get(
        str(node.acquisition_policy),
        (
            str(node.acquisition_policy or "ACQUISITION").replace("_", " ").upper(),
            "evidence",
        ),
    )
    completion_heading = (
        "DURATION" if str(node.completion_policy) == "fixed_duration" else "COMPLETION"
    )
    completion_detail_label = {
        "fixed_duration": _format_completion_duration(node.condition_duration_sec),
        "steady_state": "CONDITION GATE",
        "operator": "MANUAL CONFIRMATION",
        "pressure_ready": "PRESSURE READY",
    }.get(str(node.completion_policy), completion_label)
    if document is None:
        channel_views = (
            PressureChannelCardView(
                channel_id="oil",
                display_name="OIL",
                pressure_mbar=float(node.target_oil_mbar),
                color=tokens.palette.oil,
                icon_id="pressure_oil",
            ),
            PressureChannelCardView(
                channel_id="water",
                display_name="WATER",
                pressure_mbar=float(node.target_water_mbar),
                color=tokens.palette.water,
                icon_id="pressure_water",
            ),
        )
    else:
        configuration = document.channel_configuration()
        targets = document.node_target_pressures(node)
        channel_views = tuple(
            PressureChannelCardView(
                channel_id=channel.channel_id,
                display_name=channel.display_name.upper(),
                pressure_mbar=targets[channel.channel_id],
                color=channel.color,
                icon_id=f"pressure_{channel.channel_id}",
            )
            for channel in configuration.channels
        )
    from contracts_module.recording_selection import recording_selection, RecordingSelection
    recording_error = ""
    selection = RecordingSelection(False, False)
    from automation_module.sequences.pressure_recording_authoring import recording_node, node_recording_selection
    if recording_node(node):
        try:
            selection = node_recording_selection(node)
        except ValueError as exc:
            recording_error = str(exc)
    return PressurePhaseCardView(
        recording_ui=selection.ui,
        recording_raw=selection.raw,
        recording_editable=recording_node(node),
        recording_error=recording_error,
        node_id=str(node.node_id),
        index_label=f"{max(0, int(index)) + 1:02d}",
        title=normalize_card_text(node.title or node.node_id),
        purpose_label=purpose_label,
        purpose_color=purpose_color,
        channels=channel_views,
        completion_label=completion_label,
        completion_icon_id=completion_icon_id,
        completion_heading=completion_heading,
        completion_detail_label=completion_detail_label,
        acquisition_label=acquisition_label,
        acquisition_icon_id=acquisition_icon_id,
        requires_operator_confirmation=bool(node.requires_operator_confirmation),
        author_locked=bool(author_locked),
        runtime_locked=bool(node.locked_group),
        runtime_group_id=str(node.group_id or ""),
    )


def configure_pressure_workflow_theme(root: Any) -> None:
    """Apply the Studio's Tk adapter styles without changing app behavior."""

    from tkinter import ttk

    palette = DESIGN_TOKENS.palette
    typography = DESIGN_TOKENS.typography
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    style.configure("Studio.TFrame", background=palette.app_background)
    style.configure("StudioHeader.TFrame", background=palette.surface)
    style.configure("StudioToolbar.TFrame", background=palette.surface)
    style.configure(
        "Studio.TLabel",
        background=palette.app_background,
        foreground=palette.text_primary,
        font=typography.body,
    )
    style.configure(
        "StudioSecondary.TLabel",
        background=palette.app_background,
        foreground=palette.text_secondary,
        font=typography.caption,
    )
    style.configure(
        "StudioHeader.TLabel",
        background=palette.surface,
        foreground=palette.text_primary,
        font=typography.body,
    )
    style.configure(
        "StudioTitle.TLabel",
        background=palette.surface,
        foreground=palette.text_primary,
        font=(typography.family, 14, "bold"),
    )
    style.configure(
        "StudioMeta.TLabel",
        background=palette.surface,
        foreground=palette.text_secondary,
        font=typography.caption,
    )
    style.configure(
        "StudioStatus.TLabel",
        background=palette.surface,
        foreground=palette.text_secondary,
        font=typography.caption,
    )
    style.configure(
        "Studio.TButton",
        background=palette.surface_raised,
        foreground=palette.text_primary,
        bordercolor=palette.border,
        focusthickness=1,
        focuscolor=palette.accent,
        padding=(8, 5),
        font=typography.body,
    )
    style.map(
        "Studio.TButton",
        background=[("active", palette.surface_hover), ("pressed", palette.surface_selected)],
        bordercolor=[("active", palette.border_hover), ("focus", palette.accent)],
    )
    style.configure(
        "StudioAccent.TButton",
        background=palette.accent,
        foreground=palette.app_background,
        bordercolor=palette.accent,
        padding=(10, 5),
        font=(typography.family, 10, "bold"),
    )
    style.map(
        "StudioAccent.TButton",
        background=[
            ("disabled", palette.shadow),
            ("active", "#78b9e7"),
            ("pressed", "#3f8fc7"),
        ],
        foreground=[("disabled", palette.text_muted)],
    )
    style.configure(
        "Studio.TEntry",
        fieldbackground=palette.surface_raised,
        foreground=palette.text_primary,
        bordercolor=palette.border,
        insertcolor=palette.text_primary,
        padding=5,
    )
    style.map(
        "Studio.TEntry",
        fieldbackground=[("disabled", palette.shadow)],
        foreground=[("disabled", palette.text_muted)],
    )
    style.configure(
        "Studio.TCombobox",
        fieldbackground=palette.surface_raised,
        background=palette.surface_raised,
        foreground=palette.text_primary,
        arrowcolor=palette.text_secondary,
        bordercolor=palette.border,
        padding=4,
    )
    style.map(
        "Studio.TCombobox",
        fieldbackground=[("disabled", palette.shadow)],
        foreground=[("disabled", palette.text_muted)],
        arrowcolor=[("disabled", palette.text_muted)],
    )
    style.configure(
        "Studio.TCheckbutton",
        background=palette.app_background,
        foreground=palette.text_primary,
        font=typography.body,
    )
    style.map(
        "Studio.TCheckbutton",
        background=[("active", palette.app_background)],
        foreground=[("disabled", palette.text_muted)],
    )
    style.configure(
        "Studio.Horizontal.TScrollbar",
        background=palette.surface_raised,
        troughcolor=palette.app_background,
        bordercolor=palette.app_background,
        arrowcolor=palette.text_secondary,
    )
    style.configure(
        "Studio.Vertical.TScrollbar",
        background=palette.surface_raised,
        troughcolor=palette.app_background,
        bordercolor=palette.app_background,
        arrowcolor=palette.text_secondary,
    )
    style.configure("Studio.TPanedwindow", background=palette.app_background)


__all__ = [
    "DESIGN_TOKENS",
    "PRESSURE_WORKFLOW_DARK",
    "PRESSURE_WORKFLOW_DARK_PALETTE",
    "PRESSURE_WORKFLOW_LIGHT",
    "PRESSURE_WORKFLOW_THEME_PALETTES",
    "PressureChannelCardView",
    "PressurePhaseCardView",
    "PressureWorkflowDesignTokens",
    "blend_hex",
    "build_phase_card_view",
    "clip_card_text",
    "configure_pressure_workflow_theme",
    "fit_card_text",
    "lighten_hex",
    "normalize_card_text",
    "phase_index_font",
    "pressure_workflow_design_tokens",
    "visual_group_color",
]
