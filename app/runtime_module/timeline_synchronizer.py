from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Optional

from data_module.timeline_sidecar import append_timeline_record, read_timeline_records
from data_module.video_frame_timeline_sidecar import read_video_frame_timeline


@dataclass(frozen=True)
class VideoMonotonicClockAnchor:
    video_time_sec: float
    timestamp_monotonic_ns: int

    def video_to_monotonic_ns(self, video_time_sec: float) -> int:
        delta_sec = float(video_time_sec) - float(self.video_time_sec)
        return int(self.timestamp_monotonic_ns + round(delta_sec * 1_000_000_000.0))


@dataclass(frozen=True)
class DropletPressureAlignment:
    valid: bool
    reason: str
    point_id: str
    droplet_id: str
    frame_id: Optional[int]
    timestamp_monotonic_ns: Optional[int]
    video_time_sec: Optional[float]
    pressure_sample_id: str
    pressure_trace_ref: str
    window_start_monotonic_ns: Optional[int]
    window_end_monotonic_ns: Optional[int]
    window_sample_count: int
    oil_actual_mbar: Optional[float]
    water_actual_mbar: Optional[float]
    oil_window_mean_mbar: Optional[float]
    oil_window_min_mbar: Optional[float]
    oil_window_max_mbar: Optional[float]
    oil_window_std_mbar: Optional[float]
    water_window_mean_mbar: Optional[float]
    water_window_min_mbar: Optional[float]
    water_window_max_mbar: Optional[float]
    water_window_std_mbar: Optional[float]
    timeline_path: str
    timeline_ref: str
    channel_alignment: dict = field(default_factory=dict)

    def to_legacy_writer_context(self) -> dict:
        return {
            **({'channel_alignment': self.channel_alignment, 'pressure_data_profile':'channels-v1',
                'channel_event_monotonic_ns': self.timestamp_monotonic_ns} if self.channel_alignment else {}),
            "oil_real_mbar": _blank_if_none(self.oil_actual_mbar),
            "water_real_mbar": _blank_if_none(self.water_actual_mbar),
            "timeline_alignment": {
                "valid": bool(self.valid),
                "reason": self.reason,
                "pressure_sample_id": self.pressure_sample_id,
                "pressure_trace_file": self.pressure_trace_ref,
                "window_start_monotonic_ns": self.window_start_monotonic_ns,
                "window_end_monotonic_ns": self.window_end_monotonic_ns,
                "window_sec": _window_duration_sec(
                    self.window_start_monotonic_ns,
                    self.window_end_monotonic_ns,
                ),
                "sample_count": self.window_sample_count,
                "oil_mean": _blank_if_none(self.oil_window_mean_mbar),
                "oil_min": _blank_if_none(self.oil_window_min_mbar),
                "oil_max": _blank_if_none(self.oil_window_max_mbar),
                "oil_std": _blank_if_none(self.oil_window_std_mbar),
                "water_mean": _blank_if_none(self.water_window_mean_mbar),
                "water_min": _blank_if_none(self.water_window_min_mbar),
                "water_max": _blank_if_none(self.water_window_max_mbar),
                "water_std": _blank_if_none(self.water_window_std_mbar),
                "timeline_ref": self.timeline_ref,
            },
        }


