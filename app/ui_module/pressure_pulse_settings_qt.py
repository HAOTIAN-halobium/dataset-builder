"""Shared explicit per-pump pulse preferences for Live and Cleaning."""
from PySide6 import QtCore, QtWidgets
from runtime_module.manual_pressure_pulse import PulseSettingsStore, PulseSetting, keyboard_channels


class PulseSettingsPanel(QtWidgets.QWidget):
    contentSizeChanged = QtCore.Signal()
    def __init__(self, store: PulseSettingsStore, parent=None, *, form_height_limit=200):
        super().__init__(parent)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Maximum)
        self.store=store;self.identity=None;self.rows={};self.settings={}
        self.form_height_limit = form_height_limit
        layout=QtWidgets.QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(3)
        self.summary=QtWidgets.QLabel('Pulses not configured');self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.toggle=QtWidgets.QToolButton();self.toggle.setText('Pressure settings');self.toggle.setCheckable(True)
        self.toggle.setProperty('drawerDismiss',True)
        self.toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow);layout.addWidget(self.toggle)
        self.body=QtWidgets.QWidget();self.form=QtWidgets.QGridLayout(self.body);self.form.setContentsMargins(0,0,0,0)
        self.form.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        for column in range(3):self.form.setColumnStretch(column,1)
        self.body_scroll = QtWidgets.QScrollArea()
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.body_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body_scroll.setWidget(self.body)
        layout.addWidget(self.body_scroll);self.body_scroll.hide()
        self.toggle.toggled.connect(self._toggle)

    def _toggle(self, checked):
        self.body_scroll.setVisible(checked)
        self.form.invalidate();self.form.activate()
        self.toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if checked else QtCore.Qt.ArrowType.RightArrow)
        self._fit_height()
        self.contentSizeChanged.emit()

    def _fit_height(self):
        self.form.invalidate();self.form.activate()
        self.body_scroll.setFixedHeight(min(self.form_height_limit, self.body.sizeHint().height() + 4))
        summary_height = (0 if self.summary.isHidden() else
                          max(self.summary.fontMetrics().height(), self.summary.heightForWidth(max(100, self.width()))))
        total = summary_height + self.toggle.sizeHint().height() + 6
        if self.toggle.isChecked():
            total += self.body_scroll.height() + 3
        self.setFixedHeight(total)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            QtCore.QTimer.singleShot(0, self._fit_height)

    def _fit_inputs(self):
        for pair in self.rows.values():
            for box in pair:
                box.ensurePolished()
                box.setMinimumHeight(max(box.sizeHint().height(), box.fontMetrics().height() + 14))
        self._fit_height()
        self.contentSizeChanged.emit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            QtCore.QTimer.singleShot(0, self._fit_inputs)

    def bind(self, identity):
        if identity==self.identity:return
        self.identity=dict(identity);self.settings=self.store.load(identity)
        while self.form.count():
            item=self.form.takeAt(0)
            widget=item.widget() if item is not None else None
            if widget is not None:widget.deleteLater()
        self.rows={}
        self.form.addWidget(QtWidgets.QLabel('Channel'),0,0)
        self.form.addWidget(QtWidgets.QLabel('Increment (mbar)'),0,1)
        self.form.addWidget(QtWidgets.QLabel('Duration (s)'),0,2)
        names=[name for name in keyboard_channels(identity['mapping']) if name is not None]
        for row,name in enumerate(names,start=1):
            label=QtWidgets.QLabel(f'{name.upper()} · device {identity["mapping"][name]}')
            increment=QtWidgets.QDoubleSpinBox();duration=QtWidgets.QDoubleSpinBox()
            for box,suffix in ((increment,' mbar'),(duration,' s')):
                box.setRange(0,1000000);box.setSpecialValueText('Not set');box.setSuffix(suffix)
            increment.setObjectName('pulseIncrement_'+name);duration.setObjectName('pulseDuration_'+name)
            setting=self.settings.get(name)
            if setting:increment.setValue(setting.increment_mbar);duration.setValue(setting.duration_sec)
            self.rows[name]=(increment,duration)
            self.form.addWidget(label,row,0);self.form.addWidget(increment,row,1);self.form.addWidget(duration,row,2)
        apply=QtWidgets.QPushButton('Apply first row to all');apply.setObjectName('pulseApplyAll');apply.clicked.connect(self._apply_all)
        save=QtWidgets.QPushButton('SAVE PULSE SETTINGS');save.setObjectName('pulseSave');save.clicked.connect(self._save)
        self.form.addWidget(apply,len(self.rows)+1,0);self.form.addWidget(save,len(self.rows)+1,1,1,2)
        self._summary()
        QtCore.QTimer.singleShot(0, self._fit_inputs)

    def _apply_all(self):
        if not self.rows:return
        first=next(iter(self.rows.values()));values=[box.value() for box in first]
        for pair in self.rows.values():
            for box,value in zip(pair,values):box.setValue(value)

    def _save(self):
        try:
            settings={}
            for name,(increment,duration) in self.rows.items():
                if increment.value()==duration.value()==0:continue
                settings[name]=PulseSetting(increment.value(),duration.value())
            if self.identity is None:raise ValueError('Confirm the pump and mapping first')
            self.store.save(self.identity,settings);self.settings=settings;self._summary()
        except Exception as exc:self.summary.setText(str(exc))

    def reload(self):
        if self.identity is not None:self.settings=self.store.load(self.identity);self._summary()

    def _summary(self):
        self.summary.setText(' · '.join(f'{name.upper()}: +{s.increment_mbar:g} mbar / {s.duration_sec:g} s'
            if (s:=self.settings.get(name)) else f'{name.upper()}: pulse not configured' for name in self.rows))
