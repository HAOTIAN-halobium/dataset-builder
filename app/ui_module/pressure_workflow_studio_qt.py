"""Qt presentation shell for Pressure Workflow Studio.

The existing Tk application remains the compatibility baseline.  This module
reuses the same author document, command, validation and compilation modules;
it does not introduce a second pressure-plan or runtime contract.
"""

from __future__ import annotations

import math

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from config.application_paths import PRESSURE_TEMPLATES_ROOT, is_application_resource
from config.pressure_studio_settings import pressure_studio_settings

from automation_module.sequences.pressure_channel_configuration import (
    PressureChannelConfiguration,
    load_channel_profile,
    save_channel_profile,
)
from contracts_module.recording_selection import recording_selection
from automation_module.sequences.pressure_recording_authoring import (
    group_recording_nodes, recording_edit_error, set_recording_stream, node_recording_selection,
)
from automation_module.sequences.pressure_plan_commands import (
    rewire_linear_pressure_plan,
)
from automation_module.sequences.pressure_plan_compiler import (
    build_plain_language_preview,
    load_pressure_plan_for_studio,
)
from automation_module.sequences.pressure_plan_document import (
    PressurePlanDocument,
)
from automation_module.sequences.pressure_plan_validator import (
    validate_pressure_plan_document,
)
from automation_module.sequences.pressure_workflow_authoring import (
    PressureWorkflowClipboard,
    copy_pressure_workflow_units,
    create_studio_group,
    delete_pressure_workflow_units,
    direct_parent_group_id,
    duplicate_pressure_workflow_units,
    group_descendant_node_ids,
    paste_pressure_workflow_units_after,
    phase_edit_locked,
    pressure_workflow_units_deletion_error,
    rename_studio_group,
    set_phase_edit_locked,
    set_studio_group_locked,
    studio_group,
    ungroup_studio_group,
    validate_pressure_workflow_studio_state,
)
from automation_module.sequences.pressure_workflow_editor_service import (
    PressureWorkflowEditorService,
)
from PySide6 import QtCore, QtGui, QtWidgets
from runtime_module.exclusive_application_mode import ExclusiveApplicationMode
from runtime_module.desktop_command_specs import pressure_workflow_command_spec
from ui_module.directory_memory import DirectoryKey, DirectoryMemoryService
from ui_module.pressure_channel_setup_dialog import PressureChannelSetupDialog
from ui_module.product_identity import application_icon
from ui_module.pressure_workflow_design_system import (
    DESIGN_TOKENS,
    PRESSURE_WORKFLOW_DARK,
    PRESSURE_WORKFLOW_LIGHT,
    PRESSURE_WORKFLOW_THEME_PALETTES,
    PressureWorkflowDesignTokens,
    pressure_workflow_design_tokens,
)
from ui_module.pressure_workflow_qt_icons import semantic_icon
from ui_module.pressure_workflow_qt_inspector import PressureWorkflowQtInspector
from ui_module.pressure_workflow_qt_view import (
    MAX_STUDIO_NODES,
    PressureWorkflowQtScene,
    PressureWorkflowQtView,
)
from ui_module.desktop_ui_controls import (
    ResponsiveColumn,
    install_responsive_columns,
)

MAX_UNDO_HISTORY = 100
LAST_PRESSURE_PLAN_DIRECTORY_KEY = "paths/last_pressure_plan_directory"
LAST_CHANNEL_CONFIGURATION_KEY = "channels/last_configuration_json"
STUDIO_THEME_KEY = "view/theme"


class WorkflowLowerTabBar(QtWidgets.QTabBar):
    """Paint lower-workbench labels against the complete native tab rectangle."""

    TAB_HEIGHT = 36
    MIN_TAB_WIDTH = 132

    def __init__(self, tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS) -> None:
        super().__init__()
        self.tokens = tokens
        self._problem_count = 0
        self.setObjectName("workflowLowerTabBar")
        self.setDrawBase(False)
        self.setExpanding(False)

    @property
    def problem_count(self) -> int:
        return self._problem_count

    def set_problem_count(self, count: int) -> None:
        self._problem_count = max(0, int(count))
        self.setTabText(1, f"Problems ({self._problem_count})")
        self.setAccessibleTabName(1, self.tabText(1))
        self.updateGeometry()
        self.update()

    def set_design_tokens(self, tokens: PressureWorkflowDesignTokens) -> None:
        self.tokens = tokens
        self.update()

    def tabSizeHint(self, index: int) -> QtCore.QSize:
        del index
        metrics = self.fontMetrics()
        width = max(
            self.MIN_TAB_WIDTH,
            metrics.horizontalAdvance("Preview") + 24,
            metrics.horizontalAdvance(f"Problems ({self._problem_count})") + 24,
        )
        return QtCore.QSize(width, self.TAB_HEIGHT)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtWidgets.QStylePainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        for index in range(self.count()):
            option = QtWidgets.QStyleOptionTab()
            self.initStyleOption(option, index)
            label = option.text
            option.text = ""
            painter.drawControl(
                QtWidgets.QStyle.ControlElement.CE_TabBarTabShape,
                option,
            )
            rect = self.tabRect(index)
            if index == self.currentIndex():
                colour = self.tokens.palette.accent
            elif index == 1 and self._problem_count > 0:
                colour = self.tokens.palette.danger
            else:
                colour = self.tokens.palette.text_muted
            font = QtGui.QFont(self.font())
            font.setBold(
                index == self.currentIndex() or (index == 1 and self._problem_count > 0)
            )
            painter.setFont(font)
            painter.setPen(QtGui.QColor(colour))
            painter.drawText(
                rect,
                QtCore.Qt.AlignmentFlag.AlignCenter,
                label,
            )


class SolidThemeSplitterHandle(QtWidgets.QSplitterHandle):
    """Paint a deterministic solid handle instead of a native dither grip."""

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation,
        parent: QtWidgets.QSplitter,
    ) -> None:
        super().__init__(orientation, parent)
        self._hovered = False
        self._pressed = False
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

    def _colour(self) -> QtGui.QColor:
        owner = self.splitter()
        tokens = getattr(owner, "design_tokens", None)
        palette = getattr(tokens, "palette", None)
        if palette is None:
            return QtGui.QColor("#5f6670")
        if self._pressed or self.hasFocus():
            return QtGui.QColor(palette.accent)
        if self._hovered:
            return QtGui.QColor(palette.border_hover)
        return QtGui.QColor(palette.border)

    @property
    def visual_line_thickness(self) -> int:
        return 8 if self._pressed or self._hovered or self.hasFocus() else 4

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        owner = self.splitter()
        tokens = getattr(owner, "design_tokens", None)
        palette = getattr(tokens, "palette", None)
        track = QtGui.QColor(
            getattr(palette, "app_background", "#1e1e1e")
        )
        painter.fillRect(self.rect(), track)
        thickness = self.visual_line_thickness
        if self.orientation() == QtCore.Qt.Orientation.Horizontal:
            left = (self.width() - thickness) // 2
            line = QtCore.QRect(left, 0, thickness, self.height())
        else:
            top = (self.height() - thickness) // 2
            line = QtCore.QRect(0, top, self.width(), thickness)
        painter.fillRect(line, self._colour())
        painter.end()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusOutEvent(event)


class SolidThemeSplitter(QtWidgets.QSplitter):
    """QSplitter whose handles cannot fall back to a platform grip texture."""

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation,
        design_tokens: PressureWorkflowDesignTokens,
    ) -> None:
        super().__init__(orientation)
        self.design_tokens = design_tokens
        self.setHandleWidth(12)

    def createHandle(self) -> QtWidgets.QSplitterHandle:
        return SolidThemeSplitterHandle(self.orientation(), self)

    def set_design_tokens(self, design_tokens: PressureWorkflowDesignTokens) -> None:
        self.design_tokens = design_tokens
        for index in range(1, self.count()):
            self.handle(index).update()


class ProblemTextDelegate(QtWidgets.QStyledItemDelegate):
    def sizeHint(self, option, index):
        width = max(60, cast(QtWidgets.QTreeWidget, self.parent()).columnWidth(index.column()) - 16)
        text = str(index.data() or '')
        metrics = QtGui.QFontMetrics(option.font)
        if index.column() == 0:
            return QtCore.QSize(metrics.horizontalAdvance('WARNING') + 24, metrics.height() + 12)
        rect = metrics.boundingRect(QtCore.QRect(0, 0, width, 100000), QtCore.Qt.TextFlag.TextWordWrap, text)
        return QtCore.QSize(width, max(metrics.height() + 12, rect.height() + 12))


