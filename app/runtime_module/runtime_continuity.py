"""Detect lost control time; no device commands or Qt objects in this module."""
from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from typing import Callable


class RuntimeContinuity:
    """A sticky fault shared by UI ticks and independent pressure deadlines.

    Only the owner heartbeat advances last_seen. A deadline worker can detect
    an overdue owner, but cannot make an unresponsive owner look healthy.
    Five seconds is an engineering liveness budget, not scientific dwell time.
    """
    def __init__(self, max_gap_sec: float = 5.0, clock: Callable[[], float] = time.monotonic):
        if not math.isfinite(max_gap_sec) or max_gap_sec <= 0:
            raise ValueError('Continuity budget must be finite and positive')
        self.max_gap_sec = max_gap_sec
        self.clock = clock
        self.last_seen: float | None = None
        self.reason = ''
        self.gap_sec = 0.0
        self._lock = threading.RLock()

    def heartbeat(self, active: bool) -> bool:
        with self._lock:
            if not active:
                self.last_seen = None
                return not self.reason
            healthy = self.check()
            if healthy:
                self.last_seen = self.clock()
            return healthy

    def check(self) -> bool:
        with self._lock:
            now = self.clock()
            if self.last_seen is not None and not self.reason:
                gap = now - self.last_seen
                if not math.isfinite(gap) or gap < 0 or gap > self.max_gap_sec:
                    self.reason = 'Runtime heartbeat interrupted'
                    self.gap_sec = gap
            return not self.reason

    def interrupt(self, reason: str) -> None:
        with self._lock:
            if not self.reason:
                self.reason = reason

    def require_healthy(self) -> None:
        if not self.check():
            raise RuntimeError(self.reason + '; stop and prepare again')

    def reset_after_release(self) -> None:
        with self._lock:
            self.reason = ''
            self.gap_sec = 0.0
            self.last_seen = None


class WindowsWakeRequest:
    """Thread-owned idle-sleep request. Never changes global power settings."""
    def __init__(self):
        self.active = False
        self.status = 'Not requested'
        self.requested = False
        self._owner = threading.get_ident()

    def set_active(self, active: bool) -> None:
        if threading.get_ident() != self._owner:
            raise RuntimeError('Power request belongs to its creating thread')
        if self.requested == active:
            return
        self.requested = active
        if os.name != 'nt':
            self.status = 'Idle-sleep prevention unavailable on this platform'
            return
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        call = kernel.SetThreadExecutionState
        call.argtypes = [ctypes.c_uint32]
        call.restype = ctypes.c_uint32
        result = call(0x80000000 | (0x00000001 if active else 0))
        if not result:
            self.status = f'Idle-sleep request failed ({ctypes.get_last_error()})'
            return
        self.active = active
        self.status = 'Idle sleep inhibited; forced sleep/power loss still possible' if active else 'Released'

    def power_source(self) -> str:
        if os.name != 'nt':
            return 'Power source unknown'
        class PowerStatus(ctypes.Structure):
            _fields_ = [('ac', ctypes.c_ubyte), ('flag', ctypes.c_ubyte),
                        ('percent', ctypes.c_ubyte), ('reserved', ctypes.c_ubyte),
                        ('life', ctypes.c_uint32), ('full_life', ctypes.c_uint32)]
        status = PowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return 'Power source unknown'
        return {0:'On battery · connect external power', 1:'External power connected'}.get(status.ac, 'Power source unknown')


def process_birth(pid: int) -> tuple[str, str]:
    """Return alive/dead/unknown plus OS creation identity, never infer from age."""
    if pid <= 0:
        return 'unknown', ''
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return 'dead', ''
        except PermissionError:
            return 'unknown', ''
        # Non-Windows identity cannot be proved by this Windows implementation.
        return 'unknown', ''
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    kernel.GetProcessTimes.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ('dead', '') if ctypes.get_last_error() == 87 else ('unknown', '')
    try:
        values = [ctypes.c_uint64() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
            return 'unknown', ''
        return 'alive', str(values[0].value)
    finally:
        kernel.CloseHandle(handle)
