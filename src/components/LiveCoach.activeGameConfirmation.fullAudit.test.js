import React from 'react';
import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import App from '../App';
import useAudioOutput from '../useAudioOutput';
import LiveCoach from './LiveCoach';
import {GameContext} from '../lib/gameContext';
import {getVoiceMutationLane} from '../lib/voiceMutationLane';
import {PIT_WALL_KEY,readPitPreferences} from '../components/PitWall';

jest.mock('../useAudioOutput');
// Positive cases invoke the real hook. Only the explicit missing-field cases
// remove part of its public result to verify legacy callers fail closed.
let mockOmitActiveFields=[];
jest.mock('../useSpotter',()=>{
  const actual=jest.requireActual('../useSpotter');
  return {...actual,__esModule:true,default:(...args)=>{
    const value=actual.default(...args);
    if(!mockOmitActiveFields.length)return value;
    const result={...value};for(const key of mockOmitActiveFields){if(key==='null-active-settings')result.activeVoiceSettings=null;else if(key==='no-generation')delete result.selectionSync;else delete result[key];}return result;
  }};
});
jest.mock('../analysis/useAnalysisWorkspace',()=>({useAnalysisWorkspace:()=>({hoverHelpEnabled:false})}));
jest.mock('../analysis/useLmuWorkspace',()=>({useLmuWorkspace:()=>({})}));
jest.mock('../analysis/WorkspaceUi',()=>({SessionModeChangeDialog:()=>null}));
jest.mock('../components/HelpGuide',()=>({...jest.requireActual('../components/HelpGuide'),HelpLayer:()=>null}));
jest.mock('../components/UpdateCenter',()=>()=>null);
jest.mock('../components/manualLoading',()=>({manualOnOpen:()=>true,loadManual:jest.fn()}));
jest.mock('../desktop/labAudioDevices',()=>({listAudioDevices:async()=>({permission:'unavailable',devices:[]})}));

