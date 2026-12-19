"""Lightweight, shared vector identity. No application pages or runtime imports."""
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets


# Geometric D (left) + B (right): DATASET BUILDER. Reference slide order is
# expanded / joined / folded; application openness follows 3 -> 2 -> 1.
# Each cut piece retains its geometry; only its translation is interpolated.
# The PPT's small hand-drawn size differences are normalized, not animated.
_DB_PARTS = (
    ('d_spine', ((279, 0), (363, 120), (363, 600), (279, 720)),
     ((0, 0), (0, 0), (-44, 0))),
    ('d_upper', ((362, 49), (565, 334), (481, 334), (362, 168)),
     ((0, 67), (0, 0), (-18, -8))),
    ('d_lower', ((361, 670), (565, 386), (481, 386), (361, 552)),
     ((0, -68), (0, 0), (-18, 8))),
    ('b_upper', ((564.068, 10.180), (766.854, 242.448),
                 (683.041, 242.448), (564.068, 106.179)),
     ((0, 96), (0, 0), (16, -10))),
    # Slide 3 is the dimensional reference: the upper tip and return meet
    # at the same x/y. The old narrow return left a notch inside the B.
    ('b_return', ((682.403, 240.449), (766.854, 240.449),
                  (634.535, 375.755), (634.535, 289.397)),
     ((0, 98), (0, 0), (43, 4))),
    ('b_lower', ((566, 312.487), (770.681, 530.666),
                 (686.868, 530.666), (566, 402.661)),
     ((0, 0), (0, 0), (14, 0))),
    # Match the lower stroke's tip, without the old protruding needle.
    ('b_foot', ((566, 542.667), (770.119, 542.667), (566, 622.576)),
     ((0, -12), (0, 0), (25, 18))),
    # These two cut pieces fill the B spine while folded. As the D strokes
    # separate, they travel with them and expose the diagonal cuts. Permanent
    # holes here made the compact silhouette look like a different letter.
    ('b_upper_cut', ((482, 220), (566, 334), (482, 334)),
     ((0, 0), (0, 0), (-18, -8))),
    ('b_lower_cut', ((482, 386), (566, 386), (482, 500)),
     ((0, 0), (0, 0), (-18, 8))),
)
_B_SPINE = (
    ((482, 0), (566, 108), (566, 334), (482, 220)),
    ((518, 334), (566, 334), (566, 386), (518, 386)),
    ((482, 500), (566, 386), (566, 612), (482, 720)),
)


def _part_offset(poses, openness):
    """Monotone, C1-continuous rigid translation through the three PPT poses.

    A shared clock moves all pieces together. Matching tangents at the middle
    pose remove the old abrupt change of direction; zero endpoint tangents
    settle the cut pieces without bounce, rotation, scaling or overshoot.
    """
    t = max(0., min(1., float(openness))) * 2
    segment = min(int(t), 1)
    fraction = t - segment
    result = []
    for axis in (0, 1):
        a, b, c = (pose[axis] for pose in poses)
        left, right = b-a, c-b
        # Harmonic tangent preserves monotonicity. A stationary coordinate
        # stays stationary, instead of drifting backwards before separation.
        middle = 2*left*right/(left+right) if left*right > 0 else 0.
        values, slopes = (a, b, c), (0., middle, 0.)
        u = fraction
        result.append((2*u**3-3*u**2+1)*values[segment]
                      + (u**3-2*u**2+u)*slopes[segment]
                      + (-2*u**3+3*u**2)*values[segment+1]
                      + (u**3-u**2)*slopes[segment+1])
    return tuple(result)


def draw_mark(painter, rect, openness=0.0, ink='#24282d'):
    """Draw the same D/B components at all three keyframes, without morphing.

    Separating rigid cut pieces replace the PPT's white helper masks. Coloured
    inserts sit behind the moving strokes and are covered in the folded pose.
    A fixed viewport prevents artificial scale/position changes while unfolding.
    """
    painter.save()
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    scale = min(rect.width()/620., rect.height()/760.)
    painter.translate(rect.center().x()-525*scale, rect.center().y()-360*scale)
    painter.scale(scale, scale)
    painter.setPen(QtCore.Qt.PenStyle.NoPen)

    def path_for(points, offset=(0, 0)):
        dx, dy = offset
        path = QtGui.QPainterPath()
        path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(x+dx, y+dy) for x,y in points]))
        path.closeSubpath()
        return path

    painter.setBrush(QtGui.QColor('#d17880'))
    painter.drawPath(path_for(((482, 335), (526, 335), (526, 385), (482, 385)),
                             _part_offset(((0, 0), (0, 0), (-26, 0)), openness)))
    painter.setBrush(QtGui.QColor('#86aabd'))
    painter.drawPath(path_for(((579, 322), (635, 275), (635, 385)),
                             _part_offset(((-80, 0), (0, 0), (31, 0)), openness)))
    # Fill the union once: antialiasing each adjoining stroke separately leaves
    # background-coloured hairlines in the folded letterforms.
    strokes = QtGui.QPainterPath()
    for points in _B_SPINE:
        strokes = strokes.united(path_for(points))
    for _name, points, poses in _DB_PARTS:
        strokes = strokes.united(path_for(points, _part_offset(poses, openness)))
    painter.setBrush(QtGui.QColor(ink))
    painter.drawPath(strokes)
    painter.restore()


