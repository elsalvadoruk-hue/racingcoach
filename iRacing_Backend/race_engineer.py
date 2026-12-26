"""Read-only pit wall. Calculations and report decisions do not call an LLM."""
from collections import deque
from typing import NamedTuple
import math
import os
import statistics
import re
import time
import uuid
from radio_policy import LAP_CALL_START_S, information_fits, report_speech_budget, report_window
from radio_audio import CALLS, speech_fields
from spotter_context import estimated_gap_s, TrafficApproach, position_observation
import radio_phrases
from setup_capabilities import GT3
from temerario_controls import CAR as TEMERARIO
from voice_alerts import category
from fuel_projection import FuelProfile, no_stop_laps, pending_refill, whole_litres
from field_timing import FieldTiming, car_identity, phase_at_zero
from live_pit import SPRINT_S

# LMU virtual energy calls. The unit (0-1 fraction, lmu_irsdk.virtual_energy_pct) was checked
# against TinyPedal and LMU's own recordings; the user turned the calls on (2026-10-21).
ENERGY_CALLS_ENABLED = True


class _FuelCall(NamedTuple):
    reason: str | None
    past_line: float | None = None
    save_pct: int | None = None


def target_position(text):
    match = re.search(r'(?:클래스\s*)?(\d+)\s*(?:위|등)', text)
    return int(match[1]) if match else 1 if any(w in text for w in ('선두', '리더')) else None

ROLES = {
    'coach': {'label': '주행 코치', 'voice': 'ko-KR-Chirp3-HD-Algenib'},
    'race': {'label': '레이스 엔지니어', 'voice': 'ko-KR-Chirp3-HD-Charon'},
    'strategy': {'label': '전략 엔지니어', 'voice': 'ko-KR-Chirp3-HD-Orus'},
}


def role_voice(role):
    default = 'ko-KR-Chirp3-HD-Fenrir' if role == 'spotter' else ROLES.get(role, ROLES['coach'])['voice']
    key = 'IRACING_TTS_VOICE' if role == 'coach' else f'IRACING_TTS_{role.upper()}_VOICE'
    return os.getenv(key, '').strip() or default


