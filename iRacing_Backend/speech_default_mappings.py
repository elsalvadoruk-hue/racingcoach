"""User-confirmed spellings promoted to defaults on 2026-12-05.

No private mapping IDs, timestamps or database contents are shipped. Command
spellings require an explicit pit trigger and a complete parsed command.
"""
import re

VERSION = 1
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
    command = bool(_PIT_TRIGGER.match(text))
    return command == (row['domain'] == 'command')
