"""Eligible braking/power passages and screen-only control observations.

Lap accumulation is retained for steering calibration and diagnostics only.
Pass evidence cannot establish a setting effect or authorize a numeric target.
"""
from array import array
from collections import deque
import math
from statistics import median
from control_evidence import fresh

MIN_RUN_S, STEER_MIN, YAW_MIN = .25, .08, .15
PASSES_NEEDED = 3
PEDAL_EPSILON = 2**-23

# Observation gates, not thresholds for changing an ABS map. Distances come
# from the track coordinate, checked against speed/time, never v^2/(2*a).
ABS_COMPARE_PASSES = 4
ABS_MAX_GAP_S = .12
ABS_MIN_BRAKE_S = .8
ABS_MIN_SPEED_DROP_MPS = 10.
ABS_MAX_DECEL_MPS2 = 25.
ABS_TARGET_HOLD_S = .25
ABS_MAX_TRACE_POINTS = 512


def _abs_scope(identity, sample, length):
    if not isinstance(identity, dict) or identity.get('game') != 'iracing':
        return None
    if (not identity.get('car_path') or identity.get('track_id') is None
            or finite(sample.get('session_num')) is None
            or not sample.get('setup_fingerprint') or sample.get('control_geometry') is None
            or finite(length) is None or not 100 <= length <= 30000):
        return None
    return (tuple(identity.get(k) for k in ('game', 'car_path', 'car_id', 'car_version',
                'track_id', 'track_config', 'session_id', 'subsession_id')),
            sample['session_num'], sample['setup_fingerprint'], sample['control_geometry'], length)


def _abs_new_trace(identity, sample, length, corner):
    scope = _abs_scope(identity, sample, length)
    reasons = []
    if scope is None:
        reasons.append('IRACING_CONTEXT_REQUIRED')
    if corner is None:
        reasons.append('MAPPED_CORNER_REQUIRED')
    if any(finite(sample.get(k)) is None for k in ('brake_bias', 'abs_setting', 'tc_setting')):
        reasons.append('SETTINGS_UNKNOWN')
    return dict(scope=scope, length=length, reasons=reasons, points=[], started=False,
                ended=False, fuel=[], temperature=[], min_speed=None, integrated_distance=0.,
                episode_start_at=None, initial_overlap_s=0., throttle_source=None)


def _abs_observe(trace, s, previous, dt, phase, old_phase, identity, length):
    """Keep a single complete, continuous braking episode inside a clean pass."""
    if trace['reasons']:
        return
    reason = None
    if _abs_scope(identity, s, length) != trace['scope']:
        reason = 'CONTEXT_CHANGED'
    elif not 0 < dt <= ABS_MAX_GAP_S+1e-9:
        reason = 'BRAKING_SAMPLE_GAP'
    elif any(frame.get('input_fresh') is False or frame.get('input_stale') is True
             or frame.get('input_retransmitted') is True or frame.get('input_held') is True
             or frame.get('input_rewound') is True or frame.get('input_after_gap') is True
             for frame in (s, previous)):
        reason = 'SOURCE_NOT_FRESH'
    # Require known, bounded conditions throughout the corner, not just at entry.
    for field, values, tolerance in (('fuel_l', trace['fuel'], 3.),
                                     ('track_temp_c', trace['temperature'], 2.)):
        value = finite(s.get(field))
        if value is None or (field == 'fuel_l' and value < 0):
            reason = reason or 'CONDITIONS_UNKNOWN'
        elif not values:
            values.extend((value, value))
        else:
            values[:] = (min(values[0], value), max(values[1], value))
            if values[1]-values[0] > tolerance:
                reason = reason or 'CONDITIONS_CHANGED'
    if reason:
        trace['reasons'].append(reason)
        return
    if phase != 'brake':
        if trace['started']:
            trace['ended'] = True
        return
    if trace['ended']:
        trace['reasons'].append('MULTIPLE_BRAKING_EPISODES')
        return
    if not trace['started']:
        if old_phase not in ('idle', 'power'):
            trace['reasons'].append('BRAKING_START_UNOBSERVED')
            return
        trace['started'] = True
        trace['episode_start_at'] = s['session_time']
    speed, pct, at = (finite(s.get(k)) for k in ('speed_mps', 'distance_pct', 'session_time'))
    throttle_source = 'throttle_raw' if 'throttle_raw' in s else 'throttle'
    throttle = pedal_ratio(s.get(throttle_source))
    if (speed is None or not 22 < speed < 120 or pct is None or not 0 <= pct <= 1
            or type(s.get('abs_active')) is not bool or throttle is None):
        trace['reasons'].append('BRAKING_CHANNELS_UNKNOWN_OR_INVALID')
        return
    points = trace['points']
    if trace['throttle_source'] is not None and throttle_source != trace['throttle_source']:
        trace['reasons'].append('THROTTLE_SOURCE_CHANGED')
        return
    trace['throttle_source'] = throttle_source
    if throttle > .05:
        if not points and at-trace['episode_start_at'] <= .3+1e-9:
            trace['initial_overlap_s'] = at-trace['episode_start_at']
            return
        trace['reasons'].append('THROTTLE_DURING_BRAKING')
        return
    if not points:
        trace['initial_overlap_s'] = at-trace['episode_start_at']
        if trace['initial_overlap_s'] > .3+1e-9:
            trace['reasons'].append('INITIAL_THROTTLE_OVERLAP_TOO_LONG')
            return
    if len(points) >= ABS_MAX_TRACE_POINTS:
        trace['reasons'].append('BRAKING_TRACE_LIMIT')
        return
    active_s = 0.
    if points or finite(previous.get('speed_mps')) is not None:
        old_t, old_x, old_v, old_abs_s, old_abs = (points[-1] if points else (
            previous['session_time'], previous['distance_pct']*length, previous['speed_mps'], 0., False))
        step = at-old_t
        distance = pct*length-old_x
        expected = (speed+old_v)*.5*step
        # Reject speed spikes, rebounds and coordinate jumps even when the
        # existing broad pass-continuity gate would accept them.
        if (abs(speed-old_v)/step > ABS_MAX_DECEL_MPS2+1e-6
                or speed-(trace['min_speed'] if points else old_v) > .5
                or distance <= 0 or abs(distance-expected) > max(.75, expected*.25)):
            trace['reasons'].append('BRAKING_DYNAMICS_DISCONTINUITY')
            return
        active_s = old_abs_s + step*old_abs
        if points:
            trace['integrated_distance'] += expected
            if abs(pct*length-points[0][1]-trace['integrated_distance']) > max(2., trace['integrated_distance']*.1):
                trace['reasons'].append('BRAKING_DISTANCE_DISCONTINUITY')
                return
    points.append((at, pct*length, speed, active_s, s['abs_active']))
    trace['min_speed'] = speed if trace['min_speed'] is None else min(trace['min_speed'], speed)


