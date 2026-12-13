import { act, renderHook } from '@testing-library/react';
import useTireVoice from './useTireVoice';

const event = {id:'tire-event-1',key:'pressure_high_FL',text:'왼쪽 앞 타이어 압력 높음.',quiet:true,remaining_s:12};
const status = patch => ({version:1,voice_enabled:true,enabled:false,running:true,voice_event:event,...patch});
const response = data => ({ok:true,json:async()=>data});
const makeOutput = patch => ({standby:false,muted:false,volume:1,isPlaying:false,audioBusy:()=>false,
  isPriorityBlocked:()=>false,play:jest.fn(async (audio,mime,options)=>{ options.onStatus('started');return true; }),...patch});
const settle = () => act(async()=>{for(let i=0;i<20;i+=1) await Promise.resolve();});

beforeEach(()=>jest.useFakeTimers());
afterEach(()=>jest.useRealTimers());

test('voice only uses the shared pitwall output and acknowledges actual start',async()=>{
  const output=makeOutput(),recordDelivery=jest.fn();
  const fetcher=jest.fn(async url=>response(url.includes('/render')?{event,audio_base64:'cached-audio'}:status()));
  const view=renderHook(()=>useTireVoice('http://local','iracing',output,{recordDelivery},fetcher));
  await settle();
  expect(output.play).toHaveBeenCalledWith('cached-audio','audio/mpeg',expect.objectContaining({channel:'pitwall',interrupt:false,priority:0}));
  expect(fetcher).toHaveBeenCalledWith('http://local/api/tire-overlay/voice/tire-event-1/ack?game=iracing',{method:'POST'});
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({engineer:'coach',key:'tire_pressure_high_FL'}),'started',undefined);
  await act(async()=>jest.advanceTimersByTime(1000));await settle();
  expect(output.play).toHaveBeenCalledTimes(1);view.unmount();
});

test('tire playback results belong to the explicitly linked driving session',async()=>{
  const output=makeOutput(),recordDelivery=jest.fn();
  const fetcher=jest.fn(async url=>response(url.includes('/render')
    ?{event:{...event,run_id:'actual-driving-run'},audio_base64:'cached-audio'}:status()));
  const view=renderHook(()=>useTireVoice('', 'iracing', output, {recordDelivery}, fetcher));
  await settle();
  expect(recordDelivery).toHaveBeenCalledWith(expect.objectContaining({run_id:'actual-driving-run'}),'started',undefined);
  view.unmount();
});

test.each([{standby:true},{muted:true},{volume:0},{isPlaying:true},{audioBusy:()=>true},{isPriorityBlocked:()=>true}])('busy or inactive audio owner never overlaps other radio: %p',async patch=>{
  const output=makeOutput(patch),fetcher=jest.fn(async()=>response(status()));
  const view=renderHook(()=>useTireVoice('', 'iracing', output, {}, fetcher));
  await settle();expect(output.play).not.toHaveBeenCalled();expect(fetcher).toHaveBeenCalledTimes(1);view.unmount();
});

test('missing prepared audio is skipped without requesting synthesis or ack',async()=>{
  const output=makeOutput(),fetcher=jest.fn(async url=>response(url.includes('/render')?{event:null,missing_prepared_audio:true}:status()));
  const view=renderHook(()=>useTireVoice('', 'iracing', output, {}, fetcher));
  await settle();await act(async()=>jest.advanceTimersByTime(1000));await settle();
  expect(fetcher.mock.calls.filter(([url])=>url.includes('/render'))).toHaveLength(1);
  expect(fetcher.mock.calls.some(([url])=>/ack|prepare|synth/.test(url))).toBe(false);
  expect(output.play).not.toHaveBeenCalled();view.unmount();
});

test('recovered state or changed context after audio preparation cancels playback',async()=>{
  const output=makeOutput();let polls=0;
  const fetcher=jest.fn(async url=>response(url.includes('/render')?{event,audio_base64:'cached'}:status({voice_event:++polls===1?event:null})));
  const view=renderHook(()=>useTireVoice('', 'iracing',output,{},fetcher));
  await settle();expect(output.play).not.toHaveBeenCalled();view.unmount();
});

