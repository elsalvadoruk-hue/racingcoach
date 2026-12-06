"""Corroborate driver pedal intent without replacing vehicle response channels.

Only bounded throttle processing around an observed one-step shift can be
connected to an independently steady, verified raw input: upshift cuts and
downshift blips (including short neutral transitions). Everything else retains
the processed signal. Returned values belong to driver-input measurements,
never acceleration, delivered engine torque, brake pressure or setup effects.
"""
from __future__ import annotations

import math
import numpy as np

VERSION = 'pedal_intent_v1'
PROCESSED_METHOD = 'processed_only_v1'
GUARDED_METHOD = 'shift_guarded_processed_v1'
MAX_SAMPLES = 216_000
ENDPOINT_TOLERANCE = float(np.finfo(np.float32).eps)
SHIFT_CONTEXT_S = .3
MAX_DIP_S = .3
RAW_STEADY_FRACTION = .03
MIN_DIFFERENCE_FRACTION = .05


def _column(value, count=None):
    try:
        if not isinstance(value,(np.ndarray,list,tuple)) or len(value)>MAX_SAMPLES:return None
        array=np.asarray(value)
        if array.ndim!=1 or array.dtype.kind not in 'fiu' or (count is not None and len(array)!=count):return None
        return array.astype(float,copy=True)
    except (TypeError,ValueError,OverflowError):
        return None


def _valid_pedal(values):
    return np.isfinite(values)&(values>=-ENDPOINT_TOLERANCE)&(values<=1.+ENDPOINT_TOLERANCE)