// Only the analysis shell is replaced. The selector below uses its exact
// ToggleGroup/onGameChange wiring (CornerLab.jsx:389). App, the runtime bridge,
// LiveCoach, useSpotter, settings storage, and the entire voice UI stay real.
let mockHost,mockGame;
jest.mock('../desktop/CornerLab',()=>{
  const React=require('react');
  const {useLabControls}=require('../desktop/DesktopRuntime');
  const {useGame,GameSettingsNotice}=require('../lib/gameContext');
  const {VoiceWorkspace}=require('../desktop/VoiceWorkspace');
  const {ToggleGroup,ToggleGroupItem}=require('../components/ui/toggle-group');
  return {__esModule:true,default:({game,onGameChange})=>{
    const runtime=useLabControls();mockHost=runtime.host;mockGame=useGame();
    return <><ToggleGroup type="single" variant="outline" size="sm" value={game} onValueChange={onGameChange} aria-label="게임 선택"><ToggleGroupItem value="iracing">iRacing</ToggleGroupItem><ToggleGroupItem value="lmu">LMU</ToggleGroupItem></ToggleGroup><GameSettingsNotice/><VoiceWorkspace runtime={runtime}/></>;
  }};
});
const oldFetch=global.fetch,oldSocket=global.WebSocket;
let output,calls,game='iracing',run='production-shaped-iracing-run';
const response=body=>({ok:true,json:async()=>body});
const snapshot=()=>({run_id:run,quiet:true,session_time:100,on_track:true,is_replay:false});
const note=()=>({id:'synthetic-current-fuel',created_at:1000,text:'자동 보고',source:'AUTO_REPORT',reply_source:'MEASURED',reply:'연료 확인',feelings:[],context:{connected:true,engineer:'strategy',report_key:'fuel_critical',snapshot:snapshot()}});
const state=()=>({selected:mockGame?.selectedGame,active:mockGame?.activeGame,live:mockGame?.liveGame,connected:mockHost?.status?.connected,run:mockHost?.status?.snapshot?.run_id,ready:mockHost?.spotter?.voiceSelectionReady,activeReady:mockHost?.spotter?.activeVoiceSelectionReady,generation:mockHost?.spotter?.selectionSync?.generation,settingsBusy:mockHost?.spotter?.settingsBusy,wallEnabled:mockHost?.wallEnabled,plays:output.play.mock.calls.length});
const settle=async()=>{await act(async()=>{for(let i=0;i<30;i++)await Promise.resolve();});};
const advance=async ms=>{await act(async()=>{jest.advanceTimersByTime(ms);for(let i=0;i<30;i++)await Promise.resolve();});};
beforeEach(()=>{
  jest.useFakeTimers();localStorage.clear();mockOmitActiveFields=[];calls=[];game='iracing';run='production-shaped-iracing-run';mockHost=null;mockGame=null;
  window.location.hash='#live';
  output={devices:[],outputId:'',supported:false,refresh:jest.fn(),changeOutput:jest.fn(),play:jest.fn(async()=>false),stop:jest.fn(),volume:1,muted:false,changeVolume:jest.fn(),toggleMute:jest.fn(),isPlaying:false,standby:false,
    rate:1.3,spotterRate:1.15,pitwallRate:1.15,effect:{level:'off',squelch:false,hiss:false,pops:'off',voice:100,noise:100},changeRate:jest.fn(),changeSpotterRate:jest.fn(),changePitwallRate:jest.fn(),changeEffect:jest.fn()};
  useAudioOutput.mockReturnValue(output);
  global.WebSocket=jest.fn(()=>({close:jest.fn()}));
  global.fetch=jest.fn(async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):null;
    calls.push({url,body,state:mockHost?state():null});
    if(url.endsWith('/status'))return response({connected:true,game,snapshot:snapshot(),speech:{available:false}});
    if(url.endsWith('/spotter/settings'))return response({settings:body});
    if(url.endsWith('/custom-voice-packs'))return response({packs:[]});
    if(url.endsWith('/install-status'))return response({state:'IDLE'});
    if(url.endsWith('/reports'))return response({pit_wall:{active:true},report:body.level==='off'?null:{note:note(),alert_categories:['pitwall.fuel_critical'],audio_base64:'synthetic-audio'}});
    if(url.endsWith('/overlay?game=iracing')||url.endsWith('/overlay?game=lmu'))return response({supported:false});
    return response({notes:[]});
  });
});
afterEach(async()=>{
  cleanup();await advance(10000);await settle();act(()=>jest.runAllTicks());
  console.log('INDEPENDENT_CLEANUP '+JSON.stringify({timersAfterUnmount:jest.getTimerCount(),websocketConstructed:global.WebSocket.mock.calls.length,websocketClosed:global.WebSocket.mock.results.filter(r=>r.value?.close?.mock.calls.length).length}));
  const timerDebt=jest.getTimerCount();jest.clearAllTimers();
  global.fetch=oldFetch;global.WebSocket=oldSocket;jest.useRealTimers();jest.restoreAllMocks();
  expect(timerDebt).toBe(0);
});
test('real App selector edits inactive LMU; fresh confirmed iRacing reports should remain usable, with current recovery',async()=>{
  render(<App/>);await settle();
  expect(state()).toMatchObject({selected:'iracing',active:'iracing',connected:true,ready:true});
  fireEvent.click(screen.getByRole('button',{name:'자동 보고 시작'}));await settle();
  expect(output.play).toHaveBeenCalledTimes(1);
  const before=state(),oldValid=output.play.mock.calls[0][2].valid;
  expect(oldValid()).toBe(true);
  fireEvent.click(screen.getByRole('radio',{name:'LMU'}));await settle();
  const afterSelection=state();
  expect(afterSelection).toMatchObject({selected:'lmu',active:'iracing',live:'iracing',connected:true,settingsBusy:false});
  expect(oldValid()).toBe(false); // Actual App remount invalidates the old owner.
  expect(screen.getAllByText(/여기서 바꾸는 LMU 설정은 LMU에 탔을 때 적용됩니다/)[0]).toBeVisible();
  // Drive the real inactive-game checkbox, not a render-prop callback.
  const fuel=document.getElementById('voice-alert-pitwall-fuel_critical');
  expect(fuel).toHaveAttribute('role','switch');
  fireEvent.click(fuel);await settle();
  expect(readPitPreferences(PIT_WALL_KEY,'lmu').alerts.fuel_critical).toBe(false);
  expect(readPitPreferences(PIT_WALL_KEY,'iracing').alerts.fuel_critical).toBe(true);
  const playBaseline=output.play.mock.calls.length,callBaseline=calls.length;
  fireEvent.click(screen.getByRole('button',{name:'자동 보고 시작'}));await settle();await advance(4000);
  const inactive=state(),inactiveOffered=output.play.mock.calls.length-playBaseline;
  const activeRequests=calls.slice(callBaseline).filter(c=>c.url.endsWith('/reports')&&c.body.level!=='off');
  expect(activeRequests.length).toBeGreaterThan(0);
  expect(activeRequests.every(c=>c.body.alerts.fuel_critical===true)).toBe(true);
  fireEvent.click(screen.getByRole('radio',{name:'iRacing'}));await settle();
  expect(state()).toMatchObject({selected:'iracing',active:'iracing',ready:true,connected:true});
  fireEvent.click(screen.getByRole('button',{name:'자동 보고 시작'}));await settle();
  const recovery=state();expect(recovery.plays).toBe(playBaseline+inactiveOffered+1);
  expect(output.play.mock.calls.at(-1)[2].valid()).toBe(true);
  console.log('PRODUCTION_CONTRACT '+JSON.stringify({before,afterSelection,inactive,inactiveOffered,activeRequests,currentRecovery:recovery,oldValidAfterABA:oldValid(),settingsCalls:calls.filter(c=>c.url.endsWith('/spotter/settings'))}));
  expect(oldValid()).toBe(false);
  expect(inactive).toMatchObject({activeReady:true,ready:false,generation:2,active:'iracing',run:'production-shaped-iracing-run'});
  expect(inactiveOffered).toBeGreaterThan(0);
});


