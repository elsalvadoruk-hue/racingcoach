"""Review two laps from an existing slip import report, without SDK or history I/O.

python scripts/review_slip_pair.py --report report.json --baseline 26 --target 27 --out new-folder
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'iRacing_Backend'))
from slip_pair_review import MAX_BYTES, compare_report


def render_review(review):
    # Embedded JSON is inert even if an imported label contains </script>.
    payload = json.dumps(review, ensure_ascii=False, allow_nan=False).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    title = html.escape(str(review.get('vehicle') or '주행 기록'))
    track = html.escape(str(review.get('track') or ''))
    return TEMPLATE.replace('@@TITLE@@', title).replace('@@TRACK@@', track).replace('@@DATA@@', payload)


def review_file(path, baseline, target, out):
    path, out = Path(path), Path(out)
    if out.exists():
        raise ValueError('Output folder exists; choose a new folder')
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('Report exceeds 4 MB')
    with path.open('rb') as stream:
        content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValueError('Report exceeds 4 MB')
    def reject_constant(value):
        raise ValueError('Nonfinite JSON value: ' + value)
    report = json.loads(content.decode('utf-8'), parse_constant=reject_constant)
    review = compare_report(report, baseline, target)
    review['input_sha256'] = hashlib.sha256(content).hexdigest()
    page = render_review(review)
    out.mkdir(parents=True, exist_ok=False)
    with (out / 'comparison.json').open('x', encoding='utf-8') as stream:
        json.dump(review, stream, ensure_ascii=False, allow_nan=False, indent=2)
    with (out / 'index.html').open('x', encoding='utf-8') as stream:
        stream.write(page)
    return review


TEMPLATE = '''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<title>두 랩의 슬립 비교</title><style>
:root{color-scheme:dark;font-family:system-ui,sans-serif;background:#0e1622;color:#ecf2fa}*{box-sizing:border-box}
body{margin:0;padding:28px}main{max-width:1240px;margin:auto}h1{font-size:30px;margin:0 0 8px}h2{font-size:20px}
p{line-height:1.65}.muted{color:#b9c7d8}.note,aside{background:#192638;border:1px solid #33455c;border-radius:12px;padding:18px;margin:20px 0}
.stats{display:flex;flex-wrap:wrap;gap:12px}.stat{padding:14px 20px;border:1px solid #34455a;border-radius:10px}.stat b{display:block;font-size:22px}
label{display:inline-flex;align-items:center;gap:10px;margin:12px 0}select,button{font:inherit;color:inherit;background:#20364f;border:1px solid #61758c;border-radius:6px;padding:8px 12px;cursor:pointer}
button:hover,button:focus-visible{background:#315171}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:12px 10px;border-bottom:1px solid #34455a;text-align:left;vertical-align:top}th{color:#c8d8ec}td{min-width:100px}td:last-child{min-width:215px}a{color:#9cd0ff}.bars{min-width:155px}.bar{height:5px;margin:4px 0 9px;border-radius:3px;width:var(--width);max-width:100%}.baseline{background:#80bafa}.target{background:#deb7f8}.legend{display:flex;gap:20px;flex-wrap:wrap}.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}.details-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}.detail{padding:12px;background:#101c2b;border-radius:8px}.small{font-size:13px}summary{cursor:pointer}code{overflow-wrap:anywhere}noscript{display:block;padding:18px}
@media(max-width:600px){body{padding:16px}h1{font-size:25px}.note,aside{padding:14px}.stat{padding:10px 14px}}
</style></head><body><main><h1>두 랩의 슬립 비교</h1><p class="muted">@@TITLE@@ · @@TRACK@@</p>
<div id="stats" class="stats"></div>
<p class="note">같은 구간의 <strong>진입·회전·탈출</strong>을 각각 비교합니다. 각도는 차량 모델의 추정값이며 작을수록 좋다는 뜻이 아닙니다. 부분 관측값은 보여주되 전체 구간의 변화로 판정하지 않습니다.</p>
<p id="reference" class="muted"></p><label for="phase">비교할 단계 <select id="phase"><option value="entry">진입</option><option value="mid">회전</option><option value="exit" selected>탈출</option></select></label>
<div id="legend" class="legend small"></div><p class="small muted">구간 버튼을 누르면 모든 단계와 보류 이유를 확인할 수 있습니다. C 번호는 앱의 자동 분석 구간으로 공식 코너 번호와 다릅니다.</p>
<div class="scroll"><table><thead><tr><th>자동 구간</th><th id="angle-head">유지 슬립 피크</th><th>각도 차이</th><th>결과 구간 시간 차이</th><th>해석</th></tr></thead><tbody id="rows"></tbody></table></div>
<aside id="detail" aria-live="polite"></aside>
<p class="note">시간 차이는 비교 랩 − 기준 랩입니다. 음수면 기록된 결과 구간 시간이 짧습니다. 두 구간의 경계 표본 오차를 합쳐 작은 차이를 구별합니다. 이 오차는 주행 조건·차량 모델의 전체 오차가 아닙니다. 결과 구간은 겹칠 수 있으므로 시간 차이를 더해 랩 차이로 계산하지 않습니다.</p>
<p>이번 페이지는 저장된 IBT의 사후 비교입니다. 자동 카드·테두리와 조작 추천은 아직 보류 상태입니다. 출구 테두리는 각도 비교만, 카드는 결과 구간 완료 후 시간 차이까지 다룹니다.</p>
<p><a href="comparison.json">상세 비교 자료 받기</a></p><noscript>이 페이지의 단계 선택에는 JavaScript가 필요합니다. 상세 비교 자료 링크에서 모든 수치를 확인할 수 있습니다.</noscript>
</main><script id="review-data" type="application/json">@@DATA@@</script><script>
'use strict';
const data=JSON.parse(document.getElementById('review-data').textContent), names={entry:'진입',mid:'회전',exit:'탈출'};
const labels={INCOMPLETE_COVERAGE:'일부 구간 관측 부족',INCOMPLETE_PHASE:'단계 관측 부족',DIRECTION_TRANSITION:'회전 방향 전환',NO_SUSTAINED_WINDOW:'0.3초 유지 피크 없음',PHASE_MISSING:'해당 단계 피크 없음',PHASE_PEAK_MISSING:'해당 단계 피크 없음',OUTCOME_WINDOW_PARTIAL:'결과 구간 일부 미기록',OUTCOME_WINDOW_MISSING:'결과 구간 미기록',ORIGIN_UNVERIFIED:'속도 원점 검증 대기',GEOMETRY_UNVERIFIED:'차량 형상 검증 대기',TRAFFIC_UNVERIFIED:'주변 차량 영향 미확인',CONTROLS_UNVERIFIED:'차량 설정 관측 부족',CORNER_BOUNDARIES_UNVERIFIED:'자동 구간 경계 검증 대기',OCCURRENCE_ANCHOR_MISSING:'실제 발생 시각 대조 자료 없음',SESSION_KEY_MISSING:'실시간 주행 대조 자료 없음',STABILITY_UNVERIFIED:'안정성 검증 대기',INPUTS_NOT_ISOLATED:'조작 영향 분리 전',DAMAGE_STATE_UNVERIFIED:'차량 손상 상태 미확인',TRAJECTORY_UNVERIFIED:'주행선 검증 대기',TURNIN_UNVERIFIED:'턴인 검증 대기',TYRE_EPOCH_UNVERIFIED:'타이어 교체 이력 미확인',TIME_GAP:'표본 공백',SOURCE_OR_METHOD_MISMATCH:'측정 방식 불일치',PROVENANCE_MISMATCH:'측정 근거 불일치',CORNER_DEFINITION_MISMATCH:'구간 경계 불일치',WINDOW_DEFINITION_MISMATCH:'결과 구간 불일치',OBSERVATION_MISSING:'관측 기록 없음',OBSERVATION_CONFLICT:'중복 기록 충돌',REFERENCE_LEARNING:'개인 비교 범위 준비 중'};
Object.assign(labels,{OBSERVATION_SEGMENT_MISMATCH:'랩 기록 구간 불일치',OBSERVATION_INVALID:'무효 관측',CORNER_BOUNDARY_MISMATCH:'코너 경계 불일치',OUTCOME_WINDOW_MISMATCH:'결과 구간 불일치',MODEL_IDENTITY_MISMATCH:'측정 방식·차량 모델 불일치',PHASE_MEASUREMENT_MISSING:'해당 단계 피크 없음',SOURCE_UNVERIFIED:'기록 원천 미확인',OUTCOME_MEASUREMENT_MISSING:'결과 시간·경계 오차 관측 부족',COMPARISON_VALIDATION_REQUIRED:'비교 조건 검증 대기'});
const number=(v,unit='',digits=2)=>Number.isFinite(v)?v.toFixed(digits)+unit:'—';
const signed=(v,unit='',digits=2)=>{if(!Number.isFinite(v))return '보류';if(Math.abs(v)<.5*10**(-digits))return (0).toFixed(digits)+unit;return (v>0?'+':'')+v.toFixed(digits)+unit;};
const el=(tag,text,cls)=>{const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;};
const describe=rs=>[...new Set(rs||[])].map(r=>labels[r]||r).join(' · ');
for(const [label,value] of [['기준 랩',data.baseline_lap+'랩'],['비교 랩',data.target_lap+'랩'],['자동 구간',data.corners.length+'개'],['자동 표시','보류']]){const node=el('div',undefined,'stat');node.append(el('span',label),el('b',value));document.getElementById('stats').append(node);}
document.getElementById('reference').textContent='개인 빠른 통과 범위에는 이전의 비교 가능한 독립 통과가 최소 8개 필요합니다. 두 랩의 여러 구간·단계를 별도 랩으로 세지 않습니다.';
for(const [lap,cls] of [[data.baseline_lap,'baseline'],[data.target_lap,'target']]){const node=el('span');node.append(el('i',undefined,'dot '+cls),document.createTextNode(lap+'랩'));document.getElementById('legend').append(node);}
function detail(c){const box=document.getElementById('detail');box.replaceChildren(el('h2',c.corner_id+' · 단계별 기록'));const grid=el('div',undefined,'details-grid');for(const p of c.phases){const part=el('div',undefined,'detail');part.append(el('strong',names[p.phase]),el('p',data.baseline_lap+'랩 '+number(p.baseline_deg,'°')+' → '+data.target_lap+'랩 '+number(p.target_deg,'°')),el('p','차이 '+signed(p.delta_deg,'°'),'small'),el('p',describe(p.reason_codes)||'동일 단계의 관측값 비교','small muted'));grid.append(part);}box.append(grid);const reasons=el('details');reasons.append(el('summary','전체 보류·확인 사유'),el('p',describe(c.reason_codes)||'추가 근거 확인 대기','small'));box.append(reasons);}
function render(){const phase=document.getElementById('phase').value,body=document.getElementById('rows');body.replaceChildren();document.getElementById('angle-head').textContent=names[phase]+' 유지 슬립 피크';const max=Math.max(1,...data.corners.flatMap(c=>c.phases.filter(p=>p.phase===phase).flatMap(p=>[Math.abs(p.baseline_deg||0),Math.abs(p.target_deg||0)])));for(const c of data.corners){const p=c.phases.find(p=>p.phase===phase),o=c.outcome,row=el('tr'),id=el('td'),button=el('button',c.corner_id);button.type='button';button.addEventListener('click',()=>detail(c));id.append(button);const chart=el('td',undefined,'bars');for(const [v,lap,cls] of [[p.baseline_deg,data.baseline_lap,'baseline'],[p.target_deg,data.target_lap,'target']]){chart.append(el('span',lap+'랩 '+number(v,'°'),'small'));const bar=el('div',undefined,'bar '+cls);bar.style.setProperty('--width',(Number.isFinite(v)?Math.abs(v)/max*100:0)+'%');chart.append(bar);}const time=el('td',signed(o.delta_s,'초',3));if(Number.isFinite(o.boundary_error_s))time.append(el('div','경계 표본 오차 합 '+number(o.boundary_error_s,'초',3),'small muted'));const status=o.status==='within_sampling_error'?'시간 차이가 표본 오차 범위 안':o.status==='shorter'?'기록된 결과 구간 시간이 짧음':o.status==='longer'?'기록된 결과 구간 시간이 김':'결과 시간 비교 보류';const note=el('td',status);if(p.delta_deg===null)note.append(el('div',describe(p.reason_codes)||'각도 비교 보류','small muted'));row.append(id,chart,el('td',signed(p.delta_deg,'°')),time,note);body.append(row);}}
document.getElementById('phase').addEventListener('change',render);render();if(data.corners.length)detail(data.corners[0]);
</script></body></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True)
    parser.add_argument('--baseline', type=int, required=True)
    parser.add_argument('--target', type=int, required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    try:
        result = review_file(args.report, args.baseline, args.target, args.out)
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(2, str(error) + '\n')
    print(json.dumps(dict(corners=len(result['corners']), live_enabled=False, learning_eligible=False)))


if __name__ == '__main__':
    main()
