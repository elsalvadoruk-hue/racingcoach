import React from 'react';
import { act, render, screen } from '@testing-library/react';
import LiveCoach, { CornerCoach } from './LiveCoach';
import { GameContext } from '../lib/gameContext';
import { VoiceRecorder, MAX_RESUMES } from '../voiceAudio';

test('waiting controls describe eligible passes and never promise three clean laps', () => {
  const { container } = render(<CornerCoach connected controls={{ ready: false }} />);
  expect(screen.getByText(/적격 제동·가속 통과를 모읍니다/)).toBeInTheDocument();
  expect(container).not.toHaveTextContent('깨끗한 랩 3개');
  expect(container).not.toHaveTextContent('다시 세 랩');
});

test('comparison explains separate rear eligibility and no causal wear assumption', () => {
  render(<CornerCoach connected coach={{ available: true, reference_corners: 1, corner_count: 2 }}
    controls={{ ready: true, advice: [{ control: 'abs', call: null,
      text: '적격 제동 통과 3회의 제동 관측 12.0초 중 ABS 개입은 2.0초입니다. 설정 변경 효과는 확인하지 않았습니다.' }] }} />);
  expect(screen.getByText(/ABS 개입은 2.0초/)).toBeInTheDocument();
  expect(screen.getByText(/뒤차만 확인된 통과는 비교에만 사용/)).toBeInTheDocument();
  expect(screen.getByText(/타이어 마모가 같거나 특정 조작이 원인/)).toBeInTheDocument();
});


const mockRecorder={open:jest.fn(async()=>({})),close:jest.fn(),start:jest.fn(async()=>{}),finish:jest.fn(async()=>'fixture-no-mic')};
const mockDelivery=jest.fn();
const mockOutput={play:jest.fn(async(_a,_m,o)=>{o.onStatus?.('started');return true;}),stopNormal:jest.fn(),stop:jest.fn(),refresh:jest.fn(),
  isPriorityBlocked:()=>false,audioBusy:()=>false,standby:false,volume:1,muted:false,outputId:'',devices:[]};
const mockSpotter={enabled:false,settings:{},library:{},view:null};
const mockLocal = { busy: false, engine: { owner: 'synthetic-owner' }, logAuto: {} };
jest.mock('../useAudioOutput',()=>({__esModule:true,default:()=>mockOutput}));
jest.mock('../useSpotter',()=>({__esModule:true,default:()=>mockSpotter}));
jest.mock('../useRadioDiagnostics',()=>({__esModule:true,default:()=>mockDelivery}));
jest.mock('../useLocalRadio',()=>({__esModule:true,default:()=>mockLocal}));
jest.mock('../voiceAudio',()=>({...jest.requireActual('../voiceAudio'),VoiceRecorder:jest.fn(()=>mockRecorder)}));

beforeEach(()=>{
  jest.useFakeTimers();localStorage.clear();mockOutput.play.mockClear();
  Object.assign(mockOutput, { standby: false, muted: false, volume: 1, isPriorityBlocked: () => false, audioBusy: () => false });
  Object.assign(mockSpotter, { enabled: false, view: null });
  mockLocal.busy = false; mockLocal.engine = { owner: 'synthetic-owner' }; mockDelivery.mockClear();
  VoiceRecorder.mockImplementation(()=>mockRecorder);
  mockRecorder.open.mockResolvedValue({}); mockRecorder.start.mockResolvedValue(); mockRecorder.finish.mockResolvedValue('fixture-no-mic');
  mockOutput.play.mockImplementation(async(_a,_m,o)=>{o.onStatus?.('started');return true;});
  global.WebSocket=class{close(){}};
  global.Audio=jest.fn(()=>({play:async()=>{},pause:()=>{}}));
  global.fetch=jest.fn(async url=>({ok:true,json:async()=>url.endsWith('/captures')?{capture_id:'synthetic-question'}:
    url.endsWith('/utterances')?{note:{id:'synthetic-question',context:{snapshot:{run_id:'old-run'}},reply:'현재 연료 24리터입니다.'},audio_base64:'fixed-synthetic-answer'}:
    url.endsWith('/status')?{connected:true,snapshot:{run_id:'old-run'},speech:{}}:{}}));
});

