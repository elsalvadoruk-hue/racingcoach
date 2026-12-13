import { act, renderHook, waitFor } from '@testing-library/react';
import useSpotter, { VOICE_SELECTION_TIMEOUT_MS } from './useSpotter';
import useRadioDiagnostics from './useRadioDiagnostics';
import { radioDiagnostic } from './lib/radioDiagnostics';

jest.mock('./lib/voiceLibrary', () => {
  const trackSelection = action => action();
  return { ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
    default: () => ({ revision: 0, trackSelection }) };
});
const originalFetch = global.fetch, originalSocket = global.WebSocket;
let sockets, audio, delivery;
const timing = seconds => ({ version: 1, basis: 'selected_audio_bytes', duration_s: seconds,
  part_seconds: [seconds], part_sha256: ['a'.repeat(64)] });
const candidate = (extra = {}) => ({ id: 'run:1', run_id: 'run', key: 'straight_brief', group: 'straight_brief',
  serial: 1, priority: 1, engineer: 'spotter', text: 'synthetic', expires_in_ms: 4000, ...extra });
const lap = extra => candidate({ key: 'lap_time', group: 'lap_time', immediate: true, brief: true,
  lap_content: 'numeric_only', lap_delivery_key: 'run:lap:3', expires_in_ms: 2000, ...extra });
const frame = (events, radio = {}, extra = {}) => ({ type: 'spotter', active: true, occupied: false,
  raw_state: 1, state: 1, events: [], run_id: 'run', current_key: null, ...extra,
  radio: { connected: true, run_id: 'run', events, quiet: true, brief_quiet: true, workload_in_s: 8, source_age_s: 0,
    speech_hold_s: 0, lap_window: { safe: true, traffic: 'CLEAR' }, traffic: { nearby: [] }, ...radio } });
const send = data => act(() => sockets[0].onmessage({ data: JSON.stringify(data) }));
const response = result => ({ ok: true, status: 200, json: async () => result });
beforeEach(() => {
  localStorage.clear(); sockets = []; delivery = jest.fn();
  global.fetch = jest.fn(async () => response({ voice: 'Fenrir', clips: { test: { audio_base64: 'test' }, left: { audio_base64: 'left' }, right: { audio_base64: 'right' } } }));
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_a, _m, o) => { o.onStatus('started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), volume: 1, muted: false };
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.restoreAllMocks(); jest.useRealTimers(); });
async function start() {
  const view = renderHook(() => useSpotter('http://fixture', audio, { recordDelivery: delivery }));
  await act(async () => view.result.current.toggle());
  return view;
}

test.each(['standard-short-spotter-fenrir@2.5.0', 'synthetic-custom@1'])('%s confirmed missing terminates once without frame retry', async pack => {
  localStorage.setItem('iracing.spotter.settings', JSON.stringify({ voice_packs: { spotter: pack } }));
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: null, missing_custom_audio: true }));
  send(frame([candidate()])); await act(async () => {});
  for (let i = 0; i < 20; i += 1) { send(frame([candidate()])); await act(async () => {}); }
  expect(delivery.mock.calls.filter(c => c[1] === 'cancelled' && c[2] === 'missing_custom_audio')).toHaveLength(1);
  expect(global.fetch).toHaveBeenCalledTimes(1); expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

test('a new pack owns a fresh missing budget and a late old missing result cannot cancel its audio', async () => {
  const view = await start(); let old;
  const manifest = response({ clips: { test: { audio_base64: 'test' } } });
  global.fetch = jest.fn(url => url.includes('/render') ? new Promise(resolve => { old = resolve; }) : Promise.resolve(manifest));
  send(frame([candidate()])); await act(async () => {});
  await act(async () => view.result.current.changeSettings({ voice: 'Algieba' }));
  global.fetch = jest.fn(async () => response({ event: {}, audio_base64: 'new', audio_timing: timing(1) }));
  send(frame([candidate()])); await act(async () => {});
  expect(audio.play).toHaveBeenCalledTimes(1);
  await act(async () => old(response({ event: null, missing_custom_audio: true })));
  expect(delivery.mock.calls.some(c => c[2] === 'missing_custom_audio')).toBe(false);
  expect(audio.cancelPriority).not.toHaveBeenLastCalledWith('missing_custom_audio'); view.unmount();
});

