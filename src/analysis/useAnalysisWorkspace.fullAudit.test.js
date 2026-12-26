import { act, renderHook, waitFor } from '@testing-library/react';
import { useAnalysisWorkspace } from './useAnalysisWorkspace';
import { canonicalAnalysisIntent, analysisContextKey } from './analysisShared';
import { useCollectorPolling } from './useCollectorPolling';
import { useWorkspaceInitialization } from './useWorkspaceInitialization';
jest.mock('../components/HelpGuide', () => ({ HelpHint: () => null, useHoverHelpSetting: () => [true, jest.fn()] }));
const response = value => ({ ok: true, json: async () => value });
const fileRows = () => ['A.ibt', 'B.ibt'].map(name => ({ name, analyzable: true, valid_laps: 3, lap_count: 4, file_signature: [name, 1] }));
const payload = (filename = 'A.ibt') => ({ file: { name: filename }, session: {}, comparison: { target_lap: 1, reference_lap: 2 },
  laps: [{ lap_number: 1, status: 'VALID', sample_range: [0, 99] }, { lap_number: 2, status: 'VALID', sample_range: [100, 199] }], performance: { corners: [] }, visualizations: {} });
let files, source;
beforeEach(() => {
  localStorage.clear(); files = fileRows();
  global.EventSource = class { constructor() { source = this; } close() {} };
  global.fetch = jest.fn(async (url, options) => {
    if (url.includes('/api/files')) return response({ files });
    if (url.endsWith('/api/status')) return response({ telemetry: null });
    if (url.includes('/api/external-references')) return response({ files: [], recommended_selection: [] });
    if (url.includes('/api/memory/sessions')) return response({ sessions: [] });
    if (url.includes('/collector')) return response({ health: { enabled: false }, job: null });
    if (url.endsWith('/api/analyze')) return response(payload(JSON.parse(options.body).filename));
    if (url.endsWith('/api/workspace/comparison')) {
      const b = JSON.parse(options.body);
      return response({ analysisResult: payload(b.filename), target_lap: b.target_lap ?? 1, reference_lap: b.reference_lap ?? 2,
        target_sample_range: b.target_sample_range, reference_sample_range: b.reference_sample_range,
        reference_filename: b.reference_filename || 'B.ibt', trace: [{ from: 'accepted-other-file' }] });
    }
    if (url.endsWith('/api/comparison-detail')) return response({ trace: [{ from: 'local-detail' }] });
    return response({ enabled: true, counts: {} });
  });
});
const posts = route => global.fetch.mock.calls.filter(([url, options]) => url.endsWith(route) && options?.method === 'POST').map(([, options]) => JSON.parse(options.body));
async function ready() {
  const view = renderHook(() => useAnalysisWorkspace());
  await waitFor(() => expect(view.result.current.initialLoading).toBe(false)); return view;
}
function adopt(hook, selection = 'AUTO', refFile = 'B.ibt') {
  const w = hook.result.current;
  const requestIntent = canonicalAnalysisIntent({ game: 'iracing', provider: 'iracing', pipeline: 'workspace/comparison', filename: 'A.ibt',
    signature: files[0].file_signature, targetLap: 1, targetRange: [0, 99], referenceSelection: selection,
    referenceFilename: selection === 'AUTO' ? null : refFile, referenceLap: selection === 'AUTO' ? null : 2,
    referenceSignature: selection === 'AUTO' ? null : files.find(file=>file.name===refFile)?.file_signature,
    referenceRange: selection === 'AUTO' ? null : [100, 199], referenceSource: 'LOCAL', referenceMode: 'LOCAL', references: [],
    sessionMode: w.sessionMode, pitRule: w.pitRule, setupMode: w.setupMode, persistMemory: false });
  const session = { filename: 'A.ibt', defaultTarget: 1, defaultReference: 2, external: [], session: {}, requestIntent,
    reference_selection: selection, reference_filename: refFile, reference_source: 'LOCAL', analysisResult: payload(),
    resolvedSelection: { filename: 'A.ibt', targetLap: 1, targetRange: [0, 99], referenceLap: 2, referenceRange: [100, 199], referenceFilename: refFile } };
  act(() => hook.result.current.adoptDesktopAnalysis(session, {})); return session;
}
test('ordinary AUTO stays current in the actual analyze pipeline', async () => {
  const hook = await ready();
  expect(hook.result.current.analysisIsCurrent).toBe(true);
  expect(posts('/api/analyze')[0]).toMatchObject({ target_lap: null, reference_lap: null, persist_memory: false });
  expect(posts('/api/analyze')[0]).not.toHaveProperty('reference_filename');
  hook.unmount();
});
test.each([['AUTO', 'A.ibt'], ['AUTO', 'B.ibt'], ['MANUAL', 'A.ibt'], ['MANUAL', 'B.ibt']])('adopted %s %s retains intent and reissues the supported wire', async (selection, refFile) => {
  const hook = await ready(); adopt(hook, selection, refFile);
  expect(hook.result.current.analysisIsCurrent).toBe(true);
  expect(hook.result.current.canStartTrial).toBe(true);
  await act(async () => hook.result.current.runAnalysis());
  const request = posts('/api/workspace/comparison').at(-1);
  expect(request.reference_selection).toBe(selection);
  expect(request.reference_lap).toBe(selection === 'AUTO' ? null : 2);
  expect(Object.prototype.hasOwnProperty.call(request, 'reference_filename')).toBe(selection !== 'AUTO');
  expect(request.reference_filename?.toLowerCase()).toBe(selection === 'AUTO' ? undefined : refFile.toLowerCase());
  expect(request.reference_sample_range).toEqual(selection === 'AUTO' ? undefined : [100, 199]);
  expect(hook.result.current.analysis.file.name).toBe('A.ibt');
  expect(hook.result.current.analysisIsCurrent).toBe(true); hook.unmount();
});
test('other-file detail and corner window use preview workspace route with accepted exact resolved selection', async () => {
  const hook = await ready(); const accepted = adopt(hook);
  await act(async () => hook.result.current.loadComparisonDetail([.1, .3]));
  expect(posts('/api/workspace/comparison').at(-1)).toMatchObject({ preview: true, reference_selection: 'MANUAL',
    reference_filename: 'B.ibt', target_sample_range: [0, 99], reference_sample_range: [100, 199], start_pct: .1, end_pct: .3 });
  expect(hook.result.current.detail.trace).toEqual([{ from: 'accepted-other-file' }]);
  expect(await hook.result.current.localCornerLoader(.2, .4)).toEqual([{ from: 'accepted-other-file' }]);
  expect(posts('/api/comparison-detail')).toHaveLength(0);
  expect(hook.result.current.analysisSnapshot.requestIntent).toEqual(accepted.requestIntent); hook.unmount();
});
test.each([['setUserFeedback','새 체감'], ['setSetupMode','TEST'], ['setFeedbackPhase','ENTRY'], ['setFeedbackSpeed','LOW'], ['setFeedbackSymptom','UNDERSTEER']])('changed effective input %s is stale until matching reanalysis', async (setter, value) => {
  const hook = await ready(); adopt(hook);
  act(() => hook.result.current[setter](value));
  expect(hook.result.current.analysisIsCurrent).toBe(false);
  await act(async () => hook.result.current.runAnalysis());
  expect(hook.result.current.analysisIsCurrent).toBe(true);
  expect(posts('/api/workspace/comparison')).toHaveLength(1);
  const wireKey={setUserFeedback:'user_feedback',setSetupMode:'setup_mode',setFeedbackPhase:'feedback_phase',setFeedbackSpeed:'feedback_speed',setFeedbackSymptom:'feedback_symptom'}[setter];
  expect(posts('/api/workspace/comparison')[0][wireKey]).toBe(value); hook.unmount();
});
test('manual legacy same-file caller remains equivalent; insufficient added provenance remains stale', async () => {
  const hook = await ready();
  act(() => hook.result.current.adoptDesktopAnalysis({ filename: 'A.ibt', defaultTarget: 1, defaultReference: 2, external: [], session: {}, analysisResult: payload() }, {}));
  expect(hook.result.current.analysisIsCurrent).toBe(true);
  act(() => hook.result.current.adoptDesktopAnalysis({ filename: 'A.ibt', defaultTarget: 1, defaultReference: 2, reference_selection: 'AUTO', reference_filename: 'B.ibt', external: [], session: {}, analysisResult: payload() }, {}));
  expect(hook.result.current.analysisIsCurrent).toBe(false); hook.unmount();
});
test('semantic key distinguishes game, primary reference, exact segment and effective persistence', () => {
  const context = canonicalAnalysisIntent({ filename: 'A.ibt', targetLap: 1, targetRange: [0,99], referenceSelection: 'AUTO', references: ['first.csv','second.csv'] });
  for (const change of [{game:'lmu'}, {provider:'other'}, {pipeline:'workspace/comparison'}, {targetRange:[100,199]}, {references:['second.csv','first.csv']}, {persistMemory:true}, {sessionMode:'ENDURANCE'}, {signature:[1,2]}]) {
    expect(analysisContextKey({...context,...change})).not.toBe(analysisContextKey(context));
  }
  expect(analysisContextKey({...context,referenceFilename:'resolved-other.ibt',referenceLap:10})).toBe(analysisContextKey(context));
});
test('analysis A-B-A feedback epoch cannot publish old awaited result', async () => {
  const hook = await ready(); const original = global.fetch.getMockImplementation(); let finish;
  global.fetch.mockImplementation((url, options) => url.endsWith('/api/analyze') ? new Promise(resolve => { finish = () => resolve(response({...payload(), marker:'obsolete'})); }) : original(url, options));
  let pending; act(() => { pending = hook.result.current.runAnalysis(); });
  act(() => { hook.result.current.setUserFeedback('B'); hook.result.current.setUserFeedback(''); });
  await act(async () => { finish(); await pending; });
  expect(hook.result.current.analysis.marker).toBeUndefined(); hook.unmount();
});
test('current replacement approval is consumed once before POST', async () => {
  files[0].memory = { assigned_mode:'QUALIFYING',session_modes:['QUALIFYING'] };
  const hook = await ready(); await act(async () => hook.result.current.handleSessionModeChange('ENDURANCE'));
  await act(async () => { await Promise.all([hook.result.current.confirmSessionModeChange(),hook.result.current.confirmSessionModeChange()]); });
  const saves = posts('/api/analyze').filter(body => body.replace_existing_mode);
  expect(saves).toHaveLength(1); expect(saves[0]).toMatchObject({filename:'A.ibt',persist_memory:true}); hook.unmount();
});
test.each(['switch', 'aba', 'stored-modes'])('old approval cannot authorize a request after %s', async transition => {
  files[0].memory = { assigned_mode:'QUALIFYING',session_modes:['QUALIFYING'] };
  const hook = await ready(); await act(async () => hook.result.current.handleSessionModeChange('ENDURANCE'));
  if (transition === 'stored-modes') files[0].memory.session_modes = ['BASELINE_3LAP'];
  else { await act(async () => hook.result.current.handleFileChange('B.ibt')); if (transition==='aba') await act(async () => hook.result.current.handleFileChange('A.ibt')); }
  await act(async () => hook.result.current.confirmSessionModeChange());
  expect(posts('/api/analyze').filter(body => body.replace_existing_mode)).toHaveLength(0); hook.unmount();
});
test('SSE supersedes pending fallback before low-level status publication', async () => {
  const hook = await ready(); jest.useFakeTimers(); const original=global.fetch.getMockImplementation();let finish;
  global.fetch.mockImplementation((url, options)=>url.endsWith('/api/status')?new Promise(resolve=>{finish=()=>resolve(response({telemetry:{file_name:'A.ibt',file_signature:['A',3],valid_laps:3}}));}):original(url,options));
  act(()=>source.onerror()); act(()=>jest.advanceTimersByTime(10000));
  await act(async()=>source.onmessage({data:JSON.stringify({telemetry:{file_name:'B.ibt',file_signature:['B',4],valid_laps:3}})}));
  await act(async()=>finish());
  expect(hook.result.current.selectedFile).toBe('B.ibt');expect(hook.result.current.status.telemetry.file_name).toBe('B.ibt');
  hook.unmount();jest.useRealTimers();
});
test('changed primary external order is stale and matching actual request keeps primary first',async()=>{
  const hook=await ready();adopt(hook);
  act(()=>{hook.result.current.setReferenceMode('AGGREGATE');hook.result.current.setSelectedExternalReferences(['one.csv','two.csv']);});
  await act(async()=>hook.result.current.runAnalysis());expect(posts('/api/workspace/comparison').at(-1).external_reference_files).toEqual(['one.csv','two.csv']);
  expect(hook.result.current.analysisIsCurrent).toBe(true);
  act(()=>hook.result.current.setSelectedExternalReferences(['two.csv','one.csv']));expect(hook.result.current.analysisIsCurrent).toBe(false);
  await act(async()=>hook.result.current.runAnalysis());expect(posts('/api/workspace/comparison').at(-1).external_reference_files).toEqual(['two.csv','one.csv']);hook.unmount();
});
test('changed exact manual segment does not reuse prior range in a matching request',async()=>{
  const hook=await ready();adopt(hook,'MANUAL','B.ibt');
  act(()=>hook.result.current.handleTargetLapChange('1@200:299'));expect(hook.result.current.analysisIsCurrent).toBe(false);
  await act(async()=>hook.result.current.runAnalysis());expect(posts('/api/workspace/comparison').at(-1)).toMatchObject({target_lap:1,target_sample_range:[200,299],reference_sample_range:[100,199]});
  expect(hook.result.current.analysisIsCurrent).toBe(true);hook.unmount();
});
test('ENDURANCE effective pit change is stale and is sent to the workspace pipeline',async()=>{
  const hook=await ready();await act(async()=>hook.result.current.handleSessionModeChange('ENDURANCE'));adopt(hook);
  act(()=>hook.result.current.setPitRule('SEQUENTIAL'));expect(hook.result.current.analysisIsCurrent).toBe(false);
  await act(async()=>hook.result.current.runAnalysis());expect(posts('/api/workspace/comparison').at(-1)).toMatchObject({session_mode:'ENDURANCE',pit_rule:'SEQUENTIAL'});expect(hook.result.current.analysisIsCurrent).toBe(true);hook.unmount();
});
test('a new same-file adoption revokes an awaited old analysis and old confirmation',async()=>{
  const hook=await ready();const original=global.fetch.getMockImplementation();let finish;
  global.fetch.mockImplementation((url,options)=>url.endsWith('/api/analyze')?new Promise(resolve=>finish=()=>resolve(response({...payload(),old:true}))):original(url,options));
  let pending;act(()=>{pending=hook.result.current.runAnalysis();});adopt(hook,'MANUAL','B.ibt');await act(async()=>{finish();await pending;});expect(hook.result.current.analysis.old).toBeUndefined();hook.unmount();
});
test('accepted signature is immutable and current file signature drift invalidates currentness',async()=>{
  const hook=await ready();adopt(hook);const before=hook.result.current.analysisSnapshot.requestIntent.signature;
  files[0].file_signature.push('changed');
  act(()=>hook.result.current.setControlsExpanded(true));expect(hook.result.current.analysisIsCurrent).toBe(false);
  await act(async()=>hook.result.current.handleFileChange('A.ibt'));
  expect(before).toEqual(['A.ibt',1]);expect(hook.result.current.analysisSnapshot.requestIntent.signature).toEqual(['A.ibt',1,'changed']);hook.unmount();
});
test('a mismatched returned range cannot replace an exact accepted comparison',async()=>{
  const hook=await ready();adopt(hook,'MANUAL','B.ibt');const accepted=hook.result.current.analysis;
  const original=global.fetch.getMockImplementation();global.fetch.mockImplementation((url,options)=>url.endsWith('/api/workspace/comparison')?Promise.resolve(response({analysisResult:payload(),target_lap:1,target_sample_range:[200,299],reference_lap:2,reference_sample_range:[100,199],reference_filename:'B.ibt'})):original(url,options));
  await act(async()=>hook.result.current.runAnalysis());expect(hook.result.current.analysis).toBe(accepted);expect(hook.result.current.error).toMatch(/요청한 랩 구간/);hook.unmount();
});
test('cancelling a replacement prompt also revokes its approval capability',async()=>{
  files[0].memory={assigned_mode:'QUALIFYING',session_modes:['QUALIFYING']};const hook=await ready();await act(async()=>hook.result.current.handleSessionModeChange('ENDURANCE'));
  act(()=>hook.result.current.setModeChangePrompt(null));await act(async()=>hook.result.current.confirmSessionModeChange());expect(posts('/api/analyze').filter(body=>body.replace_existing_mode)).toHaveLength(0);hook.unmount();
});
test('native-exclusive accepted values may stay visible but never enter a shared reanalysis or detail selector',async()=>{
 const hook=await ready();const selected=adopt(hook,'MANUAL','B.ibt');
 const native={sample_basis:'LMU_NATIVE_LAP_DIST',range_end:'EXCLUSIVE',source_start_s:12.5,source_end_s:102.25,eligibility_authority:'NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN',validity:'UNVERIFIED'};
 const supplied={...selected,requestIntent:canonicalAnalysisIntent({...selected.requestIntent,targetSegment:native}),resolvedSelection:{...selected.resolvedSelection,targetSegment:native}};
 const original=JSON.stringify(supplied);act(()=>hook.result.current.adoptDesktopAnalysis(supplied,{}));
 expect(hook.result.current.analysis).toBe(supplied.analysisResult);expect(hook.result.current.analysisIsCurrent).toBe(false);expect(hook.result.current.canStartTrial).toBe(false);
 const before=posts('/api/workspace/comparison').length;await act(async()=>hook.result.current.runAnalysis());await act(async()=>hook.result.current.loadComparisonDetail([.1,.3]));
 expect(posts('/api/workspace/comparison')).toHaveLength(before);expect(posts('/api/comparison-detail')).toHaveLength(0);expect(JSON.stringify(supplied)).toBe(original);hook.unmount();
});
test('supported exact source metadata survives request intent, resolved state and request without inventing API fields',async()=>{
 const hook=await ready();const selected=adopt(hook,'MANUAL','B.ibt');
 const metadata={sample_basis:'IRACING_NATIVE',range_end:'INCLUSIVE',source_start_s:12.5,source_end_s:102.25,eligibility_authority:'SHARED_ANALYSIS_VALID_LAP',segment_key:'ibt:1:0:99'};
 const typedPayload={...payload(),laps:payload().laps.map(lap=>({...lap,...metadata}))};
 act(()=>hook.result.current.adoptDesktopAnalysis({...selected,analysisResult:typedPayload,requestIntent:canonicalAnalysisIntent({...selected.requestIntent,targetSegment:metadata,referenceSegment:metadata}),resolvedSelection:{...selected.resolvedSelection,targetSegment:metadata,referenceSegment:metadata}},{}));
 expect(hook.result.current.analysisIsCurrent).toBe(true);await act(async()=>hook.result.current.runAnalysis());
 const body=posts('/api/workspace/comparison').at(-1);expect(body.target_sample_range).toEqual([0,99]);expect(body).not.toHaveProperty('target_segment');expect(body).not.toHaveProperty('sample_basis');
 expect(hook.result.current.analysisSnapshot.requestIntent.targetSegment).toEqual(metadata);expect(hook.result.current.analysisSnapshot.resolvedSelection.targetSegment).toEqual(metadata);expect(hook.result.current.analysisIsCurrent).toBe(true);hook.unmount();
});