def _abs_finished(trace):
    result = dict(trace)
    reasons = list(trace['reasons'])
    points = trace['points']
    if not reasons:
        if not trace['ended']:
            reasons.append('BRAKING_END_UNOBSERVED')
        if (len(points) < 8 or points[-1][0]-points[0][0] < ABS_MIN_BRAKE_S-1e-9
                or points[0][2]-points[-1][2] < ABS_MIN_SPEED_DROP_MPS
                or (points[0][2]-points[-1][2])/(points[-1][0]-points[0][0]) < 2.):
            reasons.append('INSUFFICIENT_SUSTAINED_DECELERATION')
    result['reasons'] = reasons
    return result


def _abs_crossing(points, speed):
    """Interpolate the observed coordinate/time at the same speed in each pass."""
    for i, (at, x, v, active_s, active) in enumerate(points):
        if i == 0 and v == speed:
            return at, x, active_s
        if i and points[i-1][2] >= speed >= v and points[i-1][2] > v:
            old_t, old_x, old_v, old_active_s, old_active = points[i-1]
            fraction = (old_v-speed)/(old_v-v)
            return (old_t+(at-old_t)*fraction, old_x+(x-old_x)*fraction,
                    old_active_s+(at-old_t)*fraction*old_active)
    return None


def _abs_comparison(rows, traces, latest_id, current_lap):
    result = dict(available=False, screen_only=True, required_passes=ABS_COMPARE_PASSES,
                  distance_source='observed_lap_distance', corners=[], excluded=[], reason_codes=[], latest_pass=None)
    groups = {}
    for row in rows:
        trace = traces.get(row['pass_id'])
        if not trace or trace['reasons']:
            result['excluded'].append(dict(pass_id=row['pass_id'],
                reason_codes=trace['reasons'] if trace else ['IRACING_CONTEXT_REQUIRED']))
        if row['corner'] is not None:
            groups.setdefault(row['corner'], []).append((row, trace))
        if trace and not trace['reasons'] and row['pass_id'] == latest_id and row['lap'] == current_lap:
            first, last = trace['points'][0], trace['points'][-1]
            seconds = last[0]-first[0]
            result['latest_pass'] = dict(pass_id=row['pass_id'], corner_id=row['corner'], lap=row['lap'],
                start_speed_mps=first[2], target_speed_mps=last[2], braking_distance_m=last[1]-first[1],
                brake_s=seconds, abs_observed_s=seconds, abs_s=last[3], abs_duty_pct=last[3]/seconds*100,
                initial_overlap_excluded_s=trace['initial_overlap_s'], throttle_source=trace['throttle_source'])
    for corner, candidates in groups.items():
        candidates = candidates[-ABS_COMPARE_PASSES:]
        if candidates[-1][0]['pass_id'] != latest_id or candidates[-1][0]['lap'] != current_lap:
            continue
        if (len(candidates) < ABS_COMPARE_PASSES
                or any(not trace or trace['reasons'] for _, trace in candidates)):
            result['reason_codes'].append('COMPARABLE_PASSES_INSUFFICIENT')
            continue
        laps = [row['lap'] for row, _ in candidates]
        scope = candidates[0][1]['scope']
        conditions = [trace for _, trace in candidates]
        if (any(trace['scope'] != scope for trace in conditions)
                or any(b != a+1 for a, b in zip(laps, laps[1:]))
                or max(t['fuel'][1] for t in conditions)-min(t['fuel'][0] for t in conditions) > 3.
                or max(t['temperature'][1] for t in conditions)-min(t['temperature'][0] for t in conditions) > 2.):
            result['reason_codes'].append('COMPARISON_CONDITIONS_DIFFER')
            continue
        starts = [t['points'][0][2] for t in conditions]
        if max(starts)-min(starts) > 2.:
            result['reason_codes'].append('ENTRY_SPEEDS_DIFFER')
            continue
        start = min(starts)
        # Leave at least 250 ms of further observed braking below the target;
        # an isolated last-frame low speed cannot supply the endpoint.
        targets = [next(p[2] for p in reversed(t['points'])
                        if p[0] <= t['points'][-1][0]-ABS_TARGET_HOLD_S) for t in conditions]
        target = max(targets)
        if start-target < ABS_MIN_SPEED_DROP_MPS:
            result['reason_codes'].append('COMMON_SPEED_RANGE_INSUFFICIENT')
            continue
        measured = []
        start_positions = []
        for row, trace in candidates:
            points = trace['points']
            first, last = _abs_crossing(points, start), _abs_crossing(points, target)
            if first is None or last is None:
                break
            seconds, distance = last[0]-first[0], last[1]-first[1]
            if seconds < .5 or distance < 10 or (start-target)/seconds < 2.:
                break
            measured.append(dict(pass_id=row['pass_id'], lap=row['lap'],
                braking_distance_m=distance, brake_s=seconds, abs_observed_s=seconds,
                abs_s=last[2]-first[2], abs_duty_pct=100*(last[2]-first[2])/seconds,
                initial_overlap_excluded_s=trace['initial_overlap_s'], throttle_source=trace['throttle_source']))
            start_positions.append(first[1])
        if len(measured) != ABS_COMPARE_PASSES:
            result['reason_codes'].append('COMMON_SPEED_RANGE_INSUFFICIENT')
            continue
        if max(start_positions)-min(start_positions) > 10.:
            result['reason_codes'].append('BRAKING_START_POSITIONS_DIFFER')
            continue
        before, recent = measured[:2], measured[2:]
        baseline = median(p['braking_distance_m'] for p in before)
        current = median(p['braking_distance_m'] for p in recent)
        tolerance = max(3., baseline*.05)
        if (any(max(p['braking_distance_m'] for p in pair)-min(p['braking_distance_m'] for p in pair) > tolerance
                for pair in (before, recent))
                or any((p['braking_distance_m']-baseline)*(current-baseline) < 0 for p in recent)):
            result['reason_codes'].append('DISTANCE_COMPARISON_INCONSISTENT')
            continue
        result['corners'].append(dict(corner_id=corner, laps=laps, passes=measured,
            start_speed_mps=start, target_speed_mps=target, baseline_distance_m=baseline,
            recent_distance_m=current, difference_m=current-baseline,
            baseline_abs_duty_pct=sum(p['abs_s'] for p in before)/sum(p['brake_s'] for p in before)*100,
            recent_abs_duty_pct=sum(p['abs_s'] for p in recent)/sum(p['brake_s'] for p in recent)*100,
            comparison='longer' if current-baseline > tolerance else 'shorter' if baseline-current > tolerance else 'similar'))
    result['available'] = bool(result['corners'])
    result['reason_codes'] = sorted(set(result['reason_codes']))
    if not result['available'] and not result['reason_codes']:
        result['reason_codes'] = ['COMPARABLE_PASSES_INSUFFICIENT']
    return result


