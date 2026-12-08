import {act,renderHook} from '@testing-library/react';
import useLocalRadio from './useLocalRadio';
import {VoiceRecorder} from './voiceAudio';

const mockEngine={active:true,owner:'fixture-owner',model:'sensevoice',stop:jest.fn(),activate:jest.fn()};
const mockDialogue={reserve:jest.fn(),begin:jest.fn(),cancel:jest.fn(),consume:jest.fn(),ready:jest.fn()};
const mockOpen=jest.fn(),mockStart=jest.fn(),mockFinish=jest.fn(),mockClose=jest.fn(),mockRelease=jest.fn(),mockPrepare=jest.fn();
jest.mock('./useLocalSpeech',()=>({__esModule:true,default:()=>mockEngine,
 localSpeechRequest:async(base,path,body)=>{
  const result=await fetch(base+'/api/live-coach/local-speech'+path,{method:'POST',body:JSON.stringify(body)});
  return result.json();
 }}));
jest.mock('./useSpeechDialogue',()=>()=>mockDialogue);
jest.mock('./useSpeechShortcut',()=>()=>({}));
jest.mock('./components/SessionLogAutoSend',()=>({useSessionLogAuto:()=>({state:{enabled:true,available:true}})}));
jest.mock('./voiceAudio',()=>({VoiceRecorder:jest.fn()}));
const flush=async()=>{for(let n=0;n<16;n++)await Promise.resolve();};
beforeEach(()=>{
 jest.clearAllMocks();mockEngine.active=true;
 mockOpen.mockResolvedValue({});mockStart.mockResolvedValue();mockFinish.mockResolvedValue('pcm');mockPrepare.mockResolvedValue();
 mockDialogue.reserve.mockResolvedValue(null);mockDialogue.begin.mockResolvedValue(null);mockDialogue.cancel.mockResolvedValue();
 VoiceRecorder.mockImplementation(()=>({open:mockOpen,start:mockStart,finish:mockFinish,close:mockClose,
  releaseInput:mockRelease,prepare:mockPrepare}));
 global.fetch=jest.fn(async url=>({ok:true,json:async()=>url.endsWith('/captures')?{capture_id:'fixture-capture'}:{note:{id:'fixture-capture'}}}));
});

test('a stalled followup reservation never delays microphone input or its ready cue',async()=>{
 let reserved;mockDialogue.reserve.mockImplementation(()=>new Promise(resolve=>{reserved=resolve;}));
 const onReady=jest.fn();
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onReady}));
 let starting;await act(async()=>{starting=view.result.current.start();await flush();});
 expect(mockStart).toHaveBeenCalledTimes(1);expect(onReady).toHaveBeenCalledTimes(1);
 await act(async()=>{reserved('followup');await starting;});
 expect(mockDialogue.begin).toHaveBeenCalledWith('fixture-capture');
 await act(async()=>view.result.current.finish());
});

test('repeated presses reuse the suspended graph but stop each microphone stream before sending',async()=>{
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false}));
 for(let n=0;n<3;n++){
  await act(async()=>view.result.current.start());
  await act(async()=>view.result.current.finish());
  expect(mockRelease).toHaveBeenCalledTimes(n+1);
 }
 expect(VoiceRecorder).toHaveBeenCalledTimes(1);expect(mockOpen).toHaveBeenCalledTimes(3);
 expect(mockClose).not.toHaveBeenCalled();
 await act(async()=>view.result.current.stop());expect(mockClose).toHaveBeenCalledTimes(1);
});

test('a late previous reservation after cancellation cannot release the newer microphone lease',async()=>{
 let reserved;mockDialogue.reserve.mockImplementationOnce(()=>new Promise(resolve=>{reserved=resolve;}));
 const onReady=jest.fn();
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onReady}));
 let first;await act(async()=>{first=view.result.current.start();await flush();});
 expect(onReady).toHaveBeenCalledTimes(1);
 await act(async()=>view.result.current.stop());
 await act(async()=>view.result.current.start());
 const releases=mockRelease.mock.calls.length;
 await act(async()=>{reserved(null);await first;});
 expect(mockRelease).toHaveBeenCalledTimes(releases);expect(view.result.current.phase).toBe('recording');
});

test('release while a followup reservation is pending closes input immediately and sends the captured audio once',async()=>{
 let reserved;mockDialogue.reserve.mockImplementation(()=>new Promise(resolve=>{reserved=resolve;}));
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false}));
 let starting;await act(async()=>{starting=view.result.current.start();await flush();});
 await act(async()=>view.result.current.finish());
 expect(mockFinish).toHaveBeenCalledTimes(1);expect(mockRelease).toHaveBeenCalledTimes(1);
 expect(global.fetch.mock.calls.some(([url])=>url.endsWith('/utterances'))).toBe(false);
 await act(async()=>{reserved('followup');await starting;});
 expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'))).toHaveLength(1);
 expect(mockFinish).toHaveBeenCalledTimes(1);expect(mockRelease).toHaveBeenCalledTimes(1);
});

test('a failed recording finish releases input before the pending reservation returns',async()=>{
 let reserved;mockDialogue.reserve.mockImplementation(()=>new Promise(resolve=>{reserved=resolve;}));
 mockFinish.mockRejectedValue(new Error('recording too short'));
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false}));
 let starting;await act(async()=>{starting=view.result.current.start();await flush();});
 await act(async()=>{view.result.current.finish();await flush();});
 expect(mockRelease).toHaveBeenCalledTimes(1);
 await act(async()=>{reserved(null);await starting;});
 expect(global.fetch.mock.calls.some(([url])=>url.endsWith('/utterances'))).toBe(false);
 expect(view.result.current.error).toBe('recording too short');
});

test('a stale answer completion cannot release an input belonging to a later activation',async()=>{
 let finished;
 const onResult=jest.fn(()=>new Promise(resolve=>{finished=resolve;}));
 const view=renderHook(()=>useLocalRadio({apiBase:'http://test',game:'iracing',standby:false,onResult}));
 await act(async()=>view.result.current.start());
 let previous;await act(async()=>{previous=view.result.current.finish();await flush();});
 await act(async()=>view.result.current.stop());
 await act(async()=>view.result.current.start());
 const releases=mockRelease.mock.calls.length;
 await act(async()=>{finished();await previous;});
 expect(mockRelease).toHaveBeenCalledTimes(releases);expect(view.result.current.phase).toBe('recording');
});