test('switching games aborts old rendering and ignores a response that ignores abort',async()=>{
  const output=makeOutput();let finish,oldSignal;
  const fetcher=jest.fn(async(url,options)=>{
    if(url.includes('/render')){oldSignal=options.signal;return new Promise(resolve=>{finish=resolve;});}
    return response(url.includes('game=lmu')?status({voice_enabled:false,voice_event:null}):status());
  });
  const view=renderHook(({game})=>useTireVoice('',game,output,{},fetcher),{initialProps:{game:'iracing'}});
  await settle();expect(finish).toBeDefined();view.rerender({game:'lmu'});await settle();
  expect(oldSignal.aborted).toBe(true);
  await act(async()=>finish(response({event,audio_base64:'late'})));await settle();
  expect(output.play).not.toHaveBeenCalled();view.unmount();
});

const tick = async ms => { await act(async () => jest.advanceTimersByTime(ms)); await settle(); };
const renders = fetcher => fetcher.mock.calls.filter(([url]) => url.includes('/render'));
const acks = fetcher => fetcher.mock.calls.filter(([url]) => url.includes('/ack'));
const preparedFetcher = (current = () => event) => jest.fn(async url => {
  const value = current();
  return response(url.includes('/render') ? { event: value, audio_base64: `prepared-${value.id}` } : status({ voice_event: value }));
});

test.each(['false', 'reject', 'failed-callback'])('prestart %s rerenders after 250ms and ACKs one actual start', async failure => {
  const output = makeOutput(), fetcher = preparedFetcher(), delivery = jest.fn();
  let oldStatus;
  output.play.mockImplementationOnce(async (_audio, _mime, options) => {
    oldStatus = options.onStatus;
    if (failure === 'reject') throw Error('transient native route');
    if (failure === 'failed-callback') { options.onStatus('failed', 'output_routing'); options.onStatus('failed', 'output_routing'); }
    return false;
  });
  output.play.mockImplementation(async (_audio, _mime, options) => {
    expect(options.valid()).toBe(true); expect(options.workloadValid()).toBe(true);
    options.onStatus('started'); options.onStatus('started');
    options.onStatus('interrupted', 'preempted'); options.onStatus('failed', 'late'); return true;
  });
  const view = renderHook(() => useTireVoice('', 'iracing', output, { recordDelivery: delivery }, fetcher));
  await settle(); expect(renders(fetcher)).toHaveLength(1); expect(acks(fetcher)).toHaveLength(0);
  await tick(249); expect(renders(fetcher)).toHaveLength(1);
  await tick(1); expect(renders(fetcher)).toHaveLength(2); expect(acks(fetcher)).toHaveLength(1);
  act(() => oldStatus('started')); await tick(3000);
  expect(output.play).toHaveBeenCalledTimes(2); expect(acks(fetcher)).toHaveLength(1);
  expect(delivery.mock.calls.filter(([, value]) => value === 'started')).toHaveLength(1); view.unmount();
});

test.each([true, false])('original expiry and two retry budget stay bounded success=%s', async success => {
  jest.setSystemTime(1000000);
  const at = [], output = makeOutput(), fetcher = preparedFetcher();
  output.play.mockImplementation(async (_a, _m, options) => {
    at.push(Date.now());
    if (success && at.length === 3) { options.onStatus('started'); return true; }
    options.onStatus('failed', 'playback_start_timeout'); return false;
  });
  const view = renderHook(() => useTireVoice('', 'lmu', output, {}, fetcher));
  await settle(); await tick(250); await tick(999); expect(at).toEqual([1000000, 1000250]);
  await tick(1); expect(at).toEqual([1000000, 1000250, 1001250]);
  await tick(10000); expect(renders(fetcher)).toHaveLength(3); expect(acks(fetcher)).toHaveLength(success ? 1 : 0);
  expect(fetcher.mock.calls.every(([url]) => url.includes('game=lmu'))).toBe(true); view.unmount();
});

test('constant server remaining time never renews the first local expiry during backoff', async () => {
  const output = makeOutput({ play: jest.fn(async () => false) });
  const fetcher = preparedFetcher(() => ({ ...event, remaining_s: .4 }));
  const view = renderHook(() => useTireVoice('', 'iracing', output, {}, fetcher));
  await settle(); await tick(250); expect(renders(fetcher)).toHaveLength(2);
  await tick(1000); await tick(4000); expect(renders(fetcher)).toHaveLength(2); expect(acks(fetcher)).toHaveLength(0);
  view.unmount();
});

