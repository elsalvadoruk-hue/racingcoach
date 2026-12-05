"""Native RWD longitudinal slip and separate, non-prescriptive observations.

No TC intervention, handling limit, setup recommendation or causal inference is
made here. Tyre radius and corner geometry affect this axle-speed estimate.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import numpy as np

from slip_angle import continuous_runs, gap_limit, number, sustained_peak, vector

VERSION = 'slip_auxiliary_v1'
METHOD = 'rear_axle_mean_vx_v1'
# Deliberately exact simulator model identifiers, not geometry aliases/prefixes.
RWD_CARS = frozenset(('bmwm4gt3', 'mclaren720sgt3'))
MAX_SAMPLES = 216000
MAX_WINDOW_S = 100.
UNITS = dict(SessionTime=('s',), LapDistPct=('%',), VelocityX=('m/s',),
    LRspeed=('m/s',), RRspeed=('m/s',), Throttle=('%',), Brake=('%',),
    LatAccel=('m/s^2',), SteeringWheelAngle=('rad',), YawRate=('rad/s',),
    dcTractionControl=('',), FuelLevel=('l','L'), TrackTempCrew=('C',),
    PlayerTireCompound=('',), TrackWetness=('irsdk_TrackWetness',''))
P90_CONDITIONS = dict(phase='exit',phase_method='native_input_phase_v1',throttle_gt=.60,
    brake_lt=.02,abs_lat_accel_gt_mps2=.5*9.80665,minimum_continuous_s=.3,
    quantile_method='native_samples_linear',lat_accel_includes_gravity=True)


@dataclass(frozen=True)
class AuxiliaryTrace:
    time_s: np.ndarray
    pct: np.ndarray
    channels: dict
    kappa_ratio: np.ndarray
    nominal_hz: float
    track_length_m: float
    car_path: str
    source_scope: str | None
    setup: str | None
    reasons: tuple


def _hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def rear_kappa_ratio(vx, left, right, *, source_verified=False, rwd_verified=False):
    """SI axle mean / positive forward speed minus one; output is ratio, not %."""
    for value in (vx,left,right):
        if isinstance(value,np.ndarray):
            valid=value.ndim==1 and len(value)<=MAX_SAMPLES
        else:
            valid=isinstance(value,(list,tuple)) and len(value)<=MAX_SAMPLES and all(
                isinstance(item,(int,float,np.number)) for item in value)
        if not valid:
            raise ValueError('invalid bounded channel lengths')
    arrays=tuple(vector(value) for value in (vx,left,right))
    if len({len(value) for value in arrays})!=1 or len(arrays[0])>MAX_SAMPLES:
        raise ValueError('invalid bounded channel lengths')
    v,l,r=arrays
    result=np.full(len(v),np.nan)
    if source_verified is not True or rwd_verified is not True:
        return result
    valid=np.isfinite(v)&np.isfinite(l)&np.isfinite(r)&(v>=15)&(v<=200)&(l>=0)&(r>=0)&(l<=400)&(r<=400)
    result[valid]=(l[valid]+r[valid])/(2*v[valid])-1.
    return result


def native_auxiliary(telemetry, lap):
    """Read-only typed native channels, never a resampled/GPS substitute."""
    if (telemetry.metadata.get('game') or 'iracing').lower()!='iracing':
        return None
    try:
        gap_limit(telemetry.tick_rate)
        length=number(telemetry.metadata.get('track_length_m'))
        if length is None or not 0<length<100000:return None
        start,end=lap.start_idx,lap.end_idx
        if type(start) is not int or type(end) is not int or not 0<=start<end or end-start+1>MAX_SAMPLES:
            return None
        channels={}; reasons=[]
        variables=getattr(telemetry,'variables',{})
        size=len(telemetry.channels.get('SessionTime',()))
        if end>=size:return None
        for key,units in UNITS.items():
            header=variables.get(key); raw=telemetry.channels.get(key)
            if (header is None or type(getattr(header,'count',None)) is not int or header.count!=1
                    or getattr(header,'unit',None) not in units or raw is None or len(raw)!=size):
                reasons.append(key.upper()+'_SOURCE_UNVERIFIED');continue
            try: channels[key]=vector(raw[start:end+1])
            except (ValueError,TypeError): reasons.append(key.upper()+'_INVALID')
        if any(key not in channels for key in ('SessionTime','LapDistPct')):return None
        time,pct=channels['SessionTime'],channels['LapDistPct']
        car=str(telemetry.metadata.get('car_path') or '').strip().lower()
        if car not in RWD_CARS:reasons.append('RWD_MODEL_UNVERIFIED')
        required=all(key in channels for key in ('VelocityX','LRspeed','RRspeed'))
        kappa=rear_kappa_ratio(*(channels.get(key,np.full(len(time),np.nan)) for key in ('VelocityX','LRspeed','RRspeed')),
                              source_verified=required,rwd_verified=car in RWD_CARS)
        signature=getattr(telemetry,'signature',None)
        scope=_hash([VERSION,'IRACING_IBT',car,telemetry.metadata.get('track_platform_id'),signature]) if signature else None
        setup=getattr(telemetry,'setup',None)
        setup=_hash(setup) if isinstance(setup,dict) and setup else None
        return AuxiliaryTrace(time,pct,channels,kappa,float(telemetry.tick_rate),length,car,scope,setup,tuple(sorted(set(reasons))))
    except (ValueError,TypeError,OverflowError,AttributeError,IndexError):
        return None


def _empty(reason):
    return dict(version=VERSION,source='UNKNOWN',car_path=None,source_scope=None,setup=None,
        bounds=None,native_start_s=None,native_end_s=None,quality='UNAVAILABLE',rear_longitudinal=dict(method=METHOD,peak_phase='corner',
            peak_ratio=None,peak_pct=None,sustained_ratio=None,sustained_pct=None,
            p90_ratio=None,p90_pct=None,p90_conditions=dict(P90_CONDITIONS),exit_start_pct=None,
            p90_sample_count=0,p90_observed_s=0.,sample_count=0,valid_count=0,observed_s=0.,coverage=0.,reason_codes=[reason]),
        tc_observation=dict(setting=None,setting_changed=False,reason_codes=[reason]),
        handling_shadow=dict(state='OBSERVATION_ONLY',body_beta_peak_abs_deg=None,rear_peak_deg=None,exit_rear_slip_deg=None,
            mean_abs_yaw_radps=None,mean_abs_steering_rad=None,reason_codes=[reason]),
        conditions=dict(fuel=None,temp=None,compound=None,wet=None,entry_speed=None),
        reason_codes=[reason],learning_eligible=False,live_enabled=False)


def auxiliary_summary(trace, entry, apex, exit_pct, *, slip_trace=None, slip_summary=None):
    result=_empty('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED')
    if trace is None:return result
    if any(number(v) is None for v in (entry,apex,exit_pct)) or not 0<=entry<apex<exit_pct<=1:
        return _empty('CORNER_BOUNDS_INVALID')
    ids=np.flatnonzero(np.isfinite(trace.pct)&(trace.pct>=entry)&(trace.pct<=exit_pct))
    result.update(source='IRACING_IBT',car_path=trace.car_path,source_scope=trace.source_scope,setup=trace.setup,
                  bounds=[float(entry),float(apex),float(exit_pct)])
    if len(ids)<2:return result
    sl=slice(int(ids[0]),int(ids[-1])+1)
    t,p,k=trace.time_s[sl],trace.pct[sl],trace.kappa_ratio[sl].copy()
    dt,dp=np.diff(t),np.diff(p)
    reasons=set(trace.reasons)
    chronological=np.all(np.isfinite(t)) and np.all(dt>0) and np.all(np.isfinite(p)) and np.all(dp>=0)
    if not chronological or t[-1]-t[0]>MAX_WINDOW_S:return _empty('SOURCE_CLOCK_OR_WINDOW_INVALID')
    result.update(native_start_s=float(t[0]),native_end_s=float(t[-1]))
    gap=gap_limit(trace.nominal_hz)
    distance_gap=dp*trace.track_length_m>25.+1e-9
    if np.any(distance_gap):
        reasons.add('DISTANCE_GAP');k[np.flatnonzero(distance_gap)+1]=np.nan
    edges=(dt>0)&(dt<=gap+1e-9)&np.isfinite(k[:-1])&np.isfinite(k[1:])
    duration=float(t[-1]-t[0]);observed=float(np.sum(dt[edges]))
    full_bounds=bool(trace.pct[0]<=entry and trace.pct[-1]>=exit_pct)
    coverage=min(1.,observed/duration) if duration>0 else 0.
    if np.any(dt>gap+1e-9):reasons.add('TIME_GAP')
    if coverage<1.-1e-8 or not full_bounds:reasons.add('INCOMPLETE_COVERAGE')
    if np.any(~np.isfinite(k)):reasons.add('LOW_SPEED_OR_WHEEL_INPUT_INVALID')
    if not np.any(np.isfinite(k)):reasons.add('LONGITUDINAL_UNAVAILABLE')
    peak=float(np.max(k[np.isfinite(k)])) if np.any(np.isfinite(k)) else None
    sustained=sustained_peak(t,k,nominal_hz=trace.nominal_hz)
    rear=result['rear_longitudinal']
    rear.update(peak_ratio=peak,peak_pct=100*peak if peak is not None else None,
                sustained_ratio=sustained.value_deg if sustained else None,
                sustained_pct=100*sustained.value_deg if sustained else None,
                sample_count=len(t),valid_count=int(np.count_nonzero(np.isfinite(k))),
                observed_s=observed,coverage=coverage)
    def channel(key):return trace.channels.get(key,np.full(len(trace.time_s),np.nan))[sl]
    gas,brake,lat=channel('Throttle'),channel('Brake'),channel('LatAccel')
    pedals=np.isfinite(gas)&np.isfinite(brake)&(gas>=0)&(gas<=1)&(brake>=0)&(brake<=1)
    exit_start=None
    for a,b in continuous_runs(t,np.where((p>=apex)&pedals&(gas>=.2),gas,np.nan),max_gap=gap):
        if t[b-1]-t[a]>=.2-1e-9:exit_start=max(float(apex),float(p[a]));break
    rear['exit_start_pct']=exit_start
    selected=np.zeros(len(t),dtype=bool);p90_time=0.
    if exit_start is not None:
        eligible=(p>=exit_start)&pedals&(gas>.60)&(brake<.02)&np.isfinite(lat)&(np.abs(lat)>.5*9.80665)
        for a,b in continuous_runs(t,np.where(eligible,k,np.nan),max_gap=gap):
            if t[b-1]-t[a]>=.3-1e-9:
                selected[a:b]=True;p90_time+=float(t[b-1]-t[a])
    if np.any(selected):
        value=float(np.percentile(k[selected],90))
        rear.update(p90_ratio=value,p90_pct=100*value,p90_sample_count=int(np.sum(selected)),p90_observed_s=p90_time)
    else:reasons.add('SUSTAINED_EXIT_ACCELERATION_UNOBSERVED')
    setting=channel('dcTractionControl')
    known=np.all(np.isfinite(setting)) and np.all((setting>=0)&(setting<=100))
    changed=bool(known and np.ptp(setting)>1e-5)
    tc_reasons=[] if known and not changed else ['TC_SETTING_CHANGED' if changed else 'TC_SETTING_UNVERIFIED']
    result['tc_observation']=dict(setting=float(np.median(setting)) if known and not changed else None,
                                  setting_changed=changed,reason_codes=tc_reasons)
    for key,name in (('fuel','FuelLevel'),('temp','TrackTempCrew'),('compound','PlayerTireCompound'),('wet','TrackWetness')):
        values=channel(name)
        if np.all(np.isfinite(values)) and (key not in ('compound','wet') or np.ptp(values)<=1e-5):
            result['conditions'][key]=float(np.median(values))
    vx=channel('VelocityX')
    if np.isfinite(vx[0]) and 15<=vx[0]<=200:result['conditions']['entry_speed']=float(vx[0])
    shadow=result['handling_shadow'];shadow['reason_codes']=['HANDLING_SHADOW_ONLY','ORIGIN_AND_GEOMETRY_UNVERIFIED']
    for field,name in (('mean_abs_yaw_radps','YawRate'),('mean_abs_steering_rad','SteeringWheelAngle')):
        values=channel(name)
        if np.all(np.isfinite(values)):shadow[field]=float(np.mean(np.abs(values)))
    if slip_trace is not None and len(slip_trace.time_s)==len(trace.time_s) and np.array_equal(slip_trace.time_s,trace.time_s):
        beta=slip_trace.beta_deg[sl];finite=beta[np.isfinite(beta)]
        if len(finite):shadow['body_beta_peak_abs_deg']=float(np.max(np.abs(finite)))
    supplied=(slip_summary or {}).get('peak') or {}
    shadow['rear_peak_deg']=number(supplied.get('value_deg'))
    shadow['exit_rear_slip_deg']=number((((slip_summary or {}).get('phases') or {}).get('exit') or {}).get('value_deg'))
    rear['reason_codes']=sorted(reasons)
    result.update(quality='MODEL_ESTIMATE' if not reasons else 'PARTIAL' if peak is not None else 'UNAVAILABLE',
                  reason_codes=sorted(reasons|set(tc_reasons)))
    return result


def compare_auxiliary(reference,target):
    """Same-file/geometry/condition observations only; differences are not TC effects."""
    out=dict(version=VERSION,status='UNAVAILABLE',delta_p90_ratio=None,delta_p90_pct=None,
             delta_exit_rear_slip_deg=None,reference_tc=None,target_tc=None,causal=False,
             recommendation=None,reason_codes=[])
    if type(reference) is not dict or type(target) is not dict:
        out['reason_codes']=['REFERENCE_UNAVAILABLE'];return out
    reasons=[]
    for item in (reference,target):
        if (item.get('version')!=VERSION or item.get('source')!='IRACING_IBT'
                or item.get('car_path') not in RWD_CARS
                or not isinstance(item.get('source_scope'),str)
                or re.fullmatch('[0-9a-f]{64}',item['source_scope']) is None
                or any(type(item.get(key)) is not dict for key in
                       ('conditions','tc_observation','rear_longitudinal','handling_shadow'))):
            out['reason_codes']=['MEASUREMENT_CONTRACT_INVALID'];return out
        start,end=number(item.get('native_start_s')),number(item.get('native_end_s'))
        if start is None or end is None or not 0<=start<end<=1e12:reasons.append('OCCURRENCE_TIME_UNVERIFIED')
    if (reference.get('native_start_s')==target.get('native_start_s')
            and reference.get('native_end_s')==target.get('native_end_s')):reasons.append('SAME_OBSERVED_PASS')
    for key in ('version','source','source_scope','car_path','bounds','setup'):
        if reference.get(key) is None or reference.get(key)!=target.get(key):reasons.append('SOURCE_OR_SCOPE_MISMATCH')
    for name,tolerance in (('entry_speed',3.),('fuel',6.),('temp',3.),('compound',0.),('wet',0.)):
        a=number((reference.get('conditions') or {}).get(name));b=number((target.get('conditions') or {}).get(name))
        if a is None or b is None or abs(a-b)>tolerance:reasons.append('CONDITIONS_UNVERIFIED_OR_CHANGED')
    for label,item in (('reference_tc',reference),('target_tc',target)):
        out[label]=number((item.get('tc_observation') or {}).get('setting'))
        if out[label] is None:reasons.append('TC_SETTING_UNVERIFIED_OR_CHANGED')
    a,b=reference.get('rear_longitudinal') or {},target.get('rear_longitudinal') or {}
    if a.get('method')!=METHOD or b.get('method')!=METHOD or a.get('p90_conditions')!=P90_CONDITIONS or b.get('p90_conditions')!=P90_CONDITIONS:
        reasons.append('MEASUREMENT_POLICY_MISMATCH')
    if any(number(item.get('coverage')) is None or item['coverage']<1.-1e-8 for item in (a,b)):
        reasons.append('INCOMPLETE_COVERAGE')
    av,bv=number(a.get('p90_ratio')),number(b.get('p90_ratio'))
    if av is None or bv is None:reasons.append('SUSTAINED_EXIT_ACCELERATION_UNOBSERVED')
    if not reasons:
        out.update(status='OBSERVATION_ONLY',delta_p90_ratio=bv-av,delta_p90_pct=100*(bv-av))
        av=number((reference.get('handling_shadow') or {}).get('exit_rear_slip_deg'))
        bv=number((target.get('handling_shadow') or {}).get('exit_rear_slip_deg'))
        if av is not None and bv is not None:out['delta_exit_rear_slip_deg']=bv-av
    out['reason_codes']=sorted(set(reasons+['TRAFFIC_TYRES_AND_INPUTS_NOT_CONTROLLED','NO_CAUSAL_TC_EFFECT']))
    return out
