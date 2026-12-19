"""Clock-domain declarations for runtime records and deadline arithmetic."""

from __future__ import annotations


CLOCK_MONOTONIC = "monotonic"
CLOCK_UTC = "utc"
CLOCK_VIDEO = "video"
SUPPORTED_CLOCK_DOMAINS = frozenset({CLOCK_MONOTONIC, CLOCK_UTC, CLOCK_VIDEO})


class ClockDomainError(ValueError):
    """Raised when records from incompatible clock domains are combined."""


def normalize_clock_domain(value: object) -> str:
    domain = str(value or "").strip().lower()
    if domain not in SUPPORTED_CLOCK_DOMAINS:
        raise ClockDomainError(f"Unsupported or missing clock domain: {value!r}")
    return domain


def require_clock_domain(actual: object, expected: object) -> str:
    normalized_actual = normalize_clock_domain(actual)
    normalized_expected = normalize_clock_domain(expected)
    if normalized_actual != normalized_expected:
        raise ClockDomainError(
            f"Clock domain mismatch: expected {normalized_expected!r}, "
            f"got {normalized_actual!r}"
        )
    return normalized_actual