def finite(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def pedal_ratio(value):
    """Accept one float32 step at full scale; larger excursions are bad samples."""
    value = finite(value)
    if value is None or not -PEDAL_EPSILON <= value <= 1 + PEDAL_EPSILON:
        return None
    if 0 <= value <= 1:
        return value
    return 0. if value < 0 else 1.


class ControlAdvisor:
    def __init__(self, diagnostics=None):
        self.diagnostics = diagnostics
        self.agree = [0., 0.]  # seconds with steering and yaw rate of opposite / equal sign
        self.reset()

    def reset(self):
        self.agree = [0., 0.]
        self.countersteer = None
        self.laps = deque(maxlen=5)
        self.settings = None
        self.setup_settings = None
        self.current = None
        self.previous = None
        self.passes = deque(maxlen=96)
        self.pass_generation = 0
        self.pass_signature = None
        self.pass_previous = None
        self.active_pass = None
        self.pass_seen = deque(maxlen=192)
        self.abs_traces = {}
        self._abs_comparison_key = None
        self._abs_comparison_cache = None
        self._abs_current_scope = None
        self._abs_latest_id = None
        self._abs_current_lap = None
        self._abs_latest_end_at = None
        self._view_key = self._cached_view = None

    def _new_lap(self, lap, complete):
        return {'lap': lap, 'clean': complete, 'brake_s': 0., 'abs_s': 0., 'abs_known': True,
                'brake_known': True, 'power_known': True,
                'brake_sites': [], 'power_sites': [], 'abs_sites': [], 'abs_clear': True,
                'brake_events': 0, 'power_events': 0, 'run': {'brake': 0., 'power': 0.}}

    def ingest(self, sample, *, identity=None, track_length_m=None):
        scope = _abs_scope(identity, sample, track_length_m)
        if scope != self._abs_current_scope:
            self._abs_current_scope = scope
            self.abs_traces.clear()
            self._abs_comparison_key = None
            self._abs_latest_id = None
        self._abs_current_lap = sample.get('lap_number')
        at = finite(sample.get('session_time'))
        if (self._abs_latest_end_at is not None
                and (at is None or at-self._abs_latest_end_at > 30.)):
            self._abs_latest_id = None
        self._ingest_lap(sample)
        self._ingest_pass(sample, identity=identity, track_length_m=track_length_m, diagnostics=self.diagnostics)

    def _ingest_lap(self, sample):
        self.countersteer = None
        pct, at, speed, steer, yaw = (finite(sample.get(k)) for k in (
            'distance_pct', 'session_time', 'speed_mps', 'steering_rad', 'yaw_rate'))
        brake, throttle = pedal_ratio(sample.get('brake')), pedal_ratio(sample.get('throttle'))
        lap = sample.get('lap_number')
        # LMU may provide a signed share of steering lock without a wheel angle.
        steer_limit = STEER_MIN
        if steer is None:
            steer, steer_limit = finite(sample.get('steering_lock_ratio')), .04
        valid = (None not in (pct, at, speed, brake, throttle) and type(lap) in (int, float)
                 and 0 <= pct <= 1
                 and sample.get('on_track') is True and sample.get('is_replay') is False and sample.get('on_pit_road') is False)
        previous, self.previous = self.previous, ({'at': at, 'pct': pct, 'lap': lap, 'incidents': sample.get('incidents')} if valid else None)
        settings = tuple(sample.get(k) for k in ('brake_bias', 'abs_setting', 'tc_setting'))
        setup_settings=tuple(sample.get(k) for k in ('tc_setting_2','front_arb_raw','rear_arb_raw','front_arb','rear_arb',
                                                     'rear_wing','pressure_lf','pressure_rf','pressure_lr','pressure_rr',
                                                     'tire_compound','track_wetness'))
        if settings != self.settings or setup_settings != self.setup_settings:
            # Laps driven with another setting say nothing about this one.
            self.settings, self.current = settings, None
            self.setup_settings=setup_settings
            self.laps.clear()
        if not valid or previous is None:
            self.current = None
            if sample.get('on_pit_road') is True:
                self.laps.clear()
            return
        dt = at - previous['at']
        while self.laps and self.laps[0]['lap'] < lap - 5:
            self.laps.popleft()
        clean_step = (0 < dt <= .5 and sample.get('incidents') == previous['incidents']
                      and sample.get('track_surface') in (None, 3)
                      and sample.get('lmu_lap_invalidated') is not True
                      and sample.get('lmu_count_lap_flag') in (None, 2)
                      and not int(sample.get('session_flags') or 0) & 0xC108
                      and sample.get('car_left_right') not in (2, 3, 4, 5, 6))
        rollover = lap == previous['lap'] + 1 and previous['pct'] > .9 and pct < .1
        if rollover:
            # The crossing interval belongs to both laps; check it before saving the old one.
            if clean_step and self.current and self.current['clean'] and self.current['brake_s'] >= 2:
                self.laps.append({k: v for k, v in self.current.items() if k != 'run'})
            self.current = self._new_lap(lap, True)
        elif self.current is None or lap != previous['lap']:
            self.current = self._new_lap(lap, False)
        current = self.current
        if not clean_step:
            current['clean'] = False
            return
        correction_known = steer is not None and yaw is not None
        turning = correction_known and abs(steer) > steer_limit and abs(yaw) > YAW_MIN and speed > 15
        same = correction_known and steer * yaw > 0
        if turning:
            self.agree[same] += dt
        # The usual sign relation is learned from the car; the rare opposite is a correction.
        known = sum(self.agree) > 20 and max(self.agree) > 4 * min(self.agree)
        counter = turning and known and same != (self.agree[1] > self.agree[0])
        if correction_known and known:
            self.countersteer = bool(counter)
        braking = brake > .2 and speed > 22
        if braking:
            current['brake_s'] += dt
            active = sample.get('abs_active')
            if active is None:
                current['abs_known'] = False
            elif active:
                current['abs_s'] += dt
        for kind, condition in (('brake', braking), ('power', throttle > .5 and brake < .05)):
            if condition and not correction_known:
                current[kind + '_known'] = False
            if counter and condition:
                before = current['run'][kind]
                current['run'][kind] = before + dt
                if kind == 'brake':
                    current['abs_clear'] &= sample.get('abs_active') is False
                if before < MIN_RUN_S <= current['run'][kind]:
                    current[kind + '_events'] += 1
                    current[kind + '_sites'].append(pct)
            else:
                if kind == 'brake':
                    if current['run'][kind] >= MIN_RUN_S and current['abs_clear']:
                        current['abs_sites'].append(current['brake_sites'][-1])
                    current['abs_clear'] = True
                current['run'][kind] = 0.

    @staticmethod
    def _phase(s):
        brake, throttle, speed = pedal_ratio(s.get('brake')), pedal_ratio(s.get('throttle')), finite(s.get('speed_mps'))
        if None in (brake, throttle, speed):
            return None
        if brake > .2 and speed > 22:
            return 'brake'
        if throttle > .5 and brake < .05 and speed > 15:
            return 'power'
        return 'idle'

    @staticmethod
    def _pass_known(s, game=None):
        if game == 'lmu':
            # LMU does not supply iRacing's incident counter. Require the
            # live scoring verdict, current telemetry and explicit car health.
            at, telemetry, scoring = (finite(s.get(k)) for k in
                                     ('session_time','lmu_telemetry_sample_time','lmu_scoring_sample_time'))
            if (None in (at,telemetry,scoring) or abs(telemetry-at) > .001 or not 0 <= at-scoring <= .3
                    or s.get('lmu_scoring_held') is not False or s.get('input_fresh') is not True
                    or s.get('lmu_count_lap_flag') != 2 or s.get('lmu_lap_invalidated') is not False
                    or s.get('lmu_parts_detached') is not False or s.get('lmu_overheating') is not False):
                return False
        elif finite(s.get('incidents')) is None or s['incidents'] < 0:
            return False
        return (bool(s.get('run_id')) and finite(s.get('tire_set_id')) is not None and s['tire_set_id']>=0
                and fresh(s)
                and s.get('traffic_context') == 'SOLO' and s.get('car_left_right') == 1
                and s.get('track_surface') == 3 and s.get('session_state') == 4
                and finite(s.get('session_flags')) is not None and not int(s['session_flags']) & 0xC119
                and finite(s.get('tire_compound')) is not None and s['tire_compound'] >= 0
                and finite(s.get('track_wetness')) is not None and s['track_wetness'] > 0
                and s.get('on_track') is True and s.get('on_pit_road') is False
                and s.get('is_replay') is False and s.get('lmu_lap_invalidated') is not True
                and s.get('lmu_count_lap_flag') not in (0, 1))

    @staticmethod
    def _interval(p, old, s, phase, dt, game):
        """Integrate the preceding measured state, including its last interval."""
        p['observed_s'] += dt
        for kind in ('brake','power'):
            if phase == kind:
                p[kind+'_s'] += dt
                p[kind+'_known'] &= p['_counter'] is not None
            p['held'][kind] = p['held'][kind]+dt if phase == kind and p['_counter'] is True else 0.
            if p['held'][kind] >= MIN_RUN_S:
                p[kind+'_events'] = 1
        if phase == 'brake' and type(old.get('abs_active')) is bool:
            p['abs_observed_s'] += dt
            if old['abs_active']:
                p['abs_s'] += dt
        if game != 'lmu':
            return
        if phase != 'power' or type(old.get('tc_active')) is not bool:
            p['_tc_start'] = p['_tc_recovery'] = None
            return
        p['tc_observed_s'] += dt
        recovery = p['_tc_recovery']
        if (recovery and s['session_time'] - recovery[0] <= .45 and recovery[1] == s.get('gear')
                and s['brake'] < .05 and recovery[2]-s['throttle'] > .15):
            p['tc_lift'] = True
        if not old['tc_active']:
            p['_tc_start'] = None
            return
        p['tc_s'] += dt
        start = p['_tc_start']
        if not start or start[2] != old.get('gear'):
            start = p['_tc_start'] = (old['session_time'],old['speed_mps'],old.get('gear'),old['throttle'])
        age = s['session_time']-start[0]
        p['tc_longest_s'] = max(p['tc_longest_s'],age)
        # These are concurrent observations only. They cannot tell us the
        # cause of a pedal correction or authorize a change in intervention.
        if start[2] and start[2] > 0 and s.get('gear') == start[2] and age >= .25:
            p['_tc_recovery'] = s['session_time'],start[2],start[3]
            p['tc_lift'] |= s['brake'] < .05 and start[3]-s['throttle'] > .15
            p['tc_slow'] |= (age >= .45 and min(start[3],s['throttle']) >= .65
                             and 0 <= (s['speed_mps']-start[1])/age < 1.5)

    @staticmethod
    def _report(diagnostics,key,phase,stage,s):
        if diagnostics is None:
            return
        for control in (('tc',) if phase == 'power' else ('abs','brake_bias') if phase == 'brake' else ()):
            diagnostics.trace(control,key,stage,s)

    def revoke_scoring(self, s):
        """A delayed verdict can remove evidence even at unchanged telemetry time."""
        lap = finite(s.get('lap_number'))
        invalid = s.get('lmu_lap_invalidated') is True or s.get('lmu_count_lap_flag') in (0, 1)
        impact = finite(s.get('lmu_last_impact_et'))
        if not invalid and impact is None:
            return False
        def affected(p):
            return (invalid and p['lap']==lap
                    or impact is not None and p['start_at'] <= impact <= p['end_at'])
        if self.active_pass and affected(self.active_pass):
            self.active_pass['valid'] = False
        removed = [p for p in self.passes if affected(p)]
        for p in removed:
            self.passes.remove(p)
            self.abs_traces.pop(p['pass_id'],None)
            if self._abs_latest_id == p['pass_id']:
                self._abs_latest_id = None
            for kind in ('power','brake'):
                if p[kind+'_s'] >= MIN_RUN_S:
                    self._report(self.diagnostics,p['pass_id'],kind,'retracted',s)
        return bool(removed)

    def _ingest_pass(self, s, *, identity=None, track_length_m=None, diagnostics=None):
        """Count observed pedal episodes/corner passages, never arbitrary lap bins."""
        game = (identity or {}).get('game')
        previous, self.pass_previous = self.pass_previous, dict(s)
        signature = (game, s.get('run_id'), s.get('session_num'), s.get('control_geometry'), s.get('tire_set_id'),
                     tuple(s.get(k) for k in ('brake_bias','abs_setting','tc_setting','tc_setting_2','tire_compound',
                           'track_wetness','setup_fingerprint','front_arb_raw','rear_arb_raw',
                           'front_arb','rear_arb','rear_wing','pressure_lf','pressure_rf','pressure_lr','pressure_rr')))
        boundary = (previous is not None and (s.get('on_pit_road') != previous.get('on_pit_road')
                    or s.get('on_track') != previous.get('on_track')
                    or finite(s.get('session_time')) is not None and finite(previous.get('session_time')) is not None
                    and s['session_time']<previous['session_time']))
        if signature != self.pass_signature or boundary:
            self.pass_signature = signature
            self.pass_generation += 1
            self.passes.clear()
            self.pass_seen.clear()
            self.active_pass = None
            previous = None
            self.abs_traces.clear()
            self._abs_latest_id = None
        lap, at, pct = (finite(s.get(k)) for k in ('lap_number','session_time','distance_pct'))
        while self.passes and lap is not None and self.passes[0]['lap']<lap-5:
            self.passes.popleft()
        # An unlocated invalidation is a verdict on the lap, including earlier exits.
        if (s.get('lmu_lap_invalidated') is True or s.get('lmu_count_lap_flag') in (0, 1)
                or previous and previous.get('lmu_last_impact_et') != s.get('lmu_last_impact_et')):
            self.revoke_scoring(s)
        if previous is None or None in (lap, at, pct):
            self.active_pass = None
            return
        old_at, old_pct = finite(previous.get('session_time')), finite(previous.get('distance_pct'))
        if old_at is None or old_pct is None:
            self.active_pass = None
            return
        dt = at-old_at
        phase, old_phase = self._phase(s), self._phase(previous)
        segment = s.get('control_segment')
        old_segment = previous.get('control_segment')
        site = segment.get('id') if isinstance(segment, dict) else None
        old_site = old_segment.get('id') if isinstance(old_segment, dict) else None
        if site is not None and site != old_site:
            # Even an ineligible new attempt retires the previous single-pass
            # display. Never fall back through an invalid most recent corner.
            self._abs_latest_id = None
        old_lap = finite(previous.get('lap_number'))
        same_lap = lap == old_lap
        rollover = old_lap is not None and lap == old_lap+1 and old_pct>.9 and pct<.1
        contiguous = (0 < dt <= ABS_MAX_GAP_S+1e-9 and (same_lap or rollover)
                      and 0 <= pct-old_pct+int(rollover) < .05 and fresh(s) and fresh(previous))
        known = (contiguous and self._pass_known(s,game) and self._pass_known(previous,game)
                 and s.get('incidents') == previous.get('incidents') and phase is not None)
        if not known:
            self._abs_latest_id = None
        impact = finite(s.get('lmu_last_impact_et'))
        if impact is not None and (previous.get('lmu_last_impact_et') != impact):
            if old_at < impact <= at:
                known = False
        # A reported timestamp may precede the previous frame while still
        # belonging to this unfinished passage. Keep its verdict sticky.
        if impact is not None and self.active_pass and self.active_pass['start_at'] <= impact <= at:
            self.active_pass['valid'] = False
        p = self.active_pass
        if p and known and p['valid']:
            self._interval(p,previous,s,old_phase,dt,game)
            p['end_at'] = at
        if p and p['valid'] and not known:
            p['rejection'] = ('gap' if not contiguous else 'traffic' if s.get('traffic_context') != 'SOLO'
                              or s.get('car_left_right') != 1 else 'unknown_inputs')
        leaving = p and (not (same_lap or rollover) or (p['corner'] is not None and site != p['corner'])
                         or (p['corner'] is None and phase != p['phase']))
        if leaving:
            p['valid'] &= known
            if known:
                _abs_observe(p['_abs_trace'], s, previous, dt, phase, old_phase, identity, track_length_m)
            if p['valid'] and max(p['brake_s'], p['power_s']) >= MIN_RUN_S and p['pass_id'] not in self.pass_seen:
                self.passes.append({k:v for k,v in p.items() if k not in ('held','valid') and not k.startswith('_')})
                for kind in ('power','brake'):
                    if p[kind+'_s'] >= MIN_RUN_S:
                        self._report(diagnostics,p['pass_id'],kind,'general_pass',s)
                self.abs_traces[p['pass_id']] = _abs_finished(p['_abs_trace'])
                if p['pass_id'] == self._abs_latest_id and p['_abs_trace']['points']:
                    self._abs_latest_end_at = p['_abs_trace']['points'][-1][0]
                retained = {row['pass_id'] for row in self.passes}
                self.abs_traces = {key: value for key, value in self.abs_traces.items() if key in retained}
            elif diagnostics is not None:
                self._report(diagnostics,p['pass_id'],p['phase'],p.get('rejection','rejected'),s)
            self.pass_seen.append(p['pass_id'])
            self.active_pass = p = None
        entering = ((site is not None and site != old_site) or
                    (site is None and old_site is None and phase in ('brake','power') and phase != old_phase))
        if p is None and not known and diagnostics is not None and (entering or phase != old_phase):
            reason = ('gap' if not contiguous else 'traffic' if s.get('traffic_context') != 'SOLO'
                      or s.get('car_left_right') != 1 else 'unknown_inputs')
            self._report(diagnostics,('phase',lap,site or at),phase,reason,s)
        if p is None and entering and known:
            pass_id = (s['run_id'], self.pass_generation, int(lap), site or (phase, at))
            p = self.active_pass = dict(pass_id=pass_id, lap=int(lap), corner=site, phase=phase,
                start_at=at, end_at=at, start_pct=pct, observed_s=0., brake_s=0., power_s=0.,
                abs_observed_s=0., abs_s=0., brake_events=0, power_events=0,
                tc_observed_s=0.,tc_s=0.,tc_longest_s=0.,tc_lift=False,tc_slow=False,_tc_start=None,_tc_recovery=None,
                brake_known=True, power_known=True, held={'brake':0.,'power':0.}, valid=True)
            p['_abs_trace'] = _abs_new_trace(identity, s, track_length_m, site)
            if site is not None:
                self._abs_latest_id = pass_id
                self._abs_latest_end_at = None
        if p is None:
            return
        p['valid'] &= known
        if not known:
            return
        _abs_observe(p['_abs_trace'], s, previous, dt, phase, old_phase, identity, track_length_m)
        p['_counter'] = self.countersteer
        p['end_at'] = at

    def brake_profile(self, lap, corner):
        """Keep speed crossings, not a second copy of every sample, across map changes."""
        if not self.passes:
            return
        row = self.passes[-1]
        if (row['lap'], row['corner']) != (lap, corner):
            return
        trace = self.abs_traces.get(row['pass_id'])
        if not trace or trace['reasons']:
            return
        points = trace['points']
        high = math.floor(points[0][2])
        low = math.ceil(next(p[2] for p in reversed(points)
                             if p[0] <= points[-1][0] - ABS_TARGET_HOLD_S))
        if high-low < ABS_MIN_SPEED_DROP_MPS:
            return
        # At most 98 triples for 22–120 m/s. Interpolate time, observed
        # distance and cumulative ABS time at identical speeds on both laps.
        values = array('d')
        i = 1
        for speed in range(high, low-1, -1):
            while i < len(points) and points[i][2] > speed:
                i += 1
            crossing = _abs_crossing(points[i-1:i+1], speed)
            if crossing is None:
                return
            values.extend(crossing)
        return high, low, values

    def view(self, sample=None):
        # A passage can be appended, evicted, invalidated or cleared. The
        # remaining rows are immutable. Avoid aggregating up to 96 rows at
        # every tick while the evidence, displayed settings and scope agree.
        key = (self.pass_generation, len(self.passes), self.passes[-1]['pass_id'] if self.passes else None,
               self.settings, self._abs_latest_id, self._abs_current_lap, self._abs_current_scope)
        if key != self._view_key:
            self._cached_view = self._build_view()
            self._view_key = key
        view = self._cached_view
        return dict(view, advice=[dict(a) for a in view['advice']], passes=list(view['passes']),
                    settings=dict(view['settings']), laps=list(view['laps']))

    def _build_view(self):
        rows = list(self.passes)
        key = (tuple(row['pass_id'] for row in rows), self._abs_latest_id, self._abs_current_lap)
        if key != self._abs_comparison_key:
            self._abs_comparison_key = key
            self._abs_comparison_cache = _abs_comparison(rows, self.abs_traces, self._abs_latest_id, self._abs_current_lap)
        efficiency = self._abs_comparison_cache
        settings = dict(zip(('brake_bias','abs_setting','tc_setting'), self.settings or (None,None,None)))
        braking = sum(p['brake_s'] for p in rows)
        observed = sum(p['abs_observed_s'] for p in rows)
        active = sum(p['abs_s'] for p in rows)
        duty = active/braking if braking and abs(observed-braking) < 1e-6 else None
        power = sum(p['power_s'] for p in rows)
        tc_observed = sum(p['tc_observed_s'] for p in rows)
        tc_active = sum(p['tc_s'] for p in rows)
        tc_duty = tc_active/power if power and abs(tc_observed-power) < 1e-6 else None
        result = dict(ready=len(rows)>=PASSES_NEEDED, evidence_unit='eligible_pass', passes=rows,
                      laps=sorted({p['lap'] for p in rows}), settings=settings, advice=[],
                      brake_s=braking, abs_observed_s=observed, abs_s=active,
                      power_s=power, tc_observed_s=tc_observed, tc_s=tc_active,
                      tc_duty_pct=round(tc_duty*100) if tc_duty is not None else None,
                      abs_duty_pct=round(duty*100) if duty is not None else None,
                      generation=self.pass_generation, abs_efficiency=efficiency)
        if not result['ready']:
            return result
        for control, phase, field in (('brake_bias','brake','brake_bias'),('tc','power','tc_setting'),('abs','brake','abs_setting')):
            eligible = [p for p in rows if p[phase+'_s'] >= MIN_RUN_S]
            unknown=0
            tc_observation = (control == 'tc' and tc_duty is not None
                              and sum(p['tc_longest_s'] >= MIN_RUN_S for p in eligible) >= 2)
            if control!='abs' and not tc_observation:
                unknown=sum(not p[phase+'_known'] for p in eligible)
                eligible=[p for p in eligible if p[phase+'_known']]
            if len(eligible)<PASSES_NEEDED or finite(settings[field]) is None:
                continue
            corrections = [p for p in eligible if p[phase+'_events'] and p[phase+'_known']]
            if control == 'abs':
                denominator=sum(p['brake_s'] for p in eligible)
                observed_abs=sum(p['abs_observed_s'] for p in eligible)
                numerator=sum(p['abs_s'] for p in eligible)
                if abs(denominator-observed_abs)>1e-6:
                    continue
                observation = f'제동 시간의 {numerator/denominator:.0%} 개입'
                text = f'적격 제동 통과 {len(eligible)}회의 제동 관측 {denominator:.1f}초 중 ABS 개입은 {numerator:.1f}초입니다.'
            elif tc_observation:
                duration = sum(p['power_s'] for p in eligible)
                intervention = sum(p['tc_s'] for p in eligible)
                observation = f'가속 시간의 {intervention/duration:.0%} 작동'
                text = (f'적격 가속 통과 {len(eligible)}회의 가속 {duration:.1f}초 중 '
                        f'TC 작동 신호는 {intervention:.1f}초입니다.')
                lift = sum(p['tc_lift'] for p in eligible)
                slow = sum(p['tc_slow'] for p in eligible)
                if lift or slow:
                    text += f' 페달을 다시 놓은 통과는 {lift}회, 가속이 더뎠던 통과는 {slow}회입니다.'
            elif corrections:
                label = '제동' if phase == 'brake' else '가속'
                observation = f'{label} 중 반대 조향 {len(corrections)}/{len(eligible)}회'
                text = f'적격 {label} 통과 {len(eligible)}회 중 {len(corrections)}회에서 반대 조향 신호가 관측됐습니다.'
            else:
                continue
            if unknown:
                text+=f' 조향 관측 미확인 {unknown}회는 제외했습니다.'
            answer_text = text+' 설정 변경 효과는 확인하지 않았습니다.'
            if control == 'abs' and efficiency['available']:
                for comparison in efficiency['corners']:
                    text += (f" 같은 코너 {comparison['corner_id']}의 연속 4회 통과에서 "
                             f"{comparison['start_speed_mps']*3.6:.0f}→{comparison['target_speed_mps']*3.6:.0f}km/h "
                             f"공통 제동 구간의 이동거리는 이전 2회 중앙값 {comparison['baseline_distance_m']:.1f}m, "
                             f"최근 2회 중앙값 {comparison['recent_distance_m']:.1f}m입니다. "
                             f"같은 구간의 ABS 개입률은 각각 {comparison['baseline_abs_duty_pct']:.0f}%, "
                             f"{comparison['recent_abs_duty_pct']:.0f}%입니다.")
                    if any(p['initial_overlap_excluded_s'] > 0 for p in comparison['passes']):
                        text += ' 초기 가속 겹침을 제외한 제동 구간만 비교했습니다.'
            elif control == 'abs' and efficiency['latest_pass']:
                latest = efficiency['latest_pass']
                text += (f" 코너 {latest['corner_id']}의 최근 적격 제동 통과({latest['lap']}랩)에서 "
                         f"{latest['start_speed_mps']*3.6:.0f}→{latest['target_speed_mps']*3.6:.0f}km/h "
                         f"감속 중 관측 이동거리는 {latest['braking_distance_m']:.1f}m, "
                         f"ABS 개입률은 {latest['abs_duty_pct']:.0f}%입니다. 같은 조건의 거리 비교는 보류합니다.")
                if latest['initial_overlap_excluded_s'] > 0:
                    text += f" 초기 가속 겹침 {latest['initial_overlap_excluded_s']:.2f}초는 제동 관측 구간에서 제외했습니다."
            # No existing clip honestly expresses the pass count and its uncertainty.
            result['advice'].append(dict(control=control, action='observe', call=None, screen_only=True,
                observation=observation,
                text=text+' 설정 변경 효과는 확인하지 않았습니다.', evidence_generation=self.pass_generation,
                evidence_ids=[p['pass_id'] for p in eligible],
                **(dict(answer_text=answer_text, abs_efficiency=efficiency) if control == 'abs'
                   and (efficiency['available'] or efficiency['latest_pass']) else {})))
        return result


def control_answer(view, text):
    """Spoken answer for 'what should I do with ABS / TC / brake bias'."""
    if not view or not view.get('ready'):
        return '아직 비교할 적격 제동·가속 통과가 부족합니다. 같은 설정과 확인된 조건에서 구간 근거를 더 모으겠습니다.'
    upper = text.upper()
    wanted = [control for control, words in (('abs', ('ABS', '에이비에스')), ('tc', ('TC', '티씨', '트랙션')),
                                              ('brake_bias', ('바이어스', 'BB', '비비', '밸런스'))) if any(word in upper for word in words)]
    chosen = [item for item in view['advice'] if not wanted or item['control'] in wanted]
    if not chosen:
        fields={'tc':'tc_setting','abs':'abs_setting','brake_bias':'brake_bias'}
        if any(finite(view.get('settings',{}).get(fields[control])) is not None for control in (wanted or fields)):
            return '현재 조건에서 해당 항목의 관측 근거가 부족합니다. 설정 변경 효과는 확인하지 않았습니다.'
        return '이 차량에서는 해당 설정 값을 읽지 못해 추천할 수 없습니다.'
    from radio_phrases import build
    short=[]
    for item in chosen:
        if item.get('screen_only'):short.append(item.get('answer_text', item['text']))
        elif item.get('call'):short.append(build(item['call'])['text'])
        elif item['action']=='driver':short.append('에이비에스 개입이 잦습니다. 최대 제동 압력을 조금 낮춰보세요.')
        else:short.append({'tc':'티씨','abs':'에이비에스','brake_bias':'브레이크 바이어스'}[item['control']]+'는 현재 설정을 유지하세요.')
    return ' '.join(short)
