"""Camera-led cleaning workspace; guarded service owns execution."""
from PySide6 import QtCore, QtGui, QtWidgets
from application_module.cleaning_run import CleaningRun
from application_module.production_cleaning import CleaningBinding
from runtime_module.chip_cleaner_workflow import CleanerHumanChecklist
from ui_module.cleaning_keyboard_qt import CleaningKeyboard
from ui_module.desktop_readonly_shell import ScientificVideoViewport
from ui_module.frame_image import frame_to_qimage as _frame_to_qimage
from config.application_paths import PRESSURE_TEMPLATES_ROOT
from runtime_module.manual_pressure_pulse import KEY_GROUPS, KEY_ROLES, binding_identity, keyboard_channels
from ui_module.pressure_pulse_settings_qt import PulseSettingsPanel


class ProductionCleaningPage(QtWidgets.QWidget):
    KEY_SLOTS = {key:(slot,sign) for slot,keys in enumerate(KEY_GROUPS) for key,sign in zip(keys[:2],(1,-1))}
    PULSE_SLOTS = {keys[2]:slot for slot,keys in enumerate(KEY_GROUPS)}

    def __init__(self, run: CleaningRun, pulse_store=None):
        super().__init__()
        self.setObjectName('workflowPage')
        self.setProperty('shellFormSurface', True)
        self.run = run
        self.session = run.session
        self.confirmed_binding: CleaningBinding | None = None
        self.manual_enabled = False
        self.last_frame_id = -1
        outer = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel('CLEANING');title.setObjectName('productTitle')
        heading.addWidget(title);heading.addStretch()
        self.status = QtWidgets.QLabel('Complete preparation');self.status.setWordWrap(True)
        heading.addWidget(self.status,1);outer.addLayout(heading)
        self.canvas = QtWidgets.QWidget();canvas_layout = QtWidgets.QHBoxLayout(self.canvas)
        canvas_layout.setContentsMargins(0,0,0,0)
        self.viewport = ScientificVideoViewport('CLEANING CAMERA · complete preparation')
        self.viewport.setMinimumSize(0,0)
        self.viewport.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.viewport.installEventFilter(self)
        canvas_layout.addWidget(self.viewport);outer.addWidget(self.canvas,1)
        self.prepare_toggle = self.button('PREPARATION  >','cleaningPreparationToggle',lambda:self._toggle_left(self.prepare_drawer))
        self.template_toggle = self.button('AUTO TEMPLATE  >','cleaningTemplateToggle',lambda:self._toggle_left(self.template_drawer))
        self.prepare_toggle.setParent(self.canvas);self.template_toggle.setParent(self.canvas)
        self.prepare_drawer, prep = self.drawer('CLEANING PREPARATION')
        self.channels = QtWidgets.QLabel('Confirm devices and channel connections in Prepare, then End Live.');self.channels.setWordWrap(True);prep.addWidget(self.channels)
        self.refresh = self.button('CONFIRM THESE CHANNELS','cleaningRefresh',lambda:self._run(self._confirm_mapping));prep.addWidget(self.refresh)
        self.reference = QtWidgets.QLineEdit();self.reference.setObjectName('cleaningProcedure')
        self.reference.setPlaceholderText('Procedure name / ID; fluid name and batch')
        self.reference.setToolTip('A text record of the approved cleaning procedure and fluid used. This is not a file path.')
        self.ceiling = self.spin('cleaningCeiling',' mbar')
        self.ceiling.setToolTip('Highest pressure permitted for this cleaning session. This does not set the current pressure.')
        form = QtWidgets.QFormLayout()
        form.addRow('Cleaning procedure and fluid',self.reference);form.addRow('Maximum allowed pressure',self.ceiling)
        prep.addLayout(form)
        help_text = QtWidgets.QLabel('Procedure and fluid: text record, not a file.\nPressure: permitted upper limit, not a target.\nManual pressure stays applied until you stop or release. Automatic step times stay in the template.')
        help_text.setObjectName('secondaryText');help_text.setWordWrap(True);prep.addWidget(help_text)
        self.checks = [QtWidgets.QCheckBox(t) for t in ('I have checked the allowed pressure limit','An operator will stay to monitor cleaning')]
        for box in self.checks:prep.addWidget(box)
        self.admit = self.button('CHECK FLUID PATH AND CONNECT','cleaningAdmit',lambda:self._run(self._admit));prep.addWidget(self.admit)
        modes = QtWidgets.QHBoxLayout()
        self.auto_mode = self.button('AUTOMATIC','cleaningAuto',self._select_auto)
        self.manual_mode = self.button('MANUAL','cleaningManual',lambda:self._run(self._select_manual))
        modes.addWidget(self.auto_mode);modes.addWidget(self.manual_mode);prep.addLayout(modes)
        self.template_drawer, template = self.drawer('FIXED-TIME CLEANING TEMPLATE')
        path_row = QtWidgets.QHBoxLayout()
        self.template_path = QtWidgets.QLineEdit();self.template_path.setObjectName('cleaningTemplatePath')
        self.template_path.textChanged.connect(self._invalidate_template)
        self.browse = self.button('Browse…','cleaningTemplateBrowse',self._browse)
        self.load = self.button('LOAD / RELOAD','cleaningLoad',lambda:self._run(self._load))
        path_row.addWidget(self.template_path,1);path_row.addWidget(self.browse);template.addLayout(path_row);template.addWidget(self.load)
        self.steps = QtWidgets.QTableWidget(0,4);self.steps.setHorizontalHeaderLabels(['Step','Targets (mbar)','Time (s)','State'])
        self.steps.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.steps.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.steps.horizontalHeader().setStretchLastSection(True);template.addWidget(self.steps,1)
        self.start = self.button('START AUTOMATIC','cleaningStartAuto',lambda:self._run(self.run.start_auto));template.addWidget(self.start)
        self.next_step = self.button('CONFIRM NEXT STEP','cleaningNext',lambda:self._run(self.run.confirm_next));template.addWidget(self.next_step)
        self.keyboard_drawer = QtWidgets.QFrame(self.canvas);self.keyboard_drawer.setObjectName('cleaningKeyboardDrawer');self.keyboard_drawer.setAutoFillBackground(True)
        self.keyboard_drawer.setProperty('surfaceRole','drawer')
        kd = QtWidgets.QVBoxLayout(self.keyboard_drawer);kd.setContentsMargins(8,6,8,6);kd.setSpacing(4)
        self.intervene = self.button('PAUSE AUTOMATIC / MANUAL INTERVENTION','cleaningIntervene',lambda:self._run(self._intervene));kd.addWidget(self.intervene)
        self.pulse_settings = PulseSettingsPanel(pulse_store) if pulse_store is not None else None
        if self.pulse_settings is not None:
            kd.addWidget(self.pulse_settings)
            self.pulse_settings.contentSizeChanged.connect(self._resize_pulse_settings)
        self.keyboard = CleaningKeyboard();self.keyboard.setFixedHeight(242);self.keyboard.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus);kd.addWidget(self.keyboard)
        self.legend = QtWidgets.QLabel('O/L/I · CH1   W/S/E · CH2   R/F/T · CH3   U/J/Y · CH4 (increase / decrease / pulse)\n±20 mbar; Shift ±5 · X: zero · Q: release. Close and enable manual keys on the camera view.')
        self.legend.setWordWrap(True);kd.addWidget(self.legend)
        self.arm = self.button('CLOSE AND ENABLE MANUAL CONTROL','cleaningArmManual',lambda:self._run(self._arm));kd.addWidget(self.arm);self.keyboard_drawer.hide()
        cards = QtWidgets.QHBoxLayout();self.cards=[]
        for i in range(4):
            card=QtWidgets.QLabel(f'CH{i+1} · NOT ENABLED\nSET —   ACTUAL —');card.setWordWrap(True);card.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel);cards.addWidget(card,1);self.cards.append(card)
        outer.addLayout(cards)
        controls=QtWidgets.QHBoxLayout()
        self.stop=self.button('STOP / ZERO ALL','dangerCommand',lambda:self._run(lambda:self.run.stop('Operator cleaning stop')));self.stop.setProperty('semanticRole','danger')
        self.release=self.button('ZERO AND RELEASE / RETRY','cleaningRelease',lambda:self._run(self.safe_close))
        self.recover=self.button('CONFIRM FAULT RECOVERY','cleaningRecover',lambda:self._run(self._recover))
        self.keyboard_toggle=self.button('KEYBOARD / MODE CONTROLS  ▲','cleaningKeyboardToggle',self._toggle_keyboard)
        for button in (self.stop,self.release,self.recover,self.keyboard_toggle):controls.addWidget(button)
        outer.addLayout(controls);self.keyboard_hint=QtWidgets.QLabel();outer.addWidget(self.keyboard_hint)
        self.timer=QtCore.QTimer(self);self.timer.setInterval(50);self.timer.timeout.connect(self._render);self.timer.start();self._controls()

    @staticmethod
    def button(text,name,callback):
        b=QtWidgets.QPushButton(text);b.setObjectName(name);b.clicked.connect(callback);return b

    @staticmethod
    def spin(name,suffix):
        s=QtWidgets.QDoubleSpinBox();s.setObjectName(name);s.setRange(0,1000000);s.setSuffix(suffix);return s

    def drawer(self,title):
        frame=QtWidgets.QFrame(self.canvas);frame.setAutoFillBackground(True);frame.setFrameShape(QtWidgets.QFrame.Shape.Box)
        frame.setProperty('surfaceRole','drawer')
        layout=QtWidgets.QVBoxLayout(frame);row=QtWidgets.QHBoxLayout();row.addWidget(QtWidgets.QLabel(title));row.addStretch()
        close=QtWidgets.QToolButton();close.setProperty('drawerDismiss',True);close.setArrowType(QtCore.Qt.ArrowType.LeftArrow);close.setFixedSize(28,28);close.setToolTip('Close drawer');close.clicked.connect(frame.hide)
        row.addWidget(close);layout.addLayout(row)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body=QtWidgets.QWidget();content=QtWidgets.QVBoxLayout(body);content.setContentsMargins(0,0,0,0);content.setSpacing(6)
        content.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        scroll.setWidget(body);layout.addWidget(scroll);frame.hide();return frame,content

    def resizeEvent(self,event):
        super().resizeEvent(event);self._resize_pulse_settings()

    def _resize_pulse_settings(self):
        self._position_drawers()

    def _position_drawers(self):
        w,h=self.canvas.width(),self.canvas.height()
        tw=min(max(170,self.prepare_toggle.sizeHint().width(),self.template_toggle.sizeHint().width()),max(100,w-16))
        th=max(36,self.prepare_toggle.sizeHint().height(),self.template_toggle.sizeHint().height())
        self.prepare_toggle.setGeometry(8,8,tw,th);self.template_toggle.setGeometry(8,12+th,tw,th)
        top=20+2*th
        for d in (self.prepare_drawer,self.template_drawer):
            scroll=d.findChild(QtWidgets.QScrollArea)
            body=scroll.widget() if scroll is not None else None
            desired=(body.sizeHint().height()+62) if body is not None else 300
            if d is self.template_drawer:desired=min(desired,400)
            d.setGeometry(8,top,min(640,max(100,w-16)),min(max(100,desired),max(100,h-top-8)))
        keyboard_layout = self.keyboard_drawer.layout()
        assert keyboard_layout is not None
        keyboard_layout.invalidate()
        keyboard_layout.activate()
        kh=min(max(280,self.keyboard_drawer.sizeHint().height()),h)
        self.keyboard_drawer.setGeometry(8,max(0,h-kh),min(1000,max(100,w-16)),kh)
        self.prepare_toggle.raise_();self.template_toggle.raise_()
        if self.keyboard_drawer.isVisible():self.keyboard_drawer.raise_()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.StyleChange,QtCore.QEvent.Type.FontChange) and hasattr(self,'keyboard_drawer'):
            QtCore.QTimer.singleShot(0,self._position_drawers)

    def _toggle_left(self,drawer):
        show=not drawer.isVisible();self.prepare_drawer.hide();self.template_drawer.hide();self.manual_enabled=False
        if show:drawer.show();self._position_drawers();drawer.raise_()

    def _toggle_keyboard(self):
        self.manual_enabled=False
        if self.keyboard_drawer.isVisible():self.keyboard_drawer.hide()
        else:
            self.prepare_drawer.hide();self.template_drawer.hide();self.keyboard_drawer.show();self.keyboard_drawer.raise_()
        self._controls()
        self._resize_pulse_settings()

    def showEvent(self,event):
        super().showEvent(event);self.manual_enabled=False
        if not self.session.active:self._run(self._refresh_preparation)
        self._position_drawers()

    def _refresh_preparation(self):
        self._present_mapping()  # Recheck Live release and the current mapping.
        lease = self.session.coordinator.current()
        if lease is not None:
            self.run.message = 'Blocked: ' + lease.mode.value + ' is using shared resources. Finish it before cleaning.'
        elif self.confirmed_binding is None:
            self.run.message = 'Review channel connections, then click CONFIRM THESE CHANNELS.'
        else:
            self.run.message = 'Channel connections confirmed · complete cleaning preparation'

    def hideEvent(self,event):
        self.manual_enabled=False;super().hideEvent(event)

    def _present_mapping(self):
        try:binding=self.session.binding()
        except Exception:
            self.confirmed_binding=None;self.channels.setText('No confirmed channel connections available. In Prepare, discover devices and confirm the cleaning channels; then End Live to release them.')
            for b in self.checks:b.setChecked(False)
            raise
        if self.confirmed_binding is not None and (binding.identity!=self.confirmed_binding.identity or binding.output_root!=self.confirmed_binding.output_root or binding.channels!=self.confirmed_binding.channels):
            self.confirmed_binding=None
            for b in self.checks:b.setChecked(False)
        self.channels.setText('Channels confirmed in Prepare (device numbering starts at 0):\n'+' · '.join(f'{n.upper()} → device channel {i}' for n,i in binding.identity['channel_mapping'].items()));return binding

    def _confirm_mapping(self):
        self.confirmed_binding=self._present_mapping()
        self._refresh_preparation()
        if self.pulse_settings is not None:
            info=self.confirmed_binding.identity
            self.pulse_settings.bind(binding_identity(info['adapter_id'],info['device_id'],info['component_path'],info['channel_mapping']))

    def _admit(self):
        if self.confirmed_binding is None:raise RuntimeError('Review and confirm the channel connections first')
        if not all(b.isChecked() for b in self.checks) or not self.reference.text().strip() or self.ceiling.value()<=0:
            raise ValueError('Complete the checklist, cleaning procedure / fluid record and maximum pressure')
        for i,q in enumerate(('Is the gas path connected correctly and unobstructed?','Has the fluid path / reservoir been changed to the approved cleaning fluid?','Is the waste reservoir connected and its outlet unobstructed?'),1):
            box=QtWidgets.QMessageBox(self);box.setObjectName('cleaningCheckpoint');box.setWindowTitle(f'Cleaning checkpoint {i} / 3');box.setText(q)
            box.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes|QtWidgets.QMessageBox.StandardButton.Cancel);box.setDefaultButton(QtWidgets.QMessageBox.StandardButton.Cancel)
            answer=box.exec();box.deleteLater()
            if answer!=QtWidgets.QMessageBox.StandardButton.Yes:self.run.message='Checklist cancelled · pressure disabled';return
        checklist=CleanerHumanChecklist(True,True,True,True,True,self.reference.text().strip())
        self.session.admit(tuple(self.confirmed_binding.identity['channel_mapping'].values()),self.ceiling.value(),checklist,confirmed_binding=self.confirmed_binding,gas_path_clear=True)
        self.run.ready();self.last_frame_id=-1

    def _select_auto(self):
        self.manual_enabled=False;self.prepare_drawer.hide();self.keyboard_drawer.hide();self.template_drawer.show();self.template_drawer.raise_()

    def _select_manual(self):
        self.run.select_manual();self.prepare_drawer.hide();self.template_drawer.hide();self.manual_enabled=False;self.keyboard_drawer.show();self.keyboard_drawer.raise_()
        self._resize_pulse_settings()

    def _intervene(self):
        self.manual_enabled=False
        if self.run.state=='auto_running':self.run.pause_auto()
        elif self.run.state=='paused':
            step=self.run.steps[self.run.index]
            answer=QtWidgets.QMessageBox.question(self,'Resume automatic cleaning',f'Restore template targets {step.targets} and continue this step remaining time?',QtWidgets.QMessageBox.StandardButton.Yes|QtWidgets.QMessageBox.StandardButton.Cancel,QtWidgets.QMessageBox.StandardButton.Cancel)
            if answer==QtWidgets.QMessageBox.StandardButton.Yes:self.run.resume_auto();self.keyboard_drawer.hide()

    def _arm(self):
        if self.pulse_settings is not None:self.pulse_settings.reload()
        self.run.arm_manual();self.keyboard_drawer.hide();self.prepare_drawer.hide();self.template_drawer.hide();self.manual_enabled=True;self.viewport.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)

    def _browse(self):
        self.manual_enabled=False
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Select fixed-time cleaning template',str(PRESSURE_TEMPLATES_ROOT/'cleaning'),'Pressure templates (*.json)')
        if path:self.template_path.setText(path)

    def _recover(self):
        self.manual_enabled = False
        answer = QtWidgets.QMessageBox.question(self, 'Confirm cleaning recovery',
            'Actual zero pressure has been verified. Have you resolved the fault and checked the device, channel connections, gas path, cleaning fluid and waste connection?',
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Cancel)
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.run.confirm_recovery()

    def _load(self):
        self.run.load(self.template_path.text().strip());self.steps.setRowCount(len(self.run.steps))
        for row,step in enumerate(self.run.steps):
            for col,value in enumerate([step.step_id,str(step.targets),str(step.seconds),'pending']):self.steps.setItem(row,col,QtWidgets.QTableWidgetItem(value))

    def _invalidate_template(self):
        if self.run.state in {'ready','completed'}:
            self.run.steps=();self.run.plan_snapshot={}
            self.steps.setRowCount(0)
            self.run.message='Template selection changed · explicit reload required'

    def eventFilter(self,watched,event):
        if watched is self.viewport and event.type()==QtCore.QEvent.Type.KeyPress:
            if not isinstance(event,QtGui.QKeyEvent):return False
            if event.isAutoRepeat() or event.modifiers() & (QtCore.Qt.KeyboardModifier.ControlModifier|QtCore.Qt.KeyboardModifier.AltModifier|QtCore.Qt.KeyboardModifier.MetaModifier):return False
            if not self.isVisible() or not self.viewport.hasFocus() or QtWidgets.QApplication.activeModalWidget() is not None:return False
            key=QtGui.QKeySequence(event.key()).toString().upper()
            if key=='X' and self.session.active:self._run(lambda:self.run.stop('Keyboard X'));return True
            if key=='Q' and self.session.active:
                if QtWidgets.QMessageBox.question(self,'Release cleaning devices','Zero and release cleaning devices? The application stays open.',QtWidgets.QMessageBox.StandardButton.Yes|QtWidgets.QMessageBox.StandardButton.No,QtWidgets.QMessageBox.StandardButton.No)==QtWidgets.QMessageBox.StandardButton.Yes:self._run(self.safe_close)
                return True
            if self.manual_enabled and not any(d.isVisible() for d in (self.keyboard_drawer,self.prepare_drawer,self.template_drawer)) and self.run.state in {'manual','paused'} and key in self.KEY_SLOTS:
                slot,direction=self.KEY_SLOTS[key];delta=direction*(5 if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier else 20)
                name=keyboard_channels(self.run.mapping)[slot]
                if name not in self.run.mapping:return True
                slot=list(self.run.mapping).index(name)
                self._run(lambda:self.run.adjust(slot,delta));return True
            if self.manual_enabled and not any(d.isVisible() for d in (self.keyboard_drawer,self.prepare_drawer,self.template_drawer)) and self.run.state in {'manual','paused'} and key in self.PULSE_SLOTS:
                slot=self.PULSE_SLOTS[key]
                name=keyboard_channels(self.run.mapping)[slot]
                if name not in self.run.mapping:return True
                slot=list(self.run.mapping).index(name)
                setting=None if self.pulse_settings is None else self.pulse_settings.settings.get(name)
                if setting is None:self.run.message='Configure and save this channel pulse first'
                else:self._run(lambda:self.run.pulse(slot,setting))
                return True
        return super().eventFilter(watched,event)

    def _run(self,action):
        try:action()
        except Exception as exc:
            if self.session.active and self.run.state in {'auto_running','paused','manual'}:
                try:self.run.stop(str(exc), fault=True)
                except Exception as cleanup:self.run.message=f'{exc}; cleanup pending: {cleanup}'
            else:self.run.message=f'BLOCKED / FAILED: {exc}'
        self._controls()

    def _controls(self):
        active=self.session.active;state=self.run.state
        self.recover.setVisible(state=='fault_zeroed' and not getattr(self.run, 'recovery_blocked_reason', ''))
        if state not in {'manual','paused'}:self.manual_enabled=False
        for w in (self.refresh,self.reference,self.ceiling,self.admit,*self.checks):w.setEnabled(not active)
        selectable=active and state in {'ready','completed'}
        self.auto_mode.setEnabled(selectable);self.manual_mode.setEnabled(selectable)
        for w in (self.load,self.browse,self.template_path):w.setEnabled(selectable)
        self.start.setEnabled(selectable and bool(self.run.steps));self.next_step.setEnabled(state=='auto_wait')
        self.intervene.setEnabled(state in {'auto_running','paused'});self.intervene.setText('CONFIRM RETURN TO AUTOMATIC' if state=='paused' else 'PAUSE AUTOMATIC / MANUAL INTERVENTION')
        self.arm.setEnabled(state in {'manual_pending','manual','paused'});self.stop.setEnabled(active);self.release.setEnabled(active)
        self.keyboard.available_roles=set(self.run.mapping)
        configuration = (self.confirmed_binding.identity.get('channel_configuration') or {}) if self.confirmed_binding else {}
        self.keyboard.channel_labels={c['channel_id']:c['display_name'] for c in configuration.get('channels',[])}
        bindings = ['/'.join(keys)+' → '+self.keyboard.channel_labels.get(name,name)+f' [raw {self.run.mapping[name]}]'
            for name,keys in zip(keyboard_channels(self.run.mapping), KEY_GROUPS) if name is not None]
        self.legend.setText(' · '.join(bindings)+'\nKeys: increase / decrease / pulse. Unset: configure pulse first. Shift: fine; X: zero all; Q: release.')
        self.keyboard.update()
        self.keyboard.pulse_roles=set(self.pulse_settings.settings) if self.pulse_settings is not None else set()
        self.keyboard.set_availability(active,state in {'manual_pending','manual','paused'})
        if getattr(self.run, 'recovery_blocked_reason', ''):
            self.keyboard_hint.setText('Manual keys locked after interruption · release devices, then prepare again')
        else:
            self.keyboard_hint.setText('MANUAL KEYS ACTIVE · camera view focus required' if self.manual_enabled and self.viewport.hasFocus() else 'Manual keys inactive · read instructions and explicitly close to enable')

    def _render(self):
        self._controls()
        if not self.isVisible():return
        hub=self.session.frame_hub
        if hub is not None:
            frame,frame_id,_=hub.get_latest_frame();health=hub.get_info().get('framehub_health_state')
            if frame is not None and frame_id!=self.last_frame_id and health=='RUNNING':self.viewport.set_image(_frame_to_qimage(frame));self.last_frame_id=frame_id
            elif health!='RUNNING':self.viewport.set_image(None);self.viewport.set_empty_text('CAMERA '+str(health))
        else:self.viewport.set_image(None)
        extra=''
        if self.run.state in {'auto_running','paused'}:extra=f" · remaining {float(self.run.timer.snapshot()['remaining_sec']):.1f} s"
        self.status.setText(self.run.message+extra)
        for i,card in enumerate(self.cards):
            mapping=list(self.run.mapping.items())
            if i>=len(mapping):card.setText(f'CH{i+1} · NOT ENABLED\nSET —   ACTUAL —');continue
            name,physical=mapping[i];actual=self.run.readbacks.get(physical)
            card.setText(f'{name.upper()} · RAW {physical}\nSET {self.run.targets.get(physical,0):g} mbar   ACTUAL '+('UNAVAILABLE' if actual is None else f'{actual:.2f} mbar'))
        for row in range(self.steps.rowCount()):
            status='completed' if self.run.index>=0 and row<self.run.index else ('current' if row==self.run.index else 'pending')
            if self.run.state=='completed':status='completed'
            self.steps.setItem(row,3,QtWidgets.QTableWidgetItem(status))

    def safe_close(self):
        self.manual_enabled=False;self.run.close();self.confirmed_binding=None
        for b in self.checks:b.setChecked(False)
        self.viewport.set_image(None);self._controls()
