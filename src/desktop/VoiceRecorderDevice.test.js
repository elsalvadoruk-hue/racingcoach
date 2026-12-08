import { VoiceRecorder } from '../voiceAudio';

test('a suspended resume times out within the same readiness budget instead of hanging before it',async()=>{
 jest.useFakeTimers();
 const recorder=new VoiceRecorder(),track={enabled:false};
 recorder.stream={active:true,getAudioTracks:()=>[track],getTracks:()=>[]};
 recorder.context={resume:()=>new Promise(()=>{}),suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
 recorder.node={port:{postMessage:jest.fn()},disconnect(){}};
 try{
  let outcome='pending';const pending=recorder.start().then(()=>{outcome='ready';},()=>{outcome='failed';});
  await Promise.resolve();jest.advanceTimersByTime(1501);for(let n=0;n<8;n++)await Promise.resolve();
  expect(outcome).toBe('failed');await pending;expect(track.enabled).toBe(false);
 }finally{recorder.close();jest.useRealTimers();}
});

test('preparing reuses one suspended graph and releases every input, ignoring old tagged PCM',async()=>{
 const oldContext=window.AudioContext,oldNode=global.AudioWorkletNode;
 const tracks=[];const context={sampleRate:16000,audioWorklet:{addModule:jest.fn(async()=>{})},
  resume:jest.fn(async()=>{}),suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{}),
  createMediaStreamSource:()=>({connect(){},disconnect:jest.fn()}),createGain:()=>({gain:{},connect(){}})};
 const port={postMessage:jest.fn(message=>{
  if(message.recording)queueMicrotask(()=>port.onmessage({data:{type:'samples',capture_id:message.capture_id,samples:new Float32Array(8000)}}));
  if(message.type==='finish')queueMicrotask(()=>port.onmessage({data:{type:'stopped',id:message.id}}));
 })};
 window.AudioContext=jest.fn(()=>context);global.AudioWorkletNode=jest.fn(()=>({port,connect(){},disconnect(){}}));
 const getUserMedia=jest.fn(async()=>{
  const track={enabled:true,stop:jest.fn(),getSettings:()=>({sampleRate:16000})};tracks.push(track);
  return {active:true,getAudioTracks:()=>[track],getTracks:()=>[track]};
 });
 Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia}});
 const recorder=new VoiceRecorder();
 try{
  await recorder.prepare();expect(getUserMedia).not.toHaveBeenCalled();
  expect(context.suspend).toHaveBeenCalledTimes(1);
  for(let n=0;n<3;n++){
   await recorder.open();await recorder.start();
   const expected=recorder.chunks.length;
   port.onmessage({data:{type:'samples',capture_id:recorder.recordingId-1,samples:new Float32Array(128).fill(1)}});
   expect(recorder.chunks).toHaveLength(expected);
   await recorder.finish();recorder.releaseInput();expect(tracks[n].stop).toHaveBeenCalledTimes(1);
   expect(recorder.stream).toBeNull();expect(context.close).not.toHaveBeenCalled();
  }
  expect(window.AudioContext).toHaveBeenCalledTimes(1);expect(context.audioWorklet.addModule).toHaveBeenCalledTimes(1);
  recorder.close();expect(context.close).toHaveBeenCalledTimes(1);
 }finally{recorder.close();window.AudioContext=oldContext;global.AudioWorkletNode=oldNode;}
});

test('closing during preparation discards a late graph without attaching or recording a microphone',async()=>{
 let moduleReady;const oldContext=window.AudioContext,oldNode=global.AudioWorkletNode;
 const context={audioWorklet:{addModule:()=>new Promise(resolve=>{moduleReady=resolve;})},close:jest.fn(async()=>{})};
 window.AudioContext=jest.fn(()=>context);global.AudioWorkletNode=jest.fn();
 const recorder=new VoiceRecorder();
 try{
  const pending=recorder.prepare(),rejected=expect(pending).rejects.toThrow('취소');
  recorder.close();moduleReady();await rejected;
  expect(global.AudioWorkletNode).not.toHaveBeenCalled();expect(recorder.context).toBeNull();
 }finally{recorder.close();window.AudioContext=oldContext;global.AudioWorkletNode=oldNode;}
});