class TimelineSynchronizer:
    """Join evidence only inside an explicit compatible clock domain."""

    def __init__(
        self,
        output_dir,
        *,
        run_id,
        pressure_samples_provider: Callable[[], Iterable[dict]],
        pressure_window_provider: Callable[[int, int], Iterable[dict]] | None = None,
        pressure_trace_ref="pressure_trace_v2.csv",
        causal_window_sec=2.0,
        minimum_window_samples=2,
        video_clock_anchor: VideoMonotonicClockAnchor | None = None,
    ):
        self.output_dir = Path(output_dir)
        self.run_id = str(run_id)
        self.pressure_samples_provider = pressure_samples_provider
        self.pressure_window_provider = pressure_window_provider
        self.pressure_trace_ref = str(pressure_trace_ref)
        self.causal_window_ns = int(round(float(causal_window_sec) * 1_000_000_000.0))
        self.minimum_window_samples = int(minimum_window_samples)
        self.video_clock_anchor = video_clock_anchor

    def align_droplet(
        self,
        *,
        point_id,
        droplet_id,
        frame_id=None,
        timestamp_monotonic_ns=None,
        video_time_sec=None,
    ) -> DropletPressureAlignment:
        event_ns = self._resolve_monotonic_ns(
            timestamp_monotonic_ns=timestamp_monotonic_ns,
            video_time_sec=video_time_sec,
        )
        point_id = str(point_id)
        droplet_id = str(droplet_id)
        if event_ns is None:
            result = self._empty_alignment(
                point_id,
                droplet_id,
                frame_id,
                video_time_sec,
                "clock_domain_unaligned",
                "",
            )
            names = {name for sample in self.pressure_samples_provider() or [] for name in sample.get('channels', {})}
            if names:
                result = replace(result, channel_alignment={name: dict(valid=False,
                    invalid_reason='clock_domain_unaligned', actual_mbar=None, timestamp_monotonic_ns=None)
                    for name in sorted(names)})
            return result

        raw_samples = list((self.pressure_window_provider(event_ns, self.causal_window_ns)
                            if self.pressure_window_provider is not None
                            else self.pressure_samples_provider()) or [])
        if any('channels' in sample for sample in raw_samples):
            return self._align_channels(raw_samples, point_id, droplet_id, frame_id, event_ns, video_time_sec)
        samples = self._valid_pressure_samples_at_or_before(event_ns, raw_samples)
        latest = samples[-1] if samples else None
        window_start = event_ns - self.causal_window_ns
        window = [
            sample for sample in samples
            if window_start <= sample["timestamp_monotonic_ns"] <= event_ns
        ]
        oil_values = [sample["oil_actual_mbar"] for sample in window]
        water_values = [sample["water_actual_mbar"] for sample in window]
        valid = (
            latest is not None
            and len(window) >= self.minimum_window_samples
            and len(oil_values) == len(window)
            and len(water_values) == len(window)
        )
        reason = "" if valid else "insufficient_causal_pressure_samples"
        pressure_sample_id = str(latest.get("pressure_sample_id") or "") if latest else ""
        return DropletPressureAlignment(
            valid=valid,
            reason=reason,
            point_id=point_id,
            droplet_id=droplet_id,
            frame_id=_optional_int(frame_id),
            timestamp_monotonic_ns=event_ns,
            video_time_sec=_optional_float(video_time_sec),
            pressure_sample_id=pressure_sample_id,
            pressure_trace_ref=self.pressure_trace_ref,
            window_start_monotonic_ns=window_start,
            window_end_monotonic_ns=event_ns,
            window_sample_count=len(window),
            oil_actual_mbar=latest.get("oil_actual_mbar") if latest else None,
            water_actual_mbar=latest.get("water_actual_mbar") if latest else None,
            oil_window_mean_mbar=_mean(oil_values) if valid else None,
            oil_window_min_mbar=min(oil_values) if valid else None,
            oil_window_max_mbar=max(oil_values) if valid else None,
            oil_window_std_mbar=_std(oil_values) if valid else None,
            water_window_mean_mbar=_mean(water_values) if valid else None,
            water_window_min_mbar=min(water_values) if valid else None,
            water_window_max_mbar=max(water_values) if valid else None,
            water_window_std_mbar=_std(water_values) if valid else None,
            timeline_path="",
            timeline_ref="",
        )

    def register_review(
        self,
        *,
        point_id,
        review_id,
        frame_id=None,
        timestamp_monotonic_ns=None,
        video_time_sec=None,
    ) -> str:
        event_ns = self._resolve_monotonic_ns(
            timestamp_monotonic_ns=timestamp_monotonic_ns,
            video_time_sec=video_time_sec,
        )
        path = self._append_link(
            point_id=str(point_id),
            frame_id=frame_id,
            droplet_id="",
            pressure_sample_id="",
            review_id=str(review_id),
            video_time_sec=video_time_sec,
            timestamp_monotonic_ns=event_ns,
            clock_domain="monotonic" if event_ns is not None else "video",
        )
        return str(path)

    def query_review_evidence(self, timeline_path, review_id):
        return [
            row for row in read_timeline_records(timeline_path)
            if str(row.get("review_id") or "") == str(review_id)
        ]

    @staticmethod
    def query_video_frames_for_monotonic_interval(
        frame_timeline_path,
        start_monotonic_ns,
        end_monotonic_ns,
    ):
        start_ns = int(start_monotonic_ns)
        end_ns = int(end_monotonic_ns)
        matches = []
        for row in read_video_frame_timeline(frame_timeline_path):
            timestamp_ns = _optional_int(row.get("timestamp_monotonic_ns"))
            if timestamp_ns is not None and start_ns <= timestamp_ns <= end_ns:
                matches.append(row)
        return matches

    @classmethod
    def transition_video_interval(cls, frame_timeline_path, start_ns, end_ns):
        frames = cls.query_video_frames_for_monotonic_interval(
            frame_timeline_path,
            start_ns,
            end_ns,
        )
        if not frames:
            return None
        return {
            "video_time_start_sec": float(frames[0]["video_time_sec"]),
            "video_time_end_sec": float(frames[-1]["video_time_sec"]),
            "video_frame_start": int(frames[0]["video_frame_index"]),
            "video_frame_end": int(frames[-1]["video_frame_index"]),
            "source_frame_start": int(frames[0]["source_frame_id"]),
            "source_frame_end": int(frames[-1]["source_frame_id"]),
        }

    def _resolve_monotonic_ns(self, *, timestamp_monotonic_ns, video_time_sec):
        if timestamp_monotonic_ns is not None:
            return int(timestamp_monotonic_ns)
        if video_time_sec is not None and self.video_clock_anchor is not None:
            return self.video_clock_anchor.video_to_monotonic_ns(float(video_time_sec))
        return None

    def _align_channels(self, samples, point_id, droplet_id, frame_id, event_ns, video_time_sec):
        start = event_ns - self.causal_window_ns
        names = {key for sample in samples for key in sample.get('channels', {})}
        aligned = {}
        trace = next((str(s.get('channel_trace_ref')) for s in samples if s.get('channel_trace_ref')), self.pressure_trace_ref)
        for name in sorted(names):
            eligible = []
            for sample in samples:
                value = sample.get('channels', {}).get(name)
                if not value:
                    continue
                timestamp = _optional_int(value.get('timestamp_monotonic_ns'))
                if timestamp is not None and timestamp <= event_ns:
                    eligible.append((timestamp, sample, value))
            eligible.sort(key=lambda value: value[0])
            latest = eligible[-1] if eligible else None
            window = [(stamp, sample, value) for stamp, sample, value in eligible if stamp >= start]
            good = [v for _, _, v in window if v.get('valid') and _optional_float(v.get('actual_mbar')) is not None]
            valid = bool(latest and latest[0] >= start and latest[2].get('valid') and
                         len(good) >= self.minimum_window_samples and len(good) == len(window))
            values = [float(v['actual_mbar']) for v in good]
            aligned[name] = dict(valid=valid, invalid_reason='' if valid else 'missing_or_invalid_causal_channel_window',
                pressure_sample_id=latest[1]['pressure_sample_id'] if latest else '',
                timestamp_monotonic_ns=latest[0] if latest else None,
                target_mbar=latest[2].get('target_mbar') if latest else None,
                actual_mbar=latest[2].get('actual_mbar') if latest and latest[2].get('valid') else None,
                sample_count=len(good), mean_mbar=_mean(values) if valid else None,
                min_mbar=min(values) if valid else None, max_mbar=max(values) if valid else None,
                std_mbar=_std(values) if valid else None)
        valid = bool(aligned) and all(v['valid'] for v in aligned.values())
        path = self._append_link(point_id=point_id, droplet_id=droplet_id, frame_id=frame_id,
            pressure_sample_id=';'.join(sorted({v['pressure_sample_id'] for v in aligned.values() if v['pressure_sample_id']})),
            video_time_sec=video_time_sec, timestamp_monotonic_ns=event_ns, clock_domain='monotonic')
        base = self._empty_alignment(point_id, droplet_id, frame_id, video_time_sec,
                                     '' if valid else 'incomplete_channel_alignment', path)
        return replace(base, valid=valid, timestamp_monotonic_ns=event_ns,
                       pressure_trace_ref=trace, window_start_monotonic_ns=start,
                       window_end_monotonic_ns=event_ns,
                       window_sample_count=min((v['sample_count'] for v in aligned.values()), default=0),
                       pressure_sample_id=';'.join(sorted({v['pressure_sample_id'] for v in aligned.values() if v['pressure_sample_id']})),
                       channel_alignment=aligned)

    def _valid_pressure_samples_at_or_before(self, event_ns, raw_samples=None):
        parsed = []
        for source in (list(self.pressure_samples_provider() or []) if raw_samples is None else raw_samples):
            sample = _parse_pressure_sample(source)
            if sample is None or sample["timestamp_monotonic_ns"] > event_ns:
                continue
            parsed.append(sample)
        parsed.sort(key=lambda item: item["timestamp_monotonic_ns"])
        return parsed

    def _append_link(
        self,
        *,
        point_id,
        frame_id,
        droplet_id,
        pressure_sample_id,
        video_time_sec,
        timestamp_monotonic_ns,
        clock_domain,
        review_id="",
    ):
        return append_timeline_record(
            self.output_dir,
            point_id,
            {
                "schema_version": "2.0.0",
                "run_id": self.run_id,
                "point_id": point_id,
                "frame_id": "" if frame_id is None else int(frame_id),
                "droplet_id": droplet_id,
                "pressure_sample_id": pressure_sample_id,
                "review_id": review_id,
                "timestamp_utc_ns": "",
                "timestamp_monotonic_ns": (
                    "" if timestamp_monotonic_ns is None else int(timestamp_monotonic_ns)
                ),
                "video_time_sec": "" if video_time_sec is None else float(video_time_sec),
                "clock_domain": clock_domain,
            },
        )

    def _empty_alignment(self, point_id, droplet_id, frame_id, video_time, reason, path):
        return DropletPressureAlignment(
            False,
            reason,
            point_id,
            droplet_id,
            _optional_int(frame_id),
            None,
            _optional_float(video_time),
            "",
            self.pressure_trace_ref,
            None,
            None,
            0,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            str(path),
            self._relative_timeline_ref(path),
        )

    def _relative_timeline_ref(self, path):
        try:
            return Path(path).resolve().relative_to(self.output_dir.resolve()).as_posix()
        except (OSError, ValueError):
            return Path(path).name


def _parse_pressure_sample(source):
    valid = str(source.get("pressure_sample_valid", "")).strip().upper() in {
        "TRUE",
        "1",
        "YES",
    }
    timestamp_ns = _optional_int(source.get("timestamp_monotonic_ns"))
    oil = _optional_float(source.get("oil_actual_mbar"))
    water = _optional_float(source.get("water_actual_mbar"))
    if not valid or timestamp_ns is None or oil is None or water is None:
        return None
    return {
        "pressure_sample_id": str(source.get("pressure_sample_id") or ""),
        "timestamp_monotonic_ns": timestamp_ns,
        "oil_actual_mbar": oil,
        "water_actual_mbar": water,
    }


def _optional_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _mean(values):
    return round(float(statistics.mean(values)), 4)


def _std(values):
    return round(float(statistics.pstdev(values)), 4) if len(values) > 1 else 0.0


def _blank_if_none(value):
    return "" if value is None else value


def _window_duration_sec(start_ns, end_ns):
    if start_ns is None or end_ns is None:
        return 2.0
    return round((int(end_ns) - int(start_ns)) / 1_000_000_000.0, 6)