def draw_title(painter, rect, colour):
    painter.save()
    painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
    painter.setPen(QtGui.QColor(colour))
    large = QtGui.QFont('Segoe UI', 23)
    large.setWeight(QtGui.QFont.Weight.Normal)
    small = QtGui.QFont('Segoe UI', 14)
    small.setWeight(QtGui.QFont.Weight.Normal)
    small.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, 1.15)
    metrics = QtGui.QFontMetrics(large)
    baseline = rect.y() + (rect.height()+metrics.ascent()-metrics.descent())/2
    x = rect.x()
    for text, font in [('D',large),('ATASET',small),(' ',small),('B',large),('UILDER',small)]:
        painter.setFont(font)
        painter.drawText(QtCore.QPointF(x,baseline), text)
        x += QtGui.QFontMetrics(font).horizontalAdvance(text)
    painter.restore()


def application_icon(role='frontend'):
    """Use the shared, unoutlined DB geometry with distinct application inks."""
    colours = {'frontend': '#6b7278', 'studio': '#17191c'}
    ink = colours[role]
    icon = QtGui.QIcon()
    for size in (16, 24, 32, 48, 64, 128):
        pixmap = QtGui.QPixmap(size, size)
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        draw_mark(painter, QtCore.QRectF(1, 1, size-2, size-2), ink=ink)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def configure_application_identity(app, role):
    """Assign taskbar grouping before windows are created; never change file associations."""
    import os
    if os.name == 'nt':
        import ctypes
        import warnings
        identity = {'frontend': 'DatasetBuilder.Desktop', 'studio': 'DatasetBuilder.PressureStudio'}[role]
        set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id.restype = ctypes.c_long
        result = set_id(identity)
        if result < 0:
            warnings.warn(f'Windows taskbar identity could not be set (HRESULT {result})', RuntimeWarning)
    app.setWindowIcon(application_icon(role))


class ProductIdentity(QtWidgets.QWidget):
    """Bounded transition: update only this small region, never a layout."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.openness = 0.
        self.target = 0.
        self.ink = '#24282d'
        self.animation = QtCore.QVariantAnimation(self)
        self.animation.setDuration(1800)
        # Geometry already eases each rigid translation. Applying a second
        # easing curve here compresses movement into too few visible frames.
        self.animation.setEasingCurve(QtCore.QEasingCurve.Type.Linear)
        self.animation.valueChanged.connect(self._value)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def _value(self, value):
        self.openness = float(value)
        self.update()

    def set_running(self, running):
        target = float(bool(running))
        if self.window().isMinimized() or not self.isVisible():
            self.target = self.openness = target
            self.animation.stop()
            return
        if target == self.target:
            return
        self.target = target
        self.animation.stop()
        if not self.isVisible():
            self._value(target)
            return
        self.animation.setStartValue(self.openness)
        self.animation.setEndValue(target)
        self.animation.start()

    def hideEvent(self, event):
        self.animation.stop()
        self.openness = self.target
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        draw_mark(painter, QtCore.QRectF(self.rect()), self.openness, self.ink)


class StartupFeedback(QtWidgets.QWidget):
    firstPaint = QtCore.Signal()
    cancelled = QtCore.Signal()

    def __init__(self):
        super().__init__(None, QtCore.Qt.WindowType.SplashScreen)
        self.setObjectName('datasetBuilderStartup')
        self.setWindowTitle('DATASET BUILDER')
        self.setWindowIcon(application_icon())
        self.resize(460, 118)
        self.identity = ProductIdentity(self)
        self.identity.setGeometry(18, 15, 82, 82)
        self.stage = 'Loading interface'
        self.painted = False
        self.handed_off = False
        self.paint_times = []

    def finish_handoff(self):
        """Release startup immediately; fade only after the ready window has painted."""
        if self.handed_off:
            return
        self.handed_off = True
        self.identity.animation.stop()
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        effect = QtWidgets.QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)
        self._handoff_animation = QtCore.QPropertyAnimation(effect, b'opacity', self)
        self._handoff_animation.setDuration(100)
        self._handoff_animation.setStartValue(1.)
        self._handoff_animation.setEndValue(0.)
        self._handoff_animation.finished.connect(self.close)
        self._handoff_animation.start()

    def paintEvent(self, event):
        import time
        self.paint_times.append(time.perf_counter())
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor('#edf1f4'))
        painter.setPen(QtGui.QColor('#8199aa'))
        painter.drawRect(self.rect().adjusted(0,0,-1,-1))
        draw_title(painter, QtCore.QRectF(117,18,330,50), '#24282d')
        painter.setFont(QtGui.QFont('Segoe UI',10))
        painter.setPen(QtGui.QColor('#536575'))
        painter.drawText(QtCore.QRect(119,77,320,25), self.stage)
        painter.end()
        if not self.painted:
            self.painted = True
            self.firstPaint.emit()

    def closeEvent(self, event):
        if not self.handed_off:
            self.cancelled.emit()
        super().closeEvent(event)
