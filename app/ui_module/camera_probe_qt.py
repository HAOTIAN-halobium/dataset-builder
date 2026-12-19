"""Production Camera Probe: COMPONENT parameter catalog, no setting writes."""

from __future__ import annotations

from collections.abc import Callable

from PySide6 import QtCore, QtWidgets

from runtime_module.camera_parameter_catalog import describe_camera_parameters
from ui_module.desktop_ui_controls import ResponsiveColumn, install_responsive_columns
from ui_module.component_source_probe_qt import ComponentSourceProbePanel


class ProductionCameraProbeWorkbench(QtWidgets.QWidget):
    """Read settable camera parameters and ranges from COMPONENT documentation/readback."""

    reportReady = QtCore.Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._adapter_id = ""
        self._live_source_getter: Callable[[], object | None] | None = None
        self.setObjectName("workflowPage")
        self.setProperty("shellFormSurface", True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        heading = QtWidgets.QLabel("Camera Probe")
        heading.setObjectName("productTitle")
        self.status = QtWidgets.QLabel("NOT BOUND")
        self.status.setObjectName("statusWarning")
        self.lead = QtWidgets.QLabel(
            "Inspect available camera settings and their documented or reported limits."
        )
        self.lead.setObjectName("pageLead")
        self.lead.setWordWrap(True)
        self.probe_button = QtWidgets.QPushButton("Read camera capabilities")
        self.probe_button.setObjectName("primaryCommand")
        self.probe_button.clicked.connect(self._probe)
        self.table = QtWidgets.QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            (
                "Parameter",
                "Writable",
                "Current",
                "Min",
                "Max",
                "Unit",
                "COMPONENT command",
                "Provenance",
            )
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.table.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.NoSelection
        )
        self.table.setWordWrap(True)
        install_responsive_columns(
            self.table,
            (
                ResponsiveColumn("content", minimum=110, maximum=180),
                ResponsiveColumn("compact", minimum=70, maximum=100),
                ResponsiveColumn("content", minimum=80, maximum=140),
                ResponsiveColumn("content", minimum=70, maximum=120),
                ResponsiveColumn("detail", minimum=90, weight=2),
                ResponsiveColumn("compact", minimum=50, maximum=80),
                ResponsiveColumn("compact", minimum=70, maximum=110),
                ResponsiveColumn("content", minimum=110, maximum=180),
            ),
        )
        self.detail = QtWidgets.QLabel("No catalog has been read.")
        self.detail.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(self.status)
        layout.addWidget(self.lead)
        layout.addWidget(self.probe_button)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.detail)
        self.probe_button.setEnabled(False)
        # Keep device queries and file inspection in separate, explicit contexts.
        device_page = QtWidgets.QWidget()
        device_layout = QtWidgets.QVBoxLayout(device_page)
        while layout.count() > 1:
            item = layout.takeAt(1)
            device_layout.addWidget(item.widget(), 1 if item.widget() is self.table else 0)
        self.tabs = QtWidgets.QTabWidget()
        self.component_probe = ComponentSourceProbePanel('Camera Probe')
        self.component_probe.reportReady.connect(self.reportReady.emit)
        self.tabs.addTab(self.component_probe, 'COMPONENT files')
        self.tabs.addTab(device_page, 'Device capabilities')
        layout.addWidget(self.tabs, 1)

    def bind(
        self,
        *,
        adapter_id: str,
        live_source_getter: Callable[[], object | None] | None = None,
    ) -> None:
        self._adapter_id = str(adapter_id or "").strip()
        self._live_source_getter = live_source_getter
        if self._adapter_id:
            self.status.setText(f"BOUND · {self._adapter_id}")
            self.status.setObjectName("statusGood")
            self.probe_button.setEnabled(True)
            self.detail.setText(
                "Probe the bound camera object. A new vendor COMPONENT does not need a "
                "hand-written catalog here. Settings are not written."
            )
        else:
            self.status.setText("NOT BOUND")
            self.status.setObjectName("statusWarning")
            self.probe_button.setEnabled(False)
            self.detail.setText("Discover a camera adapter before probing.")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    @QtCore.Slot()
    def _probe(self) -> None:
        try:
            self._read_catalog()
        except Exception as exc:
            self.table.setRowCount(0)
            self.detail.setText(f'Camera inspection failed: {exc}')
            self.reportReady.emit({'tool': 'Camera Probe', 'status': 'Failed',
                                  'adapter_id': self._adapter_id, 'error': str(exc)})

    def _read_catalog(self) -> None:
        if not self._adapter_id:
            self.detail.setText("Blocked: no camera adapter is bound.")
            return
        source = self._live_source_getter() if self._live_source_getter is not None else None
        origin = "component_documented"
        if source is not None:
            origin = "component_readback"
        rows = describe_camera_parameters(self._adapter_id, source=source)
        from dataclasses import asdict
        self.reportReady.emit({'tool': 'Camera Probe', 'status': 'Read' if rows else 'No capabilities reported',
            'adapter_id': self._adapter_id, 'parameters': [asdict(row) for row in rows]})
        self.table.setRowCount(len(rows))
        for index, record in enumerate(rows):
            values = (
                record.label,
                "yes" if record.writable else "no",
                record.current,
                record.minimum,
                record.maximum,
                record.unit,
                record.command or "—",
                record.provenance,
            )
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(index, column, item)
        if source is not None:
            live = "bound camera object"
            origin = "introspected"
        else:
            live = "adapter id only · no COMPONENT object"
            origin = "observed"
        self.detail.setText(
            f"Read {len(rows)} parameter(s) from {self._adapter_id} · {live} · {origin}."
        )


__all__ = ["ProductionCameraProbeWorkbench"]
