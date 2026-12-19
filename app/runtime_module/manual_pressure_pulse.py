"""Explicit pulse preferences and deadline restoration; no hardware creation."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Callable, Mapping
import uuid


KEY_GROUPS = (("O", "L", "I"), ("W", "S", "E"),
              ("R", "F", "T"), ("U", "J", "Y"))
KEY_ROLES = ('oil', 'water', 'ch3', 'ch4')


def keyboard_channels(channels):
    """Stable default slots; renaming and row ordering never change bindings."""
    names = set(channels)
    remaining = sorted(names.difference(KEY_ROLES))
    slots = [name if name in names else None for name in KEY_ROLES]
    for index, value in enumerate(slots):
        if value is None and remaining:
            slots[index] = remaining.pop(0)
    if remaining:
        raise ValueError('At most four pressure keyboard channels are supported')
    return tuple(slots)


def keyboard_binding_snapshot(mapping):
    """Persist the displayed slot/ID/physical binding without relying on names."""
    return [dict(slot=index+1, channel_id=name, physical_channel=mapping[name],
                 increase=keys[0], decrease=keys[1], pulse=keys[2])
            for index, (name, keys) in enumerate(zip(keyboard_channels(mapping), KEY_GROUPS))
            if name is not None]


@dataclass(frozen=True)
class PulseSetting:
    increment_mbar: float
    duration_sec: float

    def __post_init__(self) -> None:
        if not all(math.isfinite(v) and v > 0 for v in (self.increment_mbar, self.duration_sec)):
            raise ValueError("Pulse increment and duration must be positive finite values")

    def to_dict(self) -> dict[str, float]:
        return dict(increment_mbar=self.increment_mbar, duration_sec=self.duration_sec)


def binding_identity(adapter: str, device: str, component_path: str,
                     mapping: Mapping[str, int]) -> dict[str, Any]:
    if not adapter or not device or not mapping:
        raise ValueError("A discovered pump identity and confirmed mapping are required")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Duplicate pressure channel mapping")
    return dict(adapter_id=adapter, device_id=device, component_path=component_path,
                mapping={k: int(v) for k, v in sorted(mapping.items())})


class PulseSettingsStore:
    """Store only explicit operator settings; a changed binding has no defaults."""
    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "pumps": []}
        value = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if value.get("version") != 1 or not isinstance(value.get("pumps"), list):
            raise ValueError("Unsupported manual pressure settings")
        return value

    def load(self, identity: Mapping[str, Any]) -> dict[str, PulseSetting]:
        for item in self._read()["pumps"]:
            if item["identity"] == dict(identity):
                return {name: PulseSetting(**value) for name, value in item["channels"].items()
                        if name in identity["mapping"]}
        from config import Config
        registration = Config.PRESSURE_MANUAL_CONFIGS.get(str(identity['adapter_id']), {})
        explicit = registration.get('devices', {}).get(str(identity['device_id']), {})
        if explicit.get('identity') == dict(identity):
            return {name:PulseSetting(**value) for name,value in explicit.get('channels',{}).items()
                    if name in identity['mapping']}
        return {}

    def save(self, identity: Mapping[str, Any], settings: Mapping[str, PulseSetting]) -> None:
        if not set(settings).issubset(identity["mapping"]):
            raise ValueError("Pulse settings contain unmapped channels")
        value = self._read()
        value["pumps"] = [p for p in value["pumps"] if p["identity"] != dict(identity)]
        value["pumps"].append(dict(identity=dict(identity), channels={k: v.to_dict() for k, v in settings.items()}))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)


@dataclass(frozen=True)
class ActivePulse:
    before_mbar: float
    target_mbar: float
    deadline: float
    setting: PulseSetting


class PressurePulses:
    """One bounded pulse per channel; optional session protection remains caller-owned."""
    def __init__(self, *, apply: Callable[[str, float], None],
                 validate: Callable[[str, float], None],
                 event: Callable[..., None], clock: Callable[[], float] = time.monotonic):
        self.apply = apply
        self.validate = validate
        self.event = event
        self.clock = clock
        self.active: dict[str, ActivePulse] = {}

    def start(self, channel: str, before: float, setting: PulseSetting,
              protection_deadline: float | None) -> None:
        if channel in self.active:
            raise RuntimeError("Pulse already active; repeated keys do not extend it")
        now = self.clock()
        if not math.isfinite(before) or (protection_deadline is not None and not math.isfinite(protection_deadline)):
            raise ValueError("Invalid pressure target or protection deadline")
        if protection_deadline is not None and now + setting.duration_sec >= protection_deadline:
            raise ValueError("Pulse must end before the existing pressure protection expires")
        target = before + setting.increment_mbar
        self.validate(channel, target)
        self.validate(channel, before)
        pulse = ActivePulse(before, target, now + setting.duration_sec, setting)
        self.active[channel] = pulse
        try:
            self.apply(channel, target)
            self.event("pulse_started", channel=channel, before_mbar=before,
                       target_mbar=target, deadline=pulse.deadline, **setting.to_dict())
        except Exception:
            # The owner must stop pressure on any command or evidence failure.
            # Never leave a future restoration armed after that stop.
            self.cancel()
            raise

    def tick(self) -> None:
        now = self.clock()
        for channel, pulse in tuple(self.active.items()):
            if now >= pulse.deadline:
                del self.active[channel]
                try:
                    self.apply(channel, pulse.before_mbar)
                    self.event("pulse_restored", channel=channel, target_mbar=pulse.before_mbar)
                except Exception:
                    self.cancel()
                    raise

    def cancel(self) -> None:
        """Discard restoration BEFORE issuing stop/zero, even if stop fails."""
        self.active.clear()
