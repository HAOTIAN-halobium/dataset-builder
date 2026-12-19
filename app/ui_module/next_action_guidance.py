"""Presentation-only, synchronized slow cues over existing enabled actions."""
import math
import time
from PySide6 import QtCore, QtGui, QtWidgets


def breathing_level(elapsed):
    return (1.0 - math.cos(2.0 * math.pi * ((elapsed % 4.0) / 4.0))) / 2.0


def guidance_colour(level, dark=True):
    start, end = (QtGui.QColor('#bdd8de'), QtGui.QColor('#f8faf9')) if dark else (
        QtGui.QColor('#c8ddd9'), QtGui.QColor('#d9d3e8'))
    return QtGui.QColor(*(round(a + (b-a)*level) for a, b in
                         zip((start.red(), start.green(), start.blue()), (end.red(), end.green(), end.blue()))))


class ButtonCue(QtWidgets.QWidget):
    def __init__(self, button):
        super().__init__(button)
        self.button, self.level, self.dark = button, 0.0, True
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.hide()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor('#7d9ea5'), 1))
        painter.setBrush(guidance_colour(self.level, self.dark))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)
        painter.setPen(QtGui.QColor('#18363d'))
        painter.setFont(self.button.font())
        painter.drawText(self.rect().adjusted(4, 2, -4, -2),
                         QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap |
                         QtCore.Qt.TextFlag.TextShowMnemonic,
                         self.button.currentText() if isinstance(self.button, QtWidgets.QComboBox) else self.button.text())
        if isinstance(self.button, QtWidgets.QComboBox):
            x, y = self.width()-14, self.height()//2
            painter.setBrush(QtGui.QColor('#18363d'))
            painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x-4,y-2),QtCore.QPointF(x+4,y-2),QtCore.QPointF(x,y+3)]))


class GuidanceLabel(QtWidgets.QLabel):
    """Paint the breathing fill without stylesheet/layout work on every frame."""
    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self.level: float | None = None
        self.dark = True
        self.setMargin(4)

    def paintEvent(self, event):
        if self.level is not None:
            painter = QtGui.QPainter(self)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(guidance_colour(self.level, self.dark))
            painter.drawRoundedRect(self.rect(), 4, 4)
            painter.setPen(QtGui.QColor('#18363d'))
            painter.setFont(self.font())
            text = self.fontMetrics().elidedText(self.text(), QtCore.Qt.TextElideMode.ElideRight, max(0,self.width()-8))
            painter.drawText(self.rect().adjusted(4,0,-4,0), QtCore.Qt.AlignmentFlag.AlignVCenter, text)
            return
        super().paintEvent(event)


class NextActionGuidance(QtCore.QObject):
    def __init__(self, parent, help_label):
        super().__init__(parent)
        self.help_label = help_label
        self.targets: list[QtWidgets.QWidget] = []
        self.cues: dict[QtWidgets.QWidget, ButtonCue] = {}
        self.dark = True
        self.message = ''
        self.origin = time.monotonic()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def set_theme(self, dark):
        self.dark = bool(dark)
        self.tick()

    def set_targets(self, targets, message=''):
        targets = list(dict.fromkeys(t for t in targets if t.isEnabled() and not t.isHidden()))
        if targets != self.targets or message != self.message:
            for target in self.targets:
                target.setProperty('guidanceLevel', None)
                target.update()
                if target in self.cues:
                    self.cues[target].hide()
            self.targets = targets
            self.message = message
            self.origin = time.monotonic()
        self.help_label.setText(message or ('Next step: choose a highlighted action.' if targets else ''))
        self.help_label.setToolTip(self.help_label.text())
        self.tick()

    def tick(self):
        elapsed = time.monotonic() - self.origin
        level = breathing_level(elapsed)
        any_active = False
        for target in self.targets:
            active = target.isVisible() and target.isEnabled()
            any_active = any_active or active
            if isinstance(target, (QtWidgets.QPushButton, QtWidgets.QComboBox)):
                cue = self.cues.get(target)
                if cue is None:
                    cue = self.cues[target] = ButtonCue(target)
                cue.setVisible(active)
                if active:
                    cue.setGeometry(target.rect())
                    cue.level = level
                    cue.dark = self.dark
                    cue.raise_()
                    cue.update()
            else:
                target.setProperty('guidanceLevel', level if active else None)
                target.setProperty('guidanceDark', self.dark)
                target.update()
        if isinstance(self.help_label, GuidanceLabel):
            self.help_label.level = level if any_active else None
            self.help_label.dark = self.dark
            self.help_label.update()
