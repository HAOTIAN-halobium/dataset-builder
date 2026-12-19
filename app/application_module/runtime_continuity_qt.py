"""Power notifications and production heartbeat at the single Qt owner boundary."""
from __future__ import annotations

import time
from ctypes import wintypes
from PySide6 import QtCore, QtWidgets
from runtime_module.runtime_continuity import RuntimeContinuity, WindowsWakeRequest


class RuntimeContinuityQt(QtCore.QObject, QtCore.QAbstractNativeEventFilter):
    def __init__(self, host):
        QtCore.QObject.__init__(self, host)
        QtCore.QAbstractNativeEventFilter.__init__(self)
        self.host = host
        self.monitor = RuntimeContinuity()
        self.wake = WindowsWakeRequest()
        self.handled = False
        self._checking = False
        self._was_active = False
        self._last_power_poll = 0.0
        self.power_label = QtWidgets.QLabel(host.shell.run_page)
        self.power_label.setObjectName('runtimePowerStatus')
        host.shell.statusBar().insertPermanentWidget(0, self.power_label)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            app.installNativeEventFilter(self)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.checkpoint)
        self.timer.start()

    def active(self):
        return bool(self.host.production_service.assembled or self.host.cleaning_session.active)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in {b'windows_generic_MSG', b'windows_dispatcher_MSG'}:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x218 and msg.wParam in {4, 7, 18} and self.active():
                self.monitor.interrupt('Windows suspend/resume notification')
        return False, 0

    def eventFilter(self, watched, event):
        if event.type() in {QtCore.QEvent.Type.KeyPress, QtCore.QEvent.Type.MouseButtonPress}:
            self.checkpoint()
        return False

    def checkpoint(self):
        if self._checking:
            return not self.monitor.reason
        self._checking = True
        try:
            active = self.active()
            if not active and self._was_active and not self.host.production_service.owns_resources:
                self.monitor.reset_after_release()
                self.handled = False
            self._was_active = active
            self.wake.set_active(active or self.host.production_service.owns_resources)
            healthy = self.monitor.heartbeat(active)
            if not healthy and not self.handled:
                self.handled = True
                self.host.live_pressure_panel.enabled = False
                self.host.cleaning_page.manual_enabled = False
                errors = []
                if self.host.production_service.assembled:
                    try:
                        self.host.production_service.interrupt_runtime(self.monitor.reason)
                    except Exception as exc:
                        errors.append(f'Live: {type(exc).__name__}: {exc}')
                if self.host.cleaning_session.active:
                    self.host.cleaning_run.recovery_blocked_reason = self.monitor.reason
                    try:
                        self.host.cleaning_run.stop(self.monitor.reason, fault=True)
                    except Exception as exc:
                        errors.append(f'Cleaning: {type(exc).__name__}: {exc}')
                trace = getattr(self.host.frontend, 'run_trace', None)
                if trace is not None:
                    try:
                        bridge = self.host.trace_bridge
                        trace.event('runtime', 'continuity_interrupted',
                                    activity_id=bridge.live_id if bridge else '',
                                    reason=self.monitor.reason, gap_sec=self.monitor.gap_sec,
                                    cleanup_errors=errors)
                    except Exception:
                        # Pressure stop above is independent of the evidence sink.
                        import logging
                        logging.getLogger(__name__).exception('Continuity evidence unavailable')
                if errors:
                    self.host.shell.run_page.console.set_feedback('; '.join(errors), failed=True)
            try:
                self._render_status(active)
            except Exception:
                # A broken status widget must not block pressure polling or Exit.
                if not getattr(self, '_display_error_reported', False):
                    self._display_error_reported = True
                    import logging
                    logging.getLogger(__name__).exception('Runtime safety display failed')
            return healthy
        finally:
            self._checking = False

    def _render_status(self, active):
        if time.monotonic() - self._last_power_poll >= 1.0:
            self._last_power_poll = time.monotonic()
            source = self.wake.power_source()
            self.power_label.setText(('AC' if source.startswith('External') else 'BATTERY / UNKNOWN') +
                                     (' · AWAKE REQUESTED' if self.wake.active else ' · CHECK POWER'))
            self.power_label.setToolTip(source + ' · ' + self.wake.status)
            self.power_label.setVisible(active)
        if self.monitor.reason:
            shell = self.host.shell
            shell.fault_status.setText('RUN INTERRUPTED · zero / release and prepare again')
            if shell.fault_status.objectName() != 'statusDanger':
                shell.fault_status.setObjectName('statusDanger')
                shell.style().unpolish(shell.fault_status)
                shell.style().polish(shell.fault_status)
            page = shell.run_page
            page.observation_strip.ready_clock.setText('READY  —')
            page.observation_strip.command_clock.setText('COND C  —')
            page.phase_name.setText('Run interrupted')
            page.phase_state.setText('Scientific timing stopped')
            page.completion_detail.setText('Zero / release, then prepare again')
            page.console.confirm_step.setEnabled(False)
            page.console.sequence_next_label.setText('INTERRUPTED · automatic continuation cancelled')
            if self.host.production_service.interruption_reason:
                shell.presentation_status.setText('LIVE VIEW · interrupted')

    def close(self):
        self.timer.stop()
        self.wake.set_active(False)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
            app.removeNativeEventFilter(self)
