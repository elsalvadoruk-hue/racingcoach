import React from 'react';
import {act,fireEvent,render} from '@testing-library/react';
import LiveCoach from '../components/LiveCoach';
import {VoiceRecorder} from '../voiceAudio';
import {GameContext} from '../lib/gameContext';

const mockStart=jest.fn(),mockFinish=jest.fn(),mockOpen=jest.fn(),mockCancel=jest.fn(),mockClose=jest.fn();
const mockCue=jest.fn();
const mockAudio={stop:jest.fn(),stopNormal:jest.fn(),play:jest.fn(),refresh:jest.fn(),isPriorityBlocked:()=>false,devices:[],volume:1,muted:false};
jest.mock('../components/SessionLogAutoSend',()=>({...jest.requireActual('../components/SessionLogAutoSend'),useSessionLogAuto:()=>({state:{enabled:true,available:true}})}));
jest.mock('../useAudioOutput',()=>()=>mockAudio);
jest.mock('../useSpotter',()=>({__esModule:true,default:()=>({enabled:false,settings:{}}),SPOTTER_VOICES:[['Fenrir','기본']]}));
jest.mock('../microphoneCue',()=>({playMicrophoneReady:(...args)=>mockCue(...args)}));
jest.mock('../voiceAudio',()=>({...jest.requireActual('../voiceAudio'),VoiceRecorder:jest.fn(()=>({
 open:mockOpen,start:mockStart,finish:mockFinish,close:mockClose,cancelCapture:mockCancel,
}))}));

let sockets,metadata,host;
const response=value=>({ok:true,json:async()=>value});
const flush=async()=>{for(let i=0;i<12;i++)await Promise.resolve();};
beforeEach(()=>{
 localStorage.clear();sockets=[];metadata=[];host=null;
 mockStart.mockReset().mockResolvedValue();mockFinish.mockReset().mockResolvedValue('released-audio');
 mockOpen.mockReset().mockResolvedValue({});mockCancel.mockReset();mockClose.mockReset();mockCue.mockClear();
 mockCue.mockReturnValue({pause:jest.fn()});
 VoiceRecorder.mockImplementation(()=>({open:mockOpen,start:mockStart,finish:mockFinish,close:mockClose,cancelCapture:mockCancel}));
 Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>({getTracks:()=>[{stop(){}}]})}});
 global.WebSocket=class{constructor(url){this.url=String(url);sockets.push(this);}close(){}};
 global.fetch=jest.fn(async url=>url.endsWith('/captures')
  ?new Promise(resolve=>metadata.push(resolve))
  :response(url.endsWith('/speech-shortcuts')?{bindings:{local:{code:'hid:local'},cloud:{code:'hid:cloud'}}}
   :url.endsWith('/utterances')?{note:{id:'ptt',context:{},text:'질문'}}:{}));
});
async function setup(channel){
 const view=render(<LiveCoach apiBase="http://test" visible={false}>{value=>{host=value;return null;}}</LiveCoach>);
 await act(async()=>{await (channel==='local'?host.localRadio.prepare():host.prepare());await flush();});
 const socket=sockets.find(item=>item.url.endsWith('/events/'+channel));
 expect(socket).toBeTruthy();
 return {view,socket};
}
async function edge(socket,down){await act(async()=>{socket.onmessage({data:JSON.stringify({type:'ptt',down})});await flush();});}

test.each(['local','cloud'])('%s native release stops captured sound before delayed position metadata',async channel=>{
 const {socket}=await setup(channel);
 await edge(socket,true);expect(mockCue).toHaveBeenCalledTimes(1);expect(metadata).toHaveLength(1);
 await edge(socket,false);
 expect(mockFinish).toHaveBeenCalledTimes(1);
 expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'))).toHaveLength(0);
 await act(async()=>{metadata[0](response({capture_id:'ptt'}));await flush();});
 expect(mockFinish).toHaveBeenCalledTimes(1);
 const calls=global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'));
 expect(calls).toHaveLength(1);expect(JSON.parse(calls[0][1].body)).toMatchObject({audio_base64:'released-audio',capture_id:'ptt'});
});

test('native release before local microphone open cancels late recording and cue',async()=>{
 let open;mockOpen.mockImplementation(()=>new Promise(resolve=>{open=resolve;}));
 const {socket}=await setup('local');
 await edge(socket,true);await edge(socket,false);
 await act(async()=>{open({});await flush();});
 expect(mockStart).not.toHaveBeenCalled();expect(mockCue).not.toHaveBeenCalled();expect(metadata).toHaveLength(0);
 expect(host.localRadio.phase).toBe('idle');
});

