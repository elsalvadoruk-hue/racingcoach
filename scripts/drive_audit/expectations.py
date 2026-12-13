"""Independent race opportunities from recorded scoring and own-car telemetry."""
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from math import isfinite
import re


# The scoring clock runs at about 1 Hz. A couple of dropped ticks need not
# create a second formation or flag, but must not widen the onset window.
_SAME_PHASE_S = 3.5
_ONSET_S = 2
_TRAFFIC_GAP_S = .6  # Same archive coverage boundary as delivery._receive.
_EPS = 1e-6


def _number(x):
    if type(x) in (int, float) and -1e12 < x < 1e12 and isfinite(x):
        return float(x)


def _int(x):
    x = _number(x)
    return int(x) if x is not None and x.is_integer() else None


def _get(values, index):
    if isinstance(values, (list, tuple)) and 0 <= index < len(values):
        return values[index]


@dataclass
class _Episode:
    kind: str
    t: float
    lower: float
    end: float
    uncertain: str = ''
    blocked: str = ''
    details: dict = field(default_factory=dict)


def _traffic(header, rows):
    fields = {k: i for i, k in enumerate(header.get('own_fields') or [])}
    lap_i, pit_i, speed_i, pct_i = (fields.get(k, -1) for k in
        ('lap_completed', 'on_pit_road', 'speed_mps', 'distance_pct'))
    last = None
    for row in rows:
        t = _number(row.get('t'))
        if t is None or last is not None and t <= last:
            continue
        last = t
        own = row.get('own')
        yield t, _int(_get(own, lap_i)), _get(own, pit_i), _get(own, speed_i), _get(own, pct_i)


def _scoring(header, rows):
    index = {k: i for i, k in enumerate(header.get('fields') or [])}
    last = None
    for row in rows:
        t = _number(row.get('t'))
        if t is None or last is not None and t <= last:
            continue
        last = t
        idx = _int(row.get('own'))
        car = next((c for c in row.get('c') or [] if idx is not None and
                    _get(c, index.get('idx', -1)) == idx), None)
        lap, pit, seconds = (_get(car, index.get(k, -1)) for k in
                            ('lap_completed', 'on_pit_road', 'last_lap_s'))
        yield t, _int(lap), pit, _number(seconds), _int(row.get('state')), _int(row.get('flags'))


def _pit_samples(scoring, traffic):
    """Use scoring in gaps outside contiguous traffic coverage."""
    ticks = iter(scoring)
    tick = next(ticks, None)
    last = None
    for sample in traffic:
        t, _, pit, *_ = sample
        if pit not in (0, 1):
            last = None
            continue
        while tick and tick[0] <= t:
            if tick[0] < t and (last is None or t - last >= _TRAFFIC_GAP_S - 1e-8):
                yield tick
            tick = next(ticks, None)
        yield sample
        last = t
    if tick:
        yield tick
    yield from ticks


def _road(samples):
    previous = active = None
    for t, _, pit, *_ in samples:
        if pit not in (0, 1) or previous and t - previous[0] > _ONSET_S:
            previous = active = None
        if previous and previous[1] != pit:
            if active:
                active.end = min(t, active.t + (5 if pit else 18))
            active = _Episode('pit_enter' if pit else 'pit_exit', t, previous[0], t)
            yield active
        if active:
            active.end = min(t + _EPS, active.t + (18 if pit else 5))
        previous = (t, pit) if pit in (0, 1) else None


def _race(samples, game):
    active = {}
    armed = started = False
    prev = pending = None
    for t, lap, pit, seconds, state, flags in samples:
        continuous = prev and t - prev[0] <= _ONSET_S
        if not prev or t - prev[0] > _SAME_PHASE_S:
            active.clear()
            pending = None
            armed = False
        lower = prev[0] if continuous else t - _EPS
        if state in (1, 2, 3) and not started:
            armed = True
        f = flags if flags is not None and flags >= 0 else 0
        green = state == 4 and f & 0x80000004 and not f & 0xC010
        if armed and green:
            started, armed = True, False
            active['green'] = _Episode('green', t, lower, t)
            yield active['green']
        signals = {'formation': state == 3, 'yellow': f & 0x108 and not f & 0xC000,
                   'fcy': f & 0xC000, 'green': green}
        for kind, present in signals.items():
            if not present:
                ended = active.pop(kind, None)
                known = state is not None if kind == 'formation' else flags is not None
                if ended and continuous and known:
                    ended.end = t if kind == 'formation' else min(t, ended.t + 18)
                continue
            if kind not in active:
                if kind == 'green':
                    continue
                episode = active[kind] = _Episode(kind, t, lower, t)
                if kind == 'formation':
                    episode.lower = t - _EPS
                if kind == 'yellow' and game == 'lmu':
                    episode.blocked = 'LMU는 위치가 불확실한 일반 옐로를 억제합니다.'
                elif kind != 'formation' and (not continuous or prev[3] is None or
                                               kind == 'yellow' and prev[3] & 0xC000):
                    episode.uncertain = '깃발이 처음 올라온 시점을 확인할 수 없습니다.'
                yield episode
            episode = active[kind]
            episode.end = min(t + _EPS, episode.t + 18) if kind != 'formation' else t + _EPS

        if pending and (lap != pending.details['lap'] or state not in (4, 5)):
            pending = None
        if prev and lap and lap > 0 and prev[1] == lap - 1 and state in (4, 5) and t - prev[0] <= _SAME_PHASE_S:
            pending = _Episode('lap_time', t, prev[0], t, '새 공식 랩타임을 확인할 수 없습니다.',
                               details={'lap': lap})
            baseline = prev[2]
            yield pending
        if pending:
            pending.end = min(t + _EPS, pending.t + 40)
            # An explicit first-lap sentinel is distinct from an absent channel.
            prior_known = baseline is not None and (0 < baseline < 3600 or lap == 1 and baseline in (-1, 0))
            if (pending.uncertain and prior_known and t - pending.t <= 3 and seconds
                    and 0 < seconds < 3600 and seconds != baseline):
                pending.details['lap_s'] = seconds
                pending.details['published_s'] = t
                pending.uncertain = ''
            if pit or state != 4 or (not pending.uncertain and seconds != pending.details['lap_s']):
                pending.details.setdefault('defer_end', t)
        prev = t, lap, seconds, flags