// Synthetic lifecycle/transport controls; these are not recorded driving evidence.
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const terminalStatus = (job = {}) => ({ health: { enabled: false, context: { context_key: 'A' } },
  job: { job_id: 'job-A', state: 'COMPLETE', busy: false, ...job } });
function collectorHarness(overrides = {}) {
  let epoch = 0;
  const selectedFileRef = { current: 'A.ibt' };
  const props = { collectorAutoContextRef: { current: 'keep-A' }, collectorHandledJobRef: { current: '' },
    collectorTerminalRetryRef: { current: { jobId: 'job-A', attempts: 2 } }, garage61Collector: terminalStatus(),
    selectedFileRef, sessionMode: 'BASELINE_3LAP', pitRule: 'NOT_APPLICABLE',
    captureOwner: jest.fn(() => { const issued = epoch, filename = selectedFileRef.current;
      return () => issued === epoch && filename === selectedFileRef.current; }),
    loadGarage61CollectorStatus: jest.fn(async () => terminalStatus()),
    loadExternalReferences: jest.fn(async () => ({ recommended_selection: ['fresh.csv'], total_compatible: 1 })),
    maybeStartGarage61Collection: jest.fn(async () => null), setPendingReferences: jest.fn(), ...overrides };
  const view = renderHook(() => useCollectorPolling(props));
  return { hook: view, props, revoke: file => { epoch += 1; if (file) selectedFileRef.current = file; } };
}
afterEach(() => { jest.useRealTimers(); });

