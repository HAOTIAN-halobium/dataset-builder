"""Interactive logical-to-physical pressure-channel mapping and recall."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from automation_module.sequences.pressure_channel_configuration import (
    MAX_PRESSURE_CHANNELS,
    MIN_PRESSURE_CHANNELS,
    PressureChannelConfiguration,
    PressureChannelDefinition,
    configuration_with_count,
    explicit_channel_configuration_from_metadata,
    validate_channel_configuration,
)
from automation_module.sequences.pressure_sequence import PressureSequencePlan

PRESSURE_CHANNEL_MAPPING_CONFIG_KEY = "last_pressure_channel_mapping"
PRESSURE_CHANNEL_MAPPING_VERSION = 1
_CHANNEL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True)
class PressureChannelMappingSelection:
    configuration: PressureChannelConfiguration
    physical_channels: dict[str, int]
    source: str
    reused_previous: bool = False


def load_template_channel_configuration(
    template_path: str | Path,
) -> PressureChannelConfiguration | None:
    """Load the formal schema-v3 template's logical channel configuration."""

    plan = PressureSequencePlan.load_json(template_path)
    return explicit_channel_configuration_from_metadata(plan.metadata)


def _read_config_object(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"Invalid settings object at {path}. Restore it or select another profile.")
    return dict(payload)


def load_remembered_pressure_channel_mapping(
    config_path: str | Path,
) -> PressureChannelMappingSelection | None:
    try:
        stored = _read_config_object(config_path).get(
            PRESSURE_CHANNEL_MAPPING_CONFIG_KEY
        )
        if not isinstance(stored, Mapping):
            return None
        if int(stored.get("version", 0)) != PRESSURE_CHANNEL_MAPPING_VERSION:
            return None
        raw_configuration = stored.get("configuration")
        raw_mapping = stored.get("physical_channels")
        if not isinstance(raw_configuration, Mapping) or not isinstance(
            raw_mapping, Mapping
        ):
            return None
        configuration = PressureChannelConfiguration.from_dict(raw_configuration)
        mapping = {str(key): int(value) for key, value in raw_mapping.items()}
        expected = {channel.channel_id for channel in configuration.channels}
        if set(mapping) != expected or len(set(mapping.values())) != len(mapping):
            return None
        return PressureChannelMappingSelection(
            configuration=configuration,
            physical_channels=mapping,
            source=str(stored.get("source") or "remembered"),
            reused_previous=True,
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None


def remember_pressure_channel_mapping(
    config_path: str | Path,
    selection: PressureChannelMappingSelection,
) -> None:
    """Atomically update only the remembered mapping in builder_config.json."""

    validate_channel_configuration(selection.configuration)
    expected = {channel.channel_id for channel in selection.configuration.channels}
    mapping = {
        str(key): int(value) for key, value in selection.physical_channels.items()
    }
    if set(mapping) != expected:
        raise ValueError("pressure-channel mapping must cover every logical channel")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("one physical pump channel cannot serve two logical channels")

    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _read_config_object(path)
    payload[PRESSURE_CHANNEL_MAPPING_CONFIG_KEY] = {
        "version": PRESSURE_CHANNEL_MAPPING_VERSION,
        "source": str(selection.source),
        "configuration": selection.configuration.to_dict(),
        "physical_channels": mapping,
    }
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=4)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _configuration_ids(
    configuration: PressureChannelConfiguration,
) -> tuple[str, ...]:
    return tuple(channel.channel_id for channel in configuration.channels)


def _mapping_is_available(
    selection: PressureChannelMappingSelection,
    available_indices: set[int],
) -> bool:
    values = list(selection.physical_channels.values())
    return (
        len(values) == len(selection.configuration.channels)
        and len(set(values)) == len(values)
        and all(value in available_indices for value in values)
    )


