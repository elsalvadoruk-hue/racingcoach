"""Frozen discovery/validation protocols for turn-in brake and entry speed.

This evaluates associations only. It never enables live coaching. Existing
driving_learning FEATURES and their matching/selection remain unchanged.
"""
from __future__ import annotations

from copy import deepcopy
from collections import Counter
from statistics import median
from slip_history import RETENTION_S, clean_pass, digest, finite, group_key, _HASH

VERSION = 'slip_action_protocol_v1'
ENTRY_VERSION = 'slip_entry_speed_protocol_v1'
FEATURES = ('brake_at_turnin', 'entry_speed')
MIN_CONTRAST = .05
ENTRY_CONTRAST = 2.  # Same independently chosen contrast as driving_learning.
STATES = {'CANDIDATE', 'CONFIRMED', 'INCONCLUSIVE', 'STALE'}


def trial_feature(value):
    return 'entry_speed' if value.get('version') == ENTRY_VERSION else 'brake_at_turnin'


def action_group(row, feature='brake_at_turnin'):
    base = group_key(row)
    return digest([ENTRY_VERSION, base]) if feature == 'entry_speed' else base


def clean_trial(value):
    if (not isinstance(value, dict) or value.get('version') not in (VERSION, ENTRY_VERSION)
            or value.get('state') not in STATES):
        return None
    if any(not isinstance(value.get(k), str) or not _HASH.fullmatch(value[k]) for k in ('group', 'id')):
        return None
    if type(value.get('preferred_low')) is not bool:
        return None
    result = {k: value[k] for k in ('version', 'state', 'group', 'id', 'preferred_low')}
    maximum = 200 if value['version'] == ENTRY_VERSION else 1
    for key, lo, hi in (('split', 0, maximum), ('margin_s', .04, 120), ('cutoff_s', 0, 1e12)):
        v = finite(value.get(key))
        if v is None or not lo <= v <= hi:
            return None
        result[key] = v
    for key in ('discovery_ids', 'validation_ids'):
        ids = value.get(key)
        if (not isinstance(ids, list) or len(ids) > 120
                or any(not isinstance(v, str) or not _HASH.fullmatch(v) for v in ids)
                or len(set(ids)) != len(ids)):
            return None
        result[key] = list(ids)
    if len(result['discovery_ids']) != 4 or len(result['validation_ids']) not in (0, 4):
        return None
    if set(result['discovery_ids']) & set(result['validation_ids']):
        return None
    if result['id'] != digest([result['version'], result['discovery_ids'], result['split'],
                               result['preferred_low'], result['margin_s']]):
        return None
    if result['state'] in ('CONFIRMED', 'INCONCLUSIVE') and len(result['validation_ids']) < 4:
        return None
    if result['state'] == 'CANDIDATE' and result['validation_ids']:
        return None
    return result


def ineligibility(row, now):
    reasons = []
    if row['validity'] != 'VALID':
        reasons.append('INVALID_LAP' if row['validity'] == 'INVALID' else 'LAP_PROVISIONAL')
    for key, code in (('source_verified', 'COORDINATE_UNVERIFIED'), ('origin_verified', 'ORIGIN_UNVERIFIED'),
                      ('geometry_verified', 'GEOMETRY_UNKNOWN'), ('full_window', 'INCOMPLETE_COVERAGE'),
                      ('solo', 'TRAFFIC_UNKNOWN'), ('undamaged', 'DAMAGE_UNCONFIRMED'),
                      ('inputs_isolated', 'INPUTS_CONFOUNDED'), ('trajectory_verified', 'TRAJECTORY_UNCONFIRMED')):
        if not row['checks'][key]:
            reasons.append(code)
    if any(row['metrics'].get(k) is None for k in ('time_s', 'time_error_s', 'end_speed', 'corrections',
              'relifts', 'settling_s', 'entry_speed', 'brake_at_turnin', 'peak_deg')):
        reasons.append('MEASUREMENTS_MISSING')
    if any(v is None for v in row['conditions'].values()) or all(v is None for v in row['controls'].values()):
        reasons.append('CONDITIONS_MISSING')
    if not 0 <= now-row['end_s'] <= RETENTION_S:
        reasons.append('MODEL_STALE')
    return reasons


