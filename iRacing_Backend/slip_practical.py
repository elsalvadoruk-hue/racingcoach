"""Source-owned, descriptive slip estimates for ordinary live driving.

This capability is separate from physically validated learning. A caller must
authenticate the live publication before setting ``trusted_live``. JSON flags,
stored IBT files and synthetic examples cannot grant that authentication here.
The source owner supplies bounded per-pass ``practical`` traversal metadata;
none of the existing physical checks is promoted or rewritten.
"""
from __future__ import annotations

from copy import deepcopy
from statistics import median

from slip_events import IDENTITY, METHOD_LABELS, PHASE_LABELS
from slip_history import CHECKS, MAX_ROWS, NUMERIC, _HASH, clean_pass, digest, finite

VERSION = 'slip_practical_v1'
CAPABILITY = 'estimated_observation'
LMU_SOURCE_BASIS = 'lmu_sdk_body_beta_v1'
LMU_BODY_LABEL = '차체 슬립각 추정'
MAX_PRIOR = 120
_GROUP = ('game', 'source', 'session', 'scope', 'corner', 'window', 'phase',
          'method', 'geometry', 'calibration', 'setup')
_CONDITIONS = ('fuel', 'temp', 'compound', 'wet')
_CONTROLS = ('bb', 'abs', 'tc')
_METRICS = ('time_s', 'entry_speed', 'end_speed', 'corrections', 'relifts', 'settling_s', 'brake_at_turnin')


def _text(value, limit=96):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value == value.strip() and all(c.isprintable() for c in value))


def practical_source_allowed(row):
    """Recognize source-owned estimates, without granting live authentication.

    The caller must still authenticate the private publication. LMU observes
    the SDK velocity point; its source basis grants no strict physical check.
    """
    if not isinstance(row, dict) or not isinstance(row.get('checks'), dict):
        return False
    if row.get('game') == 'iracing' and row.get('source') == 'IRACING_LIVE':
        return row.get('method') in ('body_rear_v1', 'body_beta_v1') and row['checks'].get('source_verified') is True
    meta = row.get('practical')
    return (row.get('game') == 'lmu' and row.get('source') == 'LMU_PYTHON'
            and row.get('method') == 'body_beta_v1' and isinstance(meta, dict)
            and meta.get('source_basis') == LMU_SOURCE_BASIS
            and all(row['checks'].get(key) is False for key in CHECKS))


