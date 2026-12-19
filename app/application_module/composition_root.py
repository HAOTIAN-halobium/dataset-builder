"""Single composition root for the DatasetBuilder seven-route Qt application."""

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT, frontend_ini, SETTINGS_ROOT, product_path_text, roi_templates_for_settings
from config.pressure_studio_settings import pressure_studio_settings

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtWidgets

from application_module.application_lifecycle import ApplicationLifecycle
from application_module.engineering_pressure_check import (
    EngineeringPressureCheckSession,
    EngineeringPressureProvider,
)
from application_module.operation_coordinator import OperationCoordinator
from application_module.registries import (
    ProviderCatalog,
    ProviderMode,
    ProviderPort,
    ProviderState,
    RouteRegistry,
    ServiceKey,
    ServiceRegistry,
    build_provider_catalog,
    build_route_registry,
)
from automation_module.sequences.pressure_plan_compiler import (
    load_pressure_plan_for_studio,
)
from runtime_module.live_ui_event_boundary import LiveUiEventBoundary
from runtime_module.operator_command_registry import CommandRegistry
from runtime_module.prepare_configuration import PrepareConfigurationSession
from ui_module.desktop_run_control_shell import (
    DesktopCommandRouter,
    DesktopRunControlShell,
)


@dataclass(frozen=True)
class FrontendBuildOptions:
    run_trace: Any | None = None
    provider_mode: ProviderMode = ProviderMode.PRODUCTION
    settings_root: Path = SETTINGS_ROOT
    builder_config_path: Path | None = None
    prepare_request: Mapping[str, Any] | None = None
    pressure_plan_path: Path | None = None
    command_submitter: Callable[..., Any] | None = None
    engineering_pressure_provider: EngineeringPressureProvider | None = None
    engineering_pressure_remote: Mapping[str, Any] | None = None
    window_title: str = "Dataset Builder"


@dataclass
class FrontendApplication:
    shell: DesktopRunControlShell
    routes: RouteRegistry
    providers: ProviderCatalog
    services: ServiceRegistry
    lifecycle: ApplicationLifecycle
    operation_coordinator: OperationCoordinator
    session: PrepareConfigurationSession
    mode: ProviderMode
    boundary: LiveUiEventBoundary | None
    engineering_session: EngineeringPressureCheckSession | None = None
    runtime_host: Any | None = None
    run_trace: Any | None = None

    def show(self) -> None:
        if self.lifecycle.state.value == "created":
            self.lifecycle.mark_running()
        self.shell.show()
        self.shell.raise_()
        self.shell.activateWindow()

    def service_once(self) -> int:
        host = self.runtime_host
        if host is not None and host.production_service.assembled:
            return 0
        if self.boundary is None:
            return 0
        outcomes = self.boundary.drain(max_commands=16, time_budget_sec=0.01)
        if outcomes:
            self.shell.apply_command_outcomes(outcomes)
        return len(outcomes)

    def close(self, reason: str = "application_close") -> None:
        self.lifecycle.prepare_close(reason)
        self.shell.close()


ROUTE_REGISTRY = ServiceKey("route_registry", RouteRegistry)
PROVIDER_CATALOG = ServiceKey("provider_catalog", ProviderCatalog)
SERVICE_REGISTRY = ServiceKey("service_registry", ServiceRegistry)
COMMAND_REGISTRY = ServiceKey("command_registry", CommandRegistry)
PREPARE_SESSION = ServiceKey("prepare_session", PrepareConfigurationSession)
OPERATION_COORDINATOR = ServiceKey("operation_coordinator", OperationCoordinator)
APPLICATION_LIFECYCLE = ServiceKey("application_lifecycle", ApplicationLifecycle)
ENGINEERING_PRESSURE_CHECK = ServiceKey(
    "engineering_pressure_check", EngineeringPressureCheckSession
)
SHELL = ServiceKey("shell", DesktopRunControlShell)
COMMAND_BOUNDARY = ServiceKey("command_boundary", LiveUiEventBoundary)


