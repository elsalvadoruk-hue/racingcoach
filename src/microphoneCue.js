import {beepSource} from './drillBeeps';

export const microphoneReadySource=()=>beepSource('mic_ready');

export function playMicrophoneReady({outputId='',volume=1,muted=false}={}, {valid=()=>true}={}) {
  if(muted || volume<=0 || !valid() || typeof Audio==='undefined')return null;
  try{
    const audio=new Audio(microphoneReadySource());
    audio.volume=Math.max(0,Math.min(1,volume*.35));
    const start=()=>{if(valid())audio.play().catch(()=>{});};
    // Never redirect a failed selected-device cue onto a different output.
    if(outputId && typeof audio.setSinkId==='function')audio.setSinkId(outputId).then(start,()=>{});
    else start();
    return audio;
  }catch{return null;}
}
