import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '../components/ui/button';
import { NativeSelect, NativeSelectOption } from '../components/ui/native-select';
import { Field, FieldGroup, FieldLabel } from '../components/ui/field';
import { Badge } from '../components/ui/badge';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { data, labRequest, lapTime, analysisOptions, measurableLap, workspaceRequestIntent, sessionOwner } from './sessionData';
import { fileLapLabel, fileChoiceLabel, fileBestLap, lapCounts, lapReason, lapStatus, isBestLap, lapIsComplete, sessionTypeLabel, sessionTypeTone } from './labPreferences';
import ConnectionControls from './ConnectionControls';
import { requestJson } from '../analysis/analysisClient';
import { AnalysisProgressBar, useAnalysisProgress } from './AnalysisProgress';
import { retainPrimary, selectPrimary } from '../analysis/externalReferenceSelection';
import { useGarage61Collection } from './useGarage61Collection';
import { isSelectableRecording } from '../lib/recordingFiles';
import RecordingUnavailableDialog from '../components/RecordingUnavailableDialog';
import Garage61WebImport from './Garage61WebImport';
import { lapChoice, parseLapChoice, pickerLapChoice, comparisonSegment, selectionProvenance, selectorSupports, requireSelectorBasis } from '../analysis/analysisShared';

// The server returns codes; the driver reads a sentence.
const REFERENCE_REASONS = {
  NO_TARGET_LAP: '비교할 내 랩이 없어 자동 기준을 찾지 못했습니다.',
  NO_COMPATIBLE_PERSONAL_LAP: '같은 차량·트랙·레이아웃에서 유효하게 완주한 랩이 없어 자동 기준이 없습니다.',
};
const referenceReason = reason => REFERENCE_REASONS[reason] || '조건이 맞는 내 기준 랩이 없습니다.';
// A downloaded recording is used like any other, but it is not the driver's own lap.
const importedLabel = item => (item?.imported ? ` · 가져온 기록${item.driver_name ? ` (${item.driver_name})` : ''}` : '');
const selectableSession = session => Boolean(session) && isSelectableRecording(lapCounts(session.laps || []));
const unavailableMessage = '유효 랩 또는 측정 가능한 완주 랩이 없어 선택 목록에서 제외했습니다. 다른 주행 파일을 선택하세요.';

const COLLECTION_TITLES = {
  SKIPPED_COOLDOWN: 'Garage61 재수집 생략',
  CACHED: 'Garage61 저장된 자료 사용',
  SKIPPED_CACHE_SUFFICIENT: 'Garage61 저장된 자료 사용',
  COMPLETE: 'Garage61 수집 완료',
  PARTIAL: 'Garage61 일부 수집',
  CANCELLED: 'Garage61 수집 취소',
  DISABLED: 'Garage61 자동 수집 꺼짐',
  FAILED: 'Garage61 수집 실패',
};

function CollectionStatus({ collection }) {
  const cooldown = collection.phase === 'SKIPPED_COOLDOWN';
  return <Alert className="source-picker-collection" variant={collection.phase === 'FAILED' ? 'destructive' : cooldown ? 'warning' : 'default'}
    role={collection.phase === 'FAILED' ? 'alert' : 'status'} aria-label="Garage61 수집 상태">
    <div className="source-picker-collection-copy">
      <AlertTitle>{COLLECTION_TITLES[collection.phase] || 'Garage61 수집 상태'}{cooldown && <> <Badge variant="outline">SKIPPED_COOLDOWN</Badge></>}</AlertTitle>
      <AlertDescription>{collection.message}{cooldown && <p>다운로드 대기 중이 아닙니다. 받은 자료나 내 기준 랩으로 비교하세요. 다시 확인해도 재수집 제한은 유지됩니다.</p>}</AlertDescription>
    </div>
    <Button size="sm" variant="outline" onClick={collection.retry}>Garage61 다시 확인</Button>
  </Alert>;
}

// Selection setters revoke pending callbacks synchronously, including A-B-A in one event.
function usePickerValue(initial, epoch) {
  const [value, setValue] = useState(initial), latest = useRef(value);
  const set = useCallback(next => {
    const result = typeof next === 'function' ? next(latest.current) : next;
    if (JSON.stringify(result) !== JSON.stringify(latest.current)) epoch.current += 1;
    latest.current = result; setValue(result);
  }, [epoch]);
  return [value, set];
}

