import React from 'react';
import { act, renderHook, render, screen, fireEvent, waitFor } from '@testing-library/react';
import useSpotter from '../useSpotter';
import LiveCoach from './LiveCoach';
import useAudioOutput from '../useAudioOutput';
import { STANDBY_MESSAGE } from '../audioHost';

jest.mock('../useAudioOutput');
let sockets, output;
const originalFetch = global.fetch, originalSocket = global.WebSocket;
beforeEach(() => {
  localStorage.clear(); sockets = [];
  global.WebSocket = jest.fn(url => {
    const socket = { url: String(url), close: jest.fn() }; sockets.push(socket); return socket;
  });
  output = { devices: [], outputId: '', supported: false, refresh: jest.fn(), changeOutput: jest.fn(),
    play: jest.fn(async (_encoded, _mime, options) => { options?.onStatus?.('started', ''); return true; }),
    stop: jest.fn(), volume: 1, muted: false, changeVolume: jest.fn(), toggleMute: jest.fn(),
    isPlaying: false, setPriorityGate: jest.fn(), cancelPriority: jest.fn(), standby: false };
  useAudioOutput.mockImplementation(() => output);
  global.fetch = jest.fn(async url => ({ ok: true, json: async () =>
    url.endsWith('/reports') ? { pit_wall: { active: true, session_type: 'Race', state: 4 }, report: null } :
    url.endsWith('/status') ? { connected: true, game: 'lmu', snapshot: { run_id: 'test', session_state: 4, session_type: 'Race' } } :
    { notes: [], voice: 'Fenrir', clips: { test: { audio_base64: 'test' }, yellow: { audio_base64: 'yellow' } } }
  }));
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.useRealTimers(); });

test('three failed automatic attempts stay undelivered across toggles; confirmed recovery permits only one extra attempt', async () => {
  jest.useFakeTimers();
  let recovery = 0;
  output.recoveryGeneration = () => recovery;
  output.play.mockImplementation(async (_audio, _mime, options) => {
    if (!options.valid()) return false;
    options.onStatus('failed', 'playback_start_timeout'); return false;
  });
  const fallback = global.fetch;
  const report = { priority: 3, audio_base64: 'failed-report', note: { id: 'failed-note', reply: '보고',
    context: { report_key: 'fuel_critical', snapshot: { run_id: 'test' } } } };
  global.fetch = jest.fn(async (url, ...args) => url.endsWith('/reports')
    ? { ok: true, json: async () => ({ pit_wall: {}, report }) } : fallback(url, ...args));
  const view = render(<LiveCoach apiBase="http://test" visible />);
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 시작' }));
  for (let i = 0; i < 60; i += 1) await act(async () => jest.advanceTimersByTime(2000));
  expect(output.play).toHaveBeenCalledTimes(3);
  expect(global.fetch.mock.calls.at(-1)).toBeDefined();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/reports')).at(-1)[1].body).toContain('failed-note');
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 중지' }));
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 시작' }));
  await act(async () => jest.advanceTimersByTime(2000));
  expect(output.play).toHaveBeenCalledTimes(3);
  recovery += 1;
  await act(async () => jest.advanceTimersByTime(2000));
  expect(output.play).toHaveBeenCalledTimes(4);
  recovery += 1;
  for (let i = 0; i < 20; i += 1) await act(async () => jest.advanceTimersByTime(2000));
  expect(output.play).toHaveBeenCalledTimes(4);
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports/failed-note/ack'))).toBe(false);
  view.unmount();
});

test('failed report starts back off without acknowledgement, then a completed retry delivers once', async () => {
  jest.useFakeTimers();
  const fallback = global.fetch;
  const report = { priority: 3, audio_base64: 'report-clip', note: { id: 7, reply: '상황 보고',
    context: { report_key: 'fuel_critical', snapshot: { run_id: 'test' } } } };
  global.fetch = jest.fn(async (url, ...args) => url.endsWith('/reports')
    ? { ok: true, json: async () => ({ pit_wall: {}, report }) } : fallback(url, ...args));
  output.play.mockImplementationOnce(async (_audio, _mime, options) => {
    options.onStatus('failed', 'playback_start_timeout'); return false;
  });
  const view = render(<LiveCoach apiBase="http://test" visible />);
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 시작' }));
  await act(async () => jest.advanceTimersByTime(0));
  expect(output.play).toHaveBeenCalledTimes(1);
  await act(async () => jest.advanceTimersByTime(4000));
  expect(output.play).toHaveBeenCalledTimes(1);
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports/7/ack'))).toBe(false);
  await act(async () => jest.advanceTimersByTime(2000));
  expect(output.play).toHaveBeenCalledTimes(2);
  act(() => output.play.mock.calls[1][2].onStatus('failed', 'playback_stalled'));
  await act(async () => {});
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports/7/ack'))).toBe(false);
  await act(async () => jest.advanceTimersByTime(10000));
  expect(output.play).toHaveBeenCalledTimes(3);
  act(() => output.play.mock.calls[2][2].onStatus('completed', ''));
  await act(async () => {});
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/reports/7/ack'))).toHaveLength(1);
  view.unmount();
});