class PressureWorkflowQtWindow(QtWidgets.QMainWindow):
    """Qt Widgets adapter over the existing Pressure Workflow domain model."""

    def __init__(
        self,
        *,
        document: PressurePlanDocument | None = None,
        acquire_lock: bool = True,
        settings: QtCore.QSettings | None = None,
        offer_initial_channel_setup: bool = True,
        theme_key: str | None = None,
    ) -> None:
        super().__init__()
        self.plan_edit_block_reason: Callable[[], str] = lambda: ""
        self._lock: ExclusiveApplicationMode | None = None
        if acquire_lock:
            lock = ExclusiveApplicationMode("pressure_workflow_studio")
            if not lock.acquire():
                raise RuntimeError(
                    "Pressure Workflow Studio cannot open while formal acquisition "
                    "or another Studio session is active."
                )
            self._lock = lock

        is_fresh_document = document is None
        self.document = document or PressurePlanDocument()
        self._channel_structure_lock = (
            self._channel_structure(self.document.channel_configuration()) if document is not None else None
        )
        self.editor = PressureWorkflowEditorService(self.document)
        self.document_path: Path | None = None
        self.selected_node_id = ""
        self.selected_node_ids: list[str] = []
        self.selected_group_ids: list[str] = []
        self.selection_anchor_node_id = ""
        self._history: list[dict[str, Any]] = []
        self._history_index = -1
        self._saved_state: dict[str, Any] | None = None
        self._header_baseline: dict[str, Any] = {}
        self._phase_clipboard: PressureWorkflowClipboard | None = None
        self.settings = settings if settings is not None else pressure_studio_settings()
        self.directory_memory = DirectoryMemoryService(self.settings)
        legacy_plan_directory = str(
            self.settings.value(LAST_PRESSURE_PLAN_DIRECTORY_KEY, "") or ""
        ).strip()
        if (
            legacy_plan_directory
            and not self.settings.contains("directories/pressure_template")
        ):
            self.directory_memory.remember(
                DirectoryKey.PRESSURE_TEMPLATE,
                legacy_plan_directory,
                selected_file=False,
            )
        requested_theme = str(
            theme_key
            if theme_key is not None
            else self.settings.value(STUDIO_THEME_KEY, PRESSURE_WORKFLOW_LIGHT)
        )
        if requested_theme not in PRESSURE_WORKFLOW_THEME_PALETTES:
            requested_theme = PRESSURE_WORKFLOW_LIGHT
        self.theme_key = requested_theme
        self.design_tokens = pressure_workflow_design_tokens(self.theme_key)

        self.setWindowTitle("Untitled[*] — Dataset Builder Pressure Workflow Studio")
        self.setWindowIcon(application_icon('studio'))
        self.resize(1320, 800)
        self.setMinimumSize(980, 640)
        self._build_actions()
        self._build_menu_bar()
        self._build_toolbar()
        self._build_content()
        self._apply_style()
        self._replace_document(self.document, remember=True)
        self._mark_saved()
        application = QtWidgets.QApplication.instance()
        if isinstance(application, QtWidgets.QApplication):
            application.focusChanged.connect(self._on_focus_changed)
        if is_fresh_document and offer_initial_channel_setup:
            QtCore.QTimer.singleShot(0, self._offer_initial_channel_setup)

    def _standard_icon(self, name: str) -> QtGui.QIcon:
        return semantic_icon(name, self.design_tokens.palette.text_secondary)

    def _action(
        self,
        action_id: str,
        label: str,
        callback: Callable[[], object],
        *,
        icon: str,
    ) -> QtGui.QAction:
        self._action_icon_names[action_id] = icon
        action = QtGui.QAction(self._standard_icon(icon), label, self)
        action.triggered.connect(callback)
        command_spec = pressure_workflow_command_spec(action_id)
        if command_spec is not None and command_spec.default_bindings:
            action.setShortcuts(
                [QtGui.QKeySequence(item) for item in command_spec.default_bindings]
            )
            action.setShortcutContext(
                QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut
            )
        self.actions_by_id[action_id] = action
        return action

    def _build_actions(self) -> None:
        self.actions_by_id: dict[str, QtGui.QAction] = {}
        self._action_icon_names: dict[str, str] = {}
        self._action("new", "New", self.new_document, icon="new")
        self._action("open", "Open", self.open_document, icon="open")
        self._action("save", "Save", self.save_document, icon="save")
        self._action(
            "save_as",
            "Save As…",
            self.save_document_as,
            icon="save",
        )
        self._action(
            "export",
            "Export schema v3",
            self.export_compiled,
            icon="export",
        )
        self._action("close", "Close", self.close, icon="close")
        self._action("undo", "Undo", self.undo_or_field, icon="undo")
        self._action("redo", "Redo", self.redo_or_field, icon="redo")
        self._action("cut", "Cut", self.cut_or_field, icon="cut")
        self._action("copy", "Copy", self.copy_or_field, icon="copy")
        self._action(
            "paste",
            "Paste after",
            self.paste_or_field,
            icon="paste",
        )
        self._action(
            "duplicate",
            "Duplicate",
            self.duplicate_selected,
            icon="duplicate",
        )
        self._action("add", "Add phase", self.add_phase, icon="add")
        self._action("import_llm", "Import LLM draft…", self.import_llm_draft, icon="open")
        self._action("pressure_review", "Pressure review…", self.edit_pressure_review, icon="validate")
        for kind, label in (("startup", "Startup scan…"), ("staircase", "Staircase…"),
                            ("hysteresis", "Closed hysteresis…"), ("planned_return", "Planned return…")):
            self._action("generate_" + kind, label,
                         lambda _checked=False, value=kind: self.generate_workflow(value), icon="add")
        self._action(
            "select_all", "Select All", self.select_all_or_field, icon="select_all"
        )
        self._action("deselect", "Deselect All", self.clear_selection, icon="deselect")
        self._action(
            "select_previous",
            "Select Previous Phase",
            lambda: self.select_adjacent_phase(-1),
            icon="left",
        )
        self._action(
            "select_next",
            "Select Next Phase",
            lambda: self.select_adjacent_phase(1),
            icon="right",
        )
        self._action("group", "Group Selection", self.group_selected, icon="group")
        self._action("ungroup", "Ungroup", self.ungroup_selected_group, icon="ungroup")
        self._action(
            "rename_group", "Rename Group", self.rename_selected_group, icon="group"
        )
        self._action(
            "toggle_lock", "Toggle Lock", self.toggle_selected_lock, icon="lock"
        )
        self._action(
            "delete",
            "Delete selected",
            self.delete_or_field,
            icon="delete",
        )
        self._action(
            "left",
            "Move left",
            lambda: self.move_selected(-1),
            icon="left",
        )
        self._action(
            "right",
            "Move right",
            lambda: self.move_selected(1),
            icon="right",
        )
        self._action(
            "validate",
            "Check workflow",
            self.validate_and_show,
            icon="validate",
        )
        self._action(
            "zoom_in",
            "Zoom in",
            lambda: self.set_zoom(self.view.zoom_scale + 0.1),
            icon="zoom_in",
        )
        self._action(
            "zoom_out",
            "Zoom out",
            lambda: self.set_zoom(self.view.zoom_scale - 0.1),
            icon="zoom_out",
        )
        self._action(
            "zoom_reset",
            "Zoom to 100%",
            lambda: self.set_zoom(1.0),
            icon="zoom_reset",
        )
        self._action(
            "fit_workflow", "Fit Workflow", self.fit_workflow, icon="fit_workflow"
        )
        self._action(
            "fit_selection", "Fit Selection", self.fit_selection, icon="fit_selection"
        )
        self._action(
            "channels",
            "Configure channels…",
            self.configure_channels,
            icon="channels",
        )
        self._action(
            "load_channel_profile",
            "Load channel profile…",
            self.load_channel_settings_profile,
            icon="open",
        )
        self._action(
            "save_channel_profile",
            "Save channel profile…",
            self.save_channel_settings_profile,
            icon="save",
        )
        self.theme_group = QtGui.QActionGroup(self)
        self.theme_group.setExclusive(True)
        for key in (PRESSURE_WORKFLOW_LIGHT, PRESSURE_WORKFLOW_DARK):
            palette = PRESSURE_WORKFLOW_THEME_PALETTES[key]
            action_id = f"theme_{key}"
            action = QtGui.QAction(palette.label, self)
            action.setCheckable(True)
            action.setChecked(key == self.theme_key)
            action.triggered.connect(
                lambda checked=False, value=key: self.set_theme(value)
            )
            self.theme_group.addAction(action)
            self.actions_by_id[action_id] = action

    def _build_menu_bar(self) -> None:
        menu_bar = self.menuBar()
        groups = (
            (
                "File",
                (("new", "open", "save", "save_as"), ("export",), ("close",)),
            ),
            (
                "Edit",
                (
                    ("undo", "redo"),
                    ("cut", "copy", "paste", "duplicate"),
                    ("select_all", "deselect", "select_previous", "select_next"),
                    ("group", "ungroup", "rename_group", "toggle_lock"),
                ),
            ),
            ("Phase", (("add", "delete"), ("left", "right"))),
            (
                "Workflow",
                (
                    ("validate",),
                    ("channels", "load_channel_profile", "save_channel_profile"),
                ),
            ),
            (
                "View",
                (
                    ("zoom_in", "zoom_out", "zoom_reset"),
                    ("fit_workflow", "fit_selection"),
                    ("theme_light", "theme_dark"),
                ),
            ),
        )
        for label, sections in groups:
            menu = menu_bar.addMenu(label)
            assert menu is not None
            if label == "Workflow":
                generated = menu.addMenu("Generate…")
                for kind in ("startup", "staircase", "hysteresis", "planned_return"):
                    generated.addAction(self.actions_by_id["generate_" + kind])
                generated.addSeparator()
                generated.addAction(self.actions_by_id["import_llm"])
                menu.addAction(self.actions_by_id["pressure_review"])
            for index, section in enumerate(sections):
                if index:
                    menu.addSeparator()
                for action_id in section:
                    menu.addAction(self.actions_by_id[action_id])

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("Workflow tools")
        toolbar.setObjectName("workflowToolbar")
        toolbar.setMovable(False)
        toolbar.setIconSize(QtCore.QSize(20, 20))
        toolbar.addAction(self.actions_by_id["channels"])
        self.template_settings_action = QtGui.QAction("Template settings", self)
        self.template_settings_action.setCheckable(True)
        self.template_settings_action.toggled.connect(lambda shown: self.template_settings.setVisible(shown))
        toolbar.addAction(self.template_settings_action)
        action = QtGui.QAction('Save liquid-path copy…', self)
        action.setObjectName('saveLiquidPathCopy')
        action.triggered.connect(self.save_liquid_path_copy)
        for menu_action in self.menuBar().actions():
            if menu_action.text() == "File":
                cast(QtWidgets.QMenu, menu_action.menu()).addAction(action)
                break

        toolbar.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        cast(QtWidgets.QToolButton, toolbar.widgetForAction(self.actions_by_id["channels"])).setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        # New/Open/Save intentionally remain menu/shortcut only.
        groups = (
            ("undo", "redo"),
            ("add", "delete"),
            ("validate",),
        )
        for group_index, action_ids in enumerate(groups):
            toolbar.addSeparator()
            for action_id in action_ids:
                toolbar.addAction(self.actions_by_id[action_id])
                button = cast(QtWidgets.QToolButton, toolbar.widgetForAction(self.actions_by_id[action_id]))
                button.setToolTip(self.actions_by_id[action_id].text())
                if action_id == "validate":
                    button.setObjectName('workflowCheckCommand')
                    button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
                    button.setToolTip('Check the current workflow and review any problems')
                if action_id == "add":
                    menu = QtWidgets.QMenu('Generate', toolbar)
                    for kind in ("startup", "staircase", "hysteresis", "planned_return"):
                        menu.addAction(self.actions_by_id["generate_" + kind])
                    menu.addSeparator()
                    menu.addAction(self.actions_by_id["import_llm"])
                    action = QtGui.QAction('Generate…', self)
                    action.setMenu(menu)
                    toolbar.addAction(action)
                    button = cast(QtWidgets.QToolButton, toolbar.widgetForAction(action))
                    button.setObjectName('workflowGenerate')
                    button.setProperty('workflowMenu', True)
                    button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        for label, action_ids in (
            ('Arrange', ('left', 'right', 'group', 'ungroup', 'toggle_lock')),
            ('Zoom', ('zoom_in', 'zoom_out', 'zoom_reset', 'fit_workflow', 'fit_selection')),
        ):
            menu = QtWidgets.QMenu(label, toolbar)
            for action_id in action_ids:
                menu.addAction(self.actions_by_id[action_id])
            # A regular QAction also exposes this menu in Qt's narrow-toolbar overflow.
            action = QtGui.QAction(label, self)
            action.setMenu(menu)
            toolbar.addAction(action)
            toolbar.widgetForAction(action).setProperty('workflowMenu', True)
            cast(QtWidgets.QToolButton, toolbar.widgetForAction(action)).setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        extension = toolbar.findChild(QtWidgets.QToolButton, 'qt_toolbar_ext_button')
        if extension is not None:
            extension.setIconSize(QtCore.QSize(12, 12))
            extension.setToolTip('More workflow commands')

    def save_liquid_path_copy(self) -> None:
        if not self._allow_plan_edit() or not self._resolve_pending_ui_changes("saving a liquid-path template"):
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setObjectName('liquidTemplateExportDialog')
        dialog.setWindowTitle('Save independent liquid-path template')
        layout = QtWidgets.QVBoxLayout(dialog)
        note = QtWidgets.QLabel('This creates a separate fixed-time preparation template. It does not change the production document. '
                               'Steps are preparation only, without scientific points or manual step boundaries. Normal completion retains pressure for production.')
        note.setWordWrap(True)
        layout.addWidget(note)
        applicability = QtWidgets.QLineEdit()
        applicability.setObjectName('liquidTemplateApplicability')
        applicability.setPlaceholderText('Required: platform, chip and starting fluid-path conditions')
        applicability.setText(str((self.document.metadata.get('liquid_path_template') or {}).get('applicability') or ''))
        layout.addWidget(applicability)
        timing = QtWidgets.QComboBox()
        timing.setObjectName('liquidTemplateTiming')
        timing.addItem('Fixed duration after valid pressure readiness', 'from_pressure_ready')
        timing.addItem('Legacy: from pressure command (includes pressure rise)', 'from_command')
        layout.addWidget(timing)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(600, 210)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        try:
            if not applicability.text().strip() or not timing.currentData():
                raise ValueError('Applicability and timing convention are required')
            candidate = PressurePlanDocument.from_dict(self.document.to_dict())
            plan = PressureWorkflowEditorService(candidate).compile()
            if not plan.steps or any(step.mode != 'custom' or step.completion_policy != 'fixed_duration'
                                     or not step.condition_duration_sec for step in plan.steps):
                raise ValueError('Use explicit fixed-time custom steps; dynamic or count-based templates cannot be exported for liquid setup')
            plan.metadata.pop('workflow_execution_contract', None)
            plan.metadata.pop('automatic_liquid_path', None)
            plan.metadata['liquid_path_template'] = dict(version=1, timer_origin=timing.currentData(), applicability=applicability.text().strip())
            for step in plan.steps:
                step.metadata['recording_scope'] = 'initialization'
                step.requires_operator_confirmation = False
                step.step_purpose = 'conditioning'
                step.acquisition_policy = 'evidence_only'
                step.status = 'pending'
            from application_module.liquid_path_chain import liquid_steps
            configuration = candidate.channel_configuration()
            mapping = {channel.channel_id: index for index, channel in enumerate(configuration.channels)}
            def validate(name, value):
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f'Invalid pressure for {name}')
            liquid_steps(plan, mapping, validate)
            root = Path(str(self.settings.value('directories/pressure_template'))) / 'liquid_path'
            root.mkdir(parents=True, exist_ok=True)
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save liquid-path template', str(root / 'liquid_path.json'), 'Pressure template (*.json)')
            if path:
                plan.save_json(path)
                self.statusBar().showMessage(f'Independent liquid-path template saved: {path}')
        except (OSError, TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, 'Liquid-path template not saved', str(exc))

    def _build_content(self) -> None:
        central = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(8)

        header = QtWidgets.QFrame()
        header.setObjectName("planHeader")
        header_layout = QtWidgets.QVBoxLayout(header)
        header_layout.setSpacing(8)
        top_row = QtWidgets.QHBoxLayout()
        self.title_edit = self._header_field(top_row, "TEMPLATE NAME", 260)
        self.title_edit.textChanged.connect(self._update_dirty_state)
        self.title_edit.textChanged.connect(self._refresh_action_states)
        self.basis_host = QtWidgets.QWidget()
        self.basis_layout = QtWidgets.QGridLayout(self.basis_host)
        self.basis_layout.setContentsMargins(0, 0, 0, 0)
        self.basis_layout.setSpacing(8)
        self.basis_edits: dict[str, QtWidgets.QLineEdit] = {}
        self.basis_hosts: list[QtWidgets.QWidget] = []
        self.default_edits: dict[str, QtWidgets.QLineEdit] = {}
        self.defaults_host = QtWidgets.QWidget()
        self.defaults_layout = QtWidgets.QFormLayout(self.defaults_host)
        self.defaults_layout.setContentsMargins(0, 0, 0, 0)
        self.defaults_layout.addRow(QtWidgets.QLabel("Initial targets for new steps only (mbar)."))
        self._basis_columns = 0
        self.apply_header_button = QtWidgets.QPushButton("Apply settings")
        self.apply_header_button.clicked.connect(self.apply_plan_header)
        top_row.addWidget(self.apply_header_button)
        header_layout.addLayout(top_row)
        self.settings_tabs = QtWidgets.QTabWidget()
        self.settings_tabs.setObjectName('workflowSettingsTabs')
        self.settings_tabs.addTab(self.defaults_host, "New-step defaults")
        run_settings = QtWidgets.QWidget()
        run_layout = QtWidgets.QVBoxLayout(run_settings)
        run_layout.setContentsMargins(0, 0, 0, 0)
        run_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        run_layout.setSpacing(6)
        run_layout.addWidget(self.basis_host)
        self.run_policy_label = QtWidgets.QLabel(
            "Startup / group returns: see the stored targets on the flow diagram. Controlled end: confirmed run basis. "
            "Before confirmation, the Live fallback policy applies. Emergency stop and device faults use their own stop policy.\n"
            "Queue: verify the next run basis, or an explicitly declared final-target handoff. No pressure change is inserted."
        )
        self.run_policy_label.setWordWrap(True)
        run_layout.addWidget(self.run_policy_label)
        self.settings_tabs.addTab(run_settings, "Run behavior")
        review_button = QtWidgets.QPushButton("Pressure review…")
        review_button.clicked.connect(self.edit_pressure_review)
        run_layout.addWidget(review_button)
        header_layout.addWidget(self.settings_tabs)
        self.template_settings = header
        header.hide()
        outer.addWidget(header)

        self.content_splitter = SolidThemeSplitter(
            QtCore.Qt.Orientation.Horizontal,
            self.design_tokens,
        )
        content = self.content_splitter
        self.lower_splitter = SolidThemeSplitter(
            QtCore.Qt.Orientation.Vertical,
            self.design_tokens,
        )
        left = self.lower_splitter
        self.scene = PressureWorkflowQtScene(
            on_phase_select=self.select_node,
            on_phase_context=self._show_phase_context_menu,
            on_phase_lock_toggle=self.toggle_phase_lock,
            on_phase_recording_toggle=self.toggle_phase_recording,
            on_group_select=self.select_group,
            on_group_context=self._show_group_context_menu,
            on_group_lock_toggle=self.toggle_group_lock,
            tokens=self.design_tokens,
        )
        self.view = PressureWorkflowQtView(self.scene)
        self.view.zoomChanged.connect(self._update_zoom_status)
        self.view.blankClicked.connect(self.clear_selection)
        left.addWidget(self.view)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setObjectName("workflowPreview")
        self.problems = QtWidgets.QTreeWidget()
        self.problems.setObjectName("workflowProblems")
        self.problems.setHeaderLabels(["Severity", "Location", "Problem"])
        self.problems.setRootIsDecorated(False)
        self.problems.setWordWrap(True)
        self.problems.setTextElideMode(QtCore.Qt.TextElideMode.ElideNone)
        self.problems.setUniformRowHeights(False)
        self.problems.setItemDelegate(ProblemTextDelegate(self.problems))
        header = self.problems.header()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1, 180)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.sectionResized.connect(lambda *_: self.problems.doItemsLayout())
        self.problems.itemActivated.connect(self._activate_problem)
        self.problems.itemDoubleClicked.connect(self._activate_problem)
        self.lower_tabs = QtWidgets.QTabWidget()
        self.lower_tab_bar = WorkflowLowerTabBar(self.design_tokens)
        self.lower_tabs.setTabBar(self.lower_tab_bar)
        self.lower_tabs.setObjectName("workflowLowerTabs")
        self.lower_tabs.setMinimumHeight(100)
        self.lower_tabs.addTab(self.preview, "Preview")
        self.lower_tabs.addTab(self.problems, "Problems (0)")
        self.lower_tab_bar.setAccessibleTabName(0, "Preview")
        self.lower_tab_bar.setAccessibleTabName(1, "Problems (0)")
        left.addWidget(self.lower_tabs)
        left.setCollapsible(1, True)
        left.setStretchFactor(0, 3)
        left.setStretchFactor(1, 1)
        self.inspector = PressureWorkflowQtInspector()
        self.inspector.applyRequested.connect(self.apply_node_patch)
        self.inspector.pendingChanged.connect(self._update_dirty_state)
        self.inspector.pendingChanged.connect(self._refresh_action_states)
        content.addWidget(left)
        content.addWidget(self.inspector)
        content.setStretchFactor(0, 4)
        content.setStretchFactor(1, 1)
        content.setCollapsible(1, False)
        content.setSizes([1040, 380])
        outer.addWidget(content, 1)
        self.setCentralWidget(central)
        self._build_status_bar()
        self._sync_details_buttons()
        self.statusBar().showMessage("Ready", 3000)

    def _header_field(
        self,
        layout: QtWidgets.QHBoxLayout,
        label: str,
        width: int,
    ) -> QtWidgets.QLineEdit:
        box = QtWidgets.QVBoxLayout()
        caption = QtWidgets.QLabel(label)
        caption.setObjectName("headerFieldLabel")
        edit = QtWidgets.QLineEdit()
        edit.setMinimumWidth(min(180, int(width)))
        edit.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        box.addWidget(caption)
        box.addWidget(edit)
        layout.addLayout(box, 1)
        return edit

    def _refresh_channel_controls(self) -> None:
        while self.basis_layout.count():
            item = self.basis_layout.takeAt(0)
            if item is None:
                break
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.basis_edits = {}
        self.basis_hosts = []
        while self.defaults_layout.rowCount() > 1:
            self.defaults_layout.removeRow(1)
        self.default_edits = {}
        configuration = self.document.channel_configuration()
        self.actions_by_id["channels"].setText(f"Channels: {len(configuration.channels)}…")
        basis = self.document.basis_pressures()
        defaults = self.editor.new_phase_defaults()
        for channel in configuration.channels:
            default_edit = QtWidgets.QLineEdit(str(defaults[channel.channel_id]))
            self.defaults_layout.addRow(channel.display_name + " (mbar)", default_edit)
            self.default_edits[channel.channel_id] = default_edit
            default_edit.textChanged.connect(self._update_dirty_state)
            default_edit.textChanged.connect(self._refresh_action_states)
            host = QtWidgets.QWidget()
            box = QtWidgets.QVBoxLayout(host)
            box.setContentsMargins(0, 0, 0, 0)
            caption = QtWidgets.QLabel(f"RUN BASIS — {channel.display_name.upper()} (mbar)")
            caption.setObjectName("headerFieldLabel")
            edit = QtWidgets.QLineEdit(str(basis[channel.channel_id]))
            edit.setMinimumWidth(132)
            edit.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )
            edit.setStyleSheet(
                f"QLineEdit {{ border-left: 4px solid {channel.color}; }}"
            )
            box.addWidget(caption)
            box.addWidget(edit)
            host.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )
            self.basis_hosts.append(host)
            self.basis_edits[channel.channel_id] = edit
            edit.textChanged.connect(self._update_dirty_state)
            edit.textChanged.connect(self._refresh_action_states)
        self._reflow_basis_controls(force=True)
        self.inspector.set_channel_configuration(configuration)
        self._reset_header_baseline()

    def _reflow_basis_controls(self, *, force: bool = False) -> None:
        columns = 2 if self.basis_host.width() >= 620 else 1
        if not force and columns == self._basis_columns:
            return
        while self.basis_layout.count():
            self.basis_layout.takeAt(0)
        for index, host in enumerate(self.basis_hosts):
            self.basis_layout.addWidget(host, index // columns, index % columns)
        for column in range(columns):
            self.basis_layout.setColumnStretch(column, 1)
        self._basis_columns = columns

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "basis_host"):
            QtCore.QTimer.singleShot(0, self._reflow_basis_controls)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if not getattr(self, '_initial_details_sized', False):
            self._initial_details_sized = True
            self._show_details(0)

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        self.details_buttons = []
        for index, label in enumerate(("Preview", "Problems (0)")):
            button = QtWidgets.QToolButton()
            button.setText(label)
            button.setCheckable(True)
            button.clicked.connect(lambda checked, tab=index: self._show_details(tab, checked))
            bar.addPermanentWidget(button)
            self.details_buttons.append(button)
        self.lower_tabs.currentChanged.connect(self._sync_details_buttons)
        self.file_status = QtWidgets.QLabel()
        self.selection_status = QtWidgets.QLabel()
        self.validation_status = QtWidgets.QLabel()
        self.zoom_status = QtWidgets.QLabel("Zoom 100%")
        self.runtime_status = QtWidgets.QLabel()
        for widget in (
            self.file_status,
            self.selection_status,
            self.validation_status,
            self.zoom_status,
            self.runtime_status,
        ):
            widget.setObjectName("persistentStatus")
            bar.addPermanentWidget(widget)

    def _show_details(self, index: int, shown: bool = True) -> None:
        self.lower_tabs.setCurrentIndex(index)
        self.lower_tabs.setVisible(shown)
        if shown:
            height = max(140, min(260, self.lower_splitter.height() // 3))
            self.lower_splitter.setSizes([self.lower_splitter.height() - height, height])
        self._sync_details_buttons()

    def validate_and_show(self) -> None:
        if not self._resolve_pending_ui_changes("checking the workflow"):
            return
        self.refresh_preview()
        rows = [row for i in range(self.problems.topLevelItemCount()) if (row := self.problems.topLevelItem(i)) is not None]
        errors = [row for row in rows if row.text(0).upper() == 'ERROR']
        warnings = [row for row in rows if row.text(0).upper() == 'WARNING']
        dialog = QtWidgets.QMessageBox(self)
        dialog.setObjectName('workflowCheckResult')
        dialog.setWindowTitle('Check workflow')
        dialog.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok)
        if errors:
            dialog.setIcon(QtWidgets.QMessageBox.Icon.Critical)
            dialog.setText('Workflow errors found')
            dialog.setInformativeText(
                f'{len(errors)} error(s), {len(warnings)} warning(s).\n'
                'Correct the errors and check again. Problems will open at the first error.')
        elif warnings:
            dialog.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            dialog.setText('Workflow has warnings')
            dialog.setInformativeText(
                f'No template errors; {len(warnings)} warning(s). Review them in Problems.\n'
                'Device preparation and run admission checks are still required before running.')
        else:
            dialog.setIcon(QtWidgets.QMessageBox.Icon.Information)
            dialog.setText('Workflow check passed')
            dialog.setInformativeText(
                'No template errors were found. You can save this workflow.\n'
                'Device preparation and run admission checks are still required before running.')
        if errors or warnings:
            dialog.setDetailedText('\n'.join(row.text(2) for row in errors + warnings))
        pressure_ack = None
        if warnings and not errors and any(row.data(1, QtCore.Qt.ItemDataRole.UserRole) == 'pressure_outside_expected_range' for row in warnings):
            pressure_ack = dialog.addButton('Acknowledge pressure warnings', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        dialog.exec()
        if pressure_ack is not None and dialog.clickedButton() is pressure_ack:
            from automation_module.sequences.pressure_review import review_pressures
            self._pressure_review_ack = review_pressures(self.document)['review_token']
            self.preview.appendPlainText('Pressure warnings reviewed for these targets and ranges.')
            self._show_status('Pressure warnings reviewed. Device safety and run admission checks remain required.')
        self._show_details(1 if errors or warnings else 0)
        target = next(iter(errors or warnings), None)
        if target is not None:
            self.problems.setCurrentItem(target)
            self.problems.scrollToItem(target)
            self._activate_problem(target, 0)

    def _sync_details_buttons(self, *_args) -> None:
        for index, button in enumerate(self.details_buttons):
            button.setChecked(not self.lower_tabs.isHidden() and self.lower_tabs.currentIndex() == index)

    def _show_status(self, message: str, timeout_ms: int = 5000) -> None:
        self.statusBar().showMessage(message, timeout_ms)

    def _update_zoom_status(self, value: int) -> None:
        self.zoom_status.setText(f"Zoom {value}%")
        if hasattr(self, "actions_by_id") and hasattr(self, "scene"):
            self._refresh_action_states()

    def _update_persistent_status(self) -> None:
        name = self.document_path.name if self.document_path is not None else "Untitled"
        self.file_status.setText(f"{name}{' *' if self.isWindowModified() else ''}")
        count = len(self.selected_node_ids) + len(self.selected_group_ids)
        self.selection_status.setText(f"Selected {count}")
        reason = self.editor.runtime_block_reason()
        self.runtime_status.setText(
            "Runtime: compatible" if not reason else "Runtime: authoring only"
        )
        self.runtime_status.setToolTip(reason)

    def configure_channels(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("configuring pressure channels"):
            return
        dialog = PressureChannelSetupDialog(
            self.document.channel_configuration(), self,
            structure_locked=self._channel_structure_lock is not None,
        )
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted or not self._allow_plan_edit():
            return
        try:
            self._apply_channel_configuration(dialog.configuration())
        except (TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Channel setup failed", str(exc))
            return
        self._refresh_channel_controls()
        self._remember_state()
        self._render()
        self._remember_channel_configuration(self.document.channel_configuration())
        reason = self.editor.runtime_block_reason()
        self.statusBar().showMessage(
            reason
            or "Channel configuration is compatible with the installed pump adapter"
        )

    def load_channel_settings_profile(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("loading a channel profile"):
            return
        selected, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Load pressure-channel profile",
            self.directory_memory.start_path(DirectoryKey.PRESSURE_CHANNEL_PROFILE),
            "Pressure channel profile (*.json)",
        )
        if not selected or not self._allow_plan_edit():
            return
        try:
            self._apply_channel_configuration(load_channel_profile(selected))
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            QtWidgets.QMessageBox.critical(self, "Profile load failed", str(exc))
            return
        self._refresh_channel_controls()
        self._remember_state()
        self._render()
        self._remember_channel_configuration(self.document.channel_configuration())
        self.directory_memory.remember(
            DirectoryKey.PRESSURE_CHANNEL_PROFILE,
            selected,
            selected_file=True,
        )
        self.statusBar().showMessage(f"Loaded channel profile: {selected}")

    def save_channel_settings_profile(self) -> None:
        if not self._allow_plan_edit():
            return
        selected, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save pressure-channel profile",
            self.directory_memory.start_path(DirectoryKey.PRESSURE_CHANNEL_PROFILE),
            "Pressure channel profile (*.json)",
        )
        if not selected or not self._allow_plan_edit():
            return
        try:
            save_channel_profile(selected, self.document.channel_configuration())
        except (OSError, TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Profile save failed", str(exc))
            return
        self.statusBar().showMessage(f"Saved channel profile: {selected}")
        self.directory_memory.remember(
            DirectoryKey.PRESSURE_CHANNEL_PROFILE,
            selected,
            selected_file=True,
        )

    def refresh_theme_admission(self) -> str:
        getter = getattr(self, 'theme_change_block_reason', None)
        reason = getter() if getter else ''
        for key in (PRESSURE_WORKFLOW_LIGHT, PRESSURE_WORKFLOW_DARK):
            action = self.actions_by_id.get(f'theme_{key}')
            if action is not None:
                action.setEnabled(not reason)
                action.setToolTip(reason)
        return reason

    def set_theme(self, theme_key: str, *, remember: bool = True) -> None:
        """Apply one complete Studio theme without touching document semantics."""

        if theme_key not in PRESSURE_WORKFLOW_THEME_PALETTES:
            raise ValueError(f"unknown Pressure Workflow theme: {theme_key}")
        if self.refresh_theme_admission():
            for key in (PRESSURE_WORKFLOW_LIGHT, PRESSURE_WORKFLOW_DARK):
                action = self.actions_by_id.get(f'theme_{key}')
                if action is not None:
                    action.setChecked(key == self.theme_key)
            return
        self.theme_key = str(theme_key)
        self.design_tokens = pressure_workflow_design_tokens(self.theme_key)
        if remember:
            self.settings.setValue(STUDIO_THEME_KEY, self.theme_key)
        if hasattr(self, "scene"):
            self.scene.set_design_tokens(self.design_tokens)
        if hasattr(self, "view"):
            self.view.set_design_tokens(self.design_tokens)
        if hasattr(self, "lower_tab_bar"):
            self.lower_tab_bar.set_design_tokens(self.design_tokens)
        for splitter_name in ("content_splitter", "lower_splitter"):
            splitter = getattr(self, splitter_name, None)
            if isinstance(splitter, SolidThemeSplitter):
                splitter.set_design_tokens(self.design_tokens)
        for action_id, icon_name in self._action_icon_names.items():
            self.actions_by_id[action_id].setIcon(self._standard_icon(icon_name))
        for key in (PRESSURE_WORKFLOW_LIGHT, PRESSURE_WORKFLOW_DARK):
            action = self.actions_by_id.get(f"theme_{key}")
            if action is not None:
                action.setChecked(key == self.theme_key)
        self._apply_style()
        if hasattr(self, "document") and hasattr(self, "scene"):
            self._render()

    def _apply_style(self) -> None:
        palette = self.design_tokens.palette
        mono = self.design_tokens.typography.mono_family
        font_scale = float(getattr(self.window(), "font_scale", 1.0))
        self.setStyleSheet(
            f"""
            QWidget {{ background: transparent; color: {palette.text_primary}; }}
            QMainWindow, QDialog {{
                background: {palette.app_background}; color: {palette.text_primary};
            }}
            QLabel, QCheckBox {{ background: transparent; }}
            QFrame#planHeader {{ background: {palette.app_background}; border: 1px solid {palette.border}; border-radius: 8px; }}
            QWidget#workflowInspector {{
                background: {palette.app_background}; border-left: 1px solid {palette.border};
            }}
            QLabel#studioTitle {{ font-size: {round(17 * font_scale)}px; font-weight: 700; letter-spacing: 1px; }}
            QLabel#studioSubtitle, QLabel#headerFieldLabel {{ color: {palette.text_muted}; font-size: {round(10 * font_scale)}px; }}
            QLabel#inspectorHeading {{ font-size: {round(14 * font_scale)}px; font-weight: 700; letter-spacing: 1px; }}
            QLabel#inspectorInstruction {{ color: {palette.text_secondary}; font-size: {round(11 * font_scale)}px; }}
            QLineEdit, QComboBox, QPlainTextEdit, QTextEdit {{
                background: {palette.control}; color: {palette.text_primary};
                border: 1px solid {palette.border}; border-radius: 4px; padding: 5px;
                selection-background-color: {palette.surface_selected};
                selection-color: {palette.text_primary};
            }}
            QPlainTextEdit[readOnly="true"], QTextEdit[readOnly="true"] {{
                background: {palette.editor}; color: {palette.text_secondary};
            }}
            QLineEdit:disabled, QComboBox:disabled,
            QPlainTextEdit:disabled, QTextEdit:disabled {{
                background: {palette.control}; color: {palette.text_disabled};
                border-color: {palette.border};
            }}
            QLineEdit:focus, QComboBox:focus,
            QPlainTextEdit:focus, QTextEdit:focus {{
                border: 2px solid {palette.accent}; padding: 4px;
            }}
            QComboBox::drop-down {{
                background: transparent; border: none;
                border-left: 1px solid {palette.border}; width: 18px;
            }}
            QComboBox QAbstractItemView {{
                background: {palette.surface_raised}; color: {palette.text_primary};
                border: 1px solid {palette.border_hover};
                selection-background-color: {palette.surface_selected};
                selection-color: {palette.text_primary}; outline: none;
            }}
            QComboBox#workflowCompletion {{ combobox-popup: 0; }}
            QComboBox#workflowCompletion QAbstractItemView::item {{
                padding: 4px 6px;
            }}
            QComboBox#workflowCompletion QAbstractItemView::item:enabled {{
                color: {palette.text_primary};
            }}
            QComboBox#workflowCompletion QAbstractItemView::item:disabled {{
                color: {palette.text_disabled}; background: {palette.surface_raised};
            }}
            QComboBox#workflowCompletion QAbstractItemView::item:disabled:selected,
            QComboBox#workflowCompletion QAbstractItemView::item:disabled:hover {{
                color: {palette.text_disabled}; background: {palette.surface_raised};
            }}
            QCheckBox::indicator {{
                width: 15px; height: 15px; background: {palette.control};
                border: 1px solid {palette.border_hover};
            }}
            QCheckBox::indicator:checked {{
                background: {palette.accent}; border-color: {palette.accent};
            }}
            QCheckBox::indicator:disabled {{
                background: {palette.control_disabled}; border-color: {palette.border};
            }}
            QTabWidget#workflowLowerTabs::pane {{
                background: {palette.editor}; border: 1px solid {palette.border}; border-radius: 0px;
                margin: 0px; padding: 0px;
            }}
            QPlainTextEdit#workflowPreview, QTreeWidget#workflowProblems {{
                background: {palette.editor}; color: {palette.text_primary};
                border: none; border-radius: 0px; margin: 0px; padding: 0px;
            }}
            QPlainTextEdit#workflowPreview {{ font-family: "{mono}"; color: {palette.text_secondary}; }}
            QPushButton {{
                background: {palette.control}; color: {palette.text_primary};
                border: 1px solid {palette.border}; border-radius: 4px; padding: 6px 10px;
            }}
            QPushButton:hover {{ border-color: {palette.accent}; background: {palette.surface_hover}; }}
            QPushButton:focus {{ border: 2px solid {palette.accent}; }}
            QPushButton:pressed {{ background: {palette.surface_selected}; }}
            QPushButton:disabled, QToolButton:disabled {{
                color: {palette.text_disabled}; background: {palette.control};
                border-color: {palette.border};
            }}
            QToolBar QToolButton:disabled {{ background: transparent; border: none; }}
            QMenuBar {{ background: {palette.surface}; color: {palette.text_primary}; }}
            QMenuBar::item:selected {{ background: {palette.surface_hover}; }}
            QToolBar {{ background: {palette.surface}; border-bottom: 1px solid {palette.border}; spacing: 4px; padding: 4px; }}
            QToolButton {{ background: transparent; color: {palette.text_primary}; padding: 3px 5px; border: 1px solid transparent; border-radius: 3px; }}
            QToolBar QToolButton {{ padding: 6px 8px; }}
            QToolButton#qt_toolbar_ext_button {{ padding: 0px; }}
            QToolBar QToolButton[workflowMenu="true"] {{ padding-right: 24px; }}
            QToolBar QToolButton::menu-indicator {{
                subcontrol-origin: padding; subcontrol-position: right center;
                width: 10px; height: 6px; right: 7px;
            }}
            QToolButton:hover {{ background: {palette.surface_hover}; }}
            QToolButton:checked {{ background: {palette.surface_selected}; }}
            QToolButton#workflowCheckCommand {{
                background: {palette.accent}; color: #ffffff;
                border: 1px solid {palette.accent}; border-radius: 5px;
                padding: 6px 12px; font-weight: 600;
            }}
            QToolButton#workflowCheckCommand:hover {{ border-color: #ffffff; }}
            QToolButton#workflowCheckCommand:focus {{ border: 2px solid {palette.text_primary}; }}
            QToolButton#workflowCheckCommand:pressed {{ background: {palette.surface_selected}; color: {palette.text_primary}; }}
            QToolButton#workflowCheckCommand:disabled {{
                background: {palette.control}; color: {palette.text_disabled}; border-color: {palette.border};
            }}
            QStatusBar {{ background: {palette.surface}; color: {palette.text_secondary}; }}
            QMenu {{ background: {palette.surface_raised}; color: {palette.text_primary}; border: 1px solid {palette.border_hover}; }}
            QMenu::item:selected {{ background: {palette.surface_selected}; color: {palette.text_primary}; }}
            QMenu::item:disabled {{ color: {palette.text_disabled}; }}
            QTabBar::tab {{ background: {palette.app_background}; border: none; color: {palette.text_secondary}; padding: 0px; min-height: 36px; }}
            QTabBar::tab:selected {{ background: {palette.surface_selected}; color: {palette.accent}; }}
            QTabWidget#workflowSettingsTabs::pane {{ background: {palette.app_background}; border: none; }}
            QTabWidget#workflowSettingsTabs QTabBar::tab {{ padding: 2px 14px; min-height: 28px; }}
            QTabWidget#workflowSettingsTabs QTabBar::tab:selected {{ background: {palette.surface_selected}; color: {palette.text_primary}; }}
            QHeaderView::section {{
                background: {palette.surface}; color: {palette.text_secondary};
                border: none; border-right: 1px solid {palette.border};
                border-bottom: 1px solid {palette.border}; padding: 4px;
            }}
            QTableCornerButton::section {{
                background: {palette.surface}; border: none;
                border-right: 1px solid {palette.border};
                border-bottom: 1px solid {palette.border};
            }}
            QTreeWidget, QTableWidget, QTableView {{
                background: {palette.editor}; alternate-background-color: {palette.surface};
                color: {palette.text_primary}; border: 1px solid {palette.border};
                gridline-color: {palette.border};
                selection-background-color: {palette.surface_selected};
                selection-color: {palette.text_primary};
            }}
            QAbstractScrollArea {{
                background: {palette.editor}; border-color: {palette.border};
            }}
            QScrollArea#inspectorScroll, QWidget#inspectorViewport, QWidget#inspectorForm {{
                background: {palette.app_background}; border: none;
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background: {palette.surface}; border: none; width: 12px; height: 12px;
            }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background: {palette.border_hover}; min-height: 24px; min-width: 24px;
            }}
            QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
                background: {palette.text_muted};
            }}
            QScrollBar::handle:vertical:pressed,
            QScrollBar::handle:horizontal:pressed,
            QScrollBar::handle:vertical:focus,
            QScrollBar::handle:horizontal:focus {{
                background: {palette.accent};
            }}
            QScrollBar::add-line, QScrollBar::sub-line {{
                background: {palette.surface}; border: none;
                width: 0px; height: 0px;
            }}
            QScrollBar::add-page, QScrollBar::sub-page {{
                background: {palette.surface}; border: none;
            }}
            QAbstractScrollArea::corner {{
                background: {palette.surface}; border: none;
            }}
            QSplitter::handle {{ background: {palette.app_background}; border: none; }}
            QToolTip {{
                background: {palette.surface_raised}; color: {palette.text_primary};
                border: 1px solid {palette.border_hover}; padding: 4px;
            }}
            """
        )

    def _set_problem_tab_state(self, problem_count: int) -> None:
        self.lower_tab_bar.set_problem_count(problem_count)
        self.details_buttons[1].setText(f"Problems ({int(problem_count)})")
        self.details_buttons[1].setToolTip("Show template errors and warnings; double-click an issue to locate its step")
        self.lower_tab_bar.setAccessibleDescription(
            f"{int(problem_count)} validation problem(s)"
        )

    def _replace_document(
        self,
        document: PressurePlanDocument,
        *,
        remember: bool,
    ) -> None:
        self.document = document
        self.editor = PressureWorkflowEditorService(document)
        self.selected_node_id = (
            document.entry_node_id
            if document.find_node(document.entry_node_id) is not None
            else ""
        )
        self.selected_node_ids = (
            [self.selected_node_id] if self.selected_node_id else []
        )
        self.selected_group_ids = []
        self.selection_anchor_node_id = self.selected_node_id
        self.title_edit.setText(document.title)
        self._refresh_channel_controls()
        if remember:
            self._remember_state()
        self._render()
        self._update_dirty_state()

    @staticmethod
    def _channel_structure(configuration: PressureChannelConfiguration) -> tuple:
        return tuple((channel.channel_id, channel.runtime_role) for channel in configuration.channels)

    def _apply_channel_configuration(self, configuration: PressureChannelConfiguration) -> None:
        if self._channel_structure_lock is not None and self._channel_structure(configuration) != self._channel_structure_lock:
            raise ValueError("Channel structure is locked for this template. Create a new template to change channel count, IDs or roles.")
        self.editor.configure_channels(configuration)

    def _freeze_channel_structure(self) -> None:
        if self._channel_structure_lock is None and self.document.nodes:
            self._channel_structure_lock = self._channel_structure(self.document.channel_configuration())
            # Earlier empty states may use a different structure. Keep only states
            # compatible with the document that is now being authored.
            self._history = [state for state in self._history[:self._history_index + 1]
                             if self._channel_structure(PressurePlanDocument.from_dict(state).channel_configuration())
                             == self._channel_structure_lock]
            self._history_index = len(self._history) - 1

    def _document_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.document.to_dict())

    def _update_dirty_state(self) -> None:
        dirty = (
            self._saved_state is not None
            and self._document_state() != self._saved_state
        ) or self._has_pending_ui_changes()
        self.setWindowModified(dirty)
        self.template_settings_action.setText(
            "Template settings *" if self._header_pending() else "Template settings"
        )
        self._refresh_window_identity()
        if hasattr(self, "file_status"):
            self._update_persistent_status()

    def _mark_saved(self) -> None:
        self._saved_state = self._document_state()
        self._update_dirty_state()

    def _refresh_window_identity(self) -> None:
        name = self.document_path.name if self.document_path is not None else "Untitled"
        self.setWindowFilePath(str(self.document_path or ""))
        self.setWindowTitle(f"{name}[*] — Dataset Builder Pressure Workflow Studio")

    def _header_pending(self) -> bool:
        if not hasattr(self, "title_edit"):
            return False
        return self._header_values() != self._header_baseline

    def _header_values(self) -> dict[str, Any]:
        return {
            "title": self.title_edit.text(),
            "basis": {
                channel_id: edit.text() for channel_id, edit in self.basis_edits.items()
            },
            "new_step_defaults": {
                channel_id: edit.text() for channel_id, edit in self.default_edits.items()
            },
        }

    def _reset_header_baseline(self) -> None:
        if hasattr(self, "title_edit") and hasattr(self, "basis_edits"):
            self._header_baseline = self._header_values()

    def _has_pending_ui_changes(self) -> bool:
        inspector_pending = bool(
            hasattr(self, "inspector") and self.inspector.has_pending_changes()
        )
        return self._header_pending() or inspector_pending

    def _discard_pending_ui_changes(self) -> None:
        self.title_edit.setText(self.document.title)
        self._refresh_channel_controls()
        self._refresh_inspector()
        self._update_dirty_state()

    def _ask_pending_edits(self, action: str) -> str:
        dialog = QtWidgets.QMessageBox(self)
        dialog.setIcon(QtWidgets.QMessageBox.Icon.Question)
        dialog.setWindowTitle("Apply pending edits?")
        dialog.setText(f"Visible form edits have not been applied before {action}.")
        cancel = dialog.addButton("Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        apply_button = dialog.addButton(
            "Apply", QtWidgets.QMessageBox.ButtonRole.AcceptRole
        )
        discard = dialog.addButton(
            "Discard", QtWidgets.QMessageBox.ButtonRole.DestructiveRole
        )
        dialog.setDefaultButton(apply_button)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is apply_button:
            return "apply"
        if dialog.clickedButton() is discard:
            return "discard"
        return "cancel"

    def _commit_pending_ui_changes(self) -> bool:
        if not self._allow_plan_edit():
            return False
        if not self._has_pending_ui_changes():
            return True
        try:
            candidate = PressurePlanDocument.from_dict(self.document.to_dict())
            editor = PressureWorkflowEditorService(candidate)
            if self._header_pending():
                candidate.title = (
                    self.title_edit.text().strip() or "Untitled pressure workflow"
                )
                values = self._header_values()
                if values['new_step_defaults'] != self._header_baseline['new_step_defaults']:
                    editor.set_new_phase_defaults(values['new_step_defaults'])
                if values['basis'] != self._header_baseline['basis']:
                    editor.set_basis_pressures(values['basis'])
            if self.inspector.has_pending_changes():
                if len(self.selected_node_ids) != 1 or self.selected_group_ids:
                    raise ValueError(
                        "phase form no longer has one editable phase selection"
                    )
                node_id = self.selected_node_ids[0]
                if phase_edit_locked(candidate, node_id):
                    raise ValueError("the pending phase is author-locked")
                editor.apply_node_patch(node_id, self.inspector.build_patch())
        except (AttributeError, TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(
                self, "Pending edits could not be applied", str(exc)
            )
            return False
        self.document = candidate
        self.editor = editor
        self.title_edit.setText(candidate.title)
        self._refresh_channel_controls()
        self._remember_state()
        self._render()
        return True

    def _resolve_pending_ui_changes(self, action: str) -> bool:
        if not self._has_pending_ui_changes():
            return True
        choice = self._ask_pending_edits(action)
        if not self._allow_plan_edit():
            return False
        if choice == "apply":
            return self._commit_pending_ui_changes()
        if choice == "discard":
            self._discard_pending_ui_changes()
            return True
        return False

    def _last_pressure_plan_directory(self) -> str:
        directory = self.directory_memory.start_path(DirectoryKey.PRESSURE_TEMPLATE)
        # Old directory memories may point at bundled examples. User copies belong
        # in templates; explicitly selected external destinations remain valid.
        return str(PRESSURE_TEMPLATES_ROOT) if is_application_resource(directory) else directory

    def _remember_pressure_plan_directory(self, path: Path) -> None:
        if is_application_resource(path):
            return
        self.directory_memory.remember(
            DirectoryKey.PRESSURE_TEMPLATE,
            path,
            selected_file=True,
        )
        self.settings.setValue(
            LAST_PRESSURE_PLAN_DIRECTORY_KEY,
            str(path.expanduser().resolve().parent),
        )

    def _remember_channel_configuration(
        self, configuration: PressureChannelConfiguration
    ) -> None:
        self.settings.setValue(
            LAST_CHANNEL_CONFIGURATION_KEY,
            json.dumps(configuration.to_dict(), ensure_ascii=False),
        )

    def _remembered_channel_configuration(
        self,
    ) -> PressureChannelConfiguration | None:
        raw = str(self.settings.value(LAST_CHANNEL_CONFIGURATION_KEY, "") or "")
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return None
            return PressureChannelConfiguration.from_dict(payload)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def _offer_initial_channel_setup(self) -> None:
        if self._channel_structure_lock is not None or not self._allow_plan_edit():
            return
        remembered = self._remembered_channel_configuration()
        choice = self._ask_initial_channel_setup(remembered)
        if self._channel_structure_lock is not None or not self._allow_plan_edit():
            return
        if choice == "use_last" and remembered is not None:
            try:
                self._apply_channel_configuration(remembered)
            except (TypeError, ValueError) as exc:
                QtWidgets.QMessageBox.critical(self, "Channel setup failed", str(exc))
            else:
                self._refresh_channel_controls()
                self._remember_state()
                self._render()
        elif choice == "configure":
            self.configure_channels()

    def _ask_initial_channel_setup(
        self, remembered: PressureChannelConfiguration | None
    ) -> str:
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("Pressure channel setup")
        dialog.setIcon(QtWidgets.QMessageBox.Icon.Question)
        if remembered is None:
            dialog.setText("Configure the 1–4 pressure channels for this workspace?")
        else:
            label = remembered.profile_name or f"{len(remembered.channels)} channels"
            dialog.setText(f"Reuse the last pressure-channel setup: {label}?")
        use_last = None
        if remembered is not None:
            use_last = dialog.addButton(
                "Use Last Setup", QtWidgets.QMessageBox.ButtonRole.AcceptRole
            )
        configure = dialog.addButton(
            "Configure New…", QtWidgets.QMessageBox.ButtonRole.ActionRole
        )
        keep_current = dialog.addButton(
            "Keep Current", QtWidgets.QMessageBox.ButtonRole.RejectRole
        )
        dialog.setDefaultButton(use_last or configure)
        dialog.setEscapeButton(keep_current)
        dialog.exec()
        clicked = dialog.clickedButton()
        if use_last is not None and clicked is use_last:
            return "use_last"
        if clicked is configure:
            return "configure"
        return "keep"

    def _confirm_save_before_replacing(self, action: str) -> bool:
        self._update_dirty_state()
        if not self.isWindowModified():
            return True
        choice = self._ask_unsaved_changes(action)
        if choice == "save":
            if not self._commit_pending_ui_changes():
                return False
            return self.save_document()
        return choice == "discard"

    def _ask_unsaved_changes(self, action: str) -> str:
        dialog = QtWidgets.QMessageBox(self)
        dialog.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        dialog.setWindowTitle("Unsaved changes")
        dialog.setText(f"Save changes before {action}?")
        cancel = dialog.addButton("Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        save = dialog.addButton("Save", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        discard = dialog.addButton(
            "Don't Save", QtWidgets.QMessageBox.ButtonRole.DestructiveRole
        )
        dialog.setDefaultButton(save)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        clicked = dialog.clickedButton()
        if clicked is save:
            return "save"
        if clicked is discard:
            return "discard"
        return "cancel"

    def _remember_state(self) -> None:
        self._freeze_channel_structure()
        state = self._document_state()
        if self._history_index >= 0 and self._history[self._history_index] == state:
            self._update_dirty_state()
            return
        del self._history[self._history_index + 1 :]
        self._history.append(state)
        if len(self._history) > MAX_UNDO_HISTORY:
            self._history.pop(0)
        self._history_index = len(self._history) - 1
        self._update_dirty_state()

    def _render(self) -> None:
        self.actions_by_id["channels"].setToolTip(
            "Channel structure is locked; edit names and colours" if self._channel_structure_lock is not None
            else "Set channel count and roles before adding the first phase"
        )
        self.scene.set_document(
            self.document,
            selected_node_ids=self.selected_node_ids,
            selected_group_ids=self.selected_group_ids,
        )
        self._refresh_inspector()
        self._refresh_action_states()
        self.refresh_preview()
        self._update_dirty_state()

    def _apply_selection_to_views(self) -> None:
        self.scene.set_selection(
            self.selected_node_ids,
            selected_group_ids=self.selected_group_ids,
        )
        self._refresh_inspector()
        self._refresh_action_states()

    def _refresh_inspector(self) -> None:
        selection_count = len(self.selected_node_ids)
        for group_id in self.selected_group_ids:
            selection_count += len(group_descendant_node_ids(self.document, group_id))
        node = (
            self.document.find_node(self.selected_node_id)
            if len(self.selected_node_ids) == 1 and not self.selected_group_ids
            else None
        )
        self.inspector.load_node(
            node,
            author_locked=(
                (node.locked_group or phase_edit_locked(self.document, node.node_id))
                if node is not None
                else False
            ),
            selection_count=max(1, selection_count),
            target_pressures=(
                self.document.node_target_pressures(node) if node is not None else None
            ),
        )
        self.inspector.setToolTip(
            'Dynamic hysteresis phases are generated together. Generate a new workflow to change their pressures or completion rules.'
            if node is not None and node.locked_group else ''
        )

    def _move_available(self, delta: int) -> bool:
        if len(self.selected_node_ids) != 1 or self.selected_group_ids:
            return False
        index = next(
            (
                index
                for index, node in enumerate(self.document.nodes)
                if node.node_id == self.selected_node_id
            ),
            -1,
        )
        target = index + int(delta)
        if index < 0 or target < 0 or target >= len(self.document.nodes):
            return False
        if (
            self.document.nodes[index].locked_group
            or self.document.nodes[target].locked_group
        ):
            return False
        source_parent = direct_parent_group_id(
            self.document, self.document.nodes[index].node_id
        )
        target_parent = direct_parent_group_id(
            self.document, self.document.nodes[target].node_id
        )
        if source_parent != target_parent:
            return False
        if source_parent:
            parent = studio_group(self.document, source_parent)
            if parent is not None and bool(parent.get("locked", False)):
                return False
        return True

    def _refresh_action_states(self) -> None:
        unit_count = len(self.selected_node_ids) + len(self.selected_group_ids)
        has_capacity = len(self.document.nodes) < MAX_STUDIO_NODES
        clipboard_count = len((self._phase_clipboard or {}).get("nodes") or [])
        paste_capacity = (
            self._phase_clipboard is not None
            and len(self.document.nodes) + clipboard_count <= MAX_STUDIO_NODES
        )
        text_widget = self._focused_text_widget()
        text_editable = self._text_widget_editable(text_widget)
        try:
            selected_clipboard = (
                copy_pressure_workflow_units(
                    self.document,
                    node_ids=self.selected_node_ids,
                    group_ids=self.selected_group_ids,
                )
                if unit_count
                else None
            )
        except ValueError:
            selected_clipboard = None
        duplicate_count = len((selected_clipboard or {}).get("nodes") or [])
        group_error = self._group_selection_error()
        delete_error = (
            pressure_workflow_units_deletion_error(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
            if unit_count
            else "nothing selected"
        )
        states = {
            "undo": self._history_index > 0 or self._text_widget_can_undo(text_widget),
            "redo": self._history_index + 1 < len(self._history)
            or self._text_widget_can_redo(text_widget),
            "cut": unit_count > 0 and not delete_error or text_editable,
            "copy": unit_count > 0 or text_widget is not None,
            "paste": paste_capacity or text_editable,
            "duplicate": unit_count > 0
            and len(self.document.nodes) + duplicate_count <= MAX_STUDIO_NODES,
            "add": has_capacity,
            "delete": unit_count > 0 and not delete_error or text_editable,
            "left": self._move_available(-1),
            "right": self._move_available(1),
            "select_all": bool(self.document.nodes) or text_widget is not None,
            "deselect": unit_count > 0,
            "select_previous": bool(self.document.nodes),
            "select_next": bool(self.document.nodes),
            "group": unit_count >= 2 and not group_error,
            "ungroup": self._ungroup_available(),
            "rename_group": len(self.selected_group_ids) == 1
            and not self.selected_node_ids,
            "toggle_lock": unit_count == 1,
            "zoom_in": self.view.zoom_scale < 1.0,
            "zoom_out": self.view.zoom_scale > 0.4,
            "zoom_reset": not abs(self.view.zoom_scale - 1.0) < 1e-9,
            "fit_workflow": bool(self.scene.items()),
            "fit_selection": unit_count > 0,
        }
        reasons = {
            "undo": "No earlier document state",
            "redo": "No later document state",
            "cut": str(
                delete_error or "Select editable text, a phase or a visual group"
            ),
            "copy": "Select a phase or visual group",
            "paste": "Copy a phase or group before pasting",
            "duplicate": "Selection cannot be duplicated within the Studio phase limit",
            "add": f"Studio limit reached: {MAX_STUDIO_NODES} phases",
            "delete": str(delete_error or "Delete selected"),
            "left": "Select one movable, non-runtime-locked phase",
            "right": "Select one movable, non-runtime-locked phase",
            "select_all": "The workflow contains no phases",
            "deselect": "Nothing is selected",
            "select_previous": "The workflow contains no phases",
            "select_next": "The workflow contains no phases",
            "group": group_error or "Select at least two phases or groups",
            "ungroup": "Select exactly one unlocked visual group",
            "rename_group": "Select exactly one visual group",
            "toggle_lock": "Select exactly one phase or visual group",
            "zoom_in": "The workflow is already at 100%",
            "zoom_out": "The workflow is already at 40%",
            "zoom_reset": "The workflow is already at 100%",
            "fit_workflow": "The workflow is empty",
            "fit_selection": "Select a phase or visual group",
        }
        for action_id, enabled in states.items():
            action = self.actions_by_id[action_id]
            action.setEnabled(bool(enabled))
            action.setToolTip(action.text() if enabled else reasons[action_id])
            action.setStatusTip(action.toolTip())
        self._update_persistent_status()

    def _group_selection_error(self) -> str:
        if len(self.selected_node_ids) + len(self.selected_group_ids) < 2:
            return "Select at least two phases or groups"
        candidate = PressurePlanDocument.from_dict(self.document.to_dict())
        try:
            create_studio_group(
                candidate,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
                name="Availability check",
            )
        except ValueError as exc:
            return str(exc)
        return ""

    def _ungroup_available(self) -> bool:
        if len(self.selected_group_ids) != 1 or self.selected_node_ids:
            return False
        group = studio_group(self.document, self.selected_group_ids[0])
        return bool(group is not None and not group.get("locked", False))

    @staticmethod
    def _text_widget_editable(widget: QtWidgets.QWidget | None) -> bool:
        if isinstance(widget, QtWidgets.QLineEdit):
            return not widget.isReadOnly()
        if isinstance(widget, (QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
            return not widget.isReadOnly()
        return False

    @staticmethod
    def _text_widget_can_undo(widget: QtWidgets.QWidget | None) -> bool:
        if isinstance(widget, QtWidgets.QLineEdit):
            return widget.isUndoAvailable()
        if isinstance(widget, (QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
            return widget.document().isUndoAvailable()
        return False

    @staticmethod
    def _text_widget_can_redo(widget: QtWidgets.QWidget | None) -> bool:
        if isinstance(widget, QtWidgets.QLineEdit):
            return widget.isRedoAvailable()
        if isinstance(widget, (QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
            return widget.document().isRedoAvailable()
        return False

    def _focused_text_widget(self) -> QtWidgets.QWidget | None:
        widget = QtWidgets.QApplication.focusWidget()
        return (
            widget
            if isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            else None
        )

    def _on_focus_changed(
        self, _old: QtWidgets.QWidget | None, _new: QtWidgets.QWidget | None
    ) -> None:
        if not self.isVisible():
            return
        self._refresh_action_states()

    def copy_or_field(self) -> None:
        widget = self._focused_text_widget()
        if isinstance(
            widget, (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)
        ):
            widget.copy()
            return
        self.copy_selected()

    def paste_or_field(self) -> None:
        widget = self._focused_text_widget()
        if self._text_widget_editable(widget):
            assert isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            widget.paste()
            return
        self.paste_after_selected()

    def cut_or_field(self) -> None:
        widget = self._focused_text_widget()
        if self._text_widget_editable(widget):
            assert isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            widget.cut()
            return
        self.cut_selected()

    def select_all_or_field(self) -> None:
        widget = self._focused_text_widget()
        if isinstance(
            widget, (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)
        ):
            widget.selectAll()
            return
        self.select_all_phases()

    def delete_or_field(self) -> None:
        widget = self._focused_text_widget()
        if self._text_widget_editable(widget):
            assert isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            if isinstance(widget, QtWidgets.QLineEdit):
                widget.del_()
            else:
                cursor = widget.textCursor()
                if cursor.hasSelection():
                    cursor.removeSelectedText()
                else:
                    cursor.deleteChar()
                widget.setTextCursor(cursor)
            return
        self.delete_selected()

    def undo_or_field(self) -> None:
        widget = self._focused_text_widget()
        if widget is not None:
            if not self._text_widget_can_undo(widget):
                return
            assert isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            widget.undo()
            return
        self.undo()

    def redo_or_field(self) -> None:
        widget = self._focused_text_widget()
        if widget is not None:
            if not self._text_widget_can_redo(widget):
                return
            assert isinstance(
                widget,
                (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit),
            )
            widget.redo()
            return
        self.redo()

    def _rewire_linear_order(self) -> None:
        rewire_linear_pressure_plan(self.document)

    def _allow_plan_edit(self) -> bool:
        reason = self.plan_edit_block_reason()
        if reason:
            self._show_status(reason)
            return False
        return True

    def new_document(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._confirm_save_before_replacing("creating a new pressure plan"):
            return
        if not self._allow_plan_edit():
            return
        self.document_path = None
        self._channel_structure_lock = None
        self._phase_clipboard = None
        self._history = []
        self._history_index = -1
        self._replace_document(PressurePlanDocument(), remember=True)
        self._mark_saved()

    def open_document(self) -> None:
        if not self._allow_plan_edit():
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Open pressure plan",
            self._last_pressure_plan_directory(),
            "Pressure plan (*.json)",
        )
        if not path or not self._allow_plan_edit():
            return
        if not self._confirm_save_before_replacing("opening another pressure plan"):
            return
        if not self._allow_plan_edit():
            return
        try:
            document = load_pressure_plan_for_studio(path)
            validate_pressure_workflow_studio_state(document)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            QtWidgets.QMessageBox.critical(self, "Open failed", str(exc))
            return
        self.document_path = Path(path)
        self._channel_structure_lock = self._channel_structure(document.channel_configuration())
        self._phase_clipboard = None
        self._history = []
        self._history_index = -1
        self._replace_document(document, remember=True)
        self._mark_saved()
        self._remember_pressure_plan_directory(self.document_path)

    def save_document(self) -> bool:
        if not self._allow_plan_edit():
            return False
        if not self._resolve_pending_ui_changes("saving the pressure plan"):
            return False
        path = self.document_path
        if path is None or is_application_resource(path):
            title = "Save a copy of built-in pressure plan" if path is not None else "Save pressure plan"
            path = self._choose_pressure_plan_save_path(title)
            if path is None:
                return False
        return self._save_document_to_path(path)

    def save_document_as(self) -> bool:
        if not self._allow_plan_edit():
            return False
        if not self._resolve_pending_ui_changes("saving the pressure plan"):
            return False
        path = self._choose_pressure_plan_save_path("Save pressure plan as")
        if path is None:
            return False
        return self._save_document_to_path(path)

    def _choose_pressure_plan_save_path(self, title: str) -> Path | None:
        remembered = self._last_pressure_plan_directory()
        start = remembered
        if self.document_path is not None:
            directory = remembered or str(self.document_path.resolve().parent)
            start = str(Path(directory) / self.document_path.name)
        selected, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            title,
            start,
            "Pressure plan (*.json)",
        )
        return Path(selected) if selected else None

    def _save_document_to_path(self, path: Path) -> bool:
        if not self._allow_plan_edit():
            return False
        if is_application_resource(path):
            QtWidgets.QMessageBox.warning(
                self, "Built-in template is read-only",
                "Save your template in the user templates folder or another folder outside app.",
            )
            return False
        result = validate_pressure_plan_document(self.document)
        if not result.valid:
            QtWidgets.QMessageBox.critical(
                self,
                "Document not saved",
                "\n".join(f"{item.code}: {item.message}" for item in result.errors),
            )
            return False
        try:
            validate_pressure_workflow_studio_state(self.document)
        except ValueError as exc:
            QtWidgets.QMessageBox.critical(self, "Document not saved", str(exc))
            return False
        try:
            candidate = PressurePlanDocument.from_dict(self.document.to_dict())
            PressureWorkflowEditorService(candidate).compile().save_json(path)
        except (OSError, TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Document not saved", str(exc))
            return False
        self.document_path = path
        self._remember_pressure_plan_directory(path)
        self._mark_saved()
        self.statusBar().showMessage(f"Saved schema v3 template: {path}")
        return True

    def apply_plan_header(self) -> None:
        if not self._allow_plan_edit():
            return
        self._commit_pending_ui_changes()

    def add_phase(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("adding a phase"):
            return
        if len(self.document.nodes) >= MAX_STUDIO_NODES:
            self.statusBar().showMessage(
                f"Studio limit reached: {MAX_STUDIO_NODES} phases"
            )
            return
        index = len(self.document.nodes) + 1
        existing = {node.node_id for node in self.document.nodes}
        node_id = f"phase_{index:03d}"
        while node_id in existing:
            index += 1
            node_id = f"phase_{index:03d}"
        self.editor.add_phase(node_id, title=f"Phase {index}")
        self.selected_node_id = node_id
        self.selected_node_ids = [node_id]
        self.selected_group_ids = []
        self.selection_anchor_node_id = node_id
        self._remember_state()
        self._render()

    def generate_workflow(self, kind: str) -> None:
        """Accept one detached preview as one undoable document edit."""
        from ui_module.pressure_workflow_generator_qt import PressureWorkflowGeneratorDialog
        if not self._allow_plan_edit() or not self._resolve_pending_ui_changes("generating a workflow"):
            return
        dialog = PressureWorkflowGeneratorDialog(self.document, kind, self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted or dialog.draft is None:
            return
        # A run may have started while the modal editor was open.
        if not self._allow_plan_edit():
            return
        self._replace_document(dialog.draft.document, remember=True)
        self._show_status("Workflow generated. Review the document, then save the template.")

    def import_llm_draft(self) -> None:
        from ui_module.pressure_llm_qt import PressureDraftDialog
        if not self._allow_plan_edit():
            return
        dialog = PressureDraftDialog(self.document, self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted or dialog.candidate is None:
            return
        if not self._allow_plan_edit() or not self._confirm_save_before_replacing("importing an LLM draft"):
            return
        if not self._allow_plan_edit():
            return
        self.document_path = None
        self._channel_structure_lock = None
        self._phase_clipboard = None
        self._history = []
        self._history_index = -1
        self._replace_document(dialog.candidate, remember=True)
        # Imported drafts remain unsaved; they cannot overwrite the previous file.
        self._saved_state = {}
        self._update_dirty_state()
        self._pressure_review_ack = ""
        self._show_status("Draft imported. Review the workflow and save a new template.")

    def edit_pressure_review(self) -> None:
        from ui_module.pressure_llm_qt import PressureReviewDialog
        from automation_module.sequences.pressure_review import REVIEW_KEY
        if not self._allow_plan_edit() or not self._resolve_pending_ui_changes("reviewing pressure ranges"):
            return
        dialog = PressureReviewDialog(self.document, self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted or dialog.result_metadata is None or not self._allow_plan_edit():
            return
        self.document.metadata[REVIEW_KEY] = dialog.result_metadata
        self._pressure_review_ack = ""
        self._remember_state()
        self._render()

    def select_node(self, node_id: str, shift: bool, control: bool) -> None:
        ordered_ids = self.document.ordered_node_ids()
        if node_id not in ordered_ids:
            return
        no_change = (
            not shift
            and not control
            and self.selected_node_ids == [node_id]
            and not self.selected_group_ids
        )
        if not no_change and not self._resolve_pending_ui_changes("changing selection"):
            return
        if shift and self.selection_anchor_node_id in ordered_ids:
            start = ordered_ids.index(self.selection_anchor_node_id)
            end = ordered_ids.index(node_id)
            low, high = sorted((start, end))
            self.selected_node_ids = ordered_ids[low : high + 1]
            self.selected_group_ids = []
        elif control:
            selected = list(self.selected_node_ids)
            if node_id in selected:
                selected.remove(node_id)
            else:
                selected.append(node_id)
            self.selected_node_ids = [item for item in ordered_ids if item in selected]
            self.selection_anchor_node_id = node_id
        else:
            self.selected_node_ids = [node_id]
            self.selected_group_ids = []
            self.selection_anchor_node_id = node_id
        self.selected_node_id = (
            node_id
            if node_id in self.selected_node_ids
            else next(iter(self.selected_node_ids), "")
        )
        self._apply_selection_to_views()
        item = self.scene.phase_items.get(self.selected_node_id)
        if item is not None:
            self.view.reveal_item(item)

    def select_group(self, group_id: str, shift: bool, control: bool) -> None:
        del shift
        if studio_group(self.document, group_id) is None:
            return
        no_change = (
            not control
            and self.selected_group_ids == [group_id]
            and not self.selected_node_ids
        )
        if not no_change and not self._resolve_pending_ui_changes("changing selection"):
            return
        if control:
            selected = list(self.selected_group_ids)
            if group_id in selected:
                selected.remove(group_id)
            else:
                selected.append(group_id)
            self.selected_group_ids = selected
        else:
            self.selected_group_ids = [group_id]
            self.selected_node_ids = []
            self.selected_node_id = ""
        self._apply_selection_to_views()
        item = self.scene.group_items.get(group_id)
        if item is not None:
            self.view.reveal_item(item)

    def clear_selection(self) -> None:
        if not self.selected_node_ids and not self.selected_group_ids:
            return
        if not self._resolve_pending_ui_changes("clearing selection"):
            return
        self.selected_node_id = ""
        self.selected_node_ids = []
        self.selected_group_ids = []
        self.selection_anchor_node_id = ""
        self._apply_selection_to_views()

    def select_all_phases(self) -> None:
        ordered_ids = self.document.ordered_node_ids()
        if not ordered_ids:
            return
        if not self._resolve_pending_ui_changes("selecting all phases"):
            return
        self.selected_node_ids = ordered_ids
        self.selected_group_ids = []
        self.selected_node_id = ordered_ids[0]
        self.selection_anchor_node_id = ordered_ids[0]
        self._apply_selection_to_views()

    def select_adjacent_phase(self, delta: int) -> None:
        ordered_ids = self.document.ordered_node_ids()
        if not ordered_ids:
            return
        current = (
            self.selected_node_id
            if self.selected_node_id in ordered_ids
            else ordered_ids[0]
        )
        target = ordered_ids[
            max(0, min(len(ordered_ids) - 1, ordered_ids.index(current) + int(delta)))
        ]
        self.select_node(target, False, False)

    def toggle_phase_lock(self, node_id: str) -> None:
        if not self._allow_plan_edit():
            return
        node = self.document.find_node(node_id)
        if node is None:
            return
        if not self._resolve_pending_ui_changes("changing the phase lock"):
            return
        locked = not phase_edit_locked(self.document, node_id)
        try:
            set_phase_edit_locked(self.document, node_id, locked=locked)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._remember_state()
        item = self.scene.phase_items.get(node_id)
        if item is not None:
            item.set_lock_state(locked)
        if node_id == self.selected_node_id:
            self._refresh_inspector()
        self._refresh_action_states()
        self.statusBar().showMessage(
            f"{'Locked' if locked else 'Unlocked'} phase: {node_id}"
        )

    def toggle_group_lock(self, group_id: str) -> None:
        if not self._allow_plan_edit():
            return
        group = studio_group(self.document, group_id)
        if group is None:
            return
        if not self._resolve_pending_ui_changes("changing the group lock"):
            return
        locked = not bool(group.get("locked", False))
        try:
            set_studio_group_locked(self.document, group_id, locked=locked)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._remember_state()
        item = self.scene.group_items.get(group_id)
        if item is not None:
            item.set_lock_state(locked)
        self._refresh_action_states()
        self.statusBar().showMessage(
            f"{'Locked' if locked else 'Unlocked'} group: {group.get('name', group_id)}"
        )

    def toggle_selected_lock(self) -> None:
        if len(self.selected_node_ids) == 1 and not self.selected_group_ids:
            self.toggle_phase_lock(self.selected_node_ids[0])
        elif len(self.selected_group_ids) == 1 and not self.selected_node_ids:
            self.toggle_group_lock(self.selected_group_ids[0])

    def copy_selected(self) -> None:
        if not self._resolve_pending_ui_changes("copying workflow units"):
            return
        try:
            self._phase_clipboard = copy_pressure_workflow_units(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.statusBar().showMessage(
            f"Copied {len(self._phase_clipboard.get('nodes') or [])} phase(s)"
        )
        self._refresh_action_states()

    def cut_selected(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("cutting the selection"):
            return
        try:
            clipboard = copy_pressure_workflow_units(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
            delete_pressure_workflow_units(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
        except ValueError as exc:
            self._show_status(str(exc))
            return
        self._phase_clipboard = clipboard
        self._reset_selection_after_history()
        self._remember_state()
        self._render()

    def paste_after_selected(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("pasting workflow units"):
            return
        copy_count = len((self._phase_clipboard or {}).get("nodes") or [])
        if len(self.document.nodes) + copy_count > MAX_STUDIO_NODES:
            self.statusBar().showMessage(
                f"Studio limit reached: {MAX_STUDIO_NODES} phases"
            )
            return
        try:
            after_group_id = (
                self.selected_group_ids[0]
                if len(self.selected_group_ids) == 1 and not self.selected_node_ids
                else ""
            )
            after_node_id = "" if after_group_id else self._last_selected_node_id()
            pasted_node_ids, pasted_group_ids = paste_pressure_workflow_units_after(
                self.document,
                self._phase_clipboard or {},
                after_node_id=after_node_id,
                after_group_id=after_group_id,
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.selected_node_ids = pasted_node_ids
        self.selected_group_ids = pasted_group_ids
        self.selected_node_id = pasted_node_ids[0] if pasted_node_ids else ""
        self.selection_anchor_node_id = self.selected_node_id
        self._remember_state()
        self._render()

    def duplicate_selected(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("duplicating workflow units"):
            return
        try:
            clipboard = copy_pressure_workflow_units(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        if (
            len(self.document.nodes) + len(clipboard.get("nodes") or [])
            > MAX_STUDIO_NODES
        ):
            self.statusBar().showMessage(
                f"Studio limit reached: {MAX_STUDIO_NODES} phases"
            )
            return
        try:
            duplicated_node_ids, duplicated_group_ids = (
                duplicate_pressure_workflow_units(
                    self.document,
                    node_ids=self.selected_node_ids,
                    group_ids=self.selected_group_ids,
                )
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.selected_node_ids = duplicated_node_ids
        self.selected_group_ids = duplicated_group_ids
        self.selected_node_id = duplicated_node_ids[0] if duplicated_node_ids else ""
        self.selection_anchor_node_id = self.selected_node_id
        self._remember_state()
        self._render()

    def _last_selected_node_id(self) -> str:
        ordered_ids = self.document.ordered_node_ids()
        selected = set(self.selected_node_ids)
        for group_id in self.selected_group_ids:
            selected.update(group_descendant_node_ids(self.document, group_id))
        candidates = [node_id for node_id in ordered_ids if node_id in selected]
        return candidates[-1] if candidates else ""

    def group_selected(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("grouping the selection"):
            return
        default_name = f"Group {len(self.selected_group_ids) + 1}"
        name, accepted = QtWidgets.QInputDialog.getText(
            self,
            "Group selection",
            "Group name:",
            text=default_name,
        )
        if not accepted or not self._allow_plan_edit():
            return
        try:
            group = create_studio_group(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
                name=name,
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.selected_node_ids = []
        self.selected_group_ids = [str(group["studio_group_id"])]
        self.selected_node_id = ""
        self._remember_state()
        self._render()

    def rename_selected_group(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("renaming a group"):
            return
        if len(self.selected_group_ids) != 1:
            self.statusBar().showMessage("Select one group before renaming")
            return
        group_id = self.selected_group_ids[0]
        group = studio_group(self.document, group_id)
        if group is None:
            return
        name, accepted = QtWidgets.QInputDialog.getText(
            self,
            "Rename group",
            "Group name:",
            text=str(group.get("name") or "Group"),
        )
        if not accepted or not self._allow_plan_edit():
            return
        try:
            rename_studio_group(self.document, group_id, name=name)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._remember_state()
        self._render()

    def ungroup_selected_group(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("ungrouping the selection"):
            return
        if len(self.selected_group_ids) != 1:
            self.statusBar().showMessage("Select one group before ungrouping")
            return
        try:
            ungroup_studio_group(self.document, self.selected_group_ids[0])
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.selected_group_ids = []
        self._remember_state()
        self._render()

    def apply_node_patch(self, patch: dict[str, Any]) -> None:
        if not self._allow_plan_edit():
            return
        del patch
        self._commit_pending_ui_changes()

    def delete_selected(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("deleting the selection"):
            return
        try:
            delete_pressure_workflow_units(
                self.document,
                node_ids=self.selected_node_ids,
                group_ids=self.selected_group_ids,
            )
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.selected_node_id = self.document.entry_node_id
        self.selected_node_ids = (
            [self.selected_node_id] if self.selected_node_id else []
        )
        self.selected_group_ids = []
        self.selection_anchor_node_id = self.selected_node_id
        self._remember_state()
        self._render()

    def move_selected(self, delta: int) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("reordering phases"):
            return
        if len(self.selected_node_ids) != 1 or self.selected_group_ids:
            self.statusBar().showMessage(
                "Move Left/Right currently requires one phase selection"
            )
            return
        index = next(
            (
                index
                for index, node in enumerate(self.document.nodes)
                if node.node_id == self.selected_node_id
            ),
            -1,
        )
        target = index + int(delta)
        if index < 0 or target < 0 or target >= len(self.document.nodes):
            return
        if (
            self.document.nodes[index].locked_group
            or self.document.nodes[target].locked_group
        ):
            self.statusBar().showMessage("Locked group phase order cannot be changed")
            return
        source_parent = direct_parent_group_id(
            self.document, self.document.nodes[index].node_id
        )
        target_parent = direct_parent_group_id(
            self.document, self.document.nodes[target].node_id
        )
        if source_parent != target_parent:
            self.statusBar().showMessage("Move would cross a visual group boundary")
            return
        if source_parent:
            parent = studio_group(self.document, source_parent)
            if parent is not None and bool(parent.get("locked", False)):
                self.statusBar().showMessage("The visual group is locked")
                return
        self.document.nodes[index], self.document.nodes[target] = (
            self.document.nodes[target],
            self.document.nodes[index],
        )
        self._rewire_linear_order()
        self._remember_state()
        self._render()

    def undo(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("undoing"):
            return
        if self._history_index <= 0:
            return
        self._history_index -= 1
        self.document = PressurePlanDocument.from_dict(
            self._history[self._history_index]
        )
        self.editor = PressureWorkflowEditorService(self.document)
        self.title_edit.setText(self.document.title)
        self._refresh_channel_controls()
        self._reset_selection_after_history()
        self._render()

    def redo(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("redoing"):
            return
        if self._history_index + 1 >= len(self._history):
            return
        self._history_index += 1
        self.document = PressurePlanDocument.from_dict(
            self._history[self._history_index]
        )
        self.editor = PressureWorkflowEditorService(self.document)
        self.title_edit.setText(self.document.title)
        self._refresh_channel_controls()
        self._reset_selection_after_history()
        self._render()

    def _reset_selection_after_history(self) -> None:
        self.selected_node_id = self.document.entry_node_id
        self.selected_node_ids = (
            [self.selected_node_id] if self.selected_node_id else []
        )
        self.selected_group_ids = []
        self.selection_anchor_node_id = self.selected_node_id

    def refresh_preview(self) -> None:
        result = validate_pressure_plan_document(self.document)
        if not result.valid:
            self._pressure_review_ack = ''
        self.problems.clear()
        issues = [issue for issue in result.issues if issue.code != 'runtime_pressure_limits_not_evaluated']
        warning_count = sum(issue.severity == 'warning' for issue in issues)
        extra_error_count = 0
        lines = [
            f"{item.severity.upper()} {item.code}"
            f"{f' [{item.node_id}]' if item.node_id else ''}: {item.message}"
            for item in issues
        ]
        for issue in issues:
            location = issue.node_id or "Workflow"
            row = QtWidgets.QTreeWidgetItem(
                [issue.severity.upper(), location, f"{issue.code}: {issue.message}"]
            )
            row.setData(0, QtCore.Qt.ItemDataRole.UserRole, issue.node_id or "")
            row.setData(1, QtCore.Qt.ItemDataRole.UserRole, issue.code)
            for column in range(3):
                row.setToolTip(column, row.text(column))
            if issue.severity.lower() == "error":
                row.setForeground(0, QtGui.QBrush(QtGui.QColor("#b42318")))
            elif issue.severity.lower() == "warning":
                row.setForeground(0, QtGui.QBrush(QtGui.QColor("#9a6700")))
            self.problems.addTopLevelItem(row)
        if result.valid:
            try:
                validate_pressure_workflow_studio_state(self.document)
            except (TypeError, ValueError) as exc:
                lines.append(f"ERROR studio_authoring_metadata: {exc}")
                row = QtWidgets.QTreeWidgetItem(
                    ["ERROR", "Workflow", f"studio_authoring_metadata: {exc}"]
                )
                row.setForeground(0, QtGui.QBrush(QtGui.QColor("#b42318")))
                self.problems.addTopLevelItem(row)
                extra_error_count = 1
            else:
                lines.extend(["", *build_plain_language_preview(self.document)])
                from automation_module.sequences.pressure_review import review_pressures, review_text
                review = review_pressures(self.document)
                if getattr(self, '_pressure_review_ack', '') != review['review_token']:
                    self._pressure_review_ack = ''
                lines.extend(['', review_text(review)])
                if self._pressure_review_ack:
                    lines.append('Pressure warnings reviewed for these targets and ranges.')
                runtime_reason = self.editor.runtime_block_reason()
                if runtime_reason:
                    lines.extend(
                        [
                            "",
                            "AUTHORING-ONLY CHANNEL CONFIGURATION",
                            runtime_reason,
                        ]
                    )
        self.preview.setPlainText("\n".join(lines) or "Add a phase to begin.")
        self.validation_status.setText(
            (f"{len(result.errors) + extra_error_count} errors · {warning_count} warnings"
             if len(result.errors) + extra_error_count + warning_count else 'No template issues')
        )
        self.validation_status.setToolTip(
            f"{len(result.errors) + extra_error_count} errors, {warning_count} warnings. Device pressure limits are checked before running."
        )
        self._set_problem_tab_state(
            len(result.errors) + extra_error_count + warning_count
        )
        self._update_persistent_status()

    def _activate_problem(self, item: QtWidgets.QTreeWidgetItem, _column: int) -> None:
        node_id = str(item.data(0, QtCore.Qt.ItemDataRole.UserRole) or "")
        if node_id and self.document.find_node(node_id) is not None:
            self.select_node(node_id, False, False)
            phase_item = self.scene.phase_items.get(node_id)
            if phase_item is not None:
                self.view.reveal_item(phase_item)
        elif not node_id and item.data(1, QtCore.Qt.ItemDataRole.UserRole) in {
            "pressure_precision_exceeded", "non_finite_pressure"
        }:
            self.template_settings_action.setChecked(True)
            self.settings_tabs.setCurrentIndex(1)
            for channel_id, value in self.document.basis_pressures().items():
                if not math.isfinite(value) or not math.isclose(value, round(value, 1), rel_tol=0, abs_tol=1e-9):
                    field = self.basis_edits.get(channel_id)
                    if field is not None:
                        field.setFocus()
                        field.selectAll()
                        break

    def export_compiled(self) -> None:
        if not self._allow_plan_edit():
            return
        if not self._resolve_pending_ui_changes("exporting the pressure plan"):
            return
        selected, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export schema v3",
            self.directory_memory.start_path(DirectoryKey.PRESSURE_EXPORT),
            "Pressure sequence schema v3 (*.json)",
        )
        if not selected or not self._allow_plan_edit():
            return
        try:
            validate_pressure_workflow_studio_state(self.document)
            candidate = PressurePlanDocument.from_dict(self.document.to_dict())
            compiled = PressureWorkflowEditorService(candidate).compile()
        except (TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Export blocked", str(exc))
            return
        try:
            compiled.save_json(selected)
        except (OSError, TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Export failed", str(exc))
            return
        self.directory_memory.remember(
            DirectoryKey.PRESSURE_EXPORT,
            selected,
            selected_file=True,
        )
        self.statusBar().showMessage(f"Exported schema v3 template: {selected}")

    def set_zoom(self, scale: float) -> None:
        actual = self.view.set_zoom(scale)
        self._update_zoom_status(round(actual * 100.0))
        self._refresh_action_states()

    def fit_workflow(self) -> None:
        actual = self.view.fit_workflow()
        self._update_zoom_status(round(actual * 100.0))
        self._refresh_action_states()

    def fit_selection(self) -> None:
        items: list[QtWidgets.QGraphicsItem] = []
        items.extend(
            self.scene.phase_items[node_id]
            for node_id in self.selected_node_ids
            if node_id in self.scene.phase_items
        )
        items.extend(
            self.scene.group_items[group_id]
            for group_id in self.selected_group_ids
            if group_id in self.scene.group_items
        )
        actual = self.view.fit_items(items)
        self._update_zoom_status(round(actual * 100.0))
        self._refresh_action_states()

    def toggle_phase_recording(self, node_id: str, stream: str) -> None:
        if not self._allow_plan_edit() or not self._resolve_pending_ui_changes("changing recording"):
            return
        node = self.document.find_node(node_id)
        if node is None:
            return
        try:
            enabled = not getattr(node_recording_selection(node), stream)
            set_recording_stream(self.document, [node], stream, enabled)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._remember_state()
        self._render()

    def set_group_recording(self, group_id: str, stream: str, enabled: bool) -> None:
        if not self._allow_plan_edit() or not self._resolve_pending_ui_changes("changing group recording"):
            return
        try:
            set_recording_stream(self.document, group_recording_nodes(self.document, group_id), stream, enabled)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._remember_state()
        self._render()

    def _add_group_recording_menu(self, menu: QtWidgets.QMenu, group_id: str) -> None:
        recording = menu.addMenu("Recording")
        nodes = group_recording_nodes(self.document, group_id)
        reason = recording_edit_error(self.document, nodes)
        recording.setToolTipsVisible(True)
        scope = recording.addAction("Recordable steps (including nested groups)")
        scope.setEnabled(False)
        for stream in ("raw", "ui"):
            action = recording.addAction(stream.upper())
            action.setCheckable(True)
            try:
                action.setChecked(bool(nodes) and all(getattr(node_recording_selection(n), stream) for n in nodes))
            except ValueError:
                action.setChecked(False)
            action.setEnabled(not reason and self._allow_plan_edit())
            action.setToolTip(reason or "Apply to measurement and fixed-duration conditioning steps; basis waits stay unrecorded")
            action.triggered.connect(lambda checked, s=stream: self.set_group_recording(group_id, s, checked))

    def _show_phase_context_menu(self, node_id: str, screen_pos: QtCore.QPoint) -> None:
        if self.document.find_node(node_id) is None:
            return
        if node_id not in self.selected_node_ids:
            self.select_node(node_id, False, False)
        menu = QtWidgets.QMenu(self)
        for action_id in ("cut", "copy", "paste", "duplicate", "group", "toggle_lock"):
            menu.addAction(self.actions_by_id[action_id])
        menu.addSeparator()
        menu.addAction(self.actions_by_id["delete"])
        menu.exec(screen_pos)

    def _show_group_context_menu(
        self, group_id: str, screen_pos: QtCore.QPoint
    ) -> None:
        group = studio_group(self.document, group_id)
        if group is None:
            return
        if group_id not in self.selected_group_ids:
            self.select_group(group_id, False, False)
        menu = QtWidgets.QMenu(self)
        self._add_group_recording_menu(menu, group_id)
        menu.addSeparator()
        for action_id in (
            "cut",
            "copy",
            "paste",
            "duplicate",
            "group",
            "rename_group",
            "ungroup",
            "toggle_lock",
        ):
            menu.addAction(self.actions_by_id[action_id])
        menu.addSeparator()
        menu.addAction(self.actions_by_id["delete"])
        menu.exec(screen_pos)

    @staticmethod
    def _context_action(
        menu: QtWidgets.QMenu,
        label: str,
        callback: Callable[[], None],
        *,
        enabled: bool = True,
    ) -> None:
        action = menu.addAction(label)
        assert action is not None
        action.setEnabled(enabled)
        action.triggered.connect(callback)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._confirm_save_before_replacing("closing Pressure Workflow Studio"):
            event.ignore()
            return
        if self._lock is not None:
            self._lock.release()
            self._lock = None
        application = QtWidgets.QApplication.instance()
        if isinstance(application, QtWidgets.QApplication):
            try:
                application.focusChanged.disconnect(self._on_focus_changed)
            except (RuntimeError, TypeError):
                pass
        event.accept()


def main() -> int:
    from application_module.pressure_studio_entry import main as standalone_main
    return standalone_main()


# Shared by the production Plan page and pressure_workflow_studio.pyw.