def matched(a, b, *, feature='brake_at_turnin'):
    if group_key(a) != group_key(b) or (a['session'], a['lap']) == (b['session'], b['lap']):
        return False
    if a['session'] != b['session'] and (not a['setup'] or a['setup'] != b['setup']):
        return False
    if a['setup'] != b['setup']:
        return False
    for key, tolerance in (('fuel', 6), ('temp', 3), ('compound', 0), ('wet', 0)):
        x, y = a['conditions'][key], b['conditions'][key]
        if x is None or y is None or abs(x-y) > tolerance:
            return False
    known = [k for k in a['controls'] if a['controls'][k] is not None]
    if not known or any((a['controls'][k] is None) != (b['controls'][k] is None) for k in a['controls']):
        return False
    if any(abs(a['controls'][k]-b['controls'][k]) > 1e-5 for k in known):
        return False
    return feature == 'entry_speed' or abs(a['metrics']['entry_speed']-b['metrics']['entry_speed']) <= 3


def pairs(rows, split, *, feature='brake_at_turnin'):
    contrast = ENTRY_CONTRAST if feature == 'entry_speed' else MIN_CONTRAST
    low = [r for r in rows if r['metrics'][feature] <= split-contrast/2]
    high = [r for r in rows if r['metrics'][feature] >= split+contrast/2]
    used, result = set(), []
    for a in low:
        lap = (a['session'], a['lap'])
        if lap in used:
            continue
        options = [b for b in high if (b['session'], b['lap']) not in used and matched(a, b, feature=feature)]
        if not options:
            continue
        b = min(options, key=lambda r: (abs(a['conditions']['fuel']-r['conditions']['fuel']),
                                        abs(a['start_s']-r['start_s']), r['id']))
        used.update((lap, (b['session'], b['lap'])))
        result.append((a, b))
    return result


def _safe(pair, preferred_low):
    good, bad = pair if preferred_low else pair[::-1]
    a, b = good['metrics'], bad['metrics']
    return a['end_speed'] >= b['end_speed']-.5 and all(
        a[k] <= b[k]+tolerance for k, tolerance in (('corrections', 1), ('relifts', 1), ('settling_s', .3)))


def _differences(paired):
    return [b['metrics']['time_s']-a['metrics']['time_s'] for a, b in paired]


