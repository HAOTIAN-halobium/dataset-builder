"""Pause controls project one coordinator; no pressure or data logic lives here."""
from pathlib import Path
import time
from PySide6 import QtCore, QtWidgets
from ui_module.desktop_run_control_shell import GuardedRunButton, RunCommandState
from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata, target_pressures_from_metadata


class SequencePauseControls(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.service = None
        self.armed = None
        self.buttons = {}
        for kind, label, colour in [('after_point', 'PAUSE AFTER\nPOINT', 'observe'),
                                     ('retake', 'INTERRUPT\n& RETAKE', 'early')]:
            button = GuardedRunButton(label, colour)
            button.setObjectName('sequencePause_' + kind)
            button.clicked.connect(lambda checked=False, key=kind: self.request(key))
            self.buttons[kind] = button
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.recover = QtWidgets.QPushButton('REVIEW PAUSE')
        self.recover.setObjectName('sequencePauseRecover')
        self.recover.clicked.connect(lambda: self.act(self.recovery))
        layout.addWidget(self.recover)
        self.refresh()

    def bind(self, service):
        self.service = service
        self.armed = None
        self.refresh()

    def act(self, action):
        try:
            action()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Sequence pause', str(exc))
        self.refresh()

    def revoke(self):
        self.armed = None

    def request(self, kind):
        if self.service is None or not self.service.eligible():
            self.revoke()
            self.refresh()
            return
        context = self.service.controller.current_step.step_id
        if self.armed is None or self.armed[:2] != (kind, context) or time.monotonic() > self.armed[2]:
            self.armed = (kind, context, time.monotonic() + 5.)
            self.refresh()
            return
        self.revoke()
        service = self.service
        self.act(lambda: service.request(kind))

    def recovery(self):
        service = self.service
        if service is None:
            return
        view = service.view()
        if view.get('restart_recheck_required'):
            service.recheck_after_restart()
            return
        phase = str(view.get('phase') or '')
        if phase == 'requested':
            service.cancel_request()
        elif phase == 'zero_observation':
            if QtWidgets.QMessageBox.question(self, 'Refill preparation',
                    'Have you observed valid zero pressure and confirmed the setup is safe for refill under your operating procedure?') == QtWidgets.QMessageBox.StandardButton.Yes:
                service.confirm_refill()
        elif phase == 'refill_confirmed':
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Select an approved preparation template', '', 'Pressure template (*.json)')
            if not path:
                return
            rows = service.preparation(Path(path))
            configuration = channel_configuration_from_metadata(service.controller.plan.metadata)
            detail_rows = []
            for row in rows:
                targets = target_pressures_from_metadata(row.metadata, configuration,
                    fallback_oil=row.target_oil_mbar, fallback_water=row.target_water_mbar)
                detail_rows.append(f'{row.step_id}: ' + ', '.join(f'{key} {value:g} mbar' for key, value in targets.items())
                    + f'; {row.completion_policy}; {row.condition_duration_sec} s')
            detail = '\n'.join(detail_rows)
            if QtWidgets.QMessageBox.question(self, 'Confirm recovery preparation',
                    'Refill complete? Confirm this approved preparation path:\n' + detail +
                    '\n\nThis stages the path. Run-basis and liquid-path admission remain required.') == QtWidgets.QMessageBox.StandardButton.Yes:
                service.resume(path, approved=True)

    def refresh(self):
        view = self.service.view() if self.service else {}
        current = self.service.controller.current_step if self.service else None
        if (self.armed and (time.monotonic() > self.armed[2] or not view.get('eligible')
                           or current is None or current.step_id != self.armed[1])):
            self.revoke()
        for kind, button in self.buttons.items():
            armed = bool(self.armed and self.armed[0] == kind)
            button.apply_state(RunCommandState('pause.' + kind,
                bool(view.get('eligible') and view.get('phase') != 'requested'),
                'Click again within 5 seconds to confirm.' if armed else
                ('Finish and save this point, then zero before refill.' if kind == 'after_point'
                 else 'Interrupt this attempt. After refill and preparation, retake the full point.')
                if view.get('eligible') else 'Available only during a supported fixed pressure path; scientific groups retain their original restart rules.',
                'armed' if armed else 'none', None))
        labels = {'requested': 'Pause requested after this point is saved.',
                  'closing': 'Closing recordings and checking zero pressure.',
                  'zero_observation': 'Observe zero pressure before confirming refill preparation.',
                  'refill_confirmed': 'Refill confirmed. Choose an approved preparation path to resume.',
                  'continued': 'Recovery staged. Confirm basis and liquid path in Prepare.'}
        phase = str(view.get('phase') or '')
        self.status.setText(view.get('error') or labels.get(phase, ''))
        self.recover.setText('RECHECK\nSAVED PAUSE' if view.get('restart_recheck_required') else
                             'CANCEL\nPAUSE REQUEST' if phase == 'requested' else
                             'CONFIRM REFILL\nPREPARATION' if phase == 'zero_observation' else
                             'SELECT\nRECOVERY PATH')
        self.recover.setVisible(phase in {'requested', 'zero_observation', 'refill_confirmed'} or bool(view.get('restart_recheck_required')))
        self.setVisible(bool(self.status.text()) or not self.recover.isHidden())
