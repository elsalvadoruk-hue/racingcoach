"""Finite automatic-radio vocabulary, cached by text and configured voice.

Only public fixed phrases are persisted. Driver statements and AI replies
never enter this disk cache. Missing/corrupt clips are replaced atomically.
"""
import base64
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import radio_variations


CALLS = {
    'fuel_critical': ('strategy', '연료가 매우 부족합니다. 피트 진입을 확인하세요.'),
    'fuel_short': ('strategy', '완주 연료가 부족합니다. 추가 급유량을 화면에서 확인하세요.'),
    'fuel_reserve': ('strategy', '완주 여유 연료가 부족합니다. 급유 계획을 확인하세요.'),
    'fuel_save_held': ('strategy', '최근 세 랩 연료 절약 목표를 유지했습니다.'),
    'fuel_save_over': ('strategy', '이번 랩 연료 소비가 절약 목표를 초과했습니다.'),
    'fuel_save_under': ('strategy', '이번 랩 연료 소비가 절약 목표보다 적었습니다.'),
    'fuel_save_on_target': ('strategy', '이번 랩 연료 소비가 절약 목표와 비슷합니다.'),
    'approach': ('race', '같은 클래스 뒤차의 최근 랩 페이스가 더 빠릅니다.'),
    'pit_ahead': ('race', '같은 클래스 앞차가 피트에 들어갔습니다.'),
    'pit_behind': ('race', '같은 클래스 뒤차가 피트에 들어갔습니다.'),
    'class_traffic_ahead': ('race', '다른 클래스 차량이 앞에 있습니다.'),
    'class_traffic_behind': ('race', '다른 클래스 차량이 뒤에 있습니다.'),
    # One named input to change, chosen by where in the corner the driver said it happened.
    'coach_understeer': ('coach', '같은 구간에서 앞이 밀리는 느낌을 반복하셨습니다. 다음에는 진입 속도를 조금 낮춰 보세요.'),
    'coach_understeer_entry': ('coach', '같은 구간에서 앞이 밀리는 느낌을 반복하셨습니다. 다음에는 브레이크를 조금 더 천천히 놓아 보세요.'),
    'coach_understeer_exit': ('coach', '같은 구간에서 앞이 밀리는 느낌을 반복하셨습니다. 다음에는 가속을 조금 늦게 시작해 보세요.'),
    'coach_oversteer': ('coach', '같은 구간에서 뒤가 불안한 느낌을 반복하셨습니다. 다음에는 핸들을 조금 더 천천히 돌려 보세요.'),
    'coach_oversteer_entry': ('coach', '같은 구간에서 뒤가 불안한 느낌을 반복하셨습니다. 다음에는 브레이크를 조금 더 부드럽게 놓아 보세요.'),
    'coach_oversteer_exit': ('coach', '같은 구간에서 뒤가 불안한 느낌을 반복하셨습니다. 다음에는 가속 페달을 조금 더 천천히 밟아 보세요.'),
    'coach_braking': ('coach', '같은 구간에서 제동 불안을 반복하셨습니다. 다음에는 제동을 조금 더 일찍 시작해 보세요.'),
    'pace_faster': ('race', '이번 깨끗한 랩은 최근 기록보다 빨랐습니다.'),
    'pace_slower': ('race', '이번 깨끗한 랩은 최근 기록보다 느렸습니다.'),
    'warning_detail': ('race', '차량 경고가 계속됩니다. 계기판과 피트 작업 지시를 확인하세요.'),
    'incident_coaching': ('coach', '최근 인시던트가 늘었습니다. 다음 랩은 여유를 두고 달려보세요.'),
    'lap_time': ('spotter', '이번 랩 기록이 갱신됐습니다.'),
    'personal_best': ('spotter', '이번 세션 최고 기록입니다.'),
    'position': ('spotter', '클래스 순위가 바뀌었습니다.'),
    'briefing': ('spotter', '경기 브리핑을 준비했습니다. 경기 길이와 피트 제한속도를 화면에서 확인하세요.'),
    'time_remaining': ('spotter', '남은 경기 시간이 줄었습니다. 화면의 남은 시간을 확인하세요.'),
    'laps_remaining': ('spotter', '남은 경기 랩수가 줄었습니다. 화면의 남은 랩수를 확인하세요.'),
    'incident': ('spotter', '인시던트 누적 점수가 증가했습니다.'),
    'tow': ('spotter', '견인 중입니다. 남은 시간을 화면에서 확인하세요.'),
    'race_started': ('spotter', '경기가 시작됐습니다. 출발 신호는 게임에서 확인하세요.'),
}
# Spoken a few seconds before the corner; the measured numbers stay on screen.
CALLS.update({'corner_' + _cause: ('coach', _text) for _cause, _text in {
    'brake_early': '다음 코너. 지난 랩은 제동이 일렀습니다.',
    'min_speed': '다음 코너. 지난 랩은 최저속도가 낮았습니다.',
    'throttle_late': '다음 코너. 지난 랩은 가속이 늦었습니다.',
    'time': '다음 코너. 지난 랩에 느렸습니다.',
}.items()})
for _role, _label in [('coach', '주행 코치'), ('race', '레이스 엔지니어'), ('strategy', '전략 엔지니어')]:
    CALLS['preview_' + _role] = (_role, f'{_label}입니다. 경기 중 필요한 정보를 전달하겠습니다.')
