"""Conservative recovery of an observed impact on one verified native clock.

Rotation is supporting evidence, never a new impact detector or a suspension
setting diagnosis. Constant angular motion and one smooth cornering excursion
are not ringing. Missing axes do not become measured zero rotation.
"""
from __future__ import annotations

import numpy as np

VERSION='body_settling_v1'
RATE_EXCURSION_RADPS=.035
QUIET_HOLD_S=.3
PEAK_DELAY_S=.2
IMPACT_ANGULAR_ONSET_S=.8
BODY_RATE_SMOOTH_S=.1
MAX_SAMPLES=216_000


def _array(value, count=None):
    if not isinstance(value,(list,tuple,np.ndarray)) or len(value)>MAX_SAMPLES:
        return None
    array=np.asarray(value)
    if (array.ndim!=1 or array.dtype.kind not in 'fiu' or not len(array)
            or count is not None and len(array)!=count):
        return None
    array=array.astype(float,copy=False)
    if not np.all(np.isfinite(array)) or np.any(np.abs(array)>1e6):return None
    return array


def _turns(values, first):
    """Hysteretic rate reversals, not native tick-to-tick vibration.

    The excursion is a detector deadband in rad/s, not an optimal vehicle
    angle or tuned setup threshold. At least two reversals are required so
    a monotone grade transition or single smooth roll-in is not instability.
    """
    anchor=extreme=float(values[first]);at=first;direction=0;turns=[]
    for i in range(first+1,len(values)):
        value=float(values[i])
        if direction==0:
            if abs(value-anchor)>=RATE_EXCURSION_RADPS:
                direction=1 if value>anchor else -1;extreme=value;at=i
        elif direction>0:
            if value>=extreme:extreme=value;at=i
            elif extreme-value>=RATE_EXCURSION_RADPS:
                turns.append(at);direction=-1;extreme=value;at=i
        else:
            if value<=extreme:extreme=value;at=i
            elif value-extreme>=RATE_EXCURSION_RADPS:
                turns.append(at);direction=1;extreme=value;at=i
    return turns


def _quiet_rotation(clock, values, left, right):
    """Remove a local affine trend, preserving residual curved/oscillatory motion."""
    t=clock[left:right]-clock[left]
    y=values[left:right]
    if len(t)<3 or t[-1]<QUIET_HOLD_S-1e-9:return False
    center=t-float(np.mean(t));dy=y-float(np.mean(y))
    denominator=float(np.dot(center,center))
    if denominator<=0:return False
    residual=dy-center*float(np.dot(center,dy)/denominator)
    return bool(np.ptp(residual)<RATE_EXCURSION_RADPS)


def _body_rate(values, tick):
    """100 ms native mean: short high-frequency vibration is not body ringing."""
    count=max(1,int(round(BODY_RATE_SMOOTH_S/tick)))
    left=(count-1)//2;right=count-1-left
    padded=np.pad(values,(left,right),mode='edge')
    return np.convolve(padded,np.full(count,1./count),mode='valid')


def measure_settling(clock, vertical, shocks, *, pitch_rate=None, roll_rate=None, tick_s=None):
    """Return the existing nullable settling_s, with angular quality evidence.

    Caller supplies independently unit-verified SI arrays. No interpolation
    across gaps, timestamps from another source, I/O or eligibility promotion.
    Both missing angular axes preserve the pre-existing vertical measurement.
    An incomplete/nonfinite observed pair is unavailable, not that fallback.
    """
    paired=pitch_rate is not None or roll_rate is not None
    result=dict(version=VERSION,settling_s=None,reason_codes=[],
                method='vertical_angular_ringing_v1' if paired else 'vertical_response_v1',
                angular_state='unavailable' if paired else 'not_observed',angular_ringing=False)
    def reject(reason):
        result['reason_codes'].append(reason);return result
    try:
        t=_array(clock)
        if t is None or len(t)<3:return reject('BODY_SOURCE_INVALID')
        delta=np.diff(t)
        tick=(float(np.median(delta)) if tick_s is None else tick_s)
        if (type(tick) not in (float,int) or not np.isfinite(tick) or not .001<=tick<=.1
                or t[0]<0 or t[-1]-t[0]>100 or np.any(delta<=0)
                or np.any(delta>min(.1,1.5*tick)+1e-9)):
            return reject('BODY_SOURCE_GAP_OR_REWIND')
        v=_array(vertical,len(t))
        if v is None:return reject('VERTACCEL_INVALID')
        rates=[]
        if paired:
            if pitch_rate is None or roll_rate is None:
                return reject('BODY_RATE_PAIR_INCOMPLETE')
            rates=[_array(value,len(t)) for value in (pitch_rate,roll_rate)]
            if any(value is None for value in rates):return reject('BODY_RATE_INVALID')
            rates=[_body_rate(value,tick) for value in rates]
        # Rates can exist on a quiet normal corner with no measured impact.
        # No impact means the impact-recovery metric was not observed, not
        # evidence that ordinary cornering failed to settle.
        result['angular_state']='not_observed'
        suspension=[_array(value,len(t)) for value in shocks]
        if not any(value is not None and np.ptp(value)>=.002 for value in suspension):
            return reject('SUSPENSION_RESPONSE_UNOBSERVED')
        deviation=np.abs(v-float(np.median(v)));peak=int(np.argmax(deviation))
        if deviation[peak]<1.:return reject('BODY_DISTURBANCE_UNOBSERVED')
        angular_ringing=False;last_associated_turn=peak
        if paired:
            # Tie angular evidence to this impact's immediate response. A
            # later turn-in or second kerb cannot retroactively extend it.
            finish=min(len(t),int(np.searchsorted(t,t[peak]+IMPACT_ANGULAR_ONSET_S))+1)
            turns=[_turns(value[:finish],peak) for value in rates]
            associated=[items[-1] for items in turns if len(items)>=2]
            angular_ringing=bool(associated)
            if associated:last_associated_turn=max(associated)
        result['angular_ringing']=angular_ringing
        quiet=deviation<1.;failures=np.r_[0,np.cumsum(~quiet)]
        for i in range(peak+1,len(t)):
            if t[i]<t[peak]+PEAK_DELAY_S or t[-1]-t[i]<QUIET_HOLD_S:continue
            right=min(len(t),int(np.searchsorted(t,t[i]+QUIET_HOLD_S))+1)
            if failures[right]!=failures[i]:continue
            if angular_ringing and (i<last_associated_turn or
                    not all(_quiet_rotation(t,value,i,right) for value in rates)):
                continue
            result['settling_s']=float(t[i]-t[peak])
            if paired:result['angular_state']='settled'
            return result
        if paired:result['angular_state']='unsettled'
        return reject('ANGULAR_SETTLING_NOT_OBSERVED' if angular_ringing else 'SETTLING_NOT_OBSERVED')
    except (TypeError,ValueError,OverflowError,IndexError):
        return reject('BODY_SOURCE_INVALID')