const flush = () => act(async () => { for (let i = 0; i < 30; i += 1) await Promise.resolve(); });
async function answeredPage() {
  let host;
  const page = game => <GameContext.Provider value={{ selectedGame: game, activeGame: game }}><LiveCoach apiBase="http://answer-fixture" visible={false}>{value => { host = value; return null; }}</LiveCoach></GameContext.Provider>;
  const view = render(page('iracing'));
  await act(async () => host.prepare()); await act(async () => host.start()); await act(async () => host.finish());
  return { view, page, host: () => host };
}
test.each(['run', 'owner', 'new-question', 'local-capture', 'host', 'game-return'])(
  'an interrupted answer loses resume ownership on %s', async change => {
    const { view, page, host } = await answeredPage();
    const options = mockOutput.play.mock.calls[0][2]; expect(options.valid()).toBe(true);
    act(() => options.onStatus('interrupted', 'preempted'));
    if (change === 'run') { mockSpotter.enabled = true; mockSpotter.view = { radio: { connected: true, run_id: 'next-run' } }; }
    if (change === 'owner') mockLocal.engine = { owner: 'next-owner' };
    if (change === 'host') mockOutput.standby = true;
    if (change === 'local-capture') mockLocal.busy = true;
    if (change === 'new-question') await act(async () => host().start());
    if (change === 'game-return') { view.rerender(page('lmu')); view.rerender(page('iracing')); }
    else view.rerender(page('iracing'));
    expect(options.valid()).toBe(false);
    await act(async () => jest.advanceTimersByTime(300)); await flush();
    expect(mockOutput.play).toHaveBeenCalledTimes(1); view.unmount();
  });

test.each(['game', 'run', 'owner', 'host', 'unmount', 'current'])(
  'a resumed answer carries current validity through deferred output %s', async change => {
    const { view, page } = await answeredPage();
    let finish, nativeStarts = 0;
    mockOutput.play.mockImplementation((_a, _m, options) => new Promise(resolve => { finish = () => {
      if (options.valid()) { nativeStarts += 1; options.onStatus('started'); resolve(true); } else resolve(false);
    }; }));
    act(() => mockOutput.play.mock.calls[0][2].onStatus('interrupted', 'preempted'));
    await act(async () => jest.advanceTimersByTime(300)); expect(finish).toBeDefined();
    if (change === 'run') { mockSpotter.enabled = true; mockSpotter.view = { radio: { connected: true, run_id: 'next-run' } }; }
    if (change === 'owner') mockLocal.engine = { owner: 'next-owner' };
    if (change === 'host') mockOutput.standby = true;
    if (change === 'unmount') view.unmount(); else view.rerender(page(change === 'game' ? 'lmu' : 'iracing'));
    await act(async () => finish()); expect(nativeStarts).toBe(change === 'current' ? 1 : 0);
    if (change !== 'unmount') view.unmount();
  });

test.each([2, null])('live status withdraws a box call during audio including each part, litres %s', async litres => {
  const frame = { connected:true, run_id:'a', session_time:600, lap_number:6, session_state:4,
    on_track:true, on_pit_road:false, is_replay:false, session_flags:0, track_surface:3,
    fuel_l:1.65, pit_sv_fuel:0, pit_sv_flags:16, distance_pct:.6 };
  const guard = { at:600, lap:6, fuel:1.65, setting:0, litres, call:'BOX', endpoint:6 };
  const wall = { game:'iracing', race_plan:{run_id:'a'}, fuel_sample_time:600, fuel_quantity_status:'CURRENT',
    fuel_recommended_l:2, finish_crossing_lap:6, fuel_finish_shortfall_l:2.55, fuel_call:'BOX' };
  let host, latest = wall;
  Object.assign(mockSpotter, { activeVoiceSelectionReady:true, selectionSync:{generation:1}, activeVoiceSettings:{voice:'mock'} });
  global.fetch = jest.fn(async url => ({ok:true, json:async () => {
    if (url.endsWith('/status')) return { connected:true, speech:{}, snapshot:frame, pit_wall:latest };
    if (url.endsWith('/reports')) return {pit_wall:wall, report:{ priority:3, audio_base64:'box', fuel_guard:guard,
      note:{id:'box', reply:'이번 랩에 피트로 들어오세요.', context:{snapshot:frame, report_key:'fuel_critical'}} }};
    if (url.endsWith('/fuel-current')) return {current:true, run_id:'a', note_id:'box'};
    return {};
  }}));
  const view = render(<GameContext.Provider value={{selectedGame:'iracing', activeGame:'iracing'}}>
    <LiveCoach apiBase="http://inert" monitor visible={false}>{value => { host = value; return null; }}</LiveCoach>
  </GameContext.Provider>);
  try {
    await flush();
    await act(async () => host.toggleWall());
    await flush();
    expect(mockOutput.play).toHaveBeenCalledTimes(1);
    const options = mockOutput.play.mock.calls[0][2];
    expect(options.valid()).toBe(true);
    expect(options.canStartPart()).toBe(true);
    expect(options.whilePlaying()).toBe(true);
    latest = {...wall, fuel_sample_time:601, fuel_finish_shortfall_l:0, fuel_call:null};
    await act(async () => jest.advanceTimersByTime(1200));
    await flush();
    expect(options.valid()).toBe(false);
    expect(options.canStartPart()).toBe(false);
    expect(options.whilePlaying()).toBe(false);
    expect(host.replay).toBeNull();
    act(() => options.onStatus('interrupted', 'expired'));
    await flush();
    expect(global.fetch.mock.calls.some(([url]) => url.endsWith('/ack'))).toBe(false);
  } finally {
    view.unmount();
    delete mockSpotter.activeVoiceSelectionReady;
    delete mockSpotter.selectionSync;
    delete mockSpotter.activeVoiceSettings;
  }
});

