"""Behavior-preserving legacy candidate filters extracted from the detector."""

from __future__ import annotations

from typing import Any, Mapping


def accept_legacy_candidate(
    facts: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    min_area_override: float,
) -> bool:
    """Return the pre-recipe accept/reject verdict for one watershed object."""

    variant = str(profile.get("policy_variant", "live_beta"))
    hull_area = float(facts["hull_area"])
    solidity = float(facts["solidity"])
    extent = float(facts["extent"])
    minor_axis = float(facts["minor_axis"])
    major_axis = float(facts["major_axis"])
    aspect_ratio = float(facts["aspect_ratio"])
    channel_width = float(facts["channel_width"])
    calibrated = bool(facts["calibrated"])

    if hull_area <= float(min_area_override):
        return False
    if solidity < float(profile["min_solidity"]):
        return False
    if extent < float(profile["min_extent"]):
        return False

    # The pre-calibration preview can still merge channel walls and multiple
    # droplets into one elongated contour. Keep the historical frame-relative
    # length guard active before calibration as well as after it.
    elongated_threshold = float(profile.get("elongated_aspect_threshold", 1.2))
    max_parallel_ratio = float(profile.get("max_parallel_frame_ratio", 0.0))
    if (
        aspect_ratio >= elongated_threshold
        and max_parallel_ratio > 0.0
        and major_axis
        > float(facts["frame_parallel_length"]) * max_parallel_ratio
    ):
        return False

    if variant == "stable":
        upper_ratio = (
            float(profile["calibrated_max_minor_ratio"])
            if calibrated
            else float(profile["uncalibrated_max_minor_ratio"])
        )
        return bool(
            minor_axis >= channel_width * float(profile["min_minor_ratio"])
            and minor_axis <= channel_width * upper_ratio
        )

    if variant == "live_beta":
        if not calibrated:
            return bool(
                minor_axis >= float(profile["uncalibrated_min_minor_px"])
                and minor_axis <= float(profile["uncalibrated_max_minor_px"])
            )
        if minor_axis < channel_width * float(profile["min_minor_ratio"]):
            return False
        if aspect_ratio < float(profile["elongated_aspect_threshold"]):
            return minor_axis <= channel_width * float(profile["sphere_max_minor_ratio"])
        if not (
            channel_width * float(profile["plug_min_minor_ratio"])
            <= minor_axis
            <= channel_width * float(profile["plug_max_minor_ratio"])
        ):
            return False
        if not bool(facts["is_parallel"]):
            return False
        return solidity >= float(profile["plug_min_solidity"])

    if variant == "offline_beta":
        if not calibrated:
            return True
        if minor_axis < channel_width * float(profile["min_minor_ratio"]):
            return False
        if bool(facts["in_edge_zone"]):
            return aspect_ratio <= float(profile["edge_max_aspect_ratio"])
        if major_axis > channel_width * float(profile["interior_max_major_ratio"]):
            return False
        if aspect_ratio < float(profile["elongated_aspect_threshold"]):
            return minor_axis <= channel_width * float(profile["sphere_max_minor_ratio"])

        plug_valid = bool(
            channel_width * float(profile["plug_min_minor_ratio"])
            <= minor_axis
            <= channel_width * float(profile["plug_max_minor_ratio"])
            and bool(facts["is_parallel"])
            and solidity >= float(profile["plug_min_solidity"])
        )
        if plug_valid:
            return True
        if aspect_ratio < float(profile["fallback_aspect_split"]):
            return solidity >= float(profile["fallback_mid_min_solidity"])
        return solidity >= float(profile["fallback_long_min_solidity"])

    raise ValueError(f"Unknown legacy compatibility filter variant: {variant}.")


def legacy_flow_tag(aspect_ratio: float, profile: Mapping[str, Any]) -> str:
    sphere_max = float(profile.get("sphere_tag_max_aspect", 1.2))
    squeezed_max = float(profile.get("squeezed_tag_max_aspect", 2.0))
    if float(aspect_ratio) < sphere_max:
        return "SPHERE"
    if float(aspect_ratio) < squeezed_max:
        return "SQUEEZED"
    return "PLUG"
