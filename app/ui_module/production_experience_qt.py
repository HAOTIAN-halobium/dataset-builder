"""System Settings editor sharing the production label vocabulary."""
import json
from PySide6 import QtWidgets
from config import Config
from automation_module.production_experience import load, validate, selector_config, SETTINGS_KEY


class ProductionExperiencePage(QtWidgets.QWidget):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.base = Config.DROPLET_GENERATION_STATE_SELECTOR
        self.document = load(settings, self.base)
        box = QtWidgets.QVBoxLayout(self)
        note = QtWidgets.QLabel('Rules apply to production points. Automatic labels do not replace manual labels. '
            'If the selected algorithm does not support a matched feature, measurement stops; video and pressure recording continue. '
            'Changes apply to the next Live session.')
        note.setWordWrap(True)
        box.addWidget(note)
        self.table = QtWidgets.QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(['Enabled', 'Rule ID', 'Condition', 'Oil', 'Water', 'Feature label', 'Fallback duration (s)'])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeaderItem(6).setToolTip('Used only when the template has no fixed duration.')
        box.addWidget(self.table)
        row = QtWidgets.QHBoxLayout()
        for text, action in [('Add rule', self.add_rule), ('Remove selected', self.remove_rule),
                             ('Add custom label…', self.add_label), ('Save rules', self.save)]:
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(action)
            row.addWidget(button)
        box.addLayout(row)
        self.feedback = QtWidgets.QLabel('Equal-pressure rules require Oil and Water targets above zero. Rules do not apply during preparation.')
        self.feedback.setWordWrap(True)
        box.addWidget(self.feedback)
        for rule in self.document['rules']:
            self.add_rule(rule)

    def labels(self):
        return selector_config(self.base, self.document)['states']

    def add_rule(self, rule=None):
        rule = rule if isinstance(rule, dict) else {'id': f'rule_{self.table.rowCount()+1}', 'enabled': False, 'match': 'equal_positive', 'targets': {}, 'label': ''}
        n = self.table.rowCount()
        self.table.insertRow(n)
        check = QtWidgets.QCheckBox()
        check.setChecked(rule.get('enabled', False))
        self.table.setCellWidget(n, 0, check)
        self.table.setItem(n, 1, QtWidgets.QTableWidgetItem(rule['id']))
        condition = QtWidgets.QComboBox()
        condition.addItem('Positive Oil = Water', 'equal_positive')
        condition.addItem('Exact Oil / Water targets', 'exact_targets')
        condition.setCurrentIndex(max(0, condition.findData(rule['match'])))
        self.table.setCellWidget(n, 2, condition)
        for col, key in [(3, 'oil'), (4, 'water')]:
            self.table.setItem(n, col, QtWidgets.QTableWidgetItem(str(rule.get('targets', {}).get(key, ''))))
        labels = QtWidgets.QComboBox()
        for label in self.labels():
            if label.get('enabled', True):
                labels.addItem(label['display_name_zh'], label['state_id'])
        labels.setCurrentIndex(max(0, labels.findData(rule['label'])))
        self.table.setCellWidget(n, 5, labels)
        self.table.setItem(n, 6, QtWidgets.QTableWidgetItem(str(rule.get('observation_duration_sec') or '')))

    def combo(self, row, column):
        value = self.table.cellWidget(row, column)
        assert isinstance(value, QtWidgets.QComboBox)
        return value

    def text(self, row, column):
        value = self.table.item(row, column)
        assert value is not None
        return value.text()

    def enabled(self, row):
        value = self.table.cellWidget(row, 0)
        assert isinstance(value, QtWidgets.QCheckBox)
        return value.isChecked()

    def remove_rule(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def add_label(self):
        ident, ok = QtWidgets.QInputDialog.getText(self, 'Custom feature', 'Stable ID (lowercase letters, digits, underscores)')
        if not ok:
            return
        name, ok = QtWidgets.QInputDialog.getText(self, 'Custom feature', 'Display name')
        if not ok:
            return
        candidate = dict(self.document)
        candidate['custom_labels'] = [*self.document['custom_labels'], {'state_id': ident.strip(),
            'display_name_zh': name.strip(), 'short_alias': ident.strip(), 'enabled': True,
            'display_order': max(x.get('display_order', 0) for x in self.labels()) + 10,
            'mapping': {'kind': 'unselected'}}]
        try:
            selector_config(self.base, candidate)
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self.document = candidate
        for row in range(self.table.rowCount()):
            self.combo(row, 5).addItem(name.strip(), ident.strip())
        self.feedback.setText('Label added. Save rules to use it in the next session. Algorithm support is configured separately.')

    def save(self):
        try:
            rules = []
            for row in range(self.table.rowCount()):
                kind = self.combo(row, 2).currentData()
                seconds = self.text(row, 6).strip()
                rules.append({'id': self.text(row, 1).strip(),
                    'enabled': self.enabled(row), 'match': kind,
                    'label': self.combo(row, 5).currentData(),
                    'targets': {key: float(self.text(row, col)) for col, key in [(3, 'oil'), (4, 'water')]} if kind == 'exact_targets' else {},
                    'observation_duration_sec': float(seconds) if seconds else None})
            self.document = validate({**self.document, 'rules': rules}, self.base)
            self.settings.setValue(SETTINGS_KEY, json.dumps(self.document, ensure_ascii=False))
            self.settings.sync()
            if self.settings.status() != self.settings.Status.NoError:
                raise OSError('Settings could not be saved')
            self.feedback.setText('Saved for the next Live session. The current session is unchanged.')
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
