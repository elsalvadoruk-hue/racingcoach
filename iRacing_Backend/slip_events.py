"""Bounded, observation-only pass-to-HUD adapter for explicit offline replay.

Occurrence timestamps select prior evidence. ``exit_at`` is a separate replay
monotonic timestamp; it is never inferred from a stored wall-clock timestamp.
This module neither authorizes live display nor produces driving instructions.
"""
from __future__ import annotations

from slip_history import CHECKS, MAX_ROWS, METHODS, SOURCES, clean_pass, digest, finite, group_key
from slip_learning import VERSION, personal_band

IDENTITY = ('epoch', 'lap', 'pass_id', 'model_id', 'corner', 'window', 'kind', 'comparison')
METHOD_LABELS = {'body_rear_v1': '뒤 슬립 추정', 'body_beta_v1': '차체 진행각',
                 'wheel_pair_mean_v1': '바퀴 평균 슬립'}
PHASE_LABELS = {'entry': '턴인', 'mid': '회전', 'exit': '탈출'}
EXIT_FLAGS = ('corner_complete', 'phase_complete', 'lap_valid_so_far')
OUTCOME_METRICS = ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s')
PASS_REQUIRED_METRICS = ('peak_deg', 'time_s', 'entry_speed', 'end_speed',
                         'corrections', 'relifts', 'settling_s')
EXIT_REQUIRED_METRICS = ('peak_deg', 'entry_speed')


def _text(value, limit=96):
    return (isinstance(value, str) and 0 < len(value.strip()) <= limit
            and value == value.strip() and all(char.isprintable() for char in value))


def _choice(value, choices):
    return isinstance(value, str) and value in choices


def _clean(row):
    # Malformed JSON containers must be a withheld event, never a UI exception.
    try:
        return clean_pass(row)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def _comparison(peak, low, high, tolerance):
    return 'above' if peak > high+tolerance else 'below' if peak < low-tolerance else 'within'


def clean_exit_observation(value):
    """Keep exit evidence separate from a completed, history-eligible pass.

    ``end_s`` is the observed corner exit, while ``window`` still identifies the
    later outcome window used to rank *previous* completed reference passes.
    No outcome duration, speed or stability is inferred at the corner exit.
    """
    row = _clean(value)
    if (row is None or value.get('observation_kind') != 'exit'
            or value.get('outcome_ready') is not False
            or row['validity'] not in ('PROVISIONAL', 'INVALID')
            or not isinstance(value.get('checks'), dict)
            or value['checks'].get('full_window') is not False
            or any(type(value.get(key)) is not bool for key in EXIT_FLAGS)
            or any(value['metrics'].get(key) is not None for key in OUTCOME_METRICS)):
        return None
    row.update(observation_kind='exit', outcome_ready=False,
               **{key: value[key] for key in EXIT_FLAGS})
    return row


def clean_presentation(value, event=None):
    """Validate presentation independently of policy; retain no arbitrary fields.

Merged active policy packets are accepted, but their timing, action, visibility
and enable fields are not copied. With ``event``, all correlation fields and
the result-window time difference must match that event exactly.
    """
    if not isinstance(value, dict):
        return None
    if (type(value.get('schema_version')) is not int or value['schema_version'] != 1
            or value.get('replay_only') is not True or value.get('sample') is not False
            or value.get('success_claim') is not False):
        return None
    if (type(value.get('epoch')) is not int or not 0 <= value['epoch'] <= 2**31-1
            or type(value.get('lap')) is not int or not 0 <= value['lap'] <= 100000
            or any(not _text(value.get(k)) for k in ('pass_id', 'model_id', 'corner', 'window'))
            or not _choice(value.get('kind'), ('border', 'card'))
            or not _choice(value.get('comparison'), ('above', 'within', 'below'))
            or not _choice(value.get('source'), SOURCES)
            or not _choice(value.get('method'), METHODS)):
        return None
    for key, limit in (('corner_label', 32), ('window_label', 64), ('phase_label', 16)):
        if not _text(value.get(key), limit):
            return None
    if value['phase_label'] not in PHASE_LABELS.values():
        return None
    method_label = METHOD_LABELS[value['method']]
    if value.get('method_label') != method_label:
        return None
    numeric = {}
    for key, low, high in (('peak_deg', -180., 180.), ('low_deg', -180., 180.),
                           ('high_deg', -180., 180.), ('tolerance_deg', .5, 180.)):
        number = finite(value.get(key))
        if number is None or not low <= number <= high:
            return None
        numeric[key] = number
    delta = finite(value.get('delta_s'))
    # Legacy completed presentations lacked this flag. A missing time difference
    # is accepted only by the explicit unfinished-border contract, never a card.
    ready = value.get('outcome_ready', True)
    if type(ready) is not bool:
        return None
    if ready:
        if delta is None or not -3600. <= delta <= 3600.:
            return None
    elif value['kind'] != 'border' or value.get('delta_s') is not None or 'delta_s' not in value:
        return None
    numeric['delta_s'] = delta
    if (numeric['low_deg'] > numeric['high_deg']
            or value['comparison'] != _comparison(numeric['peak_deg'], numeric['low_deg'],
                                                   numeric['high_deg'], numeric['tolerance_deg'])
            or type(value.get('fast_count')) is not int or not 3 <= value['fast_count'] <= 30):
        return None
    if event is not None:
        if not isinstance(event, dict):
            return None
        if any(type(event.get(k)) is not type(value[k]) or event[k] != value[k] for k in IDENTITY):
            return None
        if ('delta_s' not in event or event.get('outcome_ready') is not ready
                or finite(event.get('delta_s')) != delta
                or not ready and event.get('delta_s') is not None):
            return None
    result = {k: value[k] for k in (*IDENTITY, 'source', 'method', 'corner_label',
                                   'window_label', 'phase_label', 'fast_count')}
    result.update(numeric)
    result.update(schema_version=1, method_label=method_label, replay_only=True,
                  sample=False, success_claim=False, outcome_ready=ready)
    return result