test('a failed resume promptly disables its own track and does not wait for the timeout',async()=>{
 const recorder=new VoiceRecorder(),track={enabled:false};
 recorder.stream={active:true,getAudioTracks:()=>[track],getTracks:()=>[]};
 recorder.context={resume:async()=>{throw Error('resume failed');},suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
 recorder.node={port:{postMessage:jest.fn()},disconnect(){}};
 try{
  await expect(recorder.start()).rejects.toThrow('resume failed');
  expect(track.enabled).toBe(false);expect(recorder.recording).toBe(false);
 }finally{recorder.close();}
});

test('opening input cannot bypass an in-flight graph suspension and race the next resume',async()=>{
 const oldContext=window.AudioContext,oldNode=global.AudioWorkletNode;
 let suspended;const context={audioWorklet:{addModule:async()=>{}},suspend:()=>new Promise(resolve=>{suspended=resolve;}),
  close:jest.fn(async()=>{}),createGain:()=>({gain:{},connect(){}}),createMediaStreamSource:jest.fn(()=>({connect(){},disconnect(){}}))};
 window.AudioContext=jest.fn(()=>context);global.AudioWorkletNode=jest.fn(()=>({port:{},connect(){},disconnect(){}}));
 const track={stop:jest.fn(),getSettings:()=>({})};
 Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>({getTracks:()=>[track],getAudioTracks:()=>[track]})}});
 const recorder=new VoiceRecorder();
 try{
  const prepared=recorder.prepare();await Promise.resolve();
  let opened=false;const input=recorder.open().then(()=>{opened=true;});
  for(let n=0;n<8;n++)await Promise.resolve();
  expect(opened).toBe(false);expect(context.createMediaStreamSource).not.toHaveBeenCalled();
  suspended();await prepared;await input;expect(opened).toBe(true);
 }finally{recorder.close();window.AudioContext=oldContext;global.AudioWorkletNode=oldNode;}
});

test('closing while permission is pending stops the late stream before creating an audio context',async()=>{
 let permission;
 const track={stop:jest.fn()},stream={getTracks:()=>[track]};
 Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:()=>new Promise(resolve=>{permission=resolve;})}});
 const oldContext=window.AudioContext;window.AudioContext=jest.fn(()=>{throw Error('late audio context');});
 const recorder=new VoiceRecorder();
 try{
  const pending=recorder.open();const rejected=expect(pending).rejects.toThrow('취소');
  recorder.close();permission(stream);await rejected;
  expect(track.stop).toHaveBeenCalledTimes(1);expect(window.AudioContext).not.toHaveBeenCalled();
 }finally{window.AudioContext=oldContext;recorder.close();}
});

