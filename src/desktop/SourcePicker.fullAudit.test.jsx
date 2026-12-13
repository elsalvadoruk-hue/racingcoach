import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import SourcePicker from '../desktop/SourcePicker';
import { activateSession, labRequest, selectGame } from '../desktop/sessionData';
jest.mock('../desktop/sessionData', () => { const actual=jest.requireActual('../desktop/sessionData'); return { ...actual, get data(){return actual.data;}, get laps(){return actual.laps;}, get length(){return actual.length;}, labRequest: jest.fn() }; });
jest.mock('../analysis/analysisClient', () => ({ requestJson: jest.fn(async () => ({ health: { enabled: false }, job: null })), API_BASE: '' }));
const session = filename => ({ kind: 'LIVE_LOCAL', filename, defaultTarget: 2, defaultReference: 1,
 reference_selection: 'MANUAL', session: { track_length_m: 1000 }, corners: [],
 laps: [1, 2].map(lap_number => ({ lap_number, status: 'VALID', complete: true, lap_time_s: 100 + lap_number })) });
const external = [];
const evidence = [];
const record = row => { evidence.push(row); };
let release;
beforeEach(() => {
 selectGame('iracing'); activateSession(session('A.ibt')); release = null;
 labRequest.mockReset(); labRequest.mockImplementation(async (route, body) => {
  if (route === 'files') return { files: ['A.ibt', 'B.ibt'].map(name => ({ name, valid_laps: 2, complete_laps: 2 })) };
  if (route === 'references') return { files: [] };
  if (route === 'session') return session(body.filename);
  if (route === 'file-laps') return { laps: session(body.filename).laps };
  if (route === 'comparison') return new Promise(resolve => { release = () => resolve({ reference_lap: 1 }); });
  throw new Error(route);
 });
});
afterEach(() => selectGame('iracing'));
test.each(['switch-file', 'unmount', 'unchanged'])('pending picker apply owns its original selection: %s', async transition => {
 const onApply = jest.fn();
 const view = render(<SourcePicker target="2" reference="1" external={external} onApply={onApply} />);
 await waitFor(() => expect(screen.getByRole('button', { name: '선택한 랩 비교하기' })).toBeEnabled());
 fireEvent.click(screen.getByRole('button', { name: '선택한 랩 비교하기' }));
 await waitFor(() => expect(release).not.toBeNull());
 let visibleFile = 'A.ibt';
 if (transition === 'switch-file') {
  const picker = screen.getByLabelText('주행 파일 · IBT');
  expect(picker).toBeEnabled();
  fireEvent.change(picker, { target: { value: 'B.ibt' } });
  await waitFor(() => expect(screen.getByRole('button', { name: '선택한 랩 비교하기' })).toBeEnabled());
  visibleFile = picker.value;
 } else if (transition === 'unmount') view.unmount();
 await act(async () => release());
 const calls = onApply.mock.calls.map(([selected, target, reference]) => ({ filename: selected.filename, target, reference }));
 record({ level: 'MOUNTED_COMPONENT', input: 'SYNTHETIC_CONTROL', transition, visibleFile, calls, physical_media: false });
 view.unmount();
 if (transition === 'unchanged') expect(calls).toEqual([{ filename: 'A.ibt', target: '2', reference: '1' }]);
 else expect(calls).toEqual([]);
});
test('A-B-A cannot revive apply and unchanged B remains reusable',async()=>{
 const apply=jest.fn();const view=render(<SourcePicker target="2" reference="1" external={external} onApply={apply}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 const old=release;fireEvent.change(screen.getByLabelText('주행 파일 · IBT'),{target:{value:'B.ibt'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());
 fireEvent.change(screen.getByLabelText('주행 파일 · IBT'),{target:{value:'A.ibt'}});await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());
 await act(async()=>old());expect(apply).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));await act(async()=>release());expect(apply).toHaveBeenCalledTimes(1);view.unmount();
});
test('parent wait receives a revoked capability before any later adoption',async()=>{
 let finish,owner;const adopted=[];const apply=async(s,t,r,files,result,operation)=>{owner=operation;await new Promise(resolve=>finish=resolve);if(operation.current())adopted.push(s.filename);};
 const view=render(<SourcePicker target="2" reference="1" external={external} onApply={apply}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 await act(async()=>release());expect(owner.current()).toBe(true);fireEvent.change(screen.getByLabelText('주행 파일 · IBT'),{target:{value:'B.ibt'}});
 await act(async()=>finish());expect(adopted).toEqual([]);view.unmount();
});
test.each(['exact-result','missing-result-range'])('repeated display numbers retain full selector or explicitly refuse: %s',async mode=>{
 const repeated={...session('A.ibt'),defaultTarget:1,defaultReference:1,target_sample_range:[200,299],reference_sample_range:[0,99],
  laps:[{lap_number:1,status:'VALID',complete:true,sample_range:[0,99],lap_time_s:100},{lap_number:1,status:'VALID',complete:true,sample_range:[200,299],lap_time_s:101}]};
 activateSession(repeated);labRequest.mockImplementation(async(route,body)=>{
  if(route==='files')return{files:[{name:'A.ibt',valid_laps:2}]};if(route==='references')return{files:[]};
  if(route==='comparison')return mode==='exact-result'?{target_lap:1,target_sample_range:body.target_sample_range,reference_lap:1,reference_sample_range:body.reference_sample_range}:{};
  throw Error(route);
 });
 const apply=jest.fn(),view=render(<SourcePicker target="1" reference="1" external={external} onApply={apply}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());
 expect(screen.getByLabelText('내 주행')).toHaveValue('1@200:299');expect(screen.getByLabelText('비교 기준')).toHaveValue('1@0:99');
 fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 const body=labRequest.mock.calls.find(([route])=>route==='comparison')[1];expect(body).toMatchObject({target_lap:1,target_sample_range:[200,299],reference_sample_range:[0,99]});
 if(mode==='exact-result'){await waitFor(()=>expect(apply).toHaveBeenCalledTimes(1));expect(apply.mock.calls[0][0].resolvedSelection.targetRange).toEqual([200,299]);}
 else {expect(await screen.findByRole('alert')).toHaveTextContent('같은 번호');expect(apply).not.toHaveBeenCalled();}
 view.unmount();
});
test('a failed current calculation is retryable and does not suppress a genuine later positive',async()=>{
 const previous=labRequest.getMockImplementation();let first=true;
 labRequest.mockImplementation((route,body,...args)=>route==='comparison'&&first?(first=false,Promise.reject(new Error('다시 시도해 주세요.'))):previous(route,body,...args));
 const apply=jest.fn(),view=render(<SourcePicker target="2" reference="1" external={external} onApply={apply}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('다시 시도');fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));await act(async()=>release());expect(apply).toHaveBeenCalledTimes(1);view.unmount();
});
test('synthetic native-exclusive target refuses all range-bearing reference/comparison requests',async()=>{
 const native={sample_basis:'LMU_NATIVE_LAP_DIST',range_end:'EXCLUSIVE',eligibility_authority:'NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN'};
 selectGame('lmu');
 activateSession({...session('A.ibt'),defaultReference:2,target_segment:native,target_sample_range:[10,20],laps:[{lap_number:2,sample_range:[10,20],measurement_eligible:true,status:'UNVERIFIED',complete:true,...native}]});
 const apply=jest.fn(),view=render(<SourcePicker target="2" reference="2" external={external} onApply={apply} analysisWorkspace={{game:'lmu'}}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('네이티브');expect(labRequest.mock.calls.filter(([route,body])=>route==='comparison'||body?.target_sample_range).length).toBe(0);expect(apply).not.toHaveBeenCalled();view.unmount();
});
test('an AUTO response with native reference provenance refuses adoption, then a shared/IBT result remains reusable',async()=>{
 const shared={sample_basis:'IRACING_NATIVE',range_end:'INCLUSIVE',source_start_s:2.5,source_end_s:102.25,eligibility_authority:'SHARED_ANALYSIS_VALID_LAP',segment_key:'ibt:1:0:99'};
 const s={...session('A.ibt'),reference_selection:'AUTO',target_sample_range:[200,299],reference_sample_range:[0,99],
  laps:[{lap_number:1,status:'VALID',complete:true,sample_range:[0,99],...shared},{lap_number:2,status:'VALID',complete:true,sample_range:[200,299],...shared}]};activateSession(s);
 let wrong=true;labRequest.mockImplementation(async(route,body)=>{
  if(route==='files')return{files:[{name:'A.ibt',valid_laps:2}]};if(route==='references')return{files:[],personalReference:{filename:'A.ibt',lap:1,sample_range:[0,99],...shared}};
  if(route==='comparison')return{target_lap:2,target_sample_range:[200,299],reference_lap:1,reference_filename:'A.ibt',personalReference:{sample_range:[0,99],...(wrong?{sample_basis:'LMU_NATIVE_LAP_DIST',range_end:'EXCLUSIVE',eligibility_authority:'NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN'}:shared)}};
  throw Error(route);
 });
 const apply=jest.fn(),view=render(<SourcePicker target="2" reference="1" external={external} onApply={apply}/>);
 await waitFor(()=>expect(screen.getByRole('button',{name:'선택한 랩 비교하기'})).toBeEnabled());fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('네이티브');expect(apply).not.toHaveBeenCalled();
 wrong=false;fireEvent.click(screen.getByRole('button',{name:'선택한 랩 비교하기'}));await waitFor(()=>expect(apply).toHaveBeenCalledTimes(1));
 const accepted=apply.mock.calls[0][0];expect(accepted.resolvedSelection.referenceSegment).toMatchObject(shared);expect(accepted.requestIntent.referenceSelection).toBe('AUTO');expect(accepted.requestIntent.referenceSegment).toEqual({});
 const body=labRequest.mock.calls.filter(([route])=>route==='comparison').at(-1)[1];expect(body.reference_lap).toBeNull();expect(body.reference_sample_range).toBeNull();expect(body).not.toHaveProperty('reference_sample_basis');view.unmount();
});