# The corner drill (live_drill): the warm-up laps are spoken, the drill itself is beeps.
CALLS.update({
    'drill_warmup': ('coach', '구간 연습을 시작합니다. 타이어를 데우며 두 바퀴 돌겠습니다.'),
    'drill_warmup_one': ('coach', '구간 연습을 시작합니다. 이번 바퀴는 타이어를 데우며 돌겠습니다.'),
    'drill_warmup_last': ('coach', '한 바퀴 남았습니다. 이번 랩도 타이어를 데우세요.'),
    'drill_ready': ('coach', '타이어 준비됐습니다. 이번 랩 낮은 신호음 근처 직선에서 저장하세요.'),
    'drill_done': ('coach', '구간 연습 목표를 채웠습니다. 수고하셨습니다.'),
})


# Other ways to say the same fixed call. The first wording stays in CALLS.
VARIANTS = {
    'fuel_critical': ('이번 랩 박스. 연료가 한 랩 남짓입니다.', '박스, 박스. 연료가 거의 없습니다.', '연료 한계입니다. 이번 랩 피트 들어오세요.'),
    'fuel_short': ('이대로는 완주 연료가 모자랍니다. 급유량은 화면에 있습니다.', '연료가 끝까지 안 됩니다. 필요한 급유량을 화면에서 확인하세요.',
                   '완주까지 연료 부족입니다. 화면의 급유량을 확인하세요.'),
    'fuel_reserve': ('완주는 되지만 여유 연료가 빠듯합니다. 급유 계획을 확인하세요.', '연료 여유분이 모자랍니다. 급유 계획 확인.'),
    'fuel_save_held': ('연료 절약 목표. 세 랩 연속 지켰습니다.', '절약 목표 유지 중입니다. 좋습니다.'),
    'fuel_save_over': ('이번 랩은 절약 목표보다 많이 썼습니다.', '연료 목표 초과입니다. 조금 더 아껴 주세요.', '목표보다 많이 썼습니다. 다음 랩에서 만회합시다.'),
    'fuel_save_under': ('이번 랩은 절약 목표보다 덜 썼습니다. 좋습니다.', '연료 목표 안쪽입니다. 그대로 가세요.'),
    'fuel_save_on_target': ('이번 랩 연료. 목표와 같습니다.', '연료 목표대로입니다.'),
    'approach': ('뒤차 페이스가 더 빠릅니다. 거울 확인하세요.', '뒤차가 최근 랩에서 더 빠릅니다.'),
    'pit_ahead': ('앞차가 피트로 빠졌습니다. 클린 에어입니다.', '앞차가 피트에 들어갔습니다. 지금 페이스를 올려 주세요.', '앞차 피트인. 지금 랩타임을 벌어 둡시다.'),
    'pit_behind': ('뒤차가 피트에 들어갔습니다. 이번 랩은 페이스를 올려 주세요.', '뒤차 피트인. 언더컷 대비해 푸시하세요.', '뒤차가 피트로 들어갔습니다. 페이스 올려 주세요.'),
    'class_traffic_ahead': ('앞에 다른 클래스 차량입니다.', '다른 클래스 차량이 앞에 있습니다. 여유 두세요.'),
    'class_traffic_behind': ('뒤에 다른 클래스 차량입니다.', '다른 클래스 차량이 뒤에서 옵니다.'),
    'pace_faster': ('좋은 랩입니다. 최근 기록보다 빨랐습니다.', '페이스 올라왔습니다. 그대로 갑시다.', '방금 랩. 최근보다 빨랐습니다.'),
    'pace_slower': ('방금 랩은 최근 기록보다 느렸습니다.', '페이스가 조금 떨어졌습니다. 리듬 되찾읍시다.', '이번 랩은 최근보다 느렸습니다. 다음 랩에 집중하세요.'),
    'warning_detail': ('차량 경고가 계속 켜져 있습니다. 계기판을 확인하세요.', '경고가 꺼지지 않습니다. 계기판과 피트 지시를 확인하세요.'),
    'incident_coaching': ('인시던트가 늘고 있습니다. 한 랩은 여유 있게 가세요.', '최근 인시던트가 많습니다. 다음 랩은 안전하게.'),
    'lap_time': ('랩 기록 들어왔습니다.', '이번 랩 기록 확인했습니다.', '랩타임 갱신됐습니다.'),
    'personal_best': ('세션 베스트입니다.', '이번 세션 가장 빠른 랩입니다. 좋습니다.', '베스트 랩 나왔습니다.'),
    'position': ('순위 변동 있습니다.', '클래스 순위가 바뀌었습니다. 화면 확인.', '순위가 달라졌습니다.'),
    'time_remaining': ('남은 시간이 줄었습니다. 화면에서 확인하세요.', '경기 시간 안내입니다. 화면의 남은 시간을 확인하세요.'),
    'laps_remaining': ('남은 랩수가 줄었습니다. 화면에서 확인하세요.', '남은 랩 안내입니다. 화면을 확인하세요.'),
    'incident': ('인시던트 점수가 올랐습니다.', '인시던트 누적이 늘었습니다.'),
    'race_started': ('경기 시작입니다. 출발 신호는 게임에서 확인하세요.', '레이스 들어갑니다. 출발 신호 확인하세요.'),
    'corner_brake_early': ('다음 코너. 지난 랩은 제동을 일찍 시작했습니다.', '다음 코너. 지난 랩 제동 시작이 일렀습니다.'),
    'corner_min_speed': ('다음 코너. 지난 랩은 코너 속도가 낮았습니다.', '다음 코너. 지난 랩 최저속도가 부족했습니다.'),
    'corner_throttle_late': ('다음 코너. 지난 랩은 가속 시작이 늦었습니다.', '다음 코너. 지난 랩 가속이 늦게 들어갔습니다.'),
    'corner_time': ('다음 코너. 지난 랩에 시간을 잃었습니다.', '다음 코너. 지난 랩 손실 구간입니다.'),
}
# The second pack goes after the first: 'key#1' keeps meaning the wording it always did.
VARIANTS.update({key: tuple(VARIANTS.get(key, ())) + more for key, more in radio_variations.CALLS.items()})