test('network failures have three bounded attempts inside the original deadline', async () => {
  jest.useFakeTimers(); const view = await start();
  global.fetch = jest.fn(async () => { throw Error('synthetic offline'); });
  for (let i = 0; i < 14; i += 1) {
    send(frame([candidate()])); await act(async () => {});
    act(() => jest.advanceTimersByTime(250));
  }
  expect(global.fetch).toHaveBeenCalledTimes(3);
  const failed = delivery.mock.calls.filter(c => c[1] === 'failed');
  expect(failed).toHaveLength(1);
  expect(failed[0][0].waiting.preparation).toMatchObject({ requests: 3, responses: 0, media_attempts: 0, status: 'network_error' });
  expect(failed[0][0].waiting.preparation.response_ms).toBeUndefined(); view.unmount();
});

test('three request timeouts release their slots without extending the event deadline', async () => {
  jest.useFakeTimers(); const view = await start();
  global.fetch = jest.fn(() => new Promise(() => {}));
  for (let i = 0; i < 108; i += 1) {
    send(frame([candidate({ expires_in_ms: 29000 })]));
    await act(async () => jest.advanceTimersByTime(250));
  }
  expect(global.fetch).toHaveBeenCalledTimes(3);
  const failed = delivery.mock.calls.filter(c => c[1] === 'failed');
  expect(failed).toHaveLength(1); expect(failed[0][2]).toBe('audio_preparation_timeout');
  expect(failed[0][0].waiting.preparation).toMatchObject({ requests: 3, responses: 0, status: 'request_timeout' });
  expect(failed[0][0].waiting.preparation.response_ms).toBeUndefined(); view.unmount();
});

test('media failures have distinct real play attempts and stop at the existing budget', async () => {
  jest.useFakeTimers(); const view = await start();
  global.fetch = jest.fn(async () => response({ event: {}, audio_base64: 'ready', audio_timing: timing(1) }));
  audio.play = jest.fn(async (_a, _m, options) => { options.onStatus('failed', 'media_error'); return false; });
  for (let i = 0; i < 14; i += 1) {
    send(frame([candidate()])); await act(async () => {});
    act(() => jest.advanceTimersByTime(250));
  }
  expect(audio.play).toHaveBeenCalledTimes(3);
  const failed = delivery.mock.calls.filter(c => c[1] === 'failed');
  expect(failed).toHaveLength(3);
  expect(failed.at(-1)[0].waiting.preparation).toMatchObject({ requests: 3, responses: 3, media_attempts: 3 });
  expect(new Set(audio.play.mock.calls.map(c => c[2].diagnostics.attempt_id)).size).toBe(3);
  view.unmount();
});

test('a late previous run render cannot start after the new run owns the queue', async () => {
  const view = await start(); let finish;
  global.fetch = jest.fn(() => new Promise(resolve => { finish = resolve; }));
  send(frame([lap()])); await act(async () => {});
  send(frame([], { run_id: 'new-run' }, { run_id: 'new-run' }));
  await act(async () => finish(response({ event: {}, audio_base64: 'old', audio_timing: timing(1) })));
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('rear-only rejects pace multipart and control advice still holds in the same battle', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: {}, audio_parts: ['lap', 'pace'], audio_timing: {
    ...timing(2), part_seconds: [1, 1], part_sha256: ['a'.repeat(64), 'b'.repeat(64)] } }));
  const rear = { traffic: { nearby: [{ side: 'behind', close: true }] }, lap_window: { safe: true, traffic: 'REAR_ONLY' } };
  send(frame([lap()], rear)); await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled();
  global.fetch.mockClear();
  send(frame([candidate({ id: 'run:control', key: 'control_tc_more', group: 'control_advice' })], rear));
  await act(async () => {}); expect(global.fetch).not.toHaveBeenCalled(); view.unmount();
});

test('started deferred lap never restarts after safety preemption or original reappearance', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: { lap_content: 'numeric_only' }, audio_base64: 'lap', audio_timing: timing(1) }));
  const deferred = lap({ immediate: false, deferred_lap: true, id: 'run:deferred', key: 'lap_time_deferred' });
  send(frame([deferred])); await act(async () => {});
  act(() => audio.play.mock.calls[0][2].onStatus('interrupted', 'higher_priority'));
  send(frame([deferred, lap()])); await act(async () => {});
  expect(audio.play).toHaveBeenCalledTimes(1); view.unmount();
});

test.each([{ busy: true }, { event: null, pending: true }])('transient %j is paced across repeated fresh frames', async result => {
  const view = await start();
  global.fetch = jest.fn(async () => response(result));
  for (let i = 0; i < 20; i += 1) { send(frame([candidate()])); await act(async () => {}); }
  expect(global.fetch).toHaveBeenCalledTimes(1);
  expect(delivery).not.toHaveBeenCalled(); view.unmount();
});

