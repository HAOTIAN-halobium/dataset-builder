from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from automation_module.sequences.pressure_plan_document import PressurePlanDocument
from automation_module.sequences.pressure_workflow_execution_view import phase_boundary_text, workflow_start_text
from automation_module.sequences.pressure_workflow_authoring import (
    group_descendant_node_ids,
    phase_edit_locked,
    pressure_workflow_studio_state,
    studio_group_depth,
)
from ui_module.pressure_workflow_design_system import (
    DESIGN_TOKENS,
    PressurePhaseCardView,
    PressureWorkflowDesignTokens,
    blend_hex,
    build_phase_card_view,
    lighten_hex,
    visual_group_color,
)

MAX_STUDIO_NODES = 200
CARD_WIDTH = float(DESIGN_TOKENS.geometry.card_width)
CARD_HEIGHT = float(DESIGN_TOKENS.geometry.card_height)
CARD_GAP = float(DESIGN_TOKENS.geometry.card_gap)


def _color(value: str) -> QtGui.QColor:
    return QtGui.QColor(str(value))


def _font(spec: tuple[Any, ...]) -> QtGui.QFont:
    family = str(spec[0])
    size = int(spec[1])
    font = QtGui.QFont(family, size)
    if len(spec) > 2:
        font.setBold(str(spec[2]).lower() == "bold")
    return font


def _lock_component_offsets(unlock_progress: float) -> tuple[float, float]:
    progress = max(0.0, min(1.0, float(unlock_progress)))
    return -3.0 * progress, 4.0 * progress


def _draw_lock_glyph(
    painter: QtGui.QPainter,
    center: QtCore.QPointF,
    *,
    unlock_progress: float,
    color: QtGui.QColor,
    lock_interior_color: str = DESIGN_TOKENS.palette.lock_tile,
) -> None:
    """Draw a two-part lock whose shackle/body separate when unlocked."""

    painter.save()
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    progress = max(0.0, min(1.0, float(unlock_progress)))
    pen = QtGui.QPen(color, 2.5, QtCore.Qt.PenStyle.SolidLine)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    body_offset, shackle_offset = _lock_component_offsets(progress)
    body_center_x = center.x() + body_offset
    shackle_center_x = center.x() + shackle_offset
    body = QtCore.QRectF(body_center_x - 7.0, center.y() - 1.0, 14.0, 10.0)
    painter.fillRect(body, color)
    lock_interior = _color(lock_interior_color)
    painter.fillRect(
        QtCore.QRectF(body_center_x - 1.5, center.y() + 2.0, 3.0, 5.0),
        lock_interior,
    )
    shackle = QtGui.QPainterPath()
    shackle.moveTo(shackle_center_x - 5.0, center.y() - 1.0)
    shackle.lineTo(shackle_center_x - 5.0, center.y() - 6.0)
    shackle.cubicTo(
        shackle_center_x - 5.0,
        center.y() - 11.0,
        shackle_center_x + 5.0,
        center.y() - 11.0,
        shackle_center_x + 5.0,
        center.y() - 6.0,
    )
    shackle.lineTo(shackle_center_x + 5.0, center.y() - 1.0)
    shackle_inner = QtGui.QPainterPath()
    shackle_inner.moveTo(shackle_center_x - 2.5, center.y() - 1.0)
    shackle_inner.lineTo(shackle_center_x - 2.5, center.y() - 6.0)
    shackle_inner.cubicTo(
        shackle_center_x - 2.5,
        center.y() - 8.0,
        shackle_center_x + 2.5,
        center.y() - 8.0,
        shackle_center_x + 2.5,
        center.y() - 6.0,
    )
    shackle_inner.lineTo(shackle_center_x + 2.5, center.y() - 1.0)
    shackle_inner.closeSubpath()
    painter.fillPath(shackle_inner, lock_interior)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.drawPath(shackle)
    painter.restore()


