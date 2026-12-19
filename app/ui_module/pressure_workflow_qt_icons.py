"""Small, semantic, resolution-independent icons for the Qt Studio shell."""

from __future__ import annotations

from PySide6 import QtCore, QtGui


class _SemanticIconEngine(QtGui.QIconEngine):
    def __init__(self, symbol: str, color: str) -> None:
        super().__init__()
        self.symbol = symbol
        self.color = str(color)

    def clone(self) -> QtGui.QIconEngine:
        return _SemanticIconEngine(self.symbol, self.color)

    def pixmap(
        self,
        size: QtCore.QSize,
        mode: QtGui.QIcon.Mode,
        state: QtGui.QIcon.State,
    ) -> QtGui.QPixmap:
        ratio = 2.0
        image = QtGui.QPixmap(size * ratio)
        image.setDevicePixelRatio(ratio)
        image.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        self.paint(painter, QtCore.QRect(QtCore.QPoint(), size), mode, state)
        painter.end()
        return image

    def paint(
        self,
        painter: QtGui.QPainter,
        rect: QtCore.QRect,
        mode: QtGui.QIcon.Mode,
        state: QtGui.QIcon.State,
    ) -> None:
        del state
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        opacity = 0.35 if mode == QtGui.QIcon.Mode.Disabled else 1.0
        painter.setOpacity(opacity)
        side = float(min(rect.width(), rect.height()))
        painter.translate(rect.center())
        painter.scale(side / 24.0, side / 24.0)
        pen = QtGui.QPen(QtGui.QColor(self.color), 1.8)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        self._draw(painter)
        painter.restore()

    def _draw(self, p: QtGui.QPainter) -> None:
        s = self.symbol
        if s in {"left", "right"}:
            direction = -1 if s == "left" else 1
            p.drawLine(QtCore.QPointF(-8 * direction, 0), QtCore.QPointF(8 * direction, 0))
            p.drawLine(QtCore.QPointF(8 * direction, 0), QtCore.QPointF(3 * direction, -5))
            p.drawLine(QtCore.QPointF(8 * direction, 0), QtCore.QPointF(3 * direction, 5))
            return
        if s in {"undo", "redo"}:
            direction = -1 if s == "undo" else 1
            path = QtGui.QPainterPath(QtCore.QPointF(-8 * direction, 6))
            path.cubicTo(
                QtCore.QPointF(-7 * direction, -3),
                QtCore.QPointF(-1 * direction, -7),
                QtCore.QPointF(7 * direction, -4),
            )
            p.drawPath(path)
            p.drawLine(
                QtCore.QPointF(8 * direction, -4),
                QtCore.QPointF(3 * direction, -8),
            )
            p.drawLine(
                QtCore.QPointF(8 * direction, -4),
                QtCore.QPointF(4 * direction, 1),
            )
            return
        if s in {"zoom_in", "zoom_out"}:
            p.drawEllipse(QtCore.QRectF(-8, -8, 12, 12))
            p.drawLine(QtCore.QPointF(2, 2), QtCore.QPointF(9, 9))
            p.drawLine(QtCore.QPointF(-5, -2), QtCore.QPointF(1, -2))
            if s == "zoom_in":
                p.drawLine(QtCore.QPointF(-2, -5), QtCore.QPointF(-2, 1))
            return
        if s in {"fit_workflow", "fit_selection"}:
            p.drawRect(QtCore.QRectF(-8, -7, 16, 14))
            margin = 2 if s == "fit_workflow" else 4
            p.drawRect(QtCore.QRectF(-8 + margin, -7 + margin, 16 - 2 * margin, 14 - 2 * margin))
            return
        if s == "zoom_reset":
            p.drawRect(QtCore.QRectF(-8, -7, 16, 14))
            p.drawText(QtCore.QRectF(-8, -7, 16, 14), QtCore.Qt.AlignmentFlag.AlignCenter, "1:1")
            return
        if s in {"copy", "duplicate"}:
            p.drawRect(QtCore.QRectF(-8, -8, 11, 13))
            p.drawRect(QtCore.QRectF(-3, -3, 11, 13))
            if s == "duplicate":
                p.drawLine(QtCore.QPointF(2, 3), QtCore.QPointF(6, 3))
                p.drawLine(QtCore.QPointF(4, 1), QtCore.QPointF(4, 5))
            return
        if s == "paste":
            p.drawRoundedRect(QtCore.QRectF(-7, -6, 14, 15), 1.5, 1.5)
            p.drawRoundedRect(QtCore.QRectF(-4, -9, 8, 4), 1.5, 1.5)
            return
        if s == "cut":
            p.drawEllipse(QtCore.QRectF(-8, 3, 5, 5))
            p.drawEllipse(QtCore.QRectF(3, 3, 5, 5))
            p.drawLine(QtCore.QPointF(-5, 4), QtCore.QPointF(6, -7))
            p.drawLine(QtCore.QPointF(5, 4), QtCore.QPointF(-6, -7))
            return
        if s in {"new", "save", "export"}:
            p.drawRect(QtCore.QRectF(-7, -9, 14, 18))
            p.drawLine(QtCore.QPointF(2, -9), QtCore.QPointF(7, -4))
            if s == "new":
                p.drawLine(QtCore.QPointF(-3, 2), QtCore.QPointF(3, 2))
                p.drawLine(QtCore.QPointF(0, -1), QtCore.QPointF(0, 5))
            elif s == "save":
                p.drawRect(QtCore.QRectF(-4, -8, 7, 5))
                p.drawRect(QtCore.QRectF(-4, 1, 8, 6))
            else:
                p.drawLine(QtCore.QPointF(0, -2), QtCore.QPointF(0, 6))
                p.drawLine(QtCore.QPointF(0, 6), QtCore.QPointF(-4, 2))
                p.drawLine(QtCore.QPointF(0, 6), QtCore.QPointF(4, 2))
            return
        if s == "open":
            p.drawRect(QtCore.QRectF(-8, -6, 7, 4))
            p.drawPath(QtGui.QPainterPath(QtCore.QPointF(-9, -3)))
            p.drawPolygon([QtCore.QPointF(-9, -3), QtCore.QPointF(9, -3), QtCore.QPointF(6, 8), QtCore.QPointF(-7, 8)])
            return
        if s == "delete":
            p.drawRect(QtCore.QRectF(-6, -5, 12, 13))
            p.drawLine(QtCore.QPointF(-8, -7), QtCore.QPointF(8, -7))
            p.drawLine(QtCore.QPointF(-3, -9), QtCore.QPointF(3, -9))
            return
        if s == "add":
            p.drawRoundedRect(QtCore.QRectF(-9, -7, 18, 14), 2, 2)
            p.drawLine(QtCore.QPointF(-4, 0), QtCore.QPointF(4, 0))
            p.drawLine(QtCore.QPointF(0, -4), QtCore.QPointF(0, 4))
            return
        if s == "validate":
            p.drawEllipse(QtCore.QRectF(-8, -8, 16, 16))
            p.drawLine(QtCore.QPointF(-5, 0), QtCore.QPointF(-1, 4))
            p.drawLine(QtCore.QPointF(-1, 4), QtCore.QPointF(6, -4))
            return
        if s == "channels":
            for x in (-6.0, 0.0, 6.0):
                p.drawLine(QtCore.QPointF(x, -7), QtCore.QPointF(x, 7))
                p.drawEllipse(QtCore.QRectF(x - 2, (-3 if x == 0 else 1) - 2, 4, 4))
            return
        if s in {"group", "ungroup"}:
            p.drawRoundedRect(QtCore.QRectF(-9, -7, 18, 14), 3, 3)
            p.drawRect(QtCore.QRectF(-6, -3, 4, 6))
            p.drawRect(QtCore.QRectF(2, -3, 4, 6))
            if s == "ungroup":
                p.drawLine(QtCore.QPointF(-9, -7), QtCore.QPointF(9, 7))
            return
        if s == "lock":
            p.setBrush(QtGui.QColor(self.color))
            p.drawRect(QtCore.QRectF(-6, -1, 12, 9))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawArc(QtCore.QRectF(-5, -8, 10, 12), 0, 180 * 16)
            return
        if s in {"select_all", "deselect"}:
            dash = QtGui.QPen(p.pen())
            dash.setStyle(QtCore.Qt.PenStyle.DashLine)
            p.setPen(dash)
            p.drawRect(QtCore.QRectF(-8, -7, 16, 14))
            if s == "select_all":
                p.setPen(QtGui.QPen(QtGui.QColor(self.color), 1.8))
                p.drawLine(QtCore.QPointF(-4, 0), QtCore.QPointF(-1, 3))
                p.drawLine(QtCore.QPointF(-1, 3), QtCore.QPointF(5, -4))
            return
        if s == "close":
            p.drawLine(QtCore.QPointF(-7, -7), QtCore.QPointF(7, 7))
            p.drawLine(QtCore.QPointF(7, -7), QtCore.QPointF(-7, 7))
            return
        p.drawEllipse(QtCore.QRectF(-7, -7, 14, 14))


def semantic_icon(symbol: str, color: str = "#263746") -> QtGui.QIcon:
    return QtGui.QIcon(_SemanticIconEngine(symbol, color))


__all__ = ["semantic_icon"]
