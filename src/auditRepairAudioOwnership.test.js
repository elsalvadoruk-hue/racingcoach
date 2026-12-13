import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { GameContext } from './lib/gameContext';
import { beepSource } from './drillBeeps';
import useSpotter from './useSpotter';
import useAudioOutput from './useAudioOutput';
import useTireVoice from './useTireVoice';

jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'),
  __esModule: true, default: () => ({ revision: 0, removalRevision: 0 }) }));

const response = data => ({ ok: true, status: 200, json: async () => data });
const settle = () => act(async () => { for (let i = 0; i < 40; i += 1) await Promise.resolve(); });
let sockets, players;
beforeEach(() => {
  jest.useFakeTimers(); jest.setSystemTime(1000000); localStorage.clear(); sockets=[]; players=[];
  global.WebSocket=jest.fn(() => { const socket={close:jest.fn()};sockets.push(socket);return socket; });
  global.Audio=jest.fn(src => { const part={src,play:jest.fn(async()=>{}),pause:jest.fn(),load:jest.fn(),removeAttribute:jest.fn(),
    setSinkId:jest.fn(async()=>{}),currentTime:0,duration:.2,readyState:4,paused:false};players.push(part);return part; });
  Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{enumerateDevices:jest.fn(async()=>[]),addEventListener:jest.fn(),removeEventListener:jest.fn()}});
  global.fetch=jest.fn(async () => response({clips:{test:{audio_base64:'fixed-test'},left:{audio_base64:'fixed-left'}}}));
});
afterEach(() => { jest.useRealTimers(); jest.restoreAllMocks(); });

test.each([false,true])('drill beep single-host control standby=%s',async standby=>{
  const output={standby,play:jest.fn(),volume:1,muted:false,setPriorityGate:jest.fn(),cancelPriority:jest.fn()};
  const view=renderHook(()=>useSpotter('http://isolated',output));
  await act(async()=>view.result.current.toggle());
  const socket=sockets.at(-1);
  const frame=serial=>({type:'spotter',active:true,state:1,raw_state:1,run_id:'synthetic-run',events:[],radio:{connected:true,run_id:'synthetic-run',events:[]},
    drill:{serial,events:serial===1?[]:[{serial,kind:'brake_beep'}]}});
  await act(async()=>socket.onmessage({data:JSON.stringify(frame(1))}));
  await act(async()=>socket.onmessage({data:JSON.stringify(frame(2))}));
  const starts=players.reduce((n,p)=>n+p.play.mock.calls.length,0);
  view.unmount();
  expect(starts).toBe(standby?0:1);
});

test('tire failed native start stays retryable while the same current event is valid',async()=>{
  const event={id:'tire-current',key:'pressure_high_FL',quiet:true,remaining_s:12,text:'왼쪽 앞 타이어 압력이 높습니다.'};
  const status={version:1,running:true,voice_enabled:true,voice_event:event};
  const fetcher=jest.fn(async url=>response(url.includes('/render')?{event:{...event,run_id:'synthetic-run'},audio_base64:'fixed-tire'}:status));
  global.Audio.mockImplementationOnce(src=>{const part={src,play:jest.fn(async()=>{throw Error('transient output failure');}),pause:jest.fn(),load:jest.fn(),removeAttribute:jest.fn(),currentTime:0};players.push(part);return part;});
  const delivery=jest.fn();
  const view=renderHook(()=>{const output=useAudioOutput();useTireVoice('http://isolated','iracing',output,{recordDelivery:delivery},fetcher);return output;});
  await settle();
  expect(delivery.mock.calls.some(([,s])=>s==='failed')).toBe(true);
  expect(fetcher.mock.calls.filter(([url])=>url.includes('/ack'))).toHaveLength(0);
  await act(async()=>jest.advanceTimersByTime(1000)); await settle();
  const renderCount=fetcher.mock.calls.filter(([url])=>url.includes('/render')).length;
  view.unmount();
  expect(renderCount).toBe(2);
});

