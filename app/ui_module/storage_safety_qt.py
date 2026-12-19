"""Safety & Storage settings; engineering limits, no hardware actions."""
from PySide6 import QtCore, QtWidgets
from runtime_module.storage_protection import StorageLimits


class StorageSafetyPanel(QtWidgets.QScrollArea):
    def __init__(self, guard, busy_reason, recover, parent=None):
        super().__init__(parent)
        self.guard, self.busy_reason, self.recover = guard, busy_reason, recover
        self.setObjectName('storageSafetyPanel')
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        body = QtWidgets.QWidget()
        body.setProperty('shellFormSurface', True)
        self.setWidget(body)
        box = QtWidgets.QVBoxLayout(body)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(12)
        title = QtWidgets.QLabel('SAFETY & STORAGE')
        title.setObjectName('sectionTitle')
        box.addWidget(title)
        for text in (
            'Set the minimum free disk space for recording.',
            'Below the recording limit, new recordings are blocked. Below the stop limit, acquisition stops and zero-pressure observation begins. Resume requires your action.',
        ):
            label = QtWidgets.QLabel(text); label.setWordWrap(True); box.addWidget(label)
        self.fields = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.fields)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.warning = QtWidgets.QDoubleSpinBox(); self.stop = QtWidgets.QDoubleSpinBox()
        for field in (self.warning, self.stop):
            field.setRange(.01, 1000000); field.setDecimals(2); field.setSuffix(' GiB')
        self.interval = QtWidgets.QDoubleSpinBox()
        for field in (self.warning, self.stop, self.interval):
            field.setMinimumWidth(150)
            field.setMaximumWidth(240)
        self.interval.setRange(.1, 2.); self.interval.setDecimals(1); self.interval.setSuffix(' s')
        self.warning.setValue(guard.limits.warning_gib); self.stop.setValue(guard.limits.stop_gib)
        self.interval.setValue(guard.limits.check_sec)
        form.addRow('Minimum space to start recording', self.warning)
        form.addRow('Stop below', self.stop)
        form.addRow('Check interval', self.interval)
        box.addWidget(self.fields)
        self.apply = QtWidgets.QPushButton('Apply storage limits')
        self.apply.setObjectName('storageApply')
        self.apply.clicked.connect(self._save)
        box.addWidget(self.apply, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        note = QtWidgets.QLabel('Applies to the next Live session. Finish device operations or analysis before changing these settings.')
        note.setWordWrap(True); box.addWidget(note)
        self.capacity = QtWidgets.QLabel('Free space has not been checked yet.')
        self.capacity.setWordWrap(True); self.capacity.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        box.addWidget(self.capacity)
        self.recovery = QtWidgets.QLabel()
        self.recovery.setWordWrap(True); self.recovery.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.recovery.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.recovery)
        self.reviewed = QtWidgets.QCheckBox('I have checked the interrupted run files')
        box.addWidget(self.reviewed)
        review_note = self.review_note = QtWidgets.QLabel('Check the saved files before continuing. An interrupted point remains incomplete.')
        review_note.setWordWrap(True)
        box.addWidget(review_note)
        self.retry = QtWidgets.QPushButton('Retry saving and confirm review')
        self.retry.setObjectName('storageRecovery')
        self.retry.clicked.connect(self._recover)
        box.addWidget(self.retry, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.details_toggle = QtWidgets.QPushButton('Show details')
        self.details_toggle.setCheckable(True)
        box.addWidget(self.details_toggle, alignment=QtCore.Qt.AlignmentFlag.AlignLeft)
        self.details = QtWidgets.QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.hide()
        self.details_toggle.toggled.connect(self.details.setVisible)
        self.details_toggle.toggled.connect(lambda shown: self.details_toggle.setText(
            'Hide details' if shown else 'Show details'))
        box.addWidget(self.details)
        self.feedback = QtWidgets.QLabel(); self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(QtCore.Qt.TextFormat.PlainText); box.addWidget(self.feedback)
        box.addStretch(1)
        self.reviewed.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self):
        reason = self.busy_reason()
        self.fields.setEnabled(not reason); self.apply.setEnabled(not reason)
        self.apply.setToolTip(reason or 'Save for the next Live session')
        self.reviewed.setEnabled(not reason and self.guard.pending)
        self.retry.setEnabled(not reason and self.guard.pending and self.reviewed.isChecked())
        self.retry.setToolTip(reason or 'Retry saving and confirm that you checked the files. This does not restart acquisition.')
        samples = self.guard.samples
        text = '\n'.join(f"{s['path']}: {s['free_gib']:.2f} GiB free" for s in samples)
        self.capacity.setText(('Last checked free space: ' + ', '.join(f"{s['free_gib']:.2f} GiB" for s in samples)) if text else 'Free space has not been checked yet.')
        record = self.guard.record
        detail = record.get('reason') or ('Previous session did not close normally.' if self.guard.pending else 'No pending storage recovery.')
        self.recovery.setText(('Action needed: ' + detail if self.guard.pending else 'No storage recovery needed.') +
                              ('\nSaving failed: ' + self.guard.error if self.guard.error else ''))
        for widget in (self.reviewed, self.review_note, self.retry):
            widget.setVisible(bool(self.guard.pending))
        self.details.setText('Recovery record: ' + str(self.guard.path) + '\n' + text +
            '\nFree space is checked again before recording or recovery. Available space does not predict recording duration.' +
            '\nEach retry attempts to save pending records once.')

    def _save(self):
        try:
            reason = self.busy_reason()
            if reason: raise RuntimeError(reason)
            self.guard.save_limits(StorageLimits(self.warning.value(), self.stop.value(), self.interval.value()))
            self.feedback.setText('Storage limits saved. They apply to the next Live session.')
        except (OSError, ValueError, RuntimeError) as exc:
            self.feedback.setText(str(exc))
        self.refresh()

    def _recover(self):
        try:
            reason = self.busy_reason()
            if reason or not self.reviewed.isChecked(): raise RuntimeError(reason or 'Review the retained evidence first')
            self.recover()
            self.reviewed.setChecked(False)
            self.feedback.setText('Review confirmed. Acquisition has not restarted.')
        except (OSError, ValueError, RuntimeError) as exc:
            self.feedback.setText(str(exc))
        self.refresh()
