"""Immutable calibration state transferred across runtime and persistence layers."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from vision_module.geometry.generation_direction import (
    derive_flow_direction,
    is_horizontal_generation,
    normalize_generation_direction,
)


CALIBRATION_SNAPSHOT_SCHEMA = "calibration_snapshot_v2"
PIXEL_CALIBRATION_SNAPSHOT_SCHEMA = "calibration_snapshot_v3"


@dataclass(frozen=True)
class CalibrationSnapshot:
    calibration_id: str
    created_at_utc: str
    state: dict[str, Any]
    evidence: dict[str, Any]
    schema_version: str = CALIBRATION_SNAPSHOT_SCHEMA

    @classmethod
    def from_state(
        cls,
        state: Mapping[str, Any],
        *,
        evidence: Mapping[str, Any] | None = None,
        created_at_utc: str | None = None,
    ) -> "CalibrationSnapshot":
        normalized = _normalized_state(state)
        normalized_evidence = dict(evidence or {})
        identity_payload = {
            "state": normalized,
            "evidence": normalized_evidence,
        }
        digest = hashlib.sha256(_canonical_bytes(identity_payload)).hexdigest()
        return cls(
            calibration_id=f"CAL_{digest[:16]}",
            created_at_utc=(
                created_at_utc
                or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            ),
            state=normalized,
            evidence=normalized_evidence,
            schema_version=(PIXEL_CALIBRATION_SNAPSHOT_SCHEMA
                            if normalized.get("measurement_mode") == "pixel" else CALIBRATION_SNAPSHOT_SCHEMA),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "calibration_id": self.calibration_id,
            "created_at_utc": self.created_at_utc,
            "state": dict(self.state),
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CalibrationSnapshot":
        """Validate persisted state and its content-derived identity."""

        if str(payload.get("schema_version") or "") not in {CALIBRATION_SNAPSHOT_SCHEMA, PIXEL_CALIBRATION_SNAPSHOT_SCHEMA}:
            raise ValueError("Unsupported calibration snapshot schema")
        raw_state = payload.get("state")
        if not isinstance(raw_state, Mapping):
            raise ValueError("Calibration snapshot state is not an object")
        raw_evidence = payload.get("evidence")
        snapshot = cls.from_state(
            raw_state,
            evidence=(
                raw_evidence if isinstance(raw_evidence, Mapping) else {}
            ),
            created_at_utc=str(payload.get("created_at_utc") or ""),
        )
        if snapshot.schema_version != payload.get("schema_version"):
            raise ValueError("Calibration mode conflicts with snapshot schema")
        if snapshot.calibration_id != str(payload.get("calibration_id") or ""):
            raise ValueError(
                "Calibration snapshot identity does not match its state and evidence"
            )
        return snapshot


def _normalized_state(state: Mapping[str, Any]) -> dict[str, Any]:
    required = {
        "real_width_um",
        "junction_pos",
        "is_horizontal",
        "flow_direction",
        "is_calibrated",
        "um_per_pixel",
        "final_px_dist",
        "calib_slope",
        "calib_wall_center",
        "calib_slice_pos",
        "calib_theta",
    }
    missing = sorted(required.difference(state))
    if missing:
        raise ValueError(f"Calibration state missing fields: {', '.join(missing)}")
    normalized = {key: state[key] for key in sorted(required)}
    pixel = state.get("measurement_mode") == "pixel"
    if pixel:
        if normalized["is_calibrated"] or not state.get("geometry_ready"):
            raise ValueError("Pixel calibration requires confirmed geometry without physical calibration")
        if normalized["um_per_pixel"] is not None or normalized["real_width_um"] is not None:
            raise ValueError("Pixel calibration cannot expose physical scale or width")
        normalized.update(measurement_mode="pixel", geometry_ready=True)
    elif not bool(normalized["is_calibrated"]):
        raise ValueError("Only confirmed geometry may be persisted as an active snapshot")
    junction = normalize_generation_direction(normalized["junction_pos"])
    if str(normalized["flow_direction"]) != derive_flow_direction(junction):
        raise ValueError("Calibration flow direction conflicts with junction direction")
    if bool(normalized["is_horizontal"]) != is_horizontal_generation(junction):
        raise ValueError("Calibration orientation conflicts with junction direction")
    normalized["junction_pos"] = junction
    for key in (
        "real_width_um",
        "um_per_pixel",
        "final_px_dist",
        "calib_slope",
        "calib_wall_center",
        "calib_slice_pos",
        "calib_theta",
    ):
        if pixel and key in {"real_width_um", "um_per_pixel"}:
            continue
        value = float(normalized[key])
        if not math.isfinite(value):
            raise ValueError(f"Calibration field must be finite: {key}")
        normalized[key] = value
    if not pixel and (normalized["real_width_um"] <= 0 or normalized["um_per_pixel"] <= 0):
        raise ValueError("Calibration physical scale must be positive")
    if normalized["final_px_dist"] <= 0:
        raise ValueError("Calibration pixel width must be positive")
    return normalized


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        dict(value),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
