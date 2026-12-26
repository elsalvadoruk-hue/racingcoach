import React from 'react';
import { GameContext } from './lib/gameContext';
import { createClassApproaches } from './lib/classApproaches';
import { act, renderHook, waitFor } from '@testing-library/react';
import useSpotter from './useSpotter';
// Radio timing tests isolate the independently tested installation-list request.
jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'), __esModule: true, default: () => ({ revision: 0, trackSelection: action => action() }) }));
import useAudioOutput from './useAudioOutput';
import { playBeep } from './drillBeeps';

jest.mock('./drillBeeps', () => ({ ...jest.requireActual('./drillBeeps'), playBeep: jest.fn() }));

// Independent test pages use distinct API identities; production lanes never reset.
let fixtureSerial = 0, fixtureApi;
const originalFetch = global.fetch, originalSocket = global.WebSocket;
let sockets, audio, manifest;
const lapTiming = { version: 1, basis: 'selected_audio_bytes', duration_s: 1,
  part_seconds: [1], part_sha256: ['a'.repeat(64)] };
beforeEach(() => {
  fixtureApi = `http://test-${++fixtureSerial}`;
  localStorage.clear();
  sockets = [];
  manifest = { voice: 'ko-KR-Chirp3-HD-Fenrir', clips: Object.fromEntries(['left', 'right', 'clear_left', 'unavailable', 'test'].map((key) => [key, { audio_base64: key, text: key }])) };
  manifest.clips.test.audio_timing = lapTiming;
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => manifest }));
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_encoded, _mime, options) => { options?.onStatus?.('started'); return true; }), setPriorityGate: jest.fn(), cancelPriority: jest.fn(), muted: false, volume: 1 };
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.useRealTimers(); });
const frame = (raw, key = null, extra = {}) => ({ type: 'spotter', active: true, occupied: raw !== 1,
  state: raw, raw_state: raw, run_id: 'run', serial: 1,
  events: key ? [{ serial: 1, key, state: raw, run_id: 'run', expires_in_ms: 500 }] : [], ...extra });
const send = (socket, message) => act(() => socket.onmessage({ data: JSON.stringify(message) }));
const enable = async (result) => act(async () => result.current.toggle());

test('prepared audio is prefetched during other playback and reuses cache only after the live window opens',async()=>{
  audio.audioBusy=jest.fn(()=>true);
  const {result,unmount}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);
  const event=radioEvent('straight_brief');
  global.fetch=jest.fn(async()=>({ok:true,json:async()=>({event:{},audio_base64:'prefetched',audio_timing:lapTiming})}));
  await act(async()=>send(sockets[0],radioFrame([event])));
  expect(global.fetch.mock.calls[0][0]).toContain('/render?prepared=1');
  expect(audio.play).not.toHaveBeenCalled();
  audio.audioBusy.mockReturnValue(false);
  await act(async()=>send(sockets[0],radioFrame([event])));
  await waitFor(()=>expect(audio.play).toHaveBeenCalledWith('prefetched','audio/mpeg',expect.any(Object)));
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/render'))).toHaveLength(1);
  unmount();
});

test('a prepared-only cache miss backs off instead of polling the render route on every frame',async()=>{
  audio.audioBusy=jest.fn(()=>true);
  const {result,unmount}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);
  const event=radioEvent('straight_brief');
  global.fetch=jest.fn(async()=>({ok:true,json:async()=>({busy:true,prepared_unavailable:true})}));
  await act(async()=>send(sockets[0],radioFrame([event])));
  await act(async()=>send(sockets[0],radioFrame([event])));
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/render'))).toHaveLength(1);
  expect(audio.play).not.toHaveBeenCalled();
  unmount();
});

test.each(['banter', 'oval'])('%s candidates are observed once without audio, render or radio acknowledgement', async (kind) => {
  const recordDelivery = jest.fn();
  const method = kind === 'oval' ? 'observeOval' : 'observeBanter';
  recordDelivery[method] = jest.fn();
  audio.audioBusy = () => false;
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const message = frame(1, null, { radio: { run_id: 'run', session_time: 20, events: [] },
    [kind === 'oval' ? 'oval_shadow' : 'banter_shadow']: [{ run_id: 'run', candidate_id: 'one', session_time: 19 }, { run_id: 'old', candidate_id: 'old' }] });
  send(sockets[0], message);
  send(sockets[0], message);
  expect(recordDelivery[method]).toHaveBeenCalledTimes(1);
  expect(recordDelivery[method]).toHaveBeenCalledWith(expect.objectContaining({ candidate_id: 'one', session_time: 20, pending_audio: false }));
  expect(recordDelivery).not.toHaveBeenCalled();
  expect(audio.play).not.toHaveBeenCalled();
  expect(fetch.mock.calls.filter(([url]) => url.includes('/render') || url.includes('/ack'))).toHaveLength(0);
});

test('routine radio path observations retain the backend version', async () => {
  const recordDelivery = jest.fn();
  recordDelivery.observePath = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([], true, { backend_version: '2.8.0' }));
  expect(recordDelivery.observePath).toHaveBeenCalledWith(expect.objectContaining({ backend_version: '2.8.0' }), 'no_candidate');
});

test('an optional shadow observer failure leaves overlap warnings working', async () => {
  const recordDelivery = jest.fn();
  recordDelivery.observeBanter = () => { throw Error('synthetic'); };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], frame(2, 'left', { radio: { run_id: 'run', session_time: 20, events: [] },
    banter_shadow: [{ run_id: 'run', candidate_id: 'one', session_time: 19 }] }));
  expect(audio.play).toHaveBeenCalledWith('left', 'audio/mpeg', expect.any(Object));
});

test.each([true, false])('oval overlap uses optional cached audio when present=%s and logs the actual fallback', async (available) => {
  const recordDelivery = jest.fn();
  if (available) manifest.clips.oval_inside = { text: '안쪽 차량.', audio_base64: 'inside-audio' };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], frame(2, null, { profile: 'ASPHALT_OVAL', current_audio_key: 'oval_inside',
    events: [{ serial: 1, key: 'left', audio_key: 'oval_inside', text: '안쪽 차량.', state: 2, run_id: 'run', expires_in_ms: 500 }] }));
  expect(audio.play).toHaveBeenCalledWith(available ? 'inside-audio' : 'left', 'audio/mpeg', expect.objectContaining({ priority: 3 }));
  expect(result.current.view.last_text).toBe(available ? '안쪽 차량.' : 'left');
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ key: 'left', text: available ? '안쪽 차량.' : 'left' }), 'started', '');
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(1);
});

test('oval ready reconnect uses the current side clip and a profile change invalidates it', async () => {
  manifest.clips.oval_outside = { text: '바깥쪽 차량.', audio_base64: 'outside-audio' };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, null, { type: 'ready', profile: 'ASPHALT_OVAL', current_key: 'left', current_audio_key: 'oval_outside' }));
  expect(audio.play).toHaveBeenCalledWith('outside-audio', 'audio/mpeg', expect.any(Object));
  const valid = audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);
  send(sockets[0], frame(2, null, { profile: 'ROAD', current_key: 'left' }));
  expect(valid()).toBe(false); expect(audio.cancelPriority).toHaveBeenCalledWith(3);
});

test('an oval raw clear candidate keeps the confirmed overlap audio until confirmation', async () => {
  manifest.clips.oval_inside = { text: '안쪽 차량.', audio_base64: 'inside-audio' };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, null, { type: 'ready', profile: 'ASPHALT_OVAL', current_key: 'left', current_audio_key: 'oval_inside' }));
  const valid = audio.play.mock.calls[0][2].valid, calls = audio.cancelPriority.mock.calls.length;
  send(sockets[0], frame(1, null, { profile: 'ASPHALT_OVAL', state: 2, occupied: true, current_audio_key: null }));
  expect(valid()).toBe(true); expect(audio.cancelPriority).toHaveBeenCalledTimes(calls);
});

test('editing LMU preserves iRacing settings and resends the connected game on transition', async () => {
  localStorage.setItem('iracing.spotter.settings', JSON.stringify({ repeat_seconds: 5 }));
  let context = { selectedGame: 'lmu', activeGame: 'iracing', liveGame: 'iracing' };
  const wrapper = ({ children }) => <GameContext.Provider value={context}>{children}</GameContext.Provider>;
  const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio), { wrapper });
  expect(result.current.settings.repeat_seconds).toBe(5);
  await act(async () => result.current.changeSettings({ repeat_seconds: 2 }));
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(0);
  expect(JSON.parse(global.fetch.mock.calls[0][1].body).repeat_seconds).toBe(5);
  expect(JSON.parse(localStorage.getItem('iracing.spotter.settings.lmu')).repeat_seconds).toBe(2);
  expect(JSON.parse(localStorage.getItem('iracing.spotter.settings')).repeat_seconds).toBe(5);
  await enable(result);
  expect(JSON.parse(global.fetch.mock.calls[0][1].body).repeat_seconds).toBe(5);
  const oldSocket = sockets[0];
  context = { ...context, activeGame: 'lmu', liveGame: 'lmu' };
  rerender();
  await waitFor(() => expect(sockets).toHaveLength(2));
  const put = global.fetch.mock.calls.filter(([, options]) => options.method === 'PUT');
  expect(put).toHaveLength(2); // Initial explicit reconciliation, then the new game.
  expect(JSON.parse(put[1][1].body).repeat_seconds).toBe(2);
  expect(oldSocket.close).toHaveBeenCalled();
  send(sockets[1], frame(2, 'left'));
  expect(audio.play).toHaveBeenCalledWith('left', 'audio/mpeg', expect.any(Object));
  context = { ...context, selectedGame: 'iracing' }; rerender();
  expect(result.current.settings.repeat_seconds).toBe(5);
});

test('only explicit enable prepares clips and starts a dedicated websocket without a microphone', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(0);
  expect(sockets).toHaveLength(0);
  await enable(result);
  expect(global.fetch).toHaveBeenCalledWith(`${fixtureApi}/api/live-coach/spotter/prepare`, expect.objectContaining({ method: 'POST',
    body: JSON.stringify({ ...result.current.settings, voice_packs: {}, custom_pack: null, brief_playback: { rate: 1.3, spotterRate: 1.15, pitwallRate: 1.15 } }) }));
  expect(global.WebSocket).toHaveBeenCalledWith(`${fixtureApi.replace('http:', 'ws:')}/api/live-coach/spotter/events?compact=1`);
  expect(result.current.voice).toBe('Fenrir');
  send(sockets[0], frame(2, 'left'));
  expect(audio.setPriorityGate).toHaveBeenCalledWith(true);
  expect(audio.play).toHaveBeenCalledWith('left', 'audio/mpeg', expect.objectContaining({ priority: 3, channel: 'spotter' }));
  const valid = audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);
  send(sockets[0], frame(3, 'right', { serial: 2, events: [{ serial: 2, key: 'right', state: 3, run_id: 'run', expires_in_ms: 500 }] }));
  expect(valid()).toBe(false);
  expect(result.current.view.last_text).toBe('right');
});

test('disabling overlap retains the visual picture and releases the priority gate without replaying a suppressed serial', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await act(async () => result.current.changeSettings({ alerts: { ...result.current.settings.alerts, overlap: false } }));
  send(sockets[0], frame(2, 'left'));
  expect(result.current.view.raw_state).toBe(2);
  expect(audio.play).not.toHaveBeenCalled();
  expect(audio.setPriorityGate).toHaveBeenLastCalledWith(false);
  await act(async () => result.current.changeSettings({ alerts: { ...result.current.settings.alerts, overlap: true } }));
  send(sockets[0], frame(2, 'left'));
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(1);
});

test('a setting change rejects in-flight multipart audio even after the switch is enabled again', async () => {
  let wallAlerts = { battle: true }, finish;
  const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio, { wallAlerts }));
  await enable(result);
  global.fetch.mockImplementation(async (url) => url.endsWith('/render') ? new Promise(resolve => { finish = resolve; }) : { ok: true, json: async () => ({}) });
  const event = { id: 'run:10', key: 'lap_time', engineer: 'spotter', priority: 2, serial: 10, run_id: 'run', expires_in_ms: 10000,
    alert_categories: ['spotter.lap_time', 'pitwall.battle'] };
  send(sockets[0], frame(1, null, { radio: { connected: true, run_id: 'run', quiet: true, events: [event] } }));
  expect(finish).toBeDefined();
  wallAlerts = { battle: false }; rerender();
  wallAlerts = { battle: true }; rerender();
  await act(async () => finish({ ok: true, json: async () => ({ event, audio_parts: ['lap-audio', 'pace-audio'] }) }));
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(1);
});

test('spotter-owned results remain selectable when pitwall is stopped, regardless of the speaking role', async () => {
  const wallAlerts = { battle: true };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { specialists: false, wallAlerts }));
  await enable(result);
  const event = { id:'run:11', key:'race_result', engineer:'race', priority:2, serial:11, run_id:'run', expires_in_ms:10000,
    alert_categories:['spotter.result'] };
  global.fetch.mockImplementation(async () => ({ok:true,json:async()=>({event,audio_base64:'result-audio'})}));
  await act(async () => send(sockets[0], frame(1,null,{radio:{connected:true,run_id:'run',quiet:true,events:[event]}})));
  expect(audio.play).toHaveBeenCalledWith('result-audio','audio/mpeg',expect.any(Object));
});

test.each(['basic','short','custom','prepared-default'])('finish uses the prepared %s spotter clip and keeps the measured rank visible', async mode => {
  const recordDelivery=jest.fn();
  manifest.clips.finish={audio_base64:`finish-${mode}`,text:'체커드 플래그. 경기 종료 표시 확인.'};
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio,{recordDelivery}));
  await enable(result);
  const event={id:'run:finish',key:'race_result',audio_key:'finish',cached:true,prepared_only:true,
    variant:0,engineer:'spotter',priority:2,serial:1,run_id:'run',expires_in_ms:10000,
    text:'완주했습니다. 현재 클래스 5위 (잠정).',spoken_text:manifest.clips.finish.text,
    alert_categories:['spotter.result']};
  await act(async()=>send(sockets[0],frame(1,null,{radio:{connected:true,run_id:'run',quiet:true,events:[event]}})));
  expect(audio.play).toHaveBeenCalledWith(`finish-${mode}`,'audio/mpeg',expect.any(Object));
  expect(fetch.mock.calls.filter(([url])=>url.endsWith('/render'))).toHaveLength(0);
  expect(result.current.view.last_text).toBe(event.text);
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({key:'race_result',text:manifest.clips.finish.text}),'started','');
  const options=audio.play.mock.calls.at(-1)[2];
  await act(async()=>options.onStatus('completed',''));
  expect(fetch.mock.calls.filter(([url])=>url.endsWith('/ack'))).toHaveLength(1);
});

test('spotter warms the selected pit-entry variants and plays the current event take', async () => {
  const first = { audio_base64: 'pit-first', text: '피트 진입.' };
  const second = { audio_base64: 'pit-second', text: '피트로드입니다.' };
  manifest.clips.pit_enter = { variants: [first, second] };
  audio.preparePitEntry = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  expect(audio.preparePitEntry).toHaveBeenCalledWith(['pit-first', 'pit-second']);
  const event = { id: 'run:pit', key: 'pit_enter', cached: true, variant: 1, engineer: 'spotter', priority: 2,
    serial: 1, run_id: 'run', expires_in_ms: 5000, text: second.text };
  await act(async () => send(sockets[0], frame(1, null, { radio: { connected: true, run_id: 'run', quiet: true, events: [event] } })));
  expect(audio.play).toHaveBeenCalledWith('pit-second', 'audio/mpeg', expect.objectContaining({ pitEntry: true, priority: 2 }));
  await enable(result);
  expect(audio.preparePitEntry).toHaveBeenLastCalledWith();
});

