"""Shared low-workload windows; brief calls tolerate gentle steering."""
import math
from collections import deque
from collections.abc import MutableMapping

LAP_CALL_START_S = 2.  # Reserve the line for the official time, including delayed SDK publication.


def quiet_window(sample, brief=False):
    def number(key):
        value = sample.get(key)
        return value if type(value) in (int, float) and math.isfinite(value) else None
    speed, brake, steer, throttle = (number(k) for k in ('speed_mps', 'brake', 'steering_rad', 'throttle'))
    if sample.get('on_pit_road') is True or speed is not None and speed < 2:
        return True
    if brake is None or brake >= .05:
        return False
    if steer is None:
        # LMU gives the wheel angle only when the wheel reports its range; its share of
        # full lock is always there. The limits are the angle limits at a narrow GT
        # wheel (about 400 deg), so a wider wheel only makes them stricter.
        lock = number('steering_lock_ratio')
        if lock is None:
            return False
        return abs(lock) < .034 or (brief and throttle is not None and throttle >= .9 and abs(lock) < .085)
    return abs(steer) < .12 or (brief and throttle is not None and throttle >= .9 and abs(steer) < .30)


def speech_seconds(text):
    """Budget at the slowest selectable speed (1.0x), including the former 1.15x margin."""
    return max(2., len(''.join((text or '').split())) / 4.5 + 1.) * 1.15


HOLD_DEFAULT_S = 1.


def prepared_speech_budget(timing, role='spotter', playback=None):
    """Complete selected clips at an absolute playback rate, plus finish reserve."""
    if not isinstance(timing, dict) or timing.get('version') != 1 or timing.get('basis') != 'selected_audio_bytes':
        return None
    parts = timing.get('part_seconds')
    if (not isinstance(parts, list) or not 0 < len(parts) <= 32
            or any(type(n) not in (int, float) or not math.isfinite(n) or not 0 < n <= 120 for n in parts)):
        return None
    total = timing.get('duration_s')
    if type(total) not in (int, float) or not math.isfinite(total) or abs(sum(parts) - total) > .001:
        return None
    key = 'rate' if len(parts) > 1 else 'spotterRate' if role == 'spotter' else 'pitwallRate'
    # Until a client supplies its applied rates use the slowest selectable rate.
    rate = (playback or {}).get(key, 1.)
    if type(rate) not in (int, float) or not math.isfinite(rate) or not 1 <= rate <= 1.4:
        return None
    return total / rate + .05 * (len(parts) - 1) + .5


def straight_speech_fits(sample, required, age=0.):
    """Raw learned strict window; age is elapsed time since this source sample."""
    windows = [sample.get('workload_in_s')]
    if 'corner_in_s' in sample:
        windows.append(sample['corner_in_s'])
    return (type(required) in (int, float) and math.isfinite(required) and required > 0
            and type(age) in (int, float) and math.isfinite(age) and 0 <= age < .5
            and all(type(n) in (int, float) and math.isfinite(n) for n in windows)
            and min(windows) - age >= required)


def workload_ahead(sample, brief=False):
    # Old producers lack the brief field; an explicit None means not learned.
    return sample.get('brief_workload_in_s', sample.get('workload_in_s')) if brief else sample.get('workload_in_s')


def speech_ok(sample, brief=False):
    """May a call START now? The driver's hold: not while braking or steering, and not
    within his chosen seconds before it. A call that has started is never cut for this.
    'speech_hold_s' below zero means he switched the hold off."""
    lead = sample.get('speech_hold_s')
    lead = HOLD_DEFAULT_S if type(lead) not in (int, float) or not math.isfinite(lead) else lead
    if lead < 0:
        return True
    if not quiet_window(sample, brief):
        return False
    ahead = workload_ahead(sample, brief)
    return type(ahead) not in (int, float) or ahead > lead


def report_window(sample, text=None, brief=False):
    return speech_ok(sample, brief)


ACTION_REPORTS = frozenset(('last_lap', 'pit_soon', 'pit_two', 'pit_fuel_plan', 'pit_fuel_check',
                            'tyre_plan', 've_save', 've_need_stop'))


