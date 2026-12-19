"""Bounded snapshots and commands between live widgets and the host loop."""

from __future__ import annotations

import copy
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _freeze(item) for key, item in value.items()}
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze(item) for item in value)
    try:
        return copy.deepcopy(value)
    except Exception as exc:
        raise TypeError(
            f"UI boundary payload is not defensively copyable: {type(value).__name__}"
        ) from exc


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    if isinstance(value, frozenset):
        return {_thaw(item) for item in value}
    return copy.deepcopy(value)


def _validate_command_payload(value: Any, *, remaining_nodes: list[int]) -> None:
    remaining_nodes[0] -= 1
    if remaining_nodes[0] < 0:
        raise ValueError("UI command payload exceeds 512 nodes")
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        if len(value) > 8192:
            raise ValueError("UI command string exceeds 8192 characters")
        return
    if isinstance(value, Mapping):
        if len(value) > 128:
            raise ValueError("UI command mapping exceeds 128 entries")
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("UI command mapping keys must be strings")
            _validate_command_payload(item, remaining_nodes=remaining_nodes)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        if len(value) > 128:
            raise ValueError("UI command collection exceeds 128 entries")
        for item in value:
            _validate_command_payload(item, remaining_nodes=remaining_nodes)
        return
    raise TypeError(f"unsupported UI command payload type: {type(value).__name__}")


def _validate_snapshot_payload(value: Any, *, remaining_nodes: list[int]) -> None:
    remaining_nodes[0] -= 1
    if remaining_nodes[0] < 0:
        raise ValueError("UI snapshot payload exceeds 16384 nodes")
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, (str, bytes)):
        if len(value) > 65536:
            raise ValueError("UI snapshot scalar exceeds 65536 bytes/characters")
        return
    if isinstance(value, Mapping):
        if len(value) > 2048:
            raise ValueError("UI snapshot mapping exceeds 2048 entries")
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("UI snapshot mapping keys must be strings")
            _validate_snapshot_payload(item, remaining_nodes=remaining_nodes)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        if len(value) > 4096:
            raise ValueError("UI snapshot collection exceeds 4096 entries")
        for item in value:
            _validate_snapshot_payload(item, remaining_nodes=remaining_nodes)
        return
    raise TypeError(f"unsupported UI snapshot payload type: {type(value).__name__}")


@dataclass(frozen=True)
class UiSnapshot:
    source: str
    revision: int
    captured_monotonic_sec: float
    payload: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return _thaw(self.payload)


@dataclass(frozen=True)
class UiCommand:
    command_id: int
    source: str
    action: str
    args: tuple[Any, ...]
    kwargs: Mapping[str, Any]
    enqueued_monotonic_sec: float


@dataclass(frozen=True)
class UiCommandReceipt:
    accepted: bool
    command_id: int | None
    queue_depth: int
    reason: str = ""

    def __bool__(self) -> bool:
        return self.accepted


@dataclass(frozen=True)
class UiCommandOutcome:
    command_id: int
    source: str
    action: str
    succeeded: bool
    result: Any
    error: str
    completed_monotonic_sec: float


