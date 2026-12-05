"""Small source-owned observations; a separate private receipt grants comparison.

This constructor never promotes a provisional current pass or enables actions.
"""
from slip_history import CHECKS, finite


def completed_packet(rows, window, *, run_id, generation):
    if getattr(window, 'kind', None) != 'outcome' or not 1 <= len(rows) <= 3:
        return None
    done, exited = finite(getattr(window, 'finished_at', None)), finite(getattr(window, 'exit_at', None))
    if done is None or exited is None or not 0 <= exited <= done or done-exited > 180:
        return None
    first = rows[0]
    if (first['source'] != 'IRACING_LIVE' or first['game'] != 'iracing'
            or first['validity'] not in ('VALID', 'PROVISIONAL')
            or first['checks']['source_verified'] is not True
            or finite(first['metrics']['time_s']) is None or first['metrics']['time_s'] <= 0):
        return None
    phases = []
    for row in rows:
        if (any(row[k] != first[k] for k in ('session', 'lap', 'corner', 'window', 'source', 'method',
                                             'geometry', 'calibration', 'validity', 'start_s', 'end_s'))
                or row['phase'] in {p['phase'] for p in phases}
                or row['metrics']['peak_deg'] is None):
            return None
        phases.append(dict(phase=row['phase'], method=row['method'], peak_deg=row['metrics']['peak_deg']))
    identifier = str(window.corner.get('id', ''))
    if not 0 < len(identifier) <= 96 or not identifier.isprintable():
        return None
    return dict(schema_version=1, source='IRACING_LIVE', game='iracing', run_id=run_id,
                generation=generation, lap=first['lap'], corner_id=identifier, corner_label=identifier[:32],
                completed_at=done, expires_at=done+30., state='completed', validity=first['validity'],
                checks={key:first['checks'][key] for key in CHECKS}, method=first['method'],
                observations=phases, reason_codes=[], outcome_time_s=first['metrics']['time_s'],
                end_speed=first['metrics']['end_speed'])
