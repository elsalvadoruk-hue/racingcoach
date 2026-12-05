"""User-approved fixed slip recordings. No synthesis or guessed comparison."""

LINES = {
    'slip_recent_observation': ('coach', '방금 코너. 관측값 화면 표시.'),
    'slip_recent_above': ('coach', '방금 코너. 뒤 슬립 기준보다 높음.'),
    'slip_recent_within': ('coach', '방금 코너. 뒤 슬립 기준 범위 내.'),
    'slip_recent_below': ('coach', '방금 코너. 뒤 슬립 기준보다 낮음.'),
    'slip_reference_review': ('coach', '방금 코너. 슬립 기준 재검토 중.'),
    'slip_recent_unavailable': ('coach', '방금 코너. 아직 비교 불가.'),
    'slip_turnin_brake_lower': ('coach', '다음 코너. 턴인 제동량 조금 줄여요.'),
    'slip_entry_speed_lower': ('coach', '다음 코너. 진입 속도 조금 낮춰요.'),
}
WORDINGS = frozenset(LINES.values())


def is_fixed(role, text):
    return (role, text) in WORDINGS


def require_selected(packs, role, text):
    """Builtin normal/short share these takes; a private pack never changes voice."""
    selected = packs.selections.get(role) if packs else None
    if selected and not packs.is_builtin(selected) and not packs.has(role, text):
        raise FileNotFoundError('선택한 음성 팩에 슬립 안내가 없습니다.')


def read(buttons, key):
    role, text = LINES[key]
    require_selected(getattr(buttons.coach, 'custom_packs', None), role, text)
    return buttons.read_clip(key, role, text)
