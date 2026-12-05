import React from 'react';
import { Card, CardHeader, CardTitle, CardDescription, CardContent, CardFooter } from './ui/card';
import { Badge } from './ui/badge';
import { Empty, EmptyHeader, EmptyTitle, EmptyDescription } from './ui/empty';
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from './ui/table';

const groups = [['technique','제동·가속'],['settings','BB·ABS·TC'],['chains','연속 코너'],['impacts','연석·충격']];
const reasons = {INCOMPLETE_WINDOW:'구간 전체 미기록',SAMPLE_GAP:'기록 간격·진행 방향 불일치',
  UNSAFE_OR_UNCONFIRMED_STATE:'안전 상태 미확인',INCIDENT:'구간 내 인시던트',CONTROL_CHANGED:'구간 도중 조작 설정 변경',
  CONDITION_CHANGED:'노면·컴파운드 변경',INPUT_MISSING:'필수 채널 없음',SESSION_ID_MISSING:'세션 식별 정보 없음',CHANNELS_UNSUPPORTED:'지원 채널 부족'};
const actions = {slip_turnin_brake_lower:'턴인 제동량 조금 줄이기',slip_entry_speed_lower:'진입 속도 조금 낮추기',
  release_earlier:'브레이크 조금 일찍 풀기',release_later:'제동 조금 더 이어가기',
  throttle_earlier:'가속 조금 일찍 시작하기',throttle_later:'가속 시작 조금 기다리기',
  chain_entry_slower:'연속 코너 첫 진입 속도 조금 낮추기'};
const measurements = {brake_release_m:['제동 해제 위치 · 진입 기준','m',1],
  brake_release_rate_per_s:['제동 해제 속도','%p/s',100],throttle_start_m:['가속 시작 위치 · 정점 기준','m',1],
  throttle_ramp_per_s:['가속 페달 20→80% 속도','%p/s',100],time_s:['결과 구간 시간','초',1],
  peak_deg:['추정 슬립','°',1],entry_speed:['진입 속도','km/h',3.6],end_speed:['결과 구간 끝속도','km/h',3.6],
  exit_speed_mps:['코너 탈출 속도','km/h',3.6],relifts:['재리프트','회',1],
  brake_at_turnin:['턴인 제동량','%',100],corrections:['조향 수정','회',1],settling_s:['정착 시간','초',1]};

function ObservedComparison({item, actionable}) {
  const evidence = (item.comparison_evidence || []).filter(row=>measurements[row.field]);
  return <li className="flex flex-col gap-2">
    <div className="flex flex-wrap items-center gap-2"><Badge variant="outline">{item.evaluation_scope==='connected_section' || item.kind==='chain' ? '연결 구간 전체 비교' : '코너 관측 비교'}</Badge>
      <strong>{(item.evaluation_members || item.members || []).join(' → ') || '측정 구간'}</strong></div>
    <p>{actionable ? actions[item.action] || item.text : '페달 조작 속도도 달라, 시점만 바꾸라는 안내는 보류합니다.'}</p>
    {item.evaluation_scope==='connected_section' && <p>조작·슬립 측정: {(item.members || []).join(' → ')}{item.kind==='chain' ? '의 첫 코너' : ''} · 시간·끝속도: 연결 구간 전체</p>}
    {actionable && Number.isFinite(item.gain_s) && <p>이전 비교 통과의 구간 시간이 {item.gain_s.toFixed(2)}초 짧았습니다. 다음 통과에서 확인할 조작입니다.</p>}
    {evidence.length>0 && <details><summary>측정값 비교</summary><Table>
      <TableCaption>위치의 음수는 기준점 이전입니다. 페달 속도는 초당 변화량이며 목표값이 아닙니다.</TableCaption>
      <TableHeader><TableRow><TableHead>측정 항목</TableHead><TableHead>최근 통과</TableHead><TableHead>이전 비교</TableHead></TableRow></TableHeader>
      <TableBody>{evidence.map(row=>{const [label,unit,scale]=measurements[row.field];
        const value=n=>Number.isFinite(n) ? `${(n*scale).toFixed(unit==='회'?0:2)} ${unit}` : '미관측';
        return <TableRow key={row.field}><TableCell>{label}</TableCell><TableCell>{value(row.latest)}</TableCell><TableCell>{value(row.reference)}</TableCell></TableRow>;
      })}</TableBody>
    </Table></details>}
  </li>;
}

