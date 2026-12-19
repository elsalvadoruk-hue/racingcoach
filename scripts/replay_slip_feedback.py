"""Replay normalized passes through comparison, HUD arbitration and native drawing.

No game connection, audio, personal settings or default history file is used.
--demo uses explicitly synthetic passes and safety observations. --input requires
recorded/fixture contexts; missing safety fields are never filled as safe.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'iRacing_Backend'))
from slip_delivery import SlipDeliveryReplay
from slip_events import build_feedback
from slip_feedback import FLAGS
from slip_history import MAX_BYTES, clean_pass, finite
if __package__:
    from .replay_slip_pipeline import demo_rows, replay
else:
    from replay_slip_pipeline import demo_rows, replay

MAX_STEPS = 120


def demo_input():
    rows = demo_rows()
    target = deepcopy(rows[-1])
    target.update(lap=9, start_s=rows[-1]['start_s']+100., end_s=rows[-1]['end_s']+100.)
    target['metrics'].update(peak_deg=4.8, time_s=10.4)
    rows.append(target)
    cases = []
    for title, hazard, kind in (
        ('카드 표시와 3초 뒤 복원', None, 'card'),
        ('테두리 표시와 1.5초 뒤 복원', None, 'border'),
        ('음성 질문 시작', 'no_question', 'card'),
        ('다른 무전 시작', 'no_radio', 'card'),
        ('긴급 경고 시작', 'no_urgent', 'card'),
        ('연결 끊김', 'source_fresh', 'card'),
        ('표시 선호 끄기', 'preference', 'card'),
        ('세션 변경', 'epoch', 'card'),
        ('재생 시각 되감기', 'rewind', 'card'),
        ('비교 기준 만료', 'reference_age_s', 'card'),
    ):
        safe = dict.fromkeys(FLAGS, True)
        safe.update(no_radio=True, no_urgent=True, epoch=0, lap=9,
                    outside_corner=True, reference_age_s=.1,
                    quiet_s=5., since_corner_s=5., next_input_s=8.)
        preferences = dict(card=True, border=True)
        start = 10. if kind == 'border' else 15.
        steps = [dict(at=start, context=deepcopy(safe), preferences=deepcopy(preferences),
                      offers=[dict(row_index=8, exit_at=10., kind=kind,
                                   corner_label='T5', window_label='진입→출구 100m 뒤')])]
        changed = deepcopy(safe)
        changed_prefs = deepcopy(preferences)
        if hazard in ('no_question', 'no_radio', 'no_urgent', 'source_fresh'):
            changed[hazard] = False
        elif hazard == 'preference':
            changed_prefs[kind] = False
        elif hazard == 'epoch':
            changed['epoch'] = 1
        elif hazard == 'reference_age_s':
            changed['reference_age_s'] = 2.1
        second = start+.5 if hazard else start+(1.5 if kind == 'border' else 3.)
        if hazard == 'rewind':
            second = start-.5
        steps.append(dict(at=second, context=changed, preferences=changed_prefs))
        resumed = deepcopy(safe)
        if hazard == 'epoch':
            resumed['epoch'] = 1
        steps.append(dict(at=max(start+1., second+.25), context=resumed,
                          preferences=deepcopy(preferences)))
        cases.append(dict(name=title, steps=steps))
    return dict(version=1, synthetic=True, rows=rows, cases=cases)


def validate_input(value):
    if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('Expected version 1 replay input')
    rows = value.get('rows')
    try:
        valid_rows = isinstance(rows, list) and 1 <= len(rows) <= 1800 and all(clean_pass(r) is not None for r in rows)
    except (TypeError, ValueError, OverflowError):
        valid_rows = False
    if not valid_rows:
        raise ValueError('Expected 1..1800 normalized slip pass summaries')
    cases = value.get('cases')
    if not isinstance(cases, list) or not 1 <= len(cases) <= 20:
        raise ValueError('Expected 1..20 explicit replay cases with safety contexts')
    count = 0
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get('name'), str) or not 1 <= len(case['name']) <= 80:
            raise ValueError('Invalid case name')
        steps = case.get('steps')
        if not isinstance(steps, list) or not steps:
            raise ValueError('A replay case requires explicit steps')
        count += len(steps)
        if count > MAX_STEPS:
            raise ValueError('Replay exceeds 120 steps')
        for step in steps:
            if not isinstance(step, dict) or finite(step.get('at')) is None or step['at'] < 0:
                raise ValueError('Invalid monotonic replay time')
            if not isinstance(step.get('context'), dict) or not isinstance(step.get('preferences'), dict):
                raise ValueError('Explicit safety context and display preferences are required')
            offers = step.get('offers', [])
            if not isinstance(offers, list) or len(offers) > 8:
                raise ValueError('At most eight offers per step')
            for offer in offers:
                if (not isinstance(offer, dict) or type(offer.get('row_index')) is not int
                        or not 0 <= offer['row_index'] < len(rows)
                        or finite(offer.get('exit_at')) is None or offer['exit_at'] < 0
                        or offer.get('kind') not in ('card', 'border')):
                    raise ValueError('Invalid replay offer')
    return value


def replay_feedback(value):
    validate_input(value)
    rows = value['rows']
    output = dict(version=1, replay_only=True, live_coaching_enabled=False,
                  synthetic=value.get('synthetic') is True, cases=[])
    # Exercise the actual existing worker; the default history is memory-only.
    output['learning'] = replay(rows)
    for case in value['cases']:
        delivery = SlipDeliveryReplay()
        frames = []
        for step in case['steps']:
            now, context, preferences = step['at'], step['context'], step['preferences']
            offered = []
            for request in step.get('offers', []):
                index = request['row_index']
                envelope = build_feedback(rows[index], rows, epoch=context.get('epoch'),
                                          exit_at=request['exit_at'], kind=request['kind'],
                                          corner_label=request.get('corner_label', '코너'),
                                          window_label=request.get('window_label', '결과 구간'))
                accepted = delivery.offer(envelope, now, context, preferences)
                offered.append(dict(accepted=accepted, reasons=envelope.get('reason_codes', [])))
            active = delivery.tick(now, context, preferences)
            frames.append(dict(at=now, active=active, offers=offered))
        output['cases'].append(dict(name=case['name'], frames=frames, diagnostics=delivery.snapshot()))
    return output


def html_report(result):
    from overlay_slip_replay import render_replay_frames
    from overlay_studio import defaults
    config = defaults()
    config['modes']['practice'] = 'inputs'
    config['slip'] = dict(card=True, border=True)
    value = dict(config=config, game='iracing', session='practice', scene='after', availability='personal',
                 appearance=dict(width=130, height=130, content_opacity=100, background_opacity=90), pixel_ratio=1.)
    rendered = []
    for case in result['cases']:
        images = render_replay_frames(value, case['frames'])
        rendered.append(dict(name=case['name'], frames=[dict(at=f['at'], visible=i['active'], svg=i['svg'])
                                                       for f, i in zip(case['frames'], images)]))
    payload = json.dumps(rendered, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    provenance = '가상 9랩으로 생성한 통합 재생' if result['synthetic'] else '명시한 통과 요약·안전 상태로 생성한 재생'
    document = '''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>슬립앵글 통합 재생</title><style>
body{margin:0;background:#101821;color:#e7eef6;font:16px system-ui,sans-serif}main{max-width:780px;margin:48px auto;padding:24px}
h1{font-size:26px}p{line-height:1.65;color:#b8c9d9}select,button,input{font:inherit}select,button{padding:10px;background:#223447;color:#fff;border:1px solid #4e647a;border-radius:6px}
#screen{margin:28px 0;min-height:195px;overflow:auto}#screen svg{display:block;max-width:100%;height:auto}button{cursor:pointer;margin-right:8px}input{width:100%;margin:24px 0}#status{font-variant-numeric:tabular-nums}label{display:block;margin-bottom:10px}
</style><main><h1>슬립앵글 통합 재생</h1><p>PROVENANCE. 비교 이벤트 → 질문·무전 우선순위 → 실제 네이티브 HUD 렌더러를 거친 결과입니다. 원래 입력 그래프는 가상 배경입니다. 실주행 자동 안내는 꺼져 있습니다.</p>
<label for="case">확인할 상황</label><select id="case"></select><div id="screen"></div><div id="status" aria-live="polite"></div>
<input id="step" type="range" min="0" max="2" value="0" aria-label="재생 단계"><div><button id="play">순서대로 재생</button><button id="next">다음 장면</button></div>
<p>질문·무전·경고가 시작되거나 기준이 만료되면 표시를 닫습니다. 조건이 다시 좋아져도 취소한 카드를 다시 띄우지 않습니다. 각도가 범위 안이라는 이유만으로 성공이나 그립 여유를 뜻하지 않습니다.</p></main>
<script id="frames" type="application/json">PAYLOAD</script><script>
const data=JSON.parse(document.getElementById('frames').textContent),choice=document.getElementById('case'),slider=document.getElementById('step');let timer;
data.forEach((c,i)=>{const o=document.createElement('option');o.value=i;o.textContent=c.name;choice.append(o)});
function stop(){clearTimeout(timer);document.getElementById('play').textContent='순서대로 재생'}
function show(){const frames=data[+choice.value].frames;slider.max=frames.length-1;const f=frames[+slider.value];document.getElementById('screen').innerHTML=f.svg;document.getElementById('status').textContent=`${+slider.value+1}/${frames.length} · 재생 시각 ${f.at.toFixed(2)}초 · ${f.visible?'슬립 표시 중':'원래 그래프'}`}
choice.onchange=()=>{stop();slider.value=0;show()};slider.oninput=()=>{stop();show()};document.getElementById('next').onclick=()=>{stop();slider.value=(+slider.value+1)%(+slider.max+1);show()};
document.getElementById('play').onclick=()=>{stop();slider.value=0;show();document.getElementById('play').textContent='재생 중';function next(){const a=data[+choice.value].frames,n=+slider.value;if(n===a.length-1){stop();return}timer=setTimeout(()=>{slider.value=n+1;show();next()},Math.max(250,Math.abs(a[n+1].at-a[n].at)*1000))}next()};show();
</script></html>'''
    return document.replace('PROVENANCE', provenance).replace('PAYLOAD', payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--demo', action='store_true')
    source.add_argument('--input', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--html', type=Path)
    args = parser.parse_args()
    for path in (args.report, args.html):
        if path and path.exists():
            parser.error('Output exists; use a new output path')
    paths = [p.resolve() for p in (args.input, args.report, args.html) if p is not None]
    if len(set(paths)) != len(paths):
        parser.error('Input and output paths must differ')
    if args.input and args.input.stat().st_size > MAX_BYTES:
        parser.error('Input exceeds 4 MB')
    value = json.loads(args.input.read_text('utf-8')) if args.input else demo_input()
    try:
        result = replay_feedback(value)
        output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        html = html_report(result) if args.html else None
    except (ValueError, TypeError, RuntimeError) as exc:
        parser.error(str(exc))
    if args.report:
        with args.report.open('x', encoding='utf-8') as stream:
            stream.write(output)
        print(str(args.report))
    if args.html:
        with args.html.open('x', encoding='utf-8') as stream:
            stream.write(html)
        print(str(args.html))
    if not args.report and not args.html:
        print(output)


if __name__ == '__main__':
    main()
