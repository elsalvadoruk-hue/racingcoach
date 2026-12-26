import { useEffect, useRef } from 'react';
import { initialModeForFile } from './analysisShared';
import { API_BASE } from './analysisClient';
import { isSelectableRecording } from '../lib/recordingFiles';

export function useTelemetryEvents({
  initialLoading, activeTrialRef, analysisRequestRef, loadExternalReferences, loadFiles, loadStatus,
  maybeStartGarage61Collection, restoreFileDraft, runAnalysisRef, selectedFileRef, sessionMode,
  setAnalysis, setError, setLoading, setNewFileNotice, setPitRule, setReferenceLap,
  setReferenceLapManual, setSelectedFile, setSessionMode, setStatus, setTargetLap, setTargetLapManual,
  signatureRef, waitingFileRef, captureOwner
}) {
  const failedRef = useRef({ signature: '', count: 0, until: 0 });
  useEffect(() => {
    let eventSource = null, polling = null, cancelled = false, generation = 0, inFlight = false;
    const controllers = new Set();
    let pendingEvent = null;
    const issue = () => {
      const ticket = ++generation, controller = new AbortController();
      let owner = captureOwner?.();
      const selected = selectedFileRef.current;
      controllers.add(controller);
      return { signal: controller.signal,
        current: () => !cancelled && !controller.signal.aborted && ticket === generation && (owner ? owner() : selectedFileRef.current === selected),
        adopt: () => { owner = captureOwner?.() || (() => true); },
        close: () => controllers.delete(controller) };
    };
    const handleStatus = async (payload, operation) => {
      if (!operation.current()) return;
      const telemetry = payload?.telemetry;
      if (!telemetry) return;
      setStatus(payload);
      if (initialLoading) return;
      if (telemetry.retryable) {
        waitingFileRef.current = telemetry.file_name;
        await loadFiles(operation); return;
      }
      const unlocked = waitingFileRef.current === telemetry.file_name;
      waitingFileRef.current = '';
      const signature = JSON.stringify(telemetry.file_signature || []);
      if (!(unlocked || (signatureRef.current ? signature !== signatureRef.current : telemetry.file_name !== selectedFileRef.current))) {
        if (!signatureRef.current) signatureRef.current = signature;
        return;
      }
      // The 10-second poll sees the same file again. One that cannot be analysed is retried ever more rarely.
      const failed = failedRef.current;
      if (!unlocked && failed.signature === signature && Date.now() < failed.until) return;
      const previousFile = selectedFileRef.current;
      const refreshedFiles = await loadFiles(operation);
      if (!operation.current()) return;
      const fileEntry = refreshedFiles.find(item => item.name === telemetry.file_name);
      if ((fileEntry && !isSelectableRecording(fileEntry)) || !isSelectableRecording(telemetry)) return;
      if (activeTrialRef.current) { signatureRef.current = signature; setNewFileNotice(telemetry.file_name); return; }
      analysisRequestRef.current.controller?.abort();
      setLoading(true); setSelectedFile(telemetry.file_name); selectedFileRef.current = telemetry.file_name;
      operation.adopt();
      restoreFileDraft(telemetry.file_name);
      const nextMode = initialModeForFile(fileEntry), nextPitRule = nextMode === 'ENDURANCE' ? 'CONCURRENT' : 'NOT_APPLICABLE';
      const references = await loadExternalReferences(telemetry.file_name, true, operation.current);
      if (!operation.current()) return;
      const runner = runAnalysisRef.current;
      if (runner) {
        const result = await runner({ includeAI: false, quiet: true, filename: telemetry.file_name,
          sessionModeOverride: nextMode, pitRuleOverride: nextPitRule, persistMemory: false, forceAutoLaps: true,
          authorize: operation.current,
          externalReferencesOverride: (references.applied_selection || references.recommended_selection || []).slice(0, references.display_limit || references.max_selection || 9) });
        if (!operation.current()) return;
        if (!result) {
          const count = failed.signature === signature ? failed.count + 1 : 1;
          failedRef.current = { signature, count, until: Date.now() + Math.min(600000, 60000 * 3 ** (count - 1)) };
          setLoading(false); setSelectedFile(previousFile); selectedFileRef.current = previousFile; restoreFileDraft(previousFile);
          operation.adopt();
          if (previousFile) await loadExternalReferences(previousFile, true, operation.current);
          return;
        }
        failedRef.current = { signature: '', count: 0, until: 0 };
        signatureRef.current = signature;
        setSessionMode(nextMode); setPitRule(nextPitRule); setTargetLapManual(false); setReferenceLapManual(false);
      }
      if (operation.current()) void maybeStartGarage61Collection(telemetry.file_name, references);
    };
    const poll = async () => {
      if (inFlight || cancelled || pendingEvent?.current()) return;
      inFlight = true;
      const operation = issue();
      try {
        const payload = await loadStatus(operation);
        if (operation.current()) await handleStatus(payload, operation);
      } catch { /* Preserve the last valid state and retry the current poll. */ }
      finally { operation.close(); inFlight = false; }
    };
    const startPolling = () => { if (!cancelled && !polling) polling = window.setInterval(poll, 10000); };
    try {
      eventSource = new EventSource(`${API_BASE}/api/events`);
      eventSource.onmessage = event => {
        let payload;
        try { payload = JSON.parse(event.data); } catch { return; }
        const telemetry = payload?.telemetry;
        if (!telemetry?.file_name) return;
        const key = JSON.stringify([telemetry.file_name, telemetry.file_signature, !!telemetry.retryable]);
        if (pendingEvent?.key === key && pendingEvent.current()) return;
        const operation = issue();
        pendingEvent = { key, current: operation.current };
        void handleStatus(payload, operation).catch(() => {}).finally(() => {
          if (pendingEvent?.current === operation.current) pendingEvent = null;
          operation.close();
        });
      };
      eventSource.onerror = () => { eventSource?.close(); startPolling(); };
    } catch { startPolling(); }
    return () => {
      cancelled = true; generation += 1; eventSource?.close();
      controllers.forEach(controller => controller.abort()); controllers.clear();
      if (polling) window.clearInterval(polling);
    };
  }, [initialLoading, loadExternalReferences, loadFiles, loadStatus, maybeStartGarage61Collection, restoreFileDraft, sessionMode,
    activeTrialRef, analysisRequestRef, runAnalysisRef, selectedFileRef, setAnalysis, setError, setLoading,
    setNewFileNotice, setPitRule, setReferenceLap, setReferenceLapManual, setSelectedFile, setSessionMode,
    setStatus, setTargetLap, setTargetLapManual, signatureRef, waitingFileRef, captureOwner]);
}