def evaluate(rows, trial=None, *, now, feature='brake_at_turnin'):
    """At most 120 passes, split by complete laps BEFORE any pairing.

    The first four eligible laps form discovery. Once two pairs exist, the
    threshold, direction and margin are frozen. Validation can never reselect
    them. An inconclusive trial is terminal until a separately designed retry.
    """
    if feature not in FEATURES:
        raise ValueError('Unknown slip action feature')
    version = ENTRY_VERSION if feature == 'entry_speed' else VERSION
    cleaned = [r for raw in rows if (r := clean_pass(raw)) is not None]
    unique = {}
    for row in cleaned:
        if row['id'] in unique and row != unique[row['id']]:
            return dict(state='OBSERVATIONAL', feature=feature, coaching_eligible=False,
                        causal=False, reason_codes=['PASS_CONFLICT'], trial=None)
        unique[row['id']] = row
    rows = sorted(unique.values(), key=lambda r: (r['start_s'], r['id']))[-120:]
    result = dict(state='OBSERVATIONAL', feature=feature, coaching_eligible=False,
                  causal=False, reason_codes=['ACTION_UNCONFIRMED'], trial=None)
    if not rows:
        if trial:
            result.update(state='STALE', reason_codes=['MODEL_STALE'])
        return result
    groups = {group_key(r) for r in rows}
    if len(groups) != 1:
        result['reason_codes'] = ['CONDITIONS_CHANGED']
        return result
    if feature == 'entry_speed' and any(r['game'] != 'iracing' for r in rows):
        result['reason_codes'] = ['FEATURE_GAME_UNSUPPORTED']
        return result
    exclusions = {r['id']: ineligibility(r, now) for r in rows}
    available = [r for r in rows if not exclusions[r['id']]]
    counts = Counter(code for codes in exclusions.values() for code in codes)
    result.update(retained_passes=len(rows), eligible_passes=len(available),
                  rejected_passes=len(rows)-len(available), rejection_counts=dict(counts))
    if counts:
        result['reason_codes'] = sorted(counts)
    lookup = {r['id']: r for r in available}
    if trial is not None:
        trial = clean_trial(trial)
        if (trial is None or trial['version'] != version
                or trial['group'] != action_group(rows[0], feature)):
            result['reason_codes'] = ['MODEL_STALE']
            return result
        trial = deepcopy(trial)
        support = trial['discovery_ids']+trial['validation_ids']
        if trial['state'] == 'STALE' or any(key not in lookup for key in support):
            trial['state'] = 'STALE'
            result.update(state='STALE', trial=trial, reason_codes=['MODEL_STALE'])
            return result
    else:
        laps = list(dict.fromkeys((r['session'], r['lap']) for r in available))
        if len(laps) < 4:
            return result
        prefix = [r for r in available if (r['session'], r['lap']) in laps[:4]]
        split = median(r['metrics'][feature] for r in prefix)
        discovery = pairs(prefix, split, feature=feature)
        if len(discovery) < 2:
            result['reason_codes'] = ['INSUFFICIENT_INDEPENDENT_PAIRS']
            return result
        ds = _differences(discovery)
        center = median(ds)
        margin = max(.04, median(abs(d-center) for d in ds)*1.4826,
                     median(sum(r['metrics']['time_error_s'] for r in p) for p in discovery))
        low = center > 0
        sign = 1 if low else -1
        if any(sign*d <= margin for d in ds) or any(not _safe(p, low) for p in discovery):
            return result
        ids = [r['id'] for p in discovery for r in p]
        cutoff = max(r['end_s'] for r in prefix)
        trial = dict(version=version, state='CANDIDATE', group=action_group(rows[0], feature),
                     split=split, preferred_low=low, margin_s=margin, cutoff_s=cutoff,
                     discovery_ids=ids, validation_ids=[], id=digest([version, ids, split, low, margin]))
    discovery = [(lookup[a], lookup[b]) for a, b in zip(trial['discovery_ids'][::2], trial['discovery_ids'][1::2])]
    discovery_laps = {(r['session'], r['lap']) for p in discovery for r in p}
    # Exclude every pass from a discovery lap, including later windows/phases.
    suffix = [r for r in available if r['start_s'] > trial['cutoff_s']
              and (r['session'], r['lap']) not in discovery_laps]
    if trial['validation_ids']:
        validation = [(lookup[a], lookup[b]) for a, b in zip(trial['validation_ids'][::2], trial['validation_ids'][1::2])]
    else:
        validation = pairs(suffix, trial['split'], feature=feature)[:2]
    if len(validation) >= 2:
        sign = 1 if trial['preferred_low'] else -1
        ok = all(sign*d > max(trial['margin_s'], sum(r['metrics']['time_error_s'] for r in pair))
                 and _safe(pair, trial['preferred_low']) for d, pair in zip(_differences(validation), validation))
        trial['validation_ids'] = [r['id'] for p in validation for r in p]
        trial['state'] = 'CONFIRMED' if ok else 'INCONCLUSIVE'
    result.update(state=trial['state'], trial=trial, discovery_pairs=len(discovery),
                  validation_pairs=len(validation), evidence_ids=trial['discovery_ids']+trial['validation_ids'],
                  discovery_slip_high_minus_low_deg=median(b['metrics']['peak_deg']-a['metrics']['peak_deg']
                                                          for a, b in discovery),
                  preferred_input=(('slower_entry' if trial['preferred_low'] else 'faster_entry')
                                   if feature == 'entry_speed' else
                                   ('less_turnin_brake' if trial['preferred_low'] else 'more_turnin_brake')),
                  reason_codes=['LIVE_ACTIVATION_PENDING'])
    if trial['state'] == 'CONFIRMED':
        result['observed_gain_s'] = abs(median(_differences(validation)))
    if rows[0]['source'] == 'SYNTHETIC':
        result['reason_codes'].append('SYNTHETIC_EVIDENCE_ONLY')
    return result
