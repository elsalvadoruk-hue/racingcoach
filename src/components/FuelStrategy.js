import React from 'react';
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from './ui/card';

const finite = value => typeof value === 'number' && Number.isFinite(value);
const measured = value => finite(value) && value >= 0;
const meters = ([low, high]) => low === high ? `${low}m` : `${low}~${high}m`;
const goals = { finish: '무급유 완주', reserve: '무급유 완주 + 안전 여유', off: '절약 피드백 끄기' };
const methods = { LAP_LIMIT: '경기 랩 제한', LEADER_FINISH_ESTIMATE: '선두 완주 시점 추정',
  TIMED_ESTIMATE: '경기 시간과 관측 페이스 추정', PLAYER_FINAL_LAP: '본인 마지막 랩 관측' };
const pitTarget = {
  energy_early: '가상 에너지 부족 · 정차 앞당기기', energy_save_plan: '가상 에너지 절약으로 예정 유지 가능',
  plan_fuel_early: '연료 부족 · 정차 앞당기기', plan_fuel_save: '연료 절약으로 예정 유지 가능',
  plan_both_early: '연료와 가상 에너지 모두 부족 · 정차 앞당기기', plan_both_save: '연료·가상 에너지 동시 절약으로 예정 유지 가능',
};

function ResourceEvidence({ evidence, unit, label, showAmounts = true }) {
  if (!evidence?.consumption_range?.every(measured) || evidence.consumption_range.length !== 2) return null;
  const range = values => values.map(value => value.toFixed(2)).join('~');
  return <div className="text-sm text-muted-foreground">
    <p>{label} 관측 범위 · 최근 {evidence.observed_laps}랩 · {range(evidence.consumption_range)} {unit}/랩</p>
    {evidence.verdict === 'BORDERLINE' && <p>소비량 변화에 따라 완주 가능 여부가 달라집니다. 급유·정차 계획을 확인하세요.</p>}
    {showAmounts && evidence.additional_range?.every(measured) && <p>현재 완주 거리 기준 추가 필요량 {range(evidence.additional_range)} {unit}{label === '연료' ? ' · 설정한 안전 여유 포함' : ''}</p>}
    {showAmounts && evidence.extra_lap_additional_range?.every(measured) && <p>한 랩 더 달리는 경우 {range(evidence.extra_lap_additional_range)} {unit} 추가 필요 · 기본 급유량에 자동 합산하지 않습니다.</p>}
    <p>관측 범위이며 이후 소비량을 보장하지 않습니다.{evidence.state === 'PROVISIONAL' ? ' 관측 랩이 적어 잠정 계산입니다.' : ''}</p>
  </div>;
}

const holds = {
  IN_PIT: '피트 진입 확인 · 차량의 실제 주유 상태를 확인하세요.',
  TANK_FULL: '지금은 탱크가 가득 찼습니다. 주유할 공간이 생기면 필요한 양을 다시 계산합니다.',
  RECHECK: '현재 차량 위치와 경기 정보를 확인하는 동안 급유량 안내를 보류합니다.',
  LEARNING: '급유량 계산을 위해 한 랩 더 관측하고 있습니다.',
  CLOSED: '경기 종료 구간입니다. 다음 급유량 안내를 마칩니다.',
};

const rateOrigins = {
  SESSION: '이번 주행',
  HISTORY: '이 코스와 차량',
  SAME_CAR: '같은 차량의 다른 코스',
  TYPICAL: '다른 차량·코스',
};

