"""Bounded, causal evidence from a single acceleration or braking passage."""
from math import isfinite


def number(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def disturbed(s):
    vertical = number(s.get('vert_accel_mps2'))
    if vertical is not None and abs(vertical-9.81) > 4:
        return True
    return any((number(s.get(w+'_rumble')) or 0) > 0 for w in ('LF','RF','LR','RR'))


def fresh(s):
    return (s.get('input_fresh') is not False and not s.get('input_after_gap')
            and not s.get('input_held') and not s.get('input_retransmitted')
            and not s.get('input_stale') and not s.get('input_rewound'))


def mechanical_settings(s):
    """Other independent controls must match from selection through remeasurement."""
    return tuple(s.get(k) for k in ('setup_fingerprint', 'tc_setting_2', 'front_arb_raw',
                                    'rear_arb_raw', 'front_arb', 'rear_arb', 'rear_wing',
                                    'pressure_lf', 'pressure_rf', 'pressure_lr', 'pressure_rr'))


class ExitEvidence:
    """One clean, bilateral overspeed run plus independent evidence of lost control."""
    def __init__(self):
        self.last = self.gas = self.gear = None
        self.unusable_until = -1.
        self.start = self.support = None
        self.longest = self.max_slip = self.lift = self.correction = 0.
        self.measured = self.spin = False
        self.interrupted = False
        self.wheel_missing = False

    def observe(self, s, power, gas, brake, counter, *, gear_since=None):
        t, v = s['session_time'], s['speed_mps']
        gear = number(s.get('gear'))
        raw = number(s.get('throttle_raw'))
        if raw is None:
            raw = gas
        if self.last is not None and not 0 < t-self.last <= .12+1e-9:
            self.interrupted = True
            self.start = None
        self.last = t
        if gear is None or gear <= 0 or gear != self.gear:
            self.unusable_until = max(self.unusable_until, (gear_since if gear_since is not None else t)+.30)
        if self.gas is not None and raw is not None and raw-self.gas > .22:
            self.unusable_until = max(self.unusable_until, t+.25)
        self.gear, self.gas = gear, raw
        if disturbed(s):
            self.unusable_until = max(self.unusable_until, t+.15)
        if (not fresh(s) or not power or t < self.unusable_until or brake is None or brake >= .02
                or gas is None or raw is None or v <= 15 or not gear or gear < 0):
            self.start = None
            return
        wheels = [number(s.get(k+'_wheel_speed')) for k in ('LF','RF','LR','RR')]
        if None in wheels or min(wheels)<.55*v or max(wheels)>1.6*v:
            self.start = None
            self.wheel_missing = True
            return
        lf, rf, lr, rr = wheels
        left, right = (lr-lf)/v, (rr-rf)/v
        if abs((lf+rf)/(2*v)-1) >= .035 or abs(left-right) >= .12:
            self.start = None
            return
        spinning = gas >= .65 and min(left,right) > .04 and left+right > .16
        if gas >= .65:
            self.measured = True
        if self.start is None:
            if not spinning:
                return
            self.start, self.speed, self.pct = t, v, s['distance_pct']
            self.demand = self.peak = raw
            self.correcting, self.run, self.confirmed = None, 0., False
            self.corrected = False
        age = t-self.start
        if spinning and not self.confirmed:
            self.run = age
            self.max_slip = max(self.max_slip, (left+right)*.5)
            self.longest = max(self.longest, self.run)
            if self.run >= .30-1e-8:
                self.spin = True
        elif self.run < .30-1e-8:
            self.start = None
            return
        else:
            # Continue observing recovery; never bridge two short slip pulses.
            self.confirmed = True
        if counter is not True:
            self.correcting = None
        elif self.correcting is None:
            self.correcting = t
        self.peak = max(self.peak, raw)
        drop = self.peak-raw
        correction = t-self.correcting if self.correcting is not None else 0.
        self.lift, self.correction = max(self.lift,drop), max(self.correction,correction)
        # A short correction can finish before the recovery check. Keep it
        # only within this continuous episode, never across a new start.
        self.corrected |= drop > .15 or correction >= .12
        if self.run >= .30-1e-8 and age >= .45 and self.support is None:
            acceleration = (v-self.speed)/age
            longitudinal = number(s.get('long_accel_mps2'))
            if (self.corrected
                    or gas >= .65 and acceleration < 1.5 and (longitudinal is None or longitudinal < 2.5)):
                self.support = (self.pct, self.speed, gear, acceleration, self.demand)
        if age >= 1. and self.confirmed:
            self.start = None


def similar_exit(a, b, length):
    """Separate laps at the same site. All non-TC settings must stay fixed."""
    if not a or not b or not a.get('support') or not b.get('support'):
        return False
    x, y = a['support'], b['support']
    return (0 < b['lap']-a['lap'] <= 3 and a['other'] == b['other'] and x[2] == y[2]
            and None not in (a['fuel'], b['fuel'], a['entry'], b['entry'], a['temp'], b['temp'])
            and abs(a['fuel']-b['fuel']) <= 5 and abs(a['temp']-b['temp']) <= 3
            and abs(a['entry']-b['entry']) <= 2 and abs(x[1]-y[1]) <= 3 and abs(x[4]-y[4]) <= .1
            and length is not None and length > 0 and abs(x[0]-y[0])*length <= 30)


def common_braking(a, b):
    """Distance, ABS exposure and duration over exactly the same speed range."""
    x, y = a.get('profile'), b.get('profile')
    if not x or not y:
        return
    start, target = min(x[0],y[0]), max(x[1],y[1])
    if start-target < 10:
        return
    result, positions = [], []
    for high, _, values in (x,y):
        i, j = (high-start)*3, (high-target)*3
        span = values[j]-values[i]
        distance = values[j+1]-values[i+1]
        if span < .5 or distance < 10 or (start-target)/span < 2:
            return
        result.append((distance, values[j+2]-values[i+2], span))
        positions.append(values[i+1])
    if abs(positions[0]-positions[1]) <= 10:
        return result


def comparable_input(a, b, control):
    """Match the driver's input, independently of the subsequent lap time."""
    if control == 'brake_bias' and (a.get('braking') or b.get('braking')):
        # The bias comparison measures the actual braking onset, which can
        # precede the geometric corner entry. Its stored speed is in km/h.
        x, y = a.get('braking'), b.get('braking')
        return bool(x and y and (number(x.get('gear')) or 0)>0 and x['gear'] == y.get('gear')
                    and abs(x['onset_m'] - y['onset_m']) <= 10
                    and abs(x['speed'] - y['speed']) <= 3 and abs(x['pedal'] - y['pedal']) <= .1)
    field = 'power_input' if control == 'tc' else 'brake_input'
    x, y = a.get(field), b.get(field)
    if x is None or y is None or None in x or None in y:
        return False
    # Distance in m, speed in m/s, gear and normalized pedal at this phase.
    return (x[2] == y[2] and x[2] > 0 and abs(x[0]-y[0]) <= 12
            and abs(x[1]-y[1]) <= 1.5 and abs(x[3]-y[3]) <= .1)


class BrakeEvidence:
    """Resolve front, rear and both-axle symptoms in one uninterrupted brake application."""
    def __init__(self):
        self.ready = True
        self.gear = self.start = self.last = self.onset = self.previous = None
        self.duration = self.active = self.travel = self.trail = self.peak = 0.
        self.held = self.best = 0.
        self.lock_start = None
        self.longest = 0.
        self.side = self.dominant = None
        self.ended = self.correction = self.mixed = False
        self.weak = self.early = False
        self.weak_since = self.counter_since = None
        self.rear_correction = False
        self.first = {}

    def observe(self, s, braking, brake, counter):
        t, v = s['session_time'], s['speed_mps']
        gear = number(s.get('gear'))
        if self.gear is not None and self.gear != gear:
            self.shift = t
        self.gear = gear
        if self.previous is not None:
            old, was_active, speed = self.previous
            dt = t-old
            if 0 < dt <= .12+1e-9 and fresh(s):
                self.duration += dt
                self.travel += .5*(v+speed)*dt
                if was_active is True:
                    self.active += dt
            else:
                self.ready = False
            self.previous = None
        if not braking:
            if self.start is not None:
                self.ended = True
            return
        if self.start is None:
            self.start, self.speed, self.onset = t, v, s['distance_pct']
            self.onset_gear = gear
        age = t-self.start
        self.previous = (t, s.get('abs_active'), v)
        # Pedal input is measurable even when wheel speeds are unavailable.
        self.peak = max(self.peak, brake)
        wheels = [number(s.get(w+'_wheel_speed')) for w in ('LF','RF','LR','RR')]
        throttle = number(s.get('throttle'))
        raw = number(s.get('throttle_raw', throttle))
        if (self.ended or not fresh(s) or not gear or gear < 0 or t-getattr(self,'shift',-1.) <= .30
                or disturbed(s) or type(s.get('abs_active')) is not bool
                or throttle is None or raw is None or not 0 <= throttle < .05 or not 0 <= raw < .05
                or None in wheels or min(wheels)<.55*v or max(wheels)>1.4*v
                or number(s.get('steering_rad')) is None):
            self.ready = False
            return
        trail = brake < self.peak-.15 or abs(s['steering_rad']) >= .16
        if trail and self.last is not None:
            self.trail += t-self.last
        self.last = t
        front, rear = max(wheels[:2]) < .88*v, max(wheels[2:]) < .88*v
        # A single locked wheel on the opposite axle rules out an isolated
        # bias diagnosis, even if the rest of the stop looks consistent.
        if ((front and not rear and min(wheels[2:]) < .88*v)
                or (rear and not front and min(wheels[:2]) < .88*v)):
            self.mixed = True
        # Preserve observed wheel slip even when ABS is active. That portion
        # cannot identify a bias fault but matters in the follow-up check.
        if front or rear:
            if self.lock_start is None:
                self.lock_start = t
            self.longest = max(self.longest,t-self.lock_start)
        else:
            self.lock_start = None
        if front:
            self.first.setdefault('front', age)
        if rear:
            self.first.setdefault('rear', age)
        side = ('both' if front and rear else 'front' if front and min(wheels[2:])>.96*v
                else 'rear' if rear and min(wheels[:2])>.96*v else None)
        if brake < .3 or s['abs_active']:
            side = None
        if side != self.side:
            self.side, self.since = side, t
        if side != 'rear' or counter is not True:
            self.counter_since = None
        elif self.counter_since is None:
            self.counter_since = t
        if side:
            held = t-self.since
            if held >= .25-1e-8:
                if self.dominant is not None and self.dominant != side:
                    self.mixed = True
                self.dominant = side
                self.best = max(self.best, held)
                self.early |= self.since-self.start <= .5 and not trail
                self.correction |= counter is True
                self.rear_correction |= self.counter_since is not None and t-self.counter_since >= .12
        # Require support over successive source frames. An isolated slow
        # sample at the first 400 ms check is not a sustained loss.
        if .4 <= age <= 1. and brake >= .55 and (self.speed-v)/age < 4.:
            if self.weak_since is None:
                self.weak_since = t
            self.weak |= t-self.weak_since >= .12
        else:
            self.weak_since = None

    def action(self):
        # Low sampled duty can miss a short ABS pulse. A pressure command
        # or an isolated steering correction cannot establish a map problem.
        if (not self.ready or self.mixed or self.duration < .65 or self.peak < .55
                or self.active >= .1*self.duration or not self.early):
            return None
        if self.dominant == 'both' and self.weak:
            return 'abs'
        if self.active or len(self.first)!=1:
            return None
        if self.dominant == 'rear' and self.rear_correction:
            return 'forward'
        if self.dominant == 'front' and self.weak and not self.correction:
            return 'rearward'
