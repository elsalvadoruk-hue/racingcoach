import { act, renderHook, waitFor } from '@testing-library/react';
import useSpotter from './useSpotter';

jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
  default: () => ({ revision: 0, trackSelection: action => action() }) }));

const previousFetch = global.fetch, previousSocket = global.WebSocket;
const lapTiming = { version: 1, basis: 'selected_audio_bytes', duration_s: 1,
  part_seconds: [1], part_sha256: ['a'.repeat(64)] };
let sockets, audio, manifest;
beforeEach(() => {
  localStorage.clear(); sockets = [];
  manifest = { voice: 'ko-KR-Chirp3-HD-Fenrir', clips: Object.fromEntries(['left','right','test'].map(key => [key,{ audio_base64: key, text: key }])) };
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => manifest }));
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_audio, _mime, options) => { options.onStatus('started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), muted: false, volume: 1 };
});
afterEach(() => { global.fetch = previousFetch; global.WebSocket = previousSocket; });

const event = (deferred = false) => ({ id: deferred ? 'run:deferred' : 'run:original',
  key: deferred ? 'lap_time_deferred' : 'lap_time', serial: deferred ? 2 : 1,
  run_id: 'run', engineer: 'spotter', priority: 1, text: 'lap', cached: false,
  expires_in_ms: 25000, lap_delivery_key: 'run:lap:3', deferred_lap: deferred });
const frame = (events, nearby = []) => ({ type: 'spotter', active: true, occupied: false,
  raw_state: 1, state: 1, events: [], run_id: 'run', current_key: null,
  radio: { connected: true, run_id: 'run', events, quiet: true, brief_quiet: true, workload_in_s: 8,
    lap_window: { safe: true, traffic: nearby.length ? 'BLOCKED' : 'CLEAR' }, traffic: { nearby } } });
const send = data => act(() => sockets[0].onmessage({ data: JSON.stringify(data) }));
async function start(options) {
  const view = renderHook(() => useSpotter('http://test', audio, options));
  await act(async () => view.result.current.toggle());
  return view;
}

test('a started original suppresses a deferred sibling even before server feedback arrives', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'lap', audio_timing: lapTiming }) }));
  send(frame([event()]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  send(frame([event(true)]));
  await act(async () => {});
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('deferred information still waits for close traffic to clear', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'lap', audio_timing: lapTiming }) }));
  send(frame([event(true)], [{ close: true }]));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  send(frame([event(true)]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  expect(audio.play.mock.calls[0][2].valid()).toBe(true);
  view.unmount();
});

test('an original with less than 250ms left cannot suppress the separate deferred opportunity',async()=>{
 const recordDelivery=jest.fn();
 const view=await start({recordDelivery});
 global.fetch=jest.fn(async()=>({ok:true,json:async()=>({event:{},audio_base64:'prepared-lap', audio_timing: lapTiming})}));
 send(frame([{...event(),immediate:true,expires_in_ms:100}]));
 await waitFor(()=>expect(recordDelivery).toHaveBeenCalledWith(expect.anything(),'expired','event_deadline_expired'));
 expect(global.fetch).not.toHaveBeenCalled();expect(audio.play).not.toHaveBeenCalled();
 send(frame([event(true)]));
 await waitFor(()=>expect(audio.play).toHaveBeenCalledTimes(1));
 expect(audio.play.mock.calls[0][0]).toBe('prepared-lap');
 view.unmount();
});

test('a deferred lap that starts also blocks a late original of that same lap',async()=>{
 const view=await start();
 global.fetch=jest.fn(async()=>({ok:true,json:async()=>({event:{},audio_base64:'prepared-lap', audio_timing: lapTiming})}));
 send(frame([event(true)]));
 await waitFor(()=>expect(audio.play).toHaveBeenCalledTimes(1));
 send(frame([event()]));
 await act(async()=>{});
 expect(audio.play).toHaveBeenCalledTimes(1);
 view.unmount();
});
