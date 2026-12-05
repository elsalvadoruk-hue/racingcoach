/* eslint-disable testing-library/no-node-access, testing-library/no-container */
import React from 'react';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { activateSession, normalizeComparison, CHANNELS } from './sessionData';
import { availableChannels, DEFAULT_CHANNEL_ORDER, normalizeChannelOrder, moveChannel } from './labPreferences';
import { TelemetryChart } from './Telemetry';
import SlipSummary from './SlipSummary';

beforeAll(() => {
  window.PointerEvent = MouseEvent;
  global.ResizeObserver = class {
    constructor(callback) { this.callback = callback; }
    observe(target) { this.callback([{ target, contentRect: { width: 1000, height: 100 } }]); }
    disconnect() {}
  };
});
beforeEach(() => {
  activateSession({ provider: 'iracing', session: { track_length_m: 1000 }, laps: [] });
  jest.useFakeTimers();
});
afterEach(() => { cleanup(); jest.useRealTimers(); jest.restoreAllMocks(); });

test('source absence preserves old channel order and zero is valid support', () => {
  expect(availableChannels(DEFAULT_CHANNEL_ORDER, CHANNELS, [{ rearSlip: null }]).map(c => c.key)).toEqual(['delta', 'speed', 'brake', 'throttle', 'steering', 'gear']);
  expect(availableChannels(DEFAULT_CHANNEL_ORDER, CHANNELS, [{ rearSlip: 0 }]).map(c => c.key).at(-1)).toBe('rearSlip');
  expect(normalizeChannelOrder(DEFAULT_CHANNEL_ORDER)).toEqual(DEFAULT_CHANNEL_ORDER);
  const moved = moveChannel(DEFAULT_CHANNEL_ORDER, 'rearSlip', 'speed');
  expect(moved.indexOf('rearSlip')).toBeLessThan(moved.indexOf('speed'));
  expect(normalizeChannelOrder(moved)).toEqual(moved);
});

test('comparison normalization does not invent a Garage61 slip reference', () => {
  const value = normalizeComparison({ trace: [{ distance_pct: .1, target_rear_slip_deg: 0, reference_rear_slip_deg: null, target_body_beta_deg: -1.25 }] });
  expect(value.rows[0].rearSlip).toBe(0);
  expect(value.rows[0].referenceRearSlip).toBeNull();
  expect(value.rows[0].bodyBeta).toBe(-1.25);
});

test('slip line breaks at null and the readout retains tenths and missing reference', () => {
  const rows = [0, 1.25, null, 2.45, 2.6].map((value, index) => ({ distance: index * 100, distance_pct: index / 10, rearSlip: value, referenceRearSlip: null }));
  const { container } = render(<TelemetryChart channel={CHANNELS.find(c => c.key === 'rearSlip')} rows={rows} range={[0, 400]} position={100} />);
  expect(container.querySelector('[data-channel="rearSlip"]').getAttribute('d').match(/M/g)).toHaveLength(2);
  expect(container.querySelector('[data-channel="referenceRearSlip"]').getAttribute('d').trim()).toBe('');
  expect(container.querySelector('.channel-value').textContent).toBe('1.3—');
});

test('hover distinguishes zero, source absence and an invalid interval', () => {
  const rows = [0, null].map((value, i) => ({ distance: i * 400, distance_pct: i * .4, rearSlip: value, referenceRearSlip: null }));
  const { container } = render(<TelemetryChart channel={CHANNELS.find(c => c.key === 'rearSlip')} rows={rows} range={[0, 400]} position={0} onPosition={() => {}} />);
  const host = container.querySelector('.trace-canvas'), svg = host.querySelector('svg');
  jest.spyOn(host, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 1000, height: 100 });
  fireEvent.pointerMove(svg, { clientX: 40, clientY: 20 });
  act(() => jest.advanceTimersByTime(20));
  expect(screen.getByTestId('input-hover')).toHaveAccessibleName(/내 랩 0.0°, 비교 기준 측정값 없음/);
  fireEvent.pointerMove(svg, { clientX: 988, clientY: 20 });
  act(() => jest.advanceTimersByTime(20));
  expect(screen.getByTestId('input-hover')).toHaveAccessibleName(/내 랩 측정값 없음/);
  expect(screen.getByText('내 랩 관측 불가 구간')).toBeInTheDocument();
});

test('observational summary describes a range without an input instruction', () => {
  const slip = { peak: { value_deg: 3.14 }, coverage: .95, reason_codes: [], provenance: { geometry: { rear_offset_m: 1.4 } },
    reference: { status: 'below', low_deg: 4, high_deg: 5, sample_count: 8, fast_count: 3, delta_s: -.12, reference_review_needed: true } };
  render(<SlipSummary slip={slip} />);
  expect(screen.getByRole('region', { name: '슬립앵글 관측' })).toHaveTextContent('3.1°');
  expect(screen.getByText(/범위보다 낮음/)).toBeInTheDocument();
  expect(screen.getByText(/기준 재검토 중/)).toBeInTheDocument();
  expect(screen.queryByText(/더 빠르게 진입|브레이크를 빨리/)).not.toBeInTheDocument();
});