def _clean(raw, *, exit_only=False, retain_incomplete=False):
    if (not isinstance(raw, dict) or raw.get('sample') is True
            or raw.get('replay_only') is True):
        return None
    exit_observation = raw.get('observation_kind') == 'exit' or raw.get('outcome_ready') is False
    if exit_only:
        if (raw.get('observation_kind') != 'exit' or raw.get('outcome_ready') is not False
                or raw.get('lap_valid_so_far') is not True
                or not isinstance(raw.get('metrics'), dict)
                or any(raw['metrics'].get(key) is not None for key in
                       ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s'))):
            return None
    elif exit_observation and not retain_incomplete:
        return None
    try:
        row = clean_pass(raw)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    if row is None or not practical_source_allowed(row):
        return None
    if retain_incomplete and not exit_only:
        # Coaching needs the newest incomplete traversal to block reuse of an
        # older cue. Keep only a validated, detached invalidation marker.
        checked = row.get('practical', {})
        if checked.get('window_complete') is False or checked.get('phase_complete') is False:
            if raw.get('sample') or raw.get('replay_only'):
                return None
            row['validity'] = 'INVALID'
            return row
        if exit_observation:
            return None
    meta = raw.get('practical')
    if (not isinstance(meta, dict) or type(meta.get('schema_version')) is not int
            or meta['schema_version'] != 1
            or any(not isinstance(meta.get(key), str) or not _HASH.fullmatch(meta[key])
                   for key in ('run_hash', 'stint_id'))
            or type(meta.get('producer_generation')) is not int or not 0 <= meta['producer_generation'] <= 2**31-1
            or meta.get('phase_method') not in ('native_input_phase_v1', 'position_fallback_v1')
            or meta.get('window_complete') is not True or meta.get('phase_complete') is not True):
        return None
    row['practical'] = {key: meta[key] for key in
                        ('schema_version', 'run_hash', 'producer_generation', 'stint_id',
                         'phase_method', 'window_complete', 'phase_complete')}
    for key in ('measurement_basis','settling_state'):
        if key in meta:row['practical'][key]=meta[key]
    if row['game'] == 'lmu':
        row['practical']['source_basis'] = meta['source_basis']
    if 'traffic_clear' in meta:
        row['practical']['traffic_clear'] = meta['traffic_clear'] if type(meta['traffic_clear']) is bool else None
    if 'exit_speed_mps' in meta:
        value = finite(meta['exit_speed_mps'])
        row['practical']['exit_speed_mps'] = value if value is not None and 0 <= value <= 200 else None
    if meta.get('window_kind') in ('corner', 'chain'):
        row['practical']['window_kind'] = meta['window_kind']
    members = meta.get('members')
    if (isinstance(members, (list, tuple)) and 1 <= len(members) <= 3
            and all(_text(value) for value in members) and len(set(members)) == len(members)):
        row['practical']['members'] = list(members)
    return row


def _group(row, *, exit_only=False):
    return tuple(row[key] for key in _GROUP) + tuple(row['practical'][key] for key in
                                                   ('run_hash', 'producer_generation', 'stint_id', 'phase_method')) + (
                                                       None if exit_only else row['practical'].get('measurement_basis'),)


def _unavailable(reason):
    return dict(status='unavailable', capability=CAPABILITY, event=None,
                presentation=None, reason_codes=[reason], sample_count=0,
                learning_eligible=False, coaching_eligible=False)


def _conditions(current, previous):
    """Describe observed conditions without pretending they were controlled."""
    notes, differences = [], []
    for category, keys in (('conditions', _CONDITIONS), ('controls', _CONTROLS)):
        for key in keys:
            value = current[category][key]
            prior = [row[category][key] for row in previous]
            known = [number for number in prior if number is not None]
            unknown = value is None or len(known) != len(prior)
            changed = bool(value is not None and known
                           and any(abs(number-value) > 1e-5 for number in known))
            if unknown:
                notes.append(key.upper()+'_UNKNOWN')
            if changed:
                notes.append(key.upper()+'_DIFFERENT')
            differences.append(dict(field=key, current=value,
                                    reference_min=min(known) if known else None,
                                    reference_max=max(known) if known else None,
                                    unknown=unknown, changed=changed))
    if current['setup'] is None:
        notes.append('SETUP_UNKNOWN')
    return notes, differences


def _same_settings(current, candidate):
    # Source-owned stint boundaries are authoritative. This additional check
    # catches already-observed changes even before a boundary publication wins
    # the worker race. Unknown values stay unknown rather than fabricated.
    for category, keys in (('conditions', ('compound',)), ('controls', _CONTROLS)):
        for key in keys:
            a, b = current[category][key], candidate[category][key]
            if a is not None and b is not None and abs(a-b) > 1e-5:
                return False
    return True


def build_practical_feedback(row, previous_rows, *, epoch, exit_at, run_id,
                             kind='card', corner_label='코너', window_label='결과 구간',
                             trusted_live=False):
    """Build an observation, tentative difference, or recent observed range.

Only past, completed, independent laps within the source owner's current
run/stint/model enter the reference. One or two prior passes are tentative;
three or more give their observed min/max and median, never a target/fast band.
Fuel and other measured differences are disclosed, not treated as controlled.
The current completed corner may belong to a still-provisional running lap.
"""
    return _build(row, previous_rows, epoch=epoch, exit_at=exit_at, run_id=run_id,
                  kind=kind, corner_label=corner_label, window_label=window_label,
                  trusted_live=trusted_live, exit_only=False)


def build_practical_exit_feedback(row, previous_rows, *, epoch, exit_at, run_id,
                                  corner_label='코너', window_label='결과 구간', trusted_live=False):
    """Compare a completed corner exit; do not invent a later outcome."""
    return _build(row, previous_rows, epoch=epoch, exit_at=exit_at, run_id=run_id,
                  kind='border', corner_label=corner_label, window_label=window_label,
                  trusted_live=trusted_live, exit_only=True)


def _build(row, previous_rows, *, epoch, exit_at, run_id, kind,
           corner_label, window_label, trusted_live, exit_only):
    if trusted_live is not True:
        return _unavailable('TRUSTED_LIVE_PUBLICATION_REQUIRED')
    current = _clean(row, exit_only=exit_only)
    if current is None:
        return _unavailable('CURRENT_OBSERVATION_UNAVAILABLE')
    if (not _text(run_id, 256) or current['practical']['run_hash'] != digest(run_id)
            or type(epoch) is not int or not 0 <= epoch <= 2**31-1
            or finite(exit_at) is None or exit_at < 0 or kind not in ('card', 'border')
            or not _text(corner_label, 32) or not _text(window_label, 64)):
        return _unavailable('INVALID_LIVE_CONTEXT')
    if (current['validity'] not in ('VALID', 'PROVISIONAL')
            or current['metrics']['peak_deg'] is None):
        return _unavailable('CURRENT_OBSERVATION_INVALID')
    if not isinstance(previous_rows, (list, tuple)) or len(previous_rows) > MAX_ROWS:
        return _unavailable('HISTORY_LIMIT_OR_FORMAT')
    group = _group(current, exit_only=exit_only)
    unique, conflicts = {}, set()
    corner, phase, window = current['corner'], current['phase'], current['window']
    for raw in previous_rows:
        # These identities are required verbatim by clean_pass and _group.
        # Skip only impossible matches, still fully validating every candidate.
        if (not isinstance(raw, dict) or not isinstance(raw.get('corner'), str)
                or raw['corner'] != corner or not isinstance(raw.get('phase'), str)
                or raw['phase'] != phase or not isinstance(raw.get('window'), str)
                or raw['window'] != window):
            continue
        candidate = _clean(raw)
        if candidate is None or _group(candidate, exit_only=exit_only) != group:
            continue
        if candidate['id'] == current['id']:
            if exit_only:
                continue
            if candidate != current:
                return _unavailable('CURRENT_OBSERVATION_CONFLICT')
            continue
        if candidate['lap'] >= current['lap'] or candidate['end_s'] >= current['start_s']:
            continue
        # A phase/window is one observation per physical lap. Duplicate IDs or
        # alternate times cannot create additional independent support.
        identity = candidate['session'], candidate['lap']
        if identity in unique and unique[identity] != candidate:
            conflicts.add(identity)
        else:
            unique[identity] = candidate
    references = sorted((candidate for key, candidate in unique.items()
                         if key not in conflicts and candidate['validity'] == 'VALID'
                         and _same_settings(current, candidate)
                         and candidate['metrics']['peak_deg'] is not None),
                        key=lambda candidate: (candidate['end_s'], candidate['id']))[-MAX_PRIOR:]
    count = len(references)
    state = 'range' if count >= 3 else 'provisional' if count else 'observation'
    peak = current['metrics']['peak_deg']
    peaks = [candidate['metrics']['peak_deg'] for candidate in references]
    reference = float(median(peaks)) if peaks else None
    low, high = (min(peaks), max(peaks)) if count >= 3 else (None, None)
    comparison = ('above' if peak > high else 'below' if peak < low else 'within') if count >= 3 else (
        'provisional' if count else 'unreferenced')
    # A time comparison has its own measurement requirement. Its absence must
    # not erase a usable angle observation or fabricate a zero time difference.
    timed = [candidate for candidate in references
             if candidate['metrics']['time_s'] is not None and candidate['metrics']['time_error_s'] is not None]
    delta_s = time_error_s = reference_time_s = None
    if (not exit_only and len(timed) == count and count and current['metrics']['time_s'] is not None
            and current['metrics']['time_error_s'] is not None):
        reference_time_s = float(median(candidate['metrics']['time_s'] for candidate in timed))
        delta_s = current['metrics']['time_s']-reference_time_s
        time_error_s = current['metrics']['time_error_s']+max(candidate['metrics']['time_error_s'] for candidate in timed)
    notes, differences = _conditions(current, references)
    metric_comparisons = {}
    for key in _METRICS:
        measured = [candidate['metrics'][key] for candidate in references
                    if candidate['metrics'][key] is not None]
        value = current['metrics'][key]
        if exit_only and key != 'entry_speed':
            value = None
            measured = []
        typical = float(median(measured)) if measured and value is not None else None
        # The separately reported time difference additionally requires its
        # measured boundary-error bounds; do not bypass that in a second field.
        if key == 'time_s' and delta_s is None:
            typical = None
        metric_comparisons[key] = dict(current=value, reference=typical,
            delta=value-typical if typical is not None else None,
            prior_count=len(measured) if typical is not None else 0)
    model_id = digest([VERSION, group, references])
    event = dict(epoch=epoch, lap=current['lap'], pass_id=current['id'], model_id=model_id,
                 corner=current['corner'], window=current['window'], kind=kind,
                 comparison=comparison, exit_at=float(exit_at), outcome_ready=not exit_only,
                 delta_s=delta_s, capability=CAPABILITY)
    presentation = dict(event, schema_version=2, source=current['source'], run_id=run_id,
                        method=current['method'], method_label=LMU_BODY_LABEL if current['game'] == 'lmu' else METHOD_LABELS[current['method']],
                        phase=current['phase'], phase_label=PHASE_LABELS[current['phase']],
                        peak_deg=peak, reference_peak_deg=reference,
                        delta_deg=peak-reference if reference is not None else None,
                        low_deg=low, high_deg=high, prior_count=count, reference_state=state,
                        reference_label='최근 같은 코너 통과', reference_time_s=reference_time_s,
                        time_error_s=time_error_s, corner_label=corner_label, window_label=window_label,
                        condition_notes=notes, condition_differences=differences,
                        metric_comparisons=metric_comparisons,
                        checks=deepcopy(current['checks']), replay_only=False, sample=False,
                        success_claim=False, learning_eligible=False)
    if current['game'] == 'lmu':
        presentation.update(game='lmu', source_basis=LMU_SOURCE_BASIS)
    presentation = clean_practical_presentation(presentation, event)
    if presentation is None:
        return _unavailable('PRESENTATION_INVALID')
    return dict(status='available', capability=CAPABILITY, event=event,
                presentation=presentation, sample_count=count,
                reason_codes=['MODEL_ESTIMATE', 'OBSERVATIONAL_ONLY', 'CONDITIONS_NOT_CONTROLLED'],
                learning_eligible=False, coaching_eligible=False,
                capabilities=dict(observation=True, difference=count > 0, recent_range=count >= 3,
                                  physical_validation=False, causal_coaching=False),
                support_laps=[(candidate['session'], candidate['lap']) for candidate in references],
                current_lap=(current['session'], current['lap']))


def clean_practical_presentation(value, event=None):
    """Validate render data, not source authenticity or display authorization."""
    if (not isinstance(value, dict) or value.get('schema_version') != 2
            or type(value.get('schema_version')) is not int
            or value.get('capability') != CAPABILITY or value.get('source') not in ('IRACING_LIVE', 'LMU_PYTHON')
            or any(value.get(key) is not False for key in
                   ('replay_only', 'sample', 'success_claim', 'learning_eligible'))
            or type(value.get('outcome_ready')) is not bool
            or not value['outcome_ready'] and value.get('kind') != 'border'):
        return None
    game = value.get('game', 'iracing')
    if not practical_source_allowed(dict(game=game, source=value.get('source'), method=value.get('method'),
        checks=value.get('checks'), practical={'source_basis': value.get('source_basis')})):
        return None
    label = LMU_BODY_LABEL if game == 'lmu' else METHOD_LABELS.get(value.get('method'))
    if (type(value.get('epoch')) is not int or not 0 <= value['epoch'] <= 2**31-1
            or type(value.get('lap')) is not int or not 0 <= value['lap'] <= 100000
            or any(not _text(value.get(key)) for key in ('pass_id', 'model_id', 'corner', 'window'))
            or not _text(value.get('run_id'), 256) or value.get('kind') not in ('card', 'border')
            or value.get('method') not in ('body_rear_v1', 'body_beta_v1')
            or not isinstance(value.get('phase'), str) or value['phase'] not in PHASE_LABELS
            or value.get('method_label') != label
            or value.get('phase_label') != PHASE_LABELS.get(value.get('phase'))
            or not _text(value.get('corner_label'), 32) or not _text(value.get('window_label'), 64)
            or value.get('reference_label') != '최근 같은 코너 통과'):
        return None
    count, peak = value.get('prior_count'), finite(value.get('peak_deg'))
    if type(count) is not int or not 0 <= count <= MAX_PRIOR or peak is None or not -180 <= peak <= 180:
        return None
    state = 'range' if count >= 3 else 'provisional' if count else 'observation'
    if value.get('reference_state') != state:
        return None
    values = {}
    for key, limit in (('reference_peak_deg', 180), ('delta_deg', 360), ('low_deg', 180),
                       ('high_deg', 180), ('delta_s', 3600), ('reference_time_s', 3600), ('time_error_s', 120)):
        if key not in value:
            return None
        number = finite(value[key])
        if value[key] is not None and (number is None or not -limit <= number <= limit):
            return None
        values[key] = number
    ref, delta, low, high = (values[key] for key in ('reference_peak_deg', 'delta_deg', 'low_deg', 'high_deg'))
    if count == 0:
        if any(values[key] is not None for key in values) or value.get('comparison') != 'unreferenced':
            return None
    else:
        if ref is None or delta is None or abs(delta-(peak-ref)) > 1e-9:
            return None
        if count < 3:
            if low is not None or high is not None or value.get('comparison') != 'provisional':
                return None
        elif (low is None or high is None or not low <= ref <= high
              or value.get('comparison') != ('above' if peak > high else 'below' if peak < low else 'within')):
            return None
    if values['delta_s'] is None:
        if values['reference_time_s'] is not None or values['time_error_s'] is not None:
            return None
    elif (values['reference_time_s'] is None or values['reference_time_s'] <= 0
          or values['time_error_s'] is None or values['time_error_s'] < 0):
        return None
    if not value['outcome_ready'] and any(values[key] is not None for key in
                                         ('delta_s', 'reference_time_s', 'time_error_s')):
        return None
    checks = value.get('checks')
    notes, differences = value.get('condition_notes'), value.get('condition_differences')
    if (not isinstance(checks, dict) or any(type(checks.get(key)) is not bool for key in CHECKS)
            or not isinstance(notes, list) or len(notes) > 16
            or any(not _text(note, 48) for note in notes) or len(set(notes)) != len(notes)
            or not isinstance(differences, list) or len(differences) != 7):
        return None
    clean_differences = []
    for item, field in zip(differences, (*_CONDITIONS, *_CONTROLS)):
        if (not isinstance(item, dict) or item.get('field') != field
                or type(item.get('unknown')) is not bool or type(item.get('changed')) is not bool):
            return None
        cleaned = dict(field=field, unknown=item['unknown'], changed=item['changed'])
        for key in ('current', 'reference_min', 'reference_max'):
            if key not in item or item[key] is not None and finite(item[key]) is None:
                return None
            cleaned[key] = finite(item[key])
        clean_differences.append(cleaned)
    comparisons = value.get('metric_comparisons')
    if not isinstance(comparisons, dict) or set(comparisons) != set(_METRICS):
        return None
    clean_comparisons = {}
    for key in _METRICS:
        item = comparisons[key]
        if (not isinstance(item, dict) or type(item.get('prior_count')) is not int
                or not 0 <= item['prior_count'] <= count):
            return None
        cleaned = {'prior_count': item['prior_count']}
        for name in ('current', 'reference', 'delta'):
            if name not in item or item[name] is not None and finite(item[name]) is None:
                return None
            cleaned[name] = finite(item[name])
        a, b, delta = (cleaned[name] for name in ('current', 'reference', 'delta'))
        low, high = NUMERIC['metrics'][key]
        if any(number is not None and not low <= number <= high for number in (a, b)):
            return None
        if item['prior_count']:
            if a is None or b is None or delta is None or abs(delta-(a-b)) > 1e-9:
                return None
        elif b is not None or delta is not None:
            return None
        if not value['outcome_ready'] and key != 'entry_speed' and any(number is not None for number in (a, b, delta)):
            return None
        if key == 'time_s' and delta != values['delta_s']:
            return None
        clean_comparisons[key] = cleaned
    if event is not None:
        if (not isinstance(event, dict) or event.get('capability') != CAPABILITY
                or event.get('outcome_ready') is not value['outcome_ready'] or 'delta_s' not in event
                or any(type(event.get(key)) is not type(value[key]) or event[key] != value[key] for key in IDENTITY)
                or finite(event['delta_s']) != values['delta_s']
                or event['delta_s'] is not None and finite(event['delta_s']) is None):
            return None
    result = {key: value[key] for key in (*IDENTITY, 'schema_version', 'capability', 'source',
               'run_id', 'method', 'method_label', 'phase', 'phase_label', 'corner_label', 'window_label',
               'reference_label', 'reference_state', 'prior_count')}
    result.update(values, peak_deg=peak, checks={key: checks[key] for key in CHECKS},
                  condition_notes=list(notes), condition_differences=clean_differences,
                  metric_comparisons=clean_comparisons,
                  replay_only=False, sample=False, success_claim=False, learning_eligible=False,
                  outcome_ready=value['outcome_ready'])
    if game == 'lmu':
        result.update(game='lmu', source_basis=LMU_SOURCE_BASIS)
    return result