PAUSE_MARK = re.compile(r'\s*\[pause(?: short| long)?\]\s*')


def shown_text(text):
    """A sentence as it is shown on the screen: without the pause marks meant for the voice."""
    return PAUSE_MARK.sub(' ', text or '').strip()


def texts(key):
    call = CALLS.get(key)
    return (call[1], *VARIANTS.get(key, ())) if call else ()


def speech_fields(key, seed=0):
    """One wording of a fixed call. The seed only moves once a call was really delivered."""
    options = texts(key)
    if not options:
        return {'speech_key': None, 'spoken_text': None}
    index = seed % len(options)
    return {'speech_key': key if index == 0 else f'{key}#{index}', 'spoken_text': options[index]}


SINO_DIGITS = ('', '일', '이', '삼', '사', '오', '육', '칠', '팔', '구')
NATIVE_ONES = ('', '한', '두', '세', '네', '다섯', '여섯', '일곱', '여덟', '아홉')
NATIVE_TENS = ('', '열', '스물', '서른', '마흔', '쉰', '예순', '일흔', '여든', '아흔')


def sino(number):
    """12 -> 십이, as places are read (십이위)."""
    if number == 0:
        return '영'
    words = ''
    for unit, name in ((1000, '천'), (100, '백'), (10, '십')):
        digit, number = divmod(number, unit)
        if digit:
            words += ('' if digit == 1 else SINO_DIGITS[digit]) + name
    return words + SINO_DIGITS[number]