test('canceling a pending resume preserves the prepared stream and cannot cancel the next recording',async()=>{
 let resumed;const recorder=new VoiceRecorder(),track={enabled:false,stop:jest.fn()};
 recorder.stream={active:true,getAudioTracks:()=>[track],getTracks:()=>[track]};
 recorder.context={resume:jest.fn().mockImplementationOnce(()=>new Promise(resolve=>{resumed=resolve;})).mockResolvedValue(),
  suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
 recorder.node={port:{postMessage:jest.fn(message=>{
  if(message.recording)queueMicrotask(()=>recorder.receiveChunk(new Float32Array(8000)));
 })},disconnect(){}};
 const old=recorder.start();const rejected=expect(old).rejects.toThrow('취소');
 recorder.cancelCapture();expect(track.enabled).toBe(false);expect(track.stop).not.toHaveBeenCalled();
 const next=recorder.start();await next;
 resumed();await rejected;
 expect(recorder.recording).toBe(true);expect(track.enabled).toBe(true);recorder.close();
});

test('recording readiness waits for its first captured frame and retains that frame',async()=>{
 const recorder=new VoiceRecorder(),track={enabled:false};
 recorder.stream={active:true,getAudioTracks:()=>[track],getTracks:()=>[]};
 recorder.context={resume:jest.fn(async()=>{}),suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
 recorder.node={port:{postMessage:jest.fn()},disconnect(){}};
 let ready=false;
 const pending=recorder.start().then(()=>{ready=true;});
 await Promise.resolve();await Promise.resolve();
 expect(ready).toBe(false);expect(track.enabled).toBe(true);
 // The opened recorder dispatches the audio worklet's first frame here.
 recorder.receiveChunk(new Float32Array([.2,.3]));
 await pending;
 expect(ready).toBe(true);expect(recorder.chunks[0]).toEqual(new Float32Array([.2,.3]));
 recorder.close();
});

test('closing before the first captured frame cancels microphone readiness',async()=>{
 const recorder=new VoiceRecorder(),track={enabled:false};
 recorder.stream={active:true,getAudioTracks:()=>[track],getTracks:()=>[{stop:jest.fn()}]};
 recorder.context={resume:jest.fn(async()=>{}),suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
 recorder.node={port:{postMessage:jest.fn()},disconnect(){}};
 const pending=recorder.start();const rejected=expect(pending).rejects.toThrow('취소');
 await Promise.resolve();recorder.close();await rejected;
 expect(recorder.recording).toBe(false);
});

test('echo-off comparison changes only echo cancellation and rejects unknown profiles before opening mic', async () => {
  const getUserMedia = jest.fn(async () => { throw new Error('capture-requested'); });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia } });
  const recorder = new VoiceRecorder();
  await expect(recorder.open('usb-device', 'echo_off')).rejects.toThrow('capture-requested');
  expect(getUserMedia).toHaveBeenLastCalledWith({ audio: {
    channelCount: 1, deviceId: { exact: 'usb-device' },
    echoCancellation: false, noiseSuppression: true, autoGainControl: true,
  } });
  await expect(recorder.open('', 'raw')).rejects.toThrow('capture-requested');
  expect(getUserMedia.mock.calls.at(-1)[0].audio).toEqual({ channelCount: 1,
    echoCancellation: false, noiseSuppression: false, autoGainControl: false });
  await expect(recorder.open('', 'unknown')).rejects.toThrow();
  expect(getUserMedia).toHaveBeenCalledTimes(2);
});

test('the selected input is requested exactly while default keeps browser device selection', async () => {
  const getUserMedia = jest.fn(async () => { throw new Error('test-stop-before-audio-context'); });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia } });
  const recorder = new VoiceRecorder();
  await expect(recorder.open('usb-device')).rejects.toThrow('test-stop');
  expect(getUserMedia).toHaveBeenLastCalledWith({ audio: expect.objectContaining({ deviceId: { exact: 'usb-device' }, channelCount: 1 }) });
  await expect(recorder.open('default')).rejects.toThrow('test-stop');
  expect(getUserMedia.mock.calls.at(-1)[0].audio).not.toHaveProperty('deviceId');
  expect(getUserMedia.mock.calls.at(-1)[0].audio).toEqual({ channelCount: 1,
    echoCancellation: true, noiseSuppression: true, autoGainControl: true });
});