def report_speech_budget(report):
    if report.get('fuel_final_update'):
        return round(speech_seconds(report['spoken_text']) + .5, 3)
    # Safety reports may preempt a sentence. Do not require a whole-sentence
    # road window, even when the selected report uses a prepared fixed clip.
    if report['priority'] >= 2:
        return None
    from precision_audio import is_fixed
    if is_fixed(report.get('engineer'), report.get('spoken_text')):
        return round(speech_seconds(report['spoken_text']) + .5, 3)
    if report['priority'] >= 3 or report['key'] in ACTION_REPORTS or report.get('finish_save_pct'):
        return None
    return round(speech_seconds(report.get('spoken_text') or report['text']) + .5, 3)


def information_fits(sample, required, brief=False):
    """Reserve the whole sentence when the driver has a learned braking point ahead."""
    lead = workload_ahead(sample, brief)
    hold = sample.get('speech_hold_s')
    return (required is None or sample.get('on_pit_road') is True
            or type(lead) not in (float, int) or not math.isfinite(lead)
            or (type(hold) in (float, int) and hold < 0)
            or lead >= required)


def _complete(lap, bins):
    return len(lap) == bins and all(
        cell in lap and len(lap[cell]) == 3
        and all(type(n) in (int, float) and math.isfinite(n) for n in lap[cell])
        and lap[cell][0] > 0 for cell in range(bins))


class LearnedLap(MutableMapping):
    """Bound validation to one finished lap. Edits and mutable rows use the full check."""
    __slots__ = ('_cells', '_checked_bins')

    def __init__(self, cells, bins):
        self._cells = dict(cells)
        self._checked_bins = (bins if all(type(row) is tuple for row in self._cells.values())
                              and _complete(self._cells, bins) else None)

    def __getitem__(self, key):
        return self._cells[key]

    def get(self, key, default=None):
        return self._cells.get(key, default)

    def __len__(self):
        return len(self._cells)

    def __iter__(self):
        return iter(self._cells)

    def __setitem__(self, key, value):
        self._checked_bins = None
        self._cells[key] = value

    def __delitem__(self, key):
        self._checked_bins = None
        del self._cells[key]

    def complete(self, bins):
        return self._checked_bins == bins or _complete(self._cells, bins)


