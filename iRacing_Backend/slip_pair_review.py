"""Bounded, pure review of two completed laps from one native IBT report.

Measured differences are observations only. This never creates occurrence
timestamps, history, personal bands, display permissions or coaching evidence.
"""
from __future__ import annotations

from collections import Counter
import json
import math

VERSION = 'slip_pair_review_v1'
PHASES = ('entry', 'mid', 'exit')
MAX_BYTES = 4_000_000


def _number(value, low=-1e15, high=1e15):
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) and low <= result <= high else None


def _json(value):
    pending, count = [(value, 0)], 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if count > 250000 or depth > 24:
            raise ValueError('Report nesting or size exceeds the review limit')
        if type(item) is dict:
            if len(item) > 256 or any(type(k) is not str or len(k) > 128 for k in item):
                raise ValueError('Invalid report object')
            pending.extend((v, depth+1) for v in item.values())
        elif type(item) is list:
            if len(item) > 1800:
                raise ValueError('Report array exceeds the review limit')
            pending.extend((v, depth+1) for v in item)
        elif type(item) is str:
            if len(item) > 4096:
                raise ValueError('Report text exceeds the review limit')
        elif item is None or type(item) is bool:
            pass
        elif type(item) is int and -(2**63) <= item < 2**63:
            # Native reports include exact filesystem nanoseconds (~1e18).
            # Keep them as integers; physical fields retain _number's bounds.
            pass
        elif _number(item) is None:
            raise ValueError('Report must contain finite JSON scalars')
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_BYTES:
        raise ValueError('Report exceeds the 4 MB review limit')


def _codes(value):
    if type(value) is not list or len(value) > 128 or any(type(x) is not str or len(x) > 96 for x in value):
        raise ValueError('Invalid reason codes')
    return set(value)


def _corner(value):
    if type(value) is not dict:
        return None
    identifier = value.get('id')
    points = [_number(value.get(k), 0, 1) for k in ('entry_pct', 'apex_pct', 'exit_pct')]
    if type(identifier) not in (str, int) or not 0 < len(str(identifier)) <= 96:
        return None
    if any(x is None for x in points) or not points[0] < points[1] < points[2]:
        return None
    return (str(identifier), *points)


def _window(row):
    value, corner = row.get('window_definition'), _corner(row.get('corner_definition'))
    if type(value) is not dict or corner is None:
        return None
    keys = ('start_pct', 'end_pct', 'primary_entry_pct', 'apex_pct', 'first_exit_pct')
    points = [_number(value.get(k), 0, 1) for k in keys]
    if (any(x is None for x in points) or value.get('kind') != 'corner'
            or value.get('members') != [corner[0]] or type(value.get('id')) is not str
            or not value['id'] or not points[0] < points[1]
            or points[2:] != list(corner[1:])
            or not points[0] <= corner[1] < corner[3] <= points[1]):
        return None
    return (value['id'], *points)


def _model(summary):
    provenance = summary.get('provenance')
    if type(provenance) is not dict or provenance.get('source') != 'IRACING_IBT':
        return None
    keys = ('version', 'source', 'coordinate_version', 'methods', 'channel_units', 'rear_sign', 'peak_sign', 'native_hz')
    if (any(provenance.get(k) is None for k in keys)
            or any(type(provenance.get(k)) is not str or not provenance[k] for k in
                   ('version', 'source', 'coordinate_version', 'rear_sign', 'peak_sign'))
            or type(provenance.get('methods')) is not dict or not provenance['methods']
            or type(provenance.get('channel_units')) is not dict or not provenance['channel_units']
            or _number(provenance.get('native_hz'), 10, 1000) is None):
        return None
    geometry = provenance.get('geometry')
    if type(geometry) is not dict or not geometry:
        return None
    # This derivative changes with the observed inputs, not with the model.
    geometry = {k: v for k, v in geometry.items() if k != 'offset_sensitivity_max_deg_per_m'}
    return {k: provenance[k] for k in keys}, geometry, summary.get('phase_method')


def _peak(summary, phase):
    value = summary.get('phases', {}).get(phase)
    if value is None:
        return None
    if type(value) is not dict:
        raise ValueError('Invalid phase peak')
    peak = _number(value.get('value_deg'), -180, 180)
    start, end = _number(value.get('start_s'), 0), _number(value.get('end_s'), 0)
    duration = _number(value.get('duration_s'), .3-1e-9, 3600)
    if (peak is None or start is None or end is None or duration is None
            or end-start < .3-1e-9 or abs(end-start-duration) > 1e-6):
        return None
    return peak


