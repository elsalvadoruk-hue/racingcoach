import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { GameContext } from './lib/gameContext';
import useSpotter from './useSpotter';

jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
  default: () => ({ revision: 0, trackSelection: action => action() }) }));

const original = { fetch: global.fetch, WebSocket: global.WebSocket };
let sockets, audio, record, health, activeGame;
const wrapper = ({ children }) => <GameContext.Provider value={{ selectedGame: activeGame, activeGame, liveGame: activeGame }}>{children}</GameContext.Provider>;
const live = (patch = {}) => ({ version: 1, connected: true, state: 'CONNECTED', link_state: 'DRIVING',
  sample_age_s: .02, game: activeGame, run_id: 'run', ...patch });
const frame = (active, patch = {}) => ({ type: 'spotter', active, occupied: false, raw_state: active ? 1 : null,
  state: active ? 1 : null, serial: 1, game: active ? activeGame : null, run_id: active ? 'run' : null,
  link_state: active ? 'DRIVING' : null, events: [],
  radio: { connected: active, run_id: active ? 'run' : null, events: [], quiet: true }, ...patch });
const send = (message, socket = sockets.at(-1)) => act(() => socket.onmessage({ data: JSON.stringify(message) }));
const advance = async milliseconds => {
  for (let elapsed = 0; elapsed < milliseconds; elapsed += 100) {
    await act(async () => { jest.advanceTimersByTime(Math.min(100, milliseconds - elapsed)); });
  }
};
const setup = async () => {
  const view = renderHook(() => useSpotter('http://test', audio, { recordDelivery: record }), { wrapper });
  await act(async () => view.result.current.toggle());
  send(frame(true));
  return view;
};

beforeEach(() => {
  jest.useFakeTimers(); localStorage.clear(); sockets = []; record = jest.fn(); activeGame = 'lmu';
  health = jest.fn(async () => ({ ok: true, status: 200, json: async () => live() }));
  global.fetch = jest.fn((url, options) => url.endsWith('/spotter/link-health') ? health(options)
    : Promise.resolve({ ok: true, json: async () => ({ clips: Object.fromEntries(
      ['test', 'left', 'unavailable'].map(key => [key, { audio_base64: key, text: key }])) }) }));
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 3; socket.onclose?.(); }) };
    sockets.push(socket); return socket;
  });
  audio = { play: jest.fn(async (_src, _mime, options) => { options?.onStatus?.('started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), muted: false, volume: 1 };
});
afterEach(() => { Object.assign(global, original); jest.useRealTimers(); });

test.each(['iracing','lmu'])('%s real source loss stays silent, expires old directions and resumes fresh calls', async game => {
  activeGame=game;
  health.mockResolvedValue({ok:true,status:200,json:async()=>live({connected:false,state:'WAITING',link_state:'DISCONNECTED',game:null,run_id:null})});
  const view=await setup();
  send(frame(true,{occupied:true,raw_state:2,state:2,serial:2,
    events:[{serial:2,key:'left',state:2,run_id:'run',expires_in_ms:600}]}));
  const oldValid=audio.play.mock.calls[0][2].valid;
  await advance(13000);
  expect(sockets.at(-1).readyState).toBe(1);
  expect(audio.play.mock.calls.map(call=>call[0])).toEqual(['left']);
  expect(oldValid()).toBe(false);
  expect(record).toHaveBeenCalledWith(expect.objectContaining({key:'unavailable',connection:expect.any(Object)}),
    'cancelled','connection_notice_suppressed');
  expect(view.result.current.enabled).toBe(true);
  send(frame(true,{occupied:true,raw_state:2,state:2,serial:3,
    events:[{serial:3,key:'left',state:2,run_id:'run',expires_in_ms:600}]}));
  expect(audio.play.mock.calls.map(call=>call[0])).toEqual(['left','left']);
  view.unmount();
});

test.each(['spotter','ready','radio'])('a removed notice from an older %s stream or cached clip cannot play', async type=>{
  const view=await setup();
  send(frame(true,{type:type==='radio'?'spotter':type,current_key:type==='ready'?'unavailable':null,
    ...(type==='radio'?{radio:{connected:true,run_id:'run',quiet:true,events:[{
      id:'old-notice',key:'unavailable',text:'unavailable',cached:true,audio_key:'unavailable',
      priority:3,engineer:'spotter',serial:2,run_id:'run',expires_in_ms:600}]}}:{}),
    serial:2,events:[{serial:2,key:'unavailable',state:1,run_id:'run',expires_in_ms:600}]}));
  await advance(100);
  expect(audio.play).not.toHaveBeenCalled();
  expect(view.result.current.view.last_text).not.toBe('unavailable');
  view.unmount();
});

test('fresh inactive frames also verify the healthy source and replace their inconsistent socket', async () => {
  const view = await setup(); const old = sockets[0];
  for (let i = 0; i < 38; i += 1) { send(frame(false), old); await advance(100); }
  expect(health).toHaveBeenCalledTimes(1);
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(2);
  expect(old.close).toHaveBeenCalledTimes(1);
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({
    trigger: 'inactive_frame', health_result: 'live', frame_age_ms: expect.any(Number) }) }), 'cancelled', 'source_still_live');
  // Source health alone cannot restore past side-by-side directions.
  expect(view.result.current.view.active).toBe(false);
  send(frame(true)); expect(view.result.current.view.active).toBe(true);
  view.unmount();
});

