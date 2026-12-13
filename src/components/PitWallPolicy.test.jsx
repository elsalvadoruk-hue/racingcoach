import React from 'react';
import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import PitWall, {PIT_WALL_KEY, readPitPreferences} from './PitWall';
import LiveCoach from './LiveCoach';
import {VoiceWorkspace} from '../desktop/VoiceWorkspace';
import {GameContext} from '../lib/gameContext';
import useAudioOutput from '../useAudioOutput';

jest.mock('../useAudioOutput');
jest.mock('../desktop/RuntimePreview',()=>({AudioPreferences:()=>null}));
// Independent test pages use distinct API identities; production lanes never reset.
let fixtureSerial = 0, fixtureApi;
const originalFetch = global.fetch, originalSocket = global.WebSocket;
let audio;
const response = value => ({ok:true, json:async()=>value});
beforeEach(()=>{
  fixtureApi = `http://fixture-${++fixtureSerial}`;
  localStorage.clear();
  audio={devices:[], outputId:'', supported:false, refresh:jest.fn(), changeOutput:jest.fn(), play:jest.fn(async()=>true), stop:jest.fn(), volume:1, muted:false, changeVolume:jest.fn(), toggleMute:jest.fn(), isPlaying:false};
  useAudioOutput.mockReturnValue(audio);
  global.WebSocket=jest.fn(()=>({close:jest.fn()}));
  global.fetch=jest.fn(async url=>response(url.endsWith('/status')?{connected:true,snapshot:{run_id:'pitwall-policy-run',quiet:true}}:url.endsWith('/custom-voice-packs')?{packs:[]}:url.endsWith('/install-status')?{state:'IDLE'}:url.includes('/voices/')?{audio_base64:'preview'}:{notes:[]}));
});
afterEach(()=>{global.fetch=originalFetch;global.WebSocket=originalSocket;jest.restoreAllMocks();});
const context=(selectedGame='lmu',activeGame=selectedGame)=>({selectedGame,activeGame,liveGame:activeGame});
const roles=['주행 코치','레이스 엔지니어','전략 엔지니어'];
const spotter=()=>({settings:{voice:'Fenrir',voice_packs:{}},library:{view:{packs:[]},operation:null},voiceSelectionReady:true,changeSettings:jest.fn()});

test.each(['iracing','lmu'])('A4 preserves the complete %s helper matrix without storage writes',game=>{
  const total=game==='iracing'?37:35, important=game==='iracing'?24:23;
  const writes=jest.spyOn(Storage.prototype,'setItem'), remove=jest.spyOn(Storage.prototype,'removeItem'), enumerate=jest.spyOn(Storage.prototype,'key');
  expect(Object.values(readPitPreferences(PIT_WALL_KEY,game).alerts).filter(Boolean)).toHaveLength(important);
  expect(writes).not.toHaveBeenCalled();
  const rawSet=writes.getMockImplementation();
  for(const level of [undefined,'important','all','off']) for(const engineers of [undefined,[],['coach'],['coach','race','strategy']]) for(const explicit of [false,true]){
    // Seed deliberately through the real storage API, then measure only the read.
    localStorage.setItem(PIT_WALL_KEY,JSON.stringify({level,engineers,...(explicit?{alerts:{fuel_critical:false,battle:true}}:{})}));
    writes.mockClear();
    const prefs=readPitPreferences(PIT_WALL_KEY,game);
    expect(Object.keys(prefs.alerts)).toHaveLength(total);
    const base=level==='all'?total:level==='off'?0:important;
    expect(Object.values(prefs.alerts).filter(Boolean)).toHaveLength(base+(explicit?(level==='off'?1:level==='all'?-1:0):0));
    if(explicit){expect(prefs.alerts.fuel_critical).toBe(false);expect(prefs.alerts.battle).toBe(true);}
    expect(prefs).not.toHaveProperty('engineers');expect(prefs.level).toBe(level==='all'?'all':'important');
    expect(writes).not.toHaveBeenCalled();expect(remove).not.toHaveBeenCalled();expect(enumerate).not.toHaveBeenCalled();
  }
  expect(rawSet).toBeDefined();
  localStorage.setItem(`${PIT_WALL_KEY}.${game}`,JSON.stringify({level:'all',alerts:{tc:false},reserve_laps:1.7}));
  expect(readPitPreferences(PIT_WALL_KEY,game)).toMatchObject({reserve_laps:1.7,alerts:{tc:false,battle:true}});
  localStorage.setItem(`${PIT_WALL_KEY}.${game}`,'invalid');
  expect(Object.values(readPitPreferences(PIT_WALL_KEY,game).alerts).filter(Boolean)).toHaveLength(important);
  jest.spyOn(Storage.prototype,'getItem').mockImplementation(()=>{throw Error('unavailable');});
  expect(Object.values(readPitPreferences(PIT_WALL_KEY,game).alerts).filter(Boolean)).toHaveLength(important);
});

