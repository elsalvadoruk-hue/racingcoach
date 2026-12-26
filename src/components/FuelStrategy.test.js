import React from 'react';
import { render, screen } from '@testing-library/react';
import FuelStrategy from './FuelStrategy';

const view = { fuel_l: 31.903, fuel_l_per_lap: 3.339, fuel_observed_laps: 1, remaining_laps: 9.97,
  finish_method: 'TIMED_ESTIMATE', fuel_save_mode: 'finish', reserve_laps: .5, fuel_reserve_l: 1.67,
  fuel_finish_shortfall_l: 1.39, fuel_goal_save_pct: 4.2, fuel_save_target_l_per_lap: 3.2,
  fuel_to_add_l: 3.06, stops_needed: 1 };

const timedPlan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
  fuel_recommended_l:48, fuel_configured_l:34, remaining_laps:3.06,
  finish_forecast_lap:29, finish_protected_lap:30, finish_crossing_lap:30, finish_total_laps:30,
  finish_order_reversal:true, finish_route_samples:2, finish_may_extend:true };

test('the protected order covers the longer race without quoting another lap or a reduced order', () => {
  const plan = { ...timedPlan, fuel_recommended_shorter_l:34, fuel_recommended_longer_l:61 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText('다음 피트 권장 · 추가 48 L')).toBeVisible();
  expect(screen.getByText('예상 완주 총 29랩 · 급유 대비 총 30랩')).toBeVisible();
  expect(screen.getByText(/급유 기준 남은 거리 3.06랩.*이전 피트 진입 2회/)).toBeVisible();
  expect(screen.getByText('현재 설정에서 14 L 증량')).toBeVisible();
  expect(screen.getByText(/급유량에 따라 완주 거리가 한 랩 달라질 수 있습니다/)).toBeVisible();
  expect(screen.queryByText(/예상 남은 거리|31랩|추가 34 L|추가 61 L|종료선 통과 시점/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, finish_service_boundary:true, fuel_spare_l:1.2,
    fuel_rate_source:'HISTORY', pit_entry_fuel_samples:3, fuel_configured_l:49 }} />);
  expect(screen.getAllByText(/한 랩/)).toHaveLength(1);
  expect(screen.queryByText(/증량|줄였습니다|한 랩을 빼고/)).toBeNull();
});

test('matching totals are shown once and optional timing evidence is strictly typed', () => {
  const { rerender } = render(<FuelStrategy view={{ ...timedPlan, finish_forecast_lap:30,
    finish_order_reversal:false, finish_route_samples:0, finish_may_extend:false }} />);
  expect(screen.getByText('예상 완주·급유 대비 총 30랩')).toBeVisible();
  expect(screen.queryByText(/이전 피트 진입|급유량에 따라/)).toBeNull();
  rerender(<FuelStrategy view={{ ...timedPlan, finish_forecast_lap:30, fuel_next_stop_full:true,
    fuel_reserve_deficit_l:1.3 }} />);
  expect(screen.getByText(/한 번 가득 채워도.*1.30 L/)).toBeVisible();
  expect(screen.getByText(/급유량에 따라 완주 거리가 한 랩 달라질/)).toBeVisible();
  expect(screen.queryByText(/한 랩 더|31랩|증량/)).toBeNull();
  for (const samples of [-1, 1.5, '2', null]) {
    rerender(<FuelStrategy view={{ ...timedPlan, finish_order_reversal:'false', finish_route_samples:samples }} />);
    expect(screen.getByText(/예상 완주 총 29랩/)).toBeVisible();
    expect(screen.queryByText(/이전 피트 진입|급유량에 따라/)).toBeNull();
  }
});

