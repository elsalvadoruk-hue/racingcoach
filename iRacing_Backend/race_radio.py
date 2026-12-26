"""Measured basic race calls, variant selection, expiry and specialist handoffs."""
from collections import deque
import math
import logging
import statistics
import re
from radio_policy import LAP_CALL_START_S, TrackSpeechWindows, quiet_window, speech_ok, speech_seconds, prepared_speech_budget, straight_speech_fits
from spotter_context import position_observation, TrafficApproach, PitBoxGuide, HazardWatch, progress, lap_traffic_context
from radio_audio import SHORT_TIME, speech_fields
import radio_phrases
import radio_variations
from session_health import ControlTrialDiagnostics
from qualifying_traffic import QualifyingTraffic, is_open_qualifying
from reentry_approach import ReentryApproach
from fast_class_pass import FastClassPass
from race_result import next_incident_limit, result_position
from voice_alerts import category, clean, allowed, event_allowed


def brief_attempt_relation(receipt, playback, *, has_candidate, actual_start=False):
    """Pure S8 ownership classification; never admit identities by arrival order.

    The eight slots include retired owners. Opaque identities are not parsed;
    browser wall time only orders distinct attempts within the same owner.
    """
    entries = receipt.get('brief_attempts', ())
    if playback is None:
        return ('legacy-negative' if not actual_start and has_candidate and not entries
                and receipt.get('brief_state') == 'pending' else 'invalid')
    if not isinstance(playback, dict):
        return 'invalid'
    key, owner, created = (playback.get(name) for name in ('attempt_id', 'owner_generation', 'created_at'))
    if (any(not isinstance(value, str) or not 1 <= len(value) <= 100
            or re.fullmatch(r'[A-Za-z0-9:._-]+', value) is None for value in (key, owner))
            or type(created) not in (int, float) or not math.isfinite(created) or not 0 <= created <= 4102444800
            or type(playback.get('started')) is not bool
            or playback.get('stage') not in ('routing', 'metadata', 'effect', 'play', 'playing')
            or actual_start and playback.get('started') is not True):
        return 'invalid'
    known = next((entry for entry in entries if entry['id'] == key), None)
    if known:
        if (known['owner'], known['created']) != (owner, created):
            return 'invalid'
        if known['closed']:
            return 'closed'
        return 'matching' if not actual_start or has_candidate else 'invalid'
    if not has_candidate:
        return 'invalid'
    if len(entries) >= 8:
        return 'capacity-started' if actual_start else 'capacity-rejected'
    if not actual_start:
        return 'new-negative'
    previous = receipt.get('brief_attempt')
    return ('newer' if not previous or previous['owner'] == owner and created > previous['created']
            else 'ambiguous')


STATIC_CALLS = {
    'traffic_faster_behind': ('뒤에서 빠른 클래스 접근.',),
    'traffic_slower_ahead': ('앞의 느린 클래스에 접근 중.',),
    'traffic_lapping_behind': ('뒤에서 한 랩 이상 앞선 차량 접근.',),
    'traffic_lapped_ahead': ('앞의 한 랩 이상 뒤처진 차량에 접근 중.',),
    'hazard_off_ahead': ('전방 트랙 밖 차량. 주의.', '전방에 트랙을 벗어난 차량이 있습니다.'),
    'hazard_slow_ahead': ('전방 느린 차량. 주의.', '전방에 매우 느린 차량이 있습니다.'),
    'close_behind': ('뒤에 바로 붙었습니다.', '뒤차가 바로 뒤에 있습니다.'),
    'green': ('그린 플래그.', '그린 플래그입니다.'),
    'yellow': ('옐로 플래그. 전방 주의.', '옐로 플래그입니다. 주의하세요.'),
    'caution': ('풀코스 옐로. 게임 지시를 따르세요.', '코션입니다. 페이스카와 게임 지시를 확인하세요.'),
    'red': ('레드 플래그. 중단 지시를 확인하세요.', '레드 플래그입니다. 게임 지시를 확인하세요.'),
    'blue': ('블루 플래그. 뒤쪽 차량 확인.', '블루 플래그입니다. 뒤에서 접근합니다.'),
    'debris': ('데브리 플래그. 노면 주의.', '데브리 플래그입니다. 노면 상태를 확인하세요.'),
    'white': ('화이트 플래그. 마지막 랩 표시 확인.', '화이트 플래그입니다. 게임 지시를 확인하세요.'),
    'black': ('블랙 플래그. 패널티 지시 확인.', '블랙 플래그입니다. 게임 지시를 확인하세요.'),
    'dq': ('디스퀄리파이드. 실격 표시입니다.', '디스퀄리파이드 표시가 감지됐습니다.'),
    'repair': ('레드 닷. 피트를 준비하세요.', '레드 닷입니다. 차량 수리 지시 확인.'),
    'finish': ('체커드 플래그. 경기 종료 표시 확인.', '체커드 플래그입니다. 종료 지시를 확인하세요.'),
    'one_to_green': ('그린까지 한 랩입니다.', '한 랩 뒤 그린입니다. 출발을 준비하세요.'),
    'start_ready': ('출발 신호 준비.', '출발 신호를 확인하세요.'),
    'start_set': ('출발 대기. 신호를 기다리세요.', '대기하세요. 출발 신호 전입니다.'),
    'pit_enter': ('피트로드 진입. 제한속도 확인.', '피트 진입입니다. 속도를 확인하세요.'),
    'pit_exit': ('피트로드 벗어났습니다. 합류 차량 확인.', '피트 출구입니다. 합류 전에 주변을 확인하세요.'),
    'pit_speed': ('피트 제한속도 초과. 감속하세요.', '피트에서 너무 빠릅니다. 감속하세요.'),
    'limiter_off': ('피트 리미터가 꺼져 있습니다.', '리미터가 꺼졌습니다. 피트 속도를 확인하세요.'),
    'service_start': ('피트 작업 시작합니다.', '피트 서비스 중입니다.'),
    'service_done': ('피트 작업 완료. 출구 차량 확인.', '작업이 끝났습니다. 출구를 확인하세요.'),
    'stall_left': ('피트 정차 위치가 왼쪽으로 치우쳤습니다.', '차량을 조금 오른쪽으로 옮기세요.'),
    'stall_right': ('피트 정차 위치가 오른쪽으로 치우쳤습니다.', '차량을 조금 왼쪽으로 옮기세요.'),
    'stall_forward': ('피트 정차 위치가 너무 앞입니다.', '조금 뒤로 이동하세요.'),
    'stall_back': ('피트 정차 위치가 너무 뒤입니다.', '조금 앞으로 이동하세요.'),
    'stall_angle': ('피트 정차 각도를 맞추세요.', '피트 작업을 위해 차량 각도를 바로잡으세요.'),
    'service_unavailable': ('해당 피트 작업을 할 수 없습니다.', '피트 작업 불가 표시입니다. 게임을 확인하세요.'),
    'water_temp': ('냉각수 온도 경고.', '수온 경고가 켜졌습니다.'),
    'oil_temp': ('오일 온도 경고.', '유온 경고가 켜졌습니다.'),
    'oil_pressure': ('오일 압력 경고.', '오일 압력 경고가 켜졌습니다.'),
    'fuel_pressure': ('연료 압력 경고.', '연료 압력 경고가 켜졌습니다.'),
    'mandatory_repair': ('필수 수리 표시입니다. 피트를 확인하세요.', '필수 수리가 필요합니다.'),
    'optional_repair': ('선택 수리 필요 신호입니다.', '선택 수리 표시가 켜졌습니다.'),
    'fuel_low': ('연료가 얼마 남지 않았습니다.', '연료 잔량을 확인하세요.'),
    'ten_laps': ('경기 종료까지 열 랩입니다.', '열 랩 남았습니다.'),
    'five_laps': ('경기 종료까지 다섯 랩입니다.', '다섯 랩 남았습니다.'),
}
STATIC_CALLS.update({f'pit_box_{distance}': (f'피트박스 약 {distance}미터.',) + tuple(text.format(distance=distance) for text in radio_variations.PIT_BOX)
                     for distance in PitBoxGuide.THRESHOLDS})
# Close distances must finish within the next approach stage. A single short
# wording also keeps random variants from stretching the 50m/10m calls.
STATIC_CALLS.update({f'pit_box_{distance}': (f'{distance}미터.',) for distance in (50, 10)})
# The second pack of wordings goes after the first, so the first wording of every call stays where it was.
STATIC_CALLS.update({key: tuple(STATIC_CALLS[key]) + more for key, more in radio_variations.STATIC.items()})
from precision_audio import wording as precision_wording
STATIC_CALLS['blue'] = (precision_wording('blue_line')[1],)
WHITE_FLAG_ONLY = '화이트 플래그 나왔습니다.'