test.each(['iracing','lmu'])('A4 %s role cards preserve voice selection and remove inert report controls',game=>{
  const prefs=readPitPreferences(PIT_WALL_KEY,game), selected=spotter(), onTestVoice=jest.fn(), onChange=jest.fn();
  const writes=jest.spyOn(Storage.prototype,'setItem');
  render(<GameContext.Provider value={context(game)}><PitWall provider={game==='lmu'?'LMU':'iRacing'} preferences={{...prefs,alerts:Object.fromEntries(Object.keys(prefs.alerts).map(key=>[key,false])),engineers:[]}} spotter={selected} onChange={onChange} onTestVoice={onTestVoice}/></GameContext.Provider>);
  for(const role of roles){expect(screen.queryByRole('switch',{name:`${role} 보고`})).not.toBeInTheDocument();expect(screen.getByLabelText(`${role} 목소리`)).toBeEnabled();}
  expect(screen.getByLabelText('피트월 음성 길이')).toBeInTheDocument();
  for(const button of screen.getAllByRole('button',{name:'목소리 들어보기'})){expect(button).toBeEnabled();fireEvent.click(button);}
  expect(onTestVoice.mock.calls.map(call=>call[0])).toEqual(['coach','race','strategy']);
  expect(writes).not.toHaveBeenCalled();expect(onChange).not.toHaveBeenCalled();
  expect(screen.queryByText(/질문.*아직 지원|새로운 합성 요청을 보내지|제동 지점 예측은 하지/)).not.toBeInTheDocument();
});

test('A4 LMU support copy follows the common configured question and measured prediction routes',()=>{
  render(<GameContext.Provider value={context()}><PitWall provider="LMU" preferences={readPitPreferences(PIT_WALL_KEY,'lmu')}/></GameContext.Provider>);
  expect(screen.queryByText(/질문.*아직 지원/)).not.toBeInTheDocument();
  expect(screen.queryByText(/새로운 합성 요청을 보내지/)).not.toBeInTheDocument();
  expect(screen.queryByText(/제동 지점 예측은 하지/)).not.toBeInTheDocument();
});

test('A4 role selectors retain custom, missing-pack and default identities without resetting other roles',()=>{
  const selected=spotter();
  selected.settings.voice_packs={coach:'coach@1',race:'missing@1'};
  selected.library.view.packs=[{key:'coach@1',name:'코치 팩',version:'1',roles:{coach:1}}];
  const original=JSON.stringify(selected.settings);
  render(<GameContext.Provider value={context()}><PitWall preferences={readPitPreferences(PIT_WALL_KEY,'lmu')} spotter={selected}/></GameContext.Provider>);
  expect(screen.getByLabelText('주행 코치 목소리')).toHaveValue('pack:coach@1');
  expect(screen.getByLabelText('레이스 엔지니어 목소리')).toHaveValue('pack:missing@1');
  expect(screen.getByRole('option',{name:'찾을 수 없는 팩 · 기본 목소리를 선택하세요'})).toBeDisabled();
  expect(screen.getByLabelText('전략 엔지니어 목소리')).toHaveValue('');
  for(const name of ['Algenib','Charon','Orus'])expect(screen.getByRole('option',{name:`기본 · ${name}`})).toBeInTheDocument();
  expect(selected.changeSettings).not.toHaveBeenCalled();expect(JSON.stringify(selected.settings)).toBe(original);
  fireEvent.change(screen.getByLabelText('레이스 엔지니어 목소리'),{target:{value:''}});
  expect(selected.changeSettings).toHaveBeenCalledWith({voice_packs:{coach:'coach@1'},custom_pack:null});
  expect(JSON.stringify(selected.settings)).toBe(original);
});

