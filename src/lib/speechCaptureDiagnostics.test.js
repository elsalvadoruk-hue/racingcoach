import {captureDiagnostics,speechInputGuidance} from './speechCaptureDiagnostics';

test('serialized capture drops microphone identity and impossible clock values',()=>{
 const capture=captureDiagnostics({source:'native',pressedAt:100,openStartedAt:100,openedAt:150,
  startedAt:200,releasedAt:300,captureEnd:480,contextReadyAt:250,shortcut:{queue_ms:NaN,transport_ms:-20},
  inputState:{track_state:'live',track_muted:true,context_state:'running',deviceId:'private-id'},
  processing:{profile:'echo_off',deviceId:'private-id',label:'private-label',
   effective:{echoCancellation:false,noiseSuppression:true,deviceId:'private-id',sampleRate:16000}}});
 const raw=JSON.stringify(capture);
 expect(raw).not.toContain('private');expect(raw).not.toContain('NaN');
 expect(capture).toMatchObject({capture_ms:280,input_ready_ms:100,finish_ms:180,track_muted:true});
 expect(capture.shortcut_queue_ms).toBeUndefined();expect(capture.shortcut_transport_ms).toBeUndefined();
});

test('old and partial recorders omit unavailable measurements and accept no arbitrary source text',()=>{
 const capture=captureDiagnostics({source:'private-wheel-name',pressedAt:100,startedAt:50,captureEnd:40});
 expect(capture.source).toBe('button');
 expect(capture.capture_ms).toBeUndefined();expect(capture.input_ready_ms).toBeUndefined();
 expect(JSON.stringify(capture)).not.toContain('private-wheel-name');
});

test('guidance distinguishes absent input, quiet signal and a successful short signal',()=>{
 expect(speechInputGuidance({gate:'below_threshold',peak:0,rms:0,zero_ratio:1})).toContain('소리 신호가 없습니다');
 expect(speechInputGuidance({gate:'below_threshold',peak:.01,rms:.001})).toContain('음량이 작아');
 expect(speechInputGuidance({gate:'sustained_window',rms:.001})).toBe('');
 expect(speechInputGuidance(null)).toBe('');
});

test('a tiny nonzero signal rounded to zero is described as quiet rather than absent',()=>{
 expect(speechInputGuidance({gate:'below_threshold',peak:0,rms:0,zero_ratio:0})).toContain('음량이 작아');
});