class DisclosureItem(QtWidgets.QGraphicsObject):
    """Compact hover disclosure with click-to-pin behavior."""

    def __init__(
        self,
        heading: str,
        detail: str,
        color: str,
        *,
        runtime: bool,
        tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
        parent: QtWidgets.QGraphicsItem | None = None,
    ) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self.heading = str(heading)
        self.detail = str(detail)
        self.border_color = _color(color)
        self.runtime = bool(runtime)
        self._progress = 0.0
        self._pinned = False
        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(QtCore.Qt.MouseButton.LeftButton)
        self.setZValue(30.0)
        self._animation = QtCore.QVariantAnimation(self)
        self._animation.setDuration(self.tokens.motion.selection_duration_ms)
        self._animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_value_changed)

    @property
    def progress(self) -> float:
        return self._progress

    @property
    def pinned(self) -> bool:
        return self._pinned

    def boundingRect(self) -> QtCore.QRectF:
        if self.runtime:
            return QtCore.QRectF(-82.0, -58.0, 164.0, 78.0)
        return QtCore.QRectF(-78.0, -30.0, 156.0, 60.0)

    def shape(self) -> QtGui.QPainterPath:
        path = QtGui.QPainterPath()
        # Keep hover ownership independent of the animated panel geometry.  A
        # changing hit shape can repeatedly emit leave/enter events while the
        # panel expands, which presents as a visible hover "twitch".
        path.addRect(QtCore.QRectF(-22.0, -22.0, 44.0, 44.0))
        return path

    def _panel_rect(self) -> QtCore.QRectF:
        width = 26.0 + 128.0 * self._progress
        height = 24.0 + 30.0 * self._progress
        if self.runtime:
            return QtCore.QRectF(-width / 2.0, -height - 5.0, width, height)
        return QtCore.QRectF(-width / 2.0, -height / 2.0, width, height)

    def _animate(self, target: float) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._progress)
        self._animation.setEndValue(float(target))
        self._animation.start()

    def set_hovered(self, hovered: bool) -> None:
        if hovered:
            self._animate(1.0)
        elif not self._pinned:
            self._animate(0.0)

    def toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._animate(1.0 if self._pinned else 0.0)

    def _on_value_changed(self, value: Any) -> None:
        # boundingRect() is deliberately fixed, so re-indexing scene geometry
        # on every animation frame is both unnecessary and destabilises hover.
        self._progress = max(0.0, min(1.0, float(value)))
        self.update()

    def hoverEnterEvent(self, event: QtWidgets.QGraphicsSceneHoverEvent) -> None:
        self.set_hovered(True)
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QtWidgets.QGraphicsSceneHoverEvent) -> None:
        self.set_hovered(False)
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event: QtWidgets.QGraphicsSceneMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.toggle_pin()
            event.accept()
            return
        super().mousePressEvent(event)

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionGraphicsItem,
        widget: QtWidgets.QWidget | None = None,
    ) -> None:
        del option, widget
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        if self._progress < 0.98:
            size = 17.0 + 7.0 * self._progress
            angle = -45.0 - 45.0 * self._progress
            painter.save()
            painter.rotate(angle)
            painter.setPen(QtGui.QPen(self.border_color, 2.0))
            painter.setBrush(QtGui.QBrush(QtCore.Qt.GlobalColor.white))
            painter.drawRect(QtCore.QRectF(-size / 2.0, -size / 2.0, size, size))
            painter.restore()
        if self._progress <= 0.02:
            return
        panel = self._panel_rect()
        painter.setPen(QtGui.QPen(self.border_color, 1.8))
        painter.setBrush(QtGui.QBrush(QtCore.Qt.GlobalColor.white))
        painter.drawRoundedRect(panel, 9.0, 9.0)
        if self._progress < 0.72:
            return
        painter.setPen(_color(self.tokens.palette.text_primary))
        painter.setFont(_font(self.tokens.typography.micro))
        painter.drawText(
            panel.adjusted(8.0, 5.0, -8.0, -panel.height() / 2.0 + 2.0),
            QtCore.Qt.AlignmentFlag.AlignCenter,
            self.heading,
        )
        painter.setFont(_font(self.tokens.typography.caption))
        painter.drawText(
            panel.adjusted(8.0, panel.height() / 2.0 - 2.0, -8.0, -4.0),
            QtCore.Qt.AlignmentFlag.AlignCenter,
            self.detail,
        )


