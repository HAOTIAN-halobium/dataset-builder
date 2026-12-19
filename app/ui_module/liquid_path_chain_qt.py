"""Compact selection/preview for two independent templates; no pressure logic."""
from pathlib import Path
from application_module.liquid_path_chain import LiquidPathChain

from PySide6 import QtCore, QtWidgets


class LiquidPathChainPanel(QtWidgets.QWidget):
    def __init__(self, page, settings_root: Path):
        super().__init__(page)
        self.page = page
        self.settings_root = settings_root
        self.service: LiquidPathChain | None = None
        self._selection_paths = {}
        self.setObjectName('liquidPathChainPanel')
        self.setProperty('shellFormSurface', True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(3)
        row = QtWidgets.QHBoxLayout()
        self.mode = QtWidgets.QComboBox()
        self.mode.setObjectName('liquidPathMode')
        self.mode.addItem('Manual liquid-path setup', 'manual')
        self.mode.addItem('Automatic liquid path → production', 'automatic')
        self.select = QtWidgets.QPushButton('Select / preview templates…')
        self.select.setObjectName('liquidChainSelect')
        self.start = QtWidgets.QPushButton('START LIQUID PATH + PRODUCTION')
        self.start.setObjectName('liquidChainStart')
        self.stop = QtWidgets.QPushButton('STOP / ZERO')
        self.stop.setObjectName('liquidChainStop')
        self.stop.setProperty('semanticRole', 'danger')
        page.preparation_controls.addWidget(self.mode)
        for widget in (self.select, self.start, self.stop):
            row.addWidget(widget)
        layout.addLayout(row)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        from ui_module.initialization_record_qt import InitializationRecordPanel
        self.initialization = InitializationRecordPanel(self)
        layout.addWidget(self.initialization)
        page.preparation_controls.addWidget(self.initialization.toggle)
        self.initialization.declare.setParent(self.initialization)
        self.initialization.declare.hide()
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.select.clicked.connect(self._select)
        self.start.clicked.connect(lambda: self._act(lambda: self.control().start()))
        self.stop.clicked.connect(lambda: self._act(lambda: self.control().cancel()))
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def control(self) -> LiquidPathChain:
        if self.service is None:
            raise RuntimeError('Confirm Prepare and enter Live first')
        return self.service

    def bind(self, service, initialization_record=None, eligible=lambda: False):
        if self.service is not service:
            self._selection_paths = {}
            if hasattr(self, '_inherited_production_path'):
                del self._inherited_production_path
        self.service = service
        self.initialization.bind(initialization_record, eligible,
            lambda: (service.pressure.current_targets() if service.pressure.current_targets else service.pressure.snapshot().targets) if service else {})
        self.mode.setCurrentIndex(0)
        self.refresh()

    def _act(self, action):
        try:
            action()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Liquid-path setup', str(exc))
        self.refresh()

    def _mode_changed(self):
        if self.mode.currentData() == 'automatic' and not hasattr(self.page, 'operation_dock'):
            self.page.console_toggle.setChecked(False)
        if self.service is not None:
            self._act(self.service.invalidate)
        self.refresh()

    def _select(self):
        self._act(self._selection_dialog)

    def _selection_dialog(self):
        if self.service is None:
            raise RuntimeError('Confirm Prepare and enter Live first')
        service = self.control()
        snapshot_getter = getattr(service, 'production_snapshot', None)
        snapshot = snapshot_getter() if callable(snapshot_getter) else {}
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        inherited = str((snapshot.get('metadata') or {}).get('source_template_path') or getattr(service, 'prepare_template_path', ''))
        previous = getattr(self, '_inherited_production_path', inherited)
        if inherited != previous:
            self._selection_paths['production'] = inherited
            service.invalidate()
        self._inherited_production_path = inherited
        from config.pressure_studio_settings import pressure_studio_settings
        settings = pressure_studio_settings(self.settings_root)
        root = Path(str(settings.value('directories/pressure_template')))
        liquid_root = root / 'liquid_path'
        liquid_root.mkdir(parents=True, exist_ok=True)
        dialog = QtWidgets.QDialog(self)
        dialog.setObjectName('liquidChainDialog')
        dialog.setWindowTitle('Liquid path → production · joint preview')
        dialog.setProperty('shellFormSurface', True)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QtWidgets.QVBoxLayout(dialog)
        fields = []
        for title, name, directory in [('Liquid-path template', 'liquidChainLiquidPath', liquid_root),
                                        ('Production template', 'liquidChainProductionPath', root)]:
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(title))
            field = QtWidgets.QLineEdit()
            field.setObjectName(name)
            key = 'liquid' if name == 'liquidChainLiquidPath' else 'production'
            existing = self._selection_paths.get(key) or service.sources.get(key, '')
            if not existing and key == 'production':
                existing = inherited
            field.setText(str(existing))
            field.textChanged.connect(lambda value, k=key: self._selection_paths.__setitem__(k, value))
            field.setPlaceholderText('Select a JSON template or enter its path')
            field.setMinimumWidth(280)
            browse = QtWidgets.QPushButton('Browse…')
            browse.setObjectName(name + 'Browse')
            def choose(_checked=False, target=field, start=directory):
                path, _ = QtWidgets.QFileDialog.getOpenFileName(dialog, 'Select pressure template', str(start), 'Pressure template (*.json)')
                if path:
                    target.setText(path)
            browse.clicked.connect(choose)
            row.addWidget(field, 1)
            row.addWidget(browse)
            layout.addLayout(row)
            fields.append(field)
        preview = QtWidgets.QPlainTextEdit()
        preview.setObjectName('liquidChainPreview')
        preview.setReadOnly(True)
        preview.setMinimumHeight(180)
        layout.addWidget(preview)
        condition = self.initialization.starting_condition_choice(dialog)
        layout.addWidget(condition)
        agreement = QtWidgets.QCheckBox('I confirm the physical condition and both templates; start will run them in this order.')
        agreement.setObjectName('liquidChainAgreement')
        layout.addWidget(agreement)
        feedback = QtWidgets.QLabel('Review both templates. Calibration and existing production requirements must already be met.')
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        row = QtWidgets.QHBoxLayout()
        load = QtWidgets.QPushButton('Load and preview')
        load.setObjectName('liquidChainLoad')
        confirm = QtWidgets.QPushButton('Confirm run setup')
        confirm.setObjectName('liquidChainConfirm')
        confirm.setEnabled(False)
        cancel = QtWidgets.QPushButton('Close')
        cancel.clicked.connect(dialog.reject)
        for widget in (load, confirm, cancel):
            row.addWidget(widget)
        layout.addLayout(row)
        def changed():
            agreement.setChecked(False)
            confirm.setEnabled(False)
            service.invalidate()
        for field in fields:
            field.textChanged.connect(changed)
        def loaded():
            try:
                preview.setPlainText(service.load(Path(fields[0].text()), Path(fields[1].text())))
                feedback.setText('Review applicability, pressures, durations and production manual boundaries.')
                confirm.setEnabled(agreement.isChecked() and condition.currentData() is not None)
            except Exception as exc:
                feedback.setText(str(exc))
                confirm.setEnabled(False)
        def confirmed():
            try:
                self.initialization.commit_starting_condition(condition.currentData())
                state = self.initialization.control().state
                condition.setItemData(condition.currentIndex(), ('keep', state['initialization_id']))
                condition.setItemText(condition.currentIndex(), 'Keep confirmed liquid path (' + state['kind'] + ')')
                service.confirm()
                dialog.accept()
            except Exception as exc:
                feedback.setText(str(exc))
        load.clicked.connect(loaded)
        condition.currentIndexChanged.connect(lambda: agreement.setChecked(False))
        agreement.toggled.connect(lambda checked: confirm.setEnabled(checked and condition.currentData() is not None and service.state == 'draft'))
        confirm.clicked.connect(confirmed)
        dialog.resize(760, 430)
        dialog.exec()

    def refresh(self):
        automatic = self.mode.currentData() == 'automatic'
        self.page.automatic_liquid_selected = automatic
        self.initialization.automatic = automatic
        self.initialization.refresh()
        service = self.service
        busy = service is not None and (service.busy or service.state == 'production')
        self.mode.setEnabled(service is not None and not busy)
        for widget in (self.select, self.start):
            widget.setVisible(automatic and not busy)
        self.status.setVisible(automatic)
        self.stop.hide()  # One bottom stop dispatches cancellation through this service.
        self.select.setEnabled(service is not None and not busy)
        self.start.setEnabled(service is not None and service.state == 'confirmed')
        self.stop.setEnabled(service is not None and service.busy)
        if service is not None:
            self.status.setText(service.message)
