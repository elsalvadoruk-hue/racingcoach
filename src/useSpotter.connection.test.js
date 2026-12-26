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
      ['test', 'left', 'hazard_off_ahead', 'unavailable'].map(key => [key, { audio_base64: key, text: key }])) }) }));
  global.WebSocket = jest.fn(() => {
    const socket = { readyState: 1, close: jest.fn(() => { socket.readyState = 3; socket.onclose?.(); }) };
    sockets.push(socket); return socket;
  });
  audio = { play: jest.fn(async (_src, _mime, options) => { options?.onStatus?.('started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), muted: false, volume: 1 };
});
afterEach(() => { Object.assign(global, original); jest.useRealTimers(); });

test('a synchronous socket open failure stays silent and retries no faster than the normal interval', async () => {
  global.WebSocket.mockImplementationOnce(() => { throw new Error('local stream starting'); })
    .mockImplementationOnce(() => { throw new Error('still starting'); });
  const view = renderHook(() => useSpotter('http://test', audio, { recordDelivery: record }), { wrapper });
  await act(async () => view.result.current.toggle());
  expect(global.WebSocket).toHaveBeenCalledTimes(1);
  await advance(999);
  expect(global.WebSocket).toHaveBeenCalledTimes(1);
  await advance(1);
  await advance(999);
  expect(global.WebSocket).toHaveBeenCalledTimes(2);
  await advance(1);
  expect(global.WebSocket).toHaveBeenCalledTimes(3);
  expect(audio.play).not.toHaveBeenCalled();
  send(frame(true, { type: 'ready', occupied: true, raw_state: 2, state: 2, current_key: 'left' }));
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  view.unmount();
  await advance(3100);
  expect(global.WebSocket).toHaveBeenCalledTimes(3);
});

test('a synchronous socket close failure cannot prevent a silent recovery or revive the old socket', async () => {
  const view = await setup();
  const old = sockets[0];
  old.close.mockImplementation(() => { throw new Error('lost socket'); });
  act(() => old.onerror());
  expect(audio.play).not.toHaveBeenCalled();
  await advance(1000);
  expect(sockets).toHaveLength(2);
  const ready = frame(true, { type: 'ready', occupied: true, raw_state: 2, state: 2, current_key: 'left' });
  send(ready, old);
  expect(audio.play).not.toHaveBeenCalled();
  send(ready);
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  view.unmount();
});

test.each(['null', 'json', 'non-list', 'bad event', 'compact data'])(
  'a malformed %s frame withdraws old evidence and fresh explicit directions recover', async kind => {
    const view = await setup();
    const old = sockets[0];
    send(frame(true, { type: 'ready', occupied: true, raw_state: 2, state: 2, current_key: 'left' }));
    const first = audio.play.mock.calls[0][2].valid;
    expect(first()).toBe(true);
    if (kind === 'null') send(null, old);
    if (kind === 'json') act(() => old.onmessage({ data: '{' }));
    if (kind === 'non-list') send(frame(true, { events: {} }), old);
    if (kind === 'bad event') send(frame(true, { events: [null] }), old);
    if (kind === 'compact data') send(frame(true, { type: 'ready', compact: true, radio: { traffic: { rows: [null] } } }), old);
    expect(first()).toBe(false);
    expect(audio.play).toHaveBeenCalledTimes(1);
    await advance(1000);
    send(frame(true, { type: 'ready', occupied: true, raw_state: 2, state: 2, current_key: 'left' }));
    expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left', 'left']);
    view.unmount();
  });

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

test.each(['timeout', 'waiting'])('a first %s check cannot strand an inactive stream after the source recovers', async first => {
  if (first === 'timeout') health.mockImplementationOnce(() => new Promise(() => {}));
  else health.mockResolvedValueOnce({ ok: true, status: 200,
    json: async () => live({ connected: false, state: 'WAITING', game: null, run_id: null, link_state: 'DISCONNECTED' }) });
  const view = await setup();
  const old = sockets[0];
  for (let i = 0; i < 75; i += 1) { send(frame(false), old); await advance(100); }
  expect(health).toHaveBeenCalledTimes(2);
  expect(old.close).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(2);
  expect(view.result.current.view.active).toBe(false);
  send(frame(true), old);
  expect(view.result.current.view.active).toBe(false);
  expect(audio.play).not.toHaveBeenCalled();
  send(frame(true));
  expect(view.result.current.view.active).toBe(true);
  view.unmount();
});

test('a brief recovery rearms repair even when the diagnostic is still suppressed', async () => {
  health.mockRejectedValueOnce(new Error('offline'));
  const view = await setup();
  const old = sockets[0];
  for (let i = 0; i < 32; i += 1) { send(frame(false), old); await advance(100); }
  send(frame(true), old);
  await advance(100);
  for (let i = 0; i < 32; i += 1) { send(frame(false), old); await advance(100); }
  expect(health).toHaveBeenCalledTimes(2);
  expect(old.close).toHaveBeenCalledTimes(1);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('a long inactive stream backs off probes, reports loss once and stops on an explicit pause', async () => {
  health.mockRejectedValue(new Error('offline'));
  const view = await setup();
  for (let i = 0; i < 215; i += 1) { send(frame(false)); await advance(100); }
  // 3, 6 and 12 seconds. The next retry would be at 24 seconds.
  expect(health).toHaveBeenCalledTimes(3);
  expect(record.mock.calls.filter(([, , reason]) => reason === 'connection_notice_suppressed')).toHaveLength(1);
  for (let i = 0; i < 80; i += 1) { send(frame(false, { link_state: 'OFF_TRACK' })); await advance(100); }
  expect(health).toHaveBeenCalledTimes(3);
  expect(sockets).toHaveLength(1);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('a retry confirming live data cannot replace a new inactive socket twice within one second', async () => {
  health.mockImplementationOnce(() => new Promise(() => {}));
  const view = await setup();
  // Disconnect 200ms before the second health check. The first socket
  // is already past its cooldown, so its replacement opens immediately.
  for (let i = 0; i < 68; i += 1) { send(frame(false)); await advance(100); }
  act(() => sockets[0].onerror());
  expect(sockets).toHaveLength(2);
  send(frame(false));
  await advance(200);
  expect(health).toHaveBeenCalledTimes(2);
  await advance(799);
  expect(sockets).toHaveLength(2);
  await advance(201);
  expect(sockets).toHaveLength(3);
  expect(audio.play).not.toHaveBeenCalled();
  send(frame(true));
  expect(view.result.current.view.active).toBe(true);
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

test.each(['iracing','lmu'])('%s rejects a stale first ready direction and recovers on a fresh frame', async game => {
  activeGame = game;
  const view = await setup();
  const side = frame(true, { occupied: true, raw_state: 2, state: 2, serial: 2, current_key: 'left' });
  send({ ...side, type: 'ready', sent_at: (Date.now() - 900) / 1000 });
  expect(audio.play).not.toHaveBeenCalled();
  send({ ...side, type: 'ready', sent_at: Date.now() / 1000 });
  expect(audio.play).toHaveBeenCalledTimes(1);
  const valid = audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);
  send({ ...side, sent_at: (Date.now() - 650) / 1000 });
  expect(valid()).toBe(false);
  view.unmount();
});

test('a delayed first frame does not restart the full direction lifetime', async () => {
  const view = await setup();
  send(frame(true, { type: 'ready', occupied: true, raw_state: 2, state: 2, serial: 2,
    current_key: 'left', sent_at: (Date.now() - 400) / 1000 }));
  const valid = audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);
  await advance(210);
  expect(valid()).toBe(false);
  view.unmount();
});

const leftFrame = (patch = {}) => frame(true, { occupied: true, raw_state: 2, state: 2, serial: 2,
  current_key: 'left', sent_at: Date.now() / 1000, ...patch });
const leftEvent = { key: 'left', serial: 2, state: 2, run_id: 'run', expires_in_ms: 100 };

// Advance wall time without firing timers, as when a background tab is throttled.
const skipTimers = ms => jest.setSystemTime(Date.now() + ms);

test('a fresh overlap arriving before the first delayed timer recovers once on the same socket', async () => {
  const view = await setup();
  skipTimers(5000);
  send(leftFrame());
  send(leftFrame());
  await act(async () => {});
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  expect(sockets).toHaveLength(1);
  expect(health).not.toHaveBeenCalled();
  expect(view.result.current.view.active).toBe(true);
  view.unmount();
});

test('an inactive heartbeat after a hidden gap does not restart the grace period', async () => {
  const view = await setup();
  skipTimers(5000);
  send(frame(false));
  await act(async () => {});
  expect(health).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(2);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test.each(['close', 'stalled close'])('%s after a long connection does not require a timer tick', async mode => {
  const view = await setup();
  const old = sockets[0];
  skipTimers(5000);
  if (mode === 'close') act(() => old.onclose());
  else {
    old.close.mockImplementation(() => {});
    act(() => old.onerror());
  }
  expect(sockets).toHaveLength(2);
  act(() => old.onclose());
  act(() => sockets[1].onclose());
  await advance(999);
  expect(sockets).toHaveLength(2);
  await advance(1);
  expect(sockets).toHaveLength(3);
  view.unmount();
});

test('delayed messages can replace a stalled stream without a watchdog tick', async () => {
  const view = await setup();
  const old = sockets[0];
  skipTimers(3100);
  send(leftFrame({ sent_at: (Date.now() - 900) / 1000 }));
  expect(old.close).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(2);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('inactive messages drive checks, timeout and retry even with timers suspended', async () => {
  health.mockImplementationOnce(() => new Promise(() => {}));
  const view = await setup();
  const heartbeat = async ms => {
    skipTimers(ms);
    send(frame(false));
    await act(async () => {});
  };
  await heartbeat(0);
  await heartbeat(3000);
  expect(health).toHaveBeenCalledTimes(1);
  await heartbeat(1000);
  expect(health.mock.calls[0][0].signal.aborted).toBe(true);
  await heartbeat(2999);
  expect(health).toHaveBeenCalledTimes(1);
  await heartbeat(1);
  expect(health).toHaveBeenCalledTimes(2);
  expect(sockets).toHaveLength(2);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('the first watchdog tick after a long silence accounts for time already lost', async () => {
  const view = await setup();
  skipTimers(60000);
  await advance(100);
  expect(health).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(2);
  view.unmount();
});

test.each(['inactive ready', 'inactive after loss', 'old serial', 'removed notice'])(
  'a fresh confirmed overlap can recover through %s', async mode => {
    const view = await setup();
    await advance(700);
    if (mode.startsWith('inactive')) {
      send(frame(false, { type: mode === 'inactive ready' ? 'ready' : 'spotter' }));
      send(frame(false));
    }
    const events = mode === 'old serial' ? [{ ...leftEvent, serial: 1 }]
      : mode === 'removed notice' ? [{ ...leftEvent, key: 'unavailable' }] : [];
    send(leftFrame({ events }));
    expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
    send(leftFrame({ events }));
    expect(audio.play).toHaveBeenCalledTimes(1);
    view.unmount();
  });

test('an explicit expired event cannot borrow a new deadline from the same snapshot', async () => {
  const view = await setup();
  send(frame(false, { type: 'ready' }));
  send(leftFrame({ events: [{ ...leftEvent, expires_in_ms: 0 }] }));
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test.each([100, 500])('cached hazard with %sms remaining pays actual first-frame transit', async ttl => {
  const view = await setup();
  jest.setSystemTime(1000000);
  const hazard = { id: 'h1', run_id: 'run', key: 'hazard_off_ahead', cached: true, group: 'hazard',
    engineer: 'spotter', priority: 2, expires_in_ms: ttl };
  send(frame(true, { type: 'ready', sent_at: 999.6, radio: { connected: true, run_id: 'run', events: [hazard] } }));
  if (ttl === 100) expect(audio.play).not.toHaveBeenCalled();
  else {
    const options = audio.play.mock.calls[0][2];
    expect(options).toMatchObject({ safety: 'hazard', interrupt: true, startDeadline: 1000099 });
    expect(options.valid()).toBe(true);
    await advance(99);
    expect(options.valid()).toBe(false);
  }
  view.unmount();
});

test.each(['iracing', 'lmu'])('%s stale ready recovers once on explicit ordinary frame', async game => {
  activeGame = game;
  const view = await setup();
  send(leftFrame({ type: 'ready', sent_at: (Date.now() - 900) / 1000 }));
  expect(audio.play).not.toHaveBeenCalled();
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  await advance(100);
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test.each([null, 'left', 'clear_left'])('recovery never invents a side or clear from %s', async key => {
  const view = await setup();
  send(leftFrame({ type: 'ready', sent_at: (Date.now() - 900) / 1000 }));
  send(leftFrame({ current_key: key, raw_state: key === 'left' ? 1 : 2 }));
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test.each([null, -1, '1000', 1001])('invalid sender time %s cannot play or poison the next valid offset', async sent_at => {
  const view = await setup();
  jest.setSystemTime(1000000);
  send(leftFrame({ type: 'ready', sent_at }));
  expect(audio.play).not.toHaveBeenCalled();
  send(leftFrame({ events: [leftEvent] }));
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('a side start obeys remaining event lifetime even across newer frames', async () => {
  const view = await setup();
  jest.setSystemTime(1000000);
  send(leftFrame({ sent_at: 999.95, events: [leftEvent] }));
  const options = audio.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  await advance(49);
  expect(options.valid()).toBe(false);
  expect(options.startDeadline).toBe(1000049);
  send(leftFrame());
  expect(options.valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('an expired side retry needs a new explicit snapshot and receives its own deadline', async () => {
  const view = await setup();
  audio.play.mockResolvedValueOnce(false);
  send(leftFrame({ events: [leftEvent] }));
  const original = audio.play.mock.calls[0][2];
  await act(async () => {});
  await advance(300);
  send(leftFrame({ current_key: undefined }));
  expect(original.valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(2);
  const replacement = audio.play.mock.calls[1][2];
  expect(original.valid()).toBe(false);
  expect(replacement.valid()).toBe(true);
  expect(replacement.startDeadline).toBeLessThanOrEqual(Date.now() + 599);
  await advance(100);
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(2);
  view.unmount();
});

test('a later shorter hazard deadline also binds the original pending start', async () => {
  const view = await setup();
  const hazard = { id: 'h2', run_id: 'run', key: 'hazard_off_ahead', cached: true,
    group: 'hazard', engineer: 'spotter', priority: 2 };
  const update = ttl => send(frame(true, { sent_at: Date.now() / 1000, radio: {
    connected: true, run_id: 'run', events: [{ ...hazard, expires_in_ms: ttl }] } }));
  update(500);
  const original = audio.play.mock.calls[0][2];
  update(50);
  update(500);
  await advance(60);
  expect(original.valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test.each(['iracing', 'lmu'])('%s side recovery pays sample age and waits for explicit re-confirmation', async game => {
  activeGame = game;
  const view = await setup();
  jest.setSystemTime(1000000);
  const road = source_age_s => ({ run_id: 'run', connected: true, source_age_s, events: [] });
  send(leftFrame({ type: 'ready', sent_at: 999.2 }));
  send(leftFrame({ sent_at: 999.65, radio: road(.4) }));
  expect(audio.play).not.toHaveBeenCalled();
  send(leftFrame({ sent_at: 999.65, raw_state: 1, radio: road(.02) }));
  expect(audio.play).not.toHaveBeenCalled();
  send(leftFrame({ sent_at: 999.65, radio: road(.02) }));
  expect(audio.play).toHaveBeenCalledTimes(1);
  const options = audio.play.mock.calls[0][2];
  expect(options.startDeadline).toBe(1000229);
  expect(options.valid()).toBe(true);
  await advance(229);
  expect(options.valid()).toBe(false);
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test.each(['iracing', 'lmu'])('%s cannot loop a delivered recovery on aging heartbeats but a new event or real outage rearms it', async game => {
  activeGame = game;
  const view = await setup();
  const oldSample = () => ({ run_id: 'run', connected: true, source_age_s: .55, events: [] });
  send(leftFrame({ type: 'ready', radio: oldSample() }));
  expect(audio.play).toHaveBeenCalledTimes(1);
  const recovered = audio.play.mock.calls[0][2];
  audio.cancelPriority.mockClear();
  await advance(50);
  expect(recovered.valid()).toBe(false);
  expect(audio.cancelPriority).toHaveBeenCalledWith(3);
  for (let i = 0; i < 4; i += 1) {
    send(leftFrame({ radio: oldSample() }));
    await advance(60);
  }
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  send(leftFrame({ serial: 3, events: [{ ...leftEvent, serial: 3 }] }));
  expect(audio.play).toHaveBeenCalledTimes(2);
  await advance(700);
  send(leftFrame({ serial: 3 }));
  expect(audio.play).toHaveBeenCalledTimes(3);
  expect(recovered.valid()).toBe(false);
  view.unmount();
});

test('when a recovery never started it can still be replaced by an explicitly confirmed fresh direction', async () => {
  const view = await setup();
  audio.play.mockResolvedValueOnce(false);
  send(leftFrame({ type: 'ready', radio: { run_id: 'run', connected: true, source_age_s: .3, events: [] } }));
  const failed = audio.play.mock.calls[0][2];
  await advance(300);
  send(leftFrame({ current_key: undefined }));
  expect(failed.valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(2);
  expect(audio.play.mock.calls[1][2].valid()).toBe(true);
  view.unmount();
});

test('a transient raw mismatch on the first fresh frame can recover without a new serial', async () => {
  const view = await setup();
  send(leftFrame({ type: 'ready', sent_at: (Date.now() - 900) / 1000 }));
  send(leftFrame({ raw_state: 1 }));
  expect(audio.play).not.toHaveBeenCalled();
  send(leftFrame());
  send(leftFrame());
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});