let serial=0;
const IR='iracing.spotter.settings.iracing',LM='iracing.spotter.settings.lmu';
function fixture({selected='iracing',active='iracing',ir={voice:'Fenrir',voice_packs:{strategy:'IR@1'}},lm={voice:'Algieba',voice_packs:{strategy:'LM@1'}},deferReports=false}={}){
  localStorage.setItem(IR,JSON.stringify(ir));localStorage.setItem(LM,JSON.stringify(lm));
  const f={api:`http://active-confirmation-${++serial}`,context:{selectedGame:selected,activeGame:active,liveGame:active},
    connected:true,run:'active-confirmation-run',requests:[],heldReports:[],server:null,deferSelection:false,reportEnabled:true};
  f.note=()=>({id:'active-note',created_at:1000,text:'자동 보고',reply:'연료 확인',source:'AUTO_REPORT',feelings:[],
    context:{connected:f.connected,engineer:'strategy',report_key:'fuel_critical',snapshot:{run_id:f.run,quiet:true}}});
  global.fetch=jest.fn(async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):null;f.requests.push({url,body});
    if(url.endsWith('/status'))return response({connected:f.connected,game:f.context.activeGame,snapshot:{run_id:f.run,quiet:true}});
    if(url.endsWith('/custom-voice-packs'))return response({packs:['IR@1','LM@1'].map(key=>({key,name:key,roles:{strategy:1}}))});
    if(url.endsWith('/install-status'))return response({state:'IDLE'});
    if(url.endsWith('/spotter/settings')||url.endsWith('/spotter/prepare')){
      const complete=()=>{f.server=body;return response({settings:body,voice:body.voice,clips:{test:{audio_base64:'prepared-test'}}});};
      if(f.deferSelection){f.deferSelection=false;return new Promise(resolve=>{f.finishSelection=()=>resolve(complete());});}
      return complete();
    }
    if(url.endsWith('/reports/active-note/ack'))return response({note:f.note()});
    if(url.endsWith('/reports')&&body.level!=='off'&&deferReports)return new Promise(resolve=>f.heldReports.push({ready:f.host.spotter.activeVoiceSelectionReady,generation:f.host.spotter.selectionSync.generation,run:f.host.status?.snapshot?.run_id,finish:()=>resolve(response({report:{note:f.note(),alert_categories:['pitwall.fuel_critical'],audio_base64:'deferred-current'}}))}));
    if(url.endsWith('/reports'))return response({pit_wall:{active:true},report:body.level==='off'||!f.reportEnabled?null:
      {note:f.note(),alert_categories:['pitwall.fuel_critical'],audio_base64:`voice:${f.server?.voice}:packs:${JSON.stringify(f.server?.voice_packs)}`}});
    return response({notes:[]});
  });
  const page=()=> <GameContext.Provider value={f.context}><LiveCoach apiBase={f.api} visible>{host=>{f.host=host;return null;}}</LiveCoach></GameContext.Provider>;
  f.view=render(page());f.rerender=()=>f.view.rerender(page());
  f.start=async()=>{act(()=>f.host.toggleWall());await settle();};
  f.latest=()=>output.play.mock.calls.at(-1)?.[2];
  f.acks=()=>f.requests.filter(r=>r.url.endsWith('/reports/active-note/ack'));
  return f;
}
async function current(f){await settle();expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);await f.start();expect(f.latest().valid()).toBe(true);return f.latest();}