test('held, unrelated or inconsistent estimates withdraw the entire split', () => {
  const { rerender } = render(<FuelStrategy view={timedPlan} />);
  expect(screen.getByText(/급유 대비 총 30랩/)).toBeVisible();
  for (const change of [{ game:'lmu' }, { finish_method:'LAP_LIMIT' }, { finish_method:'PLAYER_FINAL_LAP' },
    { finish_provisional:true }, { fuel_quantity_status:'RECHECK' }, { fuel_quantity_status:'UNAVAILABLE' },
    { fuel_quantity_status:'IN_PIT' }, { fuel_quantity_status:'CLOSED' }, { fuel_observed_laps:0 },
    { remaining_laps:null }, { fuel_recommended_l:null }, { finish_forecast_lap:undefined },
    { finish_forecast_lap:0 }, { finish_forecast_lap:31 }, { finish_forecast_lap:29.5 },
    { finish_protected_lap:'30' }, { finish_protected_lap:null }, { finish_total_laps:29 },
    { finish_crossing_lap:29 }]) {
    rerender(<FuelStrategy view={{ ...timedPlan, ...change }} />);
    expect(screen.queryByText(/급유 대비|급유 기준 남은 거리|이전 피트 진입|급유량에 따라/)).toBeNull();
  }
  expect(screen.getByText(/예상 남은 거리 3.06랩/)).toBeVisible();
  expect(screen.getByText(/종료선 통과 시점/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...timedPlan, fuel_recommended_l:0, fuel_extension_risk:'SHORT' }} />);
  expect(screen.getByText(/한 랩 늘면 연료가 부족/)).toBeVisible();
  expect(screen.queryByText(/급유 대비|급유량에 따라/)).toBeNull();
});

test('a GT3 timing estimate explains one safe order without claiming a measured pump or lane', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_recommended_l:33,
    finish_pit_loss_source:'GT3_ESTIMATE', finish_own_stop_s:38.2, pit_transit_loss_s:27.58,
    finish_service_boundary:true, finish_service_delta_s:2.9, fuel_recommended_shorter_l:25 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다음 피트 권장 · 추가 33 L/)).toBeVisible();
  expect(screen.getByText(/GT3.*급유.*추정/)).toBeVisible();
  expect(screen.queryByText(/선두도 정차/)).toBeNull();
  expect(screen.getByText(/급유를 줄이면.*약 2.9초.*한 랩 더/)).toBeVisible();
  expect(screen.queryByText(/추가 25 L|정차 시간 미확인|피트 총손실 미확인|38.2초/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, finish_pit_loss_source:'AUTO', finish_service_delta_s:null }} />);
  expect(screen.getByText(/급유를 줄이면 정차가 짧아져/)).toBeVisible();
  expect(screen.queryByText(/GT3|약 2.9초/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, pit_transit_loss_s:null, finish_service_boundary:false,
    finish_assumes_rival_stop:true, finish_leader_stop_s:17.5 }} />);
  expect(screen.getByText(/선두도 정차한다고 가정/)).toBeVisible();
  expect(screen.getByText(/통과 손실 미확인/)).toBeVisible();
  expect(screen.queryByText(/한 랩 더 달릴 수 있습니다/)).toBeNull();
});

test('an extra lap compares the actual setting with one supported order, not a dry-tank deficit', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_recommended_l:33,
    finish_service_boundary:true, finish_crossing_lap:10, fuel_configured_l:25, fuel_recommended_shorter_l:25 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText('10랩 대비 · 현재 설정에서 8 L 증량')).toBeVisible();
  expect(screen.queryByText(/8 L 부족|추가 25 L/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_configured_l:32.5 }} />);
  expect(screen.getByText(/현재 설정에서 0.5 L 증량/)).toBeVisible();
  for (const change of [{ fuel_configured_l:33 }, { fuel_configured_l:34 }, { fuel_configured_l:null },
    { fuel_configured_l:-1 }, { fuel_configured_l:NaN }, { fuel_next_stop_full:true }, { stops_needed:2 },
    { finish_provisional:true }, { game:'lmu' }, { pit_entry_passed:true }, { finish_service_boundary:false },
    { fuel_quantity_status:'RECHECK' }, { fuel_quantity_status:'IN_PIT' }]) {
    rerender(<FuelStrategy view={{ ...plan, ...change }} />);
    expect(screen.queryByText(/증량/)).toBeNull();
  }
  const learned = { ...plan, fuel_rate_source:'HISTORY', fuel_recommended_l:34, fuel_configured_l:34, pit_entry_fuel_samples:3 };
  rerender(<FuelStrategy view={learned} />);
  expect(screen.getByText(/피트 입구부터 결승선까지.*3경기.*1 L/)).toBeVisible();
  expect(screen.queryByText(/증량/)).toBeNull();
  for (const change of [{ game:'lmu' }, { fuel_rate_source:'SAME_CAR' }, { finish_service_boundary:false },
    { pit_entry_fuel_samples:2 }, { pit_entry_fuel_samples:'3' }, { fuel_quantity_status:'IN_PIT' }]) {
    rerender(<FuelStrategy view={{ ...learned, ...change }} />);
    expect(screen.queryByText(/권장량을 1 L 줄였습니다/)).toBeNull();
  }
});

