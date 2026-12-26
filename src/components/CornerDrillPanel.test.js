import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import CornerDrillPanel, { DrillGuide } from './CornerDrillPanel';
import { playBeep } from '../drillBeeps';

jest.mock('../drillBeeps', () => ({ playBeep: jest.fn() }));

const task = { id: 't1', corners: [{ label: '5번 코너' }] };
const plan = { task_id: 't1', label: '5번 코너', track_length_m: 4000, start_pct: 0.2, end_pct: 0.3, brake_pct: 0.25, section_m: 400,
  reference_source: 'GARAGE61', reference_label: 'Garage61 조건 가중 종합 기준 · 5랩' };
const running = (extra = {}) => ({ active: true, done: false, saved: true, plan, attempts: [], baseline_s: 10.0, recent_ok: 2, recent_count: 3,
  needed: { recent: 5, ok: 4 }, target: { label: '풀스로틀 지점', unit: 'm', sign: -1, goal: 3 }, ...extra });

afterEach(() => { delete global.fetch; jest.useRealTimers(); });

const reply = data => ({ ok: true, json: async () => data });

test('one pending poll at a time and a late inactive result cannot undo Start', async () => {
  jest.useFakeTimers();
  let stale;
  global.fetch = jest.fn((url, options) => options?.method === 'POST'
    ? Promise.resolve(reply(running()))
    : new Promise(resolve => { stale = resolve; }));
  const panel = render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  await act(async () => {});
  await act(async () => { jest.advanceTimersByTime(2000); });
  expect(global.fetch).toHaveBeenCalledTimes(1);
  const options = global.fetch.mock.calls[0][1];
  await act(async () => { fireEvent.click(screen.getByText(/구간 연습 시작 ·/)); });
  expect(screen.getByTestId('drill-progress')).toBeInTheDocument();
  expect(options.signal.aborted).toBe(true);
  await act(async () => { stale(reply({ active: false })); });
  expect(screen.getByTestId('drill-progress')).toBeInTheDocument();
  panel.unmount();
});

test('a late running snapshot cannot resurrect a stopped drill', async () => {
  jest.useFakeTimers();
  let old;
  global.fetch = jest.fn().mockResolvedValueOnce(reply(running()))
    .mockImplementationOnce(() => new Promise(resolve => { old = resolve; }))
    .mockResolvedValueOnce(reply({ active: false }));
  render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  await act(async () => {});
  await act(async () => { jest.advanceTimersByTime(1000); });
  await act(async () => { fireEvent.click(screen.getByText('구간 연습 끝내기')); });
  expect(screen.queryByTestId('drill-progress')).toBeNull();
  await act(async () => { old(reply(running())); });
  expect(screen.queryByTestId('drill-progress')).toBeNull();
});

test('a stalled read expires, the next poll succeeds, and cleanup aborts any pending read', async () => {
  jest.useFakeTimers();
  global.fetch = jest.fn().mockImplementationOnce(() => new Promise(() => {}))
    .mockResolvedValueOnce(reply(running())).mockImplementation(() => new Promise(() => {}));
  const panel = render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  await act(async () => {});
  await act(async () => { jest.advanceTimersByTime(4000); });
  await act(async () => { jest.advanceTimersByTime(1000); });
  expect(global.fetch.mock.calls[0][1].signal.aborted).toBe(true);
  expect(screen.getByTestId('drill-progress')).toBeInTheDocument();
  await act(async () => { jest.advanceTimersByTime(1000); });
  panel.unmount();
  const count = global.fetch.mock.calls.length;
  expect(global.fetch.mock.calls[count - 1][1].signal.aborted).toBe(true);
  await act(async () => { jest.advanceTimersByTime(8000); });
  expect(global.fetch).toHaveBeenCalledTimes(count);
});