def _describe_mapping(selection: PressureChannelMappingSelection) -> str:
    labels = {
        channel.channel_id: channel.display_name
        for channel in selection.configuration.channels
    }
    return ", ".join(
        f"{labels[channel_id]} ({channel_id}) -> {physical_index}"
        for channel_id, physical_index in selection.physical_channels.items()
    )


def _ask_yes_no(
    prompt: str,
    *,
    default: bool,
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> bool:
    while True:
        raw = str(input_func(prompt) or "").strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes", "是", "确认", "复用"}:
            return True
        if raw in {"n", "no", "否", "重新", "不复用"}:
            return False
        output_func("❌ 请输入 y/yes 或 n/no。")


def _build_manual_configuration(
    max_count: int,
    remembered: PressureChannelMappingSelection | None,
    *,
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> PressureChannelConfiguration:
    remembered_channels = (
        list(remembered.configuration.channels) if remembered is not None else []
    )
    default_count = min(max_count, len(remembered_channels) or min(2, max_count))
    while True:
        raw_count = str(
            input_func(
                "请输入本次逻辑压力通道数量 "
                f"（{MIN_PRESSURE_CHANNELS}-{max_count}，默认 {default_count}）: "
            )
            or ""
        ).strip()
        try:
            count = default_count if not raw_count else int(raw_count)
        except ValueError:
            output_func("❌ 通道数量必须是整数。")
            continue
        if MIN_PRESSURE_CHANNELS <= count <= max_count:
            break
        output_func(f"❌ 通道数量必须在 {MIN_PRESSURE_CHANNELS}-{max_count} 之间。")

    defaults = list(configuration_with_count(count).channels)
    channels: list[PressureChannelDefinition] = []
    used_ids: set[str] = set()
    for index in range(count):
        seed = (
            remembered_channels[index]
            if index < len(remembered_channels)
            else defaults[index]
        )
        while True:
            raw_id = (
                str(
                    input_func(
                        f"第 {index + 1} 个逻辑通道名称/ID "
                        f"（小写字母、数字、下划线；默认 {seed.channel_id}）: "
                    )
                    or ""
                )
                .strip()
                .lower()
            )
            channel_id = raw_id or seed.channel_id
            if not _CHANNEL_ID_PATTERN.fullmatch(channel_id):
                output_func("❌ 名称必须以小写字母开头，且只含小写字母、数字或下划线。")
                continue
            if channel_id in used_ids:
                output_func("❌ 逻辑通道名称不能重复。")
                continue
            used_ids.add(channel_id)
            display_name = (
                seed.display_name
                if channel_id == seed.channel_id
                else channel_id.replace("_", " ").title()
            )
            runtime_role = channel_id if channel_id in {"oil", "water"} else ""
            channels.append(
                PressureChannelDefinition(
                    channel_id=channel_id,
                    display_name=display_name,
                    color=defaults[index].color,
                    runtime_role=runtime_role,
                )
            )
            break
    configuration = PressureChannelConfiguration(
        tuple(channels), profile_name="Main program pressure mapping"
    )
    validate_channel_configuration(configuration)
    return configuration


def _prompt_mapping(
    configuration: PressureChannelConfiguration,
    available_indices: set[int],
    choices: str,
    remembered: PressureChannelMappingSelection | None,
    *,
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> dict[str, int]:
    remembered_mapping = remembered.physical_channels if remembered is not None else {}
    selected: dict[str, int] = {}
    used_physical: set[int] = set()
    for channel in configuration.channels:
        remembered_index = remembered_mapping.get(channel.channel_id)
        default_index = (
            remembered_index
            if remembered_index in available_indices
            and remembered_index not in used_physical
            else None
        )
        while True:
            default_text = (
                f"，上次为 {default_index}；直接回车确认"
                if default_index is not None
                else ""
            )
            raw = str(
                input_func(
                    f"请将【{channel.display_name}】({channel.channel_id}) 映射到物理通道 "
                    f"（{choices}{default_text}）: "
                )
                or ""
            ).strip()
            if not raw and default_index is not None:
                physical_index = default_index
            else:
                try:
                    physical_index = int(raw)
                except ValueError:
                    output_func("❌ 通道号必须是整数，请重新输入。")
                    continue
            if physical_index not in available_indices:
                output_func(
                    f"❌ 输入通道不在系统检测到的可用压力通道内，请从 {choices} 中选择。"
                )
                continue
            if physical_index in used_physical:
                output_func("❌ 一个物理通道不能同时映射到两个逻辑通道。")
                continue
            selected[channel.channel_id] = physical_index
            used_physical.add(physical_index)
            break
    return selected


def request_pressure_channel_mapping_selection(
    channel_info: Sequence[Mapping[str, Any]],
    *,
    template_configuration: PressureChannelConfiguration | None,
    config_path: str | Path,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> PressureChannelMappingSelection:
    available_indices = {int(item["index"]) for item in channel_info}
    if not available_indices:
        raise RuntimeError("未检测到可用压力泵物理通道。")
    choices = "/".join(str(index) for index in sorted(available_indices))
    remembered = load_remembered_pressure_channel_mapping(config_path)

    if template_configuration is not None:
        validate_channel_configuration(template_configuration)
        configuration = template_configuration
        source = "pressure_template"
        output_func(
            "[PumpMapping] 压力模板逻辑通道: "
            + ", ".join(
                f"{channel.display_name} ({channel.channel_id})"
                for channel in configuration.channels
            )
        )
    else:
        source = "operator_profile"
        if remembered is not None and _mapping_is_available(
            remembered, available_indices
        ):
            output_func("[PumpMapping] 上次映射: " + _describe_mapping(remembered))
            if _ask_yes_no(
                "未配置压力模板。是否复用上次的逻辑名称与物理映射？[Y/n]: ",
                default=True,
                input_func=input_func,
                output_func=output_func,
            ):
                return PressureChannelMappingSelection(
                    remembered.configuration,
                    dict(remembered.physical_channels),
                    "remembered_operator_profile",
                    True,
                )
        configuration = _build_manual_configuration(
            min(MAX_PRESSURE_CHANNELS, len(available_indices)),
            remembered,
            input_func=input_func,
            output_func=output_func,
        )

    if len(configuration.channels) > len(available_indices):
        raise RuntimeError(
            f"模板/配置需要 {len(configuration.channels)} 个逻辑通道，但只检测到 "
            f"{len(available_indices)} 个物理通道（{choices}）。"
        )

    if remembered is not None:
        same_channels = set(_configuration_ids(remembered.configuration)) == set(
            _configuration_ids(configuration)
        )
        can_reuse = same_channels and _mapping_is_available(
            remembered, available_indices
        )
        if template_configuration is not None and can_reuse:
            output_func("[PumpMapping] 上次映射: " + _describe_mapping(remembered))
            if _ask_yes_no(
                "模板逻辑通道未变化。是否确认复用上次物理映射？[Y/n]: ",
                default=True,
                input_func=input_func,
                output_func=output_func,
            ):
                return PressureChannelMappingSelection(
                    configuration,
                    {
                        channel.channel_id: remembered.physical_channels[
                            channel.channel_id
                        ]
                        for channel in configuration.channels
                    },
                    "remembered_pressure_template",
                    True,
                )
        elif template_configuration is not None:
            output_func(
                "[PumpMapping] 模板逻辑通道或可用物理通道已变化；"
                "仅为名称匹配且仍可用的通道预填上次值，并逐项重新确认。"
            )

    mapping = _prompt_mapping(
        configuration,
        available_indices,
        choices,
        remembered,
        input_func=input_func,
        output_func=output_func,
    )
    return PressureChannelMappingSelection(configuration, mapping, source, False)


__all__ = [
    "PRESSURE_CHANNEL_MAPPING_CONFIG_KEY",
    "PressureChannelMappingSelection",
    "load_remembered_pressure_channel_mapping",
    "load_template_channel_configuration",
    "remember_pressure_channel_mapping",
    "request_pressure_channel_mapping_selection",
]
