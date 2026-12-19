"""Semantic themes and vector icons for the Desktop read-only Qt shell."""

from __future__ import annotations

import math
from pathlib import Path
from dataclasses import dataclass

from PySide6 import QtCore, QtGui


@dataclass(frozen=True)
class AcademicInstrumentTheme:
    key: str
    label: str
    workspace: str
    sidebar: str
    panel: str
    elevated: str
    editor: str
    control: str
    control_disabled: str
    hover: str
    border: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_disabled: str
    focus: str
    selection: str
    media_canvas: str
    info: str
    success: str
    warning: str
    danger: str
    recording: str
    stream_active: str
    oil: str
    water: str


ACADEMIC_INSTRUMENT_LIGHT = AcademicInstrumentTheme(
    key="academic_instrument_light",
    label="Academic Instrument Light",
    workspace="#eef1f4",
    sidebar="#ffffff",
    panel="#ffffff",
    elevated="#f7f9fb",
    editor="#ffffff",
    control="#f7f9fb",
    control_disabled="#eef1f4",
    hover="#e8eef4",
    border="#b6c0ca",
    border_strong="#718090",
    text_primary="#17212b",
    text_secondary="#536171",
    text_disabled="#929ca7",
    focus="#1769aa",
    selection="#dcebf7",
    media_canvas="#eef1f4",
    info="#1769aa",
    success="#287a4b",
    warning="#a7640c",
    danger="#b32731",
    recording="#b32731",
    stream_active="#cf6f16",
    oil="#c77713",
    water="#087fae",
)

ACADEMIC_INSTRUMENT_DARK = AcademicInstrumentTheme(
    key="academic_instrument_dark",
    label="Academic Instrument Dark",
    workspace="#1e1e1e",
    sidebar="#252526",
    panel="#252526",
    elevated="#2d2d30",
    editor="#1f1f1f",
    control="#313131",
    control_disabled="#252526",
    hover="#2a2d2e",
    border="#3c3c3c",
    border_strong="#565656",
    text_primary="#d4d4d4",
    text_secondary="#b3b3b3",
    text_disabled="#7a7a7a",
    focus="#007acc",
    selection="#094771",
    media_canvas="#0d0d0d",
    info="#4daafc",
    success="#65c28b",
    warning="#e6a746",
    danger="#ef6a73",
    recording="#ef6a73",
    stream_active="#ff9f43",
    oil="#e6a24d",
    water="#55bfe7",
)

THEMES = {
    ACADEMIC_INSTRUMENT_LIGHT.key: ACADEMIC_INSTRUMENT_LIGHT,
    ACADEMIC_INSTRUMENT_DARK.key: ACADEMIC_INSTRUMENT_DARK,
}

FONT_SCALES = (0.90, 1.0, 1.10, 1.25)
DENSITIES = ("compact", "comfortable")


def shell_palette(theme: AcademicInstrumentTheme) -> QtGui.QPalette:
    """Keep native controls, new dialogs and painted widgets on the same theme."""
    palette = QtGui.QPalette()
    roles = {
        'Window': theme.panel, 'WindowText': theme.text_primary,
        'Base': theme.editor, 'AlternateBase': theme.elevated,
        'Text': theme.text_primary, 'Button': theme.control,
        'ButtonText': theme.text_primary, 'Highlight': theme.selection,
        'HighlightedText': theme.text_primary, 'Mid': theme.border_strong,
        'Light': theme.elevated, 'Dark': theme.border,
        'ToolTipBase': theme.elevated, 'ToolTipText': theme.text_primary,
        'PlaceholderText': theme.text_secondary,
    }
    for name, colour in roles.items():
        palette.setColor(getattr(QtGui.QPalette.ColorRole, name), QtGui.QColor(colour))
    for name in ('WindowText', 'Text', 'ButtonText', 'PlaceholderText'):
        palette.setColor(QtGui.QPalette.ColorGroup.Disabled,
                         getattr(QtGui.QPalette.ColorRole, name), QtGui.QColor(theme.text_disabled))
    palette.setColor(QtGui.QPalette.ColorGroup.Disabled, QtGui.QPalette.ColorRole.Button,
                     QtGui.QColor(theme.control_disabled))
    return palette