def _eligible(row):
    return (row['validity'] == 'VALID' and row['setup'] is not None
            and all(row['checks'][key] for key in CHECKS)
            and all(value is not None for value in row['conditions'].values())
            and all(value is not None for value in row['controls'].values())
            and all(row['metrics'][key] is not None for key in PASS_REQUIRED_METRICS))


def _exit_eligible(row):
    return (row['validity'] == 'PROVISIONAL' and row['setup'] is not None
            and all(row[key] is True for key in EXIT_FLAGS)
            and all(row['checks'][key] for key in CHECKS if key != 'full_window')
            and all(value is not None for value in row['conditions'].values())
            and all(value is not None for value in row['controls'].values())
            and all(row['metrics'][key] is not None for key in EXIT_REQUIRED_METRICS))


def _observation(row, ordinal):
    # session+lap prevents repeated phases/imports counting as independent laps.
    return dict(id=row['physical_id'], ordinal=ordinal, eligible=True,
                scope=group_key(row), lap=(row['session'], row['lap']),
                outcome_window=row['window'], controls=row['controls'],
                **row['conditions'], **row['metrics'])


def _readiness(row=None, *, exit_only=False):
    """Bounded codes from normalized evidence, never a live-display approval.

    A null count means the existing selection flow was not reached. A numeric
    count is copied only from personal_band's own sample_count, after condition
    matching and, once enough rows exist, stability filtering. It is not a
    count of stored valid laps or independent physical validation.
    """
    result = dict(schema_version=1, current_evaluated=row is not None,
                  failed_checks=[], failed_exit_flags=[], missing_conditions=[],
                  missing_controls=[], missing_metrics=[], setup_present=None,
                  validity_ready=None, prior_comparable_count=None,
                  count_basis='PERSONAL_BAND_SAMPLE_COUNT', minimum_required_count=8,
                  reason_codes=[])
    if row is None:
        return result
    result['setup_present'] = row['setup'] is not None
    result['validity_ready'] = row['validity'] == ('PROVISIONAL' if exit_only else 'VALID')
    result['failed_checks'] = [key for key in CHECKS
                               if not (exit_only and key == 'full_window') and not row['checks'][key]]
    if exit_only:
        result['failed_exit_flags'] = [key for key in EXIT_FLAGS if row[key] is not True]
    for category in ('conditions', 'controls'):
        result['missing_'+category] = [key for key, value in row[category].items() if value is None]
    required = EXIT_REQUIRED_METRICS if exit_only else PASS_REQUIRED_METRICS
    result['missing_metrics'] = [key for key in required if row['metrics'][key] is None]
    return result


def _unavailable(reason, count=0, *, readiness=None):
    readiness = _readiness() if readiness is None else readiness
    readiness['reason_codes'] = [reason]
    return dict(status='unavailable', event=None, presentation=None,
                reason_codes=[reason], sample_count=count, replay_only=True,
                coaching_eligible=False, readiness=readiness)


def build_feedback(row, previous_rows, *, epoch, exit_at, kind='card',
                   corner_label='코너', window_label='결과 구간'):
    """Build a replay envelope from a completed pass and earlier independent laps.

Both sources and model/phase/window/condition identities must match. This first
adapter confines evidence to the same session and confirmed setup. Ambiguous
duplicates and invalid laps are excluded before choosing the latest 120 passes.
Callers retain responsibility for present-time safety and display arbitration.
    """
    return _build_feedback(row, previous_rows, epoch=epoch, exit_at=exit_at, kind=kind,
                           corner_label=corner_label, window_label=window_label, exit_only=False)