test.each(['status', 'references'])('collector %s await cannot revive feedback ABA, mark handled, consume retries or block fresh recovery', async stage => {
  jest.useFakeTimers(); const pending = deferred();
  const overrides = stage === 'status'
    ? { loadGarage61CollectorStatus: jest.fn().mockReturnValueOnce(pending.promise).mockResolvedValue(terminalStatus()) }
    : { loadExternalReferences: jest.fn().mockReturnValueOnce(pending.promise).mockResolvedValue({ recommended_selection: ['fresh.csv'], total_compatible: 1 }) };
  const view = collectorHarness(overrides); await act(async () => { await Promise.resolve(); });
  const issued = view.props.loadGarage61CollectorStatus.mock.calls[0][1];
  expect(typeof issued).toBe('function');
  const continuationOwner = stage === 'references' ? view.props.loadExternalReferences.mock.calls[0][2] : view.props.loadGarage61CollectorStatus.mock.calls[0][1];
  expect(continuationOwner).toBe(issued);
  view.revoke();
  await act(async () => pending.resolve(stage === 'status' ? terminalStatus({ context_csv_count: 1 }) : { recommended_selection: ['obsolete.csv'], total_compatible: 0 }));
  expect(view.props.setPendingReferences).not.toHaveBeenCalled();
  expect(view.props.collectorHandledJobRef.current).toBe('');
  expect(view.props.collectorTerminalRetryRef.current).toEqual({ jobId: 'job-A', attempts: 2 });
  expect(view.props.collectorAutoContextRef.current).toBe(stage === 'status' ? 'keep-A' : '');
  await act(async () => { jest.advanceTimersByTime(5000); });
  expect(view.props.setPendingReferences).toHaveBeenCalledTimes(1);
  expect(view.props.setPendingReferences).toHaveBeenCalledWith(['fresh.csv']);
  expect(view.props.collectorHandledJobRef.current).toBe('job-A');
  await act(async () => { jest.advanceTimersByTime(60000); });
  expect(view.props.loadGarage61CollectorStatus).toHaveBeenCalledTimes(2); view.hook.unmount();
});