test('rear-only lap uses actual clip length and remains subject to current workload', async () => {
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: { lap_content: 'numeric_only' }, audio_base64: 'lap', audio_timing: timing(1) }));
  send(frame([lap()], { traffic: { nearby: [{ side: 'behind', close: true }] }, lap_window: { safe: true, traffic: 'REAR_ONLY' } }));
  await act(async () => {});
  expect(audio.play).toHaveBeenCalledTimes(1);
  const options = audio.play.mock.calls[0][2];
  send(frame([], { quiet: false, brief_quiet: false, lap_window: { safe: false, traffic: 'REAR_ONLY' } }));
  expect(options.workloadValid()).toBe(false); view.unmount();
});

test.each([
  ['braking', { lap_window: { safe: false, traffic: 'CLEAR' }, quiet: false, brief_quiet: false }, timing(1)],
  ['coverage unknown', { lap_window: { safe: true, traffic: 'UNKNOWN' } }, timing(1)],
  ['window too short', { workload_in_s: .5 }, timing(2)],
  ['missing actual duration', {}, undefined],
])('immediate lap holds for %s', async (_name, radio, measured) => {
  const view = await start();
  global.fetch = jest.fn(async () => response({ event: { lap_content: 'numeric_only' }, audio_base64: 'lap', audio_timing: measured }));
  send(frame([lap()], radio)); await act(async () => {});
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('late ready response rechecks current safety before play', async () => {
  const view = await start(); let resolve;
  global.fetch = jest.fn(() => new Promise(done => { resolve = done; }));
  send(frame([lap()])); await waitFor(() => expect(resolve).toBeDefined());
  send(frame([lap()], { lap_window: { safe: false, traffic: 'BLOCKED' } }));
  await act(async () => resolve(response({ event: { lap_content: 'numeric_only' }, audio_base64: 'lap', audio_timing: timing(1) })));
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test.each(['position','control_tc_more','fuel_low','pit_enter'])('non-minimal %s retains busy recovery beyond three attempts', async key => {
  const view = await start(); let count = 0;
  global.fetch = jest.fn(async () => response(++count <= 4 ? {busy:true} : {event:{},audio_base64:'ready',audio_timing:timing(1)}));
  const event = candidate({key,group:'position',expires_in_ms:15000});
  for(let i=0;i<5;i++){send(frame([event]));await act(async()=>{});}
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(delivery.mock.calls.some(c=>c[1]==='failed')).toBe(false);view.unmount();
});
test('non-minimal background unavailable keeps its original two-second wait',async()=>{
  jest.useFakeTimers();let busy=true;audio.audioBusy=()=>busy;const view=await start();
  global.fetch=jest.fn(async()=>response({busy:true,prepared_unavailable:true}));
  const event=candidate({key:'position',group:'position',expires_in_ms:15000});
  send(frame([event]));await act(async()=>{});
  for(let i=0;i<7;i++){await act(async()=>jest.advanceTimersByTime(250));send(frame([event]));await act(async()=>{});}
  expect(global.fetch).toHaveBeenCalledTimes(1);
  busy=false;global.fetch=jest.fn(async()=>response({event:{},audio_base64:'ready',audio_timing:timing(1)}));
  await act(async()=>jest.advanceTimersByTime(250));send(frame([event]));await act(async()=>{});
  expect(audio.play).toHaveBeenCalledTimes(1);view.unmount();
});
test('last busy observation is in the terminal snapshot',async()=>{
  jest.useFakeTimers();const view=await start();global.fetch=jest.fn(async()=>response({busy:true}));
  for(let i=0;i<12;i++){send(frame([candidate()]));await act(async()=>jest.advanceTimersByTime(250));}
  expect(delivery.mock.calls.find(c=>c[1]==='failed')[0].waiting.reasons.render_deferred).toBe(3);view.unmount();
});
test.each(['mixed',undefined])('rear-only refuses single part without numeric semantics %s',async lapContent=>{
  const view=await start();global.fetch=jest.fn(async()=>response({event:{lap_content:lapContent},audio_base64:'pace',audio_timing:timing(1)}));
  send(frame([lap({lap_content:lapContent})],{lap_window:{safe:true,traffic:'REAR_ONLY'}}));await act(async()=>{});
  expect(audio.play).not.toHaveBeenCalled();view.unmount();
});
test('render-selected content is rechecked after CLEAR changes to REAR_ONLY',async()=>{
  const view=await start();let finish;
  global.fetch=jest.fn(()=>new Promise(r=>{finish=r;}));
  send(frame([lap()]));await act(async()=>{});
  send(frame([lap()],{lap_window:{safe:true,traffic:'REAR_ONLY'}}));
  await act(async()=>finish(response({event:{lap_content:'mixed'},audio_base64:'pace',audio_timing:timing(1)})));
  expect(audio.play).not.toHaveBeenCalled();view.unmount();
});
test('in-flight selection blocks information frames and rejects overlapping changes before mutation',async()=>{
  const view=await start();let finish,pending;
  global.fetch=jest.fn(url=>url.includes('/prepare')?new Promise(r=>{finish=r;}):Promise.resolve(response({event:null,missing_custom_audio:true})));
  send(frame([candidate()]));await act(async()=>{});
  act(()=>{pending=view.result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
  await act(async()=>view.result.current.changeSettings({voice:'Schedar'}));
  send(frame([candidate()]));await act(async()=>{});
  expect(global.fetch.mock.calls.filter(c=>c[0].includes('/render'))).toHaveLength(1);
  await act(async()=>{finish(response({clips:{test:{audio_base64:'new'}}}));await pending;});
  expect(view.result.current.voice).toBe('Algieba');
  global.fetch=jest.fn(async()=>response({event:{},audio_base64:'new',audio_timing:timing(1)}));
  send(frame([candidate()]));await act(async()=>{});expect(audio.play).toHaveBeenCalledTimes(1);view.unmount();
});
test('failed selection confirms previous backend pack before releasing the queue',async()=>{
  const view=await start();let calls=0;
  global.fetch=jest.fn(async()=>++calls===1?{ok:false,json:async()=>({detail:'synthetic failed'})}:response({clips:{test:{audio_base64:'old'}}}));
  await act(async()=>view.result.current.changeSettings({voice:'Algieba'}));
  expect(global.fetch).toHaveBeenCalledTimes(2);expect(view.result.current.voice).toBe('Fenrir');
  expect(view.result.current.settingsBusy).toBe(false);expect(view.result.current.enabled).toBe(true);
  expect(view.result.current.error).toBe('synthetic failed');view.unmount();
});
test('selection delay keeps raw ownership and only terminal failure permits the single rollback',async()=>{
  jest.useFakeTimers();const view=await start();const pending=[];let change;
  global.fetch=jest.fn(()=>new Promise(resolve=>pending.push(resolve)));
  act(()=>{change=view.result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
  await act(async()=>jest.advanceTimersByTime(VOICE_SELECTION_TIMEOUT_MS));
  await act(async()=>jest.advanceTimersByTime(VOICE_SELECTION_TIMEOUT_MS));
  expect(pending).toHaveLength(1);expect(global.fetch.mock.calls[0][1].signal).toBeUndefined();
  expect(view.result.current.enabled).toBe(true);expect(view.result.current.settingsBusy).toBe(false);
  expect(view.result.current.selectionSync.status).toBe('delayed');
  await act(async()=>pending[0]({ok:false,status:500,json:async()=>({detail:'terminal failure'})}));
  expect(pending).toHaveLength(2);
  await act(async()=>{pending[1]({ok:false,status:500,json:async()=>({detail:'rollback failed'})});await change;});
  expect(view.result.current.enabled).toBe(false);expect(view.result.current.settingsBusy).toBe(false);
  // Repeated resolution of old raw promises cannot commit clips or voice.
  await act(async()=>pending.forEach(resolve=>resolve(response({clips:{test:{audio_base64:'late'}}}))));
  expect(view.result.current.voice).toBe('Fenrir');view.unmount();
});
test.each(['disable','unmount'])('%s cancels selection without a late commit or retry',async action=>{
  const view=await start();let finish,change;
  global.fetch=jest.fn(()=>new Promise(resolve=>{finish=resolve;}));
  act(()=>{change=view.result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
  if(action==='disable')await act(async()=>view.result.current.toggle());else view.unmount();
  expect(global.fetch.mock.calls[0][1].signal).toBeUndefined();
  await act(async()=>{finish(response({clips:{test:{audio_base64:'late'}}}));await change;});
  expect(global.fetch).toHaveBeenCalledTimes(1);expect(audio.play).not.toHaveBeenCalled();
  if(action==='disable'){expect(view.result.current.enabled).toBe(false);view.unmount();}
});

test.each(['interrupted','failed'])('actual hook same-ID %s restart reaches ACK before batch completed',async firstStatus=>{
  jest.useFakeTimers();jest.setSystemTime(1000000);
  let held=false;audio.audioBusy=()=>held;
  const view=renderHook(()=>{const record=useRadioDiagnostics('http://fixture');return useSpotter('http://fixture',audio,{recordDelivery:record});});
  await act(async()=>view.result.current.toggle());const batches=[],acks=[],attempts=[],callbacks=[];
  global.fetch=jest.fn(async (url,options)=>{
    if(url.endsWith('/radio-delivery'))batches.push(JSON.parse(options.body));
    if(url.endsWith('/ack'))acks.push({url,body:options.body??null});
    return response({event:{},audio_base64:'prepared',audio_timing:timing(1)});
  });
  audio.play=jest.fn(async (_a,_m,o)=>{
    attempts.push(o.diagnostics);callbacks.push(o);
    if(firstStatus==='failed' && attempts.length===1){
      o.onStatus('failed','output_error',radioDiagnostic(o.diagnostics,'play',false,{ended_at:Date.now()/1000}));return false;
    }
    o.onStatus('started','',radioDiagnostic(o.diagnostics,'playing',true,{started_at:Date.now()/1000}));return true;
  });
  const event=candidate({expires_in_ms:20000});
  send(frame([event]));await act(async()=>{});
  if(firstStatus==='interrupted')act(()=>callbacks[0].onStatus('interrupted','preempted',radioDiagnostic(attempts[0],'playing',true,{ended_at:Date.now()/1000})));
  held=true;
  for(let i=0;i<20;i++){await act(async()=>jest.advanceTimersByTime(100));send(frame([event]));await act(async()=>{});}
  held=false;
  send(frame([event]));await act(async()=>{});
  expect(audio.play).toHaveBeenCalledTimes(2);
  expect(attempts[0].attempt_id).not.toBe(attempts[1].attempt_id);
  for(let i=0;i<10;i++){await act(async()=>jest.advanceTimersByTime(100));send(frame([event]));await act(async()=>{});} // flush restarted status with fresh source
  act(()=>callbacks[1].onStatus('completed','ended',radioDiagnostic(attempts[1],'playing',true,{ended_at:Date.now()/1000})));
  await act(async()=>{});
  expect(acks).toHaveLength(1);
  expect(JSON.parse(acks[0].body)).toEqual({status:'completed',playback:expect.objectContaining({attempt_id:attempts[1].attempt_id,started:true})});
  const before=batches.flatMap(b=>b.events).map(e=>({id:e.event_id,run_id:e.run_id,key:e.key,at:e.at,status:e.status,playback:e.playback}));
  expect(before.some(e=>e.status==='completed')).toBe(false);
  await act(async()=>jest.advanceTimersByTime(1000));
  expect(batches.flatMap(b=>b.events).filter(e=>e.status==='completed')).toHaveLength(1);
  view.unmount();
});

test.each(['muted','zero_volume'])('silent brief %s stays locally heard without consuming server Q or media',async kind=>{
  jest.useFakeTimers();jest.setSystemTime(1000000);
  if(kind==='muted')audio.muted=true;else audio.volume=0;
  const view=await start();const event=candidate();
  global.fetch=jest.fn(async()=>response({event:{},audio_base64:'prepared',audio_timing:timing(1)}));
  for(let i=0;i<15;i++){
    send(frame([{...event,expires_in_ms:4000-i*100}]));await act(async()=>{});
    await act(async()=>jest.advanceTimersByTime(100));
  }
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/render'))).toHaveLength(0);
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/ack'))).toHaveLength(0);
  expect(audio.play).not.toHaveBeenCalled();
  const muted=delivery.mock.calls.filter(([,status])=>status==='muted');expect(muted).toHaveLength(1);
  expect(muted[0][0].playback).toMatchObject({stage:'preparation',started:false});
  expect(muted[0][0].playback.started_at).toBeUndefined();
  // No render or media boundary exists in this silent path.
  expect(muted[0][0].waiting.preparation).toBeUndefined();
  expect(view.result.current.view.last_text).toBe('synthetic');view.unmount();
});

test('nonbrief silent consumption retains its bodyless ACK',async()=>{
  audio.muted=true;const view=await start();
  global.fetch=jest.fn(async()=>response({event:{},audio_base64:'prepared'}));
  send(frame([candidate({key:'position',group:'position'})]));await act(async()=>{});
  const ack=global.fetch.mock.calls.filter(([url])=>url.endsWith('/ack'));expect(ack).toHaveLength(1);
  expect(ack[0][1]).toEqual({method:'POST'});expect(audio.play).not.toHaveBeenCalled();view.unmount();
});