test('A4 selected short packs keep all three exact default voice identities and length',()=>{
  const selected=spotter();
  selected.library.view.packs=['coach','race','strategy'].map((role,index)=>({key:`${role}-short@1`,name:role,version:'1',roles:{[role]:1},radioStyle:{length:'short',voice:['Algenib','Charon','Orus'][index]}}));
  selected.settings.voice_packs=Object.fromEntries(selected.library.view.packs.map(pack=>[Object.keys(pack.roles)[0],pack.key]));
  const original=JSON.stringify(selected.settings);
  render(<GameContext.Provider value={context()}><PitWall preferences={readPitPreferences(PIT_WALL_KEY,'lmu')} spotter={selected}/></GameContext.Provider>);
  for(const role of roles)expect(screen.getByLabelText(`${role} 목소리`)).toHaveValue('');
  expect(within(screen.getByLabelText('피트월 음성 길이')).getByRole('radio',{checked:true})).toHaveAttribute('data-state','on');
  for(const name of ['Algenib','Charon','Orus'])expect(screen.getByRole('option',{name:`기본 · ${name}`})).toBeEnabled();
  expect(selected.changeSettings).not.toHaveBeenCalled();expect(JSON.stringify(selected.settings)).toBe(original);
});

test.each(['preparing','settingsBusy','selection'])('A4 preview waits for %s independently of alert or role switches',pending=>{
  const selected=spotter();if(pending==='selection')selected.library.operation={kind:'selection',state:'RUNNING'};else selected[pending]=true;
  render(<GameContext.Provider value={context()}><PitWall preferences={{...readPitPreferences(PIT_WALL_KEY,'lmu'),engineers:['coach','race','strategy']}} spotter={selected}/></GameContext.Provider>);
  expect(screen.getAllByRole('button',{name:'목소리 들어보기'}).every(b=>b.disabled)).toBe(true);
  expect(screen.getByText(/목소리 적용.*끝난 뒤/)).toBeInTheDocument();
});

test.each(['legacy','desktop'])('A4 real %s surface labels selected game and blocks a mismatched preview',async surface=>{
  let game=context('lmu','iracing');
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{surface==='desktop'?host=><VoiceWorkspace runtime={{apiBase:fixtureApi,host,controls:{volume:100},speech:{available:false},change:jest.fn()}}/>:undefined}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());
  const panel=screen.getByRole('region',{name:'레이스 피트월'});
  expect(within(panel).getByText('LMU 피트월 설정')).toBeInTheDocument();
  expect(within(panel).getByText(/지금 주행 중인 게임은 iRacing/)).toBeInTheDocument();
  expect(within(panel).getAllByRole('button',{name:'목소리 들어보기'}).every(b=>b.disabled)).toBe(true);
  expect(global.fetch.mock.calls.some(([url])=>url.includes('/voices/'))).toBe(false);
  game=context('iracing');rerender(app());
  expect(within(panel).getByText('iRacing 피트월 설정')).toBeInTheDocument();
  await waitFor(()=>expect(within(panel).getAllByRole('button',{name:'목소리 들어보기'})[0]).toBeEnabled());
  game=context('lmu');rerender(app());
  expect(within(panel).getByText('LMU 피트월 설정')).toBeInTheDocument();
  await waitFor(()=>expect(within(panel).getAllByRole('button',{name:'목소리 들어보기'}).every(button=>!button.disabled)).toBe(true));
  for(const role of roles)expect(within(panel).queryByRole('switch',{name:`${role} 보고`})).not.toBeInTheDocument();
  expect(within(panel).queryAllByText(/질문.*아직 지원|새로운 합성 요청을 보내지|제동 지점 예측은 하지/)).toHaveLength(0);
});

test.each(['selected','active','selection'])('A4 a pending preview cannot play after %s identity changes',async change=>{
  let game=context('iracing'),host,finish;
  const normal=global.fetch;
  global.fetch=jest.fn((url,options)=>url.includes('/voices/')?new Promise(resolve=>{finish=resolve;}):normal(url,options));
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());
  await waitFor(()=>expect(host.spotter.library.view).not.toBeNull());
  let preview;act(()=>{preview=host.testVoice('coach');});
  await waitFor(()=>expect(finish).toBeDefined());
  let settle,selection;
  if(change==='selection') act(()=>{selection=host.spotter.library.trackSelection(()=>new Promise(resolve=>{settle=resolve;}));});
  else {game=change==='selected'?context('lmu','iracing'):context('lmu');rerender(app());}
  await act(async()=>{finish(response({audio_base64:'old-preview'}));await preview;});
  expect(audio.play).not.toHaveBeenCalled();
  if(settle)await act(async()=>{settle();await selection;});
});

