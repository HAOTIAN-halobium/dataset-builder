"""PySide6 read-only shell for Desktop-S2.

The shell projects immutable fixture snapshots.  It deliberately exposes no
operator-command dispatcher and owns no camera, pump, recorder, writer or
scientific state.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import time
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets
from shiboken6 import isValid

from application_module.route_contract import (
    CANONICAL_ROUTES as STAGES,
)
from application_module.route_contract import (
    ROUTE_LABELS as STAGE_LABELS,
)
from config.product_version import PRODUCT_VERSION
from config.system_settings import Config
from runtime_module.operator_command_registry import CommandRegistry
from runtime_module.runtime_observability import StageMetrics, WindowedRateMeter
from runtime_module import route_timing_trace
from runtime_module.desktop_command_specs import build_desktop_command_registry
from ui_module.live_run_snapshot import (
    LiveRunSnapshot,
    LiveRunSnapshotContractError,
)
from ui_module.desktop_theme import (
    ACADEMIC_INSTRUMENT_DARK,
    ACADEMIC_INSTRUMENT_LIGHT,
    DENSITIES,
    FONT_SCALES,
    THEMES,
    shell_icon,
    shell_palette,
    shell_stylesheet,
)
from ui_module.desktop_ui_controls import (
    AtomicTextField,
    ContentWidthController,
    FormLabelColumnController,
    ResponsiveColumn,
    SemanticThemeSplitter,
    install_responsive_columns,
)

MOTION_FAST_MS = 80
MOTION_PAGE_MS = 140


def _text(value: Any, fallback: str = "—") -> str:
    if value is None:
        return fallback
    if isinstance(value, bool):
        return "YES" if value else "NO"
    rendered = str(value).strip()
    return rendered or fallback


def _number(value: Any, digits: int = 1, suffix: str = "") -> str:
    if value is None or isinstance(value, bool):
        return "—"
    try:
        rendered = f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return _text(value)
    return f"{rendered}{suffix}"


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_sequence(value: Any) -> Sequence[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _page_layout(
    page: QtWidgets.QWidget,
    title: str,
    lead: str,
) -> QtWidgets.QVBoxLayout:
    """Create the common workflow-page frame without adding a card."""

    page.setObjectName("workflowPage")
    page.setProperty("shellFormSurface", True)
    outer = QtWidgets.QVBoxLayout(page)
    outer.setContentsMargins(28, 20, 28, 26)
    outer.setSpacing(14)
    heading_box = QtWidgets.QVBoxLayout()
    heading_box.setSpacing(2)
    heading = QtWidgets.QLabel(title)
    heading.setObjectName("productTitle")
    heading_box.addWidget(heading)
    if lead:
        description = QtWidgets.QLabel(lead)
        description.setObjectName("pageLead")
        description.setWordWrap(True)
        heading_box.addWidget(description)
    outer.addLayout(heading_box)
    return outer


def _growing_form_layout() -> QtWidgets.QFormLayout:
    """Return a font-safe form that wraps before either column clips."""

    form = QtWidgets.QFormLayout()
    form.setFieldGrowthPolicy(
        QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
    )
    form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFormAlignment(
        QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop
    )
    form.setLabelAlignment(
        QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
    )
    return form


class AnimatedStageNavigation(QtWidgets.QListWidget):
    """Navigation with separate viewed-page and live-runtime signals."""

    reserveWidthRequested = QtCore.Signal(int)

    EXPANDED_WIDTH = 220
    REST_WIDTH = 48
    SELECTION_MS = 140
    SELECTION_EDGE_WIDTH = 3.0
    SELECTION_TRAIL_WIDTH = 52.0
    SELECTION_MENISCUS_DEPTH = 28.0

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("stageNavigation")
        self.setProperty("selectionRail", "right-edge-seamless-fade")
        self.setProperty("selectionGradient", "fast-light-curved-tail")
        self.setProperty("selectionCurveDirection", "inward-concave")
        self.setProperty("selectionMeniscusDepth", self.SELECTION_MENISCUS_DEPTH)
        self.setProperty("selectionFadeSurface", "theme-panel")
        self.setProperty("selectionSurface", "none")
        self.setProperty("compactSelection", "edge-only")
        self.setProperty("selectionTextWeight", "static")
        self.setProperty("runtimeMarkerStyle", "dead-front-yellow-dot")
        self.setProperty("restMode", "icons-only-all-pages")
        self.setProperty("hoverReveal", "labels-only-overlay")
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setIconSize(QtCore.QSize(24, 24))
        self.setFixedWidth(self.REST_WIDTH)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._theme = ACADEMIC_INSTRUMENT_LIGHT
        self._selected_progress = 1.0
        self._previous_row = -1
        self._compact_mode = True
        self._keyboard_focus_active = False
        self._drawer_width = float(self.REST_WIDTH)
        self._selection_animation = QtCore.QVariantAnimation(self)
        self._selection_animation.setDuration(self.SELECTION_MS)
        self._selection_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._selection_animation.valueChanged.connect(self._selection_tick)
        self._drawer_animation = QtCore.QVariantAnimation(self)
        self._drawer_animation.setDuration(MOTION_FAST_MS)
        self._drawer_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._drawer_animation.valueChanged.connect(self._drawer_tick)
        self.setItemDelegate(_StageNavigationDelegate(self))
        self.currentRowChanged.connect(self._animate_selection)

    def set_theme(self, theme: Any) -> None:
        self._theme = theme
        self.viewport().update()

    def set_active_stage(self, stage: str) -> None:
        changed = False
        for row in range(self.count()):
            item = self.item(row)
            if item is not None:
                active = item.data(QtCore.Qt.ItemDataRole.UserRole) == stage
                role = QtCore.Qt.ItemDataRole.UserRole + 1
                if item.data(role) != active:
                    item.setData(role, active)
                    changed = True
        if changed:
            self.viewport().update()

    def set_compact_mode(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._compact_mode == enabled:
            return
        self._compact_mode = enabled
        if enabled:
            self._keyboard_focus_active = False
        reserve = self.REST_WIDTH if enabled else self.EXPANDED_WIDTH
        self.reserveWidthRequested.emit(reserve)
        self._animate_drawer(reserve)

    @property
    def compact_mode(self) -> bool:
        return self._compact_mode

    @property
    def drawer_width(self) -> int:
        return round(self._drawer_width)

    def selection_strength(self, row: int) -> float:
        current = self.currentRow()
        if row == current:
            return self._selected_progress
        if row == self._previous_row:
            return 1.0 - self._selected_progress
        return 0.0

    @QtCore.Slot(int)
    def _animate_selection(self, row: int) -> None:
        old = self._previous_row
        if old == row:
            return
        self._previous_row = old if old >= 0 else row
        self._selection_animation.stop()
        self._selection_animation.setStartValue(0.0)
        self._selection_animation.setEndValue(1.0)
        self._selection_animation.start()

    @QtCore.Slot(object)
    def _selection_tick(self, value: Any) -> None:
        self._selected_progress = float(value)
        self.viewport().update()
        if self._selected_progress >= 1.0:
            self._previous_row = self.currentRow()

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        if self._compact_mode and not self._keyboard_focus_active:
            self._animate_drawer(self.REST_WIDTH)
        super().leaveEvent(event)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        if self._compact_mode:
            self._animate_drawer(self.EXPANDED_WIDTH)
        super().enterEvent(event)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        keyboard_reasons = {
            QtCore.Qt.FocusReason.TabFocusReason,
            QtCore.Qt.FocusReason.BacktabFocusReason,
            QtCore.Qt.FocusReason.ShortcutFocusReason,
        }
        self._keyboard_focus_active = event.reason() in keyboard_reasons
        if self._compact_mode and self._keyboard_focus_active:
            self._animate_drawer(self.EXPANDED_WIDTH)
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        self._keyboard_focus_active = False
        if self._compact_mode and not self.underMouse():
            self._animate_drawer(self.REST_WIDTH)
        super().focusOutEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._keyboard_focus_active = False
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if self._compact_mode and event.key() == QtCore.Qt.Key.Key_Escape:
            self._animate_drawer(self.REST_WIDTH)
            event.accept()
            return
        super().keyPressEvent(event)

    def _animate_drawer(self, target: int) -> None:
        self._drawer_animation.stop()
        self._drawer_animation.setStartValue(self._drawer_width)
        self._drawer_animation.setEndValue(float(target))
        self._drawer_animation.start()

    @QtCore.Slot(object)
    def _drawer_tick(self, value: Any) -> None:
        self._drawer_width = float(value)
        self.setFixedWidth(round(self._drawer_width))
        self.viewport().update()


class _StageNavigationDelegate(QtWidgets.QStyledItemDelegate):
    def sizeHint(
        self,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> QtCore.QSize:
        del option, index
        navigation = self.parent()
        width = (
            navigation.drawer_width
            if isinstance(navigation, AnimatedStageNavigation)
            else AnimatedStageNavigation.EXPANDED_WIDTH
        )
        return QtCore.QSize(width, 62)

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
    ) -> None:
        navigation = self.parent()
        if not isinstance(navigation, AnimatedStageNavigation):
            super().paint(painter, option, index)
            return
        theme = navigation._theme
        row = index.row()
        selected = navigation.selection_strength(row)
        rect = option.rect.adjusted(0, 2, 0, -2)
        compact = rect.width() < 84
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        if selected > 0.0:
            focus = QtGui.QColor(theme.focus)
            surface = QtGui.QColor(theme.panel)
            trail_right = float(option.rect.right()) + 1.0
            edge = QtGui.QColor(focus)
            edge.setAlpha(round(220 * selected))
            if compact:
                painter.fillRect(
                    QtCore.QRectF(
                        trail_right - navigation.SELECTION_EDGE_WIDTH,
                        rect.top(),
                        navigation.SELECTION_EDGE_WIDTH,
                        rect.height(),
                    ),
                    edge,
                )
            else:
                trail_width = navigation.SELECTION_TRAIL_WIDTH * selected
                trail = QtCore.QRectF(
                    trail_right - trail_width,
                    rect.top(),
                    trail_width,
                    rect.height(),
                )
                gradient = QtGui.QLinearGradient(trail.left(), 0.0, trail.right(), 0.0)

                def blend(amount: float) -> QtGui.QColor:
                    weight = max(0.0, min(1.0, amount * selected))
                    return QtGui.QColor(
                        round(surface.red() + (focus.red() - surface.red()) * weight),
                        round(
                            surface.green() + (focus.green() - surface.green()) * weight
                        ),
                        round(
                            surface.blue() + (focus.blue() - surface.blue()) * weight
                        ),
                    )

                # The meniscus terminates in the exact navigation surface. The
                # pale body and solid focus edge remain separate so neither
                # theme produces a visible cut line.
                gradient.setColorAt(0.0, surface)
                gradient.setColorAt(0.18, surface)
                gradient.setColorAt(0.46, blend(0.05))
                gradient.setColorAt(0.82, blend(0.11))
                gradient.setColorAt(1.0, blend(0.16))
                curved_tail = QtGui.QPainterPath()
                curved_tail.moveTo(trail.right(), trail.top())
                curved_tail.lineTo(trail.right(), trail.bottom())
                curve_x = trail.left() + 4.0
                control_x = curve_x + navigation.SELECTION_MENISCUS_DEPTH
                curved_tail.lineTo(curve_x, trail.bottom())
                curved_tail.cubicTo(
                    control_x,
                    trail.bottom() - trail.height() * 0.18,
                    control_x,
                    trail.top() + trail.height() * 0.18,
                    curve_x,
                    trail.top(),
                )
                curved_tail.closeSubpath()
                painter.fillPath(curved_tail, gradient)
                painter.fillRect(
                    QtCore.QRectF(
                        trail_right - navigation.SELECTION_EDGE_WIDTH,
                        rect.top(),
                        navigation.SELECTION_EDGE_WIDTH,
                        rect.height(),
                    ),
                    edge,
                )
        icon_left = rect.center().x() - 12 if compact else rect.left() + 20
        icon_rect = QtCore.QRect(icon_left, rect.center().y() - 12, 24, 24)
        stage = str(index.data(QtCore.Qt.ItemDataRole.UserRole) or "")
        icon = shell_icon(
            stage,
            theme.focus if row == navigation.currentRow() else theme.text_secondary,
        )
        icon.paint(
            painter,
            icon_rect,
            QtCore.Qt.AlignmentFlag.AlignCenter,
            QtGui.QIcon.Mode.Active if selected > 0.0 else QtGui.QIcon.Mode.Normal,
        )
        # Stage indication is independent of page selection; unlit means absent.
        if bool(index.data(QtCore.Qt.ItemDataRole.UserRole + 1)):
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor("#e6bf52"))
            painter.drawEllipse(
                QtCore.QPointF(icon_rect.right() + 2.0, icon_rect.top() + 1.0),
                3.0,
                3.0,
            )
        painter.setPen(
            QtGui.QColor(
                theme.focus if row == navigation.currentRow() else theme.text_primary
            )
        )
        font = option.font
        font.setFamily("Segoe UI")
        font.setWeight(QtGui.QFont.Weight.Normal)
        font.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, 0.7)
        painter.setFont(font)
        if not compact:
            text_rect = rect.adjusted(56, 2, -16, -2)
            display_text = str(
                index.data(QtCore.Qt.ItemDataRole.DisplayRole) or ""
            ).replace(" / ", "\n")
            painter.drawText(
                text_rect,
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter,
                display_text,
            )
        painter.restore()


class ProductMarkButton(QtWidgets.QToolButton):
    """Compact product nameplate with large initials and restrained small caps."""

    themeToggleRequested = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        self._theme = ACADEMIC_INSTRUMENT_LIGHT
        self.setObjectName("productMark")
        self.setText("DATASET BUILDER")
        self.setProperty("typography", "small-caps-initials")
        self.setProperty("commonBaseline", True)
        self.setProperty("hoverCue", False)
        self.setArrowType(QtCore.Qt.ArrowType.NoArrow)
        self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        self.setToolTip("")
        self.setAccessibleName("Dataset Builder")
        from ui_module.product_identity import ProductIdentity
        self.identity = ProductIdentity(self)
        self.identity.setGeometry(0, 4, 40, 40)

    def set_running(self, running: bool) -> None:
        self.identity.set_running(running)

    def set_theme(self, theme: Any) -> None:
        self._theme = theme
        self.identity.ink = str(theme.text_primary)
        self.identity.update()
        self.update()

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(324, 48)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.themeToggleRequested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        from ui_module.product_identity import draw_title
        painter = QtGui.QPainter(self)
        draw_title(painter, QtCore.QRectF(48, 0, self.width()-48, self.height()), self._theme.text_primary)
        painter.end()


class ContrastCheckBox(QtWidgets.QCheckBox):
    """Native checkbox with an explicit high-contrast checked hook."""

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self._dark_theme = False
        self._checked_fill = ACADEMIC_INSTRUMENT_LIGHT.focus

    def set_theme(self, theme: Any) -> None:
        self._dark_theme = theme is not ACADEMIC_INSTRUMENT_LIGHT
        self._checked_fill = str(theme.focus)
        self.update()

    @property
    def check_mark_color(self) -> str:
        return "#000000" if self._dark_theme else "#ffffff"

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        if self.checkState() != QtCore.Qt.CheckState.Checked:
            return
        option = QtWidgets.QStyleOptionButton()
        self.initStyleOption(option)
        indicator = self.style().subElementRect(
            QtWidgets.QStyle.SubElement.SE_CheckBoxIndicator,
            option,
            self,
        )
        if not indicator.isValid():
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(self._checked_fill))
        painter.drawRoundedRect(
            QtCore.QRectF(indicator).adjusted(0.5, 0.5, -0.5, -0.5),
            3.0,
            3.0,
        )
        pen = QtGui.QPen(QtGui.QColor(self.check_mark_color), 2.6)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        left = indicator.left() + indicator.width() * 0.23
        middle = indicator.left() + indicator.width() * 0.43
        right = indicator.left() + indicator.width() * 0.78
        upper = indicator.top() + indicator.height() * 0.31
        centre = indicator.top() + indicator.height() * 0.70
        painter.drawLine(
            QtCore.QPointF(left, indicator.center().y()),
            QtCore.QPointF(middle, centre),
        )
        painter.drawLine(
            QtCore.QPointF(middle, centre),
            QtCore.QPointF(right, upper),
        )
        painter.end()


class HoverExpandScrollBar(QtWidgets.QScrollBar):
    """Compatibility name for the fixed-geometry low-glare shell scrollbar."""

    RAIL_THICKNESS = 12

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation = QtCore.Qt.Orientation.Vertical,
    ) -> None:
        super().__init__(orientation)
        self._theme = ACADEMIC_INSTRUMENT_LIGHT
        self._hovered = False
        self._dragging = False
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        if orientation == QtCore.Qt.Orientation.Vertical:
            self.setFixedWidth(self.RAIL_THICKNESS)
        else:
            self.setFixedHeight(self.RAIL_THICKNESS)

    def set_theme(self, theme: Any) -> None:
        self._theme = theme
        self.update()

    @property
    def resting_handle_width(self) -> int:
        return self.RAIL_THICKNESS

    @property
    def expanded_handle_width(self) -> int:
        return self.RAIL_THICKNESS

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self._dragging = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        self._dragging = False
        self.update()

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(self._theme.panel))
        border_pen = QtGui.QPen(QtGui.QColor(self._theme.border))
        border_pen.setWidth(1)
        painter.setPen(border_pen)
        if self.orientation() == QtCore.Qt.Orientation.Vertical:
            painter.drawLine(0, 0, 0, self.height())
        else:
            painter.drawLine(0, 0, self.width(), 0)
        if self.maximum() <= self.minimum():
            painter.end()
            return
        option = QtWidgets.QStyleOptionSlider()
        self.initStyleOption(option)
        slider = self.style().subControlRect(
            QtWidgets.QStyle.ComplexControl.CC_ScrollBar,
            option,
            QtWidgets.QStyle.SubControl.SC_ScrollBarSlider,
            self,
        )
        if not slider.isValid():
            painter.end()
            return
        colour = QtGui.QColor(self._theme.border_strong)
        if self._dragging or self.hasFocus():
            colour = QtGui.QColor(self._theme.focus)
        elif self._hovered:
            colour = QtGui.QColor(self._theme.text_disabled)
        painter.fillRect(slider, colour)
        painter.end()


class ReadOnlySection(QtWidgets.QFrame):
    def __init__(self, title: str, *, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sectionFrame")
        self.layout_box = QtWidgets.QVBoxLayout(self)
        self.layout_box.setContentsMargins(12, 10, 12, 11)
        self.layout_box.setSpacing(8)
        heading = QtWidgets.QLabel(title.upper())
        heading.setObjectName("sectionTitle")
        self.layout_box.addWidget(heading)

    def add_widget(self, widget: QtWidgets.QWidget, stretch: int = 0) -> None:
        self.layout_box.addWidget(widget, stretch)


class ReceiptPathLabel(QtWidgets.QLabel):
    """Keep a long path copyable without increasing the page's minimum width."""

    def __init__(self) -> None:
        super().__init__()
        self.full_path = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:
        self.full_path = text
        self.setToolTip(text + "\nRight-click to copy the full path")
        self._refresh_text()

    def _refresh_text(self) -> None:
        super().setText(self.fontMetrics().elidedText(self.full_path, QtCore.Qt.TextElideMode.ElideMiddle, max(1, self.width())))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refresh_text()

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        menu = QtWidgets.QMenu(self)
        copy = menu.addAction("Copy full path")
        if menu.exec(event.globalPos()) == copy:
            QtWidgets.QApplication.clipboard().setText(self.full_path)


