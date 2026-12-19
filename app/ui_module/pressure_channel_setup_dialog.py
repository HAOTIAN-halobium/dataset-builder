from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from automation_module.sequences.pressure_channel_configuration import (
    MAX_PRESSURE_CHANNELS,
    MIN_PRESSURE_CHANNELS,
    PressureChannelConfiguration,
    PressureChannelDefinition,
    configuration_with_count,
    validate_channel_configuration,
)
from ui_module.desktop_ui_controls import (
    FiniteIntCombo,
    ResponsiveColumn,
    install_responsive_columns,
)


class PressureChannelSetupDialog(QtWidgets.QDialog):
    """Edit the reusable 1--4 channel authoring profile."""

    def __init__(
        self,
        configuration: PressureChannelConfiguration,
        parent: QtWidgets.QWidget | None = None,
        *,
        structure_locked: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pressure channel setup")
        self.setModal(True)
        self.resize(650, 340)
        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            "Define one to four logical pressure channels for this workflow. "
            "Physical pump-channel mapping and installed-adapter capability are "
            "confirmed separately during run admission."
        )
        intro.setWordWrap(True)
        if structure_locked:
            intro.setText("Channel structure is locked. You can edit display names, colours and the profile name. Create a new template to change the channels.")
        layout.addWidget(intro)

        header = QtWidgets.QFormLayout()
        self.profile_name = QtWidgets.QLineEdit(configuration.profile_name)
        self.channel_count = FiniteIntCombo()
        self.channel_count.setRange(MIN_PRESSURE_CHANNELS, MAX_PRESSURE_CHANNELS)
        self.channel_count.setValue(len(configuration.channels))
        self.channel_count.setEnabled(not structure_locked)
        header.addRow("Profile name", self.profile_name)
        header.addRow("Pressure channels", self.channel_count)
        layout.addLayout(header)

        self.table = QtWidgets.QTableWidget(MAX_PRESSURE_CHANNELS, 4)
        self.table.setHorizontalHeaderLabels(
            ["Channel ID", "Display name", "Colour", "Pump runtime role"]
        )
        self.table_columns = install_responsive_columns(
            self.table,
            (
                ResponsiveColumn("content", minimum=100, maximum=180),
                ResponsiveColumn("elastic", minimum=130, weight=2),
                ResponsiveColumn("content", minimum=105, maximum=150),
                ResponsiveColumn("elastic", minimum=150, weight=2),
            ),
        )
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table)
        seed = list(configuration.channels)
        defaults = list(configuration_with_count(MAX_PRESSURE_CHANNELS).channels)
        for row in range(MAX_PRESSURE_CHANNELS):
            channel = seed[row] if row < len(seed) else defaults[row]
            self.table.setItem(row, 0, QtWidgets.QTableWidgetItem(channel.channel_id))
            if structure_locked:
                self.table.item(row, 0).setFlags(self.table.item(row, 0).flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 1, QtWidgets.QTableWidgetItem(channel.display_name))
            colour = QtWidgets.QPushButton(channel.color)
            colour.setProperty("channelColour", channel.color)
            colour.clicked.connect(
                lambda _checked=False, button=colour: self._pick_colour(button)
            )
            self._style_colour_button(colour)
            self.table.setCellWidget(row, 2, colour)
            role = QtWidgets.QComboBox()
            role.addItem("Authoring only", "")
            role.addItem("Oil logical role", "oil")
            role.addItem("Water logical role", "water")
            role.setCurrentIndex(max(0, role.findData(channel.runtime_role)))
            role.setEnabled(not structure_locked)
            self.table.setCellWidget(row, 3, role)
        self.channel_count.valueChanged.connect(self._update_row_visibility)
        self._update_row_visibility()

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_colour(self, button: QtWidgets.QPushButton) -> None:
        current = QtGui.QColor(str(button.property("channelColour") or "#808080"))
        selected = QtWidgets.QColorDialog.getColor(current, self, "Channel colour")
        if not selected.isValid():
            return
        button.setProperty("channelColour", selected.name())
        button.setText(selected.name())
        self._style_colour_button(button)

    @staticmethod
    def _style_colour_button(button: QtWidgets.QPushButton) -> None:
        colour = str(button.property("channelColour") or "#808080")
        button.setStyleSheet(f"border-left: 16px solid {colour};")

    def _update_row_visibility(self) -> None:
        count = self.channel_count.value()
        for row in range(MAX_PRESSURE_CHANNELS):
            self.table.setRowHidden(row, row >= count)

    def configuration(self) -> PressureChannelConfiguration:
        channels: list[PressureChannelDefinition] = []
        for row in range(self.channel_count.value()):
            channel_id_item = self.table.item(row, 0)
            display_name_item = self.table.item(row, 1)
            colour = self.table.cellWidget(row, 2)
            role = self.table.cellWidget(row, 3)
            assert isinstance(colour, QtWidgets.QPushButton)
            assert isinstance(role, QtWidgets.QComboBox)
            channels.append(
                PressureChannelDefinition(
                    channel_id=str(channel_id_item.text() if channel_id_item else "")
                    .strip()
                    .lower(),
                    display_name=str(
                        display_name_item.text() if display_name_item else ""
                    ).strip(),
                    color=str(colour.property("channelColour") or "").lower(),
                    runtime_role=str(role.currentData() or ""),
                )
            )
        result = PressureChannelConfiguration(
            tuple(channels), profile_name=self.profile_name.text().strip()
        )
        validate_channel_configuration(result)
        return result

    def _accept_if_valid(self) -> None:
        try:
            self.configuration()
        except (TypeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Invalid channel setup", str(exc))
            return
        self.accept()


__all__ = ["PressureChannelSetupDialog"]
