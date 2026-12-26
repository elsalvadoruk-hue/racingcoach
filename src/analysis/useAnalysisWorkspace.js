import { useHoverHelpSetting } from "../components/HelpGuide";
import { useTrialWorkflow } from "../components/TrialWorkflow";
import { useRef, useState, useCallback, useEffect, useMemo } from "react";
import { lapsInRange } from "../components/LapRangeFilter";
import { requestJson } from './analysisClient';
import { analysisContextKey, canonicalAnalysisIntent, canonicalSource, parseLapChoice, lapChoice, sampleRange, segmentProvenance, comparisonSegment, selectionProvenance, selectorSupports, requireSelectorBasis, assignedModeForFile, comparisonContext, formatSetupOriginal, formatSetupTarget, formatSigned, hasSetupNumericValue, initialModeForFile, sameVehicleAndTrack, storedModesForFile } from './analysisShared';
import { useWorkspaceInitialization } from './useWorkspaceInitialization';
import { useTelemetryEvents } from './useTelemetryEvents';
import { useCollectorPolling } from './useCollectorPolling';
import { useGarage61Preference } from './useGarage61Preference';
import { useAnalysisProgress } from '../desktop/AnalysisProgress';
import { LAST_SESSION_KEY, readDesktopReferenceSource } from './desktopSelection';
import { isSelectableRecording } from '../lib/recordingFiles';

// /api/files normally returns size and mtime rather than the SSE signature.
const recordingStamp = file => JSON.stringify(file?.file_signature || file?.signature ||
  (file ? [file.size_bytes, file.modified_at] : null));