def shell_stylesheet(
    theme: AcademicInstrumentTheme,
    *,
    font_scale: float = 1.0,
    density: str = "comfortable",
) -> str:
    """Build QSS exclusively from the curated semantic token set."""

    scale = min(FONT_SCALES, key=lambda candidate: abs(candidate - font_scale))
    resolved_density = density if density in DENSITIES else "comfortable"
    base_px = max(12, round(14 * scale))
    title_px = max(base_px + 4, round(19 * scale))
    section_px = max(base_px, round(14 * scale))
    padding = 5 if resolved_density == "compact" else 8
    row_height = 26 if resolved_density == "compact" else 32
    control_content_height = max(17, base_px + 4)
    # Keep native spin arrows at the selected display scale.
    spin_controls = ""
    shared_dark_disclosure_qss = ""
    offline_dark_heading_qss = ""
    if theme.key == ACADEMIC_INSTRUMENT_DARK.key:
        shared_dark_disclosure_qss = f"""
        QToolButton#sectionDisclosure {{
            background: {theme.elevated};
            color: {theme.text_secondary};
            border: 1px solid {theme.border};
        }}
        QToolButton#sectionDisclosure:hover {{
            background: {theme.hover};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
        }}
        QToolButton#sectionDisclosure:checked {{
            background: {theme.control};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
            border-left: 3px solid {theme.focus};
        }}
        QToolButton#sectionDisclosure:focus {{
            color: {theme.text_primary};
            border-color: {theme.focus};
        }}
        """
        offline_dark_heading_qss = f"""
        QTabWidget#offlineModes QTabBar::tab {{
            background: {theme.elevated};
            color: {theme.text_secondary};
            border: 1px solid transparent;
        }}
        QTabWidget#offlineModes QTabBar::tab:hover {{
            background: {theme.hover};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
        }}
        QTabWidget#offlineModes QTabBar::tab:selected {{
            background: {theme.control};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
            border-bottom: 2px solid {theme.focus};
        }}
        QTabWidget#offlineModes QTabBar:focus::tab:selected {{
            border-color: {theme.focus};
            border-bottom: 2px solid {theme.focus};
        }}
        QToolButton#sectionDisclosure[offlineDisclosure="true"] {{
            background: {theme.elevated};
            color: {theme.text_secondary};
            border: 1px solid {theme.border};
        }}
        QToolButton#sectionDisclosure[offlineDisclosure="true"]:hover {{
            background: {theme.hover};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
        }}
        QToolButton#sectionDisclosure[offlineDisclosure="true"]:checked {{
            background: {theme.control};
            color: {theme.text_primary};
            border-color: {theme.border_strong};
            border-left: 3px solid {theme.focus};
        }}
        QToolButton#sectionDisclosure[offlineDisclosure="true"]:focus {{
            color: {theme.text_primary};
            border-color: {theme.focus};
        }}
        """
    return f"""
        QProgressBar#offlineProgress {{
            border: 1px solid {theme.border}; background: {theme.elevated};
        }}
        QProgressBar#offlineProgress::chunk {{ background: {theme.focus}; }}
        QMainWindow {{
            background: {theme.workspace};
            color: {theme.text_primary};
            font-family: "Segoe UI", "Noto Sans", sans-serif;
            font-size: {base_px}px;
        }}
        QWidget {{
            color: {theme.text_primary};
            font-family: "Segoe UI", "Noto Sans", sans-serif;
            font-size: {base_px}px;
        }}
        QDialog, QMessageBox {{
            background-color: {theme.panel};
            color: {theme.text_primary};
        }}
        QMessageBox QLabel {{ color: {theme.text_primary}; background: transparent; }}
        QFrame[surfaceRole="drawer"] {{
            background: {theme.panel}; border: 1px solid {theme.border_strong};
        }}
        QPushButton {{
            background: {theme.control}; color: {theme.text_primary};
            border: 1px solid {theme.border}; border-radius: 0px;
            padding: {padding}px 10px;
        }}
        QPushButton:hover {{ background: {theme.hover}; border-color: {theme.border_strong}; }}
        QPushButton:focus, QPushButton:default {{ border: 2px solid {theme.focus}; }}
        QPushButton:pressed {{ background: {theme.selection}; }}
        QPushButton:disabled {{
            background: {theme.control_disabled}; color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QSpinBox, QDoubleSpinBox, QDialog QLineEdit, QDialog QComboBox {{
            background: {theme.editor}; color: {theme.text_primary};
            border: 1px solid {theme.border}; padding: {padding}px;
            selection-background-color: {theme.selection}; selection-color: {theme.text_primary};
        }}
        QSpinBox:disabled, QDoubleSpinBox:disabled, QDialog QLineEdit:disabled, QDialog QComboBox:disabled {{
            background: {theme.control_disabled}; color: {theme.text_disabled};
        }}
        QSpinBox:focus, QDoubleSpinBox:focus {{ border: 2px solid {theme.focus}; }}
        {spin_controls}
        QDialog QTextEdit, QDialog QPlainTextEdit {{
            background-color: {theme.editor};
            color: {theme.text_primary};
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
            border: 1px solid {theme.border};
        }}
        QToolButton[drawerDismiss="true"] {{
            background: {theme.elevated}; color: {theme.text_primary};
            border: 1px solid {theme.border_strong};
            border-radius: 0px; padding: 0px; margin: 0px;
        }}
        QToolButton[drawerDismiss="true"]:hover {{ background: {theme.hover}; }}
        QToolButton[drawerDismiss="true"]:focus {{ border: 2px solid {theme.focus}; }}
        QWidget#workspace, QWidget#workflowPage,
        QStackedWidget#pageStack, QScrollArea#pageScroll,
        QStackedWidget#pageStack > QWidget {{
            background: {theme.workspace};
        }}
        QLabel {{ background: transparent; }}
        QFrame#globalHeader {{
            background: {theme.sidebar};
            border: none;
            border-bottom: 1px solid {theme.border};
        }}
        QFrame#sectionFrame {{ background: transparent; border: none; }}
        QFrame#persistentStatus {{
            background: {theme.panel};
            border: none;
            border-top: 1px solid {theme.border};
        }}
        QLabel#productTitle {{
            font-size: {title_px}px;
            font-weight: 700;
            letter-spacing: 1px;
        }}
        QLabel#productMark, QToolButton#productMark {{
            color: {theme.text_primary};
            font-size: {max(title_px + 7, round(26 * scale))}px;
            font-weight: 750;
            letter-spacing: 0.4px;
        }}
        QToolButton#productMark {{
            background: transparent;
            border: none;
            padding: 0;
        }}
        QLabel#globalContext {{
            color: {theme.text_secondary};
            font-size: {base_px}px;
            font-weight: 550;
            padding: 0;
        }}
        QLabel#productSubtitle, QLabel#secondaryText, QLabel#fieldName {{
            color: {theme.text_secondary};
        }}
        QLabel#pageLead {{
            color: {theme.text_secondary};
            font-size: {max(11, base_px - 1)}px;
        }}
        QLabel#sectionTitle {{
            font-size: {section_px}px;
            font-weight: 700;
            letter-spacing: 1.2px;
            color: {theme.text_secondary};
        }}
        QLabel#identityValue, QLabel#metricValue {{ font-weight: 650; }}
        QLabel#identityReadout {{
            color: {theme.text_primary};
            font-weight: 650;
            padding: 0 6px;
        }}
        QLabel#projectIdentity {{
            color: {theme.text_primary};
            font-weight: 700;
            padding: 0 8px;
        }}
        QLabel#runIdentity {{
            color: {theme.text_primary};
            font-weight: 600;
            padding: 0 8px;
        }}
        QLabel#modeIdentity {{
            color: {theme.text_secondary};
            font-size: {max(10, base_px - 1)}px;
            padding: 0 8px;
        }}
        QLabel#stageBadge {{
            background: {theme.selection};
            color: {theme.focus};
            border: 1px solid {theme.focus};
            padding: 4px 9px;
            font-weight: 700;
        }}
        QLabel#faultStrip {{
            background: {theme.danger};
            color: #ffffff;
            border: 1px solid {theme.danger};
            padding: 7px 10px;
            font-weight: 700;
        }}
        QLabel#occupancyStrip {{
            background: {theme.warning};
            color: {theme.workspace};
            border: 1px solid {theme.warning};
            padding: 7px 10px;
            font-weight: 700;
        }}
        QFrame#epRuntimeNotice {{
            background: #ff6a00;
            border: 2px solid #1a1208;
            border-left: 8px solid #ffd000;
        }}
        QLabel#epRuntimeNoticeTitle {{
            color: #140c04;
            font-weight: 800;
            letter-spacing: 0.10em;
        }}
        QLabel#epRuntimeNoticeBody {{
            color: #1a1208;
            font-weight: 600;
        }}
        QToolButton#epRuntimeNoticeClose {{
            background: #140c04;
            color: #ffd000;
            border: 1px solid #140c04;
            padding: 0px;
            font-weight: 800;
        }}
        QToolButton#epRuntimeNoticeClose:hover {{
            background: #2a1c08;
            border-color: #ffd000;
            color: #ffffff;
        }}
        QToolButton#epRuntimeNoticeClose:pressed {{
            background: #000000;
        }}
        QLabel#statusGood {{ color: {theme.success}; font-weight: 700; }}
        QLabel#statusWarning {{ color: {theme.warning}; font-weight: 700; }}
        QLabel#statusDanger {{ color: {theme.danger}; font-weight: 700; }}
        QLabel#recordingState {{ color: {theme.recording}; font-weight: 700; }}
        QListWidget#diagnosticReportList, QPlainTextEdit#diagnosticReportDetail {{
            background: {theme.editor}; color: {theme.text_primary};
            border: 1px solid {theme.border};
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
        }}
        QListWidget#diagnosticReportList::item:selected {{
            background: {theme.selection}; color: {theme.text_primary};
        }}
        QPushButton#offlineStopAnalysis {{
            background: {theme.editor}; color: {theme.danger};
            border: 1px solid {theme.danger}; padding: 4px 10px;
        }}
        QPushButton#offlineStopAnalysis:disabled {{
            background: {theme.control_disabled}; color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QWidget#offlineWorkflowCommandShelf QPushButton {{ padding: 4px 8px; }}
        QListWidget#stageNavigation {{
            background: {theme.sidebar};
            border: none;
            border-right: 1px solid {theme.border};
            outline: none;
            padding: 14px 0;
        }}
        QListWidget#stageNavigation::item {{
            background: transparent;
            border: none;
        }}
        QFrame#instrumentToolTrack {{
            background: {theme.sidebar};
            border: none;
            border-right: 1px solid {theme.border};
        }}
        QLabel#instrumentToolGroup {{
            color: {theme.text_disabled};
            font-size: {max(9, base_px - 3)}px;
            font-weight: 750;
            letter-spacing: 1.2px;
            padding: 0;
        }}
        QFrame#instrumentToolItem {{
            background: transparent;
            border: none;
            border-left: 3px solid transparent;
        }}
        QFrame#instrumentToolItem:hover {{
            background: {theme.elevated};
        }}
        QFrame#instrumentToolItem[selected="true"] {{
            background: {theme.selection};
            border-left: 3px solid {theme.focus};
        }}
        QFrame#instrumentToolItem:focus {{
            border: 1px solid {theme.focus};
            border-left: 3px solid {theme.focus};
        }}
        QFrame#instrumentToolItem[fault="true"] {{
            border-left: 3px solid {theme.danger};
        }}
        QWidget#instrumentGlyph {{
            color: {theme.text_secondary};
            background: transparent;
        }}
        QFrame#instrumentToolItem[selected="true"] QWidget#instrumentGlyph {{
            color: {theme.focus};
        }}
        QLabel#instrumentToolName {{
            color: {theme.text_primary};
            font-weight: 500;
            padding: 0;
        }}
        QFrame#instrumentToolItem[selected="true"] QLabel#instrumentToolName {{
            font-weight: 500;
        }}
        QLabel#instrumentToolSummary {{
            color: {theme.text_secondary};
            font-size: {max(9, base_px - 3)}px;
            padding: 0;
        }}
        QLabel#instrumentToolStatus {{
            color: {theme.text_secondary};
            font-size: {max(9, base_px - 3)}px;
            font-weight: 750;
            padding: 2px 0;
        }}
        QLabel#instrumentToolStatus[statusKey="SIM"] {{ color: {theme.info}; }}
        QLabel#instrumentToolStatus[statusKey="READ_ONLY"] {{
            color: {theme.text_secondary};
        }}
        QLabel#instrumentToolStatus[statusKey="NOT_BOUND"] {{
            color: {theme.text_disabled};
        }}
        QLabel#instrumentToolStatus[statusKey="FAULT"] {{ color: {theme.danger}; }}
        QTableWidget {{
            background: {theme.panel};
            alternate-background-color: {theme.elevated};
            border: 1px solid {theme.border};
            gridline-color: {theme.border};
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
        }}
        QHeaderView {{
            background: {theme.panel};
            color: {theme.text_secondary};
        }}
        QHeaderView::section {{
            background: {theme.panel};
            color: {theme.text_secondary};
            border: none;
            border-bottom: 1px solid {theme.border};
            padding: {padding}px;
            font-weight: 650;
        }}
        QTableCornerButton::section {{
            background: {theme.panel};
            border: none;
            border-bottom: 1px solid {theme.border};
        }}
        QTabWidget::pane {{ border: 1px solid {theme.border}; background: {theme.panel}; }}
        QTabBar::tab {{ background: {theme.elevated}; color: {theme.text_secondary}; padding: {padding}px 12px; }}
        QTabBar::tab:selected {{ background: {theme.selection}; color: {theme.focus}; font-weight: 700; }}
        QLabel#inspectorHeading {{
            color: {theme.text_primary};
            font-size: {max(base_px, round(14 * scale))}px;
            font-weight: 700;
            letter-spacing: 1px;
        }}
        QLabel#inspectorInstruction {{
            color: {theme.text_secondary};
            font-size: {max(10, base_px - 1)}px;
        }}
        QLabel#videoViewport {{
            background: {theme.media_canvas};
            color: {theme.text_disabled};
            border: none;
        }}
        QWidget#videoStage, QWidget#runVideoSurface {{
            background: {theme.media_canvas};
            border: 1px solid {theme.border_strong};
        }}
        QFrame#runInstrumentRail {{
            background: {theme.panel};
            border: none;
            border-right: 1px solid {theme.border_strong};
        }}
        QFrame#runPressureDeck {{
            background: transparent;
            border: none;
        }}
        QFrame#runRailSeparator {{
            background: {theme.border};
            border: none;
        }}
        QLabel#runHudEyebrow {{
            color: {theme.text_secondary};
            font-size: {max(10, base_px - 2)}px;
            font-weight: 700;
            letter-spacing: 1.2px;
        }}
        QLabel#runHudSecondary {{
            color: {theme.text_secondary};
            font-size: {max(10, base_px - 2)}px;
        }}
        QFrame#runInstrumentRail QLabel#runHeroTitle {{
            color: {theme.text_primary};
            font-size: {max(title_px + 2, round(22 * scale))}px;
            font-weight: 700;
        }}
        QFrame#runInstrumentRail QLabel#eyebrow {{
            color: {theme.text_secondary};
            font-size: {max(9, base_px - 3)}px;
        }}
        QFrame#runInstrumentRail QLabel#runMetricQualifier {{
            color: {theme.text_disabled};
            font-size: {max(8, base_px - 5)}px;
            font-weight: 500;
            letter-spacing: 0.5px;
        }}
        QFrame#runInstrumentRail QLabel#metricHero {{
            color: {theme.text_primary};
            font-size: {max(base_px + 1, round(16 * scale))}px;
            font-weight: 650;
        }}
        QLabel#runRecordingAlert {{
            background: transparent;
            color: {theme.recording};
            border: none;
            border-radius: 0px;
            padding: 0px;
            font-size: {max(base_px + 2, round(17 * scale))}px;
            font-weight: 800;
            letter-spacing: 1.2px;
        }}
        QLabel#runRecordingAlert[active="false"] {{
            color: {theme.text_disabled};
        }}
        QLabel#runRecorderState {{
            background: transparent;
            color: {theme.text_disabled};
            border: none;
            border-radius: 0px;
            padding: 0px;
            font-size: {max(9, base_px - 3)}px;
            font-weight: 700;
        }}
        QLabel#runRecorderState[active="true"] {{
            color: {theme.stream_active};
        }}
        QLabel#runRecorderState[abnormal="true"] {{
            color: {theme.danger};
        }}
        QLabel#runFpsReadout {{
            color: {theme.text_secondary};
            background: transparent;
            border: none;
            padding: 1px 2px;
            font-family: "Consolas", monospace;
            font-size: {max(9, base_px - 3)}px;
            font-weight: 650;
        }}
        QLabel#runPressureName {{
            font-size: {max(9, base_px - 3)}px;
            font-weight: 750;
            letter-spacing: 0.8px;
        }}
        QLabel#runPressurePhysical, QLabel#runPressureTarget,
        QLabel#runPressureUnit {{
            color: {theme.text_secondary};
            font-size: {max(9, base_px - 3)}px;
        }}
        QLabel#runPressureActual {{
            color: {theme.text_primary};
            font-size: {max(base_px + 1, round(16 * scale))}px;
            font-weight: 750;
        }}
        QLabel#runRailFault {{
            color: {theme.danger};
            background: transparent;
            border: 1px solid {theme.danger};
            padding: 5px;
            font-weight: 750;
        }}
        QFrame#runContextStrip {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {theme.border};
        }}
        QLabel#runHeroTitle {{
            color: {theme.text_primary};
            font-size: {max(title_px + 2, round(22 * scale))}px;
            font-weight: 700;
        }}
        QLabel#eyebrow {{
            color: {theme.text_secondary};
            font-size: {max(10, base_px - 2)}px;
            font-weight: 700;
            letter-spacing: 1.1px;
        }}
        QLabel#metricHero {{
            color: {theme.text_primary};
            font-size: {max(title_px, round(19 * scale))}px;
            font-weight: 650;
        }}
        QWidget#telemetryRail {{
            background: transparent;
        }}
        QPushButton#globalStopUnavailable {{
            background: transparent;
            color: {theme.text_disabled};
            border: 1px solid {theme.border};
            padding: 7px 12px;
            font-weight: 700;
        }}
        QPushButton#globalStopUnavailable:disabled {{ color: {theme.text_disabled}; }}
        QStatusBar {{
            background: {theme.panel};
            color: {theme.text_secondary};
            border-top: 1px solid {theme.border};
        }}
        QToolTip {{ background: {theme.elevated}; color: {theme.text_primary}; border: 1px solid {theme.border}; }}
        QLineEdit#typedInput, QComboBox#typedInput,
        QTableWidget QComboBox#typedInput {{
            background: {theme.panel};
            color: {theme.text_primary};
            border: 1px solid {theme.border_strong};
            border-radius: 0px;
            padding: {padding}px;
            selection-background-color: {theme.selection};
        }}
        QComboBox {{ border-radius: 0px; }}
        QComboBox::drop-down {{
            border: none;
            border-left: 1px solid {theme.border};
            border-radius: 0px;
            width: 28px;
        }}
        QComboBox QAbstractItemView {{
            background: {theme.panel};
            color: {theme.text_primary};
            border: 1px solid {theme.border_strong};
            border-radius: 0px;
            outline: none;
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
        }}
        QComboBoxPrivateContainer {{
            background: {theme.panel};
            border: 1px solid {theme.border_strong};
            border-radius: 0px;
        }}
        QWidget[shellFormSurface="true"] QLineEdit,
        QWidget[shellFormSurface="true"] QComboBox,
        QWidget[shellFormSurface="true"] QPlainTextEdit,
        QWidget[shellFormSurface="true"] QTextEdit {{
            background: {theme.control};
            color: {theme.text_primary};
            border: 1px solid {theme.border};
            border-radius: 0px;
            padding: {padding}px;
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
            placeholder-text-color: {theme.text_disabled};
            min-height: {control_content_height}px;
        }}
        QWidget[shellFormSurface="true"] QLineEdit[readOnly="true"],
        QWidget[shellFormSurface="true"] QPlainTextEdit[readOnly="true"],
        QWidget[shellFormSurface="true"] QTextEdit[readOnly="true"] {{
            background: {theme.editor};
            color: {theme.text_secondary};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QLineEdit:disabled,
        QWidget[shellFormSurface="true"] QComboBox:disabled,
        QWidget[shellFormSurface="true"] QPlainTextEdit:disabled,
        QWidget[shellFormSurface="true"] QTextEdit:disabled {{
            background: {theme.control_disabled};
            color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QLineEdit:focus,
        QWidget[shellFormSurface="true"] QComboBox:focus,
        QWidget[shellFormSurface="true"] QPlainTextEdit:focus,
        QWidget[shellFormSurface="true"] QTextEdit:focus {{
            border: 2px solid {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QComboBox::drop-down {{
            background: {theme.elevated};
            border: none;
            border-left: 1px solid {theme.border};
            width: 26px;
        }}
        QWidget[shellFormSurface="true"] QLineEdit[contentSizedField="true"]:focus,
        QWidget[shellFormSurface="true"] QComboBox[contentSizedField="true"]:focus {{
            padding: {max(0, padding - 1)}px;
        }}
        QWidget[shellFormSurface="true"] QPushButton {{
            background: {theme.control};
            color: {theme.text_primary};
            border: 1px solid {theme.border};
            border-radius: 0px;
            padding: {padding + 1}px 12px;
            font-weight: 650;
            min-height: {control_content_height}px;
        }}
        QWidget[shellFormSurface="true"] QPushButton:hover {{
            background: {theme.hover};
            border-color: {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QPushButton:focus {{
            border: 2px solid {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QPushButton:pressed {{
            background: {theme.selection};
        }}
        QWidget[shellFormSurface="true"] QPushButton:disabled {{
            background: {theme.control_disabled};
            color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QPushButton[semanticRole="danger"] {{
            background: {theme.editor};
            color: {theme.danger};
            border-color: {theme.danger};
        }}
        QWidget[shellFormSurface="true"] QPushButton[semanticRole="danger"]:disabled {{
            background: {theme.control_disabled}; color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QPushButton[commandState="current"] {{
            background: {theme.focus};
            color: #ffffff;
            border-color: {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QPushButton[commandRole="stop"] {{
            background: {theme.editor};
            color: {theme.warning};
            border-color: {theme.warning};
        }}
        QWidget[shellFormSurface="true"] QPushButton[commandRole="stop"]:disabled {{
            background: {theme.control_disabled};
            color: {theme.text_disabled};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QCheckBox::indicator {{
            background: {theme.control};
            border: 1px solid {theme.border};
            border-radius: 0px;
        }}
        QWidget[shellFormSurface="true"] QCheckBox::indicator:checked {{
            background: {theme.focus};
            border-color: {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QCheckBox::indicator:disabled {{
            background: {theme.control_disabled};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QTableWidget,
        QWidget[shellFormSurface="true"] QTableView {{
            background: {theme.editor};
            alternate-background-color: {theme.panel};
            color: {theme.text_primary};
            border-color: {theme.border};
            gridline-color: {theme.border};
            selection-background-color: {theme.selection};
            selection-color: {theme.text_primary};
        }}
        QWidget[shellFormSurface="true"] QAbstractScrollArea {{
            background: {theme.editor};
            border-color: {theme.border};
        }}
        QWidget[shellFormSurface="true"] QAbstractScrollArea > QWidget > QWidget {{
            background: {theme.editor};
        }}
        QWidget[shellFormSurface="true"] QScrollBar:vertical,
        QWidget[shellFormSurface="true"] QScrollBar:horizontal {{
            background: {theme.panel};
            border: none;
            width: 12px;
            height: 12px;
            margin: 0px;
        }}
        QWidget[shellFormSurface="true"] QScrollBar::handle:vertical,
        QWidget[shellFormSurface="true"] QScrollBar::handle:horizontal {{
            background: {theme.border_strong};
            min-height: 24px;
            min-width: 24px;
            border: none;
        }}
        QWidget[shellFormSurface="true"] QScrollBar::handle:vertical:hover,
        QWidget[shellFormSurface="true"] QScrollBar::handle:horizontal:hover {{
            background: {theme.text_disabled};
        }}
        QWidget[shellFormSurface="true"] QScrollBar::handle:vertical:pressed,
        QWidget[shellFormSurface="true"] QScrollBar::handle:horizontal:pressed,
        QWidget[shellFormSurface="true"] QScrollBar::handle:vertical:focus,
        QWidget[shellFormSurface="true"] QScrollBar::handle:horizontal:focus {{
            background: {theme.focus};
        }}
        QWidget[shellFormSurface="true"] QScrollBar::add-line,
        QWidget[shellFormSurface="true"] QScrollBar::sub-line {{
            background: {theme.panel};
            border: none;
            width: 0px;
            height: 0px;
        }}
        QWidget[shellFormSurface="true"] QScrollBar::add-page,
        QWidget[shellFormSurface="true"] QScrollBar::sub-page {{
            background: {theme.panel};
            border: none;
        }}
        QWidget[shellFormSurface="true"] QAbstractScrollArea::corner {{
            background: {theme.panel};
            border: none;
        }}
        QLineEdit#typedInput:focus, QComboBox#typedInput:focus {{ border: 2px solid {theme.focus}; }}
        QWidget#directNumericInput QLabel#inputUnit {{
            color: {theme.text_secondary};
            padding-right: 4px;
        }}
        QLineEdit#typedInput[inputState="error"] {{
            border: 2px solid {theme.danger};
        }}
        QPushButton#primaryCommand {{
            background: {theme.focus};
            color: #ffffff;
            border: 1px solid {theme.focus};
            padding: {padding + 2}px 14px;
            font-weight: 700;
        }}
        QPushButton#secondaryCommand {{
            background: {theme.elevated};
            color: {theme.text_primary};
            border: 1px solid {theme.border_strong};
            padding: {padding + 2}px 12px;
            font-weight: 650;
        }}
        QPushButton#primaryCommand:hover, QPushButton#secondaryCommand:hover {{
            border-color: {theme.focus};
        }}
        QLabel#sourceBadge {{
            color: {theme.text_secondary};
            background: transparent;
            border: none;
            padding: 2px 0;
            font-size: {max(10, base_px - 2)}px;
        }}
        QLabel#confirmationPending {{
            color: {theme.warning};
            background: transparent;
            border: none;
            padding: 2px 0;
            font-weight: 700;
        }}
        QLabel#confirmationReady {{
            color: {theme.success};
            background: transparent;
            border: none;
            padding: 2px 0;
            font-weight: 700;
        }}
        QLabel#adapterValidationPending {{
            color: {theme.text_secondary};
            padding: 1px 0;
        }}
        QLabel#adapterValidationReady {{
            color: {theme.success};
            padding: 1px 0;
            font-weight: 650;
        }}
        QLabel#adapterValidationError {{
            color: {theme.danger};
            padding: 1px 0;
            font-weight: 650;
        }}
        QLabel#capabilityEvidence {{
            color: {theme.text_secondary};
            border-top: 1px solid {theme.border};
            padding: 8px 0 0 0;
        }}
        QLabel#mappingEmpty {{
            color: {theme.warning};
            background: {theme.elevated};
            border-left: 3px solid {theme.warning};
            padding: 12px 14px;
        }}
        QFrame#mappingFocus {{
            background: {theme.panel};
            border: 1px solid {theme.border};
        }}
        QFrame#mappingTile {{
            background: transparent;
            border: 1px solid {theme.border};
        }}
        QLabel#mappingChannelName {{
            color: {theme.text_primary};
            font-size: {max(section_px + 2, round(15 * scale))}px;
            font-weight: 700;
        }}
        QLabel#mappingArrow {{
            color: {theme.focus};
            font-size: {max(title_px + 4, round(24 * scale))}px;
            font-weight: 400;
        }}
        QFrame#hairline {{ background: {theme.border}; border: none; max-height: 1px; }}
        QToolButton#disclosureCommand {{
            background: transparent;
            color: {theme.text_secondary};
            border: none;
            min-height: {row_height}px;
            padding: {padding}px 2px;
            font-weight: 700;
            text-align: left;
        }}
        QToolButton#disclosureCommand:hover {{ color: {theme.focus}; }}
        QToolButton#sectionDisclosure {{
            background: {theme.elevated};
            color: {theme.text_secondary};
            border: 1px solid {theme.border};
            min-height: {row_height}px;
            padding: {max(3, padding - 1)}px 7px;
            font-weight: 700;
            text-align: left;
        }}
        QToolButton#sectionDisclosure:hover,
        QToolButton#sectionDisclosure:focus {{
            color: {theme.focus};
            border-color: {theme.focus};
        }}
        QToolButton#sectionDisclosure:checked {{
            background: {theme.selection};
            color: {theme.focus};
            border-color: {theme.focus};
        }}
        QWidget#advancedPanel {{
            background: {theme.panel};
            border: none;
            border-top: 1px solid {theme.border};
        }}
        QWidget#pumpProfileRail {{
            background: {theme.panel};
            border: none;
            border-left: 1px solid {theme.border};
        }}
        QWidget#pumpProfileActions {{
            background: {theme.workspace};
            border: none;
            border-top: 1px solid {theme.border};
            padding-top: {max(3, padding - 1)}px;
        }}
        QCheckBox {{ spacing: 10px; padding: 5px 4px; }}
        QCheckBox::indicator {{ width: 18px; height: 18px; }}
        QPlainTextEdit#admissionSummary {{
            background: {theme.panel};
            color: {theme.text_primary};
            border: 1px solid {theme.border};
            font-family: "Cascadia Mono", "Consolas", monospace;
        }}
        {shared_dark_disclosure_qss}
        {offline_dark_heading_qss}
    """


