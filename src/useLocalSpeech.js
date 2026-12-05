import { useCallback, useEffect, useRef, useState } from 'react';

export async function localSpeechRequest(apiBase, path = '', body, signal) {
  let response;
  try {
    response = await fetch(`${apiBase}/api/live-coach/local-speech${path}`, body === undefined ? { signal } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
      ...(path === '/deactivate' ? {keepalive:true} : {}),
    });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    // A failed response can follow an applied pit command. Never retry it.
    throw new Error('앱 서버의 응답을 받지 못했습니다. 앱 실행 상태를 확인하세요.'
      + (path === '/utterances' ? ' 피트 명령이었다면 게임에서 반영 여부를 먼저 확인하세요.' : ''), { cause: error });
  }
  let data;
  try {
    data = await response.json();
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error(`로컬 인식기 응답을 읽지 못했습니다 (HTTP ${response.status}). 앱 실행창의 오류를 확인하세요.`, { cause: error });
  }
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '로컬 인식기 요청을 완료하지 못했습니다.');
  return data;
}

const createOwner = () => window.crypto?.randomUUID?.() || `speech-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export default function useLocalSpeech(apiBase, game, standby, onError) {
  const [model, setModelValue] = useState(() => {
    try { return localStorage.getItem('iracing.speech.model.v2') === 'base' ? 'base' : 'sensevoice'; } catch { return 'sensevoice'; }
  });
  const [owner, setOwner] = useState(createOwner);
  const [active, setActive] = useState(false);
  const epoch = useRef(0), mounted = useRef(false), lease = useRef(null), releasing = useRef(null), errors = useRef(onError);
  errors.current = onError;
  const release = useCallback(previous => {
    const request = localSpeechRequest(previous.apiBase, '/deactivate', {owner:previous.owner}).catch(() => {});
    const pending = releasing.current ? Promise.all([releasing.current, request]) : request;
    releasing.current = pending;
    pending.then(() => { if (releasing.current === pending) releasing.current = null; });
    return pending;
  }, []);
  const stop = useCallback(() => {
    epoch.current += 1;
    if (mounted.current) setActive(false);
    const previous = lease.current;
    lease.current = null;
    return previous ? release(previous) : releasing.current || Promise.resolve();
  }, [release]);
  useEffect(() => {
    mounted.current = true;
    // Release the backend lease without changing the saved on/off preference.
    const leave = () => { stop(); };
    window.addEventListener('pagehide',leave);
    return () => { window.removeEventListener('pagehide',leave);mounted.current = false; stop(); };
  }, [stop]);
  useEffect(() => { stop(); }, [apiBase, game, standby, stop]);
  useEffect(() => {
    if (!active) return undefined;
    const current = lease.current, ticket = epoch.current;
    let pending = false, socket, socketUsable = false, lastChallenge = null, closed = false, reconnects = 0;
    const isCurrent = () => !closed && mounted.current && lease.current === current && ticket === epoch.current;
    // Server challenges use socket events, so background browser timer
    // throttling does not silently unload an otherwise enabled recognizer.
    const connect = () => {
      try {
        const url = new URL(`${current.apiBase}/api/live-coach/local-speech/lease`, window.location.href);
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        const candidate = new WebSocket(url);
        socket = candidate; socketUsable = true;
        const valid = () => isCurrent() && socket === candidate;
        const lost = () => { if (valid()) { lastChallenge = null; socketUsable = false; } };
        candidate.onopen = () => {
          if (!valid()) return;
          try { candidate.send(JSON.stringify({owner:current.owner})); }
          catch { lost(); candidate.close(); }
        };
        candidate.onmessage = ({data}) => {
          if (!valid()) return;
          try {
            const value = JSON.parse(data);
            if (typeof value.error === 'string') { stop(); errors.current?.(value.error); return; }
            if (typeof value.lease !== 'string' || !/^[0-9a-f]{24}$/.test(value.lease)) throw new Error('lease');
            candidate.send(JSON.stringify({lease:value.lease}));
            lastChallenge = Date.now(); reconnects = 0;
          } catch { lost(); candidate.close(); }
        };
        candidate.onclose = lost;
        candidate.onerror = () => { lost(); candidate.close(); };
      } catch { socketUsable = false; /* Older servers retain HTTP heartbeat. */ }
    };
    connect();
    const timer = setInterval(() => {
      if (pending || !current || !isCurrent() || (lastChallenge !== null && Date.now() - lastChallenge < 30000)) return;
      pending = true;
      localSpeechRequest(current.apiBase, '/heartbeat', { owner:current.owner }).then(() => {
        // Recover a dropped socket only after the same lease was verified.
        // Bound retries when the server has no websocket endpoint.
        if (isCurrent() && !socketUsable && reconnects < 3) { reconnects += 1; connect(); }
      }).catch(error => {
        if (!mounted.current || lease.current !== current || ticket !== epoch.current) return;
        stop(); errors.current?.(error.message);
      }).finally(() => { pending = false; });
    }, 15000);
    return () => { closed = true; clearInterval(timer); socket?.close(); };
  }, [apiBase, active, owner, stop]);
  const activate = useCallback(async () => {
    const ticket = ++epoch.current;
    if (lease.current) release(lease.current);
    // A stale request can finish after a new preparation. Its release must
    // identify only the old lease, never the newer microphone session.
    const current = {apiBase, owner:createOwner()};
    lease.current = current;
    if (mounted.current) { setOwner(current.owner); setActive(false); }
    if (releasing.current) await releasing.current;
    if (!mounted.current || ticket !== epoch.current) throw new Error('마이크 준비를 취소했습니다.');
    try {
      await localSpeechRequest(apiBase, '/activate', { owner:current.owner, model });
    } catch (error) {
      if (lease.current === current) lease.current = null;
      await release(current);
      throw error;
    }
    if (!mounted.current || ticket !== epoch.current) {
      await release(current);
      throw new Error('마이크 준비를 취소했습니다.');
    }
    setActive(true);
  }, [apiBase, model, release]);
  const setModel = value => {
    if (!['base', 'sensevoice'].includes(value)) return;
    stop(); setModelValue(value);
    try { localStorage.setItem('iracing.speech.model.v2', value); } catch { /* Optional browser preference. */ }
  };
  return { mode: 'local', model, owner, active, activate, stop, setModel };
}