test('a silent observer never logs failures for the speaking client, including disconnect and disable', async () => {
  const heard = jest.fn(), silent = jest.fn();
  const standby = { ...output, play: jest.fn(), standby: true };
  const speaker = renderHook(() => useSpotter('http://test', output, { recordDelivery: heard }));
  const observer = renderHook(() => useSpotter('http://test', standby, { recordDelivery: silent }));
  await act(async () => speaker.result.current.toggle());
  await act(async () => observer.result.current.toggle());
  const event = { id: 'run:1', key: 'yellow', engineer: 'spotter', cached: true, priority: 2,
    serial: 1, run_id: 'run', expires_in_ms: 10000 };
  const frame = events => ({ type: 'spotter', active: true, occupied: false, state: 1, raw_state: 1,
    backend_version: '2.1.2', run_id: 'run', serial: 1, events: [], radio: { connected: true, run_id: 'run', quiet: true, events } });
  await act(async () => { for (const socket of sockets) socket.onmessage({ data: JSON.stringify(frame([event])) }); });
  expect(output.play).toHaveBeenCalledTimes(1);
  expect(standby.play).not.toHaveBeenCalled();
  act(() => output.play.mock.calls[0][2].onStatus('completed', ''));
  await act(async () => { for (const socket of sockets) socket.onmessage({ data: JSON.stringify(frame([])) }); });
  expect(heard.mock.calls.map(call => call[1])).toEqual(['started', 'completed']);
  expect(heard.mock.calls[0][0].backend_version).toBe('2.1.2');
  await act(async () => sockets[1].onmessage({ data: JSON.stringify(frame([{ ...event, id: 'run:2' }])) }));
  act(() => sockets[1].onclose());
  await act(async () => observer.result.current.toggle());
  expect(silent).not.toHaveBeenCalled();
});

test('standby explains who speaks without consuming reports and recovers after takeover', async () => {
  output.standby = true;
  const app = render(<LiveCoach apiBase="http://test" visible />);
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 시작' }));
  await waitFor(() => expect(screen.getByText(STANDBY_MESSAGE)).toBeVisible());
  expect(screen.queryByText('자동 보고 활성 · 진행 중인 Race 세션 대기')).not.toBeInTheDocument();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/reports'))).toHaveLength(0);
  output.standby = false;
  app.rerender(<LiveCoach apiBase="http://test" visible />);
  await waitFor(() => expect(screen.getByText('자동 보고 활성 · 상황 변화를 확인 중')).toBeVisible(), { timeout: 3500 });
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports'))).toBe(true);
});

test('a stalled status read cannot retain a drive or win after the next successful poll', async () => {
  jest.useFakeTimers();
  const base = global.fetch;
  const reads = [];
  let oldReply;
  global.fetch = jest.fn((url, options) => {
    if (!url.endsWith('/status')) return base(url, options);
    reads.push(options);
    if (reads.length === 2) return new Promise(resolve => { oldReply = resolve; });
    return Promise.resolve({ ok: true, json: async () => ({
      connected: true, game: 'iracing', snapshot: { run_id: reads.length === 1 ? 'first' : 'fresh' },
    }) });
  });
  let host;
  const view = render(<LiveCoach apiBase="http://test" monitor visible={false}>
    {current => { host = current; return null; }}
  </LiveCoach>);
  await act(async () => {});
  expect(host.status.snapshot.run_id).toBe('first');
  await act(async () => jest.advanceTimersByTime(2500));
  expect(reads).toHaveLength(2);
  await act(async () => jest.advanceTimersByTime(2300));
  expect(host.status.connected).toBe(false);
  expect(host.status.snapshot).toBeNull();
  expect(host.error).toMatch(/상태/);
  expect(reads[1].signal.aborted).toBe(true);
  expect(reads[1].headers.Accept).toContain('profile=live-panel');
  await act(async () => jest.advanceTimersByTime(200));
  expect(reads).toHaveLength(3);
  expect(host.status.snapshot.run_id).toBe('fresh');
  expect(host.error).toBe('');
  await act(async () => oldReply({ ok: true, json: async () => ({
    connected: true, game: 'lmu', snapshot: { run_id: 'expired' },
  }) }));
  expect(host.status.snapshot.run_id).toBe('fresh');
  view.unmount();
});