function LeaderTime({ view }) {
  const seconds = view.finish_leader_stop_s;
  if (view.game !== 'iracing' || !measured(seconds) || seconds <= 0) return null;
  const source = view.finish_pit_loss_source;
  if (source === 'LEADER_TRANSIT') {
    return <p className="text-sm">선두의 통과 손실 {seconds.toFixed(1)}초만 반영 · 정차 시간 미확인</p>;
  }
  if (view.finish_leader_in_pit) {
    return <p className="text-sm">선두가 지금 피트에 있음 · 남은 예상 손실 {seconds.toFixed(1)}초</p>;
  }
  if (source === 'LEADER_FUEL') {
    return <p className="text-sm">선두의 예상 피트 손실 {seconds.toFixed(1)}초 · 급유만 할 경우</p>;
  }
  if (source === 'LEADER_RELEASE' || source === 'PREVIOUS_STOP') {
    return <p className="text-sm">선두의 예상 피트 손실 {seconds.toFixed(1)}초 · 통과 손실과 {source === 'PREVIOUS_STOP' ? '내 직전 급유 시간' : '기본 대기 시간'} 반영</p>;
  }
  return null;
}

function PitTime({ view }) {
  if (view.fuel_recommended_l <= 0) return null;
  const timed = view.finish_method === 'TIMED_ESTIMATE';
  if (view.game === 'lmu' && timed && !(view.pit_loss_s > 0)) {
    return <p className="mt-2 border-t border-primary/20 pt-2 text-sm">피트 총손실을 반영하지 못해 한 랩분 많을 수 있습니다. 설정에 직접 입력하면 반영합니다.</p>;
  }
  if (view.game !== 'iracing') return null;
  const { pit_loss_s: loss, pit_transit_loss_s: transit, pit_stall_estimate_s: stall } = view;
  const { pit_fuel_flow_s: pump, pit_fuel_wait_s: wait, fuel_seconds_per_litre: seconds } = view;
  const origin = rateOrigins[view.fuel_rate_source];
  const auto = view.pit_loss_source === 'AUTO' && [loss, transit, stall].every(measured);
  const flowKnown = view.pit_loss_source !== 'INPUT' && origin && measured(seconds) && seconds > 0 &&
    measured(view.fuel_rate_lps) && view.fuel_rate_lps > 0;
  if (!timed && !auto && !flowKnown) return null;
  // Of a leader standing in the pits only the rest of its stop is counted: no figure for ours.
  const leaderStop = view.finish_leader_in_pit ? 0 : view.finish_leader_stop_s;
  const applied = leaderStop > 0 || view.finish_own_stop_s > 0;
  const separate = view.finish_leader_in_pit || ['LEADER_TRANSIT', 'LEADER_RELEASE', 'LEADER_FUEL', 'PREVIOUS_STOP'].includes(view.finish_pit_loss_source);
  let note = '피트 총손실 미확인' + (timed && !separate ? ' · 완주 랩 계산에 반영하지 못했습니다.' : '');
  if (view.finish_pit_loss_source === 'GT3_ESTIMATE' && applied) {
    note = '급유 이력이 없어 GT3 기준으로 급유 시간을 추정했습니다. ' +
      (view.finish_assumes_rival_stop ? '선두도 정차한다고 가정했습니다. ' : '') +
      (measured(transit) ? `피트 통과 손실 ${transit.toFixed(1)}초도 반영했습니다.` : '피트 통과 손실 미확인');
  } else if (view.finish_pit_loss_source === 'TYPICAL_STOP' && applied) {
    const typical = leaderStop > 0 ? leaderStop : view.finish_own_stop_s;
    note = `이 트랙의 피트 시간을 아직 몰라 다른 트랙 기록으로 약 ${typical.toFixed(0)}초를 잡았습니다. 피트로드를 지나면 다시 계산합니다.`;
  } else if (view.finish_pit_loss_source === 'SHORTEST_STOP' && applied) {
    const shortest = leaderStop > 0 ? leaderStop : view.finish_own_stop_s;
    // At a service boundary those seconds belong to the smaller order, not to the advised one.
    note = `타이어 작업 순서를 몰라 정차를 짧은 쪽${view.finish_service_boundary ? '으' : `인 ${shortest.toFixed(0)}초`}로 잡았습니다.`;
  } else if (view.finish_pit_loss_source === 'TRANSIT_ONLY' && measured(transit)) {
    note = `통과 손실 ${transit.toFixed(1)}초만 반영 · 정차 시간 미확인`;
  } else if (view.pit_loss_source === 'INPUT' && measured(loss)) {
    note = `직접 입력한 피트 총손실 ${loss.toFixed(1)}초`;
  } else if (auto) {
    const cold = loss - transit - stall;
    note = `통과 ${transit.toFixed(1)}초 · 정차 ${stall.toFixed(1)}초` +
      (cold > .2 ? ` · 타이어 예열 ${cold.toFixed(1)}초` : '') + ` · 예상 총손실 ${loss.toFixed(1)}초`;
  } else if (!measured(transit) && measured(stall)) {
    note = `통과 손실 미확인 · 예상 정차 ${stall.toFixed(1)}초` +
      (timed && !separate ? ' · 완주 랩 계산에 반영하지 못했습니다.' : '');
  }
  return <div className="mt-2 border-t border-primary/20 pt-2 text-sm tabular-nums">
    <p>{separate && '내 차 · '}{note}</p>
    {timed && measured(loss) && !applied && <p>이번 완주 랩 계산에는 앞으로의 정차를 반영하지 않았습니다.</p>}
    {flowKnown && <>
      <p className="text-muted-foreground">{origin} 급유{view.fuel_rate_samples > 0 ? ` ${view.fuel_rate_samples}${view.fuel_rate_source === 'TYPICAL' ? '개 코스' : '회'}` : ''} 기준{view.fuel_rate_source === 'TYPICAL' && ' 추정'} · {seconds.toFixed(3)}초/L</p>
      {measured(pump) && <p className="text-muted-foreground">급유 {pump.toFixed(1)}초
        {measured(wait) ? ` · 전후 대기 ${wait.toFixed(1)}초 (${view.fuel_wait_samples > 0 ? `실측 ${view.fuel_wait_samples}회` : '기본값'})`
          : view.pit_tyres_ordered && measured(stall) ? ' · 정차 시간에 타이어 교체 포함' : ''}</p>}
    </>}
  </div>;
}