test.each(['release','disconnect'])('cloud startup %s cancels that capture without closing a later turn',async kind=>{
 let first;mockStart.mockImplementationOnce(()=>new Promise(resolve=>{first=resolve;}));
 const {socket}=await setup('cloud');await edge(socket,true);
 if(kind==='release')await edge(socket,false);else await act(async()=>{socket.onclose();await flush();});
 expect(mockCancel).toHaveBeenCalledTimes(1);expect(host.phase).toBe('idle');
 await edge(socket,true);expect(metadata).toHaveLength(2);
 await act(async()=>{metadata[1](response({capture_id:'new'}));await flush();});
 expect(host.phase).toBe('recording');const closeCount=mockClose.mock.calls.length;
 await act(async()=>{first();metadata[0](response({capture_id:'old'}));await flush();});
 expect(host.phase).toBe('recording');expect(mockClose).toHaveBeenCalledTimes(closeCount);
 await edge(socket,false);
 expect(JSON.parse(global.fetch.mock.calls.find(([url])=>url.endsWith('/utterances'))[1].body).capture_id).toBe('new');
});

test('cloud position metadata timeout returns to idle and ignores its late result',async()=>{
 jest.useFakeTimers();
 try{
  const {socket}=await setup('cloud');await edge(socket,true);await edge(socket,false);
  await act(async()=>{jest.advanceTimersByTime(44000);await flush();});
  expect(host.phase).toBe('idle');expect(host.error).toContain('지연');expect(mockCancel).toHaveBeenCalledTimes(1);
  await act(async()=>{metadata[0](response({capture_id:'late'}));await flush();});
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'))).toHaveLength(0);
 }finally{jest.useRealTimers();}
});

test('old cloud recognition response cannot stop or speak over a newly armed recording',async()=>{
 let complete;
 const original=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/api/live-coach/utterances')
  ?new Promise(resolve=>{complete=resolve;}):original(url,...args));
 const {socket}=await setup('cloud');await edge(socket,true);
 await act(async()=>{metadata[0](response({capture_id:'old'}));await flush();});
 await edge(socket,false);expect(complete).toBeDefined();
 await act(async()=>host.prepare());await act(async()=>{await host.prepare();await flush();});
 const next=sockets.filter(item=>item.url.endsWith('/events/cloud')).at(-1);await edge(next,true);
 await act(async()=>{metadata[1](response({capture_id:'new'}));await flush();});
 expect(host.phase).toBe('recording');
 await act(async()=>{complete(response({note:{id:'old',context:{},text:'이전 답변'},audio_base64:'old-answer'}));await flush();});
 expect(host.phase).toBe('recording');expect(host.notes.some(note=>note.id==='old')).toBe(false);
 expect(mockAudio.play).not.toHaveBeenCalled();
});

test('local deactivation discards a released audio promise while metadata is still pending',async()=>{
 const {socket}=await setup('local');await edge(socket,true);await edge(socket,false);
 await act(async()=>host.localRadio.stop());
 await act(async()=>{metadata[0](response({capture_id:'late-local'}));await flush();});
 expect(host.localRadio.phase).toBe('idle');
 expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/utterances'))).toHaveLength(0);
});

test('local capture sends bounded microphone stages and processing without device identity',async()=>{
 mockOpen.mockResolvedValue({deviceId:'private-input',label:'private-microphone',processing:{
  profile:'echo_off',effective:{noiseSuppression:true,sampleRate:16000,deviceId:'private-input'},
 }});
 const {socket}=await setup('local');await edge(socket,true);
 await act(async()=>{metadata[0](response({capture_id:'ptt'}));await flush();});
 await edge(socket,false);
 const raw=global.fetch.mock.calls.find(([url])=>url.endsWith('/local-speech/utterances'))[1].body;
 const value=JSON.parse(raw);
 expect(value.delivery).toMatchObject({source:'native',capture_ms:expect.any(Number),open_ms:expect.any(Number),
  input_ready_ms:expect.any(Number),processing:{profile:'echo_off',effective:{noiseSuppression:true,sampleRate:16000}}});
 expect(raw).not.toContain('private-input');expect(raw).not.toContain('private-microphone');
});

test('manual recording completion is not reported as a physical PTT release',async()=>{
 await setup('local');
 await act(async()=>{host.localRadio.start();await flush();});
 await act(async()=>{metadata[0](response({capture_id:'ptt'}));await flush();});
 await act(async()=>{await host.localRadio.finish();await flush();});
 const value=JSON.parse(global.fetch.mock.calls.find(([url])=>url.endsWith('/local-speech/utterances'))[1].body);
 expect(value.delivery.release_ms).toBeUndefined();
 expect(value.delivery.finish_ms).toEqual(expect.any(Number));
});

test('a native socket disconnect stops recording without fabricating a release edge time',async()=>{
 const {socket}=await setup('local');await edge(socket,true);
 await act(async()=>{metadata[0](response({capture_id:'ptt'}));await flush();});
 await act(async()=>{socket.onclose();await flush();});
 const value=JSON.parse(global.fetch.mock.calls.find(([url])=>url.endsWith('/local-speech/utterances'))[1].body);
 expect(value.delivery.release_ms).toBeUndefined();
 expect(value.delivery.finish_ms).toEqual(expect.any(Number));
});