test('A4 preview action rejects a mismatch and a real library transaction before requesting audio',async()=>{
  let game=context('lmu','iracing'),host,finish,transaction;
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());
  await waitFor(()=>expect(host.spotter.library.view).not.toBeNull());
  await act(async()=>host.testVoice('coach'));
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/voices/'))).toHaveLength(0);
  game=context('iracing');rerender(app());
  act(()=>{transaction=host.spotter.library.trackSelection(()=>new Promise(resolve=>{finish=resolve;}));});
  await act(async()=>host.testVoice('coach'));
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/voices/'))).toHaveLength(0);
  await act(async()=>{finish();await transaction;});
  expect(host.spotter.voiceSelectionReady).toBe(false);
  await act(async()=>host.spotter.retrySelection());
  await act(async()=>host.testVoice('coach'));
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/voices/')).map(([url])=>url)).toEqual([`${fixtureApi}/api/live-coach/voices/coach/test`]);
  expect(audio.play).toHaveBeenCalledWith('preview','audio/mpeg',expect.objectContaining({valid:expect.any(Function)}));
  const valid=audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);
  game=context('lmu','iracing');rerender(app());expect(valid()).toBe(false);
  game=context('iracing');rerender(app());expect(valid()).toBe(false);
});

const report={note:{id:'a4-report',created_at:1000,text:'자동 보고',source:'AUTO_REPORT',reply_source:'MEASURED',reply:'연료 확인',feelings:[],context:{engineer:'strategy',report_key:'fuel_critical',snapshot:{run_id:'pitwall-policy-run'}}},alert_categories:['pitwall.fuel_critical'],audio_base64:'report-audio'};
test.each(['category','global','active game','inactive edit'])('A4 deferred polling respects %s and never acknowledges stale audio',async transition=>{
  let game=context('iracing'),host,finish;
  const normal=global.fetch;
  global.fetch=jest.fn((url,options)=>url.endsWith('/reports')&&JSON.parse(options.body).level!=='off'
    && host?.spotter.activeVoiceSelectionReady === true
    ?new Promise(resolve=>{finish=resolve;}):normal(url,options));
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());
  act(()=>host.toggleWall());await waitFor(()=>expect(finish).toBeDefined());
  const firstFinish=finish;
  if(transition==='category')act(()=>host.changeWallPreferences({alerts:{...host.wallPreferences.alerts,fuel_critical:false}}));
  if(transition==='global')act(()=>host.toggleWall());
  if(transition==='active game'){game=context('lmu');rerender(app());}
  if(transition==='inactive edit'){
    game=context('lmu','iracing');rerender(app());
    act(()=>host.changeWallPreferences({alerts:{...host.wallPreferences.alerts,fuel_critical:false}}));
    expect(JSON.parse(localStorage.getItem(`${PIT_WALL_KEY}.lmu`)).alerts.fuel_critical).toBe(false);
    expect(readPitPreferences(PIT_WALL_KEY,'iracing').alerts.fuel_critical).toBe(true);
  }
  await act(async()=>firstFinish(response({report})));
  if(transition==='inactive edit'){
    expect(audio.play).toHaveBeenCalledTimes(1);
    const options=audio.play.mock.calls[0][2];expect(options.valid()).toBe(true);
    await act(async()=>options.onStatus('cancelled','fixture_done'));
  }else expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/reports/a4-report/ack'))).toHaveLength(0);
});

test.each(['category','global','inactive edit','active game'])('A4 polling valid callback rechecks %s after audio is offered',async transition=>{
  let game=context('iracing'),host;
  const normal=global.fetch;
  global.fetch=jest.fn((url,options)=>url.endsWith('/reports')&&JSON.parse(options.body).level!=='off'?Promise.resolve(response({report})):normal(url,options));
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());act(()=>host.toggleWall());
  await waitFor(()=>expect(audio.play).toHaveBeenCalledTimes(1));
  const options=audio.play.mock.calls[0][2];expect(options.valid()).toBe(true);
  if(transition==='global')act(()=>host.toggleWall());
  if(transition==='active game'){game=context('lmu');rerender(app());}
  if(transition==='inactive edit'){game=context('lmu','iracing');rerender(app());}
  if(['category','inactive edit'].includes(transition))act(()=>host.changeWallPreferences({alerts:{...host.wallPreferences.alerts,fuel_critical:false}}));
  expect(options.valid()).toBe(transition==='inactive edit');
  await act(async()=>options.onStatus('cancelled','fixture_done'));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/reports/a4-report/ack'))).toHaveLength(0);
});