test.each(['FAILED', 'CANCELLED', 'COMPLETE'])('revoked collector %s cannot mutate terminal refs or start another context', async state => {
  jest.useFakeTimers(); const pending = deferred();
  const view = collectorHarness({ loadGarage61CollectorStatus: jest.fn(() => pending.promise) });
  view.revoke('B.ibt');
  await act(async () => pending.resolve(terminalStatus({ state, context_key: 'old-context' })));
  expect(view.props.collectorHandledJobRef.current).toBe('');
  expect(view.props.collectorAutoContextRef.current).toBe('keep-A');
  expect(view.props.maybeStartGarage61Collection).not.toHaveBeenCalled();
  expect(view.props.loadExternalReferences).not.toHaveBeenCalled(); view.hook.unmount();
});

test.each(['status', 'references'])('collector unmount while %s is pending stays silent', async stage => {
  jest.useFakeTimers(); const pending = deferred();
  const view = collectorHarness(stage === 'status' ? { loadGarage61CollectorStatus: jest.fn(() => pending.promise) } : { loadExternalReferences: jest.fn(() => pending.promise) });
  await act(async () => { await Promise.resolve(); }); view.hook.unmount();
  await act(async () => pending.resolve(stage === 'status' ? terminalStatus() : { recommended_selection: ['obsolete.csv'] }));
  await act(async () => { jest.advanceTimersByTime(60000); });
  expect(view.props.setPendingReferences).not.toHaveBeenCalled(); expect(view.props.collectorHandledJobRef.current).toBe('');
  expect(view.props.loadGarage61CollectorStatus).toHaveBeenCalledTimes(1);
});

test('collector current cached-file retry is bounded and eventually handled once', async () => {
  jest.useFakeTimers();
  const view = collectorHarness({ collectorTerminalRetryRef: { current: { jobId: '', attempts: 0 } },
    loadGarage61CollectorStatus: jest.fn(async () => terminalStatus({ context_csv_count: 1 })),
    loadExternalReferences: jest.fn(async () => ({ recommended_selection: [], total_compatible: 0 })) });
  await act(async () => { await Promise.resolve(); });
  for (const delay of [4000, 5000, 6000, 7000, 8000, 8000]) await act(async () => { jest.advanceTimersByTime(delay); });
  expect(view.props.collectorTerminalRetryRef.current).toEqual({ jobId: 'job-A', attempts: 6 });
  expect(view.props.collectorHandledJobRef.current).toBe('job-A'); expect(view.props.setPendingReferences).toHaveBeenCalledTimes(1);
  expect(view.props.loadExternalReferences).toHaveBeenCalledTimes(7);
  await act(async () => { jest.advanceTimersByTime(60000); });
  expect(view.props.loadGarage61CollectorStatus).toHaveBeenCalledTimes(7); view.hook.unmount();
});

test('collector current context mismatch passes the same owner into replacement collection', async () => {
  const view = collectorHarness({ loadGarage61CollectorStatus: jest.fn(async () => terminalStatus({ context_key: 'different' })) });
  await act(async () => { await Promise.resolve(); });
  const issued = view.props.loadGarage61CollectorStatus.mock.calls[0][1];
  expect(view.props.maybeStartGarage61Collection).toHaveBeenCalledWith('A.ibt', null, issued);
  expect(issued()).toBe(true); expect(view.props.collectorHandledJobRef.current).toBe('job-A'); view.hook.unmount();
});

test('collector stale rejection releases single-flight only for a fresh later poll', async () => {
  jest.useFakeTimers(); const pending = deferred();
  const view = collectorHarness({ loadGarage61CollectorStatus: jest.fn().mockReturnValueOnce(pending.promise).mockResolvedValue(terminalStatus()) });
  view.revoke(); await act(async () => pending.reject(new Error('old status error')));
  expect(view.props.collectorHandledJobRef.current).toBe(''); expect(view.props.setPendingReferences).not.toHaveBeenCalled();
  await act(async () => { jest.advanceTimersByTime(5000); });
  expect(view.props.setPendingReferences).toHaveBeenCalledWith(['fresh.csv']); view.hook.unmount();
});

