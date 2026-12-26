"""Observation-only personal peak bands; these never produce an input command."""
from __future__ import annotations
import math
import numpy as np
from slip_angle import number

VERSION = 'slip_observational_band_v1'


def comparable(target, candidate, *, fuel_limit=6.):
    if target.get('scope') != candidate.get('scope') or not target.get('scope'):
        return False
    if target.get('lap') == candidate.get('lap') or candidate.get('eligible') is not True:
        return False
    for key, tolerance in (('fuel', fuel_limit), ('temp', 3.), ('compound', 0.), ('wet', 0.), ('entry_speed', 3.)):
        a, b = number(target.get(key)), number(candidate.get(key))
        if a is None or b is None or abs(a-b) > tolerance:
            return False
    a, b = target.get('controls'), candidate.get('controls')
    if not a or not b or set(a) != set(b):
        return False
    return all(number(a[key]) is not None and number(b[key]) is not None and abs(a[key]-b[key]) <= 1e-5 for key in a)


def personal_band(target, passes):
    result = dict(version=VERSION, status='unavailable', evidence='OBSERVATIONAL',
                  sample_count=0, fast_count=0, coaching_eligible=False,
                  reason_codes=['REFERENCE_LEARNING'], low_deg=None, high_deg=None, delta_s=None)
    if target.get('eligible') is not True or number(target.get('peak_deg')) is None:
        result['reason_codes'] = ['INCOMPLETE_COVERAGE']
        return result
    # Physical pass ID, not a filename/import timestamp. No current or future lap.
    unique = {}
    for row in passes:
        if (row.get('id') and number(row.get('ordinal')) is not None and number(target.get('ordinal')) is not None
                and row['ordinal'] < target['ordinal'] and comparable(target, row)
                and all(number(row.get(k)) is not None for k in ('peak_deg', 'time_s', 'end_speed'))
                and row['time_s'] > 0):
            unique.setdefault(row['id'], row)
    rows = sorted(unique.values(), key=lambda row: row['ordinal'])[-120:]
    result['sample_count'] = len(rows)
    if len(rows) < 8:
        # An uninterrupted burn can support an angle distribution, never a speed/time comparison.
        observations = []
        last = target
        for row in sorted((r for r in passes if r.get('id') and number(r.get('ordinal')) is not None
                           and number(target.get('ordinal')) is not None and r['ordinal'] < target['ordinal']),
                          key=lambda r:r['ordinal'], reverse=True):
            if (not comparable(target, row, fuel_limit=float('inf')) or number(row.get('peak_deg')) is None
                    or number(last.get('lap')) is None or row.get('lap') != last['lap']-1
                    or not 0 <= row['fuel']-last['fuel'] <= 8 or row['id']==target.get('id')):
                break
            observations.append(row)
            last = row
            if len(observations) == 120:
                break
        if (len(observations) >= 8 and last['fuel']-target['fuel'] > 6
                and len({r['id'] for r in observations}) == len(observations)):
            low, high = map(float, np.percentile([r['peak_deg'] for r in observations], [25, 75]))
            result.update(sample_count=len(observations), low_deg=low, high_deg=high, tolerance_deg=.5,
                          status='above' if target['peak_deg']>high+.5 else 'below' if target['peak_deg']<low-.5 else 'within',
                          reason_codes=['FUEL_CHANGED','OBSERVATION_ONLY','TRAFFIC_UNKNOWN'],
                          support_ids=[r['id'] for r in observations])
        return result
    # Missing stability information keeps the band observational; never zero-fill it.
    stability = all(all(number(row.get(key)) is not None for key in ('corrections', 'relifts', 'settling_s')) for row in rows)
    med_speed = float(np.median([row['end_speed'] for row in rows]))
    filtered = [row for row in rows if row['end_speed'] >= med_speed-.5]
    if stability:
        for key, tolerance in (('corrections', 1), ('relifts', 1), ('settling_s', .3)):
            center = float(np.median([row[key] for row in rows]))
            filtered = [row for row in filtered if row[key] <= center+tolerance]
    result['sample_count'] = len(filtered)
    if len(filtered) < 8:
        return result
    fast = sorted(filtered, key=lambda row: (row['time_s'], row['ordinal']))[:max(3, math.ceil(.25*len(filtered)))]
    low, high = (float(value) for value in np.percentile([row['peak_deg'] for row in fast], [25, 75]))
    value = target['peak_deg']
    result.update(status='above' if value > high+.5 else 'below' if value < low-.5 else 'within',
                  low_deg=low, high_deg=high, tolerance_deg=.5, fast_count=len(fast),
                  reference_time_s=float(np.median([row['time_s'] for row in fast])),
                  reason_codes=['TRAFFIC_UNKNOWN', 'ACTION_UNCONFIRMED']+([] if stability else ['STABILITY_UNCONFIRMED']),
                  support_ids=[row['id'] for row in fast], outcome_window=target.get('outcome_window'))
    # Only selected reference outcomes define frequency qualification. Missing
    # errors/stability stay missing; a peak band alone cannot reduce coaching.
    keys = ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s')
    result['reference_metrics'] = {
        key: (float(max(row[key] for row in fast)) if key == 'time_error_s'
              else float(np.median([row[key] for row in fast])))
        if all(number(row.get(key)) is not None for row in fast) else None for key in keys}
    if number(target.get('time_s')) is not None:
        result['delta_s'] = target['time_s']-result['reference_time_s']
        if result['status'] != 'within' and result['delta_s'] < 0:
            result['reference_review_needed'] = True
    return result
