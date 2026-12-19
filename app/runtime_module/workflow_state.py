"""Shared live-workflow state contract.

The integer values are retained for compatibility with existing logs and UI
contexts. New code should use :class:`WorkflowState` instead of redefining the
numbers in another module.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any


class WorkflowState(IntEnum):
    MANUAL_BALANCE = 0
    CONFIRM_BALANCE = 1
    PRE_CALIBRATION = 2
    CALIBRATING = 3
    CONFIRM_CALIBRATION = 4
    MANUAL_CAPTURE_READY = 5
    WAIT_HARDWARE = 6
    WAIT_MICRO_STEADY = 7
    RECORDING_STEADY = 8
    MANUAL_RECORDING = 9
    PROMPT_NEXT = 11
    AUTO_SEQUENCE_PREVIEW = 12
    AUTO_RECOVERY_REQUIRED = 13
    STARTUP_BASIS_HOLD = 14
    OPERATOR_FINALIZING = 15
    CAMERA_ERROR = 98
    PUMP_ERROR = 99


@dataclass(frozen=True)
class WorkflowStateSnapshot:
    """Immutable state view passed from the controller to presentation code."""

    state: WorkflowState
    intake_mode: str
    status_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_value": int(self.state),
            "state_name": self.state.name,
            "intake_mode": str(self.intake_mode),
            "status_message": str(self.status_message),
        }


def coerce_workflow_state(value: int | WorkflowState) -> WorkflowState:
    """Return a declared state or fail closed for an unknown integer."""

    try:
        return WorkflowState(int(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unknown workflow state: {value!r}") from exc


# Compatibility exports used by the existing entrypoint and focused verifiers.
STATE_MANUAL_BALANCE = WorkflowState.MANUAL_BALANCE
STATE_CONFIRM_BALANCE = WorkflowState.CONFIRM_BALANCE
STATE_PRE_CALIBRATION = WorkflowState.PRE_CALIBRATION
STATE_CALIBRATING = WorkflowState.CALIBRATING
STATE_CONFIRM_CALIBRATION = WorkflowState.CONFIRM_CALIBRATION
STATE_MANUAL_CAPTURE_READY = WorkflowState.MANUAL_CAPTURE_READY
STATE_WAIT_HARDWARE = WorkflowState.WAIT_HARDWARE
STATE_WAIT_MICRO_STEADY = WorkflowState.WAIT_MICRO_STEADY
STATE_RECORDING_STEADY = WorkflowState.RECORDING_STEADY
STATE_MANUAL_RECORDING = WorkflowState.MANUAL_RECORDING
STATE_PROMPT_NEXT = WorkflowState.PROMPT_NEXT
STATE_AUTO_SEQUENCE_PREVIEW = WorkflowState.AUTO_SEQUENCE_PREVIEW
STATE_AUTO_RECOVERY_REQUIRED = WorkflowState.AUTO_RECOVERY_REQUIRED
STATE_STARTUP_BASIS_HOLD = WorkflowState.STARTUP_BASIS_HOLD
STATE_OPERATOR_FINALIZING = WorkflowState.OPERATOR_FINALIZING
STATE_CAMERA_ERROR = WorkflowState.CAMERA_ERROR
STATE_PUMP_ERROR = WorkflowState.PUMP_ERROR