export default function DrivingLearning({ learning, connected = true }) {
  const result = connected ? learning : null;
  const items = groups.flatMap(([key,label]) => (result?.[key] || []).map(item => ({...item,group:label})));
  const exclusions = Object.entries(result?.rejections || result?.last_rejections || {}).filter(([,n])=>n>0);
  const slip = result?.slip_coaching;
  const observed = (slip?.observed_candidates || []).slice(0,8);
  const measured = (slip?.measured_comparisons || []).filter(item=>item.reason==='RATE_CHANGED').slice(0,8);
  return <Card asChild><section aria-label="개인 주행 학습">
    <CardHeader><div className="flex flex-wrap items-center gap-2"><CardTitle>개인 주행 학습</CardTitle>
      <Badge variant="secondary">{!result ? '주행 대기' : result.state === 'UNSUPPORTED' ? '채널 확인 필요' : result.state === 'CONFIRMED' ? '반복 이득 확인' : '학습 중'}</Badge></div>
      <CardDescription>비슷한 조건의 내 통과를 비교합니다. 코너와 연결 구간의 이득은 합산하지 않습니다.</CardDescription></CardHeader>
    <CardContent className="flex flex-col gap-3">
      {result && <p>저장 구간 {result.observations || 0}회 · 주변 차량까지 확인된 구간 {result.eligible || 0}회</p>}
      {result?.automatic_focus && <p>관측 시간차와 오차를 비교해 안내할 조작 하나를 자동으로 고릅니다. 주행 중 과제를 선택할 필요가 없습니다.</p>}
      {slip?.automatic_enabled && <p>슬립 안내는 최근 통과와 이전 정상 통과부터 비교합니다. 한 랩에 한 조작을 안내하고, 전달 완료 후 다음 3회 통과의 결과를 확인합니다.</p>}
      {observed.length>0 && <section aria-label="슬립을 반영한 다음 조작"><h3>슬립을 반영한 다음 조작</h3>
        <ul className="flex flex-col gap-3">{observed.map((item,i)=><ObservedComparison key={`${item.window}-${item.action}-${i}`} item={item} actionable />)}</ul></section>}
      {measured.length>0 && <details><summary>페달 조작 속도 비교</summary><ul className="flex flex-col gap-3">{measured.map((item,i)=><ObservedComparison key={`${item.window}-${i}`} item={item} actionable={false} />)}</ul></details>}
      {result?.assessment && <p role="status">{(result.assessment.members || []).join(' → ')} 안내 후 비교{result.assessment.evaluation_scope==='connected_section' ? ` · ${(result.assessment.evaluation_members || result.assessment.members || []).join(' → ')} 전체 결과` : ''} · {result.assessment.compared_passes}/3회 · {{
        OBSERVING: '비슷한 조건의 다음 통과를 확인 중입니다.',
        IMPROVED: '안내한 방향으로 조작한 통과에서 구간 시간이 줄었고 탈출 속도도 유지됐습니다.',
        NO_CLEAR_CHANGE: '뚜렷한 개선은 아직 확인되지 않았습니다.',
        CONDITIONS_CHANGED: '주행 조건이 달라 개선 여부를 판단하지 않았습니다.',
        INSUFFICIENT_COMPARISONS: '비교 가능한 통과가 부족해 평가를 마쳤습니다.',
      }[result.assessment.state]}{Number.isFinite(result.assessment.delta_s) ? ` · 안내 전 대비 ${result.assessment.delta_s>=0?'+':''}${result.assessment.delta_s.toFixed(2)}초` : ''} 효과의 원인까지 확정하는 평가는 아닙니다.</p>}
      {items.length ? <ul className="flex flex-col gap-3">{items.map((item,i)=><li key={`${item.group}-${item.window}-${i}`}>
        <div className="flex flex-wrap items-center gap-2"><Badge variant="outline">{item.group}</Badge><strong>{(item.members || []).join(' → ') || '측정 구간'}</strong></div>
        <p>{item.text}</p><p className="text-muted-foreground">{Number.isFinite(item.gain_s) ? `관측 이득 ${item.gain_s.toFixed(2)}초 · ` : ''}{item.pairs}쌍 비교{item.validation_pairs ? ` · 후반 ${item.validation_pairs}쌍 재확인` : ''}
          {item.kerb_verified === false ? ' · 연석 여부 미확인' : ''}</p>
        {item.values && item.deltas_high_minus_low && <p className="text-muted-foreground">{item.control?.toUpperCase()} {item.values[0]} → {item.values[1]}
          {Number.isFinite(item.deltas_high_minus_low.time_s) ? ` · 구간 시간 ${item.deltas_high_minus_low.time_s>=0?'+':''}${item.deltas_high_minus_low.time_s.toFixed(2)}초` : ''}
          {Number.isFinite(item.deltas_high_minus_low.end_speed) ? ` · 마지막 속도 ${(item.deltas_high_minus_low.end_speed*3.6).toFixed(1)}km/h 차이` : ''}</p>}
      </li>)}</ul> : observed.length===0 && <Empty><EmptyHeader><EmptyTitle>{result?.state==='UNSUPPORTED' ? '이 기록은 필요한 채널이 부족합니다' : '반복 비교를 모으고 있습니다'}</EmptyTitle>
        <EmptyDescription>{slip?.automatic_enabled ? '현재 비교할 조작을 찾고 있습니다. 최근의 정상 통과와 측정 가능한 시간·입력을 확인합니다.' : '최소 4쌍의 서로 다른 통과와 이후 기록의 재확인이 필요합니다. 주변 차량이나 조건을 모르면 추천을 보류합니다.'}</EmptyDescription></EmptyHeader></Empty>}
      {exclusions.length>0 && <details><summary>최근 제외 사유</summary><ul>{exclusions.map(([key,n])=><li key={key}>{reasons[key] || '필수 관측 조건 부족'} · {n}회</li>)}</ul></details>}
      {result?.failure && <p role="status">학습 기록을 읽거나 저장하지 못했습니다. 기존 주행 기능은 계속 사용할 수 있습니다.</p>}
      {result?.dropped_windows>0 && <p>학습 처리 대기로 제외한 구간 {result.dropped_windows}회</p>}
    </CardContent>
    <CardFooter><p className="text-muted-foreground">반복 관측 결과이며 최적값이나 변경 효과의 인과관계를 확정하지 않습니다. 현재 조건이 맞으면 선택한 학습 음성으로 다음 코너 전에 안내합니다.</p></CardFooter>
  </section></Card>;
}
