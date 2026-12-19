"""Per-channel authoring reminders, independent of device safety limits."""
from __future__ import annotations

import json
import math
from .pressure_template_input import TemplateInputError, number, object_value

REVIEW_KEY = "pressure_review"


def expected_bounds(document) -> dict:
    raw = object_value(document.metadata.get(REVIEW_KEY, {}), "$.metadata.pressure_review")
    if raw.get("version", 1) != 1 or isinstance(raw.get("version"), bool):
        raise TemplateInputError("$.metadata.pressure_review.version", "Expected version 1")
    bounds = object_value(raw.get("expected_bounds_mbar", {}), "$.metadata.pressure_review.expected_bounds_mbar")
    ids = {c.channel_id for c in document.channel_configuration().channels}
    result = {}
    for channel, limits in bounds.items():
        path = f"$.metadata.pressure_review.expected_bounds_mbar.{channel}"
        if channel not in ids:
            raise TemplateInputError(path, "Unknown pressure channel")
        limits = object_value(limits, path)
        if set(limits) != {"min", "max"}:
            raise TemplateInputError(path, "Supply both min and max")
        lo, hi = (number(limits[k], path + "." + k, strict=True) for k in ("min", "max"))
        if lo > hi:
            raise TemplateInputError(path, "Minimum must not exceed maximum")
        result[channel] = {"min": lo, "max": hi}
    return result


def review_pressures(document) -> dict:
    bounds = expected_bounds(document)
    channels = document.channel_configuration().channels
    nodes = {n.node_id: n for n in document.nodes}
    ordered = [nodes[k] for k in document.ordered_node_ids()]
    targets = [(n.node_id, document.node_target_pressures(n)) for n in ordered]
    points = [("Workflow basis", "", document.basis_pressures())]
    points += [(f"Phase {n.title}", n.node_id, t) for n, (_, t) in zip(ordered, targets)]
    for n in ordered:
        # Include stored return targets, even where runtime confirmations may override them.
        if n.mode in ("startup", "step") or "pressure_basis_mbar" in n.advanced_metadata:
            mapped = n.advanced_metadata.get("pressure_basis_mbar", document.basis_pressures())
            points.append((f"Stored return for {n.title}", n.node_id, mapped))
            legacy = {}
            for c in channels:
                if c.runtime_role in ("oil", "water"):
                    value = getattr(n, f"basis_{c.runtime_role}_mbar")
                    legacy[c.channel_id] = getattr(document, f"basis_{c.runtime_role}_mbar") if value is None else value
            if legacy and legacy != mapped:
                points.append((f"Legacy return for {n.title}", n.node_id, legacy))
    groups = object_value(document.metadata.get("closed_hysteresis_groups", {}), "$.metadata.closed_hysteresis_groups")
    if groups:
        from .closed_hysteresis_step import ClosedHysteresisStepSpec
        for gid, raw in groups.items():
            spec = ClosedHysteresisStepSpec.from_mapping(object_value(raw, f"$.metadata.closed_hysteresis_groups.{gid}"))
            node_id = next((n.node_id for n in ordered if n.group_id == gid), "")
            for label, value in (("lower", spec.stepped_safe_min_mbar), ("upper", spec.closure_target_mbar), ("initial", spec.initiation_target_mbar)):
                if value is not None:
                    points.append((f"Dynamic {gid} {label}", node_id, spec.pressure_targets(value)))
    warnings, summaries = [], []
    for c in channels:
        values = [t[c.channel_id] for _, t in targets]
        limits = bounds.get(c.channel_id)
        all_values = []
        for label, node_id, target in points:
            if c.channel_id not in target:
                continue
            value = number(target[c.channel_id], f"{label}.{c.channel_id}")
            all_values.append(value)
            if limits and not limits["min"] <= value <= limits["max"]:
                warnings.append(dict(code="pressure_outside_expected_range", severity="warning",
                    path=f"{label}.{c.channel_id}", node_id=node_id, channel_id=c.channel_id,
                    message=f"{label}: {c.display_name} {value:g} mbar is outside the expected {limits['min']:g}–{limits['max']:g} mbar. Review this target."))
        change = max((abs(b-a) for a,b in zip(values, values[1:])), default=0)
        if not math.isfinite(change):
            raise TemplateInputError(f"$.pressure_review.{c.channel_id}", "Pressure difference exceeds the numeric range")
        summaries.append(dict(channel_id=c.channel_id, name=c.display_name, count=len(values),
            mean_mbar=sum(v / len(values) for v in values) if values else None,
            min_mbar=min(values) if values else None, max_mbar=max(values) if values else None,
            max_adjacent_change_mbar=change,
            declared_min_mbar=min(all_values) if all_values else None,
            declared_max_mbar=max(all_values) if all_values else None, expected=limits))
    return dict(channels=summaries, warnings=warnings, dynamic=bool(groups),
                statistics_scope="Stored phases only; future dynamic steps and total duration are unknown" if groups else "Stored phase setpoints; unweighted by duration",
                review_token=json.dumps(dict(points=points, bounds=bounds), sort_keys=True, allow_nan=False))


def review_text(report: dict) -> str:
    def fmt(value):
        return "—" if value is None else f"{value:g}"
    lines = ["Pressure review (mbar)", report["statistics_scope"]]
    for c in report["channels"]:
        expected = c["expected"]
        limits = f"{fmt(expected['min'])}–{fmt(expected['max'])}" if expected else "Not set"
        lines.append(f"{c['name']}: mean {fmt(c['mean_mbar'])}; min–max {fmt(c['min_mbar'])}–{fmt(c['max_mbar'])}; "
                     f"largest step change {fmt(c['max_adjacent_change_mbar'])}; expected {limits}; "
                     f"including basis/returns/dynamic bounds {fmt(c['declared_min_mbar'])}–{fmt(c['declared_max_mbar'])}")
    return "\n".join(lines)
