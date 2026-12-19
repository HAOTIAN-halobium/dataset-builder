from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Callable, Optional


def load_remembered_channel_height(
    config_path,
    *,
    default_height_um: float = 100.0,
) -> float:
    path = Path(config_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        value = payload.get("channel_geometry", {}).get("channel_height_um")
        parsed = float(value)
        if math.isfinite(parsed) and parsed > 0:
            return parsed
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return float(default_height_um)


def remember_channel_height(config_path, channel_height_um: float) -> None:
    path = Path(config_path)
    payload = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
        except (OSError, ValueError, json.JSONDecodeError):
            payload = {}
    payload["channel_geometry"] = {
        **dict(payload.get("channel_geometry") or {}),
        "channel_height_um": float(channel_height_um),
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )


def request_remembered_channel_height(
    config_path,
    *,
    default_height_um: float = 100.0,
    input_fn: Callable[[str], str] = input,
) -> float:
    remembered = load_remembered_channel_height(
        config_path,
        default_height_um=default_height_um,
    )
    raw = input_fn(
        "请输入芯片主通道高度（单位：微米，直接回车沿用 "
        f"{remembered:g}）: "
    ).strip()
    try:
        selected = remembered if not raw else float(raw)
        if not math.isfinite(selected) or selected <= 0:
            raise ValueError
    except ValueError:
        print(f"⚠️ 通道高度输入无效，已沿用 {remembered:g} 微米。")
        selected = remembered
    try:
        remember_channel_height(config_path, selected)
    except OSError as exc:
        print(f"⚠️ 无法记忆通道高度，本次仍使用 {selected:g} 微米：{exc}")
    return float(selected)


def build_physical_measurement_runtime_config(config_cls, channel_height_um: float):
    assumptions = dict(
        getattr(config_cls, "PHYSICAL_MEASUREMENT_ASSUMPTIONS", {}) or {}
    )
    return {
        "enabled": bool(getattr(config_cls, "PHYSICAL_MEASUREMENT_ENABLED", True)),
        "cartridge_id": str(
            getattr(
                config_cls,
                "PHYSICAL_MEASUREMENT_CARTRIDGE",
                "musterd_2015_rectangular_elongated",
            )
        ),
        "channel_height_um": float(channel_height_um),
        "channel_cross_section_profile": str(
            assumptions.get("channel_cross_section_profile", "rectangular_sharp_corner")
        ),
        "water_phase_wetting": str(
            assumptions.get("water_phase_wetting", "unknown")
        ),
        "confinement_confirmed": bool(assumptions.get("confinement_confirmed", False)),
        "quasi_static_confirmed": bool(assumptions.get("quasi_static_confirmed", False)),
        "thin_film_confirmed": bool(assumptions.get("thin_film_confirmed", False)),
    }