test.each([
  ['same editor and active','iracing','iracing','Fenrir','Fenrir',{},{}],
  ['inactive editor equal voice and packs','lmu','iracing','Fenrir','Fenrir',{strategy:'IR@1'},{strategy:'IR@1'}],
  ['inactive editor different voices','lmu','iracing','Fenrir','Algieba',{},{}],
  ['inactive editor different packs','lmu','iracing','Fenrir','Fenrir',{strategy:'IR@1'},{strategy:'LM@1'}],
  ['inactive editor different voices and packs','lmu','iracing','Fenrir','Algieba',{strategy:'IR@1'},{strategy:'LM@1'}],
  ['reverse active LMU','iracing','lmu','Fenrir','Algieba',{strategy:'IR@1'},{strategy:'LM@1'}],
])('active report confirmation: %s',async(_name,selected,active,irVoice,lmVoice,irPacks,lmPacks)=>{
  const f=fixture({selected,active,ir:{voice:irVoice,voice_packs:irPacks},lm:{voice:lmVoice,voice_packs:lmPacks}});
  const option=await current(f),expected=active==='iracing'?{voice:irVoice,voice_packs:irPacks}:{voice:lmVoice,voice_packs:lmPacks};
  expect(f.host.spotter.activeVoiceSettings).toMatchObject(expected);
  expect(f.host.spotter.voiceSelectionReady).toBe(selected===active);
  expect(f.server).toMatchObject(expected);
  expect(output.play.mock.calls.at(-1)[0]).toBe(`voice:${expected.voice}:packs:${JSON.stringify(expected.voice_packs)}`);
  const callsBefore=f.requests.filter(r=>r.url.endsWith('/spotter/settings')).length;
  if(selected!==active){await act(async()=>f.host.spotter.changeSettings({voice:'Schedar',voice_packs:{strategy:'editor@1'}}));await settle();
    expect(f.host.spotter.settings.voice).toBe('Schedar');expect(f.host.spotter.activeVoiceSettings).toMatchObject(expected);
    expect(f.requests.filter(r=>r.url.endsWith('/spotter/settings'))).toHaveLength(callsBefore);expect(option.valid()).toBe(true);}
  f.view.unmount();expect(option.valid()).toBe(false);
});

test.each(['activeVoiceSelectionReady','activeVoiceSettings','null-active-settings','no-generation'])('missing active field %s never borrows selected preview authorization',async field=>{
  const f=fixture();await settle();expect(f.host.spotter.voiceSelectionReady).toBe(true);
  mockOmitActiveFields=[field];f.rerender();await f.start();await advance(2000);
  expect(f.host.spotter.voiceSelectionReady).toBe(true);expect(output.play).not.toHaveBeenCalled();expect(f.acks()).toHaveLength(0);
  mockOmitActiveFields=[];f.rerender();await settle();expect(f.latest().valid()).toBe(true);f.view.unmount();
});

test('pending actual active confirmation rejects reports and recovers only after the current response',async()=>{
  const f=fixture({selected:'lmu'});f.deferSelection=true;
  // Initial mount selection begins in a microtask, so this holds its real HTTP response.
  await settle();expect(f.finishSelection).toBeDefined();expect(f.host.spotter.activeVoiceSelectionReady).toBe(false);
  await f.start();expect(output.play).not.toHaveBeenCalled();expect(f.acks()).toHaveLength(0);
  await act(async()=>f.finishSelection());await settle();expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);
  expect(f.latest().valid()).toBe(true);f.view.unmount();
});

test('actual busy lane invalidates old active report and restores only a fresh owner',async()=>{
  const f=fixture({selected:'lmu'}),old=await current(f);let release,pending;
  act(()=>{pending=getVoiceMutationLane(f.api).run('install',()=>new Promise(resolve=>{release=resolve;}));});await settle();
  expect(f.host.spotter.activeVoiceSelectionReady).toBe(false);expect(old.valid()).toBe(false);
  const count=output.play.mock.calls.length;await advance(2000);expect(output.play).toHaveBeenCalledTimes(count);
  await act(async()=>{release();await pending;});await settle();
  expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);expect(f.latest().valid()).toBe(true);expect(old.valid()).toBe(false);f.view.unmount();
});

test('actual uncertain transport lane permanently rejects active audio despite matching editor',async()=>{
  const f=fixture(),old=await current(f);act(()=>getVoiceMutationLane(f.api).uncertain());await settle();
  expect(f.host.spotter.selectionSync.status).toBe('unknown');expect(f.host.spotter.activeVoiceSelectionReady).toBe(false);
  expect(old.valid()).toBe(false);const count=output.play.mock.calls.length;await advance(2000);
  expect(output.play).toHaveBeenCalledTimes(count);expect(f.acks()).toHaveLength(0);f.view.unmount();
});