def numeric(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _scored_lap(value):
    """An absent SDK slot or a negative grid placeholder is not a lap reversal."""
    lap = numeric(value)
    return lap if lap is not None and lap >= 0 and lap.is_integer() else None


def positive(value):
    value = numeric(value)
    return value if value is not None and value > 0 else None


def wheel_order(snapshot):
    """The four tyre service bits, preserving an unobserved setting."""
    flags = numeric(snapshot.get('pit_sv_flags'))
    if flags is not None and flags >= 0 and flags.is_integer():
        return int(flags) & 0xF


def _finish_clock(left, stop, pace, phase, own_pace, own_pct, leading):
    at_zero = phase_at_zero(phase, left, stop, pace)
    line = math.floor(at_zero) + 1
    end = (line - phase) * pace + stop
    # Re-dividing the leader's own crossing can add a lap by rounding.
    return at_zero, end, line if leading else end / own_pace + own_pct


def faster_class(own, other):
    # Same class-pace threshold as TrafficApproach. Never classify a whole
    # class by a single driver's last lap (which can include a pit stop).
    a, b = numeric(own.get('class_est_lap_s')), numeric(other.get('class_est_lap_s'))
    return (a is not None and b is not None and 20 < a < 1800 and 20 < b < 1800
            and a - b >= max(2., .02 * a))


def rival_closing(car):
    """Informational closing claims require current, continuous same-rival evidence."""
    if not car:
        return False
    gap, change, line = (numeric(car.get(k)) for k in ('gap_estimate_s', 'gap_change_s_per_lap', 'gap_at_line_s'))
    observations = numeric(car.get('gap_observations'))
    return (rival_gap_current(car) and car.get('gap_evidence_valid') is True and car.get('gap_trend') == 'closing'
            and car.get('gap_reportable') is True
            and car.get('on_pit_road') is False and car.get('track_surface') in (1, 2, 3)
            and gap is not None and gap >= 1. and change is not None and -2. <= change < -.15
            and line is not None and line > 0 and observations is not None and observations >= 3)


def rival_gap_current(car):
    """Measured distance claims need explicit current and reportable support."""
    return bool(car and car.get('rival_position_fresh') is True and car.get('gap_reportable') is True
                and numeric(car.get('gap_estimate_s')) is not None and car['gap_estimate_s'] >= 1.)


def confirmed_position(race, snapshot, race_at):
    return position_status(race, snapshot, race_at)['class_position']


def position_status(race, snapshot, race_at):
    """Corroborate iRacing scoring with current progress; never invent a rank.

    Scoring can lag for most of a long lap. Unseen active cars contribute an
    interval. Disconnected cars reset their progress to -1; for those cars only
    the retained scoring order is available. LMU keeps native scoring semantics.
    """
    own = next((c for c in race.get('cars', []) if c.get('idx') == race.get('player_idx')), {})
    rank = positive(own.get('class_position'))
    result = dict(class_position=None, observed_class_position=rank, reason_code=None,
                  progress_rank_min=None, progress_rank_max=None, unknown_cars=None, age_s=None)
    def withheld(reason):
        return dict(result, reason_code=reason)
    if race.get('game') != 'iracing':
        return dict(result, class_position=rank, reason_code='NATIVE_SCORING' if rank else 'SCORING_POSITION_MISSING')
    if not own:
        return withheld('PLAYER_SCORING_MISSING')
    if rank is None:
        return withheld('SCORING_POSITION_MISSING')
    at, source_at = numeric(snapshot.get('session_time')), numeric(race_at)
    if at is None or source_at is None:
        return withheld('SCORING_TIME_MISSING')
    result['age_s'] = at-source_at
    if at < source_at:
        return withheld('SCORING_CLOCK_ORDER')
    if at-source_at > 2:
        return withheld('SCORING_STALE')
    if own.get('class_id') is None:
        return withheld('CLASS_UNKNOWN')
    if rank != positive(snapshot.get('class_position')):
        return withheld('SCALAR_DISAGREEMENT')
    lap, pct = numeric(own.get('lap_completed')), numeric(own.get('distance_pct'))
    if lap is None or lap < 0 or pct is None or not 0 <= pct <= 1 or own.get('track_surface') == -1:
        return withheld('PLAYER_PROGRESS_MISSING')
    progress, ahead, unknown = lap+pct, 0, 0
    for car in race.get('cars', []):
        if (car.get('idx') == own.get('idx') or car.get('is_pace_car')
                or car.get('class_id') != own['class_id']):
            continue
        other_lap, other_pct = numeric(car.get('lap_completed')), numeric(car.get('distance_pct'))
        if other_lap is not None and other_lap >= 0:
            if other_pct is not None and 0 <= other_pct <= 1 and car.get('track_surface') != -1:
                difference = other_lap+other_pct-progress
                if abs(difference) < .0001:
                    unknown += 1
                elif difference > 0:
                    ahead += 1
            elif other_lap > progress:
                ahead += 1
            elif other_lap+1 >= progress:
                unknown += 1
        elif other_lap == -1 and car.get('track_surface') == -1:
            retained = positive(car.get('class_position'))
            if retained is None or retained == rank:
                unknown += 1
            elif retained < rank:
                ahead += 1
        else:
            unknown += 1
    result.update(progress_rank_min=ahead+1, progress_rank_max=ahead+unknown+1, unknown_cars=unknown)
    if unknown:
        return withheld('PROGRESS_UNCERTAIN')
    if rank != ahead+1:
        return withheld('SCORING_PROGRESS_DISAGREEMENT')
    return dict(result, class_position=rank, reason_code='SCORING_PROGRESS_CHECKED')


def limit_value(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and 0 < result < 32767 else None
    except (TypeError, ValueError):
        return None


SCALARS = {'state': 'SessionState', 'flags': 'SessionFlags', 'time_remaining_s': 'SessionTimeRemain',
           'laps_remaining': 'SessionLapsRemainEx', 'lap_last_s': 'LapLastLapTime',
           'lap_completed': 'LapCompleted', 'position': 'PlayerCarPosition', 'class_position': 'PlayerCarClassPosition'}
ARRAYS = {'lap_completed': 'CarIdxLapCompleted', 'distance_pct': 'CarIdxLapDistPct',
          'position': 'CarIdxPosition', 'class_position': 'CarIdxClassPosition',
          'last_lap_s': 'CarIdxLastLapTime', 'on_pit_road': 'CarIdxOnPitRoad', 'track_surface': 'CarIdxTrackSurface',
          'est_time_s': 'CarIdxEstTime', 'best_lap_s': 'CarIdxBestLapTime', 'f2_time_s': 'CarIdxF2Time'}


def read_race(sdk, names, session_num):
    """Called once per second from the frozen SDK buffer, absent channels stay absent."""
    def metadata(key):
        try:
            return sdk[key] or {}
        except (KeyError, TypeError):
            return {}
    info = metadata('DriverInfo')
    sessions = metadata('SessionInfo').get('Sessions') or []
    session = next((s for s in sessions if s.get('SessionNum') == session_num), {})
    data = {key: numeric(sdk[name]) if name in names else None for key, name in SCALARS.items()}
    data.update(game=getattr(sdk, 'game', 'iracing'), session_type=session.get('SessionType'), total_laps=limit_value(session.get('SessionLaps')),
                player_idx=info.get('DriverCarIdx'), tank_capacity_l=tank_capacity(info))
    weekend = metadata('WeekendInfo')
    data['car_rule_set'] = ''
    data['car_rule_set_known'] = False
    options = weekend.get('WeekendOptions') or metadata('WeekendOptions')
    data['incident_limit'] = limit_value(options.get('IncidentLimit')) if isinstance(options, dict) else None
    data['incident_penalty'] = limit_value(options.get('IncidentWarningInitialLimit')) if isinstance(options, dict) else None
    tires = [t for t in (info.get('DriverTires') or []) if isinstance(t, dict)]
    data['tire_compounds'] = [{'index':t.get('TireIndex'), 'type':t.get('TireCompoundType')} for t in tires]
    data['tire_types_known'] = bool(tires)
    data['wet_compounds'] = [t.get('TireIndex') for t in tires
                             if any(word in str(t.get('TireCompoundType') or '').lower() for word in ('wet', 'rain'))]
    data['track_name'] = weekend.get('TrackDisplayName') or weekend.get('TrackName') or ''
    data['track_config'] = weekend.get('TrackConfigName') or ''
    data['session_duration_s'] = parse_measure(session.get('SessionTime'), 'seconds')
    data['pit_speed_limit_kph'] = parse_measure(weekend.get('TrackPitSpeedLimit'), 'speed')
    data['track_length_m'] = parse_measure(weekend.get('TrackLength'), 'distance')
    # SDK DriverInfo describes the player; this field is not in Drivers[].
    pit_pct = numeric(info.get('DriverPitTrkPct'))
    data['pit_box_pct'] = pit_pct if pit_pct is not None and 0 <= pit_pct < 1 else None
    arrays = {key: sdk[name] if name in names else [] for key, name in ARRAYS.items()}
    cars = []
    for driver in (info.get('Drivers') or [])[:128]:
        idx = driver.get('CarIdx')
        if not isinstance(idx, int) or idx < 0 or driver.get('IsSpectator'):
            continue
        if (idx == data['player_idx'] and data['game'] == 'iracing'
                and (driver.get('CarPath') in GT3 or driver.get('CarPath') == TEMERARIO)):
            rule = weekend.get('AltAssetTag')
            if rule is None and 'AltAssetTag' in weekend:
                verify_blank = getattr(sdk, 'explicit_blank_asset_tag', None)
                if callable(verify_blank) and verify_blank(weekend) is True:
                    rule = ''
            data['car_rule_set_known'] = isinstance(rule, str)
            data['car_rule_set'] = rule.strip().upper() if isinstance(rule, str) else ''
        car = {'idx': idx, 'name': driver.get('UserName') or f'차량 {idx}', 'number': driver.get('CarNumber'), 'class_id': driver.get('CarClassID'),
               'is_pace_car': bool(driver.get('CarIsPaceCar')),
               'is_ai': bool(driver.get('CarIsAI')),
               'car_name': driver.get('CarScreenName') or driver.get('CarPath'),
               'class_name': driver.get('CarClassShortName') or driver.get('CarClassName'),
               'class_est_lap_s': positive(driver.get('CarClassEstLapTime')),
               # The pace car is listed among the drivers with no rating of its own.
               'irating': None if driver.get('CarIsPaceCar') else positive(driver.get('IRating'))}
        for key, values in arrays.items():
            value = values[idx] if values is not None and idx < len(values) else None
            car[key] = bool(value) if key == 'on_pit_road' and value is not None else numeric(value)
        cars.append(car)
    data['cars'] = cars
    from race_result import official_classification
    data['result_classification'] = official_classification(session, data['game'], data['player_idx'], cars)
    from formation_text import official_context
    data.update(official_context(sdk, names, session, data['game'], cars, data['player_idx'], data['state']))
    repairs = numeric(options.get('FastRepairsLimit')) if isinstance(options, dict) else None
    data['fast_repairs_limit'] = repairs if repairs is not None and 0 <= repairs < 32767 else None
    data['sample_time'] = numeric(sdk['SessionTime']) if 'SessionTime' in names else None
    if data['game'] == 'lmu':
        scoring = numeric(sdk['LmuScoringSampleTime']) if 'LmuScoringSampleTime' in names else None
        age = data['sample_time'] - scoring if scoring is not None and data['sample_time'] is not None else None
        data.update(scoring_sample_time=scoring, position_age_s=age,
                    position_source=('HELD' if sdk['LmuScoringHeld'] else 'EXTRAPOLATED' if age else 'OBSERVED'))
        data['direct_gaps'] = {key: numeric(sdk[name]) if name in names else None for key, name in
                               (('ahead', 'LmuTimeGapAhead'), ('behind', 'LmuTimeGapBehind'),
                                ('place_ahead', 'LmuPlaceGapAhead'), ('place_behind', 'LmuPlaceGapBehind'))}
        data['direct_gap_comparison'] = {'available': False, 'reason': '직접 간격에 대상 차량 ID가 없습니다.'}
        own = next((c for c in cars if c['idx'] == data['player_idx']), {})
        comparisons = []
        for delta, name in ((-1, 'place_ahead'), (1, 'place_behind')):
            targets = [c for c in cars if own.get('position') and c.get('position') == own['position'] + delta]
            value = data['direct_gaps'][name]
            if (len(targets) == 1 and value is not None and age is not None and 0 <= age <= .5
                    and own.get('lap_completed') is not None and own['lap_completed'] == targets[0].get('lap_completed')
                    and own.get('on_pit_road') is False and targets[0].get('on_pit_road') is False):
                comparisons.append({'idx': targets[0]['idx'], 'seconds': value, 'source': 'LMU_PLACE_GAP',
                                    'target_basis': 'UNIQUE_OVERALL_POSITION', 'sample_time': data['sample_time']})
        if comparisons:
            data['direct_gap_comparison'] = {'available': True, 'comparisons': comparisons}
    else:
        data.update(position_source='OBSERVED', position_age_s=0.)
    return data


def parse_measure(value, kind):
    # YAML unit strings only. Unitless / unlimited values remain unknown.
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(km/h|kph|mph|m/s|sec|s|min|minutes|km|m)\s*', value, re.I)
    if not match:
        return None
    n, unit = float(match[1]), match[2].lower()
    units = {'speed': {'km/h': 1, 'kph': 1, 'mph': 1.609344, 'm/s': 3.6},
             'seconds': {'sec': 1, 's': 1, 'min': 60, 'minutes': 60}, 'distance': {'km': 1000, 'm': 1}}
    factor = units.get(kind, {}).get(unit)
    return n * factor if factor is not None and n > 0 else None


def choose_role(text, history=()):
    from voice_intent_guards import handling_statement, finish_fuel_question
    compact = ''.join(text.split())
    if handling_statement(text):
        return 'coach'
    if any(w in compact for w in ('수리', '데미지', '대미지', '손상', '패널티', '경고등', '오일압력', '수온', '유온', '고장', '검은깃발')):
        return 'race'
    if target_position(text) is not None or any(w in compact for w in ('거리차', '따라와', '따라오', '쫓아', '앞차', '뒤차', '뒤에서', '앞에서', '뒤에있는차', '앞에있는차')):
        return 'strategy' if any(w in compact for w in ('피트', '급유')) else 'race'
    if any(w in compact for w in ('랩타임', '랩기록', '브리핑', '경기전설명', '피트제한속도', '피트속도제한', '옆에차', '왼쪽차', '오른쪽차')):
        return 'race' if any(w in compact for w in ('왜', '분석', '자세히', '느려', '빨라')) else 'spotter'
    if any(w in compact for w in ('순위', '몇등')) and not any(w in compact for w in ('피트', '전략', '앞차', '뒤차', '간격')):
        return 'spotter'
    if finish_fuel_question(text) or any(word in compact for word in ('연료', '연비', '절약', '급유', '피트', '전략', '완주가능', '언더컷', '오버컷', '몇리터', '타이어교체')):
        return 'strategy'
    if any(word in compact for word in ('앞차', '뒤차', '순위', '몇등', '간격', '페이스', '황기', '경기상황', '레이스상황', '남은경기', '레이스얼마', '경기얼마', '다른클래스', '멀티클래스', '트래픽')):
        return 'race'
    if any(word in compact for word in ('왜', '자세히', '상세히', '그건', '그럼', '얼마나', '몇리터', '몇바퀴')) and history:
        return history[-1].get('engineer', 'coach')
    return 'coach'


class RaceEngineer:
    def __init__(self):
        self.traffic = TrafficApproach()
        self.auto_pit_loss_s = None   # the measured pit loss (live_views), for the leader's pending stop
        self.reset()

    def reset(self):
        self.fuel_profile = FuelProfile()
        self.nurb_route = None
        self.field_timing = FieldTiming()
        self.auto_pit_loss_s = None
        self.decision_owner = uuid.uuid4().hex
        self.position_epoch = 0
        self.positions_current = False
        self.received_at = None
        self.position_source_at = None
        self.race = {}
        self.previous = {}
        self.paces = {}
        self.tainted_laps = {}
        self.pit_events = deque(maxlen=12)
        self.last_report = -math.inf
        self.reported = {}
        self.last_heard_fuel = None
        self.fuel_plan_stop = 0
        self.fuel_observation = None
        self.fuel_owner = None
        self.fuel_revision = 0
        self.fuel_approach_revision = 0
        self.fuel_recheck_at = None
        self.fuel_corrected_stop = None
        self.entry_order = None
        self.discounted_approach = None
        self.run_id = None
        self.pending_laps = {}
        self.final_progress = None
        self.final_white_crossing = None
        self.white_edge_lap = None
        self.leader_white_lap = None
        self.leader_crossed_at = None
        self.gap_history = {}
        self.gap_incidents = None
        self.spoken = {}
        self.finish_seen = None
        self.race_at = None
        self.lmu_countdown = None
        self.lmu_clock_expired = False
        # Every car's stint: the lap it last left the pit road on, and its stops. Known from the start
        # only for cars first seen before their first lap was done; otherwise from their first stop.
        self.stints = {}
        self.finish_said = {}
        self.car_identities = {}
        if not getattr(self, 'shared_traffic', False):
            self.traffic.reset()

    def ingest(self, race, run_id, session_time):
        if (self.run_id != run_id or self.race_at is not None and session_time < self.race_at
                or self.race.get('game') is not None and race and race.get('game') != self.race.get('game')):
            self.reset()
            self.run_id = run_id
        race = race or {}
        observation = position_observation(race, session_time, ingress_source_at=session_time)
        valid_positions = observation['status'] == 'CURRENT'
        stamp = observation['source_time']
        if (not valid_positions or self.position_source_at is not None and not 0 <= stamp-self.position_source_at <= 2
                or self.received_at is not None and not 0 <= time.monotonic()-self.received_at < 2):
            self.position_epoch += 1
            self.gap_history.clear()
            self.previous = {}
        self.positions_current = valid_positions
        if valid_positions and stamp != self.position_source_at:
            self.received_at = time.monotonic()
            self.position_source_at = stamp
        # LMU can stop publishing the countdown just after zero. Only bridge
        # that boundary when fresh same-run observations actually cross it.
        # An arbitrary missing value, a pause/gap or a new session is unknown.
        continuous = (self.race_at is not None and 0 <= session_time - self.race_at <= 3)
        if not continuous:
            self.gap_history.clear()
        eligible_clock = (race.get('game') == 'lmu' and str(race.get('session_type', '')).lower() == 'race'
                          and race.get('state') in (4, 5))
        left = numeric(race.get('time_remaining_s'))
        if not continuous or not eligible_clock:
            self.lmu_clock_expired = False
            self.lmu_countdown = None
        if eligible_clock:
            if left is not None:
                self.lmu_clock_expired = left == 0
                self.lmu_countdown = (session_time, left) if 0 <= left <= 3 else None
            elif self.lmu_countdown is not None:
                at, previous_left = self.lmu_countdown
                self.lmu_clock_expired = (continuous and previous_left <= session_time - at <= 3)
                self.lmu_countdown = None
        previous_race_at = self.race_at
        self.race = race
        self.race_at = session_time
        owner = self.tank_owner(race)
        if owner is not None:
            if self.fuel_owner is not None and self.fuel_owner != owner:
                self.change_tank()
            self.fuel_owner = owner
        # Standalone pit-wall users collect the same history. LiveTelemetry shares
        # the radio instance, whose wall-clock ingest happens once per metadata frame.
        if not getattr(self, 'shared_traffic', False):
            self.traffic.ingest(self.race, session_time)
        if race.get('game') == 'iracing':
            for car in race.get('cars', ()):
                idx = car['idx']
                if type(idx) is not int or not 0 <= idx < 128:
                    continue
                identity = car_identity(car)
                if self.car_identities.get(idx, identity) != identity:
                    # Neither the old pace nor a verified no-stop stint
                    # can be assigned to a new occupant of the same slot.
                    for table in (self.paces, self.previous, self.tainted_laps, self.stints, self.pending_laps):
                        table.pop(idx, None)
                    self.field_timing.forget(idx)
                    self.gap_history.clear()
                    self.position_epoch += 1
                self.car_identities[idx] = identity
        own = next((c for c in self.race.get('cars', []) if c['idx'] == self.race.get('player_idx')), None)
        old_own = self.previous.get(own['idx']) if own else None
        crossed = (own and old_own and numeric(own.get('lap_completed')) is not None
                   and own['lap_completed'] == (numeric(old_own.get('lap_completed')) or 0) + 1
                   # Race data arrives at 1Hz; short laps move several percent per sample.
                   and (numeric(old_own.get('distance_pct')) or 0) > .85
                   and numeric(own.get('distance_pct')) is not None and 0 <= own['distance_pct'] < .15
                   and 0 < session_time - old_own['_observed_at'] <= 3)
        own_paces = self.paces.get(own['idx'], []) if own else []
        eligible = set()
        for car in self.race.get('cars', []):
            if (not own or car['idx'] == own['idx'] or own.get('class_id') is None
                    or car.get('class_id') != own['class_id'] or car.get('on_pit_road') is not False
                    or own.get('on_pit_road') is not False or car.get('track_surface') not in (1, 2, 3)
                    or own.get('track_surface') not in (1, 2, 3)
                    or ('position_age_s' in race and (numeric(race['position_age_s']) is None or not 0 <= race['position_age_s'] <= 2))
                    or race.get('position_source') == 'HELD'
                    or int(race.get('flags') or 0) & 0xC119):
                continue
            values = [numeric(c.get(k)) for c in (own, car) for k in ('lap_completed', 'distance_pct', 'class_position')]
            if any(v is None for v in values):
                continue
            a_lap, a_pct, a_pos, b_lap, b_pct, b_pos = values
            difference = b_lap + b_pct - a_lap - a_pct
            side = 'ahead' if b_pos == a_pos - 1 and 0 < difference < .5 else 'behind' if b_pos == a_pos + 1 and -.5 < difference < 0 else None
            if side is None:
                continue
            key = (car['idx'], side, a_pos, b_pos, own['class_id'])
            eligible.add(key)
            if crossed and len(own_paces) >= 3:
                self.gap_history.setdefault(key, deque(maxlen=4)).append({
                    'lap': a_lap, 'at': session_time, 'gap_s': estimated_gap_s(own, car, difference, statistics.median(own_paces))})
        self.gap_history = {k: v for k, v in self.gap_history.items() if k in eligible}
        if self.race.get('state') == 5 and self.final_progress is None:
            own = next((c for c in self.race.get('cars', []) if c['idx'] == self.race.get('player_idx')), None)
            if (own and numeric(own.get('lap_completed')) is not None and own['lap_completed'] >= 0
                    and numeric(own.get('distance_pct')) is not None and 0 <= own['distance_pct'] < 1):
                self.final_progress = int(own['lap_completed']) + 1
        if (valid_positions and crossed and self.race.get('state') == 5 and old_own.get('on_pit_road') is False):
            self.confirm_white_crossing(own, self.race.get('flags'), old_own)
        for car in self.race.get('cars', []):
            idx = car['idx']
            prev = self.previous.get(idx)
            completed = numeric(car.get('lap_completed'))
            # Before green a -1 lap initializes the counter, but once we
            # have a timed lap it is a missing score, not a rewind.
            if (race.get('game') == 'iracing' and completed is not None
                    and (not completed.is_integer() or completed < 0 and idx in self.stints)):
                completed = None
            tainted = self.tainted_laps.get(idx, False)
            if prev:
                old_lap = numeric(prev.get('lap_completed'))
                # A missing score cannot establish a crossing. Compare
                # against the last real counter to detect a rewind or a
                # change of lap, keeping any pit flag on the same lap.
                prior_lap = prev.get('_scored_lap', old_lap)
                if completed is not None and old_lap is not None and completed == old_lap + 1:
                    self.pending_laps[idx] = {'lap': completed, 'last': prev.get('last_lap_s'),
                        'at': session_time, 'clean': not tainted and not prev.get('on_pit_road')
                        and not car.get('on_pit_road') and 0 < session_time - prev['_observed_at'] <= 3}
                    tainted = False
                elif completed != prior_lap and (completed is not None or race.get('game') != 'iracing'):
                    tainted = False
                if completed is not None and prior_lap is not None and completed < prior_lap:
                    self.paces.pop(idx, None)
                    self.pending_laps.pop(idx, None)
            pending = self.pending_laps.get(idx)
            if pending:
                last = positive(car.get('last_lap_s'))
                if pending['lap'] != completed or session_time - pending['at'] > 3:
                    self.pending_laps.pop(idx, None)
                elif last and last != pending['last']:
                    if pending['clean']:
                        self.paces.setdefault(idx, deque(maxlen=3)).append(last)
                    self.pending_laps.pop(idx, None)
            self.tainted_laps[idx] = tainted or car.get('on_pit_road') is True or car.get('track_surface') in (-1, 0)
            stint = self.stints.get(idx)
            if stint is None:
                fresh = completed is not None and completed <= 0
                self.stints[idx] = {'since': 0 if fresh else None, 'stops': 0 if fresh else None}
            stint = self.stints[idx]
            pct = numeric(car.get('distance_pct'))
            pit = car.get('on_pit_road')
            visible = (type(pit) is bool and pct is not None and 0 <= pct <= 1
                       and car.get('track_surface') != -1)
            # Grid placeholders (-1) are not evidence of a stint. Require
            # uninterrupted visible scoring from the first timed lap before
            # using stop history to shorten a fuel recommendation.
            if self.race.get('game') == 'iracing' and self.race.get('state') == 4:
                observed = (valid_positions and visible and car.get('track_surface') in (0, 1, 2, 3)
                            and completed is not None and completed >= 0)
                # iRacing sometimes reports a few cm *before* zero on the
                # first sample of the next lap. Do not use this sample, or
                # restore history until the following observation confirms it.
                pending_line = stint.pop('pending_line', None)
                continuous = prev and 0 < session_time - prev['_observed_at'] <= 2
                if pending_line is not None:
                    stint['observed_from_start'] = bool(
                        observed and continuous and completed == pending_line and pct < .06
                        and pit is False and car.get('track_surface') == 3)
                if 'observed_from_start' not in stint:
                    if observed:
                        stint['observed_from_start'] = completed == 0
                elif (stint['observed_from_start'] and valid_positions and continuous
                      and pct is not None and -.00005 <= pct < 0 and completed is not None
                      and numeric(prev.get('lap_completed')) == completed - 1
                      and .94 < (numeric(prev.get('distance_pct')) or 0.) <= 1
                      and pit is False and prev.get('on_pit_road') is False
                      and car.get('track_surface') == prev.get('track_surface') == 3):
                    stint['pending_line'] = completed
                    stint['observed_from_start'] = False
                elif not (observed and prev and 0 < session_time - prev['_observed_at'] <= 3):
                    stint['observed_from_start'] = False
            # Two wrong positions in a row can follow from each other. Where a car's
            # positions did not join up a moment ago, no visit is timed from them.
            at_lap = completed + pct if completed is not None and completed >= 0 and pct is not None else None
            if at_lap is not None and 0 <= pct <= 1:
                stint['placed'] = session_time
            trail = stint.setdefault('trail', deque())
            joined = bool(at_lap is not None and trail and trail[-1][0] == previous_race_at
                          and 0 < session_time - previous_race_at <= 3
                          and self._can_reach(trail[-1][1], at_lap, session_time - previous_race_at, self.paces.get(idx)))
            if trail and not joined:
                stint['broken'] = session_time
            if at_lap is not None:
                trail.append((session_time, at_lap))
                while session_time - trail[0][0] > self.TRAIL_S:
                    trail.popleft()
            if visible:
                was_pit = stint.get('in_pit')
                # A fresh, visible track sample must immediately precede the pit entry.
                continuous_pit = (prev and prev.get('_pit_visible') and prev['_observed_at'] == previous_race_at
                                  and 0 < session_time - previous_race_at <= 3)
                if pit and was_pit is False and race.get('state') in (4, 5) and continuous_pit:
                    self.pit_events.append({'idx': idx, 'at': session_time, 'name': car.get('name')})
                    if idx == race.get('player_idx'):
                        self.fuel_plan_stop += 1
                    if stint['stops'] is not None:
                        stint['stops'] += 1
                    if joined and not stint.get('uncounted') and session_time - stint.get('broken', -math.inf) > self.TRAIL_S:
                        # The loss of a stop starts with the braking for the lane (live_pit measures it so).
                        # Count it from where the car had lost the most by now. Parts of a lap are faster
                        # than its average, so the forecasts made on the way in differ by some seconds:
                        # keep that spread, for the entry must not settle on the shortest of them. The entry
                        # itself was no forecast yet: its braking alone would add a lap nobody had asked for.
                        mean = statistics.median(self.paces[idx])
                        ahead = [point[0] - point[1] * mean for point in trail]
                        start = trail[ahead.index(min(ahead))]
                        stint['visit'] = {'at': session_time, 'entry': start, 'last': trail[-1], 'spread': max(0., max(ahead[:-1]) - min(ahead)),
                                          'lost': session_time - start[0] - (at_lap - start[1]) * mean}
                elif pit and was_pit is False and race.get('state') in (4, 5):
                    stint['uncounted'] = True                     # it has been in, whatever 'stops' says
                elif not pit and was_pit is True and completed is not None and completed >= 0:
                    stint['since'] = completed if continuous_pit else None
                stint['in_pit'] = pit
                if not pit:
                    stint.pop('visit', None)
                elif stint.get('visit'):
                    self._track_visit(stint, at_lap, self.paces.get(idx), session_time)
            previous = {**car, '_observed_at': session_time, '_pit_visible': visible}
            if race.get('game') == 'iracing':
                if idx != race.get('player_idx') and stint.get('stops'):
                    self._track_rival_visit(stint, car, completed, pct, session_time, valid_positions and bool(prev))
                if completed is None and prev:
                    previous['_scored_lap'] = prior_lap
            self.previous[idx] = previous
        self.field_timing.ingest(race, session_time, valid_positions, self.paces)

    @staticmethod
    def _can_reach(last, at_lap, seconds, paces):
        """Whether a car can have driven there: no step back, and no more than twice its race pace."""
        return bool(paces) and -.002 <= at_lap - last <= 2 * seconds / statistics.median(paces) + .001

    def _track_visit(self, stint, at_lap, paces, at):
        """The time a car has lost since it slowed for the pits, from positions it can have driven to.

        A lap number a sample late, or one that jumps, is passed over. Positions that stay
        out of reach, or a gap, end the evidence: the visit then counts for nothing."""
        visit = stint['visit']
        (entered, start), (seen, last) = visit['entry'], visit['last']
        if at_lap is not None and 0 <= at - seen <= 3 and self._can_reach(last, at_lap, at - seen, paces):
            visit.update(last=(at, at_lap), lost=at - entered - (at_lap - start) * statistics.median(paces))
        elif not 0 <= at - seen < 3:
            del stint['visit']

    def _track_rival_visit(self, stint, car, lap, pct, at, continuous):
        """Recover an already witnessed visit for a challenger's arrival only.

        Never certify uninterrupted coverage for the leader's stop estimate.
        Missing rows cannot move the reference time or authorize a quantity.
        """
        last = stint.pop('rival_visit', None)
        length = numeric(self.race.get('track_length_m'))
        surface, pit = car.get('track_surface'), car.get('on_pit_road')
        if (not continuous or self.race.get('state') != 4 or car.get('is_pace_car')
                or pit is True or surface in (0, 1, 2) or stint.get('since') is None
                or length is None or not 500 < length < 60000):
            return
        visit = stint['stops'], stint['since'], length
        fresh = last and last[2] == visit and 0 < at-last[0] <= 3.
        if (lap is None or lap < 0 or pct is None or not 0 <= pct < 1
                or pit is not False or surface != 3):
            if fresh:
                stint['rival_visit'] = last
            return
        if not stint.get('observed_from_start'):
            if not fresh:
                return
            dt = at-last[0]
            if not 4*dt <= (lap+pct-last[1])*length <= 120*dt+3:
                return
        stint['rival_visit'] = at, lap+pct, visit

    def observe_leader_white(self, sample, prior):
        """Observe the actual flag edge at driving frequency, independently of fuel projections."""
        flags = numeric(sample.get('session_flags'))
        if flags is None:
            return
        if int(flags) & 3 != 2 or sample.get('session_state') not in (4, 5):
            self.white_edge_lap = self.leader_white_lap = self.leader_crossed_at = None
            return
        completed = _scored_lap(sample.get('lap_completed'))
        if completed is None:
            return
        now = sample['session_time']
        if self.leader_white_lap is not None:
            if completed == self.leader_white_lap + 1 and self.leader_crossed_at is None:
                self.leader_crossed_at = now
            return
        if (sample.get('session_state') != 4 or sample.get('on_pit_road') is not False
                or sample.get('on_track') is not True or sample.get('is_replay') is not False):
            return
        # A white already present on connection, a counted final lap or a flag at
        # the line must not turn into a wait for one more lap.
        total = positive(self.race.get('total_laps'))
        if total is not None and total <= completed + 1:
            return
        # Continuity is required to observe a new edge, not to keep one already seen.
        previous_flags = numeric(prior.get('session_flags')) if prior else None
        if (previous_flags is not None and not int(previous_flags) & 3
                and 0 < now - prior['session_time'] <= .5
                and prior.get('lap_completed') == completed
                and .90 <= (numeric(sample.get('distance_pct')) or 0.) <= 1):
            self.white_edge_lap = completed
        # The player can take the lead between the global flag and the line.
        if completed == self.white_edge_lap and numeric(sample.get('position')) == 1:
            self.leader_white_lap = completed

    def confirm_white_crossing(self, sample, flags, prior):
        """A real personal crossing under white can follow the overall checker."""
        if (self.race.get('game') != 'iracing' or self.final_progress is None
                or self.final_white_crossing is not None or sample.get('lap_completed') != self.final_progress
                or not prior or prior.get('lap_completed') != self.final_progress - 1
                or not .94 < (numeric(prior.get('distance_pct')) or 0) <= 1
                or numeric(sample.get('distance_pct')) is None or not 0 <= sample['distance_pct'] < .06
                or sample.get('on_pit_road') is not False or sample.get('track_surface') != 3
                or prior.get('on_pit_road') is not False or prior.get('track_surface') != 3
                or int(numeric(flags) or 0) & 3 != 2):
            return
        self.final_white_crossing = self.final_progress
        self.final_progress += 1

    @staticmethod
    def tank_owner(race):
        """Only compare the local player's current scoring slot, never export its identity."""
        if not race or race.get('game') not in ('iracing', 'lmu'):
            return None
        idx = race.get('player_idx')
        if type(idx) is int and 0 <= idx < 128:
            for car in race.get('cars', ()):
                if car.get('idx') == idx:
                    return idx, car_identity(car)

    def change_tank(self):
        self.fuel_profile.reset()
        self.nurb_route = None
        self.revoke_fuel()
        self.fuel_corrected_stop = self.last_heard_fuel = None
        for key in ('pit_fuel_plan', 'pit_fuel_check', 'fuel_critical', 'fuel_short', 'fuel_feedback',
                    'fuel_reserve', 'pit_window', 'pit_soon', ('fuel_short', 'fuel_short'),
                    ('fuel_short', 'fuel_borderline'), ('fuel_short', 'saving')):
            self.reported.pop(key, None)

    def revoke_fuel(self, at=None, *, setting_only=False):
        self.fuel_observation = None
        self.fuel_revision += 1
        # Once a stop has been called, turning a fuel dial can invalidate
        # the spoken quantity without invalidating a box-only instruction.
        if not setting_only:
            self.entry_order = None
            self.fuel_approach_revision += 1
        if at is not None:
            self.fuel_recheck_at = at

    @staticmethod
    def _fuel_setting(snapshot):
        flags, planned = numeric(snapshot.get('pit_sv_flags')), numeric(snapshot.get('pit_sv_fuel'))
        if flags is not None and flags >= 0 and flags.is_integer() and planned is not None and planned >= 0:
            return planned if int(flags) & 0x10 else 0.

    def _plan_key(self, view, snapshot):
        return (self.fuel_plan_stop, view.get('own_stops'), view.get('finish_crossing_lap'),
                view.get('fuel_recommended_l'), view.get('fuel_next_stop_full'), view.get('reserve_laps'),
                self._fuel_setting(snapshot), bool(view.get('finish_service_boundary')))

    def _pit_entry(self):
        entry = numeric(self.field_timing.entry)
        # An entry just after the timing line is not an end-of-lap cutoff.
        return entry if entry is not None and .5 < entry < 1 else None

    def _passed_entry(self, snapshot, issued=None):
        entry = self._pit_entry()
        if issued is not None:
            entry = min(issued, entry) if entry is not None else issued
        pct = numeric(snapshot.get('distance_pct'))
        return entry is not None and (pct is None or pct < 0 or pct >= entry - 1e-9)

    def observe_fuel_plan(self, view, snapshot):
        """One sample per strategy update. Polls, audio rendering and ACKs do not count."""
        at = numeric(snapshot.get('session_time'))
        if (at is None or view.get('fuel_quantity_status') != 'CURRENT' or view.get('finish_provisional')
                or not positive(view.get('fuel_recommended_l')) or not view.get('finish_crossing_lap')
                or snapshot.get('on_pit_road') is not False or view.get('pit_entry_passed')
                or snapshot.get('track_surface') != 3 or int(snapshot.get('session_flags') or 0) & 0xC119):
            self.fuel_observation = None
            return
        key, last = self._plan_key(view, snapshot), self.fuel_observation
        if last and last[0] == key and 0 <= at-last[2] <= 1.6:
            self.fuel_observation = key, last[1], at
        else:
            self.fuel_observation = key, at, at

    def _final_fuel_update(self, view, snapshot, litres, past_line):
        last, observed = self.reported.get('pit_fuel_plan'), self.fuel_observation
        at, eta = numeric(snapshot.get('session_time')), numeric(view.get('pit_entry_in_s'))
        if (not observed or not last or not last.get('heard') or not litres or not eta
                or not 10 <= eta <= 40 or at is None or not 0 <= at-observed[2] < 1.6
                or observed[2]-observed[1] < 3 or observed[0] != self._plan_key(view, snapshot)
                or self.fuel_corrected_stop == self.fuel_plan_stop
                or last.get('fuel_plan_stop') != (view.get('own_stops'), self.fuel_plan_stop)
                or view.get('fuel_next_stop_full') or last.get('fuel_plan_full')
                or past_line >= 1+self.BOX_MARGIN_LAPS or snapshot.get('track_surface') != 3
                or not (numeric(snapshot.get('speed_mps')) or 0) > 10 or int(snapshot.get('session_flags') or 0) & 0xC119):
            return False
        return (not view.get('finish_service_boundary') and abs(litres - int(last['token'])) >= 2
                and self._fuel_setting(snapshot) != litres
                and (numeric(snapshot.get('brake')) or 0) < .05)

    # A stint cannot be stretched by more than this through lifting; beyond it only a stop helps.
    SAVE_LIMIT_PCT = 10
    # Laps of fuel that must be left beyond one more lap, on top of the highest measured use.
    BOX_MARGIN_LAPS = .03
    # Standalone quantity updates wait three minutes; urgent box calls keep the live amount.
    FUEL_PLAN_CHANGE_S = 180
    # How far a pace-based finish time may drift, as a share of the time still to run (unverified first value).
    FINISH_DRIFT = .004
    # How far the lane at an unseen course may be from the middle of the measured ones (15 to 30 s over 14 courses).
    TYPICAL_LANE_S = 8.
    # Short end of that sample for a first-visit scenario, not a guaranteed minimum.
    SHORT_LANE_S = 15.
    # Leading overall, the flag falls at our own first crossing after zero. A crossing forecast this
    # little before zero is not worth a lap of fuel: 27 races came out about a second later than
    # forecast, and lifting for the rest of it is cheaper. Shrinks with the time left, so that a lap
    # more is still called while there is time to act on it.
    FLAG_HOLD_S, FLAG_HOLD_SHARE = 2., .0025
    # A rival this close to zero could still take the line first and add a lap.
    FLAG_RIVAL_S = 1.
    # With our own stop still to come the forecast runs early: of 36 front runners in 9 recorded races
    # three in four took the line more than 2 s after it, 58% more than 5 s and 47% more than 6 s
    # (2026-12-24, the driver's decision: right most of the time beats a lap too much every time).
    # When the lap comes after all, FLAG_SPARE_LAPS on board leave some 3% to save over ten laps.
    FLAG_LATE_S, FLAG_LATE_SHARE, FLAG_SPARE_LAPS = 5., .005, .6
    # The others run late as well (59% of 22 serviced cars by more than 15 s), so a car has to beat
    # zero by this much on paper to count as one that would take the line first.
    FLAG_CHASE_S, FLAG_CHASE_SHARE = 15., .0125
    UNKNOWN_PACE = .95
    # How long a car's positions must have joined up before its pit entry for the visit to be timed.
    # The measured loss of a lane starts 8 to 8.5 s before it (live_pit).
    TRAIL_S = 8.5
    # A stop now that brings the car out within this many seconds of another car is a close call worth saying.
    REJOIN_CLOSE_S = 3.

    def _leader_stop(self, leader, own, time_left, own_laps, fuel, use, pit_loss_s):
        """Seconds the overall leader will still lose in the pits, as far as it can be told.

        2026-10-21 (the driver's decision): a 45-minute race tipped by a lap when the leader (another
        class) pitted after the fuel call, and the fuel advised was a lap too much. In a race that
        takes our car a stop, a leader seen from the start without a stop yet is taken to make one,
        costing what ours costs. Unknown stops or no pit loss: nothing. In the pits now, what is left
        of it (2026-12-24: dropping it at the pit entry added a lap for as long as the leader stood there)."""
        loss = positive(pit_loss_s)
        if not loss and not self.stint(own)[1]:
            loss = positive(self.auto_pit_loss_s)
        if not leader or not own or not loss:
            return 0.
        boxed = leader.get('on_pit_road') is True
        if boxed:
            if (leader['idx'] == own['idx'] or self.race.get('game') != 'iracing'
                    or limit_value(self.race.get('total_laps'))):
                return 0.
            loss = self._visit_left(leader, loss)
        if time_left <= loss:
            return 0.
        _, leader_stops = self.stint(leader)
        _, own_stops = self.stint(own)
        if leader['idx'] == own['idx']:
            # Our own tank proves the stop. An app started or cut off in mid-race forgets the start, not this.
            return float(loss) if fuel is not None and use is not None and fuel < own_laps * use - 1e-9 else 0.
        if (self.race.get('game') == 'iracing'
                and not self.stints.get(leader['idx'], {}).get('observed_from_start')):
            return 0.
        if leader_stops != (1 if boxed else 0):
            return 0.
        # Our race needs a stop: we made one, or our fuel does not reach the finish.
        needs_stop = bool(own_stops) or (fuel is not None and use is not None and fuel < own_laps * use - 1e-9)
        return float(loss) if needs_stop else 0.

    def _visit_left(self, car, loss):
        """What a visit that began is still going to cost: its loss minus the time already lost on it.

        A car held longer than expected loses nothing more that we know of, but is not out yet: hence
        a millisecond instead of zero. A whole second took a lap off the finish. The finish is worked
        out from the position of this very sample, so one that was passed over counts for nothing."""
        visit = self.stints.get(car['idx'], {}).get('visit')
        if not visit or visit['last'][0] != self.race_at or not self.paces.get(car['idx']):
            return 0.
        return min(float(loss), max(.001, loss - visit['lost']))

    def _chase(self, time_left):
        return min(self.FLAG_CHASE_S, self.FLAG_CHASE_SHARE * time_left)

    def _leads_field(self, snapshot, own, own_progress, line, time_left, stop, progress, pace):
        """Whether, with our stop still to come, no other car takes that line well before zero.

        A lap is only left out on proof: every car of this race in its place, with a known history. What
        a rival still has to lose counts if we know it, a stop that may be over does not. A car that owes
        its first stop pays what ours costs, one in the pits what is left of it."""
        mine = self.stints.get(own['idx'], {})
        if (any(numeric(snapshot.get(k)) not in (None, 1) for k in ('position', 'class_position'))
                # A stop of ours that nobody saw is no stop to come.
                or not mine.get('observed_from_start') or mine.get('uncounted')):
            return False
        cars = [car for car in self.race.get('cars', []) if not car.get('is_pace_car') and progress(car) is not None]
        there = {car['idx'] for car in cars}
        for idx, stint in self.stints.items():
            # A car that was there a moment ago is still in this race, whatever this board says or leaves out.
            if idx not in there and self.race_at - stint.get('placed', -math.inf) <= self.field_timing.LOST_SCORE_S:
                return False
        for car in cars:
            if car['idx'] == own['idx']:
                continue
            stint, left = self.stints.get(car['idx'], {}), 0.
            if car.get('on_pit_road') is True or stint.get('visit'):
                left = self._visit_left(car, stop)
            elif not stint.get('observed_from_start') or self.stint(car)[1] is None:
                return False
            elif self.stint(car)[1] == 0 and not stint.get('uncounted'):
                left = stop
            rate, phase = pace(car), progress(car)
            # A rival on a long straight covers more track per second. Compare
            # its calibrated clock with ours only on the current scoring tick.
            if (car.get('track_surface') == 3 and car.get('on_pit_road') is False
                    and not stint.get('visit') and len(self.paces.get(car['idx'], ())) >= 3):
                elapsed = self.field_timing.elapsed_fraction(car['idx'], self.race_at, car['lap_completed'], rate)
                if elapsed is not None:
                    phase = car['lap_completed'] + elapsed
            if (own['lap_completed'] + line - phase) * rate + left < time_left - self._chase(time_left):
                return False
        return True

    def _hold_finish(self, finish, leader, asked):
        """The finish while the leader's stop is in progress: the longest one forecast on its way in.

        Both cars drive parts of a lap faster than their average, so a forecast swings by some seconds
        and can tip by a lap either way as the leader drives in, though nothing has changed: 36 L were
        ordered where every forecast had said 33, or 10 where 11.5 were needed. Nor is a long stop a
        reason: the car that was to win may still be out there, but with a leader in the lane the field
        is not projected. So the count stands until the leader is out, or no longer leads."""
        laps, entered = finish['total_laps'], self.stints[leader['idx']]['visit']['at']
        held = max((n for at, n in self.finish_said.get(asked, {}).items() if 0 < entered - at <= self.TRAIL_S), default=laps)
        # Another car that takes the flag after its own stop is news: it may have come out just now.
        return held if finish.get('leader_idx', leader['idx']) == leader['idx'] else max(laps, held)

    def note_finish(self, asked, laps):
        """Remember a finish forecast for a visit to come, and those made ahead of one in progress.

        Also with a leader in the lane: the next car may be on its way in, and pass it in its box."""
        said = self.finish_said.setdefault(asked, {})
        said[self.race_at] = laps
        needed = [self.race_at, *(stint['visit']['at'] for stint in self.stints.values() if stint.get('visit'))]
        for at in [at for at in said if not any(0 <= end - at <= self.TRAIL_S for end in needed)]:
            del said[at]

    def _no_stop_front(self, leader, own, duration, left, pace, use):
        """Our starting fill does not establish a stop for the field.

        In the second half of a sprint the same class may still be on
        one tank. Require room for a full race including the crossing
        after zero, and independent evidence from the front.
        """
        capacity = positive(self.race.get('tank_capacity_l'))
        category = own.get('class_id')
        if (not duration or not 0 < left <= duration / 2 or duration >= SPRINT_S
                or category is None or leader.get('class_id') != category
                or not use or not capacity or (math.floor(duration / pace) + 1) * use > capacity
                or self.field_timing.transit):
            return False
        front = self.field_timing.front(self.race, self.paces, self.race_at)
        rivals = [c for _, c, _, _ in front if c['idx'] != own['idx']][:3]
        return (len(rivals) == 3 and rivals[0]['idx'] == leader['idx']
                and all(c.get('class_id') == category and c.get('on_pit_road') is False
                        and c.get('track_surface') == 3
                        and self.stints.get(c['idx'], {}).get('observed_from_start')
                        and self.stint(c)[1] == 0 for c in rivals))

    def stint(self, car):
        """(laps since the car last left the pit road, stops so far): None where not known."""
        record = self.stints.get(car['idx']) if car else None
        completed = numeric(car.get('lap_completed')) if car else None
        if not record:
            return None, None
        laps = completed - record['since'] if record['since'] is not None and completed is not None else None
        return (max(0, int(laps)) if laps is not None else None), record['stops']

    def finish_save_percent(self, view, snapshot, feedback=()):
        """A conditional no-stop choice near the flag, using fuel to the finish without reserve."""
        distance = positive(no_stop_laps(view))
        pct = positive(view.get('fuel_save_pct'))
        if (not distance or distance > 2.2 or not pct or pct > self.SAVE_LIMIT_PCT
                or view.get('fuel_save_mode') != 'finish' or not view.get('fuel_save_feasible')
                or (view.get('fuel_observed_laps') or 0) < 2 or view.get('finish_may_extend')
                or (view.get('fuel_finish_shortfall_l') or 0) <= .1
                or view.get('mandatory_stops_remaining') or view.get('planned_stop_before_finish')
                or (view.get('game') == 'lmu' and view.get('energy_laps') is None)
                or (view.get('energy_laps') is not None and view['energy_laps'] < distance)
                or (view.get('energy_finish_shortfall_pct') or 0) > .1
                or int(snapshot.get('engine_warnings') or 0) & 0x2):
            return None
        lap = numeric(snapshot.get('lap_number'))
        recent = [f for f in feedback if lap is not None and f.get('lap') in (lap-2, lap-1)
                  and f.get('mode') == 'finish' and positive(f.get('target_l')) and positive(f.get('use_l'))
                  and f['use_l'] > f['target_l'] + .03]
        if len({f['lap'] for f in recent}) == 2:
            return None
        return math.ceil(pct)

    def fuel_call(self, view, snapshot, feedback=()):
        """Classify the current fuel decision without selecting or reading any audio."""
        available = view.get('fuel_laps')
        if (not view.get('active') or view.get('finish_state_pending') or available is None
                or snapshot.get('on_pit_road') or snapshot.get('fuel_recheck') or pending_refill(view)
                or self.fuel_recheck_at is not None and self.fuel_recheck_at == snapshot.get('session_time')):
            return _FuelCall(None)
        shortage = view.get('fuel_finish_shortfall_l') or 0
        distance = view.get('remaining_laps')
        if distance is not None and shortage <= .1:
            # A zero reserve must not silence a confirmed shortfall. This
            # remains a low-priority caution and cannot become a box call.
            small = (shortage > 0 and view.get('fuel_quantity_status') == 'CURRENT'
                     and positive(view.get('fuel_recommended_l')))
            if ((view.get('fuel_to_add_l') or 0) > .1 or small) and snapshot.get('session_state') != 5 and distance > 1:
                return _FuelCall('SMALL_DEFICIT' if shortage > 0 else 'RESERVE')
            return _FuelCall(None)

        pct = numeric(snapshot.get('distance_pct'))
        past_line = available - (1 - pct) if pct is not None and 0 <= pct <= 1 else available - 1
        tail, rate = numeric(view.get('fuel_remaining_lap_l')), positive(view.get('fuel_l_per_lap'))
        if tail is not None and rate:
            past_line = available - tail / rate
        borderline = (view.get('fuel_evidence') or {}).get('verdict') == 'BORDERLINE'
        save = None if borderline else self.finish_save_percent(view, snapshot, feedback)
        if past_line < self.BOX_MARGIN_LAPS + 1:
            reason = 'BOX'
        elif borderline:
            reason = 'BORDERLINE'
        elif shortage > .1 and view.get('fuel_save_feasible') and (no_stop_laps(view) or 0) > 2.2:
            # Only this form of the warning can read a numerical deficit.
            reason = 'SHORT' if view.get('fuel_no_stop_longer') or shortage < 1 else f'SHORT:{math.ceil(shortage)}'
        else:
            reason = 'STOP'
        return _FuelCall(reason, past_line, save)

    def fuel_notices(self, view, call):
        """Facts that can change the words without changing the fuel decision."""
        notices = {}
        if (call.past_line is None or (view.get('fuel_finish_shortfall_l') or 0) <= .1
                or (view.get('fuel_evidence') or {}).get('verdict') == 'BORDERLINE'):
            return notices
        available, pace = view['fuel_laps'], view.get('pace_s')
        if 3.5 < available <= 5.5 and (not pace or available * pace <= 900):
            notices['pit_soon'] = 'SOON'
        if 1.3 < available <= 2.5 and call.past_line >= self.BOX_MARGIN_LAPS + 1:
            # The countdown is a separate spoken fact when rejoin is muted.
            notices['pit_countdown'] = 'TWO'
            rejoin = view.get('rejoin_class_position_estimate')
            notices['pit_two'] = ('RUN_DRY' if view.get('fuel_run_dry') else
                                  f'REJOIN:{rejoin}' if rejoin else 'TWO')
        if available > 2.5 and view.get('stops_needed') == 1 and not view.get('fuel_next_stop_full'):
            notices['pit_window'] = 'OPEN'
        if available <= 2.5 and view.get('tyre_parts'):
            notices['tyre_plan'] = ' '.join(key for key, _ in view['tyre_parts'])
        return notices

    def traffic_validity(self, snapshot):
        """Pure CURRENT/UNKNOWN decision on this owner's scoring and receive lease."""
        decision = position_observation(self.race, snapshot.get('session_time'), ingress_source_at=self.race_at)
        reason = decision['reason']
        if snapshot.get('run_id', self.run_id) != self.run_id or snapshot.get('game', self.race.get('game')) != self.race.get('game'):
            reason = 'SOURCE_OWNER_CHANGED'
        elif not self.positions_current or self.received_at is None or not 0 <= time.monotonic() - self.received_at < 2:
            reason = 'RECEIVE_LEASE_EXPIRED'
        return {**decision, 'status': 'UNKNOWN' if reason else 'CURRENT', 'reason': reason,
                'owner': (self.decision_owner, self.run_id, self.race.get('game'), self.position_epoch)}

    def report_validity(self, report, snapshot, *, binding=None, event_id=None, selection=None,
                        fuel_view=None, fuel_feedback=()):
        """Pure media fence: capture binding once, compare it before/after render and ACK.

        binding includes exact report identity plus media event/selection identity;
        it must be retained by media, never rebuilt for an old event after await.
        This function neither delivers nor consumes dedup/cooldown state.
        """
        source = self.traffic_validity(snapshot)
        guard = report.get('fuel_guard')
        identity = (report.get('decision_id'), report.get('decision_owner'), report.get('key'),
                    report.get('token'), report.get('engineer'), event_id, selection,
                    tuple(guard.items()) if guard else None)
        reason = None
        if not report.get('decision_id') or report.get('decision_owner') != source['owner']:
            reason = 'REPORT_OWNER_CHANGED'
        elif binding is not None and binding != identity:
            reason = 'REPORT_IDENTITY_CHANGED'
        elif guard:
            at, fuel = numeric(snapshot.get('session_time')), numeric(snapshot.get('fuel_l'))
            notice = guard.get('notice')
            lap = numeric(snapshot.get('lap_number'))
            same_lap = lap is not None and lap == guard['lap']
            next_lap = notice and lap is not None and numeric(guard['lap']) is not None and lap == guard['lap']+1
            if (at is None or not 0 <= at-guard['at'] <= 15 or fuel is None or fuel < 0
                    or not notice and self._passed_entry(snapshot, guard.get('entry_pct'))
                    or guard.get('approach_revision') != self.fuel_approach_revision
                    or guard['litres'] is not None and guard.get('revision') != self.fuel_revision
                    or at == self.fuel_recheck_at or (numeric(snapshot.get('tow_time_s')) or 0.) > 0
                    or fuel > guard['fuel'] + .05 or self.fuel_plan_stop != guard['stop']
                    or snapshot.get('on_pit_road') is not False or snapshot.get('on_track') is not True
                    or snapshot.get('is_replay') is not False or snapshot.get('session_state') != 4
                    or not (same_lap or next_lap) or int(snapshot.get('session_flags') or 0) & 1):
                reason = 'PIT_APPROACH_ENDED'
            elif ('wheels' in guard and wheel_order(snapshot) != guard['wheels']
                  or notice == 'tyre_plan' and snapshot.get('declared_wet')):
                reason = 'PIT_SERVICE_CHANGED'
            elif guard.get('detail', '').startswith('REJOIN:') and source['status'] != 'CURRENT':
                reason = 'FUEL_SOURCE_CHANGED'
            elif fuel_view is not None and guard.get('call'):
                current = self.fuel_call(fuel_view, snapshot, fuel_feedback)
                if current.reason != guard['call'] or current.save_pct != guard.get('save_pct'):
                    reason = 'FUEL_DECISION_CHANGED'
                elif 'detail' in guard and self.fuel_notices(fuel_view, current).get(notice) != guard['detail']:
                    reason = 'PIT_PLAN_CHANGED'
            if not reason and guard['litres'] is not None:
                if (source['status'] != 'CURRENT' or snapshot.get('track_surface') not in (2, 3)
                        or int(snapshot.get('session_flags') or 0) & 0xC119
                        or self._fuel_setting(snapshot) != guard['setting']):
                    reason = 'FUEL_SOURCE_CHANGED'
                elif fuel_view is not None and (
                        self._pit_fuel_litres(fuel_view, snapshot) != guard['litres']
                        or fuel_view.get('fuel_next_stop_full') != guard['full']
                        or fuel_view.get('own_stops') != guard['own_stops']
                        or fuel_view.get('finish_crossing_lap') != guard['endpoint']
                        or fuel_view.get('reserve_laps') != guard['reserve']
                        or fuel_view.get('finish_provisional')):
                    reason = 'FUEL_PLAN_CHANGED'
        elif report.get('key') in ('class_traffic', 'approach', 'battle_ahead', 'battle_behind'):
            reason = source['reason']
            if snapshot.get('on_pit_road') is not False:
                reason = 'PLAYER_NOT_REPORTABLE'
            if reason is None:
                notice = report.get('class_notice')
                own = next((c for c in self.race.get('cars', []) if c.get('idx') == self.race.get('player_idx')), {})
                if notice:
                    car = next((c for c in self.race.get('cars', []) if c.get('idx') == notice[0]), {})
                    p, q = numeric(own.get('distance_pct')), numeric(car.get('distance_pct'))
                    delta = (q-p+.5) % 1-.5 if p is not None and q is not None else None
                    paces = self.paces.get(own.get('idx'), ())
                    if (delta is None or not paces or car.get('on_pit_road') is not False
                            or car.get('track_surface') not in (1, 2, 3)
                            or car.get('class_id') is None or car.get('class_id') == own.get('class_id')
                            or ((notice[1] == 'ahead' or report.get('class_approach_enabled')) and faster_class(own, car))
                            or (notice[1] == 'behind' and report.get('blue_enabled', True)
                                and int(numeric(snapshot.get('session_flags')) or 0) & 0x20)
                            or ('ahead' if delta >= 0 else 'behind') != notice[1]
                            or abs(delta)*statistics.median(paces) > 3+1e-9):
                        reason = 'TRAFFIC_NO_LONGER_OBSERVED'
                rival = report.get('rival_notice')
                if rival:
                    car = next((c for c in self.race.get('cars', []) if c.get('idx') == rival[0]), {})
                    expected_rank = numeric(own.get('class_position'))
                    expected_rank = expected_rank + (-1 if rival[1] == 'ahead' else 1) if expected_rank else None
                    points = list(self.gap_history.get((rival[0], rival[1], own.get('class_position'),
                                                       car.get('class_position'), own.get('class_id')), ()))
                    if (not points or len(points) < 3 or car.get('on_pit_road') is not False
                            or car.get('track_surface') not in (1, 2, 3)
                            or car.get('class_id') != own.get('class_id')
                            or car.get('class_position') != expected_rank
                            or points[-1].get('lap') != report.get('rival_observation_lap')):
                        reason = 'RIVAL_EVIDENCE_CHANGED'
        return {'status': 'UNKNOWN' if reason else 'CURRENT', 'reason': reason,
                'binding': identity, 'source': source}

    def view(self, snapshot, fuel_use=None, fuel_laps=0, reserve_laps=.5, pit_loss_s=None, fuel_save_mode='finish',
             *, include_class_cars=True, transit_only_s=None, rejoin_only_s=None, rival_visit=None, transit_typical=False,
             sprint_estimate=False, _board=None, fuel_endpoint=None):
        race = self.race
        state = race.get('state')
        sample_time = numeric(snapshot.get('session_time'))
        fresh = (snapshot.get('run_id', self.run_id) == self.run_id and self.race_at is not None
                 and sample_time is not None and 0 <= sample_time - self.race_at <= 2)
        incidents = numeric(snapshot.get('incidents'))
        if incidents is not None:
            if self.gap_incidents is not None and incidents != self.gap_incidents:
                self.gap_history.clear()
            self.gap_incidents = incidents
        completed, pct = numeric(snapshot.get('lap_completed')), numeric(snapshot.get('distance_pct'))
        player_progress = (completed + pct if completed is not None and completed >= 0
                           and pct is not None and 0 <= pct < 1 else None)
        finish_pending = False
        leader_unconfirmed = False
        # Scoring arrives at 1 Hz; the SDK snapshot can already be in Checkered
        # while scoring still says Racing. Its positive countdown now belongs to
        # the finish waiting period, not to additional racing laps.
        if snapshot.get('session_state') == 5 and state == 4:
            state = 5
            finish_pending = not fresh or player_progress is None
            if not finish_pending and self.final_progress is None:
                self.final_progress = math.floor(player_progress) + 1
        elif fresh and snapshot.get('session_state') in (0, 1, 2, 3, 6):
            state = snapshot['session_state']
        active = (str(race.get('session_type', '')).lower() == 'race' and state in (4, 5)
                  and not int(snapshot.get('session_flags') or race.get('flags') or 0) & 0x1)
        own = next((c for c in race.get('cars', []) if c['idx'] == race.get('player_idx')), None)
        # Reprice only the service. The scoring rows, their progress and
        # measured pace are shared by trials of this single snapshot.
        board = {} if _board is None else _board
        speeds = board.setdefault('speeds', {})
        def pace(car):
            if not car:
                return None
            idx = car['idx']
            if idx not in speeds:
                samples = self.paces.get(idx)
                speeds[idx] = statistics.median(samples) if samples else None
            return speeds[idx]
        own_pace = pace(own)
        measured = board.setdefault('progress', {})
        lap_value = _scored_lap if race.get('game') == 'iracing' else numeric
        def progress(car):
            row = id(car)
            if row not in measured:
                lap, pct = lap_value(car.get('lap_completed')), numeric(car.get('distance_pct'))
                measured[row] = (lap + pct if lap is not None and lap >= 0
                                 and pct is not None and 0 <= pct <= 1 else None)
            return measured[row]
        own_progress = progress(own) if own else None
        length = positive(race.get('track_length_m'))
        traffic_decision = self.traffic_validity(snapshot)
        aligned = bool(fresh and race.get('game') == 'iracing' and traffic_decision['status'] == 'CURRENT'
                       and snapshot.get('on_track') is True and snapshot.get('is_replay') is False
                       and snapshot.get('on_pit_road') is False and own and own.get('on_pit_road') is False
                       and own.get('track_surface') in (2, 3) and snapshot.get('track_surface') in (2, 3)
                       and player_progress is not None and own_progress is not None and length and length > 500
                       and -.5 <= (player_progress - own_progress) * length <= 2 + 120 * (sample_time - self.race_at))
        profile = self.fuel_profile.remaining(pct) if aligned and state == 4 and (numeric(fuel_laps) or 0) >= 3 else None
        if state == 5 and fresh and player_progress is not None:
            if aligned:
                self.confirm_white_crossing(snapshot, snapshot.get('session_flags'), own)
            own_progress = player_progress
        observed_position = positive(own.get('class_position')) if own else None
        position_evidence = position_status(race, snapshot, self.race_at)
        position = position_evidence['class_position']
        rivals = [c for c in race.get('cars', []) if own and own.get('class_id') is not None
                  and c.get('class_id') == own.get('class_id') and positive(c.get('class_position'))]
        # All rows use the same scoring clock. Index once for this view and
        # preserve the first observation if a source repeats a target.
        fresh_traffic = traffic_decision['status'] == 'CURRENT'
        rival_position_fresh = (fresh_traffic and snapshot.get('on_pit_road') is False
                                and ('position_age_s' not in race or (numeric(race['position_age_s']) is not None
                                    and 0 <= race['position_age_s'] <= 2))
                                and race.get('position_source') != 'HELD')
        passages, comparisons = {}, {}
        for item in self.traffic.nearby:
            passages.setdefault(item['idx'], item)
        if fresh_traffic:
            for item in (race.get('direct_gap_comparison') or {}).get('comparisons') or ():
                comparisons.setdefault(item['idx'], item)

        def describe(car):
            if not car:
                return None
            cp, car_pace = progress(car), pace(car)
            difference = cp - own_progress if cp is not None and own_progress is not None else None
            gap = abs(difference) * own_pace if difference is not None and abs(difference) < 1 and own_pace else None
            if gap is not None and abs(difference) < .5:
                gap = estimated_gap_s(own, car, difference, own_pace)
            history_gap = passages.get(car['idx'], {}).get('time_gap_s')
            if history_gap is not None and fresh_traffic and difference is not None and abs(difference) < .5:
                gap = history_gap
            direct = comparisons.get(car['idx'], {})
            stint_laps, stops = self.stint(car)
            return {**car, 'pace_s': car_pace, 'pace_samples': len(self.paces.get(car['idx'], [])),
                    'gap_reportable': gap is not None and gap + 1e-9 >= 1.,
                    'rival_position_fresh': rival_position_fresh,
                    'stint_laps': stint_laps, 'stint_since': (self.stints.get(car['idx']) or {}).get('since'), 'stops': stops,
                    'gap_estimate_s': round(gap, 1) if gap is not None else None,
                    'gap_source': 'PASSAGE_HISTORY' if history_gap is not None and fresh_traffic else 'PACE_ESTIMATE',
                    'direct_gap_s': direct.get('seconds'), 'direct_gap_source': direct.get('source'),
                    'direct_gap_difference_s': (round(history_gap - direct['seconds'], 3)
                                                if history_gap is not None and direct else None),
                    'position_source': race.get('position_source'), 'position_age_s': race.get('position_age_s'),
                    'pace_advantage_s': round(own_pace - car_pace, 2) if own_pace and car_pace else None,
                    'lap_difference': round(difference, 2) if difference is not None else None}
        ranked = None
        def neighbor(offset):
            nonlocal ranked
            car = describe(next((c for c in rivals if position and c.get('class_position') == position + offset), None))
            if car and race.get('game') == 'iracing':
                if ranked is None:
                    ranked = sorted((c for c in rivals if progress(c) is not None), key=lambda c: -progress(c))
                own_index = next((i for i, c in enumerate(ranked) if c['idx'] == own['idx']), -999)
                index = own_index + offset
                if not 0 <= index < len(ranked) or ranked[index]['idx'] != car['idx']:
                    return None
            if car:
                points = list(self.gap_history.get((car['idx'], 'ahead' if offset < 0 else 'behind', position, car.get('class_position'), own.get('class_id')), []))
                consecutive = (len(points) >= 3 and all(b['lap'] == a['lap'] + 1 for a, b in zip(points, points[1:]))
                               and car['rival_position_fresh'] and all(b['at'] > a['at'] for a, b in zip(points, points[1:]))
                               and 0 <= snapshot['session_time'] - points[-1]['at'] <= (own_pace or 0) * 1.5)
                deltas = [round(b['gap_s'] - a['gap_s'], 6) for a, b in zip(points, points[1:])] if consecutive else []
                # A pit/incident-sized jump is not an extrapolatable closing rate.
                if any(abs(d) > 2. for d in deltas):
                    deltas, consecutive = [], False
                trend = 'closing' if deltas and all(d < -.15 for d in deltas) else 'opening' if deltas and all(d > .15 for d in deltas) else 'steady' if deltas else None
                car.update(gap_evidence_valid=consecutive, gap_trend=trend, gap_at_line_s=round(points[-1]['gap_s'], 1) if consecutive else None,
                           gap_start_s=round(points[0]['gap_s'], 1) if consecutive else None,
                           gap_change_s_per_lap=round(statistics.median(deltas), 2) if deltas else None,
                           gap_observations=len(points) if consecutive else 0, trend_lap=points[-1]['lap'] if points else None)
            return car
        remaining = None
        method = None
        fraction = None
        finish = None
        field_loss = None
        no_stop_line = None
        spare_line = None
        clock_basis = None
        stop_pace = None
        leader_in_pit = False
        # An automatic loss is worked out over several calls, from this very order, and moves with
        # the fuel. What the driver set tells one forecast from another, not what each call tried.
        asked = board.get('asked') or (pit_loss_s, transit_only_s is None, positive(fuel_use) is None, reserve_laps)
        if active and own_progress is not None and not finish_pending:
            total = limit_value(race.get('total_laps'))
            if total:
                remaining, method = max(0, total - own_progress), 'LAP_LIMIT'
                fraction = own_progress / total
            time_left = numeric(snapshot.get('session_time_remaining_s'))
            if time_left is None:
                time_left = numeric(race.get('time_remaining_s'))
            # The two positions below share the scoring clock. A newer
            # countdown with older positions can move the finish by a lap.
            scoring_left = numeric(race.get('time_remaining_s'))
            if (aligned and state == 4 and scoring_left is not None and time_left is not None
                    and abs(scoring_left - time_left - (sample_time - self.race_at)) < .5):
                time_left = scoring_left
            if (time_left is None and self.lmu_clock_expired and self.race_at is not None
                    and numeric(snapshot.get('session_time')) is not None
                    and 0 <= snapshot['session_time'] - self.race_at <= 2):
                time_left = 0
            if time_left is not None and -86400 < time_left < 0:
                time_left = max(0, time_left)
            duration = numeric(race.get('session_duration_s'))
            if not total and duration and 0 < duration < 86400 and time_left is not None and 0 <= time_left <= duration:
                fraction = 1 - time_left / duration
            leader = next((c for c in race.get('cars', []) if c.get('position') == 1), None)
            if (race.get('game') == 'iracing' and leader and progress(leader) is not None
                    and self.race_at is not None and numeric(snapshot.get('session_time')) is not None
                    and 0 <= snapshot['session_time'] - self.race_at <= 2):
                # iRacing scoring can still show the pre-stop leader as P1 until
                # the next line. Fuel needs the car currently leading on track.
                observed = [car for car in race.get('cars', []) if positive(car.get('position'))
                            and not car.get('is_pace_car') and car.get('track_surface') not in (-1, 0)
                            and progress(car) is not None]
                front = max(observed, key=progress, default=leader)
                if progress(front) - progress(leader) > .002:
                    leader = front
            leader_pace = pace(leader)
            # The overall leader crosses after time expires. Include the player's
            # next crossing and a reserve; never treat seconds/own pace as exact laps.
            leader_pct = numeric(leader.get('distance_pct')) if leader else None
            own_pct = numeric(own.get('distance_pct')) if own else None
            leader_progress = progress(leader) if leader else None
            if total and own_pace and leader_pace and leader_progress is not None and own_pct is not None:
                finish_s = max(0, total - leader_progress) * leader_pace
                lapped_remaining = max(0, math.ceil(finish_s / own_pace + own_pct) - own_pct)
                if lapped_remaining < remaining:
                    remaining, method = lapped_remaining, 'LEADER_FINISH_ESTIMATE'
            if (state != 5 and time_left is not None and 0 <= time_left < 86400 and own_pace and leader_pace
                    and leader_pct is not None and 0 <= leader_pct <= 1 and own_pct is not None):
                # A lap fraction can still bound the clock without a completed
                # lap. Keep the diagnostic distance but withhold a live order.
                leader_unconfirmed = race.get('game') == 'iracing' and not total and leader_progress is None
                # The leader's first crossing after the clock runs out ends the race; the player
                # finishes at his own next crossing after that (checked against 29 timed races).
                leader_is_own = leader['idx'] == own['idx']
                clock_pct = leader_pct
                # A long straight and a hairpin do not take the same time per
                # metre. Use the player's lap trace only for their own clock,
                # at the scoring tick. Fuel distance still uses actual progress.
                if (leader_is_own and not total and aligned and state == 4 and race.get('game') == 'iracing'
                        and scoring_left == time_left and (numeric(fuel_laps) or 0) >= 3
                        and not int(snapshot.get('session_flags') or 0) & 0xC109):
                    elapsed = self.fuel_profile.elapsed_fraction(leader_pct)
                    if elapsed is not None:
                        clock_pct, clock_basis = elapsed, 'LAP_PROFILE'
                    since, visits = self.stint(own)
                    if (visits and self.stints[own['idx']].get('observed_from_start')
                            and len(self.paces[own['idx']]) >= 3):
                        if elapsed is None:
                            elapsed = self.field_timing.elapsed_fraction(
                                own['idx'], self.race_at, own['lap_completed'], leader_pace)
                            if elapsed is not None:
                                clock_pct, clock_basis = elapsed, 'SCORING_PROFILE'
                        if elapsed is not None:
                            stop_pace = self.fuel_profile.rejoin_pace(own['lap_completed'], since, leader_pace)
                            leader_pace = stop_pace or leader_pace
                # Before the first stop our transit alone cannot establish
                # that another car has to pit. Once we have already stopped,
                # its first visit is independent of our next order.
                loss = positive(pit_loss_s) or (positive(transit_only_s) if not total and aligned
                                                and (leader_is_own or transit_typical or sprint_estimate) else None)
                prior = (rival_visit.prior if rival_visit and not pit_loss_s and not sprint_estimate
                         and not total and aligned and state == 4
                         and not leader_is_own and self.stint(own)[1] else None)
                if prior:
                    # Of a stop in progress only the rest has to fit in the time left.
                    boxed = leader.get('on_pit_road') is True
                    prior = [(seconds, source) for seconds, source in prior
                             if (boxed and self._visit_left(leader, seconds) or seconds) < time_left]
                    loss = prior[0][0] if prior else None
                # The other car's earlier service says nothing about the length of our own next stop.
                own_loss = positive(transit_only_s) if prior is not None else loss
                fuel, use = numeric(snapshot.get('fuel_l')), positive(fuel_use)
                free = _finish_clock(time_left, 0., leader_pace, clock_pct, own_pace, own_pct, leader_is_own)
                # Clock progress and fuel progress can differ. Price the tail
                # of this lap at the current SDK sample in both calculations.
                tail = (profile[0] if profile else 1 - pct) if aligned else 1 - own_pct
                offset = (own_progress - own_pct - completed if aligned else 0.) + tail - 1
                free_distance = math.ceil(free[2]) + offset
                other_service = (rival_visit and not leader_is_own and not total and aligned
                                 and not self.stint(own)[1] and loss and rival_visit.fuel_only)
                # A GT3 order tells us nothing about a faster class's pump.
                # The lane is the only shared part of a hypothetical stop.
                if sprint_estimate and leader.get('class_id') != own.get('class_id'):
                    other_service = self.field_timing.transit or self.SHORT_LANE_S
                leader_stop = self._leader_stop(leader, own, time_left, free_distance, fuel, use,
                                                other_service or loss)
                if leader_unconfirmed:
                    leader_stop = 0.
                # Half an hour on one tank: our own short fill is no sign that another leader stops.
                # Longer sprints were won with a stop even where a full tank would have reached the end.
                capacity = positive(race.get('tank_capacity_l'))
                if (leader_stop and transit_typical and not leader_is_own and duration and duration <= 1800 and use and capacity
                        and (math.floor(duration / own_pace) + 1) * use <= capacity):
                    leader_stop = 0.
                if (leader_stop and not leader_is_own and not total and aligned and scoring_left == time_left
                        and (numeric(fuel_laps) or 0) >= 3 and self.stint(own)[1] == 0
                        and self._no_stop_front(leader, own, duration, time_left, leader_pace, positive(fuel_use))):
                    leader_stop = 0.
                if (leader_stop and clock_basis == 'LAP_PROFILE' and len(self.paces[own['idx']]) >= 3
                        and not self.stint(own)[1]):
                    stop_pace = self.fuel_profile.stop_pace(completed, leader_pace)
                clock = free
                shorter_if_leader_pits = False
                different_service = False
                leader_source = 'LEADER_FUEL' if other_service and leader_stop and not sprint_estimate else None
                if leader_stop:
                    clock = _finish_clock(time_left, leader_stop, stop_pace or leader_pace, clock_pct,
                                          own_pace, own_pct, leader_is_own)
                    if prior:
                        # A shorter stop can put either driver across the
                        # line before zero. Check actual crossings, not the
                        # ordering of the estimates in seconds.
                        leader_source = prior[0][1]
                        shortest = math.ceil(clock[2])
                        for seconds, source in prior[1:]:
                            if leader.get('on_pit_road') is True:
                                seconds = self._visit_left(leader, seconds)
                            other = _finish_clock(time_left, seconds, leader_pace, clock_pct,
                                                  own_pace, own_pct, False)
                            shortest = min(shortest, math.ceil(other[2]))
                            if math.ceil(other[2]) > math.ceil(clock[2]):
                                clock, leader_stop, leader_source = other, seconds, source
                        different_service = shortest < math.ceil(clock[2])
                        if math.ceil(clock[2]) < math.ceil(free[2]):
                            shorter_if_leader_pits = True
                            leader_stop, leader_source, clock = 0., None, free
                    # Our shortage cannot buy the time that makes the order zero.
                    elif ((leader_is_own or not self.stint(own)[1]) and use and fuel is not None
                          and (math.ceil(clock[2]) + offset + reserve_laps) * use <= fuel + 1e-9):
                        leader_stop, stop_pace, leader_source, clock = 0., None, None, free
                leader_in_pit = bool(leader_stop and leader.get('on_pit_road') is True)
                if leader_in_pit:
                    visit = self.stints[leader['idx']]['visit']
                    leader_source = None                          # what is left of it, not what a stop costs
                    late = _finish_clock(time_left, leader_stop + visit['spread'],
                                         leader_pace, clock_pct, own_pace, own_pct, False)
                    if math.floor(late[0]) == math.floor(clock[0]):
                        clock = late
                    else:                                         # in between it may just take the line before zero
                        clock = clock[0], time_left + leader_pace, (time_left + leader_pace) / own_pace + own_pct
                leader_pace = stop_pace or leader_pace
                leader_at_zero, end_s, own_at_end = clock
                held_s, line = None, math.floor(leader_at_zero)
                early = (leader_at_zero - line) * leader_pace
                # Lifting only ends the race if nobody else reaches that line before zero.
                # Second in class cannot be first overall, and a car alongside may find our pace.
                alone = all(numeric(snapshot.get(k)) in (None, 1) for k in ('position', 'class_position')) and not any(
                    car['idx'] != own['idx'] and not car.get('is_pace_car') and progress(car) is not None
                    and (progress(car) > own_progress - .002 or (own['lap_completed'] + line - progress(car))
                         * (pace(car) or own_pace) < time_left + self.FLAG_RIVAL_S)
                    for car in race.get('cars', []))
                share, wait, chase = self.FLAG_HOLD_SHARE, self.FLAG_HOLD_S, 0.
                if (leader_stop and leader_is_own and self.stint(own)[1] == 0 and use and fuel is not None
                        # Fuel that lasts to the nearer finish makes no stop, and then it is not that near.
                        and fuel < (line + offset + reserve_laps) * use and self._leads_field(
                            snapshot, own, own_progress, line, time_left, leader_stop, progress,
                            # A rival whose laps are unknown may be quicker than we are.
                            lambda c: pace(c) or self.UNKNOWN_PACE * own_pace)):
                    alone, share, wait, chase = True, self.FLAG_LATE_SHARE, self.FLAG_LATE_S, self._chase(time_left)
                if (leader_is_own and alone and not leader_unconfirmed and not total and aligned and state == 4
                        and race.get('game') == 'iracing' and line >= 1 and use and fuel is not None
                        # A rough lap fraction plus an unmeasured service
                        # cannot also justify expecting a late crossing.
                        and (not sprint_estimate or clock_basis == 'LAP_PROFILE')
                        and early < min(wait, share * time_left)
                        and fuel < (line + 1 + offset) * use):
                    held_s = early
                    leader_at_zero, end_s, own_at_end = math.nextafter(line, -math.inf), end_s - leader_pace, line
                leader_tolerance = max(6., self.FINISH_DRIFT * time_left)
                if transit_typical and leader_stop:
                    leader_tolerance += self.TYPICAL_LANE_S
                own_tolerance = max(8., self.FINISH_DRIFT * 1.5 * time_left)
                rough_lane = self.TYPICAL_LANE_S if transit_typical and loss and not leader_is_own else 0.
                own_tolerance += rough_lane
                # A timed multiclass finish depends on BOTH cars' crossings.
                # Only credit a first stop that remains unavoidable even at
                # the shorter distance. Keep the longer estimate near a tie.
                own_stop = 0.
                pending_loss = leader_stop if leader_is_own else 0.
                alternate_longer = False
                alternate_shorter = shorter_if_leader_pits
                if (race.get('game') == 'iracing' and not total and not leader_is_own
                        and active and fresh and traffic_decision['status'] == 'CURRENT'
                        # Passing the leader's box is no lead: our own stop is still to come.
                        and leader_progress is not None and leader_progress >= own_progress - (
                            max(0., (own_loss or 0.) - leader_stop) / own_pace if leader.get('on_pit_road') is True else 0.)
                        and all((car.get('track_surface') in (2, 3) or car is leader and leader_stop and car.get('on_pit_road') is True
                                 and car.get('track_surface') == 1) and not car.get('is_pace_car')
                                and self.stints.get(car['idx'], {}).get('observed_from_start')
                                for car in (own, leader))
                        and own.get('on_pit_road') is False and snapshot.get('on_pit_road') is False
                        and (leader.get('on_pit_road') is False or leader_stop) and self.stint(own)[1] is not None
                        and self.stint(leader)[1] is not None
                        and own_loss and own_loss < min(time_left, own_pace) and fuel is not None and fuel >= 0
                        and use and (numeric(fuel_laps) or 0) >= 3 and len(self.paces[own['idx']]) >= 3
                        and len(self.paces[leader['idx']]) >= 3):
                    adjusted = own_at_end - own_loss / own_pace
                    distance = math.ceil(adjusted) + offset
                    margin = (math.ceil(adjusted) - adjusted) * own_pace
                    if distance > 0 and fuel < distance * use * (1 - self.SAVE_LIMIT_PCT / 100):
                        pending_loss = own_loss
                        if margin > own_tolerance and end_s - time_left > leader_tolerance:
                            own_at_end, own_stop = adjusted, own_loss
                        elif math.ceil(adjusted) < math.ceil(own_at_end):
                            alternate_shorter = True
                if rough_lane and not own_stop and not leader_stop:
                    own_tolerance -= rough_lane
                # Compare both leader scenarios even during service. Missing
                # history cannot shorten the base distance. It can still mean
                # a later finish, shown separately from the advised amount.
                if (race.get('game') == 'iracing' and not total and not leader_is_own
                        and (leader_in_pit or leader.get('on_pit_road') is False and self.stint(leader)[1] in (0, None))):
                    other_end = free[1]
                    if leader_in_pit:
                        # It may only drive through, or be out sooner than expected. Any time in
                        # between can also let it take the line just before zero and drive one lap more.
                        if math.floor(free[0]) != math.floor(leader_at_zero):
                            other_end = max(other_end, time_left + leader_pace)
                    elif rival_visit:
                        # Even a zero order can become insufficient if an
                        # unserviced leader reaches the line a little later.
                        latest = rival_visit.latest_finish(leader_pct, time_left, leader_pace)
                        if latest is not None:
                            other_end = max(other_end, latest)
                    elif loss and loss < time_left and not leader_stop:
                        other_end = _finish_clock(time_left, loss, leader_pace, leader_pct,
                                                  own_pace, own_pct, False)[1]
                    # Use the same pace tolerance for a later rival finish.
                    # It affects the uncertainty flag only, never the order.
                    margin = (math.ceil(own_at_end) - own_pct) * own_pace + own_stop - other_end
                    alternate_longer = other_end > end_s and margin < own_tolerance
                timed = max(0, math.ceil(own_at_end) - own_pct)
                if remaining is None or timed < remaining:
                    if (leader_stop or own_stop) and not self.stint(own)[1]:
                        no_stop_line = round(own_progress - own_pct) + math.ceil(free[2])
                        if remaining is not None:
                            no_stop_line = min(no_stop_line, round(own_progress + remaining))
                    remaining, method = timed, 'TIMED_ESTIMATE'
                    spare_line = round(own_progress + timed) if held_s is not None and chase else None
                    # How close the count is to tipping by a lap, in seconds. Two lines decide it:
                    # the leader against the clock, and the player against the leader's finish.
                    leader_before = (leader_at_zero - math.floor(leader_at_zero)) * leader_pace
                    leader_after = (math.floor(leader_at_zero) + 1 - leader_at_zero) * leader_pace
                    own_before = (own_at_end - math.floor(own_at_end)) * own_pace
                    own_after = (math.ceil(own_at_end) - own_at_end) * own_pace
                    finish = {'total_laps': round(own_progress + timed),
                              'leader_margin_s': round(held_s if held_s is not None else min(leader_before, leader_after), 1),
                              'leader_stop_s': round(leader_stop, 1) if leader_stop else None,
                              'leader_stop_source': leader_source, 'leader_in_pit': leader_in_pit,
                              'own_stop_s': own_stop or None,
                              'own_margin_s': round(min(own_before, own_after), 1),
                              # A leader who crosses just after zero, or a player who just misses the flag, means a lap more.
                              'may_extend': alternate_longer or leader_after < leader_tolerance or (not leader_is_own and own_after < own_tolerance),
                              'may_shorten': alternate_shorter or different_service or leader_before < leader_tolerance or (not leader_is_own and own_before < own_tolerance),
                              'previous_fill_boundary': different_service and leader_source == 'PREVIOUS_STOP',
                              'pit_uncertain': alternate_shorter or leader.get('on_pit_road') is True}
            # A stalled/missing scored leader and a mixed-class pit cycle
            # both need more than the position column. Never feed a newer
            # player clock to the other cars' older scoring positions.
            if (aligned and state == 4 and not total and own_pace and time_left is not None
                    and (numeric(fuel_laps) or 0) >= 3):
                left = numeric(race.get('time_remaining_s'))
                if left is not None and left == time_left:
                    # A first-use GT3 service also changes our crossing in a
                    # mixed-class race. Never use that guess to rank a rejoin.
                    field_loss = (positive(pit_loss_s) or (positive(transit_only_s) if sprint_estimate else None)
                                  or self.field_timing.transit)
                    projected = None if int(snapshot.get('session_flags') or 0) & 0xC109 else self.field_timing.project(
                        race, self.paces, self.stints, self.race_at, left,
                        numeric(snapshot.get('fuel_l')), positive(fuel_use), field_loss,
                        drift=self.FINISH_DRIFT, save_limit=self.SAVE_LIMIT_PCT/100,
                        rival_loss=rival_visit.fuel_only if rival_visit and pit_loss_s else None,
                        other_class_transit=(self.field_timing.transit or self.SHORT_LANE_S) if sprint_estimate else None)
                    if projected:
                        leader_unconfirmed = False
                        no_stop_line = projected.get('no_stop_line')
                        clock_basis = None
                        stop_pace = None
                        if finish and (finish['total_laps'] > projected['total_laps'] or
                                       finish['total_laps'] == projected['total_laps'] and finish['may_extend']):
                            projected['may_extend'] = True
                        if finish and finish['total_laps'] < projected['total_laps']:
                            projected['may_shorten'] = True
                        finish = projected
                        remaining = max(0., projected['total_laps']-own_progress)
                        method = 'TIMED_ESTIMATE'
                    elif finish and not leader_unconfirmed and (len(race['cars']) > 1 or self.field_timing.lost):
                        # A faster serviced car can take the flag even if
                        # our provisional order was zero or we just exited.
                        # Both the approach and track are checked by aligned.
                        finish = self.field_timing.serviced_finish(
                            race, self.paces, self.stints, self.race_at, left, finish,
                            leader=(leader['lap_completed'] + math.floor(leader_at_zero) + 1, end_s, leader['idx']),
                            free=(leader['lap_completed'] + math.floor(free[0]) + 1, free[1]),
                            phase=own['lap_completed'] + clock_pct if leader_is_own else own_progress,
                            pace=leader_pace if leader_is_own else own_pace,
                            loss=pending_loss, drift=self.FINISH_DRIFT, rivals=board,
                            chase=chase if held_s is not None else 0.)
                        no_stop_line = finish.get('no_stop_line', no_stop_line)
                        remaining = max(0., finish['total_laps'] - own_progress)
            if aligned and state == 4 and not total and leader and finish and method == 'TIMED_ESTIMATE':
                laps, held = finish['total_laps'], self._hold_finish(finish, leader, asked) if leader_in_pit else finish['total_laps']
                if held != laps:
                    finish = dict(finish, total_laps=held, may_extend=finish['may_extend'] or held < laps,
                                  may_shorten=finish['may_shorten'] or held > laps)
                    remaining = max(0., held - own_progress)
            if state == 5 and self.final_progress is not None:
                remaining, method = max(0, self.final_progress - own_progress), 'PLAYER_FINAL_LAP'
        # Price a specific crossing on this scoring frame. Let every downstream
        # fuel field (including the no-stop case, reserve and tank cap) use it.
        if (fuel_endpoint is not None and aligned and state == 4 and finish and not total
                and method == 'TIMED_ESTIMATE' and fuel_endpoint > player_progress):
            remaining = fuel_endpoint - own_progress
            finish = dict(finish, total_laps=fuel_endpoint, may_extend=False, may_shorten=False)
            spare_line = None
        # Keep the player's finish crossing before remaining distance is rounded for display.
        # A cached 1 Hz view can then be checked against a newer completed-lap sample.
        finish_crossing = own_progress + remaining if remaining is not None and remaining > 0 else None
        if finish_crossing is not None:
            crossing = round(finish_crossing)
            finish_crossing = crossing if abs(finish_crossing - crossing) < 1e-9 else None
        if aligned and finish_crossing is not None and state == 4:
            # Keep the scoring endpoint, but consume distance and fuel at the
            # same instant. Do not use these newer coordinates for rivals.
            remaining = max(0., finish_crossing - player_progress)
        fuel = numeric(snapshot.get('fuel_l'))
        use = positive(fuel_use)
        available = fuel / use if fuel is not None and fuel >= 0 and use else None
        if not (finish_crossing is not None and remaining and remaining > 0 and use):
            profile = None
        fuel_distance = finish_crossing - completed - 1 + profile[0] if profile else remaining
        capacity = positive(race.get('tank_capacity_l'))
        expected, basis = use, 'RECENT_MAX'
        if aligned and state == 4:
            expected, basis = self.fuel_profile.stop_rate(
                snapshot.get('fuel_consumption_samples'), use, fuel_distance, reserve_laps, capacity, fuel,
                profile[2] if profile else 0)
            if fuel_endpoint is not None and expected < use:
                # An extra lap must also cover the existing high-rate reserve.
                expected, basis = use, 'RECENT_MAX'
        # A measured pit route affects a planned stop only. Running past the
        # pits, fuel saving and low-fuel alarms still use the ordinary road.
        order_distance = fuel_distance
        if profile and use and expected == use and board.get('entry_saving_l'):
            order_distance -= board['entry_saving_l']/use
        required = (order_distance*expected + reserve_laps*use if order_distance is not None and use else None)
        # A lap was left out just before zero: more on top of a stop that is needed anyway. It never
        # calls for a stop, or for another one.
        spare = 0.
        if use and spare_line and spare_line == finish_crossing and required is not None and fuel is not None and fuel < required:
            spare = max(0., self.FLAG_SPARE_LAPS - reserve_laps) * use
        add = max(0, required - fuel) if required is not None and fuel is not None and fuel >= 0 else None
        # The order is for a serviced car. A driver trying to skip the
        # stop cannot also count on the shorter distance that it bought.
        extra = max(0, no_stop_line - finish_crossing) if no_stop_line and finish_crossing else 0
        unserviced = fuel_distance + extra if fuel_distance is not None else None
        finish_need = unserviced * use if unserviced is not None and use else None
        shortage = max(0, finish_need - fuel) if finish_need is not None and fuel is not None else None
        target_use = fuel / unserviced if fuel is not None and unserviced and unserviced > 0 else None
        saving_distance = unserviced + (reserve_laps if fuel_save_mode == 'reserve' else 0) if unserviced is not None else None
        goal_need = saving_distance * use if saving_distance is not None and use else None
        goal_saving = (max(0, (1 - fuel / goal_need) * 100)
                       if goal_need is not None and goal_need > 0 and fuel is not None and fuel >= 0 else None)
        # A displayed 0.00 L or 0.0% must not reverse the sign of the
        # measured deficit. Ignore only floating-point noise at equality.
        if shortage is not None and shortage <= 1e-9:
            shortage = 0.
        if goal_saving is not None and goal_need <= fuel + 1e-9:
            goal_saving = 0.
        save_target = fuel / saving_distance if fuel is not None and fuel >= 0 and saving_distance and saving_distance > 0 and fuel_save_mode != 'off' else None
        saving = max(0, (1 - target_use / use) * 100) if target_use is not None and use else None
        # Saving is only a plan when it is within reach; a 4-hour race is not a no-stop race.
        savable = saving is not None and saving <= self.SAVE_LIMIT_PCT
        if use is None or save_target is None or not goal_saving or save_target >= use or save_target < use * (1 - self.SAVE_LIMIT_PCT / 100):
            save_target = None
        room = max(0, capacity - fuel) if capacity is not None and fuel is not None and fuel >= 0 else None
        entry_in, burn = None, 0.
        entry = self._pit_entry()
        passed = self._passed_entry(snapshot)
        if aligned and entry and own_pace and not passed:
            to_entry = entry - pct
            if 0 <= to_entry <= 1:
                entry_in = to_entry*own_pace
                if profile:
                    at_entry = self.fuel_profile.remaining(entry)
                    if at_entry:
                        entry_in = max(0., (profile[1]-at_entry[1])*own_pace)
                        burn = max(0., profile[0]-at_entry[0])*use
        # The tank level now is higher than it will be when the car reaches
        # the observed pit entry.
        entry_room = min(capacity, room + burn) if room is not None else None
        if spare and add is not None:
            if entry_room is not None:
                spare = min(spare, max(0., entry_room - add))
            add += spare
        if entry_room is not None and add is not None and add > room:
            room = entry_room
        # What the next stop can and should put in, and how many stops the rest of the race takes.
        fill = min(add, room) if add is not None and room is not None else add
        stops = None
        if add is not None:
            if add <= .1 + 1e-9:
                stops = 0
            elif capacity:
                stops = math.ceil(add / capacity - 1e-9)
        # The stop cannot be later than the lap this fuel runs out on. If a full tank from there reaches the
        # finish, it is one stop even when the reserve does not fit; and if a stop one lap sooner would not
        # reach, the tank has to be run down first (2026-10-12: 55 litres, 12 laps of 8.6).
        run_dry, pct = False, numeric(snapshot.get('distance_pct'))
        if stops and available is not None and pct is not None and 0 <= pct <= 1:
            to_line = 1 - pct
            more = math.floor(available - (profile[0] if profile else to_line) - self.BOX_MARGIN_LAPS)
            after = remaining - to_line - more                                  # laps still to drive from that stop
            reach = capacity / use
            if more >= 0 and 0 < after <= reach:
                stops, run_dry = 1, after + 1 > reach
        # Should the race run a lap longer than counted: what the stop must then put in.
        longer = max(0., required + expected - fuel) if add is not None and use and finish and finish['may_extend'] else None
        fill_longer = min(longer, room) if longer is not None and room is not None else longer
        shorter = max(0., required - expected - fuel) if add is not None and use and finish and finish['may_shorten'] else None
        fill_shorter = min(shorter, room) if shorter is not None and room is not None else shorter
        # A subsequent order changes our rejoin without repricing another
        # car's first stop or the finish clock.
        pit_loss_s = positive(rejoin_only_s) or pit_loss_s
        rejoin = rejoin_close = None
        if active and position and own_pace and own_progress is not None and positive(pit_loss_s) and len(rivals) > 1:
            usable = [c for c in rivals if c['idx'] != own['idx'] and progress(c) is not None
                      and pace(c) and not c.get('on_pit_road') and c.get('track_surface') not in (-1, 0)]
            # Current class order, extrapolated progress and each rival's own pace.
            if len(usable) == len(rivals) - 1:
                rejoin = 1 + sum(progress(c) + pit_loss_s / pace(c) > own_progress for c in usable)
                # The car the stop would bring us out closest to: seconds ahead of it (+) or behind it (-).
                calls = [((own_progress - progress(c)) * pace(c) - pit_loss_s, c) for c in usable if -.2 < own_progress - progress(c) < 1]
                calls = [(margin, c) for margin, c in calls if abs(margin) <= self.REJOIN_CLOSE_S]
                if calls:
                    margin, car = min(calls, key=lambda call: abs(call[0]))
                    stint_laps, _ = self.stint(car)
                    rejoin_close = {'idx': car['idx'], 'class_position': positive(car.get('class_position')),
                                    'margin_s': round(margin, 1), 'stint_laps': stint_laps}
        traffic = []
        if (traffic_decision['status'] == 'CURRENT' and own and own.get('on_pit_road') is False and snapshot.get('on_pit_road') is False
                and own.get('class_id') is not None and own_pace and len(self.paces.get(own['idx'], [])) >= 3):
            for car in race.get('cars', []):
                pct = numeric(car.get('distance_pct'))
                if (car.get('class_id') is None or car['class_id'] == own['class_id']
                        or car.get('on_pit_road') is not False or car.get('track_surface') not in (1, 2, 3)
                        or pct is None or not 0 <= pct <= 1 or numeric(own.get('distance_pct')) is None):
                    continue
                delta = (pct - own['distance_pct'] + .5) % 1 - .5
                gap = abs(delta) * own_pace
                if gap <= 3 + 1e-9:
                    traffic.append({**describe(car), 'side': 'ahead' if delta >= 0 else 'behind',
                                    'faster_class': faster_class(own, car),
                                    'gap_estimate_s': round(gap, 1)})
        from resource_evidence import consumption_evidence
        traffic_summary = traffic_decision
        if traffic_decision['status'] == 'CURRENT' and not traffic:
            complete = (own and own.get('class_id') is not None and numeric(own.get('distance_pct')) is not None
                        and own.get('track_surface') in (1, 2, 3) and own.get('on_pit_road') is False)
            for car in race.get('cars', []):
                if car.get('is_pace_car') or car.get('on_pit_road') is True or car.get('track_surface') in (-1, 1):
                    continue
                complete = complete and (car.get('on_pit_road') is False and car.get('class_id') is not None
                                         and car.get('track_surface') in (0, 2, 3)
                                         and numeric(car.get('distance_pct')) is not None)
            if not complete:
                traffic_summary = dict(traffic_decision, status='UNKNOWN', reason='POSITION_COVERAGE_INCOMPLETE')
        fuel_evidence = consumption_evidence(snapshot.get('fuel_consumption_samples'), fuel, order_distance,
                                             reserve_laps, bool(finish and finish['may_extend']),
                                             finish_distance=unserviced)
        full = bool(stops and room is not None and add >= room - 1e-9)
        setting = whole_litres(capacity if full else fill) if fill is not None else None
        # Preserve raw forecast fields for diagnostics. A live setting needs
        # a fresh driver and scoring sample, including during a trip off track.
        quantity = 'CURRENT' if active and setting is not None else 'UNAVAILABLE'
        if race.get('game') in ('iracing', 'lmu') and ('sample_time' in race or 'on_track' in snapshot):
            if sample_time is not None and sample_time == self.fuel_recheck_at:
                quantity = 'RECHECK'
            elif snapshot.get('on_pit_road') is True:
                quantity = 'IN_PIT'
            elif (leader_unconfirmed or not fresh or traffic_decision['status'] != 'CURRENT' or not own
                  or snapshot.get('on_track') is not True or snapshot.get('is_replay') is not False
                  or snapshot.get('on_pit_road') is not False or own.get('on_pit_road') is not False
                  or snapshot.get('track_surface') not in (2, 3) or own.get('track_surface') not in (2, 3)
                  or player_progress is None or own_progress is None
                  or race.get('game') == 'iracing' and length and not aligned
                  or (numeric(snapshot.get('tow_time_s')) or 0) > 0):
                quantity = 'RECHECK'
            elif state != 4:
                quantity = 'CLOSED'
            elif (fuel_laps or 0) < 2:
                quantity = 'LEARNING'
        # Clipping a small positive demand to an entirely full tank
        # must not certify that a future service is unnecessary.
        if quantity == 'CURRENT' and setting == 0 and add > 1e-9:
            quantity = 'TANK_FULL'
            fill = None
        if quantity != 'CURRENT':
            setting = None
        # Only an order counts as said, not the diagnostic distance of one withheld.
        # Of several calls for one answer the caller notes the one it settles on.
        if setting is not None and method == 'TIMED_ESTIMATE' and finish_crossing is not None and 'asked' not in board:
            self.note_finish(asked, finish_crossing)
        # An unplanned extra lap might consume just the reserve. Distinguish
        # that from a dry tank before rounding to the next whole litre.
        extension_risk = None
        if setting == 0 and longer is not None and longer > 1e-9:
            extension_risk = 'SHORT' if longer > reserve_laps * use + 1e-9 else 'RESERVE'
        # A scoring line can change the sample count, and a stopped leader
        # can lose a place. Wait for either to resolve before speaking an
        # early number. Keep an actionable estimate on the actual in-lap.
        approach = (profile[1] * own_pace if profile and own_pace else
                    (1 - snapshot['distance_pct']) * own_pace if aligned and own_pace else None)
        near_entry = (entry_in if entry_in is not None else approach)
        in_lap = bool(aligned and available is not None and
                      available - (profile[0] if profile else 1 - snapshot['distance_pct']) < self.BOX_MARGIN_LAPS + 1)
        checking_stop = (not in_lap and fill_shorter == 0 and
                         (snapshot.get('timing_pit_exit') or finish and finish.get('previous_fill_boundary')))
        provisional = bool(aligned and setting and finish and method == 'TIMED_ESTIMATE'
                           and not (in_lap and near_entry is not None and near_entry <= 60)
                           and (checking_stop or finish.get('pit_uncertain') or len(self.paces.get(own['idx'], ())) < 3
                                or finish.get('own_stop_s') and finish.get('leader_stop_s')
                                and finish['may_shorten'] and finish.get('own_margin_s', 10.) < 8))
        # Even with an empty tank at the stop, one fill cannot add more
        # than its capacity. Show this lower bound without claiming to know
        # exactly what will remain when the car reaches the pit stall.
        deficit = None
        if (setting and not provisional and stops == 1 and full and capacity
                and add - capacity >= .01 and reserve_laps > 0):
            deficit = math.floor((add-capacity) * 100 + 1e-9) / 100
        # If the player is the overall leader there is only one line. Its
        # distance from itself (zero) is not a margin against the clock.
        boundary, boundary_s = None, None
        if setting and not provisional and finish and (finish['may_extend'] or finish['may_shorten']):
            winner = finish.get('leader_idx', leader.get('idx') if leader else None)
            boundary, boundary_s = 'CLOCK', finish['leader_margin_s']
            if own and winner != own.get('idx') and finish['own_margin_s'] < boundary_s:
                boundary, boundary_s = 'PLAYER', finish['own_margin_s']
        def alternative(amount):
            if setting is None or amount is None:
                return None
            return whole_litres(capacity if room is not None and amount > .1 + 1e-9 and amount >= room-1e-9 else amount)
        class_cars = []
        if include_class_cars:
            # History-based gaps stop being reportable when the live lease
            # expires, even if this happens during a service calculation.
            if 'class_cars' not in board or board['fresh_traffic'] != fresh_traffic:
                board['class_cars'] = [describe(c) for c in rivals]
                board['fresh_traffic'] = fresh_traffic
            class_cars = board['class_cars']
        priced_stop = finish and (finish['own_stop_s'] or not finish.get('leader_in_pit') and finish['leader_stop_s'])
        return {'active': active, 'session_type': race.get('session_type'), 'state': state,
                'fuel_evidence': fuel_evidence,
                'finish_state_pending': finish_pending,
                'finish_provisional': provisional,
                'finish_boundary': boundary, 'finish_boundary_s': boundary_s,
                'flags': race.get('flags'), 'class_position': position, 'observed_class_position': observed_position,
                'position_status': position_evidence,
                'position_source': ('SCORING_PROGRESS_CHECKED' if position else 'UNCONFIRMED') if race.get('game') == 'iracing' else race.get('position_source'),
                'time_remaining_s': 0 if state == 5 else race.get('time_remaining_s'), 'pace_s': own_pace,
                'pace_samples': len(self.paces.get(own['idx'], [])) if own else 0,
                'ahead': neighbor(-1), 'behind': neighbor(1),
                'other_class_traffic': sorted(traffic, key=lambda c: c['gap_estimate_s']),
                'traffic_status': traffic_summary['status'], 'traffic_reason': traffic_summary['reason'],
                'speech_window_s': snapshot.get('speech_window_s'), 'speech_learned_laps': snapshot.get('speech_learned_laps', 0),
                'class_cars': class_cars,
                'remaining_laps': round(remaining, 2) if remaining is not None else None, 'finish_method': method,
                'race_fraction': round(fraction, 3) if fraction is not None else None,
                'fuel_l': fuel, 'fuel_l_per_lap': use, 'fuel_observed_laps': fuel_laps,
                'fuel_profile_laps': profile[2] if profile else 0,
                'fuel_remaining_lap_l': round(profile[0] * use, 4) if profile else None,
                'fuel_expected_l_per_lap': round(expected, 4) if expected else None,
                'fuel_plan_basis': basis,
                'fuel_quantity_status': quantity,
                'fuel_sample_time': sample_time,
                'fuel_revision': self.fuel_revision,
                'fuel_configured_l': self._fuel_setting(snapshot),
                'fuel_recommended_l': setting,
                'fuel_extension_risk': extension_risk,
                'fuel_reserve_deficit_l': deficit,
                'pit_entry_in_s': round(entry_in, 2) if entry_in is not None else None,
                'pit_entry_passed': passed,
                'fuel_entry_room_l': round(room, 3) if room is not None else None,
                'fuel_laps': round(available, 2) if available is not None else None,
                'reserve_laps': reserve_laps, 'fuel_to_add_l': round(add, 2) if add is not None else None,
                'fuel_finish_shortfall_l': (round(shortage, 2) or shortage) if shortage is not None else None,
                'fuel_no_stop_longer': bool(extra),
                'fuel_no_stop_laps': round(remaining + extra, 2) if remaining is not None else None,
                'fuel_spare_l': round(spare, 2),
                'fuel_reserve_l': round(reserve_laps * use, 2) if use else None,
                'fuel_target_l_per_lap': round(target_use, 3) if target_use is not None else None,
                'fuel_save_mode': fuel_save_mode, 'fuel_save_target_l_per_lap': round(save_target, 3) if save_target is not None else None,
                'fuel_goal_distance_laps': round(saving_distance, 2) if saving_distance is not None else None,
                'fuel_goal_required_l': goal_need,
                'fuel_goal_save_pct': (round(goal_saving, 1) or goal_saving) if goal_saving is not None else None,
                'fuel_save_pct': round(saving, 1) if saving is not None else None, 'fuel_save_feasible': savable,
                'tank_capacity_l': capacity, 'multiple_stops_needed': add is not None and capacity is not None and add > capacity,
                'stops_needed': stops, 'fuel_run_dry': run_dry, 'fuel_next_stop_l': round(fill, 2) if fill is not None else None,
                'fuel_next_stop_longer_l': round(fill_longer, 2) if fill_longer is not None else None,
                'fuel_next_stop_shorter_l': round(fill_shorter, 2) if fill_shorter is not None else None,
                'fuel_recommended_longer_l': alternative(fill_longer),
                'fuel_recommended_shorter_l': alternative(fill_shorter),
                'fuel_longer_full': bool(fill_longer and room is not None and fill_longer >= room-1e-9),
                'fuel_shorter_full': bool(fill_shorter and room is not None and fill_shorter >= room-1e-9),
                'finish_laps_to_go': math.ceil(remaining - 1e-9) if remaining is not None else None,
                'finish_crossing_lap': finish_crossing,
                'finish_estimate_basis': ('FIELD_TIMING' if finish and finish.get('field_cars') else method),
                'finish_field_cars': finish.get('field_cars', 0) if finish else 0,
                'finish_leader_idx': finish.get('leader_idx', leader.get('idx') if leader else None) if finish else None,
                'finish_clock_basis': clock_basis if finish else None,
                'finish_pace_s': round(stop_pace, 3) if finish and stop_pace else None,
                'finish_pit_loss_source': (finish and (finish.get('leader_stop_source') or
                    ('GT3_ESTIMATE' if sprint_estimate and priced_stop else
                     'TYPICAL_STOP' if transit_typical and priced_stop else
                     'TRANSIT_ONLY' if not pit_loss_s and (transit_only_s or finish.get('field_cars') and field_loss)
                     and priced_stop else None))),
                # The seconds are then what is left of a stop in progress; the source above is about ours.
                'finish_leader_in_pit': bool(finish and finish.get('leader_in_pit') and finish['leader_stop_s'] is not None),
                'finish_total_laps': finish['total_laps'] if finish else None,
                'finish_may_extend': bool(finish and finish['may_extend']), 'finish_may_shorten': bool(finish and finish['may_shorten']),
                'finish_leader_margin_s': finish['leader_margin_s'] if finish else None,
                'finish_own_margin_s': finish['own_margin_s'] if finish else None,
                'finish_leader_stop_s': finish['leader_stop_s'] if finish else None,
                'finish_own_stop_s': finish['own_stop_s'] if finish else None,
                'fuel_next_stop_full': full,
                'pit_loss_s': pit_loss_s, 'rejoin_class_position_estimate': rejoin, 'rejoin_close': rejoin_close,
                'own_stint_laps': self.stint(own)[0] if own else None, 'own_stops': self.stint(own)[1] if own else None,
                'estimate_notice': '간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.'}

    @staticmethod
    def _pit_fuel_litres(view, snapshot):
        # The configured reserve is already included. A possible extra lap is
        # shown separately; it must not silently add another full lap of fuel.
        if (view.get('fuel_quantity_status', 'CURRENT') != 'CURRENT' or view.get('finish_provisional')
                or snapshot.get('on_pit_road') is True or snapshot.get('is_replay') is True
                or snapshot.get('on_track') is False or snapshot.get('track_surface') in (-1, 0, 1)):
            return None
        amount = positive(view.get('fuel_next_stop_l'))
        full = view.get('fuel_next_stop_full')
        target = positive(view.get('fuel_recommended_l'))
        if (target == 1 and not full and view.get('fuel_next_stop_l') == 0
                and view.get('fuel_quantity_status') == 'CURRENT'):
            # A sub-centilitre remainder can display as 0.00 after rounding.
            amount = 0.
        if (target and target.is_integer() and amount is not None and
                (full and positive(view.get('tank_capacity_l')) and target == whole_litres(view['tank_capacity_l'])
                 or not full and amount <= target < amount + 1.01)):
            target = int(target)
        else:
            target = whole_litres((positive(view.get('tank_capacity_l')) if full else None) or amount) if amount else None
        if full or target is None:
            return target
        capacity, fuel = positive(view.get('tank_capacity_l')), numeric(snapshot.get('fuel_l'))
        if capacity is not None and fuel is not None:
            room = max(0, capacity-fuel)
            if view.get('fuel_l') == fuel and view.get('pit_entry_in_s') is not None:
                room = max(room, min(capacity, positive(view.get('fuel_entry_room_l')) or 0.))
            target = min(target, whole_litres(room))
        return target

    def _short_without(self, view, fuel, extra):
        """Would the tank be far short even without the extra laps, by the figures of this moment?

        Twice what saving can cover: the use or the tank can move a little between two reports, never that far.
        """
        use, short = numeric(view.get('fuel_l_per_lap')), numeric(view.get('fuel_finish_shortfall_l'))
        if not use or use <= 0 or short is None or fuel < 0:
            return False
        before = short - use * extra
        return before > 0 and before / (fuel + before) * 100 >= 2 * self.SAVE_LIMIT_PCT

    def candidates(self, view, snapshot, context, notes=()):
        if (not view['active'] or view.get('finish_state_pending')
                or snapshot.get('session_state') == 5 and view.get('state') == 4):
            return []
        reports = []
        def add(key, role, text=None, priority=1, token=None, cooldown=180, short_text=None, speech_key=None, phrase=None, also=(), precision=None, phrase_index=None):
            # The wording only advances after a delivery, so repeated polls select the same clip.
            seed = self.spoken.get(key, 0) if phrase_index is None else phrase_index
            if precision:
                from precision_audio import wording
                approved_role, spoken = wording(precision)
                assert approved_role == role
                speech = dict(speech_key=None, spoken_text=spoken, speech_text=spoken, prepared_only=True)
                text = text or spoken
            elif phrase:
                # Further whole sentences ('also') follow in the same call, each from its own clip.
                sentences = [radio_phrases.build(name, seed, **values)['text'] for name, values in (phrase, *also)]
                spoken = ' '.join(sentences)
                speech = {'speech_key': None, 'spoken_text': spoken, 'speech_text': spoken}
                speech['speech_specs'] = [('phrase', name, dict(values)) for name, values in (phrase, *also)]
                speech['part_categories'] = [category('brief:rejoin') if name == 'pit_rejoin' else
                                             category('pit_fuel_plan') if name in ('pit_fuel_add', 'pit_fuel_full') else category(key)
                                             for name, _ in (phrase, *also)]
                if len(sentences) > 1:
                    speech['speech_parts'] = sentences
                text = text or spoken
            else:
                speech = speech_fields(speech_key or key, seed)
                text = text or speech['spoken_text']
            reports.append({'key': key, 'engineer': role, 'text': text, 'priority': priority,
                            'decision_id': uuid.uuid4().hex,
                            'decision_owner': (self.decision_owner, self.run_id, self.race.get('game'), self.position_epoch),
                            'token': token or key, 'cooldown': cooldown, 'short_text': short_text, **speech})
        available = view['fuel_laps']
        shortfall = view.get('fuel_finish_shortfall_l') or 0
        short = shortfall > .1
        borderline = (view.get('fuel_evidence') or {}).get('verdict') == 'BORDERLINE'
        pct, lap = numeric(snapshot.get('distance_pct')), snapshot.get('lap_number')
        # Do not issue a new call past the entry. General strategy that
        # is already playing can finish while its underlying facts hold.
        call = (_FuelCall(None) if view.get('pit_entry_passed') or self._passed_entry(snapshot)
                else self.fuel_call(view, snapshot, context.get('fuel_feedback') or ()))
        notices = self.fuel_notices(view, call)
        save_percent = call.save_pct
        if save_percent is not None and (audio_ready := context.get('finish_save_audio_ready')):
            if not audio_ready(save_percent):
                save_percent = None
        # The full-tank setting is a maximum addition; the simulator stops at tank
        # capacity. A partial last stop is an addition, never a tank-total target.
        litres = self._pit_fuel_litres(view, snapshot)
        prepared_fuel = context.get('prepared_fuel', False)
        setting = self._fuel_setting(snapshot)
        eta = numeric(view.get('pit_entry_in_s'))
        live_fuel = view.get('fuel_quantity_status') == 'CURRENT' and numeric(snapshot.get('session_time')) is not None
        if live_fuel and (eta is not None and eta < 6
                         or int(snapshot.get('session_flags') or 0) & 0xC119):
            # Wait through the pit rotation, never withhold the box instruction.
            litres = None
        observed = self.fuel_observation
        if (litres and prepared_fuel and live_fuel and view.get('finish_method') == 'TIMED_ESTIMATE'
                and (not observed or observed[0] != self._plan_key(view, snapshot) or observed[2]-observed[1] < 3
                     or not 0 <= snapshot['session_time'] - observed[2] < 1.6)):
            litres = None
        fuel_phrase = 'pit_fuel_full' if view.get('fuel_next_stop_full') else 'pit_fuel_add'
        fuel_plan = {'fuel_plan_stop': (view.get('own_stops'), self.fuel_plan_stop),
                     'fuel_plan_full': bool(view.get('fuel_next_stop_full'))}
        fuel_part = [(fuel_phrase, {'liters': litres})] if litres and litres >= 1 else []
        def bind_fuel(report, amount, *, notice=None):
            if (view.get('fuel_quantity_status') is not None and numeric(snapshot.get('fuel_l')) is not None
                    and numeric(snapshot.get('session_time')) is not None and snapshot.get('session_state') == 4):
                report['fuel_guard'] = dict(at=snapshot['session_time'], lap=lap, stop=self.fuel_plan_stop,
                    entry_pct=None if notice else self._pit_entry(),
                    revision=self.fuel_revision, approach_revision=self.fuel_approach_revision,
                    fuel=snapshot['fuel_l'], litres=amount, setting=setting, own_stops=view.get('own_stops'),
                    entry_at=snapshot['session_time']+eta if eta is not None else None,
                    full=view.get('fuel_next_stop_full'), endpoint=view.get('finish_crossing_lap'),
                    reserve=view.get('reserve_laps'), call=call.reason, save_pct=call.save_pct)
                if notice:
                    guard = report['fuel_guard']
                    guard['notice'] = notice
                    if notice in notices:
                        guard['detail'] = notices[notice]
                    if notice == 'tyre_plan' or notices.get(notice, '').startswith('REJOIN:'):
                        guard['wheels'] = wheel_order(snapshot)
        # Fuel is only talked about when it asks for a decision, and never while the car is being fuelled.
        if call.past_line is not None:
            past_line = call.past_line
            if save_percent is not None:
                from race_call_audio import CALLS as race_calls
                key = f'finish_save_{save_percent}'
                words = race_calls[key][2]
                deficit = view['fuel_finish_shortfall_l']
                basis = '무정차 완주' if view.get('fuel_no_stop_longer') else '완주'
                add('fuel_short', 'strategy', f'{basis}까지 예상 부족분 {deficit:.2f}리터. {words}',
                    2, token=key, cooldown=1800)
                reports[-1].update(speech_key=None, speech_text=words, spoken_text=words,
                                   finish_save_pct=save_percent, race_short_text=race_calls[key][3], prepared_only=True)
            elif call.reason == 'BOX':
                late = (pct is not None and pct >= .75 or lap is not None
                        and self.reported.get('fuel_critical', {}).get('token') == f'{lap}:True')
                # A fixed three-quarter mark can be in the middle of a bend.
                # Prefer a learned straight just before it, keeping exactly
                # one late token. Never delay an urgent box instruction.
                if (not late and prepared_fuel and live_fuel and fuel_part and pct is not None and pct >= .55
                        and eta is not None and 10 <= eta <= 40
                        and (numeric(snapshot.get('brief_workload_in_s')) or 0.) >= 4.5
                        and report_window(snapshot, brief=True)):
                    late = True
                previous = self.reported.get('pit_fuel_plan')
                if (not late and prepared_fuel and live_fuel and previous and previous.get('heard')
                        and previous.get('fuel_plan_stop') == fuel_plan['fuel_plan_stop']
                        and previous.get('fuel_plan_full') == fuel_plan['fuel_plan_full']
                        and previous.get('token') == str(litres)):
                    # The driver already heard this exact quantity. Keep the
                    # box instruction and the late confirmation independent.
                    fuel_part = []
                # Said so that it cannot be taken for "pit now" at the start of the lap.
                add('fuel_critical', 'strategy', f'현재 소비량 기준 연료가 약 {available:.1f}랩분 남았습니다. 이번 랩에 피트로 들어오세요.', 3,
                    token=f'{lap}:{late}', cooldown=3600, phrase=('box_now' if late else 'box_end_of_lap', {}), also=fuel_part)
                bind_fuel(reports[-1], litres if fuel_part else None)
                if prepared_fuel:
                    reports[-1]['prepared_only'] = True
                if fuel_part:
                    reports[-1]['text'] += f' 급유 설정은 추가 {litres}리터입니다.' + (' 탱크 한도까지 채우는 최대 설정입니다.' if view.get('fuel_next_stop_full') else '')
                    reports[-1]['fuel_plan_token'] = str(litres)
                    reports[-1].update(fuel_plan)
                    reports[-1]['prepared_only'] = True
            elif call.reason == 'BORDERLINE':
                add('fuel_short', 'strategy', priority=2, token='fuel_borderline', cooldown=600,
                    precision='fuel_borderline')
            elif call.reason.startswith('SHORT'):
                # Close enough to the finish that lifting could replace a stop: worth one call per stint.
                if call.reason == 'SHORT':
                    # The no-stop deficit covers a different distance from
                    # the service order. Only the latter is a fill quantity.
                    add('fuel_short', 'strategy', fuel_advice(view, brief=True), 2, cooldown=1800,
                        short_text='무정차 완주 연료가 부족합니다. 급유 계획을 확인하세요.')
                else:
                    add('fuel_short', 'strategy', fuel_advice(view, brief=True), 2, cooldown=1800,
                        short_text=f'완주 연료 약 {view["fuel_finish_shortfall_l"]:.1f}리터 부족합니다.',
                        phrase=('fuel_short_by', {'short': math.ceil(view['fuel_finish_shortfall_l'])}))
            if short and save_percent is None and not borderline:
                # A stop is needed: count it down from the measured fuel, then check what will go in.
                if 'pit_soon' in notices:
                    add('pit_soon', 'strategy', priority=2, cooldown=900, phrase=('pit_soon', {}))
                elif 'pit_two' in notices:
                    # Where the stop puts the car, when the driver entered his pit loss.
                    rejoin = view.get('rejoin_class_position_estimate')
                    # A stop any sooner would not reach the finish on one tank: that is the thing to know.
                    add('pit_two', 'strategy', priority=2, cooldown=900, phrase=('pit_two', {}),
                        also=[('pit_run_dry', {})] if view.get('fuel_run_dry') else [('pit_rejoin', {'pos': rejoin})] if rejoin else ())
                # Full-tank litres are the maximum setting; partial stops use the measured addition.
                # Speak one number, including the driver's configured reserve.
                if (available <= 2.5 and fuel_part and not (
                        prepared_fuel and live_fuel and past_line >= self.BOX_MARGIN_LAPS + 1
                        and pct is not None and pct > .94)):
                    add('pit_fuel_plan', 'strategy', priority=2, cooldown=900, token=str(litres), phrase=(fuel_phrase, {'liters': litres}))
                    reports[-1].update(fuel_plan)
                    reports[-1]['prepared_only'] = True
                    bind_fuel(reports[-1], litres)
                    if prepared_fuel:
                        if setting is not None:
                            action = f'가득 채우려면 최대 {litres}리터로 설정하세요.' if fuel_plan['fuel_plan_full'] else f'권장 추가 급유량은 {litres}리터입니다.'
                            reports[-1]['text'] = f'현재 급유 설정은 {setting:g}리터입니다. {action}'
                        if self._final_fuel_update(view, snapshot, litres, past_line):
                            reports[-1]['fuel_final_update'] = True
                # From here one stop reaches the flag: the stop can now be timed freely.
                if 'pit_window' in notices:
                    add('pit_window', 'strategy', priority=1, cooldown=7200, phrase=('pit_window_open', {}))
                # The tyre plan for this stop, from measured stops (live_pit.tyre_advice); its own call after the countdown.
                if 'tyre_plan' in notices:
                    plan = [(key, values) for key, values in view['tyre_parts']]
                    add('tyre_plan', 'strategy', priority=2, cooldown=900, token=str(view.get('tyre_decision')), phrase=plan[0], also=plan[1:])
                planned, flags = numeric(snapshot.get('pit_sv_fuel')), numeric(snapshot.get('pit_sv_flags'))
                needed = view.get('fuel_next_stop_l')
                if (not prepared_fuel and available <= 2.5 and litres and planned is not None and planned >= 0.
                        and flags is not None and flags >= 0 and flags.is_integer() and needed is not None):
                    planned = planned if int(flags) & 0x10 else 0.
                    if needed - planned > 1:
                        # A full tank is one fact; its litres shrink as fuel burns and must not restart the call.
                        full = view.get('fuel_next_stop_full')
                        add('pit_fuel_check', 'strategy', priority=2, cooldown=1800, token=f'{round(planned)}:{"full" if full else round(needed)}',
                            phrase=('pit_fuel_full', {'liters': planned}) if full else ('pit_fuel_low', {'liters': planned, 'need': needed}))
                        bind_fuel(reports[-1], litres)
        elif call.reason:
            # Keep the box threshold. A marginal miss is a reason to check
            # fuel, never a guarantee of reaching the line or a box order.
            if call.reason == 'SMALL_DEFICIT':
                add('fuel_short', 'strategy', fuel_advice(view, brief=True), 1,
                    token='fuel_borderline', cooldown=3600, precision='fuel_borderline')
            else:
                add('fuel_reserve', 'strategy', '현재 소비량으로 완주는 예상되지만 안전 여유분이 부족합니다. ' + fuel_advice(view, brief=True), 1, cooldown=3600)
        for report in reports:
            if report['key'] in ('fuel_short', 'fuel_reserve') or report['key'] in notices:
                bind_fuel(report, None, notice=report['key'])
        if ENERGY_CALLS_ENABLED and view.get('game') == 'lmu' and not snapshot.get('on_pit_road'):
            self._energy_calls(view, add)
        # Flag announcements belong to the cached spotter radio only.
        for side, label in [('behind', '뒤차'), ('ahead', '앞차')]:
            car = view.get(side)
            if not car or car.get('on_pit_road') or car.get('track_surface') in (-1, 0):
                continue
            gap, advantage = car['gap_estimate_s'], car['pace_advantage_s']
            trend, change = car.get('gap_trend'), car.get('gap_change_s_per_lap')
            # Only a shrinking gap is reported: catching the car ahead, or being caught from behind.
            closing = rival_closing(car)
            if (closing and gap < 5 and advantage is not None and advantage > .3 and side == 'behind'
                    and view['pace_samples'] >= 3 and car['pace_samples'] >= 3):
                add('approach', 'race', f'같은 클래스 뒤차가 최근 {car["pace_samples"]}랩 기준 랩당 {advantage:.1f}초 빠릅니다. 거리 환산 간격은 약 {gap:.1f}초입니다.', 1, token=str(car['idx']),
                    short_text=f'같은 클래스 뒤차 페이스가 약 {advantage:.1f}초 빠릅니다.')
                reports[-1].update(rival_notice=(car['idx'], side), rival_observation_lap=car.get('trend_lap'))
            elif closing and gap < 8:
                short = f'같은 클래스 {label} 간격이 랩당 약 {abs(change):.1f}초씩 줄고 있습니다.'
                add(f'battle_{side}', 'race', short + f' 같은 위치에서 {car["gap_observations"]}회 관측한 추정입니다. 출발선 기준 간격 약 {car["gap_at_line_s"]:.1f}초입니다.',
                    token=f'{car["idx"]}:{trend}', cooldown=120, short_text=short,
                    phrase=(f'gap_{side}_closing', {'gap': car['gap_at_line_s']}))
                reports[-1].update(rival_notice=(car['idx'], side), rival_observation_lap=car.get('trend_lap'))
            if any(e['idx'] == car['idx'] and 0 <= snapshot['session_time'] - e['at'] <= 20 for e in self.pit_events):
                add(f'pit_{side}', 'race', f'같은 클래스 {label}의 피트 진입이 감지됐습니다.', 1, token=str(car['idx']))
        for car in view.get('other_class_traffic', []) if snapshot.get('on_pit_road') is False else ():
            if car.get('faster_class') and (car['side'] == 'ahead' or context.get('class_approach_enabled')):
                continue
            if (car['side'] == 'behind' and context.get('blue_enabled', True)
                    and int(numeric(snapshot.get('session_flags')) or 0) & 0x20):
                continue
            label = '앞' if car['side'] == 'ahead' else '뒤'
            text = f'다른 클래스 차량이 {label}에 있습니다.'
            if rival_gap_current(car):
                text += f' 거리 환산 약 {car["gap_estimate_s"]:.1f}초입니다.'
            add('class_traffic', 'race', text, token=f"{car['idx']}:{car['side']}", cooldown=120,
                short_text=f'다른 클래스 차량이 {label}에 있습니다.', speech_key='class_traffic_' + car['side'])
            reports[-1]['class_notice'] = (car['idx'], car['side'])
            reports[-1]['blue_enabled'] = context.get('blue_enabled', True)
            reports[-1]['class_approach_enabled'] = context.get('class_approach_enabled', False)
        # The counted race distance tipped by a lap and stayed there: late in the race that changes the fuel.
        total, now = view.get('finish_total_laps'), snapshot['session_time']
        if total is None:
            self.finish_seen = None
        elif pending_refill(view):
            # Time spent waiting for pit-exit timing cannot confirm an extra lap.
            if self.finish_seen:
                self.finish_seen.update(since=now, due=None)
        else:
            if self.finish_seen is None:
                self.finish_seen = {'said': total, 'now': total, 'since': now}
            seen = self.finish_seen
            # Judged while the shorter distance still stands: measured, clearly beyond saving, so a stop comes
            # anyway. Bound to this stint and its fuel; anything unknown or borderline keeps the warning.
            saving, fuel = numeric(view.get('fuel_save_pct')), numeric(snapshot.get('fuel_l'))
            beyond = saving is not None and saving >= self.SAVE_LIMIT_PCT + 1
            if snapshot.get('on_pit_road') is not False:
                seen['due'] = None
            elif total <= seen['said']:
                seen['due'] = (self.fuel_plan_stop, fuel) if beyond and fuel is not None else None
            due = seen.get('due')
            due = bool(due and beyond and fuel is not None and due[0] == self.fuel_plan_stop and fuel <= due[1] + .1
                       and self._short_without(view, fuel, total - seen['said']))
            if total != seen['now']:
                seen.update(now=total, since=now)
            left = numeric(view.get('remaining_laps'))
            # Only a lap more that leaves the tank short is news; a lap less needs nothing from the driver.
            if (snapshot.get('on_pit_road') is False and total > seen['said']
                    and now - seen['since'] >= 20 and left is not None and left <= 12
                    and (view.get('fuel_finish_shortfall_l') or 0) > .1):
                if not due:
                    add('finish_laps', 'strategy', priority=2, cooldown=60, token=str(total), phrase=('finish_laps_more', {}))
                elif total == seen['said'] + 1:
                    from radio_audio import ONE_LAP_MORE
                    add('finish_laps', 'strategy', f'{ONE_LAP_MORE} 급유 계획에 반영했습니다.', token=str(total), cooldown=60)
                    reports[-1].update(speech_key=None, speech_text=ONE_LAP_MORE, spoken_text=ONE_LAP_MORE, prepared_only=True)
                else:
                    seen['said'] = total  # The stop carries it, and no recording says how many laps.
        fraction, flags = view.get('race_fraction'), int(numeric(snapshot.get('session_flags')) or 0)
        if fraction is not None and .5 <= fraction < .58 and view.get('class_position'):
            add('halfway', 'race', cooldown=36000, phrase=('halfway', {'pos': view['class_position']}))
        if flags & 0x2 and not flags & 0x1 and self._own_final_lap(view, snapshot):
            def close(side):
                car = view.get(side) or {}
                if self.leader_white_lap is not None and (
                        car.get('rival_position_fresh') is not True or car.get('on_pit_road') is not False
                        or car.get('track_surface') not in (1, 2, 3)):
                    return False
                gap = numeric(car.get('gap_estimate_s'))
                return gap is not None and 0 <= gap < 1.5
            add('last_lap', 'race', priority=2, cooldown=36000,
                phrase=('last_lap_defend' if close('behind') else 'last_lap_attack' if close('ahead') else 'last_lap', {}))
        feedback = [f for f in context.get('fuel_feedback', []) if f.get('target_l') is not None
                    and f.get('mode') == view.get('fuel_save_mode') and f.get('mode') != 'off'
                    and (f.get('mode') != 'reserve' or f.get('reserve_laps') == view.get('reserve_laps'))]
        if feedback and 0 <= snapshot['session_time'] - feedback[-1]['at'] <= 30:
            last = feedback[-1]
            # Use the logged millilitre resolution for every 30 mL decision.
            error = round(last['use_l'] - last['target_l'], 3)
            held = (len(feedback) >= 3 and all(b['lap'] == a['lap'] + 1 for a, b in zip(feedback, feedback[1:]))
                    and all(round(f['use_l'] - f['target_l'], 3) <= .03 for f in feedback[-3:]))
            text = (f'최근 3개 깨끗한 랩은 각 랩의 연료 절약 목표를 유지했습니다.' if held else
                    f'방금 깨끗한 랩은 연료 {last["use_l"]:.2f}리터 사용. 시작 때 목표보다 {abs(error):.2f}리터 {"더" if error > .03 else "덜" if error < -.03 else "비슷하게"} 썼습니다.')
            add('fuel_feedback', 'strategy', text, token=f'{last["lap"]}:{last["mode"]}', cooldown=30,
                short_text='최근 3랩 연료 절약 목표 유지.' if held else f'방금 랩 연료 {last["use_l"]:.2f}리터. 목표 {last["target_l"]:.2f}리터.',
                speech_key='fuel_save_held' if held else None,
                phrase=None if held else ('fuel_lap', {'fuel': last['use_l'], 'target': last['target_l']}))
            # Keep the lap token for delivery. Compare the spoken numbers across wording variants.
            reserve = last.get('reserve_laps') if last['mode'] == 'reserve' else None
            result = 'held' if held else 'over' if error > .03 else 'under' if error < -.03 else 'near'
            reports[-1]['fuel_comparison'] = {
                'advice': (last['mode'], reserve, radio_phrases.FORMATS['target'](last['target_l']),
                           result, None if held else radio_phrases.FORMATS['fuel'](last['use_l'])),
                'stop': fuel_plan['fuel_plan_stop'],
                'excess': error if result == 'over' else 0,
                'shortfall': view.get('fuel_finish_shortfall_l') or 0,
            }
        # Repeated feelings are reminders, not a telemetry diagnosis. Separate laps
        # are required; an old AI response never becomes measured evidence.
        run_id = (context.get('snapshot') or {}).get('run_id')
        relevant = [n for n in notes if run_id and n.get('source') != 'AUTO_REPORT'
                    and ((n.get('context') or {}).get('snapshot') or {}).get('run_id') == run_id]
        for feeling, label in [('UNDERSTEER', '앞이 밀리는 느낌'), ('OVERSTEER', '뒤가 불안한 느낌'), ('BRAKING', '제동 불안')]:
            matching = [n for n in relevant if feeling in n.get('feelings', [])]
            if len(matching) < 2:
                continue
            latest = matching[0]['context']['snapshot']
            pct = numeric(latest.get('distance_pct'))
            now_pct = numeric(snapshot.get('distance_pct'))
            laps = {n['context']['snapshot'].get('lap_number') for n in matching
                    if pct is not None and abs((numeric(n['context']['snapshot'].get('distance_pct')) or -10) - pct) < .01}
            if (len(laps - {None}) >= 2 and pct is not None and now_pct is not None
                    and snapshot.get('lap_number') == latest.get('lap_number') and .015 <= now_pct - pct <= .06):
                # Name the one input to change. The driver's own words say whether it was entry or exit.
                said = matching[0].get('text') or ''
                phase = '_entry' if re.search(r'진입|들어갈|제동|브레이크', said) else '_exit' if re.search(r'탈출|나갈|나올|가속', said) else ''
                call = f'coach_{feeling.lower()}{phase}'
                add('coach_reminder', 'coach', priority=1, token=f'{feeling}:{round(pct, 2)}', cooldown=300,
                    speech_key=call if call in CALLS else 'coach_' + feeling.lower())
                break
        plan = view.get('race_plan') or {}
        stamp, now = numeric(plan.get('evaluated_at')), numeric(snapshot.get('session_time'))
        if stamp is not None and now is not None and 0<=now-stamp<2:
            reports = [r for r in reports if r['key'] not in plan.get('superseded',())]
        return sorted(reports, key=lambda r: -r['priority'])

    def _own_final_lap(self, view, snapshot):
        """A global iRacing white is the leader's final lap, not every driver's."""
        if snapshot.get('session_state') not in (4, 5):
            return False
        game = view.get('game') or self.race.get('game')
        # LMU maps white only from its native player max-laps/completed/finish state.
        if game == 'lmu':
            return True
        if game != 'iracing':
            return False
        completed = numeric(snapshot.get('lap_completed'))
        if completed is None or completed < 0 or not completed.is_integer():
            return False
        # Older exported views only carried the timed-race endpoint.
        crossing = numeric(view.get('finish_crossing_lap', view.get('finish_total_laps')))
        if crossing is not None and crossing <= completed:
            return False
        if self.leader_white_lap is not None:
            now = numeric(snapshot.get('session_time'))
            if (completed != self.leader_white_lap + 1 or self.leader_crossed_at is None
                    or now is None or now - self.leader_crossed_at < LAP_CALL_START_S
                    or snapshot.get('car_left_right') != 1 or snapshot.get('on_pit_road') is not False
                    or snapshot.get('on_track') is not True or snapshot.get('is_replay') is not False):
                return False
        if numeric(snapshot.get('position')) == 1:
            return True
        return crossing == completed + 1 and not view.get('finish_may_extend')

    @staticmethod
    def _energy_calls(view, add):
        """LMU virtual energy, said like fuel: only from measured laps (live_energy.EnergyWatch)."""
        pct, laps, per_lap = view.get('energy_pct'), view.get('energy_laps'), view.get('energy_pct_per_lap')
        if numeric(view.get('energy_planning_laps')) is not None:
            laps, per_lap = view['energy_planning_laps'], view['energy_planning_pct_per_lap']
        if pct is None or laps is None or not per_lap:
            return
        stint, target = view.get('energy_stint', 0), view.get('energy_target_pct_per_lap')
        short = (view.get('energy_planning_shortfall_pct',view.get('energy_finish_shortfall_pct')) or 0) > .1
        evidence = view.get('energy_evidence') or {}
        once = 36000     # once per stint: the token carries the stint
        if laps < 1:
            add('ve_critical', 'strategy', priority=3, token=str(stint), cooldown=once, phrase=('ve_critical', {}))
        elif laps <= 4 and short:
            left = math.floor(laps)
            add('ve_laps_left', 'strategy', priority=2, token=f'{stint}:{left}', cooldown=once,
                phrase=('ve_laps_left', {'laps': left}))
        if view.get('energy_limits_stint') and short:
            add('ve_limits_stint', 'strategy', priority=2, token=str(stint), cooldown=once, phrase=('ve_limits_stint', {}))
        if pct <= 50 and laps >= 1 and short:
            # Only when energy decides the race: in a sprint with energy to spare it was a riddle.
            add('ve_half', 'strategy', token=str(stint), cooldown=once, phrase=('ve_half', {}))
        if short and evidence.get('verdict') == 'BORDERLINE' and laps >= 1:
            add('ve_save', 'strategy', priority=2, token=f'borderline:{stint}', cooldown=once,
                precision='energy_borderline')
        elif short and target:
            # A cut within what lifting can do saves the stop; more than that needs one.
            if target >= per_lap * .9:
                add('ve_save', 'strategy', priority=2, cooldown=600, token=str(stint),
                    phrase=('ve_save', {}), also=[('ve_target', {'ve_target': target})])
            elif evidence.get('verdict') != 'BORDERLINE':
                add('ve_need_stop', 'strategy', priority=2, token=str(stint), cooldown=once,
                    phrase=('ve_need_stop', {}), phrase_index=1)
        elif not short and view.get('remaining_laps') is not None and not view.get('finish_may_extend'):
            fraction = view.get('race_fraction')
            if fraction is not None and .5 <= fraction < .6:
                add('ve_finish_ok', 'strategy', cooldown=once, token='finish', phrase=('ve_finish_ok', {}))
            left_s = numeric(view.get('time_remaining_s'))
            spare = pct - (view.get('remaining_laps') or 0) * per_lap
            if left_s is not None and 0 < left_s <= 900 and spare >= per_lap:
                add('ve_spare', 'strategy', cooldown=once, token='spare', phrase=('ve_spare', {}))
        last, counted = view.get('energy_last_lap_pct'), view.get('energy_laps_counted') or 0
        if target and last is not None and counted % 3 == 0:
            add('ve_lap', 'strategy', cooldown=600, token=str(counted),
                phrase=('ve_lap', {'ve': last}), also=[('ve_target', {'ve_target': target})])

    @staticmethod
    def _repeat_fuel_feedback(current, previous):
        if not current or not previous or current['advice'] != previous['advice']:
            return False
        stops, entry = current['stop']
        prior_stops, prior_entry = previous['stop']
        if entry != prior_entry or (stops is not None and prior_stops is not None and stops > prior_stops):
            return False
        # A worsening miss or finish shortage can be hidden by the spoken tenths.
        return (current['excess'] <= previous['excess']
                and current['shortfall'] <= max(.1, previous['shortfall']))

    def select(self, candidates, snapshot, level, cached_audio=False, *, fit_audio=False):
        now = snapshot['session_time']
        if level == 'off':
            return None
        # Normal reports wait for low workload; urgent status can bypass this gate.
        for report in candidates:
            if now - self.last_report < (5 if report['priority'] == 3 else 20):
                continue
            if level == 'important' and report['priority'] < 2:
                continue
            if fit_audio and not information_fits(snapshot, report_speech_budget(report), brief=cached_audio):
                continue
            if cached_audio:
                if report['priority'] < 3 and not report_window(snapshot, report.get('spoken_text') or report['text'], brief=True):
                    continue
            elif report['priority'] < 3 and not report_window(snapshot, report['text']):
                if report.get('short_text') and report_window(snapshot, report['short_text'], brief=True):
                    report = {**report, 'text': report['short_text']}
                else:
                    continue
            last = self.reported.get(self._history_key(report))
            if report['key'] == 'fuel_short' and last and last.get('stop') != self.fuel_plan_stop:
                last = None
            if (report['key'] == 'fuel_feedback' and report['priority'] == 1
                    and self._repeat_fuel_feedback(report.get('fuel_comparison'), self.last_heard_fuel)):
                continue
            if report['key'] == 'pit_fuel_plan' and last:
                stops, entry = report.get('fuel_plan_stop', (None, None))
                previous, prior_entry = last.get('fuel_plan_stop', (None, None))
                # Missing standings alone do not indicate another pit stop.
                new_stop = (entry != prior_entry or
                            (stops is not None and previous is not None and stops > previous))
                if not new_stop and report.get('fuel_plan_full') == last.get('fuel_plan_full'):
                    # Compare only with a delivered number; suppressed polls never move it.
                    if (abs(int(report['token']) - int(last['token'])) <= 1
                            or now - last['at'] < self.FUEL_PLAN_CHANGE_S and not report.get('fuel_final_update')):
                        continue
                else:
                    last = None  # A new stop or full/partial instruction has its own baseline.
            if (last and report.get('finish_save_pct') and last.get('finish_save_pct')
                    and now - last['at'] < report['cooldown'] and report['finish_save_pct'] < last['finish_save_pct'] + 3):
                continue
            if last and (now - last['at'] < report['cooldown'] and last['token'] == report['token']):
                continue
            return report
        return None

    @staticmethod
    def _history_key(report):
        key = report['key']
        if key == 'fuel_short':
            # The same caution can alternate with a definite shortage. Keep
            # each cooldown across those transitions, and compare save targets.
            return key, 'saving' if report.get('finish_save_pct') else report['token']
        return (key, report['token']) if report.get('class_notice') else key

    def delivered(self, report, session_time, *, audio_completed=False):
        self.last_report = session_time
        if report['key'] == 'finish_laps' and getattr(self, 'finish_seen', None):
            self.finish_seen['said'] = max(self.finish_seen['said'], self.finish_seen['now'])
        if (report.get('fuel_plan_token') and not report.get('fuel_audio_omitted')
                and any(name in ('pit_fuel_add', 'pit_fuel_full') for _, name, _ in report.get('speech_specs', []))):
            self.reported['pit_fuel_plan'] = {'at': session_time, 'token': report['fuel_plan_token'],
                'heard': audio_completed,
                'fuel_plan_stop': report.get('fuel_plan_stop'), 'fuel_plan_full': report.get('fuel_plan_full')}
        self.spoken[report['key']] = self.spoken.get(report['key'], 0) + 1
        self.reported[report['key']] = {'at': session_time, 'token': report['token']}
        # Text delivery advances note cooldowns but cannot replace the last heard advice.
        if audio_completed and report['key'] == 'fuel_feedback' and report.get('fuel_comparison'):
            self.last_heard_fuel = dict(report['fuel_comparison'])
        if report['key'] == 'pit_fuel_plan':
            self.reported[report['key']].update(fuel_plan_stop=report.get('fuel_plan_stop'),
                                              fuel_plan_full=report.get('fuel_plan_full'), heard=audio_completed)
            if report.get('fuel_final_update'):
                self.fuel_corrected_stop = self.fuel_plan_stop
        if report['key'] == 'fuel_short':
            self.reported['fuel_short']['stop'] = self.fuel_plan_stop
        if report.get('finish_save_pct'):
            self.reported[report['key']]['finish_save_pct'] = report['finish_save_pct']
        self.reported[self._history_key(report)] = self.reported[report['key']]


def tank_capacity(info):
    """Litres this car may carry in this session: the tank times the series' fuel limit (BoP)."""
    tank, limit = positive(info.get('DriverCarFuelMaxLtr')), positive(info.get('DriverCarMaxFuelPct'))
    return tank * limit if tank and limit and limit <= 1 else tank


def fuel_answer_guard(context, purpose='add'):
    """Capture a live numerical answer, independently of the note's recording position."""
    sample = context.get('snapshot') or {}
    view = context.get('pit_wall') or {}
    if (not context.get('connected') or not view.get('active') or not sample.get('run_id')
            or view.get('fuel_quantity_status') != 'CURRENT' or view.get('finish_provisional')
            or sample.get('fuel_recheck') or sample.get('on_pit_road') is not False
            or sample.get('on_track') is not True or sample.get('is_replay') is not False
            or sample.get('session_state') != 4 or sample.get('track_surface') not in (2, 3)
            or int(sample.get('session_flags') or 0) & 0x11 or (numeric(sample.get('tow_time_s')) or 0.) > 0
            or numeric(sample.get('session_time')) is None or numeric(sample.get('lap_number')) is None
            or numeric(sample.get('fuel_l')) is None or sample['fuel_l'] < 0
            or numeric(view.get('fuel_recommended_l')) is None or view['fuel_recommended_l'] < 0
            or view.get('fuel_revision') != sample.get('fuel_revision')):
        return None
    guard = dict(run=sample['run_id'], at=sample['session_time'], lap=sample['lap_number'],
                caution=int(sample.get('session_flags') or 0) & 0xC108,
                revision=sample.get('fuel_revision'), approach_revision=sample.get('fuel_approach_revision'),
                fuel=sample['fuel_l'], litres=view['fuel_recommended_l'], setting=RaceEngineer._fuel_setting(sample),
                endpoint=view.get('finish_crossing_lap'), full=view.get('fuel_next_stop_full'),
                may_extend=bool(view.get('finish_may_extend')), may_shorten=bool(view.get('finish_may_shorten')),
                extension_risk=view.get('fuel_extension_risk'), no_stop_longer=bool(view.get('fuel_no_stop_longer')),
                reserve=view.get('reserve_laps'), verdict=(view.get('fuel_evidence') or {}).get('verdict'),
                short=bool(positive(view.get('fuel_finish_shortfall_l'))))
    # A finish-only target may move even if the rounded addition does not.
    # The prepared local answer is rendered again on the readback route.
    if purpose == 'advice':
        shortfall = numeric(view.get('fuel_finish_shortfall_l'))
        guard.update(stops=view.get('stops_needed'), feasible=view.get('fuel_save_feasible'),
                     shortfall=f'{shortfall:.1f}' if shortfall is not None else None)
        if guard['short'] and guard['feasible']:
            target = numeric(view.get('fuel_target_l_per_lap'))
            guard['target'] = f'{target:.2f}' if target is not None else None
    elif purpose == 'saving':
        target = numeric(view.get('fuel_save_target_l_per_lap'))
        guard.update(mode=view.get('fuel_save_mode'), saving=bool(positive(view.get('fuel_goal_save_pct'))),
                     target=f'{target:.2f}' if target is not None else None)
    guard['purpose'] = purpose
    return guard


def fuel_answer_current(guard, context):
    current = fuel_answer_guard(context, (guard or {}).get('purpose', 'add'))
    return bool(current and guard and 0 <= current['at'] - guard['at'] <= 15
                and current['fuel'] <= guard['fuel'] + .05
                and all(current[k] == guard.get(k) for k in current if k not in ('at', 'fuel')))


def _zero_fill_caution(view):
    if view.get('fuel_recommended_l') == 0 and view.get('finish_may_extend'):
        if view.get('fuel_extension_risk') == 'SHORT':
            return '한 랩 늘면 연료가 부족할 수 있습니다. 피트 진입 전에 다시 확인하세요.'
        if view.get('fuel_extension_risk') == 'RESERVE':
            return '한 랩 늘면 설정한 안전 여유가 줄어들 수 있습니다.'


def _next_fill_advice(view, *, direct=False):
    # The recommended setting is rounded once, before the display fields are
    # rounded to centilitres. A maximum dial setting is not a measured fill.
    if view.get('fuel_next_stop_full'):
        text = '다음 피트에서는 가득 채우세요.'
        deficit = positive(view.get('fuel_reserve_deficit_l'))
        if deficit:
            text += f' 한 번의 급유로는 설정한 안전 여유까지 최소 {deficit:.2f}리터 부족할 전망입니다.'
        return text
    setting = numeric(view.get('fuel_recommended_l'))
    if setting is None and 'fuel_quantity_status' not in view:
        # Historical views predate the separate integer setting.
        amount = numeric(view.get('fuel_next_stop_l', view.get('fuel_to_add_l')))
        if amount is not None and amount >= 0:
            setting = float(whole_litres(amount))
    if setting is None or setting < 0 or not setting.is_integer():
        return '다음 피트 권장량은 아직 확인할 수 없습니다.'
    if setting == 0:
        caution = _zero_fill_caution(view)
        if caution:
            return '현재 예상 거리 기준 추가 급유량은 0리터입니다. ' + caution
        return '현재 계산으로는 안전 여유를 포함해도 추가 급유가 필요하지 않습니다.'
    if direct:
        return f'이번 피트에는 추가 {int(setting)}리터를 권장합니다.'
    return f'안전 여유분을 포함한 다음 피트 권장량은 추가 {setting:.1f}리터입니다.'


def fuel_advice(view, brief=False):
    shortfall = view.get('fuel_finish_shortfall_l')
    need = view.get('fuel_to_add_l')
    if view.get('fuel_quantity_status') == 'IN_PIT':
        return '피트 구간입니다. 현재 급유 설정과 실제 주유 상태를 확인하세요.'
    if view.get('fuel_quantity_status') == 'CLOSED':
        return '경기 종료 구간입니다. 다음 급유량 안내를 마칩니다.'
    if view.get('fuel_quantity_status') == 'TANK_FULL':
        return '지금은 탱크가 가득 찼습니다. 주유할 공간이 생기면 필요한 양을 다시 계산합니다.'
    if view.get('fuel_quantity_status') in ('RECHECK', 'UNAVAILABLE'):
        return '차량 위치와 경기 정보를 다시 확인하고 있습니다. 지금은 급유량을 안내할 수 없습니다.'
    if view.get('finish_provisional'):
        return '선두와 내 피트 정차에 따라 예상 완주 거리가 달라져 급유량을 다시 확인하고 있습니다.'
    if view.get('fuel_quantity_status') == 'LEARNING':
        return '소비량을 더 측정하고 있습니다. 급유량 계산을 위해 완주 랩이 더 필요합니다.'
    if need is None:
        return '완주 연료 계산에 필요한 종료 조건과 완주랩 소비량을 수집 중입니다.'
    parts = []
    evidence = view.get('fuel_evidence') or {}
    if not brief and evidence.get('consumption_range'):
        low, high = evidence['consumption_range']
        parts.append(f'최근 관측 {evidence["observed_laps"]}랩의 소비량은 랩당 {low:.2f}~{high:.2f}리터입니다. 이는 관측 범위이며 이후 소비량을 보장하지 않습니다.')
    if not brief:
        distance = numeric(no_stop_laps(view))
        if distance is not None:
            route = ('무정차 완주까지' if view.get('fuel_no_stop_longer') else
                     '급유로 대비할 완주선까지' if view.get('finish_protected_lap') else '마지막 완주 통과까지')
            parts.append(f'{route} 예상 거리는 약 {distance:.1f}랩입니다.'
                         + (' 시간제 경기는 시간 종료 뒤 마지막 랩까지 포함합니다.' if view.get('finish_method') == 'TIMED_ESTIMATE' else ''))
        leader_loss = positive(view.get('finish_leader_stop_s'))
        source = view.get('finish_pit_loss_source')
        if leader_loss and view.get('finish_leader_in_pit'):
            parts.append(f'선두가 지금 피트에 있어 남은 손실을 {leader_loss:.1f}초로 예상했습니다.')
            leader_loss = None                                    # the lines below are about our own stop
        if leader_loss and source == 'LEADER_TRANSIT':
            parts.append(f'선두의 피트 통과 손실 {leader_loss:.1f}초를 반영했습니다. 정차 시간은 아직 모릅니다.')
        elif leader_loss and source == 'LEADER_FUEL':
            parts.append(f'선두가 급유만 한다고 보고 피트 손실을 {leader_loss:.1f}초로 예상했습니다.')
        elif leader_loss and source in ('PREVIOUS_STOP', 'LEADER_RELEASE'):
            basis = '내 직전 급유 시간' if source == 'PREVIOUS_STOP' else '기본 대기 시간'
            parts.append(f'통과 손실과 {basis}을 합쳐 선두의 피트 손실을 {leader_loss:.1f}초로 예상했습니다.')
        if view.get('finish_method') == 'TIMED_ESTIMATE' and positive(view.get('fuel_recommended_l')):
            loss = positive(view.get('pit_loss_s'))
            transit = positive(view.get('pit_transit_loss_s'))
            if view.get('finish_service_boundary'):
                delta = positive(view.get('finish_service_delta_s'))
                saved = f'약 {delta:.1f}초 ' if delta else ''
                parts.append(f'급유를 줄이면 정차가 {saved}짧아져 한 랩 더 달릴 수 있습니다. 긴 쪽을 기준으로 계산했습니다.')
            if source == 'GT3_ESTIMATE':
                parts.append('급유 이력이 없어 GT3 기준으로 급유 시간을 추정했습니다.'
                             + (' 선두도 정차한다고 가정했습니다.' if view.get('finish_assumes_rival_stop') else '')
                             + (f' 피트 통과 손실 {transit:.1f}초도 반영했습니다.' if transit else ' 피트 통과 손실은 아직 모릅니다.'))
            elif view.get('finish_pit_loss_source') == 'TRANSIT_ONLY' and transit:
                parts.append(f'피트 통과 손실 {transit:.1f}초만 반영했습니다. 정차 시간은 아직 모릅니다.')
            elif (view.get('finish_pit_loss_source') == 'TYPICAL_STOP'
                    and (typical := leader_loss or positive(view.get('finish_own_stop_s')))):
                parts.append(f'이 트랙의 피트 시간을 아직 몰라 다른 트랙 기록으로 약 {typical:.0f}초를 잡았습니다.')
            elif (view.get('finish_pit_loss_source') == 'SHORTEST_STOP'
                    and (shortest := leader_loss or positive(view.get('finish_own_stop_s')))):
                parts.append(f'타이어 작업 순서를 몰라 정차를 짧은 쪽인 {shortest:.0f}초로 잡았습니다.')
            elif loss and view.get('pit_loss_source'):
                method = '직접 입력한' if view['pit_loss_source'] == 'INPUT' else '내 차의 예상'
                parts.append(f'{method} 피트 총손실은 {loss:.1f}초입니다.')
                if 'finish_own_stop_s' in view and not leader_loss and not positive(view['finish_own_stop_s']):
                    parts.append('이번 완주 랩 계산에는 넣지 않았습니다.')
            elif view.get('game') == 'iracing':
                parts.append('내 차의 피트 총손실은 확인되지 않아 반영하지 못했습니다.')
            elif view.get('game') == 'lmu':
                parts.append('피트 총손실을 반영하지 못해 한 랩분 많을 수 있습니다. 설정에 직접 입력하면 반영합니다.')
    if positive(view.get('fuel_spare_l')) and not brief:
        parts.append('시간 종료 직전에 결승선을 지날 것으로 보이지만 대개 예상보다 늦어서 한 랩을 빼고 계산했습니다. '
                     f'대신 {view["fuel_spare_l"]:.1f}리터를 더 넣었습니다.')
    if view.get('fuel_no_stop_longer') and not brief:
        theirs = view.get('finish_leader_in_pit') and not positive(view.get('finish_own_stop_s'))
        parts.append(('선두의 ' if theirs else '') + '피트 정차로 줄어드는 주행 거리를 권장량에 반영했습니다.')
    if evidence.get('verdict') == 'BORDERLINE':
        parts.append('관측 소비량에 따라 완주 연료가 부족할 수 있습니다.')
        parts.append(_next_fill_advice(view))
        return ' '.join(parts)
    basis = '무정차로 지금처럼 달리면' if view.get('fuel_no_stop_longer') else '현재 소비량을 유지하면'
    stops = view.get('stops_needed')
    if shortfall is not None and 0 < shortfall <= .1:
        parts.append(f'{basis} 완주 연료가 조금 부족할 것으로 예상됩니다.')
        parts.append(_next_fill_advice(view))
        return ' '.join(parts)
    if shortfall is not None and shortfall > .1 and view.get('fuel_save_feasible') is False:
        # Too far to save: say how the rest of the race is fuelled, not a no-stop target.
        if stops and stops > 1:
            parts.append(f'완주하려면 급유가 약 {stops}번 필요합니다.')
        elif view.get('fuel_no_stop_longer'):
            parts.append('연료를 절약해도 무정차 완주는 어렵습니다.')
        else:
            parts.append('현재 소비량을 유지하면 완주 연료가 부족합니다. 절약으로는 어렵고 급유가 필요합니다.')
        parts.append(_next_fill_advice(view))
        if view.get('fuel_laps') is not None:
            parts.append(f'지금 연료는 약 {view["fuel_laps"]:.1f}랩분입니다.')
        return ' '.join(parts)
    if shortfall is not None and shortfall > .1:
        if not brief or view.get('fuel_no_stop_longer') or shortfall < 1.:
            parts.append(f'{basis} 완주 연료가 부족합니다.')
        else:
            parts.append(f'{basis} 완주까지 약 {shortfall:.1f}리터가 부족합니다.')
        target, saving = view.get('fuel_target_l_per_lap'), view.get('fuel_save_pct')
        if target is not None and saving is not None:
            percent = '1퍼센트 미만' if saving < 1 else f'약 {saving:.0f}퍼센트'
            parts.append(f'급유 없이 가려면 평균 랩당 {target:.2f}리터 이하, {percent} 절약이 목표입니다.')
            parts.append('직선 끝에서 가속 페달을 일찍 놓는 방식으로 절약을 검토하세요. 이 목표는 안전 여유분이 없고 완주를 보장하지 않습니다.' if not brief else '절약 달성이 어렵다면 급유를 검토하세요.')
    elif not _zero_fill_caution(view):
        parts.append('현재 소비량 기준 완주 연료는 예상됩니다.' if shortfall is not None else '안전 여유분까지 포함한 계산입니다.')
    if not brief or shortfall is None or shortfall <= .1:
        reserve = view.get('fuel_reserve_l')
        parts.append(_next_fill_advice(view))
        if reserve is not None and not brief:
            parts.append(f'설정한 여유분은 {reserve:.1f}리터입니다.')
    return ' '.join(parts)


def damage_answer(snapshot, *, game=None):
    # LMU maps only the limiter into EngineWarnings and exposes no repair flag.
    if (game or snapshot.get('game')) == 'lmu':
        return '현재 LMU 주행 정보로는 필수·선택 수리가 필요한지 확인할 수 없습니다. 게임의 수리 지시를 확인하세요.'
    warnings = numeric(snapshot.get('engine_warnings'))
    flags = numeric(snapshot.get('session_flags'))
    parts = []
    if flags is not None and int(flags) & 0x100000 or warnings is not None and int(warnings) & 0x80:
        parts.append('필수 수리가 필요합니다.' if snapshot.get('on_pit_road') is True
                     else '필수 수리 필요 신호가 켜져 있습니다. 게임 지시에 따라 피트를 준비하세요.')
    elif warnings is not None and int(warnings) & 0x100:
        parts.append('선택 수리 필요 신호가 켜져 있습니다. 손상 부위와 성능 저하 정도는 이 신호로 알 수 없습니다.')
    elif warnings is not None and flags is not None:
        parts.append('현재 필수·선택 수리 필요 신호는 꺼져 있습니다. 이것만으로 무손상을 확정할 수는 없습니다.')
    else:
        parts.append('수리 필요 신호를 읽지 못해 손상 여부를 확인할 수 없습니다.')
    if snapshot.get('on_pit_road'):
        for key, label in [('pit_repair_left_s', '필수 수리'), ('pit_optional_repair_left_s', '선택 수리')]:
            seconds = numeric(snapshot.get(key))
            if seconds is not None and seconds >= 0:
                parts.append(f'{label} 남은 시간 표시는 {seconds:.0f}초입니다.')
    incidents = numeric(snapshot.get('incidents'))
    if incidents is not None:
        parts.append(f'인시던트는 누적 {int(incidents)}점이며 사고 횟수나 손상량이 아닙니다.')
    return ' '.join(parts)


def strategy_question(text):
    """Identify the measured plan before formatting it for a particular voice."""
    if any(w in text for w in ('절약', '목표', '연비')):
        return 'saving'
    if any(w in text for w in ('타이어', '언더컷', '오버컷')):
        return 'tyres'
    if '피트' in text and not any(w in text for w in ('연료', '급유', '리터')):
        return 'rejoin'
    compact = ''.join(text.split())
    if (any(w in compact for w in ('급유량', '몇리터넣', '몇리터더', '얼마넣', '얼마나넣', '급유몇리터'))
            and not any(w in compact for w in ('근거', '자세히', '계산', '이유', '왜', '총량'))):
        return 'add'
    return 'advice'


def measured_answer(role, text, view):
    if not view['active']:
        return '현재 진행 중인 레이스 데이터가 없습니다. 실제 Race 세션이 시작되면 경기 상황과 전략을 확인할 수 있습니다.'
    if role == 'strategy':
        purpose = strategy_question(text)
        if ((view.get('fuel_quantity_status', 'CURRENT') != 'CURRENT' or view.get('finish_provisional'))
                and any(w in text for w in ('급유', '연료', '리터', '절약', '목표', '연비'))):
            return fuel_advice(view)
        if purpose == 'saving':
            mode = view.get('fuel_save_mode', 'finish')
            if mode == 'off':
                return '연료 절약 피드백이 꺼져 있습니다. 피트월에서 무급유 완주 또는 안전 여유 포함 목표를 선택하세요.'
            last = view.get('fuel_last_lap')
            parts = []
            if last and last.get('target_l') is not None and last.get('mode') == mode:
                parts.append(f'최근 깨끗한 완료 랩은 {last["use_l"]:.2f}리터 사용했고, 그 랩 시작 목표는 {last["target_l"]:.2f}리터였습니다.')
            target = view.get('fuel_save_target_l_per_lap')
            if target is not None:
                parts.append(f'현재 {"안전 여유 포함 " if mode == "reserve" else ""}무급유 완주 목표는 랩당 {target:.2f}리터입니다. 달성 가능성은 주행으로 확인해야 합니다.')
            elif positive(view.get('fuel_goal_save_pct')):
                parts.append('선택한 완주 목표에 필요한 절약률이 안내 범위를 벗어납니다. 급유 계획을 확인하세요.')
            elif caution := _zero_fill_caution(view):
                parts.append(caution)
            elif view.get('remaining_laps') is not None and view.get('fuel_l_per_lap') is not None:
                parts.append('현재 계산상 선택한 완주 목표를 위한 추가 절약은 필요하지 않습니다.')
            else:
                parts.append('목표 계산에 필요한 완료 랩 소비량과 경기 종료 정보를 수집 중입니다.')
            return ' '.join(parts)
        if purpose == 'tyres':
            return '타이어 교체 효과와 상대의 연료·피트 계획은 현재 확인할 수 없습니다. 실제 소비량과 입력한 피트 총손실로 급유 필요량과 복귀 순위를 먼저 비교할 수 있습니다.'
        if purpose == 'rejoin':
            parts = []
            if view['fuel_laps'] is not None:
                parts.append(f'실제 소비량 기준 연료는 약 {view["fuel_laps"]:.1f}랩분입니다.')
            if view['rejoin_class_position_estimate'] is not None:
                source = '자동으로 계산한' if view.get('pit_loss_source') == 'AUTO' else '입력한'
                parts.append(f'{source} 피트 총손실 {view["pit_loss_s"]:g}초로 환산하면 같은 클래스 약 {view["rejoin_class_position_estimate"]}위 복귀가 예상됩니다. 상대 피트와 트래픽 변화는 반영되지 않은 추정입니다.')
            else:
                parts.append('복귀 순위는 피트 총손실과 같은 클래스 차량들의 반복 랩 기록이 있어야 계산할 수 있습니다.')
            if view['fuel_to_add_l'] is not None and view['fuel_to_add_l'] > .1 and view['fuel_laps'] is not None and view['fuel_laps'] < 2:
                parts.append('완주 연료가 부족하고 남은 연료가 적으므로 피트를 준비하세요.')
            return ' '.join(parts)
        if view['fuel_to_add_l'] is None:
            return '완주 연료 계산에 필요한 경기 종료 조건 또는 완주랩 소비량이 아직 없습니다. 시간제 경기는 전체 선두와 내 완주 페이스도 필요합니다.'
        if purpose == 'add' and view.get('fuel_quantity_status') == 'CURRENT' and not view.get('finish_provisional'):
            text = _next_fill_advice(view, direct=True)
            if _zero_fill_caution(view):
                return text
            if (view.get('fuel_evidence') or {}).get('verdict') == 'BORDERLINE':
                text += ' 소비량에 따라 급유 필요 여부가 달라질 수 있습니다.'
            elif view.get('finish_may_extend') or view.get('finish_may_shorten'):
                text += ' 예상 완주 거리가 한 랩 달라질 수 있습니다.'
            return text
        return fuel_advice(view)
    if any(w in ''.join(text.split()) for w in ('다른클래스', '멀티클래스', '트래픽')):
        if view.get('traffic_status') != 'CURRENT':
            return '현재 다른 클래스 차량의 위치를 확인할 수 없습니다. 주변 시야와 게임 표시를 확인하세요.'
        cars = view.get('other_class_traffic', [])
        if not cars:
            return '현재 관측에서 거리 환산 3초 이내의 다른 클래스 차량은 확인되지 않습니다. 주변 시야와 게임 표시도 확인하세요.'
        return ' '.join(f'다른 클래스 차량 {c["name"]}이 {"앞" if c["side"] == "ahead" else "뒤"}에 있습니다.'
                        + (f' 거리 환산 약 {c["gap_estimate_s"]:.1f}초입니다.' if rival_gap_current(c) else '') for c in cars[:2])
    side = 'behind' if '뒤' in text else 'ahead' if '앞' in text else None
    target = target_position(text)
    if target is not None or side:
        label = f'클래스 {target}위 차량' if target is not None else f'같은 클래스 {"뒤차" if side == "behind" else "앞차"}'
        if target is not None and target == view.get('class_position'):
            return f'현재 클래스 {target}위는 본인입니다.'
        car = next((c for c in view.get('class_cars', []) if c.get('class_position') == target), None) if target is not None else view.get(side)
        if target is not None and car is None:
            car = next((c for c in (view.get('ahead'), view.get('behind')) if c and c.get('class_position') == target), None)
        if not car:
            return f'{label}의 순위 데이터를 확인할 수 없습니다.'
        reply = f'{label}는 {car["name"]}입니다. '
        if rival_gap_current(car):
            reply += f'랩 진행 거리를 페이스로 환산한 간격은 약 {car["gap_estimate_s"]:.1f}초입니다. '
        elif (car.get('rival_position_fresh') is True and car['lap_difference'] is not None
              and abs(car['lap_difference']) >= 1.):
            reply += f'주행 거리 차이는 약 {abs(car["lap_difference"]):.1f}랩입니다. '
        if car['pace_advantage_s'] is not None:
            advantage = car['pace_advantage_s']
            reply += f'최근 {car["pace_samples"]}랩 페이스는 나보다 랩당 {abs(advantage):.1f}초 {"빠릅니다" if advantage > 0 else "느립니다"}.'
        else:
            reply += '반복 완주 페이스는 아직 수집 중입니다.'
        if rival_gap_current(car) and car.get('gap_evidence_valid') is True and car.get('gap_trend') in ('closing', 'opening'):
            reply += f' 같은 위치에서 {car["gap_observations"]}회 관측한 간격은 랩당 약 {abs(car["gap_change_s_per_lap"]):.1f}초씩 {"줄고" if car["gap_trend"] == "closing" else "벌어지고"} 있습니다.'
        if car.get('on_pit_road'):
            reply += ' 현재 피트로드에 있습니다.'
        return reply
    parts = [f'현재 같은 클래스 {int(view["class_position"])}위입니다.' if view['class_position'] else '현재 순위는 확인 중입니다.']
    if view['pace_s']:
        parts.append(f'최근 {view["pace_samples"]}랩 중앙 페이스는 {view["pace_s"]:.1f}초입니다.')
    if view['remaining_laps'] is not None:
        parts.append(f'예상 남은 주행 거리는 약 {view["remaining_laps"]:.1f}랩입니다.')
    if int(view.get('flags') or 0) & (0x8 | 0x4000 | 0x8000):
        parts.append('옐로 플래그 또는 풀코스 옐로 상황입니다. 게임 지시를 확인하세요.')
    return ' '.join(parts)