test('a possible extension on a short order is conditional and never double counts the cycle', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_recommended_l:25,
    finish_may_extend:true, finish_crossing_lap:9, fuel_configured_l:25, fuel_recommended_longer_l:33 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText('10랩까지 늘면 현재 설정에서 8 L 증량 필요')).toBeVisible();
  for (const change of [{ fuel_longer_full:true }, { fuel_configured_l:33 }, { fuel_recommended_longer_l:null },
    { fuel_recommended_l:0 }, { finish_may_extend:false }, { finish_service_boundary:true }]) {
    rerender(<FuelStrategy view={{ ...plan, ...change }} />);
    expect(screen.queryByText(/증량/)).toBeNull();
  }
});

test('a small positive shortage or saving percentage is never described as zero', () => {
  const plan = { ...view, fuel_quantity_status:'CURRENT', fuel_recommended_l:1, fuel_goal_save_pct:.029,
    fuel_finish_shortfall_l:.01, fuel_next_stop_l:.91, fuel_to_add_l:.91 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  for (const gap of [.0001, .01, .05, .10, .11]) {
    rerender(<FuelStrategy view={{...plan, fuel_finish_shortfall_l:gap}} />);
    expect(screen.getByText(/완주 연료.*부족/)).toBeVisible();
    expect(screen.queryByText(/충족 예상|약 0\.00 L 부족|약 0\.0% 절약|추가 절약은 필요하지/)).toBeNull();
    expect(screen.getByText(/0\.1% 미만/)).toBeVisible();
  }
  rerender(<FuelStrategy view={{...plan, fuel_finish_shortfall_l:0, fuel_goal_save_pct:0}} />);
  expect(screen.getByText(/완주 연료 충족 예상/)).toBeVisible();
  expect(screen.getByText(/추가 절약은 필요하지/)).toBeVisible();
});

test('a full tank can still be short of the target until there is room for a fill', () => {
  const plan = { ...view, fuel_quantity_status:'TANK_FULL', fuel_recommended_l:null,
    fuel_l:35.05, tank_capacity_l:35.05, fuel_to_add_l:.05, fuel_finish_shortfall_l:0, stops_needed:0 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/탱크가 가득/)).toBeVisible();
  expect(screen.queryByText(/급유 불필요|추가 0 L|연료 충족|다음 피트 권장/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_l:35.04, fuel_quantity_status:'CURRENT', fuel_recommended_l:1 }} />);
  expect(screen.getByText(/다음 피트 권장 · 추가 1 L/)).toBeVisible();
  expect(screen.queryByText(/탱크가 가득/)).toBeNull();
});

test('one server recommendation, actual configured setting and withdrawal', () => {
  const plan = { ...view, fuel_quantity_status:'CURRENT', fuel_observed_laps:5, fuel_recommended_l:25,
    finish_may_extend:true, fuel_recommended_longer_l:33, finish_may_shorten:true, fuel_recommended_shorter_l:17,
    fuel_configured_l:30, fuel_to_add_l:24.11, fuel_laps:.5, pit_entry_in_s:17.2,
    finish_boundary:'PLAYER', finish_boundary_s:.8 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다음 피트 권장 · 추가 25 L/)).toBeVisible();
  expect(screen.getByText(/현재 급유 설정 30 L/)).toBeVisible();
  expect(screen.queryByText(/추가 33 L|추가 17 L/)).toBeNull();
  expect(screen.getByText(/피트 입구까지 약 18초/)).toBeVisible();
  expect(screen.getByText(/내 결승선 통과 사이 예상 차이 0.8초/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, fuel_next_stop_full:true, fuel_recommended_l:60, fuel_reserve_deficit_l:1.3 }} />);
  expect(screen.getByText(/가득 · 최대 설정 60 L/)).toBeVisible();
  expect(screen.getByText(/한 번 가득 채워도.*1.30 L/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, finish_provisional:true }} />);
  expect(screen.getByText(/급유량을 다시 계산/)).toBeVisible();
  expect(screen.queryByText(/다음 피트 권장|24.11 L|더 달리면/)).not.toBeInTheDocument();
  for (const fuel_quantity_status of ['RECHECK','IN_PIT','CLOSED','UNAVAILABLE','LEARNING']) {
    rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status }} />);
    expect(screen.queryByText(/다음 피트 권장|24.11 L|더 달리면/)).not.toBeInTheDocument();
  }
});