test.each(['overlap','finish'])('missing prepared %s audio can recover on the next explicit start without rendering',async missing=>{
  const recordDelivery=jest.fn();
  delete manifest.clips.right;
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio,{recordDelivery}));
  await enable(result);
  const event={id:'run:finish',key:'race_result',audio_key:'finish',cached:true,prepared_only:true,
    variant:0,engineer:'spotter',priority:2,serial:1,run_id:'run',expires_in_ms:10000,
    text:'완주했습니다. 현재 클래스 5위 (잠정).',alert_categories:['spotter.result']};
  await act(async()=>send(sockets[0],missing==='overlap'?frame(3,'right'):
    frame(1,null,{radio:{connected:true,run_id:'run',quiet:true,events:[event]}})));
  expect(result.current.error).toContain('스포터');
  expect(recordDelivery.mock.calls.some(([,status,reason])=>status==='failed'&&reason==='missing_clip')).toBe(true);
  expect(fetch.mock.calls.filter(([url])=>url.endsWith('/render'))).toHaveLength(0);
  expect(audio.play).not.toHaveBeenCalled();
  manifest.clips.right={audio_base64:'repaired-right',text:'오른쪽.'};
  manifest.clips.finish={audio_base64:'repaired-finish',text:'체커드 플래그.'};
  await act(async()=>result.current.toggle());
  await enable(result);
  expect(fetch.mock.calls.filter(([url])=>url.endsWith('/prepare'))).toHaveLength(2);
  expect(result.current.error).toBe('');
  await act(async()=>send(sockets.at(-1),missing==='overlap'?frame(3,'right'):
    frame(1,null,{radio:{connected:true,run_id:'run',quiet:true,events:[event]}})));
  expect(audio.play).toHaveBeenLastCalledWith(`repaired-${missing==='overlap'?'right':'finish'}`,'audio/mpeg',expect.any(Object));
});

test('stale, mismatched and duplicate events cannot replay old directions', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  send(sockets[0], frame(2, 'left'));
  expect(audio.play).toHaveBeenCalledTimes(1);
  send(sockets[0], frame(3, null, { serial: 2, events: [{ serial: 2, key: 'left', state: 2, run_id: 'run', expires_in_ms: 500 }] }));
  send(sockets[0], frame(2, null, { serial: 3, events: [{ serial: 3, key: 'left', state: 2, run_id: 'run', expires_in_ms: 0 }] }));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('mute suppresses audio but preserves visual spotting and normal audio priority gate', async () => {
  audio.muted = true;
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  expect(result.current.view.last_text).toBe('left');
  expect(audio.play).not.toHaveBeenCalled();
  expect(audio.setPriorityGate).toHaveBeenCalledWith(true);
});

test('a short socket loss stays silent and reconnect starts with the current direction', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  act(() => sockets[0].onclose());
  expect(result.current.view.active).toBe(false);
  expect(audio.play.mock.calls.map((call) => call[0])).toEqual(['left']);
  act(() => jest.advanceTimersByTime(1000));
  expect(sockets).toHaveLength(2);
  send(sockets[1], frame(3, null, { type: 'ready', current_key: 'right', serial: 10 }));
  expect(audio.play.mock.calls.at(-1)[0]).toBe('right');
  send(sockets[1], frame(null, null, { active: false, occupied: false, serial: 10 }));
  const cancellations = audio.cancelPriority.mock.calls.length;
  send(sockets[1], frame(null, null, { active: false, occupied: false, serial: 10 }));
  expect(audio.cancelPriority).toHaveBeenCalledTimes(cancellations);
});

test.each([[2, 'left'], [1, 'clear_left']])('direction %s stops at 600ms between watchdog ticks', async (state, key) => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  act(() => jest.advanceTimersByTime(37));
  await act(async () => send(sockets[0], frame(state, key)));
  expect(audio.play).toHaveBeenCalledTimes(1);
  audio.cancelPriority.mockClear();
  act(() => jest.advanceTimersByTime(599));
  expect(audio.cancelPriority).not.toHaveBeenCalled();
  act(() => jest.advanceTimersByTime(1));
  expect(audio.cancelPriority.mock.calls).toEqual([[3]]);
  expect(sockets[0].close).not.toHaveBeenCalled();
  await act(async () => send(sockets[0], frame(state, null, { current_key: key })));
  expect(audio.play.mock.calls.map(c => c[0])).toEqual(state === 2 ? [key, key] : [key]);
});

test('continuing frames move the side cutoff, debiting source age and local delivery delay', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await act(async () => send(sockets[0], frame(2, 'left')));
  audio.cancelPriority.mockClear();
  act(() => jest.advanceTimersByTime(410));
  send(sockets[0], frame(2, null, { sent_at: (Date.now() - 29) / 1000,
    radio: { run_id: 'run', source_age_s: .12, events: [] } }));
  act(() => jest.advanceTimersByTime(449));
  expect(audio.cancelPriority).not.toHaveBeenCalled();
  act(() => jest.advanceTimersByTime(1));
  expect(audio.cancelPriority.mock.calls).toEqual([[3]]);
  expect(result.current.view.active).toBe(true);
  await act(async () => send(sockets[0], frame(2, null, { current_key: 'left' })));
  expect(audio.play).toHaveBeenCalledTimes(2);
});

test('older samples shorten the current cutoff and stale heartbeats cannot revive a side', async () => {
  jest.useFakeTimers();
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await act(async () => send(sockets[0], frame(3, 'right')));
  const aged = source_age_s => frame(3, null, { current_key: 'right', radio: { run_id: 'run', source_age_s } });
  audio.cancelPriority.mockClear();
  act(() => jest.advanceTimersByTime(50));
  send(sockets[0], aged(.51));
  act(() => jest.advanceTimersByTime(89));
  expect(audio.cancelPriority).not.toHaveBeenCalled();
  act(() => jest.advanceTimersByTime(1));
  expect(audio.cancelPriority.mock.calls).toEqual([[3]]);
  for (const age of [.6, 2, null, -1]) send(sockets[0], aged(age));
  expect(audio.play).toHaveBeenCalledTimes(1);
  await act(async () => send(sockets[0], aged(0)));
  expect(audio.play).toHaveBeenCalledTimes(2);
  unmount();
  audio.cancelPriority.mockClear();
  act(() => jest.advanceTimersByTime(1000));
  expect(audio.cancelPriority).not.toHaveBeenCalled();
});

test('a queued fresh frame arriving before a throttled timer retires the previous direction first', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await act(async () => send(sockets[0], frame(2, 'left', { radio: { run_id: 'run', source_age_s: .35 } })));
  audio.cancelPriority.mockClear();
  jest.setSystemTime(Date.now() + 250);
  await act(async () => send(sockets[0], frame(2, null, { current_key: 'left' })));
  expect(audio.cancelPriority.mock.calls).toEqual([[3]]);
  expect(audio.play).toHaveBeenCalledTimes(2);
  expect(audio.cancelPriority.mock.invocationCallOrder[0]).toBeLessThan(audio.play.mock.invocationCallOrder[1]);
});

test('a brief frame gap cancels stale directions and recovers on the same socket', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  const valid = audio.play.mock.calls[0][2].valid;
  act(() => jest.advanceTimersByTime(700));
  expect(valid()).toBe(false);
  expect(result.current.view.active).toBe(false);
  expect(sockets[0].close).not.toHaveBeenCalled();
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  send(sockets[0], frame(3, 'right', { serial: 2,
    events: [{ serial: 2, key: 'right', state: 3, run_id: 'run', expires_in_ms: 500 }] }));
  expect(result.current.view.active).toBe(true);
  expect(valid()).toBe(false);
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left', 'right']);
  expect(sockets).toHaveLength(1);
});

test('repeated short frame gaps do not announce a stopped spotter', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  for (let i = 0; i < 8; i += 1) {
    send(sockets[0], radioFrame([]));
    act(() => jest.advanceTimersByTime(900));
    expect(result.current.view.active).toBe(false);
  }
  send(sockets[0], radioFrame([]));
  expect(sockets[0].close).not.toHaveBeenCalled();
  expect(result.current.view.active).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
});

test('a stale socket cannot announce stopped guidance when the source health is still live', async () => {
  jest.useFakeTimers();
  const fallback=global.fetch;
  global.fetch=jest.fn(async (url,...args)=>url.endsWith('/spotter/link-health')
    ?{ok:true,json:async()=>({version:1,connected:true,state:'CONNECTED',link_state:'DRIVING',sample_age_s:.02,game:'iracing',run_id:'run'})}
    :fallback(url,...args));
  const recordDelivery=jest.fn();
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio,{recordDelivery}));
  await enable(result);
  send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(4000));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/spotter/link-health'))).toHaveLength(1);
  expect(audio.play).not.toHaveBeenCalled();
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({key:'unavailable'}),'cancelled','source_still_live');
  expect(result.current.view.active).toBe(false);
  expect(sockets[0].close).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(2);
  act(()=>sockets[0].onclose());
  await act(async()=>jest.advanceTimersByTime(1000));
  send(sockets[1],radioFrame([]));
  expect(result.current.view.active).toBe(true);
});

test('recovery before source verification completes cannot play a late loss notice',async()=>{
  jest.useFakeTimers();let finishHealth;
  const fallback=global.fetch;
  global.fetch=jest.fn((url,...args)=>url.endsWith('/spotter/link-health')
    ?new Promise(resolve=>{finishHealth=()=>resolve({ok:true,json:async()=>({version:1,connected:false,state:'WAITING'})});})
    :fallback(url,...args));
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);send(sockets[0],radioFrame([]));
  sockets[0].close.mockImplementation(()=>sockets[0].onclose());
  await act(async()=>jest.advanceTimersByTime(3700));
  expect(typeof finishHealth).toBe('function');
  await act(async()=>jest.advanceTimersByTime(400));
  send(sockets[1],radioFrame([]));
  await act(async()=>finishHealth());
  expect(audio.play).not.toHaveBeenCalled();
});

test('a source verification request is bounded and cancelled on unmount',async()=>{
  jest.useFakeTimers();let signal;
  const fallback=global.fetch;
  global.fetch=jest.fn((url,options,...args)=>url.endsWith('/spotter/link-health')
    ?(signal=options.signal,new Promise(()=>{})):fallback(url,options,...args));
  const view=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(view.result);send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(3700));
  expect(signal?.aborted).toBe(false);
  view.unmount();expect(signal.aborted).toBe(true);
  await act(async()=>jest.advanceTimersByTime(5000));
  expect(audio.play).not.toHaveBeenCalled();
});

test('repeated minute-scale socket stalls stay silent while fresh source health is verified',async()=>{
  jest.useFakeTimers();
  const fallback=global.fetch,recordDelivery=jest.fn();
  global.fetch=jest.fn(async(url,...args)=>url.endsWith('/spotter/link-health')
    ?{ok:true,json:async()=>({version:1,connected:true,state:'CONNECTED',link_state:'DRIVING',sample_age_s:.02,game:'iracing',run_id:'run'})}
    :fallback(url,...args));
  global.WebSocket=jest.fn(()=>{
    const socket={close:jest.fn(()=>socket.onclose?.())};sockets.push(socket);return socket;
  });
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio,{recordDelivery}));
  await enable(result);
  for(let cycle=0;cycle<3;cycle+=1){
    for(let sample=0;sample<126;sample+=1){
      send(sockets.at(-1),radioFrame([]));
      act(()=>jest.advanceTimersByTime(500));
    }
    // Advance at event-loop boundaries so fetch microtasks run between timers.
    for(let tick=0;tick<42;tick+=1)await act(async()=>jest.advanceTimersByTime(100));
    expect(audio.play).not.toHaveBeenCalled();
    send(sockets.at(-1),radioFrame([]));
    expect(result.current.view.active).toBe(true);
  }
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/spotter/link-health'))).toHaveLength(3);
  expect(recordDelivery.mock.calls.filter(([,status,reason])=>status==='cancelled' && reason==='source_still_live')).toHaveLength(3);
});

test('an unresponsive source-health read aborts and stays silent',async()=>{
  jest.useFakeTimers();let signal;
  const fallback=global.fetch;
  global.fetch=jest.fn((url,options,...args)=>url.endsWith('/spotter/link-health')
    ?(signal=options.signal,new Promise(()=>{})):fallback(url,options,...args));
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(3700));
  expect(audio.play).not.toHaveBeenCalled();expect(signal.aborted).toBe(false);
  await act(async()=>jest.advanceTimersByTime(1100));
  expect(signal.aborted).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
  await act(async()=>jest.advanceTimersByTime(10000));
  expect(audio.play).not.toHaveBeenCalled();
});

test('fresh explicit pause from source health cancels the pending loss notice',async()=>{
  jest.useFakeTimers();
  const fallback=global.fetch,recordDelivery=jest.fn();
  global.fetch=jest.fn(async(url,...args)=>url.endsWith('/spotter/link-health')
    ?{ok:true,json:async()=>({version:1,connected:false,state:'WAITING',link_state:'OFF_TRACK',sample_age_s:null})}
    :fallback(url,...args));
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio,{recordDelivery}));
  await enable(result);send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(4000));
  expect(audio.play).not.toHaveBeenCalled();
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({key:'unavailable'}),'cancelled','source_paused');
});

test('a healthy source observation expires if transport never recovers and a later source check fails',async()=>{
  jest.useFakeTimers();let checks=0;
  const fallback=global.fetch;
  global.fetch=jest.fn(async(url,...args)=>url.endsWith('/spotter/link-health')
    ?{ok:true,json:async()=>++checks===1
      ?{version:1,connected:true,state:'CONNECTED',link_state:'DRIVING',sample_age_s:.02,game:'iracing',run_id:'run'}
      :{version:1,connected:false,state:'WAITING',link_state:'DISCONNECTED',sample_age_s:null}}
    :fallback(url,...args));
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(3700));
  expect(checks).toBe(1);expect(audio.play).not.toHaveBeenCalled();
  for(let tick=0;tick<31;tick+=1)await act(async()=>jest.advanceTimersByTime(100));
  expect(checks).toBe(2);
  expect(audio.play).not.toHaveBeenCalled();
});

test('a fresh source-loss frame after verified transport trouble starts a new source grace period',async()=>{
  jest.useFakeTimers();
  let checks=0;
  const fallback=global.fetch;
  global.fetch=jest.fn(async(url,...args)=>url.endsWith('/spotter/link-health')
    ?{ok:true,json:async()=>++checks===1
      ?{version:1,connected:true,state:'CONNECTED',link_state:'DRIVING',sample_age_s:.02,game:'iracing',run_id:'run'}
      :{version:1,connected:false,state:'WAITING',link_state:'DISCONNECTED',sample_age_s:null}}
    :fallback(url,...args));
  const {result}=renderHook(()=>useSpotter(fixtureApi,audio));
  await enable(result);send(sockets[0],radioFrame([]));
  await act(async()=>jest.advanceTimersByTime(3700));
  expect(sockets).toHaveLength(2);
  const disconnected=()=>send(sockets[1],frame(null,null,{active:false,radio:{connected:false,events:[]}}));
  for(let tick=0;tick<29;tick+=1){disconnected();await act(async()=>jest.advanceTimersByTime(100));}
  expect(audio.play).not.toHaveBeenCalled();
  for(let tick=0;tick<3;tick+=1){disconnected();await act(async()=>jest.advanceTimersByTime(100));}
  expect(audio.play).not.toHaveBeenCalled();
});