test.each([['same', false], ['same', true], ['feedbackABA', false], ['file', false], ['feedbackABA', true], ['file', true]])('manual refresh %s error=%s fences the outer publication and permits a fresh later refresh', async (change, fail) => {
  const view = await ready(), original = global.fetch.getMockImplementation(), pending = deferred(); let hold = true;
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references') && hold ? pending.promise : original(url, options));
  let refresh; act(() => { refresh = view.result.current.refreshExternalReferences(); });
  if (change === 'feedbackABA') act(() => { view.result.current.setUserFeedback('B'); view.result.current.setUserFeedback(''); });
  hold = false;
  if (change === 'file') await act(async () => view.result.current.handleFileChange('B.ibt'));
  if (change !== 'same') act(() => { view.result.current.setPendingReferences(['newer.csv']); view.result.current.setError('newer error'); });
  await act(async () => { if (fail) pending.reject(new Error('obsolete refresh error')); else pending.resolve(response({ files: [], recommended_selection: ['old-A.csv'] })); await refresh; });
  expect(view.result.current.pendingReferences).toEqual(change === 'same' ? fail ? null : ['old-A.csv'] : ['newer.csv']);
  expect(view.result.current.error).toBe(change === 'same' ? fail ? 'obsolete refresh error' : '' : 'newer error');
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references') ? Promise.resolve(response({ files: [], recommended_selection: ['fresh.csv'] })) : original(url, options));
  await act(async () => view.result.current.refreshExternalReferences());
  expect(view.result.current.pendingReferences).toEqual(['fresh.csv']); view.unmount();
});

test('manual refresh older success cannot overwrite a newer same-file refresh', async () => {
  const view = await ready(), original = global.fetch.getMockImplementation(), pending = deferred(); let calls = 0;
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references')
    ? ++calls === 1 ? pending.promise : Promise.resolve(response({ files: [], recommended_selection: ['newer.csv'] })) : original(url, options));
  let old; act(() => { old = view.result.current.refreshExternalReferences(); });
  await act(async () => view.result.current.refreshExternalReferences());
  await act(async () => { pending.resolve(response({ files: [], recommended_selection: ['old.csv'] })); await old; });
  expect(view.result.current.pendingReferences).toEqual(['newer.csv']); view.unmount();
});

test.each(['files', 'status', 'references', 'analysis', 'metadata-error'])('initialization %s preserves feedback ABA ownership and fresh retry clears loading', async stage => {
  const original = global.fetch.getMockImplementation(), pending = deferred(); let hold = true, issued = false;
  global.fetch.mockImplementation((url, options) => {
    const matches = stage === 'files' ? url.includes('/api/files') : ['status', 'metadata-error'].includes(stage) ? url.endsWith('/api/status')
      : stage === 'references' ? url.includes('/api/external-references') : url.endsWith('/api/analyze');
    if (hold && matches) { issued = true; return pending.promise; } return original(url, options);
  });
  const view = renderHook(() => useAnalysisWorkspace());
  await waitFor(() => expect(issued).toBe(true));
  act(() => { view.result.current.setUserFeedback('B'); view.result.current.setUserFeedback(''); view.result.current.setError('newer error'); });
  hold = false;
  await act(async () => {
    if (stage === 'metadata-error') pending.reject(new Error('old initialization error'));
    else pending.resolve(response(stage === 'files' ? { files } : stage === 'status' ? { telemetry: null }
      : stage === 'references' ? { files: [], recommended_selection: ['obsolete.csv'] } : { ...payload(), obsolete: true }));
  });
  expect(posts('/api/analyze')).toHaveLength(stage === 'analysis' ? 1 : 0);
  expect(view.result.current.pendingReferences).toBeNull(); expect(view.result.current.error).toBe('newer error');
  expect(view.result.current.initialLoading).toBe(true); expect(view.result.current.analysis?.obsolete).not.toBe(true);
  act(() => view.result.current.retryInitialization());
  await waitFor(() => expect(view.result.current.initialLoading).toBe(false));
  expect(view.result.current.analysis.file.name).toBe('A.ibt'); expect(view.result.current.error).toBe(''); view.unmount();
});

test('current initialization retains a saved-lap availability fallback', async () => {
  localStorage.setItem('iracing.desktop.last-session.v1', JSON.stringify({ filename: 'A.ibt', target_lap: 99, reference_lap: 2, external_reference_files: [] }));
  const original = global.fetch.getMockImplementation();
  global.fetch.mockImplementation((url, options) => url.endsWith('/api/analyze') && JSON.parse(options.body).target_lap === 99
    ? Promise.resolve({ ok: false, status: 400, json: async () => ({ detail: 'saved lap unavailable' }) }) : original(url, options));
  const view = await ready(); expect(posts('/api/analyze').map(body => body.target_lap)).toEqual([99, null]);
  expect(view.result.current.analysis.file.name).toBe('A.ibt'); expect(view.result.current.error).toBe(''); view.unmount();
});

test.each([false, true])('manual refresh after unmount returns no obsolete payload, error=%s', async fail => {
  const view = await ready(), original = global.fetch.getMockImplementation(), pending = deferred();
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references') ? pending.promise : original(url, options));
  let refresh; act(() => { refresh = view.result.current.refreshExternalReferences(); }); view.unmount();
  let returned;
  await act(async () => { if (fail) pending.reject(new Error('old error')); else pending.resolve(response({ recommended_selection: ['obsolete.csv'] })); returned = await refresh; });
  expect(returned).toBeNull();
});

test('revoked saved-lap failure cannot issue fallback; a fresh initialization still can', async () => {
  localStorage.setItem('iracing.desktop.last-session.v1', JSON.stringify({ filename: 'A.ibt', target_lap: 99, reference_lap: 2, external_reference_files: [] }));
  const original = global.fetch.getMockImplementation(), pending = deferred(); let hold = true, issued = false;
  const unavailable = () => ({ ok: false, status: 400, json: async () => ({ detail: 'saved lap unavailable' }) });
  global.fetch.mockImplementation((url, options) => {
    if (url.endsWith('/api/analyze') && JSON.parse(options.body).target_lap === 99) { issued = true; return hold ? pending.promise : Promise.resolve(unavailable()); }
    return original(url, options);
  });
  const view = renderHook(() => useAnalysisWorkspace()); await waitFor(() => expect(issued).toBe(true));
  act(() => { view.result.current.setUserFeedback('B'); view.result.current.setUserFeedback(''); }); hold = false;
  await act(async () => pending.resolve(unavailable()));
  expect(posts('/api/analyze').map(body => body.target_lap)).toEqual([99]); expect(view.result.current.initialLoading).toBe(true);
  act(() => view.result.current.retryInitialization()); await waitFor(() => expect(view.result.current.initialLoading).toBe(false));
  expect(posts('/api/analyze').map(body => body.target_lap)).toEqual([99, 99, null]); expect(view.result.current.analysis.file.name).toBe('A.ibt'); view.unmount();
});