def build_exit_feedback(row, previous_rows, *, epoch, exit_at,
                        corner_label='코너', window_label='결과 구간'):
    """Compare a measured exit against earlier completed passes; no result claim.

    The current lap may still be running. Explicit corner/phase completeness and
    valid-so-far observations are required; completed-history admission is not
    weakened. Live use remains separately gated by the private HUD bridge.
    """
    return _build_feedback(row, previous_rows, epoch=epoch, exit_at=exit_at, kind='border',
                           corner_label=corner_label, window_label=window_label, exit_only=True)


def _build_feedback(row, previous_rows, *, epoch, exit_at, kind,
                    corner_label, window_label, exit_only):
    current = clean_exit_observation(row) if exit_only else _clean(row)
    if current is None:
        return _unavailable('INVALID_EXIT_OBSERVATION' if exit_only else 'INVALID_PASS')
    readiness = _readiness(current, exit_only=exit_only)
    if (type(epoch) is not int or not 0 <= epoch <= 2**31-1
            or finite(exit_at) is None or exit_at < 0
            or not _choice(kind, ('card', 'border'))
            or not _text(corner_label, 32) or not _text(window_label, 64)):
        return _unavailable('INVALID_EVENT_CONTEXT', readiness=readiness)
    if not isinstance(previous_rows, (list, tuple)) or len(previous_rows) > MAX_ROWS:
        return _unavailable('HISTORY_LIMIT_OR_FORMAT', readiness=readiness)
    if not (_exit_eligible(current) if exit_only else _eligible(current)):
        return _unavailable('EXIT_NOT_COMPARABLE' if exit_only else 'PASS_NOT_COMPARABLE',
                            readiness=readiness)
    group = group_key(current)
    # An invalid lap in any phase/source invalidates that physical lap's use.
    cleaned = [r for raw in previous_rows if (r := _clean(raw)) is not None]
    invalid_laps = {(r['session'], r['lap']) for r in cleaned if r['validity'] == 'INVALID'}
    if (current['session'], current['lap']) in invalid_laps:
        return _unavailable('INVALIDATED_LAP', readiness=readiness)
    unique, conflicts = {}, set()
    for candidate in cleaned:
        if (group_key(candidate) != group or candidate['session'] != current['session']
                or candidate['setup'] != current['setup']
                or candidate['lap'] >= current['lap']
                or candidate['end_s'] >= current['start_s']
                or (candidate['session'], candidate['lap']) in invalid_laps):
            continue
        identity = candidate['physical_id']
        if identity in unique and unique[identity] != candidate:
            conflicts.add(identity)
        else:
            unique[identity] = candidate
    candidates = sorted((r for key, r in unique.items() if key not in conflicts and _eligible(r)),
                        key=lambda r: (r['end_s'], r['id']))[-120:]
    target = _observation(current, current['start_s'])
    band = personal_band(target, [_observation(r, r['end_s']) for r in candidates])
    readiness['prior_comparable_count'] = band['sample_count']
    if band['status'] == 'unavailable':
        return _unavailable('REFERENCE_LEARNING', band['sample_count'], readiness=readiness)
    # A newly observed slow pass must not erase frequency progress when the
    # actual reference is unchanged. Selected support content (not IDs alone)
    # binds the model; changes to that evidence still reset the progression.
    support = set(band['support_ids'])
    reference = [r for r in candidates if r['physical_id'] in support]
    model_id = digest([VERSION, group, current['session'], current['setup'], reference])
    event = dict(epoch=epoch, lap=current['lap'], pass_id=current['id'], model_id=model_id,
                 corner=current['corner'], window=current['window'], kind=kind,
                 comparison=band['status'], exit_at=float(exit_at), outcome_ready=not exit_only,
                 delta_s=None if exit_only else band['delta_s'])
    presentation = dict(event)
    presentation.update(schema_version=1, source=current['source'], method=current['method'],
                        method_label=METHOD_LABELS[current['method']],
                        peak_deg=current['metrics']['peak_deg'], low_deg=band['low_deg'],
                        high_deg=band['high_deg'], fast_count=band['fast_count'],
                        tolerance_deg=band['tolerance_deg'], phase_label=PHASE_LABELS[current['phase']],
                        corner_label=corner_label, window_label=window_label,
                        replay_only=True, sample=False, success_claim=False)
    presentation = clean_presentation(presentation, event)
    if presentation is None:
        return _unavailable('PRESENTATION_INVALID', readiness=readiness)
    reasons = ['OBSERVATIONAL_ONLY']
    if exit_only:
        reasons.append('OUTCOME_NOT_COMPLETED')
    if current['source'] == 'SYNTHETIC':
        reasons.append('SYNTHETIC_EVIDENCE_ONLY')
    return dict(status='available', event=event, presentation=presentation,
                reason_codes=reasons, sample_count=band['sample_count'],
                replay_only=True, coaching_eligible=False, readiness=readiness,
                frequency=dict(schema_version=1, row=current, model_id=model_id,
                               reference_metrics=band['reference_metrics'],
                               reference_end_s=max(r['end_s'] for r in reference),
                               support_laps=[r['lap'] for r in reference]))
