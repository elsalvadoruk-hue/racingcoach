"""Bounded anticipated ASR spellings for read-only questions, never pit commands.

Lexical candidates are a finite vocabulary. At most two different semantic
slots may change, and the complete corrected clause must have one supported
meaning. A recognized damaged target cannot disappear into a player fallback.
"""
import re


CONFIRMED = {'이차랑': '뒤차랑', '기차랑': '뒤차랑', '귀차랑': '뒤차랑', '사랑': '뒤차랑'}
# Adjacent recorded retries support these hypotheses, not a labelled recording:
# 밥찰랑 거리 → 앞차랑 거리 (3.76 s later), and 이차한 거리 between the
# user-confirmed 이차랑/귀차랑 retries. Restrict both to a current gap question.
GAP_TARGETS = {'밥찰랑': ('앞차랑', 'ahead'), '이차한': ('뒤차랑', 'behind')}
# These spellings already occurred in logs. Applying them to a new complete
# question is still an anticipated combination, not a newly labelled recording.
OBSERVED_TOKENS = frozenset(('앞착', '열료', '연류', '열요', '열여', '열려', '레타임', '순이', '간결',
                             '만주', '충해', '넥타일', '면남았어'))
FAMILIES = {
    'target': {
        '압차': '앞차', '앞짜': '앞차', '압짜': '앞차', '앞착': '앞차',
        '디차': '뒤차', '뒷짜': '뒤차', '뒤짜': '뒤차', '딧차': '뒤차', '귀차': '뒤차',
        '이차와': '뒤차와', '이차하고': '뒤차하고', '이차의': '뒤차의', '이차보다': '뒤차보다',
        '기차와': '뒤차와', '기차하고': '뒤차하고', '기차의': '뒤차의', '기차보다': '뒤차보다',
        **CONFIRMED,
        **{raw: target for raw, (target, topic) in GAP_TARGETS.items()},
    },
    'fuel': {'연뇨': '연료', '열료': '연료', '연류': '연료', '열요': '연료', '열여': '연료', '열려': '연료'},
    'lap_metric': {'레타임': '랩타임', '랩타인': '랩타임', '렙타인': '랩타임', '렙타임': '랩타임',
                   '램타임': '랩타임', '랩타잉': '랩타임', '넥타일': '랩타임'},
    # log025: adjacent complete questions support these lexical hypotheses.
    # The whole clause still must match; no numeric value or pit action changes.
    'finish': {'만주': '완주'},
    'sufficiency': {'충해': '충분해'},
    'best_metric': {'배스트랩': '베스트랩', '배스트렙': '베스트랩', '베스트렙': '베스트랩'},
    'position': {'수니': '순위', '순이': '순위', '수위': '순위'},
    'gap': {'간겹': '간격', '강격': '간격', '간결': '간격'},
    'time_gap': {'시간자': '시간차'},
    # Question words only; never infer a numeric value or change a command unit.
    'question_quantity': {'몇니터': '몇리터', '면남았어': '몇남았어'},
}
_LOOKUP = {raw: (slot, canonical) for slot, family in FAMILIES.items() for raw, canonical in family.items()}
_TOKENS = re.compile('|'.join(r'\s*'.join(map(re.escape, raw))
                             for raw in sorted(_LOOKUP, key=lambda raw: (-len(raw), raw))))
_BLOCKED = re.compile(
    r'말하지|말해주지|알려주지|하지마|하지말|안궁금|궁금하지|그만|됐어|취소|설정|예약|교체|바꿔|급유.*(?:해줘|넣어)|'
    r'그리고|말고|아니고|아니라|[0-9]|'
    r'기차역|전기차|열차|철도|승차|시간표|출발|도착|표값|기차표|기차놀이|사랑해|사랑이야기|첫사랑|짝사랑')


def compact(text):
    return re.sub(r'[^가-힣a-z0-9]', '', text.lower())


def repair(text, classify, complete):
    """Return None when no registered spelling occurs; otherwise decide once.

`complete` validates the entire corrected clause, independently of permissive
legacy keyword fallback. No audio, I/O, nearest-string search or SDK access.
    """
    matches = list(_TOKENS.finditer(text))
    if not matches:
        return None
    slots = [_LOOKUP[compact(m.group())][0] for m in matches]
    denied = {'topic': None, 'reason': 'unsupported', 'candidates': [],
              'correction_note': '대상이나 질문 종류를 확실히 연결하지 못했습니다. 한 가지 전체 질문으로 다시 말씀해 주세요.'}
    if len(matches) > 2 or len(set(slots)) != len(slots) or _BLOCKED.search(compact(text)):
        return dict(result=denied, status='withheld', text=text, corrections=[])
    pieces=[]
    changes=[]
    offset=0
    for match in matches:
        raw=compact(match.group()); slot, canonical=_LOOKUP[raw]
        pieces.extend((text[offset:match.start()], canonical)); offset=match.end()
        confirmed=raw in CONFIRMED
        changes.append(dict(from_text=match.group(), to=canonical, slot=slot,
            kind='context' if confirmed else 'anticipated_phonetic',
            reason=('2026-12-05 사용자가 직접 확인한 이차랑·기차랑·귀차랑·사랑→뒤차랑 대상 매핑'
                    if confirmed else
                    '2026-12-05 인접 시험 재발화와 앞차랑 또는 사용자 확인 뒤차 표현에 근거한 예상 보정·현재 간격 질문에 한정·원음 정답 미확인'
                    if raw in GAP_TARGETS else
                    '2026-12-05 기존 로그 관측 단어를 새 질문 문맥에 조합한 예상 보정·원음 정답 미확인'
                    if raw in OBSERVED_TOKENS else
                    '2026-12-05 사용자 요청의 미관측 예상 발음 변형·원음 정답 미확인')
                   +'·최대 두 단어 자리와 전체 지원 질문 문맥 확인'))
    pieces.append(text[offset:]); proposed=''.join(pieces)
    result=classify(proposed)
    gap_targets = [GAP_TARGETS[compact(match.group())][1] for match in matches
                   if compact(match.group()) in GAP_TARGETS]
    if (result.get('topic') and complete(proposed, result['topic'])
            and (not gap_targets or result['topic'] == gap_targets[0])):
        return dict(result=result, status='corrected', text=proposed,
                    corrections=[{'from':c.pop('from_text'), **c} for c in changes])
    # Do not fall through to the player's fuel/lap/position if a rival token or
    # a damaged gap word was present but the complete question is unsupported.
    note=result.get('correction_note')
    if re.search(r'뒤차.*(?:지난|최근|직전|방금).*랩', compact(proposed)):
        note='뒤차의 최근 랩타임 질문은 아직 지원하지 않습니다.'
    if note: denied['correction_note']=note
    return dict(result=denied, status='withheld', text=text, corrections=[])
