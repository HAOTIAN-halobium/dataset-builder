"""Production client of the deterministic, import-free Adapter Workbench."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from PySide6 import QtCore, QtWidgets

from runtime_module import adapter_workbench as workbench


class AdvancedAdapterWorkbenchPage(QtWidgets.QWidget):
    candidate_created = QtCore.Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("adapterWorkbench")
        self.setProperty("shellFormSurface", True)
        self.workspace: Path | None = None
        self.project: dict = {}
        layout = QtWidgets.QVBoxLayout(self)
        title = QtWidgets.QLabel("ADAPTER GENERATOR")
        title.setObjectName("productTitle")
        layout.addWidget(title)
        lead = QtWidgets.QLabel("Select local Python COMPONENT sources, review interface evidence, then generate an isolated candidate. No COMPONENT is loaded here.")
        lead.setWordWrap(True)
        layout.addWidget(lead)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs, 1)
        setup = QtWidgets.QWidget()
        self.setup_page = setup
        form = QtWidgets.QFormLayout(setup)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.source = self._path_field(form, "COMPONENT source directory", "awbSource", False)
        self.output = self._path_field(form, "New candidate directory", "awbOutput", True)
        self.identity = QtWidgets.QLineEdit()
        self.identity.setObjectName("awbIdentity")
        self.identity.setPlaceholderText("e.g. lab_pressure_candidate")
        form.addRow("Candidate ID", self.identity)
        self.device = QtWidgets.QComboBox()
        self.device.setObjectName("awbDevice")
        self.device.addItem("Pressure controller", "pressure_controller")
        self.device.addItem("Camera", "camera")
        form.addRow("Device type", self.device)
        self.version = QtWidgets.QLineEdit()
        self.version.setObjectName("awbVersion")
        form.addRow("COMPONENT version (from source)", self.version)
        self.reference = QtWidgets.QLineEdit()
        self.reference.setObjectName("awbReference")
        self.reference.setPlaceholderText("Document title, version and location; not an output path")
        form.addRow("Source / documentation", self.reference)
        self.scan = QtWidgets.QPushButton("INSPECT SOURCES")
        self.scan.setObjectName("awbInspect")
        self.scan.clicked.connect(self._inspect)
        form.addRow(self.scan)
        self.tabs.addTab(setup, "1. COMPONENT sources")
        self.inventory = QtWidgets.QPlainTextEdit()
        self.inventory.setReadOnly(True)
        self.tabs.addTab(self.inventory, "2. Interfaces")
        mapping_page = QtWidgets.QWidget()
        mapping_layout = QtWidgets.QVBoxLayout(mapping_page)
        hint = QtWidgets.QLabel("Complete the mapping using the listed source locations. Empty fields are unresolved; function names alone do not establish units or safe behavior.")
        hint.setWordWrap(True)
        mapping_layout.addWidget(hint)
        self.load = QtWidgets.QPushButton("OPEN MAPPING JSON…")
        self.load.setObjectName("awbLoadMapping")
        self.load.clicked.connect(self._load_mapping)
        mapping_layout.addWidget(self.load)
        symbol_row = QtWidgets.QHBoxLayout()
        self.operation = QtWidgets.QComboBox()
        self.operation.addItems(["open", "close", "set_pressure", "get_pressure", "start", "read", "release"])
        self.symbol = QtWidgets.QComboBox()
        self.symbol.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.symbol.setMinimumContentsLength(20)
        use_symbol = QtWidgets.QPushButton("USE SYMBOL")
        use_symbol.setObjectName("awbUseSymbol")
        use_symbol.clicked.connect(self._use_symbol)
        symbol_row.addWidget(self.operation)
        symbol_row.addWidget(self.symbol, 1)
        symbol_row.addWidget(use_symbol)
        mapping_layout.addLayout(symbol_row)
        self.editor = QtWidgets.QPlainTextEdit()
        self.editor.setObjectName("awbMapping")
        self.editor.textChanged.connect(self._invalidate)
        mapping_layout.addWidget(self.editor, 1)
        self.confirm = QtWidgets.QCheckBox("I checked units, channels / image format, return codes and stop / release against the cited sources.")
        self.confirm.setObjectName("awbConfirm")
        self.confirm.setEnabled(False)
        self.confirm.toggled.connect(self._ready)
        mapping_layout.addWidget(self.confirm)
        commands = QtWidgets.QHBoxLayout()
        self.validate = QtWidgets.QPushButton("CHECK MAPPING")
        self.validate.setObjectName("awbValidate")
        self.validate.clicked.connect(self._validate)
        self.generate = QtWidgets.QPushButton("GENERATE CANDIDATE")
        self.generate.setObjectName("awbGenerate")
        self.generate.setEnabled(False)
        self.generate.clicked.connect(self._generate)
        commands.addWidget(self.validate)
        commands.addWidget(self.generate)
        mapping_layout.addLayout(commands)
        self.tabs.addTab(mapping_page, "3. Mapping & confirmation")
        self.result = QtWidgets.QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setObjectName("awbResult")
        self.tabs.addTab(self.result, "4. Results")
        self.status = QtWidgets.QLabel("Select a source directory and an empty output directory outside the application.")
        self.status.setWordWrap(True)
        self.status.setObjectName("awbStatus")
        layout.addWidget(self.status)
        self.reset = QtWidgets.QPushButton("NEW CANDIDATE")
        self.reset.setObjectName("awbNew")
        self.reset.clicked.connect(self._reset)
        layout.addWidget(self.reset)

    def _path_field(self, form: QtWidgets.QFormLayout, label: str, name: str,
                    output: bool) -> QtWidgets.QLineEdit:
        row = QtWidgets.QWidget()
        box = QtWidgets.QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        field = QtWidgets.QLineEdit()
        field.setObjectName(name)
        browse = QtWidgets.QPushButton("Browse…")
        browse.setObjectName(name + "Browse")
        def choose() -> None:
            selected = QtWidgets.QFileDialog.getExistingDirectory(self, label, field.text())
            if selected:
                field.setText(str(Path(selected) / "adapter_candidate") if output else selected)
        browse.clicked.connect(choose)
        box.addWidget(field, 1)
        box.addWidget(browse)
        form.addRow(label, row)
        return field

    def _invalidate(self) -> None:
        self.confirm.setChecked(False)
        self.confirm.setEnabled(False)
        self.generate.setEnabled(False)

    def _ready(self) -> None:
        self.generate.setEnabled(self.workspace is not None and self.confirm.isChecked())

    def _inspect(self) -> None:
        try:
            if not self.source.text().strip() or not self.output.text().strip():
                raise workbench.WorkbenchError("Source and output directories are required")
            if not self.version.text().strip() or not self.reference.text().strip():
                raise workbench.WorkbenchError("COMPONENT version and source reference are required")
            root = Path(self.output.text()).resolve()
            self.project = workbench.initialize_workspace(root,
                adapter_id=self.identity.text().strip(), device_class=self.device.currentData(),
                source_root=self.source.text(), source_reference=self.reference.text(), license_status="unknown")
            self.workspace = root
            self.project["component_version"] = self.version.text().strip()
            workbench.write_json(root / "workbench.json", self.project)
            inventory = workbench.inspect_python_sources(root)
            self.inventory.setPlainText(json.dumps(inventory, indent=2, ensure_ascii=False))
            self.symbol.clear()
            for file in inventory["files"]:
                for item in file["definitions"]:
                    self.symbol.addItem(f"{item['symbol']} ({file['path']}:{item['line']})", item["symbol"])
            draft = workbench.mapping_draft(self.project)
            draft["component_version"] = self.project["component_version"]
            self.editor.setPlainText(json.dumps(draft, indent=2, ensure_ascii=False))
            self.setup_page.setEnabled(False)
            self.tabs.setCurrentIndex(1)
            self.status.setText(f"{len(inventory['files'])} Python source files inspected. {inventory['binding_status']}. Review signatures and complete the mapping.")
        except Exception as exc:
            self.status.setText(f"BLOCKED: {exc}")

    def _load_mapping(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open interface mapping", "", "JSON (*.json)")
        if path:
            try:
                self.editor.setPlainText(json.dumps(workbench.read_json(path), indent=2, ensure_ascii=False))
            except Exception as exc:
                self.status.setText(f"BLOCKED: {exc}")

    def _use_symbol(self) -> None:
        try:
            value = json.loads(self.editor.toPlainText())
            symbol = self.symbol.currentData()
            if not symbol:
                raise workbench.WorkbenchError("Select an inspected symbol first")
            value["symbols"][self.operation.currentText()] = symbol
            self.editor.setPlainText(json.dumps(value, indent=2, ensure_ascii=False))
            self.status.setText("Symbol selected. Confirm calling convention and semantics from its source before checking.")
        except Exception as exc:
            self.status.setText(f"BLOCKED: {exc}")

    def _mapping(self) -> dict:
        value = json.loads(self.editor.toPlainText())
        if not isinstance(value, dict):
            raise workbench.WorkbenchError("Mapping must be a JSON object")
        for key in ("adapter_id", "device_class", "component_version", "source_reference"):
            if value.get(key) != self.project.get(key):
                raise workbench.WorkbenchError(f"{key} must match the inspected COMPONENT workspace")
        return value

    def _validate(self) -> None:
        self._invalidate()
        try:
            if self.workspace is None:
                raise workbench.WorkbenchError("Inspect sources first")
            result = workbench.validate_reviewed_mapping(self._mapping())
            self.result.setPlainText(json.dumps(result.to_dict(), indent=2))
            self.confirm.setEnabled(result.valid)
            self.status.setText("Mapping checks passed. Review and confirm before generation." if result.valid else "BLOCKED: " + "; ".join(result.errors))
        except Exception as exc:
            self.status.setText(f"BLOCKED: {exc}")

    def _generate(self) -> None:
        try:
            if self.workspace is None or not self.confirm.isChecked():
                raise workbench.WorkbenchError("Explicit mapping confirmation is required")
            mapping = self._mapping()
            mapping["source_review_required"] = True
            mapping["component_source_root"] = str(Path(self.project["source_root"]).resolve())
            checked = workbench.validate_reviewed_mapping(mapping)
            if not checked.valid:
                raise workbench.WorkbenchError("; ".join(checked.errors))
            workbench.write_json(self.workspace / "reviewed_mapping.json", mapping)
            result = workbench.generate_candidate(self.workspace, self.workspace / "reviewed_mapping.json")
            result["capability_report"] = workbench.capability_report(result["candidate_dir"])
            workbench.write_json(self.workspace / "ui_result.json", result)
            self.candidate_created.emit(result["candidate_dir"])
            self.result.setPlainText(json.dumps(result, indent=2, ensure_ascii=False))
            self.tabs.setCurrentIndex(3)
            self._invalidate()
            self.status.setText(f"Candidate saved to {result['candidate_dir']}. Not enabled for production; hardware validation remains separate.")
        except Exception as exc:
            self.status.setText(f"BLOCKED: {exc}")

    def _reset(self) -> None:
        self.workspace = None
        self.project = {}
        self._invalidate()
        self.setup_page.setEnabled(True)
        self.output.clear()
        self.editor.clear()
        self.inventory.clear()
        self.result.clear()
        self.tabs.setCurrentIndex(0)
        self.status.setText("Choose a new output directory. Previous candidates are preserved.")


class AdapterWorkbenchPage(QtWidgets.QWidget):
    """Inspect any source folder; generate only from a source-backed mapping."""
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("adapterWorkbench")
        self.setProperty("shellFormSurface", True)
        self.identified: dict = {}
        self.mapping_payload: dict = {}
        outer = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("ADAPTER SETUP")
        title.setObjectName("productTitle")
        self.advanced_toggle = QtWidgets.QPushButton("Advanced / developer tools")
        self.advanced_toggle.setObjectName("awbAdvanced")
        self.advanced_toggle.clicked.connect(self._toggle_advanced)
        top.addWidget(title, 1)
        top.addWidget(self.advanced_toggle)
        outer.addLayout(top)
        self.mode = QtWidgets.QStackedWidget()
        outer.addWidget(self.mode, 1)
        wizard = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(wizard)
        lead = QtWidgets.QLabel("Inspect COMPONENT material, see what is missing, and create a separate adapter when a source-backed mapping is ready. No installed vendor COMPONENT is required for inspection.")
        lead.setWordWrap(True)
        layout.addWidget(lead)
        self.steps = QtWidgets.QStackedWidget()
        layout.addWidget(self.steps, 1)
        source_page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(source_page)
        form.addRow(QtWidgets.QLabel("1. Choose files"))
        self.source = self._folder(form, "Manufacturer's COMPONENT folder", "wizardSource")
        self.output = self._folder(form, "Save adapter copies in", "wizardOutput")
        self.device_class = QtWidgets.QComboBox()
        self.device_class.setObjectName("wizardDeviceClass")
        self.device_class.addItem("Pressure controller", "pressure_controller")
        self.device_class.addItem("Camera", "camera")
        self.device_class.currentIndexChanged.connect(self._invalidate)
        form.addRow("Device type", self.device_class)
        mapping_row = QtWidgets.QWidget()
        mapping_layout = QtWidgets.QHBoxLayout(mapping_row)
        mapping_layout.setContentsMargins(0, 0, 0, 0)
        self.mapping_path = QtWidgets.QLineEdit()
        self.mapping_path.setReadOnly(True)
        self.mapping_path.setObjectName("wizardMappingPath")
        self.mapping_path.setPlaceholderText("Optional: completed mapping from your maintainer")
        mapping_layout.addWidget(self.mapping_path, 1)
        load_mapping = QtWidgets.QPushButton("Browse…")
        load_mapping.setObjectName("wizardLoadMapping")
        load_mapping.clicked.connect(self._load_completed_mapping)
        clear_mapping = QtWidgets.QPushButton("Clear")
        clear_mapping.setObjectName("wizardClearMapping")
        clear_mapping.clicked.connect(self._clear_completed_mapping)
        mapping_layout.addWidget(clear_mapping)
        mapping_layout.addWidget(load_mapping)
        form.addRow("Completed mapping", mapping_row)
        self.reference = QtWidgets.QLineEdit()

        note = QtWidgets.QLabel("Source files are enough to inspect. Without a completed mapping, export the diagnostic report for help; you do not need to write code.")
        note.setWordWrap(True)
        form.addRow(note)
        self.inspect = QtWidgets.QPushButton("IDENTIFY COMPONENT →")
        self.inspect.setObjectName("wizardIdentify")
        self.inspect.clicked.connect(self._identify)
        form.addRow(self.inspect)
        self.steps.addWidget(source_page)
        review = QtWidgets.QWidget()
        review_layout = QtWidgets.QVBoxLayout(review)
        review_layout.addWidget(QtWidgets.QLabel("2. Inspection and missing items"))
        self.summary = QtWidgets.QLabel()
        self.summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        review_layout.addWidget(self.summary)
        self.confirm = QtWidgets.QCheckBox("I confirm this COMPONENT and its maintainer-reviewed mapping / reference. Create a separate candidate; do not enable it.")
        self.confirm.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        self.confirm.setObjectName("wizardConfirm")
        self.confirm.toggled.connect(lambda checked: self.generate.setEnabled(checked and bool(self.identified.get("generation_ready"))))
        review_layout.addWidget(self.confirm)
        self.generate = QtWidgets.QPushButton("CREATE AND CHECK ADAPTER COPY")
        self.generate.setObjectName("wizardGenerate")
        self.generate.setEnabled(False)
        self.generate.clicked.connect(self._generate)
        review_layout.addWidget(self.generate)
        review_layout.addStretch(1)
        back = QtWidgets.QPushButton("← Change folders")
        back.setObjectName("wizardBack")
        back.clicked.connect(self._back)
        review_layout.addWidget(back)
        self.steps.addWidget(review)
        results = QtWidgets.QWidget()
        results_layout = QtWidgets.QVBoxLayout(results)
        results_layout.addWidget(QtWidgets.QLabel("3. Adapter copy saved"))
        self.result = QtWidgets.QLabel()
        self.result.setObjectName("wizardResult")
        self.result.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        results_layout.addWidget(self.result)
        results_layout.addStretch(1)
        again = QtWidgets.QPushButton("SET UP ANOTHER COMPONENT")
        again.setObjectName("wizardAgain")
        again.clicked.connect(self._back)
        results_layout.addWidget(again)
        self.steps.addWidget(results)
        self.status = QtWidgets.QLabel("Select the COMPONENT folder and a place to save the copy. No device will be connected.")
        self.status.setObjectName("wizardStatus")
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.mode.addWidget(wizard)
        self.advanced = AdvancedAdapterWorkbenchPage()
        self.advanced.setObjectName("advancedAdapterWorkbench")
        self.mode.addWidget(self.advanced)
        from ui_module.adapter_diagnostics_qt import AdapterDiagnosticsPanel
        self.diagnostics = AdapterDiagnosticsPanel(
            lambda: self.source.text() if self.mode.currentIndex() == 0 else self.advanced.source.text(), self)
        outer.addWidget(self.diagnostics)
        self.source.textChanged.connect(self.diagnostics.invalidate)
        self.advanced.source.textChanged.connect(self.diagnostics.invalidate)
        self.mode.currentChanged.connect(self.diagnostics.invalidate)
        self.advanced.candidate_created.connect(self._candidate_diagnostics)

    def _candidate_diagnostics(self, path: str) -> None:
        self.diagnostics.candidate.setText(path)
        self.diagnostics.refresh()

    def _folder(self, form: QtWidgets.QFormLayout, label: str, name: str) -> QtWidgets.QLineEdit:
        row = QtWidgets.QWidget()
        box = QtWidgets.QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        field = QtWidgets.QLineEdit()
        field.setObjectName(name)
        field.textChanged.connect(self._invalidate)
        button = QtWidgets.QPushButton("Browse…")
        button.setObjectName(name + "Browse")
        def browse() -> None:
            chosen = QtWidgets.QFileDialog.getExistingDirectory(self, label, field.text())
            if chosen:
                field.setText(chosen)
        button.clicked.connect(browse)
        box.addWidget(field, 1)
        box.addWidget(button)
        form.addRow(label, row)
        return field

    def _invalidate(self) -> None:
        self.identified = {}
        self.confirm.setChecked(False)
        self.generate.setEnabled(False)

    def _back(self) -> None:
        self._invalidate()
        self.steps.setCurrentIndex(0)
        self.status.setText("Choose folders, then identify the COMPONENT again. Previous copies are preserved.")

    def _toggle_advanced(self) -> None:
        self._back()
        advanced = self.mode.currentIndex() == 0
        self.mode.setCurrentIndex(1 if advanced else 0)
        self.advanced_toggle.setText("← Guided setup" if advanced else "Advanced / developer tools")

    def _identify(self) -> None:
        try:
            self._inspect_for_review()
        except Exception as exc:
            self._invalidate()
            self.status.setText(f"Inspection needs attention: {exc}")

    def _inspect_for_review(self) -> None:
        from runtime_module.adapter_workbench_profiles import identify_component
        self._invalidate()
        self.diagnostics.candidate.clear()
        self.diagnostics.refresh()
        identified = identify_component(self.source.text(), self.reference.text())
        self.status.setText(identified["message"])
        if not identified["inspection"]["source_available"]:
            return
        mapping = self._completed_mapping()
        errors: list[str] = []
        if mapping:
            checked = workbench.validate_reviewed_mapping(mapping)
            errors = list(checked.errors)
            ready = checked.valid
        else:
            ready = bool(identified["supported"]) and self.device_class.currentData() == "pressure_controller"
            if not ready:
                errors = ["A source-backed mapping is still needed. Preview/export the diagnostic report below and send it to your maintainer."]
        identified["generation_ready"] = ready
        identified["mapping_snapshot"] = mapping
        self.identified = identified
        self.confirm.setEnabled(ready)
        self.summary.setText(
            identified["inspection"]["message"] + "\n\n" +
            ("Mapping checks passed. Review the supplied evidence before confirming.\n" if ready else "Missing items:\n" + "\n".join(errors)) +
            "\nNo COMPONENT loaded. No device connected or candidate enabled.")
        self.status.setText("Inspection complete. Confirm the reviewed mapping to create a copy." if ready
                            else "Inspection complete. Export the missing items or load a completed mapping.")
        self.steps.setCurrentIndex(1)

    def _load_completed_mapping(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open maintainer mapping", "", "Mapping JSON (*.json)")
        if not path:
            return
        self._invalidate()
        self.mapping_payload = {}
        self.mapping_path.clear()
        try:
            self.mapping_payload = workbench.read_json(path)
            self.mapping_path.setText(path)
            self.status.setText("Mapping loaded. Identify the COMPONENT again; confirmation was cleared.")
        except Exception as exc:
            self.status.setText(f"Cannot read mapping: {exc}")

    def _completed_mapping(self) -> dict:
        if not self.mapping_payload:
            return {}
        mapping = workbench.read_json(self.mapping_path.text())
        if mapping.get("device_class") != self.device_class.currentData():
            raise workbench.WorkbenchError("Mapping device type differs from the selected device type")
        selected = str(Path(self.source.text()).resolve())
        bound = mapping.get("component_source_root") or mapping.get("source_root")
        if bound and Path(str(bound)).resolve() != Path(selected):
            raise workbench.WorkbenchError("Mapping belongs to a different source folder; ask the maintainer to recheck it")
        mapping.update(source_review_required=True, component_source_root=selected)
        return mapping

    def _clear_completed_mapping(self) -> None:
        self.mapping_payload = {}
        self.mapping_path.clear()
        self._invalidate()

    def _generate(self) -> None:
        from runtime_module.adapter_workbench_profiles import identify_component, profile_mapping
        try:
            if not self.confirm.isChecked() or not self.identified:
                raise workbench.WorkbenchError("Identify the COMPONENT and confirm the selected folder first.")
            if not self.output.text().strip():
                raise workbench.WorkbenchError("Choose where to save the adapter copy using Browse.")
            current = identify_component(self.source.text(), self.reference.text())
            snapshot = {k: v for k, v in self.identified.items() if k not in {"generation_ready", "mapping_snapshot"}}
            completed = self._completed_mapping()
            if current != snapshot or completed != self.identified.get("mapping_snapshot"):
                self._back()
                raise workbench.WorkbenchError("The COMPONENT files changed. Identify the folder again before continuing.")
            if not self.identified.get("generation_ready"):
                raise workbench.WorkbenchError("Resolve the reported mapping items first")
            mapping = completed or profile_mapping(current, "reviewed_pressure_" + uuid4().hex[:12])
            checked = workbench.validate_reviewed_mapping(mapping)
            if not checked.valid:
                raise workbench.WorkbenchError("; ".join(checked.errors))
            adapter_id = "candidate_" + uuid4().hex[:12]
            mapping["adapter_id"] = adapter_id
            mapping["source_review_required"] = True
            root = Path(self.output.text()).resolve() / adapter_id
            workbench.initialize_workspace(root, adapter_id=adapter_id,
                device_class=mapping["device_class"], source_root=self.source.text(),
                source_reference=mapping["source_reference"], license_status="review_required_before_distribution")
            workbench.inspect_python_sources(root)
            workbench.write_json(root / "reviewed_mapping.json", mapping)
            result = workbench.generate_candidate(root, root / "reviewed_mapping.json")
            self.diagnostics.candidate.setText(result["candidate_dir"])
            self.diagnostics.refresh()
            checks = workbench.check_candidate_files(result["candidate_dir"])
            if not checks["valid"]:
                raise workbench.WorkbenchError("Generated files need maintainer review: " + "; ".join(checks["errors"]))
            workbench.write_json(root / "guided_result.json", {**result, "file_checks": checks,
                "implementation_origin": "optional_reviewed_profile" if "profile_id" in mapping else "explicit_source_mapping", "component_loaded": False})
            self.result.setText(
                "✓ Adapter copy created; initial file and declaration checks passed.\n\n"
                f"Saved in:\n{root}\n\n"
                "Not yet checked: device connection, channels, limits, pressure readings, stopping and release.\n\n"
                "Next: preview the assistance materials below and share them with a maintainer.\n"
                "The copy is not enabled automatically; the existing production adapter is unchanged.")
            self.confirm.setChecked(False)
            self.steps.setCurrentIndex(2)
            self.status.setText("Initial file checks passed. Current recheck results appear below. Hardware has not been connected.")
        except Exception as exc:
            self.confirm.setChecked(False)
            self.status.setText(f"Cannot create the copy: {exc}")
