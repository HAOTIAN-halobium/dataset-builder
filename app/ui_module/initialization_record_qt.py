"""Compact operator evidence controls; no pressure or admission authority."""
import json
from datetime import datetime

from PySide6 import QtCore, QtWidgets

from data_module.initialization_record import OBSERVATIONS, InitializationRecord


class InitializationRecordPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.record: InitializationRecord | None = None
        self.eligible = lambda: False
        self.pressure_idle = lambda: False
        self.targets = lambda: {}
        self.automatic = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        toggle = QtWidgets.QToolButton()
        self.toggle = toggle
        toggle.setText('Initialization observations')
        toggle.setProperty('drawerDismiss', True)
        toggle.setObjectName('initializationObservationsToggle')
        toggle.setCheckable(True)
        toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        layout.addWidget(toggle)
        self.body = QtWidgets.QWidget()
        body = QtWidgets.QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QVBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.declare = QtWidgets.QPushButton('PHYSICAL STARTING CONDITION…')
        self.declare.setObjectName('initializationDeclare')
        self.declare.setToolTip('Choose the physical starting condition; this does not confirm liquid-path readiness.')
        self.start_timing = QtWidgets.QPushButton('START LIQUID-PATH TIMER')
        self.start_timing.setObjectName('initializationStartTiming')
        self.start_timing.clicked.connect(lambda: self.act(self.start_manual_timing))
        row.addWidget(self.start_timing)
        self.history = QtWidgets.QPushButton('Resume an earlier record…')
        self.history.setToolTip('Only for the same continuous liquid path; earlier elapsed timing is not restored.')
        self.history.clicked.connect(lambda: self.act(self.resume_dialog))
        row.addWidget(self.history)
        self.buttons = {}
        self.event_row = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight)
        for key, label in [('junction_droplets_started', 'DROPLETS START\nAT JUNCTION'),
                           ('junction_coalescence_stopped', 'COALESCENCE STOPS\nAT JUNCTION')]:
            button = QtWidgets.QPushButton(label)
            button.setObjectName(key)
            button.clicked.connect(lambda checked=False, event=key: self.mark(event))
            button.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda pos, event=key: self.event_menu(event))
            self.event_row.addWidget(button)
            self.buttons[key] = button
        row.addLayout(self.event_row)
        body.addLayout(row)
        self.status = QtWidgets.QLabel('No initialization declared. These records do not confirm liquid-path readiness.')
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        layout.addWidget(self.body)
        self.body.hide()
        toggle.toggled.connect(self.body.setVisible)
        toggle.toggled.connect(lambda opened: toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow if opened else QtCore.Qt.ArrowType.RightArrow))
        self.declare.clicked.connect(lambda: self.act(self.declaration_dialog))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_events()

    def _fit_events(self):
        needed = sum(button.sizeHint().width() for button in self.buttons.values()) + 24
        direction = (QtWidgets.QBoxLayout.Direction.LeftToRight if self.width() >= needed
                     else QtWidgets.QBoxLayout.Direction.TopToBottom)
        if self.event_row.direction() != direction:
            self.event_row.setDirection(direction)

    def control(self) -> InitializationRecord:
        if self.record is None:
            raise RuntimeError('Enter Live before recording initialization observations')
        return self.record

    def ensure_identity(self):
        if self.control().state is None:
            self.declaration_dialog()
        return self.control().state is not None

    def start_manual_timing(self):
        if self.ensure_identity():
            self.control().arm_timing(targets=self.targets(), source='operator_manual')

    def bind(self, record, eligible, targets):
        self.record, self.eligible, self.targets = record, eligible, targets
        self.pressure_idle = lambda: bool(self.targets()) and all(value == 0 for value in self.targets().values())
        self.refresh()

    def mark(self, event):
        state = self.record.state if self.record else None
        live_clock = bool(self.record and self.record._origin_in_this_process and state
                          and state.get('pressure_origin') and not state.get('timing_interruption'))
        if not live_clock or event in (state.get('observations', {}) if state else {}):
            self.event_menu(event)
        else:
            self.act(lambda: self.control().observe(event))

    def event_menu(self, event):
        menu = QtWidgets.QMenu(self)
        action = menu.addAction('Correct / note observation…')
        action.setObjectName('initializationCorrect')
        action.triggered.connect(lambda: self.act(lambda: self.correction_dialog(event)))
        menu.exec(self.buttons[event].mapToGlobal(self.buttons[event].rect().bottomLeft()))

    def act(self, action):
        try:
            action()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Initialization observations', str(exc))
        self.refresh()

    def starting_condition_choice(self, parent):
        """Inline declaration in an existing start confirmation, with no pressure action."""
        choices = QtWidgets.QComboBox(parent)
        choices.setObjectName('startupPhysicalCondition')
        state = self.control().state
        if state is not None:
            choices.addItem('Keep current liquid path (' + state['kind'] + ')', ('keep', state['initialization_id']))
        for label, kind in [('Real first liquid-path setup', 'real_first_setup'),
                            ('Existing liquid path: high-pressure simulation', 'existing_path_simulation'),
                            ('Continuous production; earlier identity unknown', 'continuous_production')]:
            choices.addItem(label, ('new', kind))
        if state is None:
            choices.setCurrentIndex(-1)
            choices.setPlaceholderText('Choose the physical starting condition')
        choices.setToolTip('A new or cleaned liquid path is a first setup. Keeping the same path preserves its identity and history.')
        return choices

    def commit_starting_condition(self, choice):
        if not choice:
            raise ValueError('Choose the physical starting condition')
        record = self.control()
        action, identity = choice
        if not self.eligible():
            raise RuntimeError('Stop point acquisition before confirming initialization identity')
        if action == 'keep':
            if not record.state or record.state['initialization_id'] != identity:
                raise ValueError('Initialization changed; reopen the start confirmation')
            return
        if action != 'new' or identity not in {'real_first_setup', 'existing_path_simulation', 'continuous_production'}:
            raise ValueError('Unknown physical starting condition')
        if identity != 'continuous_production' and not self.pressure_idle():
            raise ValueError('Declare before applying pressure; current targets must be zero. Earlier pressure onset cannot be reconstructed.')
        record.begin(identity)

    def confirm_manual_start(self, *, timed=False):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Confirm manual liquid-path setup')
        layout = QtWidgets.QVBoxLayout(dialog)
        note = QtWidgets.QLabel('Apply the specified targets and duration, then zero pressure.' if timed else
                               'Enable manual pressure controls. Timing starts at the first accepted nonzero pressure command.')
        note.setWordWrap(True)
        layout.addWidget(note)
        choice = self.starting_condition_choice(dialog)
        layout.addWidget(choice)
        confirm = QtWidgets.QCheckBox('I confirm this physical condition and start setup.')
        layout.addWidget(confirm)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        ok = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(False)
        confirm.toggled.connect(lambda checked: ok.setEnabled(checked and choice.currentData() is not None))
        choice.currentIndexChanged.connect(lambda: confirm.setChecked(False))
        feedback = QtWidgets.QLabel()
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        def accepted():
            try:
                self.commit_starting_condition(choice.currentData())
                self.arm_manual_timing_if_new()
                dialog.accept()
            except Exception as exc:
                feedback.setText(str(exc))
        buttons.accepted.connect(accepted)
        buttons.rejected.connect(dialog.reject)
        return dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted

    def arm_manual_timing_if_new(self):
        record = self.control()
        state = record.state
        if (state and state['kind'] != 'continuous_production' and record._origin_in_this_process
                and not state.get('pressure_origin') and not state.get('timing_interruption')
                and not record.timing_armed):
            record.arm_timing(targets=self.targets(), source='operator_manual')

    def declaration_dialog(self):
        if self.record is None or not self.eligible():
            raise RuntimeError('Stop point acquisition before changing initialization identity')
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Initialization identity')
        layout = QtWidgets.QVBoxLayout(dialog)
        description = QtWidgets.QLabel('Choose the current physical condition before applying pressure.')
        description.setWordWrap(True)
        layout.addWidget(description)
        choices = QtWidgets.QComboBox()
        choices.setObjectName('initializationKind')
        for label, kind in [('Real first liquid-path setup', 'real_first_setup'),
                            ('Existing liquid path: high-pressure simulation', 'existing_path_simulation'),
                            ('Continuous production; earlier identity unknown', 'continuous_production')]:
            choices.addItem(label, ('new', kind))
        layout.addWidget(choices)
        history = QtWidgets.QPushButton('Resume an earlier record…')
        history.setObjectName('initializationHistory')
        history.setToolTip('Use only if the physical liquid path remained continuous. Earlier elapsed timing is not restored.')
        def restore():
            if self.resume_dialog():
                dialog.reject()  # Resume was explicit; do not also create a new identity.
        history.clicked.connect(lambda: self.act(restore))
        layout.addWidget(history)
        confirm = QtWidgets.QCheckBox('I confirm this physical condition and identity.')
        confirm.setObjectName('initializationIdentityConfirm')
        layout.addWidget(confirm)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.setObjectName('initializationIdentityButtons')
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        confirm.toggled.connect(buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setEnabled)
        choices.currentIndexChanged.connect(lambda: confirm.setChecked(False))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        _, identity = choices.currentData()
        if not self.eligible():
            raise RuntimeError('Stop point acquisition before changing initialization identity')
        if identity != 'continuous_production' and not self.pressure_idle():
            raise ValueError('Declare before applying pressure; current targets must be zero. Earlier pressure onset cannot be reconstructed.')
        self.record.begin(identity)

    def resume_dialog(self):
        record = self.control()
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Resume an earlier initialization record')
        layout = QtWidgets.QVBoxLayout(dialog)
        note = QtWidgets.QLabel('Only for an unchanged, continuous liquid path. Earlier elapsed timing will remain unavailable.')
        note.setWordWrap(True)
        layout.addWidget(note)
        records = QtWidgets.QListWidget()
        records.setObjectName('initializationHistoryList')
        layout.addWidget(records)
        labels = {'real_first_setup':'First setup', 'existing_path_simulation':'Existing path simulation',
                  'continuous_production':'Earlier identity unknown'}
        skipped = 0
        candidates = []
        for path in (record.root / 'initializations').glob('*/initialization.json'):
            try:
                state = json.loads(path.read_text(encoding='utf-8'))
                if (not isinstance(state, dict) or state.get('kind') not in labels
                        or not isinstance(state.get('initialization_id'), str) or not state['initialization_id']):
                    raise ValueError('Invalid initialization record')
                if state.get('context') == record.context:
                    candidates.append((path.stat().st_mtime, state))
            except (OSError, ValueError):
                skipped += 1
        for modified, state in sorted(candidates, key=lambda item:item[0], reverse=True):
            identity = state['initialization_id']
            title = f"{labels[state['kind']]} · updated {datetime.fromtimestamp(modified):%m-%d %H:%M} · {identity[-8:]}"
            item = QtWidgets.QListWidgetItem(title, records)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, identity)
            item.setToolTip(identity + ('\nTiming interrupted; previous time cannot be resumed.' if state.get('timing_interruption') else ''))
        details = QtWidgets.QLabel('Select a record to view its identity.' if candidates else 'No matching records.')
        details.setObjectName('initializationHistoryDetails')
        details.setWordWrap(True)
        layout.addWidget(details)
        if skipped:
            layout.addWidget(QtWidgets.QLabel(f'{skipped} unreadable record(s) omitted; originals retained.'))
        confirm = QtWidgets.QCheckBox('Same liquid path, with no refill, cleaning or reconnection.')
        confirm.setObjectName('initializationContinuityConfirm')
        layout.addWidget(confirm)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.setObjectName('initializationHistoryButtons')
        okay = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        okay.setEnabled(False)
        def selected(current, previous):
            confirm.setChecked(False)
            okay.setEnabled(False)
            details.setText(current.toolTip() if current else 'Select a record.')
        records.currentItemChanged.connect(selected)
        confirm.toggled.connect(lambda checked: okay.setEnabled(checked and records.currentItem() is not None))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(610, 390)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return False
        current = records.currentItem()
        if current is None or not confirm.isChecked() or not self.eligible():
            raise ValueError('Select a record and explicitly confirm physical continuity while acquisition is stopped')
        record.resume(current.data(QtCore.Qt.ItemDataRole.UserRole), physical_continuity_confirmed=True)
        return True

    def correction_dialog(self, selected_event=None):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Correct observation — original click is retained')
        form = QtWidgets.QFormLayout(dialog)
        event = QtWidgets.QComboBox()
        for key in sorted(OBSERVATIONS):
            event.addItem({'junction_droplets_started': 'Droplets start at junction',
                           'junction_coalescence_stopped': 'Coalescence stops at junction'}[key], key)
        if selected_event:
            event.setCurrentIndex(event.findData(selected_event))
        action = QtWidgets.QComboBox()
        for label, value in [('Revise observed time', 'revise'), ('Not observed', 'not_observed'),
                             ('Uncertain', 'uncertain'), ('Coalescence resumed', 'coalescence_resumed')]:
            action.addItem(label, value)
        if selected_event and selected_event not in ((self.control().state or {}).get('observations') or {}):
            action.setCurrentIndex(action.findData('not_observed'))
            action.removeItem(0)
            event.setEnabled(False)
            dialog.setWindowTitle('Observation note — no original click recorded')
        form.addRow('Action', action)
        elapsed = QtWidgets.QLineEdit()
        elapsed.setPlaceholderText('Observed seconds since initialization pressure began')
        elapsed.setEnabled(action.currentData() == 'revise')
        action.currentIndexChanged.connect(lambda: elapsed.setEnabled(action.currentData() == 'revise'))
        reason, evidence = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        for name, field in [('Event', event), ('Observed elapsed seconds', elapsed), ('Reason', reason), ('Evidence source', evidence)]:
            form.addRow(name, field)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            if action.currentData() == 'revise':
                self.control().correct(event.currentData(), float(elapsed.text()), reason.text(), evidence.text())
            else:
                self.control().annotate(event.currentData(), action.currentData(), reason.text(), evidence.text())

    def refresh(self):
        self.history.setEnabled(self.record is not None and self.eligible())
        state = self.record.state if self.record else None
        self.declare.setEnabled(self.record is not None and self.eligible())
        timed = bool(state and state.get('pressure_origin'))
        can_time = bool(self.record and (not state or (self.record._origin_in_this_process and not timed
                        and state['kind'] != 'continuous_production' and not state.get('timing_interruption'))))
        self.start_timing.setEnabled(self.record is not None and not self.automatic and can_time and self.eligible()
                                    and not self.record.timing_armed)
        self.start_timing.setText('AUTOMATIC TIMER' if self.automatic else 'TIMER STARTED' if timed
                                 else 'WAITING FOR PRESSURE' if self.record and self.record.timing_armed else 'START LIQUID-PATH TIMER')
        self.start_timing.setToolTip('Automatic template owns the origin.' if self.automatic else
            'Arm before applying pressure. The next accepted nonzero command starts elapsed timing; this button does not apply pressure.')
        for name, button in self.buttons.items():
            recorded = (state.get('observations') or {}).get(name) if state else None
            button.setEnabled(bool(state))
            label = 'DROPLETS START\nAT JUNCTION' if name == 'junction_droplets_started' else 'COALESCENCE STOPS\nAT JUNCTION'
            button.setText(label + (f" · {recorded['observed_elapsed_sec']:.1f} s" if recorded else ''))
            button.setToolTip('Click to record with a valid clock; otherwise open correction / note options. Right-click always opens options. Original events are retained.')
        if state:
            events = 'Observed events saved. Click a recorded event to revise.' if state['observations'] else ''
            labels = {'real_first_setup': 'First liquid-path setup',
                      'existing_path_simulation': 'Existing path: startup simulation',
                      'continuous_production': 'Continuous production'}
            self.status.setToolTip(state['initialization_id'])
            if state.get('observation_notes'):
                note = state['observation_notes'][-1]
                events += ('; ' if events else '') + {'not_observed': 'Not observed', 'uncertain': 'Uncertain', 'coalescence_resumed': 'Coalescence resumed'}[note['status']] + ': ' + self.buttons[note['observation']].text()
            pending = 'Pressure onset could not be saved; elapsed observations are unavailable.' if self.record and self.record.origin_recording_failed else 'Waiting for pressure origin / observation.'
            if not timed and not self.automatic and not self.pressure_idle() and self.record and not self.record.timing_armed:
                pending = 'Pressure already applied; initialization origin is unknown. It cannot be reconstructed from a later click.'
            if self.record and not self.record._origin_in_this_process and not state.get('timing_interruption'):
                pending = 'Resumed identity; elapsed timing from the earlier session is unavailable.'
            self.status.setText(labels.get(state['kind'], 'Unknown initialization') + ' · ' + (events or pending) + (' · Timing interrupted; new live observations disabled.' if state.get('timing_interruption') else ''))
            observations = state.get('observations') or {}
            started = observations.get('junction_droplets_started', {}).get('observed_elapsed_sec')
            stopped = observations.get('junction_coalescence_stopped', {}).get('observed_elapsed_sec')
            if started is not None and stopped is not None and stopped < started:
                self.status.setText(self.status.text() + ' · Check event order: coalescence stop precedes the recorded first droplets. Original values retained.')
        else:
            self.status.setText('No initialization declared. These records do not confirm liquid-path readiness.')
        self._fit_events()