def _refine(episodes, traffic, health):
    """Narrow the scoring tick to a crossing and look for actual rolling."""
    crossings = defaultdict(list)
    pits, rolling_at = [], []
    previous = None
    for t, lap, pit, speed, pct in _traffic(*traffic):
        if pit == 1:
            pits.append(t)
        elif pit == 0 and (_number(speed) or 0) >= 5 and _number(pct) is not None and 0 <= pct < 1:
            rolling_at.append(t)
        if lap and lap > 0 and previous and previous[1] == lap - 1 and t - previous[0] <= 1:
            crossings[lap].append((previous[0], t))
        previous = t, lap
    for e in episodes:
        if e.kind not in ('lap_time', 'formation'):
            continue
        if e.kind == 'formation':
            i = bisect_left(rolling_at, e.t)
            rolling = i < len(rolling_at) and rolling_at[i] < e.end
            diagnostics = [h['formation'] for h in health if isinstance(h.get('formation'), dict)
                           and (at := _number(h.get('session_time'))) is not None and e.t <= at < e.end]
            queued = [q for d in diagnostics if (q := _int(d.get('queued'))) is not None]
            if queued:
                e.details['queued'] = max(queued)
            if diagnostics and all(d.get('calls') == 0 for d in diagnostics):
                e.blocked = '포메이션 안내 횟수가 0으로 설정됐습니다.'
            if not rolling and not e.details.get('queued'):
                e.uncertain = '포메이션 중 피트 밖 주행을 확인할 수 없습니다.'
            e.details['rolling'] = int(rolling)
            continue
        lines = crossings[e.details['lap']]
        for i, (lower, t) in enumerate(lines):
            if lower < e.t and t > e.lower:
                e.t, e.lower = min(t, e.t), max(lower, e.lower)
                lines.pop(i)
                break
        i = bisect_left(pits, e.t)
        if i < len(pits) and pits[i] < e.details.get('defer_end', e.end):
            e.details['defer_end'] = pits[i]
        if e.details.get('published_s', e.t) > e.t + 3:
            e.uncertain = '통과 후 3초 안에 공식 기록이 나왔는지 알 수 없습니다.'
        elif e.t - e.lower > _ONSET_S:
            e.uncertain = '기록 공백으로 랩 통과 시각을 확인할 수 없습니다.'
    for lap, lines in crossings.items():
        for lower, t in lines:
            episodes.append(_Episode('lap_time', t, lower, t + _EPS, '공식 채점 기록이 없습니다.',
                                     details={'lap': lap}))


_KEYS = {'formation_brief': 'formation', 'caution': 'fcy', 'yellow': 'yellow', 'green': 'green',
         'pit_enter': 'pit_enter', 'pit_exit': 'pit_exit', 'lap_time': 'lap_time',
         'personal_best': 'lap_time', 'lap_time_deferred': 'lap_time', 'personal_best_deferred': 'lap_time'}


def _lap_matches(e, row, at, run):
    lap = e.details['lap']
    key = row['key']
    token = row.get('lap_delivery_key')
    if token:
        match = re.fullmatch(r'(.+):lap:(\d{1,8}):\d+(?:\.\d+)?', str(token))
        if not match or int(match[2]) != lap or run and match[1] != run:
            return False
    # lap_number is the current lap at playback, not the completed lap.
    if (not token or row.get('lap_number') is not None) and _int(row.get('lap_number')) != lap + 1:
        return False
    if key.endswith('_deferred'):
        ttl = 40 if key.startswith('personal_best') else 25
        return e.t + 2 <= at < min(e.t + ttl, e.details.get('defer_end', e.end))
    return at < e.t + 2