test.each(['legacy','desktop'])('A4 mounting %s preserves exact stored role metadata, overrides and pack identities',async surface=>{
  const saved={level:'off',engineers:['strategy'],alerts:{fuel_critical:true,battle:false},reserve_laps:1.7};
  const packs={voice:'Fenrir',voice_packs:{coach:'coach@1',race:'race@2',strategy:'strategy@3'}};
  localStorage.setItem(PIT_WALL_KEY,JSON.stringify(saved));
  localStorage.setItem(`${PIT_WALL_KEY}.lmu`,JSON.stringify({...saved,engineers:[]}));
  localStorage.setItem('iracing.spotter.settings.lmu',JSON.stringify(packs));
  const keys=[PIT_WALL_KEY,`${PIT_WALL_KEY}.lmu`,'iracing.spotter.settings.lmu'];
  const before=keys.map(key=>localStorage.getItem(key));
  const writes=jest.spyOn(Storage.prototype,'setItem'),remove=jest.spyOn(Storage.prototype,'removeItem'),enumerate=jest.spyOn(Storage.prototype,'key');
  let host;
  render(<GameContext.Provider value={context('lmu','iracing')}><LiveCoach apiBase={fixtureApi} visible>{surface==='desktop'?value=>{host=value;return <VoiceWorkspace runtime={{host,controls:{volume:100},speech:{available:false},change:jest.fn()}}/>;}:undefined}</LiveCoach></GameContext.Provider>);
  await waitFor(()=>expect(global.fetch).toHaveBeenCalled());
  expect(keys.map(key=>localStorage.getItem(key))).toEqual(before);
  // The unchanged auto-resume hook writes its own empty recovery record on mount.
  // PitWall readers and role/alert controls must not add any preference writes.
  expect(writes.mock.calls).toEqual([['iracing.voice.resume.v1:iracing','{}']]);
  expect(remove).not.toHaveBeenCalled();expect(enumerate).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.some(([url])=>url.includes('/voices/')||url.endsWith('/prepare'))).toBe(false);
});

const previewPacks=[
  {key:'coach@1',name:'Coach',version:'1',roles:{coach:1}},
  {key:'race@1',name:'Race',version:'1',roles:{race:1}},
  {key:'coach-short@1',name:'Short coach',version:'1',roles:{coach:1},radioStyle:{length:'short',voice:'Algenib'}},
];
function previewBackend() {
  const normal=global.fetch, pending=[];
  let applied={};
  global.fetch=jest.fn((url,options)=>{
    if(url.endsWith('/custom-voice-packs'))return Promise.resolve(response({packs:previewPacks}));
    if(url.endsWith('/spotter/settings')||url.endsWith('/spotter/prepare')){
      applied=JSON.parse(options.body);
      return Promise.resolve(response({voice:applied.voice,clips:{test:{audio_base64:'spotter-test'}}}));
    }
    if(url.includes('/voices/')){
      const role=url.split('/').at(-2),pack=applied.voice_packs?.[role]||{coach:'Algenib',race:'Charon',strategy:'Orus'}[role];
      return new Promise(resolve=>pending.push({role,pack,resolve}));
    }
    return normal(url,options);
  });
  return pending;
}
const settleVoices=host=>waitFor(()=>{
  expect(host().spotter.library.view).not.toBeNull();
  expect(host().spotter.preparing).toBe(false);
  expect(host().spotter.settingsBusy).toBe(false);
  expect(host().spotter.library.operation?.state).not.toBe('RUNNING');
});

