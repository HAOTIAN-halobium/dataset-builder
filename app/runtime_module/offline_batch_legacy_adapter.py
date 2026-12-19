"""COMPONENT-free binding contract from the typed batch service to ``process_video``.

The caller supplies both the legacy callable and pressure provenance resolver.
Importing this module never imports ``offline_main`` or opens retained media.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from runtime_module.offline_batch_workflow import (
    OfflineBatchItem,
    OfflineBatchRequest,
)
from runtime_module.offline_job_contract import OfflineJobSpec


@dataclass(frozen=True)
class LegacyPressureContext:
    oil_mbar: float
    water_mbar: float
    transition_from: tuple[float, float] | None
    provenance: str
    source_ref: str
    channel_context: dict = field(default_factory=dict)


LegacyProcessVideo = Callable[..., object]
LegacyPressureResolver = Callable[[OfflineBatchItem], LegacyPressureContext]


def build_legacy_process_video_processor(
    process_video: LegacyProcessVideo,
    pressure_resolver: LegacyPressureResolver,
) -> Callable[[OfflineBatchItem, OfflineBatchRequest], object]:
    """Return the shared queue port with the retained legacy argument mapping."""

    def process(item: OfflineBatchItem, request: OfflineBatchRequest) -> object:
        context = item.supplement_context
        if context is not None:
            from data_module.offline_supplement_contract import OfflineSupplementContext
            import math
            from pathlib import Path
            if not isinstance(context, OfflineSupplementContext) or not context.is_formal or not context.operator_confirmed or context.target is None:
                raise ValueError('Formal supplement target is not confirmed')
            if Path(context.offline_source_path).resolve() != item.video_path.resolve() or not request.save_data:
                raise ValueError('Formal supplement source or saving selection changed')
            target = context.target
            if not all(math.isfinite(v) for v in (target.oil_after_mbar, target.water_after_mbar)):
                raise ValueError('This supplement contract requires a verified Oil / Water target')
            before = ((target.oil_before_mbar, target.water_before_mbar)
                      if target.oil_before_mbar is not None and target.water_before_mbar is not None else None)
            pressure = LegacyPressureContext(target.oil_after_mbar, target.water_after_mbar,
                before, 'formal_live_target', target.point_id)
        else:
            pressure = pressure_resolver(item)
        parameters: Mapping[str, object] = request.analysis_parameters
        plugin_config = parameters.get("plugin_config")
        if plugin_config is not None and not isinstance(plugin_config, Mapping):
            raise TypeError("plugin_config must be a mapping when supplied")
        should_stop = request.should_stop
        callbacks = {}
        if context is not None:
            callbacks['supplement_context'] = context
        if pressure.channel_context:
            callbacks["channel_pressure_context"] = pressure.channel_context
            callbacks["pressure_trace_path"] = pressure.channel_context.get("channel_pressure_trace_ref")
        if request.on_unsteady_review is not None:
            callbacks["unsteady_review_callback"] = request.on_unsteady_review
        if request.on_preview is not None:
            def preview(frame, current, total):
                if request.on_preview is not None:
                    request.on_preview(frame, current, total, item.video_path.name)
            callbacks["preview_frame_callback"] = preview
        if item.calibration_selection is not None:
            from copy import deepcopy
            callbacks['calibration_selection'] = deepcopy(item.calibration_selection)
        if request.geometry.measurement_mode != 'physical':
            callbacks['measurement_mode'] = request.geometry.measurement_mode
        from runtime_module.offline_profile_matching import SOURCE_LIVE_PROFILE
        profile_name = request.analysis_profile.profile_id
        if profile_name == SOURCE_LIVE_PROFILE:
            if item.profile_match.get('status') != 'matched':
                raise ValueError(item.profile_match.get('message') or 'Select an Offline profile explicitly.')
            from vision_module.recipes.loader import VisionRecipeLoader
            matched = VisionRecipeLoader().resolve(item.profile_match['recipe_id'])
            if 'recipe:' + matched.snapshot_sha256 != item.profile_match['version']:
                raise ValueError('Matched profile changed after input checking; check inputs again.')
            profile_name = matched.plugin_name
        return process_video(
            str(item.video_path),
            output_dir=str(request.output_dir),
            real_width=request.geometry.channel_width_um,
            p_oil=pressure.oil_mbar,
            p_water=pressure.water_mbar,
            junction_pos=str(parameters.get("generation_direction") or "R"),
            save_data=request.save_data,
            channel_height=request.geometry.channel_height_um,
            plugin_name=profile_name,
            plugin_config=dict(plugin_config or {}),
            show_window=False,
            write_ui_video=parameters.get("write_ui_video", True),
            opencv_threads=parameters.get("opencv_threads"),
            transition_from=pressure.transition_from,
            pressure_transition_provenance=pressure.provenance,
            pressure_transition_source_ref=pressure.source_ref,
            should_stop=should_stop if callable(should_stop) else None,
            **callbacks,
        )

    return process


def legacy_call_contract() -> tuple[str, ...]:
    """Names intentionally equivalent to the retained batch ``process_video`` call."""

    return (
        "video_path",
        "output_dir",
        "real_width",
        "p_oil",
        "p_water",
        "junction_pos",
        "save_data",
        "channel_height",
        "plugin_name",
        "plugin_config",
        "show_window",
        "write_ui_video",
        "opencv_threads",
        "transition_from",
        "pressure_transition_provenance",
        "pressure_transition_source_ref",
        "should_stop",
    )


def invoke_legacy_process_video_job(
    process_video: LegacyProcessVideo,
    job: OfflineJobSpec,
) -> object:
    """Invoke the retained processor only through an exact two-role profile."""

    job.validate()
    channels = job.compatibility_profile == 'channels-v1'
    if channels:
        from automation_module.sequences.pressure_channel_configuration import PressureChannelConfiguration, normalized_pressure_map
        raw_config = job.analysis_parameters.get('pressure_channel_configuration')
        if not isinstance(raw_config, Mapping):
            raise ValueError('Channel configuration is required')
        config = PressureChannelConfiguration.from_dict(raw_config)
        targets = normalized_pressure_map(job.pressure.target_map(), configuration=config, label="offline pressure")
        channel_context = dict(pressure_data_profile='channels-v1', pressure_channel_configuration=config.to_dict(),
            pressure_targets_mbar=targets, pressure_before_mbar=dict(job.pressure.transition_from_mbar))
        oil_mbar = water_mbar = float('nan')
    else:
        oil_mbar, water_mbar = job.require_legacy_process_video()
    parameters = job.analysis_parameters
    plugin_config = parameters.get("plugin_config")
    if plugin_config is not None and not isinstance(plugin_config, Mapping):
        raise TypeError("plugin_config must be a mapping when supplied")
    transition = dict(job.pressure.transition_from_mbar)
    if not channels and transition and set(transition) != {"oil", "water"}:
        raise ValueError("legacy transition context must contain exactly oil and water")
    return process_video(
        str(job.source.path),
        output_dir=str(job.output_dir),
        real_width=job.geometry.channel_width_um,
        p_oil=oil_mbar,
        p_water=water_mbar,
        junction_pos=str(parameters.get("generation_direction") or "R"),
        save_data=job.save_data,
        channel_height=job.geometry.channel_height_um,
        plugin_name=job.profile.profile_id,
        plugin_config=dict(plugin_config or {}),
        show_window=False,
        write_ui_video=parameters.get("write_ui_video", True),
        opencv_threads=parameters.get("opencv_threads"),
        transition_from=(transition["oil"], transition["water"]) if transition and not channels else None,
        pressure_transition_provenance=job.pressure.provenance,
        pressure_transition_source_ref=job.pressure.source_ref,
        **({"channel_pressure_context": channel_context} if channels else {}),
    )


__all__ = [
    "LegacyPressureContext",
    "LegacyPressureResolver",
    "LegacyProcessVideo",
    "build_legacy_process_video_processor",
    "invoke_legacy_process_video_job",
    "legacy_call_contract",
]
