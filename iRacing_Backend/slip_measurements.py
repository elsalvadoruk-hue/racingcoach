"""Bounded, posthoc native input measurements shared by LIVE and IBT.

The caller supplies verified SI channels on one native clock. This module does
not establish origin, geometry, traffic, lap validity or coaching eligibility.
Do not merge rows from another VERSION into the same source/calibration model.
"""
from __future__ import annotations

import numpy as np

from corner_events import RawLap,driver_input_lap
from coaching_evidence import basis
from slip_angle import gap_limit, number, stable_direction, vector
from body_settling import measure_settling

VERSION = 'slip_native_measurements_v4'
TURNIN_METHOD = 'relative_peak50_v1'
STABILITY_METHOD = 'driving_stability_v2'
MAX_SAMPLES = 216_000
MAX_BYTES = 32 * 1024 * 1024
MAX_WINDOW_S = 100.
TURNIN_HOLD_S = .15
PEDAL_ENDPOINT_TOLERANCE = float(np.finfo(np.float32).eps)
SHOCK_CHANNELS = ('LFshockDefl', 'RFshockDefl', 'LRshockDefl', 'RRshockDefl')
CHANNELS = ('SteeringWheelAngle', 'YawRate', 'Brake', 'Throttle', 'VertAccel',
            'PitchRate', 'RollRate', *SHOCK_CHANNELS)
PEDAL_METRICS = ('brake_release_m', 'brake_release_rate_per_s',
                 'throttle_start_m', 'throttle_ramp_per_s')
METRICS = ('brake_at_turnin', 'corrections', 'relifts', 'settling_s', *PEDAL_METRICS)
_INVALID = object()


def _result():
    return dict(version=VERSION, turnin_method=TURNIN_METHOD,
                stability_method=STABILITY_METHOD, metrics=dict.fromkeys(METRICS),
                turnin=None, metric_reasons={key: [] for key in METRICS}, reason_codes=[],
                body_motion=dict(method='vertical_response_v1',angular_state='not_observed'),
                pedal_method='processed_only_v1',measurement_basis=None)


def _reject(result, keys, reason):
    for key in keys:
        if reason not in result['metric_reasons'][key]:
            result['metric_reasons'][key].append(reason)
    if reason not in result['reason_codes']:
        result['reason_codes'].append(reason)


def _column(value):
    # Check dimensions/count before conversion; no unbounded object/text parser.
    if not isinstance(value, (np.ndarray, list, tuple)) or len(value) > MAX_SAMPLES:
        raise ValueError('INPUT_LIMIT')
    array = vector(value)
    if array.nbytes > MAX_BYTES:
        raise ValueError('INPUT_LIMIT')
    return array


def _span(clock, pct, low, high, tick, length):
    inside = np.flatnonzero(np.isfinite(pct) & (pct >= low) & (pct <= high))
    if not len(inside):
        return None, 'WINDOW_INCOMPLETE'
    left, right = int(inside[0]), int(inside[-1])
    if pct[left] > low:
        left -= 1
    if pct[right] < high:
        right += 1
    if left < 0 or right >= len(pct) or right <= left:
        return None, 'WINDOW_INCOMPLETE'
    selected = slice(left, right + 1)
    t, p = clock[selected], pct[selected]
    if not np.all(np.isfinite(t)) or not np.all(np.isfinite(p)):
        return None, 'SOURCE_NONFINITE'
    if p[0] > low or p[-1] < high:
        return None, 'WINDOW_INCOMPLETE'
    dt, dp = np.diff(t), np.diff(p)
    if (np.any(dt <= 0) or np.any(dt > gap_limit(1./tick) + 1e-9)
            or np.any(dp < 0) or np.any(dp*length > 25. + 1e-9)):
        return None, 'SOURCE_GAP_OR_REWIND'
    if t[-1]-t[0] > MAX_WINDOW_S or t[0] < 0 or t[-1] > 1e12:
        return None, 'WINDOW_LIMIT'
    return selected, None


def _signal(channels, key, selected, *, pedal=False):
    samples = channels.get(key)
    if samples is _INVALID:
        return None, key.upper() + '_INVALID'
    if samples is None:
        return None, key.upper() + '_MISSING'
    value = samples[selected]
    if not np.all(np.isfinite(value)) or np.any(np.abs(value) > 1e6):
        return None, key.upper() + '_INVALID'
    if pedal:
        # iRacing float32 pedals can round just outside their [0, 1] domain.
        # Only one float32 unit at full scale is accepted, never % rescaling
        # or repair of larger/nonfinite inputs. clip returns a separate array.
        if (np.any(value < -PEDAL_ENDPOINT_TOLERANCE)
                or np.any(value > 1+PEDAL_ENDPOINT_TOLERANCE)):
            return None, key.upper() + '_INVALID'
        value = np.clip(value, 0., 1.)
    return value, None