class PhaseCardItem(QtWidgets.QGraphicsObject):
    def __init__(
        self,
        view: PressurePhaseCardView,
        *,
        on_recording_toggle: Callable[[str, str], None] | None = None,
        on_select: Callable[[str, bool, bool], None],
        on_context: Callable[[str, QtCore.QPoint], None],
        on_lock_toggle: Callable[[str], None],
        tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
    ) -> None:
        super().__init__()
        self.tokens = tokens
        self.view_model = view
        self._selected = False
        self._tile_angle = 0.0
        self._lock_progress = 0.0 if view.author_locked else 1.0
        self._on_select = on_select
        self._on_context = on_context
        self._on_lock_toggle = on_lock_toggle
        self._on_recording_toggle = on_recording_toggle
        self.setToolTip(view.recording_error or (
            "RAW / UI: click text to select recording streams" if view.recording_editable
            else "Control step: no video recording"))
        self.setAcceptHoverEvents(True)

        self.setZValue(10.0)
        self._rotation_animation = QtCore.QVariantAnimation(self)
        self._rotation_animation.setDuration(self.tokens.motion.selection_duration_ms)
        self._rotation_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._rotation_animation.valueChanged.connect(self._set_tile_angle)
        self._lock_animation = QtCore.QVariantAnimation(self)
        self._lock_animation.setDuration(self.tokens.motion.selection_duration_ms)
        self._lock_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._lock_animation.valueChanged.connect(self._set_lock_progress)
        self.runtime_disclosure: DisclosureItem | None = None
        if view.runtime_locked:
            self.setToolTip(self.toolTip() + "\nGrouped execution: " +
                            (view.runtime_group_id or "linked steps"))
        self._detail_tooltip = self.toolTip()

    @property
    def node_id(self) -> str:
        return self.view_model.node_id

    @property
    def tile_angle(self) -> float:
        return self._tile_angle

    @property
    def selected_visual_state(self) -> bool:
        return self._selected

    @property
    def lock_progress(self) -> float:
        return self._lock_progress

    def boundingRect(self) -> QtCore.QRectF:
        return QtCore.QRectF(-18.0, -24.0, CARD_WIDTH + 66.0, CARD_HEIGHT + 52.0)

    def _card_rect(self) -> QtCore.QRectF:
        return QtCore.QRectF(30.0, 20.0, CARD_WIDTH, CARD_HEIGHT)

    @staticmethod
    def recording_rect(stream: str) -> QtCore.QRectF:
        # A4: 9 px below the card top, using the footer's micro typography.
        return QtCore.QRectF(72.0 if stream == "raw" else 115.0, 29.0, 34.0, 13.0)

    def _index_rect(self) -> QtCore.QRectF:
        return QtCore.QRectF(0.0, 14.0, 60.0, 60.0)

    def _lock_rect(self) -> QtCore.QRectF:
        return QtCore.QRectF(15.0, 69.0, 30.0, 30.0)

    def set_selected_visual(self, selected: bool, *, animate: bool = True) -> None:
        self._selected = bool(selected)
        target = (
            self.tokens.motion.selection_angle_degrees
            if self._selected and not self.view_model.author_locked
            else 0.0
        )
        self._rotation_animation.stop()
        if animate:
            self._rotation_animation.setStartValue(self._tile_angle)
            self._rotation_animation.setEndValue(target)
            self._rotation_animation.start()
        else:
            self._set_tile_angle(target)
        self.update()

    def set_lock_state(self, locked: bool, *, animate: bool = True) -> None:
        self.view_model = replace(self.view_model, author_locked=bool(locked))
        target = 0.0 if locked else 1.0
        self._lock_animation.stop()
        if animate:
            self._lock_animation.setStartValue(self._lock_progress)
            self._lock_animation.setEndValue(target)
            self._lock_animation.start()
        else:
            self._set_lock_progress(target)
        self.set_selected_visual(self._selected, animate=animate)

    def _set_tile_angle(self, value: Any) -> None:
        self._tile_angle = float(value)
        self.update()

    def _set_lock_progress(self, value: Any) -> None:
        self._lock_progress = max(0.0, min(1.0, float(value)))
        self.update(self._lock_rect().adjusted(-8.0, -12.0, 12.0, 8.0))

    def mousePressEvent(self, event: QtWidgets.QGraphicsSceneMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            event.ignore()
            return
        for stream in ("raw", "ui"):
            if self.recording_rect(stream).contains(event.pos()):
                if self._on_recording_toggle is not None and self.view_model.recording_editable:
                    # Queue the edit: rendering rebuilds the scene and deletes this item.
                    callback, node_id = self._on_recording_toggle, self.node_id
                    QtCore.QTimer.singleShot(0, lambda s=stream: callback(node_id, s))
                event.accept()
                return
        if self._lock_rect().contains(event.pos()):
            self._on_lock_toggle(self.node_id)
            event.accept()
            return
        modifiers = event.modifiers()
        self._on_select(
            self.node_id,
            bool(modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier),
            bool(modifiers & QtCore.Qt.KeyboardModifier.ControlModifier),
        )
        event.accept()

    def contextMenuEvent(self, event: QtWidgets.QGraphicsSceneContextMenuEvent) -> None:
        self._on_context(self.node_id, event.screenPos())
        event.accept()

    def _draw_rotated_tile(
        self,
        painter: QtGui.QPainter,
        rect: QtCore.QRectF,
        *,
        fill: QtGui.QColor,
        outline: QtGui.QColor,
    ) -> None:
        painter.save()
        painter.translate(rect.center())
        painter.rotate(self._tile_angle)
        painter.setPen(QtGui.QPen(outline, 1.2))
        painter.setBrush(fill)
        painter.drawRect(
            QtCore.QRectF(
                -rect.width() / 2.0, -rect.height() / 2.0, rect.width(), rect.height()
            )
        )
        painter.restore()

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionGraphicsItem,
        widget: QtWidgets.QWidget | None = None,
    ) -> None:
        del option, widget
        palette = self.tokens.palette
        typography = self.tokens.typography
        view = self.view_model
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        card = self._card_rect()
        path = QtGui.QPainterPath()
        path.addRoundedRect(card, 13.0, 13.0)
        border_color = _color(palette.accent if self._selected else palette.border)
        painter.setPen(QtGui.QPen(border_color, 3.0 if self._selected else 1.5))
        painter.setBrush(
            _color(palette.surface_selected if self._selected else palette.surface)
        )
        painter.drawPath(path)
        radius = 13.0
        accent = QtGui.QPainterPath()
        accent.moveTo(card.left(), card.top() + radius)
        accent.quadTo(card.left(), card.top(), card.left() + radius, card.top())
        accent.lineTo(card.right() - radius, card.top())
        accent.quadTo(card.right(), card.top(), card.right(), card.top() + radius)
        accent_pen = QtGui.QPen(_color(view.purpose_color), 5.0)
        accent_pen.setCapStyle(QtCore.Qt.PenCapStyle.FlatCap)
        accent_pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(accent_pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawPath(accent)

        painter.setFont(_font(typography.micro))
        for stream in ("raw", "ui"):
            enabled = getattr(view, "recording_" + stream)
            active_color = "#ff9f43" if palette.is_dark else "#cf6f16"
            painter.setPen(_color(active_color if enabled else palette.text_muted))
            painter.drawText(self.recording_rect(stream), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, stream.upper())

        index_rect = self._index_rect()
        self._draw_rotated_tile(
            painter,
            index_rect,
            fill=QtGui.QColor("white"),
            outline=QtGui.QColor("black"),
        )
        painter.setPen(QtGui.QColor("black"))
        index_font = (
            typography.index_compact
            if len(view.index_label.strip()) >= 3
            else typography.index
        )
        painter.setFont(_font(index_font))
        painter.drawText(
            index_rect, QtCore.Qt.AlignmentFlag.AlignCenter, view.index_label
        )

        lock_rect = self._lock_rect()
        self._draw_rotated_tile(
            painter,
            lock_rect,
            fill=_color(palette.lock_tile),
            outline=_color(palette.lock_tile),
        )
        _draw_lock_glyph(
            painter,
            lock_rect.center(),
            unlock_progress=self._lock_progress,
            color=QtGui.QColor("white"),
            lock_interior_color=palette.lock_tile,
        )

        title_rect = QtCore.QRectF(72.0, 39.0, 232.0, 31.0)
        painter.setFont(_font(typography.title))
        painter.setPen(_color(palette.text_primary))
        metrics = QtGui.QFontMetrics(painter.font())
        title = metrics.elidedText(
            view.title,
            QtCore.Qt.TextElideMode.ElideRight,
            int(title_rect.width()),
        )
        painter.drawText(title_rect, QtCore.Qt.AlignmentFlag.AlignVCenter, title)
        self.setToolTip((view.title + "\n" if title != view.title else "") + self._detail_tooltip)

        painter.setFont(_font(typography.purpose))
        painter.setPen(_color(view.purpose_color))
        painter.drawText(QtCore.QRectF(72.0, 67.0, 238.0, 22.0), view.purpose_label)

        compact_channels = len(view.channels) > 2
        channel_y = 96.0 if compact_channels else 102.0
        channel_width = 132.0
        channel_height = 36.0 if compact_channels else 60.0
        for channel_index, channel in enumerate(view.channels):
            column = channel_index % 2
            row = channel_index // 2
            if len(view.channels) == 1:
                x = 123.0
            else:
                x = 50.0 + column * 146.0
            y = channel_y + row * 39.0
            channel_rect = QtCore.QRectF(x, y, channel_width, channel_height)
            painter.setPen(QtGui.QPen(_color(channel.color), 1.5))
            painter.setBrush(_color(palette.surface_raised))
            painter.drawRoundedRect(channel_rect, 7.0, 7.0)
            painter.setFont(_font(typography.micro))
            painter.setPen(_color(channel.color))
            if compact_channels:
                painter.drawText(
                    channel_rect.adjusted(9.0, 2.0, -64.0, -2.0),
                    QtCore.Qt.AlignmentFlag.AlignVCenter,
                    channel.display_name,
                )
            else:
                painter.drawText(
                    channel_rect.adjusted(12.0, 7.0, -8.0, -36.0),
                    channel.display_name,
                )
            painter.setFont(
                _font((typography.family, 12, "bold"))
                if compact_channels
                else _font(typography.pressure)
            )
            painter.setPen(_color(palette.text_primary))
            pressure_rect = (
                channel_rect.adjusted(58.0, 2.0, -32.0, -2.0)
                if compact_channels
                else channel_rect.adjusted(12.0, 24.0, -44.0, -6.0)
            )
            painter.drawText(
                pressure_rect,
                (
                    QtCore.Qt.AlignmentFlag.AlignVCenter
                    | QtCore.Qt.AlignmentFlag.AlignRight
                    if compact_channels
                    else QtCore.Qt.AlignmentFlag.AlignBottom
                ),
                f"{channel.pressure_mbar:.1f}",
            )
            painter.setFont(_font(typography.caption))
            painter.setPen(_color(palette.text_muted))
            painter.drawText(
                (
                    channel_rect.adjusted(102.0, 2.0, -7.0, -2.0)
                    if compact_channels
                    else channel_rect.adjusted(78.0, 29.0, -9.0, -7.0)
                ),
                QtCore.Qt.AlignmentFlag.AlignVCenter
                | QtCore.Qt.AlignmentFlag.AlignRight,
                "mbar",
            )

        painter.setFont(_font(typography.micro))
        painter.setPen(_color(palette.text_secondary))
        painter.drawText(
            QtCore.QRectF(50.0, 178.0, 132.0, 24.0), f"◷  {view.completion_label}"
        )
        acquisition_color = (
            palette.success
            if view.acquisition_icon_id == "dataset"
            else palette.text_secondary
        )
        painter.setPen(_color(acquisition_color))
        painter.drawText(
            QtCore.QRectF(194.0, 178.0, 138.0, 24.0), f"▣  {view.acquisition_label}"
        )


class VisualGroupItem(QtWidgets.QGraphicsObject):
    def __init__(
        self,
        group_id: str,
        name: str,
        rect: QtCore.QRectF,
        color: str,
        *,
        locked: bool,
        depth: int,
        on_select: Callable[[str, bool, bool], None],
        on_context: Callable[[str, QtCore.QPoint], None],
        on_lock_toggle: Callable[[str], None],
        tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
    ) -> None:
        super().__init__()
        self.tokens = tokens
        self.group_id = str(group_id)
        self.name = str(name)
        self.group_rect = QtCore.QRectF(rect)
        self.group_color = _color(color)
        self.locked = bool(locked)
        self.depth = int(depth)
        self._selected = False
        self._tile_angle = 0.0
        self._lock_progress = 0.0 if locked else 1.0
        self._on_select = on_select
        self._on_context = on_context
        self._on_lock_toggle = on_lock_toggle
        self.setZValue(-20.0 + float(depth))
        self._animation = QtCore.QVariantAnimation(self)
        self._animation.setDuration(self.tokens.motion.selection_duration_ms)
        self._animation.valueChanged.connect(self._set_tile_angle)
        self._lock_animation = QtCore.QVariantAnimation(self)
        self._lock_animation.setDuration(self.tokens.motion.selection_duration_ms)
        self._lock_animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._lock_animation.valueChanged.connect(self._set_lock_progress)

    @property
    def selected_visual_state(self) -> bool:
        return self._selected

    @property
    def selection_emphasis(self) -> float:
        geometry = self.tokens.geometry
        return float(
            geometry.group_selected_outline_width
            if self._selected
            else geometry.group_outline_width
        )

    def boundingRect(self) -> QtCore.QRectF:
        lock = self._lock_rect()
        right = max(self.group_rect.right() + 8.0, lock.right() + 8.0)
        bottom = max(self.group_rect.bottom() + 48.0, lock.bottom() + 8.0)
        return QtCore.QRectF(
            self.group_rect.left() - 8.0,
            self.group_rect.top() - 8.0,
            right - self.group_rect.left() + 8.0,
            bottom - self.group_rect.top() + 8.0,
        )

    def _band_rect(self) -> QtCore.QRectF:
        geometry = self.tokens.geometry
        height = float(geometry.group_band_height)
        text_width = QtGui.QFontMetrics(
            _font(self.tokens.typography.group_name)
        ).horizontalAdvance(self.name)
        width = max(
            float(geometry.group_band_min_width),
            float(text_width)
            + float(geometry.group_band_text_left_padding)
            + float(geometry.group_band_text_right_padding)
            + height / 2.0,
        )
        return QtCore.QRectF(
            self.group_rect.left(),
            self.group_rect.bottom()
            - float(geometry.group_band_surface_overlap),
            width,
            height,
        )

    def _lock_rect(self) -> QtCore.QRectF:
        band = self._band_rect()
        return QtCore.QRectF(
            band.right() - band.height() / 2.0,
            band.top(),
            band.height(),
            band.height(),
        )

    def set_selected_visual(self, selected: bool, *, animate: bool = True) -> None:
        self._selected = bool(selected)
        target = (
            self.tokens.motion.selection_angle_degrees
            if selected and not self.locked
            else 0.0
        )
        self._animation.stop()
        if animate:
            self._animation.setStartValue(self._tile_angle)
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self._set_tile_angle(target)
        self.update()

    def set_lock_state(self, locked: bool) -> None:
        self.locked = bool(locked)
        self._lock_animation.stop()
        self._lock_animation.setStartValue(self._lock_progress)
        self._lock_animation.setEndValue(0.0 if locked else 1.0)
        self._lock_animation.start()
        self.set_selected_visual(self._selected)

    def _set_tile_angle(self, value: Any) -> None:
        self._tile_angle = float(value)
        self.update()

    def _set_lock_progress(self, value: Any) -> None:
        self._lock_progress = max(0.0, min(1.0, float(value)))
        self.update(self._lock_rect().adjusted(-8.0, -12.0, 12.0, 8.0))

    def mousePressEvent(self, event: QtWidgets.QGraphicsSceneMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            event.ignore()
            return
        if self._lock_rect().contains(event.pos()):
            self._on_lock_toggle(self.group_id)
            event.accept()
            return
        modifiers = event.modifiers()
        self._on_select(
            self.group_id,
            bool(modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier),
            bool(modifiers & QtCore.Qt.KeyboardModifier.ControlModifier),
        )
        event.accept()

    def contextMenuEvent(self, event: QtWidgets.QGraphicsSceneContextMenuEvent) -> None:
        self._on_context(self.group_id, event.screenPos())
        event.accept()

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionGraphicsItem,
        widget: QtWidgets.QWidget | None = None,
    ) -> None:
        del option, widget
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        geometry = self.tokens.geometry
        band = self._band_rect()
        underlay_top = self.group_rect.bottom() - float(geometry.group_underlay_height)
        underlay_right = min(band.right(), self.group_rect.right())
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self.group_color)
        painter.drawRect(
            QtCore.QRectF(
                self.group_rect.left(),
                underlay_top,
                underlay_right - self.group_rect.left(),
                band.bottom() - underlay_top,
            )
        )
        palette = self.tokens.palette
        surface = _color(
            blend_hex(
                self.group_color.name(),
                palette.group_surface,
                0.18 if self._selected else 0.11,
            )
            if palette.is_dark
            else lighten_hex(
                self.group_color.name(), 0.88 if self._selected else 0.93
            )
        )
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(surface)
        radius = float(geometry.group_corner_radius)
        painter.drawRoundedRect(self.group_rect, radius, radius)
        outline_width = self.selection_emphasis
        outline_rect = self.group_rect.adjusted(
            outline_width / 2.0,
            outline_width / 2.0,
            -outline_width / 2.0,
            -outline_width / 2.0,
        )
        painter.setPen(QtGui.QPen(self.group_color, outline_width))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            outline_rect,
            max(0.0, radius - outline_width / 2.0),
            max(0.0, radius - outline_width / 2.0),
        )
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self.group_color)
        painter.drawRect(band)
        painter.setFont(_font(self.tokens.typography.group_name))
        painter.setPen(QtGui.QColor("white"))
        text_rect = band.adjusted(
            float(geometry.group_band_text_left_padding),
            0.0,
            -band.height() / 2.0
            - float(geometry.group_band_text_right_padding),
            0.0,
        )
        painter.drawText(
            text_rect,
            QtCore.Qt.AlignmentFlag.AlignVCenter,
            self.name,
        )
        lock_rect = self._lock_rect()
        painter.save()
        painter.translate(lock_rect.center())
        painter.rotate(self._tile_angle)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(_color(palette.lock_tile))
        painter.drawRect(
            QtCore.QRectF(
                -lock_rect.width() / 2.0,
                -lock_rect.height() / 2.0,
                lock_rect.width(),
                lock_rect.height(),
            )
        )
        painter.restore()
        _draw_lock_glyph(
            painter,
            lock_rect.center(),
            unlock_progress=self._lock_progress,
            color=QtGui.QColor("white"),
            lock_interior_color=palette.lock_tile,
        )