class KeyValueSection(ReadOnlySection):
    def __init__(
        self,
        title: str,
        fields: Iterable[tuple[str, str]],
        *,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(title, parent=parent)
        host = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        self.values: dict[str, QtWidgets.QLabel] = {}
        for row, (key, label) in enumerate(fields):
            name = QtWidgets.QLabel(label)
            name.setObjectName("fieldName")
            value = ReceiptPathLabel() if key in {"receipt", "structured"} else QtWidgets.QLabel("—")
            value.setObjectName("identityValue")
            value.setTextInteractionFlags(
                QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            )
            value.setWordWrap(not isinstance(value, ReceiptPathLabel))
            grid.addWidget(name, row, 0, QtCore.Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 1)
            self.values[key] = value
        grid.setColumnStretch(1, 1)
        self.add_widget(host)

    def set_values(self, values: Mapping[str, Any]) -> None:
        for key, label in self.values.items():
            label.setText(_text(values.get(key)))


class ReadOnlyTable(QtWidgets.QTableWidget):
    def __init__(
        self,
        headers: Sequence[str],
        column_policies: Sequence[ResponsiveColumn] | None = None,
    ) -> None:
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(list(headers))
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        policies = tuple(column_policies or ())
        if not policies:
            policies = tuple(
                ResponsiveColumn(
                    "elastic" if column == len(headers) - 1 else "content",
                    minimum=120 if column == len(headers) - 1 else 72,
                    maximum=260,
                    weight=2 if column == len(headers) - 1 else 1,
                )
                for column in range(len(headers))
            )
        self.column_controller = install_responsive_columns(self, policies)

    def set_rows(self, rows: Iterable[Sequence[Any]]) -> None:
        normalized = [tuple(row) for row in rows]
        changed = self.rowCount() != len(normalized)
        if changed:
            self.setRowCount(len(normalized))
        for row_index, row in enumerate(normalized):
            for column in range(self.columnCount()):
                value = row[column] if column < len(row) else None
                text = _text(value)
                existing = self.item(row_index, column)
                if existing is not None and existing.text() == text:
                    continue
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                self.setItem(row_index, column, item)
                changed = True
        if changed:
            self.resizeRowsToContents()
            self.column_controller.schedule()

    def fit_to_rows(self) -> None:
        height = self.horizontalHeader().height()
        height += sum(self.rowHeight(row) for row in range(self.rowCount()))
        height += self.frameWidth() * 2 + 8
        self.setFixedHeight(max(height, self.horizontalHeader().height() + 34))

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.FontChange:
            # Unchanged data no longer rebuilds rows on every Live snapshot;
            # font changes still need an explicit height recalculation.
            self.resizeRowsToContents()


class ScientificVideoViewport(QtWidgets.QLabel):
    def __init__(self, empty_text: str = "NO LIVE FRAME") -> None:
        super().__init__(empty_text)
        self.setObjectName("videoViewport")
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(560, 360)
        self._image = QtGui.QImage()
        self._source_pixmap = QtGui.QPixmap()
        self._display_pixmap = QtGui.QPixmap()
        self._empty_text = str(empty_text)
        self._refresh_pending = False
        self._image_generation = 0
        self._painted_generation = 0
        self._paint_rate = WindowedRateMeter("ui_painted_image_rate")
        self._paint_timings = StageMetrics(
            ("video_paint_ms",), enabled=True, sample_capacity=128, sample_every=8,
        )

    def set_empty_text(self, text: str) -> None:
        self._empty_text = str(text)
        if self._image.isNull():
            self.setText(self._empty_text)

    def set_image(self, image: QtGui.QImage | None) -> None:
        self._image = QtGui.QImage() if image is None else image.copy()
        # Convert the source pixel format once, shared by screen and recording.
        self._source_pixmap = QtGui.QPixmap.fromImage(self._image)
        self._image_generation += 1
        self._refresh_pixmap()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        started = time.perf_counter()
        trace = route_timing_trace.begin()
        try:
            super().paintEvent(event)
            if not self._image.isNull():
                painter = QtGui.QPainter(self)
                try:
                    self.paint_image(painter, QtCore.QRectF(self.rect()))
                finally:
                    painter.end()
        finally:
            self._paint_timings.record("video_paint_ms", (time.perf_counter() - started) * 1000)
            route_timing_trace.end("video_paint", trace, width=self.width(), height=self.height(),
                                   dpr=self.devicePixelRatioF(), window_active=self.window().isActiveWindow())
        # Count painted image updates, not timer callbacks or repeated repaints
        # of the same image. This is Qt paint evidence, not monitor scan-out FPS.
        if not self._image.isNull() and self._painted_generation != self._image_generation:
            self._painted_generation = self._image_generation
            self._paint_rate.mark()

    def presentation_health(self) -> dict[str, Any]:
        rate = self._paint_rate.snapshot()
        return {"ui_fps": rate["rate_hz"], "last_present_age_sec": rate["last_event_age_sec"],
                "painted_image_count": rate["total_count"], "metric_scope": "qt_painted_image_updates",
                "paint_timing": self._paint_timings.snapshot()}

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        if self._refresh_pending:
            return
        self._refresh_pending = True
        QtCore.QTimer.singleShot(16, self._flush_refresh)

    def _flush_refresh(self) -> None:
        self._refresh_pending = False
        self._refresh_pixmap()

    def _refresh_pixmap(self) -> None:
        # Retain the source pixels. Pre-scaling to QWidget.size() loses detail
        # before Qt maps logical coordinates to high-DPI screen pixels.
        self._display_pixmap = QtGui.QPixmap()
        if self._image.isNull():
            self.clear()
            self.setText(self._empty_text)
            self.update()
            return
        if self.text():
            self.setText('')
        # QLabel.setPixmap invalidates the containing layout on every frame.
        # The stage owns geometry; changing pixels requires paint only.
        self.update()

    def paint_image(self, painter: QtGui.QPainter, bounds: QtCore.QRectF) -> None:
        """Sample the source once at the destination device's resolution."""
        if self._image.isNull() or bounds.isEmpty():
            return
        size = QtCore.QSizeF(self._image.size())
        size.scale(bounds.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
        target = QtCore.QRectF(QtCore.QPointF(), size)
        target.moveCenter(bounds.center())
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(target, self._source_pixmap,
                           QtCore.QRectF(self._source_pixmap.rect()))
        painter.restore()

    def pixmap(self) -> QtGui.QPixmap:
        """On-demand inspection only; production painting uses the source image."""
        ratio = self.devicePixelRatioF()
        if not self._image.isNull() and (self._display_pixmap.isNull()
                                       or self._display_pixmap.devicePixelRatioF() != ratio):
            self._display_pixmap = QtGui.QPixmap.fromImage(self._image).scaled(
                self.size() * ratio, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self._display_pixmap.setDevicePixelRatio(ratio)
        return self._display_pixmap


class LandscapeVideoStage(QtWidgets.QWidget):
    """Keep the scientific image landscape and source-aspect-correct."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("videoStage")
        self.setMinimumSize(640, 420)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self.video = ScientificVideoViewport("NO LIVE FRAME")
        self.video.setParent(self)
        # The stage owns aspect-preserving sizing, including compact drawer layouts.
        # A minimum on its child would enlarge the frame beyond the stage and crop it.
        self.video.setMinimumSize(0, 0)
        self._aspect_ratio = 4.0 / 3.0
        self._position_pending = False

    def set_image(self, image: QtGui.QImage | None) -> None:
        if image is not None and not image.isNull() and image.height() > 0:
            self._aspect_ratio = image.width() / image.height()
        self.video.set_image(image)
        self._position_video()

    def render_recording(self, painter: QtGui.QPainter, origin: QtCore.QPoint) -> None:
        """Render the video from source pixels, avoiding QWidget's DPI cache."""
        painter.save()
        try:
            painter.translate(origin)
            option = QtWidgets.QStyleOption()
            option.initFrom(self)
            painter.fillRect(self.rect(), self.palette().window())
            self.style().drawPrimitive(QtWidgets.QStyle.PrimitiveElement.PE_Widget,
                                      option, painter, self)
            if self.video._image.isNull():
                self.video.render(painter, self.video.pos())
            else:
                self.video.paint_image(painter, QtCore.QRectF(self.video.geometry()))
            # Preserve visible stage overlays in their QWidget stacking order.
            # The source video is the only child with a separate rendering path.
            for child in self.children():
                if isinstance(child, QtWidgets.QWidget) and child is not self.video and not child.isHidden():
                    child.render(painter, child.pos())
        finally:
            painter.restore()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._position_pending:
            return
        self._position_pending = True
        QtCore.QTimer.singleShot(16, self._flush_position_video)

    def _flush_position_video(self) -> None:
        self._position_pending = False
        self._position_video()

    def _position_video(self) -> None:
        available = self.rect().adjusted(12, 12, -12, -12)
        if available.width() <= 0 or available.height() <= 0:
            return
        width = available.width()
        height = round(width / self._aspect_ratio)
        if height > available.height():
            height = available.height()
            width = round(height * self._aspect_ratio)
        x = available.x() + (available.width() - width) // 2
        y = available.y() + (available.height() - height) // 2
        self.video.setGeometry(x, y, width, height)


class LiveObservationStrip(QtWidgets.QFrame):
    """Fixed projection of existing calibration and pressure-clock owners."""

    calibrationRequested = QtCore.Signal()
    calibrationConfirmed = QtCore.Signal()
    calibrationCancelled = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        self._calibration_available = False
        self.calibration_ready = False
        self._calibration_reason = ""
        self._pending_command_id: int | None = None
        self.setObjectName("liveObservationStrip")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(10)
        self.calibration_state = QtWidgets.QLabel("CAL · NOT AVAILABLE")
        self.calibration_state.setObjectName("liveObservationPrimary")
        self.calibration_state.setWordWrap(True)
        self.calibration_scale = QtWidgets.QLabel('—', self)
        self.calibration_scale.setObjectName('liveCalibrationScale')
        self.calibration_scale.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.calibration_scale.hide()
        self.calibration_button = QtWidgets.QPushButton("CALIBRATE")
        self.calibration_button.setObjectName("liveCalibrationCommand")
        self.calibration_button.setAccessibleName("Open calibration workspace")
        self.calibration_button.clicked.connect(self.calibrationRequested)
        self.command_clock = QtWidgets.QLabel("COND C  —")
        self.command_clock.setObjectName("liveObservationClock")
        self.ready_clock = QtWidgets.QLabel("READY  —")
        self.ready_clock.setObjectName("liveObservationClock")
        layout.addWidget(self.calibration_state, 1)
        layout.addWidget(self.calibration_button)
        self.calibration_confirm = QtWidgets.QPushButton("CONFIRM CALIBRATION")
        self.calibration_cancel = QtWidgets.QPushButton("CANCEL CANDIDATE")
        self.calibration_confirm.clicked.connect(self.calibrationConfirmed)
        self.calibration_cancel.clicked.connect(self.calibrationCancelled)
        layout.addWidget(self.calibration_confirm)
        layout.addWidget(self.calibration_cancel)
        self._candidate_commands: dict[str, bool] = {}
        self.calibration_confirm.hide()
        self.calibration_cancel.hide()
        layout.addWidget(self.command_clock)
        layout.addWidget(self.ready_clock)

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        calibration = _as_mapping(snapshot.path("vision", "calibration", default={}))
        self.calibration_ready = bool(calibration.get('active_snapshot_id') and
                                      (calibration.get('geometry_ready') or calibration.get('active_um_per_pixel')) and
                                      calibration.get('phase') == 'idle')
        self.calibration_binding = calibration.get("frame_binding")
        phase = _text(calibration.get("phase"), "unavailable").upper()
        scale = calibration.get("active_um_per_pixel")
        scale_text = _number(scale, 4, " µm/px") if scale is not None else "NO SCALE"
        candidate = " · CANDIDATE" if calibration.get("candidate_available") else ""
        self.calibration_scale.setText(scale_text if scale is not None else 'PIXEL ONLY' if calibration.get('geometry_ready') else '—')
        self.calibration_state.setText(
            f"{phase}" + (' · CANDIDATE NOT APPLIED' if candidate else '')
            if self.property('drawerPresentation') else f"CAL · {phase} · {scale_text}{candidate}")

        command = next(
            (
                _as_mapping(item)
                for item in snapshot.sequence("commands")
                if _text(_as_mapping(item).get("command_id"))
                == "run.open_calibration_workspace"
            ),
            {},
        )
        available = bool(calibration.get("action_available")) and bool(
            command.get("available")
        )
        reason = _text(command.get("reason") or calibration.get("reason"), "")
        self._candidate_commands = {
            str(_as_mapping(item).get("command_id")): bool(_as_mapping(item).get("available"))
            for item in snapshot.sequence("commands")
        }
        self._calibration_available = available
        self._calibration_reason = reason
        self._refresh_calibration_command()
        self.calibration_state.setToolTip(reason)

        clock = _as_mapping(
            snapshot.path("plan", "pressure_condition_clock", default={})
        )
        self.command_clock.setText(
            f"COND C  {_number(clock.get('command_elapsed_sec'), 1, ' s')}"
        )
        ready = bool(clock.get("pressure_ready")) and clock.get('state') == 'ready'
        self.ready_clock.setText(
            f"READY  {_number(clock.get('ready_elapsed_sec'), 1, ' s')}"
            if ready
            else "READY  —"
        )
        if self.ready_clock.property("ready") != ready:
            self.ready_clock.setProperty("ready", ready)
            self.ready_clock.style().unpolish(self.ready_clock)
            self.ready_clock.style().polish(self.ready_clock)

    def set_pending_command_id(self, command_id: int | None) -> None:
        self._pending_command_id = command_id
        self._refresh_calibration_command()

    def _refresh_calibration_command(self) -> None:
        pending = self._pending_command_id is not None
        for button, command in (
            (self.calibration_confirm, "run.confirm_calibration"),
            (self.calibration_cancel, "run.cancel_calibration"),
        ):
            available = self._candidate_commands.get(command, False)
            button.setVisible(available)
            button.setEnabled(available and not pending)
        self.calibration_button.setEnabled(self._calibration_available and not pending)
        self.calibration_button.setText("CALIBRATION PENDING" if pending else "CALIBRATE")
        self.calibration_button.setToolTip(
            f"Queued command #{self._pending_command_id}"
            if pending
            else self._calibration_reason
        )


class MetricReadout(QtWidgets.QWidget):
    def __init__(self, title: str, *, qualifier: str | None = None) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.heading = QtWidgets.QLabel(title.upper(), self)
        self.heading.setObjectName("eyebrow")
        self.heading.setWordWrap(True)
        self.qualifier = QtWidgets.QLabel((qualifier or "").upper(), self)
        self.qualifier.setObjectName("runMetricQualifier")
        self.qualifier.setVisible(bool(qualifier))
        self.value = QtWidgets.QLabel("—", self)
        self.value.setObjectName("metricHero")
        self.value.setWordWrap(True)
        self.value.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.NoTextInteraction
        )
        heading_row = QtWidgets.QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(7)
        heading_row.addWidget(self.heading, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        heading_row.addWidget(self.qualifier, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        layout.addLayout(heading_row)
        layout.addWidget(self.value)

    def set_value(self, value: Any) -> None:
        self.value.setText(_text(value))


def _channel_color(channel: Mapping[str, Any]) -> str:
    candidate = str(channel.get("color") or "").strip()
    if candidate and QtGui.QColor(candidate).isValid():
        return candidate
    logical_id = _text(channel.get("logical_id"), "unknown")
    raise ValueError(
        f"pressure channel {logical_id!r} has no valid shared configuration colour"
    )


class PressureChannelReadout(QtWidgets.QFrame):
    """Compact, non-interactive live pressure card for one logical channel."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("runPressureCard")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setMinimumWidth(112)
        self.setMaximumWidth(128)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 7)
        layout.setSpacing(2)
        layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.accent = QtWidgets.QFrame()
        self.accent.setObjectName("runPressureAccent")
        self.accent.setFixedHeight(3)
        layout.addWidget(self.accent)
        header = QtWidgets.QVBoxLayout()
        header.setContentsMargins(0, 1, 0, 0)
        header.setSpacing(0)
        self.name = QtWidgets.QLabel("CHANNEL")
        self.name.setObjectName("runPressureName")
        self.physical = QtWidgets.QLabel("UNMAPPED")
        self.physical.setObjectName("runPressurePhysical")
        header.addWidget(self.name)
        header.addWidget(self.physical)
        layout.addLayout(header)
        actual_row = QtWidgets.QHBoxLayout()
        actual_row.setContentsMargins(0, 0, 0, 0)
        actual_row.setSpacing(5)
        self.actual = QtWidgets.QLabel("—")
        self.actual.setObjectName("runPressureActual")
        self.unit = QtWidgets.QLabel("mbar")
        self.unit.setObjectName("runPressureUnit")
        actual_row.addWidget(self.actual)
        actual_row.addWidget(self.unit, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        actual_row.addStretch(1)
        layout.addLayout(actual_row)
        self.target = QtWidgets.QLabel("SET —")
        self.target.setObjectName("runPressureTarget")
        layout.addWidget(self.target)
        self._full_name = "CHANNEL"
        self._full_physical = "UNMAPPED"
        self._channel_style_color: str | None = None

    def set_channel(self, channel: Mapping[str, Any], index: int) -> None:
        color = _channel_color(channel)
        if color != self._channel_style_color:
            self._channel_style_color = color
            self.setStyleSheet(
                "QFrame#runPressureCard {background-color: transparent;"
                f"border: 1px solid {color}; border-radius: 0px;}}"
            )
            self.accent.setStyleSheet(f"background-color: {color}; border: none;")
            self.name.setStyleSheet(f"color: {color};")
        display_name = channel.get("display_name") or channel.get("logical_id")
        self._full_name = _text(display_name, f"CHANNEL {index + 1}").upper()
        physical_index = channel.get("physical_index")
        if isinstance(physical_index, int) and not isinstance(physical_index, bool):
            self._full_physical = f"PHYSICAL {physical_index + 1}"
        else:
            self._full_physical = "UNMAPPED"
        unit = _text(channel.get("unit"), "mbar")
        self.actual.setText(_number(channel.get("actual"), 1))
        self.actual.setToolTip(
            f"Last readback before Live ended: {_number(channel.get('last_actual'), 1)} {unit}"
            if channel.get("last_actual") is not None else "Current pressure readback"
        )
        self.unit.setText(unit)
        self.target.setText(f"SET  {_number(channel.get('target'), 1)} {unit}")
        self._refresh_elided_labels()

    def _refresh_elided_labels(self) -> None:
        width = max(32, self.contentsRect().width() - 16)
        for label, complete in (
            (self.name, self._full_name),
            (self.physical, self._full_physical),
        ):
            label.setText(
                label.fontMetrics().elidedText(
                    complete,
                    QtCore.Qt.TextElideMode.ElideRight,
                    width,
                )
            )
            label.setToolTip(complete)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refresh_elided_labels()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in {
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.StyleChange,
        }:
            self._refresh_elided_labels()


class PressureChannelDeck(QtWidgets.QFrame):
    """One-to-four-channel pressure instrument with no channel invention."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("runPressureDeck")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)
        heading = QtWidgets.QLabel("PRESSURE")
        heading.setObjectName("runHudEyebrow")
        outer.addWidget(heading)
        self.card_grid = QtWidgets.QGridLayout()
        self.card_grid.setContentsMargins(0, 0, 0, 0)
        self.card_grid.setHorizontalSpacing(7)
        self.card_grid.setVerticalSpacing(7)
        outer.addLayout(self.card_grid)
        self.empty = QtWidgets.QLabel("NO PRESSURE CHANNELS CONFIGURED")
        self.empty.setObjectName("runHudSecondary")
        self.empty.setWordWrap(True)
        self.card_grid.addWidget(self.empty, 0, 0, 1, 2)
        self.cards: list[PressureChannelReadout] = []

    def set_channels(self, channels: Sequence[Any]) -> None:
        # Keep the live instruments alive: recreating every card per snapshot
        # repeatedly rebuilds layouts/styles and can prevent a card being painted.
        visible_channels = channels[:4]
        while len(self.cards) > len(visible_channels):
            card = self.cards.pop()
            self.card_grid.removeWidget(card)
            card.hide()
            card.setParent(None)
            card.deleteLater()
        self.empty.setVisible(not channels)
        while len(self.cards) < len(visible_channels):
            index = len(self.cards)
            card = PressureChannelReadout()
            self.card_grid.addWidget(card, index // 2, index % 2)
            self.cards.append(card)
            card.show()
        for index, raw_channel in enumerate(visible_channels):
            self.cards[index].set_channel(_as_mapping(raw_channel), index)

    def rowCount(self) -> int:
        return len(self.cards)


class RecordingIndicatorStrip(QtWidgets.QWidget):
    """Dead-front UI/RAW/buffer status with one high-salience REC indicator."""

    STREAMS = ("ui", "raw", "buffer")

    def __init__(self) -> None:
        super().__init__()
        self._theme = ACADEMIC_INSTRUMENT_LIGHT
        self._recording: Mapping[str, Any] = {}
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.rec = QtWidgets.QLabel("● REC")
        self.rec.setObjectName("runRecordingAlert")
        self.rec.setProperty("active", False)
        self.rec.setMinimumHeight(26)
        self.rec.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignBottom
        )
        layout.addWidget(
            self.rec,
            0,
            QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignBottom,
        )
        self.stream_labels: dict[str, QtWidgets.QLabel] = {}
        for stream in self.STREAMS:
            label = QtWidgets.QLabel(stream.upper())
            label.setObjectName("runRecorderState")
            label.setProperty("active", False)
            label.setMinimumHeight(26)
            label.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignHCenter
                | QtCore.Qt.AlignmentFlag.AlignBottom
            )
            layout.addWidget(
                label,
                0,
                QtCore.Qt.AlignmentFlag.AlignHCenter
                | QtCore.Qt.AlignmentFlag.AlignBottom,
            )
            self.stream_labels[stream] = label
        layout.addStretch(1)
        self.rec.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]

    def apply_recording(self, recording: Mapping[str, Any]) -> None:
        self._recording = recording
        durable_recording_active = False
        for stream, label in self.stream_labels.items():
            state = _as_mapping(recording.get(stream))
            active = (
                bool(state.get("active"))
                or str(state.get("state", "")).lower() == "recording"
            )
            if stream in {"ui", "raw"}:
                durable_recording_active = durable_recording_active or active
            queue = int(state.get("queue") or 0)
            dropped = int(state.get("dropped") or 0)
            suffix = f"  Q{queue} D{dropped}" if dropped or queue >= 6 else ""
            label.setText(f"{stream.upper()}{suffix}")
            style_changed = label.property("active") != active or label.property("abnormal") != bool(dropped or queue >= 6)
            label.setProperty("active", active)
            label.setProperty("abnormal", bool(dropped or queue >= 6))
            if active:
                glow_color = (
                    self._theme.danger
                    if label.property("abnormal")
                    else self._theme.stream_active
                )
                self._set_glow(label, glow_color, 135)
            elif label.graphicsEffect() is not None:
                label.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]
            if style_changed:
                label.style().unpolish(label)
                label.style().polish(label)
        rec_changed = self.rec.property("active") != durable_recording_active
        self.rec.setProperty("active", durable_recording_active)
        if durable_recording_active:
            self._set_glow(self.rec, self._theme.recording, 150)
        elif self.rec.graphicsEffect() is not None:
            self.rec.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]
        if rec_changed:
            self.rec.style().unpolish(self.rec)
            self.rec.style().polish(self.rec)
        self.rec.show()

    def set_theme(self, theme: Any) -> None:
        self._theme = theme
        if self._recording:
            self.apply_recording(self._recording)
        else:
            self.rec.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]
            self.rec.style().unpolish(self.rec)
            self.rec.style().polish(self.rec)

    @staticmethod
    def _set_glow(label: QtWidgets.QLabel, color: str, alpha: int) -> None:
        glow = label.graphicsEffect()
        if not isinstance(glow, QtWidgets.QGraphicsDropShadowEffect):
            glow = QtWidgets.QGraphicsDropShadowEffect(label)
            glow.setBlurRadius(5.0)
            glow.setOffset(0.0, 0.0)
            label.setGraphicsEffect(glow)
        glow_color = QtGui.QColor(color)
        glow_color.setAlpha(alpha)
        if glow.color() != glow_color:
            glow.setColor(glow_color)

    def rowCount(self) -> int:
        return len(self.stream_labels)


