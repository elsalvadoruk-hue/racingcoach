"""Conservative tire warnings from fresh, repeated, explicitly known states."""
from collections import deque
import time
import uuid
from .performance import FRESH_S, TirePerformance, measured_now, pressure_only, states_allow
from .sdk import finite
from .snapshot import TireSnapshot, WHEELS
from race_call_audio import CALLS

POST_PIT = {key: row[2] for key, row in CALLS.items() if row[0] == 'race_tire_push'}

LABELS = dict(zip(WHEELS, ('왼쪽 앞', '오른쪽 앞', '왼쪽 뒤', '오른쪽 뒤')))
STATE_MAX_AGE_S = 5  # newest agreeing reading
STATE_MAX_GAP_S = 6  # between consecutive readings (3 readings may span up to 12 s)
# Cold tires at the start or after a pit stop always read low. 'Pressure low' waits until
# that wheel has once come up to ok/high, or this many laps have passed since the start
# or the pit exit (a tire still low by then really is low).
WARMUP_LAPS = 2
# Every recorded race start kept gaining 2 to 7 kPa a lap until about the fifth. 'Low' goes on
# waiting while a lap begins with this much more pressure than the one before, never past this lap.
RISING_KPA, RISING_LAPS = 1.5, 5
SHORT_PHRASES = {f'pressure_{state}_{wheel}': f'{label} 타이어 압력 {word}.'
           for wheel, label in LABELS.items() for state, word in (('high', '높음'), ('low', '낮음'))}
SHORT_PHRASES.update({f'temperature_hot_{wheel}': f'{label} 타이어 과열.' for wheel, label in LABELS.items()})
SHORT_PHRASES.update(temperature_cold='타이어 식었음.', tires_ok='타이어 적정 범위 들어옴.',
    trend_front='앞 타이어 온도 계속 상승.', trend_rear='뒤 타이어 온도 계속 상승.',
    input_front='앞 타이어 온도 상승. 진입 속도 조금 낮춤.',
    input_rear='뒤 타이어 온도 상승. 탈출 가속 조금 부드럽게.',
    temperature_recovered='타이어 온도 앞선 랩 수준으로 내려옴.')
PHRASES = {f'pressure_{state}_{wheel}': f'{label} 타이어 압력이 {word}.'
           for wheel, label in LABELS.items() for state, word in (('high', '높습니다'), ('low', '낮습니다'))}
PHRASES.update({f'temperature_hot_{wheel}': f'{label} 타이어가 과열됐습니다.' for wheel, label in LABELS.items()})
PHRASES.update(temperature_cold='타이어가 식었습니다.', tires_ok='타이어가 적정 범위에 들어왔습니다.',
    trend_front='앞 타이어 온도가 계속 오르고 있습니다.', trend_rear='뒤 타이어 온도가 계속 오르고 있습니다.',
    input_front='앞 타이어 온도가 오르고 있습니다. 코너 진입 속도를 조금 낮춰 보세요.',
    input_rear='뒤 타이어 온도가 오르고 있습니다. 코너 탈출에서 가속을 조금 부드럽게 해 주세요.',
    temperature_recovered='타이어 온도가 앞선 랩 수준으로 내려왔습니다.')
# Pressure advice: the numbers are on screen; the voice only says where to look.
# Their clips are made separately; until then these are skipped like any missing clip.
ADVICE_PHRASES = dict(advice_garage='출발 냉간 압력 추천이 준비됐습니다. 화면을 확인해 주세요.',
    advice_next_pit='다음 피트 냉간 압력 추천이 준비됐습니다.',
    track_temp_change='노면 온도가 크게 바뀔 예정입니다. 다음 피트 압력을 확인해 주세요.')