// Only the server knows which track and pit route support a paired estimate.
function timedFinish(view) {
  const { finish_forecast_lap: forecast, finish_protected_lap: target, finish_route_samples: samples } = view;
  if (view.game !== 'iracing' || view.finish_method !== 'TIMED_ESTIMATE' ||
      view.fuel_quantity_status !== 'CURRENT' || !Number.isSafeInteger(view.fuel_recommended_l) ||
      view.fuel_recommended_l < 0 || !Number.isSafeInteger(forecast) || forecast <= 0 ||
      !Number.isSafeInteger(target) || target < forecast ||
      [view.finish_crossing_lap, view.finish_total_laps].some(lap => lap !== undefined && lap !== target)) return null;
  return {
    label: forecast === target ? `예상 완주·급유 대비 총 ${target}랩` : `예상 완주 총 ${forecast}랩 · 급유 대비 총 ${target}랩`,
    reversal: view.finish_order_reversal === true || view.finish_service_boundary === true,
    visits: Number.isSafeInteger(samples) && samples > 0 ? ` · 이전 피트 진입 ${samples}회` : '',
  };
}

function ExtraLapSetting({ view, finish }) {
  const { fuel_configured_l: set, fuel_recommended_l: order, finish_crossing_lap: lap } = view;
  if (view.game !== 'iracing' || view.finish_method !== 'TIMED_ESTIMATE' || view.pit_entry_passed ||
      view.stops_needed !== 1 || view.fuel_next_stop_full || !measured(set) || order <= 0 ||
      !Number.isInteger(lap) || lap <= 0) return null;
  // Both protected orders and service cycles already cover the longer distance.
  const settled = !!finish || view.finish_service_boundary;
  const target = settled ? order : view.fuel_recommended_longer_l;
  if (!Number.isInteger(target) || target <= set ||
      (!settled && (!view.finish_may_extend || view.fuel_longer_full || target <= order))) return null;
  const gap = target - set;
  const amount = gap < .01 ? '0.01 L 미만' : `${Number(gap.toFixed(2))} L`;
  if (finish) return <p className="font-semibold">현재 설정에서 {amount} 증량</p>;
  return <p className="font-semibold">{settled
    ? `${lap}랩 대비 · 현재 설정에서 ${amount} 증량`
    : `${lap + 1}랩까지 늘면 현재 설정에서 ${amount} 증량 필요`}</p>;
}

