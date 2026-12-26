import { act, renderHook } from '@testing-library/react';
import useRadioDiagnostics from './useRadioDiagnostics';
import packageInfo from '../package.json';

beforeEach(() => {
  jest.useFakeTimers();
  global.fetch = jest.fn().mockResolvedValue({ ok: true });
});
afterEach(() => { jest.useRealTimers(); jest.restoreAllMocks(); });

test('path observations reach the server even when the interval is suspended', async () => {
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  const observe = () => result.current.observePath({ key: 'radio_path_observation' }, 'socket');
  await act(async () => observe());
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => observe());
  expect(fetch).toHaveBeenCalledTimes(1);
  jest.setSystemTime(Date.now() + 5000);
  await act(async () => observe());
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[1][1].body).events.map(e => e.status)).toEqual(['observed', 'observed']);
});

test('a completed class approach immediately reaches the other channel', async () => {
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current({ event_id: 'car', key: 'traffic_faster_behind' }, 'interrupted'));
  act(() => result.current({ event_id: 'train', key: 'catch_train', dropped_parts: 1 }, 'completed'));
  expect(fetch).not.toHaveBeenCalled();
  await act(async () => result.current({ event_id: 'car', key: 'traffic_faster_behind' }, 'completed'));
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(JSON.parse(fetch.mock.calls[0][1].body).events.at(-1).status).toBe('completed');
});

test('bounded queue loss is visible in subsequent diagnostics while completed truth survives', async () => {
  const { result, unmount } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => {
    for (let i = 0; i < 520; i += 1) result.current({ event_id: `e${i}`, key: 'yellow' }, 'completed');
  });
  await act(async () => jest.advanceTimersByTime(1000));
  const events = JSON.parse(fetch.mock.calls[0][1].body).events;
  expect(events).toHaveLength(64);
  expect(events[0]).toMatchObject({ event_id: 'e8', status: 'completed', diagnostics_dropped: 8 });
  unmount();
});

test('queued feedback retains the loaded frontend and originating backend versions', async () => {
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current({ event_id: 'old-frame', backend_version: '2.1.2' }, 'completed'));
  await act(async () => jest.advanceTimersByTime(1000));
  const [event] = JSON.parse(fetch.mock.calls[0][1].body).events;
  expect(event.frontend_version).toBe(packageInfo.version);
  expect(event.backend_version).toBe('2.1.2');
});

test.each(['control_bias_forward','setup_rear_arb_pit','time_60','laps_5'])('%s playback starts notify the HUD immediately while ordinary logs stay batched', async key => {
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current({ event_id: 'lap', key: 'lap_time' }, 'started'));
  expect(fetch).not.toHaveBeenCalled();
  await act(async () => result.current({ event_id: 'setting', key }, 'started'));
  expect(fetch).toHaveBeenCalledTimes(1);
  const events = JSON.parse(fetch.mock.calls[0][1].body).events;
  expect(events.map(e => e.event_id)).toEqual(['lap', 'setting']);
  act(() => result.current({ event_id: 'setting', key }, 'completed'));
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => jest.advanceTimersByTime(1000));
  expect(fetch).toHaveBeenCalledTimes(2);
});

test('a failed start notification retries on the normal timer without a busy loop', async () => {
  fetch.mockRejectedValueOnce(new Error('offline'));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  await act(async () => result.current({ event_id: 'setting', key: 'control_tc_more' }, 'started'));
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => jest.advanceTimersByTime(1000));
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[1][1].body).events[0].event_id).toBe('setting');
});

test('a setting that starts during another request is sent when that request finishes', async () => {
  let finish;
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current({ event_id: 'lap', key: 'lap_time' }, 'started'));
  act(() => jest.advanceTimersByTime(1000));
  act(() => result.current({ event_id: 'setting', key: 'control_abs_more' }, 'started'));
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => finish({ ok: true }));
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[1][1].body).events[0].event_id).toBe('setting');
});

test('shadow diagnostics stay out of actual playback counters and retry on the timer', async () => {
  fetch.mockRejectedValueOnce(new Error('offline'));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  await act(async () => result.current.observeBanter({ candidate_id: 'shadow', run_id: 'run', muted: false }));
  expect(fetch).toHaveBeenCalledTimes(1);
  const body = JSON.parse(fetch.mock.calls[0][1].body);
  expect(body.events).toEqual([]);
  expect(body.banter[0].candidate_id).toBe('shadow');
  await act(async () => jest.advanceTimersByTime(1000));
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(body);
});