def _compare(e, records, completed, coverage, run):
    details = e.details
    details['end_s'] = e.end
    starts = finishes = attempts = expired = muted = 0
    i = bisect_left(records, (e.lower,))
    for j in range(i, len(records)):
        at, index, row = records[j]
        if at >= e.end:
            break
        if at <= e.lower or e.kind == 'lap_time' and not _lap_matches(e, row, at, run):
            continue
        if row['status'] == 'started':
            starts += 1
            details.setdefault('start_s', at)
            finishes += int(index in completed)
        elif row['status'] in ('expired', 'failed', 'cancelled', 'interrupted'):
            attempts += 1
            expired += int(row['status'] == 'expired')
        elif row['status'] == 'muted':
            muted += 1
    details.update(started=starts, completed=finishes, expired=expired, unsuccessful=attempts)
    covered = coverage and coverage[0] <= e.t and coverage[1] >= e.end - _EPS
    if starts and e.blocked:
        status, reason = 'conflict', '억제 대상 안내에 재생 시작 기록이 있습니다.'
    elif e.blocked:
        status, reason = 'blocked', e.blocked
    elif e.kind == 'lap_time' and e.uncertain:
        status, reason = 'unknown', e.uncertain
    elif starts and covered and details.get('queued', 0) > starts:
        status, reason = 'review', '포메이션 안내 대기 건수보다 재생 시작 기록이 적습니다.'
    elif starts:
        status, reason = 'observed', '해당 구간에 재생 시작과 완료가 기록됐습니다.' if finishes else '해당 구간에 재생 시작이 기록됐습니다.'
    elif e.uncertain:
        status, reason = 'unknown', e.uncertain
    elif muted:
        status, reason = 'blocked', '이 구간의 안내가 음소거됐습니다.'
    elif attempts or covered:
        status, reason = 'review', '해당 구간의 재생 시작 기록과 안내 조건을 확인하세요.'
    else:
        status, reason = 'unknown', '해당 구간의 무전 기록이 충분하지 않습니다.'
    return dict(kind=e.kind, t=e.t, status=status, reason=reason, details=details)


def _history(events, run):
    records, completed, first = defaultdict(list), set(), {}
    active, terminals = {}, set()
    coverage = None
    for n, row in enumerate(events):
        at, key, status = _number(row.get('session_time')), row.get('key'), row.get('status')
        if (at is None or status not in ('started', 'completed', 'expired', 'failed', 'cancelled', 'interrupted', 'muted')
                or run and row.get('run_id') not in (None, run)):
            continue
        coverage = (at, at) if not coverage else (min(at, coverage[0]), max(at, coverage[1]))
        if not isinstance(key, str) or key not in _KEYS:
            continue
        identifier = row.get('event_id')
        if identifier is not None and not isinstance(identifier, str):
            continue
        playback = row.get('playback')
        playback = playback if isinstance(playback, dict) else {}
        attempt = playback.get('attempt_id')
        attempt = attempt if isinstance(attempt, str) else ''
        run_id = row.get('run_id')
        token = (run_id if isinstance(run_id, str) else '', identifier, attempt)
        clock = _number(row.get('at'))
        # De-duplicate before testing eligibility. An old start copied into a
        # later episode must not count even if its first timestamp was ineligible.
        if identifier and status == 'started':
            record = at, n, row
            first[token] = min(record, first.get(token, record))
            active[token] = (n, key, at, clock, playback.get('started'))
        else:
            records[_KEYS[key]].append((at, n, row))
            begin = active.pop(token, None)
            if attempt and token in terminals:
                continue
            if attempt:
                terminals.add(token)
            if (status == 'completed' and begin and begin[1] == key and at >= begin[2]
                    and (clock is None or begin[3] is None or clock >= begin[3])
                    and begin[4] is not False and playback.get('started') is not False
                    and (_number(row.get('dropped_parts')) or 0) <= 0):
                completed.add(begin[0])
    for record in first.values():
        records[_KEYS[record[2]['key']]].append(record)
    for values in records.values():
        values.sort()
    return records, completed, coverage


def analyze(game, timing, traffic, events, health):
    """Return opportunities for one run. No wall-clock interpolation or live imports."""
    run = timing[0].get('run_id') or traffic[0].get('run_id')
    if run and traffic[0].get('run_id') not in (None, run):
        traffic = {}, []
    scoring = list(_scoring(*timing))
    episodes = list(_race(scoring, game))
    _refine(episodes, traffic, health)
    episodes.extend(_road(_pit_samples(scoring, _traffic(*traffic))))
    records, completed, coverage = _history(events, run)
    return [_compare(e, records[e.kind], completed, coverage, run)
            for e in sorted(episodes, key=lambda e: e.t)]