def native(number):
    """5 -> 다섯, 20 -> 스무, 21 -> 스물한: the counting form used before 랩."""
    if not 0 < number < 100:
        return sino(number)
    if number == 20:
        return '스무'
    return NATIVE_TENS[number // 10] + NATIVE_ONES[number % 10]


def spoken_form(text):
    """Text as it is sent to the voice.

    With a space before 랩 the voice paused inside the phrase ("최근 … 랩",
    "두 … 랩"), so the word is joined to the one before it. Screens keep the
    normal spacing. Repeated call words are the one place a comma is right:
    "박스. 박스." left too long a gap, "박스, 박스." did not.
    """
    # Digits before a unit were stretched ("5위" as "오…위", "5랩" as "오…랩"); written out they were not.
    if match := re.fullmatch(r'(\d{1,2})번 코너\.', text):
        return sino(int(match[1]))+'번 코너.'
    if match := re.fullmatch(r'(다음 랩|이번 랩에서) TC (\d{1,2})(번을 시험해 보세요\.|번 써보세요\.)', text):
        return match[1]+' 티씨 '+sino(int(match[2]))+match[3]
    if text == 'YOKOHAMA-S.':
        return '요코하마 에스.'
    if text == '다음 YOKOHAMA-S.':
        return '다음 요코하마 에스.'
    if match := re.fullmatch(r'다음 (\d{1,2})번 코너\.',text):
        return '다음 '+sino(int(match[1]))+'번 코너.'
    if text == '웨트 ABS 맵 확인.':
        return '웨트 에이비에스 맵 확인.'
    if match := re.fullmatch(r'바이어스 (\d{2})(?:\.(\d{1,2}))?퍼센트\.',text):
        fraction = ' 점 '+''.join(sino(int(n)) for n in match[2]) if match[2] else ''
        return '바이어스 '+sino(int(match[1]))+fraction+' 퍼센트.'
    text = re.sub(r'(?<![\d.])(\d+)위', lambda match: sino(int(match[1])) + '위', text)
    text = re.sub(r'(?<![\d.])(\d+)랩(?!분)', lambda match: native(int(match[1])) + '랩', text)
    # Whole litres joined in Hangul ("오리터"). "오 리터" and "5리터" were stretched, "다섯 리터" is not
    # how litres are counted, and decimals read digit by digit in Hangul came out garbled: they stay digits.
    text = re.sub(r'(?<![\d.])(\d+)리터', lambda match: sino(int(match[1])) + '리터', text)
    text = re.sub(r'(?<=\S) 랩(?!타임)', '랩', text)
    text = text.replace('식은 죽 먹기', '식은죽 먹기')   # spaced, the voice stopped at every word
    text = text.replace('SOF', '에스오에프')                # strength of field, spelled out as drivers say it
    return re.sub(r'쯤 (?=뒤|전|후)', '쯤', text)  # "랩쯤 … 뒤에" paused the same way


def fixed_catalog_entries():
    from local_question_audio import UNAVAILABLE
    from precision_audio import LINES
    from slip_audio import LINES as SLIP_LINES
    from radio_phrases import ACKS
    from setup_advisor import PHRASES
    from tire_reader.advisor import PHRASES as TIRE_PHRASES
    from driving_phrases import VARIANTS as DRIVING_PHRASES
    from race_wheelspin import voice_catalog
    from tc_exit_coach import KEY as EXIT_KEY, LIFT, CORRECTION
    from race_braking import voice_catalog as braking_phrases, WET_CHECK
    yield from ((key, CALLS[key][0], text) for key in CALLS for text in texts(key))
    yield from (('precision_' + key, role, text) for key, (role, text) in LINES.items() if role != 'spotter')
    yield from ((key, role, text) for key, (role, text) in SLIP_LINES.items())
    yield ('question_unavailable', *UNAVAILABLE)
    yield from (('ack', role, text) for role in ('coach', 'race', 'strategy') for text in ACKS)
    yield from ((key, 'coach', text) for key, text in PHRASES.items())
    yield from (('tire_' + key, 'coach', text) for key, text in TIRE_PHRASES.items())
    yield from (('learned_' + key, 'coach', text) for key, choices in DRIVING_PHRASES.items() for text in choices)
    yield from (('control_tc_more', 'coach', text) for text in voice_catalog())
    yield from ((EXIT_KEY, 'coach', text) for text in (LIFT, CORRECTION))
    yield from (('control_abs_wet_map' if text == WET_CHECK else 'control_bias_step', 'coach', text)
                for text in braking_phrases())


def fixed_catalog():
    """Every (role, wording) of the fixed calls and the short acknowledgements."""
    return list(dict.fromkeys((role, text) for _, role, text in fixed_catalog_entries()))


# Offline whole sentences for measured values outside the installed numeric ranges.
SHORT_TIME = '1분 미만 남았습니다.'
ONE_LAP_MORE = '한 랩 늘었습니다.'
CORNER_OVER_ONE = '지난 랩에 한 코너에서 1초 넘게 잃었습니다.'
_RANGE_CLIPS = {
    SHORT_TIME: 'less_minute',
    CORNER_OVER_ONE: 'corner_over_one',
    ONE_LAP_MORE: 'one_lap_more',
    '현재 연료는 5리터 미만입니다.': 'fuel_under_five',
    '추가 급유량은 0리터입니다.': 'fill_zero',
    '추가 급유량이 120리터를 넘습니다.': 'fill_over_120',
    '피트 통과 손실은 10초 미만입니다.': 'pit_under_ten',
    '피트 통과 손실은 90초를 넘습니다.': 'pit_over_ninety',
    '3초 넘게 빠릅니다.': 'over_three_faster',
    '3초 넘게 느립니다.': 'over_three_slower',
    '여러 타이어의 압력이 낮습니다.': 'tires_low',
    '여러 타이어의 압력이 높습니다.': 'tires_high',
}


def _range_path(role, text, packs=None):
    """The bundled recording; the spotter's is kept once for each voice the spotter can be given."""
    name = _RANGE_CLIPS[text]
    if role == 'spotter' and text == SHORT_TIME:
        from builtin_radio import PACKS, VOICES
        from race_engineer import role_voice
        selected = getattr(packs, 'selections', {}).get(role)
        voice = PACKS[selected][1] if selected in PACKS else role_voice(role).rsplit('-', 1)[-1]
        if voice in VOICES[role][1:]:
            name += '_' + voice.lower()
    return Path(__file__).with_name('radio_fallbacks') / (name + '.ogg')


class RadioAudioCache:
    def __init__(self, speech, directory):
        self.speech = speech
        self.directory = Path(os.getenv('IRACING_RADIO_AUDIO_DIR') or directory)
        self.lock = threading.Lock()
        self.memory = OrderedDict()
        self.pending = {}
        self.custom_packs = None

    def path(self, role, text):
        from race_engineer import role_voice
        digest = hashlib.sha256(json.dumps([role_voice(role), spoken_form(text)], ensure_ascii=False).encode()).hexdigest()
        return self.directory / f'{digest}.mp3'

    def pieces(self):
        """Numbers said from cut pieces (number_splice), kept beside the clips."""
        import number_splice
        if getattr(self, '_pieces', None) is None:
            self._pieces = number_splice.Pieces(self.speech, self.directory / 'pieces')
        return self._pieces

    def cached(self, role, text):
        from local_question_audio import UNAVAILABLE, require_unavailable_selection
        if (role, text) == UNAVAILABLE:
            try:
                require_unavailable_selection(self.custom_packs)
            except FileNotFoundError:
                return False
        if self.custom_packs is not None and self.custom_packs.has(role,text):return True
        if text in _RANGE_CLIPS and _range_path(role, text, self.custom_packs).is_file():
            return True
        from public_audio_recovery import replacement
        if replacement(role, text) != text:
            return False
        from pit_command_audio import prepared_file as pit_file
        path = pit_file(self.directory, role, text)
        if path is not None: return path.is_file()
        from race_strategy_clips import files
        paths = files(self.directory, role, text, self.custom_packs)
        if paths:
            return all(path.is_file() for path in paths)
        from race_call_audio import BY_WORDING, prepared_file
        if (role, text) in BY_WORDING:
            return prepared_file(role, text, self.custom_packs, self.directory) is not None
        import number_splice
        if number_splice.spliceable(text):
            return self.pieces().on_disk(role, text)
        try:
            return self.path(role, text).stat().st_size >= 100
        except OSError:
            return False

    def clip(self, key):
        base, _, index = key.partition('#')
        return self.phrase(CALLS[base][0], texts(base)[int(index or 0)])

    def read_prepared(self, role, text):
        """Read an existing whole-sentence clip; never repair or synthesize it."""
        from slip_audio import is_fixed, require_selected
        if is_fixed(role, text):
            require_selected(self.custom_packs, role, text)
        from local_question_audio import UNAVAILABLE, require_unavailable_selection
        if (role, text) == UNAVAILABLE:
            require_unavailable_selection(self.custom_packs)
        if self.custom_packs is not None and getattr(self.custom_packs, 'has_binding', self.custom_packs.has)(role,text):
            return self.custom_packs.audio(role,text)
        from public_audio_recovery import replacement
        if replacement(role, text) != text:
            raise ValueError('이 기존 공개 녹음은 무음입니다. 준비된 대체 표현을 사용해 주세요.')
        from pit_command_audio import prepared_file as pit_file
        path = pit_file(self.directory, role, text)
        if path is not None:
            return 'data:audio/ogg;codecs=opus;base64,' + base64.b64encode(path.read_bytes()).decode('ascii')
        from race_strategy_clips import files, read_files
        paths = files(self.directory, role, text, self.custom_packs)
        if paths:
            return read_files(paths)
        from race_call_audio import BY_WORDING, prepared_file
        if (role, text) in BY_WORDING:
            prepared = prepared_file(role, text, self.custom_packs, self.directory)
            if prepared is None:
                raise FileNotFoundError('선택한 무전 음원이 없습니다.')
            return 'data:audio/ogg;codecs=opus;base64,' + base64.b64encode(prepared.read_bytes()).decode('ascii')
        import number_splice
        if number_splice.spliceable(text):
            if getattr(self,'_prepared_pieces',None) is None:self._prepared_pieces=number_splice.Pieces(_PreparedSpeech(),self.directory/'pieces')
            return self._prepared_pieces.sentence(role,text)
        if text in _RANGE_CLIPS and not self.path(role,text).is_file():
            payload = _range_path(role, text, self.custom_packs).read_bytes()
            if not payload.startswith(b'OggS') or len(payload) < 100:
                raise ValueError('Missing prepared range recording')
            return 'data:audio/ogg;codecs=opus;base64,' + base64.b64encode(payload).decode('ascii')
        data=self.path(role,text).read_bytes()
        if len(data)<100:raise ValueError('Prepared audio is missing or incomplete.')
        return base64.b64encode(data).decode('ascii')

    def rendition(self, role, text, *, prepared_only=False, require_selected=False):
        """Resolve once; actual selected wording accompanies exactly these bytes."""
        from race_engineer import role_voice
        packs = self.custom_packs
        selection = (getattr(packs, 'generation', 0), packs.selections.get(role) if packs else None, role_voice(role))
        try:
            if packs is not None and (packs.has_binding(role, text) or require_selected and packs.has_selection(role)):
                result = packs.rendition(role, text)
            else:
                reader = self.read_prepared if prepared_only else self.phrase
                result = {'audio_base64':reader(role, text),'spoken_text':text,'source_text':text,
                          'source':'prepared_default','role':role,'voice':selection[2]}
            current = (getattr(packs, 'generation', 0), packs.selections.get(role) if packs else None, role_voice(role))
            if current != selection:
                raise ValueError('준비 중 목소리가 변경되었습니다.')
            return {**result,'selection_binding':selection}
        except Exception:
            observer = getattr(self, 'readiness_failure', None)
            if observer is not None:
                observer()
            raise

    def phrase(self, role, text):
        """One whole call as a single clip, synthesized once per voice and wording."""
        from slip_audio import is_fixed
        from local_question_audio import UNAVAILABLE
        if is_fixed(role, text) or (role, text) == UNAVAILABLE or text in _RANGE_CLIPS:
            return self.read_prepared(role, text)
        from pit_command_audio import prepared_file as pit_file
        if pit_file(self.directory, role, text) is not None:
            return self.read_prepared(role, text)
        from race_call_audio import BY_WORDING
        from race_strategy_clips import clauses
        if clauses(role,text):
            return self.read_prepared(role,text)
        if (role, text) in BY_WORDING or self.custom_packs is not None and self.custom_packs.has_selection(role):
            return self.read_prepared(role,text)
        import number_splice
        if number_splice.spliceable(text):
            # Joined from cut pieces; returned as a whole data URL since it is a WAV, not an MP3.
            return self.pieces().sentence(role, text)
        from public_audio_recovery import replacement
        if replacement(role, text) != text:
            raise ValueError('이 기존 공개 녹음은 무음입니다. 준비된 대체 표현을 사용해 주세요.')
        from race_engineer import role_voice
        voice = role_voice(role)
        path = self.path(role, text)
        with self.lock:
            if path.name in self.memory:
                self.memory.move_to_end(path.name)
                return self.memory[path.name]
            self.directory.mkdir(parents=True, exist_ok=True)
            # Never read a file another thread is writing right now (it fails on Windows).
            other = self.pending.get(path.name)
            data = path.read_bytes() if other is None and path.exists() else b''
            if len(data) < 100 and other is None:
                self.pending[path.name] = threading.Event()
        if other is not None:
            # The same wording is being synthesized right now: wait and reuse it.
            if not other.wait(30):
                raise TimeoutError('자동 안내 음성 준비가 지연되었습니다. 잠시 후 다시 시도하세요.')
            return self.phrase(role, text)
        if len(data) < 100:
            # Different clips synthesize side by side; only the bookkeeping is locked.
            try:
                data = base64.b64decode(self.speech.synthesize(text, role=role), validate=True)
                if role_voice(role) != voice:
                    raise ValueError('준비 중 목소리가 변경되었습니다. 선택한 목소리로 다시 준비하세요.')
                if len(data) < 100:
                    raise ValueError('자동 안내 음성을 준비하지 못했습니다. 화면의 측정값을 확인하세요.')
                temporary = path.with_suffix('.tmp')
                temporary.write_bytes(data)
                temporary.replace(path)
            finally:
                with self.lock:
                    self.pending.pop(path.name).set()
        encoded = base64.b64encode(data).decode('ascii')
        with self.lock:
            self.memory[path.name] = encoded
            while len(self.memory) > 1500:
                self.memory.popitem(last=False)
        return encoded

class _PreparedSpeech:
    def synthesize(self,*args,**kwargs):raise ValueError('기본 음성이 준비되지 않았습니다. 기본 음성 준비를 먼저 실행하세요.')