test('an empty no-speech answer without a car is logged as input failure rather than a run change',async()=>{
 const original=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/local-speech/utterances')
  ?Promise.resolve(response({note:{id:'ptt',context:{snapshot:null,local_question:{result:'no_speech'}},text:''},
   warning:'목소리가 감지되지 않았습니다.',audio_parts:[]})):original(url,...args));
 const {socket}=await setup('local');await edge(socket,true);
 await act(async()=>{metadata[0](response({capture_id:'ptt'}));await flush();});
 await edge(socket,false);
 const value=JSON.parse(global.fetch.mock.calls.find(([url])=>url.endsWith('/local-speech/delivery'))[1].body);
 expect(value).toMatchObject({event:'not_played',reason:'no_speech'});
 expect(mockAudio.play).not.toHaveBeenCalled();
});

test.each(['captures','utterances'])('legacy text %s response cannot overwrite a newer native recording',async delayed=>{
 let complete;
 const original=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/api/live-coach/utterances')
  ?new Promise(resolve=>{complete=resolve;}):original(url,...args));
 const view=render(<LiveCoach apiBase="http://test" visible={false}/>);
 await act(async()=>flush());
 fireEvent.change(view.getByLabelText('텍스트로 질문하거나 느낌 남기기'),{target:{value:'옛 텍스트 질문'}});
 fireEvent.click(view.getByText('기록 보내기'));
 await act(async()=>flush());
 if(delayed==='utterances')await act(async()=>{metadata[0](response({capture_id:'old-text'}));await flush();});
 view.rerender(<LiveCoach apiBase="http://test" visible={false}>{value=>{host=value;return null;}}</LiveCoach>);
 await act(async()=>{await host.prepare();await flush();});
 const socket=sockets.find(item=>item.url.endsWith('/events/cloud'));await edge(socket,true);
 await act(async()=>{metadata[1](response({capture_id:'new-native'}));await flush();});
 expect(host.phase).toBe('recording');
 await act(async()=>{
  if(delayed==='captures')metadata[0](response({capture_id:'old-text'}));
  else complete(response({note:{id:'old-text',context:{},text:'옛 텍스트 질문'},audio_base64:'old-text-answer'}));
  await flush();
 });
 expect(host.phase).toBe('recording');
 if(delayed==='captures')expect(complete).toBeUndefined();
 expect(host.notes.some(note=>note.id==='old-text')).toBe(false);expect(mockAudio.play).not.toHaveBeenCalled();
});

test.each(['captures','utterances'])('game change cancels legacy text %s without leaving sending active',async delayed=>{
 let complete;
 const original=global.fetch.getMockImplementation();
 global.fetch.mockImplementation((url,...args)=>url.endsWith('/api/live-coach/utterances')
  ?new Promise(resolve=>{complete=resolve;}):original(url,...args));
 const tree=(game,child)=><GameContext.Provider value={{selectedGame:game,activeGame:game}}>
  <LiveCoach apiBase="http://test" visible={false}>{child}</LiveCoach>
 </GameContext.Provider>;
 const view=render(tree('iracing'));
 await act(async()=>flush());
 fireEvent.change(view.getByLabelText('텍스트로 질문하거나 느낌 남기기'),{target:{value:'이전 게임 질문'}});
 fireEvent.click(view.getByText('기록 보내기'));await act(async()=>flush());
 if(delayed==='utterances')await act(async()=>{metadata[0](response({capture_id:'old-game'}));await flush();});
 view.rerender(tree('lmu',value=>{host=value;return null;}));
 expect(host.phase).toBe('idle');
 await act(async()=>{
  if(delayed==='captures')metadata[0](response({capture_id:'old-game'}));
  else complete(response({note:{id:'old-game',context:{}},audio_base64:'old-game-answer'}));
  await flush();
 });
 expect(host.phase).toBe('idle');expect(host.notes).toEqual([]);expect(mockAudio.play).not.toHaveBeenCalled();
 if(delayed==='captures')expect(complete).toBeUndefined();
});

test('unchanged legacy text context still submits exactly one question and saves its response',async()=>{
 const view=render(<LiveCoach apiBase="http://test" visible={false}/>);
 await act(async()=>flush());
 fireEvent.change(view.getByLabelText('텍스트로 질문하거나 느낌 남기기'),{target:{value:'현재 연료'}});
 fireEvent.click(view.getByText('기록 보내기'));
 await act(async()=>{metadata[0](response({capture_id:'text-ok'}));await flush();});
 view.rerender(<LiveCoach apiBase="http://test" visible={false}>{value=>{host=value;return null;}}</LiveCoach>);
 expect(host.phase).toBe('idle');expect(host.notes.map(note=>note.id)).toEqual(['ptt']);
 const calls=global.fetch.mock.calls.filter(([url])=>url.endsWith('/api/live-coach/utterances'));
 expect(calls).toHaveLength(1);expect(JSON.parse(calls[0][1].body)).toMatchObject({capture_id:'text-ok',text:'현재 연료'});
});
