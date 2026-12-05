import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import CornerMap from '../components/CornerMap';
import SlipSummary from './SlipSummary';
import { slipPresentation } from '../lib/slipPresentation';
import { cornerAnnotations } from './cornerAnnotations';
import SlipCurve from './SlipCurve';

const observed = () => ({ comparison_eligible: true, peak: { value_deg: 5 }, coverage: .99,
  phases: { entry: { value_deg: 0 }, mid: { value_deg: 5 }, exit: null }, reason_codes: [],
  provenance: { methods: { rear_slip_deg: 'body_rear_v1' }, geometry: { rear_offset_m: 1.4 } },
  reference: { evidence: 'OBSERVATIONAL', status: 'above', low_deg: 2, high_deg: 3, tolerance_deg: .5,
    delta_s: .12, sample_count: 8, fast_count: 3 } });
const points = Array.from({ length: 41 }, (_, i) => ({ x: i * 10, y: Math.sin(i / 5) * 40, distance_pct: i / 40 }));
const corner = () => ({ id: 'C1', entry_pct: .2, apex_pct: .5, exit_pct: .7, target: { slip: observed() } });

test('comparison requires finite compatible data and sufficient samples, without zero filling', () => {
  expect(slipPresentation(observed())).toMatchObject({ state: 'above', peak: 5, sampleCount: 8 });
  for (const modify of [s => { s.comparison_eligible = false; }, s => { s.peak.value_deg = null; },
    s => { s.provenance.methods.rear_slip_deg = 'body_beta_v1'; }, s => { s.reference.sample_count = 7; },
    s => { s.reference.high_deg = Infinity; }, s => { s.reference.low_deg = 4; s.reference.high_deg = 3; },
    s => { s.reference.status = 'within'; }, s => { s.reference.fast_count = 2; },
    s => { delete s.reference.evidence; }]) {
    const slip = observed(); modify(slip);
    expect(slipPresentation(slip).state).toBe('withheld');
  }
  const slip = observed(); slip.reference.delta_s = -.1;
  expect(slipPresentation(slip).state).toBe('review');
});

test('zero phase remains measured and missing phase stays labelled', () => {
  render(<SlipSummary slip={observed()} />);
  expect(screen.getByRole('region', { name: '슬립앵글 관측' })).toHaveTextContent('턴인 0.0° · 회전 5.0° · 탈출 미관측');
});

test('map starts off, labels only corner markers and retains keyboard selection', () => {
  const select = jest.fn();
  render(<CornerMap projected={points} corners={[corner()]} onSelect={select} onHover={jest.fn()} />);
  expect(screen.queryByTestId('map-slip-marker')).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId('map-slip-toggle'));
  expect(screen.getByTestId('map-slip-marker')).toHaveAttribute('data-slip-state', 'above');
  expect(screen.getByTestId('map-slip-legend')).toHaveTextContent('각 위치의 값이나 그립·성공 판정이 아닙니다');
  fireEvent.keyDown(screen.getByRole('button', { name: /C1 확대 · 슬립 범위보다 높음/ }), { key: 'Enter' });
  expect(select).toHaveBeenCalledWith('C1');
  fireEvent.click(screen.getByTestId('map-slip-toggle'));
  expect(screen.queryByTestId('map-slip-marker')).not.toBeInTheDocument();
});

test('changing result replaces old comparison and missing capability removes it', () => {
  const props = { projected: points, onSelect: jest.fn(), onHover: jest.fn() };
  const { rerender } = render(<CornerMap {...props} corners={[corner()]} />);
  fireEvent.click(screen.getByTestId('map-slip-toggle'));
  const next = corner(); next.target.slip.reference.delta_s = -.2;
  rerender(<CornerMap {...props} corners={[next]} />);
  expect(screen.getByTestId('map-slip-marker')).toHaveAttribute('data-slip-state', 'review');
  next.target.slip.comparison_eligible = false;
  rerender(<CornerMap {...props} corners={[{ ...next }]} />);
  expect(screen.getByTestId('map-slip-marker')).toHaveAttribute('data-slip-state', 'withheld');
  rerender(<CornerMap {...props} corners={[{ ...next, target: {} }]} />);
  expect(screen.queryByTestId('map-slip-marker')).not.toBeInTheDocument();
  expect(screen.queryByTestId('map-slip-toggle')).not.toBeInTheDocument();
});

test('annotations use the existing five-slot ranking and never issue an input instruction', () => {
  const value = corner();
  const notes = cornerAnnotations(value, [], 1000);
  expect(notes).toHaveLength(1);
  expect(notes[0]).toMatchObject({ key: 'slip_peak', channel: 'rearSlip', at: .5 });
  expect(notes[0].text).toContain('+0.120초');
  expect(notes[0].hint).toContain('코너 정점');
  value.target.slip.reference.delta_s = -.12;
  expect(cornerAnnotations(value, [], 1000)[0].value).toBe('기준 재검토 중');
  value.target.slip.peak.value_deg = null;
  expect(cornerAnnotations(value, [], 1000)).toEqual([]);
});

test('position-wise band keeps source holes and unsupported curves out of the graph', () => {
  const curve = { version: 'slip_native_curve_band_v1', status: 'observational', source: 'IRACING_IBT',
    method: 'body_rear_v1', sign: 'corner_outward_positive', points: [
      { pct: .2, low_deg: 1, high_deg: 3, target_deg: 2, sample_count: 3, connected: false, target_connected: false },
      { pct: .4, low_deg: 1, high_deg: 3, target_deg: 2, sample_count: 3, connected: true, target_connected: true },
      { pct: .6, low_deg: 1, high_deg: 3, target_deg: 2, sample_count: 3, connected: false, target_connected: false },
      { pct: .8, low_deg: null, high_deg: null, target_deg: null, sample_count: 2, connected: true, target_connected: true },
    ] };
  const { rerender } = render(<SlipCurve curve={curve} />);
  expect(screen.getAllByTestId('slip-curve-band')).toHaveLength(1);
  expect(screen.getByTestId('slip-curve-target').getAttribute('d').match(/M/g)).toHaveLength(2);
  rerender(<SlipCurve curve={{ ...curve, source: 'IRACING_LIVE' }} />);
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
  rerender(<SlipCurve curve={{ ...curve, points: curve.points.slice().reverse() }} />);
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});
