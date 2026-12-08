import packageInfo from '../../package.json';
import {runningClientAsset} from './clientAsset';

const milliseconds=value=>Number.isFinite(value)&&value>=0&&value<=120000?Math.round(value):undefined;
const elapsed=(end,start)=>Number.isFinite(end)&&Number.isFinite(start)?milliseconds(end-start):undefined;

function processing(input) {
  if(!input||!['standard','echo_off','echo_only','raw'].includes(input.profile))return undefined;
  const output={profile:input.profile};
  for(const kind of ['requested','effective']) {
    if(!input[kind])continue;
    const settings={};
    for(const key of ['echoCancellation','noiseSuppression','autoGainControl']) {
      if(typeof input[kind][key]==='boolean')settings[key]=input[kind][key];
    }
    for(const [key,min,max] of [['sampleRate',8000,384000],['channelCount',1,32]]) {
      const value=input[kind][key];
      if(Number.isInteger(value)&&value>=min&&value<=max)settings[key]=value;
    }
    output[kind]=settings;
  }
  return output;
}

export function captureDiagnostics(turn) {
  const state=turn.inputState||{},asset=runningClientAsset();
  return {
    source:['native','keyboard'].includes(turn.source)?turn.source:'button',
    frontend_version:packageInfo.version,...(asset?{frontend_asset:asset}:{}),
    capture_ms:elapsed(turn.captureEnd,turn.startedAt),open_ms:elapsed(turn.openedAt,turn.openStartedAt),
    input_ready_ms:elapsed(turn.startedAt,turn.pressedAt),context_ms:elapsed(turn.contextReadyAt,turn.pressedAt),
    release_ms:elapsed(turn.releasedAt,turn.pressedAt),finish_ms:elapsed(turn.captureEnd,turn.stopRequestedAt??turn.releasedAt),
    ready_cue_ms:elapsed(turn.cuePlayingAt,turn.pressedAt),
    shortcut_queue_ms:milliseconds(turn.shortcut?.queue_ms),shortcut_transport_ms:milliseconds(turn.shortcut?.transport_ms),
    processing:processing(turn.processing),
    ...(['live','ended'].includes(state.track_state)?{track_state:state.track_state}:{}),
    ...(typeof state.track_muted==='boolean'?{track_muted:state.track_muted}:{}),
    ...(typeof state.track_enabled==='boolean'?{track_enabled:state.track_enabled}:{}),
    ...(['running','suspended','interrupted','closed'].includes(state.context_state)?{context_state:state.context_state}:{}),
  };
}

export function speechInputGuidance(quality) {
  if(quality?.gate!=='below_threshold')return '';
  return quality.peak===0&&quality.rms===0&&quality.zero_ratio===1
    ?'녹음에 소리 신호가 없습니다. 선택한 마이크와 음소거 설정을 확인하세요.'
    :'녹음 음량이 작아 인식을 시작하지 못했습니다. 마이크를 가까이 두고 준비음 뒤에 한 문장 말해주세요.';
}
