import { act, renderHook } from '@testing-library/react';
import { useTelemetryEvents } from './useTelemetryEvents';
const ref = current => ({current});
const sample = name => ({telemetry:{file_name:name,file_signature:[name,2],valid_laps:3,analyzable:true}});
let source, props, epoch;
beforeEach(()=>{
  jest.useFakeTimers();epoch=0;
  global.EventSource=class {constructor(){source=this;} close(){}};
  props={initialLoading:false,activeTrialRef:ref(null),analysisRequestRef:ref({controller:null}),selectedFileRef:ref('B.ibt'),sessionMode:'BASELINE_3LAP',
    signatureRef:ref(JSON.stringify(['B.ibt',2])),waitingFileRef:ref(''),
    loadExternalReferences:jest.fn(async()=>({recommended_selection:[]})),loadFiles:jest.fn(async()=>['A.ibt','B.ibt'].map(name=>({name,valid_laps:3}))),
    loadStatus:jest.fn(async()=>sample('B.ibt')),maybeStartGarage61Collection:jest.fn(),restoreFileDraft:jest.fn(),runAnalysisRef:ref(jest.fn(async()=>({accepted:true}))),
    captureOwner:()=>{const issued=epoch;return()=>issued===epoch;}};
  for(const key of ['setAnalysis','setError','setLoading','setNewFileNotice','setPitRule','setReferenceLap','setReferenceLapManual','setSelectedFile','setSessionMode','setStatus','setTargetLap','setTargetLapManual']) props[key]=jest.fn();
});
afterEach(()=>jest.useRealTimers());
test.each(['onerror','constructor-failure'])('fallback %s is single-flight and recovers with a later genuine current poll',async mode=>{
  const finish=[];props.loadStatus.mockImplementation(()=>new Promise(resolve=>finish.push(resolve)));
  if(mode==='constructor-failure')global.EventSource=class{constructor(){throw Error('fixture construction failure');}};
  const hook=renderHook(()=>useTelemetryEvents(props));if(mode==='onerror')act(()=>source.onerror());
  act(()=>jest.advanceTimersByTime(30000));expect(finish).toHaveLength(1);
  await act(async()=>finish[0](sample('B.ibt')));expect(props.setStatus).toHaveBeenCalledWith(sample('B.ibt'));
  act(()=>jest.advanceTimersByTime(10000));expect(finish).toHaveLength(2);
  await act(async()=>finish[1](sample('A.ibt')));
  expect(props.setSelectedFile).toHaveBeenCalledWith('A.ibt');expect(props.runAnalysisRef.current).toHaveBeenCalledTimes(1);
  expect(props.maybeStartGarage61Collection).toHaveBeenCalledTimes(1);hook.unmount();
});
test.each(['SSE','selection-ABA','unmount'])('pending fallback loses issue-time ownership on %s',async change=>{
  let finish;props.loadStatus.mockImplementation(()=>new Promise(resolve=>finish=resolve));
  const hook=renderHook(()=>useTelemetryEvents(props));act(()=>source.onerror());act(()=>jest.advanceTimersByTime(10000));
  if(change==='SSE')await act(async()=>source.onmessage({data:JSON.stringify(sample('B.ibt'))}));
  else if(change==='selection-ABA')epoch+=2;else hook.unmount();
  props.setStatus.mockClear();await act(async()=>finish(sample('A.ibt')));
  expect(props.setStatus).not.toHaveBeenCalled();expect(props.setSelectedFile).not.toHaveBeenCalled();
  expect(props.runAnalysisRef.current).not.toHaveBeenCalled();expect(props.maybeStartGarage61Collection).not.toHaveBeenCalled();hook.unmount();
});
test('old loadFiles continuation cannot start automatic analysis or collection',async()=>{
  let finish;props.loadFiles.mockImplementation(()=>new Promise(resolve=>finish=resolve));
  const hook=renderHook(()=>useTelemetryEvents(props));
  act(()=>source.onmessage({data:JSON.stringify(sample('A.ibt'))}));epoch+=2;
  await act(async()=>finish([{name:'A.ibt',valid_laps:3}]));
  expect(props.setSelectedFile).not.toHaveBeenCalled();expect(props.runAnalysisRef.current).not.toHaveBeenCalled();hook.unmount();
});
test('a file that cannot be analysed is retried rarely and gives the watched file its references back',async()=>{
  props.loadStatus.mockImplementation(async()=>sample('A.ibt'));
  props.runAnalysisRef.current.mockImplementation(async()=>null);
  props.setSelectedFile.mockImplementation(name=>{props.selectedFileRef.current=name;epoch+=1;});
  const loaded=[];props.loadExternalReferences.mockImplementation(async(name,_,current)=>{loaded.push([name,current()]);return {recommended_selection:[]};});
  const hook=renderHook(()=>useTelemetryEvents(props));act(()=>source.onerror());
  const wait=async seconds=>{for(let i=0;i<seconds;i+=10)await act(async()=>{jest.advanceTimersByTime(10000);});};
  await wait(60);
  expect(props.runAnalysisRef.current).toHaveBeenCalledTimes(1);
  expect(props.selectedFileRef.current).toBe('B.ibt');
  expect(loaded).toEqual([['A.ibt',true],['B.ibt',true]]);
  await wait(20);expect(props.runAnalysisRef.current).toHaveBeenCalledTimes(2);
  await wait(120);expect(props.runAnalysisRef.current).toHaveBeenCalledTimes(2);
  props.runAnalysisRef.current.mockImplementation(async()=>({accepted:true}));
  await wait(80);expect(props.runAnalysisRef.current).toHaveBeenCalledTimes(3);
  expect(props.selectedFileRef.current).toBe('A.ibt');hook.unmount();
});
