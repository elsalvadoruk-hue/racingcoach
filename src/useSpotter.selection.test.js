import React from 'react';
import {act, renderHook, waitFor} from '@testing-library/react';
import useSpotter from './useSpotter';
import {GameContext, useGameSettings} from './lib/gameContext';
import {PIT_WALL_KEY, readPitPreferences} from './components/PitWall';
import {writeGameItem} from './lib/gameStorage';
// Independent test pages use distinct API identities; production lanes never reset.
let fixtureSerial = 0, fixtureApi;
const originalFetch=global.fetch, originalSocket=global.WebSocket;
const response=value=>({ok:true,status:200,json:async()=>value});
const manifest={voice:'Fenrir',clips:{test:{audio_base64:'test'},left:{audio_base64:'left'}}};
let audio,sockets;
beforeEach(()=>{
  fixtureApi = `http://fixture-${++fixtureSerial}`;
 localStorage.clear();sockets=[];
 audio={play:jest.fn(async()=>true),setPriorityGate:jest.fn(),cancelPriority:jest.fn(),volume:1,muted:false};
 global.WebSocket=jest.fn(()=>{const s={close:jest.fn()};sockets.push(s);return s;});
 global.fetch=jest.fn(async url=>response(url.endsWith('/custom-voice-packs')?{packs:[]}:url.endsWith('/install-status')?{state:'IDLE'}:manifest));
});
afterEach(()=>{global.fetch=originalFetch;global.WebSocket=originalSocket;});
test('actual library rejects another active selection before queue generation and settings mutate',async()=>{
 const {result,unmount}=renderHook(()=>useSpotter(fixtureApi,audio));
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());
 let finish,external;
 act(()=>{external=result.current.library.trackSelection(()=>new Promise(r=>{finish=r;}));});
 const before=global.fetch.mock.calls.length;
 await act(async()=>result.current.changeSettings({voice:'Algieba'}));
 expect(result.current.settings.voice).toBe('Fenrir');expect(result.current.voice).toBe('Fenrir');
 expect(global.fetch.mock.calls.slice(before).some(c=>c[0].includes('/spotter/'))).toBe(false);
 expect(result.current.settingsBusy).toBe(false);expect(result.current.error).toBeTruthy();
 await act(async()=>{finish();await external;});
 await act(async()=>result.current.changeSettings({voice:'Algieba'}));
 expect(result.current.settings.voice).toBe('Algieba');unmount();
});
test('actual library selection leaves prepared side safety available while information waits',async()=>{
 const {result,unmount}=renderHook(()=>useSpotter(fixtureApi,audio));
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());
 await act(async()=>result.current.toggle());
 const normal=global.fetch;let finish,change;
 global.fetch=jest.fn((url,opts)=>url.endsWith('/prepare')?new Promise(r=>{finish=r;}):normal(url,opts));
 act(()=>{change=result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'spotter',active:true,occupied:true,state:2,raw_state:2,run_id:'run',current_key:'left',events:[{key:'left',state:2,serial:1,run_id:'run',expires_in_ms:600}],serial:1,radio:{connected:true,run_id:'run',events:[]}})}));
 await act(async()=>{});expect(audio.play).toHaveBeenCalledWith('left',expect.anything(),expect.anything());
 await act(async()=>{finish(response(manifest));await change;});unmount();
});
test.each([['iracing','lmu'],['lmu','iracing']])('constant API %s to %s waits for its selection lock and ignores old results',async(from,to)=>{
 let game={selectedGame:from,activeGame:from};
 const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
 const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio),{wrapper});
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
 const normal=global.fetch;let oldFinish,newFinish,change,applied=false;
 global.fetch=jest.fn((url,opts)=>{
  if(url.endsWith('/settings'))applied=true;
  return url.endsWith('/prepare')?new Promise(r=>{if(applied)newFinish=r;else oldFinish=r;}):normal(url,opts);
 });
 act(()=>{change=result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
 game={selectedGame:to,activeGame:to};rerender();
 expect(newFinish).toBeUndefined(); // The raw old mutation still owns the server lane.
 await act(async()=>{oldFinish(response({...manifest,voice:'Algieba'}));await change;});
 await waitFor(()=>expect(newFinish).toBeDefined());
 expect(result.current.settingsBusy).toBe(true);expect(result.current.settings.voice).toBe('Fenrir');
 await act(async()=>newFinish(response(manifest)));expect(result.current.settingsBusy).toBe(false);
 expect(result.current.enabled).toBe(true);expect(result.current.error).toBe('');unmount();
});