test('native start and completion remain separate and safety alone can interrupt an answer',async()=>{
  const view=renderHook(useAudioOutput), status=jest.fn();
  await act(async()=>view.result.current.play('fixed-answer','audio/mpeg',{priority:4,onStatus:status}));
  expect(status.mock.calls.map(([s])=>s)).toEqual(['started']);
  await act(async()=>view.result.current.play('ordinary-report','audio/mpeg',{priority:2}));
  expect(players).toHaveLength(1);
  await act(async()=>view.result.current.play('stale-hazard','audio/mpeg',{priority:2,safety:'hazard',valid:()=>false}));
  expect(players).toHaveLength(1); expect(status.mock.calls.map(([s])=>s)).toEqual(['started']);
  await act(async()=>view.result.current.play('safety-red','audio/mpeg',{priority:2,safety:'red'}));
  expect(status.mock.calls.map(([s])=>s)).toEqual(['started','interrupted']);
  expect(players.at(-1).preservesPitch).toBe(true);
  expect(players.at(-1).playbackRate).toBe(1.15);
  view.unmount();
});

// All conditions below are declared synthetic protocol fixtures. No recorded
// traffic, replay, setup, tire stage or physical output is inferred from them.
let fixture = 0;
const toneFrame = (serial, run = 'tone-run', events = [{ serial, kind: 'brake_beep' }]) => ({
  type: 'spotter', active: true, state: 1, raw_state: 1, run_id: run, events: [],
  radio: { connected: true, run_id: run, events: [] }, drill: { serial, events },
});
const sendTone = async (socket, frame) => act(async () => socket.onmessage({ data: JSON.stringify(frame) }));
const starts = () => players.reduce((n, player) => n + player.play.mock.calls.length, 0);

test.each(['resolve', 'reject'].flatMap(route => ['current', 'host', 'host-return', 'game', 'run', 'drill', 'drill-stop', 'mute', 'zero', 'output', 'expiry', 'unmount', 'safety'].map(change => [route, change])))(
  'pending drill sink %s revalidates %s before any media start', async (route, change) => {
    let finish, game = 'iracing', safety = false;
    global.Audio.mockImplementation(src => {
      const player = { src, play: jest.fn(async () => {}), pause: jest.fn(),
        setSinkId: jest.fn(() => new Promise((resolve, reject) => { finish = route === 'resolve' ? resolve : () => reject(Error('route')); })) };
      players.push(player); return player;
    });
    const output = { standby: false, play: jest.fn(), volume: .7, muted: false, outputId: 'chosen',
      isPriorityBlocked: () => safety, setPriorityGate: jest.fn(), cancelPriority: jest.fn() };
    const api = `http://tone-${++fixture}`;
    const wrapper = ({ children }) => <GameContext.Provider value={{ selectedGame: game, activeGame: game }}>{children}</GameContext.Provider>;
    const view = renderHook(({ audio }) => useSpotter(api, audio), { wrapper, initialProps: { audio: output } });
    await act(async () => view.result.current.toggle());
    const socket = sockets.at(-1);
    await sendTone(socket, toneFrame(1, 'tone-run', [])); await sendTone(socket, toneFrame(2));
    expect(starts()).toBe(0); expect(finish).toBeDefined();
    if (change === 'host' || change === 'host-return') view.rerender({ audio: { ...output, standby: true } });
    if (change === 'host-return') view.rerender({ audio: output });
    if (change === 'game') { game = 'lmu'; view.rerender({ audio: output }); }
    if (change === 'run') await sendTone(socket, toneFrame(3, 'next-run', []));
    if (change === 'drill') await sendTone(socket, toneFrame(3, 'tone-run', []));
    if (change === 'drill-stop') { const stopped = toneFrame(2); stopped.drill.active = false; await sendTone(socket, stopped); }
    if (change === 'mute') view.rerender({ audio: { ...output, muted: true } });
    if (change === 'zero') view.rerender({ audio: { ...output, volume: 0 } });
    if (change === 'output') view.rerender({ audio: { ...output, outputId: 'new-output' } });
    if (change === 'expiry') await act(async () => jest.advanceTimersByTime(600));
    if (change === 'unmount') view.unmount();
    if (change === 'safety') safety = true;
    await act(async () => finish()); await settle();
    expect(starts()).toBe(change === 'current' ? 1 : 0);
    expect(players[0].setSinkId).toHaveBeenCalledWith('chosen');
    expect(players[0].src).toBe(beepSource('brake_beep')); expect(players[0].volume).toBe(.7);
    if (change !== 'unmount') view.unmount();
  });

