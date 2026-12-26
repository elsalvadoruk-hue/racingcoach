"""Same-run first-line times for Nuerburgring 262. The owner replaces this on reset."""
from array import array
from bisect import bisect_left
from collections import deque
from math import isfinite
from statistics import median


BLOCKED_FLAGS = 0x3BC119


def _number(x):
    return type(x) in (float, int) and -1e12 < x < 1e12 and isfinite(x)


def _count(x):
    return _number(x) and x >= 0 and int(x) == x


def _speed_band(speed):
    # A small correction on a held clock can be legitimate. Withdraw
    # evidence when it changes the moving or stationary classification.
    if _number(speed) and 0 <= speed <= 120:
        return speed < .5, speed < 1.


class _Approach:
    """Keep the measured position and clock pairs, including the braking zone."""

    def __init__(self, wet, incidents):
        self.wet = wet
        self.incidents = incidents
        self.positions = array('d')
        self.times = array('d')
        self.lane = False
        self.entered = None
        self.line = None
        self.added = 0.

    def remaining(self, pct):
        i = bisect_left(self.positions, pct)
        if self.positions[i] == pct:
            return self.line - self.times[i]
        a, b = self.positions[i-1], self.positions[i]
        elapsed = (pct-a) / (b-a) * (self.times[i]-self.times[i-1])
        return self.line - self.times[i-1] - elapsed


class NurbRoute:
    """Only observe mutates history. Minima are observations, not safety bounds."""

    def __init__(self):
        self._road = deque(maxlen=32)
        self._pit = deque(maxlen=16)
        self._active = None
        self._lap = -1
        self._previous = None
        self._closed = None

    def revise(self, old, sample, race):
        flags = race and race.get('flags')
        if (any(old.get(k) != sample.get(k) for k in
                ('on_track', 'is_replay', 'tow_time_s', 'track_wetness', 'incidents',
                 'session_state', 'session_flags', 'pit_repair_left_s', 'pit_optional_repair_left_s',
                 'lap_completed', 'track_surface', 'on_pit_road'))
                or _speed_band(old.get('speed_mps')) != _speed_band(sample.get('speed_mps'))
                or _count(flags) and int(flags) & BLOCKED_FLAGS):
            self.revoke(old['session_time'])

    def revoke(self, at):
        """Withdraw only evidence touched by a correction to the same frame."""
        if self._previous and self._previous[0] == at:
            self._active = None
        if self._closed and self._closed[0] == at:
            self._closed[1].pop()
            self._closed = None

    def observe(self, sample):
        s = sample
        p = s.get('distance_pct')
        a = self._active
        if a is None and not (_number(p) and .898 <= p <= .90):
            return
        t, lap, wet = s.get('session_time'), s.get('lap_completed'), s.get('track_wetness')
        pit, surface = s.get('on_pit_road'), s.get('track_surface')
        speed, fuel = s.get('speed_mps'), s.get('fuel_l')
        flags, incidents = s.get('session_flags'), s.get('incidents')
        # Any rejected transition discards the whole candidate. Never resume
        # midway through an approach or stitch a gap across the timing line.
        self._active = None
        if (s.get('on_track') is not True or s.get('is_replay') is not False
                or s.get('session_state') != 4 or type(pit) is not bool
                or not _number(p) or not 0 <= p <= 1 or not _number(t) or t < 0
                or not _count(lap) or not _count(incidents) or not _count(wet) or not 1 <= wet <= 7
                or not _count(flags) or int(flags) & BLOCKED_FLAGS
                or not _number(speed) or not 0 <= speed <= 120 or not _number(fuel) or fuel < 0
                or not _count(surface) or surface not in (1, 2, 3)
                or s.get('tow_time_s') != 0 or s.get('pit_repair_left_s', 0) != 0):
            return
        point = (t, p, fuel, lap, pit, surface, speed, wet, incidents, flags)
        if a is None:
            if lap <= self._lap or pit or surface != 3 or speed < 1:
                return
            self._lap = lap
            a = _Approach(wet, incidents)
        else:
            if point == self._previous:
                self._active = a
                return
            old_t, old_p, old_fuel = self._previous[:3]
            dt = t - old_t
            if not 0 < dt <= .25 or wet != a.wet or incidents != a.incidents:
                return
            # SessionTime sometimes advances one SDK tick late on the 60 Hz source.
            max_step = .005 * (dt + 1/60)
            gain = fuel - old_fuel
            if a.line is not None:
                # Stationary position jitters by millimetres during service.
                if (lap != self._lap + 1 or p > .05 or not -.000002 <= p-old_p <= max_step
                        or t-a.line > 300 or (pit and surface == 3)):
                    return
                if gain > .0001:
                    if not pit or surface != 1 or speed >= .5 or gain > 5*dt:
                        return
                    a.added += gain
                if not pit:
                    # OnPitRoad drops while the car may still be on surface 2.
                    if surface != 1 and a.added >= .5:
                        self._pit.append(a)
                        self._closed = t, self._pit
                    return
            else:
                wrapped = lap == self._lap + 1 and old_p > .99 and p < .01
                step = p + int(wrapped) - old_p
                if ((not wrapped and lap != self._lap) or not 0 < step <= max_step
                        or s.get('pit_optional_repair_left_s', 0) != 0
                        or t-a.times[0] > 120 or speed < 1 or gain > .0001 or surface == 1):
                    return
                # Surface 2 precedes OnPitRoad by several seconds on 262.
                if surface == 2:
                    if not wrapped and p < .985:
                        return
                    a.lane = True
                elif a.lane or pit:
                    return
                if pit and a.entered is None:
                    if wrapped or p < .985:
                        return
                    a.entered = t
                if not pit and a.entered is not None:
                    return
                if wrapped:
                    a.line = old_t + dt * (1-old_p) / step
                    if not pit:
                        if not a.lane:
                            self._road.append(a)
                            self._closed = t, self._road
                        return
                    if not 0 < a.line-a.entered < 20:
                        return
        if a.line is None:
            if len(a.times) >= 4096:
                return
            a.positions.append(p)
            a.times.append(t)
        self._previous = point
        self._active = a

    def estimate(self, pct, wetness):
        if not (_number(pct) and .90 <= pct <= .99 and _count(wetness) and 1 <= wetness <= 7):
            return None
        pit = [a.remaining(pct) for a in self._pit if a.wet == wetness]
        road = [a.remaining(pct) for a in self._road if a.wet == wetness]
        if not pit and not road:
            return None
        return dict(pit_s=median(pit) if pit else None, road_s=median(road[-5:]) if road else None,
                    fast_pit_s=min(pit, default=None), fast_road_s=min(road, default=None),
                    visits=len(pit), laps=len(road))