test.each(['files', 'status', 'references'])('initialization safely discards a null %s result and a fresh attempt completes', async stage => {
  const selectedFileRef = { current: '' }, analyze = jest.fn(async () => payload());
  const props = { captureOwner: () => () => true, initializationAttempt: 0, selectedFileRef, runAnalysisRef: { current: analyze },
    activeTrialRef: { current: null }, signatureRef: { current: null }, waitingFileRef: { current: '' },
    loadFiles: jest.fn(async () => fileRows()), loadStatus: jest.fn(async () => ({ telemetry: null })),
    loadExternalReferences: jest.fn(async () => ({ files: [], recommended_selection: [] })), loadMemory: jest.fn(), loadGarage61ApiStatus: jest.fn(),
    setSelectedFile: name => { selectedFileRef.current = name; }, restoreFileDraft: jest.fn(), setError: jest.fn(), setInitialLoading: jest.fn(),
    setPitRule: jest.fn(), setSessionMode: jest.fn(), maybeStartGarage61Collection: jest.fn(), setTargetLapManual: jest.fn(), setReferenceLapManual: jest.fn() };
  props[stage === 'files' ? 'loadFiles' : stage === 'status' ? 'loadStatus' : 'loadExternalReferences'].mockResolvedValueOnce(null);
  const view = renderHook(({ attempt }) => useWorkspaceInitialization({ ...props, initializationAttempt: attempt }), { initialProps: { attempt: 0 } });
  await act(async () => { await Promise.resolve(); }); expect(analyze).not.toHaveBeenCalled(); expect(props.setError).not.toHaveBeenCalled();
  view.rerender({ attempt: 1 }); await act(async () => { await Promise.resolve(); });
  expect(analyze).toHaveBeenCalledTimes(1); expect(props.setInitialLoading).toHaveBeenLastCalledWith(false); view.unmount();
});

test('old initialization references cannot analyze A or clear a newer file operation', async () => {
  const original = global.fetch.getMockImplementation(), pending = deferred(); let issued = false;
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references') && url.includes('filename=A.ibt')
    ? (issued = true, pending.promise) : original(url, options));
  const view = renderHook(() => useAnalysisWorkspace()); await waitFor(() => expect(issued).toBe(true));
  await act(async () => view.result.current.handleFileChange('B.ibt'));
  act(() => { view.result.current.setPendingReferences(['B.csv']); view.result.current.setError('B result'); });
  await act(async () => pending.resolve(response({ files: [], recommended_selection: ['A.csv'] })));
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['B.ibt']);
  expect(view.result.current.selectedFile).toBe('B.ibt'); expect(view.result.current.pendingReferences).toEqual(['B.csv']);
  expect(view.result.current.error).toBe('B result'); expect(view.result.current.initialLoading).toBe(false);
  act(() => view.result.current.retryInitialization()); await waitFor(() => expect(view.result.current.initialLoading).toBe(false)); view.unmount();
});

test.each(['files-first', 'status-first'])('intentional metadata adoption keeps the original initialization current: %s', async order => {
  const original = global.fetch.getMockImplementation(), file = deferred(), status = deferred(); let metadata = true;
  global.fetch.mockImplementation((url, options) => metadata && url.includes('/api/files') ? file.promise
    : metadata && url.endsWith('/api/status') ? status.promise : original(url, options));
  const view = renderHook(() => useAnalysisWorkspace());
  const resolvedFiles = response({ files }), resolvedStatus = response({ telemetry: { file_name: 'A.ibt', file_signature: ['A.ibt', 1], valid_laps: 3 } });
  await act(async () => { if (order === 'files-first') file.resolve(resolvedFiles); else status.resolve(resolvedStatus); });
  expect(view.result.current.selectedFile).toBe('A.ibt'); expect(view.result.current.initialLoading).toBe(true);
  metadata = false;
  await act(async () => { if (order === 'files-first') status.resolve(resolvedStatus); else file.resolve(resolvedFiles); });
  await waitFor(() => expect(view.result.current.initialLoading).toBe(false));
  expect(posts('/api/analyze')).toHaveLength(1); expect(view.result.current.analysis.file.name).toBe('A.ibt'); view.unmount();
});

test.each([false, true])('old initialization finally cannot finish a newer pending attempt, error=%s', async fail => {
  const original = global.fetch.getMockImplementation(), old = deferred(), current = deferred(); let calls = 0;
  global.fetch.mockImplementation((url, options) => url.endsWith('/api/status') ? (++calls === 1 ? old.promise : current.promise) : original(url, options));
  const view = renderHook(() => useAnalysisWorkspace()); await waitFor(() => expect(calls).toBe(1));
  act(() => view.result.current.retryInitialization()); await waitFor(() => expect(calls).toBe(2));
  act(() => view.result.current.setError('newer attempt'));
  await act(async () => { if (fail) old.reject(new Error('obsolete initialization')); else old.resolve(response({ telemetry: null })); });
  expect(view.result.current.initialLoading).toBe(true); expect(view.result.current.error).toBe('newer attempt'); expect(posts('/api/analyze')).toHaveLength(0);
  await act(async () => current.resolve(response({ telemetry: null })));
  await waitFor(() => expect(view.result.current.initialLoading).toBe(false)); expect(view.result.current.analysis.file.name).toBe('A.ibt'); view.unmount();
});

// Synthetic index scheduler lifecycle controls; recorded fixture values stay unchanged.
async function beginIndex({ state = 'IDLE', pendingCount = 0, holdAnalysis = false, failFirstPoll = false } = {}) {
  jest.useFakeTimers();
  const original = global.fetch.getMockImplementation(), reference = deferred(), analyzed = deferred();
  let lists = 0, references = 0, metadata = { files: fileRows().slice(1), index_status: state, pending_count: pendingCount };
  global.fetch.mockImplementation((url, options) => {
    if (url.includes('/api/files')) {
      lists += 1;
      if (lists === 1) return Promise.resolve(response({ files: [], index_status: 'SCANNING', pending_count: 1 }));
      if (lists === 2 && failFirstPoll) return Promise.reject(new Error('temporary index failure'));
      return Promise.resolve(response(metadata));
    }
    if (url.includes('/api/external-references') && url.includes('filename=B.ibt') && ++references === 1) return reference.promise;
    if (url.endsWith('/api/analyze') && JSON.parse(options.body).filename === 'B.ibt' && holdAnalysis) {
      holdAnalysis = false; return analyzed.promise;
    }
    return original(url, options);
  });
  const view = await ready();
  expect(view.result.current.selectedFile).toBe('');
  await act(async () => { jest.advanceTimersByTime(2000); });
  return { view, reference, analyzed, lists: () => lists, referenceCalls: () => references,
    metadata: value => { metadata = value; } };
}

