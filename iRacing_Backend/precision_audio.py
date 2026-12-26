"""Approved fixed short recordings; no provider or runtime synthesis."""

LINES = {
    'blue_line': ('spotter', '블루 플래그. 라인 유지.'),
    'repair_uncertain': ('race', '수리 이득은 아직 판단하기 어렵습니다. 작업 시간 확인.'),
    'fuel_provisional': ('strategy', '연료 기록이 적어 아직 잠정 계산입니다.'),
    'fuel_borderline': ('strategy', '완주 연료 부족 가능. 피트 계획 확인.'),
    'energy_borderline': ('strategy', '완주 에너지 부족 가능. 피트 계획 확인.'),
    'coach_improved': ('coach', '구간 시간 단축. 탈출 속도 유지됨.'),
    'coach_unclear': ('coach', '아직 뚜렷한 개선은 확인되지 않았습니다.'),
    'coach_conditions': ('coach', '주행 조건이 달라 개선 여부는 보류합니다.'),
}
WORDINGS = frozenset(LINES.values())
RESULT_LINES = {'IMPROVED': 'coach_improved', 'NO_CLEAR_CHANGE': 'coach_unclear',
                'CONDITIONS_CHANGED': 'coach_conditions'}


def wording(key):
    return LINES[key]


def is_fixed(role, text):
    from slip_audio import is_fixed as slip_fixed
    return (role, text) in WORDINGS or slip_fixed(role, text)


def fuel_caveat(topic, view):
    """Only derived fuel answers need a consumption caveat, never tank litres."""
    if topic not in ('fuel_range', 'fuel_average', 'fuel_finish', 'fuel_add', 'fuel_save'):
        return None
    if topic in ('fuel_finish', 'fuel_add', 'fuel_save') and view.get('fuel_extension_risk') == 'SHORT':
        return wording('fuel_borderline')
    evidence = view.get('fuel_evidence') or {}
    if evidence.get('state') == 'PROVISIONAL':
        return wording('fuel_provisional')
    if topic in ('fuel_finish', 'fuel_add', 'fuel_save') and evidence.get('verdict') == 'BORDERLINE':
        return wording('fuel_borderline')
    return None
