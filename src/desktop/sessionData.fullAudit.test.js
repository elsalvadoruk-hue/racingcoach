import { activateSession, data, labRequest, selectGame, sessionOwner, rememberSession, lapChoice, parseLapChoice, currentSessionResult } from './sessionData';
import { requestJson } from '../analysis/analysisClient';
import { segmentProvenance, canonicalAnalysisIntent, selectorSupports } from '../analysis/analysisShared';
jest.mock('../analysis/analysisClient',()=>({requestJson:jest.fn()}));
const session=filename=>({filename,provider:'iracing',session:{track_length_m:1000},laps:[],initialComparison:{},defaultTarget:1,defaultReference:2,external:[]});
beforeEach(()=>{localStorage.clear();selectGame('iracing');activateSession(session('A.ibt'));requestJson.mockReset();});
test('same-game semantic activation aborts pending work, including A-B-A',async()=>{
  let finish;requestJson.mockImplementation(()=>new Promise(resolve=>finish=resolve));
  const pending=labRequest('comparison',{filename:'A.ibt'});const owner=sessionOwner();const original=data;
  activateSession(session('B.ibt'));activateSession(original);finish({from:'old'});
  await expect(pending).rejects.toMatchObject({name:'AbortError'});expect(owner.current()).toBe(false);
});
test('no-op presentation activation retains current owner and valid pending result',async()=>{
  let finish;requestJson.mockImplementation(()=>new Promise(resolve=>finish=resolve));const owner=sessionOwner();
  const pending=labRequest('comparison',{filename:'A.ibt'});activateSession({...data});finish({from:'current'});
  expect(owner.current()).toBe(true);await expect(pending).resolves.toEqual({from:'current'});
});
test('same file changed analysis revokes owner while practice-only presentation does not',()=>{
  const owner=sessionOwner();activateSession({...data,practice:{active:{id:1}}});expect(owner.current()).toBe(true);
  activateSession({...data,analysisResult:{new:true}});expect(owner.current()).toBe(false);
});
test('exact repeated segment choices and storage retain number/start/end without source mutation',()=>{
  const rows=[{lap_number:1,sample_range:[0,99]},{lap_number:1,sample_range:[200,299]}];
  expect(rows.map(lapChoice)).toEqual(['1@0:99','1@200:299']);expect(parseLapChoice('1',rows).ambiguous).toBe(true);
  const raw=JSON.stringify(rows),s={...session('A.ibt'),laps:rows,reference_laps:rows};
  rememberSession(s,'1@200:299','1@0:99',[]);
  expect(JSON.parse(localStorage.getItem('iracing.desktop.last-session.v1'))).toMatchObject({target_lap:1,target_sample_range:[200,299],reference_sample_range:[0,99]});
  expect(JSON.stringify(rows)).toBe(raw);
});
test('revoked capability cannot persist and result view retains caller intent',()=>{
  const owner=sessionOwner();activateSession(session('B.ibt'));rememberSession(session('A.ibt'),'1','2',[],owner);
  expect(localStorage.getItem('iracing.desktop.last-session.v1')).toBeNull();
  const requestIntent={referenceSelection:'AUTO'},resolvedSelection={referenceLap:99};
  const s={...session('A.ibt'),requestIntent,resolvedSelection};expect(currentSessionResult(s,{},[])).toMatchObject({requestIntent,resolvedSelection});
});
const nativeBasis = { sample_basis:'LMU_NATIVE_LAP_DIST',range_end:'EXCLUSIVE',source_start_s:12.5,source_end_s:102.25,
  eligibility_authority:'NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN',segment_key:'native:1:10:20',validity:'UNVERIFIED' };
const sharedBasis = { sample_basis:'LMU_SHARED_60HZ',range_end:'INCLUSIVE',source_start_s:12.5,source_end_s:102.25,
  eligibility_authority:'SHARED_ANALYSIS_VALID_LAP',segment_key:'shared:1:10:20' };
test('synthetic equal integer spans in different bases never collapse and preserve unknown native authority',()=>{
  const native={lap_number:1,sample_range:[10,20],...nativeBasis},shared={lap_number:1,sample_range:[10,20],...sharedBasis};
  expect(lapChoice(native)).not.toBe(lapChoice(shared));
  expect(parseLapChoice(lapChoice(native),[native,shared]).provenance).toEqual(nativeBasis);
  expect(parseLapChoice('1@10:20',[native,shared]).ambiguous).toBe(true);
  expect(canonicalAnalysisIntent({game:'lmu',targetSegment:nativeBasis}).targetSegment).toEqual(nativeBasis);
  expect(canonicalAnalysisIntent({game:'lmu'}).selectorBasis).toBe('LMU_SHARED_60HZ');
});
test('native-exclusive exact ranges are refused before shared transport; supported shared ranges keep a genuine wire positive',async()=>{
  selectGame('lmu');activateSession({...session('A.ibt'),provider:'LMU',target_segment:nativeBasis,target_sample_range:[10,20]});
  await expect(labRequest('comparison',{filename:'A.ibt',target_lap:1,target_sample_range:[10,20]})).rejects.toThrow(/네이티브/);expect(requestJson).not.toHaveBeenCalled();
  activateSession({...session('A.ibt'),provider:'LMU',target_segment:sharedBasis,target_sample_range:[10,20]});requestJson.mockResolvedValue({status:'current'});
  await expect(labRequest('comparison',{filename:'A.ibt',target_lap:1,target_sample_range:[10,20],target_segment:sharedBasis})).resolves.toEqual({status:'current'});
  const body=JSON.parse(requestJson.mock.calls[0][1].body);expect(body.target_sample_range).toEqual([10,20]);expect(body).not.toHaveProperty('target_segment');expect(body).not.toHaveProperty('sample_basis');
});
test('semantic basis changes revoke the old owner while saved descriptors retain source times and convention',()=>{
  const next={...session('A.ibt'),provider:'LMU',target_segment:sharedBasis,target_sample_range:[10,20],laps:[{lap_number:1,sample_range:[10,20],...sharedBasis}]};
  selectGame('lmu');activateSession(next);const owner=sessionOwner();
  rememberSession(next,lapChoice(next.laps[0]),'',[]);const saved=JSON.parse(localStorage.getItem('lmu.desktop.last-session.v1'));
  expect(saved.target_segment).toEqual(sharedBasis);expect(segmentProvenance(nativeBasis)).toEqual(nativeBasis);
  activateSession({...next,target_segment:nativeBasis});expect(owner.current()).toBe(false);
});
test('explicit old membership stays unverified while a basis2 member is supported without upgrading native validity',()=>{
  expect(selectorSupports('lmu',{...sharedBasis,index_version:'old-segment-v1'})).toBe(false);
  expect(selectorSupports('lmu',{...sharedBasis,support_status:'LEGACY_UNVERIFIED',index_version:''})).toBe(false);
  expect(selectorSupports('lmu',{...sharedBasis,support_status:'VERIFIED',index_version:'shared-current-basis2'})).toBe(true);
  expect(selectorSupports('lmu',{...nativeBasis,support_status:'VERIFIED',index_version:'native-current-basis2'})).toBe(false);
  expect(nativeBasis.validity).toBe('UNVERIFIED');
});