test('changing the API aborts its read and unmount cancels the new one', async () => {
  jest.useFakeTimers();
  const base = global.fetch;
  const reads = [];
  global.fetch = jest.fn((url, options) => {
    if (!url.endsWith('/status')) return base(url, options);
    reads.push(options);
    return new Promise(() => {});
  });
  const host = url => <LiveCoach apiBase={url} monitor visible={false}>{() => null}</LiveCoach>;
  const page = render(host('http://first'));
  await act(async () => jest.advanceTimersByTime(1200));
  expect(reads).toHaveLength(1);
  page.rerender(host('http://second'));
  expect(reads).toHaveLength(2);
  expect(reads[0].signal.aborted).toBe(true);
  expect(reads[1].signal.aborted).toBe(false);
  page.unmount();
  expect(reads[1].signal.aborted).toBe(true);
  await act(async () => jest.advanceTimersByTime(8000));
  expect(reads).toHaveLength(2);
});

test('an in-transit frame does not extend the server’s two-second current context', async () => {
  jest.useFakeTimers();
  const base = global.fetch;
  let reply;
  global.fetch = jest.fn((url, options) => !url.endsWith('/status') ? base(url, options)
    : new Promise(resolve => { reply = resolve; }));
  let host;
  const page = render(<LiveCoach apiBase="http://test" monitor visible={false}>
    {current => { host = current; return null; }}
  </LiveCoach>);
  await act(async () => jest.advanceTimersByTime(450));
  await act(async () => reply({ ok: true, json: async () => ({
    connected: true, game: 'iracing', captured_at: 8000, snapshot: { run_id: 'old', wall_time: 7998.35 },
  }) }));
  expect(host.status.connected).toBe(false);
  expect(host.status.snapshot).toBeNull();
  page.unmount();
});

test('switching servers cannot keep showing a snapshot from the first server', async () => {
  jest.useFakeTimers();
  const base = global.fetch;
  global.fetch = jest.fn((url, options) => !url.startsWith('http://next/') || !url.endsWith('/status')
    ? base(url, options) : new Promise(() => {}));
  let host;
  const page = api => <LiveCoach apiBase={api} visible>
    {current => { host = current; return null; }}
  </LiveCoach>;
  const view = render(page('http://test'));
  await act(async () => {});
  expect(host.status.snapshot.run_id).toBe('test');
  view.rerender(page('http://next'));
  expect(host.status?.connected).toBeFalsy();
  view.unmount();
});

test('returning from a quiet monitor keeps the original telemetry deadline', async () => {
  jest.useFakeTimers();
  const base = global.fetch;
  let first = true, host;
  global.fetch = jest.fn((url, options) => {
    if (!url.endsWith('/status')) return base(url, options);
    if (!first) return new Promise(() => {});
    first = false;
    return Promise.resolve({ ok: true, json: async () => ({
      game: 'iracing', connected: true, captured_at: 9000, snapshot: { run_id: 'r', wall_time: 9000 },
    }) });
  });
  const page = visible => <LiveCoach apiBase="http://test" visible={visible} monitor>
    {current => { host = current; return null; }}
  </LiveCoach>;
  const view = render(page(false));
  await act(async () => {});
  await act(async () => jest.advanceTimersByTime(1700));
  view.rerender(page(true));
  expect(host.status.snapshot.run_id).toBe('r');
  await act(async () => jest.advanceTimersByTime(301));
  expect(host.status.connected).toBe(false);
  view.unmount();
});

