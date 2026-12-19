"""Canonical Windows/console entry implementation for DATASET BUILDER."""

from __future__ import annotations

from config.application_paths import frontend_ini, SETTINGS_ROOT, ensure_operator_directories, product_path_text

import argparse
import json
import os
import sys
from pathlib import Path

DATASET_BUILDER_ROOT = Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--provider-mode",
        choices=("production", "reviewer", "fixture"),
        default="production",
    )
    parser.add_argument(
        "--settings-root",
        type=Path,
        default=SETTINGS_ROOT,
    )
    from runtime_module.deployment import VISION_PRESETS
    parser.add_argument("--vision", choices=tuple(VISION_PRESETS), help="Explicit session-only live and offline preset")
    parser.add_argument("--request", type=Path, help="Prepare JSON; relative paths start at Dataset_builder")
    parser.add_argument("--plan", type=Path, help="Pressure plan; relative paths start at Dataset_builder")
    parser.add_argument("--smoke-test-ms", type=int, default=0)
    modes = parser.add_mutually_exclusive_group()
    for mode in ("demo", "offline", "lab", "welcome"):
        modes.add_argument("--" + mode, dest="launch", action="store_const", const=mode)
    return parser


def _load_mapping(path: Path | None) -> dict[str, object] | None:
    if path is None:
        return None
    payload = json.loads(Path(product_path_text(path)).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("Prepare request must be a JSON object")
    return payload


def main(argv: list[str] | None = None) -> int:
    from config.user_storage import writable_path
    import time
    entry_started = time.perf_counter()
    command = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(command)
    if args.vision:
        if args.request:
            parser.error("Do not override the algorithm of an existing request.")
        from runtime_module.deployment import select_vision
        select_vision(args.vision)
    args.settings_root = writable_path(product_path_text(args.settings_root))
    from config.application_paths import is_application_resource
    if is_application_resource(args.settings_root):
        parser.error("Choose a settings folder outside app/.")
    if os.getenv("DB_DEMO") == "1":
        if args.launch not in (None, "demo"):
            parser.error("Unset DB_DEMO to choose a different mode.")
        args.launch = "demo"
    if args.launch and (args.request or args.plan or args.provider_mode != "production"):
        parser.error("Use startup modes without --request, --plan or a custom provider.")
    if not command and not args.launch and not frontend_ini(SETTINGS_ROOT).is_file():
        args.launch = "welcome"
    args.entry_started = entry_started
    if args.smoke_test_ms < 0:
        raise SystemExit("--smoke-test-ms must be zero or positive")
    if args.smoke_test_ms:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6 import QtWidgets, QtCore
    from runtime_module.exclusive_application_mode import ExclusiveApplicationMode

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
        [Path(sys.argv[0]).name]
    )
    application_mode = ExclusiveApplicationMode("production_frontend")
    if not application_mode.acquire():
        QtWidgets.QMessageBox.warning(None, "Application already open",
            "Close Pressure Workflow Studio or the other production frontend first. "
            "You can edit pressure templates on this frontend's Plan page.")
        return 2
    from runtime_module.run_traceability import RunTrace, configured_root
    import traceback
    try:
        if args.launch == "welcome":
            from ui_module.deployment_qt import welcome
            args.launch = welcome()
            if not args.launch:
                application_mode.release()
                return 0
        if args.launch == "demo":
            from config import Config
            os.environ["DB_DEMO"] = "1"
            from runtime_module.deployment import EXAMPLE
            args.settings_root = args.settings_root / "simulation"
            args.plan = EXAMPLE
            Config.CAMERA_SOURCE = "synthetic"
            Config.PRESSURE_ADAPTER_ID = "simulated_pressure"
            Config.PUMP_HARDWARE_MODE = "SIMULATED"
            Config.CAMERA_CAPABILITY_EVIDENCE_PATH = Config.PRESSURE_CAPABILITY_EVIDENCE_PATH = ""
        else:
            os.environ.pop("DB_DEMO", None)
        trace = RunTrace(configured_root(args.settings_root), DATASET_BUILDER_ROOT)
    except BaseException:
        application_mode.release()
        raise
    trace.event('startup', 'bootstrap_ready', launch=args.launch, elapsed_sec=time.perf_counter()-entry_started)
    previous_hook = sys.excepthook
    def record_exception(kind, value, tb):
        trace.event('application', 'uncaught_exception', detail=''.join(traceback.format_exception(kind, value, tb)))
        previous_hook(kind, value, tb)
    sys.excepthook = record_exception
    outcome = 'application_exception'
    try:
        result = _run_frontend(args, app, trace)
        outcome = 'event_loop_returned'
        return result
    except BaseException:
        trace.event('application', 'entry_failure', detail=traceback.format_exc())
        raise
    finally:
        sys.excepthook = previous_hook
        trace.close(outcome)
        # Keep the lock across rejected/cancelled close requests. The event loop
        # only returns after the accepted close (or process-level failure).
        application_mode.release()