class LiveUiEventBoundary:
    """Finite, thread-safe mailbox dispatched only by the live host loop."""

    def __init__(
        self,
        *,
        command_capacity: int = 64,
        outcome_capacity_per_source: int = 32,
        snapshot_source_capacity: int = 8,
        dispatcher_source_capacity: int = 8,
    ) -> None:
        if int(command_capacity) <= 0:
            raise ValueError("command_capacity must be positive")
        if int(outcome_capacity_per_source) <= 0:
            raise ValueError("outcome_capacity_per_source must be positive")
        if int(snapshot_source_capacity) <= 0:
            raise ValueError("snapshot_source_capacity must be positive")
        if int(dispatcher_source_capacity) <= 0:
            raise ValueError("dispatcher_source_capacity must be positive")
        self._command_capacity = int(command_capacity)
        self._outcome_capacity = int(outcome_capacity_per_source)
        self._snapshot_source_capacity = int(snapshot_source_capacity)
        self._dispatcher_source_capacity = int(dispatcher_source_capacity)
        self._commands: deque[UiCommand] = deque()
        self._outcomes: dict[str, deque[UiCommandOutcome]] = defaultdict(
            lambda: deque(maxlen=self._outcome_capacity)
        )
        self._snapshots: dict[str, UiSnapshot] = {}
        self._snapshot_revisions: dict[str, int] = defaultdict(int)
        self._dispatchers: dict[
            str, Callable[[str, tuple[Any, ...], dict[str, Any]], Any]
        ] = {}
        self._next_command_id = 1
        self._accepting = True
        self._dropped_on_close = 0
        self._rejected_count = 0
        self._outcome_eviction_count = 0
        self._result_capture_failure_count = 0
        self._lock = threading.RLock()
        self.event_observer: Any = None

    def register_dispatcher(
        self,
        source: str,
        dispatcher: Callable[[str, tuple[Any, ...], dict[str, Any]], Any],
    ) -> None:
        source_id = self._normalize_identifier(source, "source")
        if not callable(dispatcher):
            raise TypeError("dispatcher must be callable")
        with self._lock:
            if not self._accepting:
                raise RuntimeError("UI event boundary is closed")
            current = self._dispatchers.get(source_id)
            if current is not None and current is not dispatcher:
                raise RuntimeError(f"dispatcher already registered for {source_id}")
            if current is None and len(self._dispatchers) >= self._dispatcher_source_capacity:
                raise RuntimeError("UI dispatcher source capacity exhausted")
            self._dispatchers[source_id] = dispatcher

    def replace_dispatcher(
        self,
        source: str,
        dispatcher: Callable[[str, tuple[Any, ...], dict[str, Any]], Any],
    ) -> None:
        """Replace one declared source when an explicit runtime becomes bound."""

        source_id = self._normalize_identifier(source, "source")
        if not callable(dispatcher):
            raise TypeError("dispatcher must be callable")
        with self._lock:
            if not self._accepting:
                raise RuntimeError("UI event boundary is closed")
            if source_id not in self._dispatchers:
                raise LookupError(f"dispatcher is not registered for {source_id}")
            self._dispatchers[source_id] = dispatcher

    def publish_snapshot(self, source: str, payload: Mapping[str, Any]) -> UiSnapshot:
        source_id = self._normalize_identifier(source, "source")
        if not isinstance(payload, Mapping):
            raise TypeError("snapshot payload must be a mapping")
        _validate_snapshot_payload(payload, remaining_nodes=[16384])
        frozen_payload = _freeze(payload)
        with self._lock:
            if not self._accepting:
                raise RuntimeError("UI event boundary is closed")
            if source_id not in self._snapshots and (
                len(self._snapshots) >= self._snapshot_source_capacity
            ):
                raise RuntimeError("UI snapshot source capacity exhausted")
            revision = self._snapshot_revisions[source_id] + 1
            self._snapshot_revisions[source_id] = revision
            snapshot = UiSnapshot(
                source=source_id,
                revision=revision,
                captured_monotonic_sec=time.monotonic(),
                payload=frozen_payload,
            )
            self._snapshots[source_id] = snapshot
            return snapshot

    def get_snapshot(self, source: str) -> UiSnapshot | None:
        source_id = self._normalize_identifier(source, "source")
        with self._lock:
            return self._snapshots.get(source_id)

    def get_snapshot_payload(self, source: str) -> dict[str, Any]:
        snapshot = self.get_snapshot(source)
        return {} if snapshot is None else snapshot.to_dict()

    def submit(self, source: str, action: str, *args: Any, **kwargs: Any) -> UiCommandReceipt:
        source_id = self._normalize_identifier(source, "source")
        action_id = self._normalize_identifier(action, "action")
        remaining_nodes = [512]
        _validate_command_payload(args, remaining_nodes=remaining_nodes)
        _validate_command_payload(kwargs, remaining_nodes=remaining_nodes)
        frozen_args = tuple(_freeze(item) for item in args)
        frozen_kwargs = _freeze(kwargs)
        with self._lock:
            if not self._accepting:
                self._rejected_count += 1
                return UiCommandReceipt(False, None, len(self._commands), "closed")
            if source_id not in self._dispatchers:
                self._rejected_count += 1
                return UiCommandReceipt(
                    False,
                    None,
                    len(self._commands),
                    "unregistered_source",
                )
            if len(self._commands) >= self._command_capacity:
                self._rejected_count += 1
                return UiCommandReceipt(False, None, len(self._commands), "queue_full")
            command_id = self._next_command_id
            self._next_command_id += 1
            self._commands.append(
                UiCommand(
                    command_id=command_id,
                    source=source_id,
                    action=action_id,
                    args=frozen_args,
                    kwargs=frozen_kwargs,
                    enqueued_monotonic_sec=time.monotonic(),
                )
            )
            return UiCommandReceipt(True, command_id, len(self._commands))

    def drain(
        self,
        *,
        max_commands: int = 16,
        time_budget_sec: float = 0.01,
    ) -> list[UiCommandOutcome]:
        limit = max(0, int(max_commands))
        budget = max(0.0, float(time_budget_sec))
        started = time.monotonic()
        completed: list[UiCommandOutcome] = []
        while len(completed) < limit:
            if completed and (time.monotonic() - started) >= budget:
                break
            with self._lock:
                if not self._commands:
                    break
                command = self._commands.popleft()
                dispatcher = self._dispatchers.get(command.source)
            try:
                if dispatcher is None:
                    raise RuntimeError(
                        f"no UI command dispatcher registered for {command.source}"
                    )
                result = dispatcher(
                    command.action,
                    tuple(_thaw(item) for item in command.args),
                    _thaw(command.kwargs),
                )
            except BaseException as exc:  # noqa: BLE001 - expose handler failure
                outcome = UiCommandOutcome(
                    command_id=command.command_id,
                    source=command.source,
                    action=command.action,
                    succeeded=False,
                    result=None,
                    error=f"{type(exc).__name__}: {exc}",
                    completed_monotonic_sec=time.monotonic(),
                )
            else:
                result_capture_error = ""
                try:
                    frozen_result = _freeze(result)
                except BaseException as exc:  # noqa: BLE001 - handler already completed
                    frozen_result = None
                    result_capture_error = (
                        f"result_capture_failed: {type(exc).__name__}: {exc}"
                    )
                    with self._lock:
                        self._result_capture_failure_count += 1
                outcome = UiCommandOutcome(
                    command_id=command.command_id,
                    source=command.source,
                    action=command.action,
                    succeeded=True,
                    result=frozen_result,
                    error=result_capture_error,
                    completed_monotonic_sec=time.monotonic(),
                )
            with self._lock:
                bucket = self._outcomes[command.source]
                if len(bucket) == bucket.maxlen:
                    self._outcome_eviction_count += 1
                bucket.append(outcome)
            completed.append(outcome)
            from runtime_module.run_traceability import notify
            notify(self.event_observer, 'command_completed', dict(
                command_id=command.command_id, source=command.source, action=command.action,
                succeeded=outcome.succeeded, error=outcome.error,
                enqueued_monotonic_sec=command.enqueued_monotonic_sec,
                completed_monotonic_sec=outcome.completed_monotonic_sec))
        return completed

    def take_outcomes(
        self,
        source: str,
        *,
        max_count: int = 16,
    ) -> list[UiCommandOutcome]:
        source_id = self._normalize_identifier(source, "source")
        results: list[UiCommandOutcome] = []
        with self._lock:
            bucket = self._outcomes.get(source_id)
            while bucket and len(results) < max(0, int(max_count)):
                outcome = bucket.popleft()
                results.append(
                    UiCommandOutcome(
                        command_id=outcome.command_id,
                        source=outcome.source,
                        action=outcome.action,
                        succeeded=outcome.succeeded,
                        result=_thaw(outcome.result),
                        error=outcome.error,
                        completed_monotonic_sec=outcome.completed_monotonic_sec,
                    )
                )
        return results

    def close(self) -> bool:
        with self._lock:
            if not self._accepting and not self._commands:
                return True
            self._accepting = False
            self._dropped_on_close += len(self._commands)
            self._commands.clear()
            self._dispatchers.clear()
            return True

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "accepting": self._accepting,
                "command_capacity": self._command_capacity,
                "pending_commands": len(self._commands),
                "snapshot_sources": sorted(self._snapshots),
                "registered_dispatchers": sorted(self._dispatchers),
                "retained_outcomes": {
                    source: len(bucket)
                    for source, bucket in sorted(self._outcomes.items())
                },
                "rejected_count": self._rejected_count,
                "dropped_on_close": self._dropped_on_close,
                "outcome_eviction_count": self._outcome_eviction_count,
                "result_capture_failure_count": self._result_capture_failure_count,
            }

    @staticmethod
    def _normalize_identifier(value: str, label: str) -> str:
        identifier = str(value or "").strip()
        if not identifier:
            raise ValueError(f"UI command {label} must not be empty")
        if len(identifier) > 96:
            raise ValueError(f"UI command {label} is too long")
        return identifier


def dispatch_named_methods(
    target: Any,
    allowed_actions: set[str] | frozenset[str],
) -> Callable[[str, tuple[Any, ...], dict[str, Any]], Any]:
    """Build an allow-listed dispatcher without exposing arbitrary attributes."""

    allowed = frozenset(str(action) for action in allowed_actions)

    def dispatch(action: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if action not in allowed:
            raise ValueError(f"UI action is not allowed: {action}")
        callback = getattr(target, action, None)
        if not callable(callback):
            raise TypeError(f"UI action target is unavailable: {action}")
        return callback(*args, **kwargs)

    return dispatch