test('a retired event socket cannot resurrect a stopped client or unready its replacement', async () => {
  jest.useFakeTimers();
  let host;
  const view = render(<LiveCoach apiBase="http://test" visible>
    {current => { host = current; return null; }}
  </LiveCoach>);
  await act(async () => {});
  const toggle = () => act(() => host.toggleWall());
  const ready = socket => act(() => socket.onmessage({ data: '{"type":"ready"}' }));
  toggle();
  const old = sockets.at(-1);
  ready(old);
  expect(host.socketReady).toBe(true);
  toggle();
  ready(old);
  expect(host.socketReady).toBe(false);
  toggle();
  const current = sockets.at(-1);
  ready(current);
  act(() => old.onclose());
  expect(host.socketReady).toBe(true);
  view.unmount();
});

test('event stream reconnects after silence, unparseable data and a stuck close', async () => {
  jest.useFakeTimers();
  let host;
  const view = render(<LiveCoach apiBase="http://test" visible>
    {current => { host = current; return null; }}
  </LiveCoach>);
  await act(async () => {});
  act(() => host.toggleWall());
  const events = () => sockets.filter(socket => socket.url.endsWith('/api/live-coach/events'));
  const first = events().at(-1);
  act(() => first.onmessage({ data: '{"type":"ready"}' }));
  await act(async () => jest.advanceTimersByTime(2500));
  act(() => first.onmessage({ data: '{"type":"heartbeat"}' }));
  await act(async () => jest.advanceTimersByTime(2500));
  expect(host.socketReady).toBe(true);
  await act(async () => jest.advanceTimersByTime(1500));
  expect(host.socketReady).toBe(false);
  expect(first.close).toHaveBeenCalledTimes(1);
  await act(async () => jest.advanceTimersByTime(2000));
  const second = events().at(-1);
  expect(second).not.toBe(first);
  act(() => second.onmessage({ data: 'broken' }));
  act(() => second.onerror());
  expect(second.close).toHaveBeenCalledTimes(1);
  const count = events().length;
  await act(async () => jest.advanceTimersByTime(2000));
  expect(events()).toHaveLength(count + 1);
  view.unmount();
  await act(async () => jest.advanceTimersByTime(20000));
  expect(events()).toHaveLength(count + 1);
});

test('the silent desktop monitor observes drive status promptly without enabling radio or recording', async () => {
  jest.useFakeTimers();
  const view = render(<LiveCoach apiBase="http://test" monitor visible={false}>{() => <output>드라이버 리포트</output>}</LiveCoach>);
  await act(async () => jest.advanceTimersByTime(0));
  const statusCalls = () => global.fetch.mock.calls.filter(([url]) => url.endsWith('/status')).length;
  const baseline = statusCalls();
  expect(baseline).toBeGreaterThan(0);
  await act(async () => jest.advanceTimersByTime(2499));
  expect(statusCalls()).toBe(baseline);
  await act(async () => jest.advanceTimersByTime(1));
  expect(statusCalls()).toBe(baseline + 1);
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports') || url.endsWith('/captures'))).toBe(false);
  view.unmount();
  await act(async () => jest.advanceTimersByTime(10000));
  expect(statusCalls()).toBe(baseline + 1);
});

test.each([2, 3])('automatic report priority %s participates in lap and safety arbitration', async priority => {
  jest.useFakeTimers();
  const fallback = global.fetch;
  const report = { priority, audio_base64: 'report-clip', note: { id: 7, reply: '상황 보고',
    context: { report_key: 'fuel_critical', snapshot: { run_id: 'test' } } } };
  global.fetch = jest.fn(async (url, ...args) => url.endsWith('/reports')
    ? { ok: true, json: async () => ({ pit_wall: {}, report }) } : fallback(url, ...args));
  const view = render(<LiveCoach apiBase="http://test" visible />);
  fireEvent.click(screen.getByRole('button', { name: '자동 보고 시작' }));
  await act(async () => jest.advanceTimersByTime(2000));
  const call = output.play.mock.calls.find(([audio]) => audio === 'report-clip');
  expect(call?.[2]).toEqual(expect.objectContaining({ priority: priority >= 3 ? 3 : 0, routineReport: priority < 3 }));
  act(() => call[2].onStatus('interrupted', 'preempted'));
  await act(async () => { await Promise.resolve(); });
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/reports/7/ack'))).toBe(false);
  await act(async () => jest.advanceTimersByTime(2000));
  const retry = output.play.mock.calls.filter(([audio]) => audio === 'report-clip');
  expect(retry).toHaveLength(2);
  act(() => retry[1][2].onStatus('completed', ''));
  await act(async () => { await Promise.resolve(); });
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/reports/7/ack'))).toHaveLength(1);
  view.unmount(); jest.useRealTimers();
});
