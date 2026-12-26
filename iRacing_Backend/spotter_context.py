"""Conservative along-track traffic and locally checked pit-box estimates."""
from collections import deque
import math


def finite(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def position_observation(race, at, *, ingress_source_at=None):
    """Pure scoring-clock decision. Host receive leases are checked by the owner.

    ingress_source_at is the source SessionTime passed to RaceEngineer.ingest,
    for direct callers without serialized metadata; it is never a host clock.
    """
    at = finite(at)
    sample = finite(race.get('sample_time'))
    if sample is None:
        sample = finite(ingress_source_at)
    scoring = finite(race.get('scoring_sample_time')) if 'scoring_sample_time' in race else sample
    age = finite(race.get('position_age_s')) if 'position_age_s' in race else 0.
    reason = None
    if race.get('position_source') == 'HELD':
        reason = 'HELD_SCORING'
    elif at is None or sample is None or scoring is None or age is None:
        reason = 'SCORING_CLOCK_MISSING'
    elif not 0 <= at - sample <= 2 or not 0 <= at - scoring <= 2 or not 0 <= age <= 2:
        reason = 'SCORING_STALE_OR_REWOUND'
    elif not race.get('cars'):
        reason = 'POSITIONS_MISSING'
    return {'status': 'UNKNOWN' if reason else 'CURRENT', 'reason': reason,
            'source_time': scoring, 'source_age_s': at - scoring if at is not None and scoring is not None else None}


def progress(car):
    lap, pct = finite(car.get('lap_completed')), finite(car.get('distance_pct'))
    if (lap is None or lap < 0 or pct is None or not 0 <= pct < 1
            or car.get('on_pit_road') is not False or car.get('track_surface') != 3):
        return None
    return lap + pct


def place(car):
    """Where a car is, for deciding whether it is near. Off the track or on the
    way to the pits it has no racing progress, yet its position is measured."""
    if car.get('track_surface') in (0, 2):
        car = dict(car, track_surface=3)
    return progress(car)


def estimated_gap_s(own, car, delta, fallback_pace):
    """Time gap for a signed lap-fraction offset.

    CarIdxEstTime shares one scale only inside a class, so it is used for
    same-class cars when it agrees with the distance offset. Everything else
    stays the distance-times-pace estimate.
    """
    fallback = abs(delta) * fallback_pace if fallback_pace else None
    lap = finite(own.get('class_est_lap_s'))
    a, b = finite(own.get('est_time_s')), finite(car.get('est_time_s'))
    if (lap is None or not 20 < lap < 1800 or a is None or b is None or own.get('class_id') is None
            or car.get('class_id') != own.get('class_id') or not 0 <= a <= lap * 1.2 or not 0 <= b <= lap * 1.2):
        return fallback
    gap = (b - a + lap / 2) % lap - lap / 2
    expected = delta * lap
    if gap * delta < 0 or abs(gap - expected) > max(1.5, abs(expected) * .35):
        return fallback
    return abs(gap)


def time_at(track, value):
    """When a car was at this point of its run, from its recent 1Hz positions. None outside what was seen."""
    points = list(track)
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if p0 <= value <= p1:
            return t0 if p1 <= p0 else t0 + (t1 - t0) * (value - p0) / (p1 - p0)
    return None


class TrafficApproach:
    """Cars near the player and whether they are really getting closer.

    Closing is judged on the gap in seconds: how long ago the car in front passed the point where the car
    behind is now. The gap in metres shrinks in every braking zone while a car simply follows, which used to
    be called as an approach again and again (2026-10-12: 32 calls in a 25 minute race).
    """
    TRACK_S = 20          # seconds of positions kept for every car
    TREND_S = 4.          # the gap must be watched this long before a trend is believed
    CLOSING_RATE = .02    # seconds of gap lost per second
    CLOSING_DROP_S = .15  # and at least this much in all, above the noise of 1Hz positions
    NEAR_S, NEAR_ETA_S, FAR_ETA_S = 2.5, 45., 15.

    def __init__(self):
        self.reset()

    def reset(self):
        self.observations = {}
        self.tracks = {}
        self.armed = {}
        self.nearby = []
        self.unmeasured = set()
        self.updated_at = None
        self.source_at = None
        self.source_age = None
        self.available = False
        self._traffic_view = None

    def ingest(self, race, now):
        wall_at = now
        decision = position_observation(race, race.get('sample_time'))
        source_at = decision['source_time']
        # Revocation precedes duplicate detection: repeated metadata can become HELD.
        if decision['status'] != 'CURRENT':
            self.reset()
            return
        if self.updated_at is not None and not 0 <= wall_at-self.updated_at < 2:
            self.reset()
        if source_at is not None:
            if self.source_at == source_at:
                return
            if self.source_at is not None and source_at < self.source_at:
                self.reset()
            now = source_at
        cars = race.get('cars') or []
        own = next((c for c in cars if c.get('idx') == race.get('player_idx')), {})
        own_progress = progress(own)
        own_pace = finite(own.get('last_lap_s'))
        if own_pace is None or not 20 < own_pace < 1800:
            own_pace = None
        if own_progress is None or own.get('class_id') is None:
            self.reset()
            return
        self.updated_at, self.available, self.source_at = wall_at, True, source_at
        self.source_age = decision['source_age_s']
        # Lap counts only describe race order; practice/qualifying counts are unrelated.
        race_session = str(race.get('session_type') or '').lower() == 'race'
        own_class_pace = finite(own.get('class_est_lap_s'))
        observations, nearby, armed, tracks = {}, [], {}, {}
        self.unmeasured = set()
        for car in cars:
            current = progress(car)
            if current is None or car.get('idx') is None:
                continue
            track = self.tracks.get(car['idx'], deque(maxlen=self.TRACK_S))
            if track and (not .4 <= now - track[-1][0] <= 2 or not 0 <= current - track[-1][1] <= (now - track[-1][0]) / 20):
                track = deque(maxlen=self.TRACK_S)
            track.append((now, current))
            tracks[car['idx']] = track
        self.tracks = tracks
        own_track = tracks.get(own.get('idx'), ())
        for car in cars:
            current = progress(car)
            if car.get('idx') == own.get('idx') or current is None or car.get('class_id') is None:
                continue
            relative = current - own_progress
            delta = (relative + .5) % 1 - .5
            if abs(delta) < .0001 or own_pace and abs(delta) * own_pace > 12:
                # One long lap of our own must not hide a car that is close at a normal pace.
                paces = [p for p in map(finite, (own_pace, own_class_pace, car.get('last_lap_s'), car.get('class_est_lap_s')))
                         if p is not None and 20 < p < 1800]
                passed = time_at(own_track, own_progress + delta) if delta < .0001 else None
                if delta < .0001 and abs(delta) * min(paces, default=0) <= 12 or passed is not None and now - passed <= 12:
                    self.unmeasured.add(car['idx'])
                continue
            side = 'ahead' if delta > 0 else 'behind'
            history = self.observations.get(car['idx'], deque(maxlen=8))
            if history:
                previous = history[-1]
                dt = now - previous['at']
                if (not .4 <= dt <= 2 or previous['side'] != side
                        or not 0 <= current - previous['car'] <= dt / 20
                        or not 0 <= own_progress - previous['own'] <= dt / 20):
                    history = deque(maxlen=8)
            # Seconds between the two cars at the same point of the track (whole laps between them left out).
            passed = (time_at(own_track, own_progress + delta) if side == 'behind'
                      else time_at(tracks.get(car['idx'], ()), current - delta))
            seconds = now - passed if passed is not None else None
            history.append({'at': now, 'gap': abs(delta), 'side': side, 'car': current, 'own': own_progress, 'seconds': seconds})
            observations[car['idx']] = history
            closing, eta = False, None
            timed = [h for h in history if h['seconds'] is not None]
            if len(timed) >= 3 and timed[-1]['at'] - timed[0]['at'] >= self.TREND_S:
                drop = timed[0]['seconds'] - timed[-1]['seconds']
                rate = drop / (timed[-1]['at'] - timed[0]['at'])
                closing = (rate >= self.CLOSING_RATE and drop >= self.CLOSING_DROP_S
                           and timed[-1]['seconds'] <= min(h['seconds'] for h in timed[:-1]) + .05)
                if closing:
                    eta = seconds / rate
            other_pace = finite(car.get('last_lap_s'))
            other_class_pace = finite(car.get('class_est_lap_s'))
            different = car['class_id'] != own['class_id']
            if (own_class_pace is not None and other_class_pace is not None
                    and 20 < own_class_pace < 1800 and 20 < other_class_pace < 1800):
                # One spin or out-lap must not relabel a whole class.
                pace_difference = own_class_pace - other_class_pace
            else:
                pace_difference = own_pace - other_pace if own_pace and other_pace is not None and 20 < other_pace < 1800 else None
            kind = 'other_class' if different else 'same_class'
            lap_offset = round(relative - delta) if race_session else None
            key = None
            if different and pace_difference is not None:
                if pace_difference >= max(2, (own_class_pace or own_pace or 0) * .02):
                    kind = 'faster_class'
                    if side == 'behind': key = 'traffic_faster_behind'
                elif pace_difference <= -max(2, (own_class_pace or own_pace or 0) * .02):
                    kind = 'slower_class'
                    if side == 'ahead': key = 'traffic_slower_ahead'
            elif not different and race_session:
                if lap_offset >= 1:
                    kind = 'lapping_car'
                    if side == 'behind': key = 'traffic_lapping_behind'
                elif lap_offset <= -1:
                    kind = 'lapped_car'
                    if side == 'ahead': key = 'traffic_lapped_ahead'
            gap = seconds if seconds is not None else estimated_gap_s(own, car, delta, own_pace)
            if seconds is None and side == 'behind':
                self.unmeasured.add(car['idx'])  # there, but nobody can say yet how close
            if gap is None or gap > 12:
                continue
            # One call when a car arrives on the bumper; it re-arms after dropping back.
            arrived = side == 'behind' and gap <= .5 and len(history) >= 2 and self.armed.get(car['idx'], True)
            armed[car['idx']] = not arrived and (self.armed.get(car['idx'], True) or side != 'behind' or gap >= .8)
            nearby.append({'idx': car['idx'], 'name': car.get('name'), 'class_name': car.get('class_name'),
                           'side': side, 'kind': kind, 'laps_ahead': lap_offset, 'gap_estimate_s': round(gap, 1),
                           'close': side == 'behind' and gap <= .7, 'close_key': 'close_behind' if arrived else None,
                           'approaching': closing, 'catch_estimate_s': round(eta, 1) if eta is not None else None,
                           'time_gap_s': round(seconds, 2) if seconds is not None else None,
                           'gap_source': 'PASSAGE_HISTORY' if seconds is not None else 'PACE_ESTIMATE',
                           'observed_at': now,
                           'position_samples': min(len(own_track), len(tracks.get(car['idx'], ()))),
                           'timing_samples': len(timed),
                           'preparation_reason': None if seconds is not None else 'PASSAGE_HISTORY_WARMUP',
                           'call_key': key if closing and (eta <= self.FAR_ETA_S or seconds <= self.NEAR_S and eta <= self.NEAR_ETA_S) else None})
        self.observations, self.nearby, self.armed = observations, nearby, armed

    def view(self, now):
        fresh = (self.updated_at is not None and 0 <= now - self.updated_at < 2
                 and self.source_age is not None and 0 <= self.source_age + now - self.updated_at <= 2)
        cached = self._traffic_view
        if cached and cached[0] is self.nearby and cached[1] == fresh:
            return cached[2]
        nearby = sorted(self.nearby, key=lambda c: c['gap_estimate_s']) if fresh else []
        view = {'available': self.available and fresh,
                'source_time': self.source_at,
                'preparation_reason': ('STALE_OR_MISSING_POSITIONS' if not self.available or not fresh else
                                       'PASSAGE_HISTORY_WARMUP' if not nearby else None),
                'ahead': next((c for c in nearby if c['side'] == 'ahead'), None),
                'behind': next((c for c in nearby if c['side'] == 'behind'), None), 'nearby': nearby}
        self._traffic_view = self.nearby, fresh, view
        return view


def _traffic_pace(own, race):
    # A 780 m oval has real 19 s laps. Only accept short laps at plausible measured lengths.
    length = finite(race.get('track_length_m'))
    for field in ('last_lap_s', 'class_est_lap_s'):
        pace = finite(own.get(field))
        if pace is not None and (20 < pace < 1800 or 10 <= pace <= 20 and length and 0 < length <= pace * 100):
            return pace
    return None


def traffic_context(race, at):
    """Observation context for a corner, never an attribution of a time loss.

    Reuse the traffic watch's 2.5 s proximity window. Incomplete coverage is
    UNKNOWN; it cannot silently become a solo reference.
    """
    stamp = finite(race.get('sample_time'))
    cars = [c for c in race.get('cars') or [] if not c.get('is_pace_car')]
    own = next((c for c in cars if c.get('idx') == race.get('player_idx')), {})
    pct = finite(own.get('distance_pct'))
    if stamp is None or at is None or not 0 <= at - stamp <= 2 or pct is None or progress(own) is None:
        return 'UNKNOWN'
    if position_observation(race, at)['status'] != 'CURRENT':
        return 'UNKNOWN'
    pace, unknown = _traffic_pace(own, race), False
    for car in cars:
        if car is own or car.get('on_pit_road') is True:
            continue
        if place(car) is None or pace is None:
            unknown = True          # without a pace no distance can be called clear. Nobody else needs none
            continue
        delta = (car['distance_pct'] - pct + .5) % 1 - .5
        if abs(delta) * pace <= TrafficApproach.NEAR_S:
            return 'TRAFFIC_PRESENT'
    return 'UNKNOWN' if unknown else 'SOLO'


def comparison_traffic_context(race, at, car_left_right):
    """Comparison only: measured rear proximity is not inferred defensive intent.

    Reuse the existing complete-coverage, source-clock and NEAR_S contract.
    Explicit side clearance remains required; LR0 is not observed clearance.
    Shared traffic_context/progress and every control/slip consumer stay strict.
    """
    if car_left_right != 1:
        return 'BLOCKED' if car_left_right in (2,3,4,5,6) else 'UNKNOWN'
    return lap_traffic_context(race, at)


def lap_traffic_context(race, at, *, immediate=False):
    """Lap-only exception; never changes shared learning/controls eligibility.

    Use the existing source clock, progress validation and 2.5 s proximity
    window. Only the immediate numeric call can distinguish validated
    front proximity from a block. Check all cars before permitting it.
    """
    if race.get('game') == 'lmu' and position_observation(race, at)['status'] != 'CURRENT':
        return 'UNKNOWN'
    stamp = finite(race.get('sample_time'))
    cars = [c for c in race.get('cars') or [] if not c.get('is_pace_car')]
    own = next((c for c in cars if c.get('idx') == race.get('player_idx')), {})
    if (stamp is None or at is None or not 0 <= at - stamp <= 2 or progress(own) is None
            or race.get('position_age_s') is not None and not 0 <= race['position_age_s'] <= 2):
        return 'UNKNOWN'
    pace = _traffic_pace(own, race)
    if pace is None:
        return 'UNKNOWN'
    front = rear = False
    for car in cars:
        if car is own or car.get('on_pit_road') is True:
            continue
        # Both adapters normalize these explicit non-contact states. Missing
        # surface and conflicting pit-lane coverage remain unknown.
        if race.get('game') in ('iracing', 'lmu') and car.get('track_surface') in (-1, 1):
            continue
        if place(car) is None:
            return 'UNKNOWN'
        delta = (car['distance_pct'] - own['distance_pct'] + .5) % 1 - .5
        if abs(delta) * pace <= TrafficApproach.NEAR_S:
            if abs(delta) <= .0001 or (delta > 0 and not immediate):
                return 'BLOCKED'
            if delta > 0:
                front = True
            else:
                rear = True
    if front:
        return 'FRONT_NEAR'
    return 'REAR_ONLY' if rear else 'CLEAR'


class HazardWatch:
    """Off-track or nearly stopped cars a few seconds ahead, from 1Hz positions.

    Only measured position and surface state are used. A single wide moment
    is ignored: off-track needs two observations, slow needs a measured
    interval, and the player must be at racing speed.

    "Slow" is judged against the place the car is in, never against the player:
    a car in a hairpin is slower than a player on the straight behind it and is
    no hazard. The usual pace of each stretch is learned from every car seen
    there; until a stretch is known only a car that has all but stopped is called.
    """
    BINS, KNOWN, SLOW, STOPPED = 200, 8, .35, .1
    LMU_MIN_PLAYER_MPS, LMU_STOPPED_MPS, LMU_MAX_GAP_M = 20., 3., 300.

    def __init__(self):
        self.rates = {}
        self.scope = None
        self.epoch = 0
        self.reset()

    def usual(self, pct):
        """Typical progress per second on this stretch, or None while it is not known."""
        seen = self.rates.get(int(pct * self.BINS) % self.BINS)
        return sorted(seen)[len(seen) * 3 // 4] if seen and len(seen) >= self.KNOWN else None

    def reset(self):
        self.epoch += 1
        self.previous = {}
        self.first_lap = None
        self.hazards = []
        self.updated_at = None
        self.source_at = None
        self.source_age = None

    def ingest(self, race, now, *, run_id=None, game=None):
        scope = (game or race.get('game'), run_id, race.get('track_name'), race.get('track_config'))
        if scope != self.scope:
            self.reset()
            self.rates.clear()
            self.scope = scope
        decision = position_observation(race, race.get('sample_time'))
        source_at = decision['source_time']
        if (decision['status'] != 'CURRENT' or finite(now) is None
                or self.source_at is not None and source_at < self.source_at
                or self.updated_at is not None and not 0 <= now - self.updated_at < 2):
            self.reset()
        if decision['status'] != 'CURRENT' or finite(now) is None:
            return
        if self.source_at == source_at and self.first_lap is None:
            return
        cars = race.get('cars') or []
        own = next((c for c in cars if c.get('idx') == race.get('player_idx')), {})
        own_pct = finite(own.get('distance_pct'))
        pace = _traffic_pace(own, race)
        if (scope[0] == 'lmu' and race.get('game', scope[0]) == 'lmu'
                and pace is None):
            self._lmu_first_lap(race, own, now, decision)
            return
        if self.first_lap is not None:
            self.reset()
        if (own_pct is None or not 0 <= own_pct < 1 or own.get('on_pit_road') is not False
                or own.get('track_surface') != 3 or pace is None):
            self.reset()
            return
        old_own = self.previous.get(own['idx'])
        current, hazards = {own['idx']: {'at': source_at, 'pct': own_pct, 'surface': 3}}, []
        for car in cars:
            pct, surface = finite(car.get('distance_pct')), car.get('track_surface')
            if (car.get('idx') == own['idx'] or pct is None or not 0 <= pct < 1
                    or car.get('on_pit_road') is not False or surface not in (0, 3)):
                continue
            current[car['idx']] = {'at': source_at, 'pct': pct, 'surface': surface}
            gap = ((pct - own_pct + .5) % 1 - .5) * pace
            old = self.previous.get(car['idx'])
            if not old or not .4 <= source_at - old['at'] <= 2:
                continue
            moved = (pct - old['pct'] + .5) % 1 - .5
            rate = moved / (source_at - old['at'])
            usual = self.usual(pct)
            if surface == 3 and old['surface'] == 3 and 0 < moved < .05:
                self.rates.setdefault(int(pct * self.BINS) % self.BINS, deque(maxlen=30)).append(rate)
            if not 1.5 <= gap <= 10 or not old_own or old['at'] != old_own['at']:
                continue
            own_moved = (own_pct - old_own['pct'] + .5) % 1 - .5
            if own_moved * pace / (source_at - old['at']) < .5:
                continue
            slow = rate < self.STOPPED / pace or (usual is not None and rate < usual * self.SLOW)
            kind = ('hazard_off_ahead' if surface == 0 and old['surface'] == 0
                    else 'hazard_slow_ahead' if surface == 3 and slow else None)
            if kind:
                hazards.append({'idx': car['idx'], 'name': car.get('name'), 'kind': kind,
                                'evidence_epoch': self.epoch, 'gap_estimate_s': round(gap, 1), 'distance_pct': pct})
        self.previous, self.updated_at = current, now
        self.source_at, self.source_age = source_at, decision['source_age_s']
        self.hazards = sorted(hazards, key=lambda h: h['gap_estimate_s'])

    @staticmethod
    def _lmu_positions(cars, player):
        """Only rivals may be off track. Keep that evidence local to this watch."""
        positions, seen = {}, set()
        for car in cars:
            idx = car.get('idx')
            if type(idx) is not int or idx < 0:
                continue
            if idx in seen:
                return {}
            seen.add(idx)
            lap, pct = finite(car.get('lap_completed')), finite(car.get('distance_pct'))
            surface, cls = finite(car.get('track_surface')), finite(car.get('class_id'))
            if (lap is None or not lap.is_integer() or lap < 0 or pct is None or not 0 <= pct < 1
                    or car.get('on_pit_road') is not False or surface not in (0, 3)
                    or (surface == 0 and (idx == player or cls is None or cls <= 0 or not cls.is_integer()))
                    or car.get('is_pace_car') or car.get('is_ghost') or car.get('is_spectator')
                    or ('position' in car and (finite(car['position']) or 0) <= 0)):
                continue
            # A wrap must agree with the lap counter.
            positions[idx] = (lap + pct, cls, surface, car.get('name'))
        return positions

    def recheck_first_lap(self, sample):
        """Withdraw only yellow-dependent calls when a local flag clears."""
        if self.first_lap is None:
            return
        if sample.get('track_surface') != 3:
            self.reset()
        elif not int(sample.get('session_flags') or 0) & 0x8:
            self.hazards = [h for h in self.hazards if h['kind'] != 'hazard_off_ahead']

    def _lmu_first_lap(self, race, own, now, decision):
        """Use only measured approach before a lap time exists, including the out-lap."""
        length = finite(race.get('track_length_m'))
        sample, source = race['sample_time'], decision['source_time']
        player = race.get('player_idx')
        key = (player, length, race.get('session_type'))
        projected = race.get('position_source') == 'EXTRAPOLATED'
        flags = finite(race.get('flags', 0))
        positions = self._lmu_positions(race['cars'], player)
        if (length is None or not 1000 <= length <= 30000 or race.get('state', 4) != 4
                or flags is None or not flags.is_integer() or flags < 0 or int(flags) & 0xC011
                or type(player) is not int or player not in positions or finite(own.get('lap_completed')) not in (0, 1)
                or not (race.get('position_source') == 'OBSERVED' or projected and 'scoring_sample_time' in race)
                or decision['source_age_s'] > .5 or race.get('position_age_s', 0) > .5):
            self.reset()
            return
        yellow = int(flags) & 0x8
        if self.previous or (self.first_lap and self.first_lap[0] != key):
            self.reset()
        old = self.first_lap
        if old and source == self.source_at:
            if (sample < old[1] or old[2].keys() != positions.keys()
                    or (sample == old[1] and positions != old[2])
                    or (not yellow and any(h['kind'] == 'hazard_off_ahead' for h in self.hazards))):
                self.reset()
            return
        self.first_lap = key, sample, positions
        previous_source = self.source_at
        self.source_at, self.source_age = source, decision['source_age_s']
        self.updated_at, self.hazards = now, []
        # LMU projects distances to sample_time. Require two distinct scoring
        # anchors as well, so projection alone cannot confirm a stopped car.
        if not old or not .4 <= source - previous_source <= 2:
            return
        dt, previous = sample - old[1], old[2]
        here, cls, _, _ = positions[player]
        before, old_cls, _, _ = previous[player]
        if not .4 <= dt <= 2 or cls != old_cls:
            return
        # Discard floating-point noise from fractional laps at inclusive limits.
        if not self.LMU_MIN_PLAYER_MPS <= round((here - before) * length / dt, 6) <= 105:
            return
        for idx, (there, cls, surface, name) in positions.items():
            if idx == player or idx not in previous or (surface == 0 and not yellow):
                continue
            prior, old_cls, old_surface, _ = previous[idx]
            if (cls != old_cls or surface != old_surface
                    or not 0 <= round((there - prior) * length / dt, 6) <= self.LMU_STOPPED_MPS):
                continue
            gap = round(((there - here + .5) % 1 - .5) * length, 6)
            old_gap = round(((prior - before + .5) % 1 - .5) * length, 6)
            if not 0 < gap <= self.LMU_MAX_GAP_M or old_gap <= gap:
                continue
            eta = gap * dt / (old_gap - gap)
            if 1.5 <= eta <= 10:
                kind = 'hazard_off_ahead' if surface == 0 else 'hazard_slow_ahead'
                self.hazards.append({'idx': idx, 'name': name, 'kind': kind,
                                     'evidence_epoch': self.epoch, 'gap_estimate_s': round(eta, 1), 'distance_pct': there % 1})
        self.hazards.sort(key=lambda h: h['gap_estimate_s'])

    def view(self, now):
        return self.hazards if (self.updated_at is not None and finite(now) is not None
            and 0 <= now - self.updated_at < 2 and self.source_age is not None
            and 0 <= self.source_age + now - self.updated_at <= 2) else []


class PitBoxGuide:
    """Uses lap-distance projection, checked against actual pit-lane motion.

    A fresh entry and at least 15m of consistent motion are required. Never
    infers a box after towing, a jump, a reversal or an invalid SDK position.
    Distances remain estimates even when the local projection is consistent.
    """
    THRESHOLDS = (200, 100, 50, 10)  # No 20 m: the 10 m call cut it off almost every time.
    BRAKE_EVIDENCE_M = 80.

    def __init__(self):
        self.reset()

    def reset(self):
        self.last = None
        self.identity = None
        self.entered = False
        self.blocked = False
        # iRacing occasionally exposes one out-of-range LapDistPct value at
        # the finish line.  Keep that frame pending until the next observed
        # frame proves that the car continued forwards.  LMU never uses this
        # recovery path.
        self.boundary_pending = None
        self.boundary_recovered = False
        self.travel, self.projected = 0., 0.
        self.distance = None
        self.reason = '피트 진입 대기'
        self.crossed = set()
        self.last_threshold = None
        self.brake_observed = False
        self.brake_seen = False

    @staticmethod
    def _forward_delta(old_pct, new_pct, length):
        return ((new_pct - old_pct + .5) % 1 - .5) * length

    def _boundary_candidate(self, sample, metadata, now, length, pct, speed):
        """Return a wrapped position only for a tiny, one-frame iRacing glitch.

        This is deliberately a current-frame check.  It does not repair the
        frame or announce a threshold until a later frame has independently
        confirmed the motion.
        """
        if metadata.get('game') != 'iracing' or self.last is None:
            return None
        if pct is None or 0 <= pct < 1 or length is None or speed is None:
            return None
        if sample.get('on_track') is not True or sample.get('is_replay') is not False:
            return None
        if (finite(sample.get('tow_time_s')) or 0) > 0 or not 1 < speed < 40:
            return None
        old_pct = self.last['pct']
        dt = now - self.last['at']
        if not 0 < dt <= .12 or not 0 <= old_pct < 1:
            return None
        if min(abs(pct), abs(pct - 1)) * length > .5 or min(old_pct, 1 - old_pct) * length > 6:
            return None
        movement = self._forward_delta(old_pct, pct, length)
        expected = speed * dt
        if movement <= 0 or abs(movement - expected) > .25 + expected * .15:
            return None
        return pct % 1

    def _boundary_confirmed(self, now, length, pct, speed):
        """Check the first valid frame after a pending boundary sample."""
        pending = self.boundary_pending
        if pending is None:
            return True
        self.boundary_pending = None
        step = now - pending['at']
        advance = self._forward_delta(pending['pct'], pct, length)
        dt = now - self.last['at']
        movement = self._forward_delta(self.last['pct'], pct, length)
        expected = speed * dt
        self.boundary_recovered = (0 < step <= .12 and advance > 0 and 1 < speed < 40
                                   and abs(advance - speed * step) <= .25 + speed * step * .15
                                   and 0 < dt <= .21 and movement > 0
                                   and abs(movement - expected) <= .5 + expected * .2)
        return self.boundary_recovered

    def ingest(self, sample, previous, metadata, now):
        self.last_threshold = None
        if sample.get('on_pit_road') is not True:
            self.reset()
            return None
        if previous.get('on_pit_road') is False:
            self.reset()
            self.entered = True
        length, box = finite(metadata.get('track_length_m')), finite(metadata.get('pit_box_pct'))
        pct, speed = finite(sample.get('distance_pct')), finite(sample.get('speed_mps'))
        signature = (length, box, metadata.get('player_idx'), metadata.get('game'))
        # LMU indexes by native vehicle ID, independent of the field size.
        lmu = metadata.get('game') == 'lmu'
        max_id = 65535 if lmu else 127
        # Held projections integrate the same speed used to check pit travel.
        held = lmu and (sample.get('lmu_scoring_held') is True or metadata.get('position_source') == 'HELD')
        valid = (not held and length is not None and 100 < length < 100000 and box is not None and 0 <= box < 1
                 and type(metadata.get('player_idx')) is int and 0 <= metadata['player_idx'] <= max_id
                 and pct is not None and 0 <= pct < 1 and speed is not None and speed >= 0
                 and sample.get('on_track') is True and sample.get('is_replay') is False
                 and (finite(sample.get('tow_time_s')) or 0) <= 0)
        if not valid or not self.entered or self.identity is not None and self.identity != signature:
            # A single, tiny out-of-range iRacing sample can be a finish-line
            # wrap.  Do not infer its value yet.  The next valid sample must
            # confirm continuous forward motion before this guide resumes.
            wrapped = self._boundary_candidate(sample, metadata, now, length, pct, speed)
            if (wrapped is not None and not self.blocked and self.boundary_pending is None
                    and self.identity == signature):
                self.boundary_pending = {'at': now, 'pct': wrapped}
                self.reason = '피트로드 위치 확인 중'
                return None
            self.blocked = True
            self.boundary_pending = None
            self.distance = None
            self.reason = '박스 위치·주행 데이터 확인 필요'
            return None
        self.identity = signature
        if self.blocked:
            self.distance = None
            return None
        if not self._boundary_confirmed(now, length, pct, speed):
            self.blocked = True
            self.distance = None
            self.reason = '피트 위치 변화 불일치·이번 진입 안내 중지'
            return None
        projected_distance = ((box - pct) % 1) * length
        old = self.last
        self.last = {'at': now, 'pct': pct, 'speed': speed, 'projected_distance': projected_distance}
        if old is None:
            self.reason = '피트로드 이동 확인 중'
            return None
        dt = now - old['at']
        movement = ((pct - old['pct'] + .5) % 1 - .5) * length
        travel = (speed + old['speed']) * .5 * dt
        if (not 0 < dt <= .5 or movement < -.5 or movement > max(4, travel * 2.5)
                or travel > 2 and movement < travel * .3):
            self.blocked = True
            self.distance = None
            self.reason = '위치 변화 불일치 · 이번 진입 안내 중지'
            return None
        if projected_distance > old['projected_distance'] + length * .5:
            self.blocked = True
            self.distance = None
            self.reason = '박스 위치 통과'
            return None
        self.travel += max(0, travel)
        self.projected += max(0, movement)
        if self.travel < 15 or self.projected < 5:
            self.reason = '피트로드 이동 확인 중'
            return None
        scale = self.travel / self.projected
        if not .5 <= scale <= 2:
            self.blocked = True
            self.distance = None
            self.reason = '거리 추정 불안정 · 이번 진입 안내 중지'
            return None
        old_distance = self.distance
        self.distance = projected_distance * scale
        # Braking for the pit speed limit far from the box is not evidence
        # of a stop. Only count braking at a confirmed, near-box position.
        brake = finite(sample.get('brake'))
        if brake is not None:
            self.brake_observed = True
            if brake > .05 and self.distance <= self.BRAKE_EVIDENCE_M:
                self.brake_seen = True
        self.reason = '피트박스까지 추정 거리'
        if speed < 2 or sample.get('pit_service_status') in (1, 2, 100, 101, 102, 103, 104, 105):
            return None
        # Only the newest crossed threshold is announced; no catch-up queue.
        thresholds = [t for t in self.THRESHOLDS if t not in self.crossed
                      and old_distance is not None and old_distance > t + 1e-6 and self.distance <= t + 1e-6]
        self.crossed.update(thresholds)
        if thresholds:
            # Keep the legacy countdown without pedal data on clean entries.
            # A recovered entry needs positive evidence before adding a 10 m call.
            if (min(thresholds) == 10 and metadata.get('game') == 'iracing'
                    and (self.brake_observed or self.boundary_recovered) and not self.brake_seen):
                return None
            self.last_threshold = min(thresholds)
            return self.last_threshold
        return None

    def view(self):
        ready = self.distance is not None and not self.blocked and self.boundary_pending is None
        return {'distance_estimate_m': round(self.distance) if ready else None,
                'ready': ready, 'reason': self.reason}
