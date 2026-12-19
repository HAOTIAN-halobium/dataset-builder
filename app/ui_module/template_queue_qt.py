"""Run-local queue authoring; no device or execution calls."""
from pathlib import Path
from PySide6 import QtWidgets, QtCore
from application_module.pressure_template_queue import PressureTemplateQueue


class _QueueTable(QtWidgets.QTableWidget):
    def fit_names(self):
        width = max(40, self.columnWidth(0) - 16)
        metrics = self.fontMetrics()
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is None:
                continue
            name = Path(item.data(QtCore.Qt.ItemDataRole.UserRole)).name
            lines, line = [], ''
            for char in name:
                if line and metrics.horizontalAdvance(line + char) > width:
                    lines.append(line)
                    line = ''
                line += char
            item.setText('\n'.join(lines + [line]))
        self.resizeRowsToContents()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_names()


def choose_template_queue(parent, start):
    dialog = QtWidgets.QDialog(parent)
    dialog.setObjectName('templateQueueDialog')
    dialog.setWindowTitle('Pressure template queue')
    dialog.resize(960, 520)
    layout = QtWidgets.QVBoxLayout(dialog)
    note = QtWidgets.QLabel('The program runs each template separately, in this order. No merged template is created.\n'
        'Automatic liquid-path setup belongs only to the first template. Choose continuous or manual handoff for each later template. '
        'Templates with an operator-confirmed endpoint must be last. '
        'Cleaning/refill interrupts history and requires End Live and new Prepare.')
    note.setWordWrap(True)
    layout.addWidget(note)
    table = _QueueTable(0, 2)
    table.setObjectName('templateQueueEntries')
    table.setHorizontalHeaderLabels(['Template', 'Start / handoff'])
    table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
    table.setWordWrap(True)
    table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
    table.horizontalHeader().sectionResized.connect(table.fit_names)
    layout.addWidget(table)
    details = QtWidgets.QPlainTextEdit('Select a template to see its full path. The first template uses the normal start controls.')
    details.setObjectName('templateQueuePath')
    details.setReadOnly(True)
    details.setMaximumHeight(90)
    from PySide6 import QtGui
    details.setWordWrapMode(QtGui.QTextOption.WrapMode.WrapAnywhere)
    layout.addWidget(details)
    row = QtWidgets.QHBoxLayout()
    layout.addLayout(row)
    def item_at(row):
        item = table.item(row, 0)
        assert item is not None
        return item
    def mode_at(row):
        mode = table.cellWidget(row, 1)
        assert isinstance(mode, QtWidgets.QComboBox)
        return mode
    def refresh():
        for i in range(table.rowCount()):
            mode = mode_at(i)
            mode.setItemText(0, 'Start first template' if i == 0 else 'Wait for confirmation')
            mode.setItemText(1, 'Start first template' if i == 0 else 'Continue automatically')
            mode.setEnabled(i > 0)
            mode.setToolTip('Use the normal start controls for the first template.' if i == 0 else
                'After the previous template completes and saves: wait for your confirmation, or continue automatically.')
        table.fit_names()
        selected = table.currentRow()
        details.setPlainText(str(item_at(selected).data(QtCore.Qt.ItemDataRole.UserRole)) if selected >= 0 else
            'Select a template to see its full path. The first template uses the normal start controls.')
    table.itemSelectionChanged.connect(refresh)
    def add():
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(dialog, 'Add templates in order', start, 'Pressure JSON (*.json)')
        for path in paths:
            i = table.rowCount()
            table.insertRow(i)
            item = QtWidgets.QTableWidgetItem(Path(path).name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            table.setItem(i, 0, item)
            mode = QtWidgets.QComboBox()
            mode.addItem('Wait for confirmation', 'manual')
            mode.addItem('Continue automatically', 'continuous')
            mode.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
            mode.setMinimumWidth(mode.sizeHint().width())
            table.setCellWidget(i, 1, mode)
        refresh()
    def remove():
        if table.currentRow() >= 0:
            with QtCore.QSignalBlocker(table):
                table.removeRow(table.currentRow())
            refresh()
    def move(delta):
        i, j = table.currentRow(), table.currentRow() + delta
        if i < 0 or j < 0 or j >= table.rowCount():
            return
        a, b = item_at(i).data(QtCore.Qt.ItemDataRole.UserRole), item_at(j).data(QtCore.Qt.ItemDataRole.UserRole)
        ai, bi = mode_at(i).currentIndex(), mode_at(j).currentIndex()
        for index, path in ((i, b), (j, a)):
            item_at(index).setText(Path(path).name)
            item_at(index).setData(QtCore.Qt.ItemDataRole.UserRole, path)
            item_at(index).setToolTip(path)
        mode_at(i).setCurrentIndex(bi)
        mode_at(j).setCurrentIndex(ai)
        table.setCurrentCell(j, 0)
        refresh()
    for title, callback in [('Add…', add), ('Remove', remove), ('Up', lambda: move(-1)), ('Down', lambda: move(1))]:
        button = QtWidgets.QPushButton(title)
        if title=='Add…':button.setObjectName('templateQueueAdd')
        button.clicked.connect(callback)
        row.addWidget(button)
    status = QtWidgets.QLabel()
    status.setWordWrap(True)
    layout.addWidget(status)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText('Confirm queue and load first template')
    buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setObjectName('templateQueueConfirm')
    layout.addWidget(buttons)
    result = []
    def accept():
        try:
            paths=[item_at(i).data(QtCore.Qt.ItemDataRole.UserRole) for i in range(table.rowCount())]
            if not paths:raise ValueError('Add at least one template')
            PressureTemplateQueue.validate_endpoint_order(paths)
            result.append(dict(paths=paths,handoffs=[mode_at(i).currentData() for i in range(1,table.rowCount())]))
            dialog.accept()
        except Exception as exc:
            status.setText(str(exc))
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    return result[0] if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted else ''
