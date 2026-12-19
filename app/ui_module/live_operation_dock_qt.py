"""Live-only presentation dock. Existing controls retain command ownership."""
from PySide6 import QtCore, QtGui, QtWidgets


class DrawerHandle(QtWidgets.QAbstractButton):
    """Thin geometric ink with a separately sized, keyboard-accessible hit area."""

    def __init__(self, title, shape, parent):
        super().__init__(parent)
        self.shape = shape
        self.colour = QtGui.QColor('#698596')
        self.setObjectName('liveDock' + title.title())
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setCheckable(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        scale = float(getattr(self.window(), 'font_scale', 1.0))
        vertical = self.shape in ('calibration', 'end', 'left_side')
        thickness = max(5., 7. * scale)
        r = (QtCore.QRectF(self.width()-thickness-2, 4, thickness, self.height()-8)
             if vertical else QtCore.QRectF(4, self.height()-thickness-2, self.width()-8, thickness))
        p = QtGui.QPainterPath()
        if self.shape == 'left_side':
            painter.translate(self.width(), 0)
            painter.scale(-1, 1)
        if self.shape == 'end':
            p.moveTo(r.right(), r.top())
            p.cubicTo(r.left(), r.top(), r.left(), r.bottom(), r.right(), r.bottom())
            p.closeSubpath()
        elif self.shape in ('calibration', 'left_side'):
            p.moveTo(r.right(), r.top())
            p.lineTo(r.left()+2, r.top()+5)
            p.quadTo(r.left(), r.top()+6, r.left(), r.top()+9)
            p.lineTo(r.left(), r.bottom()-9)
            p.quadTo(r.left(), r.bottom()-6, r.left()+2, r.bottom()-5)
            p.lineTo(r.right(), r.bottom())
            p.closeSubpath()
        else:
            slant = min(7.*scale, r.width()/8)
            if self.shape == 'main':
                points = [(r.left()+slant,r.top()), (r.right()-slant,r.top()),
                          (r.right(),r.bottom()), (r.left(),r.bottom())]
            elif self.shape == 'left':
                points = [(r.left()+slant,r.top()), (r.right(),r.top()),
                          (r.right()-slant,r.bottom()), (r.left(),r.bottom())]
            else:
                points = [(r.left(),r.top()), (r.right()-slant,r.top()),
                          (r.right(),r.bottom()), (r.left()+slant,r.bottom())]
            p.addPolygon(QtGui.QPolygonF([QtCore.QPointF(x,y) for x,y in points]))
            p.closeSubpath()
        active = self.underMouse() or self.hasFocus()
        colour = self.colour.lighter(118) if active else self.colour
        level = self.property('guidanceLevel')
        if level is not None:
            from ui_module.next_action_guidance import guidance_colour
            colour = guidance_colour(float(level), self.property('guidanceDark') is not False)
        if active:
            glow = QtGui.QColor(colour)
            glow.setAlpha(35)
            painter.setPen(QtGui.QPen(glow, 3.*scale))
            painter.drawPath(p)
        painter.setPen(QtGui.QPen(colour, 1))
        painter.setBrush(colour)
        painter.drawPath(p)
        if self.property('attention'):
            painter.setBrush(colour.lighter(175))
            painter.drawEllipse(p.boundingRect().center(), 2.*scale, 2.*scale)


class DockSurface(QtWidgets.QFrame):
    def __init__(self, parent, *, translucent=False):
        super().__init__(parent)
        self.fill = QtGui.QColor('#edf1f4')
        self.edge = QtGui.QColor('#698596')
        self.translucent = translucent
        self.setObjectName('liveConceptSurface')
        self.setAutoFillBackground(False)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        colour = QtGui.QColor(self.fill)
        colour.setAlpha(216 if self.translucent else 255)
        painter.fillRect(self.rect(), colour)
        painter.setPen(self.edge)
        painter.drawRect(self.rect().adjusted(0,0,-1,-1))


class LiveOperationDock(QtCore.QObject):
    """Reparent widgets once; opening never resizes the scientific viewport."""

    def __init__(self, page, pressure, chain):
        super().__init__(page)
        self.page, self.pressure, self.chain = page, pressure, chain
        self.stage = page.video_stage
        self.active = None
        self.right_active = None
        self.left_active = None
        self.corner_open = False
        self._cover_cancel_waiting = False
        self.stop_left = False
        self.stop_context = None
        self._position_pending = False
        page.operation_dock = self
        self.bottom = DockSurface(self.stage, translucent=True)
        self.bottom.setObjectName('liveConceptBottom')
        body = QtWidgets.QVBoxLayout(self.bottom)
        self.bottom_layout = body
        body.setContentsMargins(6,4,6,28)
        body.setSpacing(2)
        self.tabs = QtWidgets.QStackedWidget()
        body.addWidget(self.tabs)
        self.handles = {}
        for key, title, shape in [('setup','INITIALIZATION','left'), ('pressure','PRESSURE','main'),
                                   ('observe','SEQUENCE DETAILS','right'), ('calibration','CALIBRATION','calibration'),
                                   ('end','END LIVE','end')]:
            handle = DrawerHandle(title, shape, self.stage)
            handle.setObjectName('liveDock_' + key)
            handle.clicked.connect(lambda checked=False, k=key: self.toggle(k))
            handle.installEventFilter(self)
            self.handles[key] = handle

        self.left = DockSurface(self.stage, translucent=True)
        self.left_layout = QtWidgets.QVBoxLayout(self.left)
        self.left_layout.setContentsMargins(6, 6, 6, 6)
        self.left_title = QtWidgets.QLabel()
        self.left_title.setObjectName('liveDrawerTitle')
        self.left_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.left_layout.addWidget(self.left_title)
        self.left_pages = QtWidgets.QStackedWidget()
        self.left_layout.addWidget(self.left_pages, 1)
        self.left_handles = {}
        for key, title in [('setup', 'RUN PREPARATION'), ('observe', 'CURRENT DATA POINT')]:
            handle = DrawerHandle(title, 'left_side', self.stage)
            handle.setObjectName('liveDockLeft_' + key)
            handle.clicked.connect(lambda checked=False, k=key: self.open_left(k))
            handle.installEventFilter(self)
            self.left_handles[key] = handle
        self.left.hide()

        # Remove legacy spatial owners; signal/command owners remain unchanged.
        for toggle in (page.console_toggle, page.point_toggle, page.safety_toggle):
            toggle.setChecked(False)
            toggle.hide()
        for animation in (page._drawer_animation, page._safety_animation):
            animation.stop()
        for widget in (page.console_drawer, page.point_drawer, page.safety_drawer,
                       page.preparation_bar, page.footer, page.observation_strip):
            widget.hide()
        page._priming_sync.stop()
        page.console_scroll.takeWidget()
        page.point_scroll.takeWidget()
        page.console.setAutoFillBackground(False)
        page.console.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        page.console.sequence_panel.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        page.console.point_panel.setAutoFillBackground(False)
        self.setup = QtWidgets.QWidget()
        setup_layout = QtWidgets.QVBoxLayout(self.setup)
        setup_layout.setContentsMargins(0,0,0,0)
        setup_layout.setSpacing(2)
        setup_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        setup_layout.addWidget(chain.mode)
        setup_layout.addWidget(chain)
        setup_layout.addWidget(page.console)
        setup_layout.addWidget(page.console.feedback)
        for label in page.console.findChildren(QtWidgets.QLabel, 'runHudEyebrow'):
            if label.text() == 'RUN PREPARATION':
                label.hide()
        page.console.sequence_toggle.hide()
        page.console.sequence_panel.show()
        page.console.steps_toggle.setChecked(True)
        page.console.sequence_panel.setStyleSheet(
            'QFrame#runSequenceConfirmationPanel { background: transparent; border: none; }')
        pressure.timed_toggle.show()
        self.left_pages.addWidget(self.scroll(self.setup))
        pressure.drawer.setObjectName('liveDockPressureContent')
        pressure.drawer.setProperty('shellFormSurface', False)
        pressure.drawer.findChild(QtWidgets.QToolButton, 'livePressureClose').hide()
        # The handle and keyboard diagram already identify the drawer and keys.
        header = pressure.drawer.layout().itemAt(0).layout()
        for index in range(header.count()):
            widget = header.itemAt(index).widget()
            if widget is not None:
                widget.hide()
        pressure.keys.hide()
        pressure.global_limit_note.hide()
        pressure.key_diagram.setMinimumHeight(52)
        pressure.key_diagram.setMaximumHeight(52)
        pressure.drawer.layout().removeWidget(pressure.status)
        pressure.drawer.layout().insertWidget(0,pressure.status)
        pressure.arm.setToolTip(pressure.global_limit_note.text())
        pressure.pulse.summary.hide()
        self.readback_toggle = QtWidgets.QToolButton()
        self.readback_toggle.setText('Pressure readback details')
        self.readback_toggle.setCheckable(True)
        self.readback_toggle.setProperty('drawerDismiss', True)
        self.readback_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.readback_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        self.readback_toggle.toggled.connect(pressure.readout.setVisible)
        self.readback_toggle.toggled.connect(lambda opened: self.readback_toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow if opened else QtCore.Qt.ArrowType.RightArrow))
        # Two optional detail entries share a row; no pressure or pulse semantics change.
        pulse_layout = pressure.pulse.layout()
        pulse_layout.removeWidget(pressure.pulse.toggle)
        details = QtWidgets.QHBoxLayout()
        details.setContentsMargins(0,0,0,0)
        details.addWidget(pressure.pulse.toggle)
        details.addWidget(self.readback_toggle)
        details.addStretch()
        pulse_layout.insertLayout(0,details)
        pressure.pulse._fit_height()
        pressure.drawer.layout().setContentsMargins(2,0,2,0)
        pressure.drawer.layout().setSpacing(2)
        pressure.drawer.layout().addWidget(pressure.readout)
        pressure.readout.hide()
        pressure.drawer.show()
        init_content = self.init_content = QtWidgets.QWidget()
        init_layout = QtWidgets.QVBoxLayout(init_content)
        init_layout.setContentsMargins(0,0,0,0)
        init_layout.setSpacing(2)
        init_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        chain.initialization.toggle.setChecked(True)
        chain.initialization.toggle.hide()
        init_layout.addWidget(chain.initialization)
        init_layout.addWidget(page.priming_shortcut)
        self.tabs.addWidget(self.scroll(init_content))
        self.tabs.addWidget(self.scroll(pressure.drawer))
        point_content = self.point_content = QtWidgets.QWidget()
        point_layout = QtWidgets.QVBoxLayout(point_content)
        point_layout.setContentsMargins(0,0,0,0)
        point_layout.setSpacing(2)
        point_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        point_layout.addWidget(page.console.point_panel)
        point_layout.addWidget(page.point_feedback)
        # Keep tagging separate from point actions and reserve a square for EARLY.
        point_actions = QtWidgets.QHBoxLayout()
        point_actions.addWidget(page.console.early, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        point_actions.addWidget(page.console.capture, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        page.console.point_panel.layout().addLayout(point_actions)
        self.left_pages.addWidget(self.scroll(point_content))
        self.sequence_content = QtWidgets.QWidget()
        sequence_layout = QtWidgets.QVBoxLayout(self.sequence_content)
        sequence_layout.setContentsMargins(0,0,0,0)
        sequence_layout.addWidget(page.console.steps_toggle)
        sequence_layout.addWidget(page.console.sequence_steps)
        self.mapping_details_toggle = QtWidgets.QToolButton()
        self.mapping_details_toggle.setText('Channel mapping details')
        self.mapping_details_toggle.setCheckable(True)
        self.mapping_details = QtWidgets.QLabel()
        self.mapping_details.setWordWrap(True)
        self.mapping_details.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.mapping_details.hide()
        self.mapping_details_toggle.toggled.connect(self.mapping_details.setVisible)
        sequence_layout.addWidget(self.mapping_details_toggle)
        sequence_layout.addWidget(self.mapping_details)
        page.console.sequence_steps.setProperty('operationPalette', True)
        page.console._sequence_render_key = None
        self.tabs.addWidget(self.scroll(self.sequence_content))
        setup_layout.addWidget(page.console.restore_preparation)
        page.console.emergency_reason_button.hide()
        for content in (self.setup, pressure.drawer, chain.initialization,
                        chain.initialization.body, init_content, point_content, self.sequence_content):
            content.installEventFilter(self)
        self.calibration = DockSurface(self.stage)
        cal_layout = QtWidgets.QVBoxLayout(self.calibration)
        strip = page.observation_strip
        strip.setProperty('drawerPresentation', True)
        scale_title = QtWidgets.QLabel('CURRENT SCALE')
        scale_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        cal_layout.addWidget(scale_title)
        strip.calibration_state.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        strip.calibration_scale.show()
        for widget in (strip.calibration_scale, strip.calibration_state, strip.calibration_button,
                       strip.calibration_confirm, strip.calibration_cancel):
            cal_layout.addWidget(widget)
        from ui_module.calibration_drawer_qt import CalibrationDrawer
        self.calibration_editor = CalibrationDrawer()
        self.capture_calibration = QtWidgets.QPushButton('Use current frame')
        cal_layout.addWidget(self.capture_calibration)
        cal_scroll = QtWidgets.QScrollArea()
        cal_scroll.setWidgetResizable(True)
        cal_scroll.setWidget(self.calibration_editor)
        cal_layout.addWidget(cal_scroll, 1)
        self.calibration_editor.layout().removeWidget(self.calibration_editor.more_button)
        cal_layout.addWidget(self.calibration_editor.more_button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.capture_calibration.hide()
        cal_scroll.hide()
        def expand_calibration(expanded):
            self.capture_calibration.setVisible(expanded)
            cal_scroll.setVisible(expanded)
            self.position()
        self.calibration_editor.expandedChanged.connect(expand_calibration)
        self.capture_calibration.clicked.connect(self.capture_calibration_frame)
        self.calibration_editor.automaticRequested.connect(lambda options: page.commandRequested.emit(
            'run.open_calibration_workspace', {'guard_state': 'none', 'kwargs': {'options': options}}))
        self.calibration_editor.selectionConfirmed.connect(lambda payload: page.commandRequested.emit(
            'run.open_calibration_workspace', {'guard_state': 'none', 'kwargs': {'options': {'snapshot': payload, 'confirmed': True}}}))
        self.calibration_editor.cancelled.connect(lambda: strip.calibration_cancel.click()
            if strip.calibration_cancel.isEnabled() else None)
        self.end = DockSurface(self.stage)
        end_layout = QtWidgets.QVBoxLayout(self.end)
        end_layout.addWidget(page.console.end_live_session)
        self.end_guidance = QtWidgets.QLabel('')
        self.end_guidance.setWordWrap(True)
        end_layout.addWidget(self.end_guidance)
        self.end_guidance.hide()
        for surface in (self.calibration, self.end):
            surface_layout = surface.layout()
            assert surface_layout is not None
            surface_layout.setContentsMargins(6, 6, 6, 6)
            surface_layout.setSpacing(4)
            for button in surface.findChildren(QtWidgets.QPushButton):
                button.setProperty('compactDrawerAction', True)
                button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum,
                                     QtWidgets.QSizePolicy.Policy.Fixed)
                surface_layout.setAlignment(button, QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.stop = DockSurface(self.stage)
        self.stop.setObjectName('liveStopConfirmation')
        stop_layout = QtWidgets.QVBoxLayout(self.stop)
        self.stop_note = QtWidgets.QLabel('Stop the current operation and request zero pressure?')
        self.stop_note.setWordWrap(True)
        stop_layout.addWidget(self.stop_note)
        stop_row = QtWidgets.QHBoxLayout()
        from ui_module.desktop_run_control_shell import GuardedRunButton
        self.corner = DockSurface(self.stage)
        self.corner.setObjectName('liveCornerActions')
        self.corner_handle = DrawerHandle('GUARDED CONTROLS', 'right', self.stage)
        self.corner_handle.clicked.connect(lambda: self.open_corner(not self.corner_open))
        self.corner_handle.installEventFilter(self)
        self.corner_content = QtWidgets.QWidget()
        corner_layout = QtWidgets.QGridLayout(self.corner_content)
        corner_shell = QtWidgets.QVBoxLayout(self.corner)
        corner_shell.setContentsMargins(2, 2, 2, 2)
        self.corner_scroll = self.scroll(self.corner_content)
        corner_shell.addWidget(self.corner_scroll)
        corner_layout.setContentsMargins(4,4,4,4)
        corner_layout.setSpacing(4)
        self.stop_confirm = GuardedRunButton('STOP\nZERO', 'emergency')
        self.stop_confirm.setObjectName('liveDockConfirmZero')
        self.stop_confirm.setProperty('semanticRole', 'danger')
        cancel = QtWidgets.QPushButton('CANCEL')
        cancel.setObjectName('liveDockCancelZero')
        self.stop_confirm.clicked.connect(self.activate_stop)
        cancel.clicked.connect(self.cancel_stop)
        stop_row.addWidget(cancel)
        stop_layout.addLayout(stop_row)
        # Keep the existing blue command/guard instance. Its unavailable state is
        # visible; no admission or command availability is changed here.
        corner_layout.addWidget(page.console.observe, 0, 0)
        page.console.observe.setProperty('liveCornerAction', True)
        corner_layout.addWidget(self.stop_confirm, 0, 1)
        from ui_module.sequence_pause_qt import SequencePauseControls
        self.pause_controls = SequencePauseControls(self.corner)
        corner_layout.addWidget(self.pause_controls.buttons['after_point'], 1, 0)
        corner_layout.addWidget(self.pause_controls.buttons['retake'], 1, 1)
        corner_layout.addWidget(self.pause_controls, 2, 0, 1, 2)
        page.console.observe.show()
        page.sequence_action_bar.layout().addWidget(pressure.quick_zero)
        # One compact help/clock row instead of a permanent calibration row.
        self.info = QtWidgets.QWidget()
        info_layout = QtWidgets.QHBoxLayout(self.info)
        info_layout.setContentsMargins(8,0,8,0)
        from ui_module.next_action_guidance import GuidanceLabel
        self.help = GuidanceLabel('Next step: calibration.')
        self.help.setObjectName('liveDockHelp')
        self.help.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        info_layout.addWidget(self.help,1)
        info_layout.addWidget(page.console.emergency_reason_button)
        info_layout.addWidget(strip.command_clock)
        info_layout.addWidget(strip.ready_clock)
        page.video_column.layout().addWidget(self.info)
        # The overlay meets the persistent action bar; no strip of video underneath it.
        page.video_column.layout().setSpacing(0)
        for widget in (self.bottom, self.calibration, self.end, self.stop, self.corner):
            widget.hide()
            widget.installEventFilter(self)
        self.stage.installEventFilter(self)
        self.calibration.installEventFilter(self)
        self.stage.video.installEventFilter(self)
        self.stage.setMinimumSize(320,180)
        # Install structural transparency once, not on every theme refresh.
        # Inputs keep the existing theme's solid backgrounds.
        structural_style = '''
            QStackedWidget, QTabWidget::pane, QScrollArea#liveConceptScroll,
            QWidget#qt_scrollarea_viewport, QWidget#liveDockPressureContent {
                background: transparent; border: none;
            }
            QFrame#runSequenceConfirmationPanel, QWidget#liquidPathChainPanel,
            QWidget#currentPointPanel {
                background: transparent;
            }
            QScrollArea#liveConceptScroll > QWidget > QWidget { background: transparent; }
        '''
        self.bottom.setStyleSheet(structural_style)
        self.left.setStyleSheet(structural_style)
        from ui_module.next_action_guidance import NextActionGuidance
        self.guidance = NextActionGuidance(self, self.help)
        self.set_theme(page.window()._theme)
        self.sync()

    def capture_calibration_frame(self):
        strip = self.page.observation_strip
        if not strip.calibration_button.isEnabled():
            self.calibration_editor.status.setText('Calibration is unavailable during the current operation.')
            return
        image = self.page.video_stage.video._image
        binding = getattr(strip, 'calibration_binding', None)
        if image.isNull() or not binding or binding.get('frame_shape') != [image.height(), image.width()]:
            self.calibration_editor.status.setText('Wait for a current frame with matching calibration coordinates.')
            return
        self.calibration_editor.set_frame(image, binding)

    def scroll(self, widget):
        scroll = QtWidgets.QScrollArea()
        scroll.setObjectName('liveConceptScroll')
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumSize(0,0)
        scroll.setWidget(widget)
        # QScrollArea.setWidget enables auto-fill on its content by default.
        # Disable that fill, otherwise it hides the translucent drawer behind it.
        widget.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        return scroll

    def set_theme(self, theme):
        # Navigation is quiet grey-blue. Red is reserved for stop/end actions;
        # scientific pressure/measurement colours are not changed.
        dark = str(theme.key).endswith('_dark')
        self.guidance.set_theme(dark)
        blue = '#8299ae' if dark else '#61798f'
        red = '#c17a7e' if dark else '#aa555c'
        colours = dict(setup=blue, pressure='#c1a077' if dark else '#95703f',
                       observe='#8fb1c5' if dark else '#517f9a',
                       calibration='#a59bbd' if dark else '#796593', end=red, safety=red)
        panel = QtGui.QColor(theme.panel)
        for key, handle in self.handles.items():
            handle.colour = QtGui.QColor(colours[key])
            handle.update()
        for key, handle in self.left_handles.items():
            handle.colour = QtGui.QColor(colours[key])
            handle.update()
        self.corner_handle.colour = QtGui.QColor(red)
        self.corner_handle.update()
        self._base_panel = panel
        self._text = theme.text_primary
        self._colours = colours
        for surface, key in ((self.bottom, self.active or 'pressure'),
                             (self.left, self.left_active or 'setup'),
                             (self.calibration,'calibration'),(self.end,'end'),(self.stop,'end'),
                             (self.corner,'setup')):
            self.tint(surface,key)
        self.stop_confirm.set_theme(theme)
        for button in self.pause_controls.buttons.values():
            button.set_theme(theme)
        scale = max(1.,float(getattr(self.page.window(),'font_scale',1.)))
        self.left_title.setStyleSheet(f'background: transparent; font-size: {round(14*scale)}px; font-weight: 650;')
        self.page.observation_strip.calibration_scale.setStyleSheet(
            f'background: transparent; color: {theme.text_primary}; font-size: {round(19*scale)}px; font-weight: 650;')
        self.chain.initialization.setStyleSheet(
            f'QPushButton {{ font-size: {round(12*scale)}px; font-weight: 600; padding: 6px 8px; }} '
            f'QLabel {{ background: transparent; font-size: {round(12*scale)}px; }}')
        self.setup.setStyleSheet(
            f'QPushButton {{ font-size: {round(12*scale)}px; padding: 6px 8px; text-align: center; }} '
            f'QComboBox {{ font-size: {round(12*scale)}px; }} '
            f'QLabel#runBasisGate[ready="true"] {{ color: {blue}; border-left-color: {blue}; }}')
        self.point_content.setStyleSheet(
            f'QPushButton#runCompactCommand {{ font-size: {round(12*scale)}px; padding: 6px 8px; }} '
            f'QComboBox {{ font-size: {round(12*scale)}px; }}')
        self.position()

    def tint(self, surface, key):
        c = QtGui.QColor(self._colours[key])
        b = self._base_panel
        surface.fill = QtGui.QColor(round(b.red()*.91+c.red()*.09),
                                   round(b.green()*.91+c.green()*.09),
                                   round(b.blue()*.91+c.blue()*.09))
        surface.edge = c
        surface.update()

    def eventFilter(self, watched, event):
        kind = event.type()
        handles = (*self.handles.values(), *self.left_handles.values(), self.corner_handle)
        if watched in handles and kind in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.FocusIn):
            # Drawer hover has its own tooltip; never overwrite the next action.
            watched.update()
        elif watched in handles and kind in (QtCore.QEvent.Type.Leave, QtCore.QEvent.Type.FocusOut):
            watched.update()
        if kind in (QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.LayoutRequest,
                    QtCore.QEvent.Type.Show, QtCore.QEvent.Type.Hide, QtCore.QEvent.Type.FontChange):
            self.queue_position()
        return super().eventFilter(watched,event)

    def queue_position(self):
        if not self._position_pending:
            self._position_pending = True
            QtCore.QTimer.singleShot(0,self.flush_position)

    def flush_position(self):
        self._position_pending = False
        self.position()

    def toggle(self, key):
        if key in ('setup','pressure','observe'):
            self.open_bottom(None if self.active == key and self.left_active is None else key)
        else:
            self.right_active = None if self.right_active == key else key
            self.position()

    def open_bottom(self, key):
        self.pressure.enabled = False
        self.revoke_covers()
        self.corner_open = False
        self.stop.hide()
        self.stop_context = None
        self.left_active = None
        self.left.hide()
        self.active = key
        if key is not None:
            self.tabs.setCurrentIndex(('setup','pressure','observe').index(key))
            self.tint(self.bottom,key)
            if key == 'pressure':
                self.pressure.pulse.reload()
        self.position()

    def open_left(self, key):
        if key not in self.left_handles:
            return
        if self.left_active == key:
            self.close_left()
            return
        self.right_active = None
        self.open_bottom(None)
        self.left_active = key
        self.left_pages.setCurrentIndex(('setup','observe').index(key))
        self.left_title.setText({'setup':'RUN PREPARATION','observe':'CURRENT DATA POINT'}[key])
        self.tint(self.left, key)
        self.position()

    def close_left(self):
        self.open_bottom(None)

    def revoke_covers(self):
        self.pause_controls.revoke()
        console = self.page.console
        state = console.command_state('run.cancel_operator_covers')
        guards = [console.command_state(name) for name in
                  ('run.emergency_stop','run.request_timed_observation','run.request_early_completion')]
        needs_cancel = any(guard and (guard.pending_command_id is not None or
                           guard.guard_state in ('armed','open','confirm')) for guard in guards)
        if needs_cancel and state and state.available and state.pending_command_id is None:
            self._cover_cancel_waiting = True
            console._emit('run.cancel_operator_covers')

    def open_corner(self, opened=True):
        self.pressure.enabled = False
        if opened:
            self.open_bottom(None)
        else:
            self.revoke_covers()
            self.stop.hide()
            self.stop_context = None
        self.corner_open = opened
        self.position()

    def request_stop(self, *, left=False):
        if self.stop.isVisible():
            self.stop_confirm.setFocus()
            return
        self.pressure.enabled = False
        context = self.stop_route()
        self.stop_context = context
        self.stop_left = left
        self.active = None
        self.left_active = None
        self.corner_open = True
        if context == 'science':
            state = self.page.console.command_state('run.emergency_stop')
            if state is None or not state.available or state.pending_command_id is not None:
                self.stop_context = None
                return
            if state.guard_state not in ('armed','open','confirm'):
                # First click opens the existing runtime guard; it cannot stop pressure.
                self.page.console.emergency.click()
        self.stop_note.setText('Press the red button again to stop and request zero pressure.')
        self.right_active = None
        self.stop.show()
        self.sync_stop_button()
        self.position()
        self.stop_confirm.setFocus()

    def stop_route(self):
        if self.pressure.chain is not None and self.pressure.chain.busy:
            return 'initialization'
        return 'preparation' if self.pressure._preparation_stop_available() else 'science'

    def cancel_stop(self):
        self.revoke_covers()
        self.stop_context = None
        self.stop.hide()
        self.sync_stop_button()
        self.position()
        self.pressure.quick_zero.setFocus()

    def confirm_stop(self):
        if self.stop_context is None or self.stop_context != self.stop_route():
            self.stop_note.setText('The active operation changed. Cancel and review STOP / ZERO again.')
            self.stop_confirm.setEnabled(False)
            return
        if self.stop_context == 'science':
            state = self.page.console.command_state('run.emergency_stop')
            if state is None or state.guard_state not in ('armed','open','confirm') or state.pending_command_id is not None:
                self.stop_note.setText('Confirmation expired or is pending. Cancel and review STOP / ZERO again.')
                self.stop_confirm.setEnabled(False)
                return
        self.stop_confirm.setEnabled(False)
        self.stop_context = None
        self.stop.hide()
        self.sync_stop_button()
        self.position()
        self.pressure.act(self.pressure._quick_stop)

    def activate_stop(self):
        if self.stop.isVisible():
            self.confirm_stop()
        else:
            self.request_stop()

    def sync_stop_button(self):
        from ui_module.desktop_run_control_shell import RunCommandState
        opened = self.stop.isVisible()
        ready = self.pressure.quick_zero.isEnabled()
        ready = ready and not self._cover_cancel_waiting
        reason = self.pressure.quick_zero.toolTip()
        if opened:
            ready = ready and self.stop_context == self.stop_route()
            if self.stop_context == 'science':
                state = self.page.console.command_state('run.emergency_stop')
                ready = bool(ready and state and state.available and
                             state.pending_command_id is None and
                             state.guard_state in ('armed','open','confirm'))
            if ready:
                self.stop_note.setText('Press the red button again to confirm STOP / ZERO.')
            else:
                reason = 'Confirmation is no longer available. Cancel and review STOP / ZERO again.'
                self.stop_note.setText(reason)
        projection = (bool(ready), reason, 'armed' if opened else 'none')
        if projection != getattr(self, '_stop_button_projection', None):
            self._stop_button_projection = projection
            self.stop_confirm.apply_state(RunCommandState(
                'live.stop_zero', *projection, None))

    def sync(self):
        self.page._sync_priming_shortcut()
        self.mapping_details.setText(str(self.page.console.sequence_steps.property('mappingDetails') or 'No channel mapping available.'))
        self.pause_controls.refresh()
        phase = getattr(self.page, 'live_end_phase', 'idle')
        if phase == 'observing':
            self.right_active = 'end'
            self.end_guidance.setText('Zero pressure confirmed. Observe the live image, then confirm release.')
            self.end_guidance.show()
            self.queue_position()
        elif not self.end_guidance.isHidden():
            self.end_guidance.hide()
            self.queue_position()
        key_help = self.pressure.keys.text()
        if self.pressure.key_diagram.toolTip() != key_help:
            self.pressure.key_diagram.setToolTip(key_help)
        pulse_help = self.pressure.pulse.summary.text()
        if self.pressure.pulse.toggle.toolTip() != pulse_help:
            self.pressure.pulse.toggle.setToolTip(pulse_help)
        if self.stop.isVisible() and self.stop_context == self.stop_route():
            state = self.page.console.command_state('run.emergency_stop')
            ready = self.pressure.quick_zero.isEnabled()
            if self.stop_context == 'science':
                ready = bool(state and state.available and state.pending_command_id is None
                             and state.guard_state in ('armed','open','confirm'))
            self.stop_confirm.setEnabled(ready)
        self.handles['pressure'].setEnabled(self.pressure.service is not None)
        self.handles['end'].setToolTip('END LIVE · ' + ' '.join(self.page.console.end_live_session.text().split()))
        attention = self.page.console.generation_attention_required()
        for handle in (self.left_handles['observe'],):
            if handle.property('attention') != attention:
                handle.setProperty('attention', attention)
                handle.update()
        cancel_state = self.page.console.command_state('run.cancel_operator_covers')
        if self._cover_cancel_waiting and cancel_state and cancel_state.pending_command_id is None:
            guards = [self.page.console.command_state(name) for name in
                      ('run.emergency_stop','run.request_timed_observation','run.request_early_completion')]
            if all(not state or (state.pending_command_id is None and state.guard_state not in ('armed','open','confirm')) for state in guards):
                self._cover_cancel_waiting = False
        if self._cover_cancel_waiting:
            self.page.console.observe.setEnabled(False)
            self.page.console.early.setEnabled(False)
        self.page.console.observe.show()
        self.sync_stop_button()
        self.sync_guidance()

    def sync_guidance(self):
        console = self.page.console
        strip = self.page.observation_strip
        plan = getattr(console, 'guidance_plan', {})
        def available(button):
            return button.isEnabled() and not button.isHidden()
        def cue(message, pairs):
            choices = [(button, handle) for button, handle in pairs if available(button)]
            self.guidance.set_targets([button if button.isVisible() else handle for button, handle in choices], message)
        setup, observe = self.left_handles['setup'], self.left_handles['observe']
        phase = getattr(self.page, 'live_end_phase', 'idle')
        # Safety/recovery decisions precede normal setup; normal setup starts at calibration.
        if phase != 'idle':
            cue('Next step: observe zero pressure, then release devices.' if phase == 'observing'
                else 'Next step: finish the stop / zero procedure.', [(console.end_live_session,self.handles['end'])])
        elif console.emergency_reason_button.isVisible():
            cue('Record the stop reason before starting another run.',
                [(console.emergency_reason_button, self.corner_handle)])
        elif available(console.restore_preparation):
            cue('Next step: review the interruption and restore preparation.', [(console.restore_preparation,setup)])
        elif (plan.get('operator_pause') or {}).get('phase') in {'closing','zero_observation','refill_confirmed'}:
            cue('Next step: review the pause and follow its recovery instructions.', [(self.pause_controls.recover,self.corner_handle)])
        elif available(console.generation_confirm):
            cue('Next step: confirm or cancel the droplet-state choice.',
                [(console.generation_confirm,observe),(console.generation_cancel,observe)])
        elif available(strip.calibration_confirm):
            cue('Next step: calibration; confirm or discard the candidate.',
                [(strip.calibration_confirm,self.handles['calibration']), (strip.calibration_cancel,self.handles['calibration'])])
        elif not strip.calibration_ready:
            cue('Next step: calibrate the live image.' if available(strip.calibration_button)
                else 'Next step: calibration; wait for the live image or current action.',
                [(strip.calibration_button,self.handles['calibration'])])
        elif (plan.get('template_queue_execution') or {}).get('state') == 'waiting':
            cue('Next step: confirm handoff to the next template.', [(console.queue_continue,setup)])
        elif plan.get('completed_at'):
            cue('Next step: end Live, then verify zero pressure.', [(console.end_live_session,self.handles['end'])])
        elif self.chain.service is not None and self.chain.service.busy:
            cue('Liquid-path preparation in progress; wait for the current stage.', [])
        elif plan.get('active') or available(console.cancel_preview):
            streams = getattr(self.page.recorders, '_recording', {})
            stopping = any(str(streams.get(name, {}).get('state', '')).lower() in
                           {'stopping', 'draining', 'finalizing'} for name in ('ui', 'raw'))
            recording = any(bool(streams.get(name, {}).get('active')) for name in ('ui', 'raw'))
            message = ('Finalizing recordings; wait for saved results.' if stopping else
                       'Recording in progress; wait for the current step.' if recording else
                       'Workflow active; wait for the current completion condition.')
            cue('Next step: review and confirm the next pressure step.' if available(console.confirm_step)
                else message, [(console.confirm_step,self.handles['observe'])])
        elif plan.get('basis_confirmation_required') and not (plan.get('basis') or {}).get('confirmed'):
            cue('Next step: check and confirm the run basis.', [(console.confirm_basis,setup)])
        elif available(self.chain.start):
            cue('Next step: start the confirmed liquid path and production.', [(self.chain.start,setup)])
        elif available(console.confirm_priming) or (self.chain.mode.currentData() == 'automatic' and available(self.chain.select)):
            cue('Next step: liquid path, please choose manual/auto.',
                [(self.chain.mode,setup),(console.confirm_priming,setup),(self.chain.select,setup)])
        elif available(console.capture):
            cue('Start a manual point or preview the pressure sequence.' if available(console.start_auto)
                else 'Start a manual point.', [(console.capture, observe), (console.start_auto, setup)])
        elif available(console.start_auto):
            cue('Next step: preview the pressure sequence.', [(console.start_auto,setup)])
        else:
            cue('Next step: load a pressure template or build a queue.', [(console.load_sequence,setup),(console.build_queue,setup)])

    def content_height(self, widget, width):
        """Measure only the selected page, never the largest sibling in a stack."""
        if isinstance(widget, QtWidgets.QTabWidget):
            return self.content_height(widget.currentWidget(), width) + widget.tabBar().sizeHint().height() + 4
        if isinstance(widget, QtWidgets.QScrollArea):
            return self.content_height(widget.widget(), width - widget.verticalScrollBar().sizeHint().width())
        layout = widget.layout()
        if layout is not None:
            height = layout.totalHeightForWidth(max(1,width)) if layout.hasHeightForWidth() else layout.sizeHint().height()
            return max(0,height)
        return max(0,widget.sizeHint().height())

    def position(self):
        s = max(1.,float(getattr(self.page.window(),'font_scale',1.)))
        w,h = self.stage.width(),self.stage.height()
        hit = round(28*s)
        side = round(104*s)
        for button in (self.page.console.observe, self.stop_confirm, *self.pause_controls.buttons.values()):
            button.setFixedSize(side,side)
        self.page.console.early.setFixedSize(round(96*s),round(96*s))
        corner_w = side*2+20
        corner_w += self.corner_scroll.verticalScrollBar().sizeHint().width()
        wanted_corner_h = side*2+16 + (self.content_height(self.pause_controls, side*2+4) if not self.pause_controls.isHidden() else 0)
        self.corner_content.setMinimumHeight(wanted_corner_h)
        corner_h = min(wanted_corner_h+4, max(64, h-hit-8))
        self.corner.setGeometry(max(0,w-corner_w-6),max(0,h-hit-corner_h-4),corner_w,corner_h)
        self.corner.setVisible(self.corner_open)
        self.corner_handle.setGeometry(max(0,w-round(64*s)), max(0,h-hit-(corner_h+4+hit if self.corner_open else 0)), round(64*s), hit)
        self.corner_handle.setChecked(self.corner_open)
        self.corner_handle.raise_()
        dock_width = max(0,w)
        available = max(0,h-hit)
        limit = min(round(230*s),round(h*.30))
        self.bottom_layout.setContentsMargins(6,4,6,hit)
        wanted = self.content_height(self.tabs.currentWidget(), dock_width-24) + 4 + hit
        bottom_h = min(limit,wanted)
        self.bottom.setGeometry(0,h-bottom_h,dock_width,bottom_h)
        self.bottom.setVisible(self.active is not None and self.left_active is None)
        if self.bottom.isVisible():
            self.bottom.raise_()
        widths = (.26,.46,.28)
        x = 0
        for key,fraction in zip(('setup','pressure','observe'),widths):
            width = round(max(0,dock_width-round(64*s))*fraction)
            y = h-bottom_h-hit if self.active == key and self.left_active is None else h-hit
            handle = self.handles[key]
            handle.setGeometry(x,y,width,hit)
            handle.setChecked(self.active==key)
            handle.raise_()
            x += width
        bottom_top = self.bottom.y()-hit if self.bottom.isVisible() else h-hit
        left_width = min(round(460*s), max(0, w-2*hit-12))
        # Keep each drawer aligned with its own collapsed handle, not the first.
        left_top = 8 + (1 if self.left_active == 'observe' else 0)*round(82*s)
        left_height = min(max(0, h-hit-left_top-8), round(h*.55), max(round(120*s), self.content_height(self.left_pages.currentWidget(), left_width-12)+self.left_title.sizeHint().height()+20))
        self.left.setGeometry(hit+4, left_top, left_width, left_height)
        self.left.setVisible(self.left_active is not None)
        if self.left.isVisible():
            self.left.raise_()
        for index, (key, handle) in enumerate(self.left_handles.items()):
            opened = self.left_active == key
            edge = self.left.x()+left_width if self.left_active == key else 0
            handle.setGeometry(edge, left_top if opened else 8+index*round(82*s), hit, round(65*s))
            handle.setChecked(opened)
            handle.raise_()
        for key, surface, y in [('end',self.end,8),('calibration',self.calibration,round(90*s))]:
            opened = self.right_active == key
            # A status label must wrap rather than stretch every action across
            # the drawer. Preserve the words of long actions on two lines.
            wrapped = {'CONFIRM CALIBRATION': 'CONFIRM\nCALIBRATION',
                       'CANCEL CANDIDATE': 'CANCEL\nCANDIDATE',
                       'END LIVE SESSION': 'END LIVE\nSESSION',
                       'END OBSERVATION AND RELEASE': 'END OBSERVATION\nAND RELEASE'}
            buttons = surface.findChildren(QtWidgets.QPushButton)
            for button in buttons:
                if button.text() in wrapped:
                    button.setText(wrapped[button.text()])
            wanted = max((button.sizeHint().width() for button in buttons
                          if button.isVisibleTo(surface)), default=round(120*s)) + 12
            if key == 'calibration':
                wanted = max(wanted, round((410 if self.calibration_editor.expanded else 220)*s))
            elif not self.end_guidance.isHidden():
                wanted = max(wanted, round(240*s))
            if key == 'calibration' and self.right_active == 'end':
                y = max(y, self.end.geometry().bottom()+8)
            width = min(max(round(120*s), wanted), max(0,w-hit-12))
            height = min(self.content_height(surface, width), max(round(55*s),bottom_top-y-8))
            if key == 'calibration' and self.calibration_editor.expanded:
                height = max(1, bottom_top-y-8)
            surface.setGeometry(w-width,y,width,height)
            surface.setVisible(opened)
            handle = self.handles[key]
            handle.setGeometry(w-width-hit if opened else w-hit,y,hit,
                               max(round(50*s),height if opened else round(65*s)))
            handle.setChecked(opened)
            if opened:
                surface.raise_()
            handle.raise_()
        if self.stop.isVisible():
            width = min(round(300*s),w-12)
            height = min(self.stop.sizeHint().height(),h-hit)
            self.stop.setGeometry(w-width-6,max(0,self.corner.y()-height-6),width,height)
            self.stop.raise_()
        self.corner.raise_()
        # The bottom drawer must not intercept the protected-controls handle.
        self.corner_handle.raise_()
