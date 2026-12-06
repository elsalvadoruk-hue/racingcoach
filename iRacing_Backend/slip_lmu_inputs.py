"""Bounded LMU dynamics from the existing Python reader; never a live approval."""
from __future__ import annotations

from slip_history import digest, finite
from lmu_slip_quality import wheel_quality

POSITIONS = ('LF', 'RF', 'LR', 'RR')
WHEEL_FIELDS = ('lateral_ground_mps', 'longitudinal_ground_mps', 'lateral_patch_mps',
                'longitudinal_patch_mps', 'sliding_patch_fraction', 'load_n', 'toe_rad')


def integer(value, maximum=100000):
    return value if type(value) is int and 0 <= value <= maximum else None


def normalise_lmu_slip(raw, *, live=True):
    """Do not recover missing dynamics from yaw/GPS or from a recorded frame."""
    source = raw.get('slip_observation') if isinstance(raw, dict) else None
    if (not live or not isinstance(source, dict) or source.get('source') != 'LMU_PYTHON'
            or source.get('coordinate_version') != 'lmu_forward_left_v1'):
        return dict(source='LMU_NATIVE' if live else 'LMU_REPLAY', supported=False,
                    coaching_eligible=False, live_validated=False,
                    reason_codes=['NATIVE_SLIP_UNAVAILABLE' if live else 'RECORDED_SOURCE_NOT_LIVE'])
    native_session = raw.get('session_id')
    session = digest(['LMU_PYTHON', native_session]) if isinstance(native_session,str) and 0 < len(native_session) <= 256 else None
    telemetry, scoring = finite(raw.get('telemetry_et')), finite(raw.get('scoring_et'))
    clocks = source.get('channel_timestamps_s')
    clocks = clocks if isinstance(clocks, dict) else {}
    stamps = {key:finite(clocks.get(key)) for key in ('telemetry','scoring','warning','wheel')}
    # Timestamp equality is checked later against the current sample. Never
    # replace a missing raw section timestamp with the current receive time.
    wheels = source.get('wheels')
    wheels = wheels if isinstance(wheels,(list,tuple)) and len(wheels)==4 else [None]*4
    clean_wheels=[]
    for position,row in zip(POSITIONS,wheels):
        row=row if isinstance(row,dict) and row.get('position')==position else {}
        clean_wheels.append(dict(position=position,**{key:finite(row.get(key)) for key in WHEEL_FIELDS},
            flat=row.get('flat') if type(row.get('flat')) is bool else None,
            detached=row.get('detached') if type(row.get('detached')) is bool else None,
            timestamp_s=finite(row.get('timestamp_s'))))
    completed=integer(raw.get('total_laps'))
    return dict(source='LMU_PYTHON',source_contract_version=1,coordinate_version='lmu_forward_left_v1',
        source_session_key=session,player_id=integer(raw.get('vehicle_id'),65535),
        timestamp_s=finite(source.get('timestamp_s')),telemetry_timestamp_s=telemetry,
        scoring_timestamp_s=scoring,channel_timestamps_s=stamps,
        channel_ages_s={key:telemetry-stamp if telemetry is not None and stamp is not None else None
                       for key,stamp in stamps.items()},
        telemetry_updated=raw.get('telemetry_updated') is True,scoring_updated=raw.get('scoring_updated') is True,
        telemetry_lap_start_s=finite(raw.get('lap_start_et')),
        scoring_lap_start_s=finite(raw.get('scoring_lap_start_et')),
        scoring_lap_number=completed+1 if completed is not None else None,
        vx_mps=finite(source.get('vx_mps')),vy_mps=finite(source.get('vy_mps')),
        yaw_left_radps=finite(source.get('yaw_left_radps')),
        realtime=raw.get('realtime') if type(raw.get('realtime')) is bool else None,
        paused=raw.get('paused') if type(raw.get('paused')) is bool else None,
        control_code=raw.get('control_code') if type(raw.get('control_code')) is int else None,
        lap_invalidated=raw.get('lap_invalidated') if type(raw.get('lap_invalidated')) is bool else None,
        count_lap_flag=raw.get('count_lap_flag') if type(raw.get('count_lap_flag')) is int else None,
        overheating=raw.get('overheating') if type(raw.get('overheating')) is bool else None,
        parts_detached=raw.get('parts_detached') if type(raw.get('parts_detached')) is bool else None,
        last_impact_et_raw=finite(source.get('last_impact_et_raw')),
        last_impact_magnitude=finite(raw.get('last_impact_magnitude')),
        front_compound=integer(raw.get('front_tyre_compound'),255),
        rear_compound=integer(raw.get('rear_tyre_compound'),255),wheels=clean_wheels,
        wheel_quality=wheel_quality(clean_wheels),
        origin_verified=False,axis_verified=False,wheel_coordinates_verified=False,
        live_validated=False,coaching_eligible=False,
        capabilities=dict(body_beta_observation=True,rear_body_estimate=False,wheel_angle=False),
        reason_codes=['AXIS_UNVERIFIED','ORIGIN_UNVERIFIED','WHEEL_COORDINATES_UNVERIFIED'])