def reconcile_pedal(time_s, processed, *, raw=None, gear=None, raw_verified=False,
                    nominal_hz=None, pedal='throttle'):
    """Return detached input ``values``, ``valid`` and ``adjusted`` masks.

    ``raw_verified`` attests scalar raw/processed units on this native clock;
    callers must omit an unverified gear. Missing/unsupported optional channels
    retain processed behavior. A supplied, verified malformed raw observation is
    unknown: invalid samples become NaN and cannot be bridged into an episode.
    Capability method stays constant across passes, including no-cut passes.
    """
    clock=_column(time_s);count=len(clock) if clock is not None else 0
    values=_column(processed,count)
    if values is None:values=np.full(count,np.nan)
    valid=_valid_pedal(values);adjusted=np.zeros(count,dtype=bool);reasons=[]
    result=dict(version=VERSION,method=PROCESSED_METHOD,source='PROCESSED',
                values=values,valid=valid,adjusted=adjusted,reason_codes=reasons)
    if pedal not in ('throttle','brake'):
        valid[:]=False;values[:]=np.nan;reasons.append('PEDAL_KIND_UNSUPPORTED');return result
    if clock is None or count<3:
        valid[:]=False;values[:]=np.nan;reasons.append('PEDAL_CLOCK_INVALID');return result
    if raw is None:
        reasons.append('RAW_CHANNEL_UNAVAILABLE');return result
    if raw_verified is not True:
        reasons.append('RAW_CHANNEL_UNVERIFIED');return result
    original=_column(raw,count)
    if original is None:
        valid[:]=False;values[:]=np.nan;reasons.append('RAW_PEDAL_INVALID');return result
    raw_valid=_valid_pedal(original)
    if not np.all(raw_valid):reasons.append('RAW_PEDAL_INVALID')
    valid &= raw_valid
    values[~valid]=np.nan
    if pedal=='brake':
        # A brake force curve is a different scale, not evidence that the
        # driver changed braking. Do not replace it with the raw input scale.
        return result
    gears=_column(gear,count)
    if gears is None:
        reasons.append('GEAR_CONTEXT_UNAVAILABLE');return result
    gear_valid=np.isfinite(gears)&(gears>=0)&(gears<=10)&(gears==np.floor(gears))
    result.update(method=GUARDED_METHOD,source='PROCESSED_WITH_VERIFIED_RAW_SHIFT_CONTEXT')
    dt=np.diff(clock)
    known_rate=(type(nominal_hz) in (float,int) and not isinstance(nominal_hz,bool)
                and math.isfinite(nominal_hz) and 10<=nominal_hz<=2000)
    tick=1./nominal_hz if known_rate else float(np.median(dt))
    if (not np.all(np.isfinite(clock)) or not math.isfinite(tick) or not .0005<=tick<=.1
            or np.any(dt<=0) or np.any(dt>1.5*tick+1e-9)):
        valid[:]=False;values[:]=np.nan;reasons.append('PEDAL_CLOCK_DISCONTINUITY');return result
    mismatch=valid&gear_valid&(np.abs(original-values)>MIN_DIFFERENCE_FRACTION)
    indices=np.flatnonzero(mismatch)
    if not len(indices):return result
    lefts=indices[np.r_[True,np.diff(indices)!=1]]
    rights=indices[np.r_[np.diff(indices)!=1,True]]
    for left,right in zip(lefts,rights):
        before,after=int(left)-1,int(right)+1
        if before<0 or after>=count:continue
        section=slice(before,after+1)
        if not np.all(valid[section]&gear_valid[section]):continue
        if clock[after]-clock[before]>MAX_DIP_S+2*tick+1e-9:continue
        difference=original[left:right+1]-values[left:right+1]
        cut=bool(np.all(difference>MIN_DIFFERENCE_FRACTION))
        blip=bool(np.all(difference<-MIN_DIFFERENCE_FRACTION))
        if not cut and not blip:continue
        if (np.ptp(original[section])>RAW_STEADY_FRACTION+1e-9
                or cut and np.min(original[section])<.2
                or blip and np.max(original[section])>.2
                or np.any(np.abs(original[[before,after]]-values[[before,after]])>RAW_STEADY_FRACTION)):
            continue
        # Short neutral is common in the recorded GT3 downshift. Strip only
        # that explicitly observed transition, never infer a gear or bridge a
        # prolonged neutral/reset/multiple shift. Extra nearby shifts veto it.
        context=min(SHIFT_CONTEXT_S,.15+tick)
        a=int(np.searchsorted(clock,clock[before]-context))
        b=int(np.searchsorted(clock,clock[after]+context,side='right'))
        local=gears[a:b]
        if not len(local) or not np.all(gear_valid[a:b]):continue
        positive=local[local>0]
        ordered=positive[np.r_[True,np.diff(positive)!=0]] if len(positive) else positive
        if len(ordered)!=2 or ordered[1]-ordered[0]!=(1 if cut else -1):continue
        neutral=np.flatnonzero(local==0)
        if len(neutral):
            if (cut or neutral[0]==0 or neutral[-1]==len(local)-1
                    or np.any(np.diff(neutral)!=1)
                    or clock[a+neutral[-1]]-clock[a+neutral[0]]+tick>.15+1e-9):continue
        values[left:right+1]=np.clip(original[left:right+1],0.,1.)
        adjusted[left:right+1]=True
        reason='SHIFT_PROCESSED_THROTTLE_DIP_IGNORED' if cut else 'SHIFT_PROCESSED_THROTTLE_BLIP_IGNORED'
        if reason not in reasons:reasons.append(reason)
    return result


def telemetry_pedal(telemetry,start,end,pedal='throttle'):
    """Read supplied arrays/header metadata only; never open stores or files."""
    from coaching_evidence import verified_optional
    channels=getattr(telemetry,'channels',{})
    name='Throttle' if pedal=='throttle' else 'Brake'
    def section(key):
        value=channels.get(key)
        if value is None:return None
        expected=len(channels.get('SessionTime',()))
        try:
            array=np.asarray(value)
            if array.ndim!=1 or len(array)!=expected or array.dtype.kind not in 'fiu':return []
        except (TypeError,ValueError,OverflowError):return []
        # Preserve malformed-but-present evidence instead of pretending absence.
        return array[start:end+1]
    def optional(key):
        values=verified_optional(telemetry,key)
        return None if values is None else values[start:end+1]
    # Source wrappers distinguish absent optional channels from declared bad
    # headers/arrays. The latter stay unknown, rather than silently reverting
    # to a processed-only measurement that can mix with valid evidence.
    return reconcile_pedal(section('SessionTime'),section(name),raw=optional(name+'Raw'),
        gear=optional('Gear'),raw_verified=True,
        nominal_hz=getattr(telemetry,'tick_rate',None),pedal=pedal)
