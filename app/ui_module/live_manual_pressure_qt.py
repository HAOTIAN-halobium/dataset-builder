"""Compact Live pressure input; only frontend events reach the guarded service."""
from PySide6 import QtCore, QtGui, QtWidgets
from runtime_module.manual_pressure_pulse import KEY_GROUPS, KEY_ROLES, keyboard_channels
from ui_module.pressure_pulse_settings_qt import PulseSettingsPanel
from application_module.live_manual_pressure import LiveManualPressure
from config import Config
from ui_module.cleaning_keyboard_qt import CleaningKeyboard


class LiveManualPressurePanel(QtCore.QObject):
    def __init__(self, page, store):
        super().__init__(page)
        self.page=page;self.service:LiveManualPressure|None=None;self.enabled=False;self.names=[];self.targets={};self.cards={};self.error_until=0.
        self.chain = None
        self.viewport=page.video_stage.video
        self.viewport.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.viewport.installEventFilter(self)
        page.installEventFilter(self)
        app=QtWidgets.QApplication.instance()
        if app is not None:app.installEventFilter(self)
        self.toggle=QtWidgets.QPushButton('MANUAL PRESSURE  ▲');self.toggle.setObjectName('livePressureToggle')
        page.preparation_controls.insertWidget(0,self.toggle)
        self.quick_zero=QtWidgets.QPushButton('STOP / ZERO');self.quick_zero.setObjectName('livePressureQuickZero');self.quick_zero.setProperty('semanticRole','danger')
        self.quick_zero.clicked.connect(self.request_quick_stop)
        page.footer_controls.insertWidget(0,self.quick_zero)
        self.drawer=QtWidgets.QFrame();self.drawer.setObjectName('runCommandDrawer');self.drawer.setProperty('shellFormSurface',True)
        self.drawer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred,QtWidgets.QSizePolicy.Policy.Maximum)
        page.video_column.layout().insertWidget(page.video_column.layout().indexOf(page.footer),self.drawer)
        # Allocate space in the column; never cover or crop the camera view.
        page.video_stage.setMinimumSize(320,180)
        self.drawer.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground,True)
        layout=QtWidgets.QVBoxLayout(self.drawer);layout.setContentsMargins(8,6,8,6);layout.setSpacing(4)
        header=QtWidgets.QHBoxLayout();header.addWidget(QtWidgets.QLabel('MANUAL PRESSURE'));header.addStretch()
        close=QtWidgets.QToolButton();close.setProperty('drawerDismiss',True);close.setArrowType(QtCore.Qt.ArrowType.DownArrow);close.setFixedSize(26,24)
        close.setObjectName('livePressureClose');close.clicked.connect(self.hide);header.addWidget(close);layout.addLayout(header)
        self.readout=QtWidgets.QLabel('Confirm devices and mapping in Prepare');self.readout.setWordWrap(True);page.footer_controls.insertWidget(0,self.readout,1)
        self.keys=QtWidgets.QLabel();self.keys.setWordWrap(True)
        self.key_diagram=CleaningKeyboard();self.key_diagram.compact=True;self.key_diagram.setMinimumHeight(60);self.key_diagram.setMaximumHeight(68)
        self.key_diagram.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.key_diagram.setToolTip('Key reference only. Enable manual keys, then focus the camera view. Pulse marked unset is unavailable.')
        layout.addWidget(self.key_diagram);layout.addWidget(self.keys)
        self.labels={}
        self.pulse=PulseSettingsPanel(store, form_height_limit=110)
        layout.addWidget(self.pulse)
        self.global_limit_note=QtWidgets.QLabel('Uses the confirmed global pressure limits. Stop pressure explicitly when finished.')
        self.global_limit_note.setWordWrap(True);layout.addWidget(self.global_limit_note)
        row=QtWidgets.QHBoxLayout()
        self.arm=QtWidgets.QPushButton('ENABLE MANUAL KEYS');self.arm.setObjectName('liveManualEnable');self.arm.clicked.connect(lambda:self.act(self._arm))
        self.zero=QtWidgets.QPushButton('STOP / ZERO AND HANDOFF');self.zero.setObjectName('liveManualZero');self.zero.setProperty('semanticRole','danger')
        self.zero.clicked.connect(lambda:self.act(lambda:self.control().operator_stop()))
        self.keep = QtWidgets.QPushButton('KEEP PRESSURE AND HANDOFF')
        self.keep.setObjectName('liveManualKeepPressure')
        self.keep.clicked.connect(lambda:self.act(self._keep_pressure))
        row.addWidget(self.arm);row.addWidget(self.keep);row.addWidget(self.zero);layout.addLayout(row)
        self.status=QtWidgets.QLabel('Manual keys disabled');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.drawer.hide();self.toggle.clicked.connect(self.toggle_drawer)
        # Timed preparation is part of the existing Run Preparation drawer.
        self.timed_toggle=QtWidgets.QToolButton();self.timed_toggle.setObjectName('liveTimedToggle')
        self.timed_toggle.setProperty('drawerDismiss', True)
        self.timed_toggle.setText('TIMED LIQUID-PATH ASSISTANCE (OPTIONAL)');self.timed_toggle.setCheckable(True)
        self.timed_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.timed_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        self.timed_box=QtWidgets.QGroupBox()
        self.timed_layout=QtWidgets.QFormLayout(self.timed_box)
        self.timed_seconds=self.spin('liveTimedSeconds',' s')
        self.timed_start=QtWidgets.QPushButton('CONFIRM AND APPLY TIMED PRESSURE');self.timed_start.setObjectName('liveTimedStart')
        self.timed_start.clicked.connect(lambda:self.act(self._timed))
        page.console.layout().addWidget(self.timed_toggle)
        page.console.layout().addWidget(self.timed_box);self.timed_box.hide()
        self.timed_toggle.hide()
        self.timed_toggle.toggled.connect(self._toggle_timed)
        self.timer=QtCore.QTimer(self);self.timer.setInterval(100);self.timer.timeout.connect(self.render);self.timer.start()

    @staticmethod
    def spin(name,suffix):
        s=QtWidgets.QDoubleSpinBox();s.setObjectName(name);s.setRange(0,1000000);s.setSpecialValueText('Required');s.setSuffix(suffix);return s

    def bind(self, service, identity, labels=None):
        self.enabled=False;self.service=service;self.names=list(service.mapping)
        self.labels=dict(labels or {})
        self.pulse.bind(identity)
        while self.timed_layout.count():
            item=self.timed_layout.takeAt(0)
            widget=item.widget() if item is not None else None
            if widget is not None and widget not in (self.timed_seconds,self.timed_start):widget.deleteLater()
        self.targets={}
        for name in self.names:
            box=self.spin('liveTimedTarget_'+name,' mbar');box.setSpecialValueText('0 mbar');self.targets[name]=box
            self.timed_layout.addRow(self.labels.get(name,name),box)
        self.timed_ceiling=self.spin('liveTimedCeiling',' mbar')
        self.timed_protection=self.spin('liveTimedProtection',' s')
        self.timed_layout.addRow('Allowed pressure limit',self.timed_ceiling)
        self.timed_layout.addRow('Apply for (from command)',self.timed_seconds)
        self.timed_layout.addRow('Independent auto-zero limit',self.timed_protection)
        self.timed_layout.addRow(QtWidgets.QLabel('Ends at zero. Observe the liquid path and confirm separately.'))
        self.timed_layout.addRow(self.timed_start)

    def unbind(self):
        self.enabled=False;self.service=None;self.hide()
        self.timed_toggle.setChecked(False)

    def _toggle_timed(self, visible):
        self.timed_box.setVisible(visible)
        self.timed_toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if visible else QtCore.Qt.ArrowType.RightArrow)

    def control(self) -> LiveManualPressure:
        if self.service is None:raise RuntimeError('Confirm Prepare and enter Live first')
        return self.service

    def act(self, action):
        try:
            if self.service is None:raise RuntimeError('Confirm Prepare and enter Live first')
            action()
        except Exception as exc:
            self.status.setText(str(exc));self.error_until=QtCore.QDateTime.currentMSecsSinceEpoch()+5000
        self.render(preserve_status=True)

    def _initialization_panel(self):
        dock = getattr(self.page, 'operation_dock', None)
        if dock is None:
            raise RuntimeError('Initialization start confirmation is unavailable')
        return dock.chain.initialization

    def _arm(self):
        if not self.page.isVisible() or not self.drawer.isVisible():raise RuntimeError('Open the Live pressure drawer first')
        self.pulse.reload()
        service=self.control()
        if not service.eligible():raise RuntimeError('Finish the active production operation first')
        initialization = self._initialization_panel()
        self.enabled = False
        if not initialization.confirm_manual_start():
            return
        if service.state!='manual':service.arm()
        self.enabled=True;self.viewport.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)

    def _timed(self):
        self.enabled=False
        if self._initialization_panel().confirm_manual_start(timed=True):
            self.control().timed({k:v.value() for k,v in self.targets.items()},self.timed_seconds.value(),self.timed_ceiling.value(),self.timed_protection.value())

    def _keep_pressure(self):
        self.enabled = False
        answer = QtWidgets.QMessageBox.question(self.page, 'Keep pressure for sequence preparation',
            'Keep the sequence channels at their current baseline targets? Active pulses return to their previous targets; unused channels are zeroed and checked. This does not start the sequence or confirm the liquid path.',
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Cancel)
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.control().keep_pressure_handoff()

    def toggle_drawer(self):
        dock = getattr(self.page, 'operation_dock', None)
        if dock is not None:
            dock.toggle('pressure')
            return
        if self.drawer.isVisible():self.hide();return
        self.enabled=False
        self.page.console_toggle.setChecked(False);self.page.point_toggle.setChecked(False)
        self.pulse.reload();self.drawer.show()

    def hide(self):
        self.enabled=False
        dock = getattr(self.page, 'operation_dock', None)
        if dock is not None:
            if dock.active == 'pressure':
                dock.open_bottom(None)
            return
        self.drawer.hide()

    def request_quick_stop(self):
        dock = getattr(self.page, 'operation_dock', None)
        if dock is not None:
            dock.request_stop()
        else:
            self.act(self._quick_stop)

    def eventFilter(self, watched, event):
        if event.type()==QtCore.QEvent.Type.Show and isinstance(watched,QtWidgets.QWidget) and watched.isModal():self.enabled=False
        if watched is self.viewport and event.type()==QtCore.QEvent.Type.FocusOut:self.enabled=False
        if watched is self.page and event.type()==QtCore.QEvent.Type.Hide:self.enabled=False
        if watched is self.viewport and event.type()==QtCore.QEvent.Type.KeyPress:
            if not isinstance(event,QtGui.QKeyEvent):return False
            if event.isAutoRepeat() or event.modifiers() & (QtCore.Qt.KeyboardModifier.ControlModifier|QtCore.Qt.KeyboardModifier.AltModifier|QtCore.Qt.KeyboardModifier.MetaModifier):return False
            if not (self.enabled and self.page.isVisible() and self.drawer.isVisible() and self.viewport.hasFocus()
                    and QtWidgets.QApplication.activeModalWidget() is None):return False
            key=QtGui.QKeySequence(event.key()).toString().upper()
            if key=='X':self.enabled=False;self.act(lambda:self.control().operator_stop());return True
            for name,keys in zip(keyboard_channels(self.names),KEY_GROUPS):
                if key in keys:
                    if name is None or name not in self.names:return True
                    if key==keys[2]:
                        setting=self.pulse.settings.get(name)
                        if setting is None:
                            self.status.setText('Configure and save this channel pulse first');self.error_until=QtCore.QDateTime.currentMSecsSinceEpoch()+5000
                        else:self.act(lambda:self.control().pulse(name,setting))
                    else:
                        delta=(5 if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier else 10)*(1 if key==keys[0] else -1)
                        self.act(lambda:self.control().adjust(name,delta))
                    return True
        return super().eventFilter(watched,event)

    def _quick_stop(self):
        if self.chain is not None and self.chain.busy:
            self.chain.cancel()
        elif self._preparation_stop_available():
            self.control().operator_stop()
        else:
            # The existing guarded science stop retains its two-step dispatch.
            self.page.console.emergency.click()

    def _preparation_stop_available(self):
        service = self.service
        return bool(service and (service.monitor_zero or service.snapshot().state in
                    {'manual','timed','template_wait','zeroing','handoff','fault'} or service.eligible()))

    def render(self, preserve_status=False):
        dock = getattr(self.page, 'operation_dock', None)
        if dock is not None:
            dock.sync()
        service=self.service
        self.toggle.setEnabled(service is not None);self.timed_box.setEnabled(service is not None);self.timed_toggle.setEnabled(service is not None)
        if service is None:
            self.keep.setEnabled(False)
            self.quick_zero.setEnabled(False)
            self.zero.setEnabled(False)
            return
        view = service.snapshot()
        self.keep.setEnabled(view.state == 'manual' and service.eligible())
        stop_available=service.monitor_zero or view.state in {'manual','timed','template_wait','zeroing','handoff','fault'} or service.eligible()
        self.quick_zero.setEnabled(stop_available or self.page.console.emergency.isEnabled());self.zero.setEnabled(stop_available)
        self.quick_zero.setText('STOP / ZERO' if stop_available else self.page.console.emergency.text())
        self.quick_zero.setToolTip('Stop preparation and verify zero pressure' if stop_available else self.page.console.emergency.toolTip())
        if view.state!='manual':self.enabled=False
        preparing=view.state in {'manual','timed','template_wait','zeroing','handoff','fault'}
        self.arm.setEnabled(service.eligible() and view.state in {'idle','complete','manual'})
        self.timed_start.setEnabled(service.eligible() and view.state in {'idle','complete'})
        if preparing:
            age=max(0.,service.clock()-view.last_poll)
            reached=(set(view.readbacks)==set(service.mapping)==set(view.targets) and
                     all(abs(view.readbacks[name]-view.targets.get(name,0))<=float(Config.PRESSURE_READY_TOLERANCE_MBAR) for name in service.mapping))
            self.readout.setText(' | '.join(f'{name.upper()} · device {service.mapping[name]}: SET '+(f'{view.targets[name]:g}' if name in view.targets else '—')+' / READ '
                +(f'{view.readbacks[name]:.1f}' if name in view.readbacks else '—')+' mbar' for name in self.names)+f' · read {age:.1f}s ago · '+('within tolerance' if reached else 'settling / readback unavailable'))
        else:
            self.readout.setText('Preparation released · current scientific pressures are shown in PRESSURE'
                if view.handoff_complete else 'Preparation ready · choose manual control or confirm the automatic template pair')
        self.key_diagram.available_roles=set(self.names)
        self.key_diagram.pulse_roles=set(self.pulse.settings)
        self.key_diagram.channel_labels=self.labels
        if self.drawer.isVisible():self.key_diagram.update()
        self.keys.setText('   |   '.join(f'{self.labels.get(name,name)}: {keys[0]}+ {keys[1]}− {keys[2]} '+('pulse' if name in self.pulse.settings else 'unset') for name,keys in zip(keyboard_channels(self.names),KEY_GROUPS) if name in self.names)+'\nShift: fine · X: zero · Live step 10 mbar / fine 5 mbar')
        deadlines=[v for v in (view.deadline,view.timed_stop_at) if v is not None]
        remaining=max(0.,min(deadlines)-service.clock()) if deadlines else None
        summary=f'{view.message}'+(f' · step ends in {remaining:.1f} s' if service._template_step else f' · auto-zero in {remaining:.1f} s' if remaining is not None else '')
        self.toggle.setText('MANUAL PRESSURE '+('▼' if self.drawer.isVisible() else '▲')+(f' · ZERO IN {remaining:.1f}s' if remaining is not None else ''))
        self.toggle.setToolTip(summary)
        if not preserve_status and QtCore.QDateTime.currentMSecsSinceEpoch()>=self.error_until:self.status.setText(('KEYS ACTIVE · ' if self.enabled and self.viewport.hasFocus() else 'Keys inactive · ')+summary)
