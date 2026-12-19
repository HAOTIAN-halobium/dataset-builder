"""Versioned manual droplet-state vocabularies for label-A."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LABEL_PROFILE_SCHEMA_VERSION = 1
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAPPING_KINDS = {"recipe", "no_applicable", "unselected"}


@dataclass(frozen=True)
class DropletStateLabelDefinition:
    state_id: str
    display_name: str
    short_alias: str = ""
    description: str = ""
    display_order: int = 0
    enabled: bool = True
    analysis_mapping: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        state_id = str(self.state_id or "").strip()
        if not _ID_PATTERN.fullmatch(state_id):
            raise ValueError(f"invalid droplet-state label ID: {state_id!r}")
        display_name = str(self.display_name or "").strip()
        if not display_name:
            raise ValueError(f"display name is required for {state_id}")
        alias = str(self.short_alias or state_id).strip()
        if not alias:
            raise ValueError(f"short alias is required for {state_id}")
        mapping = None
        if self.analysis_mapping is not None:
            mapping = dict(self.analysis_mapping)
            kind = str(mapping.get("kind") or "").strip()
            if kind not in _MAPPING_KINDS:
                raise ValueError(f"unsupported mapping kind for {state_id}: {kind!r}")
            recipe_id = str(mapping.get("recipe_id") or "").strip()
            if kind == "recipe" and not recipe_id:
                raise ValueError(f"recipe mapping requires recipe_id for {state_id}")
            if kind != "recipe" and recipe_id:
                raise ValueError(f"{kind} mapping cannot carry recipe_id for {state_id}")
        object.__setattr__(self, "state_id", state_id)
        object.__setattr__(self, "display_name", display_name)
        object.__setattr__(self, "short_alias", alias)
        object.__setattr__(self, "description", str(self.description or "").strip())
        object.__setattr__(self, "display_order", int(self.display_order))
        object.__setattr__(self, "analysis_mapping", mapping)

    @property
    def annotation_only(self) -> bool:
        return self.analysis_mapping is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_id": self.state_id,
            "display_name": self.display_name,
            "short_alias": self.short_alias,
            "description": self.description,
            "display_order": self.display_order,
            "enabled": self.enabled,
            "analysis_mapping": (
                None if self.analysis_mapping is None else dict(self.analysis_mapping)
            ),
        }

    @classmethod
    def from_dict(cls, source: Mapping[str, Any]) -> DropletStateLabelDefinition:
        return cls(
            state_id=str(source.get("state_id") or ""),
            display_name=str(source.get("display_name") or ""),
            short_alias=str(source.get("short_alias") or ""),
            description=str(source.get("description") or ""),
            display_order=int(source.get("display_order") or 0),
            enabled=bool(source.get("enabled", True)),
            analysis_mapping=(
                None
                if source.get("analysis_mapping") is None
                else dict(source.get("analysis_mapping") or {})
            ),
        )


@dataclass(frozen=True)
class DropletStateLabelProfile:
    profile_id: str
    profile_version: int
    display_name: str
    labels: tuple[DropletStateLabelDefinition, ...]
    built_in: bool = False
    schema_version: int = LABEL_PROFILE_SCHEMA_VERSION
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        profile_id = str(self.profile_id or "").strip()
        if not _ID_PATTERN.fullmatch(profile_id):
            raise ValueError(f"invalid label-profile ID: {profile_id!r}")
        if int(self.profile_version) < 1:
            raise ValueError("profile_version must be positive")
        if int(self.schema_version) != LABEL_PROFILE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported label-profile schema: {self.schema_version}"
            )
        if not self.labels:
            raise ValueError("a label profile requires at least one label")
        ids = [item.state_id for item in self.labels]
        aliases = [item.short_alias.casefold() for item in self.labels]
        orders = [item.display_order for item in self.labels if item.enabled]
        if len(ids) != len(set(ids)):
            raise ValueError("label state IDs must be unique")
        if len(aliases) != len(set(aliases)):
            raise ValueError("label short aliases must be unique")
        if len(orders) != len(set(orders)):
            raise ValueError("enabled label display_order values must be unique")
        if not any(item.enabled for item in self.labels):
            raise ValueError("a label profile requires at least one enabled label")
        object.__setattr__(self, "profile_id", profile_id)
        object.__setattr__(self, "profile_version", int(self.profile_version))
        object.__setattr__(self, "display_name", str(self.display_name or profile_id))
        object.__setattr__(self, "metadata", dict(self.metadata or {}))

    def ordered_labels(self) -> tuple[DropletStateLabelDefinition, ...]:
        return tuple(sorted(self.labels, key=lambda item: item.display_order))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "display_name": self.display_name,
            "built_in": self.built_in,
            "labels": [item.to_dict() for item in self.ordered_labels()],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, source: Mapping[str, Any]) -> DropletStateLabelProfile:
        raw_labels = source.get("labels") or []
        if not isinstance(raw_labels, list):
            raise TypeError("label-profile labels must be a list")
        return cls(
            profile_id=str(source.get("profile_id") or ""),
            profile_version=int(source.get("profile_version") or 0),
            display_name=str(source.get("display_name") or ""),
            built_in=bool(source.get("built_in", False)),
            labels=tuple(
                DropletStateLabelDefinition.from_dict(item)
                for item in raw_labels
                if isinstance(item, Mapping)
            ),
            schema_version=int(source.get("schema_version") or 0),
            metadata=dict(source.get("metadata") or {}),
        )

    @classmethod
    def load_json(cls, path: str | Path) -> DropletStateLabelProfile:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("label-profile JSON must contain an object")
        return cls.from_dict(payload)

    def normalized_sha256(self) -> str:
        payload = json.dumps(
            self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    def run_snapshot(self) -> dict[str, Any]:
        return {
            "label_profile_id": self.profile_id,
            "label_profile_version": self.profile_version,
            "label_profile_schema_version": self.schema_version,
            "label_profile_sha256": self.normalized_sha256(),
            "enabled_state_ids": [
                item.state_id for item in self.ordered_labels() if item.enabled
            ],
        }

    def to_selector_config(self, *, timed_observation_sec: float = 360.0) -> dict[str, Any]:
        states = []
        for item in self.ordered_labels():
            mapping = (
                {"kind": "unselected"}
                if item.analysis_mapping is None
                else dict(item.analysis_mapping)
            )
            states.append(
                {
                    "state_id": item.state_id,
                    "display_name_zh": item.display_name,
                    "short_alias": item.short_alias,
                    "display_order": item.display_order,
                    "enabled": item.enabled,
                    "mapping": mapping,
                }
            )
        return {
            "schema_version": "1.0.0",
            "timed_observation_sec": float(timed_observation_sec),
            "states": states,
            "label_profile_snapshot": self.run_snapshot(),
        }


def profile_from_selector_config(
    config: Mapping[str, Any],
    *,
    profile_id: str = "dataset_builder_builtin",
    display_name: str = "Dataset Builder built-in labels",
) -> DropletStateLabelProfile:
    labels = []
    for source in list(config.get("states") or []):
        if not isinstance(source, Mapping):
            continue
        labels.append(
            DropletStateLabelDefinition(
                state_id=str(source.get("state_id") or ""),
                display_name=str(
                    source.get("display_name_zh") or source.get("state_id") or ""
                ),
                short_alias=str(source.get("short_alias") or ""),
                display_order=int(source.get("display_order") or 0),
                enabled=bool(source.get("enabled", True)),
                analysis_mapping=dict(source.get("mapping") or {}),
            )
        )
    return DropletStateLabelProfile(
        profile_id=profile_id,
        profile_version=1,
        display_name=display_name,
        labels=tuple(labels),
        built_in=True,
        metadata={"source_selector_schema_version": config.get("schema_version")},
    )


def validate_profile_revision(
    previous: DropletStateLabelProfile,
    candidate: DropletStateLabelProfile,
) -> None:
    if previous.profile_id != candidate.profile_id:
        raise ValueError("a profile revision cannot change profile_id")
    if candidate.profile_version <= previous.profile_version:
        raise ValueError("a profile revision must increment profile_version")
    previous_by_id = {item.state_id: item for item in previous.labels}
    candidate_by_id = {item.state_id: item for item in candidate.labels}
    if previous.built_in:
        for state_id, old in previous_by_id.items():
            new = candidate_by_id.get(state_id)
            if new is None:
                raise ValueError(f"built-in label cannot be removed: {state_id}")
            if new.display_name != old.display_name:
                raise ValueError(f"built-in label meaning cannot be renamed: {state_id}")


__all__ = [
    "LABEL_PROFILE_SCHEMA_VERSION",
    "DropletStateLabelDefinition",
    "DropletStateLabelProfile",
    "profile_from_selector_config",
    "validate_profile_revision",
]
