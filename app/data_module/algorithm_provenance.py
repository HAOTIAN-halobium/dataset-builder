"""Record the loaded implementation independently of human generation labels."""
from copy import deepcopy
from typing import Any


def algorithm_snapshot(plugin) -> dict[str, Any]:
    actual = getattr(plugin, '_wrapped_plugin', plugin)
    snapshot = {
        'algorithm_cartridge_id': str(getattr(actual, 'plugin_name', 'unknown')),
        'algorithm_version': str(getattr(actual, 'plugin_version', '') or ''),
        'implementation': type(actual).__module__ + '.' + type(actual).__qualname__,
        'host_adapter': type(plugin).__module__ + '.' + type(plugin).__qualname__,
        'effective_parameters': getattr(actual, 'params', None),
        'parameter_source': 'loaded_plugin.params' if hasattr(actual, 'params') else 'unknown',
        'vision_recipe_snapshot': getattr(actual, 'resolved_recipe_snapshot', None),
        'tracking_parameters': getattr(actual, 'recipe_tracking_values', None),
        'filter_parameters': getattr(actual, 'recipe_filter_values', None),
    }

    cached = getattr(plugin, '_recorded_algorithm_provenance', None)
    if cached != snapshot:
        cached = deepcopy(snapshot)
        plugin._recorded_algorithm_provenance = cached
    assert isinstance(cached, dict)
    return cached


def representative_record(droplet, *, point_id, droplet_id, counting_frame_id, counting_timestamp, video_time):
    meta = dict(getattr(droplet, 'meta', None) or {})
    frame_id = meta.get('representative_measurement_frame_id')
    timestamp = meta.get('representative_measurement_timestamp')
    bbox = getattr(droplet, 'bbox', None)
    return {
        'schema_version': 'representative-measurement-v1', 'point_id': point_id, 'droplet_id': droplet_id,
        'track_id': meta.get('track_id'), 'representative_frame_id': frame_id,
        'representative_timestamp': timestamp, 'timestamp_domain': meta.get('clock_domain', 'unknown'),
        'counting_frame_id': counting_frame_id, 'counting_timestamp': counting_timestamp,
        'counting_video_time_sec': video_time,
        'bbox_xywh_px': list(bbox) if bbox is not None else None,
        'bbox_source': 'selected_observation' if frame_id is not None else 'unresolved_representative_source',
        'measurement_valid': getattr(droplet, 'measurement_valid', None),
        'selection_policy': meta.get('representative_measurement_policy'),
        'source_context': meta.get('representative_source_context'),
        'algorithm': meta.get('representative_algorithm'),
    }
