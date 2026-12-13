import React from 'react';
import {act,renderHook,waitFor} from '@testing-library/react';
import useSpotter from './useSpotter';

const originalFetch=global.fetch,originalSocket=global.WebSocket;
const reply=value=>({ok:true,status:200,json:async()=>value});
const saved={voice:'Schedar',formation_calls:8,repeat_seconds:3,
  voice_packs:{spotter:'standard-short-spotter-schedar@2.5.0'}};
let requests,audio;
beforeEach(()=>{
  localStorage.clear();localStorage.setItem('iracing.spotter.settings',JSON.stringify(saved));
  requests=[];
  audio={play:jest.fn(async()=>true),setPriorityGate:jest.fn(),cancelPriority:jest.fn(),muted:false,volume:1};
  global.WebSocket=jest.fn(()=>({close:jest.fn()}));
  global.fetch=jest.fn((url,options={})=>{
    if(url.endsWith('/custom-voice-packs'))return Promise.resolve(reply({packs:[]}));
    if(url.endsWith('/install-status'))return Promise.resolve(reply({state:'IDLE'}));
    if(url.endsWith('/spotter/settings')){
      const request={body:JSON.parse(options.body),signal:options.signal};requests.push(request);
      return new Promise((resolve,reject)=>{
        const abort=()=>reject(options.signal.reason || new DOMException('signal is aborted without reason','AbortError'));
        if(options.signal?.aborted){abort();return;}
        options.signal?.addEventListener('abort',abort,{once:true});
        Promise.resolve().then(()=>resolve(reply({settings:request.body})));
      });
    }
    return Promise.resolve(reply({}));
  });
});
afterEach(()=>{global.fetch=originalFetch;global.WebSocket=originalSocket;});
test.each(['spotter','coach'])('restoring a saved %s voice under Strict Mode sends one live request and stays usable',async role=>{
  const choices={[role]:saved.voice_packs.spotter};
  localStorage.setItem('iracing.spotter.settings',JSON.stringify({...saved,voice_packs:choices}));
  const {result,unmount}=renderHook(()=>useSpotter('http://test',audio),{reactStrictMode:true});
  await waitFor(()=>expect(result.current.library.operation?.state).toBe('COMPLETE'));
  expect(requests).toHaveLength(1);
  expect(requests[0].signal).toBeUndefined(); // Mutations cannot be cancelled to unlock the server lane.
  expect(requests[0].body.voice_packs).toEqual(choices);
  expect(result.current.error).toBe('');
  expect(result.current.settingsBusy).toBe(false);
  await act(()=>result.current.changeSettings({voice:'Fenrir',voice_packs:{},custom_pack:null}));
  expect(result.current.settings.voice).toBe('Fenrir');
  expect(result.current.library.operation.state).toBe('COMPLETE');
  expect(result.current.error).toBe('');
  unmount();
});

test('a real restore rejection stays visible and an explicit retry can succeed',async()=>{
  const validFetch=global.fetch;
  global.fetch=jest.fn((url,options)=>url.endsWith('/spotter/settings')
    ?Promise.resolve({ok:false,status:422,json:async()=>({detail:'선택한 음성팩을 확인하세요.'})}):validFetch(url,options));
  const {result,unmount}=renderHook(()=>useSpotter('http://test',audio),{reactStrictMode:true});
  await waitFor(()=>expect(result.current.library.operation?.state).toBe('FAILED'));
  expect(result.current.library.operation.error).toBe('선택한 음성팩을 확인하세요.');
  expect(result.current.settingsBusy).toBe(false);
  global.fetch=validFetch;
  await act(()=>result.current.changeSettings({voice:'Fenrir',voice_packs:{},custom_pack:null}));
  expect(result.current.library.operation.state).toBe('COMPLETE');
  expect(result.current.error).toBe('');
  unmount();
});

test('unmount before saved-voice restoration starts sends no settings request',async()=>{
  const {unmount}=renderHook(()=>useSpotter('http://test',audio),{reactStrictMode:true});
  unmount();await act(async()=>{});
  expect(requests).toHaveLength(0);
});

test('a built-in voice explicitly clears previous server packs without migrating storage',async()=>{
  localStorage.setItem('iracing.spotter.settings',JSON.stringify({...saved,voice_packs:{}}));
  const before=localStorage.getItem('iracing.spotter.settings');
  const {result,unmount}=renderHook(()=>useSpotter('http://test',audio),{reactStrictMode:true});
  await act(async()=>{});
  expect(requests).toHaveLength(1);
  expect(requests[0].body.voice_packs).toEqual({});
  expect(requests[0].body.custom_pack).toBeNull();
  expect(result.current.voiceSelectionReady).toBe(true);
  expect(localStorage.getItem('iracing.spotter.settings')).toBe(before);
  expect(localStorage.getItem('iracing.spotter.settings.iracing')).toBeNull();
  expect(result.current.settingsBusy).toBe(false);
  unmount();
});

test('normal saved-voice restoration does not repeat on library or settings rerenders',async()=>{
  const {result,rerender,unmount}=renderHook(()=>useSpotter('http://test',audio));
  await waitFor(()=>expect(result.current.library.operation?.state).toBe('COMPLETE'));
  rerender();
  act(()=>window.dispatchEvent(new Event('voice-library-changed')));
  await waitFor(()=>expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/custom-voice-packs')).length).toBeGreaterThan(1));
  expect(requests).toHaveLength(1);
  expect(result.current.settings.voice).toBe('Schedar');
  expect(result.current.settings.formation_calls).toBe(8);
  expect(result.current.error).toBe('');
  unmount();
});

test.each([[true,0,5],[false,0,0],[undefined,0,0],[true,8,8]])(
  'formation enabled=%s and saved count=%i restore a consistent setting', async (enabled,count,expected) => {
    localStorage.setItem('iracing.spotter.settings',JSON.stringify({...saved,formation_calls:count,alerts:{formation:enabled}}));
    const {result,unmount}=renderHook(()=>useSpotter('http://test',audio));
    await waitFor(()=>expect(requests).toHaveLength(1));
    expect(result.current.settings.formation_calls).toBe(expected);
    expect(requests[0].body.formation_calls).toBe(expected);
    expect(requests[0].body.alerts.formation).toBe(enabled===true);
    unmount();
  });
