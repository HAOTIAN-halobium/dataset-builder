"""Offline host for the shared calibration drawer and derived conversion."""
from pathlib import Path
from PySide6 import QtCore, QtWidgets
from ui_module.calibration_drawer_qt import CalibrationDrawer


class _CalibrationRead(QtCore.QThread):
    loaded = QtCore.Signal(object, object)
    failed = QtCore.Signal(str)

    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path

    def run(self):
        import cv2
        from ui_module.frame_image import frame_to_qimage
        cap = cv2.VideoCapture(str(self.path))
        try:
            frames = []
            for _ in range(30):
                if self.isInterruptionRequested():
                    return
                ok, frame = cap.read()
                if not ok:
                    break
                frames.append(frame)
            if not frames:
                raise ValueError('No readable frames in this media')
            self.loaded.emit(frame_to_qimage(frames[0]), frames)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            cap.release()


class _CalibrationAction(QtCore.QThread):
    completed = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.completed.emit(self.action(self.isInterruptionRequested))
        except Exception as exc:
            self.failed.emit(str(exc))


class OfflineCalibrationPanel(QtWidgets.QWidget):
    def __init__(self, panel, parent=None):
        super().__init__(parent)
        self.panel = panel
        panel.calibration_task = self
        self.path = None
        self.frames = []
        self.worker = None
        layout = QtWidgets.QVBoxLayout(self)
        self.open_media = QtWidgets.QPushButton('Preview selected queue item')
        self.open_media.clicked.connect(self.load_selected)
        layout.addWidget(self.open_media)
        self.drawer = CalibrationDrawer()
        self._width_overrides = {}
        self._width_source = None
        self.drawer.width.valueChanged.connect(self._remember_width)
        layout.addWidget(self.drawer, 1)
        self.batch = QtWidgets.QCheckBox('Apply to checked compatible items')
        self.batch.setToolTip('Confirm matching optical settings and channel geometry for all selected files.')
        layout.addWidget(self.batch)
        self.conversion = QtWidgets.QPushButton('Convert saved pixel measurements…')
        self.conversion.clicked.connect(self.convert_saved)
        layout.addWidget(self.conversion)
        self.stop_action = QtWidgets.QPushButton('Cancel calibration / stop conversion')
        self.stop_action.clicked.connect(self.cancel_action)
        self.stop_action.setEnabled(False)
        layout.addWidget(self.stop_action)
        self.drawer.layout().removeWidget(self.drawer.more_button)
        layout.addWidget(self.drawer.more_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.drawer.expandedChanged.connect(self.show_options)
        self.show_options(False)
        self.drawer.automaticRequested.connect(self.automatic)
        self.drawer.selectionConfirmed.connect(self.apply)

    def show_options(self, expanded):
        self.batch.setVisible(expanded)
        self.conversion.setVisible(expanded)
        self.stop_action.setVisible(expanded or bool(getattr(self.panel, 'calibration_busy', False)))
        self.updateGeometry()

    def _remember_width(self, value):
        if self._width_source is not None and self.drawer.method.currentIndex() != 2:
            self._width_overrides[self._width_source] = float(value)

    def cancel_action(self):
        if self.worker is not None and self.worker.isRunning():
            self.worker.requestInterruption()
            self.drawer.status.setText('Stopping after the current file operation…')

    def set_busy(self, busy):
        self.panel.calibration_busy = busy
        self.panel.configuration_scroll.setEnabled(not busy and self.panel._run_thread is None)
        self.drawer.setEnabled(not busy)
        self.open_media.setEnabled(not busy)
        self.conversion.setEnabled(not busy)
        self.batch.setEnabled(not busy)
        self.stop_action.setEnabled(busy)
        self.stop_action.setVisible(busy or self.drawer.expanded)

    def release_worker(self):
        # Keep ownership through finished delivery; closing the host waits here.
        if isinstance(self.worker, _CalibrationRead) and self.worker.isInterruptionRequested():
            self.drawer.status.setText('Frame loading cancelled; the active calibration is unchanged.')
        self.set_busy(False)

    def start_action(self, action, completed):
        if self.panel._queue_is_running():
            self.drawer.status.setText('Wait for the current operation to finish.')
            return
        if self.worker is not None and self.worker.isRunning():
            return
        if self.worker is not None:
            self.worker.deleteLater()
        self.set_busy(True)
        self.worker = _CalibrationAction(action, self)
        self.worker.completed.connect(completed)
        self.worker.failed.connect(self.drawer.status.setText)
        self.worker.finished.connect(self.release_worker)
        self.worker.start()

    def load_selected(self):
        if self.panel._queue_is_running():
            self.drawer.status.setText('Wait for the current batch to finish before calibration.')
            return
        receipt = self.panel.controller.view_state().receipt
        cell = self.panel.table.item(self.panel.table.currentRow(), 0)
        key = cell.data(QtCore.Qt.ItemDataRole.UserRole) if cell else None
        row = next((row for row in receipt.item_details if row['item_key'] == key), None) if receipt else None
        if row is None:
            self.drawer.status.setText('Check inputs, then select a queue item to preview.')
            return
        self.load_media(row['source_path'])

    def load_media(self, path):
        if self.panel._queue_is_running():
            self.drawer.status.setText('Wait for the current operation to finish.')
            return
        if self.worker is not None and self.worker.isRunning():
            return
        if self.worker is not None:
            self.worker.deleteLater()
        self.path = Path(path).resolve()
        self._width_source = None
        self.panel.previewInvalidated.emit()
        from PySide6 import QtGui
        self.drawer.set_frame(QtGui.QImage(), {})
        self._requested_binding = dict(self.panel.confirmed_analysis_roi or {}) if self.panel.use_prepare_roi.isChecked() else {}
        self._requested_binding.setdefault('generation_direction', self.panel.generation_direction.currentText())
        self.frames = []
        self.set_busy(True)
        self.worker = _CalibrationRead(self.path, self)
        self.worker.loaded.connect(self.loaded)
        self.worker.failed.connect(self.drawer.status.setText)
        self.worker.finished.connect(self.release_worker)
        self.worker.start()

    def loaded(self, image, frames):
        self.frames = frames
        binding = dict(self._requested_binding)
        binding.setdefault('frame_shape', [image.height(), image.width()])
        binding.setdefault('rect', [0, 0, image.width(), image.height()])
        binding.setdefault('generation_direction', self.panel.generation_direction.currentText())
        binding['source_id'] = str(self.path)
        if binding['frame_shape'] != [image.height(), image.width()]:
            self.frames = []
            self.drawer.status.setText('The selected ROI has different frame dimensions; review Setup.')
            return
        # Setup supplies the unedited default; an explicit edit belongs to this
        # source only. Historical snapshots retain their own physical scale.
        self._width_source = str(self.path)
        width = self._width_overrides.get(self._width_source, self.panel.channel_width.value())
        with QtCore.QSignalBlocker(self.drawer.width):
            self.drawer.width.setValue(float(width))
        self.drawer.set_frame(image, binding)
        self.drawer.status.setText(self.path.name + ' · select a calibration method')

    def automatic(self, options):
        if not self.frames:
            self.drawer.status.setText('Preview a selected queue item first.')
            return
        frames = [frame.copy() for frame in self.frames]
        binding = dict(self.drawer.binding)
        def prepare(stopped):
            from vision_module.calibration.channel_calibrator import ChannelCalibrator
            from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
            from vision_module.geometry.cardinal_frame import CardinalFrame
            from runtime_module.calibration_selection import rotate_calibration_state
            orientation = CardinalFrame(binding['generation_direction'], *binding['frame_shape'])
            candidate = ChannelCalibrator(options['real_width_um'], 'R', options['measurement_mode'])
            candidate.auto_calibrate([orientation.to_r(frame) for frame in frames])
            if stopped() or not candidate.geometry_ready:
                return None
            return CalibrationSnapshot.from_state(rotate_calibration_state(candidate.export_state(), orientation, to_source=True), evidence={
                'method': 'automatic', 'frame_binding': binding, 'calibration_frame_count': len(frames)})
        self.start_action(prepare, self.automatic_finished)

    def automatic_finished(self, snapshot):
        if snapshot is None:
            self.drawer.status.setText('Calibration cancelled.' if self.worker.isInterruptionRequested() else
                'Automatic calibration failed. Select manual three-point or historical calibration.')
            return
        self.drawer.candidate = snapshot
        self.drawer.confirm_button.setEnabled(True)
        self.drawer.status.setText('Candidate ready. Review and confirm calibration before analysis.')

    def apply(self, payload):
        if self.panel._queue_is_running():
            self.drawer.status.setText('Calibration is frozen while analysis is running.')
            return
        try:
            receipt = self.panel.controller.view_state().receipt
            keys = []
            eligible = {item['item_key'] for item in receipt.item_details
                        if item['state'] in {'pending', 'needs_calibration'}}
            for row in range(self.panel.table.rowCount()):
                cell = self.panel.table.item(row, 0)
                if (self.batch.isChecked() and cell.checkState() == QtCore.Qt.CheckState.Checked
                        and cell.data(QtCore.Qt.ItemDataRole.UserRole) in eligible):
                    keys.append(cell.data(QtCore.Qt.ItemDataRole.UserRole))
            if not self.batch.isChecked():
                keys = [item['item_key'] for item in receipt.item_details if Path(item['source_path']).resolve() == self.path]
            if not keys:
                raise ValueError('Select at least one queue item')
            state = self.panel.controller.apply_calibration(tuple(keys), payload)
            self.panel._render(state, 'Calibration applied; confirm selection before analysis')
            self.drawer.status.setText(f'Calibration assigned to {len(keys)} item(s). Each source geometry is checked before analysis.')
        except Exception as exc:
            self.drawer.status.setText(str(exc))

    def convert_saved(self):
        if self.panel._queue_is_running():
            self.drawer.status.setText('Wait for analysis to finish before conversion.')
            return
        snapshot = self.drawer.candidate or self.drawer.history
        if snapshot is None or not snapshot.state['is_calibrated']:
            self.drawer.status.setText('Prepare or load a physical calibration for conversion.')
            return
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Select pixel measurement tables', '', 'Measurements (*.csv)')
        if not files:
            return
        answer = QtWidgets.QMessageBox.question(self, 'Confirm conversion scale',
            f"Apply {snapshot.state['um_per_pixel']:.6g} µm/px to {len(files)} file(s)?\nConfirm matching optical settings and source-frame pixel measurements. Derived results are saved separately.")
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Choose derived output folder')
        if not folder:
            return
        from data_module.calibration_conversion import convert_batch
        from uuid import uuid4
        self.conversion_report = Path(folder) / ('conversion_batch_' + uuid4().hex + '.json')
        jobs = [(path, Path(folder) / (Path(path).stem + '_converted')) for path in files]
        self.start_action(lambda stopped: convert_batch(jobs, snapshot,
            confirmation='operator confirmed matching optics and source-frame pixel coordinates',
            should_stop=stopped, report_path=self.conversion_report), self.conversion_finished)

    def conversion_finished(self, results):
        failed = [row for row in results if row['state'] == 'failed']
        passed = sum(row['state'] == 'passed' for row in results)
        pending = sum(row['state'] == 'not_processed' for row in results)
        self.drawer.status.setText(f"Converted {passed} / {len(results)} files; {len(failed)} failed; {pending} not processed. "
            + '; '.join(Path(row['source']).name + ': ' + row['error'] for row in failed))
        report = getattr(self, 'conversion_report', None)
        if report is not None:
            self.drawer.status.setToolTip('Batch report: ' + str(report))