_OFFLINE_REPLAY_GEOMETRY = {
    "outer_radius": 8.6,
    "inner_radius": 7.0,
    "gap_degrees": 60.0,
    "outer_arrow_side": 4.8,
    "inner_play_side": 9.2,
}


def _offline_replay_path() -> QtGui.QPainterPath:
    """Build the operator-accepted 24 px annulus and triangle geometry."""

    outer_radius = _OFFLINE_REPLAY_GEOMETRY["outer_radius"]
    inner_radius = _OFFLINE_REPLAY_GEOMETRY["inner_radius"]
    arrow_side = _OFFLINE_REPLAY_GEOMETRY["outer_arrow_side"]
    play_side = _OFFLINE_REPLAY_GEOMETRY["inner_play_side"]
    equilateral_height = math.sqrt(3.0) / 2.0

    path = QtGui.QPainterPath()
    path.setFillRule(QtCore.Qt.FillRule.OddEvenFill)
    path.moveTo(0.0, -outer_radius)
    path.arcTo(
        QtCore.QRectF(
            -outer_radius,
            -outer_radius,
            outer_radius * 2.0,
            outer_radius * 2.0,
        ),
        90.0,
        -300.0,
    )
    path.lineTo(-equilateral_height * inner_radius, -inner_radius / 2.0)
    path.arcTo(
        QtCore.QRectF(
            -inner_radius,
            -inner_radius,
            inner_radius * 2.0,
            inner_radius * 2.0,
        ),
        150.0,
        300.0,
    )
    path.closeSubpath()

    annulus_midpoint_y = -(outer_radius + inner_radius) / 2.0
    arrow_height = equilateral_height * arrow_side
    path.moveTo(-arrow_height, annulus_midpoint_y)
    path.lineTo(0.0, annulus_midpoint_y - arrow_side / 2.0)
    path.lineTo(0.0, annulus_midpoint_y + arrow_side / 2.0)
    path.closeSubpath()

    play_height = equilateral_height * play_side
    path.moveTo(play_height * 2.0 / 3.0, 0.0)
    path.lineTo(-play_height / 3.0, -play_side / 2.0)
    path.lineTo(-play_height / 3.0, play_side / 2.0)
    path.closeSubpath()
    return path


