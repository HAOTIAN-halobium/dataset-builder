"""Main keyboard reference and focus-scoped cleaner input; no device access."""
from PySide6 import QtCore, QtGui, QtWidgets
from runtime_module.manual_pressure_pulse import KEY_GROUPS, KEY_ROLES, keyboard_channels


class CleaningKeyboard(QtWidgets.QWidget):
    command = QtCore.Signal(str, bool)
    focusChanged = QtCore.Signal(bool)
    ACTIONS = {key:f'CH{slot+1} {label}' for slot,keys in enumerate(KEY_GROUPS)
               for key,label in zip(keys,('+','−','Pulse'))} | {'X':'Zero all','Q':'Release'}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('cleaningKeyboard')
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(220)
        self.setAccessibleName('Cleaning keys: O L I, W S E, R F T, U J Y: increase, decrease, pulse. Shift fine, X zero, Q release. Close and enable, then focus camera.')
        self.active = False
        self.ready = False
        self.available_roles = set()
        self.pulse_roles = set()
        self.channel_labels = {}
        self.compact = False

    def set_availability(self, active: bool, ready: bool) -> None:
        if (active, ready) != (self.active, self.ready):
            self.active, self.ready = active, ready
            self.update()

    def mousePressEvent(self, event):
        self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        event.accept()

    def focusInEvent(self, event):
        self.focusChanged.emit(True); self.update(); super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.focusChanged.emit(False); self.update(); super().focusOutEvent(event)

    def keyPressEvent(self, event):
        modifiers = event.modifiers()
        disallowed = QtCore.Qt.KeyboardModifier.ControlModifier | QtCore.Qt.KeyboardModifier.AltModifier | QtCore.Qt.KeyboardModifier.MetaModifier
        if self.hasFocus() and not event.isAutoRepeat() and not (modifiers & disallowed) and self.active:
            key = QtGui.QKeySequence(event.key()).toString().upper()
            if key in self.ACTIONS and (self.ready or key in {'X', 'Q'}):
                self.command.emit(key, bool(modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier))
                event.accept()
                return
        super().keyPressEvent(event)

    @staticmethod
    def keys():
        result = []
        rows = [
            [('`',1), *[(c,1) for c in '1234567890-='], ('Backspace',2)],
            [('Tab',1.5), *[(c,1) for c in 'QWERTYUIOP[]'], ('\\',1.5)],
            [('Caps',1.75), *[(c,1) for c in "ASDFGHJKL;'"], ('Enter',2.25)],
            [('Shift',2.25), *[(c,1) for c in 'ZXCVBNM,./'], ('Shift',2.75)],
            [('Ctrl',1.25),('Win',1.25),('Alt',1.25),('Space',6.25),('Alt',1.25),('Win',1.25),('Menu',1.25),('Ctrl',1.25)],
        ]
        for row, keys in enumerate(rows):
            x=0.
            for label,width in keys:
                result.append((label,x,float(row),width,1.)); x+=width
        return result

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        palette = self.window().palette()
        slots = keyboard_channels(self.available_roles)
        actions = {'X': ('Zero all', '#efb4b4'), 'Q': ('Release', '#b8c9e8'),
                   'Shift': ('Fine', '#b8c9e8')}
        colours = ('#efc98e', '#9fd8ee', '#c7b9eb', '#add9b4')
        for slot, (name, keys) in enumerate(zip(slots, KEY_GROUPS)):
            if name is None:
                continue
            label = self.channel_labels.get(name, name)
            for key, function in zip(keys, ('+', '−', 'Pulse')):
                caption = function
                if function == 'Pulse' and name not in self.pulse_roles:
                    caption = 'Unset'
                actions[key] = (caption, colours[slot])
        keys = self.keys()
        columns, rows = 15., 5.
        if self.compact:
            keys = [(key, float(slot * 3 + index), 0., 1., 1.)
                    for slot, group in enumerate(KEY_GROUPS)
                    for index, key in enumerate(group)]
            columns, rows = 12., 1.
        unit = min((self.width() - 12) / columns, (self.height() - 12) / rows)
        painter.translate((self.width() - unit * columns) / 2, 6)
        for label, x, y, width, height in keys:
            rect = QtCore.QRectF(x * unit, y * unit, width * unit - 3, height * unit - 3)
            action = actions.get(label) if self.available_roles else None
            # This is a reference, not an input-authorization indicator. Cleaning
            # requires the reference to be closed before manual keys can be armed.
            painter.setBrush(QtGui.QColor(action[1]) if action else palette.color(QtGui.QPalette.ColorRole.Base))
            painter.setPen(palette.color(QtGui.QPalette.ColorRole.Mid))
            painter.drawRect(rect)
            painter.setPen(QtGui.QColor('#172431') if action else palette.color(QtGui.QPalette.ColorRole.Text))
            font = QtGui.QFont(self.font())
            font.setPixelSize(max(9, min(14, int(unit * .29))))
            painter.setFont(font)
            if action:
                painter.drawText(rect.adjusted(2, 1, -2, -rect.height() * .50), QtCore.Qt.AlignmentFlag.AlignCenter, label)
                font.setPixelSize(max(8, min(11, int(unit * .23))))
                painter.setFont(font)
                caption = QtGui.QFontMetrics(font).elidedText(action[0], QtCore.Qt.TextElideMode.ElideRight, max(1, int(rect.width() - 4)))
                painter.drawText(rect.adjusted(2, rect.height() * .56, -2, -1), QtCore.Qt.AlignmentFlag.AlignCenter, caption)
            else:
                painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, label)
        painter.end()
