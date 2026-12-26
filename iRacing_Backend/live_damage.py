"""After a contact: did the car change? Measured from the laps before and after, nothing else.

The sim only says that a repair is available, and how long it takes once the car
stands in its pit stall. What can be measured while driving is whether the laps
after the contact differ from the laps before it: lap time, top speed, and where
the steering wheel sits on a straight (a bent car needs the wheel held off-centre).
Nothing here names a damaged part or a cause.
"""
import math
import statistics
from collections import deque

from live_pit import clear_entry_flags

DAMAGE_AUDIO_FALLBACKS = {
    'damage_slower': '충돌 뒤 랩타임이 느려졌습니다.',
    'damage_vmax': '직선 최고속이 떨어졌습니다.',
    'damage_steer': '직선에서 핸들이 틀어졌습니다.',
}


def finite(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


class DamageWatch:
    """Compares the first clean lap after a contact with the clean laps of the same stint before it."""
    # Unverified first values, from one endurance race: a repaired 4x contact moved the wheel by 0.6 degrees
    # on the straight while lap time and top speed stayed inside their normal lap-to-lap spread.
    BASELINE_LAPS, STRAIGHT_SAMPLES = 2, 90
    SLOWER_S, SLOWER_BEYOND_S = .7, .2        # against the median, and beyond the slowest lap before
    VMAX_KPH, VMAX_BEYOND_KPH = 2., 1.
    STEER_DEG, STEER_BEYOND_DEG = .4, .2
    # What lost top speed costs a lap when the lap time itself does not show it (a tow, a better lap):
    # the flat-out time of the lap times the share of speed lost, halved because the deficit only
    # builds up along a straight. A rough estimate, not checked against repaired cars yet.
    VMAX_TIME_SHARE = .5

    def __init__(self):
        self.reset()

    def reset(self):
        self.history = deque(maxlen=5)   # clean laps of this stint: {'lap', 'time', 'vmax', 'steer'}
        self.current = None              # what the lap in progress has shown so far
        self.finished = None             # the lap that last ended: its number, top speed and straight-line steering
        self.contact_lap = None
        self.previous = None
        self.result = None
        self.observed = None  # HUD-only raw changes; audio thresholds and estimates stay separate.
        self._observed_last = None
        self._observed_after_lap = None

    def ingest(self, sample):
        self._observe_continuity(sample)
        lap, speed = sample.get('lap_number'), finite(sample.get('speed_mps'))
        if sample.get('on_track') is not True or sample.get('is_replay') is not False or type(lap) not in (int, float) or speed is None:
            self.previous = None
            self.observed = None
            return
        if sample.get('on_pit_road') is True:
            # A stop changes tyres, fuel and possibly the car: the stint before it is no reference any more.
            self.history.clear()
            self.observed = None
            self.current, self.contact_lap, self.previous = None, None, None
            return
        if self.current is None or self.current['lap'] != lap:
            if self.current is not None:
                steer = self.current['steer']
                self.finished = {'lap': self.current['lap'], 'vmax': self.current['vmax'] * 3.6, 'flat_s': self.current['flat_s'],
                                 'steer': math.degrees(statistics.median(steer)) if len(steer) >= self.STRAIGHT_SAMPLES else None}
            self.current = {'lap': lap, 'vmax': 0., 'steer': [], 'flat_s': 0., 'at': None}
        self.current['vmax'] = max(self.current['vmax'], speed)
        throttle, yaw, steering = finite(sample.get('throttle')), finite(sample.get('yaw_rate')), finite(sample.get('steering_rad'))
        at, before_at = finite(sample.get('session_time')), self.current['at']
        if throttle is not None and throttle >= .98 and at is not None and before_at is not None and 0 < at - before_at < .5:
            self.current['flat_s'] += at - before_at
        self.current['at'] = at
        # Flat out and going straight: this is where an off-centre wheel shows.
        if throttle is not None and throttle >= .98 and yaw is not None and abs(yaw) < .02 and steering is not None and speed > 40:
            self.current['steer'].append(steering)
        old = self.previous or {}
        incidents, before = finite(sample.get('incidents')), finite(old.get('incidents'))
        warnings, old_warnings = finite(sample.get('engine_warnings')), finite(old.get('engine_warnings'))
        hit = incidents is not None and before is not None and incidents - before >= 2
        signal = warnings is not None and old_warnings is not None and int(warnings) & 0x180 and not int(old_warnings) & 0x180
        detached = sample.get('lmu_parts_detached') is True and old.get('lmu_parts_detached') is False
        impact, old_at = finite(sample.get('lmu_last_impact_et')), finite(old.get('session_time'))
        native_hit = (impact is not None and old_at is not None and at is not None
                      and 0 < at - old_at <= .5
                      and old_at < impact <= at and impact != old.get('lmu_last_impact_et'))
        if hit or signal or detached or native_hit:
            self.contact_lap, self.result = lap, None
            self.observed = None
        self.previous = {'incidents': incidents, 'engine_warnings': warnings, 'session_time': at,
                         'lmu_last_impact_et': impact,
                         'lmu_parts_detached': sample.get('lmu_parts_detached')}

    def lap_done(self, seconds):
        """The lap that just ended was clean and took `seconds`. Returns the comparison once,
        for the first clean lap after a contact."""
        measured, self.finished = self.finished, None
        if not measured or not seconds:
            return None
        entry = {**measured, 'time': seconds}
        lap = entry['lap']
        if self.contact_lap is None or lap <= self.contact_lap:
            if self.contact_lap is None:
                self.history.append(entry)
            return None
        before = [item for item in self.history if item['lap'] < self.contact_lap]
        self.contact_lap = None
        self.history.clear()
        self.history.append(entry)       # the car as it is now is the reference from here on
        if len(before) < self.BASELINE_LAPS:
            return None
        times, speeds = [item['time'] for item in before], [item['vmax'] for item in before]
        steers = [item['steer'] for item in before if item['steer'] is not None]
        slower = seconds - statistics.median(times)
        vmax_loss = statistics.median(speeds) - entry['vmax']
        steer = abs(entry['steer'] - statistics.median(steers)) if steers and entry['steer'] is not None else None
        eligible = [item for item in before if self._observed_after_lap is None or item['lap'] > self._observed_after_lap]
        self.observed = None
        if len(eligible) >= self.BASELINE_LAPS and (self._observed_after_lap is None or lap > self._observed_after_lap):
            known_steers = [item['steer'] for item in eligible if item['steer'] is not None]
            self.observed = {'lap': lap, 'baseline_laps': len(eligible),
                             'time_delta_s': round(seconds-statistics.median(item['time'] for item in eligible), 3),
                             'speed_delta_kph': round(entry['vmax']-statistics.median(item['vmax'] for item in eligible), 3),
                             'steer_delta_deg': (round(entry['steer']-statistics.median(known_steers), 3)
                                                 if len(known_steers) >= self.BASELINE_LAPS and entry['steer'] is not None else None)}
        slower = slower if slower >= self.SLOWER_S and seconds > max(times) + self.SLOWER_BEYOND_S else 0.
        vmax_loss = vmax_loss if vmax_loss >= self.VMAX_KPH and entry['vmax'] < min(speeds) - self.VMAX_BEYOND_KPH else 0.
        # Seconds a lap the damage costs: what the lap time shows, or what the lost top speed must cost.
        flat = statistics.median(item.get('flat_s') or 0. for item in before)
        from_speed = flat * vmax_loss / statistics.median(speeds) * self.VMAX_TIME_SHARE if vmax_loss else 0.
        self.result = {
            'lap': lap, 'baseline_laps': len(before),
            'slower_s': slower, 'vmax_loss_kph': vmax_loss, 'loss_per_lap_s': max(slower, from_speed),
            'loss_estimated_from_speed': from_speed > slower,
            'steer_deg': None if steer is None else steer if steer >= self.STEER_DEG and (
                entry['steer'] > max(steers) + self.STEER_BEYOND_DEG or entry['steer'] < min(steers) - self.STEER_BEYOND_DEG) else 0.,
        }
        return self.result

    def _observe_continuity(self, sample):
        """Stricter HUD support, independent of the existing audio calculation."""
        at, lap, pct = (finite(sample.get(key)) for key in ('session_time', 'lap_number', 'distance_pct'))
        previous = self._observed_last
        self._observed_last = (at, lap, pct)
        supported = (at is not None and lap is not None and pct is not None and 0 <= pct < 1
                     and sample.get('on_track') is True and sample.get('is_replay') is False
                     and sample.get('on_pit_road') is False and finite(sample.get('speed_mps')) is not None
                     and not int(sample.get('session_flags') or 0) & 0xC108
                     and sample.get('car_left_right') not in (2, 3, 4, 5, 6))
        if supported and previous and all(value is not None for value in previous):
            old_at, old_lap, old_pct = previous
            rollover = lap == old_lap+1 and old_pct > .9 and pct < .1
            supported = 0 < at-old_at <= .5 and 0 <= pct-old_pct+(1 if rollover else 0) < .05 and (lap == old_lap or rollover)
        else:
            supported = False
        if not supported:
            # Exclude the partial/dirty lap and everything earlier from future HUD baselines.
            if lap is not None:
                self._observed_after_lap = lap
            elif previous and previous[1] is not None:
                self._observed_after_lap = previous[1]
            self.observed = None

    def overlay_view(self, sample):
        """Read-only view. A signal is not proof of contact or a damaged part."""
        if sample.get('on_track') is not True or sample.get('is_replay') is not False or sample.get('on_pit_road') is not False:
            return {'measured': None, 'reason': '주행 중 깨끗한 랩에서 비교합니다.'}
        known = (finite(sample.get('incidents')) is not None or finite(sample.get('engine_warnings')) is not None
                 or type(sample.get('lmu_parts_detached')) is bool)
        return {'measured': dict(self.observed) if self.observed else None,
                'reason': ('이 게임의 접촉·손상 신호를 확인할 수 없습니다.' if not known else
                           '접촉·손상 신호 이후 깨끗한 완료 랩을 기다립니다.' if self.contact_lap is not None else
                           '접촉·손상 신호 전 2랩과 이후 깨끗한 1랩이 필요합니다.')}


def damage_parts(result):
    """The comparison as (sentence key, values) pairs, in the order they are said."""
    parts = []
    if result['slower_s']:
        parts.append(('damage_slower', {'loss': result['slower_s']}))
    if result['vmax_loss_kph']:
        parts.append(('damage_vmax', {'kph': result['vmax_loss_kph']}))
    changed = bool(parts)
    if not parts:
        parts.append(('damage_same', {}))
    if result['steer_deg']:
        parts.append(('damage_steer', {'steer': result['steer_deg']}))
    elif result['steer_deg'] is not None and not changed:
        # "The wheel is straight too" only follows "nothing changed"; after a loss it sounds like good news.
        parts.append(('damage_steer_same', {}))
    return parts


class PitStopWatch:
    """What a repair costs, the moment the sim says it: the car is stopped in its stall.

    Fuel time needs a measured flow rate and a known reservation. Tyre/fuel
    concurrency does not prove repair/fuel concurrency; unknowns stay unknown.
    """
    def __init__(self):
        self.reset()

    def reset(self):
        self.rates = deque(maxlen=5)   # litres per second, one per measured stop
        self.fill = None               # the fuelling in progress: (time, litres) when it began and now
        self.called = False
        self.new_rate = self._pending_rate = self.last_fill = self._visit = None
        self.new_timing = self._pending_timing = None
        self._road_at = self._previous_at = self._stop = self._fill_owner = None
        self._approach = None
        self._lmu_flow = self._expected_lmu_lane = None

    def fuel_rate(self):
        # Price a fixed volume in seconds, just as the stored course history
        # does. For an even sample count median(1/r) differs from 1/median(r).
        return 1. / statistics.median(1. / rate for rate in self.rates) if self.rates else None

    def revoke_visit(self):
        """A conflicting same-clock observation cannot start, complete or teach a stop."""
        self._road_at = self._visit = self._fill_owner = None
        self._approach = None
        self._lmu_flow = self._expected_lmu_lane = None
        self.new_rate = self._pending_rate = self.last_fill = None
        self.new_timing = self._pending_timing = None

    def expect_lmu_lane(self, pit):
        self._expected_lmu_lane = pit

    def conflicts_with_lmu_lane(self, pit):
        return self._expected_lmu_lane is not None and self._expected_lmu_lane is not pit

    def ingest(self, sample, capacity_l=None, wall=None):
        """Returns {'kind', 'repair_s', 'fuel_s'} once per stop, when the repair time first appears."""
        at, fuel = finite(sample.get('session_time')), finite(sample.get('fuel_l'))
        self.new_rate = self.new_timing = None
        if wall is not None and wall.race.get('game') == 'lmu':
            # LMU has no iRacing service status, order or repair timer.
            # A continuous increase of the stationary player's tank can
            # still measure delivery speed, independently of those signals.
            self._observe_lmu_flow(sample, at, fuel, finite(capacity_l), wall)
            return None
        self._lmu_flow = self._expected_lmu_lane = None
        if wall is not None:
            self._observe_visit(sample, at, fuel, finite(capacity_l), wall)
        if self._pending_rate is not None:
            # A conflicting duplicate of the exit frame can still revoke
            # the visit. Never submit a rate to storage until time advances.
            if wall is not None and self.last_fill and sample.get('on_pit_road') is False:
                self.new_rate = self._pending_rate
                self.new_timing = self._pending_timing
                self.rates.append(self.new_rate)
                timing = self.new_timing
                if timing:
                    self.last_fill.update(flow_s=timing['flow_s'], seconds_per_litre=round(1. / self.new_rate, 6))
                    if 'before_s' in timing:
                        self.last_fill['wait_s'] = round(timing['before_s'] + timing['after_s'], 3)
            self._pending_rate = self._pending_timing = None
        if sample.get('on_pit_road') is not True or at is None:
            self._close(wall)
            self.called = False
            return None
        if fuel is not None:
            if self.fill is None:
                self.fill = {'at': at, 'fuel': fuel, 'last_at': at, 'last': fuel}
            elif fuel > self.fill['last'] + 1e-4:
                self.fill.update(last_at=at, last=fuel)
            elif fuel <= self.fill['fuel'] + 1e-4:
                self.fill.update(at=at, fuel=fuel, last_at=at, last=fuel)   # not fuelling yet: the start moves along
        mandatory, optional = finite(sample.get('pit_repair_left_s')), finite(sample.get('pit_optional_repair_left_s'))
        kind = 'mandatory' if mandatory and mandatory > 0 else 'optional' if optional and optional > 0 else None
        if kind is None or self.called:
            return None
        self.called = True
        planned, flags = finite(sample.get('pit_sv_fuel')), finite(sample.get('pit_sv_flags'))
        add = (max(0., planned) if planned is not None and planned >= 0 else None) if flags is not None and int(flags) & 0x10 else 0. if flags is not None else None
        # The reservation is the total addition, not fuel still to flow. Never
        # count fuel already added during this visit a second time.
        if add is not None and self.fill:
            add = max(0., add - max(0., self.fill['last'] - self.fill['fuel']))
        capacity_l = finite(capacity_l)
        if add is not None and capacity_l and fuel is not None:
            add = min(add, max(0., capacity_l - fuel))
        rate = self.fuel_rate()
        return {'kind': kind, 'repair_s': mandatory if kind == 'mandatory' else optional,
                'fuel_s': 0. if add == 0 else add / rate if add is not None and rate and rate > 0 else None,
                # Tyre/fuel pit rules do not establish repair/fuel concurrency.
                'repair_rule': 'UNKNOWN', 'fuel_remaining_l': add}

    def _observe_lmu_flow(self, s, at, fuel, capacity, wall):
        pit, speed = s.get('on_pit_road'), finite(s.get('speed_mps'))
        score = finite(s.get('lmu_scoring_sample_time'))
        flow, self._lmu_flow = self._lmu_flow, None
        expected, self._expected_lmu_lane = self._expected_lmu_lane, None
        previous, self._previous_at = self._previous_at, at
        road, self._road_at = self._road_at, None
        if (at is None or s.get('on_track') is not True or s.get('is_replay') is not False
                or s.get('game', 'lmu') != 'lmu' or s.get('run_id', wall.run_id) != wall.run_id
                or s.get('session_state') != 4 or type(pit) is not bool
                or s.get('track_surface') not in (2, 3) or speed is None or (finite(s.get('tow_time_s')) or 0) > 0
                or s.get('lmu_telemetry_updated') is not True or s.get('lmu_telemetry_sample_time') != at
                or s.get('lmu_scoring_held') is not False or score is None or not 0 <= at-score <= .5
                or fuel is None or fuel < 0 or capacity is not None and fuel > capacity + .05
                or not wall.fuel_owner or wall.race_at is None or not 0 <= at-wall.race_at < 2):
            return
        if not pit:
            self._road_at = at
        if expected is not None and pit is not expected:
            return
        if previous is None or not 0 < at-previous <= .5:
            return
        if not pit and flow is None:
            return
        # fuel_owner deliberately survives missing scoring rows. Require
        # the player to be present throughout a measured stop and exit.
        if wall.tank_owner(wall.race) != wall.fuel_owner:
            return
        owner = wall.run_id, wall.fuel_owner
        if flow is None:
            if pit and road is not None:
                self._lmu_flow = dict(owner=owner, at=at, fuel=fuel, last_at=at, last=fuel, rate=None)
            return
        if flow['owner'] != owner:
            return
        if flow['rate'] is not None:
            if not pit and -.1 <= fuel-flow['exit_l'] <= .02:
                self.new_rate = flow['rate']
                self.rates.append(self.new_rate)
            return
        gain = fuel - flow['last']
        if gain > .0001:
            if (not pit or s.get('track_surface') != 2 or abs(speed) >= .5
                    or gain > 6.*(at-previous)+.15 or at-flow['last_at'] > .5):
                return
            flow.update(last=fuel, last_at=at)
        elif flow['last'] == flow['fuel']:
            flow.update(at=at, fuel=fuel, last=fuel, last_at=at)
        elif fuel < flow['last'] - .1 - .25 * (at-flow['last_at']):
            return
        if not pit:
            amount, seconds = flow['last']-flow['fuel'], flow['last_at']-flow['at']
            if amount < 5 or seconds < 5 or not .2 <= amount/seconds <= 6.:
                return
            flow.update(rate=amount/seconds, exit_l=fuel)
        self._lmu_flow = flow

    @staticmethod
    def _ordinary_service(s, gap):
        flags = finite(s.get('pit_sv_flags'))
        return (gap <= .25 and flags is not None and flags >= 0 and int(flags) == flags
                and not int(flags) & 0xF and finite(s.get('pit_repair_left_s')) == 0
                and finite(s.get('pit_optional_repair_left_s')) == 0)

    @staticmethod
    def _entry_to_line(visit, race, s, at, gap, fuel, approach=None):
        """Measure only a continuous moving entry, before the stall or any fuel gain."""
        part = visit.pop('entry', None)
        speed, pct, lap = (finite(s.get(k)) for k in ('speed_mps', 'distance_pct', 'lap_completed'))
        incidents = finite(s.get('incidents'))
        if (not visit['normal_wait'] or not 0 < gap <= .15 or s.get('on_pit_road') is not True
                or s.get('track_surface') != 2 or s.get('pit_service_status') != 0
                or s.get('declared_wet') is not False or s.get('track_wetness') != 1
                or not clear_entry_flags(s, race) or incidents is None
                or speed is None or not 8 <= speed <= 21 or pct is None or not -.0001 <= pct <= 1.0002
                or lap is None or lap < 1 or int(lap) != lap or fuel <= 0):
            return
        if part is None:
            box, length = finite(race.get('pit_box_pct')), finite(race.get('track_length_m'))
            if (approach and str(race.get('session_type')).lower() == 'race' and length and 13000 <= length <= 14000
                    and race.get('pit_speed_limit_kph') == 60 and box and .002 <= box <= .03
                    and approach[:3] == (lap, incidents, visit['owner'])
                    and 0 < (pct-approach[3])*length <= 30*gap+.5 and 0 <= approach[4]-fuel <= .1*gap+.002
                    and .98 <= pct < .999 and visit['entry_l']):
                visit['entry'] = dict(entry_pct=pct, start=at, start_l=fuel, lap=lap, incidents=incidents,
                                      length=length, pct=pct, fuel=fuel)
            return
        distance = (lap-part['lap']+pct-part['pct'])*part['length']
        if (incidents != part['incidents'] or at-part['start'] > 20 or not 0 <= distance <= 25*gap+.5
                or not 0 <= part['fuel']-fuel <= .1*gap+.002):
            return
        if lap == part['lap']:
            part.update(fuel=fuel, pct=pct)
            visit['entry'] = part
        elif lap == part['lap']+1 and pct < .001 and 4 <= at-part['start'] <= 20:
            used = part['start_l']-fuel
            if .005 <= used <= .25:
                visit['entry_segment'] = dict(entry_pct=part['entry_pct'], litres=used)

    def _observe_visit(self, s, at, fuel, capacity, wall):
        """Use the player's actual tank, independent of the time the crew clears the fuel checkbox."""
        pit = s.get('on_pit_road')
        previous, self._previous_at = self._previous_at, at
        road, self._road_at = self._road_at, None
        approach, self._approach = self._approach, None
        live = (at is not None and s.get('on_track') is True and s.get('is_replay') is False
                and s.get('session_state') == 4 and finite(s.get('tow_time_s')) == 0)
        if pit is False and not self.fill:
            if self.last_fill:
                run, idx, identity = self._fill_owner
                if (not live or previous is None or not 0 < at - previous <= 2
                        or s.get('run_id', wall.run_id) != run or s.get('game', 'iracing') != 'iracing'
                        or wall.run_id != run or wall.race.get('player_idx') != idx
                        or wall.car_identities.get(idx) != identity):
                    self.last_fill = None
            if live:
                self._road_at, self._stop = at, wall.fuel_plan_stop
                # The pit surface can begin before OnPitRoad turns on at Le Mans.
                if (s.get('track_surface') in (2, 3) and fuel is not None
                        and (finite(s.get('distance_pct')) or 0) > .97):
                    idx = wall.race.get('player_idx')
                    owner = (s.get('run_id', wall.run_id), idx, wall.car_identities.get(idx))
                    self._approach = (s.get('lap_completed'), s.get('incidents'), owner, s['distance_pct'], fuel)
            return
        self.last_fill = None
        race = wall.race
        idx = race.get('player_idx')
        if (not live or type(pit) is not bool or previous is None or not 0 < at - previous <= .5
                or fuel is None or fuel < 0 or (capacity and fuel > capacity + .05)
                or race.get('game') != 'iracing' or wall.race_at is None or not 0 <= at - wall.race_at <= 2
                or type(idx) is not int or idx not in wall.car_identities
                or wall.previous.get(idx, {}).get('_observed_at') != wall.race_at
                or s.get('run_id', wall.run_id) != wall.run_id or s.get('game', 'iracing') != 'iracing'):
            self._visit = None
            return
        owner = (wall.run_id, idx, wall.car_identities[idx])
        setting = wall._fuel_setting(s)
        status = finite(s.get('pit_service_status'))
        if self.fill is None:
            if road is None or status != 0 or setting is None or s.get('track_surface') != 2:
                return
            self._visit = dict(owner=owner, entry_l=setting, start_l=None, service=0, heard_l=None,
                               stopped=None, moving=None, normal_wait=self._ordinary_service(s, at - previous))
            self._entry_to_line(self._visit, race, s, at, at-previous, fuel, approach)
            report = wall.reported.get('pit_fuel_plan') or {}
            stop = report.get('fuel_plan_stop')
            token = report.get('token')
            if (report.get('heard') and report.get('fuel_plan_full') is False
                    and isinstance(stop, (tuple, list)) and len(stop) == 2 and stop[1] == self._stop
                    and finite(report.get('at')) is not None and 0 <= at - report['at'] <= 600
                    and isinstance(token, str) and token.isascii() and token.isdigit() and 0 < len(token) <= 3):
                self._visit['heard_l'] = int(token)
            return
        visit = self._visit
        if not visit:
            return
        surface = finite(s.get('track_surface'))
        # Position and angle warnings can be corrected before servicing.
        # Once the fuel rises, require uninterrupted service as usual.
        if (status in (100, 101, 102, 103, 104) and pit and surface in (1, 2)
                and visit['start_l'] is None and visit['service'] != 2 and fuel <= self.fill['last'] + .0001):
            status = 0
        if (owner != visit['owner'] or status not in (0, 1, 2) or surface not in (1, 2, 3)
                or status in (1, 2) and visit['service'] < 2 and (not pit or surface != 1)
                or status == 2 and not visit['service'] or status == 1 and visit['service'] == 2
                or status == 0 and visit['service'] == 1 and visit['start_l'] is not None):
            self._visit = None
            return
        # Status 1 can start several ticks after fuel begins to flow. It
        # can also last long after fuel stops flowing (e.g. other work).
        # A single 1 -> 0 pulse before the first drop is common when
        # positioning in the stall. Still require a new 1 followed by 2.
        if status == 1:
            visit['working'] = visit.get('working', 0) + 1
        elif visit.pop('working', 0) > 1 and status == 0:
            # No fuel was delivered yet. The subsequent uninterrupted
            # flow can teach a rate, but this is not a normal start delay.
            visit['normal_wait'] = False
        if visit['service'] != 2:
            visit['service'] = status
        # Time the actual stop independently of the service status. The
        # checkbox and crew signals can change while the car is still stopped.
        speed = finite(s.get('speed_mps'))
        if visit['normal_wait'] and pit:
            if speed is None or not self._ordinary_service(s, at - previous):
                visit['normal_wait'] = False
            elif abs(speed) < .5:
                if surface != 1 or visit['moving'] is not None:
                    visit['normal_wait'] = False
                elif visit['stopped'] is None:
                    visit['stopped'] = at
            elif visit['stopped'] is not None and visit['moving'] is None:
                if visit['start_l'] is None and at - visit['stopped'] <= .25 and abs(speed) < 1.:
                    # A momentary crossing of the stationary threshold while
                    # settling in the box is not a departure after service.
                    visit['stopped'] = None
                else:
                    visit['moving'] = at
        if 'entry' in visit:
            self._entry_to_line(visit, race, s, at, at-previous, fuel)
        if 'entry_segment' in visit and not clear_entry_flags(s, race):
            visit.pop('entry_segment')
        gain = fuel - self.fill['last']
        if gain > .0001:
            if (not pit or s.get('track_surface') != 1 or speed is None or abs(speed) >= .5
                    or not setting or visit['start_l'] not in (None, setting) or visit['service'] == 2
                    or gain > 6. * (at - previous) + .15 or at - self.fill['last_at'] > .5):
                self._visit = None
                return
            visit['start_l'] = setting
        elif visit['start_l'] is not None and fuel <= self.fill['fuel']:
            self._visit = None

    def _close(self, wall):
        fill, self.fill = self.fill, None
        visit, self._visit = self._visit, None
        if not fill:
            return
        gain, elapsed = fill['last'] - fill['fuel'], fill['last_at'] - fill['at']
        if elapsed <= 0 or not .2 <= gain / elapsed <= 6.:
            return
        if wall is not None:
            if (not visit or visit['service'] != 2 or not visit['start_l']
                    or not .5 <= gain <= visit['start_l'] + .1):
                return
            self._fill_owner = visit['owner']
            self.last_fill = dict(entry_l=visit['entry_l'], start_l=visit['start_l'], gain_l=round(gain, 3),
                                  heard_l=visit['heard_l'] if wall.fuel_plan_stop == self._stop + 1 else None)
        if gain >= 5 and elapsed >= 5:
            if wall is None:
                self.new_rate = gain / elapsed
                self.rates.append(self.new_rate)
            else:
                self._pending_rate = gain / elapsed
                timing = dict(gain_l=round(gain, 4), flow_s=round(elapsed, 4))
                if visit['normal_wait'] and visit['stopped'] is not None and visit['moving'] is not None:
                    before, after = fill['at'] - visit['stopped'], visit['moving'] - fill['last_at']
                    if 0 <= before <= 2 and 0 <= after <= 2.5 and before + after <= 3.5:
                        timing.update(before_s=round(before, 3), after_s=round(after, 3))
                        if 'entry_segment' in visit:
                            timing['entry_segment'] = visit['entry_segment']
                self._pending_timing = timing


REPAIR_EVEN_S = 5.     # closer than this either way is not a difference worth calling


def repair_verdict(stop, damage, laps_to_go):
    """Seconds an optional repair gains (positive) or costs (negative) by the finish; None when it cannot be weighed.

    The repair costs the time it keeps the car in the stall beyond the fuelling. Leaving it costs the measured
    loss on every lap still to drive. Being passed on the straights, or holding cars up, is not in this number.
    """
    loss = finite((damage or {}).get('loss_per_lap_s'))
    laps = finite(laps_to_go)
    repair, fuel = finite(stop.get('repair_s')), finite(stop.get('fuel_s'))
    if (stop['kind'] != 'optional' or loss is None or loss < 0 or laps is None or laps <= 0
            or repair is None or repair < 0 or fuel is None or fuel < 0):
        return None
    rule = stop.get('repair_rule', 'UNKNOWN')
    if damage.get('loss_estimated_from_speed'):
        return None  # A top-speed heuristic cannot support exact seconds saved.
    if fuel > 0 and rule not in ('CONCURRENT', 'SEQUENTIAL'):
        return None
    extra = max(0., repair-fuel) if rule == 'CONCURRENT' else repair
    return loss * laps - extra


def repair_uncertainty(stop, damage=None):
    if stop.get('kind') != 'optional':
        return None
    if finite(stop.get('fuel_s')) is None:
        return '급유 시간이 확인되지 않아 수리 이득을 계산하지 않습니다.'
    if stop['fuel_s'] > 0 and stop.get('repair_rule') not in ('CONCURRENT','SEQUENTIAL'):
        return '수리와 급유의 작업 순서가 확인되지 않아 수리 이득을 계산하지 않습니다.'
    if (damage or {}).get('loss_estimated_from_speed'):
        return '최고속 변화만으로 수리 후 시간 이득을 확정하지 않습니다.'
    return None


def repair_parts(stop, damage=None, laps_to_go=None):
    """The repair time and which way is faster to the finish; without that, the fuel time and what the contact changed."""
    parts = [('repair_mandatory' if stop['kind'] == 'mandatory' else 'repair_optional', {'sec': stop['repair_s']})]
    verdict = repair_verdict(stop, damage, laps_to_go)
    if verdict is not None:
        # One sentence to decide on (what the contact changed was said on track after the first clean lap).
        if abs(verdict) < REPAIR_EVEN_S:
            return parts + [('repair_even', {})]
        return parts + [('repair_gain' if verdict > 0 else 'repair_cost', {'sec': min(180., max(5., abs(verdict)))})]
    if finite(stop.get('fuel_s')) is not None and stop['fuel_s'] > 0:
        parts.append(('repair_fuel_time', {'sec': stop['fuel_s']}))
    if damage:
        # Everything the contact changed. A car that laps as fast but lost top speed is passed on every
        # straight, so "no lap time lost" alone reads as "do not repair" (2026-10-12 race).
        found = []
        if damage['slower_s']:
            found.append(('repair_pace_loss', {'loss': damage['slower_s']}))
        if damage['vmax_loss_kph']:
            found.append(('damage_vmax', {'kph': damage['vmax_loss_kph']}))
        if damage['steer_deg']:
            found.append(('damage_steer', {'steer': damage['steer_deg']}))
        parts += found or [('damage_same', {})]
    return parts
