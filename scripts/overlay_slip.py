"""Native rendering for fixed previews, offline replay and private live frames."""
from math import cos, sin, pi
from slip_feedback import FLAGS, SlipFeedbackReplay
if __package__:
    from .overlay_theme import COLORS as THEME
else:
    from overlay_theme import COLORS as THEME


LABELS = {'above': '범위보다 높음', 'within': '비교 범위 내', 'below': '범위보다 낮음'}
# No success green. Edge marks distinguish all three states without color.
COLORS = {'above': '#e8ad62', 'within': '#73c6da', 'below': '#b7a0d9'}
MARKS = {'above': 3, 'within': 2, 'below': 1}


def _practical_metrics(active):
    """Show at most two measured differences; never infer a driving action."""
    labels = {
        'entry_speed': ('진입 속도', 3.6, 'km/h'),
        'end_speed': ('구간 끝 속도', 3.6, 'km/h'),
        'corrections': ('조향 수정', 1., '회'),
        'relifts': ('재리프트', 1., '회'),
        'settling_s': ('정착 시간', 1., '초'),
        'brake_at_turnin': ('턴인 제동', 100., '%p'),
    }
    order = {
        'entry': ('brake_at_turnin', 'entry_speed', 'end_speed', 'corrections', 'relifts', 'settling_s'),
        'mid': ('corrections', 'end_speed', 'relifts', 'settling_s', 'entry_speed', 'brake_at_turnin'),
        'exit': ('end_speed', 'relifts', 'corrections', 'settling_s', 'entry_speed', 'brake_at_turnin'),
    }[active['phase']]
    measured = []
    for key in order:
        item = active['metric_comparisons'][key]
        comparison = item['delta'] is not None
        # Without an angle reference show actual current values. A missing
        # comparison in a referenced card stays absent instead of implying 0.
        value = item['delta'] if comparison else item['current'] if not active['prior_count'] else None
        if value is None:
            continue
        label, scale, unit = labels[key]
        number = round(value * scale, 1)
        display = f'{number:+.1f}' if comparison and number else f'{number:.1f}'
        if key in ('corrections', 'relifts'):
            display = display.removesuffix('.0')
        if key == 'brake_at_turnin' and not comparison:
            unit = '%'
        count = (f" ({item['prior_count']}회 기준)"
                 if comparison and item['prior_count'] != active['prior_count'] else '')
        measured.append((not comparison or number == 0, f'{label} {display}{unit}{count}'))
    # Nonzero observed changes precede unchanged values, with phase-specific
    # ordering retained. This is a display choice, not a causal ranking.
    measured.sort(key=lambda item: item[0])
    return ' · '.join(text for _, text in measured[:2])


def sample_feedback(options, config, session):
    """Run start, cancellation and expiry through the existing policy."""
    policy = SlipFeedbackReplay()
    kind, comparison, state = options['kind'], options['comparison'], options['state']
    now = 10. if kind == 'border' else 15.
    context = dict.fromkeys(FLAGS, True)
    context.update(epoch=0, lap=2, outside_corner=True, reference_age_s=.1,
                   quiet_s=5., since_corner_s=5., next_input_s=8.,
                   enabled=(config.get('slip') or {}).get(kind) is True and session != 'formation')
    event = dict(epoch=0, lap=2, pass_id='sample-pass', model_id='sample-model',
                 corner='T5', window='entry-exit100m', comparison=comparison,
                 kind=kind, exit_at=10., outcome_ready=True, delta_s=.15)
    policy.offer(event, now, context)
    active = policy.tick(now, context)
    # Suppression scenarios deliberately begin with an active event, exercising
    # immediate close as well as preventing unsafe starts in the policy tests.
    flag = {'busy': 'quiet_inputs', 'missing': 'reference_covered',
            'question': 'no_question', 'disconnected': 'source_fresh'}.get(state)
    if flag:
        context[flag] = False
        active = policy.tick(now+.1, context)
    elif state == 'expired':
        active = policy.tick(now+(1.5 if kind == 'border' else 3.), context)
    if active:
        active.update(peak_deg={'above': 4.8, 'within': 3.6, 'below': 2.5}[comparison],
                      low_deg=3.3, high_deg=3.9, fast_count=3,
                      phase_label='턴인', window_label='진입→출구 100m 뒤', sample=True)
    return active