test.each([['IDLE', 0], ['SCANNING', 4], ['SCANNING', 1]])('current index %s/pending%s turnover completes one adopted-file analysis without overlap', async (state, pendingCount) => {
  const index = await beginIndex({ state, pendingCount });
  expect(index.referenceCalls()).toBe(1); expect(index.view.result.current.selectedFile).toBe('B.ibt');
  expect(index.view.result.current.fileIndex).toMatchObject({ index_status: state, pending_count: pendingCount });
  await act(async () => { jest.advanceTimersByTime(6000); });
  expect(index.lists()).toBe(2); expect(posts('/api/analyze')).toHaveLength(0);
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: [] })));
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['B.ibt']);
  expect(index.view.result.current.analysis.file.name).toBe('B.ibt'); expect(index.view.result.current.loading).toBe(false);
  await act(async () => { jest.advanceTimersByTime(10000); });
  expect(posts('/api/analyze')).toHaveLength(1); index.view.unmount();
});

test('current index analysis survives its own final metadata changing to IDLE', async () => {
  const index = await beginIndex({ state: 'SCANNING', pendingCount: 1, holdAnalysis: true });
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: [] })));
  expect(posts('/api/analyze')).toHaveLength(1); expect(index.view.result.current.loading).toBe(true);
  index.metadata({ files: fileRows().slice(1), index_status: 'IDLE', pending_count: 0 });
  await act(async () => index.analyzed.resolve(response(payload('B.ibt'))));
  expect(index.view.result.current.analysis.file.name).toBe('B.ibt'); expect(index.view.result.current.loading).toBe(false);
  await act(async () => { jest.advanceTimersByTime(10000); });
  expect(posts('/api/analyze')).toHaveLength(1); index.view.unmount();
});

test('index feedback ABA still revokes held references after scheduling reaches IDLE', async () => {
  const index = await beginIndex();
  act(() => { index.view.result.current.setUserFeedback('changed'); index.view.result.current.setUserFeedback(''); });
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: ['obsolete.csv'] })));
  expect(posts('/api/analyze')).toHaveLength(0); expect(index.view.result.current.analysis).toBeNull();
  await act(async () => index.view.result.current.runAnalysis());
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['B.ibt']);
  expect(index.view.result.current.analysis.file.name).toBe('B.ibt'); index.view.unmount();
});

test('index held references cannot replace a current manually chosen file', async () => {
  const index = await beginIndex();
  await act(async () => index.view.result.current.handleFileChange('A.ibt'));
  const accepted = index.view.result.current.analysis;
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: ['obsolete.csv'] })));
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['A.ibt']);
  expect(index.view.result.current.selectedFile).toBe('A.ibt'); expect(index.view.result.current.analysis).toBe(accepted); index.view.unmount();
});

test('source signature update supersedes held index references and the fresh SSE analysis recovers', async () => {
  const index = await beginIndex();
  await act(async () => source.onmessage({ data: JSON.stringify({ telemetry: { file_name: 'B.ibt', file_signature: ['B.ibt', 1], valid_laps: 3, analyzable: true } }) }));
  index.metadata({ files: [{ ...fileRows()[1], file_signature: ['B.ibt', 2] }], index_status: 'IDLE', pending_count: 0 });
  await act(async () => source.onmessage({ data: JSON.stringify({ telemetry: { file_name: 'B.ibt', file_signature: ['B.ibt', 2], valid_laps: 3, analyzable: true } }) }));
  expect(index.view.result.current.analysisSnapshot.requestIntent.signature).toEqual(['B.ibt', 2]);
  const accepted = index.view.result.current.analysis;
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: ['obsolete.csv'] })));
  expect(posts('/api/analyze')).toHaveLength(1); expect(posts('/api/analyze')[0].external_reference_files).toEqual([]);
  expect(index.view.result.current.analysis).toBe(accepted); index.view.unmount();
});

test('index unmount still revokes an operation whose timer was already removed', async () => {
  const index = await beginIndex(); index.view.unmount();
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: [] })));
  expect(posts('/api/analyze')).toHaveLength(0);
});

test('new same-file analysis supersedes index references before the analysis handoff', async () => {
  const index = await beginIndex({ state: 'SCANNING', pendingCount: 1 });
  await act(async () => index.view.result.current.runAnalysis());
  const accepted = index.view.result.current.analysis;
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: ['obsolete.csv'] })));
  expect(posts('/api/analyze')).toHaveLength(1); expect(index.view.result.current.analysis).toBe(accepted);
  expect(index.view.result.current.selectedExternalReferences).toEqual([]); index.view.unmount();
});

test('new same-file request also supersedes an index analysis already posted', async () => {
  const index = await beginIndex({ state: 'SCANNING', pendingCount: 1, holdAnalysis: true });
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: [] })));
  expect(posts('/api/analyze')).toHaveLength(1);
  await act(async () => index.view.result.current.runAnalysis());
  const accepted = index.view.result.current.analysis;
  await act(async () => index.analyzed.resolve(response({ ...payload('B.ibt'), obsolete: true })));
  expect(posts('/api/analyze')).toHaveLength(2); expect(index.view.result.current.analysis).toBe(accepted);
  expect(index.view.result.current.analysis.obsolete).toBeUndefined(); index.view.unmount();
});

test('index flight releases after a failed GET and a later current poll completes exactly once', async () => {
  const index = await beginIndex({ failFirstPoll: true });
  expect(index.referenceCalls()).toBe(0); expect(index.view.result.current.selectedFile).toBe('');
  await act(async () => { jest.advanceTimersByTime(2000); });
  expect(index.referenceCalls()).toBe(1); expect(index.view.result.current.selectedFile).toBe('B.ibt');
  await act(async () => index.reference.resolve(response({ files: [], recommended_selection: [] })));
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['B.ibt']);
  expect(index.view.result.current.loading).toBe(false); index.view.unmount();
});

