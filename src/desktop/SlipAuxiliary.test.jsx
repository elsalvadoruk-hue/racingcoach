import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import SlipAuxiliary from './SlipAuxiliary';
import SlipSummary from './SlipSummary';

const observed = () => ({ version: 'slip_auxiliary_v1', source: 'IRACING_IBT', reason_codes: [],
  rear_longitudinal: { p90_ratio: .07, p90_pct: 7, peak_ratio: .1, peak_pct: 10, sustained_ratio: .06, sustained_pct: 6,
    coverage: 1, p90_sample_count: 19, p90_observed_s: .3, p90_conditions: { phase: 'exit', throttle_gt: .6, brake_lt: .02,
      abs_lat_accel_gt_mps2: 4.903325, minimum_continuous_s: .3, lat_accel_includes_gravity: true } },
  tc_observation: { setting: 3 }, handling_shadow: { body_beta_peak_abs_deg: .8, exit_rear_slip_deg: 2.4,
    mean_abs_yaw_radps: .3, mean_abs_steering_rad: .2 } });
const comparison = { version: 'slip_auxiliary_v1', status: 'OBSERVATION_ONLY', delta_p90_pct: -2,
  delta_exit_rear_slip_deg: -.3, reason_codes: [] };
const open = () => fireEvent.click(screen.getByText('휠 속도·TC·차체 관측 상세'));

test('starts folded and displays actual ratio, percent and percentage-point difference distinctly', () => {
  const reference = observed(); reference.rear_longitudinal.p90_ratio = .09; reference.rear_longitudinal.p90_pct = 9;
  render(<SlipAuxiliary target={observed()} reference={reference} comparison={comparison} />);
  expect(screen.getByLabelText('슬립 보조 관측 상세')).not.toHaveAttribute('open');
  expect(screen.getByRole('table', { name: '휠 속도와 TC 설정 관측' })).not.toBeVisible();
  open();
  const table = screen.getByRole('table', { name: '휠 속도와 TC 설정 관측' });
  const row = within(table).getByRole('row', { name: /탈출 가속 p90/ });
  expect(row).toHaveTextContent('7.00% · 비율 0.0700');
  expect(row).toHaveTextContent('9.00% · 비율 0.0900');
  expect(screen.getByText(/이번 − 기준 통과 p90 차이/)).toHaveTextContent('-2.00%p');
  expect(screen.getByText(/p90: 탈출 단계/)).toHaveTextContent('스로틀 > 60%, 브레이크 < 2%');
  expect(screen.getByText(/TC 번호는 기록된 설정/)).toHaveTextContent('실제 개입량이 아닙니다');
});

test('null stays unobserved while an explicitly measured zero remains zero', () => {
  const target = observed(), reference = observed();
  Object.assign(target.rear_longitudinal, { p90_ratio: 0, p90_pct: 0 });
  Object.assign(reference.rear_longitudinal, { p90_ratio: null, p90_pct: null, coverage: null });
  reference.tc_observation.setting = null;
  render(<SlipAuxiliary target={target} reference={reference} comparison={{ ...comparison, status: 'UNAVAILABLE', delta_p90_pct: 0,
    reason_codes: ['SUSTAINED_EXIT_ACCELERATION_UNOBSERVED'] }} />);
  open();
  const table = screen.getByRole('table', { name: '휠 속도와 TC 설정 관측' });
  expect(within(table).getByRole('row', { name: /탈출 가속 p90/ })).toHaveTextContent('0.00% · 비율 0.0000미관측');
  expect(within(table).getByRole('row', { name: /유효 구간 관측/ })).toHaveTextContent('100.0%미관측');
  expect(screen.getByText(/통과 간 비교 보류/)).toHaveTextContent('지속 가속 구간 미관측');
  expect(screen.queryByText(/p90 차이 0.00%p/)).not.toBeInTheDocument();
});

test('source or version mismatch and inconsistent ratio units cannot show plausible numbers', () => {
  const target = observed(); target.rear_longitudinal.p90_pct = 700;
  const { rerender } = render(<SlipAuxiliary target={target} />); open();
  expect(screen.getByRole('row', { name: /탈출 가속 p90/ })).toHaveTextContent('단위 확인 필요');
  rerender(<SlipAuxiliary target={{ ...target, version: 'future' }} />);
  expect(screen.getByText('지원되는 보조 관측 자료가 없습니다.')).toBeInTheDocument();
  expect(screen.queryByRole('table')).not.toBeInTheDocument();
  rerender(<SlipAuxiliary target={{ ...target, source: 'LMU_PYTHON' }} />);
  expect(screen.queryByRole('table')).not.toBeInTheDocument();
});

test('missing reference and changed TC expose their hold reasons without fallback values', () => {
  const target = observed(); target.tc_observation.setting = null;
  target.reason_codes = ['TC_SETTING_CHANGED', 'TIME_GAP'];
  render(<SlipAuxiliary target={target} comparison={{ version: 'slip_auxiliary_v1', status: 'UNAVAILABLE',
    reason_codes: ['REFERENCE_UNAVAILABLE'] }} />); open();
  expect(screen.getByRole('row', { name: /TC 설정 번호/ })).toHaveTextContent('미관측미관측');
  expect(screen.getByText(/이번 통과 가속 관측/)).toHaveTextContent('구간 중 TC 설정 변경 · 기록 시각 공백');
  expect(screen.getByText(/통과 간 비교 보류/)).toHaveTextContent('기준 통과 자료 없음');
  expect(screen.getByRole('table', { name: '차체와 조향 보조 관측' })).toHaveTextContent('2.40°');
});

test('summary preserves phases and curve while auxiliary still works without rear geometry', () => {
  const slip = { peak: { value_deg: 0 }, coverage: null, phases: { entry: { value_deg: 0 }, mid: null, exit: { value_deg: 2 } },
    provenance: { geometry: {} }, reference: { curve_reference_band: { version: 'slip_native_curve_band_v1', source: 'IRACING_IBT',
      status: 'observational', method: 'body_rear_v1', sign: 'corner_outward_positive', points: [
        { pct: .2, low_deg: 1, high_deg: 3, target_deg: 2, sample_count: 3 },
        { pct: .4, low_deg: 1, high_deg: 3, target_deg: 2, sample_count: 3, connected: true, target_connected: true },
      ] } } };
  const { rerender } = render(<SlipSummary slip={slip} auxiliary={observed()} />);
  expect(screen.getByText(/턴인 0.0° · 회전 미관측 · 탈출 2.0°/)).toBeInTheDocument();
  expect(screen.getByRole('img', { name: /뒤 슬립 추정 곡선/ })).toBeInTheDocument();
  expect(screen.queryByText(/관측 0.0%/)).not.toBeInTheDocument();
  rerender(<SlipSummary auxiliary={observed()} />); open();
  expect(screen.getByRole('table', { name: '휠 속도와 TC 설정 관측' })).toBeInTheDocument();
});
