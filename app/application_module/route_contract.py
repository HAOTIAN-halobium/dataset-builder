"""Widget-free authoritative route order and user-facing labels."""

from __future__ import annotations

CANONICAL_ROUTES = (
    "plan",
    "prepare",
    "run",
    "cleaning",
    "offline",
    "review",
    "settings",
    "diagnostics_maintenance",
)

ROUTE_LABELS = {
    "prepare": "PREPARE",
    "plan": "PRESSURE STUDIO",
    "run": "LIVE",
    "cleaning": "CLEANING",
    "offline": "OFFLINE",
    "review": "REVIEW",
    "settings": "SETTINGS",
    "diagnostics_maintenance": "DIAGNOSTICS / MAINTENANCE",
}

__all__ = ["CANONICAL_ROUTES", "ROUTE_LABELS"]
