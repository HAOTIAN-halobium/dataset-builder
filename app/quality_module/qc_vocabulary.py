"""Shared names for the quality conservative QC sidecar.

Only engineering integrity checks are active here. Scientific thresholds stay
disabled until the project has validated reference data and benchmark rules.
"""

QC_SCHEMA_VERSION = "quality_qc_sidecar_v2"

QC_STATUS_PASSED_BASIC_INTEGRITY = "passed_basic_integrity"
QC_STATUS_FAILED_BASIC_INTEGRITY = "failed_basic_integrity"
QC_STATUS_INSUFFICIENT_DATA = "insufficient_data"

FLAG_SEVERITY_ERROR = "error"
FLAG_SEVERITY_INFO = "info"

DISABLED_UNVALIDATED_CHECKS = [
    {
        "code": "conditional_physical_consistency_violation",
        "status": "disabled_unvalidated",
        "disabled_reason": "requires_matched_context_and_campaign_empirical_boundary",
        "note": (
            "Reserved for pressure-response trends that appear counterphysical only "
            "after matching pressure path, platform conditioning, chip/session, actual "
            "pressure, flow state and vision recipe. It is a review flag, not a hard "
            "failure rule."
        ),
    },
    {
        "code": "actual_fps_too_low",
        "status": "disabled_unvalidated",
        "disabled_reason": "threshold_not_validated",
        "note": "FPS threshold needs benchmark data before it can be treated as QC evidence.",
    },
    {
        "code": "droplet_frequency_near_sampling_limit",
        "status": "disabled_unvalidated",
        "disabled_reason": "threshold_not_validated",
        "note": "Sampling-limit criteria are deferred until camera/algorithm benchmark data exist.",
    },
    {
        "code": "diameter_out_of_range",
        "status": "disabled_unvalidated",
        "disabled_reason": "threshold_not_validated",
        "note": "Diameter bounds are not yet experimentally validated across regimes.",
    },
    {
        "code": "diameter_cv_too_high",
        "status": "disabled_unvalidated",
        "disabled_reason": "threshold_not_validated",
        "note": "Diameter CV thresholds belong to the later hard-QC calibration work.",
    },
    {
        "code": "frequency_cv_too_high",
        "status": "disabled_unvalidated",
        "disabled_reason": "threshold_not_validated",
        "note": "Frequency CV thresholds belong to the later hard-QC calibration work.",
    },
    {
        "code": "pressure_not_reached",
        "status": "disabled_unvalidated",
        "disabled_reason": "requires_future_steady_state_recording_semantics",
        "note": (
            "Deferred. The intended future meaning is a recording that entered "
            "final capture but terminated before a stable completion condition."
        ),
    },
    {
        "code": "low_detection_continuity",
        "status": "disabled_unvalidated",
        "disabled_reason": "requires_future_detector_benchmark",
        "note": "Continuity criteria need ground-truth replay before activation.",
    },
    {
        "code": "unstable_window",
        "status": "disabled_unvalidated",
        "disabled_reason": "requires_future_steady_state_detector",
        "note": "Steady-window classification is deferred to the future detector task.",
    },
    {
        "code": "vision_algorithm_limited",
        "status": "disabled_unvalidated",
        "disabled_reason": "requires_future_detector_benchmark",
        "note": "Reserved for known cartridge/regime limitations found by formal benchmark.",
    },
]
