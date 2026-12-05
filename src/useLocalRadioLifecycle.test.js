import {act,renderHook} from '@testing-library/react';
import useLocalRadio from './useLocalRadio';
import {VoiceRecorder} from './voiceAudio';

const originalFetch=global.fetch,originalSocket=global.WebSocket;
jest.mock('./components/SessionLogAutoSend',()=>({useSessionLogAuto:()=>({state:{enabled:true,available:true}})}));
jest.mock('./useSpeechShortcut',()=>()=>({}));
jest.mock('./voiceAudio',()=>({VoiceRecorder:class {
  async open(){return {};}
  async start(){}
  async finish(){return 'fixture-audio';}
  close(){}
}}));
beforeEach(()=>{
 localStorage.clear();
 global.WebSocket=jest.fn(()=>({close:jest.fn(),send:jest.fn()}));
 Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:jest.fn(async()=>({getTracks:()=>[{stop:jest.fn()}]}))}});
 global.fetch=jest.fn(async url=>({ok:true,json:async()=>url.endsWith('/captures')?{capture_id:'fixture-capture'}:{}}));
});
afterEach(()=>{jest.restoreAllMocks();global.fetch=originalFetch;global.WebSocket=originalSocket;});

test('ready signal waits for captured input and does not wait for slow position metadata',async()=>{
 let inputReady,metadataReady;
 jest.spyOn(VoiceRecorder.prototype,'start').mockImplementation(()=>new Promise(resolve=>{inputReady=resolve;}));
 const original=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/captures')
  ?new Promise(resolve=>{metadataReady=()=>resolve({ok:true,json:async()=>({capture_id:'fixture-capture'})});}):original(url,...args));
 const cue={pause:jest.fn()},onReady=jest.fn(()=>cue);
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onReady}));
 await act(async()=>view.result.current.prepare());
 let starting;await act(async()=>{starting=view.result.current.start();});
 expect(onReady).not.toHaveBeenCalled();
 await act(async()=>inputReady());
 expect(onReady).toHaveBeenCalledTimes(1);
 expect(onReady.mock.calls[0][0]()).toBe(true);
 expect(view.result.current.phase).toBe('starting');
 await act(async()=>{metadataReady();await starting;});
 await act(async()=>view.result.current.finish());
 expect(cue.pause).toHaveBeenCalledTimes(1);
 expect(onReady.mock.calls[0][0]()).toBe(false);
});

test('releasing before input readiness never emits a late ready signal',async()=>{
 let inputReady;
 jest.spyOn(VoiceRecorder.prototype,'start').mockImplementation(()=>new Promise(resolve=>{inputReady=resolve;}));
 const onReady=jest.fn();
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onReady}));
 await act(async()=>view.result.current.prepare());
 let starting;await act(async()=>{starting=view.result.current.start();});
 await act(async()=>view.result.current.finish());
 await act(async()=>{inputReady();await starting;});
 expect(onReady).not.toHaveBeenCalled();
 expect(view.result.current.phase).toBe('idle');
});

test('recording keeps its activation owner and an old response cannot play after a new microphone activation',async()=>{
 const onResult=jest.fn();
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onResult}));
 await act(async()=>view.result.current.prepare());
 const firstOwner=view.result.current.engine.owner;
 await act(async()=>view.result.current.start());
 expect(view.result.current.phase).toBe('recording');
 let response;
 const fetchBefore=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/utterances')
  ? new Promise(resolve=>{response=()=>resolve({ok:true,json:async()=>({note:{id:'fixture-capture'}})});})
  : fetchBefore(url,...args));
 let sending;
 await act(async()=>{sending=view.result.current.finish();});
 const request=global.fetch.mock.calls.find(([url])=>url.endsWith('/utterances'));
 expect(JSON.parse(request[1].body).owner).toBe(firstOwner);
 await act(async()=>view.result.current.stop());
 await act(async()=>view.result.current.prepare());
 expect(view.result.current.engine.owner).not.toBe(firstOwner);
 await act(async()=>{response();await sending;});
 expect(view.result.current.enabled).toBe(true);
 expect(onResult).not.toHaveBeenCalled();
 expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'))).toHaveLength(1);
 expect(view.result.current.error).toBe('');
});
