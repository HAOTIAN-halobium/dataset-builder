"""Provider-independent draft API. Pure authoring; never grants run admission."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from .pressure_template_input import TemplateInputError, object_value, number, parse_json
from .pressure_channel_configuration import PressureChannelConfiguration, normalized_pressure_map
from .pressure_plan_document import PressurePlanDocument
from .pressure_workflow_editor_service import PressureWorkflowEditorService
from .pressure_plan_validator import validate_pressure_plan_document
from .pressure_plan_compiler import build_plain_language_preview
from .pressure_workflow_authoring import validate_pressure_workflow_studio_state
from .pressure_review import REVIEW_KEY, review_pressures, review_text
from .pressure_sequence import COMPLETION_POLICIES, STEP_PURPOSES


def _keys(value, required, optional, path):
    value = object_value(value, path)
    missing = set(required) - set(value)
    unknown = set(value) - set(required) - set(optional)
    if missing:
        key = sorted(missing)[0]
        raise TemplateInputError(path + "." + key, "Required field is missing", "missing_field")
    if unknown:
        raise TemplateInputError(path + "." + sorted(unknown)[0], "Unknown or forbidden field", "unknown_field")
    return value


def _pressure_map(value, configuration, path):
    value = object_value(value, path)
    for key, raw in value.items():
        number(raw, path + "." + key, strict=True)
    try:
        return normalized_pressure_map(value, configuration, label=path)
    except (TypeError, ValueError) as exc:
        raise TemplateInputError(path, str(exc)) from exc


def _video(raw, path):
    _keys(raw, ("raw", "ui"), (), path)
    if any(type(v) is not bool for v in raw.values()):
        raise TemplateInputError(path, "RAW and UI choices must be JSON booleans")
    from contracts_module.recording_selection import RecordingSelection
    return RecordingSelection(**raw)


def build_draft(payload: dict) -> PressurePlanDocument:
    """Validate a v1 draft and return a detached, pending authoring document."""
    data = deepcopy(_keys(payload, ("draft_version", "title", "unit", "channel_configuration", "basis_pressures_mbar"),
                          ("phases", "generator", "expected_bounds_mbar"), "$"))
    if type(data["draft_version"]) is not int or data["draft_version"] != 1:
        raise TemplateInputError("$.draft_version", "Expected draft version 1")
    if data["unit"] != "mbar":
        raise TemplateInputError("$.unit", "Pressure unit must be mbar")
    if not isinstance(data["title"], str) or not data["title"].strip():
        raise TemplateInputError("$.title", "A title is required")
    if ("phases" in data) == ("generator" in data):
        raise TemplateInputError("$", "Supply exactly one of phases or generator")
    config = _keys(data["channel_configuration"], ("channels",), ("version", "profile_name"), "$.channel_configuration")
    if "version" in config and (type(config["version"]) is not int or config["version"] != 1):
        raise TemplateInputError("$.channel_configuration.version", "Expected version 1")
    if not isinstance(config["channels"], list):
        raise TemplateInputError("$.channel_configuration.channels", "Expected a channel array")
    for i, c in enumerate(config["channels"]):
        path = f"$.channel_configuration.channels[{i}]"
        _keys(c, ("channel_id", "display_name", "color", "runtime_role"), (), path)
        if any(not isinstance(v, str) for v in c.values()):
            raise TemplateInputError(path, "Channel fields must be strings")
    try:
        configuration = PressureChannelConfiguration.from_dict(config)
    except (TypeError, ValueError) as exc:
        raise TemplateInputError("$.channel_configuration", str(exc)) from exc
    basis = _pressure_map(data["basis_pressures_mbar"], configuration, "$.basis_pressures_mbar")
    doc = PressurePlanDocument(title=data["title"].strip())
    doc.configure_channels(configuration, basis_pressures=basis)
    doc.metadata[REVIEW_KEY] = dict(version=1, expected_bounds_mbar=data.get("expected_bounds_mbar", {}))
    # Validate the review configuration even before the first phase exists.
    review_pressures(doc)
    editor = PressureWorkflowEditorService(doc)
    from contracts_module.recording_selection import with_recording_selection
    if "phases" in data:
        phases = data["phases"]
        if not isinstance(phases, list) or not 1 <= len(phases) <= 200:
            raise TemplateInputError("$.phases", "Supply 1–200 phases")
        for i, phase in enumerate(phases):
            path = f"$.phases[{i}]"
            _keys(phase, ("name", "targets_mbar", "completion_policy", "purpose", "video", "requires_operator_confirmation"),
                  ("duration_sec", "note"), path)
            if not isinstance(phase["name"], str) or not phase["name"].strip():
                raise TemplateInputError(path + ".name", "A phase name is required")
            if type(phase["requires_operator_confirmation"]) is not bool:
                raise TemplateInputError(path + ".requires_operator_confirmation", "Expected true or false")
            for key, allowed in (("completion_policy", COMPLETION_POLICIES), ("purpose", STEP_PURPOSES)):
                if not isinstance(phase[key], str) or phase[key] not in allowed:
                    raise TemplateInputError(path + "." + key, "Unsupported value")
            duration = phase.get("duration_sec")
            if phase["completion_policy"] == "fixed_duration":
                if number(duration, path + ".duration_sec", strict=True) <= 0:
                    raise TemplateInputError(path + ".duration_sec", "Duration must be positive")
            elif duration is not None:
                raise TemplateInputError(path + ".duration_sec", "Duration applies only to fixed_duration")
            if not isinstance(phase.get("note", ""), str):
                raise TemplateInputError(path + ".note", "Expected text")
            targets = _pressure_map(phase["targets_mbar"], configuration, path + ".targets_mbar")
            node = editor.add_phase(f"phase_{i+1:03d}", title=phase["name"])
            node.completion_policy, node.condition_duration_sec = phase["completion_policy"], duration
            node.step_purpose = phase["purpose"]
            node.acquisition_policy = "dataset_point" if node.step_purpose == "measurement" else "evidence_only"
            node.requires_operator_confirmation = phase["requires_operator_confirmation"]
            node.note = phase.get("note", "")
            node.advanced_metadata = with_recording_selection(node.advanced_metadata, _video(phase["video"], path + ".video"))
            try:
                editor.apply_node_patch(node.node_id, {"pressure_targets_mbar": targets})
                node_errors = [e for e in validate_pressure_plan_document(doc).errors if e.node_id == node.node_id]
                if node_errors:
                    raise ValueError("; ".join(e.message for e in node_errors))
            except (TypeError, ValueError) as exc:
                raise TemplateInputError(path, str(exc), "invalid_phase_semantics") from exc
    else:
        from .pressure_workflow_generator import generate_workflow_draft
        params = deepcopy(data["generator"])
        _keys(params, ("kind", "scan_channel_id", "fixed_pressures_mbar", "start_mbar", "end_mbar", "step_mbar", "completion_policy", "video"),
              ("duration_sec", "safe_min_mbar"), "$.generator")
        video = _video(params.pop("video"), "$.generator.video")
        if params['completion_policy'] != 'fixed_duration' and 'duration_sec' in params:
            raise TemplateInputError('$.generator.duration_sec', 'Duration applies only to fixed_duration')
        if params['kind'] != 'hysteresis' and 'safe_min_mbar' in params:
            raise TemplateInputError('$.generator.safe_min_mbar', 'Descent lower bound applies only to hysteresis')
        for key in ("start_mbar", "end_mbar", "step_mbar", "duration_sec", "safe_min_mbar"):
            if key in params:
                number(params[key], "$.generator." + key, strict=True)
        for key, value in object_value(params["fixed_pressures_mbar"], "$.generator.fixed_pressures_mbar").items():
            number(value, "$.generator.fixed_pressures_mbar." + key, strict=True)
        params["basis_pressures_mbar"] = basis
        try:
            doc = generate_workflow_draft(doc, params).document
        except (TypeError, ValueError, KeyError) as exc:
            raise TemplateInputError("$.generator", str(exc), "invalid_generator") from exc
        for node in doc.nodes:
            node.advanced_metadata = with_recording_selection(node.advanced_metadata, video)
    validate_pressure_workflow_studio_state(doc)
    PressureWorkflowEditorService(deepcopy(doc)).compile()
    return doc


def inspect_draft(payload: dict | str) -> tuple[PressurePlanDocument | None, dict]:
    try:
        doc = build_draft(parse_json(payload) if isinstance(payload, str) else payload)
        validation = validate_pressure_plan_document(doc)
        review = review_pressures(doc)
        warnings = [dict(i.to_dict(), path="$.phases", channel_id="") for i in validation.warnings
                    if i.code not in ("runtime_pressure_limits_not_evaluated", "pressure_outside_expected_range")]
        warnings += review["warnings"]
        return doc, dict(valid=True, issues=warnings, pressure_review={k:v for k,v in review.items() if k != "review_token"},
                         preview=build_plain_language_preview(doc), summary=review_text(review), run_admission="required")
    except TemplateInputError as exc:
        return None, dict(valid=False, issues=[exc.to_dict()])
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        return None, dict(valid=False, issues=[TemplateInputError("$", str(exc), "invalid_workflow").to_dict()])


def write_template(document, destination: str | Path) -> Path:
    """Exclusive new file; compilation happens before creating any output."""
    plan = PressureWorkflowEditorService(deepcopy(document)).compile()
    text = json.dumps(plan.to_dict(), ensure_ascii=False, indent=2, allow_nan=False)
    path = Path(destination)
    created = False
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            created = True
            handle.write(text)
            handle.flush()
            import os
            os.fsync(handle.fileno())
    except (OSError, UnicodeError):
        if created:
            path.unlink(missing_ok=True)
        raise
    return path


def draft_specification(document=None) -> dict:
    """Machine-readable example plus field rules; no model or network access."""
    from .pressure_channel_configuration import default_channel_configuration
    config = document.channel_configuration() if document else default_channel_configuration()
    from .pressure_review import expected_bounds
    basis = document.basis_pressures() if document else {c.channel_id: None for c in config.channels}
    example = dict(draft_version=1, title="REPLACE_WITH_USER_TITLE", unit="mbar",
        channel_configuration=config.to_dict(), basis_pressures_mbar=basis,
        expected_bounds_mbar=expected_bounds(document) if document else {},
        phases=[dict(name="REPLACE_WITH_PHASE_NAME", targets_mbar={c.channel_id:None for c in config.channels},
                     completion_policy="REPLACE_WITH_COMPLETION_POLICY", duration_sec=None,
                     purpose="REPLACE_WITH_PURPOSE", video=dict(raw=False, ui=False), requires_operator_confirmation=True)])
    return dict(draft_version=1, instructions=[
        "Return only the draft JSON object. Use explicit user-approved scientific values; ask about missing values.",
        "Null pressure placeholders must be replaced. Video choices and confirmation policy require user review.",
        "Allowed keys are shown below; unknown fields and runtime/confirmation states are rejected.",
        "Use phases OR generator. Values are setpoints, not measured pressures. Check and review in Studio before use."],
        example=example, completion_policies=sorted(COMPLETION_POLICIES), purposes=sorted(STEP_PURPOSES),
        field_rules=dict(pressure="finite JSON number in mbar, at most one decimal", duration_sec="positive; only for fixed_duration",
                         video="explicit raw/ui booleans", requires_operator_confirmation="boolean; never a claim of completed confirmation",
                         expected_bounds_mbar="optional channel ID -> {min: number, max: number}; operation warnings only"),
        generator_fields=dict(required=["kind", "scan_channel_id", "fixed_pressures_mbar", "start_mbar", "end_mbar", "step_mbar", "completion_policy", "video"],
                              optional=["duration_sec", "safe_min_mbar"], kinds=["startup", "staircase", "hysteresis", "planned_return"],
                              constraints="Existing generator rules apply; hysteresis needs steady_state and safe_min_mbar; planned_return needs fixed_duration and duration_sec; fixed targets cover all other channels"))