test('a sustained loss records once with the original session and closes the frozen socket once', async () => {
  jest.useFakeTimers();
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([]));
  act(() => jest.advanceTimersByTime(3600));
  expect(audio.play).not.toHaveBeenCalled();
  await act(async () => jest.advanceTimersByTime(200));
  expect(audio.play).not.toHaveBeenCalled();
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ run_id: 'run', key: 'unavailable' }), 'cancelled', 'connection_notice_suppressed');
  act(() => jest.advanceTimersByTime(5000));
  expect(sockets[0].close).toHaveBeenCalledTimes(1);
  expect(audio.play).not.toHaveBeenCalled();
  expect(recordDelivery).toHaveBeenCalledTimes(1);
});

test('silent loss diagnosis rearms only after sustained fresh data', async () => {
  jest.useFakeTimers();
  const recordDelivery=jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio,{recordDelivery}));
  await enable(result);
  send(sockets[0], radioFrame([]));
  const remainDisconnected = async () => {
    for (let i = 0; i < 38; i += 1) {
      send(sockets[0], frame(null, null, { active: false, radio: { connected: false, events: [] } }));
      await act(async () => jest.advanceTimersByTime(100));
    }
  };
  await remainDisconnected();
  expect(recordDelivery).toHaveBeenCalledTimes(1);
  send(sockets[0], frame(null, null, { active: false, radio: { connected: true, run_id: 'run', events: [] } }));
  await remainDisconnected();
  expect(recordDelivery).toHaveBeenCalledTimes(1);
  for (let i = 0; i < 32; i += 1) {
    send(sockets[0], radioFrame([]));
    act(() => jest.advanceTimersByTime(100));
  }
  await remainDisconnected();
  expect(recordDelivery).toHaveBeenCalledTimes(2);
  expect(recordDelivery.mock.calls.every(([,status,reason])=>status==='cancelled' && reason==='connection_notice_suppressed')).toBe(true);
  expect(audio.play).not.toHaveBeenCalled();
});

test('inactive telemetry gets a grace period but a connected pit-lane radio needs no loss notice', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([]));
  for (let i = 0; i < 10; i += 1) {
    send(sockets[0], frame(null, null, { active: false, radio: { connected: false, events: [] } }));
    act(() => jest.advanceTimersByTime(100));
  }
  expect(audio.play).not.toHaveBeenCalled();
  for (let i = 0; i < 40; i += 1) {
    send(sockets[0], frame(null, null, { active: false, radio: { connected: true, run_id: 'run', events: [] } }));
    act(() => jest.advanceTimersByTime(100));
  }
  expect(audio.play).not.toHaveBeenCalled();
  for (let i = 0; i < 32; i += 1) {
    send(sockets[0], frame(null, null, { active: false, radio: { connected: false, events: [] } }));
    await act(async () => jest.advanceTimersByTime(100));
  }
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets[0].close).not.toHaveBeenCalled();
});

test.each(['REPLAY', 'OFF_TRACK'])('explicit %s stays silent and resumes safety calls on the same socket', async linkState => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([]));
  // A source gap may precede the explicit end-of-drive observation.
  act(() => jest.advanceTimersByTime(900));
  for (let i = 0; i < 45; i += 1) {
    send(sockets[0], frame(null, null, { active: false, link_state: linkState,
      radio: { connected: false, events: [] } }));
    act(() => jest.advanceTimersByTime(100));
  }
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(1);
  expect(sockets[0].close).not.toHaveBeenCalled();
  expect(result.current.enabled).toBe(true);
  send(sockets[0], frame(2, null, { type: 'ready', current_key: 'left', serial: 2, link_state: 'DRIVING' }));
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  // A real loss after resuming still invalidates directions silently.
  await act(async () => jest.advanceTimersByTime(3800));
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
  expect(sockets[0].close).toHaveBeenCalledTimes(1);
});

test.each([undefined, 'UNKNOWN', 'DISCONNECTED'])('%s keeps inactive directions disabled without a voice notice', async linkState => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([]));
  for (let i = 0; i < 35; i += 1) {
    send(sockets[0], frame(null, null, { active: false, link_state: linkState,
      radio: { connected: false, events: [] } }));
    await act(async () => jest.advanceTimersByTime(100));
  }
  expect(audio.play).not.toHaveBeenCalled();
  expect(result.current.view.active).toBe(false);
});

test('a delayed packet invalidates old warnings without forcing a reconnect', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left', { sent_at: Date.now() / 1000 }));
  const valid = audio.play.mock.calls[0][2].valid;
  act(() => jest.advanceTimersByTime(100));
  send(sockets[0], frame(2, 'left', { sent_at: Date.now() / 1000 - .55 }));
  expect(valid()).toBe(false);
  expect(result.current.view.active).toBe(false);
  act(() => jest.advanceTimersByTime(700));
  send(sockets[0], radioFrame([]));
  expect(sockets[0].close).not.toHaveBeenCalled();
  expect(audio.play.mock.calls.map(call => call[0])).toEqual(['left']);
});

test('disabling cancels a pending loss notice', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([]));
  act(() => sockets[0].onclose());
  await enable(result);
  act(() => jest.advanceTimersByTime(5000));
  expect(audio.play).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(1);
});

test('disabling invalidates callbacks and later enable reuses the loaded manifest', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  const valid = audio.play.mock.calls[0][2].valid;
  await enable(result);
  expect(result.current.enabled).toBe(false); expect(valid()).toBe(false);
  send(sockets[0], frame(2, 'left'));
  expect(audio.play).toHaveBeenCalledTimes(1);
  await enable(result);
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(1);
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/settings'))).toHaveLength(1);
});

test('cancelled preparation cannot enable a spotter after its response arrives', async () => {
  let resolve;
  global.fetch = jest.fn(() => new Promise((done) => { resolve = done; }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  let pending;
  act(() => { pending = result.current.toggle(); });
  expect(result.current.preparing).toBe(true);
  await waitFor(() => expect(resolve).toBeDefined());
  await enable(result);
  await act(async () => { resolve({ ok: true, json: async () => manifest }); await pending; });
  expect(result.current.enabled).toBe(false); expect(sockets).toHaveLength(0);
});

test('preparation failure is visible and does not claim the spotter is enabled', async () => {
  global.fetch = jest.fn(async () => ({ ok: false, json: async () => ({ detail: '음성 연결 필요' }) }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await waitFor(() => expect(result.current.error).toBe('음성 연결 필요'));
  expect(result.current.enabled).toBe(false); expect(sockets).toHaveLength(0);
});

const radioEvent = (key, extra = {}) => ({ id: `run:${key}`, serial: 1, key, text: key,
  engineer: 'spotter', priority: 1, run_id: 'run', cached: false, expires_in_ms: 15000, ...extra });
const radioFrame = (events, quiet = true, extra = {}) => frame(1, null, { serial: 0,
  radio: { connected: true, run_id: 'run', events, quiet, workload_in_s: 8, source_age_s: 0,
    lap_window: { safe: quiet, traffic: 'CLEAR' } }, ...extra });

describe('close_behind and an imminent clear', () => {
  const close = radioEvent('close_behind', { cached: true, priority: 2, expires_in_ms: 2000 });
  const clear = frame(1, 'clear_left');
  const played = () => audio.play.mock.calls.map(([clip]) => clip);
  const tick = async (events, side = {}, ms = 0) => {
    act(() => jest.advanceTimersByTime(ms));
    await act(async () => send(sockets[0], radioFrame(events, true, side)));
  };
  beforeEach(async () => {
    jest.useFakeTimers();
    manifest.clips.close_behind = { audio_base64: 'close', text: close.text };
    const { result } = renderHook(() => useSpotter(fixtureApi, audio));
    await enable(result);
  });

  test('a silent pass holds only close, then resumes on a fresh frame at the original deadline', async () => {
    const deadline = Date.now() + 2000;
    const other = radioEvent('test', { cached: true, priority: 2, serial: 2 });
    await tick([close, other], { clear_pending: true, state: null });
    expect(played()).toEqual(['test']);
    await tick([close], clear, 100);
    expect(played()).toEqual(['test', 'clear_left']);
    await tick([close], { serial: 1 }, 300);
    expect(played()).toEqual(['test', 'clear_left']);
    await act(async () => audio.play.mock.calls.at(-1)[2].onStatus('completed'));
    await tick([close], { serial: 1 }, 100);
    expect(played()).toEqual(['test', 'clear_left', 'close']);
    expect(audio.play.mock.calls.at(-1)[2].startDeadline).toBe(deadline);
  });

  test('a clear in the same frame and its pending retry take precedence', async () => {
    audio.play.mockImplementationOnce(async () => false);
    await tick([close], clear);
    await tick([close], { serial: 1 }, 100);
    expect(played()).toEqual(['clear_left']);
    await tick([close], { serial: 1 }, 160);
    expect(played()).toEqual(['clear_left', 'clear_left']);
    await act(async () => audio.play.mock.calls.at(-1)[2].onStatus('completed'));
    await tick([], { serial: 1 }, 100); // The server withdrew the car.
    expect(played()).toEqual(['clear_left', 'clear_left']);
  });

  test('a held call cannot outlive its own TTL or postpone a normal arrival', async () => {
    await tick([{ ...close, expires_in_ms: 100 }], { clear_pending: true });
    await tick([close], {}, 100);
    expect(played()).toEqual([]);
    await tick([{ ...close, id: 'run:new' }], {}, 1);
    expect(played()).toEqual(['close']);
  });

  test('a clear arriving during audio routing blocks the start without consuming close', async () => {
    let finish;
    audio.play.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await tick([close]);
    const routing = audio.play.mock.calls[0][2];
    expect(routing.valid()).toBe(true);
    await tick([close], { clear_pending: true }, 10);
    expect(routing.valid()).toBe(false);
    await act(async () => { routing.onStatus('cancelled', 'condition_changed'); finish(false); });
    await tick([close], clear, 150);
    await act(async () => audio.play.mock.calls.at(-1)[2].onStatus('completed'));
    await tick([close], { serial: 1 }, 100);
    expect(played()).toEqual(['close', 'clear_left', 'close']);
  });

  test('a declined clear no longer holds the rear call once its own deadline passes', async () => {
    audio.play.mockImplementationOnce(async () => false);
    // Less time remains on the event than the first 250 ms retry backoff.
    await tick([close], { ...clear, events: [{ ...clear.events[0], expires_in_ms: 200 }] });
    await tick([close], { serial: 1 }, 200);
    expect(played()).toEqual(['clear_left', 'close']);
  });

  test('a clear from another run does not delay a fresh arrival', async () => {
    await tick([close], { ...clear, events: [{ ...clear.events[0], run_id: 'old' }] });
    expect(played()).toEqual(['close']);
  });
});

const opening = () => radioEvent('formation_brief', { engineer: 'race', priority: 1, brief: true,
  text: '45분 경기. 클래스 7위.', expires_in_ms: 20000, formation_opening: true });
const intro = event => ({ event: { ...event, text: '무전 연결됐습니다.', spoken_text: '무전 연결됐습니다.',
  speech_source: 'prepared_fallback' }, audio_timing: lapTiming, audio_base64: 'intro', audio_fallback_key: 'formation_intro' });
const renderURLs = () => global.fetch.mock.calls.map(([url]) => url).filter(url => url.includes('/render'));
const reply = (data, status = 200) => ({ ok: status === 200, status, json: async () => data });

test.each([['corner_focus', 'corner_focus'], ['learned_technique', 'driving_result'],
  ['learned_chain', 'corner_focus'], ['control_tc_exit', 'control_advice'], ['control_tc_wheelspin', 'control_advice']])(
  'the %s coaching call still plays through the regular radio', async (key, group) => {
    const event = radioEvent(key, { group, engineer: 'coach', id: 'run:17', serial: 17,
      text: 'local hint', prepared_only: true, expires_in_ms: 3000 });
    const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
    await enable(result);
    global.fetch = jest.fn(async url => reply(url.includes('/render')
      ? { event, audio_base64: 'cue', audio_timing: lapTiming } : {}));
    await act(async () => send(sockets[0], radioFrame([event])));
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
    expect(audio.play.mock.calls[0][0]).toBe('cue');
    expect(audio.play.mock.calls[0][2].channel).toBe('pitwall');
    unmount();
  });

test('a playable queued result gets the next start, excluding disabled and ineligible calls', async () => {
  jest.useFakeTimers();
  audio.audioBusy = jest.fn(() => true);
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const rank = radioEvent('quali_result', { engineer: 'race', result_lap: 2, cached: true, audio_key: 'test' });
  await act(async () => send(sockets[0], radioFrame([rank])));
  expect(audio.play).not.toHaveBeenCalled();
  audio.audioBusy.mockReturnValue(false);
  // A new result arrived while the previous voice was playing. Its end
  // callback may arrive before another telemetry frame pumps the queue.
  expect(audio.play).not.toHaveBeenCalled();
  await act(async () => send(sockets[0], radioFrame([rank], false)));
  await act(async () => send(sockets[0], radioFrame([rank])));
  expect(audio.play).toHaveBeenCalledTimes(1);
  unmount();
});

const formationTick = async (events, delay = 0, quiet = true) => {
  await act(async () => jest.advanceTimersByTime(delay));
  await act(async () => send(sockets[sockets.length - 1], radioFrame(events, quiet)));
};

test('8s formation timeout uses one prepared intro, survives a hold and ignores late original audio', async () => {
  jest.useFakeTimers();
  const event = opening(), recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  let late;
  global.fetch = jest.fn().mockImplementationOnce(() => new Promise(resolve => { late = resolve; }))
    .mockResolvedValue(reply(intro(event)));
  await formationTick([event]);
  for (let i = 0; i < 33; i += 1) await formationTick([event], 250);
  expect(renderURLs()).toHaveLength(1);
  await formationTick([event], 250, false);
  expect(renderURLs()[1]).toMatch(/prepared=1&formation_fallback=1/);
  expect(audio.play).not.toHaveBeenCalled();
  await act(async () => late(reply({ event, audio_base64: 'late-detailed' })));
  await formationTick([event], 250);
  for (let i = 0; i < 6; i += 1) await formationTick([event], 250);
  expect(renderURLs()).toHaveLength(2);
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.play).toHaveBeenCalledWith('intro', 'audio/mpeg', expect.objectContaining({ rate: 1.15 }));
  expect(result.current.view.last_text).toBe('무전 연결됐습니다.');
  const [details] = recordDelivery.mock.calls.find(([, status]) => status === 'started');
  expect(details.waiting.preparation).toMatchObject({ requests: 2, responses: 1, media_attempts: 1,
    formation_fallback: true, formation_fallback_reason: 'timeout', first_ended_ms: 8000, ready_ms: 8500 });
  expect(details.rendered_audio).toMatchObject({ source: 'prepared_fallback', retained_parts: 1 });
});

test.each(['prepared miss', 'busy'])('formation keeps details after a %s without treating it as a failure', async kind => {
  jest.useFakeTimers();
  const event = opening();
  audio.audioBusy = jest.fn(() => kind === 'prepared miss');
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  global.fetch = jest.fn().mockResolvedValueOnce(reply({ busy: true, prepared_unavailable: kind === 'prepared miss' }))
    .mockImplementation(async url => reply(url.includes('formation_fallback') ? intro(event) : { event, audio_base64: 'details' }));
  await formationTick([event]);
  expect(renderURLs()[0].includes('prepared=1')).toBe(kind === 'prepared miss');
  audio.audioBusy.mockReturnValue(false);
  await formationTick([event], 500);
  expect(renderURLs()).toHaveLength(2);
  expect(renderURLs()[1]).toMatch(/\/render$/);
  expect(audio.play.mock.calls[0][0]).toBe('details');
});

test.each(['removed', '400', '422', 'bad fallback', 'green', 'muted', 'voice edit', 'twice failed'])(
  'formation retries cannot restart after %s', async reason => {
    jest.useFakeTimers();
    const event = opening();
    const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio));
    await enable(result);
    const terminal = ['removed', '400', '422'].includes(reason);
    global.fetch = jest.fn(async url => {
      if (!url.includes('/render')) return reply(manifest);
      if (terminal) return reply({ event: null }, Number(reason) || 200);
      if (renderURLs().length === 1 || reason === 'twice failed') return reply({}, 503);
      return reply(reason === 'bad fallback' ? { ...intro(event), audio_fallback_key: 'wrong' } : intro(event));
    });
    await formationTick([event]);
    if (reason === 'muted') { audio.muted = true; rerender(); }
    if (reason === 'voice edit') await act(async () => result.current.changeSettings({ voice: 'Schedar' }));
    await formationTick(reason === 'green' ? [] : [event], 500);
    audio.muted = false; rerender();
    await formationTick([event], 1500);
    expect(renderURLs()).toHaveLength(['bad fallback', 'twice failed'].includes(reason) ? 2 : 1);
    expect(audio.play).not.toHaveBeenCalled();
  });

test.each(['503', 'synthesis failure'])('LMU formation recovers from %s after switching games', async reason => {
  jest.useFakeTimers();
  let context = { selectedGame: 'iracing', activeGame: 'iracing', liveGame: 'iracing' };
  const wrapper = ({ children }) => <GameContext.Provider value={context}>{children}</GameContext.Provider>;
  const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio), { wrapper });
  await enable(result);
  context = { selectedGame: 'lmu', activeGame: 'lmu', liveGame: 'lmu' };
  rerender();
  await waitFor(() => expect(sockets).toHaveLength(2));
  const event = opening();
  global.fetch = jest.fn().mockResolvedValueOnce(reason === '503' ? reply({}, 503)
    : reply({ detail: { code: 'formation_preparation_failed' } }, 422)).mockResolvedValue(reply(intro(event)));
  await formationTick([event]);
  await formationTick([event], 500);
  expect(renderURLs()[1]).toContain('formation_fallback=1');
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('formation audio completed during overlap stays prepared until a safe frame', async () => {
  jest.useFakeTimers();
  const event = opening();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  let complete;
  global.fetch = jest.fn(() => new Promise(resolve => { complete = resolve; }));
  await formationTick([event]);
  send(sockets[0], radioFrame([event], false, { occupied: true, state: 2, raw_state: 2 }));
  await act(async () => complete(reply({ event, audio_base64: 'details' })));
  expect(audio.play).not.toHaveBeenCalled();
  await formationTick([event], 250);
  expect(renderURLs()).toHaveLength(1);
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('a formation network failure during overlap defers the single fallback to a clear frame', async () => {
  jest.useFakeTimers();
  const event = opening(), recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  let reject;
  global.fetch = jest.fn().mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }))
    .mockResolvedValue(reply(intro(event)));
  await formationTick([event]);
  const occupiedFrame = radioFrame([event], false, { occupied: true, state: 2, raw_state: 2 });
  send(sockets[0], occupiedFrame);
  await act(async () => reject(new Error('synthetic network failure')));
  await act(async () => jest.advanceTimersByTime(500));
  send(sockets[0], occupiedFrame);
  expect(renderURLs()).toHaveLength(1);
  expect(audio.play).not.toHaveBeenCalled();
  await formationTick([event], 100);
  expect(renderURLs()[1]).toContain('formation_fallback=1');
  expect(audio.play).toHaveBeenCalledTimes(1);
  const [details] = recordDelivery.mock.calls.find(([, status]) => status === 'started');
  expect(details.waiting.preparation.formation_fallback_reason).toBe('network_error');
});

