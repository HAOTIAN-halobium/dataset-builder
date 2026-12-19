"""Non-blocking construction and atomic live-recipe switching."""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from typing import Any

from runtime_module.async_resource_cleanup import AsyncResourceCleanupRegistry
from vision_module.core.plugin_readiness import READY, preflight_plugin_instance
from vision_module.recipes import get_default_recipe_loader


def _mapping_payload(value: Any) -> dict[str, Any]:
    """Normalize dynamic worker callbacks at the dispatcher boundary."""
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _required_int(value: Any, context: str) -> int:
    if value is None:
        raise RuntimeError(f"{context} returned no token")
    return int(value)


@dataclass(frozen=True)
class RecipeSwitchResult:
    request_id: int
    state_id: str
    recipe_id: str
    status: str
    requested_monotonic_sec: float
    completed_monotonic_sec: float
    context_id: str = ""
    snapshot_sha256: str = ""
    worker_generation: int | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _PreparedRecipeSwitch:
    result: RecipeSwitchResult
    plugin: Any = None


class VisionRecipeDispatcher:
    """Keep plugin loading/preflight away from capture and presentation threads."""

    def __init__(
        self,
        worker,
        *,
        loader=None,
        preflight_fn=None,
        plugin_config=None,
        clock=None,
        prepare_timeout_sec=120.0,
        activation_timeout_sec=5.0,
        max_live_prepare_threads=2,
    ):
        self.worker = worker
        self.loader = loader or get_default_recipe_loader()
        self.preflight_fn = preflight_fn or preflight_plugin_instance
        self.plugin_config = dict(plugin_config or {})
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._request_id = 0
        self._future: Future | None = None
        self._latest_result: RecipeSwitchResult | None = None
        self._result_consumed = True
        self._prepared_activation: _PreparedRecipeSwitch | None = None
        self._worker_switch_token: int | None = None
        self._request_metadata: dict[str, Any] = {}
        self._activation_started_monotonic_sec: float | None = None
        self._request_threads: dict[int, threading.Thread] = {}
        self._cleanup_registry = AsyncResourceCleanupRegistry(
            thread_name="PreparedVisionPluginCleanup"
        )
        self.prepare_timeout_sec = max(0.01, float(prepare_timeout_sec))
        self.activation_timeout_sec = max(0.01, float(activation_timeout_sec))
        self.max_live_prepare_threads = max(1, int(max_live_prepare_threads))

    def submit(self, *, state_id: str, recipe_id: str, context_id: str = "") -> int:
        self._cleanup_registry.ensure_accepts_new_work(
            "vision recipe submit",
            additional_cleanup_slots=2,
        )
        self.cancel_pending()
        started = float(self._clock())
        with self._lock:
            live_prepare_threads = sum(
                1 for thread in self._request_threads.values() if thread.is_alive()
            )
            if live_prepare_threads >= self.max_live_prepare_threads:
                raise RuntimeError(
                    "vision recipe prepare domain has reached its blocked-thread "
                    f"limit ({self.max_live_prepare_threads}); restart the vision "
                    "runtime before retrying"
                )
            self._request_id += 1
            request_id = self._request_id
            self._latest_result = None
            self._result_consumed = True
            self._prepared_activation = None
            self._worker_switch_token = None
            self._activation_started_monotonic_sec = None
            self._request_metadata = {
                "request_id": request_id,
                "state_id": str(state_id),
                "recipe_id": str(recipe_id),
                "context_id": str(context_id),
                "requested_monotonic_sec": started,
            }
            future = Future()
            thread = threading.Thread(
                target=self._run_prepare_request,
                args=(
                    future,
                    request_id,
                    str(state_id),
                    str(recipe_id),
                    started,
                    str(context_id),
                ),
                name=f"VisionRecipePrepare-{request_id}",
                daemon=True,
            )
            self._future = future
            self._request_threads[request_id] = thread
        thread.start()
        return request_id

    def poll(self) -> dict[str, Any] | None:
        with self._lock:
            future = self._future
            cached = self._latest_result
            consumed = self._result_consumed
            prepared_activation = self._prepared_activation
            worker_token = self._worker_switch_token
        if cached is not None and not consumed:
            with self._lock:
                self._result_consumed = True
            return cached.to_dict()
        if worker_token is not None and prepared_activation is not None:
            poll_switch = getattr(self.worker, "poll_plugin_switch", None)
            raw_worker_result = poll_switch(worker_token) if callable(poll_switch) else None
            worker_result = (
                None if raw_worker_result is None else _mapping_payload(raw_worker_result)
            )
            if worker_result is None:
                with self._lock:
                    activation_started = self._activation_started_monotonic_sec
                if (
                    activation_started is None
                    or float(self._clock()) - activation_started
                    < self.activation_timeout_sec
                ):
                    return None
                cancel_with_status = getattr(
                    self.worker, "cancel_plugin_switch_with_status", None
                )
                if callable(cancel_with_status):
                    worker_result = _mapping_payload(cancel_with_status(worker_token))
                else:
                    cancel_switch = getattr(self.worker, "cancel_plugin_switch", None)
                    cancelled = bool(cancel_switch(worker_token)) if callable(cancel_switch) else False
                    worker_result = {
                        "status": "cancelled" if cancelled else "failed",
                        "cancelled": cancelled,
                    }
                if str(worker_result.get("status") or "") != "active":
                    worker_result = {
                        **worker_result,
                        "status": "failed",
                        "reason": (
                            "vision recipe safe-boundary activation timed out after "
                            f"{self.activation_timeout_sec:.1f}s"
                        ),
                    }
            status = str(worker_result.get("status") or "failed")
            result = RecipeSwitchResult(
                **{
                    **prepared_activation.result.to_dict(),
                    "status": status,
                    "completed_monotonic_sec": float(self._clock()),
                    "worker_generation": int(worker_result.get("generation", 0)),
                    "reason": str(worker_result.get("reason") or ""),
                }
            )
            with self._lock:
                if worker_token != self._worker_switch_token:
                    return None
                self._worker_switch_token = None
                self._prepared_activation = None
                self._activation_started_monotonic_sec = None
                self._latest_result = result
                self._result_consumed = True
            return result.to_dict()
        if future is None:
            return None
        if not future.done():
            with self._lock:
                metadata = dict(self._request_metadata)
            started = float(metadata.get("requested_monotonic_sec") or self._clock())
            if float(self._clock()) - started < self.prepare_timeout_sec:
                return None
            result = RecipeSwitchResult(
                request_id=int(metadata.get("request_id") or self._request_id),
                state_id=str(metadata.get("state_id") or ""),
                recipe_id=str(metadata.get("recipe_id") or ""),
                status="failed",
                requested_monotonic_sec=started,
                completed_monotonic_sec=float(self._clock()),
                context_id=str(metadata.get("context_id") or ""),
                reason=(
                    "vision recipe construction/preflight timed out after "
                    f"{self.prepare_timeout_sec:.1f}s"
                ),
            )
            with self._lock:
                self._request_id += 1
                self._future = None
                self._latest_result = result
                self._result_consumed = True
            return result.to_dict()
        prepared = future.result()
        with self._lock:
            if prepared.result.request_id != self._request_id:
                self._future = None
                self._close_plugin(prepared.plugin)
                return None
            if prepared.result.status != "prepared":
                self._latest_result = prepared.result
                self._result_consumed = True
                self._future = None
                return prepared.result.to_dict()
            request_switch = getattr(self.worker, "request_plugin_switch", None)
            if callable(request_switch):
                self._worker_switch_token = _required_int(
                    request_switch(
                        prepared.plugin,
                        recipe_id=prepared.result.recipe_id,
                        plugin_prepared=True,
                    ),
                    "vision worker plugin switch",
                )
                self._prepared_activation = prepared
                self._activation_started_monotonic_sec = float(self._clock())
                self._future = None
                return None
            try:
                switch = self.worker.switch_plugin(
                    prepared.plugin,
                    recipe_id=prepared.result.recipe_id,
                    plugin_prepared=True,
                )
                result = RecipeSwitchResult(
                    **{
                        **prepared.result.to_dict(),
                        "status": "active",
                        "completed_monotonic_sec": float(self._clock()),
                        "worker_generation": int(switch["generation"]),
                    }
                )
            except Exception as exc:
                self._close_plugin(prepared.plugin)
                result = RecipeSwitchResult(
                    **{
                        **prepared.result.to_dict(),
                        "status": "failed",
                        "completed_monotonic_sec": float(self._clock()),
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                )
            self._latest_result = result
            self._result_consumed = True
            self._future = None
            return result.to_dict()
        return None

    def cancel_pending(self) -> dict[str, Any]:
        """Invalidate a running/prepared request before worker activation."""

        plugin_to_close = None
        worker_token = None
        with self._lock:
            future = self._future
            cancelled_request_id = self._request_id
            cancelled_metadata = dict(self._request_metadata)
            if future is not None and future.done():
                try:
                    plugin_to_close = future.result().plugin
                except Exception:
                    plugin_to_close = None
            if self._prepared_activation is not None and self._worker_switch_token is None:
                plugin_to_close = self._prepared_activation.plugin
            if self._prepared_activation is not None:
                cancelled_metadata = {
                    **cancelled_metadata,
                    **self._prepared_activation.result.to_dict(),
                }
            worker_token = self._worker_switch_token
            self._request_id += 1
            self._future = None
            self._latest_result = None
            self._result_consumed = True
            self._prepared_activation = None
            self._worker_switch_token = None
            self._activation_started_monotonic_sec = None
            request_id = self._request_id
        worker_outcome = {"cancelled": True, "status": "not_queued"}
        if worker_token is not None:
            cancel_with_status = getattr(
                self.worker, "cancel_plugin_switch_with_status", None
            )
            if callable(cancel_with_status):
                worker_outcome = _mapping_payload(cancel_with_status(worker_token))
            else:
                cancel_switch = getattr(self.worker, "cancel_plugin_switch", None)
                cancelled = bool(cancel_switch(worker_token)) if callable(cancel_switch) else False
                worker_outcome = {
                    "cancelled": cancelled,
                    "status": "cancelled" if cancelled else "not_found",
                }
        if plugin_to_close is not None:
            self._close_plugin(plugin_to_close)
        return {
            "request_id": request_id,
            "cancelled_request_id": cancelled_request_id,
            "worker_switch_token": worker_token,
            "state_id": str(cancelled_metadata.get("state_id") or ""),
            "recipe_id": str(cancelled_metadata.get("recipe_id") or ""),
            "context_id": str(cancelled_metadata.get("context_id") or ""),
            "snapshot_sha256": str(
                cancelled_metadata.get("snapshot_sha256") or ""
            ),
            **worker_outcome,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            future = self._future
            result = self._latest_result
            return {
                "request_id": self._request_id,
                "preparing": bool(future is not None and not future.done()),
                "worker_switch_pending": self._worker_switch_token is not None,
                "pending": bool(
                    (future is not None and not future.done())
                    or self._worker_switch_token is not None
                ),
                "prepare_timeout_sec": self.prepare_timeout_sec,
                "activation_timeout_sec": self.activation_timeout_sec,
                "max_live_prepare_threads": self.max_live_prepare_threads,
                "live_prepare_thread_count": sum(
                    1 for thread in self._request_threads.values() if thread.is_alive()
                ),
                "latest_result": result.to_dict() if result else None,
                "plugin_cleanup": self._cleanup_registry.status(),
            }

    def shutdown(self, wait=False, cleanup_timeout_sec=2.0) -> bool:
        retry_previous_cleanup = bool(
            self._cleanup_registry.status()["unresolved_count"]
        )
        self.cancel_pending()
        deadline = time.monotonic() + max(0.0, float(cleanup_timeout_sec))
        with self._lock:
            threads = list(self._request_threads.values())
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        threads_stopped = all(not thread.is_alive() for thread in threads)
        dispatcher_cleanup_ok = self._wait_for_cleanup(
            max(0.0, deadline - time.monotonic()),
            retry_failed=retry_previous_cleanup,
        )
        wait_cleanup = getattr(self.worker, "wait_for_plugin_cleanup", None)
        if callable(wait_cleanup):
            worker_cleanup_ok = bool(
                wait_cleanup(timeout=max(0.0, deadline - time.monotonic()))
            )
        else:
            worker_cleanup_ok = True
        return bool(threads_stopped and dispatcher_cleanup_ok and worker_cleanup_ok)

    def _run_prepare_request(
        self,
        future,
        request_id,
        state_id,
        recipe_id,
        started,
        context_id,
    ) -> None:
        try:
            result = self._load_and_prepare(
                request_id,
                state_id,
                recipe_id,
                started,
                context_id,
            )
            with self._lock:
                still_owned = (
                    int(request_id) == self._request_id and self._future is future
                )
                if not still_owned and result.plugin is not None:
                    self._close_plugin(result.plugin)
                    result = _PreparedRecipeSwitch(
                        RecipeSwitchResult(
                            **{
                                **result.result.to_dict(),
                                "status": "superseded",
                                "completed_monotonic_sec": float(self._clock()),
                                "reason": (
                                    "request changed before prepared result publication; "
                                    "plugin was not activated"
                                ),
                            }
                        ),
                        None,
                    )
                future.set_result(result)
        except BaseException as exc:
            future.set_exception(exc)
        finally:
            with self._lock:
                self._request_threads.pop(int(request_id), None)

    def _load_and_prepare(
        self,
        request_id,
        state_id,
        recipe_id,
        started,
        context_id,
    ):
        snapshot_sha256 = ""
        plugin = None
        try:
            resolved = self.loader.resolve(recipe_id)
            snapshot_sha256 = str(resolved.snapshot_sha256)
            if str(resolved.runtime_mode).lower() != "live":
                raise RuntimeError(
                    f"recipe {recipe_id!r} is {resolved.runtime_mode!r}, not live-qualified"
                )
            plugin_config = {
                **self.plugin_config,
                "active_generation_state_id": str(state_id),
                "generation_state_context_id": str(context_id),
            }
            plugin = self.loader.create(recipe_id, config=plugin_config)
            preflight = dict(self.preflight_fn(plugin) or {})
            if str(preflight.get("status") or "") != READY:
                raise RuntimeError(
                    f"recipe preflight failed: {preflight.get('status')}: {preflight.get('reason')}"
                )
            with self._lock:
                if request_id != self._request_id:
                    self._close_plugin(plugin)
                    return _PreparedRecipeSwitch(
                        RecipeSwitchResult(
                            request_id=request_id,
                            state_id=state_id,
                            recipe_id=recipe_id,
                            status="superseded",
                            requested_monotonic_sec=started,
                            completed_monotonic_sec=float(self._clock()),
                            context_id=context_id,
                            snapshot_sha256=snapshot_sha256,
                            reason="newer recipe request exists; plugin was not activated",
                        ),
                        None,
                    )
            reset = getattr(plugin, "reset", None)
            if callable(reset):
                reset()
            with self._lock:
                if request_id != self._request_id:
                    self._close_plugin(plugin)
                    return _PreparedRecipeSwitch(
                        RecipeSwitchResult(
                            request_id=request_id,
                            state_id=state_id,
                            recipe_id=recipe_id,
                            status="superseded",
                            requested_monotonic_sec=started,
                            completed_monotonic_sec=float(self._clock()),
                            context_id=context_id,
                            snapshot_sha256=snapshot_sha256,
                            reason="request changed while plugin reset; plugin was not activated",
                        ),
                        None,
                    )
            return _PreparedRecipeSwitch(
                RecipeSwitchResult(
                    request_id=request_id,
                    state_id=state_id,
                    recipe_id=recipe_id,
                    status="prepared",
                    requested_monotonic_sec=started,
                    completed_monotonic_sec=float(self._clock()),
                    context_id=context_id,
                    snapshot_sha256=snapshot_sha256,
                ),
                plugin,
            )
        except Exception as exc:
            self._close_plugin(plugin)
            return _PreparedRecipeSwitch(
                RecipeSwitchResult(
                    request_id=request_id,
                    state_id=state_id,
                    recipe_id=recipe_id,
                    status="failed",
                    requested_monotonic_sec=started,
                    completed_monotonic_sec=float(self._clock()),
                    context_id=context_id,
                    snapshot_sha256=snapshot_sha256,
                    reason=f"{type(exc).__name__}: {exc}",
                )
            )

    def _close_plugin(self, plugin) -> None:
        self._cleanup_registry.schedule(plugin)

    def _wait_for_cleanup(
        self,
        timeout: float,
        *,
        retry_failed: bool = True,
    ) -> bool:
        return self._cleanup_registry.wait(
            timeout=max(0.0, float(timeout)),
            retry_failed=retry_failed,
        )