def num(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def duration(seconds):
    seconds = num(seconds)
    if seconds is None or not 0 < seconds < 86400:
        return None
    minutes = int(seconds // 60)
    remainder = round(seconds - minutes * 60, 2)
    if remainder >= 60:
        minutes += 1
        remainder = 0
    return (f'{minutes}분 ' if minutes else '') + f'{remainder:.2f}초'


QUALI_KEYS = ('lap_time', 'personal_best', 'corner_focus', 'straight_brief', 'lap_time_deferred', 'personal_best_deferred')
QUALI_SILENT = ('traffic_', 'close_', 'hazard_', 'class_traffic')
# Flags about other cars or the race start mean nothing on a lone qualifying lap. Green, white and
# the chequered flag are called; so are the driver's own black flag and repair signal.
QUALI_SILENT_FLAGS = ('yellow', 'caution', 'blue', 'debris', 'red', 'one_to_green', 'start_ready', 'start_set')
TIRE_ADVICE = frozenset(('rain_prepare', 'rain_box', 'slick_box'))
START_NOTICE_S = 2.   # the green came within .2 s of the race state in every recorded start
RACE_START_CALLS = frozenset(('one_to_green', 'start_ready', 'start_set', 'race_started'))


TRAFFIC_REARM_S = 4.       # a car that was called is called again only after it dropped this far back (or got past)
TRAFFIC_PACK_GAP_S = 4.   # consecutive fast cars this close form one continuous approach
CLOSE_REARM_S = 1.5
CLASS_NOTICE_S = 12.  # Generic notices from either crew member about the same car and direction.
CLASS_CALL_SIDES = {'traffic_faster_behind': 'behind', 'traffic_slower_ahead': 'ahead'}
LOCAL_YELLOW = 0x108
FULL_COURSE_CAUTION = 0xC000
INFORMATION_CALLS = frozenset(('position', 'quali_result', 'quali_p1', 'consistent', 'pace_detail', 'incident_coaching',
                               'lap_time_deferred', 'personal_best_deferred'))
POSITION_CALL_S = 40.      # a place is only said while it still holds, so it can wait out a run of corners
BLACK_CALL_S = 18.         # A longer gap can conceal a clear and a new penalty.



# Low-fuel warning: about half a lap of the car's own clean-lap use (fuel_l_per_lap, the most used of the
# last clean laps), never later than FUEL_LOW_MIN_L, which is also the limit before a lap is measured.
# Ignore brief SDK blue flags. First-lap startup flags can last longer than this
# (Laguna Seca 2026-10-18: 1.9 s), so a first-lap race also needs measured lapping traffic.
BLUE_HOLD_S = 1.5
# The flag comes about a second before the faster car does. When every car that close was already named by a
# call the driver heard to the end, the flag says nothing new (22-25 calls a race in the LMU logs of 2026-12-23).
# Such a call is queued like any other, so that no other call changes its time, and the page plays it without sound.
BLUE_NEAR_S, TOLD_GAP_S, TOLD_S = 2., 3., 15.
# iRacing drops the flag for a moment under one and the same car (0.2 s and 1.3 s at Paul Ricard, 2026-12-25).
BLUE_GAP_S, BLUE_BEHIND_S = 2., 5.
BLUE_LOST_S = 60.        # a car without a position may be right behind; after a minute it has left
UNSAID_S = 1.6           # the time a call left out would have taken
UNKNOWN_S = 1.5          # positions come once a second, so a short break in the data is over by then
# Pit lane speed: with the limiter on, the speed sits up to about 1.5 km/h over the limit, and in the driver's
# 244 recorded pit visits nothing under 3 km/h over ever brought a penalty; both penalties for speed were far
# over (entering at +20 km/h, +32 km/h without the limiter). Called only beyond this margin.
PIT_SPEED_MARGIN_KPH = 3.

FUEL_LOW_LAPS = .5
FUEL_LOW_MIN_L = .5


def fuel_low_limit(sample):
    use = num(sample.get('fuel_l_per_lap'))
    left = num(sample.get('fuel_finish_remaining_laps'))
    laps = min(FUEL_LOW_LAPS, max(0, left)) if left is not None and sample.get('session_state') == 5 else FUEL_LOW_LAPS
    return max(FUEL_LOW_MIN_L, laps * use) if use is not None and use > 0 else FUEL_LOW_MIN_L

HAZARD_COOLDOWN_S = 15.
HAZARD_PLACE_M = 200.    # another car this close to a danger just called belongs to the same one


class RaceRadio:
    """Only real changes produce calls; uncertain gaps establish a new baseline."""
    POSITION_SETTLE_S = 5   # a place must hold this long before it is said
    def __init__(self):
        self.alerts, self.wall_alerts = {}, {}
        self.traffic_enabled = True
        self.pit_box_enabled = False
        self.qualifying = False
        self.serial = 0
        self.control_revision = 0
        self.variant_counts = {}
        self.control_trials = ControlTrialDiagnostics()
        self.spoken_counts = {}
        self.pit_trial_due = lambda sample: True
        self.traffic = TrafficApproach()
        self.history = deque(maxlen=20)
        self.reset()

    def reset(self, *, keep_run=False, keep_flags=False):
        self.control_revision += 1
        retained = ({key: getattr(self, key) for key in
                     ('run_id', 'source_game', 'briefed', 'briefing_delivered', 'position_said', '_position_delivery_serial', '_deliveries',
                      'result_called', 'result', 'finish_issued', 'class_notices', 'behind_told', 'hazards_told',
                      'white_completed', 'white_until',
                      'black_event', 'black_completed', 'black_seen_at', 'pit_service_issued',
                      'rain_event', 'rain_heard')}
                    if keep_run and self.run_id else {})
        if keep_flags and retained:
            retained.update({key: getattr(self, key) for key in ('voiced', 'superseded', 'blue_since', 'blue_called', 'blue_quiet_at', 'blue_late', 'blue_unknown_at', '_flag_observation', '_flag_observed_at', 'flag_episodes')})
            if not retained['blue_called']:
                retained['blue_since'] = None
            if retained['blue_late'] is not None:
                retained['blue_late'] = -math.inf  # The gap ends the wait of the flags, see "sent" below.
            # Static session rules survive a short gap. Never carry positions or their clocks.
            retained['metadata'] = {k: self.metadata[k] for k in ('session_type', 'incident_limit', 'incident_penalty') if k in self.metadata}
            retained.update(qualifying=self.qualifying, open_qualifying=self.open_qualifying,
                            tainted=self.tainted, pending_lap=self.pending_lap)
        sent = {key: at for key, at in self.sent.items()
                if key in TIRE_ADVICE or key in ('briefing', 'track_very_wet')} if retained else {}
        if retained:
            retained['deferred_lap'] = self.deferred_lap
        pending = [e for e in self.pending if e['key'] in ('finish', 'black', 'white') or e.get('deferred_lap')
                   or e['group'] in ('pit_service', 'rain_advice')
                   or keep_flags and (e['key'] == 'race_result' or e['group'] in ('time_remaining', 'laps_remaining', 'incident')
                                      or (e.get('condition') or (None,))[0] in ('flag', 'blue', 'warning'))] if retained else []
        self.run_id = None
        self.source_game = None
        self.corner_revision = None
        self.fuel_low_stage = 0
        self.blue_since, self.blue_called = None, False
        self.blue_quiet_at = self.blue_late = self.blue_unknown_at = None
        self.blue_start = self.blue_from = self.blue_ended = self.blue_bits = None
        self.blue_behind = {}  # car -> when it was last seen behind
        self.blue_seen = {}    # car -> when its place was last known
        self._flag_observation = self._flag_observed_at = None
        self.flag_episodes = {}
        self.latest, self.metadata = {}, {}
        self.lap_safety_revoked = False
        self.metadata_at = None
        self.pending = deque(pending, maxlen=48)
        self.last_sample = None
        self.sent = sent
        self._expired_hazards = {}
        self.result = None
        self.finish_issued = False
        self.white_until, self.white_completed = 0, False
        self.black_event = self.black_seen_at = None
        self.black_completed = False
        self.class_notices = {}
        self.unsaid_until = -math.inf
        self.behind_told = {}      # car -> when a call about it close behind was heard to the end
        self.hazards_told = {}     # event heard to the end -> (when it was called, car, place, kind)
        self.control_advice_allowed = False
        self.setup_advice_allowed = False
        self.car_calls = {}
        self.traffic_call_gaps = {}
        self.laps = deque(maxlen=5)
        self._revoked_lap = self._last_dry_lap = None
        self.briefed = False
        self.briefing_delivered = False
        self.start_notice_at = None  # the race began without a green: said only when none follows
        self.start_armed = False   # the race's grid/formation was seen; green is said once, at the start
        self.history.clear()
        self.tainted = False
        self.pending_lap = None
        self.deferred_lap = None
        self.position_candidate = None
        self.position_since = None
        self.position_changed = False
        self.position_said = None
        self._position_delivery_serial = -1
        self._deliveries = {}
        self.voiced = {}        # the time or lap reminder being played: identifier -> when it began
        self.superseded = {}    # its newer wording: old identifier -> that event and whether it is held back
        self.lap_position = None
        self.qualifying = False
        self.open_qualifying = False
        self.quali_traffic = QualifyingTraffic()
        self.quali_traffic_lap = None
        self.lap_done_at = None
        self.quali_called = None
        self.result_called = False
        self.damage_check_at = None
        self.wet_level = self.rain_advice = self.temp_reference = None
        self.rain_event = self.rain_heard = None
        self.pit_service_issued = set()
        self.dry_laps = deque(maxlen=5)
        self.traffic.reset()  # Shared with the pit wall across run changes.
        self.reentry_approach = ReentryApproach()
        self.fast_class_pass = FastClassPass()
        self.hazard = HazardWatch()
        self.pit_box = PitBoxGuide()
        self.__dict__.update(retained)

    def configure_alerts(self, spotter=None, pitwall=None):
        old = (self.alerts, self.wall_alerts)
        new = (clean('spotter', spotter) if spotter is not None else self.alerts,
               clean('pitwall', pitwall) if pitwall is not None else self.wall_alerts)
        changed = {f'{scope}.{key}' for scope, before, after in zip(('spotter', 'pitwall'), old, new)
                   for key in before.keys() | after.keys() if before.get(key, True) != after.get(key, True)}
        if 'spotter.overlap' in changed:
            changed.update(('spotter.clear', 'spotter.repeat'))
        self.alerts, self.wall_alerts = new
        if changed.intersection(('pitwall.tc', 'pitwall.abs', 'pitwall.bbal')):
            self.control_revision += 1
        # Remove the whole old composition, including in-flight render sources. Re-enabling cannot revive it.
        self.pending = deque((e for e in self.pending if not changed.intersection(e.get('alert_categories') or [category(e['key'])])), maxlen=48)

    def control_available(self, control):
        rule = self.metadata.get('car_rule_set')
        if control == 'tc':
            return rule not in ('NOTC', 'NOABSTC')
        if control == 'abs':
            return rule not in ('NOABS', 'NOABSTC')
        return True

    def allows(self, key):
        if key in ('control_tc_more', 'control_abs_more') and not self.control_available(key.split('_')[1]):
            return False
        return allowed(category(key), self.alerts, self.wall_alerts)

    def _race_start_allowed(self):
        # OneLapToGreen can rise again in CoolDown. A leader's chequered bit
        # alone does not confirm our finish; terminal phases/own result do.
        return (str(self.metadata.get('session_type') or '').strip().lower() == 'race'
                and self.latest.get('session_state') in (1, 2, 3, 4)
                and self.latest.get('finish_status') not in (1, 2, 3) and not self.result)

    def emit(self, key, now, text=None, role='spotter', priority=1, ttl=18, condition=None, cooldown=30, group=None, delay=0, speech_key=None, speech_text=None,
             speech_parts=None, part_categories=None, screen_parts=None, alert_category=None, immediate=False, prepared_only=False):
        if key == 'yellow' and not self._local_yellow_allowed():
            return
        # iRacing can raise start bits in Offline Testing too. Their race wording
        # needs an actual race; safety flags keep their existing independent rules.
        if key in RACE_START_CALLS and not self._race_start_allowed():
            return
        names = [alert_category or category(key)]
        if part_categories is not None:
            retained = [i for i, name in enumerate(part_categories) if allowed(name, self.alerts, self.wall_alerts)]
            if not retained:
                return
            speech_parts = [speech_parts[i] for i in retained]
            speech_text = ' '.join(speech_parts)
            text = ' '.join((screen_parts or speech_parts)[i] for i in retained) if screen_parts else speech_text
            names = list(dict.fromkeys(part_categories[i] for i in retained))
        elif not allowed(names[0], self.alerts, self.wall_alerts):
            return
        # Lone/unknown qualifying retains its original filter. Shared-track warnings and
        # the measured gap advisor are enabled ONLY for an explicitly Open Qualify session.
        silent_flags = ('one_to_green', 'start_ready', 'start_set') if self.open_qualifying else QUALI_SILENT_FLAGS
        if self.qualifying and ((not self.open_qualifying and key.startswith(QUALI_SILENT)) or key in silent_flags
                                or (priority < 2 and not key.startswith('quali_') and key not in QUALI_KEYS)):
            return
        cooldown_key = (key, condition[1][0]) if key in CLASS_CALL_SIDES and condition and condition[0] == 'traffic' else key
        if now - self.sent.get(cooldown_key, -math.inf) < cooldown:
            return
        self.sent[cooldown_key] = now
        # New lap/position/time messages supersede old queued announcements.
        group = group or key
        self.pending = deque((e for e in self.pending if e['group'] != group), maxlen=48)
        self.serial += 1
        count = self.variant_counts.get(key, 0)
        self.variant_counts[key] = count + 1
        variants = STATIC_CALLS.get(key)
        variants = variants or (text if isinstance(text, (tuple, list)) else None)
        variant = count % len(variants) if variants else 0
        if key == 'white' and self.source_game == 'iracing':
            # Global white may precede our own final lap. Leave all cached indices intact.
            variant = variants.index(WHITE_FLAG_ONLY)
        if key == 'repair' and self.latest.get('on_pit_road') is True:
            variant = 1  # The cached second recording only asks for the repair instruction.
        if key not in STATIC_CALLS:
            speech_key = speech_key or ('time_remaining' if key.startswith('time_') else 'laps_remaining' if key.startswith('laps_') else key)
        speech = speech_fields(speech_key, count)
        if speech_text:
            # A whole sentence with its numbers, spoken by this role and cached per wording.
            speech = {'speech_key': None, 'spoken_text': speech_text, 'speech_text': speech_text}
        if speech_parts and len(speech_parts) > 1:
            # Whole sentences, each with its own cached clip, said one after another as a single call.
            speech['speech_parts'] = list(speech_parts)
        self.pending.append({'id': f'{self.run_id}:{self.serial}', 'serial': self.serial, 'key': key,
                             'text': variants[variant] if variants else text, 'variant': variant,
                             'engineer': role, 'priority': priority, 'at': now, 'not_before': now + delay,
                             'expires_at': now + ttl + delay, 'condition': condition, 'group': group,
                             'run_id': self.run_id, 'cached': key in STATIC_CALLS,
                             'alert_categories': names,
                             'brief': bool(speech['spoken_text']) or key in ('lap_time', 'personal_best', 'position') or key.startswith(('time_', 'laps_')),
                             **speech})
        if immediate:
            self.pending[-1]['immediate'] = True
        if prepared_only:
            self.pending[-1]['prepared_only'] = True
        event = self.pending[-1]
        if (self.qualifying and key in ('lap_time', 'personal_best', 'quali_result', 'quali_p1', 'quali_alone')
                and condition and condition[0] == 'lap' and num(condition[1]) is not None):
            event['result_lap'] = int(condition[1])
        if priority < 2 and (key in INFORMATION_CALLS or key.startswith(('time_', 'laps_'))):
            event['speech_required_s'] = round(speech_seconds(event['spoken_text'] or event['text']) + .5, 3)
        if key in ('position', 'briefing') or (part_categories is not None and category('position') in names):
            self.track_delivery(event, position=num(self.latest.get('class_position')) if key != 'briefing' else None)
        if key == 'blue':
            event['speech_required_s'] = round(speech_seconds(event['text']) + .5, 3)
        return event

    def class_notice_recent(self, idx, side, t):
        last = self.class_notices.get((idx, side))
        return last is not None and t is not None and 0 <= t - last <= CLASS_NOTICE_S

    def traffic_packs(self, nearby):
        cars = sorted((c for c in nearby if c['side'] == 'behind'
                       and (c.get('kind') == 'faster_class' or c.get('call_key') == 'traffic_faster_behind')),
                      key=lambda c: c['gap_estimate_s'])
        groups = []
        for car in cars:
            if not groups or car['gap_estimate_s'] - groups[-1][-1]['gap_estimate_s'] > TRAFFIC_PACK_GAP_S:
                groups.append([])
            groups[-1].append(car)
        packs = {}
        for group in groups:
            contacts = tuple(c['idx'] for c in group)
            heard = any((idx, 'traffic_faster_behind') in self.car_calls for idx in contacts)
            for car in group:
                packs[car['idx']] = contacts
                if heard:
                    pair = (car['idx'], 'traffic_faster_behind')
                    self.car_calls[pair] = self.last_sample
                    self.traffic_call_gaps[pair] = min(self.traffic_call_gaps.get(pair, car['gap_estimate_s']), car['gap_estimate_s'])
        return packs

    def remember_class_notice(self, cars, side, t):
        if t is None:
            return
        self.class_notices = {pair: stamp for pair, stamp in self.class_notices.items() if stamp >= t - CLASS_NOTICE_S}
        for idx in cars:
            pair = (idx, side)
            self.class_notices[pair] = max(self.class_notices.get(pair, t), t)

    def track_delivery(self, event, *, position=None, brief=None, plan_token=None, class_notice=None, reentry=None):
        """Bounded receipts survive acknowledgement and a short same-run data gap."""
        if event is None:
            return
        if position is not None:
            event['position_value'] = position
        self._deliveries[event['id']] = {'run_id': event['run_id'], 'serial': event['serial'],
                                        'key': event['key'], 'position': num(position), 'brief': brief, 'completed': False}
        if brief is not None:
            self._deliveries[event['id']].update(brief_state='pending', reserve_until=event['expires_at'],
                                                brief_expires_at=event['expires_at'], brief_attempts=[])
        if plan_token is not None:
            self._deliveries[event['id']]['plan_token'] = plan_token
        if reentry is not None:
            self._deliveries[event['id']]['reentry'] = reentry
        if class_notice:
            self._deliveries[event['id']]['class_notice'] = class_notice
            cars, side = class_notice
            event['class_notice'] = {'cars': list(cars), 'side': side}
        while len(self._deliveries) > 128:
            del self._deliveries[next(iter(self._deliveries))]

    def brief_in_flight(self, now):
        return any(r.get('brief') and r['run_id'] == self.run_id and not r['completed']
                   and now < max(r.get('reserve_until', 0), r.get('brief_uncertain_until', 0),
                                 r.get('brief_consume_until', 0)) for r in self._deliveries.values())

    def _brief_observation(self, identifier, receipt, status, playback, now, *, ack=False):
        """Apply one pure ownership decision under the caller's existing live lock.

        Return permission to consume Q, not proof of delivery. Negatives never
        consume; only exact owned media can close its guard, not U or a fence.
        """
        has_candidate = self.get(identifier, now) is not None
        cap = receipt['brief_expires_at'] + 40.
        until = min(cap, now + 40.)
        if ack and status is None:
            owner = receipt.get('brief_attempt')
            if not has_candidate or receipt['brief_state'] not in ('pending', 'started') or owner and owner['closed']:
                return False
            receipt.setdefault('brief_consume_until', until)
            receipt.update(brief_state='ack_wait', reserve_until=max(receipt['reserve_until'], receipt['brief_consume_until']))
            return True
        starting = status == 'started' or ack and status == 'completed'
        relation = brief_attempt_relation(receipt, playback, has_candidate=has_candidate, actual_start=starting)
        if starting:
            # Preserve bodyless legacy started, but never infer a restart.
            if playback is None and not ack and has_candidate and receipt['brief_state'] == 'pending' and not receipt['brief_attempts']:
                receipt.update(brief_state='started', reserve_until=until)
                return False
            if relation in ('ambiguous', 'capacity-started'):
                receipt.setdefault('brief_uncertain_until', min(cap, max(receipt['reserve_until'], until,
                                                                        receipt.get('brief_consume_until', 0))))
                return False
            if relation not in ('matching', 'newer'):
                return False
            if relation == 'newer':
                previous = receipt.get('brief_attempt')
                if previous:
                    previous['closed'] = True
                entry = {'id': playback['attempt_id'], 'owner': playback['owner_generation'],
                         'created': playback['created_at'], 'closed': False}
                receipt['brief_attempts'].append(entry)
                receipt['brief_attempt'] = entry  # reference to one of the same eight slots
                receipt.update(brief_state='started', reserve_until=until)
            if ack:
                receipt.setdefault('brief_consume_until', until)
                receipt.update(brief_state='ack_wait', reserve_until=max(receipt['reserve_until'], receipt['brief_consume_until']))
                return True
            return False
        if relation == 'new-negative':
            receipt['brief_attempts'].append({'id': playback['attempt_id'], 'owner': playback['owner_generation'],
                                             'created': playback['created_at'], 'closed': True})
            if not receipt.get('brief_attempt') and not receipt.get('brief_consume_until'):
                receipt.update(brief_state='terminal', reserve_until=0)
        elif relation == 'matching':
            owner = receipt.get('brief_attempt')
            if owner and owner['id'] == playback['attempt_id']:
                owner['closed'] = True
                if not receipt.get('brief_consume_until'):
                    receipt.update(brief_state='terminal', reserve_until=0)
        elif relation == 'legacy-negative':
            receipt.update(brief_state='terminal', reserve_until=0)
        return False

    def _voiced(self, event, now):
        """'playing' while the driver hears it, 'heard' after that, None while a newer wording may still replace it."""
        at = self.voiced.get(event['id'])
        return None if at is None else 'playing' if now - at < 10 else 'heard'

    def _supersede(self, old):
        self.superseded.update({old['id']: dict(event=e, held=False) for e in self.pending if e['group'] == old['group']})

    def _hold_newer(self, identifier, status, partial):
        """A late notice says that the first wording was already being played when the newer one was made."""
        newer = self.superseded.get(identifier)
        if newer is None:
            return
        event = newer['event']
        if status in ('started', 'completed') and not partial:
            if event['id'] not in self.voiced and any(e['id'] == event['id'] for e in self.pending):
                newer['held'] = True
                self.pending = deque((e for e in self.pending if e['id'] != event['id']), maxlen=48)
        elif newer['held'] and not any(e['group'] == event['group'] for e in self.pending):
            # Cut off before the driver could hear it. The browser has dropped the held identifier.
            # The first wording may still be tried again, so the new copy belongs to it as well.
            self.serial += 1
            event = dict(event, id=f'{self.run_id}:{self.serial}', serial=self.serial)
            self.pending.append(event)
            newer.update(event=event, held=False)
        if status == 'completed' and not partial:
            del self.superseded[identifier]

    def delivery(self, identifier, status, *, dropped_parts=0, session_time=None, playback=None, now=None):
        self._hold_newer(identifier, status, bool(dropped_parts))
        if any(e['id'] == identifier and e['group'] in ('time_remaining', 'laps_remaining') for e in self.pending):
            at = self.last_sample if now is None else now
            self.voiced = ({identifier: at} if status == 'started' else
                           {identifier: -math.inf} if status == 'completed' and not dropped_parts else {})
        deferred = self.deferred_lap
        if (deferred and deferred['run_id'] == self.run_id
                and identifier in (deferred.get('original_id'), deferred.get('deferred_id'))
                and status in ('started', 'completed', 'interrupted')):
            # A partial sentence can already have communicated the lap result.
            # A late original receipt also invalidates its deferred sibling.
            deferred['started_id'] = identifier
        if identifier == self.black_event and status == 'completed' and not dropped_parts:
            self.black_completed = True
        if self.rain_event and identifier == self.rain_event[0] and status == 'completed' and not dropped_parts:
            self.rain_heard = self.rain_event[1]
        receipt = self._deliveries.get(identifier)
        if not receipt or receipt['run_id'] != self.run_id or receipt['completed']:
            return None
        if ((receipt['key'] in ('traffic_faster_behind', 'blue', 'race_started') or receipt.get('hazard'))
                and status in ('started', 'interrupted')):
            receipt['started'] = True
        if receipt['key'] == 'race_started' and status in ('started', 'interrupted', 'completed'):
            # Withdrawn, but the driver was hearing it.
            self.sent.setdefault('race_started', self.last_sample)
            self.pending = deque((e for e in self.pending if e['key'] != 'race_started' or e['id'] == identifier
                                  or (self._deliveries.get(e['id']) or {}).get('started')), maxlen=48)
        if receipt.get('brief'):
            now = self.last_sample if now is None else now
            now = 0 if now is None else now
            if status == 'completed' and not dropped_parts:
                receipt['brief_state'] = 'completed'
                # A late completion supersedes any newer queued briefing.
                self.pending = deque((e for e in self.pending if e['key'] != 'straight_brief' or e['id'] == identifier), maxlen=48)
            elif status in ('started', 'cancelled', 'expired', 'interrupted', 'failed', 'muted') or dropped_parts:
                self._brief_observation(identifier, receipt, 'failed' if dropped_parts else status, playback, now)
        episode = self.flag_episodes.get(receipt['key'])
        if episode and receipt.get('flag_episode') == episode['token']:
            if status == 'completed' and not dropped_parts:
                episode['completed'] = True
            elif (identifier == episode.get('event_id') and
                  (status in ('failed','cancelled','expired','interrupted') or dropped_parts)):
                episode['retry_at'] = (self.last_sample or 0) + 2.
        if receipt.get('reentry') and not dropped_parts:
            self.reentry_approach.delivery(receipt['reentry'], status)
        if (receipt['key'] == 'straight_brief' and not receipt.get('diagnosed')
                and (status in ('cancelled', 'expired', 'interrupted', 'failed') or dropped_parts)):
            receipt['diagnosed'] = True
            s = self.latest
            # Local backend log only: the latest sample when feedback arrives, not a replay
            # of the original decision. No speech, names or new session-export fields.
            logging.getLogger(__name__).info(
                'Straight briefing latest_at_feedback: status=%s t=%s pct=%s workload_s=%s '
                'hold_s=%s steer_rad=%s steer_lock=%s brake=%s throttle=%s brief_quiet=%s dropped=%s',
                status, num(s.get('session_time')), num(s.get('distance_pct')), num(s.get('workload_in_s')),
                num(s.get('speech_hold_s')), num(s.get('steering_rad')), num(s.get('steering_lock_ratio')),
                num(s.get('brake')), num(s.get('throttle')), speech_ok(s, brief=True), dropped_parts)
        position = receipt['position']
        if position is not None and receipt['serial'] >= self._position_delivery_serial:
            if status == 'completed' and not dropped_parts:
                self.position_said = position
                self._position_delivery_serial = receipt['serial']
            elif status == 'interrupted':
                # The driver may have heard only part of the number or its direction.
                self.position_said = None
                self._position_delivery_serial = receipt['serial']
        if status != 'completed' or dropped_parts:
            return None
        receipt['completed'] = True
        if receipt.get('hazard'):
            called = receipt['hazard'][0]
            self.hazards_told = {k: v for k, v in self.hazards_told.items() if v[0] > called - HAZARD_COOLDOWN_S}
            self.hazards_told[identifier] = receipt['hazard']
            for event in self.pending:
                other = self._deliveries.get(event['id']) or {}
                if (event['id'] != identifier and other.get('hazard') and not other.get('started')
                        and self._hazard_told(*other['hazard'])):
                    event['already_heard'] = True  # A repeat that was queued while this call was being said.
        if receipt['key'] == 'white':
            self.white_completed = True
        if receipt.get('behind'):
            at = self.latest.get('session_time') if session_time is None else session_time
            if at is not None:
                self.behind_told.update({idx: at for idx in receipt['behind']})
        if receipt.get('class_notice'):
            at = self.latest.get('session_time') if session_time is None else session_time
            self.remember_class_notice(*receipt['class_notice'], at)
            if receipt['key'] in CLASS_CALL_SIDES and at is not None and self.latest.get('session_time') is not None:
                cars, side = receipt['class_notice']
                gaps = {c['idx']: c['gap_estimate_s'] for c in self.traffic.view(self.last_sample)['nearby']}
                for idx in cars:
                    if self.class_notice_recent(idx, side, self.latest['session_time']):
                        pair = (idx, receipt['key'])
                        self.car_calls[pair] = self.last_sample
                        if receipt['key'] == 'traffic_faster_behind' and idx in gaps:
                            self.traffic_call_gaps[pair] = gaps[idx]
        if receipt['key'] == 'briefing':
            self.briefing_delivered = True
        return receipt

    def _track_flag_episode(self, event, key, now, fresh=False):
        if not event:
            return
        if fresh or key not in self.flag_episodes:
            self.flag_episodes[key] = dict(token=event['id'], attempts=0, completed=False)
        episode = self.flag_episodes[key]
        episode.update(event_id=event['id'], attempts=episode['attempts']+1, retry_at=None)
        event['flag_episode'] = episode['token']
        self.track_delivery(event)
        self._deliveries[event['id']]['flag_episode'] = episode['token']

    def _flag_retry_due(self, key, now):
        episode = self.flag_episodes.get(key) or {}
        return (not episode.get('completed') and episode.get('attempts',0) < 3
                and episode.get('retry_at') is not None and now >= episode['retry_at'])

    def wording(self, phrase, **values):
        """The next wording of a spoken sentence; the screen text of the event stays as it is."""
        count = self.spoken_counts.get(phrase, 0)
        self.spoken_counts[phrase] = count + 1
        return radio_phrases.build(phrase, count, **values)['text']

    def current_position(self):
        """The same verified value for standalone, straight and manual reports."""
        if self.source_game == 'lmu' and self.metadata.get('position_source') == 'HELD':
            return None
        if 'position_confirmed' in self.latest:
            return num(self.latest['position_confirmed'])
        if self.metadata.get('game') == 'iracing':
            from race_engineer import confirmed_position
            return confirmed_position(self.metadata, self.latest, self.metadata.get('sample_time'))
        return num(self.latest.get('class_position'))

    def _hold_traffic(self):
        self.metadata['position_source'] = 'HELD'
        self.traffic.reset()
        for event in tuple(self.pending):
            if (event.get('condition') or (None,))[0] in ('traffic', 'close'):
                self.pending.remove(event)
                key = event['key']
                if key in CLASS_CALL_SIDES:
                    key = key, event['condition'][1][0]
                if self.sent.get(key) == event['at']:
                    del self.sent[key]

    def revoke_lmu_scoring(self, sample, metadata, now):
        """At equal telemetry ET only withdraw evidence. Never refresh clocks or emit."""
        if self.source_game != 'lmu' or sample.get('session_time') != self.latest.get('session_time'):
            return
        sample = {**self.latest, **sample}
        self._revoke_lmu_lap(sample, self.latest)
        held = sample.get('lmu_scoring_held') is True or (metadata or {}).get('position_source') == 'HELD'
        # Keep the original flags for edge detection on the next advancing frame.
        # A second update at this same ET cannot grant back a withdrawn window.
        flags = num(sample.get('session_flags'))
        danger = flags != self.latest.get('session_flags') and (flags is None or int(flags) & 0xC119)
        had_hazard = bool(self.hazard.view(now))
        self._check_hazards(sample, None, now, held)
        if (held or danger or had_hazard and not self.hazard.view(now)
                or TrackSpeechWindows._lap_driving(self.latest) and not TrackSpeechWindows._lap_driving(sample)):
            self.lap_safety_revoked = True
        if held:
            self._hold_traffic()
            self.pit_box.reset()
            self.pending = deque((e for e in self.pending if e['group'] != 'pit_box'), maxlen=48)
        if held or sample.get('class_position') != self.latest.get('class_position'):
            self.position_candidate = self.position_since = None
            if not held or any(e['key'] == 'position' for e in self.pending):
                self.position_changed = True
            self.pending = deque((e for e in self.pending if e['key'] != 'position'
                                  and e.get('position_value') is None), maxlen=48)

    def _revoke_lmu_lap(self, sample, previous):
        invalid = sample.get('lmu_lap_invalidated') is True or sample.get('lmu_count_lap_flag') in (0, 1)
        # Scoring alone can withdraw the latest result, never replay the lap aggregate.
        last = self.laps[-1] if self.laps else None
        count = num(sample.get('lap_completed'))
        if last and last is not self._revoked_lap:
            # A normal rollover expires the call but keeps its measurement.
            if count is None or count < last['lap'] or (count == last['lap'] and
                    (invalid or sample.get('lap_last_s', last['time']) != last['time'])):
                self._revoked_lap = last
            if count != last['lap'] or self._revoked_lap is last:
                self.pending = deque((e for e in self.pending if e['key'] != 'consistent'), maxlen=48)
        if self.pending_lap and (invalid or sample.get('lap_completed') != self.pending_lap['lap']):
            self.pending_lap = None
        if not previous and not invalid:
            return
        changed = (invalid or sample.get('lap_completed') != previous.get('lap_completed')
                   or sample.get('lap_last_s') != previous.get('lap_last_s'))
        if not changed and sample.get('lap_best_s') == previous.get('lap_best_s'):
            return
        if self.deferred_lap and (changed or self.deferred_lap['best_s'] is not None):
            self.deferred_lap = None
        self.pending = deque((e for e in self.pending if not e.get('lap_delivery_key')
                              or not changed and not e['key'].startswith('personal_best')), maxlen=48)

    def say(self, key, now, values=None, **options):
        """A varied engineer call: one of its wordings with the measured values filled in."""
        built = radio_phrases.build(key, self.variant_counts.get(key, 0), **(values or {}))
        return self.emit(key, now, built['text'], role=options.pop('role', built['engineer']), speech_text=built['text'], **options)

    def _local_yellow_allowed(self):
        # LMU's sector array has no verified player-location mapping.
        # mUnderYellow confirms a full-course caution taken at the line, not
        # a local warning. Keep raw flags for other consumers; measured ahead
        # hazards, full-course caution and red use their own existing calls.
        return self.source_game != 'lmu'

    def _check_hazards(self, sample, metadata, now, held):
        # A local yellow still needs the location; a full-course caution or red does not.
        racing = (sample.get('on_pit_road') is False and sample.get('session_state') == 4
                  and not int(sample.get('session_flags') or 0) & 0xC011)
        if not racing or held:
            self.hazard.reset()
        elif metadata is not None:
            self.hazard.ingest(metadata, now, run_id=self.run_id, game=self.source_game)
        if self.source_game == 'lmu':
            self.hazard.recheck_first_lap(sample)
        # A revoked episode can never revive an identifier already sent to media.
        revoked = [e for e in self.pending if (e.get('condition') or (None,))[0] == 'hazard' and not self.valid(e, now)]
        if revoked or self._expired_hazards:
            # Expiry ends permission to play, not the cooldown for the same evidence.
            active = {(h['idx'], h['kind'], h['evidence_epoch']) for h in self.hazard.view(now)}
            for event in revoked:
                key, episode = event['key'], event['condition'][1]
                if self.sent.get(key) == event['at']:
                    del self.sent[key]
                    if now >= event['expires_at']:
                        self._expired_hazards[episode] = event['at']
            self._expired_hazards = {episode: at for episode, at in self._expired_hazards.items()
                                     if episode in active and now - at < HAZARD_COOLDOWN_S}
        revoked_ids = {e['id'] for e in revoked}
        self.pending = deque((e for e in self.pending if e['id'] not in revoked_ids), maxlen=48)

    def _hazard_told(self, now, idx, here, kind):
        """Was the same car, or another one at the same spot, called moments ago and heard to the end?

        A car beside the track says nothing about one stopped on it, so for another car that call covers only its own kind."""
        length = num(self.metadata.get('track_length_m'))
        return any(now - at < HAZARD_COOLDOWN_S
                   and (car == idx or said in ('hazard_slow_ahead', kind) and None not in (length, here, place)
                        and abs((here - place + .5) % 1 - .5) * length <= HAZARD_PLACE_M + .001)
                   for at, car, place, said in self.hazards_told.values())

    def ingest(self, sample, run_id, now, metadata=None, *, game=None):
        incoming_game = game if game in ('iracing', 'lmu') else (metadata or {}).get('game')
        incoming_game = incoming_game if incoming_game in ('iracing', 'lmu') else None
        game_changed = (incoming_game is not None and self.source_game is not None
                        and incoming_game != self.source_game)
        before_gap = None
        if (game_changed or self.run_id != run_id or self.last_sample is not None and
                (now - self.last_sample > .5 or sample['session_time'] < self.latest.get('session_time', 0))):
            same_run = (not game_changed and self.run_id == run_id
                        and sample['session_time'] >= self.latest.get('session_time', 0))
            short_gap = (same_run and self.last_sample is not None and 0 <= now-self.last_sample <= 2.
                         and sample['session_time'] - self.latest.get('session_time', 0) <= 2.
                         and self.latest.get('is_replay') is False and self.latest.get('on_track') is True)
            if short_gap:
                before_gap = self.latest
            self.reset(keep_run=same_run, keep_flags=short_gap)
        self.run_id = run_id
        if incoming_game is not None:
            self.source_game = incoming_game
        if metadata is not None:
            self.metadata = dict(metadata)
            self.metadata_at = now
            self.qualifying = 'qual' in str(metadata.get('session_type') or '').lower()
            self.open_qualifying = is_open_qualifying(metadata)
            self.quali_traffic.ingest(metadata, sample, now)
        # LMU can hold scoring between metadata refreshes. Do not reuse the
        # last position until a new scoring row replaces this private copy.
        held = self.source_game == 'lmu' and (sample.get('lmu_scoring_held') is True
                                              or self.metadata.get('position_source') == 'HELD')
        if held:
            self._hold_traffic()
        previous = self.latest
        self.lap_safety_revoked = False
        self.latest, self.last_sample = dict(sample), now
        self.reentry_approach.update(self, sample, metadata, now)
        self.fast_class_pass.update(self, sample, metadata, now)
        if sample.get('is_replay') is not False or sample.get('on_track') is not True:
            self.pending.clear()
            self.blue_since, self.blue_called = None, False
            self.blue_quiet_at = self.blue_late = self.blue_unknown_at = None
            self.blue_start = self.blue_from = self.blue_ended = self.blue_bits = None
            self.blue_behind = {}  # car -> when it was last seen behind
            self.blue_seen = {}    # car -> when its place was last known
            self.traffic.reset()
            self.hazard.reset()
            self.pit_box.reset()
            return
        if metadata is not None and not held:
            if sample.get('on_pit_road') is False and sample.get('session_state') == 4 and not int(sample.get('session_flags') or 0) & 0xC119:
                self.traffic.ingest(metadata, now)
            else:
                self.traffic.reset()
        if sample.get('on_pit_road') is not False or sample.get('session_state') != 4 or int(sample.get('session_flags') or 0) & 0xC119:
            self.traffic.reset()
        self._qualifying_gap(sample, now)
        if self.traffic_enabled:
            nearby = self.traffic.view(now)['nearby']
            # A short blue may clear before any flag is issued. Revoke only
            # the pending attempt, so a still-closing car can qualify again.
            if int(num(sample.get('session_flags')) or 0) & 0x20:
                for event in tuple(self.pending):
                    if event['key'] != 'traffic_faster_behind' or now >= event['expires_at']:
                        continue
                    idx = (event.get('car') or (None,))[0]
                    if idx is None or not self._blue_covers_approach(idx, sample, now):
                        continue
                    receipt = self._deliveries.get(event['id'])
                    if receipt and not receipt.get('started') and not receipt['completed']:
                        self.pending.remove(event)
                        key = (event['key'], idx)
                        if self.sent.get(key) == event['at']:
                            del self.sent[key]
            for car in nearby:
                # One call for one approach. It starts again once the car got past or dropped back.
                for said in [k for k in self.car_calls if k[0] == car['idx']]:
                    gap = car['gap_estimate_s']
                    if said in self.traffic_call_gaps:
                        threshold = self.traffic_call_gaps[said] + TRAFFIC_REARM_S
                        self.traffic_call_gaps[said] = min(self.traffic_call_gaps[said], gap)
                    else:
                        threshold = CLOSE_REARM_S if said[1].startswith('close') else TRAFFIC_REARM_S
                    if not said[1].endswith(car['side']) or gap >= threshold:
                        del self.car_calls[said]
                        self.traffic_call_gaps.pop(said, None)
            packs = self.traffic_packs(nearby)
            for car in nearby:
                key = car['call_key'] or car.get('close_key')
                if not key or (car['idx'], key) in self.car_calls:
                    continue
                if key == 'traffic_faster_behind' and self._blue_covers_approach(car['idx'], sample, now):
                    continue
                side = CLASS_CALL_SIDES.get(key)
                if side and self.class_notice_recent(car['idx'], side, sample['session_time']):
                    continue
                if car['call_key']:
                    contacts = packs.get(car['idx'], (car['idx'],)) if key == 'traffic_faster_behind' else (car['idx'],)
                    if key == 'traffic_faster_behind' and any(e['key'] == key and
                            set(contacts).intersection((e.get('class_notice') or {}).get('cars', ()))
                            and self.valid(e, now) for e in self.pending):
                        continue
                    group = f"traffic_{car['side']}_{min(contacts)}" if side else 'traffic_' + car['side']
                    event = self.emit(key, now, priority=2, ttl=2, condition=('traffic', (car['idx'], key)),
                                      cooldown=30, group=group)
                else:
                    event = self.emit(key, now, priority=2, ttl=2, condition=('close', car['idx']), cooldown=20, group='traffic_behind')
                if event:
                    event['car'] = (car['idx'], key)
                    if side:
                        self.track_delivery(event, class_notice=(contacts, side))
                    elif car['call_key'] == 'traffic_lapping_behind':
                        self.track_delivery(event)
                    if car['call_key'] and car['side'] == 'behind':
                        self._name_behind(event, contacts, nearby)
            near = {car['idx'] for car in self.traffic.view(now)['nearby']}
            self.car_calls = {k: v for k, v in self.car_calls.items() if k[0] in near}
            self.traffic_call_gaps = {k: v for k, v in self.traffic_call_gaps.items() if k in self.car_calls}
        self._check_hazards(sample, metadata, now, held)
        # A call left out leaves the queue when it would have ended. A danger that no longer holds on this sample just did.
        self.pending = deque((e for e in self.pending if now < e.get('unsaid_until', math.inf)), maxlen=48)
        for hazard in self.hazard.view(now)[:1]:
            episode = hazard['idx'], hazard['kind'], hazard['evidence_epoch']
            if episode not in self._expired_hazards:
                event = self.emit(hazard['kind'], now, priority=2, ttl=3, condition=('hazard', episode),
                                  cooldown=HAZARD_COOLDOWN_S, group='hazard')
                if event:
                    self.track_delivery(event)
                    place = now, hazard['idx'], num(hazard.get('distance_pct')), hazard['kind']
                    self._deliveries[event['id']]['hazard'] = place
                    if self._hazard_told(*place):
                        event['already_heard'] = True
        flags = num(sample.get('session_flags'))
        old_flags = self._flag_observation if self._flag_observed_at is not None and 0 <= now-self._flag_observed_at <= 2. else None
        if flags is not None:
            self._flag_observation, self._flag_observed_at = flags, now
        self._blue_flag(sample, now)
        if sample.get('on_pit_road') is True and previous.get('on_pit_road') is not True:
            for event in self.pending:
                if event['key'] == 'repair':
                    event.update(variant=1, text=STATIC_CALLS['repair'][1])
        if flags is not None:
            rising = int(flags) & ~int(old_flags or 0)
            # A waiting local warning belongs to the current flag episode.
            # End it at the first observed clear or on transition to a full-course caution.
            if flags != old_flags:
                ended = set()
                if not int(flags) & LOCAL_YELLOW or int(flags) & FULL_COURSE_CAUTION:
                    ended.add('yellow')
                if not int(flags) & 0x40:
                    ended.add('debris')
                if not int(flags) & FULL_COURSE_CAUTION:
                    ended.add('caution')
                if ended and any(e['key'] in ended for e in self.pending):
                    self.pending = deque((e for e in self.pending if e['key'] not in ended), maxlen=48)
            table = [(0x1, 'finish', 2), (0x2, 'white', 2), (0x10, 'red', 2),
                     (0x40, 'debris', 2), (0x10000, 'black', 2), (0x20000, 'dq', 2),
                     (0x100000, 'repair', 2), (0x200, 'one_to_green', 1),
                     (0x800, 'ten_laps', 1), (0x1000, 'five_laps', 1),
                     (0x20000000, 'start_ready', 1), (0x40000000, 'start_set', 2)]
            for bit, key, priority in table:
                if key in ('repair','debris','red'):
                    if not int(flags) & bit:
                        if key in self.flag_episodes:
                            self.flag_episodes.pop(key,None)
                            self.pending = deque((e for e in self.pending if e['key'] != key),maxlen=48)
                    elif rising & bit or self._flag_retry_due(key,now):
                        event = self.emit(key,now,priority=priority,condition=('flag',bit),
                                          cooldown=0 if key=='debris' or not rising & bit else 10)
                        self._track_flag_episode(event,key,now,fresh=bool(rising & bit))
                    continue
                if key == 'white':
                    if int(flags) & bit and not self.white_completed and now >= self.white_until:
                        event = self.emit(key, now, priority=priority, condition=('flag', bit), cooldown=0)
                        if event:
                            self.white_until = event['expires_at']
                            self.track_delivery(event)
                    continue
                if key == 'black':
                    self._black_flag(bool(int(flags) & bit), num(previous.get('session_flags')), now)
                    continue
                if key == 'finish':
                    session = str(self.metadata.get('session_type') or '').strip().lower()
                    if flags and int(flags) & bit and session and session != 'race' and not self.finish_issued:
                        event = self.emit(key, now, priority=priority, condition=('flag', bit), cooldown=10)
                        self.finish_issued = event is not None
                    continue  # The race uses the driver's own finish crossing.
                if rising & bit:
                    # Every flag is the sim's own signal, debris included: while it lies there the sim
                    # raises the flag on each approach, and each time it is called (the driver's decision).
                    self.emit(key, now, priority=priority, condition=('flag', bit), cooldown=0 if key=='debris' else 10)
            caution_mask = FULL_COURSE_CAUTION
            yellow_mask = LOCAL_YELLOW
            if int(flags) & caution_mask and not int(old_flags or 0) & caution_mask:
                self.emit('caution', now, priority=2, condition=('flag', caution_mask))
            elif int(flags) & yellow_mask and not int(old_flags or 0) & (yellow_mask | caution_mask):
                self.emit('yellow', now, priority=2, condition=('flag', yellow_mask))
        state = num(sample.get('session_state'))
        is_race = str(self.metadata.get('session_type', '')).lower() == 'race'
        # Green only starts the race (the driver's decision): never in practice or qualifying, never
        # after a caution, and never again when the link resets mid-race. LMU keeps the green bit
        # up for the whole green phase, so a reconnect would otherwise announce it again.
        if is_race and state in (1, 2, 3):
            self.start_armed = True
        if (self.start_armed and state == 4 and flags is not None and int(flags) & (0x4 | 0x80000000)
                and not int(flags) & (0xC000 | 0x10)):
            self.start_armed = False
            self.emit('green', now, priority=2, condition=('flag', 0x4 | 0x80000000), cooldown=10)
        if is_race and state in (1, 2, 3) and not self.briefed:
            self.briefed = True
            self.emit('briefing', now, self.briefing(), ttl=120, condition=('pre_race', None), cooldown=3600)
        if state == 4 and previous.get('session_state') in (1, 2, 3) and flags is not None and not int(flags) & (0x4 | 0x80000000):
            self.start_notice_at = now + START_NOTICE_S
        if ((state != 4 or flags is not None and int(flags) & (0x4 | 0x80000000))
                and any(e['key'] == 'race_started' for e in self.pending)):
            for event in [e for e in self.pending if e['key'] == 'race_started']:
                self.pending.remove(event)
                receipt = self._deliveries.get(event['id']) or {}
                if not receipt.get('started') and not receipt.get('completed'):
                    self.sent.pop('race_started', None)  # withdrawn before it was needed: a later start may say it
        if self.start_notice_at is not None:
            if state != 4 or flags is not None and int(flags) & (0x4 | 0x80000000):
                self.start_notice_at = None  # The green says it itself.
            elif now >= self.start_notice_at:
                self.start_notice_at = None
                self.track_delivery(self.emit('race_started', now, '경기 상태로 전환됐습니다. 출발 신호는 게임에서 확인하세요.', priority=1, cooldown=3600))
        self._pit(sample, previous, now)
        threshold = self.pit_box.ingest(sample, previous, self.metadata, now)
        if threshold is not None and self.pit_box_enabled:
            self.emit(f'pit_box_{threshold}', now, priority=2, ttl=.8,
                      condition=('pit_box', threshold), cooldown=0, group='pit_box')
        # Only changes with a current, explicit endpoint can bridge the missing samples.
        baseline = before_gap or previous
        self._laps(sample, baseline, now)
        self._defer_lap(now)
        self._position(sample, now)
        self._warnings(sample, previous, now, warning_before=baseline)
        self._weather(sample, now)
        self._results(sample, baseline, now, metadata)
        if self.damage_check_at is not None and now >= self.damage_check_at:
            self.damage_check_at = None
            warnings = num(sample.get('engine_warnings'))
            # Only the absence of the repair signals is stated, never the absence of damage.
            if warnings is not None and flags is not None and not int(warnings) & 0x180 and not int(flags) & 0x100000:
                self.say('no_repair', now, role='race', condition=('racing', None), cooldown=120, ttl=12)
        remaining = num(sample.get('session_time_remaining_s'))
        old_remaining = num(baseline.get('session_time_remaining_s'))
        if remaining is not None:
            timer = next((e for e in self.pending if e['group']=='time_remaining'), None)
            if timer and (timer['condition'] or (None,))[0]=='time_left':
                threshold, tolerance = timer['condition'][1]
                if (state != 4 or remaining <= 0 or remaining > threshold or now - timer['at'] >= 90
                        or timer.get('speech_text') == SHORT_TIME and remaining >= 60):
                    self.pending.remove(timer)
                elif ((remaining < threshold - tolerance or now >= timer['expires_at'])
                      and (voiced := self._voiced(timer, now)) != 'playing'):
                    # A queued exact number has gone stale. Use a fresh identifier and a prepared reminder.
                    self.pending.remove(timer)
                    if not voiced and tolerance != threshold and old_remaining is not None and remaining <= old_remaining:
                        reminder = SHORT_TIME if remaining < 60 else speech_fields('time_remaining', 2)['spoken_text']
                        self.emit(timer['key'], now, reminder,
                                  ttl=min(90 - (now - timer['at']), remaining), condition=('time_left', (threshold, threshold)),
                                  group='time_remaining', cooldown=0, prepared_only=True, speech_text=reminder)
                        self._supersede(timer)
        if state == 4 and remaining is not None and old_remaining is not None:
            for threshold in (600, 300, 120, 60):
                if old_remaining > threshold >= remaining > 0:
                    tolerance = 10 if threshold <= 120 else 18
                    self.emit(f'time_{threshold}', now, f'경기 시간 약 {threshold // 60}분 남았습니다. 종료 후 마지막 랩은 게임 지시를 확인하세요.',
                              ttl=tolerance, condition=('time_left', (threshold, tolerance)), group='time_remaining', cooldown=3600,
                              speech_text=radio_phrases.build('time_left', 0, min=threshold // 60)['text'])
        laps_left = num(sample.get('session_laps_remaining'))
        old_laps = num(baseline.get('session_laps_remaining'))
        queued = next((e for e in self.pending if e['group'] == 'laps_remaining'), None)
        retry = False
        if queued and (state != 4 or laps_left is None or not 0 < laps_left <= queued['condition'][1]
                       or (now >= queued['expires_at'] or laps_left <= queued['condition'][1] - 1)
                       and self._voiced(queued, now) != 'playing'):
            self.pending.remove(queued)
            retry = (not self._voiced(queued, now) and state == 4 and laps_left is not None and 0 < laps_left <= queued['condition'][1] - 1
                     and now < queued['expires_at'])
        if state == 4 and laps_left is not None and old_laps is not None and 0 < laps_left <= 10:
            count = math.ceil(laps_left)
            crossed = any(old_laps > mark >= laps_left for mark in (10, 5, 2, 1))
            # Prefer the official flag when it carries the same information.
            official = int(flags or 0) & {10: 0x800, 5: 0x1000, 1: 0x2}.get(count, 0)
            if (crossed or retry) and not official:
                basis = '선두' if self.source_game == 'lmu' else '내 차량'
                exact = count in radio_phrases.RANGES['laps']
                self.emit(f'laps_{count}', now, f'{basis} 기준 {count}랩 남았다는 표시입니다.',
                          condition=('laps_left', count), group='laps_remaining', cooldown=3600,
                          ttl=90 if crossed else queued['expires_at'] - now,
                          role='spotter' if exact else 'strategy',
                          speech_text=self.wording('laps_left' if exact else 'laps_to_go', laps=count))
                if retry and not crossed:  # a new mark is a message of its own
                    self._supersede(queued)

    def _tire_advice_allowed(self, sample):
        return (sample.get('on_pit_road') is False and sample.get('session_state') == 4
                and sample.get('finish_status') not in (1, 2, 3) and not self.result
                and not int(num(sample.get('session_flags')) or 0) & 1)

    def _weather(self, sample, now):
        wet, declared = num(sample.get('track_wetness')), sample.get('declared_wet')
        temp = num(sample.get('track_temp_c'))
        if temp is not None:
            if self.temp_reference is None:
                self.temp_reference = temp
            elif abs(temp - self.temp_reference) >= 4:
                self.say('track_temp_down' if temp < self.temp_reference else 'track_temp_up', now,
                         {'deg': abs(temp - self.temp_reference)}, cooldown=300, ttl=30, group='track_temp')
                self.temp_reference = temp
        if wet is None or not 1 <= wet <= 7:  # 1 dry ... 7 extremely wet; 0 is unknown
            self.rain_advice = None
            return
        old, self.wet_level = self.wet_level, wet
        if old is not None and old <= 2 < wet:
            self.say('track_wet_start', now, priority=2, condition=('wet', (3, 7)), cooldown=120, ttl=20, group='track_state')
        elif old is not None and wet <= 2 < old:
            self.say('track_drying', now, condition=('wet', (1, 2)), cooldown=120, ttl=30, group='track_state')
        # Tyre advice needs the sim to allow wets; the current compound decides which way to advise.
        compound, known = sample.get('tire_compound'), self.metadata.get('tire_types_known')
        on_wets = (compound in (self.metadata.get('wet_compounds') or [])) if known and compound is not None else None
        advice = None
        if on_wets:
            advice = 'slick_box' if wet <= 2 else None
        elif on_wets is False and declared is True:
            last = num(sample.get('lap_last_s'))
            slower = (len(self.dry_laps) >= 2 and last is not None and last > 0
                      and last >= statistics.median(self.dry_laps) * 1.05)
            if wet >= 5 or (wet == 4 and slower):
                advice = 'rain_box'
            elif wet >= 3:
                advice = 'rain_prepare'
        elif wet >= 5:
            # An engineer never says "if you are not on wets". Without the fitted
            # compound only the measured track state is reported.
            advice = 'track_very_wet'
        if ((self.rain_heard in ('rain_prepare', 'rain_box') and (wet <= 2 or on_wets is True or declared is False))
                or (self.rain_heard == 'slick_box' and (wet >= 3 or on_wets is False))):
            self.rain_event = self.rain_heard = None
        if advice in TIRE_ADVICE and not self._tire_advice_allowed(sample):
            advice = None
        if advice != self.rain_advice:
            self.rain_advice = advice
            # A call pending across a sample gap may be reused only for the same advice.
            self.pending = deque((e for e in self.pending if e['group'] != 'rain_advice' or e['key'] == advice), maxlen=48)
            if advice and (advice not in TIRE_ADVICE or advice != self.rain_heard):
                event = self.say(advice, now, priority=2 if advice == 'rain_box' else 1, ttl=45,
                                 condition=('rain_advice', advice), cooldown=90, group='rain_advice')
                if event and advice in TIRE_ADVICE:
                    self.rain_event = event['id'], advice

    def _results(self, sample, previous, now, metadata):
        cars = (metadata or {}).get('cars') or []
        own = next((c for c in cars if c.get('idx') == (metadata or {}).get('player_idx')), None)
        lap = num(sample.get('lap_completed'))
        # Standings may lag the line. The lap time has its own immediate call in _laps.
        if (self.qualifying and lap is not None and lap != self.quali_called and self.lap_done_at is not None
                and now - self.lap_done_at >= 1.5):
            best = num(own.get('best_lap_s')) if own else None
            result = None
            if best is not None and best > 0 and own.get('class_id') is not None:
                others = sorted(b for b in (num(c.get('best_lap_s')) for c in cars
                                            if c.get('idx') != own['idx'] and c.get('class_id') == own['class_id']) if b is not None and b > 0)
                ahead = [b for b in others if b < best]
                result = (('quali_result', {'pos': len(ahead) + 1, 'gap': best - ahead[0]}) if ahead
                          else ('quali_p1', {'gap': others[0] - best}) if others else ('quali_alone', {}))
            if result:
                self.quali_called = lap
                key, values = result
                seed = self.variant_counts.get(key, 0)
                screen = radio_phrases.build(key, seed, **values)
                ranges = radio_phrases.PREPARED.get(key, radio_phrases.RANGES)
                # Match the spoken rounding, including the 3.0-second boundary.
                in_range = all(radio_phrases.FORMATS[name](value) in
                               (radio_phrases.FORMATS[name](v) for v in ranges[name])
                               for name, value in values.items())
                spoken = screen if in_range else radio_phrases.build('position_now', seed, pos=values.get('pos', 1))
                # Keep the measured gap on screen. Outside the full-sentence catalog,
                # use existing neutral rank speech (spotter voice); never synthesize.
                # Ranks beyond its catalog also remain visible without automatic TTS.
                self.emit(key, now, screen['text'], role=spoken['engineer'], speech_text=spoken['text'],
                          ttl=40, cooldown=0, condition=('lap', lap), group='quali_result', prepared_only=True)
            elif now - self.lap_done_at >= 3.2:
                self.quali_called = lap
        position, old_lap = num(sample.get('class_position')), num(previous.get('lap_completed'))
        if self.result:
            rank = result_position(sample, metadata or {})
            if not rank['provisional'] or self.result.get('provisional', True):
                if rank['class_position']:
                    self.result.update(class_position=rank['class_position'], provisional=rank['provisional'],
                                       position_source=rank['source'])
            for event in self.pending:
                if event['key'] == 'race_result':
                    event['text'] = self._result_text()
        native = sample.get('finish_status')
        crossed = (int(sample.get('session_flags') or 0) & 0x1 and int(previous.get('session_flags') or 0) & 0x1
                   and previous.get('on_track') is True and lap is not None and old_lap is not None and lap == old_lap + 1)
        finished = native == 1 or (native is None and crossed)
        if (not self.result_called and str(self.metadata.get('session_type', '')).lower() == 'race'
                and finished and not int(sample.get('session_flags') or 0) & 0x20000
                and position is not None and position > 0):
            # LMU confirms our own finish explicitly; other sims use a verified crossing.
            self.result_called = True
            rank = result_position(sample, metadata or {})
            self.result = {'class_position': rank['class_position'], 'at': now,
                           'provisional': rank['provisional'], 'position_source': rank['source']}
            # Reuse an existing neutral chequered clip. Its audio stays valid as
            # live ranks change, including while rendering or already speaking.
            event = self.emit('race_result', now, self._result_text(), role='spotter',
                              speech_text=STATIC_CALLS['finish'][0], prepared_only=True,
                              ttl=40, delay=3, cooldown=3600, priority=2)
            if event is not None:
                # /spotter/prepare already supplies this clip for the selected voice,
                # including short/custom/default fallback. Do not look in radio_audio.
                event.update(cached=True, audio_key='finish')

    def _result_text(self):
        rank = self.result
        label = '현재 클래스' if rank['provisional'] else '공식 클래스'
        suffix = ' (잠정)' if rank['provisional'] else ''
        return f'완주했습니다. {label} {int(rank["class_position"])}위{suffix}.'

    def briefing(self):
        m, s = self.metadata, self.latest
        parts = [f"{m.get('track_name') or '이번 트랙'} 레이스 브리핑입니다."]
        laps = num(m.get('total_laps'))
        seconds = num(m.get('session_duration_s'))
        if laps is not None and 0 < laps < 32767:
            parts.append(f'총 {int(laps)}랩 경기입니다.')
        elif seconds is not None and 0 < seconds < 86400:
            parts.append(f'경기 시간은 {seconds / 60:g}분입니다.')
        position = num(s.get('class_position'))
        if position is not None and position > 0:
            parts.append(f'현재 클래스 순위 표시는 {int(position)}위입니다.')
        fuel = num(s.get('fuel_l'))
        if fuel is not None:
            parts.append(f'연료 {fuel:.1f}리터입니다.')
        limit = num(m.get('pit_speed_limit_kph'))
        if limit is not None:
            parts.append(f'피트 제한속도 {limit:g}킬로미터입니다.')
        temp = num(s.get('track_temp_c'))
        if temp is not None:
            parts.append(f'노면 온도 {temp:.0f}도입니다.')
        parts.append('출발 신호와 페이스랩 지시는 게임에서 확인하세요.')
        return ' '.join(parts)

    def welcome(self, now):
        # Enabling late on the grid should still give a current briefing.
        if (not self.briefing_delivered and self.latest.get('session_state') in (1, 2, 3)
                and str(self.metadata.get('session_type', '')).lower() == 'race'
                and self.last_sample is not None and 0 <= now - self.last_sample < .5
                and not any(e['key'] == 'briefing' and self.valid(e, now) for e in self.pending)):
            self.emit('briefing', now, self.briefing(), ttl=120, condition=('pre_race', None), cooldown=120)

    def _pit(self, s, p, now):
        pit, old = s.get('on_pit_road'), p.get('on_pit_road')
        if pit is False and self.pit_service_issued:
            self.pit_service_issued.clear()
            self.pending = deque((e for e in self.pending if e['group'] != 'pit_service'), maxlen=48)
        if pit is True and old is False:
            self.emit('pit_enter', now, priority=2, condition=('pit', True), cooldown=5)
        if pit is False and old is True:
            self.emit('pit_exit', now, priority=2, condition=('pit', False), ttl=5, cooldown=5)
        speed, limit = num(s.get('speed_mps')), num(self.metadata.get('pit_speed_limit_kph'))
        if pit is True and speed is not None and limit is not None and speed * 3.6 > limit + PIT_SPEED_MARGIN_KPH:
            self.emit('pit_speed', now, priority=2, ttl=3, condition=('overspeed', None), cooldown=8)
        warnings, old_warnings = num(s.get('engine_warnings')), num(p.get('engine_warnings'))
        if pit is True and warnings is not None and old_warnings is not None and int(old_warnings) & 0x10 and not int(warnings) & 0x10:
            self.emit('limiter_off', now, priority=2, condition=('limiter_off', None), cooldown=10)
        status = num(s.get('pit_service_status'))
        if pit is True and status is not None and status != p.get('pit_service_status'):
            key = {1: 'service_start', 2: 'service_done', 100: 'stall_left', 101: 'stall_right',
                   102: 'stall_forward', 103: 'stall_back', 104: 'stall_angle', 105: 'service_unavailable'}.get(int(status))
            if status in (1, 2):
                if status not in self.pit_service_issued and 2 not in self.pit_service_issued:
                    event = self.emit(key, now, priority=2, condition=('service', status), cooldown=0, group='pit_service')
                    if event:
                        self.pit_service_issued.add(status)
            elif key:
                self.emit(key, now, priority=2, condition=('service', status), cooldown=5)
        tow, old_tow = num(s.get('tow_time_s')), num(p.get('tow_time_s'))
        if tow is not None and tow > 0 and old_tow is not None and old_tow <= 0:
            # The countdown changes while queued, and short/long tows fall
            # outside the prepared numeric catalog. Use the existing neutral
            # recording; never synthesize a stale countdown during a drive.
            self.emit('tow', now, f'견인 중입니다. 표시된 남은 시간은 약 {tow:.0f}초입니다.', condition=('tow', None),
                      speech_text=speech_fields('tow')['spoken_text'], prepared_only=True)
        if tow is not None and tow > 0:
            for event in self.pending:
                if event['key'] == 'tow':
                    event['text'] = f'견인 중입니다. 표시된 남은 시간은 약 {tow:.0f}초입니다.'

    def _laps(self, s, p, now):
        lap, old_lap = num(s.get('lap_completed')), num(p.get('lap_completed'))
        incidents, old_incidents = num(s.get('incidents')), num(p.get('incidents'))
        dirty = s.get('on_pit_road') is True or (incidents is not None and old_incidents is not None and incidents != old_incidents)
        if lap is not None and old_lap is not None and lap == old_lap + 1:
            self.lap_done_at = now
            self.pending_lap = {'lap': lap, 'at': now, 'old_last': p.get('lap_last_s'),
                                'old_best': p.get('lap_best_s'), 'clean': not self.tainted and not dirty}
            self.tainted = False
        elif lap != old_lap:
            self.pending_lap = None
            self.tainted = False
        if self.source_game == 'lmu':
            self._revoke_lmu_lap(s, p)
            if self._revoked_lap and self._revoked_lap is self._last_dry_lap:
                self.dry_laps.pop()
                self._last_dry_lap = None
        completed = self.pending_lap
        if completed and lap == completed['lap']:
            last = num(s.get('lap_last_s'))
            current, old_current = num(s.get('lap_current_s')), num(p.get('lap_current_s'))
            timer_reset = current is not None and old_current is not None and current < 3 and old_current > current + 5
            if timer_reset:
                completed['timer_reset'] = True
            # A reset may precede publication of the new time. Never read
            # the previous lap back while the scoring row still belongs to it.
            repeat = completed.get('timer_reset') and last == completed['old_last']
            if repeat and 'lap_workload_in_s' in s:
                own = next((car for car in self.metadata.get('cars') or []
                            if car.get('idx') == self.metadata.get('player_idx')), {})
                repeat = (own.get('lap_completed') == lap and num(own.get('last_lap_s')) == last
                          and position_observation(self.metadata, s.get('session_time'))['status'] == 'CURRENT')
            if now - completed['at'] > 3:
                self.pending_lap = None
            elif last is not None and 0 < last < 3600 and (last != completed['old_last'] or repeat):
                self.pending_lap = None
                # The whole lap in one call, so its parts do not crowd each other out:
                # the time (or the session best), the pace against recent laps, the place.
                best, old_best = num(s.get('lap_best_s')), num(completed['old_best'])
                record = (completed['clean'] and best is not None and abs(last - best) < .02
                          and old_best is not None and best < old_best - .01)
                key = 'personal_best' if record else 'lap_time'
                parts = [self.wording('personal_best_read' if record else 'lap_time_read', lap=last)]
                categories = [category(key)]
                screen = [f'이번 세션 최고 기록입니다. {duration(last)}.' if record else f'{int(lap)}랩, {duration(last)}입니다.']
                # Replace only when appending a clean lap. Exposing an older tail
                # in between would make stint tracking count that lap twice.
                if completed['clean'] and self._revoked_lap:
                    self.laps.pop()
                    self._revoked_lap = None
                if completed['clean'] and not record and len(self.laps) >= 3:
                    delta = last - statistics.median(l['time'] for l in self.laps)
                    if abs(delta) >= .7:
                        parts.append(self.wording('pace_slower_by' if delta > 0 else 'pace_faster_by', loss=abs(delta)))
                        categories.append(category('pace_detail'))
                        screen.append(f'이전 {len(self.laps)}개 완주랩의 중앙 기록보다 {abs(delta):.2f}초 {"느립니다" if delta > 0 else "빠릅니다"}.')
                # Position scoring often catches up just after the line. Keep lap
                # calls about the completed lap; the settled position has its own call.
                window = num(s.get('speech_window_s'))
                # Without a forecast, keep the official number separate from
                # optional pace commentary. Keep mixed calls on long straights.
                live_time = 'lap_workload_in_s' in s and allowed(category(key), self.alerts, self.wall_alerts)
                compact_lap = ((live_time and window is None)
                               or lap_traffic_context(self.metadata, s.get('session_time'), immediate=live_time)
                               in ('REAR_ONLY', 'FRONT_NEAR')
                               or not speech_ok(s) or (window is not None and window < speech_seconds(' '.join(parts)) + .5))
                if compact_lap:
                    # Existing complete numeric recording, with its normal voice
                    # selection. Preserve the two-second start deadline and do not
                    # interrupt a sentence after it starts.
                    parts = [radio_phrases.build('personal_best_read' if record else 'lap_time_read', 0, lap=last)['text']]
                    categories, screen = categories[:1], screen[:1]
                remaining = completed['at'] + LAP_CALL_START_S - now
                event = None
                if remaining > 0:
                    event = self.emit(key, now, ' '.join(screen), ttl=remaining,
                              condition=('lap', lap), group='lap_time', cooldown=0,
                              speech_text=' '.join(parts), speech_parts=parts, part_categories=categories, screen_parts=screen,
                              immediate=True)
                token = f'{self.run_id}:lap:{int(lap)}:{completed["at"]}'
                if event:
                    if live_time:
                        event['condition'] = ('official_lap', (lap, last, best if record else None))
                    event['lap_delivery_key'] = token
                    event['lap_content'] = ('numeric_only' if event['alert_categories'] == [category(key)]
                                            and len(event.get('speech_parts') or [event.get('speech_text')]) == 1 else 'mixed')
                if completed['clean']:
                    self.deferred_lap = dict(run_id=self.run_id, game=self.source_game, lap=lap,
                        time_s=last, best_s=best if record else None, key=key, token=token,
                        original_id=event['id'] if event else None, deferred_id=None, started_id=None,
                        ready_at=completed['at']+LAP_CALL_START_S,
                        expires_at=completed['at']+(40. if record else 25.),
                        text=screen[0], speech=radio_phrases.build('personal_best_read' if record else 'lap_time_read',0,lap=last)['text'],
                        promoted=False)
                    if event:
                        self.track_delivery(event)
                if completed['clean']:
                    self.laps.append({'lap': lap, 'time': last, 'incidents': incidents})
                    wet = num(s.get('track_wetness'))
                    if wet is not None and 1 <= wet <= 2:
                        self.dry_laps.append(last)
                        self._last_dry_lap = self.laps[-1]
                    recent = list(self.laps)[-3:]
                    if (len(recent) == 3 and all(b['lap'] == a['lap'] + 1 for a, b in zip(recent, recent[1:]))
                            and max(l['time'] for l in recent) - min(l['time'] for l in recent) <= .3):
                        spread = max(l['time'] for l in recent) - min(l['time'] for l in recent)
                        self.say('consistent', now, {'gap': max(.1, spread)}, condition=('lap', lap), delay=6, cooldown=300, ttl=40)
        self.tainted = self.tainted or dirty
        if incidents is not None and old_incidents is not None and incidents > old_incidents:
            limit = next_incident_limit(self.metadata, incidents)
            # Outside the recorded numbers the plain call still sounds.
            if limit is not None and limit - incidents in range(1, 9) and incidents in range(1, 41):
                built = radio_phrases.build('incident_limit', self.variant_counts.get('incident_limit', 0),
                                            points=incidents, left=limit - incidents)['text']
                screen = built
                if num(self.metadata.get('incident_penalty')) is not None:
                    kind = '페널티' if limit != num(self.metadata.get('incident_limit')) else '실격'
                    screen = f'인시던트 {int(incidents)}점 · {kind} {int(limit)}점까지 {int(limit - incidents)}점'
                self.emit('incident_limit', now, screen, role='race', speech_text=built,
                         priority=2 if limit - incidents <= 4 else 1, condition=('incident_limit', (incidents, limit)),
                         ttl=90, cooldown=0, group='incident')
            else:
                self.emit('incident', now, f'인시던트 누적 {int(incidents)}점입니다.', condition=('incidents', incidents), cooldown=8)
            if incidents - old_incidents >= 2:
                self.damage_check_at = now + 4
            if incidents >= 4:
                clean_laps = [l for l in self.laps if l is not self._revoked_lap]
                recent = [l['incidents'] for l in clean_laps if l['incidents'] is not None]
                if len(clean_laps) >= 2 and recent and incidents - min(recent) >= 4:
                    self.emit('incident_coaching', now, '최근 완주랩 사이에 인시던트가 늘었습니다. 원인은 아직 확인되지 않았습니다. 다음 랩은 평소보다 여유를 두고 달리고, 주행 후 문제 구간을 함께 확인하겠습니다.', role='coach', delay=6, cooldown=180, condition=('racing', None))

    def _defer_lap(self, now):
        candidate = self.deferred_lap
        if not candidate:
            return
        if (candidate['run_id'] != self.run_id or candidate['game'] != self.source_game
                or self.latest.get('lap_completed') != candidate['lap'] or now >= candidate['expires_at']
                or self.latest.get('on_pit_road') is True or self.latest.get('session_state') != 4
                or num(self.latest.get('lap_last_s')) != candidate['time_s']
                or candidate['best_s'] is not None and num(self.latest.get('lap_best_s')) != candidate['best_s']):
            self.deferred_lap = None
            return
        if candidate['promoted'] or candidate['started_id'] or now < candidate['ready_at']:
            return
        candidate['promoted'] = True
        event = self.emit(candidate['key']+'_deferred',now,candidate['text'],
            ttl=candidate['expires_at']-now,condition=('deferred_lap',candidate['token']),
            group='lap_time',cooldown=0,prepared_only=True,speech_text=candidate['speech'],
            alert_category=category(candidate['key']))
        if event:
            candidate['deferred_id'] = event['id']
            event.update(deferred_lap=True,lap_content='numeric_only',lap_delivery_key=candidate['token'],
                         original_event_id=candidate['original_id'],completed_lap=candidate['lap'])
            if self.qualifying:
                event['result_lap'] = int(candidate['lap'])
            self.track_delivery(event)

    def _black_flag(self, active, old_flags, now):
        if not active:
            if self.black_event is not None:
                self.pending = deque((e for e in self.pending if e['id'] != self.black_event), maxlen=48)
            self.black_event = self.black_seen_at = None
            self.black_completed = False
            return
        # Across a short data gap keep an outstanding call and its playback receipt.
        # After the normal flag lifetime an unobserved clear/new penalty is possible.
        first = self.black_seen_at is None
        expired_gap = not first and now - self.black_seen_at >= BLACK_CALL_S
        self.black_seen_at = now
        if expired_gap:
            self.black_completed = False
        if self.black_completed or (not first and not expired_gap and old_flags is not None and int(old_flags) & 0x10000):
            return
        if any(e['id'] == self.black_event and now < e['expires_at'] for e in self.pending):
            return
        event = self.emit('black', now, priority=2, condition=('flag', 0x10000), cooldown=0, ttl=BLACK_CALL_S)
        self.black_event = event['id'] if event else None

    def _position(self, s, now):
        if str(self.metadata.get('session_type') or '').strip().lower() != 'race':
            self.position_candidate = self.position_since = None
            self.position_changed = False
            if any(e['key'] == 'position' for e in self.pending):
                self.pending = deque((e for e in self.pending if e['key'] != 'position'), maxlen=48)
            return
        position = self.current_position()
        if position != self.position_candidate and any(e['key'] == 'position' for e in self.pending):
            self.pending = deque((e for e in self.pending if e['key'] != 'position'), maxlen=48)
            # A missing score invalidates the old call but leaves an unheard
            # change to be reconsidered after a new stable scoring interval.
            self.position_changed = True
        if s.get('session_state') != 4 or position is None or position <= 0:
            self.position_candidate = self.position_since = None
            return
        if position != self.position_candidate:
            old = self.position_candidate
            self.position_candidate, self.position_since = position, now
            if old is not None or 'position_confirmed' in s and self.position_said != position:
                self.position_changed = True
        elif s.get('on_pit_road') is True:
            # Places fall one after another during a stop; the place is said once, back on track.
            self.position_since = now
        elif now - self.position_since >= self.POSITION_SETTLE_S and getattr(self, 'position_changed', False):
            if not self.allows('position'):
                self.position_changed = False
                return
            if now - self.sent.get('position', -math.inf) < 15:
                return
            said = self.position_said
            if said == position:
                self.position_changed = False
                return
            if any(e.get('position_value') == position and self.valid(e, now) for e in self.pending):
                return
            # A scoring correction or a pit cycle is not an observed overtake.
            wording = ('position_now' if 'position_confirmed' in s or self.metadata.get('game') == 'iracing'
                       or said is None or said == position else 'position_up' if position < said else 'position_down')
            event = self.emit('position', now, (f'현재 클래스 {int(position)}위입니다.', f'클래스 순위, {int(position)}위입니다.'), condition=('position', position), group='position', cooldown=15, ttl=POSITION_CALL_S,
                              speech_text=self.wording(wording, pos=position))
            if event is not None:
                self.position_changed = False

    def _warnings(self, s, p, now, *, warning_before=None):
        warning, old = num(s.get('engine_warnings')), num((warning_before or p).get('engine_warnings'))
        if warning is not None and old is not None and num(s.get('speed_mps')) is not None and s['speed_mps'] > 2:
            for bit, key in [(1, 'water_temp'), (2, 'fuel_pressure'), (4, 'oil_pressure'), (0x40, 'oil_temp'), (0x80, 'mandatory_repair'), (0x100, 'optional_repair')]:
                if int(warning) & bit and not int(old) & bit:
                    self.emit(key, now, priority=2, condition=('warning', bit), cooldown=90)
                    self.emit(key + '_detail', now, '차량 경고가 켜졌습니다. 경고 종류와 계기판을 확인하고 피트 또는 주행 중단 여부를 판단하세요. 이 신호만으로 고장 원인은 확정할 수 없습니다.', role='race', delay=5, condition=('warning', bit), cooldown=180, speech_key='warning_detail')
        fuel, before = num(s.get('fuel_l')), num(p.get('fuel_l'))
        if fuel is not None and before is not None and fuel > before + .2:
            self.fuel_low_stage = 0                         # refuelled: a new stint
        # Said twice a stint at most: with about half a lap of this car's fuel left, and when nearly dry.
        stage = 2 if fuel is not None and fuel < FUEL_LOW_MIN_L else 1 if fuel is not None and fuel < fuel_low_limit(s) else 0
        if stage > self.fuel_low_stage and fuel >= 0 and s.get('session_state') in (4, 5) and not int(s.get('session_flags') or 0) & 1:
            self.fuel_low_stage = 2 if fuel_low_limit(s) <= FUEL_LOW_MIN_L else stage
            self.emit('fuel_low', now, priority=2, condition=('low_fuel', None), cooldown=0)

    def _blue_flag_active(self, sample, now):
        flags = num(sample.get('session_flags'))
        if (flags is None or not int(flags) & 0x20 or self.qualifying
                or sample.get('session_state') != 4 or sample.get('on_pit_road') is not False):
            return False
        if str(self.metadata.get('session_type') or '').lower() != 'race':
            return True
        completed = num(sample.get('lap_completed'))
        if completed is not None and completed >= 1:
            return True
        # At the start the SDK can briefly raise blue even though the driver has
        # no lapping traffic. A late starter can still have a genuine first-lap
        # blue: require fresh measured total progress AND a nearby car behind.
        # This only confirms an existing flag; traffic never creates a flag.
        if self.metadata_at is None or not 0 <= now - self.metadata_at < 2:
            return False
        cars = self.metadata.get('cars') or []
        own = next((car for car in cars if car.get('idx') == self.metadata.get('player_idx')), {})
        own_progress = progress(own)
        if own_progress is None:
            return False
        for car in cars:
            if car.get('idx') == own.get('idx'):
                continue
            other_progress = progress(car)
            if other_progress is None:
                continue
            relative = other_progress - own_progress
            behind = (relative + .5) % 1 - .5
            if relative > .5 and -.1 <= behind <= 0:
                return True
        return False

    def _blue_covers_approach(self, idx, sample, now):
        if not self.allows('blue') or not self._blue_flag_active(sample, now):
            return False
        # Give the official flag its hold interval. Once issued, only its
        # identified contacts yield; new arrivals can still be announced.
        if not self.blue_called:
            return now - self.sent.get('blue', -math.inf) >= 10
        # A call left out covers them until its turn comes: whoever it would have named first then gets the approach call.
        return any(event['key'] == 'blue' and now < event['expires_at'] and 'unsaid_until' not in event
                   and idx in (event.get('class_notice') or {}).get('cars', ())
                   for event in self.pending)

    def _name_behind(self, event, contacts, nearby):
        self._deliveries[event['id']]['behind'] = tuple(
            c['idx'] for c in nearby if c['side'] == 'behind' and c['idx'] in contacts and c['gap_estimate_s'] <= TOLD_GAP_S)

    def _blue_cars(self, now, within):
        """Cars behind a blue flag can be for: another class not known to be slower, or a lap ahead in any class."""
        return [c['idx'] for c in self.traffic.view(now)['nearby'] if c['side'] == 'behind' and c['gap_estimate_s'] <= within
                and (c.get('kind') in ('faster_class', 'lapping_car', 'other_class') or (c.get('laps_ahead') or 0) >= 1)]

    def _heard_behind(self, cars, sample, now):
        # Counted to the moment the call was due: a car still behind under the same flag is no news later on.
        due = sample['session_time'] - (now - (self.blue_quiet_at or now))
        return all(due - self.behind_told.get(idx, -math.inf) <= TOLD_S for idx in cars)

    def _blue_blinked(self, now):
        """The flag went out for a moment only, and every car a new call could be about was named since it came out."""
        if (self.blue_from is None
                or any(self.behind_told.get(idx, -math.inf) < self.blue_from for idx in self.traffic.unmeasured)
                or any(BLUE_LOST_S >= now - seen > 0 for seen in self.blue_seen.values())):
            return False
        return all(
            self.behind_told.get(idx, -math.inf) >= self.blue_from
            for idx, seen in self.blue_behind.items() if now - seen <= BLUE_BEHIND_S)

    def _blue_told(self, sample, now):
        """Has the driver just heard about every car this flag can be for? Unknown traffic never silences it."""
        if self.blue_unknown_at is not None:
            return self.blue_quiet_at is not None and now - self.blue_unknown_at < UNKNOWN_S
        near = self._blue_cars(now, BLUE_NEAR_S)
        # Without a near car, one named before is alongside or gone and the flag is still out.
        return ((bool(near) or self.blue_quiet_at is not None)
                and (self._heard_behind(near, sample, now) or self._blue_blinked(now)))

    def _blue_answered(self, sample, now):
        """The approach call still being said when the flag was called has now named every car the flag was called for."""
        event = next((e for e in self.pending if e['key'] == 'blue' and not e.get('already_heard')), None)
        receipt = self._deliveries.get(event['id']) if event else None
        if receipt and not receipt.get('started') and not receipt['completed'] and receipt.get('behind'):
            called = sample['session_time'] - (now - event['at'])
            if (any(self.behind_told.get(idx, -math.inf) >= called for idx in receipt['behind'])
                    and self.traffic.view(now).get('available') is True
                    and self._heard_behind((*receipt['behind'], *self._blue_cars(now, BLUE_NEAR_S)), sample, now)):
                event['already_heard'], self.blue_quiet_at = True, now

    def _blue_flag(self, sample, now):
        for idx in (*self._blue_cars(now, TOLD_GAP_S), *(c['idx'] for c in self.traffic.view(now)['nearby']
                    if c['side'] == 'behind' and (c.get('kind') in ('faster_class', 'lapping_car')
                                                  or (c.get('laps_ahead') or 0) >= 1))):
            self.blue_behind[idx] = now
        for car in self.metadata.get('cars') or ():
            on_track = progress(car) is not None
            if car.get('on_pit_road') is True or on_track and car.get('class_id') is not None:
                self.blue_seen[car.get('idx')] = now
            elif on_track:
                self.blue_seen[car.get('idx')] = now - .001  # there, but nobody knows what it is
            else:
                self.blue_seen.setdefault(car.get('idx'), now - .001)
        # Only the blue flag itself going out can be a blink: on every sample nothing else has changed.
        flags, active, before = num(sample.get('session_flags')), self._blue_flag_active(sample, now), self.blue_bits
        self.blue_bits = int(flags) & ~0x20 if active else None
        out = (flags is not None and sample.get('session_state') == 4 and sample.get('on_pit_road') is False
               and int(flags) == (self.blue_ended[2] if before is None and self.blue_ended else before))
        if not active and not out:
            self.blue_ended = None
        if (num(sample.get('session_flags')) is None and self._flag_observed_at is not None
                and 0 <= now-self._flag_observed_at <= 2. and sample.get('on_pit_road') is False):
            if not self.blue_called:
                self.blue_since = None
            return  # Unknown is not a clear edge; validity still prevents playback.
        if not self._blue_flag_active(sample, now):
            if self.blue_since is not None:
                # Cleared/unknown flags end this episode permanently. An old
                # waiting call must not return when a new brief flag appears.
                self.pending = deque((event for event in self.pending if event['key'] != 'blue'), maxlen=48)
                self.blue_ended = (now, self.blue_start, before) if out and self.blue_start is not None else None
            self.blue_since, self.blue_called = None, False
            self.blue_quiet_at = self.blue_late = self.blue_unknown_at = None
            self.flag_episodes.pop('blue',None)
        elif self.blue_since is None:
            self.blue_since = now
            ended, self.blue_ended = self.blue_ended, None
            self.blue_from = (ended[1] if ended and 0 <= now - ended[0] <= BLUE_GAP_S and ended[2] == self.blue_bits else None)
            self.blue_start = sample['session_time'] if self.blue_from is None else self.blue_from
        else:
            if before != self.blue_bits:
                self.blue_from, self.blue_start = None, sample['session_time']  # another flag came or went
            due = now - self.blue_since >= BLUE_HOLD_S and (not self.blue_called or self._flag_retry_due('blue',now))
            if self.traffic.view(now).get('available') is True:
                self.blue_unknown_at = None
            elif self.blue_unknown_at is None:
                self.blue_unknown_at = now
            told = self._blue_told(sample, now)
            # Left out once, the flag is looked at again on every sample: a car not named yet still raises the call.
            late = not due and self.blue_quiet_at is not None and not told
            if not due and not late:
                self._blue_answered(sample, now)
                return
            if late:
                self.blue_late = self.sent.get('blue', -math.inf)
            fresh = late or not self.blue_called
            event = self.emit('blue', now, priority=2, condition=('blue', self.blue_since), cooldown=10 if fresh and not late else 0)
            self.blue_called = event is not None or self.blue_called
            self._track_flag_episode(event,'blue',now,fresh=fresh)
            if event:
                self._name_behind(event, self._blue_cars(now, TOLD_GAP_S), self.traffic.view(now)['nearby'])
                if told:
                    event['already_heard'] = True
                    self.blue_quiet_at = self.blue_quiet_at or now
                else:
                    self.blue_quiet_at = None
                if self.blue_late is not None:
                    self.sent['blue'] = self.blue_late  # The next flag waits from the call that was left out.
            # A completed blue warning already asks the driver to check behind.
            # Share only confirmed contacts with generic class-approach messages;
            # never suppress side overlap/clear or an unrelated newly arriving car.
            contacts = tuple(c['idx'] for c in self.traffic.view(now)['nearby']
                             if c.get('side') == 'behind' and c.get('kind') in ('faster_class','lapping_car'))
            if event and contacts:
                # Preserve the episode receipt while adding contact information.
                self._deliveries[event['id']]['class_notice'] = (contacts,'behind')
                event['class_notice'] = {'cars':list(contacts),'side':'behind'}

    def _qualifying_gap(self, sample, now):
        if (not self.open_qualifying or not self.traffic_enabled
                or self.quali_traffic_lap == sample.get('lap_number')
                or not self.quali_traffic.current(sample, now)):
            return
        if any(e['group'] == 'quali_traffic' and self.valid(e, now) for e in self.pending):
            return
        result = self.quali_traffic.result
        status = result['status']
        values = {'gap': result['front_s'], 'loss': result['rear_s']} if status == 'window' else {}
        # Numbers describe the proposed gap AT THE LINE, not a command to stop or
        # wait at the line. More than one car can rule out the proposed window.
        self.say('quali_gap_' + status, now, values, ttl=8, cooldown=4, group='quali_traffic',
                 condition=('quali_traffic', (sample.get('lap_number'), dict(result))))

    def control_window(self, sample, text, now):
        """Start a setting trial on a clear straight before the next braking zone."""
        ahead = num(sample.get('workload_in_s'))
        speed = num(sample.get('speed_mps'))
        return (sample.get('on_track') is True and sample.get('is_replay') is False
                and sample.get('on_pit_road') is False and sample.get('session_state') == 4
                and sample.get('track_surface') in (None, 3)
                and (self.lap_done_at is None or now - self.lap_done_at >= LAP_CALL_START_S)
                and not self.result and not self.qualifying and not int(sample.get('session_flags') or 0) & 0xC119
                and sample.get('car_left_right') not in (2, 3, 4, 5, 6)
                and speed is not None and speed > 2 and quiet_window(sample) and speech_ok(sample)
                and (ahead is None or ahead >= speech_seconds(text))
                and not any(car['close'] or car['gap_estimate_s'] <= .7
                            for car in self.traffic.view(now)['nearby']))

    def valid(self, event, now):
        if event.get('control_attempt'):
            attempt = self._deliveries.get(event['id'], {}).get('control_attempt')
            if attempt is None or not attempt.valid(self, self.latest, event, now):
                return False
        if self.lap_safety_revoked and event.get('lap_delivery_key'):
            return False
        if event.get('key') == 'yellow' and not self._local_yellow_allowed():
            return False
        if event.get('key') == 'white' and self.white_completed:
            return False
        if event.get('key') == 'finish' and str(self.metadata.get('session_type') or '').lower() in ('', 'race'):
            return False
        if event.get('key') == 'race_result' and (not self.result
                or str(self.metadata.get('session_type') or '').lower() != 'race'
                or self.latest.get('finish_status') in (2, 3)
                or int(self.latest.get('session_flags') or 0) & 0x20000):
            return False
        if event.get('key') in RACE_START_CALLS and not self._race_start_allowed():
            return False
        if not event_allowed(event, self.alerts, self.wall_alerts):
            return False
        if (self.last_sample is None or not 0 <= now - self.last_sample < .5 or
                self.latest.get('on_track') is not True or self.latest.get('is_replay') is not False
                or event['run_id'] != self.run_id or not event['not_before'] <= now < event['expires_at']):
            return False
        s = self.latest
        if event.get('flag_episode'):
            episode = self.flag_episodes.get(event['key']) or {}
            if episode.get('token') != event['flag_episode'] or episode.get('completed'):
                return False
        if event.get('position_value') is not None and self.current_position() != event['position_value']:
            return False
        kind, value = event.get('condition') or (None, None)
        if kind == 'deferred_lap':
            candidate = self.deferred_lap
            flags = num(s.get('session_flags'))
            return bool(candidate and value == candidate['token'] and candidate['run_id'] == self.run_id
                        and candidate['game'] == self.source_game and s.get('lap_completed') == candidate['lap']
                        and candidate['started_id'] in (None,event['id']) and now < candidate['expires_at']
                        and num(s.get('lap_last_s')) == candidate['time_s']
                        and (candidate['best_s'] is None or num(s.get('lap_best_s')) == candidate['best_s'])
                        and s.get('on_pit_road') is False and s.get('session_state') == 4
                        and flags is not None and not int(flags) & 0xC011)
        if kind == 'reentry_approach':
            return self.traffic_enabled and self.reentry_approach.valid(value, now)
        if kind == 'class_pass':
            return self.traffic_enabled and self.fast_class_pass.valid(value, now)
        if kind == 'race_plan':
            return getattr(self, 'plan_valid', lambda *_: False)(value, now)
        if kind == 'driving_learning':
            return getattr(self,'driving_valid',lambda token,stamp:False)(value,now)
        if kind == 'driving_result':
            return getattr(self,'driving_result_valid',lambda token,stamp:False)(value,now)
        if kind == 'tc_exit':
            return getattr(self,'tc_exit_valid',lambda *_:False)(value, now, event['speech_text'])
        if kind == 'wheelspin':
            return getattr(self,'wheelspin_valid',lambda *_:False)(value, now, event['speech_text'])
        if kind == 'wet_abs':
            return getattr(self,'wet_abs_valid',lambda *_:False)(value, now)
        if kind == 'corner_bias':
            return getattr(self,'corner_bias_valid',lambda *_:False)(value, now)
        if kind == 'control_setting':
            from control_recommendations import FIELDS
            if not self.control_available(value[0]):
                return False
            field=(value[2] if len(value)>2 else None) or FIELDS.get(value[0])
            recommendation = event.get('control_recommendation', {})
            if recommendation.get('timing') == 'pit' and not self.pit_trial_due(s):
                return False
            is_setup=recommendation.get('setup') is True
            ready=(self.setup_advice_allowed and s.get('setup_fixed') is False) if is_setup else self.control_advice_allowed
            return ready and s.get(field) == value[1] and self.control_window(s, event.get('speech_text'), now)
        if kind == 'quali_traffic':
            if (not self.open_qualifying or not self.traffic_enabled or s.get('lap_number') != value[0]
                    or not self.quali_traffic.current(s, now)):
                return False
            current, told = self.quali_traffic.result, value[1]
            return current['status'] == told['status'] and all(
                abs(current.get(key, 0) - told.get(key, 0)) <= 1.
                for key in ('front_s', 'rear_s', 'delay_s'))
        if kind == 'traffic':
            if value[1] == 'traffic_faster_behind' and ((value[0], value[1]) in self.car_calls
                    or self._blue_covers_approach(value[0], s, now)):
                return False
            side = CLASS_CALL_SIDES.get(value[1])
            if side and self.class_notice_recent(value[0], side, s.get('session_time')):
                return False
            return self.traffic_enabled and any(c['idx'] == value[0] and c['call_key'] == value[1]
                                               for c in self.traffic.view(now)['nearby'])
        if kind == 'wet':
            return num(s.get('track_wetness')) is not None and value[0] <= s['track_wetness'] <= value[1]
        if kind == 'rain_advice':
            return self.rain_advice == value and (value not in TIRE_ADVICE or self._tire_advice_allowed(s))
        if kind == 'close':
            return self.traffic_enabled and any(c['idx'] == value and c.get('close') for c in self.traffic.view(now)['nearby'])
        if kind == 'straight':
            if event.get('brief_audio_timing') is not None:
                timing = event['brief_audio_timing']
                generation = timing.get('selection_generation')
                if generation is not None and generation != getattr(self, 'brief_audio_generation', lambda *_: None)(event['engineer']):
                    return False
                required = prepared_speech_budget(timing, event['engineer'], getattr(self, 'brief_playback', None))
                return (straight_speech_fits(s, required, now - self.last_sample)
                        and s.get('on_pit_road') is False and s.get('session_state') == 4
                        and num(s.get('session_flags')) is not None and not int(s['session_flags']) & 0xC119
                        and s.get('car_left_right') not in (2, 3, 4, 5, 6) and quiet_window(s))
            # Legacy events retain their original validity threshold.
            ahead = num(s.get('workload_in_s'))
            return ahead is not None and ahead >= value and s.get('on_pit_road') is False
        if kind == 'hazard':
            return any((h['idx'], h['kind'], h['evidence_epoch']) == value for h in self.hazard.view(now))
        if kind == 'corner_ahead':
            pct = num(s.get('distance_pct'))
            # The browser may already hold this event when new geometry clears the coach.
            return (pct is not None and value[1] < (value[0] - pct) % 1 < .25
                    and (len(value) == 2 or value[2] == self.corner_revision)
                    and (len(value) < 5 or not getattr(self,'corner_conflicts',lambda *_:False)(value[3],value[4],now)))
        if kind == 'pit_box':
            box = self.pit_box.view()
            return (self.pit_box_enabled and s.get('on_pit_road') is True and box['ready']
                    and (num(s.get('speed_mps')) or 0) >= 2 and s.get('pit_service_status') not in (1, 2, 100, 101, 102, 103, 104, 105)
                    and value * .55 <= box['distance_estimate_m'] <= value)
        if kind == 'blue':
            return value == self.blue_since and self._blue_flag_active(s, now)
        if kind == 'flag': return num(s.get('session_flags')) is not None and bool(int(s['session_flags']) & value)
        if kind == 'warning': return num(s.get('engine_warnings')) is not None and bool(int(s['engine_warnings']) & value)
        if kind == 'pit': return s.get('on_pit_road') is value
        if kind == 'service': return s.get('on_pit_road') is True and s.get('pit_service_status') == value
        if kind == 'overspeed': return s.get('on_pit_road') is True and num(s.get('speed_mps')) is not None and num(self.metadata.get('pit_speed_limit_kph')) is not None and s['speed_mps'] * 3.6 > self.metadata['pit_speed_limit_kph'] + PIT_SPEED_MARGIN_KPH
        if kind == 'limiter_off': return s.get('on_pit_road') is True and num(s.get('engine_warnings')) is not None and not int(s['engine_warnings']) & 0x10
        if kind == 'pre_race': return s.get('session_state') in (1, 2, 3)
        if kind == 'formation':
            return (s.get('session_state') == 3 and s.get('on_pit_road') is False
                    and s.get('lmu_scoring_held') is not True
                    and not (self.source_game == 'lmu' and self.metadata.get('position_source') == 'HELD'))
        if kind == 'racing': return s.get('session_state') == 4
        if kind == 'time_left':
            remaining = num(s.get('session_time_remaining_s'))
            return s.get('session_state') == 4 and remaining is not None and value[0] - value[1] <= remaining <= value[0]
        if kind == 'official_lap':
            lap, last, best = value
            return (s.get('lap_completed') == lap and num(s.get('lap_last_s')) == last
                    and (best is None or num(s.get('lap_best_s')) == best))
        if kind == 'lap': return s.get('lap_completed') == value
        if kind == 'position': return (str(self.metadata.get('session_type') or '').strip().lower() == 'race'
                                       and self.current_position() == value and s.get('session_state') == 4)
        if kind == 'laps_left': return num(s.get('session_laps_remaining')) is not None and value - 1 < s['session_laps_remaining'] <= value and s.get('session_state') == 4
        if kind == 'incident_limit':
            return (s.get('session_state') == 4 and not self.result and s.get('incidents') == value[0]
                    and next_incident_limit(self.metadata, value[0]) == value[1])
        if kind == 'incidents': return s.get('incidents') == value
        if kind == 'tow': return (num(s.get('tow_time_s')) or 0) > 0
        if kind == 'low_fuel': return num(s.get('fuel_l')) is not None and s['fuel_l'] < fuel_low_limit(s) and s.get('session_state') in (4, 5) and not int(s.get('session_flags') or 0) & 1
        return True

    def view(self, now):
        events = [{k: v for k, v in e.items() if k != 'condition'} | {'expires_in_ms': round((e['expires_at'] - now) * 1000)}
                  for e in self.pending if self.valid(e, now) and not (e['key'] == 'black' and self.black_completed)
                  and self.rain_event != (e['id'], self.rain_heard)]
        # On the formation lap the driver weaves and brakes to warm the car, and has time to listen.
        calm = self.latest.get('session_state') == 3
        s = self.latest
        flags, ahead, hold = num(s.get('session_flags')), num(s.get('lap_workload_in_s', s.get('workload_in_s'))), num(s.get('speech_hold_s'))
        numeric_brief = 'lap_workload_in_s' in s
        traffic = lap_traffic_context(self.metadata, s.get('session_time'), immediate=numeric_brief)
        current_strict = (not self.lap_safety_revoked and s.get('on_track') is True and s.get('is_replay') is False
                          and s.get('on_pit_road') is False and s.get('session_state') == 4
                          and s.get('car_left_right') == 1 and flags is not None and not int(flags) & 0xC119
                          and num(s.get('speed_mps')) is not None and s['speed_mps'] > 2 and quiet_window(s))
        strict_ahead = num(s.get('workload_in_s'))
        selected_ahead = (ahead if traffic == 'CLEAR' else strict_ahead if traffic == 'REAR_ONLY' else None) if numeric_brief else ahead
        # Only the one short official time can start without a forecast.
        # All current driving, scoring and danger checks still apply.
        immediate_safe = (numeric_brief and current_strict and traffic in ('CLEAR', 'REAR_ONLY', 'FRONT_NEAR')
                          and self.source_game in ('iracing', 'lmu')
                          and TrackSpeechWindows._lap_driving(s)
                          and position_observation(self.metadata, s.get('session_time'))['status'] == 'CURRENT'
                          and not self.hazard.view(now))
        lap_window = {'traffic': traffic,
                      'basis': 'measured_numeric_brief' if numeric_brief else 'strict_legacy',
                      'single_lap': 'lap_workload_in_s' in s and s.get('speech_learned_laps') == 1,
                      'preparable': not self.lap_safety_revoked and traffic == 'CLEAR' and s.get('lap_preparation_ready') is True,
                      'strict_safe': current_strict and strict_ahead is not None and strict_ahead > max(0., hold if hold is not None else 1.),
                      'safe': current_strict and selected_ahead is not None and selected_ahead > max(0., hold if hold is not None else 1.)}
        if numeric_brief:
            lap_window['immediate_safe'] = immediate_safe
            if immediate_safe:
                # Bind start permission to this official event. The road state
                # remains independent of its deadline once media has started.
                lap_window['immediate_id'] = next((e['id'] for e in events
                    if e.get('immediate') and e.get('lap_content') == 'numeric_only'
                    and e['key'] in ('lap_time', 'personal_best') and e['priority'] == 1), None)
        return {'events': events, 'quiet': calm or speech_ok(self.latest), 'brief_quiet': calm or speech_ok(self.latest, brief=True), 'serial': self.serial, 'run_id': self.run_id,
                'lap_window': lap_window,
                'speech_window_s': self.latest.get('speech_window_s'), 'speech_learned_laps': self.latest.get('speech_learned_laps', 0),
                'workload_in_s': self.latest.get('workload_in_s'), 'speech_hold_s': self.latest.get('speech_hold_s'),
                **({'lap_workload_in_s': s['lap_workload_in_s']} if 'lap_workload_in_s' in s else {}),
                'source_age_s': now - self.last_sample if self.last_sample is not None else None,
                **({'corner_in_s': self.latest['corner_in_s']} if 'corner_in_s' in self.latest else {}),
                **({'control_workload_in_s': s['control_workload_in_s']} if 'control_workload_in_s' in s else {}),
                **({'brief_workload_in_s': self.latest['brief_workload_in_s']} if 'brief_workload_in_s' in self.latest else {}),
                'session_time': self.latest.get('session_time'), 'lap_number': self.latest.get('lap_number'), 'distance_pct': self.latest.get('distance_pct'),
                **{key: s.get(key) for key in ('session_state', 'session_flags', 'on_pit_road', 'on_track',
                                                'is_replay', 'track_surface', 'tow_time_s', 'fuel_l', 'pit_sv_flags',
                                                'pit_sv_fuel', 'declared_wet')},
                'connected': self.last_sample is not None and 0 <= now - self.last_sample < .5,
                'history': list(self.history), 'capabilities': self.capabilities(),
                'traffic': self.traffic.view(now), 'hazards': self.hazard.view(now), 'pit_box': {**self.pit_box.view(), 'enabled': self.pit_box_enabled},
                **({'class_pass_observation': self.fast_class_pass.observation} if self.fast_class_pass.observation else {})}

    def get(self, identifier, now):
        return next((dict(e) for e in self.pending if e['id'] == identifier and self.valid(e, now)), None)

    def ack(self, identifier, now, *, status=None, playback=None):
        event = self.get(identifier, now)
        receipt = self._deliveries.get(identifier)
        if (event and receipt and receipt.get('brief') and receipt['run_id'] == self.run_id
                and not receipt['completed']):
            if not self._brief_observation(identifier, receipt, status, playback, now, ack=True):
                return False
        if receipt and receipt.get('brief') and status not in (None, 'completed'):
            # A late exact negative may close its G even after Q was withdrawn.
            if not event and receipt['run_id'] == self.run_id and not receipt['completed']:
                self._brief_observation(identifier, receipt, status, playback, now, ack=True)
            return False
        if event and event.get('already_heard') and status == 'muted':
            # Its turn came and nothing was played. The page says so: a copy without the mark is played and ends as usual.
            event = next(e for e in self.pending if e['id'] == identifier)
            if 'unsaid_until' not in event:
                event['unsaid_until'] = now + UNSAID_S
                if event['group'] == 'hazard':
                    # Two of these would have been said one after the other. They cut a flag short, so that one adds nothing.
                    event['unsaid_until'] = self.unsaid_until = max(now, self.unsaid_until) + UNSAID_S
            episode = self.flag_episodes.get(event['key'])
            if episode and event.get('flag_episode') == episode['token']:
                episode['completed'] = True  # Settled as if said: nothing to try again.
            return True
        if event:
            if event['key'] == 'briefing':
                self.briefing_delivered = True
            if event.get('group') == 'quali_traffic':
                self.quali_traffic_lap = self.latest.get('lap_number')
            if event.get('car'):
                # Heard to the end: this car is not called again for a while.
                self.car_calls[tuple(event['car'])] = now
            self.history.appendleft({k: event[k] for k in ('id', 'text', 'engineer', 'at', 'key')})
            self.pending = deque((e for e in self.pending if e['id'] != identifier), maxlen=48)
        return event is not None

    def capabilities(self):
        s = self.latest
        return {'flags': num(s.get('session_flags')) is not None, 'laps': num(s.get('lap_completed')) is not None and num(s.get('lap_last_s')) is not None,
                'traffic': self.traffic.available, 'pit_box': num(self.metadata.get('pit_box_pct')) is not None and num(self.metadata.get('track_length_m')) is not None,
                'pit_service': num(s.get('pit_service_status')) is not None, 'engine': num(s.get('engine_warnings')) is not None,
                'pit_speed': num(self.metadata.get('pit_speed_limit_kph')) is not None, 'position': num(s.get('class_position')) is not None,
                'briefing': bool(self.metadata.get('session_type')), 'remaining': num(s.get('session_time_remaining_s')) is not None or num(s.get('session_laps_remaining')) is not None}
