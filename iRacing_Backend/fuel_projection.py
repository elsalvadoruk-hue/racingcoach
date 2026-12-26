"""Distance-aligned consumption for the live pit wall. All inputs are local observations."""
from array import array
from collections import deque
import math
from statistics import median


class FuelProfile:
    """Keep only the shape of the last five measured laps.

    A full lap costs the measured litres per lap. A partial lap can include
    all the long straights or mostly coasting. Match the position on clean
    laps, then apply that fraction to the same rate used for the full laps.
    Each lap uses two fixed-size arrays, independent of the SDK sample rate.
    """

    BINS = 200

    def __init__(self):
        self.laps = deque(maxlen=5)
        self.long_rates = deque(maxlen=30)
        self.clock_laps = deque(maxlen=10)
        self.building = None

    def reset(self):
        self.laps.clear()
        self.long_rates.clear()
        self.clock_laps.clear()
        self.building = None

    def start(self, pct, at, fuel, *, crossing=None):
        self.building = None
        if fuel <= 0 or crossing is None and not 0 <= pct <= .002:
            return
        self.start_time, self.start_fuel = crossing or (at, fuel)
        self.building = array('f', [0.]) * (2 * (self.BINS + 1))
        self.index = 1
        if crossing and pct > 0:
            # The first tick can already be past one or more bins. Use
            # the interpolated start line, never extrapolate backwards.
            self.advance(dict(clean=True, pct=0., at=self.start_time, fuel=self.start_fuel), pct, at, fuel)

    def advance(self, prev, pct, at, fuel):
        points = self.building
        if points is None:
            return
        if not (prev['clean'] and prev.get('measured', prev['clean']) and 0 <= pct <= 1
                and 0 <= pct - prev['pct'] <= .04 and 0 < at-prev['at'] <= 2
                and 0 < fuel <= prev['fuel'] + .02):
            self.building = None
            return
        # No allocations for the great majority of high-frequency samples.
        if self.index > pct * self.BINS or pct == prev['pct']:
            return
        while self.index <= pct * self.BINS:
            ratio = (self.index / self.BINS - prev['pct']) / (pct - prev['pct'])
            i = 2 * self.index
            points[i] = self.start_fuel - (prev['fuel'] + ratio * (fuel - prev['fuel']))
            points[i+1] = prev['at'] - self.start_time + ratio * (at - prev['at'])
            self.index += 1

    def complete(self, prev, at, fuel, clean):
        if prev['pct'] != 1.:
            self.advance(prev, 1., at, fuel)
        points, self.building = self.building, None
        cost = prev['start_fuel'] - fuel
        self.long_rates.append(cost)
        measured = (clean and points is not None and self.index == self.BINS + 1
                    and cost >= .05 and 20 < points[-1] < 1800)
        lap = prev.get('lap')
        numbered = type(lap) in (float, int) and math.isfinite(lap) and int(lap) == lap and lap >= 0
        if not numbered or self.clock_laps and lap != self.clock_laps[-1][0]+1:
            self.clock_laps.clear()
        if numbered:
            self.clock_laps.append((lap, points[-1] if measured else None))
        if not measured:
            # Even a rejected shape ages out older observations.
            self.laps.append(None)
            return
        elapsed = points[-1]
        for i in range(0, len(points), 2):
            points[i] = max(0., min(1., 1. - points[i]/cost))
            points[i+1] = max(0., min(1., 1. - points[i+1]/elapsed))
        points[-2] = points[-1] = 0.
        self.laps.append(points)

    def remaining(self, pct):
        if len(self.laps) < 3 or pct is None or not 0 <= pct < 1:
            return None
        pos = pct * self.BINS
        i, ratio = int(pos) * 2, pos - int(pos)
        fuel, times = [], []
        for row in self.laps:
            if row is not None:
                fuel.append(row[i] + ratio * (row[i+2] - row[i]))
                times.append(row[i+1] + ratio * (row[i+3] - row[i+1]))
        if len(fuel) < 2 or max(fuel) - min(fuel) > (.01 if len(fuel) == 2 else .08):
            return None
        return median(fuel), median(times), len(fuel)

    def stop_pace(self, completed, recent):
        """Estimate running time after a refill using this stint's flying laps.

        The last few laps on a nearly empty tank can bias several remaining
        laps in the same direction. Exclude the start, incomplete profiles,
        isolated delays and regimes no longer consistent with the live pace.
        """
        if not self.clock_laps or self.clock_laps[-1][0] != completed or not recent:
            return None
        laps = [v for lap, v in self.clock_laps if lap > 1 and v is not None]
        if len(laps) < 5:
            return None
        typical = median(laps)
        if abs(typical-recent) > .013*recent:
            return None
        good = [v for v in laps if abs(v-typical) <= .015*typical]
        flying = sum(lap > 1 for lap, _ in self.clock_laps)
        if len(good) >= max(5, .75*flying):
            return sum(good)/len(good)

    def pit_entry_saving(self, pct, gate, rate, pit_l):
        """Bound the approach and pit segment separately, in litres, on a committed in-lap."""
        profile = self.remaining(pct)
        if not profile or profile[2] < 3 or not pct < gate < 1:
            return

        def fraction(curve, position):
            x = position*self.BINS
            i = int(x)*2
            return curve[i] + (x-int(x))*(curve[i+2]-curve[i])

        road = [rate*(fraction(row, pct)-fraction(row, gate)) for row in self.laps if row is not None]
        if min(road) < 0:
            return
        # Take the costliest approach. Do not use the whole-route median as
        # evidence that this driver will also coast on the way to the lane.
        return profile[0]*rate - max(road) - pit_l

    def rejoin_pace(self, completed, since, recent):
        """Bridge the pit lap and out lap only, until there is a new flying lap."""
        if since not in (0, 1) or not self.clock_laps:
            return
        last = self.clock_laps[-1][0]
        if 0 <= completed - since - last <= 2:
            return self.stop_pace(last, recent)

    def pit_reference(self, gates):
        """Time the same three sections on prior clean laps at their actual pace."""
        sections = []
        for curve, (lap, seconds) in zip(reversed(self.laps), reversed(self.clock_laps)):
            if curve is None or not seconds or lap <= 1 or lap >= gates[0][1]:
                continue
            crossings = []
            for _, number, pct in gates:
                pos = pct * self.BINS
                i, ratio = int(pos)*2 + 1, pos - int(pos)
                remaining = curve[i] + ratio * (curve[i+2] - curve[i])
                crossings.append((number - gates[0][1] + 1 - remaining) * seconds)
            intervals = tuple(b-a for a, b in zip(crossings, crossings[1:]))
            if min(intervals) <= 0:
                return None
            sections.append(intervals)
        if len(sections) < 3 or max(map(sum, sections)) - min(map(sum, sections)) > 1.5:
            return None
        return tuple(median(column) for column in zip(*sections)), len(sections)

    def elapsed_fraction(self, pct):
        """Clock phase at a scored position, independent of the fuel fraction."""
        if pct is None or not 0 <= pct < 1:
            return None
        pos = pct * self.BINS
        i, ratio = int(pos)*2 + 1, pos - int(pos)
        times = [1. - (row[i] + ratio * (row[i+2] - row[i])) for row in self.laps if row is not None]
        if len(times) < 3 or max(times) - min(times) > .02:
            return None
        phase = median(times)
        return phase if 0 <= phase < 1 and abs(phase-pct) <= .14 else None

    def stop_rate(self, samples, peak, distance, reserve, capacity, fuel, profiles):
        """Set only the refuelling rate. Dry warnings always use the recent peak.

        Near the limit of a long stint, saving before a stop can hide
        substantially higher consumption earlier in this race. For a normal
        partial fill, a single isolated peak should not multiply over every
        remaining lap. Use the centre only with five consistent measurements
        and enough reserve to cover the *entire* difference at the high rate.
        """
        if (not peak or not distance or not capacity or fuel is None or fuel < 0
                or distance*peak*.9 <= fuel or distance < 2):
            return peak, 'RECENT_MAX'
        if len(self.long_rates) >= 15 and distance >= 20 and distance*peak >= .90*capacity:
            earlier = sorted(self.long_rates)[3*len(self.long_rates)//4]
            if 1.02 * peak < earlier < 1.18 * peak:
                return earlier, 'LONG_STINT'
        if (not profiles or profiles < 3 or not isinstance(samples, (tuple, list, deque))
                or len(samples) != 5 or not reserve or distance*peak >= .9*capacity):
            return peak, 'RECENT_MAX'
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in samples):
            return peak, 'RECENT_MAX'
        lo, _, middle, second, high = sorted(samples)
        delta = high-middle
        if (peak == high and samples[-1] != high and high-lo < .04*middle
                and high-second > .005*middle and delta >= 2*median(abs(v-middle) for v in samples)
                and delta*distance <= (2/3)*reserve*peak):
            return middle, 'ISOLATED_PEAK'
        return peak, 'RECENT_MAX'


def pending_refill(view):
    """No immediate decision if a single uncertain crossing alone requires another stop."""
    return bool(view.get('finish_provisional') and view.get('own_stops')
                and view.get('fuel_recommended_shorter_l') == 0 and (view.get('fuel_laps') or 0) > 2.5)


def no_stop_laps(view):
    """Track distance still to drive, excluding reserve and fuel-profile corrections."""
    if view.get('fuel_no_stop_longer'):
        return view.get('fuel_no_stop_laps')
    return view.get('remaining_laps')


def whole_litres(amount):
    """Round the unformatted demand up once, allowing only floating-point noise."""
    return math.ceil(amount - 1e-9) if amount is not None and amount > 1e-9 else 0
