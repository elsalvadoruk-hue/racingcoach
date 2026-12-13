"""Live vehicle-specific facts and bounds for separately measured corner trials."""
from live_controls import control_answer, finite
from temerario_controls import CAR, rule_available, tc_conditions, tc_positions


def supported(vehicle):
    return (vehicle.get('game') == 'iracing' and vehicle.get('car_path') == CAR
            and vehicle.get('car_id') in (None, '', '220', 220)
            and vehicle.get('car_version') in (None, '', '2026.12.07.03'))


def permitted(vehicle, meta, s, control, target):
    """Allow only adjacent measured comparisons within a confirmed map family."""
    if (not supported(vehicle) or s.get('setup_fixed') is not False
            or not rule_available(meta, control)):
        return False
    tire = finite(s.get('tire_compound'))
    if not tc_conditions(s, meta):
        return False
    current = finite(s.get(control + '_setting'))
    positions = tc_positions(tire)
    return current in positions and finite(target) in positions and abs(current-target) == 1


def describe(vehicle, sample):
    if (not supported(vehicle) or not sample or sample.get('on_track') is not True
            or sample.get('is_replay') is not False):
        return {}
    facts = {}
    for control, name in (('tc', 'TC'), ('abs', 'ABS')):
        level = finite(sample.get(control + '_setting'))
        if level == 1:
            facts[control] = name + ' 1은 꺼짐 상태입니다.'
        elif level in range(2, 13):
            band = '드라이' if level <= 7 else '웨트'
            facts[control] = f'{name} {level:g}은 {band}용 맵입니다.'
    if any(finite(sample.get(w+'_wheel_speed')) is None for w in ('LF','RF','LR','RR')):
        facts['tc'] = (facts.get('tc', '') + ' 네 바퀴 속도가 모두 확인되지 않아 휠스핀을 판단할 수 없습니다.').strip()
    bias = finite(sample.get('brake_bias'))
    if bias is not None and 0 < bias < 100:
        facts['brake_bias'] = f'앞 브레이크 바이어스는 약 {bias:.1f}%입니다. 클릭별 변화량이 일정하지 않습니다.'
    return facts


def answer(view, text):
    facts = (view or {}).get('control_status') or {}
    upper = ''.join(text.upper().split())
    wanted = [k for k, words in (('abs', ('ABS', '에이비에스')), ('tc', ('TC', '티씨', '트랙션')),
                                  ('brake_bias', ('바이어스', 'BB', '비비', '밸런스', '비밸')))
              if k in facts and any(word in upper for word in words)]
    if not wanted:
        return control_answer(view, text.replace('비밸', '바이어스'))
    reply = ' '.join(facts[k] for k in wanted)
    observed = [a for a in view.get('advice', ()) if a['control'] in wanted
                and a.get('screen_only') and a.get('action') != 'status']
    if observed:
        reply += ' ' + ' '.join(a.get('answer_text', a['text']) for a in observed)
    return reply