test('a fallback in flight cannot outlive its formation event', async () => {
  jest.useFakeTimers();
  const event = opening();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  let late;
  global.fetch = jest.fn().mockResolvedValueOnce(reply({}, 503))
    .mockImplementation(() => new Promise(resolve => { late = resolve; }));
  await formationTick([event]);
  await formationTick([event], 500);
  expect(renderURLs()[1]).toContain('formation_fallback=1');
  await formationTick([], 100);
  await act(async () => late(reply(intro(event))));
  await formationTick([event], 100);
  expect(audio.play).not.toHaveBeenCalled();
  expect(renderURLs()).toHaveLength(2);
});

test('pre-start media recovery keeps the original detail, never requests a formation fallback', async () => {
  jest.useFakeTimers();
  const event = opening();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  global.fetch = jest.fn(async () => reply({ event, audio_base64: 'details' }));
  const decline = async (_, mime, options) => { options.onStatus('failed', 'play_error', { started: false }); return false; };
  audio.play.mockImplementationOnce(decline).mockImplementationOnce(decline);
  await formationTick([event]);
  await formationTick([event], 500);
  for (let i = 0; i < 4; i += 1) await formationTick([event], 250);
  expect(audio.play).toHaveBeenCalledTimes(3);
  expect(renderURLs()).toHaveLength(1);
  expect(renderURLs().some(url => url.includes('formation_fallback'))).toBe(false);
});

test.each(['failed', 'interrupted', 'cancelled'])('the server owns the next control attempt after %s', async outcome => {
  const event = radioEvent('control_tc_wheelspin', { group: 'control_advice', control_attempt: 1,
    control_parts: 1, control_window: 'straight',
    engineer: 'coach', prepared_only: true, expires_in_ms: 3000 });
  let clock = 1000000;
  const now = jest.spyOn(Date, 'now').mockImplementation(() => clock);
  const recordDelivery = jest.fn();
  global.fetch = jest.fn(async url => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event, audio_base64: 'lap', audio_timing: lapTiming } : manifest }));
  if (outcome !== 'interrupted') audio.play.mockImplementation(async (_, mime, options) => {
    options.onStatus(outcome, outcome === 'failed' ? 'play_error' : 'preempted', { started: false });
    return false;
  });
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  try {
    await enable(result);
    const driving = (session_time, distance_pct, events) => {
      const message = radioFrame(events);
      message.sent_at = clock / 1000;
      Object.assign(message.radio, { session_time, distance_pct, lap_number: 3 });
      send(sockets[0], message);
    };
    driving(15, .3, []);
    clock += 50;
    driving(15.05, .301, [event]);
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
    if (outcome === 'interrupted') act(() => audio.play.mock.calls[0][2].onStatus('interrupted', 'preempted'));
    clock += 1500;
    await act(async () => driving(15.1, .302, [event]));
    expect(audio.play).toHaveBeenCalledTimes(1);
    expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(1);
    expect(recordDelivery.mock.calls.some(([d, s, r]) => d.event_id === event.id && s === outcome
      && r === (outcome === 'failed' ? 'control_start_failed' : 'preempted'))).toBe(true);
  } finally { now.mockRestore(); unmount(); }
});

test.each(['busy','removed','swapped','incomplete'])('a %s control render cannot authorize new media on the same id', async change => {
  const event = radioEvent('control_tc_wheelspin', { group: 'control_advice', control_attempt: 1,
    control_parts: 1, control_window: 'straight', engineer: 'coach', prepared_only: true, expires_in_ms: 3000 });
  let clock = 1000000;
  const now = jest.spyOn(Date, 'now').mockImplementation(() => clock);
  const recordDelivery = jest.fn();
  const media = { event, audio_base64: 'one', audio_timing: lapTiming };
  const bad = { busy: { busy: true }, removed: { event: null }, swapped: { ...media, event: { ...event, id: 'run:other' } },
    incomplete: { ...media, dropped_parts: 1 } }[change];
  let calls = 0;
  global.fetch = jest.fn(async url => ({ ok: true, json: async () =>
    url.includes('/render') ? (++calls === 1 ? bad : media) : manifest }));
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  const tick = async events => {
    clock += 50;
    const message = radioFrame(events);
    message.sent_at = clock / 1000;
    Object.assign(message.radio, { session_time: clock / 1000, distance_pct: .1 + (clock - 1000000) / 100000,
      lap_number: 2, workload_in_s: 12, control_workload_in_s: 12 });
    await act(async () => send(sockets[0], message));
  };
  try {
    await enable(result);
    await tick([]);
    await tick([event]);
    await tick([event]);
    await tick([event]);
    expect(calls).toBe(1);
    expect(audio.play).not.toHaveBeenCalled();
    const sent = recordDelivery.mock.calls.filter(([row]) => row.event_id === event.id);
    expect(sent).toHaveLength(1);
    expect(sent[0][1]).toBe(change === 'busy' ? 'failed' : 'cancelled');
    expect(sent[0][0].playback.started).toBe(false);
  } finally { now.mockRestore(); unmount(); }
});

test.each(['withdrawn', 'expired'])('a %s control attempt cannot restart from an old queue snapshot', async outcome => {
  const event = radioEvent('control_tc_wheelspin', { group: 'control_advice', control_attempt: 1,
    control_parts: 2, control_window: 'straight', engineer: 'coach', prepared_only: true, expires_in_ms: 3000 });
  let clock = 1000000, active = event;
  const now = jest.spyOn(Date, 'now').mockImplementation(() => clock);
  const recordDelivery = jest.fn();
  const timing = { ...lapTiming, duration_s: 3.28, part_seconds: [1.37, 1.91],
    part_sha256: ['a'.repeat(64), 'b'.repeat(64)] };
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.includes('/render')
    ? { event: active, audio_parts: ['corner', 'trial'], audio_timing: timing } : manifest }));
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  const tick = async (events, ms, lead = 12) => {
    clock += ms;
    const message = radioFrame(events);
    message.sent_at = clock / 1000;
    Object.assign(message.radio, { session_time: clock / 1000, distance_pct: .1 + (clock - 1000000) / 100000,
      lap_number: 2, workload_in_s: 12, control_workload_in_s: lead });
    await act(async () => send(sockets[0], message));
  };
  try {
    await enable(result);
    await tick([], 0);
    await tick([event], 50, 3);
    expect(audio.play).not.toHaveBeenCalled();
    await tick([], outcome === 'expired' ? 3020 : 50);
    expect(recordDelivery.mock.calls.filter(([details, status]) => details.event_id === event.id
      && status === (outcome === 'expired' ? 'expired' : 'cancelled'))).toHaveLength(1);
    await tick([event], 50);
    await tick([event], 50);
    expect(audio.play).not.toHaveBeenCalled();
    if (outcome === 'expired') {
      active = { ...event, serial: 2, id: 'run:retry', control_attempt: 2 };
      await tick([], 1100);
      await tick([active], 50);
      await tick([active], 50);
      expect(audio.play).toHaveBeenCalledTimes(1);
      expect(audio.play.mock.calls[0][0]).toEqual(['corner', 'trial']);
    }
  } finally { now.mockRestore(); unmount(); }
});

test.each(['busy', 'offline'])('muting during control preparation vetoes a %s retry', async failure => {
  const event = radioEvent('control_abs_more', { group: 'control_advice', control_attempt: 1,
    control_parts: 2, control_window: 'straight', engineer: 'coach', prepared_only: true, expires_in_ms: 3000 });
  let reply;
  const recordDelivery = jest.fn();
  global.fetch = jest.fn(async url => url.includes('/render')
    ? new Promise((resolve, reject) => { reply = () => failure === 'offline' ? reject(new Error('offline'))
      : resolve({ ok: true, json: async () => ({ busy: true }) }); })
    : { ok: true, json: async () => manifest });
  const { result, unmount, rerender } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  try {
    await enable(result);
    const message = radioFrame([event]);
    message.sent_at = Date.now() / 1000;
    await act(async () => send(sockets[0], message));
    expect(reply).toBeDefined();
    audio.muted = true;
    rerender();
    await act(async () => reply());
    expect(audio.play).not.toHaveBeenCalled();
    const status = recordDelivery.mock.calls.filter(([row]) => row.event_id === event.id).map(([,s]) => s);
    expect(status).toEqual(['muted']);
  } finally { unmount(); }
});

test('off-course calls use the passage budget and never repeat a car already heard at the five-second transition', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'warning' }) }));
  const timed = radioEvent('reentry_approach', { expires_in_ms: 5700, priority: 2,
    reentry_take: 'first_5', reentry_contacts: ['1/11'] });
  await act(async () => send(sockets[0], radioFrame([timed], false)));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  expect(options.windowSeconds()).toBeGreaterThan(5);
  expect(options.priority).toBeLessThan(2);
  expect(options.confirmAudible).toBe(true);
  const quick = { ...timed, id: 'run:changed', expires_in_ms: 3900, reentry_take: 'first' };
  await act(async () => send(sockets[0], radioFrame([quick], false)));
  expect(options.valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('a routine rank waits for enough road and rechecks at audio start', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'rank' }) }));
  const rank = radioEvent('position', { speech_required_s: 3 });
  const sendWithLead = async (lead) => {
    const next = radioFrame([rank]);
    next.radio.workload_in_s = lead;
    next.radio.speech_hold_s = 1;
    await act(async () => send(sockets[0], next));
  };
  await sendWithLead(1.91);
  expect(audio.play).not.toHaveBeenCalled();
  await sendWithLead(6);
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('rank', 'audio/mpeg',
    expect.objectContaining({ startDeadline: expect.any(Number) })));
  const options = audio.play.mock.calls.at(-1)[2];
  expect(options.valid()).toBe(true);
  await sendWithLead(2);
  expect(options.valid()).toBe(false);
});

test('a recovered recording uses its longer budget after rendering and logs the actual words', async () => {
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const rank = radioEvent('position', { speech_required_s: 2, spoken_text: 'Original phrase.' });
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({
    event: { ...rank, speech_required_s: 5, spoken_text: 'Recovered phrase.' }, audio_base64: 'recovered',
  }) }));
  const sendWithLead = async lead => {
    const next = radioFrame([rank]);
    next.radio.workload_in_s = lead; next.radio.speech_hold_s = 1;
    await act(async () => send(sockets[0], next));
  };
  await sendWithLead(4);
  expect(audio.play).not.toHaveBeenCalled();
  await sendWithLead(8);
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ text: 'Recovered phrase.' }), 'started', '');
  expect(recordDelivery.mock.calls.find(([, status]) => status === 'started')[0].waiting.window.required_s).toBe(5);
  expect(result.current.view.last_spoken_text).toBe('Recovered phrase.');
  await sendWithLead(4);
  expect(audio.play.mock.calls[0][2].valid()).toBe(false);
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(1);
});

test('selected whole audio duration replaces the text estimate at the applied role speed', async () => {
  audio.applied = { muted: false, volume: 1, spotterRate: 1.3, pitwallRate: 1, rate: 1.1 };
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('position', { speech_required_s: 9 });
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: { ...event }, audio_base64: 'selected',
    audio_timing: { version: 1, basis: 'selected_audio_bytes', duration_s: 2.6,
      part_seconds: [2.6], part_sha256: ['a'.repeat(64)] } }) }));
  const message = radioFrame([event]);
  Object.assign(message.radio, { workload_in_s: 2.6, speech_hold_s: 1 });
  await act(async () => send(sockets[0], message));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('selected', 'audio/mpeg', expect.any(Object)));
  const options = audio.play.mock.calls[0][2];
  expect(options.rate).toBe(1.3);
  expect(options.valid()).toBe(true);
  unmount();
});

test.each([2, 3])('urgent priority %s bypasses whole sentence fit and can interrupt', async priority => {
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('red', { priority, speech_required_s: 30 });
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: { ...event }, audio_base64: 'urgent',
    audio_timing: { version: 1, basis: 'selected_audio_bytes', duration_s: 10,
      part_seconds: [10], part_sha256: ['b'.repeat(64)] } }) }));
  const message = radioFrame([event], false);
  Object.assign(message.radio, { workload_in_s: 0, speech_hold_s: 1 });
  await act(async () => send(sockets[0], message));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('urgent', 'audio/mpeg',
    expect.objectContaining({ interrupt: true, priority })));
  expect(audio.play.mock.calls[0][2].valid()).toBe(true);
  expect(audio.play.mock.calls[0][2].safety).toBe('red');
  unmount();
});

