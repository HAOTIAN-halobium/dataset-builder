"""Process-local Windows timer-resolution policy helpers."""

from __future__ import annotations

import ctypes
import os

PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION = 0x4
PROCESS_POWER_THROTTLING_INFORMATION_CLASS = 4


class _ProcessPowerThrottlingState(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    ]


def request_always_honor_timer_resolution():
    """Disable only the process policy that may ignore timer requests.

    This does not change process/thread priority or the execution-speed power
    policy. The setting naturally ends with the current process.
    """
    result = {
        "available": os.name == "nt",
        "applied": False,
        "policy": "always_honor_timer_resolution",
        "error": "",
    }
    if os.name != "nt":
        result["error"] = "unsupported_platform"
        return result

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_current_process = kernel32.GetCurrentProcess
        get_current_process.argtypes = []
        get_current_process.restype = ctypes.c_void_p
        set_process_information = kernel32.SetProcessInformation
        set_process_information.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        set_process_information.restype = ctypes.c_int

        state = _ProcessPowerThrottlingState(
            Version=PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            ControlMask=PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION,
            StateMask=0,
        )
        ctypes.set_last_error(0)
        applied = bool(
            set_process_information(
                get_current_process(),
                PROCESS_POWER_THROTTLING_INFORMATION_CLASS,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )
        if not applied:
            error_code = int(ctypes.get_last_error())
            raise OSError(error_code, "SetProcessInformation failed")
        result["applied"] = True
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result