test.each(['prepare','rollback'])('latest game survives rapid A-B-A while awaiting raw %s and discarding old UI replies',async phase=>{
 let game={selectedGame:'iracing',activeGame:'iracing'};
 const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
 const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio),{wrapper});
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
 const normal=global.fetch,pending=[];let settingsCalls=0,prepareCalls=0,change;
 global.fetch=jest.fn((url,opts)=>{
  if(url.endsWith('/settings'))settingsCalls++;
  if(url.endsWith('/prepare')){
   prepareCalls++;
   if(phase==='rollback' && prepareCalls===1)return Promise.resolve({ok:false,json:async()=>({detail:'synthetic failure'})});
   return new Promise(r=>pending.push(r));
  }
  return normal(url,opts);
 });
 act(()=>{change=result.current.changeSettings({voice:'Algieba'});});await act(async()=>{});
 game={selectedGame:'lmu',activeGame:'lmu'};rerender();
 game={selectedGame:'iracing',activeGame:'iracing'};rerender();
 expect(settingsCalls).toBe(0);
 await act(async()=>{pending[0](response({...manifest,voice:'Algieba'}));await change;});
 await waitFor(()=>expect(pending.length).toBe(2));
 expect(settingsCalls).toBe(1); // Only the latest queued game takes the lane.
 expect(result.current.settingsBusy).toBe(true);
 await act(async()=>pending[1](response(manifest)));
 expect(result.current.enabled).toBe(true);expect(result.current.settingsBusy).toBe(false);
 expect(result.current.voice).toBe('Fenrir');expect(result.current.error).toBe('');unmount();
});

test('game switch never clears or aborts a separate installation owner',async()=>{
 let game={selectedGame:'iracing',activeGame:'iracing'};
 const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
 const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio),{wrapper});
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
 const normal=global.fetch;let finish,install;
 global.fetch=jest.fn((url,opts)=>url.endsWith('/import')?new Promise(r=>{finish=r;}):normal(url,opts));
 act(()=>{install=result.current.library.install('/synthetic');});await act(async()=>{});
 game={selectedGame:'lmu',activeGame:'lmu'};rerender();await act(async()=>{});
 expect(result.current.library.operation.kind).toBe('install');expect(result.current.library.operation.state).toBe('RUNNING');
 expect(result.current.enabled).toBe(true);expect(result.current.settingsBusy).toBe(true);
 await act(async()=>{finish(response({imported:{key:'synthetic@1'}}));await install;});
 await waitFor(()=>expect(result.current.voiceSelectionReady).toBe(true));
 expect(result.current.library.operation.state).toBe('COMPLETE');unmount();
});

test.each(['disable','unmount'])('new-game preparation %s discards UI ownership but awaits the raw selection',async ending=>{
 let game={selectedGame:'iracing',activeGame:'iracing'};
 const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
 const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio),{wrapper});
 await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
 const normal=global.fetch;let finish,signal;
 global.fetch=jest.fn((url,opts)=>url.endsWith('/prepare')?new Promise(r=>{finish=r;signal=opts.signal;}):normal(url,opts));
 game={selectedGame:'lmu',activeGame:'lmu'};rerender();await waitFor(()=>expect(finish).toBeDefined());
 if(ending==='disable')await act(async()=>result.current.toggle());else unmount();
 expect(signal).toBeUndefined();
 await expect(result.current.library.trackSelection(async()=>{})).rejects.toThrow('진행 중');
 await act(async()=>finish(response({...manifest,voice:'Algieba'})));
 if(ending==='disable'){
  expect(result.current.enabled).toBe(false);expect(result.current.settingsBusy).toBe(false);
  let ran=false;await act(async()=>result.current.library.trackSelection(async()=>{ran=true;}));
  expect(ran).toBe(true);unmount();
 }
});

const policyEvent=(id,extra={})=>({id:`run:${id}`,serial:1,key:'fuel_critical',engineer:'strategy',priority:2,run_id:'run',expires_in_ms:10000,...extra});
const policyFrame=(events,quiet=true)=>({type:'spotter',active:true,occupied:false,state:1,raw_state:1,run_id:'run',serial:1,events:[],radio:{connected:true,run_id:'run',quiet,events}});
const sendPolicy=(socket,events,quiet=true)=>act(()=>socket.onmessage({data:JSON.stringify(policyFrame(events,quiet))}));

test.each(['category','multi-category','global','active game'])('A4 real WS cancels rendering after %s changes and never resurrects its old response',async transition=>{
  let options={specialists:true,wallAlerts:{fuel_critical:true,battle:true,race_tire_push:true}},game={selectedGame:'iracing',activeGame:'iracing'};
  const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
  const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio,options),{wrapper});
  await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
  const normal=global.fetch;let finish,signal;
  global.fetch=jest.fn((url,opts)=>url.includes('/render')?new Promise(resolve=>{finish=resolve;signal=opts.signal;}):normal(url,opts));
  const event=policyEvent('render',{alert_categories:transition==='multi-category'?['pitwall.fuel_critical','pitwall.battle']:['pitwall.fuel_critical']});
  sendPolicy(sockets[0],[event]);await waitFor(()=>expect(finish).toBeDefined());
  if(transition==='active game')game={selectedGame:'lmu',activeGame:'lmu'};
  else options={...options,specialists:transition!=='global',wallAlerts:{...options.wallAlerts,[transition==='multi-category'?'battle':'fuel_critical']:transition==='global'}};
  rerender();expect(signal.aborted).toBe(true);
  if(transition!=='active game'){options={specialists:true,wallAlerts:{fuel_critical:true,battle:true,race_tire_push:true}};rerender();}
  await act(async()=>finish(response({event,audio_parts:['old-a','old-b']})));
  expect(audio.play).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/ack'))).toHaveLength(0);
  unmount();
});

