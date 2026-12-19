"""Operator-owned production rules; inferred labels never replace human labels."""
from copy import deepcopy
import json
import math

SETTINGS_KEY = 'production/experience_rules_v1'
PLUG_LABEL = 'plug_unspecified'


def defaults():
    return {'version': 1, 'custom_labels': [
        {'state_id': PLUG_LABEL, 'display_name_zh': 'Plug / slug (unspecified elongation)',
         'short_alias': 'Plug', 'display_order': 90, 'enabled': True,
         'mapping': {'kind': 'no_applicable'}}],
        'rules': [{'id': 'equal_positive_oil_water', 'enabled': True,
                   'match': 'equal_positive', 'label': PLUG_LABEL,
                   'targets': {}, 'observation_duration_sec': None}]}


def selector_config(base, document):
    result = deepcopy(base)
    result['states'] = list(result.get('states', [])) + deepcopy(document['custom_labels'])
    # Use the existing label contract, including custom stable IDs and mappings.
    from data_module.droplet_state_label_profile import profile_from_selector_config
    profile_from_selector_config(result)
    return result


def validate(document, base):
    doc = deepcopy(document)
    if doc.get('version') != 1:
        raise ValueError('Unsupported production rules version')
    config = selector_config(base, doc)
    labels = {x['state_id'] for x in config['states'] if x.get('enabled', True)}
    ids = set()
    for rule in doc['rules']:
        if not rule.get('id') or rule['id'] in ids:
            raise ValueError('Each rule needs a unique ID')
        ids.add(rule['id'])
        if rule['label'] not in labels:
            raise ValueError('Rule label must be enabled in the shared label vocabulary')
        if rule['match'] not in {'equal_positive', 'exact_targets'}:
            raise ValueError('Unknown production point condition')
        targets = rule.get('targets', {})
        if rule['match'] == 'exact_targets':
            if set(targets) != {'oil', 'water'} or any(
                    not math.isfinite(float(v)) or float(v) <= 0 for v in targets.values()):
                raise ValueError('Exact targets require positive finite oil and water pressures')
        duration = rule.get('observation_duration_sec')
        if duration is not None and (not math.isfinite(float(duration)) or float(duration) <= 0):
            raise ValueError('Observation duration must be positive, or blank to require a fixed template')
    return doc


def load(settings, base):
    raw = settings.value(SETTINGS_KEY, '')
    return validate(json.loads(str(raw)) if raw else defaults(), base)


def evaluate(document, targets, unsupported_labels, *, purpose='measurement', acquisition='dataset_point'):
    if purpose != 'measurement' or acquisition != 'dataset_point':
        return {}
    matches = []
    oil, water = targets.get('oil'), targets.get('water')
    for rule in document.get('rules', []):
        if not rule.get('enabled', False):
            continue
        matched = (oil is not None and water is not None and
                   math.isfinite(float(oil)) and math.isfinite(float(water)) and float(oil) > 0 and float(oil) == float(water)) if rule['match'] == 'equal_positive' else (
                       all(k in targets and float(targets[k]) == float(v)
                           for k, v in rule['targets'].items()))
        if matched:
            matches.append(deepcopy(rule))
    if not matches:
        return {}
    blocked = [x for x in matches if x['label'] in unsupported_labels]
    durations = {float(x['observation_duration_sec']) for x in blocked
                 if x.get('observation_duration_sec') is not None}
    if len(durations) > 1:
        raise ValueError('Matching rules disagree on observation duration')
    return {'source': 'operator_empirical_rule', 'matched_rules': matches,
            'inferred_labels': sorted({x['label'] for x in matches}),
            'measurement_suppressed': bool(blocked),
            'unsupported_labels': sorted(set(unsupported_labels)),
            'explicit_observation_duration_sec': next(iter(durations), None)}


def apply_to_point(metadata, decision):
    result = deepcopy(metadata)
    if not decision:
        return result
    result['production_experience'] = deepcopy(decision)
    if decision['measurement_suppressed']:
        duration = result.get('condition_duration_sec') if result.get('condition_completion_policy') == 'fixed_duration' else decision.get('explicit_observation_duration_sec')
        if duration is None or not math.isfinite(float(duration)) or float(duration) <= 0:
            raise ValueError('Unsupported shape: specify a fixed observation duration in the template or production rule before starting')
        result.update(condition_completion_policy='fixed_duration', condition_duration_sec=float(duration),
                      technical_interruption_policy='retain_incomplete_no_pause_splicing',
                      measurement_availability='unavailable_cartridge_unsupported',
                      campaign_eligible=False, scientific_steady_state_claim=False)
    return result
