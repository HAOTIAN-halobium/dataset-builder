"""Bounded pressure history with an atomic, event-time legacy window query."""
from bisect import bisect_left, bisect_right
from collections import deque
from copy import deepcopy
from threading import RLock

from runtime_module.timeline_synchronizer import _parse_pressure_sample


class PressureHistoryIndex:
    def __init__(self, capacity):
        self.capacity = max(1, int(capacity))
        self._rows = deque()
        self._valid = []
        self._keys = []
        self._sequence = 0
        self._channel_rows = 0
        self._lock = RLock()

    def append(self, sample):
        row = deepcopy(sample)
        parsed = _parse_pressure_sample(row)
        with self._lock:
            self._sequence += 1
            key = (parsed['timestamp_monotonic_ns'], self._sequence) if parsed else None
            if len(self._rows) == self.capacity:
                old, old_key = self._rows.popleft()
                self._channel_rows -= int('channels' in old)
                if old_key is not None:
                    position = bisect_left(self._keys, old_key)
                    self._keys.pop(position)
                    self._valid.pop(position)
            self._rows.append((row, key))
            self._channel_rows += int('channels' in row)
            if key is not None:
                position = bisect_right(self._keys, key)
                self._keys.insert(position, key)
                self._valid.insert(position, row)

    def get_samples(self):
        with self._lock:
            # Preserve the recorder's existing shallow-snapshot contract.
            return [dict(row) for row, _ in self._rows]

    def get_window(self, event_ns, window_ns):
        with self._lock:
            # Channel timestamps and validity are independent of the legacy
            # row timestamp. Keep that existing alignment path in full.
            if self._channel_rows:
                return [dict(row) for row, _ in self._rows]
            end = bisect_right(self._keys, (event_ns, self._sequence))
            start = bisect_left(self._keys, (event_ns - window_ns, -1))
            if end:
                # Preserve the latest valid sample even outside the window.
                start = min(start, end - 1)
            return [dict(row) for row in self._valid[start:end]]
