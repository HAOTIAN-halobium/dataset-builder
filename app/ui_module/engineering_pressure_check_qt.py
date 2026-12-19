"""Production Diagnostics host for one explicitly bound pressure check."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6 import QtCore, QtWidgets

from application_module.engineering_pressure_check import (
    EngineeringPressureCheckSession,
)
from runtime_module.diagnostics_readonly_projection import build_evidence_index
from ui_module.chip_cleaner_qt import (
    TOOL_IDS,
    TOOL_LABELS,
    TOOL_REASONS,
    TOOL_STATUSES,
    TOOL_SUMMARIES,
    TOOL_SYMBOLS,
    EvidenceHistoryReadOnlyPage,
    InstrumentToolEntry,
    InstrumentToolTrack,
    RuntimeHealthReadOnlyPage,
)
from ui_module.camera_probe_qt import ProductionCameraProbeWorkbench
from ui_module.adapter_workbench_qt import AdapterWorkbenchPage
from ui_module.device_diagnostic_reports_qt import DeviceDiagnosticReportsPage, PumpProbePage
from ui_module.pump_tester_qt import (
    EngineeringPressureCheckWorkbench,
    RemoteEngineeringPressureCheckWorkbench,
)


PRODUCTION_TOOL_IDS = tuple(tool for tool in TOOL_IDS if tool not in {'overview', 'channel_cleaner'})
PRODUCTION_LABELS = {**TOOL_LABELS, 'overview': 'Tool guide',
                     'runtime_health': 'System health', 'evidence_history': 'Diagnostic reports'}
PRODUCTION_SUMMARIES = {
    'overview': 'Available tools and device setup',
    'pump_tester': 'Check pressure control and readback',
    'camera_probe': 'Inspect COMPONENT files or device capabilities',
    'runtime_health': 'Reported performance and device status',
    'evidence_history': 'Saved reports and file locations',
}


class _UnavailableTool(QtWidgets.QWidget):
    def __init__(self, title: str, reason: str) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("productTitle")
        status = QtWidgets.QLabel("Setup required")
        status.setObjectName("statusWarning")
        detail = QtWidgets.QLabel(reason)
        detail.setObjectName("pageLead")
        detail.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(status)
        layout.addWidget(detail)
        layout.addStretch(1)


class _CleaningNavigation(QtWidgets.QWidget):
    requested = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel('Cleaning uses the dedicated sidebar page. End Live and release devices before admission.'))
        button = QtWidgets.QPushButton('OPEN CLEANING')
        button.setObjectName('openCleaning')
        button.clicked.connect(self.requested.emit)
        layout.addWidget(button)
        layout.addStretch(1)


class _ProductionDiagnosticsOverview(QtWidgets.QWidget):
    def __init__(
        self,
        session: EngineeringPressureCheckSession | None,
        camera_probe: ProductionCameraProbeWorkbench | None = None,
    ) -> None:
        super().__init__()
        self.session = session
        self.camera_probe = camera_probe
        layout = QtWidgets.QVBoxLayout(self)
        heading = QtWidgets.QLabel("Diagnostics / Maintenance")
        heading.setObjectName("productTitle")
        lead = QtWidgets.QLabel(
            "Choose a tool. Set up the required devices in Prepare before running device checks."
        )
        lead.setObjectName("pageLead")
        lead.setWordWrap(True)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(lead)
        layout.addWidget(self.status)
        layout.addStretch(1)
        self.refresh()

    @QtCore.Slot()
    def refresh(self) -> None:
        adapter = str(getattr(self.camera_probe, "_adapter_id", "") or "")
        probe = (
            f"Camera Probe: Ready · {adapter}"
            if adapter
            else "Camera Probe: Select and discover a camera in Prepare first"
        )
        if self.session is None:
            self.status.setText(
                "Pump Tester: Set up the pressure channels in Prepare first.\n"
                f"{probe}\n"
                "For liquid-path cleaning, use Cleaning in the main sidebar."
            )
            return
        current = self.session.coordinator.current()
        lease = "none" if current is None else f"{current.mode.value}:{current.owner_id}"
        self.status.setText(
            f"Pump Tester: Pressure device configured\n"
            f"Controller: {'Open' if self.session.controller_bound else 'Closed'}\n"
            f"{probe}\nFor liquid-path cleaning, use Cleaning in the main sidebar."
        )


class ProductionPressureDiagnosticsPage(QtWidgets.QWidget):
    """Keep the established fixed tool track while binding Pump Tester and Camera Probe."""
    cleaningRequested = QtCore.Signal()

    def __init__(
        self,
        session: EngineeringPressureCheckSession | None,
        *,
        camera_probe: ProductionCameraProbeWorkbench | None = None,
    ) -> None:
        super().__init__()
        self.session = session
        self.setObjectName("workflowPage")
        self.setProperty("diagnosticsMaintenance", True)
        self.setProperty("realHardwareBound", True)
        self.camera_probe_page = camera_probe or ProductionCameraProbeWorkbench()
        camera_bound = bool(self.camera_probe_page._adapter_id)
        pump_bound = session is not None
        entries = []
        for tool_id in PRODUCTION_TOOL_IDS:
            if tool_id == "pump_tester":
                status = "BOUND" if pump_bound else "NOT BOUND"
                reason = (
                    "Pressure device configured in Prepare"
                    if pump_bound
                    else "Map Oil/Water after Discover before Pump Tester."
                )
            elif tool_id == "camera_probe":
                status = "AVAILABLE"
                reason = "COMPONENT files need no connection. Discover a camera for device capabilities."
            elif tool_id == "channel_cleaner":
                status = "MOVED"
                reason = "Use the dedicated CLEANING navigation page after END LIVE."
            else:
                status = TOOL_STATUSES[tool_id]
                reason = PRODUCTION_SUMMARIES[tool_id]
            entries.append(
                InstrumentToolEntry(
                    tool_id=tool_id,
                    label=PRODUCTION_LABELS[tool_id],
                    summary=PRODUCTION_SUMMARIES[tool_id],
                    status={'BOUND': 'CONFIGURED', 'NOT BOUND': 'SETUP NEEDED'}.get(status, status),
                    symbol=TOOL_SYMBOLS[tool_id],
                    reason=reason,
                )
            )
        entries.append(InstrumentToolEntry("adapter_generator", "Adapter Generator",
            "Prepare a device driver from COMPONENT files", "AVAILABLE", "diagnostics",
            "Inspect COMPONENT files and prepare a driver for review before use."))
        entries.append(InstrumentToolEntry('pump_probe', 'Pump Probe', 'Inspect COMPONENT files or device capabilities',
            'AVAILABLE', 'diagnostics', 'COMPONENT files need no connection. Device information comes from Discover.'))
        self.tool_selector = InstrumentToolTrack(tuple(entries),
            extra_groups=(("COMPONENT TOOLS", ("adapter_generator",)),))
        self.tool_stack = QtWidgets.QStackedWidget()
        self.tool_stack.setObjectName("diagnosticsToolStack")
        self.overview_page = _ProductionDiagnosticsOverview(
            session, self.camera_probe_page
        )
        if session is None:
            self.pump_tester_page = _UnavailableTool(
                "Pump Tester",
                "Map Oil/Water after Discover before Pump Tester.",
            )
        else:
            self.pump_tester_page = EngineeringPressureCheckWorkbench(session)
            self.pump_tester_page.stateChanged.connect(self.overview_page.refresh)
        cleaning_link = _CleaningNavigation()
        pages: dict[str, QtWidgets.QWidget] = {
            "overview": self.overview_page,
            "channel_cleaner": cleaning_link,
            "pump_tester": self.pump_tester_page,
            "camera_probe": self.camera_probe_page,
            "runtime_health": RuntimeHealthReadOnlyPage(),
            "evidence_history": DeviceDiagnosticReportsPage(),
            "pump_probe": PumpProbePage(),
            "adapter_generator": AdapterWorkbenchPage(),
        }
        self.page_by_tool = pages
        self._saved_pump_receipts = set()
        pages['evidence_history'].persistenceChanged.connect(lambda state, detail: self.tool_selector.update_tool(
            'evidence_history', status=state, summary='Run records and device checks', reason=detail))
        self.camera_probe_page.reportReady.connect(self._save_report)
        pages['pump_probe'].reportReady.connect(self._save_report)
        pages['pump_probe'].adapterRequested.connect(self._prepare_pump_adapter)
        if session is not None:
            self.pump_tester_page.stateChanged.connect(self._save_pump_reports)
        cleaning_link.requested.connect(self.cleaningRequested.emit)
        for tool_id in (*PRODUCTION_TOOL_IDS, "pump_probe", "adapter_generator"):
            page = pages[tool_id]
            page.setMinimumSize(0, 0)
            page.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Ignored,
            )
            self.tool_stack.addWidget(page)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(22)
        layout.addWidget(self.tool_selector)
        layout.addWidget(self.tool_stack, 1)
        self.tool_selector.currentToolChanged.connect(self._select_tool)
        self.tool_selector.set_current_tool(
            "pump_tester" if pump_bound else "camera_probe"
        )

    def configure_device_reports(self, root, pressure_evidence_getter, trace=None, activity_getter=None):
        self.page_by_tool['evidence_history'].configure_trace(trace, activity_getter)
        self.page_by_tool['evidence_history'].configure(root)
        self.page_by_tool['pump_probe'].bind(pressure_evidence_getter)

    def _save_report(self, report):
        saved = self.page_by_tool['evidence_history'].record(report)
        if not saved:
            self.tool_selector.update_tool('evidence_history', status='SAVE FAILED',
                summary='Report could not be saved', reason=self.page_by_tool['evidence_history'].status.text())
        else:
            self.tool_selector.update_tool('evidence_history', status='SAVING' if self.page_by_tool['evidence_history'].trace else 'AVAILABLE',
                summary='Run records and device checks', reason='Open to inspect saved reports and writer status.')
        return saved

    def _save_pump_reports(self):
        from dataclasses import asdict
        if self.session is None:
            return
        for receipt in self.session.workflow.receipts:
            key = receipt.sequence
            if key not in self._saved_pump_receipts:
                if self._save_report({'tool': 'Pump Tester', 'status': receipt.state.value,
                    'provider_id': self.session.provider.provider_id, 'receipt': asdict(receipt)}):
                    self._saved_pump_receipts.add(key)

    def _prepare_pump_adapter(self):
        page = self.page_by_tool['adapter_generator']
        page.device_class.setCurrentIndex(page.device_class.findData('pressure_controller'))
        self.tool_selector.set_current_tool('adapter_generator')

    def install_camera_probe(
        self,
        page: QtWidgets.QWidget,
        *,
        status: str = "BOUND",
        summary: str = "Inspect camera settings and limits",
        reason: str = "Available settings reported by the selected camera driver",
    ) -> None:
        old = self.page_by_tool.get("camera_probe")
        if old is not page:
            index = self.tool_stack.indexOf(old) if old is not None else -1
            if old is not None:
                self.tool_stack.removeWidget(old)
                old.setParent(None)
            page.setMinimumSize(0, 0)
            page.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Ignored,
            )
            try:
                old.reportReady.disconnect(self._save_report)
            except (AttributeError, RuntimeError):
                pass
            page.reportReady.connect(self._save_report)
            self.camera_probe_page = page  # type: ignore[assignment]
            self.page_by_tool["camera_probe"] = page
            if index >= 0:
                self.tool_stack.insertWidget(index, page)
            else:
                self.tool_stack.addWidget(page)
        self.overview_page.camera_probe = page  # type: ignore[assignment]
        self.tool_selector.update_tool(
            "camera_probe", status='AVAILABLE', summary=PRODUCTION_SUMMARIES['camera_probe'],
            reason='COMPONENT files need no connection. Device query: ' + reason
        )
        self.overview_page.refresh()

    @QtCore.Slot(str)
    def _select_tool(self, tool_id: str) -> None:
        page = self.page_by_tool.get(tool_id)
        if page is not None:
            self.tool_stack.setCurrentWidget(page)
            self.overview_page.refresh()

    def apply_snapshot(self, _snapshot: object) -> None:
        return

    def apply_runtime_health_status(self, status: object) -> None:
        reports = self.page_by_tool.get('evidence_history')
        update = getattr(reports, 'update_writer_status', None)
        if callable(update):
            update()
        page = self.page_by_tool.get("runtime_health")
        apply = getattr(page, "apply_status", None)
        if callable(apply):
            apply(status)

    def apply_command_outcomes(self, _outcomes: object) -> None:
        return


def build_production_pressure_diagnostics(
    session: EngineeringPressureCheckSession,
    *,
    camera_probe: ProductionCameraProbeWorkbench | None = None,
) -> ProductionPressureDiagnosticsPage:
    return ProductionPressureDiagnosticsPage(session, camera_probe=camera_probe)


def build_camera_probe_diagnostics(
    camera_probe: ProductionCameraProbeWorkbench,
) -> ProductionPressureDiagnosticsPage:
    return ProductionPressureDiagnosticsPage(None, camera_probe=camera_probe)


class RemotePressureDiagnosticsPage(QtWidgets.QWidget):
    """Fixed Diagnostics track with a presentation-only parent Pump Tester."""

    def __init__(self, provider: object, submitter: Callable[..., Any]) -> None:
        super().__init__()
        from application_module.engineering_pressure_check import (
            EngineeringPressureProvider,
        )

        if not isinstance(provider, EngineeringPressureProvider):
            raise TypeError("remote pressure diagnostics requires provider metadata")
        self.setObjectName("workflowPage")
        self.setProperty("diagnosticsMaintenance", True)
        self.setProperty("realHardwareBound", True)
        entries = []
        for tool_id in PRODUCTION_TOOL_IDS:
            if tool_id == "pump_tester":
                status = "BOUND"
                reason = "Pressure device configured in Prepare"
            elif tool_id in {"channel_cleaner", "camera_probe"}:
                status = "NOT BOUND"
                reason = (
                    "Use the dedicated CLEANING navigation page after END LIVE."
                    if tool_id == "channel_cleaner"
                    else "No production camera diagnostic provider was supplied."
                )
            else:
                status = TOOL_STATUSES[tool_id]
                reason = PRODUCTION_SUMMARIES[tool_id]
            entries.append(
                InstrumentToolEntry(
                    tool_id=tool_id,
                    label=PRODUCTION_LABELS[tool_id],
                    summary=PRODUCTION_SUMMARIES[tool_id],
                    status={'BOUND': 'CONFIGURED', 'NOT BOUND': 'SETUP NEEDED'}.get(status, status),
                    symbol=TOOL_SYMBOLS[tool_id],
                    reason=reason,
                )
            )
        self.tool_selector = InstrumentToolTrack(tuple(entries))
        self.tool_stack = QtWidgets.QStackedWidget()
        self.tool_stack.setObjectName("diagnosticsToolStack")
        self.overview_page = _UnavailableTool(
            "Diagnostics / Maintenance",
            "The pressure device is configured. Select Pump Tester to check pressure control and readback.",
        )
        self.pump_tester_page = RemoteEngineeringPressureCheckWorkbench(
            provider, submitter
        )
        self.page_by_tool: dict[str, QtWidgets.QWidget] = {
            "overview": self.overview_page,
            "channel_cleaner": _UnavailableTool(
                "Channel Cleaner", "Use the dedicated CLEANING navigation page after END LIVE."
            ),
            "pump_tester": self.pump_tester_page,
            "camera_probe": _UnavailableTool(
                "Camera Probe", "No production camera diagnostic provider was supplied."
            ),
            "runtime_health": RuntimeHealthReadOnlyPage(),
            "evidence_history": EvidenceHistoryReadOnlyPage(build_evidence_index(None)),
        }
        for tool_id in PRODUCTION_TOOL_IDS:
            tool_page = self.page_by_tool[tool_id]
            tool_page.setMinimumSize(0, 0)
            tool_page.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Ignored,
            )
            self.tool_stack.addWidget(tool_page)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(22)
        layout.addWidget(self.tool_selector)
        layout.addWidget(self.tool_stack, 1)
        self.tool_selector.currentToolChanged.connect(self._select_tool)
        self.tool_selector.set_current_tool("pump_tester")

    @QtCore.Slot(str)
    def _select_tool(self, tool_id: str) -> None:
        selected = self.page_by_tool.get(tool_id)
        if selected is not None:
            self.tool_stack.setCurrentWidget(selected)

    def apply_snapshot(self, _snapshot: object) -> None:
        return

    def apply_runtime_health_status(self, status: object) -> None:
        reports = self.page_by_tool.get('evidence_history')
        update = getattr(reports, 'update_writer_status', None)
        if callable(update):
            update()
        page = self.page_by_tool.get("runtime_health")
        apply = getattr(page, "apply_status", None)
        if callable(apply):
            apply(status)

    def apply_command_outcomes(self, outcomes: object) -> None:
        self.pump_tester_page.apply_command_outcomes(outcomes)  # type: ignore[arg-type]


def build_remote_pressure_diagnostics(
    provider: object,
    submitter: Callable[..., Any],
) -> RemotePressureDiagnosticsPage:
    return RemotePressureDiagnosticsPage(provider, submitter)


__all__ = [
    "ProductionPressureDiagnosticsPage",
    "RemotePressureDiagnosticsPage",
    "build_camera_probe_diagnostics",
    "build_production_pressure_diagnostics",
    "build_remote_pressure_diagnostics",
]
