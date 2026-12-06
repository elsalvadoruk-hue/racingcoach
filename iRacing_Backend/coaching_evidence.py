"""Small source contracts for optional driver-input and body-motion evidence.

No SDK reads, persistence, physical calibration or new coaching permission.
Declared but invalid channels stay unavailable; they never become absent data.
"""
from __future__ import annotations

import hashlib
import json
import math
import numpy as np

VERSION = 'driver_motion_evidence_v1'
OPTIONAL_FIELDS = {'throttle_raw': 'ThrottleRaw', 'brake_raw': 'BrakeRaw',
                   'gear': 'Gear', 'pitch_rate': 'PitchRate', 'roll_rate': 'RollRate'}
OPTIONAL_UNITS = {'ThrottleRaw': ('%',), 'BrakeRaw': ('%',), 'Gear': ('',),
                  'PitchRate': ('rad/s',), 'RollRate': ('rad/s',)}


def _finite(value):
    try:
        return type(value) in (int,float) and math.isfinite(value)
    except (OverflowError,ValueError,TypeError):
        return False


def verified_optional(telemetry, name):
    """None means absent; a declared bad optional source is a NaN trace."""
    channels = getattr(telemetry, 'channels', {})
    headers = getattr(telemetry, 'variables', {})
    count = len(channels.get('SessionTime', ()))
    if name not in headers and name not in channels:
        return None
    header = headers.get(name)
    value = channels.get(name)
    try:
        array=np.asarray(value)
        array_ok=array.ndim==1 and len(array)==count and array.dtype.kind in 'fiu'
    except (TypeError,ValueError,OverflowError):
        array_ok=False
    def header_ok(key, units):
        item=headers.get(key)
        return (item is not None and type(getattr(item,'count',None)) is int and item.count==1
                and getattr(item,'unit',None) in units)
    if (header is None or type(getattr(header, 'count', None)) is not int or header.count != 1
            or getattr(header, 'unit', None) not in OPTIONAL_UNITS[name]
            or not header_ok('SessionTime',('s',))
            or name in ('ThrottleRaw','BrakeRaw') and not header_ok(name[:-3],('%',))
            or value is None or not array_ok):
        return np.full(count, np.nan)
    return np.asarray(array, dtype=float)


def sample_optional(sample):
    """Detached scalar evidence from the existing frozen observation only."""
    observation = sample.get('slip_observation')
    observation = observation if isinstance(observation, dict) else {}
    units, counts = observation.get('channel_units', {}), observation.get('unit_counts', {})
    units = units if isinstance(units, dict) else {}
    counts = counts if isinstance(counts, dict) else {}
    output = {}
    for field, name in OPTIONAL_FIELDS.items():
        value = sample.get(field)
        present = name in units or name in counts or value is not None
        if not present:
            continue
        stamp=sample.get('session_time')
        source_stamp=observation.get('timestamp_s')
        clock_ok=(_finite(stamp) and 0<=stamp<=1e12 and _finite(source_stamp)
                  and source_stamp==stamp)
        verified = (clock_ok and observation.get('source') == 'IRACING_LIVE'
                    and type(observation.get('source_contract_version')) is int
                    and observation['source_contract_version'] == 1
                    and observation.get('coordinate_version') == 'iracing_forward_left_v1'
                    and units.get('SessionTime') == 's' and type(counts.get('SessionTime')) is int
                    and counts['SessionTime'] == 1
                    and units.get(name) in OPTIONAL_UNITS[name]
                    and type(counts.get(name)) is int and counts[name] == 1)
        if name in ('ThrottleRaw','BrakeRaw'):
            processed=name[:-3]
            verified=verified and units.get(processed)=='%' and type(counts.get(processed)) is int and counts[processed]==1
        output[field] = float(value) if verified and _finite(value) else float('nan')
    return output


def basis(pedal_method, body_method):
    return hashlib.sha256(json.dumps([VERSION, pedal_method, body_method],
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def frame_basis(frame):
    """Capability only, not a per-tick claim of settled motion or a valid task."""
    raw, gear = frame.get('throttle_raw'), frame.get('gear')
    pedal = (frame.get('raw_evidence_method') or ('shift_guarded_processed_v1' if
        raw is not None and gear is not None else 'processed_only_v1'))
    rates = [frame.get(name) for name in ('pitch_rate','roll_rate')]
    body = (frame.get('body_evidence_method') or ('driving_stability_v1' if all(value is None for value in rates)
            else 'driving_stability_v2'))
    return basis(pedal, body)


def current_evidence_usable(frame):
    guarded=frame.get('raw_evidence_method')=='shift_guarded_processed_v1'
    for name in ('throttle_raw','brake_raw'):
        value=frame.get(name)
        if value is not None or guarded and name=='throttle_raw':
            if not (_finite(value) and -np.finfo(np.float32).eps<=value<=1+np.finfo(np.float32).eps):return False
    gear=frame.get('gear')
    if gear is not None or guarded:
        if not (_finite(gear) and gear==int(gear) and 0<=gear<=10):return False
    if (frame.get('body_evidence_method')=='driving_stability_v2'
            or any(frame.get(key) is not None for key in ('pitch_rate','roll_rate'))):
        if not all(_finite(frame.get(key)) and abs(frame[key])<=1e6 for key in ('pitch_rate','roll_rate')):
            return False
    return True


PEDAL_EVENT_METRICS = ('throttle_first_pct','full_throttle_pct','throttle_relifts','coast_time_s')


def compatible_pedal_metrics(target, reference):
    """Hold only input comparisons with different observed definitions."""
    if not isinstance(target,dict) or not isinstance(reference,dict):return target,reference
    left=target.get('driver_input_method','processed_only_v1')
    right=reference.get('driver_input_method','processed_only_v1')
    if left==right:return target,reference
    outputs=[]
    for values in (target,reference):
        result=dict(values,driver_input_comparable=False)
        for key in PEDAL_EVENT_METRICS:result[key]=None
        outputs.append(result)
    return tuple(outputs)