def _run_frontend(args: argparse.Namespace, app: object, trace=None) -> int:
    from PySide6 import QtCore, QtWidgets
    from ui_module.product_identity import StartupFeedback, configure_application_identity
    import importlib
    import time
    import traceback

    assert isinstance(app, QtWidgets.QApplication)
    configure_application_identity(app, 'frontend')
    splash = StartupFeedback()
    screen = app.primaryScreen()
    if screen:
        splash.move(screen.availableGeometry().center() - splash.rect().center())
    frontend = None
    builder = None
    partial = {}
    cancelled = False
    failure = None
    times = []
    started = time.perf_counter()
    # Measured import chain, split at real module boundaries on the GUI thread.
    imports = iter(('numpy', 'cv2', 'automation_module',
                    'ui_module.desktop_readonly_shell',
                    'ui_module.desktop_prepare_shell', 'ui_module.pressure_workflow_studio_qt',
                    'ui_module.desktop_run_control_shell',
                    'ui_module.desktop_offline_shell',
                    'data_module.dataset_writer',
                    'recording_module.video_recorder',
                    'runtime_module.live_flow_controller',
                    'quality_module.post_commit_listener',
                    'application_module.production_runtime_host',
                    'application_module.composition_root'))

    def mark(stage, before):
        item = dict(stage=stage, start_sec=before-started, end_sec=time.perf_counter()-started)
        times.append(item)
        if trace is not None:
            trace.event('startup', 'stage', **item)

    def cleanup_partial():
        if frontend is not None:
            frontend.lifecycle.prepare_close('startup_cancelled')
            frontend.shell.deleteLater()
        elif partial:
            lifecycle = partial.get('lifecycle')
            if lifecycle is not None:
                lifecycle.prepare_close('startup_cancelled')
            shell = partial.get('shell')
            if shell is not None:
                shell.deleteLater()
            if builder is not None:
                builder.close()

    def cancel():
        nonlocal cancelled
        cancelled = True
        cleanup_partial()
        app.exit(1)

    def handoff():
        if cancelled or failure is not None:
            return
        splash.finish_handoff()
        if trace is not None:
            trace.event('startup', 'ready', elapsed_sec=time.perf_counter()-started,
                        splash_paint_count=len(splash.paint_times), stages=times)

    class FirstWindowPaint(QtCore.QObject):
        def eventFilter(self, watched, event):
            if event.type() == QtCore.QEvent.Type.Paint:
                watched.removeEventFilter(self)
                QtCore.QTimer.singleShot(0, handoff)
            return False
    first_paint = FirstWindowPaint(splash)

    def step():
        nonlocal frontend, builder, failure
        if cancelled:
            return
        before = time.perf_counter()
        try:
            module = next(imports, None)
            if module is not None:
                # These runtime dependencies are unnecessary for fixture/reviewer mode.
                if args.provider_mode == 'production' or module not in {
                    'data_module.dataset_writer',
                    'recording_module.video_recorder', 'application_module.production_runtime_host',
                    'runtime_module.live_flow_controller', 'quality_module.post_commit_listener',
                }:
                    importlib.import_module(module)
                mark(module, before)
            elif builder is None:
                from application_module.composition_root import FrontendBuildOptions, build_db_frontend_steps
                from application_module.registries import ProviderMode
                # Isolated profiles must not create production configuration directories.
                if Path(product_path_text(args.settings_root)).resolve() == SETTINGS_ROOT.resolve():
                    ensure_operator_directories()
                builder = build_db_frontend_steps(FrontendBuildOptions(
                    run_trace=trace, provider_mode=ProviderMode(args.provider_mode),
                    settings_root=Path(product_path_text(args.settings_root)),
                    prepare_request=_load_mapping(args.request), pressure_plan_path=args.plan,
                    window_title='DATASET BUILDER'), partial)
                mark('configuration', before)
            else:
                try:
                    stage_name = splash.stage
                    splash.stage = next(builder)
                    mark(stage_name, before)
                except StopIteration as complete:
                    frontend = complete.value
                    mark('services_ready', before)
                    from ui_module.window_placement import position_frontend_window
                    position_frontend_window(frontend.shell)
                    service_timer = QtCore.QTimer(frontend.shell)
                    service_timer.setInterval(25)
                    service_timer.timeout.connect(frontend.service_once)
                    service_timer.start()
                    frontend.shell.installEventFilter(first_paint)
                    if args.smoke_test_ms:
                        QtCore.QTimer.singleShot(args.smoke_test_ms, frontend.shell.close)
                    if args.provider_mode == "production":
                        from ui_module.deployment_qt import configure_workspace
                        configure_workspace(frontend.shell, args.launch, args.settings_root, frontend.runtime_host)
                    frontend.show()
                    return
            splash.update()
            QtCore.QTimer.singleShot(0, step)
        except BaseException as exc:
            failure = exc
            if trace is not None:
                trace.event('startup', 'failed', detail=traceback.format_exc())
            cleanup_partial()
            splash.handed_off = True
            splash.close()
            QtWidgets.QMessageBox.critical(None, 'Dataset Builder startup failed', str(exc))
            app.exit(2)

    def first_frame():
        if trace is not None:
            trace.event('startup', 'feedback_first_paint', elapsed_sec=time.perf_counter()-args.entry_started)
        splash.identity.set_running(True)
        QtCore.QTimer.singleShot(0, step)
    splash.firstPaint.connect(first_frame)
    splash.cancelled.connect(cancel)
    splash.show()
    result = int(app.exec())
    if frontend is not None:
        frontend.lifecycle.prepare_close('event_loop_exit')
    if failure is not None:
        raise failure
    return result

__all__ = ["build_parser", "main"]