test('a zero order distinguishes an extra lap shortfall from dipping into the reserve', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    fuel_finish_shortfall_l:0, fuel_to_add_l:0, fuel_goal_save_pct:0, fuel_save_target_l_per_lap:null,
    finish_may_extend:true, fuel_recommended_l:0, fuel_recommended_longer_l:3, fuel_extension_risk:'SHORT' };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다음 피트 권장.*0 L/)).toBeVisible();
  expect(screen.getByText(/한 랩 늘면 연료가 부족/)).toBeVisible();
  expect(screen.queryByText(/추가 3 L|연료 충족|급유 불필요|추가 절약은 필요하지/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_extension_risk:'RESERVE', fuel_recommended_longer_l:1 }} />);
  expect(screen.getByText(/한 랩 늘면.*안전 여유가 줄/)).toBeVisible();
  expect(screen.queryByText(/연료가 부족|추가 1 L/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_recommended_longer_l:0, fuel_extension_risk:null }} />);
  expect(screen.getByText(/급유 불필요/)).toBeVisible();
  expect(screen.queryByText(/한 랩 늘면/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status:'RECHECK' }} />);
  expect(screen.queryByText(/다음 피트 권장|한 랩 늘면/)).toBeNull();
});

test('the lap left out just before zero is explained with what was added for it', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5, fuel_recommended_l:30, fuel_spare_l:1.26 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/한 랩을 빼고 1.3 L를 더 넣었습니다/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, fuel_spare_l:0 }} />);
  expect(screen.queryByText(/한 랩을 빼고/)).toBeNull();
});

test('a pending leader stop stays separate from our next order and rejoin', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    fuel_recommended_l:3, pit_loss_source:'AUTO', pit_transit_loss_s:29, pit_stall_estimate_s:2.7,
    pit_loss_s:31.7, finish_leader_stop_s:29, finish_pit_loss_source:'LEADER_TRANSIT' };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/선두.*통과 손실 29.0초.*정차 시간 미확인/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, finish_leader_stop_s:37.7, finish_pit_loss_source:'LEADER_FUEL' }} />);
  expect(screen.getByText(/선두.*37.7초.*급유만/)).toBeVisible();
  expect(screen.getByText(/내 차.*총손실 31.7초/)).toBeVisible();
  expect(screen.getAllByText(/다음 피트 권장/)).toHaveLength(1);
  rerender(<FuelStrategy view={{ ...plan, finish_leader_stop_s:14, finish_leader_in_pit:true, finish_pit_loss_source:'AUTO' }} />);
  expect(screen.getByText(/선두가 지금 피트에 있음.*남은 예상 손실 14.0초/)).toBeVisible();
  expect(screen.getByText(/내 차.*총손실 31.7초/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, finish_leader_stop_s:14, finish_leader_in_pit:true, finish_own_stop_s:43.1,
    pit_loss_s:null, pit_loss_source:null, finish_pit_loss_source:'TYPICAL_STOP' }} />);
  expect(screen.getByText(/내 차.*다른 트랙 기록으로 약 43초/)).toBeVisible();
  const spared = { ...plan, finish_leader_stop_s:14, finish_leader_in_pit:true, fuel_no_stop_longer:true,
    fuel_finish_shortfall_l:3, fuel_save_feasible:false, fuel_save_target_l_per_lap:null, fuel_next_stop_full:false };
  rerender(<FuelStrategy view={spared} />);
  expect(screen.getByText(/^선두의 피트 정차로 줄어드는/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...spared, finish_own_stop_s:31.7 }} />);
  expect(screen.getByText(/^피트 정차로 줄어드는/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, fuel_recommended_l:0, pit_loss_s:null, pit_loss_source:null,
    finish_leader_stop_s:42.5, finish_pit_loss_source:'PREVIOUS_STOP' }} />);
  expect(screen.getByText(/선두.*42.5초.*직전 급유/)).toBeVisible();
  expect(screen.queryByText(/31.7초|정차 시간 미확인|반영하지 못했습니다/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, pit_loss_s:null, pit_loss_source:null, pit_stall_estimate_s:null,
    finish_leader_stop_s:30.5, finish_pit_loss_source:'LEADER_RELEASE' }} />);
  expect(screen.getByText(/선두.*30.5초.*기본 대기/)).toBeVisible();
  expect(screen.getByText(/내 차.*총손실 미확인/)).toBeVisible();
  expect(screen.queryByText(/반영하지 못했습니다/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status:'RECHECK' }} />);
  expect(screen.queryByText(/29.0초|31.7초|다음 피트 권장/)).toBeNull();
});

