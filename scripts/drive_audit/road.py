"""Independent risk screens. No inferred settings, driver names or actual audio claims."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import math

SIDE = {2: 'left', 3: 'right', 4: 'both', 5: 'two_left', 6: 'two_right'}
CLEAR = {2: 'clear_left', 3: 'clear_right', 4: 'clear_all', 5: 'clear_left', 6: 'clear_right'}


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


class History:
    def __init__(self, events):
        self.times = defaultdict(list)
        self.available = any(number(e.get('session_time')) and e.get('status') in ('started','expired','completed') for e in events)
        seen = set()
        for event in events:
            t = event.get('session_time')
            if event.get('status') == 'started' and number(t):
                identifier = event.get('event_id')
                if identifier and identifier in seen:
                    continue
                if identifier:
                    seen.add(identifier)
                self.times[event['key']].append(t)
        for times in self.times.values():
            times.sort()

    def match(self, key, begin, end):
        items = self.times[key]
        pos = bisect_left(items, begin)
        if pos < len(items) and items[pos] <= end:
            return items.pop(pos)
        return None


def side_checks(traffic, history):
    head, rows = traffic
    fields = head.get('own_fields', [])
    if 'car_left_right' not in fields or 'on_pit_road' not in fields:
        return
    side, pit = map(fields.index, ('car_left_right','on_pit_road'))
    last = segment = before = end = None

    def check(next_at=None):
        if last == 1 and before in CLEAR:
            key, minimum = CLEAR[before], .15
        elif last in SIDE:
            key = SIDE[last]
            if last in (2, 3) and before == 4:
                key += '_only'
            elif (before,last) in ((5,2),(6,3)):
                key += '_one'
            minimum = .4
        else:
            return
        if end - segment < minimum - .00001:
            return
        last_possible = min(end + .15, math.nextafter(next_at,-math.inf)) if next_at is not None else end
        start = history.match(key,segment,last_possible)
        yield dict(kind=key, t=segment, status='observed' if start is not None else 'review',
                   reason='같은 방향 안내 시작 기록' if start is not None else '방향 안내 시작 미확인. 추월·상대 속도·설정 확인 필요',
                   details=dict(duration_s=round(end-segment,3), end_s=min(next_at,last_possible+1e-8) if next_at is not None else end+1e-8, started_s=start))

    for row in rows:
        at = row['t']
        state = row['own'][side] if row['own'][pit] == 0 else None
        gap = end is None or at-end > .5
        if gap or state != last:
            yield from check(at)
            before, last, segment = None if gap else last, state, at
        end = at
    yield from check()


def stopped(timing, history):
    """Screen sustained convergence using scoring only. A nearby yellow cannot substitute for a hazard."""
    head, rows = timing
    length = head.get('track_length_m')
    if not number(length) or length <= 0:
        return
    pace = {e['idx'] for e in head.get('entries',[]) if e.get('is_pace_car')}
    prior, at, player = {}, None, None
    active = {}
    for row in rows:
        t, own = row['t'], row.get('own')
        flags = row.get('flags')
        cars = {}
        if (row.get('state') == 4 and number(flags) and not int(flags) & 0xC011
                and row.get('position_source') != 'HELD'):
            for raw in row.get('c') or []:
                c = dict(zip(head['fields'],raw))
                if (number(c.get('distance_pct')) and 0 <= c['distance_pct'] < 1
                        and c['idx'] not in pace and c.get('track_surface') in (0,3)
                        and c.get('on_pit_road') == 0 and number(c.get('lap_completed'))):
                    cars[c['idx']] = c
        valid = set()
        if (own == player and own in cars and own in prior and .4 <= t-at <= 2
                and cars[own]['track_surface'] == prior[own]['track_surface'] == 3):
            def speed(i):
                a,b = prior[i],cars[i]
                if a.get('class_id') != b.get('class_id') or a['track_surface'] != b['track_surface']:
                    return -1
                step = b['lap_completed'] - a['lap_completed'] + b['distance_pct'] - a['distance_pct']
                return step * length / (t-at)

            if 20 <= speed(own) <= 105:
                for idx in cars.keys() & prior.keys():
                    if idx == own or not 0 <= speed(idx) <= 3:
                        continue
                    off = cars[idx]['track_surface'] == 0
                    if off and not int(flags) & 8:
                        continue
                    def gap(data):
                        return ((data[idx]['distance_pct']-data[own]['distance_pct']+.5) % 1-.5)*length
                    now, old = gap(cars), gap(prior)
                    if not 0 < now <= 300 or old <= now:
                        continue
                    eta = now*(t-at)/(old-now)
                    if 1.5 <= eta <= 10:
                        key = 'hazard_off_ahead' if off else 'hazard_slow_ahead'
                        valid.add((idx,key))
                        if (idx,key) not in active:
                            active[idx,key] = (t,now,eta)
        for idx,key in sorted(active.keys()-valid):
            begin,distance,eta = active.pop((idx,key))
            start = history.match(key, begin-1, min(begin+eta,at+1))
            yield dict(kind=key,t=begin,status='observed' if start is not None else 'review',
                       reason='접근 구간에 같은 종류의 경고 시작' if start is not None else '정차 의심 차량 접근. 경고 시작·횡거리·채점 신선도 확인 필요',
                       details=dict(gap_m=round(distance,1),eta_s=round(eta,2),end_s=min(begin+eta,at+1),started_s=start))
        prior,at,player = cars,t,own
    for (_,key),(t,distance,eta) in active.items():
        yield dict(kind=key,t=t,status='unknown',reason='접근 중 기록 종료',details={})


def _complete_sources(snapshot):
    sources = snapshot.get('source_ok')
    names = ('FL','FR','RL','RR')
    if set(snapshot['wheels']) != set(names):
        return False
    return sources is True or (isinstance(sources,dict) and all(
        isinstance(sources.get(name),dict) and sources[name].get('pressure') is True
        and sources[name].get('temperature') is True for name in names))


def tire_checks(game, observations, events):
    # Tire calls may have no session_time. Only use same-run, preceding wall-clock observations.
    if game != 'iracing':
        return
    ordered = sorted((r for r in observations if number(r.get('recorded_at'))),key=lambda r:r['recorded_at'])
    times = [r['recorded_at'] for r in ordered]
    for event in events:
        if event['key'] not in ('tire_tires_ok','tires_ok') or event['status'] != 'started':
            continue
        when = event.get('at')
        pos = bisect_right(times,when)-1 if number(when) else -1
        s = ordered[pos]['data'] if pos >= 0 and when-times[pos] <= 1.5 else {}
        status,reason = 'unknown','직전 1.5초 안에 유효한 계기판 표시가 부족합니다.'
        details = {}
        if s.get('active') and s.get('game') == game and not s.get('on_pit_road') and s.get('source_ok') is not False:
            wheels = list((s.get('wheels') or {}).values())
            bad = [w for w in wheels if w.get('temp_state') in ('cold','hot') or w.get('pressure_state') in ('low','high')]
            details = dict(age_s=round(when-times[pos],3),warning_wheels=len(bad),
                           temp_c=[w.get('temp_c') for w in wheels if number(w.get('temp_c'))])
            if bad:
                # Stress the learned path with a ready profile. Never report this as observed playback.
                if number(s.get('observed_at')):
                    from tire_reader.advisor import TireAdvisor, TireSnapshot
                    try:
                        snapshot = TireSnapshot.from_dict(s)
                    except (ValueError,TypeError,KeyError):
                        snapshot = None
                    if snapshot:
                        advisor = TireAdvisor(clock=lambda: snapshot.observed_at)
                        advisor.latest = snapshot
                        advisor.performance.view = {'status':'ready'}
                        details['ready_allows_ok'] = bool(advisor.applicable(dict(key='tires_ok',basis='learned_performance',token=advisor.performance.token),snapshot.observed_at))
                status,reason = 'review','적정 안내 직전 계기판에 경고가 있었습니다.'
            elif (s.get('on_pit_road') is False and len(wheels)==4 and _complete_sources(s)
                  and all(w.get('temp_state')=='ok' and w.get('pressure_state')=='ok'
                          and number(w.get('temp_c')) and number(w.get('pressure_kpa')) for w in wheels)):
                status,reason = 'observed','네 바퀴의 직전 표시와 적정 안내가 일치합니다.'
        t = s.get('t') if number(s.get('t')) else event.get('session_time')
        yield dict(kind='tires_ok',t=t if number(t) else None,status=status,reason=reason,details=details)


def analyze(game, timing, traffic, events, tires):
    history = History(events)
    rows = [*side_checks(traffic,history), *stopped(timing,history)]
    if not history.available:
        for row in rows:
            row.update(status='unknown',reason='같은 실행의 무전 시각 기록이 없습니다.')
    return rows + list(tire_checks(game,tires,events))