export default function SourcePicker({ target, reference, external, onApply, analysisWorkspace }) {
  const selectionEpoch = useRef(0);
  const applyOperation = useRef(null);
  const lmu = analysisWorkspace?.game === 'lmu';
  const [files, setFiles] = useState([]);
  const [file, setFile] = usePickerValue(data.filename || '', selectionEpoch);
  const [session, setSession] = useState(data);
  const [own, setOwn] = usePickerValue(pickerLapChoice(target, data.laps, data.target_sample_range, selectionProvenance(data, 'target')), selectionEpoch);
  const [base, setBase] = usePickerValue(pickerLapChoice(reference, data.reference_laps || data.laps, data.reference_sample_range, selectionProvenance(data, 'reference')), selectionEpoch);
  const [referenceFile, setReferenceFile] = usePickerValue(data.reference_filename || data.filename || '', selectionEpoch);
  const [referenceLaps, setReferenceLaps] = useState(data.reference_laps || []);
  const [referenceBusy, setReferenceBusy] = useState(false);
  const [referenceError, setReferenceError] = useState('');
  const [referenceSelection, setReferenceSelection] = usePickerValue(data.reference_selection || (data.personalReference ? 'AUTO' : 'MANUAL'), selectionEpoch);
  const [personalReference, setPersonalReference] = useState(data.personalReference || null);
  const initialReferenceLookup = useRef(null);
  const loadedFile = useRef(data.filename || null);
  const referenceSource = useRef(data.reference_source);
  const [referenceNotice, setReferenceNotice] = useState('');
  const [personalBusy, setPersonalBusy] = useState(false);
  const [mode, setMode] = usePickerValue(external.length ? 'GARAGE61' : 'LOCAL', selectionEpoch);
  const [refs, setRefs] = useState([]);
  const [selected, setSelected] = usePickerValue(external, selectionEpoch);
  const [busy, setBusy] = useState(Boolean(data.filename));
  const [loadingStage, setLoadingStage] = useState('references');
  const { view: analysisProgress, begin: beginProgress, end: endProgress } = useAnalysisProgress();
  const [error, setError] = useState('');
  const [unavailable, setUnavailable] = useState(null);
  const unavailableFocus = useRef(null);
  const sourceSelect = useRef(null);
  const referenceSelect = useRef(null);
  const [importBusy, setImportBusy] = useState(false);
  const [importNotice, setImportNotice] = useState('');
  const [importError, setImportError] = useState('');
  const fileInput = useRef(null);
  const importTarget = useRef('reference');
  const importController = useRef(null);
  const mounted = useRef(true);
  const contextKey = JSON.stringify([target, reference, external, analysisWorkspace?.game, analysisOptions(analysisWorkspace, file), files.find(row => row.name === file)?.file_signature]);
  const previousContext = useRef(contextKey);
  if (previousContext.current !== contextKey) { selectionEpoch.current += 1; previousContext.current = contextKey; }
  const lockedReferences = useRef(analysisWorkspace?.activeTrial);
  lockedReferences.current = analysisWorkspace?.activeTrial;
  const workspaceRef = useRef(analysisWorkspace);
  workspaceRef.current = analysisWorkspace;
  const [collectedFile, setCollectedFile] = useState(null);
  const refreshedCollection = useRef(null);
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const [refreshingReferences, setRefreshingReferences] = useState(false);
  const collection = useGarage61Collection({ filename: file,
    selectionMode: analysisWorkspace?.garage61Preference?.mode,
    enabled: !lmu && Boolean(analysisWorkspace) && session?.filename === file && session.kind === 'LIVE_LOCAL' && selectableSession(session),
    onCollected: filename => setCollectedFile({ filename }),
  });
  const pauseAutomaticSelection = analysisWorkspace?.pauseAutomaticSelection;
  useEffect(() => pauseAutomaticSelection?.(), [pauseAutomaticSelection]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; selectionEpoch.current += 1; applyOperation.current?.controller.abort(); }; }, []);
  useEffect(() => () => importController.current?.abort(), [lmu]);
  useEffect(() => {
    const operation = applyOperation.current;
    if (operation && !operation.current()) {
      operation.controller.abort(); applyOperation.current = null; setBusy(false);
    }
  }, [contextKey, file, own, base, mode, selected, referenceFile, referenceSelection]);
  useEffect(() => {
    const controller = new AbortController();
    labRequest('files', {}, controller.signal).then(p => {
      setFiles(current => [...(p.files || []).map(row => ({ ...row, ...current.find(item => item.name === row.name) })), ...current.filter(row => !(p.files || []).some(item => item.name === row.name))]);
      if (!data.filename) setFile(current => current || p.files?.find(isSelectableRecording)?.name || '');
    }).catch(e => { if (e.name !== 'AbortError') setError(e.message); });
    return () => controller.abort();
  }, [setFile]);
  useEffect(() => {
    if (!file) { setSession(null); setBusy(false); return; }
    let live = true;
    let progressId = null;
    const controller = new AbortController();
    setBusy(true); setError(''); setReferenceNotice('');
    setLoadingStage(file === data.filename ? 'references' : 'session');
    (async () => {
      const trial = lockedReferences.current;
      if (file !== data.filename) progressId = beginProgress();
      const next = file === data.filename ? data : await labRequest('session', { filename: file, preview: true, progress_id: progressId, ...analysisOptions(workspaceRef.current, file),
        ...(trial ? { reference_mode: trial.reference_mode, external_reference_files: trial.reference_files || [] } : {}) }, controller.signal);
      if (!live) return;
      if (progressId) { endProgress(progressId); progressId = null; }
      const counts = lapCounts(next.laps || []);
      setFiles(current => {
        const previous = current.find(row => row.name === file);
        const row = { ...previous, name: file, ...counts, best_lap_s: fileBestLap(next.laps || []),
          recording_time: next.session?.recording_time || previous?.recording_time };
        return previous ? current.map(item => item.name === file ? row : item) : [...current, row];
      });
      if (!isSelectableRecording(counts)) {
        unavailableFocus.current = sourceSelect.current;
        setUnavailable({ ...counts, name: file });
        setSession(null); setOwn(''); setBase(''); setFile(''); setReferenceFile('');
        setError(unavailableMessage); return;
      }
      setLoadingStage('references');
      let references;
      // This lookup also supplies the initial automatic reference. The lap
      // effect must not queue the same expensive search behind it.
      initialReferenceLookup.current = { session: next, file, lap: Number(next.defaultTarget) };
      // Reuse the parsed recording for the collection check rather than having
      // the status request parse it concurrently with the preview request.
      setSession(next);
      const pinned = trial?.reference_files || external;
      try { requireSelectorBasis(lmu ? 'lmu' : 'iracing', selectionProvenance(next, 'target')); references = await labRequest('references', { filename: file, target_lap: next.defaultTarget, target_sample_range: next.target_sample_range,
        ...(!lmu && pinned.length ? { external_reference_files: pinned } : {}) }, controller.signal); }
      catch (error) {
        if (controller.signal.aborted) return;
        references = { files: [], personalReference: next.personalReference, unavailable: error.message };
      }
      if (!live) return;
      const noToken = references.api_token_configured === false && !trial;
      // Token-free local CSVs are recommended by lap time; collection stays off.
      const available = (references.files || []).filter(r => r.usable !== false && r.compatible !== false);
      const personal = references.personalReference || next.personalReference;
      const changedFile = file !== loadedFile.current;
      loadedFile.current = file;
      if (changedFile) referenceSource.current = null;
      const retained = available.some(row => row.name === external[0])
        ? external.filter(name => available.some(row => row.name === name)) : [];
      const recommended = (references.recommended_selection ?? available.slice(0, 1).map(row => row.name))
        .filter(name => available.some(row => row.name === name));
      const missingExternal = !trial && !changedFile && external.length && !retained.length;
      const nextSelected = trial?.reference_files || (lmu || missingExternal ? [] : retained.length ? retained : recommended);
      setRefs(available); setPersonalReference(personal || null);
      const fallback = changedFile ? !trial && !lmu && !nextSelected.length : missingExternal;
      setReferenceNotice(references.unavailable || (lmu || (noToken && !retained.length) ? '' : !available.length
        ? '이 차량·트랙과 맞는 내려받은 Garage61 기준이 없습니다.'
        : fallback ? '이전에 선택한 Garage61 대표 기준을 사용할 수 없어 조건이 비슷한 내 베스트 랩을 사용합니다. Garage61을 사용하려면 대표 기준을 다시 선택하세요.' : ''));
      if (missingExternal) { setMode('LOCAL'); setSelected([]); }
      if (personal && (changedFile || missingExternal || data.reference_selection !== 'MANUAL') && !trial) {
        setReferenceSelection('AUTO');
        setReferenceFile(personal.filename || next.defaultReferenceFile || file);
        setBase(personal.sample_range ? lapChoice({...personal, lap_number: personal.lap ?? personal.lap_number}) : String(personal.lap ?? personal.lap_number ?? next.defaultReference ?? ''));
      }
      const initialRecommendation = !external.length && !trial && !lmu && nextSelected.length
        && data.reference_selection !== 'MANUAL' && referenceSource.current !== 'LOCAL';
      if (changedFile || initialRecommendation) {
        if (changedFile) {
          setOwn(pickerLapChoice(next.defaultTarget, next.laps, next.target_sample_range, selectionProvenance(next, 'target')));
          if (!personal) setBase(String(next.defaultReference ?? ''));
        }
        setSelected(nextSelected); setMode(nextSelected.length ? 'GARAGE61' : 'LOCAL');
      }
    })().catch(async e => {
      if (!live) return;
      setError(e.message); setSession(null);
      if (e.status === 422) {
        const catalog = await labRequest('files', {}, controller.signal).catch(() => null);
        if (!live || !catalog) return;
        setFiles(catalog.files || []);
        if (!isSelectableRecording(catalog.files?.find(row => row.name === file))) {
          unavailableFocus.current = sourceSelect.current;
          setUnavailable(catalog.files.find(row => row.name === file));
          setFile(''); setReferenceFile(''); setOwn(''); setBase('');
        }
      }
    }).finally(() => { if (progressId) endProgress(progressId); if (live) setBusy(false); });
    return () => { live = false; controller.abort(); if (progressId) endProgress(progressId); };
  }, [file, external, lmu, beginProgress, endProgress, setBase, setFile, setMode, setOwn, setReferenceFile, setReferenceSelection, setSelected]);
  useEffect(() => {
    if (lmu || busy || collectedFile?.filename !== file || refreshedCollection.current === collectedFile) return undefined;
    const controller = new AbortController();
    setRefreshingReferences(true);
    const pinned = lockedReferences.current?.reference_files || selectedRef.current;
    labRequest('references', { filename: file, target_lap: parseLapChoice(own, session?.laps).number, target_sample_range: parseLapChoice(own, session?.laps).range,
      ...(pinned.length ? { external_reference_files: pinned } : {}) }, controller.signal).then(payload => {
      if (controller.signal.aborted) return;
      const noToken = payload.api_token_configured === false && !lockedReferences.current;
      const available = (payload.files || []).filter(row => row.usable !== false && row.compatible !== false);
      refreshedCollection.current = collectedFile;
      setRefs(available);
      const chosen = selectedRef.current;
      const missingPrimary = chosen.length > 0 && !available.some(row => row.name === chosen[0]);
      setReferenceNotice(noToken && !available.length ? '' : !available.length ? '이 차량·트랙과 맞는 내려받은 Garage61 기준이 없습니다.'
        : missingPrimary ? '이전에 선택한 Garage61 대표 기준을 사용할 수 없어 조건이 비슷한 내 베스트 랩을 사용합니다. Garage61을 사용하려면 대표 기준을 다시 선택하세요.' : '');
      // Receiving new data enables the choice without replacing the driver's
      // current comparison or promoting a supporting lap to primary.
      if (!lockedReferences.current) {
        setSelected(missingPrimary ? [] : chosen.filter(name => available.some(row => row.name === name)));
        if (missingPrimary) setMode('LOCAL');
      }
    }).catch(error => { if (!controller.signal.aborted) setReferenceNotice(error.message); })
      .finally(() => { if (!controller.signal.aborted) setRefreshingReferences(false); });
    return () => { controller.abort(); setRefreshingReferences(false); };
  }, [collectedFile, file, own, external, lmu, busy, session?.laps, setMode, setSelected]);
  useEffect(() => {
    if (!referenceFile || referenceFile === file) { setReferenceBusy(false); setReferenceError(''); return undefined; }
    const controller = new AbortController();
    setReferenceBusy(true); setReferenceError(''); setReferenceLaps([]);
    labRequest('file-laps', { filename: referenceFile }, controller.signal).then(next => {
      if (controller.signal.aborted) return;
      const available = next.laps || [];
      const counts = lapCounts(available);
      setFiles(current => current.map(row => row.name === referenceFile ? { ...row, ...counts } : row));
      if (!isSelectableRecording(counts)) {
        unavailableFocus.current = referenceSelect.current;
        setUnavailable({ ...counts, name: referenceFile });
        setReferenceLaps([]); setBase(''); setReferenceFile(''); setError(unavailableMessage); return;
      }
      setReferenceLaps(available);
      setBase(current => available.some(l => lapChoice(l) === current && measurableLap(l))
        ? current : lapChoice(available.filter(measurableLap).at(-1)));
    }).catch(e => { if (!controller.signal.aborted) setReferenceError(e.message); })
      .finally(() => { if (!controller.signal.aborted) setReferenceBusy(false); });
    return () => controller.abort();
  }, [file, referenceFile, setBase, setReferenceFile]);
  useEffect(() => {
    if (referenceSelection !== 'AUTO' || !own || !session || session.filename !== file) return undefined;
    if (!selectorSupports(lmu ? 'lmu' : 'iracing', parseLapChoice(own, session.laps).provenance)) return undefined;
    const initial = initialReferenceLookup.current;
    if (initial?.session === session && initial.file === file && initial.lap === parseLapChoice(own, session?.laps).number) return undefined;
    // Once the selection changes, returning to the initial lap needs a fresh
    // lookup rather than retaining the other lap's automatic reference.
    initialReferenceLookup.current = null;
    const controller = new AbortController();
    setPersonalBusy(true);
    labRequest('references', { filename: file, target_lap: parseLapChoice(own, session?.laps).number, target_sample_range: parseLapChoice(own, session?.laps).range }, controller.signal).then(next => {
      if (controller.signal.aborted || !next.personalReference) return;
      setPersonalReference(next.personalReference);
      setReferenceFile(next.personalReference.filename || file);
      setBase(lapChoice({...next.personalReference, lap_number: next.personalReference.lap ?? next.personalReference.lap_number}));
    }).catch(error => { if (!controller.signal.aborted) setReferenceNotice(error.message); })
      .finally(() => { if (!controller.signal.aborted) setPersonalBusy(false); });
    return () => { controller.abort(); setPersonalBusy(false); };
  }, [file, own, referenceSelection, session, lmu, setBase, setReferenceFile]);
  async function applyImportedGarage61(name) {
    // Ask the catalog again with the new lap pinned, so it is listed even
    // when it would not be among the recommended laps.
    const epoch = selectionEpoch.current, owner = sessionOwner();
    requireSelectorBasis(lmu ? 'lmu' : 'iracing', parseLapChoice(own, session?.laps).provenance);
    const pinned = [name, ...selectedRef.current.filter(item => item !== name)];
    const payload = await labRequest('references', { filename: file, target_lap: parseLapChoice(own, session?.laps).number, target_sample_range: parseLapChoice(own, session?.laps).range, external_reference_files: pinned });
    if (!mounted.current || epoch !== selectionEpoch.current || !owner.current()) return;
    const row = (payload.files || []).find(item => item.name === name);
    const available = (payload.files || []).filter(item => item.usable !== false && item.compatible !== false);
    setRefs(available);
    if (!row || row.usable === false || row.compatible === false) {
      setReferenceNotice(row?.usable === false
        ? `가져온 Garage61 랩을 읽지 못했습니다. ${row.validation_error || ''}`.trim()
        : '가져온 Garage61 랩은 지금 주행과 차량·트랙·레이아웃이 달라 비교할 수 없습니다. 같은 조합의 랩을 내려받으세요.');
      return;
    }
    setReferenceNotice('');
    setMode('GARAGE61');
    setSelected(pinned.filter(item => available.some(entry => entry.name === item)));
  }
  function chooseAutomatic() {
    setImportError('');
    setReferenceSelection('AUTO');
    if (personalReference) {
      setReferenceFile(personalReference.filename || file);
      setBase(lapChoice({...personalReference, lap_number: personalReference.lap ?? personalReference.lap_number}));
    }
  }
  function openDuckdb(target) {
    importTarget.current = target;
    fileInput.current?.click();
  }
  async function importDuckdb(event) {
    const selectedFile = event.target.files?.[0];
    event.target.value = '';
    if (!selectedFile) return;
    if (!selectedFile.name.toLowerCase().endsWith('.duckdb')) {
      setImportError('완료된 LMU .duckdb 파일을 선택하세요. 선택한 파일은 적용되지 않았습니다.'); return;
    }
    const destination = importTarget.current;
    const controller = new AbortController();
    importController.current = controller;
    setImportBusy(true); setError(''); setImportError(''); setImportNotice('');
    try {
      const result = await requestJson(`/api/lmu/telemetry/import?filename=${encodeURIComponent(selectedFile.name)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: selectedFile,
        signal: controller.signal, timeoutMs: 600000,
      });
      if (!mounted.current || controller.signal.aborted) return;
      const imported = result.file;
      setFiles(current => [...current.filter(row => row.name !== imported.name), imported]);
      if (!isSelectableRecording(imported)) {
        unavailableFocus.current = destination === 'source' ? sourceSelect.current : referenceSelect.current;
        setUnavailable(imported); setImportError(unavailableMessage); return;
      }
      if (destination === 'source') {
        setFile(imported.name); setReferenceFile(imported.name); setReferenceLaps([]);
      } else {
        setMode('LOCAL'); setReferenceSelection('MANUAL'); setReferenceFile(imported.name); setBase('');
      }
      setImportNotice(`${selectedFile.name} 파일을 가져왔습니다. ${destination === 'source' ? '주행' : '기준'} 랩을 선택하세요.`);
    } catch (error) {
      if (mounted.current && !controller.signal.aborted) {
        const reason = error.status === 404
          ? '실행 중인 분석 서버가 이전 버전입니다. 실행.bat 창을 닫고 다시 실행한 뒤 파일을 다시 선택하세요.'
          : error.message;
        setImportError(`${selectedFile.name} 파일을 가져오지 못해 적용하지 않았습니다. ${reason}`);
      }
    } finally {
      if (mounted.current) setImportBusy(false);
      if (importController.current === controller) importController.current = null;
    }
  }
  async function apply() {
    if (importBusy || importError || !selectableSession(session) || !isSelectableRecording(files.find(row => row.name === file))) return;
    if (applyOperation.current?.current()) return;
    const epoch = selectionEpoch.current, controller = new AbortController();
    const active = sessionOwner();
    const operation = { controller, current: () => mounted.current && selectionEpoch.current === epoch && !controller.signal.aborted && active.current() };
    applyOperation.current = operation;
    setBusy(true); setError('');
    setLoadingStage('comparison');
    const progressId = session.kind === 'LIVE_LOCAL' ? beginProgress() : null;
    try {
      let externalFiles = mode === 'GARAGE61' ? [...selected] : [];
      const ownChoice = parseLapChoice(own, session.laps), baseChoice = parseLapChoice(base, baseLapRows);
      if (ownChoice.number == null || (referenceSelection !== 'AUTO' && baseChoice.ambiguous)) throw new Error('선택한 랩 구간을 확인해 주세요.');
      const targetSegment = Object.keys(ownChoice.provenance || {}).length ? ownChoice.provenance : selectionProvenance(session, 'target');
      const referenceSegment = Object.keys(baseChoice.provenance || {}).length ? baseChoice.provenance : selectionProvenance(session, 'reference');
      requireSelectorBasis(lmu ? 'lmu' : 'iracing', targetSegment, referenceSelection === 'AUTO' ? {} : referenceSegment);
      const body = { filename: file, progress_id: progressId, ...analysisOptions(analysisWorkspace, file), target_lap: ownChoice.number,
        target_sample_range: ownChoice.range, reference_lap: referenceSelection === 'AUTO' ? null : baseChoice.number,
        reference_sample_range: referenceSelection === 'AUTO' ? null : baseChoice.range,
        ...(referenceSelection === 'AUTO' ? {} : { reference_filename: referenceFile || file }), reference_selection: referenceSelection,
        reference_mode: externalFiles.length > 1 ? 'AGGREGATE' : externalFiles.length ? 'SINGLE' : 'LOCAL', external_reference_files: externalFiles, points: 10000 };
      const requestedReferenceFile = files.find(row => row.name === referenceFile);
      const requestedSourceFile = files.find(row => row.name === file);
      const requestIntent = workspaceRequestIntent({ ...session, reference_source: referenceSource.current,
        target_segment: targetSegment, reference_segment: referenceSegment,
        file_signature: requestedSourceFile?.file_signature || requestedSourceFile?.signature || session.file_signature || session.signature || null,
        reference_signature: requestedReferenceFile?.file_signature || requestedReferenceFile?.signature || null }, body, analysisWorkspace);
      const result = session.kind === 'LIVE_LOCAL' ? await labRequest('comparison', body, controller.signal) : null;
      if (!operation.current()) return;
      // Older runtime adapters must not silently collapse a repeated display number.
      const matches = (requested, actual) => !requested || JSON.stringify(requested) === JSON.stringify(actual);
      const repeatedTarget = session.laps.filter(row => row.lap_number === ownChoice.number).length > 1;
      const repeatedReference = referenceSelection !== 'AUTO' && baseLapRows.filter(row => row.lap_number === baseChoice.number).length > 1;
      if ((repeatedTarget && !matches(ownChoice.range, result?.target_sample_range)) ||
        (repeatedReference && !matches(baseChoice.range, result?.reference_sample_range || result?.personalReference?.sample_range))) {
        throw new Error('같은 번호의 랩 구간을 확인할 수 없습니다. 구간을 지원하는 분석을 다시 실행해 주세요.');
      }
      if (result?.referenceFallback) externalFiles = [];
      const resolvedTargetSegment = { ...targetSegment, ...comparisonSegment(result, 'target') };
      const resolvedReferenceSegment = { ...(referenceSelection === 'AUTO' ? {} : referenceSegment), ...comparisonSegment(result, 'reference') };
      requireSelectorBasis(lmu ? 'lmu' : 'iracing', resolvedTargetSegment, resolvedReferenceSegment);
      const resolvedSelection = { filename: file, targetLap: result?.target_lap ?? ownChoice.number,
        targetSegment: resolvedTargetSegment, referenceSegment: resolvedReferenceSegment,
        targetRange: result?.target_sample_range || ownChoice.range,
        referenceLap: result?.reference_lap ?? baseChoice.number,
        referenceRange: result?.reference_sample_range || result?.personalReference?.sample_range || (referenceSelection === 'AUTO' ? null : baseChoice.range),
        referenceFilename: result?.reference_filename || referenceFile || file, requiresExactTarget: repeatedTarget, requiresExactReference: repeatedReference };
      await onApply({ ...session, requestIntent, resolvedSelection, target_sample_range: resolvedSelection.targetRange,
        target_segment: resolvedTargetSegment, reference_segment: resolvedReferenceSegment,
        reference_sample_range: resolvedSelection.referenceRange, reference_filename: resolvedSelection.referenceFilename,
        reference_selection: result?.referenceFallback ? 'AUTO' : referenceSelection,
        reference_source: !result?.referenceFallback && mode === 'LOCAL' && referenceSource.current === 'LOCAL' ? 'LOCAL' : null,
        referenceFallback: result?.referenceFallback, personalReference: result?.personalReference || personalReference,
        reference_file_name: files.find(f => f.name === referenceFile)?.file_name || session.file_name,
        reference_laps: baseLapRows }, own, resolvedSelection.referenceRange ? lapChoice({...resolvedReferenceSegment, lap_number: resolvedSelection.referenceLap, sample_range: resolvedSelection.referenceRange}) : String(resolvedSelection.referenceLap ?? ''), externalFiles, result, operation);
    } catch (e) { if (operation.current() && e.name !== 'AbortError') setError(e.message); }
    finally {
      if (progressId) endProgress(progressId);
      if (operation.current()) setBusy(false);
      if (applyOperation.current === operation) applyOperation.current = null;
    }
  }
  const options = (session?.laps || []).map(lap => ({...lap, choiceValue: lapChoice(lap)}));
  const selectableFiles = files.filter(isSelectableRecording);
  const baseLapRows = referenceFile && referenceFile !== file ? referenceLaps : session?.laps || [];
  const baseOptions = baseLapRows.map(lap => ({...lap, choiceValue: lapChoice(lap)}));
  const ownLap = options.find(l => l.choiceValue === own && (measurableLap(l) || l.lap_number === session.defaultTarget));
  const best = options.find(l => isBestLap(l, options));
  const allowed = lap => (measurableLap(lap) || lap.lap_number === session.defaultTarget) && (session.kind === 'LIVE_LOCAL' || Boolean(session.comparisons?.[lap.lap_number]));
  const label = lap => `${lap.lap_number}랩 · ${lapTime(lap.lap_time_s)} · ${lapStatus(lap)}${lap.otherSegment?' · 같은 번호의 다른 구간':''}${isBestLap(lap, options) ? ' · ★ 베스트' : ''}${lap.invalid_reason ? ` · ${lapReason(lap.invalid_reason)}` : ''}`;
  const lapClass = lap => `${sessionTypeTone(session)}-lap-option${(!allowed(lap) || !lapIsComplete(lap)) ? ' lap-option-faint' : ''}${isBestLap(lap, options) ? ' best-lap-option' : ''}`;
  const loadingLabel = loadingStage === 'references' ? '비교 기준 불러오는 중'
    : loadingStage === 'session' ? '주행 파일 읽는 중' : '선택한 랩 비교 중';
  const progressView = busy ? (loadingStage !== 'references' && analysisProgress ? analysisProgress : {
    percent: null, label: loadingLabel, waitLabel: '처리 중',
    description: loadingStage === 'references'
      ? (lmu ? '같은 차량·코스의 기준 랩을 확인하고 있습니다.' : '내려받은 기준의 차량·코스와 파일 상태를 확인하고 있습니다.')
      : undefined,
  }) : (personalBusy || referenceBusy || refreshingReferences ? { percent: null,
    label: refreshingReferences ? '새 Garage61 기준 확인 중' : '내 기준 랩 확인 중', waitLabel: '처리 중' } : null);
  const collectionView = ['STARTING', 'WAITING', 'COLLECTING'].includes(collection.phase) ? {
    percent: collection.phase === 'COLLECTING' && Number.isFinite(collection.job?.progress) ? collection.job.progress * 100 : null,
    label: collection.phase === 'COLLECTING' ? 'Garage61 자료 수집 중' : collection.phase === 'WAITING' ? 'Garage61 다운로드 대기 중' : 'Garage61 다운로드 확인 중',
    ariaLabel: 'Garage61 수집 예상 진행률', waitLabel: '처리 중', description: collection.message,
  } : null;
  return <div className="source-picker">{lmu && <input ref={fileInput} type="file" accept=".duckdb" aria-label="열 DuckDB 파일" hidden onChange={importDuckdb} />}
    <AnalysisProgressBar view={progressView} />
    <AnalysisProgressBar view={collectionView} />
    {collection.message && collection.phase !== 'SKIPPED_NO_TOKEN' && !collectionView && <CollectionStatus collection={collection} />}
    <div className="source-picker-columns">
    <div className="source-picker-own">
    <FieldGroup>
    <Field><FieldLabel htmlFor="source-file">주행 파일 · {lmu ? 'LMU DuckDB' : 'IBT'}</FieldLabel><NativeSelect ref={sourceSelect} id="source-file" disabled={importBusy} value={file} onChange={e => { setImportError(''); setFile(e.target.value); setReferenceFile(e.target.value); setReferenceLaps([]); }}>
      {!file && <NativeSelectOption value="">{lmu ? 'LMU 파일을 선택하세요' : 'IBT 파일을 선택하세요'}</NativeSelectOption>}
      {data.filename && selectableSession(data) && !files.some(f => f.name === data.filename) && <NativeSelectOption value={data.filename} title={data.file_name || data.filename}>{fileChoiceLabel({ ...data.session, ...lapCounts(data.laps), name: data.filename, file_name: data.file_name, best_lap_s: fileBestLap(data.laps) })}</NativeSelectOption>}
      {selectableFiles.map(f => <NativeSelectOption key={f.name} value={f.name} title={f.display_name || f.file_name || f.name} className={`${sessionTypeTone(f)}-file-option`}>{fileChoiceLabel(f)}</NativeSelectOption>)}
    </NativeSelect>{lmu && <Button variant="outline" disabled={importBusy || busy || Boolean(analysisWorkspace?.activeTrial)} onClick={() => openDuckdb('source')}>DuckDB 파일 열기…</Button>}<div className="source-lap-summary" data-testid="source-lap-summary">{busy ? '랩 상태 확인 중…' : session && <><Badge variant="secondary">{fileLapLabel(lapCounts(options))}</Badge><Badge variant="outline" className={`session-badge session-${sessionTypeTone(session)}`}>{sessionTypeLabel(session)}</Badge><span>완주 {lapCounts(options).complete_laps}랩</span>{best && <Badge variant="outline" className="best-lap">★ 베스트 {best.lap_number}랩 · {lapTime(best.lap_time_s)}</Badge>}</>}</div></Field>
    <Field><FieldLabel htmlFor="target-lap">내 주행</FieldLabel><NativeSelect id="target-lap" className={isBestLap(ownLap, options) ? 'best-lap-select' : ''} value={own} disabled={importBusy || busy} onChange={e => setOwn(e.target.value)}>{options.map((l, index) => <NativeSelectOption key={`${l.lap_number}-${l.status}-${index}`} value={l.choiceValue} disabled={!allowed(l)} className={lapClass(l)}>{label(l)}</NativeSelectOption>)}</NativeSelect><p>{ownLap ? `${lapStatus(ownLap)} 랩${!lapIsComplete(ownLap) ? ' · 완주 랩이 아니며 관측된 정상 구간만 비교합니다.' : ownLap.measurement_eligible ? ' · 기록된 측정값을 비교하며 게임 유효성은 확인 필요입니다.' : ownLap.status !== 'VALID' ? ' · 관측된 정상 구간만 비교합니다.' : ''}` : '비교할 수 있는 랩을 선택하세요.'} · 연한 표시는 완주 유효 랩이 아니거나 비교 자료가 없는 랩입니다.</p></Field>
    </FieldGroup>
    <details className="source-picker-help"><summary>비교 기준 안내</summary>
      <p>{lmu ? '같은 차량·트랙·레이아웃의 가장 빠른 기록을 다른 파일까지 찾아 사용합니다. 비 여부만 크게 구분하고 온도·타이어 차이는 제한하지 않습니다. 강수 정보가 없으면 건조·젖음 정보로 구분하며 날씨 미상 기록도 허용합니다.' : '같은 차량·트랙·레이아웃에서 조건이 비슷한 가장 빠른 기록을 다른 파일까지 찾아 사용합니다. 젖은 노면과 마른 노면은 섞지 않습니다.'}</p>
      <p>{lmu ? '기록된 랩타임으로 비교합니다. 파일에 별도의 유효·무효 판정값은 없어 게임 판정은 확인 필요로 표시합니다. 날씨·타이어 조건은 확인 필요이며 셋업 효과로 단정하지 않습니다.' : 'IBT 파일을 바꾸거나 Garage61 기준을 선택하면 지도·구간 수치가 함께 바뀝니다. 전문가 보기에서는 같은 트랙의 다른 IBT 랩도 겹칠 수 있습니다.'}</p>
      {lmu && <p>다운로드한 .duckdb도 열 수 있습니다. 파일 선택 창에서 고르면 앱에 복사본을 보관합니다. 원본은 그대로 남습니다.</p>}
    </details>
    {analysisWorkspace && !lmu && <ConnectionControls workspace={analysisWorkspace} />}
    </div>
    <FieldGroup className="source-picker-reference">
    <Field><FieldLabel htmlFor="reference-mode">기준 종류</FieldLabel><NativeSelect id="reference-mode" value={mode} onChange={e => { referenceSource.current = e.target.value === 'LOCAL' ? 'LOCAL' : null; setMode(e.target.value); if (e.target.value === 'LOCAL') chooseAutomatic(); }} disabled={importBusy || busy || Boolean(analysisWorkspace?.activeTrial)}><NativeSelectOption value="LOCAL">내 기준 랩</NativeSelectOption>{(collection.phase !== 'SKIPPED_NO_TOKEN' || refs.length > 0) && <NativeSelectOption disabled={lmu || !refs.length} value="GARAGE61">Garage61 · 내려받은 기준</NativeSelectOption>}</NativeSelect></Field>
    {mode === 'LOCAL' && <Field><FieldLabel htmlFor="reference-selection">기준 선택 방식</FieldLabel><NativeSelect id="reference-selection" value={referenceSelection} disabled={importBusy || busy || Boolean(analysisWorkspace?.activeTrial)} onChange={e => { if (e.target.value === 'AUTO') chooseAutomatic(); else setReferenceSelection('MANUAL'); }}><NativeSelectOption value="AUTO">{lmu ? '비슷한 조건의 가장 빠른 랩 · 자동 (가져온 기록 포함)' : '비슷한 조건의 내 베스트 랩 · 자동'}</NativeSelectOption><NativeSelectOption value="MANUAL">파일·랩 직접 선택</NativeSelectOption></NativeSelect>{referenceSelection === 'AUTO' && personalReference && <p role="status">{personalReference.filename ? `자동 기준: ${personalReference.file_name || files.find(f => f.name === personalReference.filename)?.file_name || personalReference.filename} · ${personalReference.lap ?? personalReference.lap_number}랩 · ${lapTime(personalReference.lap_time_s)}${importedLabel(personalReference)}` : referenceReason(personalReference.reason)}{personalReference.filename === file && String(personalReference.lap ?? personalReference.lap_number) === own ? ' · 선택한 내 주행이 베스트 랩입니다.' : ''}</p>}</Field>}
    {mode === 'LOCAL' && <Field><FieldLabel htmlFor="lmu-reference-file">기준 주행 파일 · {lmu ? 'LMU' : 'IBT'}</FieldLabel><NativeSelect ref={referenceSelect} id="lmu-reference-file" value={referenceFile || file} onChange={e => { setImportError(''); setReferenceSelection('MANUAL'); setReferenceFile(e.target.value); }} disabled={importBusy || busy || referenceSelection === 'AUTO' || Boolean(analysisWorkspace?.activeTrial)}>{referenceFile && !files.some(f => f.name === referenceFile) && (referenceFile === file ? selectableSession(session) : !referenceLaps.length || isSelectableRecording(lapCounts(referenceLaps))) && <NativeSelectOption value={referenceFile} title={referenceFile}>{fileChoiceLabel({ name: referenceFile })}</NativeSelectOption>}{selectableFiles.map(f => <NativeSelectOption key={f.name} value={f.name}>{fileChoiceLabel(f)}{f.name === file ? ' · 같은 파일' : ''}{importedLabel(f)}</NativeSelectOption>)}</NativeSelect>{lmu && <Button variant="outline" disabled={importBusy || busy || Boolean(analysisWorkspace?.activeTrial)} onClick={() => openDuckdb('reference')}>기준 DuckDB 파일 열기…</Button>}<p>같은 차량·트랙·레이아웃의 다른 기록도 기준으로 선택할 수 있습니다.</p></Field>}
    {mode === 'LOCAL' ? <Field><FieldLabel htmlFor="reference-lap">비교 기준</FieldLabel><NativeSelect id="reference-lap" className={isBestLap(baseOptions.find(l => l.choiceValue === base), baseOptions) ? 'best-lap-select' : ''} value={base} onChange={e => { setReferenceSelection('MANUAL'); setBase(e.target.value); }} disabled={importBusy || busy || referenceBusy || referenceSelection === 'AUTO' || Boolean(analysisWorkspace?.activeTrial)}>{baseOptions.map((l, index) => <NativeSelectOption key={`${l.lap_number}-${l.status}-${index}`} value={l.choiceValue} disabled={l.otherSegment || !measurableLap(l)} className={!measurableLap(l) ? 'lap-option-faint' : undefined}>{label(l)}</NativeSelectOption>)}</NativeSelect>{referenceBusy && <p role="status">기준 파일의 랩 확인 중…</p>}</Field> : <>
      <Field><FieldLabel htmlFor="reference-files">Garage61 기준 · Ctrl 키로 여러 랩 선택</FieldLabel><select id="reference-files" multiple size={5} value={selected} onChange={e => { const next = [...e.target.selectedOptions].map(o => o.value); setSelected(current => retainPrimary(current, next)); }} disabled={importBusy || busy || Boolean(analysisWorkspace?.activeTrial)}>{refs.map(r => <option key={r.name} value={r.name}>{r.driver_name || '드라이버'} · {lapTime(r.lap_time_s)} · {r.car_name}</option>)}</select><p>선택 {selected.length}개 · 대표 한 랩과 비교하고, 나머지는 구간별 손실을 확인하는 보조 기록으로 사용합니다.</p>{!busy && !error && !referenceNotice && !refs.length && <p>이 차량·트랙과 맞는 내려받은 기준이 없습니다.</p>}</Field>
      <Field><FieldLabel htmlFor="primary-reference">Garage61 대표 기준</FieldLabel><NativeSelect id="primary-reference" value={selected[0] || ''} onChange={e => setSelected(current => selectPrimary(current, e.target.value))} disabled={importBusy || busy || !selected.length || Boolean(analysisWorkspace?.activeTrial)}>
        {!selected.length && <NativeSelectOption value="">비교할 기록을 선택하세요</NativeSelectOption>}
        {selected.map(name => { const row = refs.find(item => item.name === name); return <NativeSelectOption key={name} value={name}>{row?.driver_name || name} · {lapTime(row?.lap_time_s)}</NativeSelectOption>; })}
      </NativeSelect><p>속도·페달·조향·라인·시간차를 이 실제 랩으로 통일합니다. 새 기록이 수집돼도 선택한 기준을 유지합니다.</p></Field>
    </>}
    {!lmu && <Garage61WebImport carName={session?.session?.car_name} trackName={[session?.session?.track_name, session?.session?.track_config].filter(Boolean).join(' ')}
      disabled={importBusy || busy || !session || Boolean(analysisWorkspace?.activeTrial)} onImported={applyImportedGarage61} />}
  </FieldGroup>
    </div>
    {referenceSelection === 'AUTO' && personalReference?.conditions?.warnings?.includes('SURFACE_CONDITION_UNKNOWN') && <p role="status">{lmu ? '날씨 정보가 없는 기록도 다른 파일까지 찾아 비교 기준으로 사용합니다. 강수·노면 조건은 확인 필요입니다.' : '노면 상태를 확인할 수 없어 같은 파일에서만 자동 기준을 선택했습니다.'}</p>}
    {importBusy && <p role="status">DuckDB 파일을 가져오는 중…</p>}
    {importNotice && <p role="status">{importNotice}</p>}
    {importError && <p role="alert" className="loss">{importError}</p>}
    {error && <p role="alert" className="loss">{error}</p>}
    {referenceError && <p role="alert">{referenceError}</p>}
    {referenceNotice && <p role="status">{referenceNotice}</p>}
    <Button disabled={importBusy || Boolean(importError) || busy || referenceBusy || personalBusy || Boolean(referenceError) || !selectableSession(session) || !own || (mode === 'LOCAL' && !baseOptions.some(l => l.choiceValue === base && measurableLap(l))) || (mode === 'GARAGE61' && !selected.length)} onClick={apply}>{busy ? `${loadingLabel}…` : '선택한 랩 비교하기'}</Button>
    <RecordingUnavailableDialog recording={unavailable} onClose={() => setUnavailable(null)} returnFocusRef={unavailableFocus} />
  </div>;
}
