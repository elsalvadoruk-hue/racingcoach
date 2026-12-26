"""Something to listen to on the formation lap: the race laid out by the engineers, a topic at a time.

Only while the session is in its parade laps and the car is rolling on track. A series without a
formation lap never reaches that state with a moving car, so nothing is said there.

The driver chooses how many calls there are (spotter settings). They are spread evenly over the
lap with quiet in between, and the last one, the send-off, comes at about four fifths of the lap,
before the start itself needs the radio. With fewer calls than topics, the race itself always
comes first and the others are drawn differently from race to race.

Every sentence is a whole clip of its own (radio_phrases 'form_*'), several are joined into one
call, and each has a few wordings. Sentences with a number are only said when that number was read
from the sim; what is not known is left out.
"""
import json
import math
import random
import threading
import time
from pathlib import Path

from app_settings import set_aside

# (name, role, sentences in order). A sentence is its phrase key, and the fact it needs (None: needs nothing).
TOPICS = [
    ('race', 'race', [('form_hello', None), ('form_length_min', 'race_min'), ('form_length_laps', 'race_laps'),
                      ('form_grid', 'class_position'), ('form_field', 'class_cars')]),
    # The field, always the second call: by then every car is rolling, so the cars that never joined are known
    # (on the grid the strength of field was told before the field was complete). Strength of field of the whole
    # grid, or of the own class with several classes; where the iRating ranks the driver, and the place to beat.
    ('field', 'race', [('form_sof', 'sof'), ('form_sof_class', 'class_sof'),
                       ('form_rating_rank', 'rating_rank'), ('form_rating_target', 'rating_target'), ('form_rating_win', 'rating_win')]),
    # The last time at this track with this car: what it was like, and where the time went.
    # The second to the tenth time are counted; from the eleventh on it is simply a track the driver knows well.
    ('history', 'race', [('form_hist_first', 'hist_first'), ('form_hist_nth', 'hist_nth'), ('form_hist_familiar', 'hist_familiar'),
                         ('form_hist_best', 'hist_known'), ('form_lap', 'hist_lap'),
                         ('form_hist_temp_lower', 'hist_temp_lower'), ('form_hist_temp_higher', 'hist_temp_higher'), ('form_hist_temp_same', 'hist_temp_same')]),
    ('history_race', 'race', [('form_hist_pos', 'hist_pos'), ('form_hist_loss', 'hist_loss_turn'), ('form_hist_loss_also', 'hist_loss_turn2')]),
    ('fuel', 'strategy', [('form_fuel', 'fuel_l'), ('form_pit_speed', 'pit_speed_kph'), ('form_pit_loss', 'pit_transit_s')]),
    ('start', 'spotter', [('form_rolling', None), ('form_hold_station', None), ('form_first_corner', None)]),
    ('tyres', 'coach', [('form_cold_tyres', None), ('form_cold_brakes', None)]),
    ('weather', 'race', [('form_track_temp', 'track_temp_c'), ('form_air_temp', 'air_temp_c'), ('form_wet', 'wet'), ('form_dry', 'dry')]),
    ('rules', 'race', [('form_incident_limit', 'incident_limit'), ('form_incident_penalty', 'incident_penalty'),
                       ('form_incident_dq', 'incident_dq'), ('form_multiclass', 'multiclass')]),
    ('radio', 'race', [('form_ask', None), ('form_calls', None)]),
]
CLOSING = ('closing', 'race', [('form_ready', None), ('form_good_luck', None)])
VALUE_NAMES = {'race_min': 'min', 'race_laps': 'laps', 'class_position': 'pos', 'class_cars': 'count', 'fuel_l': 'liters',
               'pit_speed_kph': 'kph', 'pit_transit_s': 'sec', 'track_temp_c': 'temp', 'air_temp_c': 'temp', 'incident_limit': 'points',
               'incident_penalty': 'points', 'incident_dq': 'points',
               'hist_nth': 'nth', 'hist_lap': 'lap', 'hist_pos': 'pos', 'hist_temp_lower': 'temp', 'hist_temp_higher': 'temp',
               'hist_loss_turn': 'turn', 'hist_loss_turn2': 'turn', 'sof': 'rating', 'class_sof': 'rating',
               'rating_rank': 'pos', 'rating_target': 'pos'}