test('a required single stop explains the reserve and rounding without an impossible saving target', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    fuel_save_mode:'reserve', fuel_save_target_l_per_lap:null, fuel_save_feasible:false, fuel_goal_save_pct:90.9,
    fuel_l:2.99, fuel_l_per_lap:4.313, remaining_laps:7.31, fuel_finish_shortfall_l:28.55,
    reserve_laps:.3, fuel_reserve_l:1.29, fuel_next_stop_l:29.84, fuel_to_add_l:29.84,
    fuel_configured_l:35, fuel_recommended_l:30, fuel_recommended_longer_l:35 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다음 피트 권장 · 추가 30 L/)).toBeVisible();
  expect(screen.getByText(/현재 급유 설정 35 L/)).toBeVisible();
  expect(screen.getByText(/안전 여유 0.3랩.*1.29 L.*1 L 단위 올림/)).toBeVisible();
  expect(screen.getByText(/절약만으로는 완주가 어렵습니다/)).toBeVisible();
  expect(screen.queryByText(/90.9%|절약과 급유는|급유 대안|무급유 대안|추가 35 L/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, reserve_laps:0, fuel_reserve_l:0 }} />);
  expect(screen.queryByText(/1.29 L|안전 여유 포함/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_next_stop_full:true }} />);
  expect(screen.queryByText(/1 L 단위 올림/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_save_feasible:true, fuel_goal_save_pct:4.1,
    fuel_save_target_l_per_lap:4.1 }} />);
  expect(screen.getByText(/무급유 대안.*4.1%/)).toBeVisible();
  expect(screen.queryByText(/절약만으로는/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_save_mode:'off' }} />);
  expect(screen.getByText('절약 안내는 꺼져 있습니다.')).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status:'RECHECK' }} />);
  expect(screen.queryByText(/다음 피트 권장|1 L 단위 올림|절약만으로는|90.9%/)).toBeNull();
});

test('a longer no-stop distance changes the saving target, never the displayed order', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:4,
    fuel_no_stop_longer:true, fuel_l:36, fuel_l_per_lap:3, remaining_laps:11.95,
    fuel_finish_shortfall_l:2.85, fuel_goal_save_pct:7.3, fuel_save_target_l_per_lap:2.78,
    fuel_save_feasible:true, fuel_recommended_l:1, fuel_to_add_l:.75, reserve_laps:.3, fuel_reserve_l:.9 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText('다음 피트 권장 · 추가 1 L')).toBeVisible();
  expect(screen.getByText(/무정차 완주 기준.*2.85 L 부족/)).toBeVisible();
  expect(screen.getByText(/피트에 들르지 않으면.*주행 거리/)).toBeVisible();
  expect(screen.queryByText(/추가 4 L|완주 연료 충족/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_save_feasible:false, fuel_save_target_l_per_lap:null }} />);
  expect(screen.getByText(/정차로 줄어드는 주행 거리/)).toBeVisible();
  expect(screen.queryByText(/2.85 L|7.3%/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status:'RECHECK' }} />);
  expect(screen.queryByText(/무정차 완주 기준|피트에 들르지 않으면|2.85 L|다음 피트 권장/)).toBeNull();
});

