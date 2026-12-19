"""Three-point parallel-wall geometry in source-frame pixels.

This module owns no UI, image acquisition, persistence or device state.
"""
import math

from vision_module.geometry.generation_direction import (
    require_generation_direction, is_horizontal_generation, derive_flow_direction,
)


def manual_channel_state(points, frame_shape, direction, *, real_width_um=None):
    """Use two points on one wall and a third on the opposite parallel wall."""
    if len(points) != 3 or len(frame_shape) < 2:
        raise ValueError('Select three wall points on a source frame')
    height, width = (int(value) for value in frame_shape[:2])
    if min(height, width) <= 0:
        raise ValueError('Source frame dimensions must be positive')
    coordinates = [tuple(float(value) for value in point) for point in points]
    if any(len(point) != 2 or not all(math.isfinite(v) for v in point) for point in coordinates):
        raise ValueError('Wall points must contain finite source-frame coordinates')
    if any(not (0 <= x < width and 0 <= y < height) for x, y in coordinates):
        raise ValueError('Wall points must be inside the source frame')
    (ax, ay), (bx, by), (cx, cy) = coordinates
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        raise ValueError('The first two wall points must be distinct')
    distance = abs(dx * (cy - ay) - dy * (cx - ax)) / length
    if distance <= 1e-9:
        raise ValueError('The third point must lie on the opposite wall')
    direction = require_generation_direction(direction)
    horizontal = is_horizontal_generation(direction)
    along, across = (dx, dy) if horizontal else (dy, dx)
    if abs(along) < abs(across) or abs(along) <= 1e-9:
        raise ValueError('Wall direction conflicts with the selected flow direction')
    slope = across / along
    position = (ax + bx) / 2 if horizontal else (ay + by) / 2
    first = ay + slope * (position - ax) if horizontal else ax + slope * (position - ay)
    second = cy + slope * (position - cx) if horizontal else cx + slope * (position - cy)
    physical = real_width_um is not None
    if physical:
        real_width_um = float(real_width_um)
        if not math.isfinite(real_width_um) or real_width_um <= 0:
            raise ValueError('Known physical width must be positive and finite')
    return {
        'measurement_mode': 'physical' if physical else 'pixel',
        'geometry_ready': True, 'is_calibrated': physical,
        'real_width_um': real_width_um,
        'um_per_pixel': real_width_um / distance if physical else None,
        'junction_pos': direction, 'is_horizontal': horizontal,
        'flow_direction': derive_flow_direction(direction),
        'final_px_dist': distance, 'calib_slope': slope,
        'calib_wall_center': (first + second) / 2,
        'calib_slice_pos': position, 'calib_theta': math.atan(slope),
    }


def with_measurement_mode(state, mode, *, scale_um_per_px=None):
    """Change the output unit of confirmed geometry without moving its walls."""
    if mode not in {'pixel', 'physical'}:
        raise ValueError('Unknown measurement mode')
    result = dict(state)
    ready = bool(state.get('geometry_ready', state.get('is_calibrated', False)))
    if not ready:
        raise ValueError('Confirm channel pixel geometry first')
    if mode == 'physical':
        scale = scale_um_per_px if scale_um_per_px is not None else state.get('um_per_pixel')
        if scale is None or not math.isfinite(float(scale)) or float(scale) <= 0:
            raise ValueError('A positive physical scale is required')
        result.update(um_per_pixel=float(scale), real_width_um=float(scale) * float(state['final_px_dist']))
    else:
        result.update(um_per_pixel=None, real_width_um=None)
    result.update(measurement_mode=mode, geometry_ready=True, is_calibrated=mode == 'physical')
    return result
