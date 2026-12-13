import { act, renderHook, waitFor } from '@testing-library/react';
import useSpotter from './useSpotter';

jest.mock('./lib/voiceLibrary', () => {
  const trackSelection = action => action();
  return { ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
    default: () => ({ revision: 0, trackSelection }) };
});
const originalFetch = global.fetch, originalSocket = global.WebSocket;
let sockets, audio;
const timing = seconds => ({ version: 1, basis: 'selected_audio_bytes', duration_s: seconds,
  part_seconds: [seconds], part_sha256: ['a'.repeat(64)] });
const candidate = { id: 'run:1', run_id: 'run', key: 'straight_brief', group: 'straight_brief', brief: true,
  serial: 1, priority: 1, engineer: 'spotter', text: 'synthetic', expires_in_ms: 4000 };
const frame = (radio = {}) => ({ type: 'spotter', active: true, occupied: false,
  raw_state: 1, state: 1, events: [], run_id: 'run', current_key: null,
  radio: { connected: true, run_id: 'run', events: [candidate], quiet: true, brief_quiet: true, workload_in_s: 4,
    corner_in_s: 4, source_age_s: 0, speech_hold_s: 0, traffic: { nearby: [] }, ...radio } });
const send = data => act(() => sockets[0].onmessage({ data: JSON.stringify(data) }));
const response = result => ({ ok: true, status: 200, json: async () => result });
beforeEach(() => {
  localStorage.clear(); sockets = [];
  global.fetch = jest.fn(async () => response({ voice: 'Fenrir', clips: { test: { audio_base64: 'test' } } }));
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_a, _m, o) => { o.onStatus('started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), volume: 1, muted: false, spotterRate: 1 };
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.restoreAllMocks(); });
async function start() {
  const view = renderHook(() => useSpotter('http://fixture', audio));
  await act(async () => view.result.current.toggle());
  return view;
}
const ready = seconds => ({ event: candidate, audio_base64: 'selected', audio_timing: timing(seconds) });

test.each([
  ['unknown duration', {}, undefined], ['whole clip too long', {}, timing(5)],
  ['stale source', { source_age_s: .6 }, timing(1)], ['next brake', { corner_in_s: 1 }, timing(1)],
  ['unknown window', { workload_in_s: null }, timing(1)], ['turning', { quiet: false, brief_quiet: true }, timing(1)],
  ['unknown source age', { source_age_s: null }, timing(1)], ['missing source age', { source_age_s: undefined }, timing(1)],
])('P9 holds %s after render', async (_name, radio, measured) => {
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: candidate, audio_base64: 'selected', audio_timing: measured }));
  send(frame(radio)); await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('P9 finishes a prepared short clip and rechecks brake/age before actual media start', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => response(ready(2)));
  send(frame()); await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  expect(options.rate).toBe(1);
  expect(options.valid()).toBe(true);
  send(frame({ workload_in_s: 2.4, corner_in_s: 2.4 }));
  expect(options.valid()).toBe(false);
  view.unmount();
});

test('P9 late render uses latest window and cannot restart an interrupted brief in an expired window', async () => {
  const view = await start(); let resolve;
  global.fetch = jest.fn(() => new Promise(done => { resolve = done; }));
  send(frame()); await waitFor(() => expect(resolve).toBeDefined());
  send(frame({ workload_in_s: 1 }));
  await act(async () => resolve(response(ready(2))));
  expect(audio.play).not.toHaveBeenCalled();
  global.fetch = jest.fn(async () => response(ready(2)));
  send(frame()); await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  act(() => options.onStatus('interrupted', 'higher_priority'));
  send(frame({ workload_in_s: 1 })); await act(async () => {});
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('P9 absolute selected speed is synchronized and frozen for the pending start', async () => {
  audio.spotterRate = 1.4;
  const view = await start();
  expect(global.fetch.mock.calls.some(([url, request]) => url.endsWith('/prepare')
    && JSON.parse(request.body).brief_playback.spotterRate === 1.4)).toBe(true);
  global.fetch = jest.fn(async () => response(ready(4)));
  send(frame()); await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  audio.spotterRate = 1;
  view.rerender();
  expect(global.fetch.mock.calls.some(([url, request]) => url.endsWith('/brief-playback')
    && JSON.parse(request.body).spotterRate === 1)).toBe(true);
  expect(options.rate).toBe(1.4);
  expect(options.valid()).toBe(true);
  view.unmount();
});
