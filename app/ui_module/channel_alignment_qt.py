"""Production Prepare camera alignment and original-frame ROI editing."""

from __future__ import annotations

from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from data_module.roi_template_store import DEFAULT_TEMPLATE, RoiTemplateStore
from ui_module.roi_geometry_editor_model import RoiGeometryDraftSession
from vision_module.geometry.analysis_roi import build_directional_analysis_roi
from vision_module.geometry.chip_geometry_profile import FrameBinding, RoiRegion
from vision_module.geometry.generation_direction import require_generation_direction
from vision_module.geometry.multi_roi_profile import MultiRoiGeometryProfile
from vision_module.geometry.roi_template import RoiTemplate


class AlignmentCanvas(QtWidgets.QWidget):
    """Map pointer coordinates through image letterboxing, never widget pixels."""

    edited = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("channelAlignmentCanvas")
        self.setMinimumSize(480, 440)
        self.setMouseTracking(True)
        self.image = QtGui.QImage()
        self.draft: RoiGeometryDraftSession | None = None
        self.direction = "R"
        self._press: QtCore.QPointF | None = None
        self._original = (0, 0, 1, 1)
        self._handle = "move"
        self.snap_axes: set[str] = set()
        self.snap_to_center = False
        self.read_only = False

    def _resize_handle(self, point: QtCore.QPointF, rect: QtCore.QRectF, tolerance: float) -> str:
        # Only the eight visible squares resize. The rest of the border, like
        # the interior, moves the whole rectangle without changing its size.
        handles = (("lt", rect.topLeft()), ("rt", rect.topRight()),
                   ("lb", rect.bottomLeft()), ("rb", rect.bottomRight()),
                   ("t", QtCore.QPointF(rect.center().x(), rect.top())),
                   ("b", QtCore.QPointF(rect.center().x(), rect.bottom())),
                   ("l", QtCore.QPointF(rect.left(), rect.center().y())),
                   ("r", QtCore.QPointF(rect.right(), rect.center().y())))
        for handle, position in handles:
            if abs(point.x() - position.x()) <= tolerance and abs(point.y() - position.y()) <= tolerance:
                return handle
        return "move"

    def image_rect(self) -> QtCore.QRectF:
        if self.image.isNull():
            return QtCore.QRectF()
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        return QtCore.QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _point(self, position: QtCore.QPointF) -> QtCore.QPointF:
        target = self.image_rect()
        scale = target.width() / self.image.width()
        return QtCore.QPointF((position.x() - target.x()) / scale,
                             (position.y() - target.y()) / scale)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#17232d"))
        if self.image.isNull() or self.draft is None:
            painter.setPen(QtGui.QColor("#e5ebef"))
            painter.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                             "Discover camera to align channel and edit ROI")
            return
        target = self.image_rect()
        painter.drawImage(target, self.image)
        painter.translate(target.topLeft())
        scale = target.width() / self.image.width()
        painter.scale(scale, scale)
        w, h = self.image.width(), self.image.height()
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffd369"), 2 / scale,
                                 QtCore.Qt.PenStyle.DashLine))
        if self.direction in {"R", "L"}:
            painter.drawLine(QtCore.QPointF(0, h / 2), QtCore.QPointF(w, h / 2))
            start, end = (w * .65, w * .35) if self.direction == "R" else (w * .35, w * .65)
            a, b = QtCore.QPointF(start, h / 2), QtCore.QPointF(end, h / 2)
        else:
            painter.drawLine(QtCore.QPointF(w / 2, 0), QtCore.QPointF(w / 2, h))
            start, end = (h * .65, h * .35) if self.direction == "B" else (h * .35, h * .65)
            a, b = QtCore.QPointF(w / 2, start), QtCore.QPointF(w / 2, end)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffd369"), 3 / scale))
        painter.drawLine(a, b)
        delta = b - a
        length = max(1.0, (delta.x() ** 2 + delta.y() ** 2) ** .5)
        unit = delta / length
        normal = QtCore.QPointF(-unit.y(), unit.x())
        center = QtCore.QPointF(w / 2, h / 2)
        # Fixed short perpendicular reference; independent of ROI snapping.
        painter.drawLine(center - normal * (24 / scale), center + normal * (24 / scale))
        painter.drawLine(b, b - unit * (15 / scale) + normal * (7 / scale))
        painter.drawLine(b, b - unit * (15 / scale) - normal * (7 / scale))
        region = self.draft.profile.regions[0]
        rect = QtCore.QRectF(*region.rect)
        painter.setBrush(QtGui.QColor(40, 200, 205, 35))
        painter.setPen(QtGui.QPen(QtGui.QColor("#00e0cf"), 2 / scale))
        painter.drawRect(rect)
        for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight(),
                      QtCore.QPointF(rect.center().x(), rect.top()),
                      QtCore.QPointF(rect.center().x(), rect.bottom()),
                      QtCore.QPointF(rect.left(), rect.center().y()),
                      QtCore.QPointF(rect.right(), rect.center().y())):
            painter.fillRect(QtCore.QRectF(point.x() - 4 / scale, point.y() - 4 / scale,
                                          8 / scale, 8 / scale), QtGui.QColor("#00e0cf"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#fa60d2"), 1 / scale))
        if "x" in self.snap_axes:
            painter.drawLine(QtCore.QPointF(w / 2, 0), QtCore.QPointF(w / 2, h))
        if "y" in self.snap_axes:
            painter.drawLine(QtCore.QPointF(0, h / 2), QtCore.QPointF(w, h / 2))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self.read_only:
            return
        if event.button() != QtCore.Qt.MouseButton.LeftButton or self.draft is None or self.image.isNull():
            return
        point = self._point(event.position())
        rect = QtCore.QRectF(*self.draft.profile.regions[0].rect)
        tolerance = 9 * self.image.width() / self.image_rect().width()
        if not rect.adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(point):
            return
        self._handle = self._resize_handle(point, rect, tolerance)
        self._press = point
        self._original = self.draft.profile.regions[0].rect
        if self._handle == "move":
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
        self.grabMouse()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self.read_only:
            return
        if self.draft is None or self.image.isNull():
            return
        if self._press is None:
            point = self._point(event.position())
            rect = QtCore.QRectF(*self.draft.profile.regions[0].rect)
            handle = self._resize_handle(point, rect, 9 * self.image.width() / self.image_rect().width())
            cursor = {"lt": QtCore.Qt.CursorShape.SizeFDiagCursor, "rb": QtCore.Qt.CursorShape.SizeFDiagCursor,
                      "rt": QtCore.Qt.CursorShape.SizeBDiagCursor, "lb": QtCore.Qt.CursorShape.SizeBDiagCursor,
                      "l": QtCore.Qt.CursorShape.SizeHorCursor, "r": QtCore.Qt.CursorShape.SizeHorCursor,
                      "t": QtCore.Qt.CursorShape.SizeVerCursor, "b": QtCore.Qt.CursorShape.SizeVerCursor}.get(handle)
            self.setCursor(cursor if cursor is not None else
                           QtCore.Qt.CursorShape.OpenHandCursor if rect.contains(point) else QtCore.Qt.CursorShape.ArrowCursor)
            return
        delta = self._point(event.position()) - self._press
        x, y, width, height = self._original
        w, h = self.image.width(), self.image.height()
        right, bottom = x + width, y + height
        self.snap_axes.clear()
        tolerance = 8 * w / self.image_rect().width()  # interface distance, not a scientific threshold
        if self._handle == "move":
            x = max(0, min(w - width, round(x + delta.x())))
            y = max(0, min(h - height, round(y + delta.y())))
            snap = self.snap_to_center and not bool(event.modifiers() & QtCore.Qt.KeyboardModifier.AltModifier)
            if snap and abs(x + width / 2 - w / 2) < tolerance:
                x = round((w - width) / 2)
                self.snap_axes.add("x")
            if snap and abs(y + height / 2 - h / 2) < tolerance:
                y = round((h - height) / 2)
                self.snap_axes.add("y")
        else:
            if "l" in self._handle:
                x = max(0, min(right - 1, round(x + delta.x())))
            if "r" in self._handle:
                right = max(x + 1, min(w, round(right + delta.x())))
            if "t" in self._handle:
                y = max(0, min(bottom - 1, round(y + delta.y())))
            if "b" in self._handle:
                bottom = max(y + 1, min(h, round(bottom + delta.y())))
            width, height = right - x, bottom - y
        self.draft.set_rect("main", x=x, y=y, width=width, height=height)
        self.edited.emit()
        self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._press is not None:
            self.mouseMoveEvent(event)
            self._press = None
            self.releaseMouse()
            self.unsetCursor()
            self.snap_axes.clear()
            self.update()


class ChannelAlignmentPanel(QtWidgets.QWidget):
    changed = QtCore.Signal()
    sceneRequested = QtCore.Signal(str, int)

    def __init__(self, direction: QtWidgets.QComboBox) -> None:
        super().__init__()
        self.setObjectName("channelAlignmentPanel")
        self.direction = direction
        self.confirmed: dict[str, Any] | None = None
        self.source_id = ""
        self.scene_pending = False
        self.template_store: RoiTemplateStore | None = None
        self._active_template = DEFAULT_TEMPLATE
        self._templates = (DEFAULT_TEMPLATE,)
        self._editor_dialog: QtWidgets.QDialog | None = None
        self.canvas = AlignmentCanvas()
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Channel alignment · Generation from"))
        row.addWidget(direction)
        self.expand_editor = QtWidgets.QPushButton("Open large ROI editor")
        self.expand_editor.setObjectName("openLargeRoiEditor")
        self.expand_editor.clicked.connect(self._open_large_editor)
        row.addWidget(self.expand_editor)
        layout.addLayout(row)
        note = QtWidgets.QLabel("Align the channel with the yellow reference. Drag inside the ROI or along its border to move the whole box; "
                                "drag a square handle to resize. A full-frame dimension must be reduced before it can move along that axis.")
        note.setWordWrap(True)
        layout.addWidget(note)
        templates_row = QtWidgets.QHBoxLayout()
        self.template_choice = QtWidgets.QComboBox()
        self.template_choice.setObjectName("roiTemplateChoice")
        self.template_choice.setMinimumContentsLength(20)
        self.template_choice.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.template_choice.currentIndexChanged.connect(self._select_template)
        self.template_name = QtWidgets.QLineEdit()
        self.template_name.setObjectName("roiTemplateName")
        self.template_name.setPlaceholderText("Name to save or update this ROI template")
        self.save_template = QtWidgets.QPushButton("Save template")
        self.save_template.setObjectName("saveRoiTemplate")
        self.save_template.clicked.connect(self._save_template)
        templates_row.addWidget(self.template_choice, 1)
        templates_row.addWidget(self.template_name, 1)
        templates_row.addWidget(self.save_template)
        layout.addLayout(templates_row)
        layout.addWidget(self.canvas)
        self.simulation = QtWidgets.QWidget()
        sim = QtWidgets.QHBoxLayout(self.simulation)
        self.video_path = QtWidgets.QLineEdit()
        self.video_path.setObjectName("simulatedCameraVideoPath")
        self.video_path.setPlaceholderText("Reference video path · empty = simulated channel")
        self.rotation = QtWidgets.QSpinBox()
        self.rotation.setObjectName("simulatedCameraRotation")
        self.rotation.setRange(0, 359)
        self.rotation.setSuffix("° clockwise")
        self.video_path.textEdited.connect(self._scene_edited)
        self.rotation.valueChanged.connect(self._scene_edited)
        self.apply_scene = QtWidgets.QPushButton("Apply simulated camera")
        self.apply_scene.setObjectName("applySimulatedCameraScene")
        self.apply_scene.clicked.connect(self._apply_scene)
        sim.addWidget(self.video_path, 1)
        sim.addWidget(self.rotation)
        sim.addWidget(self.apply_scene)
        layout.addWidget(self.simulation)
        self.simulation.setVisible(False)
        controls = QtWidgets.QHBoxLayout()
        self.snap_center = QtWidgets.QCheckBox("Snap to centerlines")
        self.snap_center.setObjectName("roiCenterSnap")
        self.snap_center.setChecked(False)
        self.snap_center.setToolTip("Optional alignment aid. Hold Alt while dragging to temporarily ignore snapping.")
        self.snap_center.toggled.connect(self._set_center_snap)
        controls.addWidget(self.snap_center)
        self.reset_button = QtWidgets.QPushButton("Reset directional ROI")
        self.confirm_button = QtWidgets.QPushButton("Confirm alignment and ROI")
        self.confirm_button.setObjectName("confirmChannelAlignment")
        self.edit_button = QtWidgets.QPushButton("Return to editing")
        self.reset_button.clicked.connect(self._reset_default)
        self.edit_button.clicked.connect(self.invalidate)
        self.confirm_button.clicked.connect(self.confirm)
        for button in (self.reset_button, self.edit_button, self.confirm_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        self.status = QtWidgets.QLabel("Awaiting camera preview")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.canvas.edited.connect(self._geometry_edited)
        direction.currentIndexChanged.connect(self.reset_roi)

    def set_template_store(self, store: RoiTemplateStore) -> None:
        self.template_store = store
        self.save_template.setToolTip(f"ROI templates: {store.root}\nCalibration and run confirmation are not saved in a template.")
        self._refresh_templates(DEFAULT_TEMPLATE.template_id)

    def _refresh_templates(self, selected_id: str) -> None:
        if self.template_store is None:
            return
        self._templates = self.template_store.templates()
        blocker = QtCore.QSignalBlocker(self.template_choice)
        self.template_choice.clear()
        for template in self._templates:
            self.template_choice.addItem(template.name, template.template_id)
        self.template_choice.setCurrentIndex(max(0, self.template_choice.findData(selected_id)))
        del blocker
        if self.template_store.errors:
            self.status.setText("Could not load template: " + "; ".join(self.template_store.errors))

    def _select_template(self, index: int) -> None:
        if 0 <= index < len(self._templates):
            self._active_template = self._templates[index]
            self.template_name.setText("" if self._active_template.bounds_r is None else self._active_template.name)
            self.reset_roi()

    def _reset_default(self) -> None:
        self._active_template = DEFAULT_TEMPLATE
        self.template_name.clear()
        self._refresh_templates(DEFAULT_TEMPLATE.template_id)
        self.reset_roi()

    def _geometry_edited(self) -> None:
        if self.canvas.draft is not None:
            self._active_template = RoiTemplate.from_rect(
                self.template_name.text().strip() or "Unsaved ROI",
                self.canvas.draft.profile.regions[0].rect,
                self.canvas.image.width(), self.canvas.image.height(), self.canvas.direction,
            )
        self.invalidate()

    def _save_template(self) -> None:
        if self.template_store is None or self.canvas.draft is None or self.scene_pending:
            self.status.setText("Apply a camera preview and edit the ROI before saving a template")
            return
        name = self.template_name.text().strip()
        existing = next((item for item in self._templates if item.name.casefold() == name.casefold()), None)
        if existing is not None and existing.bounds_r is None:
            self.status.setText("Choose a new name; the current Hough default is retained")
            return
        if existing is not None and QtWidgets.QMessageBox.question(
            self, "Update ROI template", f"Replace the saved ROI template '{existing.name}'?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        ) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            template = RoiTemplate.from_rect(name, self.canvas.draft.profile.regions[0].rect,
                self.canvas.image.width(), self.canvas.image.height(), self.canvas.direction)
            saved = self.template_store.save(template, overwrite_id=existing.template_id if existing else None)
        except (OSError, ValueError) as exc:
            self.status.setText(f"Template not saved: {exc}")
            return
        self._active_template = saved
        self._refresh_templates(saved.template_id)
        self.invalidate()
        self.status.setText(f"Saved '{saved.name}' · ROI follows direction and image size · confirm this run's alignment")

    def _open_large_editor(self) -> None:
        if self._editor_dialog is not None:
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setObjectName("largeRoiEditor")
        dialog.setWindowTitle("ROI editor · " + self.direction.currentText())
        dialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        layout = QtWidgets.QVBoxLayout(dialog)
        note = QtWidgets.QLabel("Drag inside the ROI or along its border to move the whole box; square handles resize it. "
                               "Changes remain a draft until confirmed in Prepare. Hold Alt to ignore optional snapping.")
        note.setWordWrap(True)
        layout.addWidget(note)
        snap = QtWidgets.QCheckBox("Snap to centerlines")
        if self.canvas.read_only:
            note.setText('Live preview only. End Live before editing the confirmed ROI or alignment.')
            snap.setEnabled(False)
        snap.setObjectName("largeRoiCenterSnap")
        snap.setChecked(self.canvas.snap_to_center)
        snap.toggled.connect(self.snap_center.setChecked)
        layout.addWidget(snap)
        layout.addWidget(self.canvas, 1)
        back = QtWidgets.QPushButton("Back to preview")
        back.setObjectName("closeLargeRoiEditor")
        back.clicked.connect(dialog.accept)
        layout.addWidget(back)
        dialog.resize(min(1240, self.window().width() - 80), min(830, self.window().height() - 50))
        self._editor_dialog = dialog
        dialog.finished.connect(self._close_large_editor)
        dialog.open()

    def _set_center_snap(self, enabled: bool) -> None:
        self.canvas.snap_to_center = bool(enabled)
        self.canvas.snap_axes.clear()
        self.canvas.update()

    def _close_large_editor(self, _result: int) -> None:
        dialog = self._editor_dialog
        layout = self.layout()
        assert isinstance(layout, QtWidgets.QVBoxLayout)
        layout.insertWidget(3, self.canvas)
        self._editor_dialog = None
        if dialog is not None:
            dialog.deleteLater()

    def _apply_scene(self) -> None:
        self._scene_edited()
        self.sceneRequested.emit(self.video_path.text().strip(), self.rotation.value())

    def _scene_edited(self, *_args: object) -> None:
        self.scene_pending = True
        self.invalidate()
        self.status.setText("Apply the simulated camera settings, then confirm the preview")

    def scene_applied(self) -> None:
        self.scene_pending = False
        self.invalidate()

    def set_frame(self, image: QtGui.QImage, source_id: str, *, simulated: bool) -> None:
        changed = self.canvas.image.size() != image.size() or self.source_id != source_id
        self.canvas.image = image.copy()
        self.source_id = source_id
        self.simulation.setVisible(simulated)
        if changed:
            self.reset_roi()
        self.canvas.update()

    def release_preview(self) -> None:
        self.source_id = ""
        self.confirmed = None
        self.canvas.image = QtGui.QImage()
        self.canvas.draft = None
        self.canvas.update()
        self.status.setText("Discover the camera to align and confirm a new ROI")

    def invalidate(self) -> None:
        self.confirmed = None
        self.status.setText("DRAFT · alignment and ROI require your confirmation")
        self.changed.emit()

    def reset_roi(self) -> None:
        self.invalidate()
        image = self.canvas.image
        if image.isNull():
            return
        from config import get_live_vision_recipe_id
        from vision_module.recipes import get_default_recipe_loader
        values = get_default_recipe_loader().resolve(get_live_vision_recipe_id()).parameter_values
        direction = require_generation_direction(self.direction.currentData())
        self.canvas.direction = direction
        if self._active_template.bounds_r is None:
            roi = build_directional_analysis_roi(
                (image.height(), image.width()), direction, enabled=True,
                junction_exclusion_ratio=float(values.get("analysis_roi_junction_exclusion_ratio", .2)),
                exit_margin_ratio=float(values.get("analysis_roi_exit_margin_ratio", .05)),
            )
            # Preserve the existing inclusive default, then convert to half-open.
            rect = (roi.x_min, roi.y_min, roi.x_max - roi.x_min + 1, roi.y_max - roi.y_min + 1)
        else:
            rect = self._active_template.rect_for(image.width(), image.height(), direction)
        region = RoiRegion("main", "main_detection", *rect)
        self.canvas.draft = RoiGeometryDraftSession(MultiRoiGeometryProfile(
            "prepare_alignment", 1, FrameBinding(self.source_id, image.width(), image.height()),
            direction, (region,),
        ))
        self.canvas.update()

    def confirm(self) -> None:
        if self.scene_pending:
            self.status.setText("Apply the simulated camera settings before confirming")
            return
        if self.canvas.draft is None:
            self.status.setText("Discover a camera and wait for a preview first")
            return
        profile = self.canvas.draft.commit_profile()
        self.confirmed = {
            "rect": list(profile.regions[0].rect),
            "frame_shape": [profile.frame_binding.height, profile.frame_binding.width],
            "generation_direction": profile.generation_direction,
            "source_id": self.source_id,
        }
        self.status.setText(f"CONFIRMED · {profile.generation_direction} · ROI {profile.regions[0].rect}")
        self.changed.emit()

    def require_confirmed(self) -> dict[str, Any]:
        if self.confirmed is None or self.scene_pending:
            raise ValueError("Preview, align the camera and confirm the ROI before continuing")
        return dict(self.confirmed)