test('replacement refreshes memory and releases loading after the stored classification changes', async () => {
  files[0].memory = { assigned_mode: 'QUALIFYING', session_modes: ['QUALIFYING'] };
  const view = await ready();
  const original = global.fetch.getMockImplementation();
  global.fetch.mockImplementation((url, options) => {
    if (url.endsWith('/api/analyze') && JSON.parse(options.body).replace_existing_mode) {
      files = [{ ...files[0], memory: { assigned_mode: 'ENDURANCE', session_modes: ['ENDURANCE'] } }, files[1]];
    }
    return original(url, options);
  });
  await act(async () => view.result.current.handleSessionModeChange('ENDURANCE'));
  const memoryReads = () => global.fetch.mock.calls.filter(([url]) => url.includes('/memory/sessions')).length;
  const before = memoryReads();
  await act(async () => view.result.current.confirmSessionModeChange());
  expect(view.result.current.selectedAssignedMode).toBe('ENDURANCE');
  expect(view.result.current.loading).toBe(false);
  expect(memoryReads()).toBe(before + 1);
});

test('restored AUTO keeps the chosen target and recalculates the reference on refresh', async () => {
  localStorage.setItem('iracing.desktop.last-session.v1', JSON.stringify({ filename: 'A.ibt', target_lap: 1,
    reference_lap: 2, reference_selection: 'AUTO', reference_filename: 'A.ibt', reference_mode: 'LOCAL',
    external_reference_files: [], target_sample_range: [0, 99], reference_sample_range: [100, 199] }));
  const view = await ready();
  expect(view.result.current.targetLapManual).toBe(true);
  expect(view.result.current.referenceLapManual).toBe(false);
  expect(view.result.current.canStartTrial).toBe(true);
  await act(async () => view.result.current.runAnalysis({ persistMemory: false }));
  expect(posts('/api/workspace/comparison').at(-1)).toMatchObject({ reference_selection: 'AUTO', reference_lap: null });
});

async function recommendedCohort() {
  const view = await ready();
  const original = global.fetch.getMockImplementation();
  const names = ['one.csv', 'two.csv'];
  global.fetch.mockImplementation((url, options) => url.includes('/api/external-references?filename=A.ibt')
    ? response({ files: names.map(name => ({ name, usable: true })), recommended_selection: names })
    : original(url, options));
  await act(async () => view.result.current.refreshExternalReferences());
  return view;
}

test.each([['SINGLE', ['one.csv']], ['AGGREGATE', ['one.csv', 'two.csv']]])('explicit Garage61 apply switches LOCAL to %s', async (mode, names) => {
  const view = await recommendedCohort();
  expect(view.result.current.referenceMode).toBe('LOCAL');
  act(() => names.forEach(name => view.result.current.toggleExternalReference(name)));
  await act(async () => view.result.current.applyExternalReferences());
  expect(posts('/api/analyze').at(-1).external_reference_files).toEqual(names);
  expect(view.result.current.analysisSnapshot.referenceMode).toBe(mode);
  expect(view.result.current.analysisIsCurrent).toBe(true);
});

test('recommendations and their apply action do not cross recordings', async () => {
  const view = await recommendedCohort();
  expect(view.result.current.pendingReferences).toEqual(['one.csv', 'two.csv']);
  act(() => view.result.current.toggleExternalReference('one.csv'));
  const stale = view.result.current.applyExternalReferences;
  await act(async () => view.result.current.handleFileChange('B.ibt'));
  expect(view.result.current.pendingReferences).toBeNull();
  const count = posts('/api/analyze').length;
  await act(async () => stale());
  expect(posts('/api/analyze')).toHaveLength(count);
});

test('a completed collector start for a previous file unlocks without publishing', async () => {
  const view = await ready();
  const original = global.fetch.getMockImplementation(), start = deferred();
  global.fetch.mockImplementation((url, options) => url.endsWith('/collector/start') ? start.promise : original(url, options));
  let pending;
  act(() => { pending = view.result.current.startGarage61Collection(null, true); });
  await act(async () => view.result.current.handleFileChange('B.ibt'));
  await act(async () => { start.resolve(response({ old: true })); await pending; });
  expect(view.result.current.garage61CollectorLoading).toBe(false);
  expect(view.result.current.garage61Collector?.old).toBeUndefined();
});

test('SSE error and replay during reference lookup cannot strand selection on an unanalyzed file', async () => {
  const view = await ready();
  const original = global.fetch.getMockImplementation(), refs = deferred();
  global.fetch.mockImplementation((url, options) => url.includes('/external-references?filename=B.ibt') ? refs.promise : original(url, options));
  const emit = payload => source.onmessage({ data: JSON.stringify(payload) });
  const next = { telemetry: { file_name: 'B.ibt', file_signature: ['B.ibt', 1], valid_laps: 3, analyzable: true } };
  await act(async () => emit(next));
  await act(async () => { emit({ error: 'retry' }); refs.resolve(response({ files: [], recommended_selection: [] })); });
  await act(async () => emit(next));
  expect(view.result.current.selectedFile).toBe('B.ibt');
  expect(view.result.current.analysis.file.name).toBe('B.ibt');
  expect(view.result.current.loading).toBe(false);
  expect(posts('/api/analyze').map(body => body.filename)).toEqual(['A.ibt', 'B.ibt']);
});

test('a duplicate SSE notification before the first reference lookup resolves shares that analysis', async () => {
  const view = await ready();
  const original = global.fetch.getMockImplementation(), refs = deferred();
  const lookup = jest.fn(() => refs.promise);
  global.fetch.mockImplementation((url, options) => url.includes('/external-references?filename=B.ibt') ? lookup() : original(url, options));
  const emit = () => source.onmessage({ data: JSON.stringify({ telemetry: { file_name: 'B.ibt', file_signature: ['B.ibt', 1], valid_laps: 3, analyzable: true } }) });
  await act(async () => emit());
  await act(async () => emit());
  await act(async () => refs.resolve(response({ files: [], recommended_selection: [] })));
  expect(lookup).toHaveBeenCalledTimes(1);
  expect(view.result.current.analysis.file.name).toBe('B.ibt');
  expect(view.result.current.loading).toBe(false);
});

test('a replacement with the same name invalidates a recommendation using the file list size and mtime', async () => {
  files[0] = { ...files[0], file_signature: undefined, size_bytes: 22400000, modified_at: 1798000000 };
  const original = global.fetch.getMockImplementation();
  global.fetch.mockImplementation((url, options) => url.endsWith('/api/status')
    ? response({ telemetry: { file_name: 'A.ibt', file_signature: ['A.ibt', 22400000, 1798000000] } }) : original(url, options));
  const view = await recommendedCohort();
  expect(view.result.current.pendingReferences).toEqual(['one.csv', 'two.csv']);
  files = [{ ...files[0], size_bytes: 25000000, modified_at: 1798000090 }, files[1]];
  await act(async () => source.onmessage({ data: JSON.stringify({ telemetry: {
    file_name: 'A.ibt', file_signature: ['A.ibt', 25000000, 1798000090], valid_laps: 3, analyzable: true,
  } }) }));
  expect(view.result.current.pendingReferences).toBeNull();
  expect(view.result.current.loading).toBe(false);
});
