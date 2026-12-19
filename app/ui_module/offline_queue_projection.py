"""Incremental queue presentation; no ownership of processing or admission."""
from pathlib import Path
from PySide6 import QtCore, QtWidgets


class OfflineQueueProjection:
    def __init__(self, table: QtWidgets.QTableWidget):
        self.table = table
        self._rows = ()

    def update(self, rows, *, running: bool) -> bool:
        checkable = not running and not any(row['attempts'] for row in rows)
        signatures = tuple((row['item_key'], row['source_path'], row['sequence'],
                            row['point_id'], row['state'], row['attempts'], row['error'] or row.get('result_detail', ''),
                            checkable or (not running and row['state'] in {'pending', 'needs_calibration'})) for row in rows)
        if signatures == self._rows:
            return False
        table = self.table
        header = table.horizontalHeader()
        content_columns = [column for column in range(table.columnCount())
                           if header.sectionResizeMode(column) == QtWidgets.QHeaderView.ResizeMode.ResizeToContents]
        updates_enabled = table.updatesEnabled()
        previous_key = (table.item(table.currentRow(), 0).data(QtCore.Qt.ItemDataRole.UserRole)
                        if table.currentRow() >= 0 and table.item(table.currentRow(), 0) else None)
        with QtCore.QSignalBlocker(table):
            table.setUpdatesEnabled(False)
            try:
                # Replacing each item otherwise triggers repeated full-column
                # measurement. Restore the existing sizing policy after the batch.
                for column in content_columns:
                    header.setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.Interactive)
                if table.rowCount() != len(rows):
                    table.setRowCount(len(rows))
                for index, signature in enumerate(signatures):
                    if index < len(self._rows) and signature == self._rows[index]:
                        continue
                    key, source, sequence, point, state, attempts, error, can_select = signature
                    flags = QtCore.Qt.ItemFlag.ItemIsEnabled | QtCore.Qt.ItemFlag.ItemIsSelectable
                    if index < len(self._rows) and signature[:-1] == self._rows[index][:-1]:
                        table.item(index, 0).setFlags(flags | QtCore.Qt.ItemFlag.ItemIsUserCheckable if can_select else flags)
                        continue
                    use = QtWidgets.QTableWidgetItem()
                    use.setFlags(flags | QtCore.Qt.ItemFlag.ItemIsUserCheckable if can_select else flags)
                    use.setData(QtCore.Qt.ItemDataRole.UserRole, key)
                    use.setCheckState(QtCore.Qt.CheckState.Unchecked if state == 'skipped' else QtCore.Qt.CheckState.Checked)
                    table.setItem(index, 0, use)
                    identity = point or 'Legacy · ' + Path(source).name
                    display = {'passed': 'Completed', 'running': 'Processing', 'pending': 'Pending',
                               'needs_calibration': 'Awaiting calibration', 'failed': 'Failed', 'stopped': 'Stopped', 'skipped': 'Not selected / skipped'}
                    for column, value in enumerate((sequence, identity, state, attempts, error), 1):
                        item = QtWidgets.QTableWidgetItem(display.get(str(value), str(value)) if column == 3 else str(value))
                        if column == 3:
                            item.setData(QtCore.Qt.ItemDataRole.UserRole, state)
                        item.setFlags(flags)
                        item.setToolTip(key + '\n' + source)
                        table.setItem(index, column, item)
                if previous_key is not None:
                    selected = next((i for i, row in enumerate(signatures) if row[0] == previous_key), None)
                    if selected is None:
                        table.clearSelection()
                        table.setCurrentItem(None)
                    elif selected != table.currentRow():
                        table.selectRow(selected)
                self._rows = signatures
            finally:
                for column in content_columns:
                    header.setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
                table.setUpdatesEnabled(updates_enabled)
        return True