test.each(['game','disconnect','missing-run','run','API','voice','pack'])('current active operation rejects %s ABA and fresh confirmed recovery is distinct',async change=>{
  const f=fixture(),old=await current(f);const api=f.api,context=f.context;
  if(change==='voice'||change==='pack'){
    await act(async()=>f.host.spotter.changeSettings(change==='voice'?{voice:'Algieba'}:{voice_packs:{strategy:'LM@1'}}));await settle();expect(old.valid()).toBe(false);
    await act(async()=>f.host.spotter.changeSettings(change==='voice'?{voice:'Fenrir'}:{voice_packs:{strategy:'IR@1'}}));
  }else{
    if(change==='game')f.context={selectedGame:'lmu',activeGame:'lmu',liveGame:'lmu'};
    if(change==='disconnect')f.connected=false;
    if(change==='missing-run')f.run=undefined;
    if(change==='run')f.run='other-run';
    if(change==='API')f.api+='-other';
    f.rerender();await advance(1200);expect(old.valid()).toBe(false);
    f.context=context;f.connected=true;f.run='active-confirmation-run';f.api=api;f.rerender();await advance(1200);
  }
  await settle();await advance(2000);expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);
  expect(f.latest()).not.toBe(old);expect(f.latest().valid()).toBe(true);expect(old.valid()).toBe(false);expect(f.acks()).toHaveLength(0);f.view.unmount();
});

test('completion ACK belongs to current active report and an inactive edit preserves that current owner',async()=>{
  output.play.mockImplementation(async(_audio,_mime,option)=>{option.onStatus('started');return true;});
  const f=fixture({selected:'lmu'}),option=await current(f);expect(f.acks()).toHaveLength(0);
  await act(async()=>f.host.spotter.changeSettings({voice:'Schedar'}));await settle();expect(option.valid()).toBe(true);
  act(()=>option.onStatus('completed'));await settle();expect(f.acks()).toHaveLength(1);expect(f.acks()[0].body).toEqual({audio_completed:true});f.view.unmount();
});

test('completion of an old active selection cannot ACK and a fresh current operation can complete',async()=>{
  output.play.mockImplementation(async(_audio,_mime,option)=>{option.onStatus('started');return true;});
  const f=fixture(),old=await current(f);await act(async()=>f.host.spotter.changeSettings({voice:'Algieba'}));await settle();
  expect(old.valid()).toBe(false);act(()=>old.onStatus('completed'));await settle();expect(f.acks()).toHaveLength(0);
  const fresh=f.latest();expect(fresh).not.toBe(old);expect(fresh.valid()).toBe(true);
  act(()=>fresh.onStatus('completed'));await settle();expect(f.acks()).toHaveLength(1);f.view.unmount();
});

test('actual preparation retains fail-closed active confirmation until matching prepared clips arrive',async()=>{
  const f=fixture(),old=await current(f);f.deferSelection=true;let preparing;
  act(()=>{preparing=f.host.spotter.toggle();});await settle();
  expect(f.host.spotter.preparing).toBe(true);expect(f.host.spotter.activeVoiceSelectionReady).toBe(false);
  expect(old.valid()).toBe(false);expect(f.finishSelection).toBeDefined();expect(f.acks()).toHaveLength(0);
  await act(async()=>{f.finishSelection();await preparing;});await settle();
  expect(f.host.spotter.preparing).toBe(false);expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);
  expect(f.latest().valid()).toBe(true);expect(old.valid()).toBe(false);f.view.unmount();
});

test('a first unready report response is discarded and a separately issued current report recovers',async()=>{
  const f=fixture({deferReports:true});await f.start();
  const first=f.heldReports[0];expect(first).toBeDefined();expect(first.ready).toBe(false);
  expect(f.host.spotter.activeVoiceSelectionReady).toBe(true);
  await act(async()=>first.finish());await settle();expect(output.play).not.toHaveBeenCalled();expect(f.acks()).toHaveLength(0);
  const fresh=f.heldReports.at(-1);expect(fresh).not.toBe(first);expect(fresh.ready).toBe(true);
  await act(async()=>fresh.finish());await settle();expect(f.latest().valid()).toBe(true);expect(f.acks()).toHaveLength(0);
  console.log('UNREADY_CURRENT '+JSON.stringify({first:{ready:first.ready,generation:first.generation,run:first.run},fresh:{ready:fresh.ready,generation:fresh.generation,run:fresh.run},plays:output.play.mock.calls.length}));
  f.view.unmount();
});