test.each(['POST', 'DELETE'])('stalled %s releases controls, resumes polling and ignores a late reply', async method => {
  jest.useFakeTimers();
  let finish;
  const wasRunning = method === 'DELETE';
  let reads = 0;
  global.fetch = jest.fn((url, options) => {
    if (options?.method) return new Promise(resolve => { finish = resolve; });
    reads += 1;
    return Promise.resolve(reply(wasRunning === (reads === 1) ? running() : { active: false }));
  });
  const view = render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  await act(async () => {});
  const button = screen.getByText(wasRunning ? '구간 연습 끝내기' : /구간 연습 시작 ·/);
  fireEvent.click(button);
  expect(button).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(8000); });
  const writes = global.fetch.mock.calls.filter(([, options]) => options?.method);
  expect(writes).toHaveLength(1);
  expect(writes[0][1].method).toBe(method);
  expect(writes[0][1].signal.aborted).toBe(true);
  expect(button).toBeEnabled();
  await act(async () => { jest.advanceTimersByTime(1000); });
  expect(reads).toBeGreaterThan(1);
  const next = screen.getByText(wasRunning ? /구간 연습 시작 ·/ : '구간 연습 끝내기');
  await act(async () => { finish(reply(wasRunning ? running() : { active: false })); });
  expect(next).toBeEnabled();
  expect(screen.queryByText(/연습 상태를 다시 확인/)).toBeNull();
  view.unmount();
});

test('a stalled skip response cannot undo a fresh warm-up result or retry the command', async () => {
  jest.useFakeTimers();
  let finish;
  let phase = 'WARMUP';
  global.fetch = jest.fn((url, options) => {
    if (options?.method === 'POST') return Promise.resolve({
      ok: true, json: () => new Promise(resolve => { finish = resolve; }),
    });
    return Promise.resolve(reply(running({ phase, warm_laps: 1, warmup_laps: 2, saved: false })));
  });
  const view = render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  await act(async () => {});
  const skip = screen.getByRole('button', { name: /워밍업 건너뛰기/ });
  await act(async () => { fireEvent.click(skip); });
  expect(skip).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(8000); });
  expect(skip).toBeEnabled();
  expect(screen.getByText(/연습 상태를 다시 확인/)).toBeInTheDocument();
  phase = 'READY';
  await act(async () => { jest.advanceTimersByTime(1000); });
  await act(async () => { finish(running({ phase: 'WARMUP' })); });
  expect(screen.queryByRole('button', { name: /워밍업 건너뛰기/ })).toBeNull();
  expect(screen.queryByText(/연습 상태를 다시 확인/)).toBeNull();
  expect(global.fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(1);
  view.unmount();
});

test('a command error from an old task is never displayed on its replacement', async () => {
  let finish;
  global.fetch = jest.fn((url, options) => options?.method === 'POST'
    ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(reply({ active: false })));
  const panel = render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  fireEvent.click(screen.getByText(/구간 연습 시작 ·/));
  panel.rerender(<CornerDrillPanel apiBase="" filename="b.ibt" task={{ ...task, id: 't2' }} />);
  expect(global.fetch.mock.calls[0][1].signal.aborted).toBe(true);
  await act(async () => { finish({ ok: false, json: async () => ({ detail: '이전 주행입니다.' }) }); });
  expect(screen.queryByText('이전 주행입니다.')).toBeNull();
  expect(screen.getByText(/구간 연습 시작 ·/)).toBeEnabled();
});

test('starts the drill for the task corner and shows the plan', async () => {
  let state = { active: false };                                  // the server remembers the drill once started
  global.fetch = jest.fn((url, options) => {
    if (options?.method === 'POST') state = running({ saved: false, recent_count: 0 });
    return Promise.resolve({ ok: true, json: async () => state });
  });
  render(<CornerDrillPanel apiBase="http://api" filename="a.ibt" task={task} />);
  fireEvent.click(screen.getByText('구간 연습 시작 · 5번 코너'));
  await waitFor(() => expect(global.fetch).toHaveBeenCalledWith('http://api/api/practice/t1/drill', expect.objectContaining({ method: 'POST' })));
  expect(JSON.parse(global.fetch.mock.calls.find((call) => call[1]?.method === 'POST')[1].body)).toEqual({ filename: 'a.ibt', corner_label: '5번 코너' });
  expect(await screen.findByText(/아직 시작점이 저장되지 않았습니다/)).toBeInTheDocument();
  expect(screen.getByText(/랩 800 m 지점 \(제동 지점 약 200 m 전\)/)).toBeInTheDocument();
  expect(screen.getByTestId('drill-reference')).toHaveTextContent('Garage61 조건 가중 종합 기준 · 5랩의 제동·풀스로틀 지점 (빠른 드라이버 기준)');
});