test('fresh overlap marks explicit safety preemption and becomes invalid after the frame expires', async () => {
  jest.useFakeTimers();
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  expect(audio.play).toHaveBeenCalledWith('left', 'audio/mpeg', expect.objectContaining({ priority: 3, interrupt: true, safety: 'overlap' }));
  const options = audio.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  act(() => jest.advanceTimersByTime(601));
  expect(options.valid()).toBe(false);
  unmount();
});

test('changing voice invalidates queued old payloads and their timing before the next playback window', async () => {
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('position', { speech_required_s: 9 });
  let voice = 'old';
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/prepare') ? manifest : {
    event: { ...event }, audio_base64: voice, audio_timing: { version: 1, basis: 'selected_audio_bytes', duration_s: 2.6,
      part_seconds: [2.6], part_sha256: [(voice === 'old' ? 'a' : 'b').repeat(64)] } } }));
  const message = lead => ({ ...radioFrame([event]), radio: { ...radioFrame([event]).radio, workload_in_s: lead, speech_hold_s: 1 } });
  await act(async () => send(sockets[0], message(1.5)));
  expect(audio.play).not.toHaveBeenCalled();
  voice = 'new';
  await act(async () => result.current.changeSettings({ voice: 'Aoede' }));
  await act(async () => send(sockets[0], message(20)));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('new', 'audio/mpeg', expect.any(Object)));
  expect(audio.play.mock.calls.some(([payload]) => payload === 'old')).toBe(false);
  unmount();
});

test('brief rank uses gentle-steering road, records its budget and still rechecks workload before start', async () => {
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'brief-rank' }) }));
  const rank = radioEvent('position', { brief: true, speech_required_s: 3 });
  const nextFrame = (lead, quiet = true) => {
    const next = radioFrame([rank], false);
    Object.assign(next.radio, { brief_quiet: quiet, workload_in_s: 0, brief_workload_in_s: lead,
      speech_hold_s: 1, speech_learned_laps: 3 });
    return next;
  };
  await act(async () => send(sockets[0], nextFrame(2)));
  expect(audio.play).not.toHaveBeenCalled();
  await act(async () => send(sockets[0], nextFrame(6)));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  expect(recordDelivery.mock.calls.find(([, status]) => status === 'started')[0].waiting.window).toEqual({
    gate: 'brief', required_s: 3, available_s: 6, max_available_s: 6, learned_laps: 3 });
  await act(async () => send(sockets[0], nextFrame(6, false)));
  expect(options.valid()).toBe(false);
});

test('a pit wall completion blocks a prepared generic call before the server frame arrives', async () => {
  const receipts = createClassApproaches();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { classApproaches: receipts }));
  await enable(result);
  const notice = {cars:[5], side:'behind'};
  const event = radioEvent('traffic_faster_behind', {priority:2, cached:true, audio_key:'test', class_notice:notice});
  await act(async () => send(sockets[0], radioFrame([event])));
  const options = audio.play.mock.calls.at(-1)[2];
  expect(options.valid()).toBe(true);
  receipts.remember('run', notice);
  expect(options.valid()).toBe(false);
  expect(receipts.heard('run', {cars:[9], side:'behind'})).toBe(false);
  expect(receipts.heard('other run', notice)).toBe(false);
});

test.each([['blue', 'blue'], ['traffic_lapping_behind', 'traffic_behind'], ['hazard_slow_ahead', 'hazard'], ['hazard_off_ahead', 'hazard']])(
  '%s silenced halfway is not reported as heard', async (key, group) => {
    const { result } = renderHook(() => useSpotter(fixtureApi, audio));
    await enable(result);
    await act(async () => send(sockets[0], radioFrame([radioEvent(key, { group, priority: 2, cached: true, audio_key: 'test' })])));
    expect(audio.play.mock.calls.at(-1)[2].confirmAudible).toBe(true);
  });

test.each([['blue', 'blue'], ['traffic_lapping_behind', 'traffic_behind'], ['hazard_slow_ahead', 'hazard'], ['hazard_off_ahead', 'hazard']])(
  '%s muted for a moment while it plays is recorded as muted, not completed', async (key, group) => {
    const recordDelivery = jest.fn(), players = [], Native = global.Audio;
    global.Audio = jest.fn(src => {
      const player = { src, pause: jest.fn(), play: jest.fn(async () => {}), setSinkId: jest.fn(async () => {}) };
      players.push(player);
      return player;
    });
    const { result, unmount } = renderHook(() => {
      const out = useAudioOutput();
      return { out, ...useSpotter(fixtureApi, out, { recordDelivery }) };
    });
    await enable(result);
    await act(async () => send(sockets[0], radioFrame([radioEvent(key, { group, priority: 2, cached: true, audio_key: 'test' })])));
    act(() => result.current.out.toggleMute());
    act(() => result.current.out.toggleMute());
    act(() => players.at(-1).onended());
    expect(recordDelivery.mock.calls.map(([, status]) => status)).toEqual(['started', 'muted']);
    unmount();
    global.Audio = Native;
  });

test('a repeat of something just heard waits for the call being said, as it would to be played', async () => {
  const recordDelivery = jest.fn();
  audio.mustWait = jest.fn(() => true);
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const repeat = radioEvent('hazard_off_ahead', { group: 'hazard', priority: 2, cached: true, audio_key: 'test', already_heard: true });
  await act(async () => send(sockets[0], radioFrame([repeat])));
  expect(recordDelivery).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(0);
  audio.mustWait.mockReturnValue(false);
  await act(async () => send(sockets[0], radioFrame([repeat])));
  expect(recordDelivery.mock.calls.map(([, status, reason]) => [status, reason])).toEqual([['muted', 'already_heard']]);
  expect(audio.play).not.toHaveBeenCalled();
});

test.each([['muted', { muted: true }], ['volume 0', { volume: 0 }]])('a repeat while the driver has the sound off (%s) is an ordinary muted call', async (_name, off) => {
  const recordDelivery = jest.fn();
  Object.assign(audio, off);
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  await act(async () => send(sockets[0], radioFrame([radioEvent('hazard_off_ahead', { group: 'hazard', priority: 2, cached: true, audio_key: 'test', already_heard: true })])));
  expect(recordDelivery.mock.calls.map(([, status, reason]) => [status, reason])).toEqual([['muted', 'volume_or_mute']]);
  const acks = global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'));
  expect(acks).toHaveLength(1);
  expect(acks[0][1].body).toBeUndefined();
});

test('a repeat of something just heard takes its turn without sound or caption', async () => {
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const before = result.current.view?.last_text ?? result.current.last_text;
  const repeat = radioEvent('blue', { group: 'blue', priority: 2, cached: true, audio_key: 'test', already_heard: true });
  await act(async () => send(sockets[0], radioFrame([repeat])));
  await act(async () => send(sockets[0], radioFrame([repeat])));
  expect(audio.play).not.toHaveBeenCalled();
  expect(result.current.view?.last_text ?? result.current.last_text).toBe(before);
  expect(recordDelivery.mock.calls.map(([, status, reason]) => [status, reason])).toEqual([['muted', 'already_heard']]);
  const acks = global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'));
  expect(acks).toHaveLength(1);
  expect(JSON.parse(acks[0][1].body)).toEqual({ status: 'muted' });       // the server must not take it for a call that was played
  // The next call is said as usual.
  await act(async () => send(sockets[0], radioFrame([repeat, radioEvent('hazard_slow_ahead', { serial: 2, group: 'hazard', priority: 2, cached: true, audio_key: 'test' })])));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('a generic approach cannot suppress the actual blue flag for the same car', async () => {
  const receipts = createClassApproaches(), notice = { cars:[5], side:'behind' };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { classApproaches:receipts }));
  await enable(result);
  receipts.remember('run',notice);
  const event=radioEvent('blue',{priority:2,cached:true,audio_key:'test',class_notice:notice});
  await act(async () => send(sockets[0],radioFrame([event])));
  expect(audio.play).toHaveBeenCalled();
  expect(audio.play.mock.calls.at(-1)[2].valid()).toBe(true);
});

test('pit wall alone plays the selected race plan and leaves spotter and drill sounds off', async () => {
  const alerts = { race_pack: true };
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio,
    { specialists: true, racePlanEnabled: true, wallAlerts: alerts }));
  expect(result.current.enabled).toBe(false);
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'battle-audio' }) }));
  const plan = radioEvent('pack_fight', { group: 'race_plan', engineer: 'race', expires_in_ms: 2000 });
  await act(async () => send(sockets[0], radioFrame([radioEvent('green'), plan], true,
    { drill: { serial: 5, events: [] } })));
  expect(audio.play).toHaveBeenCalledWith('battle-audio', 'audio/mpeg',
    expect.objectContaining({ channel: 'pitwall', startDeadline: expect.any(Number) }));
  expect(global.fetch.mock.calls.some(([url]) => url.includes('green'))).toBe(false);
  expect(playBeep).not.toHaveBeenCalled();
  unmount();
});

test('a race plan offered before the pit wall voice switch went off never speaks after it is on again', async () => {
  const props = { racePlanEnabled: true, racePlanOff: 0 };
  const { result, rerender, unmount } = renderHook(p => useSpotter(fixtureApi, audio,
    { specialists: true, wallAlerts: { race_pack: true }, ...p }), { initialProps: props });
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'battle-audio' }) }));
  const plan = id => radioEvent('pack_fight', { id, group: 'race_plan', engineer: 'race', expires_in_ms: 5000 });
  const plays = () => audio.play.mock.calls.filter(([clip]) => clip === 'battle-audio');
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:old')])));
  expect(plays()).toHaveLength(1);
  const options = plays()[0][2];
  expect(options.whilePlaying()).toBe(true);
  // Off and on again within one monitor interval: the sentence is still over.
  rerender({ racePlanEnabled: false, racePlanOff: 1 }); rerender({ racePlanEnabled: true, racePlanOff: 1 });
  expect(options.whilePlaying()).toBe(false); expect(options.valid()).toBe(false);
  await act(async () => options.onStatus('interrupted', 'preempted'));
  await act(async () => new Promise(done => setTimeout(done, 1300))); // Routine calls keep this gap.
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:old')])));
  expect(plays()).toHaveLength(1);
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:new')])));
  expect(plays()).toHaveLength(2);
  unmount();
});

test('the pit wall voice switch ends only pit wall calls while the spotter is off', async () => {
  audio.cancelPriority = jest.fn(); audio.setPriorityGate = jest.fn();
  const settingsFetch = global.fetch;
  const { result, rerender, unmount } = renderHook(p => useSpotter(fixtureApi, audio, { specialists: true, wallAlerts: {}, ...p }),
    { initialProps: { racePlanEnabled: true, racePlanOff: 0 } });
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  await waitFor(() => expect(sockets.length).toBeGreaterThan(0));
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'advice-audio' }) }));
  const advice = radioEvent('control_tc_more', { group: 'control_advice', engineer: 'coach', expires_in_ms: 5000 });
  await act(async () => send(sockets.at(-1), radioFrame([advice])));
  const options = audio.play.mock.calls.find(([clip]) => clip === 'advice-audio')[2];
  expect(options.whilePlaying()).toBe(true);
  audio.cancelPriority.mockClear();
  rerender({ racePlanEnabled: false, racePlanSpeak: false, racePlanOff: 1 });
  expect(options.whilePlaying()).toBe(false);
  expect(audio.cancelPriority).not.toHaveBeenCalled(); // A radio button answer may be speaking.
  expect(audio.setPriorityGate).toHaveBeenLastCalledWith(false);
  global.fetch = settingsFetch;
  await enable(result); // The spotter does not inherit a sentence the pit wall started.
  expect(result.current.enabled).toBe(true); expect(options.whilePlaying()).toBe(false);
  await act(async () => result.current.toggle());
  rerender({ racePlanEnabled: true, racePlanSpeak: true, racePlanOff: 1 });
  audio.cancelPriority.mockClear();
  // Mute and volume zero close the same connection but still end what was playing.
  rerender({ racePlanEnabled: false, racePlanSpeak: true, racePlanOff: 1 });
  expect(audio.cancelPriority).toHaveBeenCalled();
  unmount();
});

test('a plan that arrived while muted stays silent after the voice switch was cycled', async () => {
  const { result, rerender, unmount } = renderHook(p => useSpotter(fixtureApi, audio, { specialists: true, wallAlerts: { race_pack: true }, ...p }),
    { initialProps: { racePlanEnabled: false, racePlanOff: 0 } });
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'battle-audio' }) }));
  const plan = id => radioEvent('pack_fight', { id, group: 'race_plan', engineer: 'race', expires_in_ms: 5000 });
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:muted')])));
  rerender({ racePlanEnabled: true, racePlanOff: 1 });
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:muted')])));
  expect(audio.play).not.toHaveBeenCalledWith('battle-audio', expect.anything(), expect.anything());
  await act(async () => send(sockets.at(-1), radioFrame([plan('run:later')])));
  expect(audio.play).toHaveBeenCalledWith('battle-audio', 'audio/mpeg', expect.anything());
  unmount();
});

test.each([
  ['pit_cycle_ahead', 'pit_cycle'], ['fuel_defence', 'fuel_defence'], ['fuel_defence_target', 'fuel_defence'],
])('pit wall alone renders %s as a routine report for the selected category', async (key, category) => {
  const wallAlerts = { [category]: true };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, {
    specialists: true, racePlanEnabled: true, wallAlerts,
  }));
  expect(result.current.enabled).toBe(false);
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'strategy-audio' }) }));
  const event = radioEvent(key, { engineer: 'strategy', group: 'race_plan', expires_in_ms: 2000 });
  await act(async () => send(sockets[0], radioFrame([radioEvent('green'), event])));
  expect(audio.play).toHaveBeenCalledWith('strategy-audio', 'audio/mpeg', expect.objectContaining({
    channel: 'pitwall', confirmAudible: true, priority: 0, routineReport: true, interrupt: false,
  }));
  expect(global.fetch.mock.calls.some(([url]) => url.includes('/green/render'))).toBe(false);
});

test.each(['pit_cycle_behind', 'fuel_defence_feedback'])('%s yields to a new two-second lap call', async (key) => {
  let playing;
  audio.audioBusy = () => Boolean(playing);
  audio.canStartLap = () => playing?.routineReport === true;
  audio.play.mockImplementation(async (_clip, _mime, options) => {
    if (playing && (!options.interrupt || playing.priority >= options.priority)) return false;
    playing = options;
    options.onStatus?.('started');
    return true;
  });
  const wallAlerts = { pit_cycle: true, fuel_defence: true };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, {
    specialists: true, racePlanEnabled: true, wallAlerts,
  }));
  await enable(result);
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => ({ event: {}, audio_base64: url.includes('lap_time') ? 'lap' : 'strategy', audio_timing: lapTiming }) }));
  const strategy = radioEvent(key, { engineer: 'strategy', group: 'race_plan', expires_in_ms: 2000 });
  await act(async () => send(sockets.at(-1), radioFrame([strategy])));
  expect(playing?.routineReport).toBe(true);
  const lap = radioEvent('lap_time', { serial: 2, immediate: true, expires_in_ms: 2000 });
  const received = Date.now();
  await act(async () => send(sockets.at(-1), radioFrame([strategy, lap])));
  expect(playing).toMatchObject({ interrupt: true, channel: 'spotter', priority: 1 });
  expect(playing.startDeadline).toBeLessThanOrEqual(received + 2050);
});