function NextStop({ view, explainFill, zeroBoundary, finish }) {
  const n = view.fuel_recommended_l;
  if (view.fuel_quantity_status !== 'CURRENT' || !Number.isInteger(n) || n < 0) return null;
  const amount = (value, full) => full ? `가득 · 최대 설정 ${value} L` : value === 0 ? '급유 불필요' : `추가 ${value} L`;
  const rate = view.fuel_expected_l_per_lap;
  const change = view.fuel_plan_basis === 'LONG_STINT' ? '이번 경기의 긴 스틴트 소비량 반영'
    : view.fuel_plan_basis === 'ISOLATED_PEAK' ? '최근 5랩 중 한 번 높았던 소비량 보정' : null;
  return <div className="rounded-lg border border-primary/30 bg-primary/5 p-3">
    <p className="text-lg font-semibold tabular-nums">다음 피트 권장 · {zeroBoundary ? '현재 예상 거리 기준 추가 0 L' : amount(n, view.fuel_next_stop_full)}</p>
    {finish && <p className="font-semibold tabular-nums">{finish.label}</p>}
    {finish?.reversal && <p className="text-sm">급유량에 따라 완주 거리가 한 랩 달라질 수 있습니다.</p>}
    {zeroBoundary && <p className="font-semibold">{view.fuel_extension_risk === 'SHORT'
      ? '한 랩 늘면 연료가 부족할 수 있습니다. 피트 진입 전에 다시 확인하세요.'
      : '한 랩 늘면 설정한 안전 여유가 줄어들 수 있습니다.'}</p>}
    {measured(view.fuel_configured_l) && <p className="text-sm">현재 급유 설정 {view.fuel_configured_l} L</p>}
    <ExtraLapSetting view={view} finish={finish} />
    {!finish && view.game === 'iracing' && view.finish_service_boundary && view.fuel_rate_source === 'HISTORY' &&
      Number.isInteger(view.pit_entry_fuel_samples) && view.pit_entry_fuel_samples >= 3 &&
      <p className="text-sm">피트 입구부터 결승선까지 같은 차로 달린 {view.pit_entry_fuel_samples}경기의 소비량을 반영해 권장량을 1 L 줄였습니다.</p>}
    {explainFill ? <p className="text-sm">안전 여유 {view.reserve_laps.toFixed(1)}랩
      {view.reserve_laps > 0 && ` (${view.fuel_reserve_l.toFixed(2)} L) 포함`} · 1 L 단위 올림</p>
      : n > 0 && <p className="text-sm">{view.fuel_next_stop_full ? '탱크에 남은 공간만큼 주유됩니다.' : '설정한 안전 여유 포함'}</p>}
    {view.fuel_next_stop_full && measured(view.fuel_reserve_deficit_l) && view.fuel_reserve_deficit_l > 0 &&
      <p className="font-semibold">한 번 가득 채워도 설정한 안전 여유까지 최소 {view.fuel_reserve_deficit_l.toFixed(2)} L 부족할 전망입니다.</p>}
    {['CLOCK','PLAYER'].includes(view.finish_boundary) && measured(view.finish_boundary_s) &&
      <p className="text-sm">{view.finish_boundary === 'CLOCK' ? '시간 종료와 선두의 결승선 통과' : '선두의 완주와 내 결승선 통과'} 사이 예상 차이 {view.finish_boundary_s.toFixed(1)}초</p>}
    {!finish && measured(view.fuel_spare_l) && view.fuel_spare_l > 0 &&
      <p>시간 종료 직전 통과 예상 · 대개 예상보다 늦어 한 랩을 빼고 {view.fuel_spare_l.toFixed(1)} L를 더 넣었습니다.</p>}
    {!finish && view.finish_service_boundary && <p>급유를 줄이면 정차가 {measured(view.finish_service_delta_s) && view.finish_service_delta_s > 0
      ? `약 ${view.finish_service_delta_s.toFixed(1)}초 ` : ''}짧아져 한 랩 더 달릴 수 있습니다. 긴 쪽을 기준으로 계산했습니다.</p>}
    <LeaderTime view={view} />
    <PitTime view={view} />
    {change && measured(rate) && <p className="text-sm text-muted-foreground">{change} · 예상 {rate.toFixed(3)} L/랩</p>}
    {view.finish_estimate_basis === 'FIELD_TIMING' && <p className="text-sm text-muted-foreground">선두권 {view.finish_field_cars}대의 진행과 페이스 반영
      {view.finish_pit_loss_source === 'TRANSIT_ONLY' && (!measured(view.pit_transit_loss_s) || view.game !== 'iracing') && ' · 정차 시간 미확인, 통과 손실만 반영'}</p>}
    {measured(view.pit_entry_in_s) && view.pit_entry_in_s <= 60 && view.fuel_laps <= 2.5 &&
      <p className="text-sm text-muted-foreground">관측한 피트 입구까지 약 {Math.ceil(view.pit_entry_in_s)}초</p>}
  </div>;
}

