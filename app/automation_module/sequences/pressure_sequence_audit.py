# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class PressureSequenceAuditLogger:
    """
    Line-oriented JSONL audit log.

    The first version leaves the dataset_index.csv schema unchanged, persisting NOTE entries, queue
    events, and operator decisions in sidecars until the fields stabilize for integration into the
    production writer.
    """

    def __init__(self, path: str | Path, *, plan_id: str):
        self.path = Path(path)
        self.plan_id = str(plan_id)
        self.event_observer: Any = None
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(
        self,
        event: str,
        *,
        step_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        record = {
            "timestamp": _now_iso(),
            "timestamp_utc_ns": time.time_ns(),
            "timestamp_monotonic_ns": time.monotonic_ns(),
            "clock_domain": "monotonic",
            "event": str(event),
            "plan_id": self.plan_id,
            "step_id": step_id,
            "payload": dict(payload or {}),
        }
        from runtime_module.run_traceability import notify
        notify(self.event_observer, event, record)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record
