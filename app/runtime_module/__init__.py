"""Public runtime API with lazy imports.

Keeping package initialization thin is required for Windows ``spawn`` camera
children: importing one acquisition submodule must not eagerly import the UI,
vision, Dataset, recording, automation, or pump-facing runtime graph.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .async_video_recorder_adapter import AsyncVideoRecorderAdapter
    from .frame_hub import FrameHub
    from .live_flow_controller import LiveFlowController
    from .live_runtime_lifecycle import (
        LiveLifecycleState,
        LiveRuntimeLifecycleService,
    )
    from .live_ui_event_boundary import (
        LiveUiEventBoundary,
        UiCommandOutcome,
        UiCommandReceipt,
        UiSnapshot,
        dispatch_named_methods,
    )
    from .offline_generation_state_controller import (
        OfflineGenerationStateController,
        OfflineReplayClock,
    )
    from .offline_session_runner import OfflineSessionRunner, rewind_offline_history
    from .presentation_helpers import (
        age_count_flash_markers,
        collect_count_flash_markers_from_result,
        measurement_display_from_result,
        snapshot_count_flash_markers,
    )
    from .runtime_builder import AcquisitionRuntime, build_acquisition_runtime
    from .runtime_diagnostic_sidecar import (
        DiagnosticReceipt,
        RuntimeDiagnosticSidecar,
        collect_process_snapshot,
    )
    from .runtime_observability import (
        BoundedDistribution,
        GcPauseObserver,
        MainLoopObservability,
        MonotonicHeartbeat,
        StageMetrics,
        WindowedRateMeter,
    )
    from .terminal_receipt import (
        TerminalKind,
        TerminalReceipt,
        TerminalReceiptSession,
        build_terminal_receipt,
        write_terminal_receipt_bundle,
    )
    from .ui_context_builder import build_live_ui_context, build_offline_ui_context
    from .vision_host_capabilities import collect_vision_host_capabilities
    from .workflow_state import WorkflowState, WorkflowStateSnapshot

_EXPORT_MODULES = {
    "AcquisitionRuntime": "runtime_builder",
    "AsyncVideoRecorderAdapter": "async_video_recorder_adapter",
    "BoundedDistribution": "runtime_observability",
    "DiagnosticReceipt": "runtime_diagnostic_sidecar",
    "FrameHub": "frame_hub",
    "GcPauseObserver": "runtime_observability",
    "LiveFlowController": "live_flow_controller",
    "LiveLifecycleState": "live_runtime_lifecycle",
    "LiveRuntimeLifecycleService": "live_runtime_lifecycle",
    "LiveUiEventBoundary": "live_ui_event_boundary",
    "MainLoopObservability": "runtime_observability",
    "MonotonicHeartbeat": "runtime_observability",
    "RuntimeDiagnosticSidecar": "runtime_diagnostic_sidecar",
    "TerminalKind": "terminal_receipt",
    "TerminalReceipt": "terminal_receipt",
    "TerminalReceiptSession": "terminal_receipt",
    "build_terminal_receipt": "terminal_receipt",
    "write_terminal_receipt_bundle": "terminal_receipt",
    "OfflineSessionRunner": "offline_session_runner",
    "OfflineGenerationStateController": "offline_generation_state_controller",
    "OfflineReplayClock": "offline_generation_state_controller",
    "age_count_flash_markers": "presentation_helpers",
    "build_acquisition_runtime": "runtime_builder",
    "build_live_ui_context": "ui_context_builder",
    "build_offline_ui_context": "ui_context_builder",
    "collect_count_flash_markers_from_result": "presentation_helpers",
    "collect_process_snapshot": "runtime_diagnostic_sidecar",
    "collect_vision_host_capabilities": "vision_host_capabilities",
    "measurement_display_from_result": "presentation_helpers",
    "rewind_offline_history": "offline_session_runner",
    "snapshot_count_flash_markers": "presentation_helpers",
    "StageMetrics": "runtime_observability",
    "WindowedRateMeter": "runtime_observability",
    "WorkflowState": "workflow_state",
    "WorkflowStateSnapshot": "workflow_state",
    "UiCommandOutcome": "live_ui_event_boundary",
    "UiCommandReceipt": "live_ui_event_boundary",
    "UiSnapshot": "live_ui_event_boundary",
    "dispatch_named_methods": "live_ui_event_boundary",
}

__all__ = [
    "AcquisitionRuntime",
    "AsyncVideoRecorderAdapter",
    "BoundedDistribution",
    "DiagnosticReceipt",
    "FrameHub",
    "GcPauseObserver",
    "LiveFlowController",
    "LiveLifecycleState",
    "LiveRuntimeLifecycleService",
    "LiveUiEventBoundary",
    "MainLoopObservability",
    "MonotonicHeartbeat",
    "OfflineGenerationStateController",
    "OfflineReplayClock",
    "OfflineSessionRunner",
    "RuntimeDiagnosticSidecar",
    "StageMetrics",
    "TerminalKind",
    "TerminalReceipt",
    "TerminalReceiptSession",
    "UiCommandOutcome",
    "UiCommandReceipt",
    "UiSnapshot",
    "WindowedRateMeter",
    "WorkflowState",
    "WorkflowStateSnapshot",
    "age_count_flash_markers",
    "build_acquisition_runtime",
    "build_live_ui_context",
    "build_offline_ui_context",
    "build_terminal_receipt",
    "collect_count_flash_markers_from_result",
    "collect_process_snapshot",
    "collect_vision_host_capabilities",
    "dispatch_named_methods",
    "measurement_display_from_result",
    "rewind_offline_history",
    "snapshot_count_flash_markers",
    "write_terminal_receipt_bundle",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module_name}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
