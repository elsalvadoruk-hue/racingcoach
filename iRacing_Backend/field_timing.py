"""Bounded iRacing scoring observations for timed finishes and pit approach.

Scoring is a separate 1 Hz input. Only the current race is observed.
Nothing here can set pit service, identify a driver, or write pit history.
"""
from collections import deque
from math import ceil, floor, isfinite, ulp
from statistics import median
from typing import NamedTuple


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def phase_at_zero(phase, left, stop, pace):
    """The finish requires a crossing *after* zero, not at zero.

    Subtracting the stop and adding the lap fraction can miss an exact
    integer by a few floating-point steps. Preserve real timing differences.
    """
    value = phase + (left - stop) / pace
    nearest = round(value)
    return nearest if abs(value-nearest) <= max(1e-12, 4 * ulp(value)) else value


class RivalVisit(NamedTuple):
    """Timing evidence about a rival's first visit, separate from our own rejoin."""
    transit: float
    upper: float
    fuel_only: float | None
    prior: tuple

    def latest_finish(self, phase, left, pace):
        """Bound the flag time without turning an uncertain stop into fuel demand."""
        if self.transit >= left:
            return
        end = min(left, self.upper)
        early = floor(phase_at_zero(phase, left, self.transit, pace))
        late = floor(phase_at_zero(phase, left, end, pace))
        # The latest finish is either at the longest loss or just before
        # the leader loses a lap. An exact crossing at zero costs another lap.
        if early != late:
            return left + pace
        return (late + 1 - phase) * pace + end


def car_identity(car):
    return car.get('class_id'), car.get('number'), car.get('car_name'), car.get('name')


class _Car:
    __slots__ = ('identity', 'points', 'scales', 'scale', 'entry', 'stationary', 'exit', 'score_only')

    def __init__(self, identity):
        self.identity = identity
        self.points = deque(maxlen=14)
        self.scales = deque(maxlen=3)
        self.scale = self.entry = self.exit = None
        self.score_only = None
        self.stationary = 0.

    def _cancel(self):
        self.entry = self.exit = None
        self.stationary = 0.

    def break_motion(self):
        # Leaving the racing surface breaks every live measurement. It
        # doesn't change this car's fixed EstTime scale on the same circuit.
        self._cancel()
        self.score_only = None
        self.points.clear()

    def interrupt(self, at, progress, surface, pit, length):
        """Keep only the current score through caution or a single moving excursion."""
        prev = self.points[-1] if self.points else self.score_only
        from_track = bool(self.points and prev[3] == 3 and not prev[4])
        self.break_motion()
        if pit or not (surface == 3 or surface == 0 and from_track):
            return
        moving = surface == 3
        if prev:
            dt = at - prev[0]
            metres = (progress-prev[1])*length
            moving = 0 < dt <= 2 and 4*dt <= metres <= 120*dt+3
        self.score_only = at, progress, moving

    def ingest(self, at, progress, est, surface, pit, length, paces):
        points = self.points
        pt = at, progress, est, surface, pit
        if not points:
            points.append(pt)
            return
        t, old, old_est, prev_surface, was_pit = points[-1]
        dt, metres = at-t, (progress-old)*length
        if not 0 < dt <= 2. or not -1. <= metres <= 120*dt + 3:
            self.break_motion()
            points.append(pt)
            return
        # Each car's EstTime has its own scale, even within one class.
        # Calibrate it at a bracketed line. Never mix classes or pit laps.
        if (not pit and not was_pit and floor(progress) == floor(old)+1
                and old % 1 > .9 and progress % 1 < .1 and metres > 0
                and surface == prev_surface == 3 and est < 4 and old_est > 15):
            scale = old_est + dt*(floor(progress)-old)/(progress-old)
            if 20 < scale < 1800:
                if self.scales and abs(scale-self.scales[-1]) > max(2., .015*scale):
                    self.scales.clear()
                self.scales.append(scale)
                self.scale = median(self.scales) if len(self.scales) >= 2 else None
        if pit and not was_pit:
            self._cancel()
            before = next((p for p in reversed(points) if 4 <= at-p[0] <= 9 and p[3] == 3), None)
            if (self.scale and before and surface in (1, 2)
                    and all(not p[4] for p in points if p[0] >= before[0])):
                self.entry = before, at, progress % 1
        elif pit and was_pit and self.entry:
            if surface == prev_surface == 1 and abs(metres) < 1.:
                self.stationary += dt
        elif was_pit and not pit and self.entry:
            self.exit = at
        points.append(pt)
        if not self.entry:
            return
        before, entered, location = self.entry
        if at-entered > 130:
            self._cancel()
        elif self.exit and at-self.exit >= 4 and surface == 3:
            stationary, exit_age = self.stationary, at-self.exit
            self._cancel()
            if not (2 <= stationary <= 85 and self.scale and paces and exit_age <= 12):
                return
            # Subtract the observed time stopped, then the time normally
            # required for this section of track, including entry and exit.
            distance = floor(progress)-floor(before[1]) + (est-before[2])/self.scale
            pace = median(paces)
            loss = at - before[0] - stationary - distance*pace
            if .002 < distance < .6 and 5 <= loss <= min(100., pace * .8):
                return loss, location, stationary

    def phase(self, at, length):
        if not self.scale or len(self.points) < 5:
            return None
        t, progress, est, surface, pit = self.points[-1]
        if (at != t or pit or surface not in (2, 3) or not 0 <= est < self.scale
                or abs(est/self.scale - progress % 1) > .14):
            return None
        before = self.points[-5]
        dt = at - before[0]
        if not 1. <= dt <= 8. or before[4] or (progress-before[1])*length < 4.*dt:
            return None
        return floor(progress) + est/self.scale

    def aligned_phase(self, at, speed):
        # EstTime can jitter by tenths of a second around a chicane. Project
        # each recent sample to the current tick before taking the median.
        # This smooths the input, never the quantity or an old recommendation.
        if (not self.scale or not self.points or self.points[-1][0] != at
                or not _number(speed) or speed <= 0):
            return None
        phases = []
        for t, distance, est, surface, pit in reversed(self.points):
            if pit or surface not in (2, 3) or at-t > 5 or not 0 <= est < self.scale:
                break
            phases.append(floor(distance) + est/self.scale + (at-t)/speed)
            if len(phases) >= 5:
                break
        return median(phases) if phases else None


