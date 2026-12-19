# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Optional


VALID_GENERATION_DIRECTIONS = ("R", "L", "T", "B")
GENERATION_DIRECTION_PROMPT_TITLE = "液滴从哪一侧进入当前视野并沿主通道生成？"
GENERATION_DIRECTION_PROMPT_OPTIONS = (
    " R - 右侧 (Right) [默认]",
    " L - 左侧 (Left)",
    " T - 上方 (Top)",
    " B - 下方 (Bottom)",
)
GENERATION_DIRECTION_INPUT_PROMPT = "请输入液滴生成来向代码 [R/L/T/B]: "


def require_generation_direction(value) -> str:
    """Normalize known direction aliases; reject invalid run geometry explicitly."""
    candidate = str(value or "").strip().upper()
    candidate = {"RIGHT_TO_LEFT": "R", "LEFT_TO_RIGHT": "L",
                 "TOP_TO_BOTTOM": "T", "BOTTOM_TO_TOP": "B",
                 "R2L": "R", "L2R": "L", "T2B": "T", "B2T": "B"}.get(candidate, candidate)
    if candidate not in VALID_GENERATION_DIRECTIONS:
        raise ValueError(f"Unknown generation direction: {value!r}")
    return candidate


def normalize_generation_direction(value, *, default: str = "R") -> str:
    fallback = str(default or "R").strip().upper() or "R"
    if fallback not in VALID_GENERATION_DIRECTIONS:
        fallback = "R"

    candidate = str(value or "").strip().upper()
    if candidate in VALID_GENERATION_DIRECTIONS:
        return candidate
    return fallback


def is_horizontal_generation(direction: str) -> bool:
    normalized = normalize_generation_direction(direction)
    return normalized in {"R", "L"}


def derive_flow_direction(direction: str) -> str:
    normalized = normalize_generation_direction(direction)
    return (
        "R2L"
        if normalized == "R"
        else "L2R"
        if normalized == "L"
        else "B2T"
        if normalized == "B"
        else "T2B"
    )


def resolve_gate_ratio_for_flow(
    gate_line_ratio,
    flow_direction: Optional[str],
) -> Optional[float]:
    """
    Resolve a downstream counting-gate ratio from flow direction.

    `gate_line_ratio` is interpreted as distance from the downstream side that
    is far from the droplet-generation entrance. With the default 0.3:
    - R2L / B2T place the gate at 30% from left/top;
    - L2R / T2B place the gate at 70% from left/top.
    """

    ratio = _to_optional_float(gate_line_ratio)
    if ratio is None:
        return None
    if str(flow_direction or "").upper() in {"L2R", "T2B"}:
        return 1.0 - ratio
    return ratio


def _to_optional_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
