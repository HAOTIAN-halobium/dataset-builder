"""Explicit run inputs and incremental lifecycle-owned session assembly."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from runtime_module.prepare_hardware_capabilities import ConfirmedAdapterSelection


@dataclass(frozen=True)
class LiveRunRequest:
    channel_width_um: float
    channel_height_um: float
    generation_direction: str
    output_dir: str
    pump_mode: str
    diagnostic_auto_exit_sec: float
    diagnostic_catchable_exception_sec: float
    idle_highgui_poll_enabled: bool
    isolated_tk_ui_enabled: bool
    acquisition_execution_mode: str
    record_target_count: int
    ep_tube_time_limit_sec: int
    recording_fps: float
    preview_size: tuple[int, int]
    camera_adapter_selection: ConfirmedAdapterSelection | None = None
    pressure_adapter_selection: ConfirmedAdapterSelection | None = None
    pump_channel_map: tuple[tuple[str, int], ...] = ()
    pump_run_envelope_mbar: tuple[float, float] | None = None
    chip_geometry_profile_id: str = ""
    chip_roi_preflight_fingerprint: str = ""
    chip_frame_binding_id: str = ""
    chip_main_roi_rect: tuple[int, int, int, int] | None = None

    def with_adapter_selections(
        self,
        *,
        camera: ConfirmedAdapterSelection,
        pressure: ConfirmedAdapterSelection,
    ) -> LiveRunRequest:
        return replace(
            self,
            camera_adapter_selection=camera,
            pressure_adapter_selection=pressure,
        )

    def with_pump_selection(
        self,
        channel_map: dict[str, int],
        run_envelope_mbar: tuple[float, float] | None,
    ) -> LiveRunRequest:
        normalized_map = tuple(
            sorted((str(name), int(index)) for name, index in dict(channel_map).items())
        )
        normalized_envelope = (
            None
            if run_envelope_mbar is None
            else (float(run_envelope_mbar[0]), float(run_envelope_mbar[1]))
        )
        return replace(
            self,
            pump_channel_map=normalized_map,
            pump_run_envelope_mbar=normalized_envelope,
        )

    def with_chip_roi_preflight(
        self,
        *,
        profile_id: str,
        receipt_fingerprint: str,
        frame_binding_id: str,
        main_roi_rect: tuple[int, int, int, int],
    ) -> LiveRunRequest:
        return replace(
            self,
            chip_geometry_profile_id=str(profile_id),
            chip_roi_preflight_fingerprint=str(receipt_fingerprint),
            chip_frame_binding_id=str(frame_binding_id),
            chip_main_roi_rect=tuple(int(value) for value in main_roi_rect),
        )

    def to_context(self) -> dict[str, Any]:
        return {
            "channel_width_um": self.channel_width_um,
            "channel_height_um": self.channel_height_um,
            "generation_direction": self.generation_direction,
            "output_dir": str(Path(self.output_dir)),
            "pump_mode": self.pump_mode,
            "pump_channel_map": dict(self.pump_channel_map),
            "pump_run_envelope_mbar": self.pump_run_envelope_mbar,
            "diagnostic_auto_exit_sec": self.diagnostic_auto_exit_sec,
            "diagnostic_catchable_exception_sec": (
                self.diagnostic_catchable_exception_sec
            ),
            "idle_highgui_poll_enabled": self.idle_highgui_poll_enabled,
            "isolated_tk_ui_enabled": self.isolated_tk_ui_enabled,
            "acquisition_execution_mode": self.acquisition_execution_mode,
            "record_target_count": self.record_target_count,
            "ep_tube_time_limit_sec": self.ep_tube_time_limit_sec,
            "recording_fps": self.recording_fps,
            "preview_size": self.preview_size,
            "hardware_adapters": {
                "camera": (
                    None
                    if self.camera_adapter_selection is None
                    else self.camera_adapter_selection.to_dict()
                ),
                "pressure": (
                    None
                    if self.pressure_adapter_selection is None
                    else self.pressure_adapter_selection.to_dict()
                ),
            },
            "chip_geometry_profile_id": self.chip_geometry_profile_id,
            "chip_roi_preflight_fingerprint": self.chip_roi_preflight_fingerprint,
            "chip_frame_binding_id": self.chip_frame_binding_id,
            "chip_main_roi_rect": self.chip_main_roi_rect,
        }


class LiveSessionBuilder:
    """Construct a resource and immediately hand it to lifecycle ownership."""

    def __init__(self, lifecycle: Any, run_request: LiveRunRequest) -> None:
        self.lifecycle = lifecycle
        self.run_request = run_request
        self._resources: dict[str, Any] = {}

    def update_run_request(self, run_request: LiveRunRequest) -> None:
        self.run_request = run_request

    def build_resource(
        self,
        resource_name: str,
        factory: Callable[..., Any],
        claim: Callable[[Any], Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        resource_name = str(resource_name)
        if resource_name in self._resources:
            raise RuntimeError(f"session resource already built: {resource_name}")
        try:
            resource = factory(*args, **kwargs)
        except Exception as exc:
            pending = getattr(exc, "pending_pressure_controller", None)
            if pending is not None and resource_name == "pump":
                self.claim_resource(resource_name, pending, claim)
            raise
        try:
            claim(resource)
        except BaseException as claim_error:
            self._release_unclaimed(resource, claim_error)
            raise
        self._resources[resource_name] = resource
        return resource

    def claim_resource(
        self,
        name: str,
        resource: Any,
        claim: Callable[[Any], Any],
    ) -> Any:
        resource_name = str(name)
        if resource_name in self._resources:
            raise RuntimeError(f"session resource already built: {resource_name}")
        claim(resource)
        self._resources[resource_name] = resource
        return resource

    def get_resource(self, name: str) -> Any | None:
        return self._resources.get(str(name))

    @staticmethod
    def _release_unclaimed(resource: Any, claim_error: BaseException) -> None:
        """Release only a newly built object that lifecycle refused to own."""

        for method_name in ("close", "stop"):
            method = getattr(resource, method_name, None)
            if not callable(method):
                continue
            try:
                result = method()
                if result is False:
                    raise RuntimeError(
                        f"unclaimed resource {method_name} was not confirmed"
                    )
            except BaseException as release_error:  # noqa: BLE001 - cleanup boundary
                if hasattr(claim_error, "add_note"):
                    claim_error.add_note(
                        "unclaimed resource release also failed: "
                        f"{release_error!r}"
                    )
            return


__all__ = ["LiveRunRequest", "LiveSessionBuilder"]