test('prepared recorder suspends audio processing until a press and stops it after release', async () => {
  const track = { enabled: true, stop: jest.fn(), getSettings: () => ({
    echoCancellation: true, noiseSuppression: true, sampleRate: 48000, deviceId: 'private-device-id',
  }) };
  const stream = { active: true, getAudioTracks: () => [track], getTracks: () => [track] };
  const context = { sampleRate: 16000, audioWorklet: { addModule: jest.fn(async () => {}) },
    resume: jest.fn(async () => {}), suspend: jest.fn(async () => {}), close: jest.fn(async () => {}),
    createMediaStreamSource: () => ({ connect() {}, disconnect() {} }),
    createGain: () => ({ gain: {}, connect() {} }) };
  const port = { postMessage: jest.fn(message => {
    if(message.recording)queueMicrotask(()=>port.onmessage({data:new Float32Array(128)}));
    if (message.type === 'finish') queueMicrotask(() => {
      port.onmessage({ data: new Float32Array(128).fill(.5) });
      port.onmessage({ data: { type: 'stopped', id: message.id } });
    });
  }) };
  const oldContext = window.AudioContext, oldNode = global.AudioWorkletNode;
  window.AudioContext = jest.fn(() => context);
  global.AudioWorkletNode = jest.fn(() => ({ port, connect() {}, disconnect() {} }));
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: async () => stream } });
  const recorder = new VoiceRecorder();
  try {
    const input = await recorder.open('', 'echo_off');
    expect(input.processing.profile).toBe('echo_off');
    expect(input.processing.requested.echoCancellation).toBe(false);
    // Report the browser's actual value, even when it differs from the request.
    expect(input.processing.effective.echoCancellation).toBe(true);
    expect(input.processing.effective.autoGainControl).toBeNull();
    expect(input.processing.effective.sampleRate).toBe(48000);
    expect(input.processing.effective).not.toHaveProperty('deviceId');
    expect(track.enabled).toBe(false);expect(context.suspend).toHaveBeenCalledTimes(1);
    await recorder.start();
    expect(track.enabled).toBe(true);
    port.onmessage({ data: new Float32Array(8000) });
    const encoded = await recorder.finish();
    // The queued final worklet buffer must be retained before its stop ack.
    expect(atob(encoded).length).toBe(44 + (128 + 8000 + 128) * 2);
    expect(track.enabled).toBe(false);expect(context.suspend).toHaveBeenCalledTimes(2);
  } finally { recorder.close();window.AudioContext=oldContext;global.AudioWorkletNode=oldNode; }
  expect(track.stop).toHaveBeenCalled();
});

function finishingRecorder(seconds=.5) {
  const recorder=new VoiceRecorder(),track={enabled:true,stop:jest.fn()};
  recorder.recording=true;recorder.chunks=[new Float32Array(seconds*16000)];
  recorder.stream={getAudioTracks:()=>[track],getTracks:()=>[track]};
  recorder.context={sampleRate:16000,suspend:jest.fn(async()=>{}),close:jest.fn(async()=>{})};
  recorder.node={port:{postMessage:jest.fn()},disconnect:jest.fn()};
  return {recorder,track};
}

test('local tail retains sound until acknowledged and a second release shares the same finish',async()=>{
  jest.useFakeTimers();
  const {recorder,track}=finishingRecorder();
  try {
    const pending=recorder.finish({tailMs:180,maxSeconds:10});
    expect(recorder.finish()).toBe(pending);
    jest.advanceTimersByTime(179);expect(recorder.node.port.postMessage).not.toHaveBeenCalled();
    expect(track.enabled).toBe(true);recorder.chunks.push(new Float32Array(1600));
    jest.advanceTimersByTime(1);expect(recorder.node.port.postMessage).toHaveBeenCalledTimes(1);
    recorder.completeFinish();expect(atob(await pending).length).toBe(44+9600*2);
    expect(track.enabled).toBe(false);
  }finally{recorder.close();jest.useRealTimers();}
});

test.each(['cancel','timeout'])('finish %s discards audio and stops capture',async(kind)=>{
  jest.useFakeTimers();const {recorder,track}=finishingRecorder();
  try {
    const pending=recorder.finish({tailMs:180});
    const rejected=expect(pending).rejects.toThrow(kind==='cancel'?'취소':'종료를 확인');
    if(kind==='cancel')recorder.close();else jest.advanceTimersByTime(930);
    await rejected;expect(recorder.chunks).toEqual([]);expect(track.enabled).toBe(false);
  }finally{recorder.close();jest.useRealTimers();}
});

test('Google retains its long question limit while local capture is bounded at ten seconds',async()=>{
  const {recorder}=finishingRecorder(44);
  const pending=recorder.finish();recorder.completeFinish();
  expect(atob(await pending).length).toBe(44+44*16000*2);recorder.close();
  const local=finishingRecorder(10.1).recorder;
  const rejected=expect(local.finish({maxSeconds:10})).rejects.toThrow('10초');
  local.completeFinish();await rejected;local.close();
});