test('host acquisition and recovery start only the new current drill event', async () => {
  const output = { standby: true, play: jest.fn(), muted: false, volume: 1, cancelPriority: jest.fn(), setPriorityGate: jest.fn() };
  const api = `http://tone-${++fixture}`;
  const view = renderHook(({ audio }) => useSpotter(api, audio), { initialProps: { audio: output } });
  await act(async () => view.result.current.toggle()); const socket = sockets.at(-1);
  await sendTone(socket, toneFrame(1, 'tone-run', [])); await sendTone(socket, toneFrame(2)); expect(starts()).toBe(0);
  view.rerender({ audio: { ...output, standby: false } });
  await sendTone(socket, toneFrame(3)); expect(starts()).toBe(1);
  view.rerender({ audio: output }); view.rerender({ audio: { ...output, standby: false } });
  await sendTone(socket, toneFrame(4)); expect(starts()).toBe(2); view.unmount();
});

test('tire native sink rejection releases reservation and a valid rerender starts and ACKs once', async () => {
  const original = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'setSinkId');
  Object.defineProperty(HTMLMediaElement.prototype, 'setSinkId', { configurable: true, value: () => Promise.resolve() });
  localStorage.setItem('iracing.voice.outputDevice', 'chosen');
  let routes = 0;
  global.Audio.mockImplementation(src => {
    const player = { src, currentTime: 0, duration: .2, readyState: 4, play: jest.fn(async () => {}),
      pause: jest.fn(), load: jest.fn(), removeAttribute: jest.fn(), setSinkId: jest.fn(async () => {
        routes += 1; if (routes === 1) throw Error('transient sink failure');
      }) };
    players.push(player); return player;
  });
  const event = { id: 'sink-tire', key: 'pressure_high_FL', quiet: true, remaining_s: 12, text: '타이어 압력이 높습니다.' };
  const fetcher = jest.fn(async url => response(url.includes('/render') ? { event, audio_base64: 'fixed-prepared' }
    : { version: 1, running: true, voice_enabled: true, voice_event: event }));
  const delivery = jest.fn();
  const view = renderHook(() => { const audio = useAudioOutput(); useTireVoice('', 'iracing', audio, { recordDelivery: delivery }, fetcher); });
  await settle(); expect(starts()).toBe(0); expect(delivery.mock.calls.map(([, status]) => status)).toContain('failed');
  await act(async () => jest.advanceTimersByTime(250)); await settle();
  expect(starts()).toBe(1); expect(fetcher.mock.calls.filter(([url]) => url.includes('/render'))).toHaveLength(2);
  expect(fetcher.mock.calls.filter(([url]) => url.includes('/ack'))).toHaveLength(1);
  expect(players.at(-1).setSinkId).toHaveBeenCalledWith('chosen');
  expect(players.at(-1).preservesPitch).toBe(true); expect(players.at(-1).playbackRate).toBe(1.15);
  view.unmount();
  if (original) Object.defineProperty(HTMLMediaElement.prototype, 'setSinkId', original); else delete HTMLMediaElement.prototype.setSinkId;
});
