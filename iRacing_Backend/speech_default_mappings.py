"""User-confirmed spellings promoted to defaults on 2026-12-05/06.

No private mapping IDs, timestamps or database contents are shipped. Command
corrections require a complete parsed command. Pit-trigger recovery is limited
to the explicitly approved whole phrase.
"""
import re

VERSION = 2
_PIT_TRIGGER = re.compile(r'^\s*(?:피트스톱|핏스톱|pitstop|피트|히트|키트)', re.IGNORECASE)
DEFAULTS = (
    ('시보리터', '십오리터', 'command'),
    ('슬리', '슬릭', 'command'),
    ('슬립', '슬릭', 'command'),
    ('시5', '십오', 'command'),
    ('취소소', '취소', 'command'),
    ('레이', '레인', 'command'),
    ('교체체취', '교체해줘', 'command'),
    ('타이이어', '타이어', 'command'),
    ('패스트랩은', '배스트랩은', 'question'),
    ('베스트랩븐', '베스트랩은', 'question'),
    ('스트랩', '베스트랩', 'question'),
    ('교체취', '교체 취소', 'command'),
    ('밥찰랑 거리.', '앞차랑 거리', 'question'),
    ('에스트랩', '베스트랩', 'question'),
    ('시버리터', '십오리터', 'command'),
    ('기차와의 거리', '뒤차랑 거리', 'whole_question'),
    ('트 타이어 교체취', '피트 타이어 교체 취소', 'whole_command'),
)


def with_defaults(mappings):
    # The personal rows come last so an explicit personal edit wins over a
    # default with the same source and game. No cascade is introduced.
    compact = lambda value: re.sub(r'[^가-힣a-z0-9]', '', value.lower())
    domains = {(compact(source),compact(replacement)):domain for source,replacement,domain in DEFAULTS}
    personal = []
    for row in mappings:
        domain = domains.get((compact(row['source']),compact(row['replacement'])))
        personal.append({**row, **({'domain':domain} if domain else {})})
    return [dict(id=f'builtin-{index+1}', source=source, replacement=replacement,
                 game='both', builtin=True, domain=domain)
            for index, (source, replacement, domain) in enumerate(DEFAULTS)] + personal


def eligible(row, text):
    if not row.get('domain'):
        return True
    if row['domain'] in ('whole_question', 'whole_command'):
        # A user-approved clipped pit trigger is an exception for this whole
        # phrase, never a new generic trigger. Keep unknown words, numbers,
        # negation, rival subjects and additional commands out of the match.
        source = re.sub(r'\s+', '', row['source'])
        ending = r'[\s.,!]*' if row['domain'] == 'whole_command' else r'[\s.,!?]*'
        pattern = r'\s*' + r'\s*'.join(map(re.escape, source)) + ending
        return re.fullmatch(pattern, text, re.IGNORECASE) is not None
    command = bool(_PIT_TRIGGER.match(text))
    return command == (row['domain'] == 'command')
