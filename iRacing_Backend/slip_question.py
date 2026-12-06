"""A short-lived, explicitly requested observation; no advice, audio or SDK I/O."""
from __future__ import annotations

import math
import re
import time

TOPIC = 'slip_recent'
MAX_AGE_S = 30.
METHODS = {'body_rear_v1': '뒤 슬립 추정', 'body_beta_v1': '차체 진행각 추정'}
PHASES = {'entry': '턴인', 'mid': '회전', 'exit': '탈출'}
CHECKS = ('source_verified', 'origin_verified', 'geometry_verified', 'full_window',
          'solo', 'undamaged', 'inputs_isolated', 'trajectory_verified')
MESSAGES = {
    'slip_missing': '방금 완료한 코너의 슬립 관측값이 아직 없습니다.',
    'slip_source': '현재 게임의 실시간 슬립 원천을 확인하지 못했습니다.',
    'slip_driving': '현재 차량의 정상 주행 상태를 확인해야 방금 코너에 답할 수 있습니다.',
    'slip_pending': '코너를 통과하거나 결과 구간을 관측하는 중입니다. 완료된 뒤 다시 물어봐 주세요.',
    'slip_target': '질문한 코너 이후 다음 코너나 새 랩으로 바뀌어 이전 결과는 사용하지 않습니다.',
    'slip_expired': '방금 코너 결과의 유효 시간이 지났습니다. 다음 코너를 통과한 뒤 다시 물어봐 주세요.',
    'slip_invalid': '방금 코너 관측이 무효이거나 필요한 수치를 확인하지 못했습니다.',
    'slip_stale_source': '최신 주행 표본을 확인하지 못해 방금 코너 답변을 보류합니다.',
}


def _number(value):
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value == value.strip() and all(c.isprintable() for c in value))


def _withheld(code):
    return {'available': False, 'reason': {'topic': TOPIC, 'code': code, 'message': MESSAGES[code]},
            'display': [], 'facts': {}}


