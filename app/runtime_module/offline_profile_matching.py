"""Match saved Live recipe evidence to installed Offline replay recipes."""
from collections.abc import Mapping

SOURCE_LIVE_PROFILE = 'source_live_recipe'
SOURCE_LIVE_VERSION = 'source-live-match-v1'
_FIELDS = ('implementation', 'parameter_values', 'filter_values', 'tracking_values')


def match_source_profile(evidence, loader):
    actual = evidence.get('actual_algorithm') or {}
    snapshot = actual.get('vision_recipe_snapshot') or {}
    source_id = str(snapshot.get('recipe_id') or '')
    unresolved = dict(status='unresolved', source_recipe_id=source_id, recipe_id='', version='')
    if not source_id or any(not isinstance(snapshot.get(k), Mapping) for k in _FIELDS[1:]):
        return dict(unresolved, message='No complete saved Live recipe. Select an Offline profile explicitly.')
    sequence = evidence.get('vision_recipe_sequence')
    if sequence and sequence != source_id:
        return dict(unresolved, message='Source contains multiple recipe epochs. Select and review an Offline profile explicitly.')
    # Runtime tuning can override an installed profile; never silently discard it.
    for source_key, saved_key in (('effective_parameters','parameter_values'),
                                  ('filter_parameters','filter_values'),
                                  ('tracking_parameters','tracking_values')):
        observed = actual.get(source_key) or {}
        if any(key in observed and observed[key] != value for key,value in snapshot[saved_key].items()):
            return dict(unresolved, message='Saved runtime settings differ from the recipe. Select an Offline profile explicitly.')
    matches = {}
    for alias in loader.list_aliases():
        try:
            recipe = loader.resolve(alias)
        except (ValueError, OSError):
            continue
        if recipe.runtime_mode != 'offline' or recipe.execution_mode != 'live_frame_replay':
            continue
        candidate = recipe.to_dict()
        if all(candidate.get(key) == snapshot.get(key) for key in _FIELDS):
            matches[recipe.recipe_id] = recipe
    if len(matches) != 1:
        return dict(unresolved, message='No unique installed replay matches the saved Live settings. Select a profile explicitly.')
    recipe = next(iter(matches.values()))
    return dict(status='matched', source_recipe_id=source_id, recipe_id=recipe.recipe_id,
                plugin_name=recipe.plugin_name, version='recipe:'+recipe.snapshot_sha256,
                message=f'Source Live: {source_id} → Offline: {recipe.recipe_id}')
