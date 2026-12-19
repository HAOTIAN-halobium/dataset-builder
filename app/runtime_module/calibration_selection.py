"""Confirmed calibration choices, independent of widgets and acquisition."""
from copy import deepcopy
from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
from vision_module.calibration.manual_geometry import manual_channel_state, with_measurement_mode


def compatible_geometry(snapshot, binding):
    """Require known matching coordinates; a source filename alone is not geometry."""
    saved = snapshot.evidence.get('frame_binding') or {}
    keys = ('frame_shape', 'generation_direction', 'rect')
    return all(key in saved and key in binding and saved[key] == binding[key] for key in keys)


def manual_selection(points, binding, *, real_width_um=None):
    state = manual_channel_state(points, binding['frame_shape'], binding['generation_direction'], real_width_um=real_width_um)
    return CalibrationSnapshot.from_state(state, evidence={
        'method': 'manual_three_point', 'points_px': deepcopy(points),
        'frame_binding': deepcopy(binding), 'operator_confirmed': True,
    })


def reuse_history(snapshot, binding, *, geometry=None, scale_only=False, confirmed=False, source_ref=''):
    if not confirmed:
        raise ValueError('Confirm historical calibration compatibility before applying')
    saved = snapshot.evidence.get('frame_binding') or {}
    for key in ('camera_model', 'objective', 'magnification', 'binning', 'pixel_resampling'):
        if key in saved and key in binding and saved[key] != binding[key]:
            raise ValueError('Historical optical settings conflict: ' + key)
    if scale_only:
        if geometry is None:
            raise ValueError('Confirm current pixel geometry before reusing a scale')
        if not snapshot.state.get('is_calibrated'):
            raise ValueError('The selected history contains no physical scale')
        state = with_measurement_mode(geometry, 'physical', scale_um_per_px=snapshot.state['um_per_pixel'])
    else:
        if not compatible_geometry(snapshot, binding):
            raise ValueError('Saved geometry does not match frame dimensions, direction and ROI')
        state = deepcopy(snapshot.state)
    return CalibrationSnapshot.from_state(state, evidence={
        'method': 'historical_scale' if scale_only else 'historical_geometry',
        'source_calibration_id': snapshot.calibration_id,
        'source_created_at_utc': snapshot.created_at_utc,
        'source_ref': str(source_ref),
        'source_evidence': deepcopy(snapshot.evidence),
        'frame_binding': deepcopy(binding), 'operator_confirmed': True,
        'optical_compatibility': 'operator_confirmed',
        'unknown_optical_fields': [key for key in ('camera_model', 'objective', 'magnification', 'binning', 'pixel_resampling')
                                   if key not in saved or key not in binding],
    })


def apply_selection(calibrator, payload, binding):
    snapshot = CalibrationSnapshot.from_dict(payload)
    if not compatible_geometry(snapshot, binding):
        raise ValueError('Calibration does not match this media geometry')
    calibrator.apply_state(snapshot.state)
    return snapshot


def selection_for_analysis(payload, binding, orientation):
    """Rotate confirmed source geometry at the existing cardinal analysis boundary."""
    snapshot = CalibrationSnapshot.from_dict(payload)
    if not compatible_geometry(snapshot, binding):
        raise ValueError('Calibration does not match this source frame and ROI')
    return rotate_calibration_state(snapshot.state, orientation)


def rotate_calibration_state(state, orientation, *, to_source=False):
    """Exact cardinal transformation of infinite parallel walls, without rounding."""
    if orientation.source_direction == 'R':
        return dict(state)
    h, w = orientation.source_height, orientation.source_width
    def rotate(point):
        x, y = point
        if to_source:
            return orientation.point_from_r(x, y)
        return {'L': (w-1-x, h-1-y), 'T': (h-1-y, x), 'B': (y, w-1-x)}[orientation.source_direction]
    # Wall display endpoints can lie outside the frame; choose interior points
    # on the infinite lines, preserving exactly the same perpendicular distance.
    import math
    slope = state['calib_slope']
    position = state['calib_slice_pos']
    half = state['final_px_dist'] * math.sqrt(1+slope*slope) / 2
    low, high = state['calib_wall_center']-half, state['calib_wall_center']+half
    if state['is_horizontal']:
        points = [(position, low), (position+1, low+slope), (position, high)]
    else:
        points = [(low, position), (low+slope, position+1), (high, position)]
    points = [rotate(point) for point in points]
    # Reconstruct state directly because clipped display endpoints are not a
    # new operator measurement and may lie outside the cropped source frame.
    (ax, ay), (bx, by), (cx, cy) = points
    direction = orientation.source_direction if to_source else 'R'
    horizontal = direction in {'R', 'L'}
    if not horizontal:
        ax, ay, bx, by, cx, cy = ay, ax, by, bx, cy, cx
    slope = (by-ay)/(bx-ax)
    position = (ax+bx)/2
    center = (ay+slope*(position-ax)+cy+slope*(position-cx))/2
    from vision_module.geometry.generation_direction import derive_flow_direction
    return {**state, 'junction_pos': direction, 'is_horizontal': horizontal,
            'flow_direction': derive_flow_direction(direction), 'calib_slope': slope,
            'calib_slice_pos': position, 'calib_wall_center': center, 'calib_theta': math.atan(slope)}