test('a timed finish shows one setting and separates partial service evidence', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    finish_crossing_lap:19, finish_may_extend:true, fuel_recommended_longer_l:35,
    fuel_recommended_l:30, finish_boundary:'CLOCK', finish_boundary_s:.2,
    pit_transit_loss_s:29.51, pit_stall_estimate_s:12.4, pit_loss_s:42,
    pit_loss_source:'AUTO', finish_leader_stop_s:42, fuel_rate_lps:2.742, fuel_seconds_per_litre:.364697,
    pit_fuel_flow_s:10.9, pit_fuel_wait_s:1.5, fuel_wait_samples:0, fuel_rate_source:'SAME_CAR', fuel_rate_samples:17 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다음 피트 권장 · 추가 30 L/)).toBeVisible();
  expect(screen.queryByText(/추가 35 L|20랩이면/)).toBeNull();
  expect(screen.getByText(/통과 29.5초.*정차 12.4초.*총손실 42.0초/)).toBeVisible();
  expect(screen.getByText(/같은 차량.*17회.*0.365초\/L/)).toBeVisible();
  expect(screen.getByText(/급유 10.9초.*대기 1.5초.*기본값/)).toBeVisible();
  expect(screen.queryByText(/급유 대안.*3.06/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_rate_source:'HISTORY', fuel_rate_samples:2,
    fuel_wait_samples:1, pit_fuel_wait_s:1.8, pit_stall_estimate_s:12.7, pit_loss_s:42.2 }} />);
  expect(screen.getByText(/이 코스와 차량.*2회.*0.365초\/L/)).toBeVisible();
  expect(screen.getByText(/급유 10.9초.*대기 1.8초.*1회/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...plan, fuel_rate_source:'SESSION', fuel_rate_samples:1,
    pit_tyres_ordered:true, pit_fuel_wait_s:null, pit_stall_estimate_s:21, pit_loss_s:54.5 }} />);
  expect(screen.getByText(/이번 주행.*1회.*초\/L/)).toBeVisible();
  expect(screen.getByText(/타이어 교체 포함/)).toBeVisible();
  expect(screen.queryByText(/대기 1.5초/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, pit_stall_estimate_s:null, pit_loss_source:null,
    pit_loss_s:null, finish_pit_loss_source:'TRANSIT_ONLY', fuel_rate_lps:null, finish_leader_stop_s:29.51 }} />);
  expect(screen.getByText(/통과 손실 29.5초만 반영.*정차 시간 미확인/)).toBeVisible();
  expect(screen.queryByText(/42.0초|초\/L/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, pit_loss_source:'INPUT', pit_loss_s:31, finish_leader_stop_s:31 }} />);
  expect(screen.getByText(/직접 입력.*31.0초/)).toBeVisible();
  expect(screen.queryByText(/12.4초|초\/L/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, fuel_quantity_status:'RECHECK' }} />);
  expect(screen.queryByText(/19랩 기준|20랩이면|12.4초|초\/L/)).toBeNull();
});

test('a first visit says which part of the stop was borrowed from elsewhere', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    fuel_recommended_l:29, pit_transit_loss_s:null, pit_stall_estimate_s:12.4, pit_loss_s:null,
    finish_pit_loss_source:'TYPICAL_STOP', finish_leader_stop_s:42.4,
    fuel_rate_lps:2.742, fuel_seconds_per_litre:.364697, fuel_rate_source:'TYPICAL', fuel_rate_samples:6 };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/다른 트랙 기록으로 약 42초/)).toBeVisible();
  expect(screen.getByText(/다른 차량·코스 급유 6개 코스 기준 추정 · 0.365초\/L/)).toBeVisible();
  expect(screen.queryByText(/반영하지 못했습니다|총손실 미확인/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, finish_leader_stop_s:0, finish_own_stop_s:0 }} />);
  expect(screen.queryByText(/다른 트랙 기록으로/)).toBeNull();
});

test('measured seconds per litre survive a missing transit without inventing a total or another order', () => {
  const plan = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_observed_laps:5,
    fuel_recommended_l:30, pit_transit_loss_s:null, pit_stall_estimate_s:12.4,
    fuel_rate_lps:2.742, fuel_seconds_per_litre:.364697, pit_fuel_flow_s:10.9,
    pit_fuel_wait_s:1.5, fuel_wait_samples:0, fuel_rate_source:'HISTORY', fuel_rate_samples:2,
    fuel_evidence:{ observed_laps:5, consumption_range:[3.2,3.4], additional_range:[28.5,30],
      extra_lap_additional_range:[31.7,33.4] } };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/급유 10.9초.*대기 1.5초/)).toBeVisible();
  expect(screen.getByText(/이 코스와 차량.*2회.*0.365초\/L/)).toBeVisible();
  expect(screen.getByText(/통과 손실 미확인.*정차 12.4초/)).toBeVisible();
  expect(screen.getByText(/다음 피트 권장 · 추가 30 L/)).toBeVisible();
  expect(screen.getByText(/연료 관측 범위.*3.20~3.40 L\/랩/)).toBeVisible();
  expect(screen.queryByText(/예상 총손실|28.50~|31.70~/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, finish_method:'LAP_LIMIT' }} />);
  expect(screen.getByText(/0.365초\/L/)).toBeVisible();
  expect(screen.queryByText(/완주 랩 계산/)).toBeNull();
  rerender(<FuelStrategy view={{ ...plan, pit_stall_estimate_s:null, pit_fuel_wait_s:null,
    pit_tyres_ordered:true, pit_transit_loss_s:30, finish_pit_loss_source:'TRANSIT_ONLY' }} />);
  expect(screen.getByText(/통과 손실 30.0초만 반영.*정차 시간 미확인/)).toBeVisible();
  expect(screen.getByText(/급유 10.9초/)).toBeVisible();
  expect(screen.queryByText(/교체 포함|전후 대기/)).toBeNull();
});