def _unavailable_dispatcher(
    source: str,
) -> Callable[[str, tuple[Any, ...], dict[str, Any]], object]:
    def dispatch(action: str, _args: tuple[Any, ...], _kwargs: dict[str, Any]) -> object:
        raise RuntimeError(f"{source}.{action} is NOT BOUND in this provider")

    return dispatch


def _application_dispatcher(
    lifecycle: ApplicationLifecycle,
) -> Callable[[str, tuple[Any, ...], dict[str, Any]], object]:
    def dispatch(action: str, _args: tuple[Any, ...], _kwargs: dict[str, Any]) -> object:
        if action != "request_controlled_exit":
            raise RuntimeError(f"application.{action} is not bound")
        return lifecycle.request_close(action)

    return dispatch


def _fixture_dispatcher(
    source: str,
) -> Callable[[str, tuple[Any, ...], dict[str, Any]], object]:
    def dispatch(action: str, _args: tuple[Any, ...], _kwargs: dict[str, Any]) -> object:
        return {"simulated": True, "source": source, "action": action}

    return dispatch


def _load_session(options: FrontendBuildOptions) -> PrepareConfigurationSession:
    config_path = options.builder_config_path or options.settings_root / "builder_config.json"
    if options.prepare_request is not None:
        return PrepareConfigurationSession.from_request(
            options.prepare_request,
            config_path=config_path,
        )
    import os
    demo = os.getenv("DB_DEMO") == "1"
    return PrepareConfigurationSession.from_config(
        config_path,
        hardware_capabilities={},
        available_physical_channels=(),
        default_output_root=str(options.settings_root / "records" if demo else ACQUISITION_ROOT),
        default_generation_direction="L" if demo else "R",
        default_pressure_template_path=(
            ""
            if options.pressure_plan_path is None
            else str(options.pressure_plan_path)
        ),
    )


def build_db_frontend(options: FrontendBuildOptions) -> FrontendApplication:
    """Construct one initialized shell without showing it or touching hardware/media."""
    steps = build_db_frontend_steps(options)
    while True:
        try:
            next(steps)
        except StopIteration as complete:
            return complete.value


