"""Offline overlay drawers sharing Live's surfaces, handles and readouts."""
from PySide6 import QtCore, QtGui, QtWidgets
from ui_module.live_operation_dock_qt import DockSurface, DrawerHandle
from ui_module.desktop_readonly_shell import MetricReadout


class OfflineWorkspace(QtWidgets.QWidget):
    def __init__(self, preview, panel, terminal, parent=None):
        super().__init__(parent)
        self.panel = panel
        self.setObjectName('offlineWorkspace')
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        body = QtWidgets.QHBoxLayout()
        self.instrument_rail = QtWidgets.QFrame()
        self.instrument_rail.setObjectName('runInstrumentRail')
        self.instrument_rail.setFixedWidth(164)
        rail = QtWidgets.QVBoxLayout(self.instrument_rail)
        rail.setContentsMargins(10, 12, 10, 12)
        self.metrics = {}
        for key, title in [('state', 'Analysis'), ('frames', 'Video frames'),
                           ('running', 'Processing'), ('pending', 'Pending'),
                           ('passed', 'Completed'), ('failed', 'Failed / stopped'),
                           ('drops', 'Counted drops'), ('diameter', 'Mean diameter'),
                           ('frequency', 'Frequency'), ('scale', 'Scale')]:
            metric = MetricReadout(title)
            self.metrics[key] = metric
            rail.addWidget(metric)
            if key in ('running', 'pending', 'passed', 'failed'):
                metric.hide()
        self.queue_summary = QtWidgets.QLabel()
        self.queue_summary.setObjectName('secondaryText')
        self.queue_summary.setWordWrap(True)
        rail.addWidget(self.queue_summary)
        rail.addStretch(1)
        body.addWidget(self.instrument_rail)
        body.addWidget(preview, 1)
        layout.addLayout(body, 1)
        self.stage = preview.findChild(QtWidgets.QWidget, 'offlineReplaySurface')
        self.stage.installEventFilter(self)
        self.surface = DockSurface(self.stage, translucent=True)
        self.surface.setObjectName('offlineOverlaySurface')
        surface_layout = QtWidgets.QVBoxLayout(self.surface)
        surface_layout.setContentsMargins(8, 8, 8, 8)
        self.heading = QtWidgets.QLabel()
        self.heading.setObjectName('sectionTitle')
        surface_layout.addWidget(self.heading)
        self.drawer = QtWidgets.QStackedWidget()
        self.drawer.setObjectName('offlineDrawer')
        self.drawer.addWidget(panel.configuration_scroll)
        self.drawer.addWidget(panel.queue_widget)
        details = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(details)
        box.setContentsMargins(0, 0, 0, 0)
        terminal.setMaximumHeight(16777215)
        box.addWidget(terminal, 1)
        self.open_output = QtWidgets.QPushButton('Open output folder')
        self.open_output.clicked.connect(self._open_output)
        panel.output.textChanged.connect(lambda text: self.open_output.setEnabled(bool(text.strip())))
        self.open_output.setEnabled(bool(panel.output.text().strip()))
        box.addWidget(self.open_output)
        self.drawer.addWidget(details)
        from ui_module.offline_calibration_qt import OfflineCalibrationPanel
        self.calibration_panel = OfflineCalibrationPanel(panel)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.calibration_panel)
        self.drawer.addWidget(scroll)
        surface_layout.addWidget(self.drawer, 1)
        self.surface.setStyleSheet('''
            QStackedWidget#offlineDrawer, QScrollArea#offlineConfigurationScroll,
            QWidget#offlineConfigurationBody, QWidget#qt_scrollarea_viewport,
            QTableWidget#offlinePointQueue { background: transparent; border: none; }
        ''')
        panel.configuration_scroll.viewport().setAutoFillBackground(False)
        panel.table.viewport().setAutoFillBackground(False)
        self.buttons = []
        for i, title in enumerate(('Setup', 'Queue', 'Details', 'Calibration')):
            handle = DrawerHandle(title, 'left_side' if i == 0 else 'calibration', self.stage)
            handle.setObjectName('offlineDock_' + title.lower())
            handle.clicked.connect(lambda checked, index=i: self.show_drawer(index, checked))
            handle.installEventFilter(self)
            self.buttons.append(handle)
        self.hint = QtWidgets.QLabel('Setup · choose inputs and analysis settings')
        self.hint.setObjectName('secondaryText')
        self.hint.setParent(self)
        self.hint.hide()
        footer = QtWidgets.QHBoxLayout()
        footer.addWidget(panel.workflow_shelf, 1)
        footer.addWidget(panel.stop_button)
        layout.addLayout(footer)
        panel.fixed_command_layer.setParent(details)
        box.insertWidget(0, panel.fixed_command_layer)
        # Keep the authoritative status visible even while Details is closed.
        panel.fixed_command_layer.layout().removeWidget(panel.status)
        layout.insertWidget(layout.count() - 1, panel.status)
        panel.status.show()
        panel.statusChanged.connect(self._status_changed)
        panel.stop_button.setObjectName('offlineStopAnalysis')
        panel.stop_button.setProperty('semanticRole', 'danger')
        self.setProperty('shellFormSurface', True)
        panel.preflight_button.clicked.connect(self._inputs_checked)
        panel.queueChanged.connect(self._queue_changed)
        panel.setParent(self)
        panel.hide()
        self.active = None
        self.surface.hide()
        self.splitter = self
        self._queue_changed(0)
        self._theme_from_host()
        self.calibration_panel.drawer.expandedChanged.connect(lambda _: self._position())

    def eventFilter(self, watched, event):
        if hasattr(self, 'active') and watched is self.stage and event.type() in (QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.Show):
            self._position()
        if watched in getattr(self, 'buttons', ()) and event.type() in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.FocusIn):
            self.stage.setToolTip(watched.accessibleName() + ' · click to open or close')
        return super().eventFilter(watched, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, 'buttons') and event.type() in (QtCore.QEvent.Type.PaletteChange, QtCore.QEvent.Type.StyleChange):
            self._theme_from_host()

    def _theme_from_host(self):
        from ui_module.desktop_theme import ACADEMIC_INSTRUMENT_DARK, ACADEMIC_INSTRUMENT_LIGHT
        theme = getattr(self.window(), '_theme', None)
        if theme is None:
            theme = ACADEMIC_INSTRUMENT_DARK if self.palette().window().color().lightness() < 128 else ACADEMIC_INSTRUMENT_LIGHT
        self.panel.guidance.set_theme(theme is ACADEMIC_INSTRUMENT_DARK)
        self.surface.fill = QtGui.QColor(theme.panel)
        self.surface.edge = QtGui.QColor(theme.border)
        for handle in self.buttons:
            handle.colour = QtGui.QColor(theme.info)
            handle.update()
        self.surface.update()

    def _position(self):
        width, height = self.stage.width(), self.stage.height()
        drawer_width = min(max(390, int(width * .55)), max(1, width - 38))
        compact_calibration = self.active == 3 and not self.calibration_panel.drawer.expanded
        if compact_calibration:
            drawer_width = min(360, max(1, width - 38))
        x_surface = 32 if self.active == 0 else width - drawer_width - 32
        drawer_height = max(1, height - 16)
        if compact_calibration:
            drawer_height = min(drawer_height, max(240, self.calibration_panel.sizeHint().height() + 56))
        self.surface.setGeometry(x_surface, 8, drawer_width, drawer_height)
        for i, handle in enumerate(self.buttons):
            x = (drawer_width + 32 if self.active == 0 else 0) if i == 0 else (width - drawer_width - 62 if self.active == i else width - 30)
            handle.setGeometry(max(0, x), 18 + i * 68, 30, 62)
        self.surface.raise_()
        for handle in self.buttons:
            handle.raise_()

    def show_drawer(self, index, opened=True):
        self.active = index if opened else None
        self.drawer.setCurrentIndex(index)
        self.heading.setText(('Setup', 'Analysis queue', 'Analysis details', 'Calibration')[index])
        self.heading.setVisible(index != 1)
        self.surface.setVisible(opened)
        for i, button in enumerate(self.buttons):
            with QtCore.QSignalBlocker(button):
                button.setChecked(opened and i == index)
        self.hint.setText(('Setup · inputs and analysis settings', 'Queue · select points or inspect results',
                           'Details · analysis log and saved output', 'Calibration · geometry, scale and conversion')[index])
        self._position()

    def _queue_changed(self, total):
        self.buttons[1].setToolTip(f'Queue · {total} points')
        receipt = self.panel.controller.view_state().receipt
        rows = () if receipt is None else receipt.item_details
        counts = {state: sum(row['state'] == state for row in rows)
                  for state in ('running', 'pending', 'passed', 'failed', 'stopped', 'needs_calibration')}
        for key in ('running', 'pending', 'passed'):
            self.metrics[key].set_value(counts[key])
        self.metrics['failed'].set_value(counts['failed'] + counts['stopped'])
        state = ('Stopped' if receipt and receipt.stopped else 'Processing' if counts['running'] else
                 'Awaiting calibration' if counts['needs_calibration'] else 'Needs review' if counts['failed'] else 'Complete' if rows and counts['passed'] and not counts['pending'] else 'Ready')
        self.metrics['state'].set_value(state)
        self.queue_summary.setText(
            f"Queue: {counts['running']} processing · {counts['pending']} pending\n"
            f"{counts['passed']} completed · {counts['failed'] + counts['stopped']} failed / stopped\n"
            f"{counts['needs_calibration']} awaiting calibration")

    def update_measurements(self, values):
        values = values or {}
        for key in ('drops', 'diameter', 'frequency', 'scale'):
            self.metrics[key].set_value('—')
        if not values:
            return
        self.metrics['drops'].set_value(values.get('metrics_total', '—'))
        unit = 'µm' if values.get('metrics_unit') == 'um' else values.get('metrics_unit', 'px')
        if values.get('metrics_mean') is not None:
            self.metrics['diameter'].set_value(f"{float(values['metrics_mean']):.2f} {unit}")
        if values.get('seq_hz') is not None:
            self.metrics['frequency'].set_value(f"{float(values['seq_hz']):.2f} Hz")
        scale = values.get('scale_um_per_px')
        self.metrics['scale'].set_value(f'{float(scale):.4f} µm/px' if scale else 'Pixels')

    def update_progress(self, current, total):
        self.metrics['frames'].set_value(f'{current} / {total}' if current is not None and total else '—')

    def _status_changed(self, message):
        self._queue_changed(self.panel.table.rowCount())
        if str(message).startswith('Blocked:'):
            self.metrics['state'].set_value('Blocked')

    def _inputs_checked(self):
        if self.panel.controller.view_state().receipt is not None:
            self.show_drawer(1, True)

    def _open_output(self):
        path = self.panel.output.text().strip()
        if path:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