class TrackSpeechWindows:
    """Learn this car/layout's repeatable low-workload stretches, in memory only."""
    BINS = 200

    def __init__(self):
        self.reset()

    def reset(self):
        self.laps = deque(maxlen=3)
        # Only shorten driver-adjustment windows. Keep this separate from
        # the persisted three-field bins and from the spotter's speech rules.
        self._bends = deque(maxlen=3)
        self._bend_mask = bytearray(self.BINS)
        self._current_bends = bytearray(self.BINS)
        self.cells = {}
        self.previous = None
        self.clean = False
        self.rates = deque(maxlen=6)
        self._lap_pair = None
        self._lap_progress_pair = None

    def ingest(self, sample):
        p = self.previous
        # Separate freshness evidence; retained speed rates alone cannot attest
        # to a consecutive current approach after a gap or a boundary.
        self._lap_pair = None
        self._lap_progress_pair = None
        pct, lap, at = (sample.get(k) for k in ('distance_pct', 'lap_number', 'session_time'))
        valid = (type(pct) in (float, int) and math.isfinite(pct) and 0 <= pct < 1
                 and type(lap) in (float, int) and type(at) in (float, int)
                 and sample.get('on_track') is True and sample.get('is_replay') is False
                 and sample.get('on_pit_road') is False)
        if not valid:
            self.previous = None
            self.cells = {}
            self._current_bends = bytearray(self.BINS)
            self.clean = False
            self.rates.clear()
            return
        if p and lap == p['lap_number'] + 1 and p['distance_pct'] > .95 and pct < .03:
            if (self.clean and len(self.cells) >= self.BINS * .94
                    and sample.get('incidents') == p.get('incidents')
                    and 0 < at - p['session_time'] <= .5 and not int(sample.get('session_flags') or 0) & 0xC108):
                self.laps.append(LearnedLap(self.cells, self.BINS))
                self._bends.append(self._current_bends)
                self._bend_mask = bytearray(map(max, zip(*self._bends)))
            self.cells = {}
            self._current_bends = bytearray(self.BINS)
            self.clean = True
        elif p is None or lap != p['lap_number']:
            self.cells = {}
            self._current_bends = bytearray(self.BINS)
            # The first observed sample has no previous frame below. A real
            # caution on that sample must still disqualify the learned lap.
            self.clean = pct <= .03 and not int(sample.get('session_flags') or 0) & 0xC108
        if p:
            dt, delta = at - p['session_time'], pct - p['distance_pct']
            if (lap == p['lap_number'] and 0 < dt <= .5 and 0 < delta < .05
                    and self._lap_driving(p) and self._lap_driving(sample)):
                self._lap_pair = (at, lap, pct)
            if (lap == p['lap_number'] and 0 < dt <= .5 and 0 < delta < .05
                    and self._lap_driving(p, strict=False) and self._lap_driving(sample, strict=False)):
                self._lap_progress_pair = (at, lap, pct)
            if not 0 < dt <= .5 or (lap == p['lap_number'] and not 0 <= delta < .05):
                self.clean = False
            if sample.get('incidents') != p.get('incidents') or int(sample.get('session_flags') or 0) & 0xC108:
                self.clean = False
            if lap == p['lap_number'] and 0 < dt <= .5 and 0 < delta < .05:
                self.rates.append(delta / dt)
                clear = (p.get('car_left_right') not in (2, 3, 4, 5, 6)
                         and sample.get('car_left_right') not in (2, 3, 4, 5, 6))
                low = clear and quiet_window(p) and quiet_window(sample)
                brief_low = clear and quiet_window(p, brief=True) and quiet_window(sample, brief=True)
                first, last = int(p['distance_pct'] * self.BINS), int(pct * self.BINS)
                bend = self._loaded(p) or self._loaded(sample)
                for cell in range(first, min(last, self.BINS - 1) + 1):
                    if bend:
                        self._current_bends[cell] = 1
                    fraction = max(0., min(pct, (cell + 1) / self.BINS) - max(p['distance_pct'], cell / self.BINS)) / delta
                    total, quiet, brief_quiet = self.cells.get(cell, (0., 0., 0.))
                    self.cells[cell] = (total + dt * fraction, quiet + dt * fraction * low,
                                        brief_quiet + dt * fraction * brief_low)
        self.previous = dict(sample)

    @staticmethod
    def _loaded(sample):
        # A small steering input at speed can still mean a fast bend.
        # This extra veto uses ~0.4 g when the channel is available.
        lat = sample.get('lat_accel_mps2')
        return type(lat) in (float, int) and math.isfinite(lat) and abs(lat) >= 4.

    @staticmethod
    def _lap_driving(sample, strict=True):
        def number(key):
            value = sample.get(key)
            return value if type(value) in (int, float) and math.isfinite(value) else None
        flags, speed, brake, throttle = (number(k) for k in ('session_flags', 'speed_mps', 'brake', 'throttle'))
        return (sample.get('on_track') is True and sample.get('is_replay') is False
                and sample.get('on_pit_road') is False and sample.get('session_state') == 4
                and sample.get('track_surface') in (None, 3) and sample.get('car_left_right') == 1
                and flags is not None and flags >= 0 and not int(flags) & 0xC119
                and speed is not None and speed > 2 and brake is not None and 0 <= brake <= 1
                and throttle is not None and 0 <= throttle <= 1 and (not strict or quiet_window(sample)))

    def lap_ready(self, sample, preparation=False):
        """Complete observed history and a fresh strict current approach."""
        pair = self._lap_progress_pair if preparation else self._lap_pair
        if (not self.laps or not self._lap_driving(sample, strict=not preparation)
                or pair != tuple(sample.get(k) for k in ('session_time', 'lap_number', 'distance_pct'))):
            return False
        return all(lap.complete(self.BINS) if isinstance(lap, LearnedLap) else _complete(lap, self.BINS)
                   for lap in self.laps)

    def lap_budget(self, sample):
        """Numeric CLEAR-traffic lap calls only: brief history, STRICT start.

        The future hold refers to the established brief maneuver boundary,
        allowing full-throttle gentle corrections below .30 rad. Other calls
        and rear-only traffic retain the general strict policy. The 8s cap and
        20%/1s margin are engineering bounds, not a prediction guarantee.
        """
        if not self.lap_ready(sample):
            return None
        pct = sample['distance_pct']
        first, seconds, distance = int(pct * self.BINS), 0., 0.
        for offset in range(self.BINS):
            observations = [lap[(first + offset) % self.BINS] for lap in self.laps]
            # Never cross observed brief workload/overlap. The ordinary 95%
            # rule remains unchanged, including on later numeric CLEAR laps.
            if any(not math.isclose(v[2], v[0], rel_tol=1e-12, abs_tol=1e-12) for v in observations):
                break
            fraction = 1 - (pct * self.BINS - first) if offset == 0 else 1.
            seconds += min(v[0] for v in observations) * fraction
            distance += fraction / self.BINS
        if not self.rates or any(not math.isfinite(rate) or rate <= 0 for rate in self.rates):
            return None
        seconds = min(seconds, distance / max(self.rates), 30.)
        return min(8., max(0., seconds * .8 - 1.))

    def view(self, sample):
        # 'corner_in_s': seconds to the next braking or turning, whoever is beside us (the spotter's
        # "계속 왼쪽" is worth saying just before it). The other two also count a car alongside as busy.
        result = {'speech_window_s': None, 'workload_in_s': None, 'brief_workload_in_s': None,
                  'corner_in_s': None, 'speech_learned_laps': len(self.laps)}
        if sample.get('on_pit_road') is True or (type(sample.get('speed_mps')) in (float, int) and sample['speed_mps'] < 2):
            return result
        pct = sample.get('distance_pct')
        if len(self.laps) < 2 or type(pct) not in (float, int) or not 0 <= pct < 1:
            return result
        seconds, control = self._quiet_ahead(pct, include_control=True) if quiet_window(sample) else (0., 0.)
        # Disk history has no lateral-acceleration evidence. It can still
        # support routine reports, but must not authorize a manual adjustment.
        result['control_workload_in_s'] = (None if len(self._bends) < 2 else
                                           0. if self._loaded(sample) else round(control, 2))
        brief_seconds = self._quiet_ahead(pct, brief=True) if quiet_window(sample, brief=True) else 0.
        if sample.get('car_left_right') in (2, 3, 4, 5, 6):
            return {**result, 'speech_window_s': 0., 'workload_in_s': 0., 'brief_workload_in_s': 0., 'corner_in_s': round(seconds, 2)}
        # 'speech_window_s' keeps its safety margin for the display; the hold uses the plain estimate.
        return {**result, 'speech_window_s': round(max(0., seconds * .8 - 1.), 2), 'workload_in_s': round(seconds, 2),
                'brief_workload_in_s': round(brief_seconds, 2), 'corner_in_s': round(seconds, 2)}

    def _quiet_ahead(self, pct, brief=False, include_control=False):
        """Seconds of learned low-workload road ahead of this point, at most 30."""
        first, seconds, distance = int(pct * self.BINS), 0., 0.
        control = None
        for offset in range(self.BINS):
            cell = (first + offset) % self.BINS
            observations = [lap.get(cell) for lap in self.laps]
            if any(v is None or v[0] <= 0 or v[2 if brief and len(v) > 2 else 1] / v[0] < .95 for v in observations):
                break
            if include_control and control is None and self._bend_mask[cell]:
                control = min(seconds, distance/max(self.rates)) if self.rates else seconds
            duration = min(v[0] for v in observations)
            if offset == 0:
                duration *= 1 - (pct * self.BINS - first)
            distance += (1 - (pct * self.BINS - first) if offset == 0 else 1) / self.BINS
            seconds += duration
        # A faster current approach must shorten the budget, never extend it.
        if self.rates:
            seconds = min(seconds, distance / max(self.rates))
        seconds = min(seconds, 30.)
        if include_control:
            return seconds, seconds if control is None else min(seconds, control)
        return seconds
