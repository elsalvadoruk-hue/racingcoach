import { useEffect, useRef } from 'react';

const ownerId = () => window.crypto?.randomUUID?.() || `slip-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const observedBool = read => {
  try { const value = read(); return typeof value === 'boolean' ? value : null; }
  catch { return null; }
};

export function readSlipSafety(value) {
  const focused = observedBool(() => document.hasFocus());
  const audioBusy = observedBool(() => value.audioBusy());
  const urgentBusy = observedBool(() => value.isPriorityBlocked());
  return {
    visible: document.visibilityState === 'visible', focused,
    audio_owner: typeof value.standby === 'boolean' ? !value.standby : null,
    question_idle: value.cloudPhase === 'idle' && value.localPhase === 'idle'
      && value.dialoguePending === false && value.localPreparing === false,
    audio_idle: audioBusy === null ? null : !audioBusy && value.spotterPreparing === false,
    urgent_idle: urgentBusy === null ? null : !urgentBusy,
  };
}

// Report observations only. A finite server lease expires if this page stops
// running; no SDK/audio operation or automatic HUD activation occurs here.
export default function useSlipSafety({apiBase, enabled, game, runId, connected, ...observation}) {
  const latest = useRef(observation), publish = useRef(null);
  latest.current = observation;
  useEffect(() => {
    if (enabled !== true || connected !== true || !['iracing','lmu'].includes(game)
        || typeof runId !== 'string' || !runId) return undefined;
    const identity = {owner:ownerId(), game, run_id:runId};
    let closed = false, leaving = false, token = null, sequence = 0, request = null, retryAt = 0, pending = false, sentSafe = false;
    let expiresAt = 0;
    // Count from request start so network delay cannot extend the lease.
    const expires = (start, result) => start + (Number.isFinite(result.expires_ms)
      ? Math.max(0, Math.min(2000, result.expires_ms)) : 2000);
    const post = async (path, body, signal, keepalive=false) => {
      const response = await fetch(`${apiBase}/api/live-coach/slip-safety/${path}`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal, keepalive,
      });
      if (!response.ok) throw Error('observation rejected');
      return response.json();
    };
    const release = () => {
      const previous = token;
      token = null; expiresAt = 0;
      if (previous) post('release', {...identity,token:previous}, undefined, true).catch(()=>{});
    };
    const flush = async () => {
      if (closed || leaving) return;
      const value = readSlipSafety(latest.current);
      // The game normally owns focus. Hidden companion windows still report
      // microphone/playback transitions; visible=false never grants strict
      // readiness, but a known busy state must continue to veto the visual HUD.
      if (value.audio_owner !== true) {
        release(); request?.abort(); return;
      }
      if (request) {
        pending = true;
        if (sentSafe && (value.question_idle !== true || value.audio_idle !== true
            || value.urgent_idle !== true || value.focused === null)) {
          // Replace an in-flight idle observation immediately. Releasing the
          // lease and backing off would temporarily erase a known busy veto.
          request.slipSuperseded = true;
          request.abort();
        }
        return;
      }
      if (Date.now() < retryAt) return;
      const controller = new AbortController(); request = controller;
      const timer = setTimeout(()=>controller.abort(), 750);
      try {
        const started = Date.now();
        if (!token || started >= expiresAt) {
          // A background timer can wake after expiry. Claim is idempotent
          // for this owner. Preserve sequence and any existing busy veto.
          const result = await post('claim', identity, controller.signal);
          if (closed || leaving || controller.signal.aborted) {
            if (typeof result.token === 'string') post('release', {...identity,token:result.token}, undefined, true).catch(()=>{});
            return;
          }
          if (typeof result.token !== 'string' || !/^[0-9a-f]{32}$/.test(result.token)) throw Error('invalid lease');
          token = result.token;
          expiresAt = expires(started, result);
        }
        // Read again after claim: microphone/audio state can change while the
        // initial request is in flight. Never send its earlier idle snapshot.
        const current = readSlipSafety(latest.current);
        if (current.audio_owner !== true) { release(); return; }
        sentSafe = current.question_idle === true && current.audio_idle === true && current.urgent_idle === true
          && current.focused !== null;
        const sentToken = token;
        const observedAt = Date.now();
        const result = await post('observe', {...identity,token:sentToken,sequence:++sequence,...current},controller.signal);
        if (closed || token !== sentToken) return;
        if (result.accepted !== true) throw Error('observation rejected');
        expiresAt = expires(observedAt, result);
        retryAt = 0;
      } catch {
        if (!controller.slipSuperseded) { release(); retryAt = Date.now()+1000; }
      } finally {
        clearTimeout(timer);
        sentSafe = false;
        if (request === controller) request = null;
        if (pending && !closed) { pending = false; flush(); }
      }
    };
    const visibility = () => { flush(); };
    const leave = () => { leaving = true; release(); request?.abort(); };
    const arrive = () => { leaving = false; flush(); };
    publish.current = flush;
    const timer = setInterval(flush,500);
    document.addEventListener('visibilitychange',visibility);
    window.addEventListener('focus',visibility); window.addEventListener('blur',visibility);
    window.addEventListener('pagehide',leave);
    window.addEventListener('pageshow',arrive);
    flush();
    return () => {
      closed = true; publish.current = null; clearInterval(timer); release(); request?.abort();
      document.removeEventListener('visibilitychange',visibility);
      window.removeEventListener('focus',visibility); window.removeEventListener('blur',visibility);
      window.removeEventListener('pagehide',leave);
      window.removeEventListener('pageshow',arrive);
    };
  },[apiBase,enabled,game,runId,connected]);
  useEffect(()=>{ publish.current?.(); },[observation.cloudPhase,observation.localPhase,observation.dialoguePending,
    observation.localPreparing,observation.standby,observation.spotterPreparing,observation.isPlaying]);
}