test('only the answer switch ends a playing answer, and an ended answer is not resumed', async () => {
  const { view, host } = await answeredPage();
  const options = mockOutput.play.mock.calls[0][2];
  mockOutput.stopNormal.mockClear();
  act(() => host().setWallSpeak(false));
  expect(host()).toMatchObject({ speak: true, wallSpeak: false });
  expect(options.whilePlaying()).toBe(true); expect(options.valid()).toBe(true);
  act(() => host().setSpeak(false));
  expect(options.whilePlaying()).toBe(false); expect(options.valid()).toBe(false);
  expect(mockOutput.stopNormal).not.toHaveBeenCalled(); // Another role's sentence is not cut.
  act(() => options.onStatus('interrupted', 'preempted'));
  await act(async () => jest.advanceTimersByTime(1000));
  expect(mockOutput.play).toHaveBeenCalledTimes(1);
  act(() => host().replay()); // An explicit replay still works while the switch is off.
  const again = mockOutput.play.mock.calls[1][2];
  expect(again.whilePlaying()).toBe(true);
  act(() => host().setWallSpeak(true)); act(() => host().setWallSpeak(false));
  expect(again.whilePlaying()).toBe(true);
  act(() => host().setSpeak(true)); act(() => host().setSpeak(false));
  expect(again.whilePlaying()).toBe(false);
  view.unmount();
});

test('an answer requested before the switch went off stays text when it arrives after it is on again', async () => {
  const prior = global.fetch; let release;
  global.fetch = jest.fn(async (...args) => { if (args[0].endsWith('/utterances')) await new Promise(done => { release = done; }); return prior(...args); });
  let host;
  const view = render(<GameContext.Provider value={{ selectedGame:'iracing', activeGame:'iracing' }}><LiveCoach apiBase="http://answer-fixture" visible={false}>{value => { host = value; return null; }}</LiveCoach></GameContext.Provider>);
  await act(async () => host.prepare()); await act(async () => host.start());
  act(() => { host.finish(); }); await flush();
  act(() => host.setSpeak(false)); act(() => host.setSpeak(true));
  await act(async () => release()); await flush();
  expect(host.notes.some(n => n.id === 'synthetic-question')).toBe(true);
  expect(mockOutput.play).not.toHaveBeenCalled();
  view.unmount();
});

test.each(['recorder', 'position'])('a question sent before the switch went off stays text while its %s is still pending', async pending => {
  const prior = global.fetch; let release;
  const held = value => new Promise(done => { release = () => done(value); });
  if (pending === 'recorder') mockRecorder.finish.mockImplementation(() => held('fixture-no-mic'));
  else global.fetch = jest.fn(async (...args) => { if (args[0].includes('/captures')) await held(); return prior(...args); });
  let host;
  const view = render(<GameContext.Provider value={{ selectedGame:'iracing', activeGame:'iracing' }}><LiveCoach apiBase="http://answer-fixture" visible={false}>{value => { host = value; return null; }}</LiveCoach></GameContext.Provider>);
  await act(async () => host.prepare()); act(() => { host.start(); }); await flush(); act(() => { host.finish(); });
  await flush();
  act(() => host.setSpeak(false)); act(() => host.setSpeak(true));
  await act(async () => release()); await flush();
  expect(host.notes.some(n => n.id === 'synthetic-question')).toBe(true);
  expect(mockOutput.play).not.toHaveBeenCalled();
  view.unmount();
});

