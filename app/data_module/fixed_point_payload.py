"""Bounded, in-memory formatting for append-only fixed-duration buffers.

No file, journal, Qt object or hardware is touched here. The caller owns the
point until the original transaction publishes it. Abandoning a partial
payload is safe even when recording shutdown is interrupted.
"""
from __future__ import annotations

import csv
import json
import os
import time
import uuid
from collections.abc import Mapping
from pathlib import Path

from data_module.measurement_units import micro_rows


def representative_records(rows, point_id, category, snapshots):
    for source in rows:
        measurement = source.get("_representative_measurement")
        if not isinstance(measurement, Mapping):
            continue
        row = dict(measurement, point_id=point_id, category=category)
        algorithm = row.pop("algorithm", None)
        if algorithm is not None:
            if algorithm not in snapshots:
                snapshots.append(algorithm)
            row["algorithm_snapshot_id"] = "A" + str(snapshots.index(algorithm) + 1)
        else:
            row["algorithm_snapshot_id"] = None
        yield row


class EncodedRows:
    def __init__(self):
        self.data = bytearray()

    def write(self, text):
        self.data.extend(text.encode("utf-8"))
        return len(text)

    def json_lines(self, rows):
        for row in rows:
            self.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n")

    def publish(self, path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(self.data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


class FixedPointPayload:
    """Cache complete, append-only rows. Never publish before admission closes."""

    def __init__(self, writer, micro_header, v2_header, schema):
        self.identity = self._identity(writer)
        self.offset = 0
        self.legacy = EncodedRows()
        self.droplets = EncodedRows()
        self.transitions = EncodedRows()
        self.representatives = EncodedRows()
        self.snapshots: list = []
        self._legacy = csv.writer(self.legacy)
        self.unit = getattr(writer, "measurement_unit", "um")
        self._legacy.writerow(micro_rows(micro_header, [], self.unit)[0])
        self._v2 = csv.DictWriter(self.droplets, fieldnames=v2_header, extrasaction="ignore")
        self._v2.writeheader()
        self._keys = dict(schema_version=schema, run_id=writer.run_id, point_id=writer.current_point_id)

    @staticmethod
    def _identity(writer):
        return (writer.run_id, writer.current_point_id, writer.current_transaction_id,
                getattr(writer, "measurement_unit", "um"),
                len(writer.current_buffer), len(writer.current_v2_droplets),
                len(writer.current_transition_observations))

    def extend(self, writer):
        current = self._identity(writer)
        if current[:4] != self.identity[:4] or min(current[4:]) < self.offset:
            raise RuntimeError("Point changed during incremental preparation")
        if len(set(current[4:])) != 1:
            raise RuntimeError("Point row buffers are not aligned")
        self.identity = current

    def validate(self, writer):
        if self.identity != self._identity(writer):
            raise RuntimeError("Point changed during fixed-duration preparation")

    def advance(self, writer, budget_sec=0.012):
        self.validate(writer)
        deadline = time.perf_counter() + budget_sec
        size = len(writer.current_buffer)
        while self.offset < size:
            end = min(self.offset + 64, size)
            span = slice(self.offset, end)
            self._legacy.writerows(micro_rows([], writer.current_buffer[span], self.unit)[1])
            rows = writer.current_v2_droplets[span]
            self._v2.writerows(dict(row, **self._keys) for row in rows)
            self.transitions.json_lines(writer.current_transition_observations[span])
            self.representatives.json_lines(representative_records(
                rows, writer.current_point_id, "measurement", self.snapshots))
            self.offset = end
            if time.perf_counter() >= deadline:
                break
        return self.offset == size
