import {microphoneReadySource,playMicrophoneReady} from './microphoneCue';

test('ready cue is a short two-tone mono WAV, generated locally',()=>{
 const source=microphoneReadySource();
 const view=new DataView(Uint8Array.from(atob(source.split(',')[1]),c=>c.charCodeAt(0)).buffer);
 const seconds=view.getUint32(40,true)/(view.getUint32(24,true)*2);
 expect(seconds).toBeGreaterThan(.06);expect(seconds).toBeLessThan(.1);
 expect(view.getUint16(22,true)).toBe(1);
 expect(microphoneReadySource()).toBe(source);
});

test('cue follows selected device and mute, and a cancelled preparation never plays late',async()=>{
 const original=global.Audio;
 let settle,valid=true;
 const audio={play:jest.fn(async()=>{}),pause:jest.fn(),setSinkId:jest.fn(()=>new Promise(resolve=>{settle=resolve;}))};
 global.Audio=jest.fn(()=>audio);
 try{
  expect(playMicrophoneReady({muted:true})).toBeNull();
  expect(playMicrophoneReady({volume:0})).toBeNull();
  expect(global.Audio).not.toHaveBeenCalled();
  playMicrophoneReady({outputId:'headset',volume:.5},{valid:()=>valid});
  expect(audio.setSinkId).toHaveBeenCalledWith('headset');
  expect(audio.play).not.toHaveBeenCalled();
  valid=false;settle();await Promise.resolve();await Promise.resolve();
  expect(audio.play).not.toHaveBeenCalled();
  valid=true;playMicrophoneReady({volume:.5},{valid:()=>valid});
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.volume).toBeLessThan(.5);
 }finally{global.Audio=original;}
});