test('a held quantity also withdraws earlier fuel targets and coast instructions', () => {
  const race_plan = { planned_pit_lap:10, target_call:'plan_both_save', fuel_target_l:2.9,
    fuel:{ cue:'normal_pace', saving_lap_l:.4, target_lap_l:2.9, net_s:1, pit_gain_s:1, driving_cost_s:0 } };
  const plan = { ...view, race_plan, fuel_quantity_status:'CURRENT' };
  const { rerender } = render(<FuelStrategy view={plan} />);
  expect(screen.getByText(/예정 10랩/)).toBeVisible();
  expect(screen.getByText(/코스팅 비교/)).toBeVisible();
  for (const patch of [{ fuel_quantity_status:'RECHECK' }, { fuel_quantity_status:'IN_PIT' },
    { fuel_quantity_status:'CLOSED' }, { finish_provisional:true }]) {
    rerender(<FuelStrategy view={{ ...plan, ...patch }} />);
    expect(screen.queryAllByText(/예정 10랩|코스팅 비교|연료 목표/)).toHaveLength(0);
  }
});

test('keeps the last measured seconds per litre visible after the only stop', () => {
  const fill = { entry_l:35, start_l:35, gain_l:35, flow_s:12.7667, seconds_per_litre:.364762, wait_s:1.8 };
  const idle = { ...view, game:'iracing', fuel_quantity_status:'CURRENT', fuel_recommended_l:0, last_fill:fill };
  const { rerender } = render(<FuelStrategy view={idle} />);
  expect(screen.getByText(/실제 급유 12.77초.*0.365초\/L.*전후 대기 1.8초/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...idle, last_fill:{ ...fill, wait_s:undefined } }} />);
  expect(screen.getByText(/실제 급유 12.77초/)).toBeVisible();
  expect(screen.queryByText(/전후 대기/)).toBeNull();
  for (const patch of [{ game:'lmu' }, { fuel_quantity_status:'IN_PIT' }, { last_fill:null },
    { last_fill:{ ...fill, seconds_per_litre:'bad' } }, { last_fill:{ ...fill, flow_s:Infinity } }]) {
    rerender(<FuelStrategy view={{ ...idle, ...patch }} />);
    expect(screen.queryByText(/실제 급유/)).toBeNull();
  }
});

test('separates confirmed radio, pit settings and tank gain without leaking to the next visit', () => {
  const filled = { ...view, game:'iracing', last_fill:{ heard_l:23, entry_l:24, start_l:27, gain_l:26.998 } };
  const { rerender } = render(<FuelStrategy view={filled} />);
  expect(screen.getByText(/직전 피트 · 탱크 증가 27.0 L.*진입 설정 24 L.*급유 시작 설정 27 L.*무전 23 L/)).toBeVisible();
  rerender(<FuelStrategy view={{ ...filled, last_fill:{ entry_l:24, start_l:24, gain_l:24 } }} />);
  expect(screen.getByText(/직전 피트 · 탱크 증가 24.0 L/)).toBeVisible();
  expect(screen.queryByText(/무전|급유 시작 설정/)).not.toBeInTheDocument();
  for (const patch of [{ game:'lmu' }, { fuel_quantity_status:'IN_PIT' }, { last_fill:null },
    { last_fill:{ gain_l:NaN } }, { last_fill:{ gain_l:23 } }]) {
    rerender(<FuelStrategy view={{ ...filled, ...patch }} />);
    expect(screen.queryByText(/직전 피트/)).not.toBeInTheDocument();
  }
});

