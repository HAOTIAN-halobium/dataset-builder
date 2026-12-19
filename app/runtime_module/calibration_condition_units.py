"""Explicit unit admission for the currently supported statistical cartridges."""
def require_pixel_condition_support(detector):
    from automation_module.steady_state.cartridges.window_streak_core import WindowStreakCoreCartridge
    from automation_module.steady_state.cartridges.legacy_cv_drift import LegacyCvDriftCartridge
    # Both use ratios of lengths, counts and elapsed time. Unknown cartridges
    # require an explicit unit review; their thresholds are never reinterpreted.
    if type(detector) not in (WindowStreakCoreCartridge, LegacyCvDriftCartridge):
        raise ValueError('This condition has no verified pixel-unit contract; use physical calibration')