test.each([
  ['control_tc_more', false], ['setup_rear_arb_pit', false], ['control_tc_more', true],
])('pit wall alone delivers the selected %s recommendation during a clear window (compact=%s)', async (key, compact) => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, {
    specialists: true, racePlanEnabled: true, wallAlerts: { tc: true, arb: true },
  }));
  expect(result.current.enabled).toBe(false);
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'setting' }) }));
  const event = radioEvent(key, { group: 'control_advice', engineer: 'coach' });
  const cars = { nearby: [{ close: true }] };
  const busy = radioFrame([event]);
  if (compact) {
    const ready = { ...radioFrame([]), type: 'ready', compact: true };
    ready.radio.traffic = { columns: ['side', 'gap_estimate_s'], rows: [['ahead', .5]] };
    send(sockets[0], ready);
  } else {
    busy.radio.traffic = cars;
  }
  await act(async () => send(sockets[0], busy));
  expect(audio.play).not.toHaveBeenCalled();
  const clear = radioFrame([event, radioEvent('green')]);
  if (compact) clear.radio.traffic = { columns: [], rows: [] };
  await act(async () => send(sockets[0], clear));
  expect(audio.play).toHaveBeenCalledWith('setting', 'audio/mpeg', expect.objectContaining({
    channel: 'pitwall', confirmAudible: true, startDeadline: expect.any(Number),
  }));
  expect(global.fetch.mock.calls.some(([url]) => url.includes('green'))).toBe(false);
});

test('a hung routine render cannot occupy the lap preparation slot', async () => {
  const recordDelivery = jest.fn();
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  global.fetch = jest.fn(url => url.includes('position/render') ? new Promise(() => {})
    : Promise.resolve({ ok: true, json: async () => ({ event: {}, audio_base64: 'lap-audio', audio_timing: lapTiming }) }));
  const routine = radioEvent('position'), lap = radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 });
  send(sockets[0], radioFrame([routine]));
  await act(async () => {});
  send(sockets[0], radioFrame([routine, lap]));
  await act(async () => {});
  expect(audio.play).toHaveBeenCalledWith('lap-audio', 'audio/mpeg', expect.objectContaining({ startDeadline: expect.any(Number), priority: 1 }));
  const started = recordDelivery.mock.calls.find(([row, status]) => row.event_id === lap.id && status === 'started');
  expect(started[0].waiting.preparation).toMatchObject({ status: 'ready', requests: 1 });
  unmount();
});

test('reviewed overlap takes cycle independently of the old wording variant count', async () => {
  manifest.clips.left = { reviewed: true, variants: [0,1,2].map(i => ({ text: 'left', audio_base64: `take${i}`, reviewed: true })) };
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  for (let serial = 1; serial <= 4; serial += 1) {
    send(sockets[0], frame(2, null, { serial, events: [{ serial, key:'left', variant: serial % 2, state:2, run_id:'run', expires_in_ms:500 }] }));
    await act(async () => {});
  }
  expect(audio.play.mock.calls.map(([clip]) => clip)).toEqual(['take0','take1','take2','take0']);
  unmount();
});

test.each(['overlap', 'close_battle', 'coach_busy', 'audio_busy', 'render_busy'])('lap expiry records %s without changing safety or the start deadline', async reason => {
  jest.useFakeTimers();
  const recordDelivery = jest.fn();
  audio.audioBusy = () => reason === 'audio_busy';
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery, busy: reason === 'coach_busy' }));
  await enable(result);
  if (reason === 'render_busy') {
    global.fetch = jest.fn(() => new Promise(() => {}));
    send(sockets[0], radioFrame([radioEvent('position')]));
    await act(async () => { await Promise.resolve(); });
  }
  const event = radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 });
  const events = reason === 'render_busy' ? [radioEvent('position'),event] : [event];
  if (['coach_busy', 'audio_busy'].includes(reason)) global.fetch = jest.fn(async () => ({ ok: true,
    json: async () => ({ event: {}, audio_base64: 'lap', audio_timing: lapTiming }) }));
  const message = radioFrame(events, false, { occupied: reason === 'overlap', radio: {
    connected: true, run_id: 'run', events, quiet: false,
    workload_in_s: 8, lap_window: { safe: true, traffic: reason === 'close_battle' ? 'BLOCKED' : 'CLEAR' },
    traffic: { nearby: reason === 'close_battle' ? [{ gap_estimate_s: .5 }] : [] },
  } });
  for (let i = 0; i < 9; i += 1) {
    send(sockets[0], message);
    await act(async () => { await Promise.resolve(); });
    act(() => jest.advanceTimersByTime(250));
  }
  send(sockets[0], radioFrame([]));
  const row = recordDelivery.mock.calls.find(([data,status]) => data.event_id === event.id && status === 'expired');
  expect(row).toBeDefined();
  expect(row[0].waiting.scope).toBe('QUEUE_OBSERVATIONS');
  expect(row[0].waiting.reasons[reason === 'render_busy' ? 'preparing_audio' : reason]).toBeGreaterThan(0);
  expect(row[0].waiting.elapsed_ms).toBeLessThanOrEqual(2000);
  expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(0);
  expect(recordDelivery.mock.calls.filter(([data]) => data.event_id === event.id)).toHaveLength(1);
});

test('waiting history follows one event, resets for the next run and never reports per frame', async () => {
  const recordDelivery = jest.fn();
  const { result, rerender } = renderHook(({ busy }) => useSpotter(fixtureApi, audio, { busy, recordDelivery }), { initialProps: { busy: true } });
  await enable(result);
  const event = radioEvent('personal_best', { cached: true, immediate: true, audio_key: 'test' });
  send(sockets[0], radioFrame([event]));
  send(sockets[0], radioFrame([event]));
  expect(recordDelivery).not.toHaveBeenCalled();
  rerender({ busy: false });
  send(sockets[0], radioFrame([event]));
  await act(async () => { await Promise.resolve(); });
  expect(recordDelivery.mock.calls[0][0].waiting.reasons.coach_busy).toBe(2);
  const next = { ...event, id: 'next:personal_best', run_id: 'next' };
  send(sockets[0], radioFrame([next],true,{ run_id:'next', radio:{ connected:true, run_id:'next',events:[next],quiet:true,
    workload_in_s:8,lap_window:{safe:true,traffic:'CLEAR'} } }));
  await act(async () => { await Promise.resolve(); });
  const row = recordDelivery.mock.calls.find(([data]) => data.event_id === next.id);
  expect(row[0].waiting.reasons.coach_busy).toBeUndefined();
  expect(audio.play).toHaveBeenCalledTimes(2);
});

test.each(['preparing_audio', 'render_deferred', 'playback_pending', 'playback_declined'])('lap diagnostics retain %s when no playback status callback arrives', async reason => {
  jest.useFakeTimers();
  const recordDelivery = jest.fn();
  if (reason === 'preparing_audio') global.fetch = jest.fn(url => url.endsWith('/render')
    ? new Promise(() => {}) : Promise.resolve({ ok: true, json: async () => manifest }));
  if (reason === 'render_deferred') global.fetch = jest.fn(async url => ({ ok: true,
    json: async () => url.endsWith('/render') ? { busy: true } : manifest }));
  if (reason === 'playback_pending') audio.play = jest.fn(() => new Promise(() => {}));
  if (reason === 'playback_declined') audio.play = jest.fn(async () => false);
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const event = radioEvent('personal_best', { immediate: true, expires_in_ms: 2000,
    cached: ['playback_pending','playback_declined'].includes(reason), audio_key: 'test' });
  for (let i = 0; i < 9; i += 1) {
    send(sockets[0], radioFrame([event]));
    await act(async () => { await Promise.resolve(); });
    act(() => jest.advanceTimersByTime(250));
  }
  send(sockets[0], radioFrame([]));
  const row = recordDelivery.mock.calls.find(([data,status]) => data.event_id === event.id && status === (reason === 'render_deferred' ? 'failed' : 'expired'));
  expect(row[0].waiting.reasons[reason]).toBeGreaterThan(0);
  if (reason === 'preparing_audio') {
    expect(row[0].playback).toMatchObject({ stage: 'preparation', started: false });
    expect(row[0].waiting.preparation).toMatchObject({ status: 'deadline_expired', limit: 'event_deadline', budget_ms: 2000 });
  } else if (reason === 'render_deferred') {
    expect(row[0].playback).toMatchObject({ stage: 'preparation', started: false });
    expect(row[0].waiting.preparation.requests).toBe(3);
  } else expect(row[0].playback).toBeUndefined();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(0);
});

test('immediate lap waits for driving hold and retains normal safety priority', async () => {
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/render')
    ? { event: {}, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 })], false));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  send(sockets[0], radioFrame([radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 })], true));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  const options = audio.play.mock.calls[0][2];
  expect(options.priority).toBe(1);
  expect(options.interrupt).toBe(false);
  expect(options.valid()).toBe(true);
  expect(options.workloadValid()).toBe(true);
  expect(options.startDeadline).toEqual(expect.any(Number));
});

test('disabling overlap speech does not allow a lap time during a physical overlap', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  await act(async () => result.current.changeSettings({ alerts: { ...result.current.settings.alerts, overlap: false } }));
  const event = radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 });
  send(sockets[0], radioFrame([event], false, { occupied: true, raw_state: 2, state: 2 }));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(0);
});

test.each([{ close: true }, { side: 'ahead', gap_estimate_s: .5 }])('immediate lap respects close battle %j and expires without replay', async car => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 });
  send(sockets[0], radioFrame([event], false, { radio: { connected: true, run_id: 'run', events: [event],
    quiet: false, traffic: { nearby: [car] } } }));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  send(sockets[0], radioFrame([], false));
  for (let i = 0; i < 9; i += 1) {
    act(() => jest.advanceTimersByTime(250));
    send(sockets[0], radioFrame([], false));
  }
  send(sockets[0], radioFrame([], true));
  expect(audio.play).not.toHaveBeenCalled();
});

test('lap render deadline is expiry rather than a slow server and late audio stays silent', async () => {
  jest.useFakeTimers();
  let finish;
  global.fetch = jest.fn(url => url.endsWith('/render') ? new Promise(resolve => { finish = resolve; })
    : Promise.resolve({ ok: true, json: async () => manifest }));
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const event = radioEvent('lap_time', { immediate: true, expires_in_ms: 2000 });
  send(sockets[0], radioFrame([event]));
  await act(async () => {});
  for (let i = 0; i < 8; i += 1) {
    await act(async () => jest.advanceTimersByTime(250));
    send(sockets[0], radioFrame([event]));
  }
  await act(async () => {});
  expect(recordDelivery.mock.calls.some(([, status, reason]) => status === 'expired' && reason === 'event_deadline_expired')).toBe(true);
  expect(recordDelivery.mock.calls.some(([, status]) => status === 'failed')).toBe(false);
  await act(async () => finish({ ok: true, status: 200, json: async () => ({ event: {}, audio_base64: 'late' }) }));
  expect(audio.play).not.toHaveBeenCalled();
  expect(result.current.error).toBeFalsy();
});

test('near-expired lap skips render without counting a request or reporting server delay', async () => {
  jest.useFakeTimers();
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([radioEvent('lap_time', { immediate: true, expires_in_ms: 10 })]));
  await act(async () => {});
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(0);
  expect(recordDelivery.mock.calls.some(([, status, reason]) => status === 'expired' && reason === 'event_deadline_expired')).toBe(true);
  expect(recordDelivery.mock.calls[0][0].waiting.preparation).toMatchObject({ requests: 0, status: 'deadline_expired' });
});

test('hung render times out and releases the next dynamic announcement', async () => {
  jest.useFakeTimers();
  let count = 0;
  global.fetch = jest.fn(url => url.endsWith('/render') && ++count === 1 ? new Promise(() => {})
    : Promise.resolve({ ok: true, json: async () => url.endsWith('/render') ? { event: {}, audio_base64: 'next-audio' } : manifest }));
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  const event = radioEvent('position');
  send(sockets[0], radioFrame([event]));
  await act(async () => {});
  for (let i = 0; i < 36; i += 1) {
    act(() => jest.advanceTimersByTime(250));
    send(sockets[0], radioFrame([event]));
    await act(async () => {});
  }
  send(sockets[0], radioFrame([radioEvent('time_60')]));
  await act(async () => {});
  expect(audio.play).toHaveBeenCalledWith('next-audio', 'audio/mpeg', expect.any(Object));
  expect(recordDelivery.mock.calls.some(([, status, reason]) => status === 'failed' && reason === 'audio_preparation_timeout')).toBe(true);
  const failure = recordDelivery.mock.calls.find(([, status]) => status === 'failed');
  expect(failure[0].waiting.preparation).toMatchObject({ requests: 1, status: 'request_timeout', limit: 'request_timeout', budget_ms: 8000 });
});

test('session transition cancels a hung render immediately and late completion cannot unlock its successor', async () => {
  let finishOld, finishNew;
  const requests = [];
  global.fetch = jest.fn((url, options) => {
    if (!url.endsWith('/render')) return Promise.resolve({ ok: true, json: async () => manifest });
    requests.push(options);
    return new Promise(resolve => { if (requests.length === 1) finishOld = resolve; else finishNew = resolve; });
  });
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([radioEvent('position')]));
  await act(async () => {});
  const next = radioEvent('time_60', { id: 'next:time', run_id: 'next' });
  const nextFrame = radioFrame([next], true, { run_id: 'next', radio: { connected: true, run_id: 'next', quiet: true, events: [next] } });
  send(sockets[0], nextFrame);
  await act(async () => {});
  expect(requests).toHaveLength(2);
  expect(requests[0].signal.aborted).toBe(true);
  await act(async () => finishOld({ ok: true, json: async () => ({ event: {}, audio_base64: 'old-audio' }) }));
  expect(audio.play).not.toHaveBeenCalled();
  await act(async () => finishNew({ ok: true, json: async () => ({ event: {}, audio_base64: 'new-audio' }) }));
  expect(audio.play).toHaveBeenCalledWith('new-audio', 'audio/mpeg', expect.any(Object));
});

test('prepared routine speech waits until the hold allows a start while urgent spotting stays immediate', async () => {
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event: { id: 'run:lap_time' }, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time', { text: '이번 랩은 1분 40초입니다.', brief: true });
  // The server folds the driver's hold into the flag: false while braking or shortly before it.
  const timed = (startable) => radioFrame([event], true, { radio: {
    connected: true, run_id: 'run', events: [event], quiet: startable, brief_quiet: startable, speech_window_s: 1,
  } });
  send(sockets[0], timed(false));
  await waitFor(() => expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/render'))).toBe(true));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  send(sockets[0], timed(true));   // a one-second "window" no longer matters: the sentence need not fit
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('lap-audio', 'audio/mpeg', expect.objectContaining({ priority: 1 })));
  expect(audio.play.mock.calls[0][2].windowSeconds).toBeUndefined();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(1);
  send(sockets[0], frame(2, 'left', { radio: { connected: true, quiet: false, speech_window_s: 0 } }));
  expect(audio.play).toHaveBeenCalledWith('left', 'audio/mpeg', expect.objectContaining({ priority: 3, channel: 'spotter' }));
});

test('lap audio prepares before a short driving window and synthesis is reused once', async () => {
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event: { id: 'run:lap_time' }, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time', { brief: true });
  send(sockets[0], radioFrame([event], false));
  await waitFor(() => expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/render'))).toBe(true));
  await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  send(sockets[0], radioFrame([event], false, { radio: { connected: true, run_id: 'run', events: [event], quiet: false, brief_quiet: true } }));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('lap-audio', 'audio/mpeg', expect.objectContaining({ priority: 1 })));
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(1);
});

test('discarded undelivered calls record expiry reason without replaying', async () => {
  const recordDelivery = jest.fn();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { busy: true, recordDelivery }));
  await enable(result);
  const event = radioEvent('lap_time', { expires_in_ms: 1 });
  send(sockets[0], radioFrame([event], false));
  await new Promise((resolve) => setTimeout(resolve, 10));
  send(sockets[0], radioFrame([], false));
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ event_id: event.id }), 'expired', 'no_playback_window');
  expect(audio.play).not.toHaveBeenCalled();
});

