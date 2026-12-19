"""Desktop-S3 typed Prepare surface on the retained S2 Qt shell."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtWidgets

from contracts_module.hardware_backend_contract import DeviceClass
from runtime_module.prepare_configuration import (
    CHECKLIST_ITEMS,
    PrepareConfigurationSession,
    PreparePreview,
    PrepareReceipt,
)
from runtime_module.prepare_hardware_capabilities import (
    AdapterInstallValidation,
    ConfirmedAdapterSelection,
    PrepareCapabilityEvidence,
    adapter_declared_capability_evidence,
    adapter_install_manifests,
    build_confirmed_adapter_selection,
    validate_adapter_installation,
)
from ui_module.directory_memory import DirectoryKey, DirectoryMemoryService
from ui_module.live_run_snapshot import LiveRunSnapshot
from ui_module.desktop_readonly_shell import (
    STAGES,
    ContrastCheckBox,
    ReadOnlySection,
    DesktopReadonlyShell,
)
from ui_module.desktop_ui_controls import (
    AtomicTextField,
    ContentWidthController,
    DirectNumericInput,
    physical_channel_identity_text,
)


class HardwareAdapterRow(QtWidgets.QWidget):
    """Adapter implementation and local installation selection; not discovery."""
    selectionChanged = QtCore.Signal()

    def __init__(
        self,
        device_class: DeviceClass,
        *,
        settings: QtCore.QSettings,
        preferred_adapter_id: str = "",
    ) -> None:
        super().__init__()
        self.device_class = device_class
        self.settings = settings
        self.directory_memory = DirectoryMemoryService(settings)
        self._loading = False
        self._last_validation: AdapterInstallValidation | None = None
        self._manifests = adapter_install_manifests(device_class)
        self._by_id = {item.adapter_id: item for item in self._manifests}
        self._demo = os.environ.get("DB_DEMO") == "1"
        layout = QtWidgets.QGridLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(5)

        label = QtWidgets.QLabel(
            "CAMERA" if device_class == DeviceClass.CAMERA else "PRESSURE CONTROLLER"
        )
        label.setObjectName("eyebrow")
        self.adapter = QtWidgets.QComboBox()
        self.adapter.setObjectName("typedInput")
        self.adapter.setMinimumContentsLength(24)
        self.adapter.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.adapter.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.MinimumExpanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.adapter.setToolTip("Select the driver implementation, not a detected device. Selection is remembered. Changing it requires new discovery and confirmation.")
        self.adapter.addItem("Select device…", None)
        for manifest in self._manifests:
            title = manifest.display_name
            if manifest.unavailable_reason:
                title += " · unavailable"
            elif manifest.source != "Built-in":
                title += " · external"
            self.adapter.addItem(title, manifest.adapter_id)
            row = self.adapter.count() - 1
            detail = manifest.unavailable_reason or manifest.path_hint
            self.adapter.setItemData(
                row, f"{manifest.adapter_id} · {manifest.adapter_version}\n{manifest.source}\n{detail}",
                QtCore.Qt.ItemDataRole.ToolTipRole,
            )
            if manifest.unavailable_reason:
                self.adapter.model().item(row).setEnabled(False)
        self.path = AtomicTextField(
            accessible_name=(
                "Camera COMPONENT installation path"
                if device_class == DeviceClass.CAMERA
                else "Pressure controller COMPONENT installation path"
            )
        )
        self.path.setObjectName("typedInput")
        self.path.setMinimumWidth(300)
        self.path.setPlaceholderText("COMPONENT installation path")
        self.path.setToolTip("The COMPONENT path is remembered for this adapter. Changes require new discovery and confirmation.")
        self.browse = QtWidgets.QPushButton("Browse…")
        self.browse.setObjectName("secondaryCommand")
        self.browse.setProperty(
            "commandId",
            f"prepare.select_{device_class.value}_component_path",
        )
        self.validate = QtWidgets.QPushButton("Validate installation")
        self.validate.setObjectName("secondaryCommand")
        self.validate.setProperty(
            "commandId",
            f"prepare.validate_{device_class.value}_installation",
        )
        self.status = QtWidgets.QLabel("Adapter not selected")
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setObjectName("adapterValidationPending")
        self.status.setWordWrap(True)
        self.connection_status = QtWidgets.QLabel("Connection: not opened")
        self.connection_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.connection_status.setWordWrap(True)

        layout.setColumnMinimumWidth(0, 260)
        layout.setColumnMinimumWidth(2, self.browse.sizeHint().width())
        layout.setColumnMinimumWidth(3, self.validate.sizeHint().width())

        layout.addWidget(label, 0, 0, 1, 4)
        layout.addWidget(self.adapter, 1, 0)
        layout.addWidget(self.path, 1, 1)
        layout.addWidget(self.browse, 1, 2)
        layout.addWidget(self.validate, 1, 3)
        validation_note = QtWidgets.QLabel("Checks COMPONENT files only.")
        validation_note.setObjectName("secondaryText")
        validation_note.setWordWrap(True)
        layout.addWidget(validation_note, 2, 3)
        self.advanced = QtWidgets.QToolButton()
        self.advanced.setText("Advanced…")
        self.advanced.setCheckable(True)
        self._advanced_fields = (self.path, self.browse, validation_note)
        self.advanced.toggled.connect(self._show_advanced)
        layout.addWidget(self.advanced, 2, 0)
        layout.addWidget(self.status, 3, 1, 1, 3)
        layout.addWidget(self.connection_status, 4, 1, 1, 3)
        layout.setColumnStretch(1, 1)

        self.adapter.currentIndexChanged.connect(self._adapter_changed)
        self.path.textChanged.connect(self._path_edited)
        self.browse.clicked.connect(self._browse)
        self.validate.clicked.connect(self._validate)
        self._restore(preferred_adapter_id)

    @property
    def selected_adapter_id(self) -> str:
        return str(self.adapter.currentData() or "")

    def _show_advanced(self, enabled):
        for field in self._advanced_fields:
            field.setVisible(enabled and not self._demo)

    def _settings_prefix(self, adapter_id: str | None = None) -> str:
        kind = "camera" if self.device_class == DeviceClass.CAMERA else "pressure"
        base = f"hardware/{kind}"
        return base if not adapter_id else f"{base}/component_paths/{adapter_id}"

    def _restore(self, preferred_adapter_id: str) -> None:
        self._loading = True
        if self._demo:
            selected = "synthetic" if self.device_class == DeviceClass.CAMERA else "simulated_pressure"
        else:
            key = f"{self._settings_prefix()}/adapter_id"
            selected = str(self.settings.value(key, preferred_adapter_id) or "").strip().lower()
        manifest = next((item for item in self._manifests if selected in (
            item.adapter_id, *item.aliases,
        )), None)
        index = 0 if not manifest or manifest.unavailable_reason else self.adapter.findData(manifest.adapter_id)
        with QtCore.QSignalBlocker(self.adapter):
            self.adapter.setCurrentIndex(max(index, 0))
        self._adapter_changed()
        self._loading = False
        if selected and not self.selected_adapter_id:
            reason = manifest.unavailable_reason if manifest else "Adapter no longer registered."
            self._set_status(f"{selected} · {reason} Select an available adapter.", valid=False)

    @QtCore.Slot(int)
    def _adapter_changed(self, index: int = -1) -> None:
        del index
        adapter_id = self.selected_adapter_id
        self._last_validation = None
        self.set_connection_status("not opened · discovery required")
        if not self._loading and not self._demo:
            self.settings.setValue(f"{self._settings_prefix()}/adapter_id", adapter_id)
        manifest = self._by_id.get(adapter_id)
        configurable = bool(manifest and manifest.component_path_kind != "none")
        self.advanced.setVisible(configurable and not self._demo)
        self.validate.setVisible(bool(manifest and (configurable or manifest.source != "Built-in")) and not self._demo)
        self.advanced.setChecked(configurable)
        self._show_advanced(configurable)
        if not adapter_id:
            self.path.clear()
            self.path.setEnabled(False)
            self.browse.setEnabled(False)
            self.validate.setEnabled(False)
            self._set_status("Adapter not selected", valid=None)
            self.selectionChanged.emit()
            return
        manifest = self._by_id[adapter_id]
        needs_path = manifest.component_path_kind != "none"
        remembered_path = ""
        if needs_path:
            for key in (adapter_id, *manifest.aliases):
                if self.settings.contains(self._settings_prefix(key)):
                    remembered_path = str(self.settings.value(self._settings_prefix(key), "") or "")
                    break
        self._show_path(remembered_path)
        self.path.setEnabled(needs_path)
        self.browse.setEnabled(needs_path)
        self.validate.setEnabled(not manifest.unavailable_reason)
        self.path.setPlaceholderText(
            manifest.path_hint if needs_path else "No external COMPONENT path required"
        )
        status = "Registered · validate installation" if needs_path or manifest.source != "Built-in" else "Registered"
        self._set_status(manifest.unavailable_reason or f"{status} · {manifest.path_hint}",
                         valid=False if manifest.unavailable_reason else None)
        self.selectionChanged.emit()

    def _show_path(self, value: str) -> None:
        loading = self._loading
        self._loading = True
        try:
            self.path.setText(value)
        finally:
            self._loading = loading

    @QtCore.Slot(str)
    def _path_edited(self, value: str) -> None:
        if self._loading or not self.selected_adapter_id or self._demo:
            return
        self.settings.setValue(
            self._settings_prefix(self.selected_adapter_id),
            str(value).strip(),
        )
        self._last_validation = None
        self.set_connection_status("path changed · discovery required")
        self.selectionChanged.emit()
        self._set_status(
            "Path changed; installation has not been revalidated.",
            valid=None,
        )

    @QtCore.Slot()
    def _browse(self) -> None:
        adapter_id = self.selected_adapter_id
        if not adapter_id:
            return
        manifest = self._by_id[adapter_id]
        memory_key = (
            DirectoryKey.CAMERA_COMPONENT
            if self.device_class == DeviceClass.CAMERA
            else DirectoryKey.PRESSURE_COMPONENT
        )
        current = self.path.text().strip()
        start = current or self.directory_memory.start_path(memory_key)
        if manifest.component_path_kind == "file":
            selected, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Select COMPONENT library",
                start,
                "All files (*)",
            )
        else:
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select COMPONENT package root",
                start,
            )
        if selected:
            self.directory_memory.remember(
                memory_key,
                selected,
                selected_file=manifest.component_path_kind == "file",
            )
            self.path.setText(selected)

    @QtCore.Slot()
    def _validate(self) -> None:
        adapter_id = self.selected_adapter_id
        if not adapter_id:
            return
        result = validate_adapter_installation(adapter_id, self.path.text())
        self._last_validation = result
        if result.normalized_path:
            self._show_path(result.normalized_path)
            self.settings.setValue(
                self._settings_prefix(adapter_id),
                result.normalized_path,
            )
        if result.valid:
            self.advanced.setChecked(False)
        self._set_status(result.message, valid=result.valid)

    def selection_record(
        self,
        supplied_evidence: PrepareCapabilityEvidence,
    ) -> ConfirmedAdapterSelection:
        adapter_id = self.selected_adapter_id
        if not adapter_id:
            raise ValueError(f"{self.device_class.value} adapter is not selected")
        manifest = self._by_id[adapter_id]
        if manifest.unavailable_reason:
            raise ValueError(manifest.unavailable_reason)
        if self._last_validation and self.path.text().strip() != self._last_validation.normalized_path:
            self._last_validation = None
        evidence = supplied_evidence
        if not evidence.adapter_id or evidence.adapter_id != adapter_id:
            evidence = adapter_declared_capability_evidence(adapter_id)
        return build_confirmed_adapter_selection(
            adapter_id=adapter_id,
            component_path=self.path.text(),
            capability_evidence=evidence,
            installation_validation=self._last_validation,
        )

    def _set_status(self, text: str, *, valid: bool | None) -> None:
        self.status.setText(text)
        self.status.setObjectName(
            "adapterValidationReady"
            if valid is True
            else "adapterValidationError"
            if valid is False
            else "adapterValidationPending"
        )
        self.style().unpolish(self.status)
        self.style().polish(self.status)

    def set_connection_status(self, text: str, detail: str = "") -> None:
        self.connection_status.setText("Connection: " + text)
        self.connection_status.setToolTip(detail)


def _capability_tooltip(evidence: PrepareCapabilityEvidence) -> str:
    descriptor = evidence.descriptor
    if descriptor is None:
        return "No verified capability descriptor was supplied."
    lines = [
        f"Adapter: {descriptor.backend_id}",
        f"Evidence origin: {evidence.origin.value}",
    ]
    if evidence.observed_at_utc:
        lines.append(f"Observed UTC: {evidence.observed_at_utc}")
    for capability in descriptor.capabilities:
        bounds = ""
        if capability.minimum is not None or capability.maximum is not None:
            bounds = (
                f" · {capability.minimum if capability.minimum is not None else '—'}"
                f"…{capability.maximum if capability.maximum is not None else '—'}"
                f" {capability.unit or ''}"
            )
        lines.append(f"{capability.canonical_key}{bounds}")
    return "\n".join(lines)


class PrepareConfigurationPage(QtWidgets.QWidget):
    """Typed adapter; all validation and confirmation remains in the service."""

    confirmationChanged = QtCore.Signal(bool)
    hardwareDiscoveryRequested = QtCore.Signal(object)

    def __init__(
        self,
        session: PrepareConfigurationSession,
        *,
        settings: QtCore.QSettings,
    ) -> None:
        super().__init__()
        self.setObjectName("workflowPage")
        self.setProperty("shellFormSurface", True)
        self.session = session
        self.settings = settings
        self.directory_memory = DirectoryMemoryService(settings)
        self._loading = False
        self._mapping_combos: dict[str, QtWidgets.QComboBox] = {}
        self._mapping_tiles: list[QtWidgets.QFrame] = []
        self._build_ui()
        self._load_session()

    def _build_ui(self) -> None:
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(28, 20, 28, 26)
        outer.setSpacing(14)

        hero = QtWidgets.QHBoxLayout()
        hero.setSpacing(24)
        title_box = QtWidgets.QVBoxLayout()
        title_box.setSpacing(2)
        heading = QtWidgets.QLabel("PREPARE")
        heading.setObjectName("productTitle")
        title_box.addWidget(heading)
        hero.addLayout(title_box, 1)
        self.confirmation_banner = QtWidgets.QLabel()
        self.confirmation_banner.setWordWrap(True)
        self.confirmation_banner.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight
            | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        self.confirmation_banner.setMaximumWidth(520)
        hero.addWidget(self.confirmation_banner)
        outer.addLayout(hero)

        identity_section = ReadOnlySection("Experiment identity")
        identity_host = QtWidgets.QWidget()
        identity_layout = QtWidgets.QFormLayout(identity_host)
        identity_layout.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        identity_layout.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        identity_layout.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        identity_layout.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        identity_layout.setHorizontalSpacing(14)
        identity_layout.setVerticalSpacing(10)
        self._identity_widths = []
        self.identity_fields: dict[str, AtomicTextField] = {}
        for key, label in (("operator_id", "Operator"), ("chip_id", "Chip ID"), ("fluid_system_id", "Fluid system / batch")):
            field = AtomicTextField(accessible_name=label)
            field.setObjectName(key)
            field.setPlaceholderText("Confirm for this run; do not reuse an unknown identity")
            self.identity_fields[key] = field
            identity_layout.addRow(label, field)
            self._identity_widths.append(ContentWidthController(field, characters=32))
        identity_section.add_widget(identity_host)
        outer.addWidget(identity_section)

        run_section = ReadOnlySection("Run destination")
        form_host = QtWidgets.QWidget()
        form = QtWidgets.QGridLayout(form_host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.output_root = AtomicTextField(accessible_name="Output root")
        self.output_root.setObjectName("typedInput")
        self.output_browse = QtWidgets.QPushButton("Browse…")
        self.output_browse.setObjectName("secondaryCommand")
        self.output_browse.setProperty("commandId", "prepare.select_output_root")
        self.output_browse.clicked.connect(self._browse_output)
        output_row = QtWidgets.QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.addWidget(self.output_root, 1)
        output_row.addWidget(self.output_browse)
        output_host = QtWidgets.QWidget()
        output_host.setLayout(output_row)
        self.output_source = self._source_label()
        self._add_form_row(form, 0, "Output root", output_host, self.output_source)

        self.template_path = AtomicTextField(accessible_name="Pressure template path")
        self.template_path.setObjectName("typedInput")
        self.template_path.setPlaceholderText("Select a pressure template")
        self.template_browse = QtWidgets.QPushButton("Browse…")
        self.template_browse.setObjectName("secondaryCommand")
        self.template_browse.setProperty("commandId", "prepare.select_pressure_template")
        self.template_browse.clicked.connect(self._browse_template)
        template_row = QtWidgets.QHBoxLayout()
        template_row.setContentsMargins(0, 0, 0, 0)
        template_row.addWidget(self.template_path, 1)
        template_row.addWidget(self.template_browse)
        template_host = QtWidgets.QWidget()
        template_host.setLayout(template_row)
        self.template_source = self._source_label()
        self._add_form_row(
            form, 1, "Pressure template", template_host, self.template_source
        )
        form.setColumnStretch(1, 1)
        run_section.add_widget(form_host)
        outer.addWidget(run_section)

        hardware_section = ReadOnlySection("Devices")
        camera_evidence = self.session.hardware_capabilities.get(
            "camera", PrepareCapabilityEvidence.from_mapping(None)
        )
        pressure_evidence = self.session.hardware_capabilities.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        self.camera_adapter = HardwareAdapterRow(
            DeviceClass.CAMERA,
            settings=self.settings,
            preferred_adapter_id=camera_evidence.adapter_id,
        )
        self.pressure_adapter = HardwareAdapterRow(
            DeviceClass.PRESSURE_CONTROLLER,
            settings=self.settings,
            preferred_adapter_id=pressure_evidence.adapter_id,
        )
        hardware_section.add_widget(self.camera_adapter)
        hardware_section.add_widget(self.pressure_adapter)
        self.discover_hardware = QtWidgets.QPushButton("DISCOVER SELECTED DEVICES")
        self.discover_hardware.setObjectName("primaryCommand")
        self.discover_hardware.setProperty(
            "commandId", "prepare.discover_selected_devices"
        )
        self.discover_hardware.setToolTip(
            "Load only the explicitly selected adapter factories and read current "
            "device descriptors. Selecting an adapter alone does not discover a device."
        )
        self.discover_hardware.clicked.connect(self._request_hardware_discovery)
        hardware_section.add_widget(self.discover_hardware)
        self.cleanup_retry = QtWidgets.QPushButton("RETRY CLEANUP")
        self.cleanup_retry.setObjectName("retryDiscoveryCleanup")
        self.cleanup_retry.setToolTip("Release retained devices only. Discover again after cleanup.")
        self.cleanup_retry.hide()
        hardware_section.add_widget(self.cleanup_retry)
        discovery_note = QtWidgets.QLabel("Opens the selected devices.")
        discovery_note.setObjectName("secondaryText")
        hardware_section.add_widget(discovery_note)
        self.discovery_status = QtWidgets.QLabel(
            "NOT CONNECTED · adapter declarations only"
        )
        self.discovery_status.setObjectName("hardwareDiscoveryStatus")
        self.discovery_status.setWordWrap(True)
        hardware_section.add_widget(self.discovery_status)
        self.confirm_cleaning_mapping = QtWidgets.QPushButton('CONFIRM DEVICE MAPPING FOR CLEANING')
        self.confirm_cleaning_mapping.setObjectName('confirmCleaningMapping')
        self.confirm_cleaning_mapping.setToolTip('Confirm the discovered 1–4 channel mapping for maintenance; does not authorize scientific Live or apply pressure.')
        hardware_section.add_widget(self.confirm_cleaning_mapping)
        self.capability_toggle = QtWidgets.QToolButton()
        self.capability_toggle.setObjectName("disclosureCommand")
        self.capability_toggle.setText("Capability evidence")
        self.capability_toggle.setCheckable(True)
        self.capability_toggle.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.capability_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        hardware_section.add_widget(self.capability_toggle)
        self.capability_summary = QtWidgets.QLabel(
            "Camera evidence · "
            + camera_evidence.concise_summary()
            + "\nPressure evidence · "
            + pressure_evidence.concise_summary()
        )
        self.capability_summary.setObjectName("capabilityEvidence")
        self.capability_summary.setWordWrap(True)
        self.capability_summary.setVisible(False)
        self.capability_summary.setToolTip(
            "CAMERA\n"
            + _capability_tooltip(camera_evidence)
            + "\n\nPRESSURE\n"
            + _capability_tooltip(pressure_evidence)
        )
        hardware_section.add_widget(self.capability_summary)
        self.capability_toggle.toggled.connect(
            self._set_capability_evidence_visible
        )
        outer.addWidget(hardware_section)

        mapping_section = ReadOnlySection("Pressure channels")
        mapping_section.setObjectName("mappingFocus")
        self.mapping_note = QtWidgets.QLabel()
        self.mapping_note.setObjectName("secondaryText")
        self.mapping_note.setWordWrap(True)
        mapping_section.add_widget(self.mapping_note)
        self.mapping_rows_host = QtWidgets.QWidget()
        self.mapping_rows_layout = QtWidgets.QGridLayout(self.mapping_rows_host)
        self.mapping_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.mapping_rows_layout.setHorizontalSpacing(12)
        self.mapping_rows_layout.setVerticalSpacing(12)
        mapping_section.add_widget(self.mapping_rows_host)
        outer.addWidget(mapping_section)

        geometry_section = ReadOnlySection("Channel geometry")
        geometry_section.setObjectName("geometryFoundation")
        self.channel_width = self._positive_spinbox(" µm")
        self.channel_height = self._positive_spinbox(" µm")
        geometry_row = QtWidgets.QHBoxLayout()
        geometry_row.setContentsMargins(0, 0, 0, 0)
        geometry_row.addWidget(QtWidgets.QLabel("Width"))
        geometry_row.addWidget(self.channel_width)
        geometry_row.addSpacing(8)
        geometry_row.addWidget(QtWidgets.QLabel("Height"))
        geometry_row.addWidget(self.channel_height)
        geometry_row.addStretch(1)
        self.geometry_source = self._source_label()
        geometry_row.addWidget(self.geometry_source)
        geometry_host = QtWidgets.QWidget()
        geometry_host.setLayout(geometry_row)
        geometry_section.add_widget(geometry_host)
        geometry_help = QtWidgets.QLabel(
            "Foundation scale for this run. Values stay until you change them; "
            "Offline follows this pair unless that page records an override."
        )
        geometry_help.setObjectName("secondaryText")
        geometry_help.setWordWrap(True)
        geometry_section.add_widget(geometry_help)
        outer.addWidget(geometry_section)

        advanced_host = QtWidgets.QWidget()
        advanced_layout = QtWidgets.QVBoxLayout(advanced_host)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setSpacing(6)
        self.advanced_toggle = QtWidgets.QToolButton()
        self.advanced_toggle.setObjectName("disclosureCommand")
        self.advanced_toggle.setText("Pressure limits and ROI")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.advanced_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        self.advanced_toggle.toggled.connect(self._set_advanced_visible)
        advanced_layout.addWidget(self.advanced_toggle)

        self.advanced_panel = QtWidgets.QWidget()
        self.advanced_panel.setObjectName("advancedPanel")
        advanced_form = QtWidgets.QGridLayout(self.advanced_panel)
        advanced_form.setContentsMargins(12, 10, 12, 10)
        advanced_form.setHorizontalSpacing(12)
        advanced_form.setVerticalSpacing(8)

        self.generation_direction = QtWidgets.QComboBox()
        self.generation_direction.setObjectName("typedInput")
        for code, label in (
            ("R", "R · enters from right"),
            ("L", "L · enters from left"),
            ("T", "T · enters from top"),
            ("B", "B · enters from bottom"),
        ):
            self.generation_direction.addItem(label, code)
        self.direction_source = self._source_label()
        advanced_form.addWidget(self.direction_source, 0, 0, 1, 3)

        self.envelope_enabled = ContrastCheckBox(
            "Additional run-scoped envelope"
        )
        self.envelope_enabled.setProperty(
            "commandId", "prepare.confirm_pressure_envelope"
        )
        self.envelope_min = self._pressure_spinbox()
        self.envelope_max = self._pressure_spinbox()
        envelope_row = QtWidgets.QHBoxLayout()
        envelope_row.setContentsMargins(0, 0, 0, 0)
        envelope_row.addWidget(self.envelope_enabled)
        envelope_row.addSpacing(12)
        envelope_row.addWidget(QtWidgets.QLabel("Min"))
        envelope_row.addWidget(self.envelope_min)
        envelope_row.addWidget(QtWidgets.QLabel("Max"))
        envelope_row.addWidget(self.envelope_max)
        envelope_row.addStretch(1)
        self.envelope_source = self._source_label()
        envelope_row.addWidget(self.envelope_source)
        envelope_host = QtWidgets.QWidget()
        envelope_host.setLayout(envelope_row)
        advanced_form.addWidget(envelope_host, 1, 0, 1, 3)
        envelope_help = QtWidgets.QLabel(
            "The controller and hardware safety limits are checked again at execution. "
            "Leaving this disabled means global safety limits only."
        )
        envelope_help.setObjectName("secondaryText")
        envelope_help.setWordWrap(True)
        advanced_form.addWidget(envelope_help, 2, 0, 1, 3)
        self.roi_summary = QtWidgets.QLabel()
        self.roi_summary.setObjectName("secondaryText")
        self.roi_summary.setWordWrap(True)
        advanced_form.addWidget(self.roi_summary, 3, 0, 1, 3)
        advanced_form.setColumnStretch(1, 1)
        self.advanced_panel.setVisible(False)
        advanced_layout.addWidget(self.advanced_panel)
        outer.addWidget(advanced_host)
        self.advanced_toggle.setChecked(False)

        from ui_module.channel_alignment_qt import ChannelAlignmentPanel
        self.channel_alignment = ChannelAlignmentPanel(self.generation_direction)
        self.channel_alignment.changed.connect(self._mark_pending)
        outer.addWidget(self.channel_alignment)

        confirmation_section = ReadOnlySection("Readiness")
        self.checkboxes: dict[str, QtWidgets.QCheckBox] = {}
        for key, label in CHECKLIST_ITEMS:
            checkbox = ContrastCheckBox(label)
            checkbox.setProperty("checklistId", key)
            confirmation_section.add_widget(checkbox)
            self.checkboxes[key] = checkbox

        action_row = QtWidgets.QHBoxLayout()
        self.review_button = QtWidgets.QPushButton("Review admission")
        self.review_button.setObjectName("secondaryCommand")
        self.review_button.setProperty("commandId", "prepare.review_admission")
        self.review_button.clicked.connect(self.review_configuration)
        self.confirm_button = QtWidgets.QPushButton("Confirm for this run")
        self.confirm_button.setObjectName("primaryCommand")
        self.confirm_button.setProperty("commandId", "prepare.confirm_run_checklist")
        self.confirm_button.clicked.connect(self.confirm_configuration)
        action_row.addStretch(1)
        action_row.addWidget(self.review_button)
        action_row.addWidget(self.confirm_button)
        action_host = QtWidgets.QWidget()
        action_host.setLayout(action_row)
        confirmation_section.add_widget(action_host)
        outer.addWidget(confirmation_section)

        self.receipt_toggle = QtWidgets.QToolButton()
        self.receipt_toggle.setObjectName("disclosureCommand")
        self.receipt_toggle.setText("Configuration details")
        self.receipt_toggle.setToolTip("Configuration details")
        self.receipt_toggle.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.receipt_toggle.setCheckable(True)
        self.receipt_toggle.setToolButtonStyle(
            QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.receipt_toggle.setArrowType(QtCore.Qt.ArrowType.RightArrow)
        self.receipt_toggle.toggled.connect(self._set_receipt_visible)
        outer.addWidget(self.receipt_toggle)

        self.result_container = QtWidgets.QWidget()
        result_layout = QtWidgets.QVBoxLayout(self.result_container)
        result_layout.setContentsMargins(0, 0, 0, 0)
        self.result = QtWidgets.QPlainTextEdit()
        self.result.setObjectName("admissionSummary")
        self.result.setReadOnly(True)
        self.result.setMinimumHeight(210)
        result_layout.addWidget(self.result)
        self.result_container.setVisible(False)
        outer.addWidget(self.result_container)
        outer.addStretch(1)

        # Bind editable fields exactly once after every widget exists. This must
        # not depend on opening the optional capability-evidence disclosure:
        # changing a run-scoped value must always invalidate the current
        # confirmation, while repeatedly opening a disclosure must not multiply
        # signal deliveries.
        self._connect_dirty_signals()
        self.skip_live_assembly_prompt = (
            os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"
        )

    @QtCore.Slot(bool)
    def _set_capability_evidence_visible(self, visible: bool) -> None:
        self.capability_toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if visible
            else QtCore.Qt.ArrowType.RightArrow
        )
        self.capability_summary.setVisible(visible)

    @staticmethod
    def _source_label() -> QtWidgets.QLabel:
        label = QtWidgets.QLabel()
        label.setObjectName("sourceBadge")
        label.hide()
        return label

    @staticmethod
    def _positive_spinbox(suffix: str) -> DirectNumericInput:
        widget = DirectNumericInput()
        widget.setObjectName("typedInput")
        widget.setRange(0.1, 1_000_000.0)
        widget.setDecimals(1)
        widget.setSuffix(suffix)
        return widget

    @staticmethod
    def _pressure_spinbox() -> DirectNumericInput:
        widget = DirectNumericInput()
        widget.setObjectName("typedInput")
        widget.setRange(-1_000_000.0, 1_000_000.0)
        widget.setDecimals(1)
        widget.setSuffix(" mbar")
        return widget

    @staticmethod
    def _add_form_row(
        layout: QtWidgets.QGridLayout,
        row: int,
        label: str,
        editor: QtWidgets.QWidget,
        source: QtWidgets.QLabel,
    ) -> None:
        name = QtWidgets.QLabel(label)
        name.setObjectName("fieldName")
        layout.addWidget(name, row, 0)
        layout.addWidget(editor, row, 1)
        source.hide()

    def _connect_dirty_signals(self) -> None:
        self.camera_adapter.selectionChanged.connect(self._mark_pending)
        self.pressure_adapter.selectionChanged.connect(self._mark_pending)
        for field in self.identity_fields.values():
            field.textEdited.connect(self._mark_pending)
        self.output_root.textEdited.connect(self._mark_pending)
        self.channel_width.valueChanged.connect(self._mark_pending)
        self.channel_height.valueChanged.connect(self._mark_pending)
        self.generation_direction.currentIndexChanged.connect(self._mark_pending)
        self.template_path.textEdited.connect(self._mark_pending)
        self.envelope_enabled.toggled.connect(self._envelope_toggled)
        self.envelope_min.valueChanged.connect(self._mark_pending)
        self.envelope_max.valueChanged.connect(self._mark_pending)
        for checkbox in self.checkboxes.values():
            checkbox.toggled.connect(self._mark_pending)

    def _load_session(self) -> None:
        self._loading = True
        draft = self.session.draft
        for key, field in self.identity_fields.items():
            field.setText(draft.experiment_identity.get(key, ""))
        self.output_root.setText(draft.output_root)
        self.channel_width.setValue(draft.channel_width_um)
        self.channel_height.setValue(draft.channel_height_um)
        direction_index = self.generation_direction.findData(
            draft.generation_direction
        )
        self.generation_direction.setCurrentIndex(max(0, direction_index))
        self.template_path.setText(draft.pressure_template_path)
        envelope = draft.pressure_envelope_mbar
        self.envelope_enabled.setChecked(envelope is not None)
        if envelope is not None:
            self.envelope_min.setValue(envelope[0])
            self.envelope_max.setValue(envelope[1])
        else:
            self.envelope_min.setValue(0.0)
            self.envelope_max.setValue(500.0)
        for key, checkbox in self.checkboxes.items():
            checkbox.setChecked(bool(draft.checklist.get(key)))
        self._rebuild_mapping_rows()
        self._refresh_sources()
        self._refresh_roi_summary()
        self._loading = False
        self._envelope_toggled(self.envelope_enabled.isChecked())
        self._show_pending_state()

    def _rebuild_mapping_rows(self) -> None:
        draft = self.session.draft
        while self.mapping_rows_layout.count():
            item = self.mapping_rows_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide(); widget.setParent(None); widget.deleteLater()
        self._mapping_combos.clear(); self._mapping_tiles.clear()
        channels = () if draft.channel_configuration is None else draft.channel_configuration.channels
        roles = {c.channel_id: c.display_name for c in channels}
        if not roles: roles = {'oil':'Oil', 'water':'Water'}
        if len(roles) < 4:
            for key, label in (('ch3','Auxiliary 3'),('ch4','Auxiliary 4')):
                if len(roles) < 4: roles.setdefault(key,label)
        evidence = self.session.hardware_capabilities.get('pressure')
        descriptors = {c.physical_index:c for c in (evidence.pump_channels if evidence else ())}
        selected = dict(draft.preparation_channels)
        for row, physical in enumerate(self.session.available_physical_channels):
            descriptor = descriptors.get(physical)
            name = descriptor.display_name if descriptor else ''
            title = QtWidgets.QLabel(f'Device channel {physical} · {name}')
            title.setWordWrap(True)
            combo = QtWidgets.QComboBox();combo.setObjectName(f'pressureChannelRole_{physical}')
            combo.addItem('None · not used',None)
            for role,label in roles.items(): combo.addItem(label,role)
            chosen = next((k for k,v in selected.items() if v==physical),None)
            combo.setCurrentIndex(max(0,combo.findData(chosen)))
            combo.currentIndexChanged.connect(self._mark_pending)
            self._mapping_combos[str(physical)] = combo
            self.mapping_rows_layout.addWidget(title,row,0)
            self.mapping_rows_layout.addWidget(combo,row,1)
        count = len(self.session.available_physical_channels)
        self.mapping_note.setText(f'{count} discovered device channels · None means unused. '
            'Up to four participating channels. Names identify configured channels; None is unused.')
        self.mapping_rows_layout.setColumnStretch(0,1);self.mapping_rows_layout.setColumnStretch(1,1)
        if not count:
            self.mapping_rows_layout.addWidget(QtWidgets.QLabel('Discover the selected pressure device to show every channel.'),0,0,1,2)

    @QtCore.Slot(bool)
    def _set_advanced_visible(self, visible: bool) -> None:
        self.advanced_panel.setVisible(visible)
        self.advanced_toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if visible
            else QtCore.Qt.ArrowType.RightArrow
        )

    @QtCore.Slot(bool)
    def _set_receipt_visible(self, visible: bool) -> None:
        self.result_container.setVisible(visible)
        self.receipt_toggle.setArrowType(
            QtCore.Qt.ArrowType.DownArrow
            if visible
            else QtCore.Qt.ArrowType.RightArrow
        )

    def _refresh_sources(self) -> None:
        sources = self.session.draft.sources
        self.output_source.setText(
            f"source · {sources.get('output_root', 'operator_entry')}"
        )
        geometry_sources = {
            str(sources.get("channel_width_um", "operator_entry")),
            str(sources.get("channel_height_um", "operator_entry")),
        }
        self.geometry_source.setText("source · " + " / ".join(sorted(geometry_sources)))
        self.direction_source.setText(
            f"source · {sources.get('generation_direction', 'operator_entry')}"
        )
        self.template_source.setText(
            f"source · {sources.get('pressure_template_path', 'operator_entry')}"
        )
        self.envelope_source.setText(
            f"source · {sources.get('pressure_envelope_mbar', 'operator_entry')}"
        )
        self.output_root.setContextDetail(
            f"Value source: {sources.get('output_root', 'operator_entry')}"
        )
        self.template_path.setContextDetail(
            f"Value source: {sources.get('pressure_template_path', 'operator_entry')}"
        )
        self.channel_width.setToolTip(
            f"Value source: {sources.get('channel_width_um', 'operator_entry')}"
        )
        self.channel_height.setToolTip(
            f"Value source: {sources.get('channel_height_um', 'operator_entry')}"
        )
        self.generation_direction.setToolTip(
            f"Value source: {sources.get('generation_direction', 'operator_entry')}"
        )
        envelope_source = sources.get("pressure_envelope_mbar", "operator_entry")
        self.envelope_enabled.setToolTip(f"Value source: {envelope_source}")
        self.envelope_min.setToolTip(f"Value source: {envelope_source}")
        self.envelope_max.setToolTip(f"Value source: {envelope_source}")

    def _refresh_roi_summary(self) -> None:
        summary = self.session.draft.chip_roi_summary
        if not summary:
            self.roi_summary.setText(
                "Chip profile will be confirmed during runtime admission."
            )
            self.roi_summary.setToolTip(
                "No read-only chip/ROI profile was supplied to this offline fixture."
            )
            return
        profile = summary.get("profile_id") or "unnamed profile"
        status = summary.get("status") or "unavailable"
        profile_display = str(profile).replace("_", " ").replace("-", " ")
        status_display = str(status).replace("_", " ").replace("-", " ")
        self.roi_summary.setText(
            f"Chip profile · {profile_display} · {status_display}"
        )
        self.roi_summary.setToolTip(
            f"Profile ID: {profile}\nStatus: {status}\n"
            "This is a read-only admission summary; exact provenance is retained in the receipt."
        )

    def _mapping_values(self) -> dict[str, int]:
        values: dict[str, int] = {}
        for physical, combo in self._mapping_combos.items():
            role = combo.currentData()
            if role is not None:
                if str(role) in values:
                    raise ValueError('Each purpose may be assigned to only one device channel')
                values[str(role)] = int(physical)
        return values

    def _keyboard_mapping_note(self, mapping) -> None:
        from runtime_module.manual_pressure_pulse import keyboard_binding_snapshot
        configuration = self.session.draft.channel_configuration
        labels = {} if configuration is None else {c.channel_id:c.display_name for c in configuration.channels}
        bindings = keyboard_binding_snapshot(mapping)
        self.mapping_note.setText(f'{len(self.session.available_physical_channels)} discovered device channels · None means unused.\n'
            + ' · '.join(f'{labels.get(str(b["channel_id"]),str(b["channel_id"]))} [device {b["physical_channel"]}]: '
                         f'{b["increase"]}/{b["decrease"]}/{b["pulse"]}' for b in bindings)
            + '\nKeys: increase / decrease / pulse. Confirm before enabling manual control.')

    def sync_for_maintenance(self) -> None:
        """Read current displayed choices through the same Prepare configuration path."""
        self._sync_to_session()

    def _sync_to_session(self) -> None:
        self._keyboard_mapping_note(self._mapping_values())
        envelope = (
            (self.envelope_min.value(), self.envelope_max.value())
            if self.envelope_enabled.isChecked()
            else None
        )
        camera_evidence = self.session.hardware_capabilities.get(
            "camera", PrepareCapabilityEvidence.from_mapping(None)
        )
        pressure_evidence = self.session.hardware_capabilities.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        self.session.update(
            experiment_identity={key: field.text() for key, field in self.identity_fields.items()},
            output_root=self.output_root.text(),
            channel_width_um=self.channel_width.value(),
            channel_height_um=self.channel_height.value(),
            generation_direction=str(self.generation_direction.currentData()),
            pressure_template_path=self.template_path.text(),
            physical_channels=self._mapping_values(),
            preparation_channels=self._mapping_values(),
            pressure_envelope_mbar=envelope,
            checklist={key: box.isChecked() for key, box in self.checkboxes.items()},
            hardware_adapters={
                "camera": self.camera_adapter.selection_record(camera_evidence),
                "pressure": self.pressure_adapter.selection_record(
                    pressure_evidence
                ),
            },
        )
        self._loading = True
        self._rebuild_mapping_rows()
        self._refresh_sources()
        self._loading = False

    @QtCore.Slot()
    def _request_hardware_discovery(self) -> None:
        # Typed template changes must reach channel mapping before Discover.
        # An operator must not need a hidden Review click to create the rows.
        try:
            self._sync_to_session()
        except (OSError, KeyError, TypeError, ValueError) as exc:
            self.discovery_status.setText(f"DISCOVERY BLOCKED · {exc}")
            return
        camera_evidence = self.session.hardware_capabilities.get(
            "camera", PrepareCapabilityEvidence.from_mapping(None)
        )
        pressure_evidence = self.session.hardware_capabilities.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        try:
            selections = {
                "camera": self.camera_adapter.selection_record(camera_evidence),
                "pressure": self.pressure_adapter.selection_record(pressure_evidence),
            }
        except (KeyError, TypeError, ValueError) as exc:
            self.discovery_status.setText(f"DISCOVERY BLOCKED · {exc}")
            return
        self.discovery_status.setText("DISCOVERY PENDING · do not command hardware")
        self.discover_hardware.setEnabled(False)
        self.hardwareDiscoveryRequested.emit(selections)

    def apply_hardware_discovery(
        self,
        evidence: Mapping[str, PrepareCapabilityEvidence],
        *,
        message: str,
        connected: bool = True,
    ) -> None:
        self.session.replace_hardware_capabilities(evidence)
        camera = self.session.hardware_capabilities.get(
            "camera", PrepareCapabilityEvidence.from_mapping(None)
        )
        pressure = self.session.hardware_capabilities.get(
            "pressure", PrepareCapabilityEvidence.from_mapping(None)
        )
        self.capability_summary.setText(
            "Camera evidence · "
            + camera.concise_summary()
            + "\nPressure evidence · "
            + pressure.concise_summary()
        )
        self.capability_summary.setToolTip(
            "CAMERA\n"
            + _capability_tooltip(camera)
            + "\n\nPRESSURE\n"
            + _capability_tooltip(pressure)
        )
        self.discovery_status.setText(message)
        for row, item in ((self.camera_adapter, camera), (self.pressure_adapter, pressure)):
            row.set_connection_status(
                ("SIMULATED · " if item.origin.value == "sim_fixture" else "OPEN · ")
                + item.adapter_id if connected else "CLOSED · last descriptors retained",
                item.evidence_reference,
            )
        self.discover_hardware.setEnabled(True)
        self._loading = True
        self._rebuild_mapping_rows()
        self._refresh_sources()
        self._loading = False
        self._show_pending_state(changed=True)

    def apply_hardware_discovery_failure(self, message: str) -> None:
        self.discovery_status.setText(f"DISCOVERY FAILED · {message}")
        self.camera_adapter.set_connection_status("DISCOVERY FAILED · see details", message)
        self.pressure_adapter.set_connection_status("DISCOVERY FAILED · see details", message)
        self.discover_hardware.setEnabled(True)

    def set_runtime_configuration_locked(self, locked: bool) -> None:
        """The active session keeps its confirmed configuration until END LIVE."""
        if locked == bool(getattr(self, "_runtime_locked", False)):
            return
        self._runtime_locked = locked
        if locked:
            self._locked_controls = [
                (widget, widget.isEnabled()) for widget in self.findChildren(QtWidgets.QWidget)
                if isinstance(widget, (QtWidgets.QLineEdit, QtWidgets.QComboBox,
                                       QtWidgets.QAbstractButton, QtWidgets.QAbstractSpinBox))
            ]
            for widget, _enabled in self._locked_controls:
                widget.setEnabled(False)
            self.confirmation_banner.setText(
                "CONFIRMED LIVE CONFIGURATION - use END LIVE before editing"
            )
        else:
            for widget, enabled in self._locked_controls:
                widget.setEnabled(enabled)
        self.channel_alignment.canvas.read_only = locked
        self.channel_alignment.expand_editor.setEnabled(True)

    def report_assemble_blocked(self, message: str) -> None:
        """Unconfirm Prepare when Live assemble cannot proceed."""

        self.session.invalidate_confirmation()
        self._show_pending_state(changed=True)
        self.result.appendPlainText(f"\nLive assemble BLOCKED:\n{message}")
        self.discovery_status.setText(f"LIVE ASSEMBLE BLOCKED · {message}")

    def _mark_pending(self, *args: Any) -> None:
        del args
        if self._loading:
            return
        self.session.invalidate_confirmation()
        self._show_pending_state(changed=True)

    def _show_pending_state(self, *, changed: bool = False) -> None:
        self.confirmation_banner.setObjectName("confirmationPending")
        prefix = "CHANGES PENDING" if changed else "PREFILLS LOADED"
        self.confirmation_banner.setText(
            f"● NOT CONFIRMED FOR THIS RUN\n{prefix} · remembered values are prefills only"
        )
        self.style().unpolish(self.confirmation_banner)
        self.style().polish(self.confirmation_banner)
        self.confirmationChanged.emit(False)

    def _show_confirmed_state(self, receipt: PrepareReceipt) -> None:
        self.confirmation_banner.setObjectName("confirmationReady")
        self.confirmation_banner.setText(
            "● CONFIRMED FOR THIS RUN\n"
            "Configuration only · hardware admission pending"
        )
        self.confirmation_banner.setToolTip(
            "A configuration receipt exists. Hardware admission and device actions "
            "remain pending."
        )
        self.style().unpolish(self.confirmation_banner)
        self.style().polish(self.confirmation_banner)
        self.result.setPlainText(receipt.render_human_summary())
        self.confirmationChanged.emit(True)

    def _show_preview(self, preview: PreparePreview) -> None:
        issue_lines = [
            f"[{item.severity.upper()}] {item.field_id}: {item.message}"
            for item in preview.issues
        ]
        state = (
            "READY FOR EXPLICIT CONFIGURATION CONFIRMATION"
            if preview.ready_for_confirmation
            else "BLOCKED"
        )
        text = [
            f"Prepare preview: {state}",
            "Scope: configuration only; no live-run or device authorization",
            "",
            *(issue_lines or ["No typed-field errors."]),
            "",
            preview.admission_report.render_human_summary(),
        ]
        self.result.setPlainText("\n".join(text))

    @QtCore.Slot()
    def review_configuration(self) -> None:
        if getattr(self, "_runtime_locked", False):
            return
        try:
            self._sync_to_session()
            self._show_preview(self.session.preview())
        except (OSError, TypeError, ValueError) as exc:
            self.result.setPlainText(f"Prepare preview: BLOCKED\n\n{exc}")
        self._reveal_result()

    def confirm_live_assembly(self) -> bool:
        box = QtWidgets.QMessageBox(self)
        box.setObjectName("prepareLiveAssemblyConfirm")
        box.setWindowTitle("Start Live session")
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setText(
            "Start Live with the selected camera, pressure controller and confirmed mapping?"
        )
        box.setInformativeText("Offline and Pump Tester cannot run at the same time.")
        box.setStandardButtons(
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
        return box.exec() == QtWidgets.QMessageBox.StandardButton.Yes

    @QtCore.Slot()
    def confirm_configuration(self) -> None:
        if getattr(self, "_runtime_locked", False):
            return
        try:
            if getattr(self, "require_channel_alignment", False):
                self.channel_alignment.require_confirmed()
            self._sync_to_session()
            preview = self.session.preview()
            self._show_preview(preview)
            if not preview.ready_for_confirmation:
                self._reveal_result()
                return
            if not self.skip_live_assembly_prompt and not self.confirm_live_assembly():
                self.result.appendPlainText("\nLive occupancy was not confirmed.")
                self._reveal_result()
                return
            receipt = self.session.confirm()
            receipt_path = (
                Path(receipt.draft.output_root)
                / "run_evidence"
                / "desktop_prepare_receipt.json"
            )
            if getattr(self, "require_channel_alignment", False):
                paths = receipt.save_bundle(receipt_path, confirmed_roi=self.channel_alignment.require_confirmed())
            else:
                paths = receipt.save_bundle(receipt_path)
            self._show_confirmed_state(receipt)
            if getattr(self, "require_channel_alignment", False):
                self.result.appendPlainText("\nConfirmed camera geometry: " + self.channel_alignment.status.text())
            self.result.appendPlainText(
                "\nReceipt files:\n" + "\n".join(str(path) for path in paths)
            )
        except (OSError, TypeError, ValueError) as exc:
            self._mark_pending()
            self.result.setPlainText(f"Prepare confirmation: BLOCKED\n\n{exc}")
        self._reveal_result()

    @QtCore.Slot(bool)
    def _envelope_toggled(self, enabled: bool) -> None:
        self.envelope_min.setEnabled(enabled)
        self.envelope_max.setEnabled(enabled)
        self._mark_pending()

    @QtCore.Slot()
    def _browse_output(self) -> None:
        selected = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Select output root",
            self.directory_memory.start_path(DirectoryKey.LIVE_OUTPUT),
        )
        if selected:
            self.directory_memory.remember(
                DirectoryKey.LIVE_OUTPUT,
                selected,
                selected_file=False,
            )
            self.output_root.setText(selected)
            self._mark_pending()

    @QtCore.Slot()
    def _browse_template(self) -> None:
        selected, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select pressure template",
            self.directory_memory.start_path(DirectoryKey.PRESSURE_TEMPLATE),
            "Pressure workflow (*.json);;All files (*)",
        )
        if selected:
            self.directory_memory.remember(
                DirectoryKey.PRESSURE_TEMPLATE,
                selected,
                selected_file=True,
            )
            self.template_path.setText(selected)
            try:
                self._sync_to_session()
            except (OSError, TypeError, ValueError) as exc:
                self._mark_pending()
                self.result.setPlainText(f"Pressure template: BLOCKED\n\n{exc}")
                self.result_container.setVisible(True)

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        del snapshot

    def _reveal_result(self) -> None:
        self.receipt_toggle.setChecked(True)
        self.result_container.setVisible(True)


class DesktopPrepareShell(DesktopReadonlyShell):
    """S3 shell: editable Prepare, retained read-only Plan/Run/Review."""

    def __init__(
        self,
        session: PrepareConfigurationSession,
        *,
        settings: QtCore.QSettings | None = None,
        defer_pages: bool = False,
    ) -> None:
        self.prepare_session = session
        super().__init__(settings=settings)
        if not defer_pages:
            self._build_prepare_page(session)

    def _build_prepare_page(self, session) -> None:
        previous = self.prepare_page
        scroll = self.route_host("prepare")
        if not isinstance(scroll, QtWidgets.QScrollArea):
            raise TypeError("S2 Prepare host is not a scroll area")
        self.prepare_page = PrepareConfigurationPage(
            session,
            settings=self.settings,
        )
        self.page_by_stage["prepare"] = self.prepare_page
        scroll.takeWidget()
        previous.deleteLater()
        scroll.setWidget(self.prepare_page)
        self.setWindowTitle("Dataset Builder — Prepare (Offline Preview)")
        self.global_stop.setText("STOP · UNAVAILABLE BEFORE S5")
        self.global_stop.setToolTip(
            "S3 confirms configuration only. Runtime controls arrive in an authorized S5 slice."
        )
        self.prepare_page.confirmationChanged.connect(self._prepare_state_changed)

    def _navigate_to_row(self, row: int) -> None:
        if not 0 <= row < self.pages.count():
            return
        self._set_page_index(row)
        stage = self.route_id_at(row)
        message = (
            "Prepare configuration · offline S3 candidate"
            if stage == "prepare"
            else f"Viewing {stage.title()} · read-only fixture projection"
        )
        self.statusBar().showMessage(message, 1800)

    @QtCore.Slot(bool)
    def _prepare_state_changed(self, confirmed: bool) -> None:
        self.statusBar().showMessage(
            "Prepare confirmed; hardware admission pending"
            if confirmed
            else "Prepare values are not confirmed for this run",
            2500,
        )


def run_production_prepare_admission(
    session: PrepareConfigurationSession,
    *,
    settings_root: str | Path,
) -> PrepareReceipt | None:
    """Return only a Qt-confirmed receipt; closing the window cancels startup."""

    from config.legacy_prepare_settings import legacy_prepare_settings_path

    settings_path = legacy_prepare_settings_path(settings_root)
    instance = QtWidgets.QApplication.instance()
    app = (
        instance
        if isinstance(instance, QtWidgets.QApplication)
        else QtWidgets.QApplication(["dataset-builder-prepare"])
    )
    shell = DesktopPrepareShell(
        session,
        settings=QtCore.QSettings(
            str(settings_path),
            QtCore.QSettings.Format.IniFormat,
        ),
    )
    shell.setWindowTitle("Dataset Builder  Prepare")
    confirmed = {"value": False}

    def finish(ready: bool) -> None:
        if ready:
            confirmed["value"] = True
            QtCore.QTimer.singleShot(0, shell.close)

    shell.prepare_page.confirmationChanged.connect(finish)
    shell.show()
    app.exec()
    return session.confirmed_receipt if confirmed["value"] else None


__all__ = [
    "PrepareConfigurationPage",
    "DesktopPrepareShell",
    "run_production_prepare_admission",
]