def _turnin(clock, pct, channels, selected, corner, tick, low):
    steer, reason = _signal(channels, 'SteeringWheelAngle', selected)
    if reason:
        return None, reason
    yaw, reason = _signal(channels, 'YawRate', selected)
    if reason:
        return None, reason
    t, p = clock[selected], pct[selected]
    inside = (p >= corner['entry_pct']) & (p <= corner['exit_pct'])
    if not np.any(inside):
        return None, 'TURNIN_WINDOW_INCOMPLETE'
    if np.max(np.abs(steer[inside])) <= 1e-9:
        return None, 'TURNIN_ZERO_STEERING'
    directions = stable_direction(t, yaw, nominal_hz=1./tick)
    observed = set(directions[inside].tolist()) - {0}
    if len(observed) != 1:
        return None, 'TURNIN_DIRECTION_CHANGED' if observed else 'TURNIN_DIRECTION_UNKNOWN'
    direction = int(next(iter(observed)))
    aligned = direction * steer
    peak = float(np.max(aligned[inside]))
    if peak <= 1e-9:
        return None, 'TURNIN_COUNTERSTEER'
    threshold = .5*peak
    # Large opposite steering makes the single relative-peak definition ambiguous.
    if np.any(aligned < -threshold):
        return None, 'TURNIN_COUNTERSTEER'
    if np.interp(low, p, aligned) >= threshold:
        return None, 'TURNIN_ALREADY_STEERING'
    crossings = np.flatnonzero((aligned[:-1] < threshold) & (aligned[1:] >= threshold))
    for i in crossings:
        frac = (threshold-aligned[i])/(aligned[i+1]-aligned[i])
        stamp = float(t[i] + frac*(t[i+1]-t[i]))
        position = float(p[i] + frac*(p[i+1]-p[i]))
        if position < low or position > corner['apex_pct']:
            continue
        finish = stamp+TURNIN_HOLD_S
        if finish > t[-1]+1e-9:
            continue
        end = int(np.searchsorted(t, finish, side='left'))
        if (np.all(aligned[i+1:end] >= threshold)
                and np.interp(finish, t, aligned) >= threshold-1e-12):
            return dict(time_s=stamp, pct=position, threshold_rad=threshold,
                        peak_rad=peak, direction=direction,
                        time_error_s=float(t[i+1]-t[i]), posthoc=True), None
    return None, 'TURNIN_NOT_SUSTAINED'


def _crossings(t, p, values, threshold, rising, *, hold=.15):
    """Native interpolated crossings with observed, not assumed, hold time."""
    signed = values if rising else -values
    level = threshold if rising else -threshold
    indices = np.flatnonzero((signed[:-1] < level) & (signed[1:] >= level))
    result = []
    for index in indices:
        fraction = (level-signed[index])/(signed[index+1]-signed[index])
        stamp = float(t[index]+fraction*(t[index+1]-t[index]))
        position = float(p[index]+fraction*(p[index+1]-p[index]))
        finish = stamp+hold
        if finish > t[-1]+1e-9:
            continue
        end = int(np.searchsorted(t, finish, side='left'))
        if (np.all(signed[index+1:end] >= level-1e-12)
                and np.interp(finish, t, signed) >= level-1e-12):
            result.append((stamp, position, int(index)))
    return result


