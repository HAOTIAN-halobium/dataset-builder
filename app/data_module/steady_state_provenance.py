"""Shared live/offline steady-trigger and completion vocabulary."""

STEADY_TRIGGER_NOT_TRIGGERED = "not_triggered"
STEADY_TRIGGER_AUTOMATIC = "automatic_steady_detector"
STEADY_TRIGGER_OPERATOR_FORCED = "operator_forced_final"
STEADY_TRIGGER_SOURCES = {
    STEADY_TRIGGER_NOT_TRIGGERED,
    STEADY_TRIGGER_AUTOMATIC,
    STEADY_TRIGGER_OPERATOR_FORCED,
}

STEADY_OUTCOME_PENDING = "pending"
STEADY_OUTCOME_FINAL_PENDING = "final150_pending"
STEADY_OUTCOME_COMPLETE = "steady_final150_complete"
STEADY_OUTCOME_INCOMPLETE = "steady_final150_incomplete"
STEADY_OUTCOME_FORCED_COMPLETE = "forced_final150_complete"
STEADY_OUTCOME_FIXED_DURATION = "fixed_duration_complete"
STEADY_OUTCOME_OPERATOR_COMPLETE = "operator_complete"
STEADY_OUTCOME_TIMED_OBSERVATION = "timed_observation_complete"
STEADY_OUTCOME_EARLY_FINALIZED = "operator_early_finalized"
STEADY_OUTCOME_WAIT_TIMEOUT = "steady_wait_timeout"
STEADY_OUTCOME_PRESSURE_TIMEOUT = "pressure_readiness_timeout"
STEADY_OUTCOME_INTERRUPTED = "interrupted"
STEADY_OUTCOME_COMMIT_FAILED = "commit_failed"


def scientific_steady_state_claim(trigger_source, outcome) -> bool:
    return bool(
        str(trigger_source or "") == STEADY_TRIGGER_AUTOMATIC
        and str(outcome or "") == STEADY_OUTCOME_COMPLETE
    )