class FieldTiming:
    """A short ring per car and at most one verified pit observation per slot."""

    LOST_SCORE_S = 15.

    def __init__(self):
        self.cars = {}
        # Only a warning may use a recent position lost from the board.
        # The order and pit timing always require a current observation.
        self.lost = {}
        # A short reappearance may restore distance before the vehicle's
        # lap clock can be calibrated again. Never re-date that clock.
        self.lost_clocks = {}
        self.stops = {}
        self.length = self.last_stop = None
        self.transit = self.entry = self.at = None
        self.count = 0

    def forget(self, idx):
        self.cars.pop(idx, None)
        self.lost.pop(idx, None)
        self.lost_clocks.pop(idx, None)
        if self.stops.pop(idx, None) is not None:
            self._update_transit()

    def _lost_score(self, idx, at, paces):
        record = self.cars.pop(idx, None)
        laps = paces.get(idx, ())
        if not record or len(laps) < 3:
            return
        speed = median(laps)
        if not 20 < speed < 1800:
            return
        if record.score_only:
            t, phase, moving = record.score_only
            distance = phase
            if not moving:
                return
        elif record.points:
            t, phase, _, surface, pit = record.points[-1]
            distance = phase
            if pit or surface != 3 or len(record.points) < 2:
                return
            previous, start = record.points[-2][:2]
            if (phase-start)*self.length < 4.*(t-previous):
                return
            aligned = record.aligned_phase(t, speed)
            if aligned is not None:
                phase = aligned
                if 0 < at-t <= 2.:
                    self.lost_clocks[idx] = t, aligned, speed
        else:
            return
        if 0 < at-t <= 2.:
            # A calibrated clock is for predicting the finish. Keep the
            # physical track coordinate separate for movement checks.
            self.lost[idx] = t, phase, speed, distance

    def ingest(self, race, at, current, paces):
        length = race.get('track_length_m')
        if (race.get('game') != 'iracing' or race.get('state') != 4
                or str(race.get('session_type', '')).lower() != 'race'
                or not _number(length) or not 500 < length < 60000 or not _number(at)):
            if self.length is not None:
                self.__init__()
            return
        if (self.length != length or self.last_stop is not None and not 0 <= at - self.last_stop <= 3600):
            self.__init__()
            self.length = length
        flags = int(race.get('flags') or 0)
        if not current or flags & 1:
            for record in self.cars.values():
                record.break_motion()
            self.at = None
            self.lost.clear()
            self.lost_clocks.clear()
            return
        if self.at is not None and not 0 < at-self.at <= 2.:
            self.cars.clear()
            self.lost.clear()
            self.lost_clocks.clear()
        # An old row cannot extend its own lifetime when a gap continues.
        for k, (t, _, _, _) in tuple(self.lost.items()):
            if not 0 < at-t <= self.LOST_SCORE_S:
                del self.lost[k]
        for k, (t, _, _) in tuple(self.lost_clocks.items()):
            if not 0 < at-t <= self.LOST_SCORE_S:
                del self.lost_clocks[k]
        # A yellow flag invalidates timing measurements. The score can
        # still establish who reaches the line on already measured laps.
        caution = flags & 0xC108
        self.at = None if caution else at
        seen = set()
        for car in race.get('cars', ()):
            idx = car.get('idx')
            if type(idx) is not int or not 0 <= idx < 128:
                continue
            if car.get('is_pace_car') or idx in seen:
                self.forget(idx)
                continue
            seen.add(idx)
            pct, lap = car.get('distance_pct'), car.get('lap_completed')
            est, surface, pit = car.get('est_time_s'), car.get('track_surface'), car.get('on_pit_road')
            if pit or surface in (1, 2):
                self.lost_clocks.pop(idx, None)
            if (not _number(lap) or lap < 0 or lap != int(lap)
                    or not _number(pct) or not -.00005 <= pct < 1
                    or surface not in (0, 1, 2, 3) or type(pit) is not bool or car.get('class_id') is None):
                self._lost_score(idx, at, paces)
                if pit or surface in (0, 1, 2):
                    self.lost.pop(idx, None)
                    self.lost_clocks.pop(idx, None)
                continue
            record = self.cars.get(idx)
            identity = car_identity(car)
            if record is None or record.identity != identity:
                if record is not None:
                    self.forget(idx)
                record = self.cars[idx] = _Car(identity)
            if pct < 0 and (not record.points or not lap-.06 < record.points[-1][1] < lap):
                self.cars.pop(idx, None)
                # An unusable timing-line sample neither refreshes nor
                # clears an outstanding warning for a moving car.
                if pit or surface != 3:
                    self.lost.pop(idx, None)
                continue
            last_moving = self.lost.pop(idx, None)
            if last_moving and not pit and surface in (0, 3):
                # Reject a suspect return completely. The next observation
                # must still be compared with the last confirmed distance.
                # Only the original, expiring risk can span this gap.
                previous_time, _, _, previous_distance = last_moving
                dt = at-previous_time
                metres = (lap+pct-previous_distance)*length
                if surface != 3 or not 4*dt <= metres <= 120*dt+3:
                    self.lost[idx] = last_moving
                    self.cars.pop(idx, None)
                    continue
            else:
                last_moving = None
            # EstTime is optional for a moving car with an independent
            # lap and distance. Never bridge a timing or pit measurement.
            if caution or surface == 0 or not _number(est) or est < 0:
                record.interrupt(at, lap+max(0., pct), surface, pit, length)
                continue
            if record.score_only and not record.points:
                # Check the first green sample against the last independent
                # score before rebuilding the motion history from scratch.
                record.interrupt(at, lap+max(0., pct), surface, pit, length)
            else:
                record.score_only = None
            stop = record.ingest(at, lap+max(0., pct), est, surface, pit, length, paces.get(idx))
            # One returning row can be followed immediately by another
            # dropout. Confirm movement from the prior score, without
            # joining the two timing traces or inferring a pit visit.
            if last_moving:
                record.score_only = at, lap+pct, True
            if stop and idx != race.get('player_idx'):
                self.stops[idx] = stop
                self.last_stop = at
                self._update_transit()
        for idx in self.cars.keys() - seen:
            self._lost_score(idx, at, paces)

    def _update_transit(self):
        # One vote per car. Reject dispersed locations, tows and outliers.
        self.transit = self.entry = None
        self.count = 0
        if len(self.stops) < 3:
            return
        loss = median(v[0] for v in self.stops.values())
        entry = median(v[1] for v in self.stops.values())
        good = [v for v in self.stops.values()
                if abs(v[0]-loss) <= max(2.5, .15*loss) and abs(v[1]-entry) <= .012]
        if len(good) >= 3 and len(good) >= .6 * len(self.stops):
            self.count = len(good)
            self.transit = round(median(v[0] for v in good), 2)
            self.entry = median(v[1] for v in good)

    def front(self, race, paces, at):
        """Current competitive group only. Require corroboration by another moving car."""
        if self.at is None or self.at != at:
            return ()
        length = race['track_length_m']
        rows = []
        for c in race['cars']:
            idx = c['idx']
            record = self.cars.get(idx)
            laps = paces.get(idx)
            pos = c.get('position')
            if (not record or not laps or len(laps) < 3 or not _number(pos)
                    or pos <= 0 or c.get('is_pace_car')):
                continue
            phase = record.phase(at, length)
            if phase is None:
                continue
            pace = median(laps)
            if not 20 < pace < 1800 or max(laps) > 1.15 * min(laps):
                continue
            rows.append((phase, c, pace, min(laps)))
        if len(rows) < 2:
            return ()
        lead = max(row[0] for row in rows)
        group = [r for r in rows if r[0] >= lead-.6]
        if len(group) < 2 or min(r[1]['position'] for r in group) > 4:
            return ()
        return sorted(group, key=lambda r: -r[0])[:8]

    def elapsed_fraction(self, idx, at, lap, pace):
        """Only a fresh calibrated clock on the same lap can fill a gap in the player's trace."""
        car = self.cars.get(idx)
        if not car or not self.length or self.at != at:
            return
        point = car.phase(at, self.length)
        if point is None or floor(point) != lap:
            return
        phase = car.aligned_phase(at, pace)
        if phase is not None and floor(phase) == lap and abs(phase - point) * pace < 1.:
            return phase - lap

    def _scored_phase(self, car, at, speed):
        """Use the current scoring row when a fresh EstTime trace is not yet available."""
        record = self.cars.get(car['idx'])
        if not record:
            return
        if record.score_only and record.score_only[0] == at:
            return record.score_only[1] if record.score_only[2] else None
        points = record.points
        if not points or points[-1][0] != at or car.get('track_surface') != 3:
            return
        if record.scale and len(points) >= 5:
            current = record.phase(at, self.length)
            if current is None:
                return
            aligned = record.aligned_phase(at, speed)
            return aligned if aligned is not None and abs(aligned-current)*speed < 1. else current
        if len(points) >= 2:
            t, p = points[-min(5, len(points))][:2]
            if (points[-1][1]-p)*self.length < 4.*(at-t):
                return
        return points[-1][1]

    def _rival_arrivals(self, race, paces, stints, at, left, idx):
        for car in race['cars']:
            k = car['idx']
            stint = stints.get(k, {})
            laps = paces.get(k, ())
            pos = car.get('position')
            if (k == idx or car.get('is_pace_car') or car.get('on_pit_road') is not False
                    or len(laps) < 3):
                continue
            speed = median(laps)
            # A single slow lap does not erase two consistent racing laps.
            if not 20 < speed < 1800 or (max(laps) > 1.15 * min(laps) and speed > 1.02 * min(laps)):
                continue
            current = self._scored_phase(car, at, speed)
            if current is None:
                continue
            target = floor(phase_at_zero(current, left, 0., speed)) + 1
            visit = stint.get('rival_visit')
            verified = stint.get('observed_from_start') or visit and visit[0] == at
            serviced = (_number(pos) and pos > 0 and verified
                        and stint.get('stops') and stint.get('since') is not None)
            yield k, target, (target-current)*speed, speed, serviced

    def serviced_finish(self, race, paces, stints, at, left, finish, *, leader, free, phase, pace, loss, drift,
                        rivals=None, chase=0.):
        """Check which already-serviced rival can take the flag during our stop or final stint.

        A serviced car behind us can set a later flag even when we would
        reach the line after zero. Compare absolute laps first, then times
        on that lap. A car still to visit can only affect the warning.
        Forecast to take the line up to `chase` seconds before zero, a car
        is taken to be as late as ours and gets no lap more.
        """
        idx = race['player_idx']
        caution = int(race.get('flags') or 0) & 0xC108 and race.get('sample_time') == at
        if ((self.at != at and not caution) or not 0 <= loss < left or len(paces.get(idx, ())) < 3):
            return finish
        line = finish['total_laps']
        leader_line, leader_end, leader_idx = leader
        winner = (-leader_line, leader_end, leader_idx, None)
        limit = max(6., drift*left)
        near_zero = None
        contenders = 1 if leader_idx == idx else 2
        possible_end = lost_end = 0.
        # Let the last valid track phase reach the finish at the observed
        # pace for risk only. Never reuse the old order or project a stop.
        for k, row in self.lost.items():
            if k in (idx, leader_idx):
                continue
            # A second loss may have only a raw position. Its progress
            # cannot disprove a still-fresh, timed crossing on a curve.
            for anchor in (row[:3], self.lost_clocks.get(k)):
                if not anchor or not 0 < at-anchor[0] <= self.LOST_SCORE_S:
                    continue
                t, prior, speed = anchor
                target = floor(phase_at_zero(prior, left+at-t, 0., speed)) + 1
                if target > leader_line:
                    lost_end = max(lost_end, (target-prior)*speed - (at-t))
        # If the current leader is slower than us, its finish time alone
        # can award us more laps than the entire field. Only resolve that
        # contradiction on a fully observed, uninterrupted final stint.
        front = stints.get(leader_idx, {})
        passing = (not loss and not finish['leader_stop_s'] and line > leader_line
                   and not caution and front.get('observed_from_start') and front.get('stops')
                   and front.get('since') is not None and stints.get(idx, {}).get('observed_from_start')
                   and len(paces.get(leader_idx, ())) >= 3)
        if passing:
            own_line = floor(phase_at_zero(phase, left, 0., pace)) + 1
            own_end = (own_line-phase)*pace
            if (-own_line, own_end) < winner[:2]:
                winner = -own_line, own_end, idx, pace
        # The same board is evaluated at several possible fuel loads.
        # Their loss moves only our car. Do not carry rows into another poll.
        if rivals is None:
            arrivals = self._rival_arrivals(race, paces, stints, at, left, idx)
        else:
            if 'arrivals' not in rivals:
                rivals['arrivals'] = tuple(self._rival_arrivals(race, paces, stints, at, left, idx))
            arrivals = rivals['arrivals']
        for k, target, end, speed, serviced in arrivals:
            if k == leader_idx or target < leader_line:
                continue
            if not serviced:
                if target > leader_line:
                    possible_end = max(possible_end, end)
                continue
            contenders += 1
            if chase and target == leader_line + 1 and left - (end - speed) <= chase:
                possible_end = max(possible_end, end)
                continue
            if target == leader_line and not passing:
                # A pass for the same lap does not buy or cost us a lap.
                # Preserve the original clock margin. Only an earlier car
                # very close to zero can put the next lap back in play.
                if end < leader_end and end-left < limit:
                    near_zero = end-left if near_zero is None else min(end-left, near_zero)
                continue
            if (-target, end) < winner[:2]:
                winner = -target, end, k, speed
        neg_line, end, k, speed = winner
        if passing and k != leader_idx and line > -neg_line and not possible_end:
            # Compare actual crossing times on the winning lap. Retain the
            # longer-distance warning if the projected pass does not happen.
            after = end-left
            return dict(finish, total_laps=-neg_line, leader_idx=k, field_cars=contenders,
                        leader_margin_s=round(min(after, speed-after), 1),
                        own_margin_s=round((-neg_line-phase)*pace-end, 1),
                        may_extend=True, may_shorten=speed-after < limit)
        if k != leader_idx:
            # The pit loss moves our crossing, not the serviced rival's.
            estimate = phase_at_zero(phase, end, loss, pace)
            line = ceil(estimate)
            # A player reaching that lap before this rival takes the flag
            # first. A projected pass between rivals must not cut our order.
            if line > -neg_line or leader_idx != idx and line <= finish['total_laps']:
                return finish
            before, after = left - (end-speed), end-left
            player_after = (line-estimate)*pace
            player_before = pace - player_after
            margin = max(8., 1.5*drift*left)
            finish = dict(finish, total_laps=line, leader_idx=k, field_cars=contenders,
                          leader_stop_s=None, leader_stop_source=None, own_stop_s=round(loss, 1) if loss else None,
                          leader_margin_s=round(min(before, after), 1),
                          own_margin_s=round(min(player_before, player_after), 1),
                          may_extend=after < limit or (line < -neg_line and player_after < margin),
                          may_shorten=before < limit or player_before < margin)
            if leader_idx != idx and (neg_line, end) < (-free[0], free[1]):
                finish['no_stop_line'] = min(-neg_line, ceil(phase_at_zero(phase, end, 0., pace)))
        elif near_zero is not None:
            finish = dict(finish, may_extend=True,
                          leader_margin_s=min(finish['leader_margin_s'], round(near_zero, 1)))
        if max(possible_end, lost_end) > (line-phase)*pace + loss:
            finish = dict(finish, may_extend=True)
        return finish

    def project(self, race, paces, stints, at, left, fuel, use, loss, *, drift, save_limit, rival_loss=None,
                other_class_transit=None):
        """Estimate the first overall finish, then the player's next line.

        Project all competitors on the *same scoring clock*. Near the stop
        a pitted pair can overtake a fading or unserviced leader. Show a
        separate distance if the central pace and racing pace disagree.
        """
        idx = race.get('player_idx')
        own = self.cars.get(idx)
        samples = paces.get(idx)
        if (self.at != at or not own or not samples or len(samples) < 3
                or not _number(left) or not 0 < left < 86400):
            return
        phase = own.phase(at, race['track_length_m'])
        if phase is None or max(samples) > 1.10 * min(samples):
            return
        p1 = next((c for c in race['cars'] if c.get('position') == 1 and not c.get('is_pace_car')), None)
        scored = self.cars.get(p1['idx']) if p1 else None
        moving_p1 = scored and scored.phase(at, race['track_length_m']) is not None
        if p1 and (p1.get('on_pit_road') is True or p1.get('track_surface') == 1):
            return
        # A moving P1 in a single class never enters the mixed-class model.
        # Avoid ranking the entire board for every service-time iteration.
        if moving_p1 and all(c.get('class_id') == own.identity[0] or c.get('is_pace_car') for c in race['cars']):
            return
        if p1 and not moving_p1 and p1.get('track_surface') != -1:
            # An unknown scale or an off-track leader is not a stopped car.
            if (not scored or len(scored.points) < 5 or p1.get('track_surface') != 3
                    or (scored.points[-1][1] - scored.points[-5][1]) * race['track_length_m'] >
                    4. * (at-scored.points[-5][0])):
                return
        group = self.front(race, paces, at)
        if not group or not moving_p1 and sum(c['idx'] != idx for _, c, _, _ in group) < 2:
            return
        rate = median(samples)
        if not 20 < rate < 1800:
            return
        phase = own.aligned_phase(at, rate)
        if phase is None:
            return
        own_stint = stints.get(idx, {})
        pending = (own_stint.get('stops') == 0 and own_stint.get('observed_from_start')
                   and loss and loss < min(rate, left) and fuel is not None and fuel >= 0 and use
                   and fuel < (ceil(phase+(left-loss)/rate) - phase)*use*(1-save_limit))
        multiclass = group[0][1].get('class_id') != own.identity[0]
        # The regular single-leader calculation remains authoritative outside
        # this specific multiclass stop or an unusable scored leader.
        if moving_p1 and not (multiclass and pending):
            return
        serviced = sum(1 for _, c, _, _ in group if stints.get(c['idx'], {}).get('observed_from_start')
                       and stints[c['idx']].get('stops') and c.get('track_surface') == 3)
        race_pace = bool(pending and serviced >= 2 and self.transit and left <= 12*rate)
        own_loss = loss if pending else 0.
        choices, central, uninterrupted = [], [], []
        competitive_cars = set()
        for distance, car, pace, best in group:
            k = car['idx']
            if k != idx and (distance < phase or car.get('track_surface') != 3):
                continue
            stint = stints.get(k, {})
            if k == idx:
                stop = own_loss
            elif pending and stint.get('observed_from_start') and stint.get('stops') == 0:
                # Never transfer our first-use fill time to another class.
                lane = other_class_transit if car.get('class_id') != own.identity[0] else None
                stop = lane or rival_loss or loss
            else:
                stop = 0.
            competitive = (race_pace and k != idx and stint.get('stops')
                           and best >= .975*pace and distance >= group[0][0]-.3)
            current = phase if k == idx else self.cars[k].aligned_phase(at, pace)
            fast = self.cars[k].aligned_phase(at, best) if competitive else current
            if current is None or fast is None:
                continue
            if competitive:
                competitive_cars.add(k)
                # A car accelerating out of pit road can appear to take the flag
                # seconds too early at its pre-stop best. Use its median on that
                # same finishing lap until the motion trace is clear of pit exit.
                # Never discard a possible extra crossing before time runs out.
                if (best < pace and any(pit or surface == 2 for _, _, _, surface, pit in self.cars[k].points)
                        and floor(phase_at_zero(fast, left, stop, best)) ==
                            floor(phase_at_zero(current, left, stop, pace))):
                    fast, best = current, pace
            if pending:
                # Re-evaluate the whole group on its ordinary pace. Removing
                # the inferred stops can change which car takes the flag.
                free = floor(phase_at_zero(current, left, 0., pace)) + 1
                uninterrupted.append((-free, (free-current)*pace, k))
            for target, speed, aligned in ((choices, best if competitive else pace, fast), (central, pace, current)):
                lap = floor(phase_at_zero(aligned, left, stop, speed)) + 1
                end = (lap-aligned)*speed + stop
                target.append((-lap, end, k, speed, stop))
        if len(choices) < 2:
            return
        lap, end, winner, speed, stop = min(choices)
        winner_stint = stints.get(winner, {})
        if pending and (not winner_stint.get('observed_from_start') or winner_stint.get('stops') is None):
            return
        estimate = phase + (end-own_loss)/rate
        crossing_rate = rate
        if winner in competitive_cars:
            # A fast lap from a serviced rival may put the flag just ahead
            # of us. Check our own observed race pace on that same clock.
            # Even a shorter fill can put us through before the flag.
            quick = min(samples)
            if .975*rate <= quick < rate:
                fast = own.aligned_phase(at, quick)
                if fast is not None and fast + (end-own_loss)/quick > estimate:
                    crossing_rate = quick
                    estimate = fast + (end-own_loss)/quick
        total = -lap if winner == idx else ceil(estimate-1e-9)
        before = max(0., left - (end-speed))
        after = max(0., end-left)
        own_after = (total-estimate)*crossing_rate
        own_before = crossing_rate-own_after
        threshold = max(6., drift*left)
        tolerance = max(8., 1.5*drift*left)
        if (pending and winner != idx and (after < threshold or own_after < tolerance)
                and not (race_pace and winner_stint.get('stops') and after >= threshold)):
            return
        mid_lap, mid_end, mid_idx, _, _ = min(central)
        middle = -mid_lap if mid_idx == idx else ceil(phase+(mid_end-own_loss)/rate-1e-9)
        no_stop_line = None
        if uninterrupted:
            free, free_end, free_idx = min(uninterrupted)
            no_stop_line = -free if free_idx == idx else ceil(phase + free_end/rate - 1e-9)
        return dict(total_laps=total, leader_idx=winner, field_cars=len(choices),
                    no_stop_line=no_stop_line,
                    leader_stop_source='LEADER_FUEL' if winner != idx and stop and rival_loss else None,
                    leader_margin_s=round(min(before, after), 1),
                    leader_stop_s=round(stop, 1) if stop else None,
                    own_stop_s=round(own_loss, 1) if own_loss else None,
                    own_margin_s=round(max(0., min(own_before, own_after)), 1),
                    may_extend=middle > total or after < threshold or winner != idx and own_after < tolerance,
                    may_shorten=middle < total or before < threshold or winner != idx and own_before < tolerance)