class PressureWorkflowQtScene(QtWidgets.QGraphicsScene):
    def __init__(
        self,
        *,
        on_phase_select: Callable[[str, bool, bool], None],
        on_phase_context: Callable[[str, QtCore.QPoint], None],
        on_phase_lock_toggle: Callable[[str], None],
        on_group_select: Callable[[str, bool, bool], None],
        on_group_context: Callable[[str, QtCore.QPoint], None],
        on_group_lock_toggle: Callable[[str], None],
        on_phase_recording_toggle: Callable[[str, str], None] | None = None,
        tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self._callbacks = {
            "phase_select": on_phase_select,
            "phase_context": on_phase_context,
            "phase_lock": on_phase_lock_toggle,
            "phase_recording": on_phase_recording_toggle,
            "group_select": on_group_select,
            "group_context": on_group_context,
            "group_lock": on_group_lock_toggle,
        }
        self.phase_items: dict[str, PhaseCardItem] = {}
        self.group_items: dict[str, VisualGroupItem] = {}
        self.completion_items: dict[str, DisclosureItem] = {}
        self.document = PressurePlanDocument()
        self.setBackgroundBrush(_color(self.tokens.palette.app_background))

    def set_design_tokens(self, tokens: PressureWorkflowDesignTokens) -> None:
        self.tokens = tokens
        self.setBackgroundBrush(_color(tokens.palette.app_background))

    def set_document(
        self,
        document: PressurePlanDocument,
        *,
        selected_node_ids: list[str],
        selected_group_ids: list[str],
        animate_selection: bool = False,
    ) -> None:
        self.clear()
        self.document = document
        self.phase_items = {}
        self.group_items = {}
        self.completion_items = {}
        self.boundary_items = {}
        ordered_ids = document.ordered_node_ids()
        remaining = [
            node.node_id for node in document.nodes if node.node_id not in ordered_ids
        ]
        ordered_ids.extend(remaining)
        by_id = {node.node_id: node for node in document.nodes}
        state = pressure_workflow_studio_state(document)
        groups = list(state.get("groups") or [])
        max_depth = max(
            (
                studio_group_depth(document, str(group["studio_group_id"]))
                for group in groups
            ),
            default=-1,
        )
        y = 90.0 + max(0, max_depth + 1) * 28.0
        start_note = self.addText(workflow_start_text(document), QtGui.QFont('Segoe UI', 10))
        start_note.setDefaultTextColor(_color(self.tokens.palette.text_secondary))
        start_note.setTextWidth(min(900, max(1, len(ordered_ids)) * (CARD_WIDTH + CARD_GAP)))
        start_note.setPos(70, -40)
        positions: dict[str, QtCore.QPointF] = {}
        for index, node_id in enumerate(ordered_ids):
            positions[node_id] = QtCore.QPointF(
                70.0 + index * (CARD_WIDTH + CARD_GAP), y
            )

        group_colors = {
            str(group.get("studio_group_id") or ""): visual_group_color(index)
            for index, group in enumerate(groups)
        }
        nested_band_stride = float(
            self.tokens.geometry.group_band_height
            + self.tokens.geometry.group_nested_band_gap
        )
        for group in sorted(
            groups,
            key=lambda item: studio_group_depth(document, str(item["studio_group_id"])),
        ):
            group_id = str(group["studio_group_id"])
            descendants = [
                node_id
                for node_id in group_descendant_node_ids(document, group_id)
                if node_id in positions
            ]
            if not descendants:
                continue
            depth = studio_group_depth(document, group_id)
            extra = max(0, max_depth - depth)
            left = (
                min(positions[node_id].x() for node_id in descendants)
                + 8.0
                - 24.0
                - extra * 18.0
            )
            right = (
                max(positions[node_id].x() for node_id in descendants)
                + CARD_WIDTH
                + 48.0
                + extra * 18.0
            )
            top = y - 30.0 - extra * 22.0
            bottom = y + CARD_HEIGHT + 48.0 + extra * nested_band_stride
            item = VisualGroupItem(
                group_id,
                str(group.get("name") or "Group"),
                QtCore.QRectF(left, top, right - left, bottom - top),
                group_colors[group_id],
                locked=bool(group.get("locked", False)),
                depth=depth,
                on_select=self._callbacks["group_select"],
                on_context=self._callbacks["group_context"],
                on_lock_toggle=self._callbacks["group_lock"],
                tokens=self.tokens,
            )
            self.addItem(item)
            self.group_items[group_id] = item

        for index, node_id in enumerate(ordered_ids):
            node = by_id.get(node_id)
            if node is None:
                continue
            card_view = build_phase_card_view(
                node,
                index,
                author_locked=phase_edit_locked(document, node_id),
                document=document,
                tokens=self.tokens,
            )
            item = PhaseCardItem(
                card_view,
                on_select=self._callbacks["phase_select"],
                on_context=self._callbacks["phase_context"],
                on_lock_toggle=self._callbacks["phase_lock"],
                on_recording_toggle=self._callbacks["phase_recording"],
                tokens=self.tokens,
            )
            item.setPos(positions[node_id])
            self.addItem(item)
            self.phase_items[node_id] = item
            boundary = phase_boundary_text(document, node)
            if boundary:
                note = self.addText(boundary, QtGui.QFont('Segoe UI', 10))
                note.setDefaultTextColor(_color(self.tokens.palette.text_primary))
                note.setTextWidth(CARD_WIDTH + 15)
                note.setPos(positions[node_id].x() + 30, y + CARD_HEIGHT + 70 + max(0, max_depth + 1) * nested_band_stride)
                note.setToolTip(boundary)
                self.boundary_items[node_id] = note
            if index + 1 < len(ordered_ids):
                next_position = positions[ordered_ids[index + 1]]
                start_x = positions[node_id].x() + CARD_WIDTH + 34.0
                end_x = next_position.x() + 22.0
                center_y = y + CARD_HEIGHT / 2.0 + 20.0
                line = self.addLine(
                    start_x,
                    center_y,
                    end_x,
                    center_y,
                    QtGui.QPen(_color(self.tokens.palette.connector), 2.0),
                )
                line.setZValue(2.0)
                arrow = QtWidgets.QGraphicsPolygonItem(
                    QtGui.QPolygonF(
                        [
                            QtCore.QPointF(end_x, center_y),
                            QtCore.QPointF(end_x - 13.0, center_y - 7.0),
                            QtCore.QPointF(end_x - 13.0, center_y + 7.0),
                        ]
                    )
                )
                arrow.setBrush(_color(self.tokens.palette.connector))
                arrow.setPen(QtCore.Qt.PenStyle.NoPen)
                arrow.setZValue(3.0)
                self.addItem(arrow)
                disclosure = DisclosureItem(
                    card_view.completion_heading,
                    card_view.completion_detail_label,
                    card_view.purpose_color,
                    runtime=False,
                    tokens=self.tokens,
                )
                disclosure.setPos((start_x + end_x) / 2.0, center_y)
                self.addItem(disclosure)
                self.completion_items[node_id] = disclosure

        self.set_selection(
            selected_node_ids,
            selected_group_ids=selected_group_ids,
            animate=animate_selection,
        )
        bounds = self.itemsBoundingRect().adjusted(-30.0, -70.0, 60.0, 80.0)
        self.setSceneRect(
            bounds if not bounds.isEmpty() else QtCore.QRectF(0.0, 0.0, 900.0, 420.0)
        )

    def set_selection(
        self,
        node_ids: list[str],
        *,
        selected_group_ids: list[str],
        animate: bool = True,
    ) -> None:
        selected_nodes = set(node_ids)
        selected_groups = set(selected_group_ids)
        for node_id, item in self.phase_items.items():
            item.set_selected_visual(node_id in selected_nodes, animate=animate)
        for group_id, item in self.group_items.items():
            item.set_selected_visual(group_id in selected_groups, animate=animate)


class PressureWorkflowCanvasScrollBar(QtWidgets.QScrollBar):
    """Fixed hit rail with a centred low-glare visual handle."""

    RAIL_THICKNESS = 12
    RESTING_HANDLE_THICKNESS = 4
    ACTIVE_HANDLE_THICKNESS = 8

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation,
        tokens: PressureWorkflowDesignTokens = DESIGN_TOKENS,
    ) -> None:
        super().__init__(orientation)
        self._tokens = tokens
        self._hovered = False
        self._dragging = False
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        if orientation == QtCore.Qt.Orientation.Vertical:
            self.setFixedWidth(self.RAIL_THICKNESS)
        else:
            self.setFixedHeight(self.RAIL_THICKNESS)

    @property
    def visual_handle_thickness(self) -> int:
        return (
            self.ACTIVE_HANDLE_THICKNESS
            if self._hovered or self._dragging or self.hasFocus()
            else self.RESTING_HANDLE_THICKNESS
        )

    def set_design_tokens(self, tokens: PressureWorkflowDesignTokens) -> None:
        self._tokens = tokens
        self.update()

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
        palette = self._tokens.palette
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), _color(palette.surface))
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
        thickness = self.visual_handle_thickness
        if self.orientation() == QtCore.Qt.Orientation.Vertical:
            slider.setLeft((self.width() - thickness) // 2)
            slider.setWidth(thickness)
        else:
            slider.setTop((self.height() - thickness) // 2)
            slider.setHeight(thickness)
        handle_colour = palette.border_hover
        if self._dragging or self.hasFocus():
            handle_colour = palette.accent
        elif self._hovered:
            handle_colour = palette.text_muted
        painter.fillRect(slider, _color(handle_colour))
        painter.end()


class PressureWorkflowQtView(QtWidgets.QGraphicsView):
    zoomChanged = QtCore.Signal(int)
    blankClicked = QtCore.Signal()

    def __init__(
        self, scene: PressureWorkflowQtScene, parent: QtWidgets.QWidget | None = None
    ) -> None:
        super().__init__(scene, parent)
        self._zoom = 1.0
        self._vertical_canvas_scrollbar = PressureWorkflowCanvasScrollBar(
            QtCore.Qt.Orientation.Vertical
        )
        self._horizontal_canvas_scrollbar = PressureWorkflowCanvasScrollBar(
            QtCore.Qt.Orientation.Horizontal
        )
        self.setVerticalScrollBar(self._vertical_canvas_scrollbar)
        self.setHorizontalScrollBar(self._horizontal_canvas_scrollbar)
        self.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing
            | QtGui.QPainter.RenderHint.TextAntialiasing
            | QtGui.QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(
            QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse
        )
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(
            QtWidgets.QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate
        )

    def set_design_tokens(self, tokens: PressureWorkflowDesignTokens) -> None:
        self._vertical_canvas_scrollbar.set_design_tokens(tokens)
        self._horizontal_canvas_scrollbar.set_design_tokens(tokens)

    @property
    def zoom_scale(self) -> float:
        return self._zoom

    def set_zoom(self, scale: float) -> float:
        target = max(0.4, min(1.0, round(float(scale) * 10.0) / 10.0))
        if math.isclose(target, self._zoom, abs_tol=1e-9):
            return self._zoom
        self._zoom = target
        transform = QtGui.QTransform()
        transform.scale(target, target)
        self.setTransform(transform)
        self.zoomChanged.emit(round(target * 100.0))
        return target

    def _fit_rect(self, bounds: QtCore.QRectF) -> float:
        if bounds.isEmpty() or self.viewport().width() <= 0 or self.viewport().height() <= 0:
            return self._zoom
        padded = bounds.adjusted(-28.0, -28.0, 28.0, 28.0)
        scale = min(
            self.viewport().width() / max(1.0, padded.width()),
            self.viewport().height() / max(1.0, padded.height()),
            1.0,
        )
        actual = self.set_zoom(max(0.4, math.floor(scale * 10.0) / 10.0))
        self.centerOn(bounds.center())
        return actual

    def fit_workflow(self) -> float:
        return self._fit_rect(self.scene().itemsBoundingRect())

    def fit_items(self, items: list[QtWidgets.QGraphicsItem]) -> float:
        if not items:
            return self.fit_workflow()
        bounds = QtCore.QRectF()
        for item in items:
            bounds = bounds.united(item.sceneBoundingRect())
        return self._fit_rect(bounds)

    def reveal_item(self, item: QtWidgets.QGraphicsItem) -> None:
        self.ensureVisible(item, 32, 32)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if (
            event.button() == QtCore.Qt.MouseButton.LeftButton
            and self.itemAt(event.position().toPoint()) is None
            and not event.modifiers()
        ):
            self.blankClicked.emit()
        super().mousePressEvent(event)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self._zoom + (0.1 if event.angleDelta().y() > 0 else -0.1))
            event.accept()
            return
        super().wheelEvent(event)


__all__ = [
    "MAX_STUDIO_NODES",
    "DisclosureItem",
    "PhaseCardItem",
    "PressureWorkflowCanvasScrollBar",
    "PressureWorkflowQtScene",
    "PressureWorkflowQtView",
    "VisualGroupItem",
]