test('a late healthy source reply cannot resurrect stale overlap directions', async () => {
  let resolveHealth;
  health.mockImplementation(() => new Promise(resolve => { resolveHealth = resolve; }));
  const view = await setup();
  send(frame(true, { occupied: true, raw_state: 2, state: 2,
    events: [{ serial: 2, key: 'left', state: 2, run_id: 'run', expires_in_ms: 500 }] }));
  const valid = audio.play.mock.calls[0][2].valid;
  await advance(3700);
  expect(valid()).toBe(false);
  await act(async () => resolveHealth({ ok: true, status: 200, json: async () => live() }));
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  expect(view.result.current.view.active).toBe(false);
  view.unmount();
});

test('a timed-out health request records the outage trigger silently once', async () => {
  let signal;
  health.mockImplementation(options => { signal = options.signal; return new Promise(() => {}); });
  const view = await setup();
  await advance(4800);
  expect(signal.aborted).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({
    trigger: 'frame_timeout', health_result: 'timeout', health_elapsed_ms: 1000,
    frame_age_ms: expect.any(Number), socket_state: expect.any(Number) }) }), 'cancelled', 'connection_notice_suppressed');
  await advance(10000); expect(audio.play).not.toHaveBeenCalled();
  expect(record.mock.calls.filter(([, , reason])=>reason==='connection_notice_suppressed')).toHaveLength(1);
  view.unmount();
});

test('a stalled close handshake cannot hold recovery behind a timed-out HTTP health check', async () => {
  let signal;
  health.mockImplementation(options => { signal = options.signal; return new Promise(() => {}); });
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 2; }) };
    sockets.push(socket); return socket;
  });
  const view = await setup(); const old = sockets[0];
  await advance(4300);
  expect(sockets).toHaveLength(2);
  expect(old.close).toHaveBeenCalledTimes(1);
  send(frame(true));
  expect(signal.aborted).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
  expect(view.result.current.view.active).toBe(true);
  // The obsolete close event must not start another connection later.
  act(() => old.onclose());
  for (let i = 0; i < 20; i += 1) { send(frame(true)); await advance(100); }
  expect(sockets).toHaveLength(2);
  view.unmount();
});

test('failed replacement streams stay silent while bounded connection attempts continue', async () => {
  health.mockImplementation(() => new Promise(() => {}));
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 2; }) };
    sockets.push(socket); return socket;
  });
  const view = await setup(); await advance(12000);
  expect(sockets.length).toBeGreaterThanOrEqual(3);
  expect(sockets.length).toBeLessThanOrEqual(4);
  expect(audio.play).not.toHaveBeenCalled();
  expect(view.result.current.view.active).toBe(false);
  expect(sockets[0].close).toHaveBeenCalledTimes(1);
  view.unmount();
});