class PreparePage(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        outer = _page_layout(
            self,
            "PREPARE",
            "Resolve this live session's identity, hardware evidence and admission state.",
        )
        row = QtWidgets.QHBoxLayout()
        self.run_identity = KeyValueSection(
            "Live session identity",
            (
                ("project", "Project"),
                ("run", "Live session"),
                ("output", "Output root"),
                ("edition", "Edition"),
            ),
        )
        self.hardware = KeyValueSection(
            "Hardware discovery",
            (
                ("camera", "Camera"),
                ("camera_health", "Camera health"),
                ("pump", "Pump"),
                ("mapping", "Mapping confirmed"),
            ),
        )
        row.addWidget(self.run_identity, 1)
        row.addWidget(self.hardware, 1)
        outer.addLayout(row)
        channels_section = ReadOnlySection("Logical pressure channels")
        self.channels = ReadOnlyTable(
            ("Logical channel", "Physical", "Target", "Actual", "Execution")
        )
        channels_section.add_widget(self.channels)
        outer.addWidget(channels_section)
        self.admission = KeyValueSection(
            "Effective admission summary",
            (
                ("validation", "Plan validation"),
                ("compatibility", "Compatibility"),
                ("basis", "Basis confirmed"),
                ("blocking", "Blocking reason"),
            ),
        )
        outer.addWidget(self.admission)
        outer.addStretch(1)

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        identity = snapshot.section("identity")
        hardware = snapshot.section("hardware")
        camera = _as_mapping(hardware.get("camera"))
        pump = _as_mapping(hardware.get("pump"))
        plan = snapshot.section("plan")
        workflow = snapshot.section("workflow")
        basis = _as_mapping(plan.get("basis"))
        self.run_identity.set_values(
            {
                "project": identity.get("project_name"),
                "run": identity.get("run_id"),
                "output": identity.get("output_root"),
                "edition": identity.get("edition"),
            }
        )
        self.hardware.set_values(
            {
                "camera": camera.get("source"),
                "camera_health": camera.get("health_state"),
                "pump": pump.get("mode"),
                "mapping": pump.get("mapping_confirmed"),
            }
        )
        rows = []
        for channel in _as_sequence(pump.get("channels")):
            item = _as_mapping(channel)
            physical = item.get("physical_index")
            rows.append(
                (
                    item.get("display_name"),
                    "—" if physical is None else f"Channel {int(physical) + 1}",
                    _number(item.get("target"), 1, " mbar"),
                    _number(item.get("actual"), 1, " mbar"),
                    "SUPPORTED"
                    if item.get("execution_supported")
                    else "AUTHORING ONLY",
                )
            )
        self.channels.set_rows(rows)
        self.admission.set_values(
            {
                "validation": plan.get("validation_state"),
                "compatibility": plan.get("compatibility_state"),
                "basis": basis.get("confirmed"),
                "blocking": workflow.get("blocking_reason") or "None",
            }
        )


class PlanPage(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        outer = _page_layout(
            self,
            "PLAN",
            "Inspect the selected workflow and its current completion contract.",
        )
        self.identity = KeyValueSection(
            "Selected workflow",
            (
                ("plan_id", "Plan ID"),
                ("path", "Template"),
                ("schema", "Schema"),
                ("state", "Validation / compatibility"),
            ),
        )
        outer.addWidget(self.identity)
        current_row = QtWidgets.QHBoxLayout()
        self.step = KeyValueSection(
            "Current phase",
            (
                ("index", "Progress"),
                ("name", "Phase"),
                ("mode", "Mode"),
                ("acquisition", "Acquisition"),
            ),
        )
        self.completion = KeyValueSection(
            "Completion",
            (
                ("policy", "Policy"),
                ("state", "State"),
                ("elapsed", "Elapsed"),
                ("required", "Required"),
            ),
        )
        current_row.addWidget(self.step, 1)
        current_row.addWidget(self.completion, 1)
        outer.addLayout(current_row)
        target_section = ReadOnlySection("Current phase targets")
        self.targets = ReadOnlyTable(("Logical channel", "Target", "Unit"))
        target_section.add_widget(self.targets)
        outer.addWidget(target_section)
        boundary = QtWidgets.QLabel(
            "Open Plan to edit a pressure workflow."
        )
        boundary.setObjectName("secondaryText")
        boundary.setWordWrap(True)
        outer.addWidget(boundary)
        outer.addStretch(1)

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        plan = snapshot.section("plan")
        step = _as_mapping(plan.get("current_step"))
        completion = _as_mapping(plan.get("completion"))
        total = plan.get("total_steps")
        queued = plan.get("queued_steps")
        self.identity.set_values(
            {
                "plan_id": plan.get("plan_id"),
                "path": plan.get("template_path"),
                "schema": plan.get("schema_version"),
                "state": f"{_text(plan.get('validation_state'))} / {_text(plan.get('compatibility_state'))}",
            }
        )
        self.step.set_values(
            {
                "index": f"{_text(total - queued if isinstance(total, int) and isinstance(queued, int) else None)} / {_text(total)}",
                "name": step.get("name") or step.get("step_id"),
                "mode": step.get("mode"),
                "acquisition": step.get("acquisition_policy"),
            }
        )
        self.completion.set_values(
            {
                "policy": completion.get("policy"),
                "state": completion.get("state"),
                "elapsed": _number(completion.get("elapsed_sec"), 1, " s"),
                "required": _number(completion.get("required_sec"), 1, " s"),
            }
        )
        self.targets.set_rows(
            (
                _as_mapping(target).get("logical_id"),
                _number(_as_mapping(target).get("value"), 1),
                _as_mapping(target).get("unit"),
            )
            for target in _as_sequence(step.get("targets"))
        )


class EpRuntimeNoticeCard(QtWidgets.QFrame):
    """High-resolution reservoir reminder; presentation only."""

    dismissed = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epRuntimeNotice")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 10, 12)
        layout.setSpacing(12)
        copy = QtWidgets.QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(4)
        self.title = QtWidgets.QLabel("RESERVOIR CHECK")
        self.title.setObjectName("epRuntimeNoticeTitle")
        self.body = QtWidgets.QLabel(
            "Pump has run for 40 min. Check the reservoir, then dismiss."
        )
        self.body.setObjectName("epRuntimeNoticeBody")
        self.body.setWordWrap(True)
        copy.addWidget(self.title)
        copy.addWidget(self.body)
        layout.addLayout(copy, 1)
        self.close_button = QtWidgets.QToolButton()
        self.close_button.setObjectName("epRuntimeNoticeClose")
        self.close_button.setText("\u00d7")
        self.close_button.setAutoRaise(False)
        self.close_button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.close_button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.close_button.setAccessibleName("Dismiss reservoir reminder")
        self.close_button.setToolTip("Dismiss this reminder. It will return after another 40 min.")
        self.close_button.clicked.connect(self.dismissed.emit)
        layout.addWidget(self.close_button, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        self.hide()

    def apply_notice(self, notice: Mapping[str, Any]) -> None:
        visible = bool(notice.get("visible"))
        title = str(notice.get("title") or "RESERVOIR CHECK").strip()
        detail = str(
            notice.get("detail")
            or notice.get("text")
            or "Pump has run for 40 min. Check the reservoir, then dismiss."
        ).strip()
        self.title.setText(title)
        self.body.setText(detail)
        period = notice.get("period_sec")
        try:
            minutes = max(1, int(round(float(period if period is not None else 2400) / 60.0)))
        except (TypeError, ValueError):
            minutes = 40
        self.close_button.setToolTip(
            f"Dismiss this reminder. It will return after another {minutes} min."
        )
        self.setVisible(visible)
        if visible:
            self.adjustSize()
            self.raise_()


class RunPage(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("workflowPage")
        self.setProperty("shellFormSurface", True)
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(16, 12, 18, 14)
        outer.setSpacing(14)

        self.instrument_rail = QtWidgets.QFrame()
        self.instrument_rail.setObjectName("runInstrumentRail")
        self.instrument_rail.setFixedWidth(292)
        self.instrument_rail.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        rail = QtWidgets.QVBoxLayout(self.instrument_rail)
        self.rail_layout = rail
        rail.setContentsMargins(13, 10, 13, 10)
        rail.setSpacing(7)

        phase_eyebrow = QtWidgets.QLabel("ACTIVE PHASE")
        phase_eyebrow.setObjectName("runHudEyebrow")
        self.phase_name = QtWidgets.QLabel("—")
        self.phase_name.setObjectName("runHeroTitle")
        self.phase_name.setWordWrap(True)
        self.phase_state = QtWidgets.QLabel("—")
        self.phase_state.setObjectName("runHudSecondary")
        self.phase_state.setWordWrap(True)
        self.completion_detail = QtWidgets.QLabel("—")
        self.completion_detail.setObjectName("runHudSecondary")
        self.completion_detail.setWordWrap(True)
        self.phase_status = QtWidgets.QLabel("—")
        self.phase_status.setObjectName("runHudSecondary")
        self.phase_status.setWordWrap(True)
        self.phase_status.hide()
        rail.addWidget(phase_eyebrow)
        rail.addWidget(self.phase_name)
        rail.addWidget(self.phase_state)
        rail.addWidget(self.completion_detail)
        rail.addWidget(self.phase_status)
        rail.addWidget(self._separator())

        self.recorders = RecordingIndicatorStrip()
        rail.addWidget(self.recorders)
        rail.addWidget(self._separator())

        self.pressures = PressureChannelDeck()
        rail.addWidget(self.pressures)
        rail.addWidget(self._separator())

        measurement_eyebrow = QtWidgets.QLabel("MEASUREMENT")
        measurement_eyebrow.setObjectName("runHudEyebrow")
        rail.addWidget(measurement_eyebrow)
        metric_grid = QtWidgets.QGridLayout()
        metric_grid.setContentsMargins(0, 0, 0, 0)
        metric_grid.setHorizontalSpacing(10)
        metric_grid.setVerticalSpacing(5)
        self.droplet_metric = MetricReadout("Point progress")
        self.total_droplet_metric = MetricReadout("Total droplets")
        self.before_timer_metric = MetricReadout("Before timer")
        self.before_timer_metric.hide()
        self.diameter_metric = MetricReadout(
            "Diameter", qualifier="mean \N{PLUS-MINUS SIGN} SD"
        )
        self.frequency_metric = MetricReadout("Frequency")
        metric_grid.addWidget(self.droplet_metric, 0, 0)
        metric_grid.addWidget(self.total_droplet_metric, 0, 1)
        metric_grid.addWidget(self.frequency_metric, 1, 0)
        metric_grid.addWidget(self.before_timer_metric, 1, 1)
        metric_grid.addWidget(self.diameter_metric, 2, 0, 1, 2)
        rail.addLayout(metric_grid)
        self.generation_label = QtWidgets.QLabel("Generation label · —")
        self.generation_label.setObjectName("runHudSecondary")
        self.generation_label.setWordWrap(True)
        rail.addWidget(self.generation_label)
        rail.addWidget(self._separator())

        fps_eyebrow = QtWidgets.QLabel("FRAME PATH")
        fps_eyebrow.setObjectName("runHudEyebrow")
        rail.addWidget(fps_eyebrow)
        fps_stack = QtWidgets.QVBoxLayout()
        fps_stack.setContentsMargins(0, 0, 0, 0)
        fps_stack.setSpacing(2)
        self.acquisition_fps = QtWidgets.QLabel("ACQ  —")
        self.main_consumed_fps = QtWidgets.QLabel("MAIN  —")
        self.acquisition_fps.setToolTip(
            "Camera delivery FPS from the acquisition thread."
        )
        self.main_consumed_fps.setToolTip(
            "New frames consumed by production processing per second. "
            "Acquisition and presentation refresh have separate counters."
        )
        for label in (
            self.acquisition_fps,
            self.main_consumed_fps,
        ):
            label.setObjectName("runFpsReadout")
            fps_stack.addWidget(label)
        rail.addLayout(fps_stack)
        self.fault_indicator = QtWidgets.QLabel()
        self.fault_indicator.setObjectName("runRailFault")
        self.fault_indicator.setWordWrap(True)
        self.fault_indicator.hide()
        rail.addWidget(self.fault_indicator)
        rail.addStretch(1)

        self.video_stage = LandscapeVideoStage()
        self.video_stage.setObjectName("runVideoSurface")
        self.video_stage.setMinimumSize(640, 480)
        self.video_stage.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self.video_stage.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.video_surface = self.video_stage
        self.video = self.video_stage.video
        self.video_column = QtWidgets.QWidget()
        self.video_column.setObjectName("runVideoColumn")
        video_layout = QtWidgets.QVBoxLayout(self.video_column)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(7)
        self.observation_strip = LiveObservationStrip()
        video_layout.addWidget(self.video_stage, 1)
        video_layout.addWidget(self.observation_strip)
        self.instrument_scroll = QtWidgets.QScrollArea()
        self.instrument_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.instrument_scroll.setWidgetResizable(True)
        self.instrument_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.instrument_scroll.setWidget(self.instrument_rail)
        self.instrument_scroll.setFixedWidth(292 + self.instrument_scroll.verticalScrollBar().sizeHint().width())
        outer.addWidget(self.instrument_scroll)
        outer.addWidget(self.video_column, 1)
        self.ep_notice = EpRuntimeNoticeCard(self)
        self.ep_notice.setMinimumWidth(360)
        self.ep_notice.setMaximumWidth(460)

    @staticmethod
    def _separator() -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("runRailSeparator")
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setFixedHeight(1)
        return line

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        workflow = snapshot.section("workflow")
        plan = snapshot.section("plan")
        step = _as_mapping(plan.get("current_step"))
        completion = _as_mapping(plan.get("completion"))
        vision = snapshot.section("vision")
        measurement = _as_mapping(vision.get("measurement"))
        generation = _as_mapping(vision.get("generation_label"))
        self.observation_strip.apply_snapshot(snapshot)
        purpose = str(step.get("step_purpose") or "").replace("_", " ").title()
        self.phase_name.setText(_text(step.get("name") or purpose or "Manual acquisition"))
        completion_policy = _text(completion.get("policy"))
        completion_label = completion_policy.replace("_", " ").strip().title()
        self.phase_state.setText(f"End condition · {completion_label}")
        self.completion_detail.setText(
            f"{_number(completion.get('elapsed_sec'), 1, ' s')} / "
            f"{_number(completion.get('required_sec'), 1, ' s')}  ·  "
            f"{_text(completion.get('state')).replace('_', ' ').title()}"
        )
        workflow_state = _text(workflow.get("state_name"))
        observing = generation.get("phase") == "timed_observation"
        ended = workflow_state == "ENDED"
        if observing:
            self.phase_state.setText("End condition · Video-only observation")
            self.completion_detail.setText(
                f"Remaining {_number(generation.get('timed_remaining_sec'), 1, ' s')} · measurement unavailable"
            )
        elif completion_policy != "fixed_duration":
            steady_detail = {
                "RECORDING_STEADY": "Steady-state admitted · collecting target droplets",
                "PROMPT_NEXT": "Point finished · review outcome before continuing",
                "MANUAL_CAPTURE_READY": "Ready for capture",
                "MANUAL_RECORDING": "Manual capture in progress",
            }.get(workflow_state, "Waiting for steady-state admission")
            self.completion_detail.setText(steady_detail if completion_policy == "steady_state" else "Operator confirmation required")
        if ended:
            self.phase_state.setText("Live ended · resources released")
            self.completion_detail.setText("Current measurements unavailable")
        pause = _as_mapping(plan.get('operator_pause'))
        if pause.get('blocking'):
            self.phase_name.setText('Sequence paused')
            self.phase_state.setText('Production advancement blocked')
            self.completion_detail.setText(str(pause.get('error') or {
                'closing': 'Closing recordings and checking zero pressure',
                'zero_observation': 'Observe zero pressure; confirm refill in the lower-right controls',
                'refill_confirmed': 'Select an approved preparation path before continuing',
                'restart_review': 'Review interrupted save before resuming',
            }.get(str(pause.get('phase') or ''), 'Review pause checkpoint')))
        ending = _as_mapping(plan.get('live_end'))
        self.live_end_phase = ending.get('phase', 'idle')
        if ending:
            self.phase_name.setText('Zero-pressure observation' if ending.get('phase') == 'observing' else 'Ending Live')
            self.phase_state.setText('Scientific acquisition stopped')
            self.completion_detail.setText('Confirm release after observation' if ending.get('phase') == 'observing' else _text(ending.get('message')))
        workflow_status = _text(workflow.get("status_message"), "")
        self.phase_name.setToolTip(
            f"Step: {_text(step.get('step_id'))}\nWorkflow state: {workflow_state}\nStatus: {workflow_status}"
        )
        # A stable message must not remove/reinsert this row on every snapshot.
        # Hide/show invalidates the live layout even when its text is unchanged.
        self.phase_status.setText(workflow_status)
        self.phase_status.setVisible(bool(workflow_status))
        self.droplet_metric.set_value(
            f"{_number(completion.get('elapsed_sec'), 0)} / {_number(completion.get('required_sec'), 0)} s"
            if step and completion_policy == "fixed_duration"
            else "-"
        )
        evidence_only = step.get("acquisition_policy") == "evidence_only"
        point_visible = (bool(step) or bool(generation.get("point_id"))) and not (
            observing or ended or ending or evidence_only
        )
        timed = point_visible and "timed_count" in measurement
        if self.before_timer_metric.isHidden() == timed:
            self.before_timer_metric.setVisible(timed)
            self.total_droplet_metric.heading.setText("TIMED DROPS" if timed else "TOTAL DROPLETS")
            suffix = f" · {measurement['recent_sec']} S" if timed else ""
            self.frequency_metric.heading.setText("FREQUENCY" + suffix)
            self.diameter_metric.heading.setText("DIAMETER" + suffix)
        if timed:
            self.before_timer_metric.set_value(measurement.get("before_count"))
        count = measurement.get("timed_count" if timed else "cumulative_count")
        self.total_droplet_metric.set_value(None if observing or ended or ending or evidence_only else count)
        if observing:
            self.droplet_metric.set_value(f"{_number(generation.get('timed_remaining_sec'), 1)} s")
        if ended or ending or evidence_only:
            self.droplet_metric.set_value("-")
        measurement_visible = point_visible and bool(measurement.get("available", False))
        frequency = diameter = "-"
        if measurement_visible:
            frequency = _number(measurement.get("frequency_hz"), 2, " Hz")
            diameter = (
                f"{_number(measurement.get('mean'), 2)} ± {_number(measurement.get('std'), 2)} "
                f"{_text(measurement.get('unit'), '')}"
            )
        elif timed and measurement.get("no_recent_counts"):
            diameter = (
                "No counts yet" if not measurement.get("timed_count")
                else f"No counts in {measurement['recent_sec']} s"
            )
        self.diameter_metric.set_value(diameter)
        self.frequency_metric.set_value(frequency)
        self.diameter_metric.setToolTip(
            f"Accepted frame: {_text(measurement.get('frame_id'))}" if measurement_visible
            else "No recent timed measurements" if timed else "No active measurement point with an accepted frame"
        )
        self.generation_label.setText(
            f"Generation label · {_text(generation.get('active_state_id'))}"
        )
        pump = _as_mapping(snapshot.path("hardware", "pump", default={}))
        self.pressures.set_channels(_as_sequence(pump.get("channels")))
        recording = snapshot.section("recording")
        self.recorders.apply_recording(recording)
        acquisition = snapshot.section("acquisition")
        presentation = snapshot.section("presentation_health")
        self.acquisition_fps.setText(
            f"ACQ  {_number(acquisition.get('acquisition_fps'), 1)} FPS"
        )
        self.main_consumed_fps.setText(
            f"MAIN  {_number(acquisition.get('main_consumed_fps'), 1)} FPS"
        )
        blocking_faults = [
            _as_mapping(fault)
            for fault in snapshot.sequence("faults")
            if _as_mapping(fault).get("blocking")
        ]
        if blocking_faults:
            self.fault_indicator.setText(
                "BLOCKING FAULT · "
                + " / ".join(_text(fault.get("message")) for fault in blocking_faults)
            )
            self.fault_indicator.show()
        else:
            self.fault_indicator.clear()
            self.fault_indicator.hide()
        notice = _as_mapping(presentation.get("ep_runtime_notice"))
        self.ep_notice.apply_notice(notice)
        self._position_ep_notice()

    def set_video_image(self, image: QtGui.QImage | None) -> None:
        self.video_stage.set_image(image)

    def recording_image(self, output_size: QtCore.QSize | None = None) -> QtGui.QImage:
        """Render the actual Live instruments and view, even while another tab is open.

        Drawers and dialogs are siblings, so operator navigation cannot replace
        the recorded scientific view. No duplicate presentation model is used.
        """
        size = self.size() if output_size is None else output_size
        if size.isEmpty():
            raise ValueError("Recording image size must be positive")
        result = QtGui.QImage(size, QtGui.QImage.Format.Format_RGB32)
        result.fill(self.palette().window().color())
        painter = QtGui.QPainter(result)
        try:
            # Draw directly at the recorder's fixed size. A uniform transform
            # preserves image/overlay geometry; extra space remains letterboxed.
            scale = min(size.width() / self.width(), size.height() / self.height())
            painter.translate((size.width() - self.width() * scale) / 2,
                              (size.height() - self.height() * scale) / 2)
            painter.scale(scale, scale)
            for widget in (self.instrument_scroll, self.video_stage, self.observation_strip):
                # The concept dock reparents this strip's controls and hides it.
                # Rendering the hidden legacy strip temporarily restores its
                # layout space, shrinking the live video on every recorded frame.
                if widget is self.observation_strip and widget.isHidden():
                    continue
                trace_render = route_timing_trace.begin()
                trace_visible = widget.isVisible()
                origin = widget.mapTo(self, QtCore.QPoint(0, 0))
                if widget is self.video_stage:
                    self.video_stage.render_recording(painter, origin)
                else:
                    widget.render(painter, origin)
                route_timing_trace.end("live_widget_render", trace_render,
                                       widget=widget.objectName(), visible=trace_visible)
        finally:
            painter.end()
        return result

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_ep_notice()

    def _position_ep_notice(self) -> None:
        notice = getattr(self, "ep_notice", None)
        if notice is None or not notice.isVisible():
            return
        notice.adjustSize()
        origin = self.video_stage.mapTo(self, QtCore.QPoint(0, 0))
        scale = max(1.0, float(getattr(self.window(), "font_scale", 1.0)))
        notice.close_button.setFixedSize(round(28 * scale), round(28 * scale))
        width = min(notice.maximumWidth(), max(notice.minimumWidth(), notice.sizeHint().width()))
        height = max(notice.sizeHint().height(), round(72 * scale))
        x = origin.x() + max(12, self.video_stage.width() - width - 16)
        y = origin.y() + 16
        notice.setGeometry(x, y, width, height)
        notice.raise_()


class ReviewPage(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        outer = _page_layout(
            self,
            "REVIEW",
            "",
        )
        self.receipt = KeyValueSection(
            "Live session receipt",
            (
                ("terminal", "Terminal state"),
                ("receipt", "Human-readable receipt"),
                ("structured", "Structured evidence"),
                ("release", "Resource release"),
            ),
        )
        outer.addWidget(self.receipt)
        self.experiment_identity = KeyValueSection("Experiment identity", (("operator_id", "Operator"), ("chip_id", "Chip ID"), ("fluid_system_id", "Fluid system / batch")))
        outer.addWidget(self.experiment_identity)
        phases_section = ReadOnlySection("Completed phases")
        self.phases = QtWidgets.QLabel("—")
        self.phases.setWordWrap(True)
        self.phases.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        phases_section.add_widget(self.phases)
        outer.addWidget(phases_section)
        artifact_section = ReadOnlySection("Recorded and derived artifacts")
        self.artifacts = ReadOnlyTable(
            ("Kind", "Producer state", "Path"),
            (
                ResponsiveColumn("compact", minimum=96, maximum=150),
                ResponsiveColumn("content", minimum=125, maximum=220),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        artifact_section.add_widget(self.artifacts)
        outer.addWidget(artifact_section, 1)
        offline_section = ReadOnlySection("Offline session evidence")
        self.offline_sessions = ReadOnlyTable(
            ("Session", "State", "Passed", "Failed", "Manifest"),
            (
                ResponsiveColumn("content", minimum=120, maximum=220),
                ResponsiveColumn("compact", minimum=90, maximum=130),
                ResponsiveColumn("compact", minimum=70, maximum=100),
                ResponsiveColumn("compact", minimum=70, maximum=100),
                ResponsiveColumn("detail", minimum=180, weight=3),
            ),
        )
        offline_section.add_widget(self.offline_sessions)
        outer.addWidget(offline_section, 1)
        self._retained_live_evidence: Mapping[str, Any] | None = None

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        evidence = snapshot.section("evidence")
        if self._live_evidence_present(evidence):
            self._retained_live_evidence = evidence
        elif self._retained_live_evidence is not None:
            evidence = self._retained_live_evidence
        identity = _as_mapping(evidence.get("experiment_identity"))
        self.experiment_identity.set_values({key: identity.get(key) or "Not recorded" for key in ("operator_id", "chip_id", "fluid_system_id")})
        self.receipt.set_values(
            {
                "terminal": evidence.get("terminal_state"),
                "receipt": evidence.get("human_receipt_path") or evidence.get("terminal_receipt_path"),
                "structured": evidence.get("structured_evidence_path"),
                "release": evidence.get("resource_release_state"),
            }
        )
        completed = [
            _text(item) for item in _as_sequence(evidence.get("completed_phases"))
        ]
        self.phases.setText("  →  ".join(completed) if completed else "—")
        self.artifacts.set_rows(
            (
                _as_mapping(artifact).get("kind"),
                _as_mapping(artifact).get("producer_state"),
                _as_mapping(artifact).get("path"),
            )
            for artifact in _as_sequence(evidence.get("artifacts"))
        )

    @staticmethod
    def _live_evidence_present(evidence: Mapping[str, Any]) -> bool:
        if evidence.get("terminal_receipt_path"):
            return True
        return bool(_as_sequence(evidence.get("artifacts")))

    def apply_offline_evidence(self, records: Sequence[Any]) -> None:
        """Project authoritative manifests without exposing execution commands."""

        self.offline_sessions.set_rows(
            (
                getattr(record, "session_id", ""),
                getattr(record, "state", "unknown"),
                getattr(record, "passed", 0),
                getattr(record, "failed", 0),
                getattr(record, "manifest_path", ""),
            )
            for record in records
        )


class SettingsPage(QtWidgets.QWidget):
    """Ordinary application preferences only; no scientific configuration."""

    OFFLINE_DATASET_PREFERENCE_KEY = "paths/recent_ordinary"

    themeSelected = QtCore.Signal(str)
    fontScaleSelected = QtCore.Signal(float)
    densitySelected = QtCore.Signal(str)

    def __init__(
        self,
        settings: QtCore.QSettings,
        *,
        command_registry: CommandRegistry | None = None,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.command_registry = command_registry or build_desktop_command_registry()
        layout = _page_layout(
            self,
            "Settings",
            "Appearance, shortcuts and recording settings",
        )
        self.settings_sections = QtWidgets.QTabWidget()
        self.settings_sections.setObjectName("settingsSections")
        general_page = QtWidgets.QWidget()
        general_page.setProperty("shellFormSurface", True)
        general_layout = QtWidgets.QVBoxLayout(general_page)
        general_layout.setContentsMargins(12, 12, 12, 12)
        general_layout.setSpacing(14)

        appearance_heading = QtWidgets.QLabel("APPEARANCE")
        appearance_heading.setObjectName("sectionTitle")
        appearance_form = _growing_form_layout()
        appearance_form.setHorizontalSpacing(14)
        appearance_form.setVerticalSpacing(10)
        self.theme = QtWidgets.QComboBox()
        for key, theme in THEMES.items():
            self.theme.addItem(theme.label, key)
        self.font_scale = QtWidgets.QComboBox()
        for scale in FONT_SCALES:
            self.font_scale.addItem(f"{round(scale * 100)}%", scale)
        self.density = QtWidgets.QComboBox()
        for density in DENSITIES:
            self.density.addItem(density.title(), density)
        appearance_form.addRow("Theme", self.theme)
        appearance_form.addRow("Font scale", self.font_scale)
        appearance_form.addRow("Display density", self.density)
        self._appearance_widths = [
            ContentWidthController(self.theme, characters=32),
            ContentWidthController(self.font_scale, characters=16),
            ContentWidthController(self.density, characters=16),
        ]

        workspace_heading = QtWidgets.QLabel("WORKSPACE")
        workspace_heading.setObjectName("sectionTitle")
        workspace_form = _growing_form_layout()
        fallback_offline_path = str(Config.OFFLINE_DATASET_DEFAULT_DIR)
        self.offline_dataset_default = AtomicTextField(
            str(
                settings.value(
                    self.OFFLINE_DATASET_PREFERENCE_KEY,
                    fallback_offline_path,
                )
                or fallback_offline_path
            ),
            accessible_name="Default offline dataset directory",
        )
        self.offline_dataset_default.setPlaceholderText(
            "Choose the default folder for Offline analysis"
        )
        # Retain the existing name as a bounded compatibility surface for existing
        # tests/callers while the visible ownership becomes explicit.
        self.recent_path = self.offline_dataset_default
        path_row = QtWidgets.QHBoxLayout()
        path_row.addWidget(self.offline_dataset_default, 1)
        self.offline_dataset_browse = QtWidgets.QPushButton('Browse…')
        self.offline_dataset_browse.setObjectName('offlineDefaultBrowse')
        self.offline_dataset_browse.clicked.connect(self._browse_offline_default)
        path_row.addWidget(self.offline_dataset_browse)
        workspace_form.addRow('Default offline dataset directory', path_row)

        appearance_heading.setToolTip(
            "Display settings do not change acquisition settings."
        )

        application_heading = QtWidgets.QLabel("APPLICATION")
        application_heading.setObjectName("sectionTitle")
        application_form = _growing_form_layout()
        self.application_version = AtomicTextField(
            PRODUCT_VERSION,
            read_only=True,
            accessible_name="Application version",
        )
        self.preference_store = AtomicTextField(
            settings.fileName() or "platform-managed preference store",
            read_only=True,
            accessible_name="Settings file",
        )
        self.diagnostic_location = AtomicTextField(
            "Review: runs and results. Tools: diagnostic reports.",
            read_only=True,
            accessible_name="Diagnostic records location",
        )
        application_form.addRow("Version", self.application_version)
        application_form.addRow("Settings file", self.preference_store)
        application_form.addRow("Diagnostic records", self.diagnostic_location)
        self._version_width = ContentWidthController(self.application_version, characters=16)
        for form in (appearance_form, workspace_form, application_form):
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(10)
        self._general_label_column = FormLabelColumnController(
            general_page, (appearance_form, workspace_form, application_form)
        )

        general_layout.addWidget(appearance_heading)
        general_layout.addLayout(appearance_form)
        general_layout.addWidget(workspace_heading)
        general_layout.addLayout(workspace_form)
        general_layout.addWidget(application_heading)
        general_layout.addLayout(application_form)
        general_layout.addStretch(1)

        keyboard_page = self._build_keyboard_controls_page()
        self.settings_sections.addTab(general_page, "General")
        self.settings_sections.addTab(keyboard_page, "Keyboard && Controls")
        from ui_module.production_experience_qt import ProductionExperiencePage
        self.production_experience = ProductionExperiencePage(settings)
        self.settings_sections.addTab(self.production_experience, "Production rules")
        layout.addWidget(self.settings_sections, 1)
        self.theme.currentIndexChanged.connect(
            lambda: self.themeSelected.emit(str(self.theme.currentData()))
        )
        self.font_scale.currentIndexChanged.connect(
            lambda: self.fontScaleSelected.emit(float(self.font_scale.currentData()))
        )
        self.density.currentIndexChanged.connect(
            lambda: self.densitySelected.emit(str(self.density.currentData()))
        )
        self.offline_dataset_default.editingFinished.connect(self._remember_path)

    def _browse_offline_default(self) -> None:
        selected = QtWidgets.QFileDialog.getExistingDirectory(
            self, 'Select default offline dataset directory', self.offline_dataset_default.text()
        )
        if selected:
            self.offline_dataset_default.setText(selected)
            self._remember_path()

    def _build_keyboard_controls_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QScrollArea()
        page.setObjectName("settingsKeyboardScroll")
        page.setProperty("shellFormSurface", True)
        page.setWidgetResizable(True)
        page.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        content = QtWidgets.QWidget()
        content.setProperty("shellFormSurface", True)
        box = QtWidgets.QVBoxLayout(content)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(10)
        heading = QtWidgets.QLabel("KEYBOARD SHORTCUTS")
        heading.setObjectName("sectionTitle")
        explanation = QtWidgets.QLabel(
            "Shortcut editing is not available here."
        )
        explanation.setObjectName("pageLead")
        explanation.setWordWrap(True)
        box.addWidget(heading)
        box.addWidget(explanation)
        specs = self.command_registry.snapshot()
        group_order = (
            "Live",
            "Pressure Workflow Studio",
            "Diagnostics / Maintenance",
            "Other",
        )
        grouped = {name: [] for name in group_order}
        for spec in specs:
            route = spec.scope.route
            tool = spec.scope.tool
            if route == "Live":
                group = "Live"
            elif route == "Plan" and tool == "Pressure Workflow Studio":
                group = "Pressure Workflow Studio"
            elif route == "Diagnostics/Maintenance":
                group = "Diagnostics / Maintenance"
            else:
                group = "Other"
            grouped[group].append(spec)
        self.keyboard_command_tables: dict[str, QtWidgets.QTableWidget] = {}
        for group in group_order:
            group_heading = QtWidgets.QLabel(group.upper())
            group_heading.setObjectName("sectionTitle")
            group_heading.setProperty("commandGroup", True)
            box.addWidget(group_heading)
            table = self._build_command_group_table(grouped[group], show_context=group == "Other")
            self.keyboard_command_tables[group] = table
            box.addWidget(table)
            if not grouped[group]:
                empty = QtWidgets.QLabel("No shortcuts available")
                empty.setObjectName("pageLead")
                box.addWidget(empty)
        conflicts = self.command_registry.audit_conflicts()
        self.keyboard_conflict_summary = QtWidgets.QLabel(
            "No shortcut conflicts found."
            if not conflicts
            else f"{len(conflicts)} shortcut conflict(s). Check the assignments below."
        )
        self.keyboard_conflict_summary.setObjectName(
            "confirmationReady" if not conflicts else "confirmationPending"
        )
        self.keyboard_conflict_summary.setWordWrap(True)
        safety = QtWidgets.QLabel(
            "Shortcuts apply in the active workspace. Use on-screen controls while typing "
            "or when a dialog is open. Stop controls remain available on screen."
        )
        safety.setWordWrap(True)
        safety.setObjectName("pageLead")
        box.addWidget(self.keyboard_conflict_summary)
        box.addWidget(safety)
        box.addStretch(1)
        page.setWidget(content)
        return page

    @staticmethod
    def _build_command_group_table(
        specs: Sequence[Any], *, show_context: bool = False
    ) -> QtWidgets.QTableWidget:
        table = QtWidgets.QTableWidget()
        table.setObjectName("keyboardCommandTable")
        headers = ["Action", "Shortcut", "Action type"]
        columns = [
            ResponsiveColumn("elastic", minimum=150, weight=3),
            ResponsiveColumn("content", minimum=130, maximum=280),
            ResponsiveColumn("compact", minimum=86, maximum=130),
        ]
        if show_context:
            headers.insert(1, "Workspace")
            columns.insert(1, ResponsiveColumn("elastic", minimum=140, weight=2))
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.setRowCount(len(specs))
        for row, spec in enumerate(specs):
            shortcut = ", ".join(spec.default_bindings) or "Unassigned"
            if spec.remap_policy.value == "pointer_only":
                shortcut = "On-screen only"
            elif spec.remap_policy.value == "fixed":
                shortcut += " (fixed)"
            values = [
                spec.name,
                shortcut,
                {"ordinary": "Standard", "guarded": "Protected", "emergency": "Emergency"}.get(spec.safety.value, spec.safety.value),
            ]
            if show_context:
                values.insert(1, spec.scope.tool or spec.scope.route or spec.provider)
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(
                    f"{spec.command_id}\n{spec.description}\nProvider: {spec.provider}"
                )
                table.setItem(row, column, item)
        install_responsive_columns(table, columns)
        table.verticalHeader().setVisible(False)
        visible_rows = min(10, max(1, len(specs)))
        table.setMinimumHeight(58 + visible_rows * 28)
        table.setMaximumHeight(58 + visible_rows * 28)
        return table

    def sync(self, theme_key: str, font_scale: float, density: str) -> None:
        blockers = (
            QtCore.QSignalBlocker(self.theme),
            QtCore.QSignalBlocker(self.font_scale),
            QtCore.QSignalBlocker(self.density),
        )
        self.theme.setCurrentIndex(max(0, self.theme.findData(theme_key)))
        self.font_scale.setCurrentIndex(max(0, self.font_scale.findData(font_scale)))
        self.density.setCurrentIndex(max(0, self.density.findData(density)))
        del blockers

    def apply_snapshot(self, _snapshot: LiveRunSnapshot) -> None:
        return None

    @QtCore.Slot()
    def _remember_path(self) -> None:
        self.settings.setValue(
            self.OFFLINE_DATASET_PREFERENCE_KEY,
            self.offline_dataset_default.text(),
        )


class DiagnosticsMaintenancePlaceholderPage(QtWidgets.QWidget):
    """Safe shell route before a separately supplied SIM or HIL workbench."""

    def __init__(self) -> None:
        super().__init__()
        layout = _page_layout(
            self,
            "Diagnostics / Maintenance",
            "Advanced workbench · no device workflow is bound",
        )
        boundary = QtWidgets.QLabel(
            "Camera, pump, pressure and cleaning actions remain unavailable until "
            "a separately admitted workbench is installed."
        )
        boundary.setObjectName("pageLead")
        boundary.setWordWrap(True)
        self._reason = boundary
        layout.addWidget(boundary)
        layout.addStretch(1)

    def apply_snapshot(self, _snapshot: LiveRunSnapshot) -> None:
        return None

    def set_unavailable_reason(self, reason: str) -> None:
        self._reason.setText(str(reason or "").strip() or self._reason.text())

    def apply_runtime_health_status(self, _status: object) -> None:
        return None

    def apply_command_outcomes(self, _outcomes: object) -> None:
        return None


class OfflinePlaceholderPage(QtWidgets.QWidget):
    """Safe route before an explicitly supplied Offline Main page."""

    def __init__(self) -> None:
        super().__init__()
        layout = _page_layout(
            self,
            "Offline",
            "Existing-data analysis · no processor or media is bound",
        )
        boundary = QtWidgets.QLabel(
            "Entering Offline performs no directory discovery, preflight, processing or output."
        )
        boundary.setObjectName("pageLead")
        boundary.setWordWrap(True)
        layout.addWidget(boundary)
        layout.addStretch(1)

    def apply_snapshot(self, _snapshot: LiveRunSnapshot) -> None:
        return None


class LivePageStack(QtWidgets.QStackedWidget):
    """Keep Live's fixed host geometry out of hidden routes' text wrapping."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._live_layout = False

    def set_live_layout(self, active: bool) -> None:
        if self._live_layout != bool(active):
            self._live_layout = bool(active)
            self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        # QStackedLayout.heightForWidth visits every page, including hidden ones.
        # Live already fills a fixed-size host. Its children still wrap using
        # their actual geometry; other routes retain Qt's normal size negotiation.
        return False if self._live_layout else super().hasHeightForWidth()


class DesktopReadonlyShell(QtWidgets.QMainWindow):
    """Prepare–Plan–Live–Offline–Review shell with no device construction."""

    snapshotRejected = QtCore.Signal(str)
    presentationVisibilityChanged = QtCore.Signal(bool)
    REFERENCE_WINDOW_SIZE = QtCore.QSize(1440, 900)

    def __init__(self, *, settings: QtCore.QSettings | None = None) -> None:
        super().__init__()
        # Keep the health schema, but do not wrap QMainWindow.event in Python:
        # even a forwarding-only override reduces concurrent detector throughput.
        self._backing_store_timings = StageMetrics(
            ("backing_store_update_ms",), enabled=False, sample_capacity=128, sample_every=8,
        )
        from config.user_storage import local_settings
        self.settings = settings or local_settings('readonly_shell.ini')
        self._snapshot: LiveRunSnapshot | None = None
        self._theme = ACADEMIC_INSTRUMENT_LIGHT
        self._font_scale = 1.0
        self._density = "comfortable"
        self._presentation_minimized = False
        self._active_stage = "prepare"
        self.setWindowTitle("Dataset Builder — Offline Preview")
        self.setWindowFlag(QtCore.Qt.WindowType.WindowMaximizeButtonHint, False)
        self.setFixedSize(self.REFERENCE_WINDOW_SIZE)
        self.setProperty("windowSizePolicy", "fixed-reference")
        self.setProperty("focusAffectsScientificCadence", False)
        self.setProperty("minimizeAffectsPresentationOnly", True)
        self._page_animation: QtCore.QVariantAnimation | None = None
        self._page_effect_page: QtWidgets.QWidget | None = None
        self._build_view_actions()
        self._build_content()
        self._restore_view_preferences()
        if not getattr(self, "_building_pages", False):
            self._apply_theme()

    @property
    def snapshot(self) -> LiveRunSnapshot | None:
        return self._snapshot

    @property
    def theme_key(self) -> str:
        return self._theme.key

    @property
    def font_scale(self) -> float:
        return self._font_scale

    @property
    def density(self) -> str:
        return self._density

    def _build_view_actions(self) -> None:
        self.theme_actions: dict[str, QtGui.QAction] = {}
        self.theme_group = QtGui.QActionGroup(self)
        self.theme_group.setExclusive(True)
        for key, theme in THEMES.items():
            action = QtGui.QAction(theme.label, self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, value=key: self.set_theme(value)
            )
            self.theme_group.addAction(action)
            self.theme_actions[key] = action
        self.scale_actions: dict[float, QtGui.QAction] = {}
        self.scale_group = QtGui.QActionGroup(self)
        self.scale_group.setExclusive(True)
        for scale in FONT_SCALES:
            action = QtGui.QAction(f"{round(scale * 100)}%", self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, value=scale: self.set_font_scale(value)
            )
            self.scale_group.addAction(action)
            self.scale_actions[scale] = action
        self.density_actions: dict[str, QtGui.QAction] = {}
        self.density_group = QtGui.QActionGroup(self)
        self.density_group.setExclusive(True)
        for density in DENSITIES:
            action = QtGui.QAction(density.title(), self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, value=density: self.set_density(value)
            )
            self.density_group.addAction(action)
            self.density_actions[density] = action

    def _build_content(self) -> None:
        central = QtWidgets.QWidget()
        central.setObjectName("workspace")
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = QtWidgets.QFrame()
        self.header.setObjectName("globalHeader")
        header_layout = QtWidgets.QHBoxLayout(self.header)
        self.header_layout = header_layout
        header_layout.setContentsMargins(22, 10, 20, 10)
        self.product_button = ProductMarkButton()
        self.product_button.themeToggleRequested.connect(self._toggle_theme)
        header_layout.addWidget(self.product_button)
        header_layout.addStretch(1)
        self.global_context = QtWidgets.QLabel("No live session selected")
        self.global_context.setObjectName("globalContext")
        self.global_context.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        header_layout.addWidget(self.global_context)

        # Retained projection attributes are deliberately not laid out one field
        # at a time. They remain compatibility/test surfaces; the concise context
        # above is the operator-facing representation.
        self.project_label = self._identity_label(
            "PROJECT", "—", object_name="projectIdentity", minimum_width=170
        )
        self.run_label = self._identity_label(
            "LIVE", "—", object_name="runIdentity", minimum_width=150
        )
        self.mode_label = self._identity_label(
            "MODE", "—", object_name="modeIdentity", minimum_width=180
        )
        for retained_label in (self.project_label, self.run_label, self.mode_label):
            retained_label.setParent(self.header)
            retained_label.hide()
        self.stage_badge = QtWidgets.QLabel("PREPARE")
        self.stage_badge.setObjectName("stageBadge")
        self.stage_badge.setParent(self.header)
        self.stage_badge.hide()
        self.global_stop = QtWidgets.QPushButton("STOP · READ-ONLY S2")
        self.global_stop.setObjectName("globalStopUnavailable")
        self.global_stop.setParent(self.header)
        self.global_stop.setEnabled(False)
        self.global_stop.setToolTip(
            "The S2 shell does not dispatch commands. Stop routing is introduced only in an authorized later slice."
        )
        self.global_stop.hide()
        outer.addWidget(self.header)
        self.fault_strip = QtWidgets.QLabel()
        self.fault_strip.setObjectName("faultStrip")
        self.fault_strip.setWordWrap(True)
        self.fault_strip.setVisible(False)
        outer.addWidget(self.fault_strip)
        self.occupancy_strip = QtWidgets.QLabel()
        self.occupancy_strip.setObjectName("occupancyStrip")
        self.occupancy_strip.setWordWrap(True)
        self.occupancy_strip.setVisible(False)
        outer.addWidget(self.occupancy_strip)
        self.body = QtWidgets.QWidget()
        self.body.setObjectName("shellBody")
        body_layout = QtWidgets.QHBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        self.navigation = AnimatedStageNavigation()
        self.navigation.setParent(self.body)
        self.navigation_reserve = QtWidgets.QWidget()
        self.navigation_reserve.setObjectName("navigationReserve")
        self.navigation_reserve.setFixedWidth(AnimatedStageNavigation.REST_WIDTH)
        for stage in STAGES:
            item = QtWidgets.QListWidgetItem(STAGE_LABELS[stage])
            item.setData(QtCore.Qt.ItemDataRole.UserRole, stage)
            self.navigation.addItem(item)
        self.pages = LivePageStack()
        self.pages.setObjectName("pageStack")
        # Changing StackOne to StackAll later shows every hidden route synchronously.
        # Configure the empty stack once; visibility is managed explicitly below.
        stack = self.pages.layout()
        if not isinstance(stack, QtWidgets.QStackedLayout):
            raise TypeError("Live page stack requires QStackedLayout")
        stack.setStackingMode(QtWidgets.QStackedLayout.StackingMode.StackAll)
        self._live_recording_surface_active = False
        self._background_live_focus: dict[QtWidgets.QWidget, QtCore.Qt.FocusPolicy] = {}
        self.prepare_page = PreparePage()
        self.plan_page = PlanPage()
        self.run_page = RunPage()
        self.offline_page = OfflinePlaceholderPage()
        self.review_page = ReviewPage()
        self.settings_page = SettingsPage(self.settings)
        self.cleaning_page = QtWidgets.QLabel("CLEANING · production device binding is unavailable in this provider")
        self.cleaning_page.setWordWrap(True)
        self.diagnostics_maintenance_page = DiagnosticsMaintenancePlaceholderPage()
        self.page_by_stage: dict[str, QtWidgets.QWidget] = {
            "prepare": self.prepare_page,
            "plan": self.plan_page,
            "run": self.run_page,
            "cleaning": self.cleaning_page,
            "offline": self.offline_page,
            "review": self.review_page,
            "settings": self.settings_page,
            "diagnostics_maintenance": self.diagnostics_maintenance_page,
        }
        self.route_hosts: dict[str, QtWidgets.QWidget] = {}
        for stage in STAGES:
            page = self.page_by_stage[stage]
            scroll = QtWidgets.QScrollArea()
            scroll.setObjectName("pageScroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            scroll.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop
            )
            scroll.setHorizontalScrollBarPolicy(
                QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
            scroll.setVerticalScrollBar(HoverExpandScrollBar())
            scroll.setProperty("fixedRailWidth", 12)
            scroll.setProperty("restingHandleWidth", 12)
            scroll.setProperty("hoverHandleWidth", 12)
            scroll.setProperty("sharpHandle", True)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
            self.route_hosts[stage] = scroll
        self.navigation.reserveWidthRequested.connect(
            self._set_navigation_reserve_width
        )
        self.navigation.currentRowChanged.connect(self._navigate_to_row)
        self.select_route("plan")
        self.settings_page.themeSelected.connect(self.set_theme)
        self.settings_page.fontScaleSelected.connect(self.set_font_scale)
        self.settings_page.densitySelected.connect(self.set_density)
        body_layout.addWidget(self.navigation_reserve)
        body_layout.addWidget(self.pages, 1)
        self.body.installEventFilter(self)
        outer.addWidget(self.body, 1)
        QtCore.QTimer.singleShot(0, self._sync_navigation_geometry)
        self.setCentralWidget(central)
        self.revision_status = QtWidgets.QLabel("Snapshot: none")
        self.presentation_status = QtWidgets.QLabel("Presentation: no data")
        self.fault_status = QtWidgets.QLabel("No blocking fault")
        self.statusBar().addWidget(self.revision_status)
        self.statusBar().addPermanentWidget(self.presentation_status)
        self.statusBar().addPermanentWidget(self.fault_status)

    def _identity_label(
        self,
        heading: str,
        value: str,
        *,
        object_name: str = "identityReadout",
        minimum_width: int = 125,
    ) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(f"{heading}\n{value}")
        label.setObjectName(object_name)
        label.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        label.setMinimumWidth(minimum_width)
        return label

    def _restore_view_preferences(self) -> None:
        theme_key = str(
            self.settings.value("view/theme", ACADEMIC_INSTRUMENT_LIGHT.key)
        )
        if theme_key not in THEMES:
            theme_key = ACADEMIC_INSTRUMENT_LIGHT.key
        try:
            requested_scale = float(
                cast(Any, self.settings.value("view/font_scale", 1.0))
            )
        except (TypeError, ValueError):
            requested_scale = 1.0
        density = str(self.settings.value("view/density", "comfortable"))
        self._theme = THEMES[theme_key]
        self._font_scale = min(
            FONT_SCALES, key=lambda item: abs(item - requested_scale)
        )
        self._density = density if density in DENSITIES else "comfortable"
        self.settings_page.sync(self._theme.key, self._font_scale, self._density)

    def refresh_theme_admission(self) -> str:
        getter = getattr(self, 'theme_change_block_reason', None)
        reason = getter() if getter else ''
        for action in self.theme_actions.values():
            action.setEnabled(not reason)
            action.setToolTip(reason)
        self.settings_page.theme.setEnabled(not reason)
        self.settings_page.theme.setToolTip(reason)
        self.product_button.setToolTip(reason)
        return reason

    def set_theme(self, key: str, *, remember: bool = True) -> bool:
        if key not in THEMES:
            raise ValueError(f"unknown Desktop theme: {key}")
        reason = self.refresh_theme_admission()
        if reason:
            self.settings_page.sync(self._theme.key, self._font_scale, self._density)
            for name, action in self.theme_actions.items():
                action.setChecked(name == self._theme.key)
            self.statusBar().showMessage(reason, 5000)
            return False
        self._theme = THEMES[key]
        if remember:
            self.settings.setValue("view/theme", key)
        self._apply_theme()
        return True

    def set_font_scale(self, scale: float, *, remember: bool = True) -> None:
        self._font_scale = min(FONT_SCALES, key=lambda item: abs(item - float(scale)))
        if remember:
            self.settings.setValue("view/font_scale", self._font_scale)
        self._apply_theme()

    def set_density(self, density: str, *, remember: bool = True) -> None:
        if density not in DENSITIES:
            raise ValueError(f"unknown display density: {density}")
        self._density = density
        if remember:
            self.settings.setValue("view/density", density)
        self._apply_theme()

    def _theme_stylesheet_extra(self) -> str:
        """Allow specialized pages to join the single shell-wide style update."""
        return ""

    def _apply_theme(self) -> None:
        self.setPalette(shell_palette(self._theme))
        self.setStyleSheet(
            shell_stylesheet(
                self._theme,
                font_scale=self._font_scale,
                density=self._density,
            ) + self._theme_stylesheet_extra()
        )
        for row in range(self.navigation.count()):
            stage = self.route_id_at(row)
            item = self.navigation.item(row)
            if item is not None:
                item.setIcon(shell_icon(stage, self._theme.text_secondary))
        self.navigation.set_theme(self._theme)
        self.product_button.set_theme(self._theme)
        for checkbox in self.findChildren(ContrastCheckBox):
            checkbox.set_theme(self._theme)
        for scrollbar in self.findChildren(HoverExpandScrollBar):
            scrollbar.set_theme(self._theme)
        for splitter in self.findChildren(SemanticThemeSplitter):
            splitter.set_theme(self._theme)
        self.run_page.recorders.set_theme(self._theme)
        self.theme_actions[self._theme.key].setChecked(True)
        self.scale_actions[self._font_scale].setChecked(True)
        self.density_actions[self._density].setChecked(True)
        self.settings_page.sync(self._theme.key, self._font_scale, self._density)
        self._refresh_active_stage_marker()

    def route_id_at(self, row: int) -> str:
        item = self.navigation.item(row)
        return str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "") if item else ""

    def route_host(self, route_id: str) -> QtWidgets.QWidget:
        return self.route_hosts[route_id]

    def replace_route_host(self, route_id: str, host: QtWidgets.QWidget) -> None:
        previous = self.route_host(route_id)
        index = self.pages.indexOf(previous)
        current = self.pages.currentWidget() is previous
        self.pages.removeWidget(previous)
        self.route_hosts[route_id] = host
        self.pages.insertWidget(index, host)
        if current:
            self.pages.setCurrentWidget(host)
        self._sync_live_recording_surface()
        previous.deleteLater()

    def select_route(self, route_id: str) -> None:
        for row in range(self.navigation.count()):
            if self.route_id_at(row) == route_id:
                self.navigation.setCurrentRow(row)
                return
        raise KeyError(route_id)

    def _navigate_to_row(self, row: int) -> None:
        if 0 <= row < self.pages.count():
            stage = self.route_id_at(row)
            self._refresh_occupancy_visibility()
            self.navigation.set_compact_mode(True)
            if hasattr(self, "presentation_status"):
                self.presentation_status.setVisible(stage != "run")
                self.statusBar().setVisible(stage != "run")
            self._set_page_index(row)
            self.statusBar().showMessage(
                f"Viewing {STAGE_LABELS[stage].title()}", 1800
            )

    def apply_route_registry(self, registry: object) -> None:
        by_id = getattr(registry, "by_id", None)
        if not callable(by_id):
            return
        routes = by_id()
        if not isinstance(routes, Mapping):
            raise TypeError("route registry must return a mapping")
        for row in range(self.navigation.count()):
            stage = self.route_id_at(row)
            item = self.navigation.item(row)
            if item is None:
                continue
            definition = routes.get(stage)
            available = bool(getattr(definition, "available", True))
            reason = str(getattr(definition, "unavailable_reason", "") or "")
            item.setToolTip("" if available else reason)
            # Availability must not overwrite the runtime-stage role (+1).
            item.setData(QtCore.Qt.ItemDataRole.UserRole + 2, available)

    def set_occupancy_text(self, text: str) -> None:
        value = str(text or "").strip()
        self.occupancy_strip.setText(value)
        self._refresh_occupancy_visibility()

    def _refresh_occupancy_visibility(self) -> None:
        # The warning explains why Offline is blocked, not ordinary Live use.
        # Device/operation admission remains owned by the runtime coordinator.
        row = self.navigation.currentRow()
        offline_selected = self.route_id_at(row) == "offline"
        self.occupancy_strip.setVisible(offline_selected and bool(self.occupancy_strip.text()))

    @QtCore.Slot(int)
    def _set_navigation_reserve_width(self, width: int) -> None:
        self.navigation_reserve.setFixedWidth(width)
        self._sync_navigation_geometry()

    def _sync_navigation_geometry(self) -> None:
        if not hasattr(self, "body") or not hasattr(self, "navigation"):
            return
        self.navigation.setGeometry(
            0,
            0,
            self.navigation.drawer_width,
            self.body.height(),
        )
        self.navigation.raise_()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is getattr(self, "body", None) and event.type() in {
            QtCore.QEvent.Type.Resize,
            QtCore.QEvent.Type.Show,
        }:
            QtCore.QTimer.singleShot(0, self._sync_navigation_geometry)
        return super().eventFilter(watched, event)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        if event.type() == QtCore.QEvent.Type.WindowStateChange:
            minimized = bool(self.windowState() & QtCore.Qt.WindowState.WindowMinimized)
            if minimized != self._presentation_minimized:
                self._presentation_minimized = minimized
                self.setProperty("presentationMinimized", minimized)
                self.run_page.setUpdatesEnabled(not minimized or self._live_recording_surface_active)
                if not minimized:
                    self.run_page.update()
                self.presentationVisibilityChanged.emit(not minimized)
        super().changeEvent(event)

    def set_live_recording_surface_active(self, active: bool) -> None:
        """Keep the actual Live recording surface laid out while another page covers it."""
        if self._live_recording_surface_active == bool(active):
            return
        self._live_recording_surface_active = bool(active)
        # QWidget.render skips children with updates disabled. Recording still
        # needs their current text even when the native window is minimized.
        self.run_page.setUpdatesEnabled(bool(active) or not self._presentation_minimized)
        self._sync_live_recording_surface()

    def _sync_live_recording_surface(self) -> None:
        layout = self.pages.layout()
        if not isinstance(layout, QtWidgets.QStackedLayout):
            return
        current = self.pages.currentWidget()
        live = self.route_host("run")
        active = self._live_recording_surface_active
        self.pages.set_live_layout(current is live or active)
        # Only the current page and the same production Live page remain visible.
        # QWidget.render() then avoids hidden-ancestor layout preparation per frame.
        for index in range(self.pages.count()):
            page = self.pages.widget(index)
            if page is not None:
                page.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
                page.setVisible(page is current or (active and page is live))
        background = active and live is not current
        if background and not self._background_live_focus:
            focus = self.focusWidget()
            if focus is not None and self.run_page.isAncestorOf(focus):
                self.navigation.setFocus()
            for widget in self.run_page.findChildren(QtWidgets.QWidget):
                policy = widget.focusPolicy()
                if policy != QtCore.Qt.FocusPolicy.NoFocus:
                    self._background_live_focus[widget] = policy
                    widget.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        elif not background:
            for widget, policy in self._background_live_focus.items():
                if isValid(widget):
                    widget.setFocusPolicy(policy)
            self._background_live_focus.clear()
        if current is not None:
            current.raise_()

    def _set_page_index(self, row: int) -> None:
        if not 0 <= row < self.pages.count():
            return
        stage = self.route_id_at(row)
        page = self.route_host(stage)
        route_timing_trace.set_route(stage)
        self.pages.setCurrentWidget(page)
        self._sync_live_recording_surface()
        if page is None:
            return
        if self._page_animation is not None:
            self._page_animation.stop()
        if self._page_effect_page is not None and isValid(self._page_effect_page):
            self._page_effect_page.setGraphicsEffect(
                None  # pyright: ignore[reportArgumentType]
            )
        # An opaque current page must cover the retained Live surface completely.
        if self._live_recording_surface_active:
            self._page_effect_page = None
            return
        effect = QtWidgets.QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        self._page_effect_page = page
        animation = QtCore.QVariantAnimation(self)
        animation.setDuration(MOTION_PAGE_MS)
        animation.setStartValue(0.72)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(
            lambda value, target=effect: target.setOpacity(float(cast(Any, value))) if isValid(target) else None
        )

        def finish() -> None:
            if isValid(page) and page.graphicsEffect() is effect:
                page.setGraphicsEffect(None)  # pyright: ignore[reportArgumentType]
            if self._page_effect_page is page:
                self._page_effect_page = None

        animation.finished.connect(finish)
        self._page_animation = animation
        animation.start()

    @QtCore.Slot()
    def _toggle_theme(self) -> None:
        target = (
            ACADEMIC_INSTRUMENT_DARK.key
            if self._theme is ACADEMIC_INSTRUMENT_LIGHT
            else ACADEMIC_INSTRUMENT_LIGHT.key
        )
        if self.set_theme(target):
            self.statusBar().showMessage(f"Theme: {THEMES[target].label}", 1400)

    def apply_snapshot(self, payload: Mapping[str, Any]) -> bool:
        """Project a newer valid snapshot; retain the last valid view on failure."""

        try:
            candidate = LiveRunSnapshot.from_mapping(payload)
        except LiveRunSnapshotContractError as exc:
            self._set_projection_fault(str(exc))
            self.snapshotRejected.emit(str(exc))
            return False
        if self._snapshot is not None and candidate.revision <= self._snapshot.revision:
            reason = (
                f"stale snapshot revision {candidate.revision}; "
                f"current revision is {self._snapshot.revision}"
            )
            self._set_projection_fault(reason)
            self.snapshotRejected.emit(reason)
            return False
        try:
            for page in self.page_by_stage.values():
                project = getattr(page, "apply_snapshot", None)
                if callable(project):
                    project(candidate)
            self._apply_global_snapshot(candidate)
        except (KeyError, TypeError, ValueError) as exc:
            reason = f"snapshot projection failed: {exc}"
            self._set_projection_fault(reason)
            self.snapshotRejected.emit(reason)
            return False
        self._snapshot = candidate
        self.revision_status.setText(f"Snapshot r{candidate.revision}")
        return True

    def _apply_global_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        previous_fault_style = self.fault_status.objectName()
        previous_presentation_style = self.presentation_status.objectName()
        identity = snapshot.section("identity")
        workflow = snapshot.section("workflow")
        project_name = _text(identity.get("project_name"))
        run_id = _text(identity.get("run_id"))
        effective_mode = _text(identity.get("effective_mode"))
        self.project_label.setText(f"PROJECT\n{project_name}")
        self.run_label.setText(f"LIVE\n{run_id}")
        self.mode_label.setText(f"MODE\n{effective_mode}")
        mode_summary = effective_mode
        project_display = project_name.replace("_", " ")
        run_display = run_id.replace("_", " ")
        self.global_context.setText(
            f"PROJECT  {project_display}  ·  LIVE  {run_display}\n{mode_summary.upper()}"
        )
        self.global_context.setToolTip(
            f"Project: {project_name}\nLive session: {run_id}\nMode: {effective_mode}"
        )
        stage = str(workflow.get("stage") or "prepare").lower()
        self.stage_badge.setText(stage.upper())
        self._active_stage = stage if stage in STAGES else "prepare"
        self._refresh_active_stage_marker()
        faults = [
            _as_mapping(fault)
            for fault in snapshot.sequence("faults")
            if _as_mapping(fault).get("blocking")
        ]
        if faults:
            messages = [
                f"{_text(fault.get('severity')).upper()} · {_text(fault.get('source'))}: {_text(fault.get('message'))}"
                for fault in faults
            ]
            self.fault_strip.setText("\n".join(messages))
            self.fault_strip.setVisible(True)
            self.fault_status.setText(f"{len(faults)} blocking fault(s)")
            self.fault_status.setObjectName("statusDanger")
        else:
            self.fault_strip.clear()
            self.fault_strip.setVisible(False)
            self.fault_status.setText("No blocking fault")
            self.fault_status.setObjectName("statusGood")
        health = snapshot.section("presentation_health")
        self.presentation_status.setText(
            f"LIVE VIEW {_number(health.get('ui_fps'), 1, ' FPS')} · "
            f"{_text(health.get('surface_state'))}"
        )
        end_phase = _as_mapping(snapshot.section('plan').get('live_end')).get('phase')
        if end_phase in {'releasing', 'release_failed'}:
            self.presentation_status.setText('LIVE VIEW — · release pending')
        self.presentation_status.setToolTip(
            "Live video image updates painted per second, including rendering for LIVE recording. "
            "This is not the current page's responsiveness, camera delivery or RAW write FPS."
        )
        self.presentation_status.setObjectName(
            "statusWarning" if health.get("stalls") else "statusGood"
        )
        if self.fault_status.objectName() != previous_fault_style:
            self.style().unpolish(self.fault_status)
            self.style().polish(self.fault_status)
        if self.presentation_status.objectName() != previous_presentation_style:
            self.style().unpolish(self.presentation_status)
            self.style().polish(self.presentation_status)

    def _refresh_active_stage_marker(self) -> None:
        active = getattr(self, "_active_stage", "prepare")
        self.navigation.set_active_stage(active)

    def _set_projection_fault(self, reason: str) -> None:
        self.fault_strip.setText(f"PRESENTATION INPUT REJECTED · {reason}")
        self.fault_strip.setVisible(True)
        self.fault_status.setText("Snapshot rejected; last valid view retained")
        self.fault_status.setObjectName("statusDanger")
        self.style().unpolish(self.fault_status)
        self.style().polish(self.fault_status)

    def set_video_image(self, image: QtGui.QImage | None) -> None:
        self.run_page.set_video_image(image)

    def presentation_health(self) -> dict[str, Any]:
        result = self.run_page.video_stage.video.presentation_health()
        handle = self.windowHandle()
        result.update(backing_store_timing=self._backing_store_timings.snapshot(),
                      window_active=self.isActiveWindow(), minimized=self.isMinimized(),
                      exposed=handle.isExposed() if handle is not None else None,
                      device_pixel_ratio=self.devicePixelRatioF())
        return result


__all__ = [
    "STAGES",
    "STAGE_LABELS",
    "ContrastCheckBox",
    "HoverExpandScrollBar",
    "DesktopReadonlyShell",
]