test.each([
  ['legacy defaults',{voice:'Fenrir'},'Algenib'],
  ['empty map',{voice:'Fenrir',voice_packs:{}},'Algenib'],
  ['custom coach',{voice:'Fenrir',voice_packs:{coach:'coach@1'}},'coach@1'],
  ['short coach',{voice:'Fenrir',voice_packs:{coach:'coach-short@1'}},'coach-short@1'],
  ['ordered roles',{voice:'Fenrir',voice_packs:{coach:'coach@1',race:'race@1'}},'coach@1'],
  ['reordered roles',{voice_packs:{race:'race@1',coach:'coach@1'},voice:'Fenrir'},'coach@1'],
])('A4-R1 settled %s previews survive ordinary rendering with exact role identity',async(_label,settings,identity)=>{
  const key='iracing.spotter.settings.iracing';
  localStorage.setItem(key,JSON.stringify(settings));const stored=localStorage.getItem(key);
  const pending=previewBackend();let host;
  const app=()=> <GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());await settleVoices(()=>host);
  let preview;act(()=>{preview=host.testVoice('coach');});
  await waitFor(()=>expect(pending).toHaveLength(1));
  expect(host.phase).toBe('sending');const firstSettings=host.spotter.settings;
  rerender(app());await act(async()=>{});
  expect(host.spotter.settings).toEqual(firstSettings);
  if(settings.voice_packs)expect(host.spotter.settings).not.toBe(firstSettings);
  expect(pending[0]).toMatchObject({role:'coach',pack:identity});
  await act(async()=>{pending[0].resolve(response({audio_base64:`preview:${identity}`}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.play).toHaveBeenCalledWith(`preview:${identity}`,'audio/mpeg',expect.objectContaining({valid:expect.any(Function)}));
  const valid=audio.play.mock.calls[0][2].valid;
  expect(valid()).toBe(true);rerender(app());expect(valid()).toBe(true);
  expect(host.phase).toBe('idle');expect(localStorage.getItem(key)).toBe(stored);
  expect(global.fetch.mock.calls.filter(([url])=>url.includes('/voices/'))).toHaveLength(1);
  expect(global.fetch.mock.calls.some(([url])=>url.endsWith('/prepare')||url.includes('/synthesize'))).toBe(false);
});

test('A4-R1 semantically equal newly allocated settings and reordered alerts keep a settled preview valid',async()=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{coach:'coach@1',race:'race@1'}}));
  const pending=previewBackend();let host;
  render(<GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>);
  await settleVoices(()=>host);let preview;
  act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(1));
  const prior=host.spotter.settings,requests=global.fetch.mock.calls.length;
  // The real hook stores a fresh object; disabled radio needs no backend application.
  await act(async()=>host.spotter.changeSettings({alerts:Object.fromEntries(Object.entries(prior.alerts).reverse())}));
  expect(host.spotter.settings).not.toBe(prior);expect(host.spotter.settings).toEqual(prior);
  expect(Object.keys(host.spotter.settings.alerts)).toEqual(Object.keys(prior.alerts).reverse());
  expect(global.fetch.mock.calls).toHaveLength(requests);
  await act(async()=>{pending[0].resolve(response({audio_base64:'same-selection'}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);expect(audio.play.mock.calls[0][2].valid()).toBe(true);
});

test.each(['role pack','settings apply','preparation'])('A4-R1 an actual %s transaction invalidates old responses and permits the next settled preview',async transition=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{coach:'coach@1'}}));
  const pending=previewBackend();let host;
  render(<GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>);
  await settleVoices(()=>host);
  if(transition==='settings apply')await act(async()=>host.spotter.toggle());
  let preview;act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(1));
  const normal=global.fetch;let finish,operation;
  global.fetch=jest.fn((url,options)=>(url.endsWith('/settings')||url.endsWith('/prepare'))?new Promise(resolve=>{finish=()=>resolve(response({voice:'Fenrir',clips:{test:{audio_base64:'test'}}}));}):normal(url,options));
  act(()=>{operation=transition==='preparation'?host.spotter.toggle():host.spotter.changeSettings(transition==='role pack'?{voice_packs:{coach:'coach-short@1'}}:{repeat_seconds:5});});
  await waitFor(()=>expect(finish).toEqual(expect.any(Function)));
  expect(host.spotter.preparing||host.spotter.settingsBusy).toBe(true);
  await act(async()=>{pending[0].resolve(response({audio_base64:'old-selection'}));await preview;});
  expect(audio.play).not.toHaveBeenCalled();
  await act(async()=>host.testVoice('coach'));expect(pending).toHaveLength(1);
  global.fetch=normal;
  await act(async()=>{finish();await operation;});await settleVoices(()=>host);
  act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(2));
  await act(async()=>{pending[1].resolve(response({audio_base64:'settled-selection'}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);expect(audio.play.mock.calls[0][2].valid()).toBe(true);
});

test.each(['selected','active','selection'])('A4-R1 stale preview errors after %s changes stay silent and cleanup leaves a reusable phase',async change=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{}}));
  let game=context('iracing'),host;const pending=previewBackend();
  const app=()=> <GameContext.Provider value={game}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>;
  const {rerender}=render(app());await settleVoices(()=>host);
  let preview;act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(1));
  let selection,finish;
  if(change==='selection')act(()=>{selection=host.spotter.library.trackSelection(()=>new Promise(resolve=>{finish=resolve;}));});
  else {game=change==='selected'?context('lmu','iracing'):context('lmu');rerender(app());}
  // A second preview cannot own the sending phase while the first request is pending.
  await act(async()=>host.testVoice('race'));expect(pending).toHaveLength(1);expect(host.phase).toBe('sending');
  await act(async()=>{pending[0].resolve({ok:false,json:async()=>({detail:'old preview error'})});await preview;});
  expect(host.error).not.toBe('old preview error');expect(host.phase).toBe('idle');expect(audio.play).not.toHaveBeenCalled();
  if(finish){
    await act(async()=>{finish();await selection;});
    await act(async()=>host.spotter.retrySelection());
  }
  game=context('iracing');rerender(app());await settleVoices(()=>host);
  act(()=>{preview=host.testVoice('race');});await waitFor(()=>expect(pending).toHaveLength(2));
  await act(async()=>{pending[1].resolve(response({audio_base64:'next-preview'}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);expect(host.phase).toBe('idle');
});

test.each(['coach','race','strategy','spotter'])('A4-R1 committed %s pack changes invalidate an already offered preview',async role=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{coach:'coach@1'}}));
  const pending=previewBackend();let host;
  render(<GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>);
  await settleVoices(()=>host);let preview;
  act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(1));
  await act(async()=>{pending[0].resolve(response({audio_base64:'offered'}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);const valid=audio.play.mock.calls[0][2].valid;expect(valid()).toBe(true);
  await act(async()=>host.spotter.changeSettings({voice_packs:{...host.spotter.settings.voice_packs,[role]:`${role}-next@1`}}));
  await settleVoices(()=>host);expect(valid()).toBe(false);
  await act(async()=>host.spotter.changeSettings({voice_packs:{coach:'coach@1'}}));
  await settleVoices(()=>host);expect(valid()).toBe(false);
  expect(audio.play).toHaveBeenCalledTimes(1);
});

test('A4-R1 changing the effective default spotter voice invalidates an offered preview',async()=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{}}));
  const pending=previewBackend();let host;
  render(<GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>);
  await settleVoices(()=>host);let preview;
  act(()=>{preview=host.testVoice('strategy');});await waitFor(()=>expect(pending).toHaveLength(1));
  await act(async()=>{pending[0].resolve(response({audio_base64:'offered'}));await preview;});
  expect(audio.play).toHaveBeenCalledTimes(1);
  const valid=audio.play.mock.calls[0][2].valid;expect(valid()).toBe(true);
  await act(async()=>host.spotter.changeSettings({voice:'Algieba'}));
  await settleVoices(()=>host);expect(valid()).toBe(false);
});

test('A4-R1 a current same-game preview error remains visible with saved pack settings',async()=>{
  localStorage.setItem('iracing.spotter.settings.iracing',JSON.stringify({voice:'Fenrir',voice_packs:{coach:'coach@1'}}));
  const pending=previewBackend();let host;
  render(<GameContext.Provider value={context('iracing')}><LiveCoach apiBase={fixtureApi} visible>{value=>{host=value;return null;}}</LiveCoach></GameContext.Provider>);
  await settleVoices(()=>host);let preview;
  act(()=>{preview=host.testVoice('coach');});await waitFor(()=>expect(pending).toHaveLength(1));
  await act(async()=>{pending[0].resolve({ok:false,json:async()=>({detail:'current preview error'})});await preview;});
  expect(host.error).toBe('current preview error');expect(host.phase).toBe('idle');expect(audio.play).not.toHaveBeenCalled();
});