test('shadow observations arriving during a request flush after it finishes', async () => {
  let finish;
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current.observeBanter({ candidate_id: 'first' }));
  act(() => result.current.observeBanter({ candidate_id: 'second' }));
  await act(async () => finish({ ok: true }));
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[1][1].body).banter).toEqual([{ candidate_id: 'second' }]);
});

test('oval observations retry independently without actual playback records', async () => {
  fetch.mockRejectedValueOnce(new Error('offline'));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  await act(async () => result.current.observeOval({ candidate_id: 'oval', run_id: 'run', muted: false }));
  const body = JSON.parse(fetch.mock.calls[0][1].body);
  expect(body.events).toEqual([]);
  expect(body.oval).toEqual([{ candidate_id: 'oval', run_id: 'run', muted: false }]);
  await act(async () => jest.advanceTimersByTime(1000));
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(body);
});

test('a stalled delivery cannot indefinitely block newer urgent feedback or replay old receipts', async () => {
  let resolve;
  fetch.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
  const { result, unmount } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => result.current({ key: 'left', event_id: 'old' }, 'started'));
  await act(async () => jest.advanceTimersByTime(1000));
  act(() => result.current({ key: 'control_abs_more', event_id: 'new' }, 'started'));
  await act(async () => jest.advanceTimersByTime(1600));
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true);
  expect(fetch).toHaveBeenCalledTimes(2);
  const records = JSON.parse(fetch.mock.calls[1][1].body).events;
  expect(records).toHaveLength(1);
  expect(records[0]).toMatchObject({ event_id: 'new', diagnostics_dropped: 0, diagnostics_unconfirmed: 1 });
  await act(async () => resolve({ ok: true }));
  await act(async () => jest.advanceTimersByTime(3000));
  expect(fetch).toHaveBeenCalledTimes(2);
  unmount();
});

test('ordinary feedback drains existing backlog in order without extra one-second ticks', async () => {
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  const ids = Array.from({ length: 129 }, (_, i) => String(i));
  act(() => ids.forEach(event_id => result.current({ event_id, key: 'left' }, 'started')));
  await act(async () => jest.advanceTimersByTime(1000));
  const batches = fetch.mock.calls.map(([, init]) => JSON.parse(init.body).events);
  expect(batches.map(rows => rows.length)).toEqual([64, 64, 1]);
  expect(batches.flat().map(row => row.event_id)).toEqual(ids);
});

test('unknown receipts are not attributed to another drive or counted as queue drops', async () => {
  fetch.mockImplementationOnce(() => new Promise(() => {}));
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  const send = run_id => result.current({ event_id: 'item', run_id, key: 'control_abs_more' }, 'started');
  act(() => send('A'));
  await act(async () => jest.advanceTimersByTime(1550));
  await act(async () => send('B'));
  await act(async () => send('C'));
  await act(async () => send('A'));
  const events = fetch.mock.calls.map(([, init]) => JSON.parse(init.body).events[0]);
  expect(events.map(e => e.diagnostics_unconfirmed || 0)).toEqual([0, 0, 0, 1]);
  expect(events.map(e => e.diagnostics_dropped)).toEqual([0, 0, 0, 0]);
});

test('a FastAPI 422 identifies only the invalid event, keeps later receipts and counts the drop', async () => {
  fetch.mockImplementation(async (_url, options) => {
    const events = JSON.parse(options.body).events;
    const bad = events.findIndex(event => event.distance_pct === -1);
    return bad < 0 ? { ok: true } : { ok: false, status: 422, json: async () => ({
      detail: [{ loc: ['body', 'events', bad, 'distance_pct'], type: 'greater_than_equal' }],
    }) };
  });
  const { result } = renderHook(() => useRadioDiagnostics('http://synthetic'));
  act(() => {
    result.current({ event_id: 'off-track', run_id: 'A', distance_pct: -1 }, 'observed');
    result.current({ event_id: 'ok', run_id: 'A', distance_pct: .45 }, 'completed');
  });
  await act(async () => jest.advanceTimersByTime(1000));
  await act(async () => jest.advanceTimersByTime(1000));
  const sent = JSON.parse(fetch.mock.calls.at(-1)[1].body).events;
  expect(sent.map(event => event.event_id)).toEqual(['ok']);
  expect(sent[0].diagnostics_dropped).toBe(1);
});
