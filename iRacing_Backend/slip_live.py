"""Opt-in shadow input from an ALREADY FROZEN SDK buffer. No poller or output."""
from __future__ import annotations
import math
from slip_angle import number


def frozen_observation(sdk, names, sample, game, received_at):
    """Diagnostics only; no learned bands, cards, speech, persistence or SDK writes."""
    if game == 'lmu':
        snapshot = getattr(sdk, 'snapshot', {}) or {}
        source = snapshot.get('slip_observation')
        if not isinstance(source, dict):
            return dict(source='LMU_NATIVE', supported=False, coaching_eligible=False,
                        reason_codes=['CHANNEL_UNAVAILABLE'])
        observation = dict(source, received_monotonic_s=received_at)
    else:
        headers = getattr(sdk, '_var_headers_dict', {}) or {}
        required = {'VelocityX': 'm/s', 'VelocityY': 'm/s', 'YawRate': 'rad/s', 'SessionTime': 's'}
        if not all(name in names and getattr(headers.get(name), 'unit', None) == unit
                   and type(getattr(headers.get(name), 'count', None)) is int
                   and headers[name].count == 1 for name, unit in required.items()):
            return dict(source='IRACING_LIVE', supported=False, coaching_eligible=False,
                        reason_codes=['CHANNEL_UNAVAILABLE_OR_UNIT_UNVERIFIED'])
        observation = dict(source='IRACING_LIVE', coordinate_version='iracing_forward_left_v1',
                           timestamp_s=number(sample.get('session_time')), received_monotonic_s=received_at,
                           sample_seq=number(sdk['SessionTick']) if 'SessionTick' in names else None,
                           vx_mps=number(sdk['VelocityX']), vy_mps=number(sdk['VelocityY']),
                           yaw_left_radps=number(sample.get('yaw_rate')), origin_verified=False,
                           live_validated=False, coaching_eligible=False)
        diagnostic_channels = (*required, 'SessionTick', 'SessionNum', 'Lap', 'LapDistPct',
                               'LatAccel', 'LongAccel', 'SteeringWheelAngle', 'Speed',
                               'VertAccel', 'LFshockDefl', 'RFshockDefl', 'LRshockDefl', 'RRshockDefl',
                               'Brake', 'Throttle', 'BrakeRaw', 'ThrottleRaw', 'Gear', 'PitchRate', 'RollRate',
                               'FuelLevel', 'TrackTempCrew', 'TrackTemp',
                               'PlayerTireCompound', 'TireCompound', 'TrackWetness',
                               'dcBrakeBias', 'dcABS', 'dcTractionControl', 'PlayerCarMyIncidentCount',
                               'PlayerIncidents')
        observation.update(source_contract_version=1,
                           channel_units={key: getattr(headers[key], 'unit', None)
                                          for key in diagnostic_channels if key in headers and key in names},
                           unit_counts={key: getattr(headers[key], 'count', None)
                                        for key in diagnostic_channels if key in headers and key in names})
    vx, vy = number(observation.get('vx_mps')), number(observation.get('vy_mps'))
    stamp = number(observation.get('timestamp_s'))
    reasons = []
    if stamp is None or stamp != number(sample.get('session_time')):
        reasons.append('STALE_CHANNEL')
    if sample.get('on_track') is not True or sample.get('is_replay') is not False or sample.get('on_pit_road') is not False:
        reasons.append('NOT_CURRENT_TRACK_DRIVING')
    if vx is None or vy is None:
        reasons.append('CHANNEL_UNAVAILABLE')
    elif vx < 15:
        reasons.append('REVERSE' if vx < 0 else 'LOW_SPEED')
    observation.update(body_beta_deg=math.degrees(math.atan2(vy,vx)) if not reasons else None,
                       supported=not reasons, reason_codes=reasons,
                       lap=sample.get('lap_number'), distance_pct=number(sample.get('distance_pct')))
    return observation