def _pedals(result, clock, pct, channels, selected, corner, length):
    """First-corner inputs, even when the result window covers a chain.

    Release is the last observed <=5% crossing, held 150 ms, before corner
    exit. Its rate is the descending 80%->20% interval of the observed braking
    peak, in pedal fraction/native second. Throttle onset is the first 20%
    crossing between entry and exit held 150 ms; ramp is 20%->80% per native
    second, with no >=5 percentage-point reversal. Missing crossings stay null.
    All release/start positions are relative to entry/apex respectively.
    """
    t, p = clock[selected], pct[selected]
    brake, reason = _signal(channels, 'Brake', selected, pedal=True)
    if reason:
        _reject(result, PEDAL_METRICS[:2], reason)
    else:
        releases = []
        for item in _crossings(t,p,brake,.05,False):
            if item[1] > corner['exit_pct']:
                continue
            # A stronger previous braking pulse belongs to its own episode.
            # It cannot set the rate for a later, weaker reapplication.
            prior_low = np.flatnonzero(brake[:item[2]+1] <= .05)
            start = int(prior_low[-1])+1 if len(prior_low) else 0
            if start <= item[2] and np.max(brake[start:item[2]+1]) >= .08:
                releases.append((*item, start))
        if not releases:
            _reject(result, PEDAL_METRICS[:2], 'BRAKE_RELEASE_NOT_OBSERVED')
        else:
            released, position, index, start = releases[-1]
            result['metrics']['brake_release_m'] = float((position-corner['entry_pct'])*length)
            peak = float(np.max(brake[start:index+1]))
            peak_index = start+int(np.flatnonzero(brake[start:index+1] == peak)[-1])
            upper = [item for item in _crossings(t,p,brake,.8*peak,False,hold=0.)
                     if t[peak_index] <= item[0] < released]
            # For peaks below 25%, twenty percent of that peak is below the
            # 5% release threshold. Its real crossing can follow the release.
            # Stop at the first new application, never borrow its later fall.
            reapplied = np.flatnonzero((t > released) & (brake > .05))
            episode_end = float(t[reapplied[0]]) if len(reapplied) else float(t[-1])+1e-9
            lower = [item for item in _crossings(t,p,brake,.2*peak,False,hold=0.)
                     if t[peak_index] <= item[0] < episode_end and item[1] <= corner['exit_pct']]
            if upper and lower and lower[-1][0] > upper[0][0]:
                a, b = upper[0], lower[-1]
                segment = brake[a[2]:b[2]+2]
                if np.max(segment-np.minimum.accumulate(segment)) <= .02+1e-12:
                    result['metrics']['brake_release_rate_per_s'] = float(.6*peak/(b[0]-a[0]))
            if result['metrics']['brake_release_rate_per_s'] is None:
                _reject(result, ('brake_release_rate_per_s',), 'BRAKE_RELEASE_RATE_UNOBSERVED')
    throttle, reason = _signal(channels, 'Throttle', selected, pedal=True)
    if reason:
        _reject(result, PEDAL_METRICS[2:], reason)
    else:
        onsets = [item for item in _crossings(t,p,throttle,.2,True)
                  if corner['entry_pct'] <= item[1] <= corner['exit_pct']]
        if not onsets:
            _reject(result, PEDAL_METRICS[2:], 'THROTTLE_START_NOT_OBSERVED')
        else:
            onset, position, index = onsets[0]
            result['metrics']['throttle_start_m'] = float((position-corner['apex_pct'])*length)
            high = [item for item in _crossings(t,p,throttle,.8,True)
                    if item[0] > onset and item[1] <= corner['exit_pct']]
            if high:
                end = high[0]
                segment = throttle[index:end[2]+2]
                # A re-lift does not masquerade as a deliberately gentle ramp.
                if np.max(np.maximum.accumulate(segment)-segment) < .05:
                    result['metrics']['throttle_ramp_per_s'] = float(.6/(end[0]-onset))
            if result['metrics']['throttle_ramp_per_s'] is None:
                _reject(result, ('throttle_ramp_per_s',), 'THROTTLE_RAMP_UNOBSERVED')