test('the pit wall switch leaves a replayed fuel answer alone and the answer switch stops it before it starts', async () => {
  const frame = { connected:true, run_id:'old-run', session_time:100, lap_number:4, session_state:4,
    on_track:true, on_pit_road:false, is_replay:false, fuel_revision:2, fuel_approach_revision:1,
    session_flags:0, track_surface:3, fuel_l:2.2, pit_sv_fuel:7, pit_sv_flags:16 };
  const guard = { at:100, lap:4, revision:2, approach_revision:1, fuel:2.2, setting:7, litres:5 };
  const prior = global.fetch;
  global.fetch = jest.fn(async (...args) => args[0].endsWith('/utterances') ? { ok:true, json:async () =>
    ({ note:{ id:'issued', context:{snapshot:frame}, reply:'추가 5리터입니다.' }, audio_base64:'fuel', fuel_guard:guard }) } : prior(...args));
  mockSpotter.enabled = true; mockSpotter.view = { radio:frame };
  const { view, host } = await answeredPage();
  await act(async () => host().replay());
  const options = mockOutput.play.mock.calls[1][2];
  expect(options.valid()).toBe(true); expect(options.whilePlaying()).toBe(true);
  act(() => host().setWallSpeak(false));
  expect(options.valid()).toBe(true); expect(options.whilePlaying()).toBe(true);
  expect(typeof host().replay).toBe('function');
  act(() => { host().setSpeak(false); host().setSpeak(true); });
  expect(options.valid()).toBe(false); expect(options.whilePlaying()).toBe(false);
  view.unmount();
});

test('a fuel answer cannot resume or continue in the pit lane on the same run', async () => {
  const frame = { connected:true, run_id:'old-run', session_time:100, lap_number:4, session_state:4,
    on_track:true, on_pit_road:false, is_replay:false, fuel_revision:2, fuel_approach_revision:1,
    session_flags:0, track_surface:3, fuel_l:2.2, pit_sv_fuel:7, pit_sv_flags:16 };
  const guard = { at:100, lap:4, revision:2, approach_revision:1, fuel:2.2, setting:7, litres:5 };
  const prior = global.fetch;
  global.fetch = jest.fn(async (...args) => args[0].endsWith('/utterances') ? { ok:true, json:async () =>
    ({ note:{ id:'issued', context:{snapshot:frame}, reply:'추가 5리터입니다.' }, audio_base64:'fuel', fuel_guard:guard }) } : prior(...args));
  mockSpotter.enabled = true;
  mockSpotter.view = { radio:frame };
  const { view, page, host } = await answeredPage();
  const options = mockOutput.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  const replay = host().replay;
  expect(typeof replay).toBe('function');
  act(() => options.onStatus('interrupted', 'preempted'));
  mockSpotter.view = { radio:{ ...frame, on_pit_road:true, fuel_revision:3, fuel_approach_revision:2 } };
  view.rerender(page('iracing'));
  expect(options.valid()).toBe(false);
  expect(options.whilePlaying()).toBe(false);
  expect(host().replay).toBeNull();
  await act(async () => replay());
  await act(async () => jest.advanceTimersByTime(300));
  expect(mockOutput.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('same-context answer resumes at most MAX_RESUMES and records actual completion separately', async () => {
  const { view } = await answeredPage();
  for (let i = 0; i <= MAX_RESUMES; i += 1) {
    act(() => mockOutput.play.mock.calls.at(-1)[2].onStatus('interrupted', 'preempted'));
    await act(async () => jest.advanceTimersByTime(300));
  }
  expect(mockOutput.play).toHaveBeenCalledTimes(1 + MAX_RESUMES);
  expect(mockDelivery.mock.calls.some(([, status]) => status === 'completed')).toBe(false);
  act(() => mockOutput.play.mock.calls.at(-1)[2].onStatus('completed'));
  expect(mockDelivery.mock.calls.filter(([, status]) => status === 'completed')).toHaveLength(1); view.unmount();
});

test('answer resume expires after the existing 20 seconds while radio is busy', async () => {
  const { view, page } = await answeredPage(); mockOutput.audioBusy = () => true; view.rerender(page('iracing'));
  act(() => mockOutput.play.mock.calls[0][2].onStatus('interrupted', 'preempted'));
  await act(async () => jest.advanceTimersByTime(20100)); mockOutput.audioBusy = () => false;
  await act(async () => jest.advanceTimersByTime(300));
  expect(mockOutput.play).toHaveBeenCalledTimes(1); view.unmount();
});
afterEach(()=>{jest.useRealTimers();jest.restoreAllMocks();});

test.each(['unchanged','game-switch','unmount'])('answer resume lifecycle %s',async mode=>{
  let host;
  const page=game=><GameContext.Provider value={{selectedGame:game,activeGame:game}}><LiveCoach apiBase="http://isolated" visible={false}>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const view=render(page('iracing'));
  await act(async()=>host.prepare());await act(async()=>host.start());await act(async()=>host.finish());
  expect(mockOutput.play).toHaveBeenCalledTimes(1);
  act(()=>mockOutput.play.mock.calls[0][2].onStatus('interrupted','preempted'));
  if(mode==='game-switch')view.rerender(page('lmu'));
  if(mode==='unmount')view.unmount();
  await act(async()=>jest.advanceTimersByTime(300));
  const count=mockOutput.play.mock.calls.length;
  if(mode!=='unmount')view.unmount();
  expect(count).toBe(mode==='unchanged'?2:1);
});