# Said in place of one wheel's call when others are in the same state; it never changes which call comes
# first. Without its clip every wheel is named by itself.
GROUP_PHRASES = dict(low='여러 타이어의 압력이 낮습니다.', high='여러 타이어의 압력이 높습니다.')
ADVICE_SHORT_PHRASES = dict(advice_garage='출발 압력 추천 준비.', advice_next_pit='다음 피트 압력 추천 준비.',
    track_temp_change='노면 온도 변화 예정. 피트 압력 확인.')


class TireAdvisor:
    """No universal targets, inferred pressure, or wear-to-grip predictions."""
    def __init__(self, *, clock=time.monotonic, prepared=lambda text: False):
        self.clock, self.prepared = clock, prepared
        self.performance = TirePerformance()
        # Advice calls live outside reset(): the garage is not an active cockpit.
        self.advice_event, self.advice_sent = None, set()
        self.post_delivered = deque(maxlen=32)
        self.reset()

    def offer(self, key, token, *, garage, game='iracing'):
        """Queue one advice call; each (key, token) is said at most once."""
        now = self.clock()
        current = self.advice_event
        if (key, token) in self.advice_sent or current and (current['key'], current['token']) == (key, token):
            return
        self.advice_event = dict(id=uuid.uuid4().hex, key=key, token=token, text=ADVICE_PHRASES[key], family=key,
            created_at=now, expires_at=now + 60, garage=garage, game=game, engineer='coach', priority=0,
            owner=self.latest.identity if self.latest else None)

    def withdraw(self, key):
        if self.advice_event and self.advice_event['key'] == key:
            self.advice_event = None

    def _advice_quiet(self, event, now):
        if not event['garage']:
            return self.quiet(now)
        s = self.latest  # Not driving: say it while sitting in the garage.
        return bool(s and s.in_garage is True and 0 <= now - s.observed_at < 2.5)

    def reset(self):
        self.advice_event = None
        self.identity = None
        self.last_t = None
        self.latest = None
        self.history = {}
        self.sent = {}
        self.pending = None
        self.was_warm = False
        self.ok_sent = False
        self.warm_start_lap, self.warmed, self.on_pit_road = None, set(), False
        self.lap_pressure, self.last_kpa = {}, {}
        from .coaching import TireCoaching
        self.coaching = TireCoaching()
        self.performance.reset()
        self.performance_sent = None
        self.post_pit = self.pit_entered_at = None
        self.post_sent = set()
        self.post_enabled = False

    def observe(self, data, *, enabled, context=None, analyze=False):
        now = self.clock()
        if not (enabled or analyze) or not isinstance(data, dict):
            self.pending = None
            self.history.pop(('tires', 'all'), None)
            self.advice_event = None
            self.latest = None
            self.coaching.reset()
            self.performance.reset('disabled_or_missing_observation')
            return
        try:
            snapshot = TireSnapshot.from_dict(data)
        except (ValueError, TypeError, KeyError):
            self.pending = None
            self.history.pop(('tires', 'all'), None)
            self.advice_event = None
            self.latest = None
            self.performance.reset('invalid_observation')
            return
        if (snapshot.identity != self.identity or not snapshot.active and snapshot.in_garage is not True or
                self.last_t is not None and snapshot.t is not None and snapshot.t < self.last_t):
            self.reset()
        advancing = finite(snapshot.t) is not None and (self.last_t is None or snapshot.t > self.last_t)
        self.identity, self.last_t, self.latest = snapshot.identity, snapshot.t, snapshot
        if not snapshot.active:
            if snapshot.game == 'iracing':
                self.performance.observe(snapshot, None)
                self.history.pop(('tires', 'all'), None)
                if self.pending and self.pending['key'] == 'tires_ok':
                    self.pending = None
            return
        self.coaching.observe(snapshot, context)
        fresh = snapshot.game != 'iracing' or self._fresh_tires(now)
        self.performance.observe(snapshot, context if fresh else None)
        self.post_enabled = bool(context and context.get('post_pit_voice', True))
        self._track_replacement(snapshot)
        self._track_warmup(snapshot)
        if not enabled:
            self.pending=None
            self.history.pop(('tires', 'all'), None)
            return
        if snapshot.game == 'iracing':
            # Count complete normal frames, not independent votes from different wheels.
            normal = advancing and fresh and self._normal_frame()
            self.history.setdefault(('tires', 'all'), deque(maxlen=3)).append(('ok' if normal else None, now))
        for wheel in WHEELS:
            value = snapshot.wheels[wheel]
            for field, state, numeric in (('pressure', value.pressure_state, value.pressure_kpa),
                                          ('temperature', value.temp_state, value.temp_c)):
                key = field, wheel
                history = self.history.setdefault(key, deque(maxlen=5))
                if numeric is not None:
                    # A newly read number with unknown color/range is evidence
                    # that the old classification is no longer confirmed.
                    history.append((state, now))
            if value.pressure_kpa is not None:
                self.last_kpa[wheel] = value.pressure_kpa
                if snapshot.lap is not None:
                    self.lap_pressure.setdefault((wheel, snapshot.lap), value.pressure_kpa)  # as the lap began
        self.warmed.update(w for w in WHEELS if self.state('pressure', w, now) in ('ok', 'high'))
        self.current(now)  # Drop expired or no longer applicable calls first.
        if self.pending:
            return
        candidates = []
        for wheel in WHEELS:
            for field, state in (('temperature', 'hot'), ('pressure', 'high'), ('pressure', 'low')):
                if self.state(field, wheel, now) == state and not (state == 'low' and self.warming(wheel, now)):
                    candidates.append(f'{field}_{state}_{wheel}')
        temps = [self.state('temperature', w, now) for w in WHEELS]
        if any(s == 'ok' for s in temps):
            self.was_warm = True
        if self.was_warm and all(s == 'cold' for s in temps):
            candidates.append('temperature_cold')
        learned_ok = self.performance.view.get('status') == 'ready' and self.performance_sent != self.performance.token
        post_call = self._post_call(now)
        if post_call and post_call not in self.post_sent:
            candidates.append(post_call)
        if (not (self.post_enabled and self.post_pit) and (learned_ok or not self.ok_sent)
                and self._tires_ok(now, learned_ok)):
            candidates.append('tires_ok')
        if self.coaching.candidate:
            candidates.append(self.coaching.candidate)
        for key in candidates:
            family = 'thermal_coaching' if key in ('trend_front','trend_rear','input_front','input_rear') else key
            if key not in POST_PIT and self._recent(family, now):
                continue
            self.pending = dict(id=uuid.uuid4().hex, key=key, text=POST_PIT.get(key) or PHRASES[key],
                family=family, created_at=now, expires_at=now + 12, game=snapshot.game, engineer='coach', priority=0)
            if key.startswith('pressure_') and len(self._unsaid(key, now)) > 1:
                several = GROUP_PHRASES[key.split('_')[1]]
                if self.prepared(several):
                    self.pending.update(several=True, text=several)
            if key in POST_PIT:
                self.pending.update(token=self.post_pit, post_pit=True, expires_at=now+2)
            if key == 'tires_ok' and learned_ok:
                self.pending.update(basis='learned_performance',token=self.performance.token)
            break

    def _recent(self, family, now):
        previous, lap = self.sent.get(family), self.latest.lap
        return bool(previous) and (now - previous[0] < 180 or lap is None or previous[1] is None or lap - previous[1] < 3)

    def _true(self, key, now):
        field, state, wheel = key.split('_')
        return self.state(field, wheel, now) == state and not (state == 'low' and self.warming(wheel, now))

    def _unsaid(self, key, now):
        """This call for every wheel it is true for now and was not made for lately."""
        return [k for k in (key[:-2] + w for w in WHEELS) if self._true(k, now) and not self._recent(k, now)]

    def state(self, field, wheel, now):
        history = [(state, t) for state, t in self.history.get((field, wheel), ()) if t <= now]
        if len(history) < 3:
            return None
        # Require the latest three readings to agree. A hand or wheel rim can hide
        # the dash for a few seconds, so readings may be spread out, but the newest
        # must be recent and no gap may be long: intermittent missing measurements
        # cannot turn an old consensus into a new transition.
        last = history[-3:]
        if now - last[-1][1] > STATE_MAX_AGE_S or any(b[1] - a[1] > STATE_MAX_GAP_S for a, b in zip(last, last[1:])):
            return None
        return last[-1][0] if len({s for s, _ in last}) == 1 else None

    def quiet(self, now):
        s = self.latest
        return bool(s and s.active and 0 <= now - s.observed_at < 2.5 and s.on_pit_road is False
            and s.steering is not None and abs(s.steering) < .06
            and s.throttle is not None and s.throttle >= .75
            and s.brake is not None and s.brake <= .03
            and s.speed_mps is not None and s.speed_mps >= 8)

    def _fresh_tires(self, now):
        s = self.latest
        return bool(s and s.active and s.on_pit_road is False and finite(s.observed_at) is not None
                    and 0 <= now - s.observed_at < FRESH_S)

    def _normal_frame(self):
        return measured_now(self.latest, False) and all(
            v.temp_state == v.pressure_state == 'ok' for v in self.latest.wheels.values())

    def _tires_ok(self, now, learned):
        s = self.latest
        if not s:
            return False
        if s.game == 'iracing':
            if not self._fresh_tires(now):
                return False
            if not learned:
                return self.state('tires', 'all', now) == 'ok' and self._normal_frame()
            if not measured_now(s, pressure_only(s)) or not states_allow(s):
                return False
        if learned:
            return 0 <= now-s.observed_at < FRESH_S and self.performance.view.get('status') == 'ready'
        return all(self.state(f, w, now) == 'ok' for f in ('pressure', 'temperature') for w in WHEELS)

    def applicable(self, event, now):
        key = event['key']
        if key in POST_PIT:
            return event.get('token') == self.post_pit and key == self._post_call(now) and key not in self.post_sent
        if key in ('trend_front','trend_rear','input_front','input_rear','temperature_recovered'):
            return bool(self.latest and 0 <= now-self.latest.observed_at < 2.5 and self.coaching.candidate == key)
        if key == 'temperature_cold':
            return all(self.state('temperature', w, now) == 'cold' for w in WHEELS)
        if key == 'tires_ok':
            learned = event.get('basis') == 'learned_performance'
            return (not learned or event.get('token') == self.performance.token) and self._tires_ok(now, learned)
        return self._true(key, now)

    def _track_replacement(self, s):
        if s.on_pit_road is True:
            if not self.on_pit_road:
                self.pit_entered_at = s.t
                self.post_pit = None
                self.post_sent.clear()
            return
        stop = s.pit_snapshot or {}
        stamp = stop.get('t')
        if s.game != 'iracing' or s.on_pit_road is not False or s.t is None or stamp is None:
            return
        if self.pit_entered_at is not None and stamp < self.pit_entered_at:
            return
        fitted = [w for w,v in (stop.get('tire_changed') or {}).items() if v is True]
        token = (s.session_key,s.car,stop.get('stop'),stamp)
        if self.post_pit and self.post_pit != token:
            self.post_pit = None
        # The cockpit display may disappear in the stall. A fresh native
        # change receipt and matching fitted lap also establish the new set.
        fresh_fit = 0 <= s.t-stamp <= 90 and any(s.installed_lap.get(w) is not None
                    and s.lap is not None and 0<=s.lap-s.installed_lap[w]<=1 for w in fitted)
        observed = self.pit_entered_at is not None and self.pit_entered_at <= stamp <= s.t
        if fitted and (fresh_fit or observed) and self.post_pit != token:
            self.post_pit = token
            self.post_sent = {key for stop_id,key in self.post_delivered if stop_id==token}

    def _post_call(self, now):
        s, performance = self.latest, self.performance
        if (not self.post_enabled or not self.post_pit or not s or s.session_type != 'Race'
                or not self.quiet(now) or s.t is None or 'tire_push' in self.post_sent):
            return None
        row = performance.previous or {}
        flags = row.get('session_flags')
        if row.get('session_state')!=4 or flags is None or int(flags) & 0xBC119 or row.get('car_left_right') not in (0,1):
            return None
        view = performance.view
        if view.get('status') == 'ready':
            if view.get('mode') == 'pressure_only':
                return 'tire_press_ready'
            last_corner = performance.last_good_at
            if (last_corner is not None and last_corner >= self.post_pit[-1]
                    and 0 <= s.t - last_corner <= 20):
                return 'tire_push'
        if (view.get('mode') == 'combined' and view.get('status') == 'partial' and view.get('front')
                and all(self.state('temperature', w, now) == 'cold' for w in ('RL','RR'))):
            return 'tire_rear_wait'
        return None

    def _track_warmup(self, snapshot):
        if snapshot.on_pit_road is True:
            self.on_pit_road = True
        elif snapshot.on_pit_road is False and self.on_pit_road:
            # Leaving the pit lane: fresh or cooled tires warm up again.
            self.on_pit_road, self.warmed, self.warm_start_lap = False, set(), snapshot.lap
        if self.warm_start_lap is None:
            self.warm_start_lap = snapshot.lap

    def warming(self, wheel, now):
        """True while this wheel's 'pressure low' is only the normal warm-up."""
        if wheel in self.warmed:
            return False
        lap = self.latest.lap if self.latest else None
        if lap is None or self.warm_start_lap is None or lap - self.warm_start_lap < WARMUP_LAPS:
            return True
        # Just after the line a covered dash may not have shown this lap's first number yet.
        first, before = self.lap_pressure.get((wheel, lap), self.last_kpa.get(wheel)), self.lap_pressure.get((wheel, lap - 1))
        return (lap - self.warm_start_lap < RISING_LAPS and first is not None and before is not None
                and first - before >= RISING_KPA)

    def current(self, now):
        event = self.pending
        if event and (now >= event['expires_at'] or not self.applicable(event, now)):
            self.pending = event = None
        if event and event.get('several') and len(self._unsaid(event['key'], now)) == 1:
            # Only its own wheel is left: named after all, in the same place.
            self.pending = event = {**event, 'id': uuid.uuid4().hex, 'text': PHRASES[event['key']], 'several': False}
        if event:
            return {**event, 'quiet': self.quiet(now), 'remaining_s': event['expires_at'] - now}
        advice = self.advice_event
        if advice and (now >= advice['expires_at'] or self.latest is None or advice.get('owner') != self.latest.identity
                       or not 0 <= now-self.latest.observed_at < 2.5):
            self.advice_event = advice = None
        return {**advice, 'quiet': self._advice_quiet(advice, now), 'remaining_s': advice['expires_at'] - now} if advice else None

    def ack(self, identifier, now):
        event = self.current(now)
        if not event or event['id'] != identifier or not event['quiet']:
            return False
        if self.advice_event and event['id'] == self.advice_event['id']:
            self.advice_sent.add((event['key'], event['token']))
            self.advice_event = None
            return True
        said = self._unsaid(event['key'], now) if event.get('several') else [event.get('family', event['key'])]
        self.sent.update(dict.fromkeys(said, (now, self.latest.lap)))
        self.coaching.ack(event['key'])
        self.ok_sent |= event['key'] == 'tires_ok'
        if event['key'] in POST_PIT:
            self.post_sent.add(event['key'])
            self.post_delivered.append((event['token'],event['key']))
        if event.get('basis') == 'learned_performance':
            self.performance_sent = event['token']
        self.pending = None
        return True