test('routine lap report waits for quiet driving and is acknowledged once it was heard to the end', async () => {
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event: { id: 'run:lap_time' }, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time');
  send(sockets[0], radioFrame([event], false));
  expect(audio.play).not.toHaveBeenCalled();
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('lap-audio', 'audio/mpeg', expect.objectContaining({ priority: 1, interrupt: false })));
  const acks = () => global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack')).length;
  expect(acks()).toBe(0);   // still playing: the server keeps the call
  send(sockets[0], radioFrame([event]));
  expect(audio.play).toHaveBeenCalledTimes(1);
  act(() => audio.play.mock.calls[0][2].onStatus('completed'));
  expect(acks()).toBe(1);
  send(sockets[0], radioFrame([event]));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('a call cut off by something more urgent is said again from the start, at most twice', async () => {
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event: { id: 'run:lap_time' }, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  jest.spyOn(Date, 'now');
  let clock = 1000000;
  Date.now.mockImplementation(() => clock);
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time');
  const acks = () => global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack')).length;
  for (const heardSoFar of [1, 2, 3]) {
    clock += 2000;
    send(sockets[0], radioFrame([event]));
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(heardSoFar));
    act(() => audio.play.mock.calls.at(-1)[2].onStatus('interrupted', 'preempted'));
    expect(acks()).toBe(heardSoFar < 3 ? 0 : 1);   // the third cut gives up and lets the server drop it
  }
  clock += 2000;
  send(sockets[0], radioFrame([event]));
  expect(audio.play).toHaveBeenCalledTimes(3);
  Date.now.mockRestore();
});

test('a call the driver stopped himself is not repeated', async () => {
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event: { id: 'run:lap_time' }, audio_base64: 'lap-audio', audio_timing: lapTiming } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('lap_time');
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
  act(() => audio.play.mock.calls[0][2].onStatus('interrupted', 'driver_or_radio_pause'));
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/ack'))).toBe(true);
  send(sockets[0], radioFrame([event]));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('cached warning does not wait for a routine cloud synthesis and overlap invalidates late routine audio', async () => {
  manifest.clips.blue = { variants: [{ audio_base64: 'blue0', text: '청기' }, { audio_base64: 'blue1', text: '뒤쪽 확인' }] };
  let resolve;
  global.fetch = jest.fn((url) => url.endsWith('/render') ? new Promise((done) => { resolve = done; })
    : Promise.resolve({ ok: true, json: async () => manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const lap = radioEvent('lap_time');
  send(sockets[0], radioFrame([lap]));
  const blue = radioEvent('blue', { priority: 2, cached: true, variant: 1 });
  send(sockets[0], radioFrame([lap, blue], false));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('blue1', 'audio/mpeg', expect.objectContaining({ priority: 2 })));
  send(sockets[0], radioFrame([lap], true, { occupied: true, raw_state: 2, state: 2 }));
  await act(async () => resolve({ ok: true, json: async () => ({ event: lap, audio_base64: 'old-lap' }) }));
  expect(audio.play.mock.calls.some(([encoded]) => encoded === 'old-lap')).toBe(false);
});

test('iRacing chooses the flag-only take even when a partial pack shifts the variant indices', async () => {
  const text = '화이트 플래그 나왔습니다.';
  manifest.clips.white = { variants: [
    { audio_base64: 'older', text: '화이트 플래그. 마지막 랩 표시 확인.' },
    { audio_base64: 'flag-only', text },
    { audio_base64: 'final', text: '화이트 플래그. 마지막 랩입니다.' },
  ] };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([radioEvent('white', { priority: 2, cached: true, variant: 2, text })]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('flag-only', 'audio/mpeg', expect.objectContaining({ priority: 2 })));
});

test.each(['iracing', 'lmu'])('%s uses the appropriate white clip when the custom pack only calls the final lap', async game => {
  manifest.clips.white = {
    variants: [{ audio_base64: 'final', text: '화이트 플래그. 마지막 랩입니다.' }],
    flag_only: { audio_base64: 'neutral', text: '화이트 플래그 나왔습니다.' },
  };
  const wrapper = ({ children }) => <GameContext.Provider value={{ selectedGame: game, activeGame: game, liveGame: game }}>{children}</GameContext.Provider>;
  const { result } = renderHook(() => useSpotter(fixtureApi, audio), { wrapper });
  await enable(result);
  const event = radioEvent('white', { priority: 2, cached: true, variant: 2, text: '화이트 플래그 나왔습니다.' });
  send(sockets[0], radioFrame([event]));
  const expected = game === 'iracing' ? 'neutral' : 'final';
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith(expected, 'audio/mpeg', expect.objectContaining({ priority: 2 })));
});

test('a missing neutral iRacing flag clip never borrows the final-lap announcement', async () => {
  manifest.clips.white = { variants: [{ audio_base64: 'early-final' }], flag_only: null };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('white', { priority: 2, cached: true, variant: 2, text: '화이트 플래그 나왔습니다.' });
  await act(async () => send(sockets[0], radioFrame([event])));
  expect(audio.play).not.toHaveBeenCalled();
});

test('mute records dynamic basic text without synthesizing and specialist stop prevents detailed calls', async () => {
  audio.muted = true;
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { specialists: false }));
  await enable(result);
  send(sockets[0], radioFrame([radioEvent('repair_detail', { engineer: 'race' })]));
  expect(global.fetch).toHaveBeenCalledTimes(1);
  send(sockets[0], radioFrame([radioEvent('lap_time')]));
  await waitFor(() => expect(result.current.view.last_text).toBe('lap_time'));
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/render'))).toBe(false);
  expect(audio.play).not.toHaveBeenCalled();
});

test('driver-started drill speech plays with pit-wall reports off and still expires with its event', async () => {
  const event = radioEvent('drill_ready', { engineer: 'coach', priority: 2 });
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event, audio_base64: 'drill-ready-audio' } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { specialists: false, level: 'off' }));
  await enable(result);
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith('drill-ready-audio', 'audio/mpeg', expect.objectContaining({ priority: 2 })));
  const options = audio.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  send(sockets[0], radioFrame([]));
  expect(options.valid()).toBe(false);
});

test('a rejected overlap retries the current state once, without waiting for a new serial', async () => {
  jest.useFakeTimers();
  audio.play.mockImplementationOnce(async () => false);
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], frame(2, 'left'));
  await act(async () => {});
  act(() => jest.advanceTimersByTime(300));
  send(sockets[0], frame(2));
  await act(async () => {});
  expect(audio.play.mock.calls.map(([encoded]) => encoded)).toEqual(['left', 'left']);
  expect(result.current.view.delivery_status).toBe('started');
  act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(2));
  expect(audio.play).toHaveBeenCalledTimes(2);
});

test('sink routing may finish after event expiry when live confirmed overlap is still current', async () => {
  jest.useFakeTimers();
  let resolve;
  audio.play.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  const valid = audio.play.mock.calls[0][2].valid;
  for (let n = 0; n < 4; n += 1) {
    act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(2));
  }
  expect(valid()).toBe(true);
  await act(async () => resolve(true));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('brief raw clear candidates leave confirmed overlap audio intact', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  await act(async () => {});
  const valid = audio.play.mock.calls[0][2].valid;
  const count = audio.cancelPriority.mock.calls.length;
  send(sockets[0], frame(1, null, { state: 2, occupied: true }));
  expect(valid()).toBe(true);
  send(sockets[0], frame(2));
  expect(audio.cancelPriority).toHaveBeenCalledTimes(count);
  send(sockets[0], frame(1, 'clear_left', { serial: 2, events: [{ key: 'clear_left', state: 1,
    run_id: 'run', serial: 2, expires_in_ms: 500 }] }));
  expect(valid()).toBe(false);
  expect(audio.play.mock.calls.at(-1)[0]).toBe('clear_left');
});

test('interruptions retry only the latest direction and never resurrect an old side', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  await act(async () => {});
  const options = audio.play.mock.calls[0][2];
  act(() => options.onStatus('interrupted', 'output_changed'));
  act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(2));
  await act(async () => {});
  expect(audio.play.mock.calls.map(([encoded]) => encoded)).toEqual(['left', 'left']);
  send(sockets[0], frame(3, null, { serial: 2, events: [{ serial: 2, key: 'right', state: 3,
    run_id: 'run', expires_in_ms: 500 }] }));
  await act(async () => {});
  act(() => options.onStatus('failed', 'old_callback'));
  act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(3, null, { serial: 2 }));
  expect(audio.play.mock.calls.map(([encoded]) => encoded)).toEqual(['left', 'left', 'right']);
});

test('expired clear is not retried after late routing failure', async () => {
  jest.useFakeTimers();
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  await act(async () => {});
  let resolve;
  audio.play.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  send(sockets[0], frame(1, null, { serial: 2, events: [{ key: 'clear_left', state: 1,
    run_id: 'run', serial: 2, expires_in_ms: 200 }] }));
  const valid = audio.play.mock.calls.at(-1)[2].valid;
  act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(1, null, { serial: 2 }));
  expect(valid()).toBe(false);
  await act(async () => resolve(false));
  act(() => jest.advanceTimersByTime(300)); send(sockets[0], frame(1, null, { serial: 2 }));
  expect(audio.play.mock.calls.map(([encoded]) => encoded)).toEqual(['left', 'clear_left']);
});

test('unmute speaks the authoritative current overlap without a new event', async () => {
  jest.useFakeTimers(); audio.muted = true;
  const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  expect(audio.play).not.toHaveBeenCalled();
  audio.muted = false; rerender();
  act(() => jest.advanceTimersByTime(100)); send(sockets[0], frame(2));
  await act(async () => {});
  expect(audio.play.mock.calls.map(([encoded]) => encoded)).toEqual(['left']);
});

test('disable cancels pending retry and rejected promises never escape', async () => {
  jest.useFakeTimers(); audio.play.mockRejectedValueOnce(new Error('device failure'));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result); send(sockets[0], frame(2, 'left'));
  await act(async () => {});
  expect(result.current.view.delivery_status).toBe('failed');
  await enable(result);
  act(() => jest.advanceTimersByTime(500));
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('spotter preferences persist and apply without reconnecting or preparing new clips', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await act(async () => result.current.changeSettings({ repeat_seconds: 5, clear_delay: .3 }));
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(0);
  expect(JSON.parse(global.fetch.mock.calls[0][1].body).voice_packs).toEqual({});
  await enable(result);
  const prepare = global.fetch.mock.calls.find(([url]) => url.endsWith('/prepare'));
  expect(JSON.parse(prepare[1].body)).toMatchObject({ repeat_seconds: 5, clear_delay: .3 });
  await act(async () => result.current.changeSettings({ pit_box_enabled: true }));
  expect(global.fetch.mock.calls.at(-1)[0]).toBe(`${fixtureApi}/api/live-coach/spotter/settings`);
  expect(JSON.parse(localStorage.getItem('iracing.spotter.settings.iracing')).pit_box_enabled).toBe(true);
  expect(sockets).toHaveLength(1);
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/prepare'))).toHaveLength(1);
});

test('short traffic and pit calls use cached audio, are not started late and are never cut once started', async () => {
  manifest.clips.traffic_faster_behind = { audio_base64: 'traffic', text: '뒤에서 빠른 클래스 접근.' };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  const event = radioEvent('traffic_faster_behind', { cached: true, priority: 2, expires_in_ms: 2000 });
  send(sockets[0], radioFrame([event], false));
  await act(async () => {});
  const options = audio.play.mock.calls[0][2];
  expect(options.workloadValid()).toBe(true);
  send(sockets[0], radioFrame([], false));
  expect(options.workloadValid()).toBe(false);
  expect(options.whilePlaying).toBeUndefined();
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/render'))).toBe(false);
});

test('settings respond immediately while saving and roll back when the server rejects them', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  let resolve, saving;
  global.fetch.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  act(() => { saving = result.current.changeSettings({ pit_box_enabled: true }); });
  expect(result.current.settings.pit_box_enabled).toBe(true);
  expect(result.current.settingsBusy).toBe(true);
  await waitFor(() => expect(resolve).toBeDefined());
  await act(async () => { resolve({ ok: false, status: 500, json: async () => ({ detail: '스포터 설정을 적용하지 못했습니다.' }) }); await saving; });
  expect(result.current.settings.pit_box_enabled).toBe(false);
  expect(result.current.settingsBusy).toBe(false);
  expect(result.current.error).toContain('설정을 적용하지 못했습니다');
  expect(localStorage.getItem('iracing.spotter.settings')).toBeNull();
});

test.each(['ready', 'reconnect', 'hidden', 'inactive', 'no drill', 'bad timestamp', 'replay', 'occupied', 'own run changed'])(
  'drill cue history stays silent after %s until a new current event', async gap => {
    jest.useFakeTimers();
    jest.setSystemTime(1000000);
    playBeep.mockClear();
    const view = renderHook(() => useSpotter(fixtureApi, audio));
    await enable(view.result);
    const tone = (serial, patch = {}) => frame(1, null, {
      radio: { connected: true, run_id: 'run', events: [] },
      drill: { active: true, serial, events: [{ serial, kind: 'brake_beep' }] }, ...patch });
    const first = sockets[0];
    send(first, tone(1));
    if (gap === 'reconnect') {
      act(() => first.onclose());
      await act(async () => { jest.advanceTimersByTime(1010); });
      expect(sockets).toHaveLength(2);
    }
    if (gap === 'hidden') jest.setSystemTime(Date.now() + 601);
    if (gap === 'inactive') send(first, tone(1, { active: false }));
    if (gap === 'no drill') send(first, tone(1, { drill: null }));
    if (gap === 'bad timestamp') send(first, tone(2, { sent_at: 'bad' }));
    const patch = {
      ready: { type: 'ready' }, replay: { link_state: 'REPLAY' },
      occupied: { raw_state: 2 }, 'own run changed': { radio: { connected: true, run_id: 'other', events: [] } },
    }[gap] || {};
    const socket = sockets.at(-1);
    send(socket, tone(2, patch));
    expect(playBeep).not.toHaveBeenCalled();
    send(socket, tone(2));
    send(socket, tone(3));
    expect(playBeep).toHaveBeenCalledTimes(1);
    view.unmount();
  });

test.each([
  ['overlap disabled', false, true], ['overlap enabled', true, false],
  ['old source', false, false], ['stale', false, false], ['new run', false, false],
  ['invalid serial', false, false], ['reset serial', false, false], ['fresh connection', false, false],
  ['no baseline', false, false], ['lost radio', false, false], ['invalid link', false, false],
])('a drill cue after traffic requires continuity and a fresh serial (%s)', async (gap, overlap, mayStart) => {
  jest.useFakeTimers();
  jest.setSystemTime(1000000);
  playBeep.mockClear();
  let blocked = false;
  audio.setPriorityGate.mockImplementation(value => { blocked = value; });
  audio.isPriorityBlocked = () => blocked;
  localStorage.setItem('iracing.spotter.settings', JSON.stringify({ alerts: { overlap } }));
  const view = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(view.result);
  const sendCue = (serial, raw = 1, patch = {}) => {
    jest.setSystemTime(Date.now() + 33);
    send(sockets[0], frame(raw, null, {
      sent_at: (Date.now() - 12) / 1000, link_state: 'DRIVING',
      radio: { connected: true, run_id: 'run', events: [], source_age_s: .018 },
      drill: { active: true, serial, cue_serial: serial, events: [{ serial, kind: 'brake_beep', expires_in_ms: 195 }] },
      ...patch,
    }));
  };
  if (gap !== 'no baseline') {
    sendCue(1);
    sendCue(2);
    expect(playBeep).toHaveBeenCalledTimes(1);
  }
  const patch = {
    'old source': { radio: { connected: true, run_id: 'run', source_age_s: .6, events: [] } },
    'new run': { run_id: 'other', radio: { connected: true, run_id: 'other', events: [] } },
    'lost radio': { radio: { connected: false, run_id: 'run', events: [] } },
    'invalid link': { link_state: 'OFF_TRACK' },
    'fresh connection': { type: 'ready' },
  }[gap];
  sendCue(gap === 'invalid serial' ? 2.5 : gap === 'reset serial' ? 1 : 3, 2, patch);
  if (gap !== 'no baseline') expect(playBeep.mock.calls[0][1].signal.aborted).toBe(true);
  expect(playBeep).toHaveBeenCalledTimes(gap === 'no baseline' ? 0 : 1);
  playBeep.mockClear();
  if (gap === 'stale') jest.setSystemTime(Date.now() + 567);
  sendCue(4);
  sendCue(4);
  expect(playBeep).toHaveBeenCalledTimes(mayStart ? 1 : 0);
  sendCue(5, 2);
  sendCue(5);  // a cue seen during traffic may never be re-used
  sendCue(6);
  expect(playBeep).toHaveBeenCalledTimes(mayStart ? 2 : 1);
  view.unmount();
});

