"""Shared Live/Offline calibration controls; hosts own frames and commit timing."""
import json
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets
from runtime_module.calibration_selection import manual_selection, reuse_history
from vision_module.calibration.calibration_snapshot import CalibrationSnapshot


class CalibrationCanvas(QtWidgets.QWidget):
    pointsChanged = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = QtGui.QImage()
        self.points = []
        self.dragging = None
        self.zoom = 1.0
        self.pan = QtCore.QPointF()
        self.pan_start = None
        self.setMinimumSize(180, 130)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        self.setAccessibleName('Three-point channel calibration image')

    def image_rect(self):
        if self.image.isNull():
            return QtCore.QRectF()
        size = self.image.size().scaled(self.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
        width, height = size.width()*self.zoom, size.height()*self.zoom
        return QtCore.QRectF((self.width()-width)/2+self.pan.x(), (self.height()-height)/2+self.pan.y(), width, height)

    def source_point(self, position):
        rect = self.image_rect()
        if rect.isEmpty() or not rect.contains(position):
            return None
        return [min(self.image.width()-1, (position.x()-rect.x())*self.image.width()/rect.width()),
                min(self.image.height()-1, (position.y()-rect.y())*self.image.height()/rect.height())]

    def display_point(self, point):
        rect = self.image_rect()
        return QtCore.QPointF(rect.x()+point[0]*rect.width()/self.image.width(),
                             rect.y()+point[1]*rect.height()/self.image.height())

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.RightButton:
            self.pan_start = event.position()
            return
        if not self.isEnabled() or event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        point = self.source_point(event.position())
        if point is None:
            return
        self.dragging = next((i for i, value in enumerate(self.points)
                              if (self.display_point(value)-event.position()).manhattanLength() < 16), None)
        if self.dragging is None and len(self.points) < 3:
            self.points.append(point)
            self.dragging = len(self.points)-1
        self.pointsChanged.emit()
        self.update()

    def mouseMoveEvent(self, event):
        if self.pan_start is not None:
            self.pan += event.position()-self.pan_start
            self.pan_start = event.position()
            self.update()
            return
        point = self.source_point(event.position())
        if self.dragging is not None and point is not None:
            self.points[self.dragging] = point
            self.pointsChanged.emit()
            self.update()

    def mouseReleaseEvent(self, event):
        self.dragging = None
        self.pan_start = None

    def wheelEvent(self, event):
        self.zoom = min(8.0, max(1.0, self.zoom * (1.2 if event.angleDelta().y() > 0 else 1/1.2)))
        if self.zoom == 1:
            self.pan = QtCore.QPointF()
        self.update()
        event.accept()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        theme = getattr(self.window(), '_theme', None)
        painter.fillRect(self.rect(), QtGui.QColor(theme.media_canvas) if theme else self.palette().base())
        rect = self.image_rect()
        if rect.isEmpty():
            painter.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, 'Load a frame to calibrate')
            return
        painter.drawImage(rect, self.image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        # Screen-space strokes stay readable over both bright chip interiors
        # and dark walls, independently of the image zoom and host theme.
        guides = QtGui.QPainterPath()
        if len(self.points) >= 2:
            guides.moveTo(self.display_point(self.points[0]))
            guides.lineTo(self.display_point(self.points[1]))
        if len(self.points) == 3:
            (ax, ay), (bx, by), (cx, cy) = self.points
            dx, dy = bx-ax, by-ay
            length2 = dx*dx+dy*dy
            if length2 > 0:
                t = ((cx-ax)*dx+(cy-ay)*dy)/length2
                foot = (ax+t*dx, ay+t*dy)
                guides.moveTo(self.display_point((cx, cy)))
                guides.lineTo(self.display_point(foot))
                shift = (cx-foot[0], cy-foot[1])
                guides.moveTo(self.display_point((ax+shift[0], ay+shift[1])))
                guides.lineTo(self.display_point((bx+shift[0], by+shift[1])))
        accent = QtGui.QColor('#d7191c')
        halo = QtGui.QColor('#ffffff')
        for color, width in ((halo, 4.5), (accent, 2.3)):
            painter.setPen(QtGui.QPen(color, width))
            painter.drawPath(guides)
        # Hollow handles preserve the visible measurement location.
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        for point in self.points:
            display = self.display_point(point)
            for color, width in ((halo, 4.5), (accent, 2.3)):
                painter.setPen(QtGui.QPen(color, width))
                painter.drawEllipse(display, 6, 6)
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(max(11.0, font.pointSizeF()))
        painter.setFont(font)
        metrics = QtGui.QFontMetricsF(font)
        handles = [QtCore.QRectF(self.display_point(point)-QtCore.QPointF(9, 9),
                                QtCore.QSizeF(18, 18)) for point in self.points]
        labels = []
        for i, point in enumerate(self.points):
            display = self.display_point(point)
            text = str(i+1)
            width, height = metrics.horizontalAdvance(text)+8, metrics.height()+4
            candidates = [QtCore.QRectF(
                max(2.0, min(display.x()+dx, self.width()-width-2)),
                max(2.0, min(display.y()+dy, self.height()-height-2)), width, height)
                for dx, dy in ((10, -height-9), (10, 10),
                               (-width-10, -height-9), (-width-10, 10))]
            # A compact Live drawer may bring two endpoints close together.
            # Move only the number, never the measurement point or its ring.
            label = next((box for box in candidates
                          if not any(box.intersects(other) for other in handles+labels)), candidates[0])
            labels.append(label.adjusted(-2, -2, 2, 2))
            painter.setPen(QtGui.QPen(accent, 1))
            painter.setBrush(halo)
            painter.drawRoundedRect(label, 3, 3)
            painter.drawText(label, QtCore.Qt.AlignmentFlag.AlignCenter, text)


class CalibrationDrawer(QtWidgets.QWidget):
    automaticRequested = QtCore.Signal(dict)
    selectionConfirmed = QtCore.Signal(dict)
    cancelled = QtCore.Signal()
    expandedChanged = QtCore.Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.binding = {}
        self.candidate = None
        self.active_snapshot = None
        self._active_payload = ''
        self._active_identity = ''
        self._context_id = None
        self.history = None
        self.history_path = ''
        self.setObjectName('calibrationDrawerContents')
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        self.summary = QtWidgets.QLabel()
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)
        self.details = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.details)
        layout.setContentsMargins(8, 8, 8, 8)
        root.addWidget(self.details)
        self.method = QtWidgets.QComboBox()
        self.method.addItems(['Automatic', 'Manual three-point', 'Historical calibration'])
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(['Physical dimensions (µm)', 'Pixel dimensions only'])
        self.width = QtWidgets.QDoubleSpinBox()
        self.width.setRange(.001, 1000000)
        self.width.setDecimals(3)
        self.width.setValue(100)
        self.width.setSuffix(' µm')
        form = QtWidgets.QFormLayout()
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow('Method', self.method)
        form.addRow('Measurement', self.mode)
        form.addRow('Known channel width', self.width)
        layout.addLayout(form)
        self.instruction = QtWidgets.QLabel('Select two points on one wall, then one on the opposite parallel wall. Drag points to adjust; scroll to zoom and right-drag to pan.')
        self.instruction.setWordWrap(True)
        layout.addWidget(self.instruction)
        self.canvas = CalibrationCanvas()
        layout.addWidget(self.canvas, 1)
        self.reset_points = QtWidgets.QPushButton('Clear points')
        self.reset_points.clicked.connect(self.clear_points)
        layout.addWidget(self.reset_points)
        self.load_history = QtWidgets.QPushButton('Load historical calibration…')
        self.load_history.clicked.connect(self.choose_history)
        layout.addWidget(self.load_history)
        self.save_active = QtWidgets.QPushButton('Save active calibration…')
        self.save_active.setEnabled(False)
        self.save_active.hide()  # Hosts without an active runtime retain candidate export.
        self.save_active.clicked.connect(self.save_active_snapshot)
        layout.addWidget(self.save_active)
        self.save_calibration = QtWidgets.QPushButton('Save candidate calibration…')
        self.save_calibration.clicked.connect(self.save_snapshot)
        layout.addWidget(self.save_calibration)
        self.scale_only = QtWidgets.QCheckBox('Reuse scale with current three-point geometry')
        self.compatibility = QtWidgets.QCheckBox('I confirm matching optics and channel position')
        layout.addWidget(self.scale_only)
        layout.addWidget(self.compatibility)
        self.status = QtWidgets.QLabel('Calibration is the first step.')
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        row = QtWidgets.QHBoxLayout()
        self.preview_button = QtWidgets.QPushButton('Prepare calibration')
        self.confirm_button = QtWidgets.QPushButton('Confirm')
        self.cancel_button = QtWidgets.QPushButton('Cancel')
        for button in (self.preview_button, self.confirm_button, self.cancel_button):
            row.addWidget(button)
        root.addLayout(row)
        self.more_button = QtWidgets.QToolButton()
        self.more_button.setAutoRaise(True)
        self.more_button.setStyleSheet(
            'QToolButton { background: transparent; border: 1px solid transparent; padding: 3px 2px; }'
            'QToolButton:hover, QToolButton:focus { border-color: palette(mid); }')
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.more_button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.more_button.toggled.connect(self.set_expanded)
        root.addWidget(self.more_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.preview_button.clicked.connect(self.prepare)
        self.confirm_button.clicked.connect(self.confirm)
        self.cancel_button.clicked.connect(self.cancel)
        self.canvas.pointsChanged.connect(self.invalidate)
        self.method.currentIndexChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.width.valueChanged.connect(self.invalidate)
        self.scale_only.toggled.connect(self.refresh)
        self.compatibility.toggled.connect(self.invalidate)
        self.refresh()
        self.set_expanded(False)

    @property
    def expanded(self):
        return self.more_button.isChecked()

    def apply_runtime_context(self, context):
        """Initialize editing once per runtime; refresh export authority separately."""
        context_id = context.get('context_id')
        if context_id and context_id != self._context_id:
            self._context_id = context_id
            width = context.get('prepare_width_um')
            if width is not None:
                self.width.setValue(float(width))
            self.clear_points()
        payload = context.get('active_snapshot_json') or ''
        self.save_active.show()
        identity = context.get('active_snapshot_id') or ''
        if (payload, identity) != (self._active_payload, self._active_identity):
            self._active_payload = payload
            self._active_identity = identity
            self.active_snapshot = None
            try:
                if payload:
                    snapshot = CalibrationSnapshot.from_dict(json.loads(payload))
                    if snapshot.calibration_id != identity:
                        raise ValueError('Active calibration identity mismatch')
                    self.active_snapshot = snapshot
            except (ValueError, TypeError, KeyError) as exc:
                self.status.setText('Active calibration export unavailable: ' + str(exc))
        self.save_active.setEnabled(self.active_snapshot is not None)

    def set_expanded(self, expanded):
        with QtCore.QSignalBlocker(self.more_button):
            self.more_button.setChecked(expanded)
        self.details.setVisible(expanded)
        self.summary.setVisible(not expanded)
        self.more_button.setText('Fewer calibration options' if expanded else 'More calibration options…')
        self.more_button.setAccessibleName(self.more_button.text())
        self.updateGeometry()
        self.expandedChanged.emit(expanded)

    def set_frame(self, image, binding):
        self.canvas.image = image.copy()
        self.canvas.zoom = 1.0
        self.canvas.pan = QtCore.QPointF()
        self.binding = dict(binding)
        self.clear_points()

    def clear_points(self):
        self.canvas.points = []
        self.canvas.update()
        self.invalidate()

    def invalidate(self, *_):
        self.candidate = None
        self.confirm_button.setEnabled(False)
        unit = ('Pixel only' if self.mode.currentIndex() else
                'Physical dimensions (µm)' if self.method.currentIndex() == 2 else f'{self.width.value():g} µm')
        self.summary.setText(self.method.currentText() + ' · ' + unit)

    def refresh(self, *_):
        self.invalidate()
        manual = self.method.currentIndex() == 1 or (self.method.currentIndex() == 2 and self.scale_only.isChecked())
        historical = self.method.currentIndex() == 2
        self.canvas.setVisible(manual)
        self.reset_points.setVisible(manual)
        self.instruction.setVisible(manual)
        self.load_history.setVisible(historical)
        self.scale_only.setVisible(historical)
        self.compatibility.setVisible(historical)
        self.width.setEnabled(self.mode.currentIndex() == 0 and not historical)
        self.preview_button.setText('Auto calibrate' if self.method.currentIndex() == 0 else 'Prepare calibration')

    def choose_history(self):
        name, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Load calibration', '', 'Calibration (*.json)')
        if name:
            try:
                self.load_history_path(name)
            except Exception as exc:
                self.status.setText(str(exc))

    def load_history_path(self, name):
        self.history = CalibrationSnapshot.from_dict(json.loads(Path(name).read_text(encoding='utf-8-sig')))
        self.history_path = str(Path(name).resolve())
        self.mode.setCurrentIndex(0 if self.history.state['is_calibrated'] else 1)
        self.invalidate()
        self.status.setText(f'Loaded {self.history.calibration_id}; confirm compatibility before applying.')

    def prepare(self):
        self.invalidate()
        try:
            if self.method.currentIndex() == 0:
                self.automaticRequested.emit(dict(measurement_mode='pixel' if self.mode.currentIndex() else 'physical', real_width_um=self.width.value()))
                return
            if self.canvas.image.isNull() or not self.binding:
                raise ValueError('Load a current source frame first')
            if self.method.currentIndex() == 1:
                self.candidate = manual_selection(self.canvas.points, self.binding,
                    real_width_um=self.width.value() if self.mode.currentIndex() == 0 else None)
            else:
                if self.history is None:
                    raise ValueError('Load historical calibration first')
                geometry = manual_selection(self.canvas.points, self.binding).state if self.scale_only.isChecked() else None
                self.candidate = reuse_history(self.history, self.binding, geometry=geometry,
                    scale_only=self.scale_only.isChecked(), confirmed=self.compatibility.isChecked(), source_ref=self.history_path)
                if self.mode.currentIndex() == 1:
                    from vision_module.calibration.manual_geometry import with_measurement_mode
                    self.candidate = CalibrationSnapshot.from_state(with_measurement_mode(self.candidate.state, 'pixel'),
                        evidence=self.candidate.evidence)
            state = self.candidate.state
            scale = f"{state['um_per_pixel']:.6g} µm/px" if state['is_calibrated'] else 'Pixel only; physical dimensions unavailable'
            self.status.setText(f"Channel width: {state['final_px_dist']:.3f} px · {scale}. Confirm to apply.")
            self.confirm_button.setEnabled(True)
        except Exception as exc:
            self.status.setText(str(exc))

    def confirm(self):
        if self.candidate is not None:
            self.selectionConfirmed.emit(self.candidate.to_dict())

    def save_snapshot(self):
        if self.candidate is None:
            self.status.setText('Prepare a candidate first, or use Save active calibration.')
            return
        self._export_snapshot(self.candidate, 'candidate')

    def save_active_snapshot(self):
        if self.active_snapshot is not None:
            self._export_snapshot(self.active_snapshot, 'active')

    def _export_snapshot(self, snapshot, source):
        name, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save ' + source + ' calibration', snapshot.calibration_id + '.json', 'Calibration (*.json)')
        if not name:
            return
        try:
            from data_module.calibration_snapshot_store import export_calibration
            export_calibration(snapshot, name)
            self.status.setText(source.capitalize() + ' calibration saved.')
            self.status.setToolTip(str(name))
        except Exception as exc:
            self.status.setText('Calibration could not be saved: ' + str(exc))

    def cancel(self):
        self.invalidate()
        self.cancelled.emit()
        self.status.setText('Candidate discarded; the active calibration is unchanged.')
