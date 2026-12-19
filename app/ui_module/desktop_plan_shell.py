"""Device-free Desktop-S4 host for the accepted Pressure Workflow Studio.

The host embeds the existing Qt Studio as the Plan workbench.  It does not own
or import a pressure executor, camera, pump, recorder, writer, or run-command
dispatcher.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from automation_module.sequences.pressure_plan_document import PressurePlanDocument
from ui_module.pressure_workflow_studio_qt import PressureWorkflowQtWindow
from PySide6 import QtCore, QtWidgets
from runtime_module.prepare_configuration import PrepareConfigurationSession

from ui_module.live_run_snapshot import LiveRunSnapshot
from ui_module.pressure_workflow_design_system import (
    PRESSURE_WORKFLOW_DARK,
    PRESSURE_WORKFLOW_LIGHT,
)
from ui_module.desktop_prepare_shell import DesktopPrepareShell
from ui_module.desktop_theme import ACADEMIC_INSTRUMENT_DARK


class EmbeddedPressureWorkflowStudio(PressureWorkflowQtWindow):
    """Host adapter that preserves Studio behavior inside the Plan page."""

    def __init__(
        self,
        *,
        document: PressurePlanDocument | None = None,
        document_path: str | Path | None = None,
        settings: QtCore.QSettings | None = None,
    ) -> None:
        super().__init__(
            document=document,
            acquire_lock=False,
            settings=settings,
            offer_initial_channel_setup=False,
        )
        self.setObjectName("embeddedPressureWorkflowStudio")
        self.setWindowFlags(QtCore.Qt.WindowType.Widget)
        self.setMinimumSize(0, 0)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self.actions_by_id["theme_light"].setVisible(False)
        self.actions_by_id["theme_dark"].setVisible(False)
        if document_path is not None:
            self.document_path = Path(document_path)
            self._refresh_window_identity()
            self._mark_saved()

        close_action = self.actions_by_id["close"]
        close_action.triggered.disconnect()
        close_action.triggered.connect(self.close_current_document)
        QtCore.QTimer.singleShot(0, self.fit_workflow)

    @QtCore.Slot()
    def close_current_document(self) -> None:
        """Close the hosted document without closing the application shell."""

        if not self._allow_plan_edit():
            return
        if not self._confirm_save_before_replacing("closing the current pressure plan"):
            return
        if not self._allow_plan_edit():
            return
        self.document_path = None
        self._channel_structure_lock = None
        self._phase_clipboard = None
        self._history = []
        self._history_index = -1
        self._replace_document(PressurePlanDocument(), remember=True)
        self._mark_saved()
        self._show_status("Current pressure plan closed")

    def request_host_close(self) -> bool:
        """Run the Studio dirty-document gate before its parent shell exits."""

        return bool(self.close())


class PlanStudioPage(QtWidgets.QWidget):
    """Plan page whose primary work surface is the accepted Qt Studio."""

    def __init__(
        self,
        *,
        document: PressurePlanDocument | None = None,
        document_path: str | Path | None = None,
        settings: QtCore.QSettings | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("workflowPage")
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(10)

        heading = QtWidgets.QLabel()
        heading.setObjectName("pageLead")
        heading.setWordWrap(True)
        heading.hide()
        self.context = QtWidgets.QLabel(self)
        self.context.hide()
        self.context.setObjectName("pageLead")
        self.context.setWordWrap(True)
        self.heading = heading
        outer.addWidget(heading)

        self.studio = EmbeddedPressureWorkflowStudio(
            document=document,
            document_path=document_path,
            settings=settings,
        )
        outer.addWidget(self.studio, 1)

    def apply_snapshot(self, snapshot: LiveRunSnapshot) -> None:
        """Project run identity without replacing or editing the author document."""

        plan = snapshot.section("plan")
        plan_id = str(plan.get("plan_id") or "No selected runtime plan")
        schema = str(plan.get("schema_version") or "—")
        validation = str(plan.get("validation_state") or "unknown")
        compatibility = str(plan.get("compatibility_state") or "unknown")
        reason = self.studio.plan_edit_block_reason()
        self.studio.setEnabled(not reason)
        self.studio.setToolTip(reason)
        self.heading.setText(reason)
        self.heading.setVisible(bool(reason))
        self.context.setText(
            f"Runtime selection · {plan_id} · schema {schema} · "
            f"{validation} / {compatibility}" + (f" · {reason}" if reason else "")
        )

    def request_host_close(self) -> bool:
        return self.studio.request_host_close()


class DesktopPlanShell(DesktopPrepareShell):
    """S4 shell with typed Prepare and an embedded pressure-plan workbench."""

    def __init__(
        self,
        session: PrepareConfigurationSession,
        *,
        plan_document: PressurePlanDocument | None = None,
        plan_document_path: str | Path | None = None,
        settings: QtCore.QSettings | None = None,
        studio_settings: QtCore.QSettings | None = None,
        defer_pages: bool = False,
    ) -> None:
        super().__init__(session, settings=settings, defer_pages=defer_pages)
        if not defer_pages:
            self._build_plan_page(plan_document, plan_document_path, studio_settings)

    def _build_plan_page(self, plan_document, plan_document_path, studio_settings):
        self.plan_page = PlanStudioPage(
            document=plan_document,
            document_path=plan_document_path,
            settings=studio_settings,
        )
        self.page_by_stage["plan"] = self.plan_page
        self.replace_route_host("plan", self.plan_page)
        self.setWindowTitle("Dataset Builder — Plan (Offline S4)")
        if not getattr(self, "_building_pages", False):
            self._apply_theme()

    def _apply_theme(self) -> None:
        super()._apply_theme()
        if hasattr(self, "plan_page") and isinstance(self.plan_page, PlanStudioPage):
            studio_theme = (
                PRESSURE_WORKFLOW_DARK
                if self._theme is ACADEMIC_INSTRUMENT_DARK
                else PRESSURE_WORKFLOW_LIGHT
            )
            if self.plan_page.studio.theme_key != studio_theme:
                self.plan_page.studio.set_theme(studio_theme, remember=False)
            else:
                self.plan_page.studio._apply_style()

    def closeEvent(self, event: Any) -> None:
        if not self.plan_page.request_host_close():
            event.ignore()
            return
        event.accept()


__all__ = [
    "EmbeddedPressureWorkflowStudio",
    "PlanStudioPage",
    "DesktopPlanShell",
]