test('shows attempts against the first three and the progress', async () => {
  const attempts = [
    { n: 1, time_s: 10.4, origin_m: null, brake_start_m: 190, min_speed_kph: 90, full_throttle_m: 330, input_change: -2, input_ok: false },
    { n: 2, time_s: 9.9, origin_m: 800, brake_start_m: 200, min_speed_kph: 92, full_throttle_m: 325, input_change: -6, input_ok: true },
  ];
  global.fetch = jest.fn(() => Promise.resolve({ ok: true, json: async () => running({ attempts }) }));
  render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  expect(await screen.findByTestId('drill-progress')).toHaveTextContent('같은 저장 지점 최근 3번 중 목표 달성 2번 (5번 중 4번과 반복 편차 조건을 함께 확인)');
  expect(screen.getByText('-0.100')).toBeInTheDocument();
  expect(screen.getByText('-6.0 m ✓')).toBeInTheDocument();
  expect(screen.getByText('1 (진입)')).toBeInTheDocument();
});

test('a finished drill says so and can be ended', async () => {
  global.fetch = jest.fn((url, options) => Promise.resolve({ ok: true, json: async () => (options?.method === 'DELETE' ? { active: false } : running({ done: true })) }));
  render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  expect(await screen.findByText('입력 목표 달성')).toBeInTheDocument();
  expect(screen.getByTestId('drill-progress')).toHaveTextContent('페이스 개선은 다음 정상 주행에서 확인');
  fireEvent.click(screen.getByText('구간 연습 끝내기'));
  await waitFor(() => expect(global.fetch).toHaveBeenCalledWith('/api/drill', expect.objectContaining({ method: 'DELETE' })));
});

test('the guide explains the keys and lets each sound be heard', () => {
  render(<DrillGuide />);
  expect(screen.getByTestId('drill-guide')).toHaveTextContent('Advanced Analysis');
  expect(screen.getByTestId('drill-guide')).toHaveTextContent('혼자 하는 오프라인 연습');
  fireEvent.click(screen.getByText('“삐, 삐, 삑”'));
  expect(playBeep).toHaveBeenCalledWith('brake_point');
});

test('an unmeasurable goal never presents stable attempts as completion progress', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => running({ target: null, recent_count: 5 }) });
  render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  expect(await screen.findByTestId('drill-progress')).toHaveTextContent('자동으로 달성 처리하지 않습니다');
  expect(screen.queryByText('입력 목표 달성')).not.toBeInTheDocument();
});

test('warm-up laps first, with the fuel to put in, and they can be skipped', async () => {
  let state = running({ phase: 'WARMUP', warm_laps: 1, warmup_laps: 2, saved: false,
    plan: { ...plan, fuel: { lap: 7, lap_start_l: 41.3, per_lap_l: 2.5, suggest_l: 47 } } });
  global.fetch = jest.fn((url, options) => {
    if (options?.method === 'POST' && url.endsWith('/skip-warmup')) state = { ...state, phase: 'READY' };
    return Promise.resolve({ ok: true, json: async () => state });
  });
  render(<CornerDrillPanel apiBase="" filename="a.ibt" task={task} />);
  expect(await screen.findByTestId('drill-warmup')).toHaveTextContent('타이어 워밍업 1/2바퀴');
  expect(screen.getByTestId('drill-fuel')).toHaveTextContent('47 L');
  expect(screen.getByTestId('drill-fuel')).toHaveTextContent('과제 랩(7랩) 시작 41.3 L + 워밍업 2바퀴 × 2.5 L');
  expect(screen.getByTestId('drill-progress')).toHaveTextContent('워밍업 중에는 저장하지 않습니다.');
  fireEvent.click(screen.getByText('워밍업 건너뛰기 (이미 따뜻함)'));
  await waitFor(() => expect(screen.queryByTestId('drill-warmup')).toBeNull());
});