test('keeps observed fuel range, VE units and extra lap scenario distinct', () => {
  const evidence = { observed_laps: 3, state: 'OBSERVED', consumption_range: [2, 2.2],
    verdict: 'BORDERLINE', additional_range: [0, 2.1], extra_lap_additional_range: [2, 4.3] };
  const { rerender } = render(<FuelStrategy view={{ ...view, game: 'lmu', energy_pct:60, fuel_evidence: evidence,
    energy_evidence: { ...evidence, consumption_range: [5, 7] } }} />);
  expect(screen.getByText(/연료 관측 범위.*2.00~2.20 L\/랩/)).toBeVisible();
  expect(screen.getByText(/가상 에너지 관측 범위.*5.00~7.00 %\/랩/)).toBeVisible();
  expect(screen.getByText(/한 랩 더.*2.00~4.30 L.*자동 합산하지/)).toBeVisible();
  expect(screen.getAllByText(/이후 소비량을 보장하지/)).toHaveLength(2);
  rerender(<FuelStrategy view={{ ...view, remaining_laps:null, fuel_evidence:evidence }} />);
  expect(screen.queryByText(/현재 완주 거리 기준 추가 필요량/)).not.toBeInTheDocument();
  rerender(<FuelStrategy view={{ ...view, fuel_l:null, fuel_evidence:evidence }} />);
  expect(screen.queryByText(/연료 관측 범위/)).not.toBeInTheDocument();
  rerender(<FuelStrategy view={{ ...view, game: 'iracing', energy_evidence: evidence }} />);
  expect(screen.queryByText(/가상 에너지 관측 범위/)).not.toBeInTheDocument();
});

test('compares observed path lengths through the same corner for a 1x and a penalty', () => {
  const observed_line = { one_x_shorter_m: [5, 7], penalty_shorter_m: [14, 14], one_x_gain_s: .23 };
  render(<FuelStrategy view={{ ...view, race_plan: { track_limit: { label: 'T6', observed_line } } }} />);
  expect(screen.getByText(/정상 라인보다 주행 거리가 5~7m.*1x.*0.23초 이득.*14m.*페널티/)).toBeVisible();
});

test('a single observed lap explains saving and refuelling as alternatives with different reserve goals', () => {
  render(<FuelStrategy view={view} />);
  expect(screen.getByText(/관측 1랩 · 3.339 L\/랩/)).toBeVisible();
  expect(screen.getByText(/잠정 계산/)).toBeVisible();
  expect(screen.getByText(/무급유 대안.*4.2%/)).toBeVisible();
  expect(screen.getByText(/급유 대안.*3.06 L.*1회/)).toBeVisible();
  expect(screen.getByText(/완주 절약 목표에는 제외, 급유량에는 포함/)).toBeVisible();
  expect(screen.getByText(/약 1.39 L 부족/)).toBeVisible();
});

test('reserve target uses the server goal percentage rather than the finish-only percentage', () => {
  render(<FuelStrategy view={{ ...view, fuel_save_mode: 'reserve', fuel_goal_save_pct: 8.7, fuel_save_pct: 4.2 }} />);
  expect(screen.getByText(/무급유 대안.*8.7%/)).toBeVisible();
  expect(screen.getByText(/절약 목표와 급유량에 포함/)).toBeVisible();
  expect(screen.queryByText(/4.2%/)).not.toBeInTheDocument();
});

test('zero fuel stays zero while missing fuel or distance suppress stale strategy numbers', () => {
  const { rerender } = render(<FuelStrategy view={{ ...view, fuel_l: 0 }} />);
  expect(screen.getByText(/현재 연료 0.00 L/)).toBeVisible();
  for (const patch of [{ fuel_l: null }, { remaining_laps: null }, { fuel_l_per_lap: null }, { fuel_observed_laps: 0 }]) {
    rerender(<FuelStrategy view={{ ...view, ...patch }} />);
    expect(screen.getByText(/확인되면 절약과 급유 대안/)).toBeVisible();
    expect(screen.queryByText(/4.2%/)).not.toBeInTheDocument();
  }
});

test('disabled saving, infeasible reserve and unknown timed distance are explicit', () => {
  const { rerender } = render(<FuelStrategy view={{ ...view, fuel_save_mode: 'off' }} />);
  expect(screen.getByText('절약 안내는 꺼져 있습니다.')).toBeVisible();
  rerender(<FuelStrategy view={{ ...view, fuel_save_mode: 'reserve', fuel_goal_save_pct: 35,
    fuel_save_target_l_per_lap: null, finish_may_extend: true }} />);
  expect(screen.getByText(/35.0%.*안내 범위를 벗어/)).toBeVisible();
  expect(screen.getByText(/한 랩 달라질/)).toBeVisible();
  rerender(<FuelStrategy view={{ energy_pct: 0, remaining_laps: null }} />);
  expect(screen.getByText(/완주 거리 미확인/)).toBeVisible();
  expect(screen.queryByText(/현재 연료 0.00/)).not.toBeInTheDocument();
});