def measure_inputs(raw, corner, window):
    """Return nullable scalars/reasons only, without mutation or eligibility flags.

    Turn-in uses direction-aligned corner peak, the preceding fixed result-window
    start through corner exit, and an observed rising crossing held for 0.15 s.
    Its timestamp is interpolated on native SessionTime, never a wall clock.

    Corrections and relifts reproduce driving_observations.observation's 0.15 s
    steering grid / 0.025 rad reversal threshold and 0.1 s throttle grid /
    0.15 drop + 0.05 recovery policy. These counts alone do not certify stability.
    Settling preserves 1 m/s² quiet, 0.2 s delay, 0.3 s hold with >=0.002 m
    suspension travel. Verified pitch/roll ringing may postpone recovery;
    absent axes retain the existing measurement, incomplete evidence cannot.
    """
    result = _result()
    try:
        if not isinstance(raw, RawLap) or raw.source not in ('NATIVE', 'IRACING_LIVE', 'LMU_PYTHON'):
            raise ValueError('NATIVE_SOURCE_REQUIRED')
        if type(corner) is not dict or type(window) is not dict:
            raise ValueError('WINDOW_INVALID')
        c = {key: number(corner.get(key)) for key in ('entry_pct', 'apex_pct', 'exit_pct')}
        low, high = number(window.get('start_pct')), number(window.get('end_pct'))
        if (any(value is None for value in (*c.values(), low, high))
                or not 0 <= low <= c['entry_pct'] < c['apex_pct'] < c['exit_pct'] <= high <= 1):
            raise ValueError('WINDOW_INVALID')
        tick, length = number(raw.tick_s), number(raw.track_length_m)
        if tick is None or not .001 <= tick <= .1 or length is None or not 0 < length < 1e6:
            raise ValueError('SOURCE_INVALID')
        clock, pct = _column(raw.time_s), _column(raw.pct)
        if len(clock) != len(pct) or len(clock) < 2 or type(raw.channels) is not dict:
            raise ValueError('SOURCE_INVALID')
        intended,pedal=driver_input_lap(raw)
        body_method=('driving_stability_v2' if any(name in raw.channels for name in ('PitchRate','RollRate'))
                     else 'driving_stability_v1')
        result['pedal_method']=pedal['method']
        result['measurement_basis']=basis(pedal['method'],body_method)
        channels = {}
        used_bytes = clock.nbytes+pct.nbytes
        invalid = set()
        for key in CHANNELS:
            if key not in raw.channels:
                continue
            try:
                values = _column(intended.channels[key] if key=='Throttle' else raw.channels[key])
                if len(values) != len(clock):
                    raise ValueError('SOURCE_INVALID')
                used_bytes += values.nbytes
                if used_bytes > MAX_BYTES:
                    raise ValueError('INPUT_LIMIT')
                channels[key] = values
            except (ValueError, TypeError, OverflowError):
                invalid.add(key)
        # Invalid optional channels must not take down independent measurements.
        for key in invalid:
            channels[key] = _INVALID
        turn_span, reason = _span(clock, pct, low, c['exit_pct'], tick, length)
        if reason:
            _reject(result, ('brake_at_turnin', *PEDAL_METRICS), reason)
        else:
            _pedals(result, clock, pct, channels, turn_span, c, length)
            turnin, reason = _turnin(clock, pct, channels, turn_span, c, tick, low)
            result['turnin'] = turnin
            if reason:
                _reject(result, ('brake_at_turnin',), reason)
            else:
                brake, reason = _signal(channels, 'Brake', turn_span, pedal=True)
                if reason:
                    _reject(result, ('brake_at_turnin',), reason)
                else:
                    result['metrics']['brake_at_turnin'] = float(np.interp(
                        turnin['time_s'], clock[turn_span], brake))
        span, reason = _span(clock, pct, low, high, tick, length)
        if reason:
            _reject(result, ('corrections', 'relifts', 'settling_s'), reason)
            return result
        t, p = clock[span], pct[span]
        steer, reason = _signal(channels, 'SteeringWheelAngle', span)
        if reason:
            _reject(result, ('corrections',), reason)
        else:
            smooth = np.interp(np.arange(t[0], t[-1], .15), t, steer)
            changes = np.diff(smooth)
            significant = changes[np.abs(changes) > .025]
            result['metrics']['corrections'] = int(np.sum(significant[1:]*significant[:-1] < 0))
        throttle, reason = _signal(channels, 'Throttle', span, pedal=True)
        if reason:
            _reject(result, ('relifts',), reason)
        else:
            grid = np.arange(t[0], t[-1], .1)
            pedal, distance = np.interp(grid, t, throttle), np.interp(grid, t, p)
            lifted, peak_pedal, relifts = False, 0., 0
            for value, position in zip(pedal, distance):
                if position < c['apex_pct']:
                    continue
                peak_pedal = max(peak_pedal, value)
                if not lifted and peak_pedal-value >= .15:
                    relifts += 1
                    lifted = True
                elif lifted and value >= peak_pedal-.05:
                    lifted = False
            result['metrics']['relifts'] = relifts
        vert, reason = _signal(channels, 'VertAccel', span)
        shocks = [_signal(channels, key, span)[0] for key in SHOCK_CHANNELS]
        def optional_rate(key):
            value=channels.get(key)
            return value[span] if isinstance(value,np.ndarray) else value
        recovered=measure_settling(t,vert,shocks,pitch_rate=optional_rate('PitchRate'),
                                  roll_rate=optional_rate('RollRate'),tick_s=tick)
        result['body_motion']={key:recovered[key] for key in ('method','angular_state')}
        if reason:
            _reject(result, ('settling_s',), reason)
        else:
            result['metrics']['settling_s']=recovered['settling_s']
            for code in recovered['reason_codes']:_reject(result,('settling_s',),code)
        return result
    except (ValueError, TypeError, OverflowError, IndexError, AttributeError) as exc:
        reason = str(exc) if str(exc) in {'NATIVE_SOURCE_REQUIRED', 'WINDOW_INVALID',
            'SOURCE_INVALID', 'INPUT_LIMIT'} else 'MEASUREMENT_INPUT_INVALID'
        failed = _result()
        _reject(failed, METRICS, reason)
        return failed