def draw_slip(hud, active, *, live_validated=False, live_observation=False):
    """Draw an allowlisted frame after the normal HUD draw; false restores it.

    A card replaces the main area, retaining the original bottom notices. A
    border leaves every existing canvas item and graph image untouched. Call
    hud.draw() first on each transition so an expired frame cannot leave marks.
    """
    if not isinstance(active, dict):
        return False
    practical = live_observation is True and active.get('schema_version') == 2
    if practical:
        from slip_practical import clean_practical_presentation
        active = clean_practical_presentation(active)
        if active is None or active['kind'] == 'border' and active['reference_state'] != 'range':
            return False
    elif active.get('replay_only') is not True:
        return False
    elif active.get('sample') is not True:
        from slip_events import clean_presentation
        active = clean_presentation(active)
        if active is None:
            return False
    color = COLORS.get(active['comparison'], THEME['muted'])
    if active['kind'] == 'border':
        # One closed stroke, inset from the rounded HUD clip. Work in pixels
        # so all four sides retain the same weight at unequal width/height.
        thickness = max(1, hud.px(2))
        inset = max(1, hud.px(1)) + thickness/2
        right, bottom = hud.x(390)-inset, hud.y(150)-inset
        radius = max(.5, hud.px(6)-inset)
        points = []
        for cx, cy, start in ((right-radius, inset+radius, -90),
                              (right-radius, bottom-radius, 0),
                              (inset+radius, bottom-radius, 90),
                              (inset+radius, inset+radius, 180)):
            for step in range(9):
                angle = (start+step*90/8)*pi/180
                points.extend((cx+radius*cos(angle), cy+radius*sin(angle)))
        points.extend(points[:2])
        hud.canvas.create_line(*points, fill=color, width=thickness,
                               capstyle='round', joinstyle='round', tags=('slip',))
        for i in range(MARKS[active['comparison']]):
            hud.rect(180+i*10, 1, 6, 5, color, tags=('slip',))
        return True
    hud.native.clear_image()
    # Preserve footer (y >= 129); remove the graph/card's preceding text and
    # primitives rather than covering them with a foreground-opaque rectangle.
    for canvas in (hud.canvas, hud.background_canvas):
        for item in canvas.find_all():
            bounds = canvas.bbox(item)
            if bounds and bounds[1] < hud.y(129):
                canvas.delete(item)
    hud.rect(3, 3, 384, 124, 'surface', background=True, tags=('slip',))

    def line(y, bottom, value, pixels, tone='text', bold=False):
        font = hud.font(pixels, bold)
        size = abs(int(font.cget('size')))
        while size > 1 and (font.measure(value) > hud.x(366)
                           or font.metrics('linespace') > hud.y(bottom)-hud.y(y)-1):
            size -= 1
            font = hud.font_at_pixels(size, bold)
        hud.canvas.create_text(hud.x(12), hud.y(y), text=value, anchor='nw',
                               fill=THEME.get(tone, tone),
                               font=font, tags=('slip',))

    if practical:
        title = {'observation': '현재 관측', 'provisional': '잠정 비교', 'range': '최근 통과와 비교'}[active['reference_state']]
        line(5, 24, f"{active['corner_label']} · {active['phase_label']} · {title}", 13, color, True)
        line(24, 50, f"{active['method_label']} {active['peak_deg']:.1f}°", 21, 'text', True)
        if active['reference_state'] == 'observation':
            reference = '첫 관측 · 평소 주행을 이어가면 비교가 쌓입니다'
        elif active['reference_state'] == 'provisional':
            reference = f"최근 {active['prior_count']}회 {active['reference_peak_deg']:.1f}° · 차이 {active['delta_deg']:+.1f}° (잠정)"
        else:
            reference = f"최근 {active['prior_count']}회 {active['low_deg']:.1f}–{active['high_deg']:.1f}° · {LABELS[active['comparison']]}"
        line(50, 70, reference, 12)
        if active['delta_s'] is None:
            detail = '시간 비교 자료 없음'
        elif abs(active['delta_s']) <= active['time_error_s']+1e-9:
            detail = f"{active['window_label']} 차이 작음 ({active['delta_s']:+.2f}초)"
        else:
            direction = '빨라짐' if active['delta_s'] < 0 else '느려짐'
            detail = f"{active['window_label']} {abs(active['delta_s']):.2f}초 {direction}"
        line(70, 89, detail, 13, 'text', True)
        metrics = _practical_metrics(active)
        if metrics:
            line(89, 108, metrics, 12)
        uncertainty = f" · 시간 ±{active['time_error_s']:.2f}초" if active['time_error_s'] is not None else ''
        line(108, 127, f'현재 추정 관측 · 조건 차이 미보정{uncertainty}', 10, 'muted')
        return True
    sample = active.get('sample') is True
    corner = 'T5' if sample else active['corner_label']
    method = '뒤 슬립 추정' if sample else active['method_label']
    tolerance = .5 if sample else active['tolerance_deg']
    line(6, 27, f"{corner} · {active['phase_label']} · {LABELS[active['comparison']]}", 14, color, True)
    line(28, 58, f"{method} {active['peak_deg']:.1f}°", 23, 'text', True)
    line(59, 80, f"내 빠른 통과 {active['low_deg']:.1f}–{active['high_deg']:.1f}° · {active['fast_count']}회", 13)
    line(81, 105, f"{active['window_label']}  {active['delta_s']:+.2f}초", 14)
    origin = ('현재 통과' if live_validated and not sample and active['source'] == 'IRACING_LIVE'
              else '샘플' if sample else '합성 재생' if active['source'] == 'SYNTHETIC' else '기록 재생')
    line(106, 127, f'{origin} · 0.3초 유지 피크 · 비교 여유 ±{tolerance:g}°', 10, 'muted')
    return True