test.each([500, 800])('fresh replacement data arriving after %sms can beat the health deadline without another socket replacement', async delay => {
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 2; }) };
    sockets.push(socket);
    if (sockets.length === 2) setTimeout(() => socket.onmessage({ data: JSON.stringify(frame(true)) }), delay);
    return socket;
  });
  const view = await setup(); await advance(4000);
  expect(sockets).toHaveLength(2);
  expect(sockets[1].close).not.toHaveBeenCalled();
  expect(view.result.current.view.active).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('an older health reply cannot bypass the retry interval after a replacement socket errors', async () => {
  let reply;
  health.mockImplementation(() => new Promise(resolve => { reply = resolve; }));
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 2; }) };
    sockets.push(socket); return socket;
  });
  const view = await setup(); await advance(3800);
  expect(sockets).toHaveLength(2);
  act(() => sockets[1].onerror());
  await act(async () => reply({ ok: true, status: 200, json: async () => live() }));
  expect(sockets).toHaveLength(2);
  await advance(200); expect(sockets).toHaveLength(2);
  await advance(200); expect(sockets).toHaveLength(3);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('another games healthy source cannot hide the selected games silent outage diagnosis', async () => {
  health.mockResolvedValue({ ok: true, status: 200, json: async () => live({ game: 'iracing' }) });
  const view = await setup(); await advance(3900);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({
    health_result: 'wrong_game', health_game_matches: false }) }), 'cancelled', 'connection_notice_suppressed');
  view.unmount();
});

test('a newer source session cancels the old outage without borrowing its side warnings', async () => {
  health.mockResolvedValue({ ok: true, status: 200, json: async () => live({ run_id: 'new-run' }) });
  const view = await setup(); await advance(3900);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ run_id: 'run', connection: expect.objectContaining({
    health_result: 'live', health_run_matches: false }) }), 'cancelled', 'source_session_changed');
  expect(view.result.current.view.active).toBe(false);
  view.unmount();
});

test('a confirmed newer run cannot later revive the cancelled older runs loss notice', async () => {
  let checks = 0;
  health.mockImplementation(async () => ({ ok: true, status: 200, json: async () => ++checks === 1
    ? live({ run_id: 'new-run' }) : live({ connected: false, state: 'WAITING', link_state: 'DISCONNECTED',
      sample_age_s: null, game: null, run_id: null }) }));
  const view = await setup(); await advance(9000);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record.mock.calls.some(([, status, reason]) => status === 'cancelled' && reason === 'source_session_changed')).toBe(true);
  view.unmount();
});

test.each(['OFF_TRACK', 'REPLAY'].flatMap(link => [true, false].map(connected => [link, connected])))('an explicit other-game %s observation (connected=%s) cannot hide this games outage', async (link, connected) => {
  health.mockResolvedValue({ ok: true, status: 200, json: async () => live({ game: 'iracing', connected, link_state: link }) });
  const view = await setup(); await advance(3900);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({
    health_result: 'wrong_game', health_game_matches: false }) }), 'cancelled', 'connection_notice_suppressed');
  view.unmount();
});

test('time spent receiving a health reply counts toward source freshness', async () => {
  health.mockImplementation(() => new Promise(resolve => setTimeout(() => resolve({ ok: true, status: 200,
    json: async () => live({ sample_age_s: .4 }) }), 200)));
  const view = await setup(); await advance(4200);
  expect(audio.play).not.toHaveBeenCalled();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({
    health_result: 'source_unavailable', health_elapsed_ms: 200, health_sample_age_s: .4 }) }), 'cancelled', 'connection_notice_suppressed');
  view.unmount();
});

test.each([['http_error', () => ({ ok: false, status: 503 })],
  ['invalid_response', () => ({ ok: true, status: 200, json: async () => ({ version: 8 }) })],
  ['network_error', () => Promise.reject(Error('synthetic private error text'))]])('%s is retained as a bounded code without exception text', async (code, response) => {
  health.mockImplementation(response);
  const view = await setup(); await advance(3900);
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ connection: expect.objectContaining({ health_result: code }) }), 'cancelled', 'connection_notice_suppressed');
  expect(JSON.stringify(record.mock.calls)).not.toContain('synthetic private error text');
  view.unmount();
});