def _time(row):
    metric = row.get('metrics', {})
    value = _number(metric.get('time_s'), 1e-6, 3600)
    error = _number(metric.get('time_error_s'), 1e-9, 60)
    start, end = _number(row.get('native_start_s'), 0), _number(row.get('native_end_s'), 0)
    reasons = _codes(row.get('reason_codes', []))
    if (value is None or error is None or start is None or end is None or not start < end
            or abs(end-start-value) > 1e-6 or any(r.startswith('OUTCOME_') for r in reasons)):
        return value, None
    return value, error


def compare_report(report, baseline_lap, target_lap):
    """Compare matching measurements; missing validation always stays missing."""
    _json(report)
    if type(report) is not dict or type(report.get('laps')) is not list or type(report.get('observations')) is not list:
        raise ValueError('Expected a native report with laps and observations')
    if len(report['laps']) > 120 or type(report.get('corners')) is not list or len(report['corners']) > 128:
        raise ValueError('Invalid lap or corner list')
    if any(report.get(k) is not None and type(report[k]) is not str for k in ('vehicle', 'track')):
        raise ValueError('Invalid vehicle or track label')
    if any(type(x) is not int or not 0 <= x <= 100000 for x in (baseline_lap, target_lap)) or baseline_lap == target_lap:
        raise ValueError('Choose two distinct lap numbers')
    laps = {}
    for lap in report['laps']:
        if type(lap) is not dict or type(lap.get('lap_number')) is not int:
            raise ValueError('Invalid lap metadata')
        key = lap['lap_number']
        if key in laps and lap != laps[key]:
            raise ValueError('Conflicting lap metadata')
        laps[key] = lap
    for key in (baseline_lap, target_lap):
        lap = laps.get(key, {})
        if (lap.get('valid') is not True or lap.get('complete') is not True
                or _number(lap.get('lap_time_s'), 1e-6, 3600) is None
                or type(lap.get('start_idx')) is not int or type(lap.get('end_idx')) is not int
                or not 0 <= lap['start_idx'] < lap['end_idx']):
            raise ValueError('Both selected laps must be valid and complete')
    definitions = {}
    for item in report['corners']:
        definition = _corner(item)
        if definition is None or definition[0] in definitions and definitions[definition[0]] != definition:
            raise ValueError('Invalid or conflicting corner definitions')
        definitions[definition[0]] = definition
    rows, conflicts, duplicates = {}, set(), 0
    for item in report['observations']:
        if type(item) is not dict or type(item.get('lap')) is not int or type(item.get('corner_id')) is not str:
            raise ValueError('Invalid corner observation')
        if item['lap'] not in (baseline_lap, target_lap):
            continue
        for name in ('summary', 'metrics'):
            if type(item.get(name)) is not dict:
                raise ValueError('Invalid observation summary or metrics')
        summary = item['summary']
        if type(summary.get('phases')) is not dict:
            raise ValueError('Invalid phase measurements')
        if (summary.get('provenance') is not None and type(summary['provenance']) is not dict
                or summary.get('phase_method') is not None and type(summary['phase_method']) is not str
                or type(item.get('checks')) is not dict
                or item.get('validity') not in ('VALID', 'PROVISIONAL', 'INVALID')):
            raise ValueError('Invalid observation provenance or checks')
        _codes(item.get('reason_codes', [])); _codes(summary.get('reason_codes', []))
        key = item['lap'], item['corner_id']
        if key in rows:
            if rows[key] != item:
                conflicts.add(key)
            else:
                duplicates += 1
        else:
            rows[key] = item
        if item['corner_id'] not in definitions:
            raise ValueError('Observation refers to an undefined corner')
    output = []
    for identifier, definition in definitions.items():
        pair = [rows.get((lap, identifier)) for lap in (baseline_lap, target_lap)]
        common = set()
        if any(row is None for row in pair):
            common.add('OBSERVATION_MISSING')
        if any((lap, identifier) in conflicts for lap in (baseline_lap, target_lap)):
            common.add('OBSERVATION_CONFLICT')
        for lap, row in zip((baseline_lap, target_lap), pair):
            if row is None:
                continue
            if any(row.get('segment_'+bound+'_idx') != laps[lap].get(bound+'_idx') for bound in ('start', 'end')):
                common.add('OBSERVATION_SEGMENT_MISMATCH')
            if row.get('validity') == 'INVALID':
                common.add('OBSERVATION_INVALID')
            if _corner(row.get('corner_definition')) != definition:
                common.add('CORNER_BOUNDARY_MISMATCH')
        windows = [_window(row) if row else None for row in pair]
        if None in windows or windows[0] != windows[1]:
            common.add('OUTCOME_WINDOW_MISMATCH')
        summaries = [row['summary'] if row else {} for row in pair]
        models = [_model(summary) for summary in summaries]
        source_ok = all(type(summary.get('provenance')) is dict
                        and summary['provenance'].get('source') == 'IRACING_IBT'
                        and row is not None and row['checks'].get('source_verified') is True
                        for summary, row in zip(summaries, pair))
        angle_reasons = set(common)
        if not source_ok:
            angle_reasons.add('SOURCE_UNVERIFIED')
        if None in models or models[0] != models[1] or not all(summary.get('phase_method') for summary in summaries):
            angle_reasons.add('MODEL_IDENTITY_MISMATCH')
        for summary in summaries:
            if (summary.get('comparison_eligible') is not True
                    or (_number(summary.get('coverage'), 0, 1) or 0) < .9):
                angle_reasons.add('INCOMPLETE_COVERAGE')
            angle_reasons.update(_codes(summary.get('reason_codes', [])))
        phases = []
        for phase in PHASES:
            values = [_peak(summary, phase) for summary in summaries]
            reasons = set(angle_reasons)
            if None in values:
                reasons.add('PHASE_MEASUREMENT_MISSING')
            phases.append(dict(phase=phase, baseline_deg=values[0], target_deg=values[1],
                delta_deg=None if reasons else values[1]-values[0],
                status='unavailable' if reasons else 'measured_difference', reason_codes=sorted(reasons)))
        measured = [_time(row) if row else (None, None) for row in pair]
        time_reasons = set(common)
        if not source_ok:
            time_reasons.add('SOURCE_UNVERIFIED')
        if any(value is None or error is None for value, error in measured):
            time_reasons.add('OUTCOME_MEASUREMENT_MISSING')
        delta = error = None
        status = 'unavailable'
        if not time_reasons:
            delta = measured[1][0]-measured[0][0]
            error = measured[0][1]+measured[1][1]
            status = 'within_sampling_error' if abs(delta) <= error+1e-9 else 'shorter' if delta < 0 else 'longer'
        outcome = dict(baseline_s=measured[0][0], target_s=measured[1][0], delta_s=delta,
                       boundary_error_s=error, status=status, reason_codes=sorted(time_reasons))
        reasons = set(common)
        for row in pair:
            if row:
                reasons.update(_codes(row.get('reason_codes', [])))
        output.append(dict(corner_id=identifier, phases=phases, outcome=outcome, reason_codes=sorted(reasons)))
    return dict(version=VERSION, baseline_lap=baseline_lap, target_lap=target_lap,
        baseline_lap_time_s=laps[baseline_lap]['lap_time_s'], target_lap_time_s=laps[target_lap]['lap_time_s'],
        vehicle=report.get('vehicle'), track=report.get('track'), corners=output,
        counts=dict(corners=len(output), phase_differences=sum(p['delta_deg'] is not None for c in output for p in c['phases']),
                    outcome_differences=sum(c['outcome']['delta_s'] is not None for c in output),
                    outcome_status=dict(Counter(c['outcome']['status'] for c in output)), duplicate_observations=duplicates),
        reference=dict(status='unavailable', minimum_prior_passes=8,
            earlier_valid_laps=sum(l.get('complete') is True and l.get('valid') is True and n < target_lap for n, l in laps.items()),
            reason_codes=['REFERENCE_LEARNING', 'COMPARISON_VALIDATION_REQUIRED']),
        evidence='OFFLINE_MEASURED_PAIR', aggregation='NON_ADDITIVE_INDIVIDUAL_WINDOWS',
        live_enabled=False, learning_eligible=False, card_enabled=False, border_enabled=False,
        reason_codes=['OBSERVATIONAL_ONLY', 'LIVE_VALIDATION_REQUIRED'])