test.each(['mute', 'busy', 'priority', 'post-pit-off', 'expiry', 'game', 'run', 'selection', 'host', 'unmount'])(
  'a pending native start revalidates current %s before callback and ACK', async change => {
    let finish, currentEvent = { ...event, run_id: 'old-run', post_pit: true };
    const output = makeOutput(), fetcher = preparedFetcher(() => currentEvent);
    const playOptions = [];
    output.play.mockImplementation((_a, _m, options) => {
      playOptions.push(options);
      return new Promise(resolve => { finish = () => {
        if (options.valid() && options.workloadValid()) { options.onStatus('started'); resolve(true); }
        else { options.onStatus('cancelled', 'event_cancelled'); resolve(false); }
      }; });
    });
    const props = { game: 'iracing', audio: output, options: { runId: 'old-run', selectionIdentity: 'pack-a', postPit: true } };
    const view = renderHook(({ game, audio, options }) => useTireVoice('', game, audio, options, fetcher), { initialProps: props });
    await settle(); expect(playOptions).toHaveLength(1);
    if (change === 'mute') view.rerender({ ...props, audio: { ...output, muted: true } });
    if (change === 'busy') view.rerender({ ...props, options: { ...props.options, busy: true } });
    if (change === 'priority') view.rerender({ ...props, audio: { ...output, isPriorityBlocked: () => true } });
    if (change === 'post-pit-off') view.rerender({ ...props, options: { ...props.options, postPit: false } });
    if (change === 'expiry') await tick(12000);
    if (change === 'game') { currentEvent = null; view.rerender({ ...props, game: 'lmu' }); }
    if (change === 'run') { currentEvent = null; view.rerender({ ...props, options: { ...props.options, runId: 'next-run' } }); }
    if (change === 'selection') { currentEvent = null; view.rerender({ ...props, options: { ...props.options, selectionIdentity: 'pack-b' } }); }
    if (change === 'host') view.rerender({ ...props, audio: { ...output, standby: true } });
    if (change === 'unmount') view.unmount();
    expect(playOptions[0].valid()).toBe(false);
    await act(async () => finish()); await settle();
    expect(acks(fetcher)).toHaveLength(0);
    if (change !== 'unmount') view.unmount();
  });

test('concurrent host polls release old reservation and ignore its late started callback', async () => {
  const output = makeOutput(), fetcher = preparedFetcher(); let oldStatus, finish;
  output.play.mockImplementationOnce((_a, _m, options) => {
    oldStatus = options.onStatus; return new Promise(resolve => { finish = resolve; });
  });
  const view = renderHook(({ audio }) => useTireVoice('', 'iracing', audio, {}, fetcher), { initialProps: { audio: output } });
  await settle(); await tick(1000); expect(renders(fetcher)).toHaveLength(1);
  view.rerender({ audio: { ...output, standby: true } }); await settle(); expect(acks(fetcher)).toHaveLength(0);
  view.rerender({ audio: output }); await settle(); expect(renders(fetcher)).toHaveLength(2); expect(acks(fetcher)).toHaveLength(1);
  act(() => oldStatus('started')); await act(async () => finish(false)); await settle(); await tick(1000);
  expect(renders(fetcher)).toHaveLength(2); expect(acks(fetcher)).toHaveLength(1); view.unmount();
});

test('initial standby acquires host; started interruption remains consumed across sibling events and host recovery', async () => {
  let current = event;
  const output = makeOutput(), fetcher = preparedFetcher(() => current);
  output.play.mockImplementation(async (_a, _m, options) => { options.onStatus('started'); options.onStatus('interrupted', 'preempted'); return true; });
  const view = renderHook(({ audio }) => useTireVoice('', 'iracing', audio, {}, fetcher), { initialProps: { audio: { ...output, standby: true } } });
  await settle(); expect(renders(fetcher)).toHaveLength(0);
  view.rerender({ audio: output }); await settle(); expect(acks(fetcher)).toHaveLength(1);
  current = { ...event, id: 'sibling', key: 'pressure_high_FR' }; await tick(1000); expect(acks(fetcher)).toHaveLength(2);
  current = event; view.rerender({ audio: { ...output, standby: true } }); await settle();
  view.rerender({ audio: output }); await settle(); await tick(1000);
  expect(renders(fetcher)).toHaveLength(2); expect(acks(fetcher)).toHaveLength(2); view.unmount();
});