// Uses the server's estimate and goal, so an unsent settings edit cannot relabel an older estimate.
export default function FuelStrategy({ view }) {
  if (!view) return null;
  const count = Number.isInteger(view.fuel_observed_laps) ? view.fuel_observed_laps : 0;
  const fuelKnown = measured(view.fuel_l);
  const useKnown = finite(view.fuel_l_per_lap) && view.fuel_l_per_lap > 0 && count > 0;
  const distanceKnown = measured(view.remaining_laps);
  const hold = holds[view.fuel_quantity_status] || (view.finish_provisional &&
    '선두와 내 피트 정차에 따라 완주 거리가 달라져 급유량을 다시 계산하고 있습니다.');
  const ready = fuelKnown && useKnown && distanceKnown && !hold && view.fuel_quantity_status !== 'UNAVAILABLE';
  const singleStop = view.fuel_quantity_status === 'CURRENT' && Number.isInteger(view.fuel_recommended_l) &&
    view.fuel_recommended_l >= 0 && !(view.stops_needed > 1);
  const zeroBoundary = singleStop && view.fuel_recommended_l === 0 && view.finish_may_extend &&
    ['SHORT', 'RESERVE'].includes(view.fuel_extension_risk);
  const finish = ready && !zeroBoundary ? timedFinish(view) : null;
  const mode = view.fuel_save_mode || 'finish';
  const short = ready && measured(view.fuel_finish_shortfall_l) ? view.fuel_finish_shortfall_l : null;
  const saving = ready && measured(view.fuel_goal_save_pct) ? view.fuel_goal_save_pct : null;
  const plan = view.race_plan;
  const coast = ready && !zeroBoundary && plan?.fuel;
  const refuelRequired = view.game === 'iracing' && singleStop && view.fuel_recommended_l > 0 &&
    short > .1 && view.fuel_save_feasible === false && view.fuel_save_target_l_per_lap == null;
  const explainFill = refuelRequired && !view.fuel_next_stop_full && measured(view.reserve_laps) && measured(view.fuel_reserve_l);
  const planCurrent = !hold && view.fuel_quantity_status !== 'UNAVAILABLE';
  const fill = view.game === 'iracing' && view.fuel_quantity_status !== 'IN_PIT' && view.last_fill;
  return <Card asChild><section aria-label="연료 전략 판단 근거" className="mt-4">
    <CardHeader><CardTitle asChild><h3>연료 전략 판단 근거</h3></CardTitle>
      <CardDescription>{refuelRequired ? '연료 절약만으로는 완주가 어렵습니다.' : `선택 목표 · ${goals[mode] || '미확인'}`}</CardDescription></CardHeader>
    <CardContent className="flex flex-col gap-2">
      {hold && <p>{hold}</p>}
      {ready && <NextStop view={view} explainFill={explainFill} zeroBoundary={zeroBoundary} finish={finish} />}
      {coast?.cue && <p>코스팅 비교 · 랩당 {coast.saving_lap_l.toFixed(2)} L 절약 · 목표 소비 {coast.target_lap_l.toFixed(2)} L/랩 · 피트 {coast.pit_gain_s}초 단축, 주행 {coast.driving_cost_s}초 소요 예상 · {coast.net_s > 1 ? `합계 ${coast.net_s}초 이득 · ${coast.route.map(r => r.label).join(' / ')}` : '정상 페이스 유지'}</p>}
      {planCurrent && plan?.target_call && <p>예정 {plan.planned_pit_lap}랩 피트 · {pitTarget[plan.target_call]}
        {measured(plan.energy_target_pct) && ` · 에너지 목표 ${plan.energy_target_pct}%/랩`}
        {measured(plan.fuel_target_l) && ` · 연료 목표 ${plan.fuel_target_l} L/랩`}
        {plan.target_route?.length > 0 && ` · ${plan.target_route.map(r => r.label).join(' / ')}`}</p>}
      {planCurrent && plan?.rejoin_call && <p>피트 출구부터 첫 제동까지 예상 최소 간격 · 이번 랩 {plan.rejoin_now_s}초 · 다음 랩 {plan.rejoin_later_s}초</p>}
      {plan?.track_limit && <p>{plan.track_limit.label} · 반복 이탈 구간
        {measured(plan.track_limit.gain) && ` · 짧은 라인에서 관측한 이득 ${plan.track_limit.gain}초`}
        {measured(plan.track_limit.remaining_points) && ` · 남은 ${view.game === 'lmu' ? '트랙 리밋 단계' : '인시던트 점수'} ${plan.track_limit.remaining_points}`}</p>}
      {plan?.track_limit?.observed_line && <p>같은 코너에서 정상 라인보다 주행 거리가 {meters(plan.track_limit.observed_line.one_x_shorter_m)} 짧았던 기록은 1x와 탈출까지 {plan.track_limit.observed_line.one_x_gain_s}초 이득,
        {' '}{meters(plan.track_limit.observed_line.penalty_shorter_m)} 짧았던 기록은 페널티 신호가 있었습니다.</p>}
      <p>{fuelKnown ? `현재 연료 ${view.fuel_l.toFixed(2)} L` : '현재 연료 미확인'} · {useKnown ? `관측 ${count}랩 · ${view.fuel_l_per_lap.toFixed(3)} L/랩` : '소비량 관측 대기'}</p>
      {fill && [fill.gain_l, fill.entry_l, fill.start_l].every(measured) && fill.gain_l > 0 &&
        <div className="text-sm text-muted-foreground">
          <p>직전 피트 · 탱크 증가 {fill.gain_l.toFixed(1)} L · 진입 설정 {fill.entry_l} L
            {fill.entry_l !== fill.start_l && ` · 급유 시작 설정 ${fill.start_l} L`}
            {Number.isInteger(fill.heard_l) && fill.heard_l > 0 && ` · 무전 ${fill.heard_l} L`}</p>
          {[fill.flow_s, fill.seconds_per_litre].every(value => measured(value) && value > 0) &&
            <p>실제 급유 {fill.flow_s.toFixed(2)}초 · {fill.seconds_per_litre.toFixed(3)}초/L
              {measured(fill.wait_s) && ` · 전후 대기 ${fill.wait_s.toFixed(1)}초`}</p>}
        </div>}
      {fuelKnown && useKnown && <ResourceEvidence evidence={ready ? view.fuel_evidence : view.fuel_evidence && { ...view.fuel_evidence, verdict:'UNKNOWN' }}
        showAmounts={ready && view.game !== 'iracing'} unit="L" label="연료" />}
      {view.game === 'lmu' && measured(view.energy_pct) && <ResourceEvidence evidence={distanceKnown ? view.energy_evidence : view.energy_evidence && { ...view.energy_evidence, additional_range:null, extra_lap_additional_range:null, verdict:'UNKNOWN' }} unit="%" label="가상 에너지" />}
      {count > 0 && count < 3 && <p className="text-sm text-muted-foreground">관측 랩이 적어 잠정 계산입니다. 추가 랩에 따라 전략이 달라질 수 있습니다.</p>}
      <p>{distanceKnown ? `${finish ? '급유 기준' : '예상'} 남은 거리 ${view.remaining_laps.toFixed(2)}랩` : '완주 거리 미확인'} · {methods[view.finish_method] || '거리 계산 근거 미확인'}{finish?.visits}</p>
      {!explainFill && measured(view.reserve_laps) && <p>안전 여유 {view.reserve_laps.toFixed(1)}랩{useKnown && measured(view.fuel_reserve_l) ? ` · ${view.fuel_reserve_l.toFixed(2)} L` : ''}{mode === 'finish' ? ' · 완주 절약 목표에는 제외, 급유량에는 포함' : mode === 'reserve' ? ' · 절약 목표와 급유량에 포함' : ' · 급유량에 포함'}</p>}
      {!ready ? !hold && <p className="text-sm text-muted-foreground">연료·소비량·완주 거리가 확인되면 절약과 급유 대안을 함께 표시합니다.</p> : <>
        {!zeroBoundary && (view.fuel_no_stop_longer && refuelRequired
          ? <p>{view.finish_leader_in_pit && !(view.finish_own_stop_s > 0) && '선두의 '}피트 정차로 줄어드는 주행 거리를 권장량에 반영했습니다.</p>
          : <>
            {view.fuel_no_stop_longer && <p>피트에 들르지 않으면 예상 주행 거리가 더 길어집니다.</p>}
            <p>{short == null ? '완주 부족량 미확인' : short > 0
              ? `${view.fuel_no_stop_longer ? '무정차 완주 기준' : '현재 소비량 유지 시 완주 연료'} ${short < .01 ? '0.01 L 미만' : `약 ${short.toFixed(2)} L`} 부족`
              : '현재 소비량으로 완주 연료 충족 예상'}</p>
          </>)}
        {((!zeroBoundary && !refuelRequired) || mode === 'off') && <p>{mode === 'off' ? '절약 안내는 꺼져 있습니다.' : saving == null ? '선택 목표의 절약률 미확인' : saving <= 0 ? '선택 목표에 추가 절약은 필요하지 않습니다.' : saving < .1 ? '선택 목표까지 필요한 절약률은 0.1% 미만입니다.' : view.fuel_save_target_l_per_lap != null ? `무급유 대안 · 선택 목표까지 약 ${saving.toFixed(1)}% 절약` : `선택 목표에는 약 ${saving.toFixed(1)}% 절약이 필요해 현재 절약 안내 범위를 벗어납니다.`}</p>}
        {!singleStop && <p>{measured(view.fuel_to_add_l) ? `급유 대안 · 안전 여유를 포함해 총 ${view.fuel_to_add_l.toFixed(2)} L 추가 필요` : '급유량 미확인'}{Number.isInteger(view.stops_needed) && view.stops_needed > 0 ? ` · 예상 ${view.stops_needed}회 정차` : ''}</p>}
        {!zeroBoundary && !finish?.reversal && (view.finish_may_extend || view.finish_may_shorten) && <p className="text-sm text-muted-foreground">종료선 통과 시점에 따라 예상 완주 거리가 한 랩 달라질 수 있습니다.</p>}
        {!coast?.cue && saving > 0 && mode !== 'off' && view.fuel_save_target_l_per_lap != null &&
          <p className="text-sm text-muted-foreground">절약과 급유는 다른 대안입니다. 어느 쪽이 더 빠른지는 확정하지 않습니다.</p>}
      </>}
    </CardContent>
  </section></Card>;
}