def evaluate(context, *, now=None):
    """Validate the current scope separately from the worker's completed packet.

    Full result traversal and a completed lap are different facts. Provisional
    current-lap observations are allowed, explicitly labelled. A private source
    receipt can describe recent estimates without certifying physical origin,
    geometry, controlled conditions or a driving recommendation.
    """
    if not isinstance(context, dict):
        return _withheld('slip_missing')
    game = context.get('game')
    source = {'iracing':'IRACING_LIVE', 'lmu':'LMU_PYTHON'}.get(game)
    if source is None:
        return _withheld('slip_source')
    snapshot = context.get('snapshot')
    if (context.get('connected') is not True or not isinstance(snapshot, dict)
            or snapshot.get('on_track') is not True or snapshot.get('is_replay') is not False
            or snapshot.get('on_pit_road') is not False):
        return _withheld('slip_driving')
    packet, scope = context.get('slip_question'), context.get('slip_question_scope')
    if not isinstance(packet, dict) or not isinstance(scope, dict):
        return _withheld('slip_missing')
    now = _number(time.time() if now is None else now)
    captured = _number(context.get('captured_at'))
    observed = _number(scope.get('observed_at'))
    if (now is None or captured is None or observed is None
            or captured > now or not 0 <= captured - observed < 1. or not 0 <= now - observed < 2.):
        return _withheld('slip_stale_source')
    if (type(packet.get('schema_version')) is not int or packet['schema_version'] != 1
            or packet.get('source') != source or packet.get('game') != game
            or scope.get('game') != game
            or game == 'lmu' and (packet.get('source_basis') != 'lmu_sdk_body_beta_v1'
                                 or packet.get('method') != 'body_beta_v1')):
        return _withheld('slip_source')
    if scope.get('corner_in_progress') is not False or packet.get('state') != 'completed':
        return _withheld('slip_pending')
    if (not _text(packet.get('run_id'), 256) or packet['run_id'] != snapshot.get('run_id')
            or packet['run_id'] != scope.get('run_id')
            or type(packet.get('generation')) is not int or packet['generation'] < 0
            or type(scope.get('generation')) is not int or packet['generation'] != scope['generation']
            or type(packet.get('lap')) is not int or not 0 <= packet['lap'] <= 100000
            or type(scope.get('lap')) is not int or packet['lap'] != scope['lap']
            or type(snapshot.get('lap_number')) is not int or packet['lap'] != snapshot['lap_number']
            or not _text(packet.get('corner_id'), 96) or packet['corner_id'] != scope.get('corner_id')):
        return _withheld('slip_target')
    completed, expires = _number(packet.get('completed_at')), _number(packet.get('expires_at'))
    if (completed is None or expires is None or not 0 <= completed <= captured
            or not completed < expires <= completed + MAX_AGE_S
            or not completed <= now < expires):
        return _withheld('slip_expired')
    method = packet.get('method')
    checks = packet.get('checks')
    if (not isinstance(method, str) or method not in METHODS
            or packet.get('validity') not in ('VALID', 'PROVISIONAL')
            or not isinstance(checks, dict) or game == 'iracing' and checks.get('source_verified') is not True
            or any(value is not None and type(value) is not bool for value in (checks.get(k) for k in CHECKS))):
        return _withheld('slip_invalid')
    observations = packet.get('observations')
    if not isinstance(observations, (list, tuple)) or not 1 <= len(observations) <= 3:
        return _withheld('slip_invalid')
    measured = {}
    for observation in observations:
        if not isinstance(observation, dict):
            return _withheld('slip_invalid')
        phase, peak = observation.get('phase'), _number(observation.get('peak_deg'))
        if (not isinstance(phase, str) or phase not in PHASES or phase in measured
                or peak is None or not -180 <= peak <= 180 or observation.get('method') != method):
            return _withheld('slip_invalid')
        measured[phase] = peak
    reasons = packet.get('reason_codes', [])
    if (not isinstance(reasons, (list, tuple)) or len(reasons) > 64
            or any(not isinstance(code, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}', code) for code in reasons)):
        return _withheld('slip_invalid')
    # These are traversal failures, not merely absent physical validation.
    invalid = {'SOURCE_SAMPLE_GAP', 'SOURCE_DISTANCE_RESET_OR_GAP', 'INCIDENT_INCREASE',
               'INCIDENT_COUNTER_RESET', 'SOURCE_RESET', 'REVERSE', 'NOT_CURRENT_TRACK_DRIVING',
               'OFF_TRACK_OR_PIT', 'OUTCOME_CLOCK_OR_DISTANCE_RESET', 'OUTCOME_SAMPLE_GAP',
               'OUTCOME_NOT_COMPLETED', 'OUTCOME_WINDOW_TOO_LONG', 'SOURCE_RECEIPT_UNVERIFIED'}
    if invalid.intersection(reasons):
        return _withheld('slip_invalid')
    label = packet.get('corner_label')
    if not _text(label, 32):
        label = packet['corner_id'][:32]
    description = ' · '.join(f'{label_} {measured[phase]:.1f}도' if phase in measured
                             else f'{label_} 미관측' for phase, label_ in PHASES.items())
    display = [f"방금 코너({label}) {METHODS[method]}: {description}."]
    missing_checks = [key for key in CHECKS if checks.get(key) is not True]
    limitations = []
    if checks.get('origin_verified') is not True:
        limitations.append('속도 기준점')
    if checks.get('geometry_verified') is not True and method == 'body_rear_v1':
        limitations.append('차량 형상')
    if checks.get('full_window') is not True:
        limitations.append('구간 경계')
    if limitations:
        display.append('·'.join(limitations) + ' 미검증으로 비교는 보류합니다.')
    else:
        display.append('개인 기준과 비교하지 않은 관측값입니다.')
    if packet['validity'] == 'PROVISIONAL':
        display.append('현재 랩은 아직 검증 전입니다.')
    if any(key in missing_checks for key in ('solo', 'undamaged', 'inputs_isolated', 'trajectory_verified')):
        display.append('교통·손상·조작·주행선의 비교 조건도 확인이 필요합니다.')
    facts = {key: packet[key] for key in ('source', 'game', 'run_id', 'generation', 'lap', 'corner_id',
                                       'completed_at', 'expires_at', 'method', 'validity')}
    facts.update(schema_version=1, basis='recent_completed_corner_observation',
                 phases=[{'phase': phase, 'peak_deg': measured[phase]} for phase in PHASES if phase in measured],
                 missing_phases=[phase for phase in PHASES if phase not in measured],
                 missing_checks=missing_checks, reason_codes=sorted(set(reasons)),
                 comparison_eligible=False, learning_eligible=False, recommendation=None)
    from slip_question_comparison import resolve
    comparison = resolve(packet,context)
    if comparison is not None and comparison.get('capability') == 'estimated_observation':
        complete_phases = {row['phase'] for row in comparison['phases']}
        practical_description = ' · '.join(
            (f'{label_} {measured[phase]:.1f}도'+(' (부분 관측)' if phase not in complete_phases else ''))
            if phase in measured else f'{label_} 미관측' for phase,label_ in PHASES.items())
        display = [f'방금 코너({label}) {METHODS[method]}: {practical_description}.', *_practical_lines(comparison)]
        display.append('현재·이전 모두 모델 추정입니다. 조건 차이를 보정하지 않았으며 조작 효과나 성공 판정이 아닙니다.')
        if packet['validity'] == 'PROVISIONAL':
            display.append('현재 랩은 아직 검증 전입니다. 기준에는 이전 정상 완주 통과만 사용했습니다.')
        facts.update(comparison_eligible=comparison['comparison_eligible'],comparison=comparison,
                     practical_observation=True,physical_validation=False)
    elif comparison is not None:
        # The source-owned receipt independently binds the actual reference and
        # unchanged current conditions. Missing/mixed phases remain separate.
        display = [display[0]]
        labels = {'above':'기준보다 높음','within':'기준 범위 내','below':'기준보다 낮음','review':'기준 재검토'}
        for row in comparison['phases']:
            display.append(f"{PHASES[row['phase']]}: {labels[row['status']]} "
                f"({row['low_deg']:.1f}~{row['high_deg']:.1f}도, 허용 {row['tolerance_deg']:.1f}도, "
                f"이전 {row['sample_count']}회, 결과 시간차 {row['delta_s']:+.2f}초).")
        display.append('시간차는 관측값이며 조작 효과나 성공 판정이 아닙니다.')
        if packet['validity']=='PROVISIONAL':
            display.append('현재 랩은 아직 검증 전입니다. 이전 정상 통과만 기준으로 사용했습니다.')
        facts.update(comparison_eligible=True,comparison=comparison)
    return {'available': True, 'reason': None, 'display': display, 'facts': facts}


def _practical_lines(comparison):
    lines = []
    for row in comparison['phases']:
        label, count = PHASES[row['phase']], row['prior_count']
        if not count:
            lines.append(f'{label}: 현재 추정 관측값이며 이전 정상 통과 기준은 아직 없습니다.')
            continue
        if count < 3:
            lines.append(f"{label}: 최근 {count}회와 잠정 비교, 이전 중앙값 {row['reference_peak_deg']:.1f}도 · "
                         f"차이 {row['delta_deg']:+.1f}도.")
        else:
            label_state = {'above':'최근 범위보다 높음','within':'최근 범위 내','below':'최근 범위보다 낮음'}[row['comparison']]
            lines.append(f"{label}: {label_state}, 이전 {count}회 {row['low_deg']:.1f}~{row['high_deg']:.1f}도 · "
                         f"차이 {row['delta_deg']:+.1f}도.")
        delta, error = row['delta_s'], row['time_error_s']
        if delta is not None and error is not None:
            change = '차이 작음' if abs(delta) <= error else '빨라짐' if delta < 0 else '느려짐'
            lines.append(f'{label} 결과 구간: {change} {delta:+.2f}초 · 경계 표본 오차 ±{error:.2f}초.')
        details = []
        for key, name, scale, unit, decimals in (
                ('brake_at_turnin','턴인 제동',100.,'%p',1),('entry_speed','진입 속도',3.6,'km/h',1),
                ('end_speed','끝 속도',3.6,'km/h',1),('corrections','조향 수정',1.,'회',0),
                ('relifts','재리프트',1.,'회',0),('settling_s','정착 시간',1.,'초',2)):
            metric = row['metric_comparisons'].get(key) or {}
            if metric.get('delta') is not None:
                details.append(f"{name} {metric['delta']*scale:+.{decimals}f}{unit} (이전 {metric['prior_count']}회)")
        if details:
            lines.append(label+' 입력·속도 차이: '+' · '.join(details)+'.')
    return lines


def target(context, *, at_capture=False):
    result = evaluate(context, now=context.get('captured_at') if at_capture and isinstance(context, dict) else None)
    if not result['available']:
        return None
    facts = result['facts']
    token = (context.get('slip_question') or {}).get('comparison_token')
    if (not isinstance(token,str) or not re.fullmatch(r'[0-9a-f]{48}',token)
            or not at_capture and not isinstance(facts.get('comparison'), dict)):
        token = None
    # A captured receipt remains part of the original target even after its
    # owner revokes it. Recomputing both sides as plain observations would let
    # an already prepared comparison clip survive late invalidation.
    return tuple(facts[key] for key in ('run_id', 'generation', 'lap', 'corner_id', 'completed_at', 'method'))+(token,)


def changed(original, current):
    """Do not answer a new corner that completed during recognition/rendering."""
    def scope_key(context):
        context = context if isinstance(context, dict) else {}
        scope = context.get('slip_question_scope') or {}
        snapshot = context.get('snapshot') or {}
        return (context.get('game'), snapshot.get('run_id'), snapshot.get('lap_number'),
                scope.get('generation'), scope.get('corner_id'), scope.get('corner_in_progress'))
    if scope_key(original) != scope_key(current):
        return True
    return target(original, at_capture=True) != target(current)


def playback_target(context, *, available):
    """A bounded speech-start and target guard, including unavailable replies."""
    context = context if isinstance(context,dict) else {}
    scope = context.get('slip_question_scope') or {}
    snapshot = context.get('snapshot') or {}
    packet = context.get('slip_question') or {}
    issued = _number(context.get('captured_at'))
    expiry = _number(packet.get('expires_at')) if available else None
    expiry = min(expiry,issued+MAX_AGE_S) if expiry is not None and issued is not None else issued+MAX_AGE_S if issued is not None else None
    observed = _number(scope.get('distance_pct'))
    return dict(schema_version=1,game=context.get('game'),run_id=snapshot.get('run_id'),
                generation=scope.get('generation'),lap=snapshot.get('lap_number'),corner_id=scope.get('corner_id'),
                observed_pct=observed,next_corner_pct=_number(scope.get('next_corner_pct')),
                source_observed_at_s=_number(scope.get('observed_at')),
                issued_at_s=issued,start_by_s=min(issued+5,expiry) if issued is not None and expiry is not None else None,
                expires_at_s=expiry,available=available is True,
                comparison_token=packet.get('comparison_token') if available else None,
                completed_at=_number(packet.get('completed_at')) if available else None)


def playback_valid(expected, context, *, now=None):
    now = _number(time.time() if now is None else now)
    if (not isinstance(expected,dict) or not isinstance(context,dict) or now is None
            or type(expected.get('schema_version')) is not int or expected['schema_version'] != 1
            or type(expected.get('available')) is not bool or expected.get('game') not in ('iracing','lmu')
            or not _text(expected.get('run_id'),256) or not _text(expected.get('corner_id'),96)
            or type(expected.get('generation')) is not int or expected['generation'] < 0
            or type(expected.get('lap')) is not int or not 0 <= expected['lap'] <= 100000):
        return False
    issued,start,expiry = (_number(expected.get(k)) for k in ('issued_at_s','start_by_s','expires_at_s'))
    source_observed = _number(expected.get('source_observed_at_s'))
    if (issued is None or start is None or expiry is None or not issued <= now < start <= expiry <= issued+MAX_AGE_S
            or start > issued+5 or source_observed is None or not 0 <= issued-source_observed < 1):
        return False
    current = playback_target(context,available=expected.get('available') is True)
    if any(current.get(k) != expected.get(k) for k in ('game','run_id','generation','lap','corner_id')):
        return False
    captured = _number(context.get('captured_at'))
    scope = context.get('slip_question_scope') or {}
    snapshot = context.get('snapshot') or {}
    observed_at = _number(current.get('source_observed_at_s'))
    if (context.get('connected') is not True or captured is None or not 0 <= now-captured < 2
            or observed_at is None or observed_at < source_observed or not 0 <= captured-observed_at < 1
            or not 0 <= now-observed_at < 2 or scope.get('game') != expected['game']
            or scope.get('run_id') != expected['run_id'] or scope.get('lap') != expected['lap']
            or snapshot.get('on_track') is not True or snapshot.get('is_replay') is not False
            or snapshot.get('on_pit_road') is not False):
        return False
    observed,pct,boundary = (_number(expected.get('observed_pct')),_number(current.get('observed_pct')),
                             _number(expected.get('next_corner_pct')))
    if (observed is None or boundary is None or pct is None or not 0 <= observed <= pct < boundary <= 1
            or current.get('next_corner_pct') != boundary):
        return False
    result = evaluate(context,now=now)
    if expected.get('available') is True:
        if not result['available'] or current.get('completed_at') != expected.get('completed_at'):
            return False
        token = expected.get('comparison_token')
        if token is not None and (current.get('comparison_token') != token
                                  or not isinstance(result['facts'].get('comparison'), dict)):
            return False
    elif result['available']:
        return False
    return True


def render(context, *, detail='default', buttons=None):
    result = evaluate(context)
    parts, spoken, missing_audio = [], [], []
    if result['available'] and buttons is not None:
        from slip_audio import LINES, read
        key = (result['facts'].get('comparison') or {}).get('voice_key','slip_recent_observation')
        try:
            parts = [read(buttons, key)]
            spoken = [LINES[key][1]]
        except (OSError, ValueError, KeyError):
            missing_audio = ['슬립 관측 안내']
    return {'parts': parts, 'spoken': spoken, 'display': result['display'],
            'missing_data': [] if result['available'] else ['방금 코너 슬립 관측'],
            'missing_audio': missing_audio, 'answer_evidence': result['facts'],
            'explanation': [], 'data_notes': [], 'detail': detail,
            'text_only': result['available'] and not parts}
