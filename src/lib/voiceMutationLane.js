import { useMemo, useSyncExternalStore } from 'react';

export const VOICE_SELECTION_TIMEOUT_MS = 60000;
export const VOICE_MUTATION_BUSY = '진행 중인 음성팩 작업이 끝난 뒤 다시 시도해 주세요.';
export const VOICE_CONFIRMATION_DELAY = '목소리 적용 응답이 지연되고 있습니다. 이전 요청이 끝나면 대기 중인 설정을 적용합니다.';
export const VOICE_CONFIRMATION_UNKNOWN = '이전 목소리 요청의 완료를 확인하지 못해 미리듣기를 사용할 수 없습니다. 주행을 마친 뒤 앱과 실행창을 닫아 백엔드를 다시 시작하고 화면을 다시 여세요. 화면 새로고침만으로는 확인되지 않습니다.';

// A page session owns one ordering domain per API, outside game subtree remounts.
// Never release it on timeout, unmount or abort: the server may still mutate.
const lanes = new Map();
export function createVoiceMutationLane() {
  let active = null, queued = null, version = 0;
  let snapshot = { busy: false, delayed: false, uncertain: false, selectionVersion: 0, operation: null };
  const listeners = new Set();
  const publish = patch => {
    snapshot = { ...snapshot, ...patch, busy: Boolean(active || queued) };
    listeners.forEach(listener => listener());
  };
  const finishQueued = () => {
    if (queued) { queued.resolve({ cancelled: true }); queued = null; }
  };
  const drain = () => {
    if (active || !queued) return;
    const job = queued; queued = null; start(job);
  };
  const start = job => {
    active = job;
    if (job.kind !== 'install') version += 1;
    const started = Date.now();
    publish({ delayed: false, selectionVersion: version,
      operation: { kind: job.kind, state: 'RUNNING', stage: job.kind === 'selection' ? 'applying' : 'checking', observedAt: started } });
    const timer = job.kind === 'install' ? null : setTimeout(() => publish({ delayed: true }), VOICE_SELECTION_TIMEOUT_MS);
    const finish = (value, failure) => {
      clearTimeout(timer); active = null;
      publish({ delayed: false, operation: { ...snapshot.operation, state: failure ? 'FAILED' : 'COMPLETE',
        ...(failure ? { error: failure.message } : {}), elapsed_s: (Date.now() - started) / 1000 } });
      if (failure) job.reject(failure); else job.resolve(value);
      // The old caller's ownership checks run before the next mutation starts.
      Promise.resolve().then(drain);
    };
    try { Promise.resolve(job.action()).then(value => finish(value), failure => finish(null, failure)); }
    catch (failure) { finish(null, failure); }
  };
  const job = (owner, kind, action) => {
    let resolve, reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return { owner, kind, action, resolve, reject, promise };
  };
  const lane = {
    snapshot: () => snapshot,
    subscribe: listener => { listeners.add(listener); return () => listeners.delete(listener); },
    uncertain: () => publish({ uncertain: true }),
    // Only a rejected transport is ambiguous. A received HTTP error or invalid
    // response body is terminal for ordering and permits a deliberate retry.
    request: async (url, init) => {
      try { return await fetch(url, init); }
      catch (failure) { lane.uncertain(); throw failure; }
    },
    run: (kind, action) => {
      if (active || queued) return Promise.reject(new Error(VOICE_MUTATION_BUSY));
      const next = job(null, kind, action); start(next); return next.promise;
    },
    schedule: (owner, action) => {
      finishQueued();
      queued = job(owner, 'selection', action);
      const promise = queued.promise;
      publish(active ? {} : { operation: { kind: 'selection', state: 'RUNNING', stage: 'applying', observedAt: Date.now() } });
      // StrictMode can release a discarded owner before its first HTTP write.
      Promise.resolve().then(drain);
      return promise;
    },
    release: owner => {
      if (queued?.owner === owner) { finishQueued(); publish({}); }
    },
  };
  return lane;
}

export function getVoiceMutationLane(apiBase) {
  if (!lanes.has(apiBase)) lanes.set(apiBase, createVoiceMutationLane());
  return lanes.get(apiBase);
}

export function useVoiceMutationLane(apiBase) {
  const lane = useMemo(() => getVoiceMutationLane(apiBase), [apiBase]);
  const state = useSyncExternalStore(lane.subscribe, lane.snapshot, lane.snapshot);
  return [lane, state];
}