ALWAYS = ('field',)          # said whenever there are calls enough for it, right after the race itself
DEFAULT_CALLS, MAX_CALLS = 5, len(TOPICS) + 1


def finite(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def grid_topics(position, *, multiclass=False):
    """Front-row calls for the overall grid, or the own class in a multiclass race."""
    if position not in (1, 2):
        return TOPICS
    prefix = 'form_class_' if multiclass else 'form_'
    greeting = prefix + ('pole' if position == 1 else 'front_row')
    station = prefix + ('pole_station' if position == 1 else 'front_station')
    return [(name, role, [(greeting if key == 'form_hello' else
                          station if key == 'form_hold_station' else
                          'form_front_rolling' if key == 'form_rolling' else key, need)
                         for key, need in sentences]) for name, role, sentences in TOPICS]


def usable(topic, known):
    """The sentences of a topic that can be said with what is known, or [] when it is not worth a call."""
    name, role, sentences = topic
    chosen = [(key, {VALUE_NAMES[need]: known[need]} if need in VALUE_NAMES else {}) for key, need in sentences if need is None or need in known]
    # A topic built on measured facts is skipped when none of them is known: its opening words alone say nothing.
    measured = [need for _, need in sentences if need is not None]
    return [] if measured and not any(need in known for need in measured) else chosen


SOF_MIN_CARS = 2


def strength_of_field(ratings):
    """iRacing's strength of field: 1600/ln2 * ln(n / sum(2^(-iR/1600))), over the cars with a rating.

    None with fewer than two rated cars: one driver is not a field, and an unrated grid (AI, the pace car)
    says nothing about it.
    """
    rated = [value for value in (finite(r) for r in ratings) if value is not None and 0 < value < 20000]
    if len(rated) < SOF_MIN_CARS:
        return None
    return 1600 / math.log(2) * math.log(len(rated) / sum(2 ** (-value / 1600) for value in rated))


def win_chance(mine, theirs):
    """The chance to finish ahead of a driver, from the two iRatings, as iRacing's rating calculators have it."""
    base = 1600 / math.log(2)
    a, b = math.exp(-mine / base), math.exp(-theirs / base)
    return (1 - a) * b / ((1 - b) * a + (1 - a) * b)


def rating_goal(mine, others):
    """(rank by iRating in the class, the lowest place that still gains iRating) or (None, None).

    iRating moves with the drivers beaten against the number expected from the ratings: finishing at place p
    beats n - p of the field, so it goes up when n - p is above the expected count. An estimate: iRacing does
    not publish its formula, and the field can still change before the start.
    """
    mine = finite(mine)
    rated = [value for value in (finite(r) for r in others) if value is not None and 0 < value < 20000]
    if mine is None or not 0 < mine < 20000 or len(rated) < 2:
        return None, None
    field = len(rated) + 1
    rank = 1 + sum(value > mine for value in rated)
    expected = sum(win_chance(mine, value) for value in rated)
    target = math.ceil(field - expected) - 1           # the largest place p with field - p > expected
    return rank, (target if 1 <= target <= field else None)


class RaceHistory:
    """How each race ended, per car and track, in one small JSON file beside the database.

    Written when the car takes the chequered flag: the class place, the best lap and the track
    temperature. The formation lap of the next race there looks back at it.
    """
    VERSION, KEEP = 1, 20

    def __init__(self, path=None):
        self.path, self.lock, self.data = Path(path) if path else None, threading.Lock(), None

    def _load(self):
        if self.data is None:
            try:
                found = json.loads(self.path.read_text(encoding='utf-8')) if self.path else {'version': self.VERSION}
                if not isinstance(found, dict) or found.get('version') != self.VERSION or not self._usable(found):
                    raise ValueError('Unrecognized race history')
                self.data = found
            except FileNotFoundError:
                self.data = {}
            except (ValueError, RecursionError):
                if not set_aside(self.path):
                    return {'races': {}, 'records': {}}
                self.data = {}
            except OSError:
                # No cache on failure: retry on the next read, never replace unread history.
                return {'races': {}, 'records': {}}
            self.data.setdefault('version', self.VERSION)
            self.data.setdefault('races', {})
            self.data.setdefault('records', {})
        return self.data

    @staticmethod
    def _usable(found):
        """Every level that add() and last() use. One wrong value would stop each later race as well."""
        races, records = found.get('races', {}), found.get('records', {})
        return (isinstance(races, dict) and all(isinstance(rows, list) and all(isinstance(r, dict) for r in rows)
                                                for rows in races.values())
                and isinstance(records, dict) and all(
                    isinstance(r, dict) and isinstance(r.get('seen'), list) and isinstance(r.get('recent'), list)
                    and 'best_s' in r and (r['best_s'] is None or finite(r['best_s']) is not None) for r in records.values()))

    @staticmethod
    def key(identity):
        car, track = str(identity.get('car_id') or '').strip(), str(identity.get('track_id') or '').strip()
        base = f"{car}|{track}|{identity.get('track_config') or ''}" if car and track else None
        return f"{identity['game']}|{base}" if base and identity.get('game') else base

    def add(self, identity, result):
        key = self.key(identity or {})
        if not key:
            return False
        entry = {name: finite(result.get(name)) for name in ('class_position', 'class_cars', 'best_lap_s', 'track_temp_c')}
        entry.update({key: result.get(key) for key in ('id', 'game', 'start_position', 'start_source', 'status', 'provisional',
                                                      'overall_start', 'overall_finish', 'qualifying', 'valid_laps', 'position_source') if key in result})
        entry['at'] = finite(result.get('at')) or time.time()
        with self.lock:
            from copy import deepcopy
            data = self._load()
            if self.data is None:
                return False
            if self.path:
                data = deepcopy(data)
            races = data['races'].setdefault(key, [])
            if entry.get('id'):
                races[:] = [r for r in races if r.get('id') != entry['id']]
            races.append(entry)
            del races[:-self.KEEP]
            records = data['records'].setdefault(key, {'best_s': None, 'recent': [], 'seen': []})
            for lap in result.get('valid_laps') or []:
                lap_id = str(result.get('id')) + ':' + str(lap.get('lap'))
                seconds = finite(lap.get('time'))
                if lap_id in records['seen'] or seconds is None or not 20 < seconds < 1800:
                    continue
                records['seen'] = (records['seen'] + [lap_id])[-200:]
                records['recent'] = (records['recent'] + [lap])[-100:]
                records['best_s'] = min(records['best_s'] or seconds, seconds)
            if self.path:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = self.path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
                    temporary.replace(self.path)
                except OSError:
                    return False
                self.data = data
        return True

    def last(self, identity):
        key = self.key(identity or {})
        with self.lock:
            races = self._load()['races'].get(key) or [] if key else []
            return dict(races[-1]) if races else None

    def count(self, identity):
        key = self.key(identity or {})
        with self.lock:
            return len(self._load()['races'].get(key) or []) if key else 0

    def records(self, identity):
        from copy import deepcopy
        with self.lock:
            return deepcopy(self._load()['records'].get(self.key(identity)) or {})


FAMILIAR_FROM = 11      # from this time at a track on, it is no longer counted


def history_facts(race, analysed, track_temp_c, races=0, known=True):
    """What can be said about the last time here, from the last race (race) and the last analysed session (analysed).

    races is how many races were kept for this car and track; with the analysed sessions it tells how well
    the track is known. known=False means the records could not be read, and then nothing is claimed.
    """
    race, analysed = race or {}, analysed or {}
    visits = max(int(races or 0), int(finite(analysed.get('sessions')) or 0), 1 if race or analysed.get('best_lap_s') else 0)
    # The newer of the two knows the lap and the temperature of "last time"; only a race knows the place.
    newer = race if (finite(race.get('at')) or 0) >= (finite(analysed.get('at')) or 0) and finite(race.get('best_lap_s')) else analysed
    lap, then, now = finite(newer.get('best_lap_s')), finite(newer.get('track_temp_c')), finite(track_temp_c)
    place = finite(race.get('class_position'))
    difference = round(now - then) if lap and then is not None and now is not None else None
    turns = [turn for turn in analysed.get('losses') or [] if turn][:2]
    return {
        'hist_first': known and visits == 0,
        'hist_nth': visits + 1 if 1 <= visits < FAMILIAR_FROM - 1 else None, 'hist_familiar': visits >= FAMILIAR_FROM - 1,
        'hist_known': bool(lap and 20 < lap < 1800), 'hist_lap': lap if lap and 20 < lap < 1800 else None,
        'hist_pos': place if place and place > 0 and newer is race and race.get('provisional') is not True
                           and race.get('status') not in ('DNF', 'DSQ') else None,
        'hist_temp_lower': -difference if difference is not None and difference <= -2 else None,
        'hist_temp_higher': difference if difference is not None and difference >= 2 else None,
        'hist_temp_same': difference is not None and abs(difference) < 2,
        'hist_loss_turn': turns[0] if turns else None, 'hist_loss_turn2': turns[1] if len(turns) > 1 else None,
    }


class FormationBrief:
    ROLLING_MPS = 5.          # slower than this the car is waiting on the grid, not on its formation lap
    GRID_STOP_MPS, GRID_HOLD_S, GRID_GAP_S = .5, .75, .5
    FIRST_AT, LAST_AT = .02, .78   # of the lap driven: where the first call and the send-off belong
    PAUSE_S = 6.              # at least this much quiet after a call, however the lap is paced
    SENTENCE_S = 3.2          # how long a sentence is taken to last
    LINE_TIME_SHORTAGE = '스타트라인까지 남은 시간이 부족해 남은 안내를 생략했습니다.'
    POSITION_UNCERTAIN = '위치 점프 또는 연결 공백으로 이번 구간의 안내를 중지했습니다.'

    def __init__(self, calls=DEFAULT_CALLS):
        self.calls = calls
        self.reset()

    def reset(self):
        self.run = None
        self.plan = None          # the topics of this formation lap, in the order they are said
        self.said = 0
        self.next_at = 0.
        self.driven = 0.
        self.last_pct = None
        self.origin = None
        self.span = None
        self.last_at = None
        self.active = False
        self.blocked = None
        self.completed = False
        self.planned_calls = self.calls
        self.corrections = self.crossings = self.queued = 0
        self.last_speed = self.block_code = self.track_length = None
        self.interrupted = False
        self.waiting_for_radio = False
        self._first_roll = False
        self._grid_wait = None

    def _grid_rollout(self, at, speed, pct, length):
        """Keep the jump veto until a stationary grid and a continuous rollout are both observed."""
        since, anchor, stable, budget, furthest = self._grid_wait
        self._grid_wait = None
        dt = at - self.last_at
        distance = (pct - self.last_pct) * length
        if not 0 <= dt <= self.GRID_GAP_S:
            self.block_code = 'source_gap'
            return False
        if dt == 0 and (distance or speed != self.last_speed):
            return False
        # Spend the position tolerance only once, even at high sample rates.
        travel = max(speed, self.last_speed) * dt
        budget += travel
        if (distance > travel + 2. or (pct - anchor) * length > budget + 2.
                or pct < furthest - 1. / length):
            return False
        if speed <= self.GRID_STOP_MPS:
            if not anchor - 1. / length <= pct <= anchor + 1. / length:
                return False
            stable = at - since >= self.GRID_HOLD_S
            budget = 0.
        elif not stable or speed > 2 * self.ROLLING_MPS:
            return False
        elif speed >= self.ROLLING_MPS:
            return pct > anchor
        self._grid_wait = since, anchor, stable, budget, max(furthest, pct)
        self.last_at, self.last_pct, self.last_speed = at, pct, speed
        return False

    def planned(self, known, run_id):
        """This lap's calls: the race first, the send-off last, the rest drawn anew for each race."""
        count = max(0, min(MAX_CALLS, int(self.calls)))
        multiclass = bool(known.get('multiclass'))
        position = known.get('class_position' if multiclass else 'grid_position')
        ready = [topic for topic in grid_topics(position, multiclass=multiclass) if usable(topic, known)]
        if count <= 0:
            return []
        if count == 1:
            return ready[:1] or [CLOSING]
        first, others = ready[:1], ready[1:]
        room = max(0, count - 1 - len(first))
        required = (*ALWAYS, 'start') if position in (1, 2) else ALWAYS
        kept = [topic for topic in others if topic[0] in required][:room]
        others = [topic for topic in others if topic not in kept]
        wanted = room - len(kept)
        picked = set(random.Random(str(run_id)).sample(range(len(others)), min(wanted, len(others))))
        return first + kept + [topic for index, topic in enumerate(others) if index in picked] + [CLOSING]

    def step(self, sample, facts, run_id, now, *, allow_output=True):
        """The next call to say as (name, role, [(phrase key, values)]), or None."""
        if run_id != self.run:
            self.reset()
            self.run = run_id
        if self.completed:
            return None
        if sample.get('session_state') != 3:
            if sample.get('session_state') in (4, 5, 6):
                self.completed = True
            self.active = False
            self._first_roll = False
            self._grid_wait = None
            self.last_pct = self.last_at = None
            return None
        self.active = True
        if self.planned_calls != self.calls:
            self.reset()
            self.run, self.active = run_id, True
        speed, pct = finite(sample.get('speed_mps')), finite(sample.get('distance_pct'))
        valid = (sample.get('on_pit_road') is False and sample.get('on_track') is True
                 and sample.get('is_replay') is False and speed is not None and speed >= 0
                 and pct is not None and 0 <= pct < 1)
        rolling = valid and speed >= self.ROLLING_MPS
        at = finite(sample.get('session_time'))
        length = finite(facts.get('track_length_m'))
        if length and length > 0:
            self.track_length = length
        else:
            length = self.track_length
        # The first rolling frame can precede grid placement. Only its immediate
        # successor can start this check. LiveReporting can visit each frame twice.
        if sample.get('lmu_scoring_held') is True:
            # Do not advance distance or refresh the last observation on held scoring.
            # A later fresh sample still has to pass the time and continuity checks.
            self.interrupted = True
            self._grid_wait = None
            self._first_roll = False
            return None
        grid_ok = (valid and at is not None and length is not None and length > 0
                   and finite(sample.get('session_flags')) in (0, 0x10000000))
        if self._grid_wait is not None:
            if not grid_ok:
                self._grid_wait = None
                return None
            if not self._grid_rollout(at, speed, pct, length):
                return None
            # Start at the observed rolling position, with no credit for the
            # jump, slow approach or line crossing. Keep the original plan.
            self.block_code = self.blocked = None
            self.origin, self.span = pct, 1. - pct
            self.last_pct = self.last_at = None
        elif self._first_roll:
            if valid and speed <= self.GRID_STOP_MPS and .2 <= abs(pct - self.origin) <= .8:
                self._first_roll = False
                dt = at - self.last_at if at is not None else None
                self.block_code = 'position_jump' if dt is not None and 0 <= dt <= 2 else 'source_gap'
                self.blocked = self.POSITION_UNCERTAIN
                if grid_ok and 0 < dt <= self.GRID_GAP_S:
                    self._grid_wait = at, pct, False, 0., pct
                    self.last_at, self.last_pct, self.last_speed = at, pct, speed
                return None
            self._first_roll = grid_ok and (at, pct, speed) == (self.last_at, self.last_pct, self.last_speed)
        at = now if at is None else at
        # Track a slow crossing once underway, but do not start speaking at a crawl.
        if not rolling:
            if (self.last_at is None or sample.get('on_pit_road') is not False
                    or sample.get('on_track') is not True or sample.get('is_replay') is not False
                    or not 0 <= at - self.last_at <= 2):
                self.last_pct = self.last_at = None
                return None
            self.interrupted = True
            if (pct is None or not 0 <= pct < 1 or speed is None or speed <= 0
                    or not length or length <= 0):
                return None
        if self.origin is None:
            self.origin, self.span = pct, 1 - pct
            self._first_roll = grid_ok and speed <= 2 * self.ROLLING_MPS
        crossed = False
        if self.last_pct is not None:
            # A fresh scoring anchor can be a little behind the projected
            # position. Keep the furthest confirmed point, including at wrap,
            # so oscillation cannot add distance or count another crossing.
            step = pct - self.last_pct
            if step < -.5:
                step += 1.
            elif step > .5:
                step -= 1.
            continuous = 0 <= at - self.last_at <= 2
            tolerance = min(.001, 5. / length) if length and length > 0 else .001
            if continuous and -tolerance <= step < 0:
                if self.last_at != at:
                    self.corrections += 1
                self.last_at = at
                return None
            if not continuous or not 0 <= step < .2:
                self.block_code = 'position_jump' if continuous else 'source_gap'
                self.blocked = self.POSITION_UNCERTAIN
            elif (not self.interrupted or (length and length > 0 and
                    step * length <= max(self.last_speed, speed) * (at - self.last_at) + 2.)):
                self.driven += step
                crossed = pct < self.last_pct
        self.last_pct, self.last_at, self.last_speed = pct, at, speed
        self.interrupted = not rolling
        if crossed and self.blocked in (None, self.LINE_TIME_SHORTAGE):
            # A grid can be just before the line. Crossing it while the sim
            # still confirms parade laps is a continuation, not the race start.
            # Extend only after observing the crossing; late/short segments
            # retain their conservative pre-line budget. Gaps/jumps stay vetoes.
            self.crossings += 1
            self.span = self.driven + (1. - pct)
            self.blocked = self.block_code = None
        if self.blocked or not rolling:
            return None
        if not allow_output:
            return None
        known = {name: value for name, value in facts.items() if value is not None and value is not False}
        if self.plan is None:
            self.plan = self.planned(known, run_id)
        if self.said >= len(self.plan) or now < self.next_at:
            return None
        # Evenly over the lap: call k of n belongs at FIRST_AT + k/(n-1) of the way to LAST_AT.
        last = len(self.plan) - 1
        due = self.LAST_AT if last == 0 and self.plan[0] is CLOSING else self.FIRST_AT + (self.LAST_AT - self.FIRST_AT) * (self.said / last if last else 0)
        if self.driven / self.span < due:
            return None
        topic = self.plan[self.said]
        chosen = usable(topic, known)
        if not chosen:
            self.said += 1
            return None
        # Never budget more than the distance to the next line, even if
        # a stop or rejected position update left accumulated progress behind.
        remaining = min(self.span - self.driven, 1. - pct)
        if length and remaining * length / speed < len(chosen) * self.SENTENCE_S + 2:
            self.block_code = 'line_time_shortage'
            self.blocked = self.LINE_TIME_SHORTAGE
            return None
        self.said += 1
        self.next_at = now + len(chosen) * self.SENTENCE_S + self.PAUSE_S
        return topic[0], topic[1], chosen

    def diagnostics(self):
        """Bounded counters only. A queue entry is not evidence of playback."""
        return dict(calls=self.calls, planned=len(self.plan or ()), queued=self.queued,
                    crossings=self.crossings, corrections=self.corrections,
                    blocked=self.block_code, waiting_for_radio=self.waiting_for_radio,
                    completed=self.completed)

    def view(self):
        return {'planned': len(self.plan or []), 'generated': self.said, 'origin_pct': self.origin,
                'target_pct': 0., 'segment_fraction': self.span, 'driven_fraction': self.driven,
                'completed': self.completed, 'reason': self.blocked}