test('A4 real WS purges a queued category, and only a fresh event can play after reenable',async()=>{
  let wallAlerts={fuel_critical:true};
  const {result,rerender,unmount}=renderHook(()=>useSpotter(fixtureApi,audio,{wallAlerts}));
  await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
  const queued=policyEvent('queued',{priority:0,cached:true,audio_key:'test'});
  sendPolicy(sockets[0],[queued],false);await act(async()=>{});expect(audio.play).not.toHaveBeenCalled();
  wallAlerts={fuel_critical:false};rerender();wallAlerts={fuel_critical:true};rerender();
  sendPolicy(sockets[0],[queued],true);await act(async()=>{});expect(audio.play).not.toHaveBeenCalled();
  sendPolicy(sockets[0],[policyEvent('fresh',{priority:0,cached:true,audio_key:'test',serial:2})],true);
  await waitFor(()=>expect(audio.play).toHaveBeenCalledWith('test','audio/mpeg',expect.any(Object)));
  unmount();
});

test('A4 global off masks known wall categories but preserves the existing tire exception and safety',async()=>{
  const {result,unmount}=renderHook(()=>useSpotter(fixtureApi,audio,{specialists:false,wallAlerts:{fuel_critical:true,race_tire_push:true}}));
  await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
  sendPolicy(sockets[0],[policyEvent('fuel',{cached:true,audio_key:'test'})]);await act(async()=>{});
  expect(audio.play).not.toHaveBeenCalled();
  const tire=policyEvent('tire',{key:'race_tire_push',cached:true,audio_key:'test',alert_categories:['pitwall.race_tire_push']});
  sendPolicy(sockets[0],[tire]);await waitFor(()=>expect(audio.play).toHaveBeenCalledTimes(1));
  act(()=>sockets[0].onmessage({data:JSON.stringify({...policyFrame([]),occupied:true,state:2,raw_state:2,current_key:'left',serial:2,
    events:[{key:'left',state:2,serial:2,run_id:'run',expires_in_ms:600}]})}));
  await waitFor(()=>expect(audio.play).toHaveBeenCalledWith('left','audio/mpeg',expect.objectContaining({priority:3})));
  const valid=audio.play.mock.calls.find(([clip])=>clip==='left')[2].valid;
  expect(valid()).toBe(true);
  const expired=Date.now()+601,now=jest.spyOn(Date,'now').mockReturnValue(expired);
  expect(valid()).toBe(false);now.mockRestore();unmount();
});

const readPolicy=game=>readPitPreferences(PIT_WALL_KEY,game);
const writePolicy=(game,value)=>writeGameItem(PIT_WALL_KEY,game,JSON.stringify(value));
test('A4 editing inactive-game alerts through real game settings leaves active WS rendering eligible',async()=>{
  let game={selectedGame:'lmu',activeGame:'iracing'};
  const wrapper=({children})=><GameContext.Provider value={game}>{children}</GameContext.Provider>;
  const {result,rerender,unmount}=renderHook(()=>{
    const [wall,editWall,applied]=useGameSettings(readPolicy,writePolicy);
    return {...useSpotter(fixtureApi,audio,{wallAlerts:applied.alerts}),wall,editWall};
  },{wrapper});
  await waitFor(()=>expect(result.current.library.view).not.toBeNull());await act(async()=>result.current.toggle());
  const normal=global.fetch;let finish,signal;
  global.fetch=jest.fn((url,opts)=>url.includes('/render')?new Promise(resolve=>{finish=resolve;signal=opts.signal;}):normal(url,opts));
  const event=policyEvent('inactive');sendPolicy(sockets[0],[event]);await waitFor(()=>expect(finish).toBeDefined());
  act(()=>result.current.editWall(current=>({...current,alerts:{...current.alerts,fuel_critical:false}})));
  expect(signal.aborted).toBe(false);
  expect(readPolicy('lmu').alerts.fuel_critical).toBe(false);expect(readPolicy('iracing').alerts.fuel_critical).toBe(true);
  await act(async()=>finish(response({event,audio_base64:'active-audio'})));
  expect(audio.play).toHaveBeenCalledWith('active-audio','audio/mpeg',expect.any(Object));
  const valid=audio.play.mock.calls[0][2].valid;expect(valid()).toBe(true);
  game={selectedGame:'lmu',activeGame:'lmu'};rerender();expect(valid()).toBe(false);unmount();
});