class _ShellIconEngine(QtGui.QIconEngine):
    def __init__(self, symbol: str, color: str) -> None:
        super().__init__()
        self.symbol = symbol
        self.color = color

    def clone(self) -> QtGui.QIconEngine:
        return _ShellIconEngine(self.symbol, self.color)

    def paint(
        self,
        painter: QtGui.QPainter,
        rect: QtCore.QRect,
        mode: QtGui.QIcon.Mode,
        state: QtGui.QIcon.State,
    ) -> None:
        painter.drawPixmap(rect, self.pixmap(rect.size(), mode, state))

    def pixmap(
        self,
        size: QtCore.QSize,
        mode: QtGui.QIcon.Mode,
        state: QtGui.QIcon.State,
    ) -> QtGui.QPixmap:
        del state
        ratio = 2.0
        pixmap = QtGui.QPixmap(size * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setOpacity(0.35 if mode == QtGui.QIcon.Mode.Disabled else 1.0)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        side = float(min(size.width(), size.height()))
        painter.translate(size.width() / 2.0, size.height() / 2.0)
        painter.scale(side / 24.0, side / 24.0)
        pen = QtGui.QPen(QtGui.QColor(self.color), 1.8)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        self._draw(painter)
        painter.end()
        return pixmap

    def _draw(self, painter: QtGui.QPainter) -> None:
        if self.symbol == "prepare":
            painter.drawRect(QtCore.QRectF(-7, -8, 14, 16))
            for y in (-4.0, 0.0, 4.0):
                painter.drawLine(QtCore.QPointF(-4, y), QtCore.QPointF(-2, y + 2))
                painter.drawLine(QtCore.QPointF(-2, y + 2), QtCore.QPointF(1, y - 2))
                painter.drawLine(QtCore.QPointF(2, y), QtCore.QPointF(5, y))
            return
        if self.symbol == "plan":
            for x in (-7.0, 0.0, 7.0):
                painter.drawRect(QtCore.QRectF(x - 2.5, -2.5, 5, 5))
            painter.drawLine(QtCore.QPointF(-4.5, 0), QtCore.QPointF(-2.5, 0))
            painter.drawLine(QtCore.QPointF(2.5, 0), QtCore.QPointF(4.5, 0))
            return
        if self.symbol == "run":
            painter.setBrush(QtGui.QColor(self.color))
            painter.drawPolygon(
                [
                    QtCore.QPointF(-6, -8),
                    QtCore.QPointF(8, 0),
                    QtCore.QPointF(-6, 8),
                ]
            )
            return
        if self.symbol == "offline":
            painter.save()
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(self.color))
            painter.drawPath(_offline_replay_path())
            painter.restore()
            return
        if self.symbol == "review":
            painter.drawRect(QtCore.QRectF(-7, -8, 14, 16))
            painter.drawLine(QtCore.QPointF(-4, -3), QtCore.QPointF(4, -3))
            painter.drawLine(QtCore.QPointF(-4, 1), QtCore.QPointF(4, 1))
            painter.drawLine(QtCore.QPointF(-4, 5), QtCore.QPointF(1, 5))
            return
        if self.symbol == "settings":
            # Crossed flat-head screwdriver.
            painter.drawLine(QtCore.QPointF(-7, -7), QtCore.QPointF(2, 2))
            painter.drawLine(QtCore.QPointF(-8.5, -8.5), QtCore.QPointF(-5.5, -5.5))
            screwdriver_handle = QtGui.QPainterPath()
            screwdriver_handle.moveTo(1, 0)
            screwdriver_handle.lineTo(8, 5)
            screwdriver_handle.lineTo(5, 8)
            screwdriver_handle.lineTo(0, 1)
            screwdriver_handle.closeSubpath()
            painter.drawPath(screwdriver_handle)
            # Crossed wrench with an open jaw and ring handle.
            painter.drawLine(QtCore.QPointF(-5.5, 5.5), QtCore.QPointF(3, -3))
            painter.drawEllipse(QtCore.QRectF(-8.5, 5.5, 3, 3))
            wrench_jaw = QtGui.QPainterPath()
            wrench_jaw.moveTo(2.5, -2.5)
            wrench_jaw.lineTo(7.5, -7.5)
            wrench_jaw.lineTo(5, -9)
            wrench_jaw.moveTo(2.5, -2.5)
            wrench_jaw.lineTo(5, 0)
            wrench_jaw.lineTo(9, -5)
            painter.drawPath(wrench_jaw)
            return
        if self.symbol == "cleaning":
            # Rinse bottle with a bent spout and a falling droplet.
            painter.drawRoundedRect(QtCore.QRectF(-8, -2, 10, 11), 1.5, 1.5)
            painter.drawRect(QtCore.QRectF(-5, -6, 4, 4))
            spout = QtGui.QPainterPath()
            spout.moveTo(-3, -6)
            spout.lineTo(-3, -9)
            spout.lineTo(7, -9)
            spout.lineTo(9, -6)
            painter.drawPath(spout)
            drop = QtGui.QPainterPath()
            drop.moveTo(8, -3)
            drop.cubicTo(2, 4, 14, 4, 8, -3)
            painter.drawPath(drop)
            painter.drawLine(QtCore.QPointF(-6, 4), QtCore.QPointF(0, 4))
            return
        if self.symbol == "diagnostics_maintenance":
            painter.drawRect(QtCore.QRectF(-8, -5, 16, 12))
            handle = QtGui.QPainterPath()
            handle.moveTo(-4, -5)
            handle.lineTo(-4, -8)
            handle.lineTo(4, -8)
            handle.lineTo(4, -5)
            painter.drawPath(handle)
            painter.drawLine(QtCore.QPointF(0, -2), QtCore.QPointF(0, 4))
            painter.drawLine(QtCore.QPointF(-3, 1), QtCore.QPointF(3, 1))
            return
        painter.drawEllipse(QtCore.QRectF(-7, -7, 14, 14))


def shell_icon(symbol: str, color: str) -> QtGui.QIcon:
    return QtGui.QIcon(_ShellIconEngine(symbol, color))


__all__ = [
    "ACADEMIC_INSTRUMENT_DARK",
    "ACADEMIC_INSTRUMENT_LIGHT",
    "DENSITIES",
    "FONT_SCALES",
    "THEMES",
    "AcademicInstrumentTheme",
    "shell_icon",
    "shell_stylesheet",
]