export function useAnalysisWorkspace() {
  const game = 'iracing';
  const ownerEpochRef = useRef(0);
  const currentGameRef = useRef(game);
  if (currentGameRef.current !== game) { currentGameRef.current = game; ownerEpochRef.current += 1; }
  const intentRef = useRef(null);
  const promptRef = useRef(null);
  const workspaceMounted = useRef(true);
  useEffect(() => { workspaceMounted.current = true; return () => { workspaceMounted.current = false; }; }, []);

  const [hoverHelpEnabled, toggleHoverHelp] = useHoverHelpSetting();
  const workflow = useTrialWorkflow();
  const { activeTrial, history: trialHistory, readDraft, saveDraft, patchTrial, startTrial, completeTrial, savePreferences } = workflow;
  const bootDraft = useRef(readDraft(workflow.preferences.selectedFile));
  const [activeTab, setActiveTab] = useState('summary');
  const [requestedCorner, setRequestedCorner] = useState(null);
  const [controlsExpanded, setControlsExpanded] = useState(false);
  const selectTab = useCallback((tab) => {
    setActiveTab(tab);
    window.requestAnimationFrame(() => document.getElementById('coach-content')?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
  }, []);
  const [feedbackPhase, setFeedbackPhase] = useState(bootDraft.current.feedbackPhase || '');
  const [feedbackSpeed, setFeedbackSpeed] = useState(bootDraft.current.feedbackSpeed || '');
  const [feedbackSymptom, setFeedbackSymptom] = useState(bootDraft.current.feedbackSymptom || '');
  const [setupMode, setSetupMode] = useState(bootDraft.current.setupMode || 'EXPLORE');
  const [goal, setGoal] = useState(activeTrial?.goal || workflow.preferences.goal || 'COMFORT');
  const [referenceMode, setReferenceMode] = useState(activeTrial?.reference_mode || bootDraft.current.referenceMode || 'AGGREGATE');
  const [sessionMode, setSessionMode] = useState('BASELINE_3LAP');
  const [pitRule, setPitRule] = useState('NOT_APPLICABLE');
  const [status, setStatus] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  // Laps picked by lap time for the per-lap statistics (time use, corner consistency); a new file starts with all.
  const [lapRange, setLapRange] = useState(null);
  const analysedFileName = analysis?.file?.name;
  useEffect(() => { setLapRange(null); }, [analysedFileName]);
  const pickedLaps = useMemo(() => lapsInRange(analysis?.laps || [], lapRange), [analysis, lapRange]);
  const [files, setFiles] = useState([]);
  const [selectedFile, setSelectedFileState] = useState('');
  const [targetLap, setTargetLap] = useState('');
  const [referenceLap, setReferenceLap] = useState('');
  const [targetLapManual, setTargetLapManual] = useState(false);
  const [referenceLapManual, setReferenceLapManual] = useState(false);
  const [userFeedback, setUserFeedback] = useState(bootDraft.current.userFeedback || '');
  const [loading, setLoading] = useState(false);
  const [initialLoading, setInitialLoading] = useState(true);
  const [initializationAttempt, setInitializationAttempt] = useState(0);
  const retryInitialization = useCallback(() => {
    setError(''); setInitialLoading(true); setInitializationAttempt(value => value + 1);
  }, []);
  const { view: analysisProgress, begin: beginProgress, end: endProgress } = useAnalysisProgress();
  const [error, setError] = useState('');
  const [memoryStatus, setMemoryStatus] = useState(null);
  const [memorySessions, setMemorySessions] = useState([]);
  const [externalReferenceStatus, setExternalReferenceStatus] = useState(null);
  const [externalReferences, setExternalReferences] = useState([]);
  const [selectedExternalReferences, setSelectedExternalReferences] = useState(activeTrial?.reference_files || bootDraft.current.referenceFiles || []);
  const selectedExternalRef = useRef(selectedExternalReferences);
  selectedExternalRef.current = selectedExternalReferences;
  const [garage61Collector, setGarage61Collector] = useState(null);
  const [garage61CollectorLoading, setGarage61CollectorLoading] = useState(false);
  const [garage61ApiStatus, setGarage61ApiStatus] = useState(null);
  const [modeChangePrompt, setModeChangePrompt] = useState(null);
  const [fileIndex, setFileIndex] = useState(null);
  const [pendingReferences, setPendingReferences] = useState(null);
  const [newFileNotice, setNewFileNotice] = useState('');
  const [detail, setDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [analysisSnapshot, setAnalysisSnapshot] = useState(null);
  const analysisSnapshotRef = useRef(analysisSnapshot);
  analysisSnapshotRef.current = analysisSnapshot;
  const signatureRef = useRef(null);
  const waitingFileRef = useRef('');
  const filesRef = useRef([]);
  const selectedFileRef = useRef('');
  const selectedIdentityRef = useRef('');
  const setSelectedFile = useCallback(filename => {
    if (selectedIdentityRef.current !== filename) {
      ownerEpochRef.current += 1; promptRef.current = null; intentRef.current = null; setModeChangePrompt(null);
      waitingFileRef.current = '';
      setPendingReferences(null);
      setExternalReferences([]);
      setExternalReferenceStatus(null);
      selectedIdentityRef.current = filename;
    }
    selectedFileRef.current = filename; setSelectedFileState(filename);
  }, []);
  const captureOwner = useCallback(() => {
    const epoch = ownerEpochRef.current, selected = selectedFileRef.current, selectedGame = currentGameRef.current;
    return () => workspaceMounted.current && epoch === ownerEpochRef.current && selected === selectedFileRef.current && selectedGame === currentGameRef.current;
  }, []);
  const ownedSetter = setter => value => {
    ownerEpochRef.current += 1; promptRef.current = null; setModeChangePrompt(null);
    analysisRequestRef.current.controller?.abort(); detailRequestRef.current.controller?.abort();
    setLoading(false); setDetailLoading(false); setter(value);
  };
  const collectorHandledJobRef = useRef('');
  const collectorAutoContextRef = useRef('');
  const collectorTerminalRetryRef = useRef({ jobId: '', attempts: 0 });
  const runAnalysisRef = useRef(null);
  const analysisRequestRef = useRef({ id: 0, controller: null });
  const detailRequestRef = useRef({ id: 0, controller: null });
  const activeTrialRef = useRef(activeTrial);
  activeTrialRef.current = activeTrial;
  const restoredFileRef = useRef(workflow.preferences.selectedFile || activeTrial?.baseline_file || '');
  const draftFileRef = useRef(restoredFileRef.current);
  const referenceModeRef = useRef(referenceMode);
  referenceModeRef.current = referenceMode;

  const restoreFileDraft = useCallback((filename) => {
    const draft = readDraft(filename);
    draftFileRef.current = filename;
    setFeedbackPhase(draft.feedbackPhase || ''); setFeedbackSpeed(draft.feedbackSpeed || '');
    setFeedbackSymptom(draft.feedbackSymptom || ''); setUserFeedback(draft.userFeedback || '');
    setSetupMode(draft.setupMode || 'EXPLORE');
    setReferenceMode(activeTrialRef.current?.reference_mode || draft.referenceMode || 'AGGREGATE');
    setSelectedExternalReferences(activeTrialRef.current?.reference_files || draft.referenceFiles || []);
  }, [readDraft]);

  useEffect(() => {
    if (!selectedFile || draftFileRef.current !== selectedFile) return;
    saveDraft(selectedFile, { feedbackPhase, feedbackSpeed, feedbackSymptom, setupMode, userFeedback, referenceMode, referenceFiles: selectedExternalReferences });
    savePreferences({ selectedFile, goal });
  }, [feedbackPhase, feedbackSpeed, feedbackSymptom, goal, referenceMode, saveDraft, savePreferences, selectedExternalReferences, selectedFile, setupMode, userFeedback]);

  const navigateToSection = useCallback((id, cornerId = null) => {
    if (id === 'corner-inputs' && cornerId !== null && cornerId !== undefined) setRequestedCorner(typeof cornerId === 'object' ? cornerId : { id: cornerId });
    const tab = ({ priorities: 'compare', comparison: 'compare', 'lap-detail': 'compare', 'external-reference': 'compare',
      'corner-inputs': 'compare', decision: 'setup', 'setup-decision': 'setup', 'ab-manager': 'setup', briefing: 'setup',
      personalization: 'history', settings: 'settings', summary: 'summary', 'user-guide': 'guide', 'closed-loop-coach': 'summary', 'live-coach': 'live', 'voice-review': 'summary' })[id] || 'summary';
    setActiveTab(tab);
    window.dispatchEvent(new CustomEvent('coach-reveal-section', { detail: id }));
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
      document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }));
  }, []);

  useEffect(() => {
    const navigate = (event) => navigateToSection(event.detail);
    window.addEventListener('coach-navigate', navigate);
    return () => window.removeEventListener('coach-navigate', navigate);
  }, [navigateToSection]);

  useEffect(() => () => { analysisRequestRef.current.controller?.abort(); detailRequestRef.current.controller?.abort(); }, []);

  useEffect(() => {
    selectedFileRef.current = selectedFile;
  }, [selectedFile]);

  useEffect(() => {
    if (sessionMode === 'ENDURANCE') {
      if (pitRule === 'NOT_APPLICABLE') setPitRule('CONCURRENT');
    } else {
      setPitRule('NOT_APPLICABLE');
    }
  }, [pitRule, sessionMode]);

  const filesRequestRef = useRef(0);
  const statusRequestRef = useRef(0);
  const loadFiles = useCallback(async ({ current = null, signal, adopt } = {}) => {
    const owner = current || captureOwner(), ticket = ++filesRequestRef.current;
    const payload = await requestJson('/api/files?limit=100', { signal });
    const nextFiles = payload.files || [];
    if (!owner() || (current && !current()) || ticket !== filesRequestRef.current) return nextFiles;
    const previousFile = filesRef.current.find(file => file.name === selectedFileRef.current);
    const nextFile = nextFiles.find(file => file.name === selectedFileRef.current);
    if (previousFile && recordingStamp(previousFile) !== recordingStamp(nextFile)) {
      setPendingReferences(null);
      setExternalReferences([]);
      setExternalReferenceStatus(null);
      ownerEpochRef.current += 1; analysisRequestRef.current.controller?.abort(); setLoading(false); adopt?.();
    }
    filesRef.current = nextFiles;
    if (promptRef.current && !promptRef.current.current()) { promptRef.current = null; setModeChangePrompt(null); }
    setFiles(nextFiles);
    setFileIndex({ index_status: payload.index_status, pending_count: payload.pending_count, index_signature: payload.index_signature });
    const restored = nextFiles.find((file) => file.name === restoredFileRef.current && isSelectableRecording(file));
    const firstAnalyzable = restored || (!activeTrialRef.current && nextFiles.find(isSelectableRecording));
    if (!selectedFileRef.current && firstAnalyzable) {
      restoreFileDraft(firstAnalyzable.name);
      setSelectedFile(firstAnalyzable.name);
      selectedFileRef.current = firstAnalyzable.name;
      adopt?.();
    }
    return nextFiles;
  }, [captureOwner, restoreFileDraft, setSelectedFile]);

  const loadStatus = useCallback(async ({ current = null, signal, adopt } = {}) => {
    const owner = current || captureOwner(), ticket = ++statusRequestRef.current;
    const payload = await requestJson('/api/status', { signal });
    if (!owner() || (current && !current()) || ticket !== statusRequestRef.current) return payload;
    setStatus(payload);
    const telemetry = payload.telemetry;
    if (telemetry?.file_name && isSelectableRecording(telemetry) && !selectedFileRef.current && !restoredFileRef.current) {
      restoreFileDraft(telemetry.file_name);
      setSelectedFile(telemetry.file_name);
      selectedFileRef.current = telemetry.file_name;
      adopt?.();
    }
    return payload;
  }, [captureOwner, restoreFileDraft, setSelectedFile]);

  const loadMemory = useCallback(async () => {
    try {
      const [statusPayload, sessionsPayload] = await Promise.all([
        requestJson('/api/memory/status'),
        requestJson('/api/memory/sessions?limit=100'),
      ]);
      setMemoryStatus(statusPayload);
      setMemorySessions(sessionsPayload.sessions || []);
      return { status: statusPayload, sessions: sessionsPayload.sessions || [] };
    } catch (memoryError) {
      const fallback = {
        enabled: false,
        path: null,
        error: memoryError.message,
      };
      setMemoryStatus(fallback);
      return { status: fallback, sessions: [] };
    }
  }, []);

  const loadGarage61ApiStatus = useCallback(async () => {
    try {
      const payload = await requestJson('/api/garage61/api/status');
      setGarage61ApiStatus(payload.api || null);
      return payload.api || null;
    } catch (apiError) {
      const fallback = { connected: false, configured: false, message: apiError.message };
      setGarage61ApiStatus(fallback);
      return fallback;
    }
  }, []);

  const referenceRefreshRequestRef = useRef(0);
  const collectorStatusRequestRef = useRef(0);
  const loadExternalReferences = useCallback(async (filename = null, autoSelect = true, issuedOwner = null) => {
    const effectiveFilename = filename || selectedFileRef.current || '';
    const owner = issuedOwner || captureOwner();
    const current = () => owner() && selectedFileRef.current === effectiveFilename;
    if (!current()) return null;
    if (!effectiveFilename) {
      const empty = { files: [], recommended_selection: [], total_compatible: 0 };
      setExternalReferenceStatus(empty);
      setExternalReferences([]);
      if (autoSelect) setSelectedExternalReferences([]);
      return empty;
    }
    try {
      const pinned = activeTrialRef.current?.reference_files || (autoSelect ? readDraft(effectiveFilename).referenceFiles : selectedExternalRef.current) || [];
      const retainedQuery = pinned.map(name => `&retained_files=${encodeURIComponent(name)}`).join('');
      const payload = await requestJson(`/api/external-references?filename=${encodeURIComponent(effectiveFilename)}${retainedQuery}`);
      if (!current()) return null;
      const nextFiles = payload.files || [];
      let appliedSelection;
      setExternalReferenceStatus(payload);
      setExternalReferences(nextFiles);
      if (payload.collector_health) {
        setGarage61Collector((previous) => current() ? ({
          ...(previous || {}),
          health: payload.collector_health,
          job: previous?.job || null,
        }) : previous);
      }
      if (activeTrialRef.current) {
        appliedSelection = activeTrialRef.current.reference_files;
        setSelectedExternalReferences(activeTrialRef.current.reference_files);
        const nextRecommended = (payload.recommended_selection || []).slice(0, payload.display_limit || payload.max_selection || 9);
        if (JSON.stringify(nextRecommended) !== JSON.stringify(activeTrialRef.current.reference_files)) setPendingReferences(nextRecommended);
      } else if (autoSelect) {
        const draftReferences = readDraft(effectiveFilename).referenceFiles;
        const available = new Set(nextFiles.filter((item) => item.usable !== false).map((item) => item.name));
        const missingPrimary = draftReferences?.length && !available.has(draftReferences[0]);
        const restoredReferences = Array.isArray(draftReferences) ? draftReferences.filter((name) => available.has(name)) : null;
        appliedSelection = (readDesktopReferenceSource(effectiveFilename) === 'LOCAL' || missingPrimary
          ? [] : restoredReferences?.length ? restoredReferences : payload.recommended_selection || []).slice(0, payload.max_selection || 12);
        setSelectedExternalReferences(appliedSelection);
      } else {
        const available = new Set(nextFiles.filter((item) => item.usable !== false).map((item) => item.name));
        setSelectedExternalReferences((previous) => current() ? (available.has(previous[0]) ? previous.filter((name) => available.has(name)) : []) : previous);
      }
      return { ...payload, applied_selection: appliedSelection };
    } catch (referenceError) {
      const fallback = {
        directory: null,
        files: [],
        recommended_selection: [],
        total_compatible: 0,
        error: referenceError.message,
        max_selection: 12,
        recommended_cohort_size: 5,
        minimum_for_setup_conclusion: 2,
        strong_consensus_count: 3,
      };
      if (!current()) return null;
      setExternalReferenceStatus(fallback);
      setExternalReferences([]);
      if (autoSelect && !activeTrialRef.current) setSelectedExternalReferences([]);
      return fallback;
    }
  }, [captureOwner, readDraft]);

  const loadGarage61CollectorStatus = useCallback(async (filename = null, issuedOwner = null) => {
    const effectiveFilename = filename || selectedFileRef.current || '';
    const owner = issuedOwner || captureOwner(), ticket = ++collectorStatusRequestRef.current;
    const current = () => owner() && selectedFileRef.current === effectiveFilename && ticket === collectorStatusRequestRef.current;
    if (!current()) return null;
    if (!effectiveFilename) {
      const empty = { health: null, job: null };
      setGarage61Collector(empty);
      return empty;
    }
    try {
      const payload = await requestJson(`/api/garage61/collector/status?filename=${encodeURIComponent(effectiveFilename)}`);
      if (!current()) return null;
      setGarage61Collector(payload);
      return payload;
    } catch (collectorError) {
      const fallback = {
        health: null,
        job: { state: 'FAILED', message: collectorError.message, busy: false },
      };
      if (!current()) return null;
      setGarage61Collector(fallback);
      return fallback;
    }
  }, [captureOwner]);

  const collectorStartRef = useRef(0);
  const startGarage61Collection = useCallback(async (filename = null, force = false, issuedOwner = null) => {
    if (!workspaceMounted.current) return null;
    const effectiveFilename = filename || selectedFileRef.current || '';
    const owner = issuedOwner || captureOwner();
    if (!effectiveFilename || !owner() || selectedFileRef.current !== effectiveFilename) return null;
    const ticket = ++collectorStartRef.current;
    const current = () => owner() && selectedFileRef.current === effectiveFilename && ticket === collectorStartRef.current;
    setGarage61CollectorLoading(true);
    try {
      const payload = await requestJson('/api/garage61/collector/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          filename: effectiveFilename,
          force: Boolean(force),
          target_count: 8,
          headless: false,
          collector_mode: 'AUTO',
        }),
      });
      if (!current()) return null;
      setGarage61Collector(payload);
      return payload;
    } catch (collectorError) {
      if (!current()) return null;
      setGarage61Collector((current) => ({
        ...(current || {}),
        health: current?.health || null,
        job: { state: 'FAILED', message: collectorError.message, busy: false },
      }));
      return null;
    } finally {
      if (workspaceMounted.current && ticket === collectorStartRef.current) setGarage61CollectorLoading(false);
    }
  }, [captureOwner]);

  const cancelGarage61Collection = useCallback(async () => {
    try {
      const payload = await requestJson('/api/garage61/collector/cancel', { method: 'POST' });
      setGarage61Collector((current) => ({
        ...(current || {}),
        health: current?.health || null,
        job: payload.job || null,
      }));
      return payload;
    } catch (collectorError) {
      setError(collectorError.message);
      return null;
    }
  }, []);

  const maybeStartGarage61Collection = useCallback(async (filename, referencePayload = null, issuedOwner = null) => {
    const owner = issuedOwner || captureOwner();
    if (!filename || !owner() || selectedFileRef.current !== filename) return null;
    if (!isSelectableRecording(filesRef.current.find(file => file.name === filename))) return null;
    const health = referencePayload?.collector_health || (await loadGarage61CollectorStatus(filename, owner))?.health;
    if (!owner() || selectedFileRef.current !== filename) return null;
    if (!health?.enabled || !health?.needs_collection || health?.collection_policy?.api_token_configured === false) return null;
    const contextKey = health?.context?.context_key || `${filename}:unknown`;
    if (collectorAutoContextRef.current === contextKey) return null;
    collectorAutoContextRef.current = contextKey;
    const result = await startGarage61Collection(filename, false, owner);
    if (!owner() || selectedFileRef.current !== filename) return null;
    const state = result?.job?.state;
    const returnedContext = result?.job?.context_key;
    if (state === 'FAILED' || (result?.job?.busy && returnedContext && returnedContext !== contextKey)) {
      collectorAutoContextRef.current = '';
    }
    return result;
  }, [captureOwner, loadGarage61CollectorStatus, startGarage61Collection]);

  const runAnalysis = useCallback(
    async ({
      quiet = false,
      filename = null,
      sessionModeOverride = null,
      pitRuleOverride = null,
      persistMemory = null,
      replaceMemoryMode = false,
      externalReferencesOverride = null,
      referenceModeOverride = null,
      forceAutoLaps = false,
      targetLapOverride = undefined,
      referenceLapOverride = undefined,
      referenceFilenameOverride = undefined,
      referenceSelectionOverride = undefined,
      onFailure = null,
      authorize = null,
      approveReplacement = null,
    } = {}) => {
      if (authorize && !authorize()) return null;
      const owner = captureOwner();
      const effectiveFilename = filename || selectedFileRef.current || null;
      if (!effectiveFilename || effectiveFilename !== selectedFileRef.current) return null;
      const knownFile = filesRef.current.find((item) => item.name === effectiveFilename);
      if (knownFile?.analyzable === false || (forceAutoLaps && !isSelectableRecording(knownFile))) {
        const unavailable = new Error(knownFile.eligibility_reason || knownFile.reason || '이 파일은 분석할 유효랩이 없습니다.');
        unavailable.status = 422;
        setError(unavailable.message); onFailure?.(unavailable); return null;
      }
      analysisRequestRef.current.controller?.abort();
      const requestId = analysisRequestRef.current.id + 1;
      const controller = new AbortController();
      analysisRequestRef.current = { id: requestId, controller };
      const issuedSignature = JSON.stringify(knownFile?.file_signature || knownFile?.signature || null);
      const isCurrent = () => owner() && (!authorize || authorize()) && !controller.signal.aborted && analysisRequestRef.current.id === requestId && selectedFileRef.current === effectiveFilename
        && JSON.stringify((filesRef.current.find(file => file.name === effectiveFilename)?.file_signature || filesRef.current.find(file => file.name === effectiveFilename)?.signature || null)) === issuedSignature;
      if (!quiet) setLoading(true);
      setError('');
      const progressId = beginProgress();
      try {
        const fileDraft = forceAutoLaps && filename ? readDraft(effectiveFilename) : null;
        const effectiveFeedback = fileDraft ? {
          feedbackPhase: fileDraft.feedbackPhase || '', feedbackSpeed: fileDraft.feedbackSpeed || '',
          feedbackSymptom: fileDraft.feedbackSymptom || '', setupMode: fileDraft.setupMode || 'EXPLORE', userFeedback: fileDraft.userFeedback || '',
        } : { feedbackPhase, feedbackSpeed, feedbackSymptom, setupMode, userFeedback };
        const effectiveSessionMode = sessionModeOverride || sessionMode;
        const effectivePitRule = effectiveSessionMode === 'ENDURANCE'
          ? (pitRuleOverride || pitRule || 'CONCURRENT')
          : 'NOT_APPLICABLE';
        const requestedReferences = externalReferencesOverride === null
          ? selectedExternalReferences
          : externalReferencesOverride;
        const chosenReferenceMode = activeTrialRef.current?.reference_mode || referenceModeOverride || fileDraft?.referenceMode || referenceModeRef.current;
        const automaticMode = forceAutoLaps && !activeTrialRef.current && chosenReferenceMode === 'LOCAL' && requestedReferences.length
          ? 'AGGREGATE' : chosenReferenceMode;
        const effectiveMode = automaticMode !== 'LOCAL' && requestedReferences.length ? automaticMode : 'LOCAL';
        const effectiveExternalReferences = effectiveMode === 'LOCAL' ? [] : effectiveMode === 'SINGLE' ? requestedReferences.slice(0, 1) : requestedReferences;
        if (chosenReferenceMode !== effectiveMode || referenceModeOverride) setReferenceMode(effectiveMode);
        const fileEntry = filesRef.current.find((item) => item.name === effectiveFilename);
        const storedModes = storedModesForFile(fileEntry);
        const shouldPersist = persistMemory === null
          ? storedModes.includes(effectiveSessionMode)
          : Boolean(persistMemory);
        const targetChoice = parseLapChoice(targetLapOverride !== undefined ? targetLapOverride : targetLap, analysis?.laps || []);
        const localReference = !intentRef.current?.referenceFilename || canonicalSource(intentRef.current.referenceFilename) === canonicalSource(effectiveFilename);
        const referenceChoice = parseLapChoice(referenceLapOverride !== undefined ? referenceLapOverride : referenceLap, localReference ? analysis?.laps || [] : []);
        const requestedTargetLap = targetLapOverride !== undefined ? targetLapOverride : forceAutoLaps ? null : targetLapManual ? targetChoice.number : null;
        const requestedReferenceLap = referenceLapOverride !== undefined ? referenceLapOverride : forceAutoLaps ? null : referenceLapManual ? referenceChoice.number : null;
        const previousIntent = intentRef.current;
        const pipeline = referenceFilenameOverride !== undefined || referenceSelectionOverride !== undefined || (!forceAutoLaps && previousIntent?.pipeline === 'workspace/comparison') ? 'workspace/comparison' : 'analyze';
        const referenceSelection = referenceSelectionOverride || (requestedReferenceLap == null ? 'AUTO' : 'MANUAL');
        const referenceFilename = referenceFilenameOverride ?? (pipeline === 'workspace/comparison' && referenceSelection !== 'AUTO' ? previousIntent?.referenceFilename || effectiveFilename : null);
        let restoredRanges = null;
        if (forceAutoLaps && targetLapOverride !== undefined) {
          try {
            const saved = JSON.parse(localStorage.getItem(LAST_SESSION_KEY) || 'null');
            if (saved?.filename === effectiveFilename && saved.target_lap === requestedTargetLap) restoredRanges = saved;
          } catch { /* An unavailable preference does not supply a segment identity. */ }
        }
        if ((requestedTargetLap != null && targetChoice.ambiguous && !sampleRange(restoredRanges?.target_sample_range)) ||
          (requestedReferenceLap != null && referenceChoice.ambiguous && !sampleRange(restoredRanges?.reference_sample_range)) ||
          (!forceAutoLaps && targetLapManual && targetLap && targetLapOverride === undefined && targetChoice.number == null) ||
          (!forceAutoLaps && referenceLapManual && referenceLap && referenceLapOverride === undefined && referenceChoice.number == null)) {
          throw new Error('같은 번호의 랩이 여러 구간에 있습니다. 파일·랩 선택에서 정확한 구간을 선택해 주세요.');
        }
        const targetSegment = requestedTargetLap == null ? {} : { ...(previousIntent?.targetLap === requestedTargetLap && (!targetChoice.range || JSON.stringify(targetChoice.range) === JSON.stringify(previousIntent.targetRange)) ? previousIntent.targetSegment : {}),
          ...targetChoice.provenance, ...segmentProvenance(restoredRanges?.target_segment) };
        const referenceSegment = referenceSelection === 'AUTO' ? {} : { ...(previousIntent?.referenceLap === requestedReferenceLap && (!referenceChoice.range || JSON.stringify(referenceChoice.range) === JSON.stringify(previousIntent.referenceRange)) ? previousIntent.referenceSegment : {}),
          ...referenceChoice.provenance, ...segmentProvenance(restoredRanges?.reference_segment) };
        requireSelectorBasis(game, targetSegment, referenceSegment);
        const requestIntent = canonicalAnalysisIntent({ game: currentGameRef.current, provider: previousIntent?.provider || currentGameRef.current,
          pipeline, filename: effectiveFilename, signature: fileEntry?.file_signature || fileEntry?.signature || null, ...effectiveFeedback,
          referenceMode: effectiveMode, references: effectiveExternalReferences, targetLap: requestedTargetLap, targetSelection: requestedTargetLap == null ? 'AUTO' : 'MANUAL',
          targetSegment, referenceSegment,
          targetRange: requestedTargetLap == null ? null : sampleRange(restoredRanges?.target_sample_range) || targetChoice.range || (previousIntent?.targetLap === requestedTargetLap ? previousIntent.targetRange : null),
          referenceLap: requestedReferenceLap, referenceRange: requestedReferenceLap == null ? null : (restoredRanges?.reference_lap === requestedReferenceLap ? sampleRange(restoredRanges.reference_sample_range) : null) || referenceChoice.range || (previousIntent?.referenceLap === requestedReferenceLap ? previousIntent.referenceRange : null),
          referenceFilename, referenceSelection, referenceSignature: filesRef.current.find(file => canonicalSource(file.name) === canonicalSource(referenceFilename))?.file_signature || filesRef.current.find(file => canonicalSource(file.name) === canonicalSource(referenceFilename))?.signature || null,
          referenceSource: pipeline === 'workspace/comparison' ? previousIntent?.referenceSource || readDesktopReferenceSource(effectiveFilename) : null,
          sessionMode: effectiveSessionMode, pitRule: effectivePitRule, persistMemory: shouldPersist, replaceMemoryMode });
        const body = { progress_id: progressId, session_mode: effectiveSessionMode, pit_rule: effectivePitRule,
          user_feedback: effectiveFeedback.userFeedback, feedback_phase: effectiveFeedback.feedbackPhase || null,
          feedback_speed: effectiveFeedback.feedbackSpeed || null, feedback_symptom: effectiveFeedback.feedbackSymptom || null,
          setup_mode: effectiveFeedback.setupMode, target_lap: requestedTargetLap, reference_lap: requestedReferenceLap,
          filename: effectiveFilename, persist_memory: shouldPersist, replace_existing_mode: Boolean(replaceMemoryMode),
          external_reference_files: effectiveExternalReferences,
          ...(requestIntent.targetRange ? { target_sample_range: requestIntent.targetRange } : {}),
          ...(requestIntent.referenceRange ? { reference_sample_range: requestIntent.referenceRange } : {}),
          ...(pipeline === 'workspace/comparison' ? { reference_selection: referenceSelection, reference_mode: effectiveMode,
            ...(referenceSelection !== 'AUTO' && referenceFilename ? { reference_filename: referenceFilename } : {}) } : {}) };
        if (!isCurrent() || (approveReplacement && !approveReplacement())) return null;
        const response = await requestJson(pipeline === 'workspace/comparison' ? '/api/workspace/comparison' : '/api/analyze', {
          signal: controller.signal, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const payload = pipeline === 'workspace/comparison' ? response.analysisResult : response;
        if (!payload) throw new Error('비교 분석 결과를 확인할 수 없습니다. 다시 분석해 주세요.');
        const resolvedTarget = response.target_lap ?? payload.comparison?.target_lap ?? payload.lap_selection?.target_lap;
        const resolvedReference = response.reference_lap ?? payload.comparison?.reference_lap ?? payload.lap_selection?.reference_lap;
        const resolvedFile = response.reference_filename || payload.comparison?.reference_filename || effectiveFilename;
        const matchingRows = number => (payload.laps || []).filter(lap => lap.lap_number === number);
        const resolvedRange = (number, explicit, local = true) => sampleRange(explicit) || (local && matchingRows(number).length === 1 ? sampleRange(matchingRows(number)[0].sample_range) : null);
        const resolvedSelection = { filename: effectiveFilename, targetLap: resolvedTarget,
          targetSegment: { ...targetSegment, ...(matchingRows(resolvedTarget).length === 1 ? segmentProvenance(matchingRows(resolvedTarget)[0]) : {}), ...comparisonSegment(payload.comparison, 'target'), ...comparisonSegment(response, 'target') },
          referenceSegment: { ...referenceSegment, ...(canonicalSource(resolvedFile) === canonicalSource(effectiveFilename) && matchingRows(resolvedReference).length === 1 ? segmentProvenance(matchingRows(resolvedReference)[0]) : {}), ...comparisonSegment(payload.comparison, 'reference'), ...comparisonSegment(response, 'reference') },
          targetRange: resolvedRange(resolvedTarget, response.target_sample_range || payload.comparison?.target_sample_range),
          referenceLap: resolvedReference,
          referenceRange: resolvedRange(resolvedReference, response.reference_sample_range || response.personalReference?.sample_range || payload.comparison?.reference_sample_range,
            canonicalSource(resolvedFile) === canonicalSource(effectiveFilename)),
          referenceFilename: resolvedFile, requiresExactTarget: matchingRows(resolvedTarget).length > 1,
          requiresExactReference: canonicalSource(resolvedFile) === canonicalSource(effectiveFilename) ? matchingRows(resolvedReference).length > 1
            : Boolean(analysisSnapshotRef.current?.resolvedSelection?.requiresExactReference) };
        if ((requestIntent.targetRange && JSON.stringify(resolvedSelection.targetRange) !== JSON.stringify(requestIntent.targetRange)) ||
          (requestIntent.referenceRange && JSON.stringify(resolvedSelection.referenceRange) !== JSON.stringify(requestIntent.referenceRange)) ||
          (resolvedSelection.requiresExactTarget && !resolvedSelection.targetRange) || (resolvedSelection.requiresExactReference && !resolvedSelection.referenceRange)) {
          throw new Error('요청한 랩 구간과 분석 결과의 구간을 확인할 수 없습니다. 현재 비교를 유지합니다.');
        }
        requireSelectorBasis(game, resolvedSelection.targetSegment, resolvedSelection.referenceSegment);
        const snapshot = { ...requestIntent, filename: effectiveFilename, requestIntent, resolvedSelection };
        if (!isCurrent()) return null;
        if (forceAutoLaps && !isSelectableRecording(payload.data_quality)) {
          await loadFiles();
          const unavailable = new Error('유효 랩 또는 측정 가능한 완주 랩이 없어 자동 불러오기에서 제외했습니다.');
          unavailable.status = 422;
          throw unavailable;
        }
        if (payload.data_quality?.analysis_scope === 'UNAVAILABLE') {
          const unavailable = new Error('이 주행에는 유효한 완주 랩이나 분석 가능한 정상 구간이 없습니다.');
          unavailable.status = 422;
          throw unavailable;
        }
        setAnalysis(payload);
        intentRef.current = requestIntent;
        setAnalysisSnapshot(snapshot);
        setDetail(null);
        detailRequestRef.current.controller?.abort();

        const validLaps = (payload.laps || []).filter((lap) => lap.status === 'VALID');
        const comparison = payload.comparison;
        if (comparison) {
          setTargetLap(resolvedSelection.targetRange ? lapChoice({...resolvedSelection.targetSegment, lap_number: comparison.target_lap, sample_range: resolvedSelection.targetRange}) : String(comparison.target_lap));
          if (comparison.reference_lap !== null && comparison.reference_lap !== undefined) {
            setReferenceLap(resolvedSelection.referenceRange ? lapChoice({...resolvedSelection.referenceSegment, lap_number: comparison.reference_lap, sample_range: resolvedSelection.referenceRange}) : String(comparison.reference_lap));
          } else {
            setReferenceLap('');
          }
        } else if (validLaps.length) {
          const fastestValid = [...validLaps].sort((a, b) => Number(a.lap_time_s || Infinity) - Number(b.lap_time_s || Infinity))[0];
          if (fastestValid) setTargetLap(String(fastestValid.lap_number));
        }

        await loadFiles({ current: isCurrent });
        if (!isCurrent()) return null;
        await loadMemory();
        return isCurrent() ? payload : null;
      } catch (requestError) {
        if (isCurrent() && requestError.name !== 'AbortError') { setError(requestError.message); onFailure?.(requestError); }
        return null;
      } finally {
        endProgress(progressId);
        if (isCurrent()) setLoading(false);
      }
    },
    [analysis, captureOwner, beginProgress, endProgress, feedbackPhase, feedbackSpeed, feedbackSymptom, setupMode, loadFiles, loadMemory, pitRule, readDraft, referenceLap, referenceLapManual, selectedExternalReferences, sessionMode, targetLap, targetLapManual, userFeedback]
  );

  const handleExperimentStored = useCallback(async () => {
    await loadMemory();
    await runAnalysis({ includeAI: false, quiet: true });
  }, [loadMemory, runAnalysis]);

  useWorkspaceInitialization({ initializationAttempt, loadExternalReferences, loadFiles, loadGarage61ApiStatus, loadMemory, loadStatus, maybeStartGarage61Collection, restoreFileDraft, runAnalysisRef, selectedFileRef, setError, setInitialLoading, setPitRule, setSelectedFile, setSessionMode, activeTrialRef, setTargetLapManual, setReferenceLapManual, signatureRef, waitingFileRef, captureOwner });

  useEffect(() => {
    runAnalysisRef.current = runAnalysis;
  }, [runAnalysis]);

  useTelemetryEvents({ initialLoading, activeTrialRef, analysisRequestRef, loadExternalReferences, loadFiles, loadStatus, maybeStartGarage61Collection, restoreFileDraft, runAnalysisRef, selectedFileRef, sessionMode, setAnalysis, setError, setLoading, setNewFileNotice, setPitRule, setReferenceLap, setReferenceLapManual, setSelectedFile, setSessionMode, setStatus, setTargetLap, setTargetLapManual, signatureRef, waitingFileRef, captureOwner });

  const indexPollOperationRef = useRef(null);
  useEffect(() => {
    if (fileIndex?.index_status !== 'SCANNING') return undefined;
    let scheduled = true;
    const timer = window.setInterval(async () => {
      if (!scheduled || indexPollOperationRef.current) return;
      let owner = captureOwner();
      const issuedAnalysisId = analysisRequestRef.current.id;
      let analysisStarted = false;
      const operation = {
        current: () => owner() && indexPollOperationRef.current === operation
          && (analysisStarted || analysisRequestRef.current.id === issuedAnalysisId),
        adopt: () => { owner = captureOwner(); },
      };
      indexPollOperationRef.current = operation;
      try {
        const previous = selectedFileRef.current;
        await loadFiles(operation);
        if (operation.current() && !previous && selectedFileRef.current) {
          const filename = selectedFileRef.current;
          const references = await loadExternalReferences(filename, true, operation.current);
          if (!operation.current() || !references) return;
          // This synchronous handoff keeps the original owner predicate; the
          // analysis request then owns its existing exact request-id checks.
          analysisStarted = true;
          await runAnalysisRef.current?.({ filename, persistMemory: false, forceAutoLaps: true,
            authorize: operation.current,
            externalReferencesOverride: references.applied_selection || references.recommended_selection || [] });
        }
      } catch { /* Metadata polling continues while the index has work. */ }
      finally { if (indexPollOperationRef.current === operation) indexPollOperationRef.current = null; }
    }, 2000);
    // Index metadata replaces only the scheduler, not its current issued work.
    return () => { scheduled = false; window.clearInterval(timer); };
  }, [captureOwner, fileIndex?.index_status, fileIndex?.pending_count, loadExternalReferences, loadFiles]);

  useCollectorPolling({ captureOwner, collectorAutoContextRef, collectorHandledJobRef, collectorTerminalRetryRef, garage61Collector, loadExternalReferences, loadGarage61CollectorStatus, maybeStartGarage61Collection, pitRule, selectedFileRef, sessionMode, setPendingReferences });

  const handleTargetLapChange = (value) => {
    ownerEpochRef.current += 1; promptRef.current = null;
    setModeChangePrompt(null); analysisRequestRef.current.controller?.abort(); setLoading(false);
    setTargetLap(value);
    setTargetLapManual(true);
    if (referenceLap === value) {
      setReferenceLap('');
      setReferenceLapManual(false);
    }
  };

  const handleReferenceLapChange = (value) => {
    ownerEpochRef.current += 1; promptRef.current = null;
    setModeChangePrompt(null); analysisRequestRef.current.controller?.abort(); setLoading(false);
    setReferenceLap(value);
    setReferenceLapManual(true);
    if (targetLap === value) {
      setTargetLap('');
      setTargetLapManual(false);
    }
  };

  const resetAutoLapSelection = async () => {
    ownerEpochRef.current += 1; promptRef.current = null; setModeChangePrompt(null);
    setTargetLap('');
    setReferenceLap('');
    setTargetLapManual(false);
    setReferenceLapManual(false);
    await runAnalysis({ includeAI: false, forceAutoLaps: true });
  };

  const handleFileChange = async (filename) => {
    const fileEntry = files.find((item) => item.name === filename);
    if (fileEntry && !isSelectableRecording(fileEntry)) return;
    ownerEpochRef.current += 1; promptRef.current = null;
    analysisRequestRef.current.controller?.abort();
    setAnalysis(null);
    setLoading(true);
    const nextMode = initialModeForFile(fileEntry);
    const nextPitRule = nextMode === 'ENDURANCE' ? 'CONCURRENT' : 'NOT_APPLICABLE';
    setModeChangePrompt(null);
    setSelectedFile(filename);
    const owner = captureOwner();
    selectedFileRef.current = filename;
    restoreFileDraft(filename);
    setNewFileNotice('');
    setSessionMode(nextMode);
    setPitRule(nextPitRule);
    setTargetLap('');
    setReferenceLap('');
    setTargetLapManual(false);
    setReferenceLapManual(false);
    const referencePayload = await loadExternalReferences(filename, true, owner);
    if (!owner() || selectedFileRef.current !== filename || !referencePayload) return;
    const result = await runAnalysis({
      includeAI: false,
      filename,
      sessionModeOverride: nextMode,
      pitRuleOverride: nextPitRule,
      persistMemory: false,
      forceAutoLaps: true,
      authorize: owner,
      externalReferencesOverride: (referencePayload.applied_selection || referencePayload.recommended_selection || []).slice(0, referencePayload.display_limit || referencePayload.max_selection || 9),
    });
    if (!owner()) return;
    setInitialLoading(false);
    if (result) void maybeStartGarage61Collection(filename, referencePayload, owner);
  };

  const commitSessionMode = async (nextMode, nextPitRule, approvedFilename, replaceExistingMode = false, approval = null) => {
    if (selectedFileRef.current !== approvedFilename || (approval && !approval())) return;
    setSessionMode(nextMode); setPitRule(nextPitRule);
    setTargetLap(''); setReferenceLap(''); setTargetLapManual(false); setReferenceLapManual(false);
    await runAnalysis({ filename: approvedFilename, sessionModeOverride: nextMode, pitRuleOverride: nextPitRule,
      persistMemory: true, replaceMemoryMode: replaceExistingMode, forceAutoLaps: true, approveReplacement: approval });
  };
  const handleSessionModeChange = async nextMode => {
    if (!selectedFileRef.current || loading) return;
    const filename = selectedFileRef.current, owner = captureOwner();
    const currentModes = [...storedModesForFile(filesRef.current.find(item => item.name === filename))];
    const nextPitRule = nextMode === 'ENDURANCE' ? (pitRule === 'NOT_APPLICABLE' ? 'CONCURRENT' : pitRule) : 'NOT_APPLICABLE';
    if (currentModes.length > 1 || (currentModes.length === 1 && !currentModes.includes(nextMode))) {
      const prompt = { filename, game: currentGameRef.current, currentModes, nextMode, nextPitRule, returnFocus: document.activeElement,
        current: () => owner() && JSON.stringify(storedModesForFile(filesRef.current.find(item => item.name === filename))) === JSON.stringify(currentModes) };
      promptRef.current = prompt; setModeChangePrompt(prompt); return;
    }
    await commitSessionMode(nextMode, nextPitRule, filename, false, owner);
  };
  const confirmSessionModeChange = async () => {
    const prompt = promptRef.current;
    promptRef.current = null; setModeChangePrompt(null);
    if (!prompt?.current()) return;
    await commitSessionMode(prompt.nextMode, prompt.nextPitRule, prompt.filename, true, prompt.current);
  };

  const toggleExternalReference = (filename) => {
    if (activeTrial) return;
    if (externalReferences.find((file) => file.name === filename)?.usable === false) return;
    ownerEpochRef.current += 1; promptRef.current = null;
    setModeChangePrompt(null); analysisRequestRef.current.controller?.abort(); setLoading(false);
    const maxSelection = Number(externalReferenceStatus?.display_limit || externalReferenceStatus?.max_selection || 9);
    setSelectedExternalReferences((current) => {
      if (current.includes(filename)) return current.filter((name) => name !== filename);
      if (current.length >= maxSelection) return current;
      return [...current, filename];
    });
  };

  const refreshExternalReferences = async (issuedOwner = null, issuedFilename = null) => {
    const filename = issuedFilename ?? selectedFileRef.current, owner = issuedOwner || captureOwner();
    const ticket = ++referenceRefreshRequestRef.current;
    const current = () => owner() && selectedFileRef.current === filename && ticket === referenceRefreshRequestRef.current;
    if (!current()) return null;
    const payload = await loadExternalReferences(filename, false, current);
    if (!current() || !payload) return null;
    if (payload.error) {
      setError(payload.error);
      return payload;
    }
    const recommended = (payload.recommended_selection || []).slice(0, payload.display_limit || payload.max_selection || 9);
    setPendingReferences(filename && recommended.length ? recommended : null);
    return payload;
  };

  const garage61Preference = useGarage61Preference(async () => {
    const filename = selectedFileRef.current, owner = captureOwner();
    if (!owner()) return;
    collectorAutoContextRef.current = '';
    const references = await refreshExternalReferences(owner, filename);
    if (!owner() || selectedFileRef.current !== filename || !references) return;
    await loadGarage61CollectorStatus(filename, owner);
  }, !initialLoading);

  const applyOwner = captureOwner();
  const applyExternalReferences = async () => {
    if (!applyOwner() || activeTrialRef.current) return;
    const available = new Set(externalReferences.filter(file => file.usable !== false && file.compatible !== false).map(file => file.name));
    if (selectedExternalReferences.some(name => !available.has(name))) {
      setError('현재 주행과 맞는 Garage61 랩을 다시 선택해 주세요.');
      return;
    }
    await runAnalysis({
      includeAI: false,
      referenceModeOverride: selectedExternalReferences.length > 1 ? 'AGGREGATE' : selectedExternalReferences.length ? 'SINGLE' : 'LOCAL',
      externalReferencesOverride: selectedExternalReferences,
    });
  };

  const session = analysis?.session;
  const quality = analysis?.data_quality || status?.telemetry?.data_quality;
  const comparison = analysis?.comparison;
  const classification = analysis?.performance?.classification;
  const externalReferenceAnalysis = analysis?.external_reference;
  const trace = analysis?.visualizations?.trace || [];
  const pathData = analysis?.visualizations?.track_path || [];
  const wantsExternalComparison = Boolean(analysisSnapshot && analysisSnapshot.referenceMode !== 'LOCAL');
  const hasExternalTrace = wantsExternalComparison && externalReferenceAnalysis?.status === 'READY';
  const comparisonTrace = wantsExternalComparison ? externalReferenceAnalysis?.visualizations?.trace || [] : trace;
  const comparisonCorners = wantsExternalComparison ? externalReferenceAnalysis?.corners || [] : analysis?.performance?.corners?.length ? analysis.performance.corners : analysis?.coaching?.clean_segment_corners || [];
  const comparisonPath = wantsExternalComparison && externalReferenceAnalysis?.visualizations?.track_path?.length ? externalReferenceAnalysis.visualizations.track_path : pathData;
  const selectedFileEntry = useMemo(
    () => files.find((item) => item.name === selectedFile),
    [files, selectedFile]
  );
  const selectedStoredModes = storedModesForFile(selectedFileEntry);
  const selectedAssignedMode = assignedModeForFile(selectedFileEntry);
  const cleanSectionOnly = Boolean(analysis && !quality?.valid_laps && quality?.coaching_ready && quality?.analysis_scope === 'CLEAN_SEGMENTS_ONLY');
  const desiredReferences = referenceMode === 'LOCAL' ? [] : referenceMode === 'SINGLE' ? selectedExternalReferences.slice(0, 1) : selectedExternalReferences;
  const activeIntent = intentRef.current;
  const desiredTarget = parseLapChoice(targetLap, analysis?.laps || []), desiredReference = parseLapChoice(referenceLap);
  const desiredContext = canonicalAnalysisIntent({ ...activeIntent, filename: selectedFile, game, provider: activeIntent?.provider || game,
    targetSegment: targetLapManual ? { ...(activeIntent?.targetLap === desiredTarget.number && JSON.stringify(activeIntent?.targetRange) === JSON.stringify(desiredTarget.range) ? activeIntent.targetSegment : {}), ...desiredTarget.provenance } : {},
    referenceSegment: referenceLapManual ? { ...(activeIntent?.referenceLap === desiredReference.number && JSON.stringify(activeIntent?.referenceRange) === JSON.stringify(desiredReference.range) ? activeIntent.referenceSegment : {}), ...desiredReference.provenance } : {},
    signature: selectedFileEntry?.file_signature || selectedFileEntry?.signature || null,
    referenceSignature: activeIntent?.referenceSelection === 'MANUAL' ? files.find(file => canonicalSource(file.name) === canonicalSource(activeIntent.referenceFilename))?.file_signature || files.find(file => canonicalSource(file.name) === canonicalSource(activeIntent.referenceFilename))?.signature || null : null,
    feedbackPhase, feedbackSpeed, feedbackSymptom, setupMode, userFeedback, sessionMode, pitRule,
    referenceMode: desiredReferences.length ? referenceMode : 'LOCAL', references: desiredReferences,
    targetSelection: targetLapManual ? 'MANUAL' : 'AUTO', targetLap: targetLapManual ? desiredTarget.number : null, targetRange: targetLapManual ? (String(targetLap).includes('@') ? desiredTarget.range : activeIntent?.targetLap === desiredTarget.number ? activeIntent.targetRange : desiredTarget.range) : null,
    referenceLap: referenceLapManual ? desiredReference.number : null, referenceRange: referenceLapManual ? desiredReference.range || (activeIntent?.referenceLap === desiredReference.number ? activeIntent.referenceRange : null) : null,
    referenceSelection: referenceLapManual ? 'MANUAL' : 'AUTO' });
  const analysisIsCurrent = Boolean(analysisSnapshot?.requestIntent && analysisSnapshot.verified !== false && analysisContextKey(analysisSnapshot.requestIntent) === analysisContextKey(desiredContext));
  const canStartTrial = Boolean(analysis && analysisIsCurrent && !loading && !activeTrial);
  const currentContext = { ...(selectedFileEntry || {}), ...(session || {}), name: selectedFile };
  const canAttachTrial = Boolean(activeTrial && selectedFile !== activeTrial.baseline_file && isSelectableRecording(selectedFileEntry)
    && analysis && sameVehicleAndTrack(activeTrial.context, currentContext));
  const displayComparison = cleanSectionOnly ? null : hasExternalTrace ? { target_lap: comparison?.target_lap ?? analysis?.lap_selection?.target_lap,
    reference_lap: externalReferenceAnalysis.aggregate?.reference_label || '선택한 Garage61 기준',
    target_time: externalReferenceAnalysis.aggregate?.target_time, reference_time: externalReferenceAnalysis.aggregate?.reference_time ?? externalReferenceAnalysis.aggregate?.reference_median_time,
    total_delta_s: externalReferenceAnalysis.aggregate?.gap_to_reference_s ?? externalReferenceAnalysis.aggregate?.gap_to_reference_median_s } : wantsExternalComparison ? null : comparison;
  const displayPriorities = wantsExternalComparison ? (externalReferenceAnalysis?.top_losses || []).slice(0, 3).map((corner, index) => ({
    rank: index + 1, corner: corner.label || corner.id, issue_type: corner.issue_type, distance_m: corner.distance_m, loss_s: corner.delta_s, action: corner.coaching_note || corner.coaching || '선택한 기준과 코너 입력을 비교하세요.',
    estimated_recovery_s: null, evidence: [`선택 기준 대비 코너 손실 ${formatSigned(corner.delta_s)}`],
  })) : analysis?.coaching?.priorities || [];

  const beginTrial = (adjustment) => {
    if (!canStartTrial || !hasSetupNumericValue(adjustment.original_value) || !hasSetupNumericValue(adjustment.value)
      || Number(adjustment.original_value) === Number(adjustment.value)) return;
    startTrial({ id: `trial-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, started_at: new Date().toISOString(),
      baseline_file: selectedFile, candidate_file: null, adjustment, original_value: Number(adjustment.original_value),
      target_value: Number(adjustment.value), original_text: formatSetupOriginal(adjustment), target_text: formatSetupTarget(adjustment),
      goal, session_mode: sessionMode, reference_mode: analysisSnapshot.referenceMode, reference_files: [...analysisSnapshot.references],
      target_lap: comparison?.target_lap || null, reference_lap: comparison?.reference_lap || null,
      feedback: { phase: feedbackPhase, speed: feedbackSpeed, symptom: feedbackSymptom, text: userFeedback },
      context: { name: selectedFile, car_name: currentContext.car_name, car_path: currentContext.car_path,
        track_name: currentContext.track_name, track_path: currentContext.track_path, track_config: currentContext.track_config },
      conditions: { track_temp_c: session?.track_temp_c, air_temp_c: session?.air_temp_c, weather: session?.weather,
        environment: session?.environment || null, setup: session?.setup || null },
      setup_snapshot: session?.setup || null,
      driver_feedback: { change: '', rating: null, side_effects: '' } });
    setActiveTab('setup');
  };

  const detailContextRef = useRef(null);
  detailContextRef.current = analysisSnapshot;
  const requestDetail = useCallback(async (start, end, points, mode, signal) => {
    const snapshot = analysisSnapshot, resolved = snapshot?.resolvedSelection;
    if (!resolved || !analysisIsCurrent) throw new Error('현재 비교를 다시 분석해 주세요.');
    requireSelectorBasis(game, resolved.targetSegment, resolved.referenceSegment);
    if (!Number.isInteger(resolved.targetLap) || (mode === 'LOCAL' && resolved.referenceLap == null)) throw new Error('현재 비교의 정확한 랩 구간을 확인할 수 없어 상세 비교를 열 수 없습니다.');
    const owner = captureOwner();
    const otherFile = resolved.referenceFilename && canonicalSource(resolved.referenceFilename) !== canonicalSource(snapshot.filename);
    const intent = snapshot.requestIntent;
    const body = { filename: snapshot.filename, target_lap: resolved.targetLap, reference_lap: resolved.referenceLap,
      target_sample_range: resolved.targetRange, reference_sample_range: resolved.referenceRange,
      external_reference_files: mode === 'LOCAL' ? [] : snapshot.references, reference_mode: mode,
      session_mode: intent.sessionMode, pit_rule: intent.pitRule, setup_mode: intent.setupMode,
      user_feedback: intent.userFeedback, feedback_phase: intent.feedbackPhase || null,
      feedback_speed: intent.feedbackSpeed || null, feedback_symptom: intent.feedbackSymptom || null,
      persist_memory: false, replace_existing_mode: false,
      start_pct: start, end_pct: end, points,
      ...(otherFile ? { preview: true, reference_selection: 'MANUAL', reference_filename: resolved.referenceFilename } : {}) };
    const payload = await requestJson(otherFile ? '/api/workspace/comparison' : '/api/comparison-detail', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, body: JSON.stringify(body) });
    if (!owner() || detailContextRef.current !== snapshot) throw new DOMException('Comparison changed', 'AbortError');
    if ((resolved.requiresExactTarget && JSON.stringify(payload.target_sample_range) !== JSON.stringify(resolved.targetRange)) ||
      (resolved.requiresExactReference && JSON.stringify(payload.reference_sample_range || payload.personalReference?.sample_range) !== JSON.stringify(resolved.referenceRange))) {
      throw new Error('선택한 랩 구간의 상세 자료를 확인할 수 없습니다. 현재 비교를 유지합니다.');
    }
    return payload;
  }, [analysisSnapshot, analysisIsCurrent, captureOwner]);
  const loadComparisonDetail = useCallback(async range => {
    detailRequestRef.current.controller?.abort();
    const id = detailRequestRef.current.id + 1, controller = new AbortController();
    detailRequestRef.current = { id, controller };
    if (!range || !analysisSnapshot) { setDetail(null); setDetailLoading(false); return; }
    const owner = captureOwner();
    const current = () => owner() && !controller.signal.aborted && detailRequestRef.current.id === id;
    setDetail(null); setDetailLoading(true);
    try { const payload = await requestDetail(Array.isArray(range) ? range[0] : range.start_pct, Array.isArray(range) ? range[1] : range.end_pct,
      2400, analysisSnapshot.referenceMode, controller.signal); if (current()) setDetail(payload); }
    catch (e) { if (current() && e.name !== 'AbortError') setError(e.message); }
    finally { if (current()) setDetailLoading(false); }
  }, [analysisSnapshot, captureOwner, requestDetail]);
  const cornerWindowLoader = useCallback(mode => (start, end) => requestDetail(start, end, 800, mode).then(payload => payload.trace || []), [requestDetail]);
  const localCornerLoader = useMemo(() => analysisSnapshot ? cornerWindowLoader('LOCAL') : null, [analysisSnapshot, cornerWindowLoader]);
  const overlayLoader = useCallback(async (body) => {
    requireSelectorBasis(game, analysisSnapshot?.resolvedSelection?.targetSegment, analysisSnapshot?.resolvedSelection?.referenceSegment,
      ...((body.extra_laps || body.extras || []).map(segmentProvenance)));
    return requestJson('/api/lap-overlay', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filename: analysisSnapshot?.filename, ...body }),
    });
  }, [analysisSnapshot]);
  // Expert view: other drive files of the same track and layout, usable Garage61 laps, and a file's lap list.
  const overlayFiles = useMemo(() => {
    const current = files.find((item) => item.name === analysisSnapshot?.filename);
    if (!current) return [];
    const here = comparisonContext(current);
    const stamp = (name) => { const found = /(\d{4})-(\d{2})-(\d{2}) (\d{2})-(\d{2})/.exec(name); return found ? `${found[1]}-${found[2]}-${found[3]} ${found[4]}:${found[5]}` : name; };
    return files.filter((item) => item.name !== current.name && isSelectableRecording(item)
      && comparisonContext(item).track === here.track && comparisonContext(item).config === here.config)
      .map((item) => ({ name: item.name, label: `${stamp(item.name)} · ${item.car_name || ''}` }));
  }, [files, analysisSnapshot?.filename]);
  const overlayReferences = useMemo(() => externalReferences.filter((item) => item.usable !== false && item.compatible !== false && item.name)
    .map((item) => ({ name: item.name, label: `${item.driver_name || '드라이버'} · ${item.lap_time || ''}${item.car_name ? ` · ${item.car_name}` : ''}` })), [externalReferences]);
  const loadFileLaps = useCallback((filename) => requestJson(`/api/file-laps?filename=${encodeURIComponent(filename)}`), []);
  // Garage61 laps the practice card can ask for: the ones chosen on screen, else the recommended ones.
  const practiceGarage61Refs = selectedExternalReferences.length ? selectedExternalReferences
    : (externalReferenceStatus?.recommended_selection || []).slice(0, externalReferenceStatus?.display_limit || externalReferenceStatus?.max_selection || 9);
  // Garage61 fast laps for the practice card: the mode on screen, or their composite when the screen shows the local lap.
  const externalCornerLoader = useMemo(() => (analysisSnapshot?.references?.length
    ? cornerWindowLoader(analysisSnapshot.referenceMode && analysisSnapshot.referenceMode !== 'LOCAL' ? analysisSnapshot.referenceMode : 'AGGREGATE')
    : null), [analysisSnapshot, cornerWindowLoader]);
  const tableCornerLoader = useMemo(() => (analysisSnapshot ? cornerWindowLoader(analysisSnapshot.referenceMode || 'LOCAL') : null), [analysisSnapshot, cornerWindowLoader]);


  // Accept a calculated workspace selection while retaining the existing SSE,
  // collector, experiment and browser preference lifecycle.
  const adoptDesktopAnalysis = (sessionData, result) => {
    const payload = result.analysisResult || sessionData.analysisResult;
    if (!payload) return;
    ownerEpochRef.current += 1; promptRef.current = null; setModeChangePrompt(null);
    const filename = sessionData.filename;
    const changedFile = filename !== selectedFileRef.current;
    const nextDraft = changedFile ? readDraft(filename) : null;
    const nextFeedback = nextDraft ? { feedbackPhase: nextDraft.feedbackPhase || '', feedbackSpeed: nextDraft.feedbackSpeed || '',
      feedbackSymptom: nextDraft.feedbackSymptom || '', setupMode: nextDraft.setupMode || 'EXPLORE', userFeedback: nextDraft.userFeedback || '' }
      : { feedbackPhase, feedbackSpeed, feedbackSymptom, setupMode, userFeedback };
    analysisRequestRef.current.controller?.abort();
    if (changedFile) restoreFileDraft(filename);
    selectedFileRef.current = filename;
    setSelectedFile(filename);
    const refs = sessionData.external || [];
    const mode = refs.length > 1 ? 'AGGREGATE' : refs.length ? 'SINGLE' : 'LOCAL';
    setSelectedExternalReferences(refs); setReferenceMode(mode);
    setTargetLap(String(sessionData.defaultTarget));
    setReferenceLap(sessionData.defaultReference == null ? '' : String(sessionData.defaultReference));
    setTargetLapManual(true); setReferenceLapManual(sessionData.reference_selection !== 'AUTO');
    setSessionMode(payload.session_policy?.session_mode || initialModeForFile(sessionData.session));
    setAnalysis(payload); setDetail(null); setLoading(false); setError(''); setNewFileNotice('');
    const suppliedIntent = sessionData.requestIntent || result.requestIntent;
    const legacyEquivalent = !suppliedIntent && !sessionData.reference_filename && !sessionData.reference_selection
      && !sessionData.reference_source && !changedFile && analysisSnapshot?.requestIntent?.pipeline === 'analyze';
    const requestIntent = suppliedIntent ? canonicalAnalysisIntent(suppliedIntent) : legacyEquivalent ? canonicalAnalysisIntent({
      ...analysisSnapshot.requestIntent, targetLap: sessionData.defaultTarget, targetSelection: 'MANUAL', referenceLap: sessionData.defaultReference,
      targetRange: parseLapChoice(sessionData.defaultTarget, payload.laps || []).range,
      referenceRange: parseLapChoice(sessionData.defaultReference, payload.laps || []).range,
      targetSegment: parseLapChoice(sessionData.defaultTarget, payload.laps || []).provenance,
      referenceSegment: parseLapChoice(sessionData.defaultReference, payload.laps || []).provenance,
      referenceSelection: sessionData.defaultReference == null ? 'AUTO' : 'MANUAL', referenceFilename: null }) : null;
    const resolvedSelection = { ...(sessionData.resolvedSelection || { filename, targetLap: sessionData.defaultTarget,
      targetRange: sessionData.target_sample_range || payload.comparison?.target_sample_range,
      referenceLap: sessionData.defaultReference, referenceRange: sessionData.reference_sample_range || sessionData.personalReference?.sample_range,
      referenceFilename: sessionData.reference_filename || filename }) };
    resolvedSelection.targetSegment = { ...selectionProvenance(sessionData, 'target'), ...comparisonSegment(result, 'target'), ...segmentProvenance(resolvedSelection.targetSegment) };
    resolvedSelection.referenceSegment = { ...selectionProvenance(sessionData, 'reference'), ...comparisonSegment(result, 'reference'), ...segmentProvenance(resolvedSelection.referenceSegment) };
    intentRef.current = requestIntent || null;
    setAnalysisSnapshot({ ...(requestIntent || {}), filename, ...nextFeedback, referenceMode: mode, references: refs,
      targetLap: requestIntent?.targetLap ?? sessionData.defaultTarget, referenceLap: requestIntent?.referenceLap ?? null,
      referenceFilename: requestIntent?.referenceFilename, referenceSelection: requestIntent?.referenceSelection,
      referenceSource: sessionData.reference_source, requestIntent, resolvedSelection, verified: Boolean(requestIntent)
        && selectorSupports(game, resolvedSelection.targetSegment) && selectorSupports(game, resolvedSelection.referenceSegment) });
    setTargetLap(resolvedSelection.targetRange ? lapChoice({ ...resolvedSelection.targetSegment, lap_number: resolvedSelection.targetLap, sample_range: resolvedSelection.targetRange }) : String(sessionData.defaultTarget));
    setReferenceLap(resolvedSelection.referenceRange ? lapChoice({ ...resolvedSelection.referenceSegment, lap_number: resolvedSelection.referenceLap, sample_range: resolvedSelection.referenceRange }) : String(sessionData.defaultReference ?? ''));
    setTargetLapManual(requestIntent ? requestIntent.targetLap != null : true);
    setReferenceLapManual(requestIntent ? requestIntent.referenceSelection !== 'AUTO' : sessionData.reference_selection !== 'AUTO');
    if (requestIntent) { setSessionMode(requestIntent.sessionMode); setPitRule(requestIntent.pitRule); }
    // Keep the accepted comparison visible while the normal collection policy
    // checks whether this recording needs more matching references.
    const owner = captureOwner();
    void loadExternalReferences(filename, false, owner).then(referencePayload => { if (owner() && referencePayload) return maybeStartGarage61Collection(filename, referencePayload, owner); });
  };

    return {
      analysisProgress, retryInitialization,
      adoptDesktopAnalysis,
      activeTab, activeTrial, analysis, analysisIsCurrent, analysisSnapshot, applyExternalReferences,
      beginTrial, canAttachTrial, canStartTrial, cancelGarage61Collection, classification,
      cleanSectionOnly, comparison, comparisonCorners, comparisonPath, comparisonTrace, completeTrial,
      confirmSessionModeChange, controlsExpanded, currentContext, detail, detailLoading,
      displayComparison, displayPriorities, error, externalCornerLoader, externalReferenceAnalysis,
      externalReferenceStatus, externalReferences, feedbackPhase, feedbackSpeed, feedbackSymptom,
      fileIndex, files, garage61ApiStatus, garage61Collector, garage61CollectorLoading, garage61Preference, goal,
      handleExperimentStored, handleFileChange, handleReferenceLapChange, handleSessionModeChange,
      handleTargetLapChange, hasExternalTrace, hoverHelpEnabled, initialLoading, lapRange,
      loadComparisonDetail, loadFileLaps, loadMemory, loading, localCornerLoader, memorySessions,
      memoryStatus, modeChangePrompt, navigateToSection, newFileNotice, overlayFiles, overlayLoader,
      overlayReferences, patchTrial, pendingReferences, pickedLaps, pitRule, practiceGarage61Refs,
      quality, referenceLap, referenceLapManual, referenceMode, refreshExternalReferences,
      requestedCorner, resetAutoLapSelection, runAnalysis, selectTab, selectedAssignedMode,
      selectedExternalReferences, selectedFile, selectedFileEntry, selectedFileRef, selectedStoredModes,
      session, sessionMode, setControlsExpanded, setError, setFeedbackPhase: ownedSetter(setFeedbackPhase), setFeedbackSpeed: ownedSetter(setFeedbackSpeed),
      setFeedbackSymptom: ownedSetter(setFeedbackSymptom), setGoal, setLapRange, setModeChangePrompt: prompt => { if (!prompt) promptRef.current = null; setModeChangePrompt(prompt); }, setPendingReferences, setPitRule: ownedSetter(setPitRule),
      setReferenceLapManual: ownedSetter(setReferenceLapManual), setReferenceMode: ownedSetter(setReferenceMode), setSelectedExternalReferences: ownedSetter(setSelectedExternalReferences), setSetupMode: ownedSetter(setSetupMode),
      setTargetLapManual: ownedSetter(setTargetLapManual), setUserFeedback: ownedSetter(setUserFeedback), setupMode, startGarage61Collection, status, tableCornerLoader,
      targetLap, targetLapManual, toggleExternalReference, toggleHoverHelp, trialHistory, userFeedback,
      wantsExternalComparison, workflow
    };
}
