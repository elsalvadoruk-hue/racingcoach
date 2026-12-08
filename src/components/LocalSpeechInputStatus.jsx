import React from 'react';
import {speechInputGuidance} from '../lib/speechCaptureDiagnostics';

export default function LocalSpeechInputStatus({detail}) {
  const quality=detail?.audio_quality;
  if(!quality)return null;
  const message=speechInputGuidance(quality);
  const seconds=Number.isFinite(quality.duration_ms)?(quality.duration_ms/1000).toFixed(2):null;
  return <div aria-label="마이크 입력 확인">
    {message && <p>{message}</p>}
    {seconds && <p>녹음 {seconds}초{quality.gate==='sustained_window'?' · 짧은 구간의 소리 신호를 확인했습니다.':''}</p>}
  </div>;
}