test('withdrawn practice cues lose their pending output even if no new beep was issued', async () => {
  jest.useFakeTimers();
  jest.setSystemTime(1000000);
  playBeep.mockClear();
  const view = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(view.result);
  const tone = (serial, events) => frame(1, null, {
    sent_at: (Date.now() - 25) / 1000,
    drill: { active: true, serial, cue_serial: events.length ? serial : null, events } });
  send(sockets[0], tone(1, []));
  send(sockets[0], tone(2, [{ serial: 2, kind: 'throttle_beep', expires_in_ms: 180 }]));
  expect(playBeep).toHaveBeenCalledTimes(1);
  const { valid, signal, startDeadline } = playBeep.mock.calls[0][1];
  expect(startDeadline).toBe(Date.now() + 154);
  expect(valid()).toBe(true);
  send(sockets[0], tone(2, []));
  expect(valid()).toBe(false);
  expect(signal.aborted).toBe(true);
  send(sockets[0], tone(3, [{ serial: 3, kind: 'brake_beep', expires_in_ms: 25 }]));
  expect(playBeep).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('corner drill beeps sound for new events only, on the radio output device', async () => {
  playBeep.mockClear();
  const { result } = renderHook(() => useSpotter(fixtureApi, { ...audio, outputId: 'headset', volume: 0.7 }));
  await enable(result);
  const drill = (serial, events) => frame(1, null, { drill: { active: true, serial, events } });
  send(sockets[0], drill(3, [{ serial: 3, kind: 'end_beep' }]));                 // already there when connecting
  expect(playBeep).not.toHaveBeenCalled();
  send(sockets[0], drill(5, [{ serial: 3, kind: 'end_beep' }, { serial: 4, kind: 'brake_beep', step: 2, last: false }, { serial: 5, kind: 'brake_beep', step: 3, last: true }]));
  expect(playBeep.mock.calls.map((call) => call[0])).toEqual(['brake_beep', 'brake_point']);
  const { outputId, volume, muted, valid, signal, startDeadline } = playBeep.mock.calls[0][1];
  expect({ outputId, volume, muted }).toEqual({ outputId: 'headset', volume: 0.7, muted: false });
  expect(valid()).toBe(true); expect(signal.aborted).toBe(false); expect(startDeadline).toBeGreaterThan(Date.now());
  send(sockets[0], drill(5, [{ serial: 5, kind: 'brake_beep', step: 3, last: true }]));    // the same frame again
  expect(playBeep).toHaveBeenCalledTimes(2);
});

test('closing the tab while the spotter is on asks first, and not once it is off', async () => {
  const leave = () => { const event = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(event); return event.defaultPrevented; };
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  expect(leave()).toBe(false);
  await enable(result);
  expect(result.current.enabled).toBe(true);
  expect(leave()).toBe(true);
  await enable(result);
  expect(leave()).toBe(false);
});


test.each([['lap_time', 'spotter', 'spotter', undefined], ['repair_detail', 'race', 'pitwall', undefined], ['drill_ready', 'coach', 'pitwall', undefined], ['pit_soon', 'strategy', 'pitwall', undefined], ['formation_brief', 'spotter', 'spotter', 1.15]])('radio %s selects the speaker channel and preserves formation speed', async (key, engineer, channel, rate) => {
  const event = radioEvent(key, { engineer, priority: 2 });
  global.fetch = jest.fn(async url => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event, audio_parts: ['first', 'second'] } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith(['first', 'second'], 'audio/mpeg', expect.objectContaining({ channel, rate })));
});

describe('partially prepared radio calls', () => {
  const originalAudio = global.Audio;
  let players;
  beforeEach(() => {
    players = [];
    localStorage.setItem('iracing.voice.playback', JSON.stringify({ rate: 1.4, spotterRate: 1.05, pitwallRate: 1.2 }));
    global.Audio = jest.fn((src) => {
      const player = { src, pause: jest.fn(), play: jest.fn(async () => {}) };
      players.push(player); return player;
    });
  });
  afterEach(() => { global.Audio = originalAudio; });

  test.each([
    ['disable', false], ['disable', true], ['immediate lap', false],
  ])('%s interrupts a started position exactly once (multipart=%s)', async (action, multipart) => {
    const recordDelivery = jest.fn();
    const position = radioEvent('position', { speech_required_s: 3 });
    const lap = radioEvent('lap_time', { serial: 2, immediate: true, expires_in_ms: 2000 });
    global.fetch = jest.fn(async url => ({ ok: true, json: async () => {
      if (!url.endsWith('/render')) return manifest;
      if (multipart) return { event: position, audio_parts: ['rank', 'detail'] };
      return { event: {}, audio_base64: url.includes('lap_time') ? 'lap' : 'rank', audio_timing: lapTiming };
    } }));
    const { result } = renderHook(() => useSpotter(fixtureApi, useAudioOutput(), { recordDelivery }));
    const statuses = () => recordDelivery.mock.calls.filter(([row]) => row.event_id === position.id).map(([, status]) => status);
    await enable(result);
    await act(async () => send(sockets[0], radioFrame([position])));
    expect(statuses()).toEqual(['started']);
    if (multipart) await act(async () => players[0].onended());
    const active = players[multipart ? 1 : 0];
    const lateEnd = active.onended;
    if (action === 'immediate lap') await act(async () => send(sockets[0], radioFrame([position, lap])));
    else await act(async () => result.current.toggle());
    expect(active.pause).toHaveBeenCalledTimes(1);
    await act(async () => lateEnd());
    await act(async () => send(sockets[0], radioFrame([position])));
    expect(statuses()).toEqual(['started', 'interrupted']);
    expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(1);
    expect(players).toHaveLength(multipart || action === 'immediate lap' ? 2 : 1);
    if (action === 'immediate lap') {
      expect(players[1].src).toBe('data:audio/mpeg;base64,lap');
      expect(players[1].play).toHaveBeenCalledTimes(1);
    }
  });

  test('disabling the spotter leaves another priority zero report playing', async () => {
    const onStatus = jest.fn();
    const { result } = renderHook(() => {
      const output = useAudioOutput();
      return { ...useSpotter(fixtureApi, output), play: output.play };
    });
    await enable(result);
    await act(async () => result.current.play('fuel', 'audio/mpeg', { priority: 0, routineReport: true, onStatus }));
    await act(async () => result.current.toggle());
    expect(players[0].pause).not.toHaveBeenCalled();
    await act(async () => players[0].onended());
    expect(onStatus.mock.calls.map(([status]) => status)).toEqual(['started', 'completed']);
  });

  test.each([
    ['spotter', ['lap'], 1.05], ['race', ['lap'], 1.2], ['spotter', ['lap', 'position'], 1.4],
  ])('%s plays the retained %j clips at the rate for their actual count and logs omissions', async (engineer, parts, rate) => {
    const recordDelivery = jest.fn();
    const event = radioEvent('lap_time', { engineer, speech_parts: ['lap', 'pace', 'position'] });
    global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/render')
      ? { event, audio_parts: parts, audio_base64: 'unused-fallback', dropped_parts: 3 - parts.length } : manifest }));
    const { result } = renderHook(() => useSpotter(fixtureApi, useAudioOutput(), { recordDelivery }));
    await enable(result);
    send(sockets[0], radioFrame([event]));
    await waitFor(() => expect(players[0]?.play).toHaveBeenCalledTimes(1));
    expect(players[0].src).toBe('data:audio/mpeg;base64,lap');
    expect(players[0].playbackRate).toBe(rate);
    expect(players[0].preservesPitch).toBe(true);
    await waitFor(() => expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({
      event_id: event.id, dropped_parts: 3 - parts.length,
    }), 'started', ''));
    for (let index = 0; index < parts.length; index += 1) {
      if (index > 0) {
        await waitFor(() => expect(players[index]?.play).toHaveBeenCalledTimes(1));
        expect(players[index].src).toBe(`data:audio/mpeg;base64,${parts[index]}`);
        expect(players[index].playbackRate).toBe(rate);
      }
      await act(async () => players[index].onended());
    }
    expect(players).toHaveLength(parts.length);
    expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ dropped_parts: 3 - parts.length }), 'completed', '');
    expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(1);
  });
});

test('prepared omissions survive waiting, interruption retries, and a late completion after queue removal', async () => {
  const recordDelivery = jest.fn(), event = radioEvent('lap_time', { brief: true });
  let clock = 1000000;
  const now = jest.spyOn(Date, 'now').mockImplementation(() => clock);
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/render')
    ? { event, audio_parts: ['lap', 'position'], audio_base64: 'lap', dropped_parts: 1 } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  try {
    await enable(result);
    send(sockets[0], radioFrame([event], false));
    await act(async () => {});
    expect(audio.play).not.toHaveBeenCalled();
    send(sockets[0], radioFrame([event]));
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
    act(() => audio.play.mock.calls[0][2].onStatus('interrupted', 'preempted'));
    clock += 2000;
    send(sockets[0], radioFrame([event]));
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(2));
    send(sockets[0], radioFrame([]));
    act(() => audio.play.mock.calls[1][2].onStatus('completed'));
    expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(1);
    expect(recordDelivery.mock.calls.map(([details, status]) => [details.dropped_parts, status])).toEqual([
      [1, 'started'], [1, 'interrupted'], [1, 'started'], [1, 'completed'],
    ]);
  } finally { now.mockRestore(); }
});

test('prepared omissions are retained when the driver mutes before playback', async () => {
  const recordDelivery = jest.fn(), event = radioEvent('lap_time');
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/render')
    ? { event, audio_parts: ['lap'], audio_base64: 'lap', dropped_parts: 2 } : manifest }));
  const { result, rerender } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([event], false));
  await act(async () => {});
  audio.muted = true; rerender();
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ dropped_parts: 2 }), 'muted', 'volume_or_mute'));
  expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/render'))).toHaveLength(1);
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(1);
});

test('prepared omissions remain in cancelled delivery logs before any playback', async () => {
  const recordDelivery = jest.fn(), event = radioEvent('lap_time');
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => url.endsWith('/render')
    ? { event, audio_parts: ['lap'], audio_base64: 'lap', dropped_parts: 2 } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([event], false));
  await act(async () => {});
  send(sockets[0], radioFrame([], false));
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ dropped_parts: 2 }), 'cancelled', 'condition_or_session_changed');
  expect(audio.play).not.toHaveBeenCalled();
});

test('missing essential audio still fails preparation without playing or acknowledging', async () => {
  const recordDelivery = jest.fn(), event = radioEvent('lap_time');
  global.fetch = jest.fn(async url => ({ ok: !url.endsWith('/render'), json: async () => url.endsWith('/render')
    ? { detail: '필수 랩타임 음성 없음' } : manifest }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { recordDelivery }));
  await enable(result);
  send(sockets[0], radioFrame([event]));
  await waitFor(() => expect(result.current.error).toBe('필수 랩타임 음성 없음'));
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({ event_id: event.id }), 'failed', 'audio_preparation');
  expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/ack'))).toBe(false);
});

test.each([
  ['pit wall only', false, true, true, false],
  ['spotter only', true, false, true, true],
  ['both with rival disabled', true, true, false, false],
  ['both with rival enabled', true, true, true, true],
])('post-pass rival follows the spotter selection (%s)', async (_, enableSpotter, wall, selected, hearRival) => {
  localStorage.setItem('iracing.spotter.settings', JSON.stringify({ alerts: { class_pass_rival: selected } }));
  const { result } = renderHook(() => useSpotter(fixtureApi, audio, { specialists: wall, racePlanEnabled: wall }));
  if (enableSpotter) await enable(result);
  await waitFor(() => expect(result.current.voiceSelectionReady).toBe(true));
  const socket = sockets.at(-1);
  const rival = radioEvent('class_pass_rival', { alert_categories: ['spotter.class_pass_rival'], expires_in_ms: 4000 });
  const plan = radioEvent('pack_fight', { id: 'run:plan', group: 'race_plan', serial: 2, engineer: 'race' });
  global.fetch = jest.fn(async url => ({ ok: true, json: async () => ({
    event: {}, audio_base64: url.includes('class_pass_rival') ? 'rival' : 'plan',
  }) }));
  await act(async () => send(socket, radioFrame([rival, plan])));
  const spoken = hearRival ? 'rival' : 'plan';
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith(spoken, 'audio/mpeg', expect.objectContaining({
    channel: hearRival ? 'spotter' : 'pitwall',
  })));
  expect(fetch.mock.calls.some(([url]) => url.includes('class_pass_rival'))).toBe(hearRival);
  const playback = audio.play.mock.calls[0][2];
  expect(playback.valid()).toBe(true);
  await act(async () => send(socket, radioFrame([])));
  expect(playback.valid()).toBe(false);
});

test('post-pass rival rechecks available media time and raw overlap just before sound', async () => {
  const { result } = renderHook(() => useSpotter(fixtureApi, audio));
  await enable(result);
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ event: {}, audio_base64: 'rival' }) }));
  const rival = radioEvent('class_pass_rival');
  await act(async () => send(sockets[0], radioFrame([rival])));
  const playback = audio.play.mock.calls[0][2];
  expect(playback.confirmAudible).toBe(true);
  const closing = radioFrame([{ ...rival, class_pass_contact_at: 105 }]);
  closing.radio.session_time = 103;
  await act(async () => send(sockets[0], closing));
  expect(playback.windowSeconds()).toBeGreaterThan(1.5);
  expect(playback.windowSeconds()).toBeLessThanOrEqual(2);
  await act(async () => send(sockets[0], { ...closing, raw_state: 3 }));
  expect(playback.valid()).toBe(false);
});

test.each(['preempted', 'nearby_car'])('interrupted routine position is not restarted after %s', async reason => {
  const event = radioEvent('position');
  global.fetch = jest.fn(async url => ({ ok: true, json: async () =>
    url.endsWith('/render') ? { event, audio_base64: 'position-audio', audio_timing: lapTiming } : manifest }));
  let clock = 1000000;
  const now = jest.spyOn(Date, 'now').mockImplementation(() => clock);
  const { result, unmount } = renderHook(() => useSpotter(fixtureApi, audio));
  try {
    await enable(result);
    send(sockets[0], radioFrame([event]));
    await waitFor(() => expect(audio.play).toHaveBeenCalledTimes(1));
    expect(audio.play.mock.calls[0][2]).toMatchObject({ priority: 0, routineReport: true });
    act(() => audio.play.mock.calls[0][2].onStatus('interrupted', reason));
    clock += 2000;
    await act(async () => send(sockets[0], radioFrame([event])));
    expect(audio.play).toHaveBeenCalledTimes(1);
    expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/ack'))).toHaveLength(1);
  } finally { now.mockRestore(); unmount(); }
});
