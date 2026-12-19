"""Shared window placement for the production frontend and old UI regressions."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets


def position_frontend_window(shell: QtWidgets.QWidget) -> QtCore.QPoint:
    """Keep the accepted centering behavior without importing test fixtures."""
    screen = shell.screen() or QtGui.QGuiApplication.primaryScreen()
    if screen is None:
        target = QtCore.QPoint(0, 0)
    else:
        available = screen.availableGeometry()
        target = QtCore.QPoint(
            available.left() + max(0, (available.width() - shell.width()) // 2),
            available.top() + max(0, (available.height() - shell.height()) // 2),
        )
    shell.move(target)
    return target
