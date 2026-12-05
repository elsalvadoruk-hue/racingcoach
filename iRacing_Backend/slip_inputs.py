"""Explicit native-source adapters. No SDK reads, resampled GPS inference or I/O."""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
from slip_angle import VERSION, aligned, body_angles, gap_limit, stable_direction, rear_offset_sensitivity
from slip_vehicle_geometry import geometry

CHANNELS = {'body_beta_deg': 'SlipBodyBeta', 'rear_slip_deg': 'SlipRearBody'}


@dataclass(frozen=True)
class SlipTrace:
    time_s: np.ndarray
    distance_pct: np.ndarray
    beta_deg: np.ndarray
    rear_deg: np.ndarray
    relative_deg: np.ndarray
    direction: np.ndarray
    reason: np.ndarray
    nominal_hz: float
    provenance: dict


def iracing_native(telemetry, lap):
    """Only native IBT channels with declared units share this clock contract."""
    if (telemetry.metadata.get('game') or 'iracing').lower() != 'iracing':
        return None
    channels, variables = telemetry.channels, getattr(telemetry, 'variables', {})
    expected = dict(SessionTime='s', VelocityX='m/s', VelocityY='m/s')
    for key, unit in expected.items():
        header = variables.get(key)
        if key not in channels or header is None or header.unit != unit or header.count != 1:
            return None
    if 'LapDistPct' not in channels:
        return None
    try:
        gap_limit(telemetry.tick_rate)
        span = slice(lap.start_idx, lap.end_idx+1)
        times, distance, vx, vy = aligned(*(channels[k][span] for k in
                                          ('SessionTime', 'LapDistPct', 'VelocityX', 'VelocityY')))
        yaw_header = variables.get('YawRate')
        yaw = (channels['YawRate'][span] if yaw_header is not None and yaw_header.unit == 'rad/s'
               and yaw_header.count == 1 and 'YawRate' in channels else np.full(len(times), np.nan))
        times, distance, vx, vy, yaw = aligned(times, distance, vx, vy, yaw)
    except (ValueError, TypeError, IndexError):
        return None
    # Apply the reader's existing repair for bare '?' session scalars. Unrelated
    # driver metadata must not prevent valid named corner weights from parsing.
    from ibt_reader import sanitize_iracing_session_yaml
    session_text, _ = sanitize_iracing_session_yaml(telemetry.session_text)
    shape = geometry(telemetry.metadata.get('car_path'), session_text)
    beta, rear = body_angles(vx, vy, yaw, shape['rear_offset_m'])
    sensitivity = rear_offset_sensitivity(vx, vy, yaw, shape['rear_offset_m'])
    shape['offset_sensitivity_max_deg_per_m'] = float(np.max(sensitivity[np.isfinite(sensitivity)])) if np.any(np.isfinite(sensitivity)) else None
    shape['total_error_bound_deg'] = None
    reason = np.full(len(times), '', dtype=object)
    reason[~np.isfinite(vx) | ~np.isfinite(vy)] = 'NONFINITE_INPUT'
    reason[vx < 15] = 'LOW_SPEED'
    reason[vx < 0] = 'REVERSE'
    reason[~np.isfinite(times) | ~np.isfinite(distance)] = 'MIXED_CLOCK'
    for key in ('SessionTick', 'SessionNum'):
        if key in channels:
            values = channels[key][span]
            if len(values) != len(times):
                return None
            bad = np.r_[False, np.diff(values) <= 0 if key == 'SessionTick' else np.diff(values) != 0]
            reason[bad | ~np.isfinite(values)] = 'SOURCE_RESET'
    for key, invalid in (('OnPitRoad', lambda v: v != 0), ('PlayerTrackSurface', lambda v: v != 3)):
        if key in channels:
            values = channels[key][span]
            if len(values) != len(times):
                return None
            reason[invalid(values) | ~np.isfinite(values)] = 'OFF_TRACK_OR_PIT'
    beta[reason != ''] = np.nan
    rear[reason != ''] = np.nan
    direction = stable_direction(times, np.where(np.isfinite(rear), yaw, np.nan), nominal_hz=telemetry.tick_rate)
    relative = np.where(direction != 0, rear*direction, np.nan)
    return SlipTrace(times, distance, beta, rear, relative, direction, reason, telemetry.tick_rate,
                     dict(version=VERSION, source='IRACING_IBT', coordinate_version='iracing_forward_left_v1',
                          quality='MODEL_ESTIMATE', geometry=shape, coaching_eligible=False,
                          reason_codes=shape['reason_codes']+['TRAFFIC_UNKNOWN', 'ACTION_UNCONFIRMED'],
                          methods={'body_beta_deg': 'body_beta_v1', 'rear_slip_deg': 'body_rear_v1'},
                          channel_units={'body_beta_deg': 'deg', 'rear_slip_deg': 'deg'},
                          rear_sign='left_positive', peak_sign='corner_outward_positive', native_hz=telemetry.tick_rate))


def lmu_dynamics(local_velocity, local_rotation, timestamp_s):
    """SDK header: +x left, +z backward, +y rotation RIGHT. Compatibility yaw unchanged."""
    from slip_angle import number
    try:
        vx, vy, yaw = -local_velocity[2], local_velocity[0], -local_rotation[1]
    except (TypeError, IndexError):
        vx = vy = yaw = None
    return dict(version=1, coordinate_version='lmu_forward_left_v1', source='LMU_PYTHON',
                timestamp_s=number(timestamp_s), vx_mps=number(vx), vy_mps=number(vy),
                yaw_left_radps=number(yaw), origin_verified=False, live_validated=False,
                wheel_coordinates_verified=False, coaching_eligible=False)