def build_db_frontend_steps(options: FrontendBuildOptions, partial=None):
    """GUI-thread stages; the entry returns to Qt between these boundaries."""

    # All consumers receive the same base, even when a caller bypasses the CLI.
    options = replace(
        options,
        settings_root=Path(product_path_text(options.settings_root)),
        builder_config_path=(Path(product_path_text(options.builder_config_path))
                             if options.builder_config_path is not None else None),
        pressure_plan_path=(Path(product_path_text(options.pressure_plan_path))
                            if options.pressure_plan_path is not None else None),
    )

    mode = ProviderMode(options.provider_mode)
    settings_root = Path(options.settings_root)
    services = ServiceRegistry()
    session = _load_session(options)
    operation_coordinator = OperationCoordinator(settings_root / "operation.lock")
    lifecycle = ApplicationLifecycle()
    if partial is not None:
        partial['lifecycle'] = lifecycle
    trace = options.run_trace
    if trace is None and mode is ProviderMode.PRODUCTION:
        from runtime_module.run_traceability import RunTrace, configured_root
        trace = RunTrace(configured_root(settings_root), Path(__file__).resolve().parents[1])
    if trace is not None:
        # Registered first, executed last: evidence never delays hardware zero.
        def close_trace() -> None:
            trace.close('application_closed')
        lifecycle.add_cleanup('run_trace', close_trace)
    engineering_session: EngineeringPressureCheckSession | None = None
    pressure_provider = options.engineering_pressure_provider
    remote_pressure = options.engineering_pressure_remote
    if pressure_provider is not None and remote_pressure is not None:
        raise ValueError("local and remote engineering pressure providers are exclusive")
    if pressure_provider is not None and mode is not ProviderMode.PRODUCTION:
        raise ValueError("engineering pressure provider is allowed only in production mode")
    if remote_pressure is not None and mode is not ProviderMode.PRODUCTION:
        raise ValueError("remote engineering pressure is allowed only in production mode")
    bound_routes: dict[str, str] = {}
    bound_ports: dict[str, ProviderPort] = {}
    if pressure_provider is not None:
        engineering_session = EngineeringPressureCheckSession(
            pressure_provider,
            operation_coordinator,
        )
        bound_routes["diagnostics_maintenance"] = pressure_provider.provider_id
        bound_ports["pressure"] = ProviderPort(
            "pressure",
            "admitted pressure adapter descriptor and command port",
            ProviderState.BOUND,
            pressure_provider.provider_id,
        )
    remote_pressure_provider = (
        None
        if remote_pressure is None
        else EngineeringPressureProvider.from_remote_mapping(remote_pressure)
    )
    if remote_pressure_provider is not None:
        bound_routes["diagnostics_maintenance"] = remote_pressure_provider.provider_id
        bound_ports["pressure"] = ProviderPort(
            "pressure",
            "parent-owned admitted pressure descriptor and command mailbox",
            ProviderState.BOUND,
            remote_pressure_provider.provider_id,
        )
    if mode is ProviderMode.PRODUCTION:
        bound_routes.setdefault("offline", "process_video_service")
        bound_ports.setdefault(
            "offline",
            ProviderPort(
                "offline",
                "typed Offline job/controller/worker port",
                ProviderState.BOUND,
                "process_video_service",
            ),
        )
    routes = build_route_registry(mode, bound_routes=bound_routes)
    providers = build_provider_catalog(mode, bound_ports=bound_ports)

    boundary: LiveUiEventBoundary | None = None
    submitter = options.command_submitter
    if submitter is None:
        boundary = LiveUiEventBoundary()
        submitter = boundary.submit

    offline_factory: Callable[[], QtWidgets.QWidget] | None = None
    diagnostics_factory: Callable[[], QtWidgets.QWidget] | None = None
    if mode is ProviderMode.FIXTURE:
        from ui_module.chip_cleaner_qt import build_device_free_diagnostics_workbench
        from ui_module.desktop_offline_shell import build_device_free_offline_main

        offline_factory = build_device_free_offline_main
        diagnostics_factory = build_device_free_diagnostics_workbench
    elif mode is ProviderMode.PRODUCTION:
        from ui_module.desktop_offline_shell import (
            build_production_offline_projection_main,
        )

        offline_factory = build_production_offline_projection_main
    if mode is ProviderMode.PRODUCTION and engineering_session is not None:
        from ui_module.engineering_pressure_check_qt import (
            build_production_pressure_diagnostics,
        )

        diagnostics_factory = lambda: build_production_pressure_diagnostics(
            engineering_session
        )
    elif remote_pressure_provider is not None:
        from ui_module.engineering_pressure_check_qt import (
            build_remote_pressure_diagnostics,
        )

        diagnostics_factory = lambda: build_remote_pressure_diagnostics(
            remote_pressure_provider,
            submitter,
        )

    # Display the actual Prepare selection, including remembered/request values.
    plan_path = (Path(session.draft.pressure_template_path)
                 if session.draft.pressure_template_path else None)
    plan_error = ""
    plan_document = None
    if plan_path is not None:
        try:
            plan_document = load_pressure_plan_for_studio(plan_path)
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            # Preserve the Prepare field. Never let a blank Plan overwrite the failed input.
            plan_error = f"Cannot open {plan_path}: {exc}. Select a valid template in Prepare."
            plan_path = None
    yield 'Building interface'
    shell = DesktopRunControlShell(
        session,
        command_router=DesktopCommandRouter(submitter),
        plan_document=plan_document,
        plan_document_path=plan_path,
        settings=QtCore.QSettings(
            str(frontend_ini(settings_root)),
            QtCore.QSettings.Format.IniFormat,
        ),
        studio_settings=pressure_studio_settings(settings_root),
        offline_page_factory=offline_factory,
        diagnostics_page_factory=diagnostics_factory,
        defer_pages=True,
    )
    if partial is not None:
        partial['shell'] = shell
    yield 'Preparing configuration page'
    shell._build_prepare_page(session)
    if plan_error:
        shell.prepare_page.report_assemble_blocked(plan_error)
    yield 'Preparing pressure editor'
    shell._build_plan_page(plan_document, plan_path, pressure_studio_settings(settings_root))
    yield from shell._build_run_page_steps(offline_factory, diagnostics_factory)
    shell.setObjectName("dbProductionFrontend")
    from ui_module.product_identity import application_icon
    shell.setWindowIcon(application_icon())
    from data_module.roi_template_store import RoiTemplateStore

    shell.prepare_page.channel_alignment.set_template_store(RoiTemplateStore(roi_templates_for_settings(settings_root)))
    shell.setWindowTitle(options.window_title)
    apply_routes = getattr(shell, "apply_route_registry", None)
    if callable(apply_routes):
        apply_routes(routes)
    shell.setProperty("providerMode", mode.value)
    shell.setProperty("fixtureTruth", mode is ProviderMode.FIXTURE)
    lifecycle.bind_shell(shell)
    if engineering_session is not None:
        def close_engineering_pressure() -> None:
            if engineering_session is not None and engineering_session.controller_bound:
                engineering_session.safe_close()

        lifecycle.add_cleanup("engineering_pressure_check", close_engineering_pressure)
    if boundary is not None:
        boundary.register_dispatcher("application", _application_dispatcher(lifecycle))
        for source in ("live_flow", "pressure_editor"):
            boundary.register_dispatcher(
                source,
                _fixture_dispatcher(source)
                if mode is ProviderMode.FIXTURE
                else _unavailable_dispatcher(source),
            )
        lifecycle.add_cleanup("command_boundary", boundary.close)

    command_registry = shell.settings_page.command_registry
    services.register(ROUTE_REGISTRY, routes)
    services.register(PROVIDER_CATALOG, providers)
    services.register(COMMAND_REGISTRY, command_registry)
    services.register(PREPARE_SESSION, session)
    services.register(OPERATION_COORDINATOR, operation_coordinator)
    services.register(APPLICATION_LIFECYCLE, lifecycle)
    if engineering_session is not None:
        services.register(ENGINEERING_PRESSURE_CHECK, engineering_session)
    services.register(SHELL, shell)
    if boundary is not None:
        services.register(COMMAND_BOUNDARY, boundary)
    services.register(SERVICE_REGISTRY, services)

    shell.select_route("plan")
    frontend = FrontendApplication(
        shell=shell,
        routes=routes,
        providers=providers,
        services=services,
        lifecycle=lifecycle,
        operation_coordinator=operation_coordinator,
        session=session,
        mode=mode,
        boundary=boundary,
        engineering_session=engineering_session,
        run_trace=trace,
    )
    yield 'Binding runtime services'
    if mode is ProviderMode.PRODUCTION and pressure_provider is None and remote_pressure is None:
        from application_module.production_runtime_host import ProductionRuntimeHost

        frontend.runtime_host = ProductionRuntimeHost(frontend)
    return frontend


__all__ = [
    "APPLICATION_LIFECYCLE",
    "COMMAND_BOUNDARY",
    "COMMAND_REGISTRY",
    "ENGINEERING_PRESSURE_CHECK",
    "OPERATION_COORDINATOR",
    "PREPARE_SESSION",
    "PROVIDER_CATALOG",
    "ROUTE_REGISTRY",
    "SERVICE_REGISTRY",
    "SHELL",
    "FrontendApplication",
    "FrontendBuildOptions",
    "build_db_frontend",
]
