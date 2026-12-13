import { useEffect, useRef } from 'react';

export function buttonSocket(apiBase, capture = false) {
  const url = new URL('/api/live-coach/buttons/input', apiBase);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  if (capture) url.searchParams.set('capture', 'true');
  return new WebSocket(url);
}

export async function buttonRequest(apiBase, path = '', body, signal) {
  const options = body === undefined ? { signal } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  };
  const response = await fetch(`${apiBase}/api/live-coach/buttons${path}`, options);
  if (response.status === 404) throw new Error('앱과 실행창을 닫고 실행.bat로 다시 실행하세요.');
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.detail || '무전 버튼 요청을 처리하지 못했습니다.'), { status: response.status });
  return data;
}

export function useButtonRadio(apiBase, enabled, audio, status, phase, onError, recordDelivery, ownership) {
  const latest = useRef(null);
  // A render-observed change consumes ownership permanently, including ABA.
  // The caller supplies the existing confirmed voice selection, never a guess
  // made from a response that happened to arrive after the selection changed.
  const identity = JSON.stringify([apiBase, enabled, !audio.standby, status?.connected, status?.snapshot?.run_id,
    phase, !!audio.applied?.muted, audio.applied?.volume === 0,
    ownership?.game, ownership?.selectionReady, ownership?.selectionGeneration, ownership?.selectionIdentity]);
  const lifetime = useRef({ identity, generation: 0 });
  if (lifetime.current.identity !== identity) lifetime.current = { identity, generation: lifetime.current.generation + 1 };
  latest.current = { audio, status, phase, onError, recordDelivery, ownership, generation: lifetime.current.generation };
  const owner = !audio.standby;
  useEffect(() => {
    if (!enabled || !owner) return undefined;
    let socket, reconnect, pending, closed = false;
    async function answer(event) {
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      const issued = latest.current;
      const generation = issued.generation;
      const selection = issued.ownership;
      const knownRun = typeof event.run === 'string' && event.run.length > 0 && issued.status?.snapshot?.run_id === event.run;
      const confirmed = selection?.selectionReady === true && ['iracing', 'lmu'].includes(selection.game)
        && Number.isFinite(selection.selectionGeneration) && typeof selection.selectionIdentity === 'string' && selection.selectionIdentity.length > 0
        && (!event.game || event.game === selection.game);
      const until = Date.now() + 5000;
      const delivery = { event_id: 'button:' + event.ticket, run_id: event.run, key: 'radio_button', engineer: 'coach' };
      let reported = false, terminal = false;
      const report = (state, reason = '') => {
        if (terminal) return;
        terminal = ['completed', 'failed', 'cancelled', 'expired', 'muted', 'not_played', 'interrupted'].includes(state);
        reported = true;
        issued.recordDelivery({ ...delivery }, state, reason);
      };
      const valid = () => !closed && !controller.signal.aborted && latest.current.phase === 'idle'
        && latest.current.generation === generation && knownRun
        && latest.current.status?.snapshot?.run_id === event.run
        && latest.current.status?.connected !== false && !latest.current.audio.standby;
      const playable = () => valid() && confirmed && latest.current.status?.connected === true
        && !latest.current.audio.applied?.muted && latest.current.audio.applied?.volume !== 0;
      try {
        while (valid() && latest.current.audio.isPriorityBlocked?.() && Date.now() < until) {
          await new Promise(resolve => setTimeout(resolve, 75));
        }
        if (!valid()) { report('cancelled', 'state_changed'); return; }
        if (Date.now() >= until) { report('expired', 'start_deadline'); return; }
        const playback = latest.current.audio.applied;
        if (playback?.muted || playback?.volume === 0) { report('muted', 'volume_or_mute'); return; }
        const requested = Date.now();
        const result = await buttonRequest(apiBase, '/play', { ticket: event.ticket }, controller.signal);
        delivery.button_request = result.button_request;
        delivery.dropped_parts = result.missing.length;
        const deadline = Math.min(until, requested + result.remaining_ms);
        const sameRun = () => valid() && result.run === event.run;
        if (!sameRun()) { report('cancelled', 'state_changed'); return; }
        if (Date.now() >= deadline) { report('expired', 'start_deadline'); return; }
        if (!result.parts.length) {
          const noData = result.button_request?.missing_data?.length > 0 && result.button_request?.missing_audio === 0;
          report('cancelled', noData ? 'data_unavailable' : 'audio_unavailable');
          latest.current.onError(noData ? '이 질문에 답할 현재 주행 정보가 부족합니다.' : '지금 읽을 주행 정보나 준비된 음성이 없습니다.');
          return;
        }
        if (!playable()) { report('cancelled', 'state_changed'); return; }
        delivery.text = result.spoken.join(' ').slice(0, 2000);
        const started = await latest.current.audio.play(result.parts, 'audio/mpeg', {
          priority: 1, valid: () => sameRun() && playable(), whilePlaying: () => sameRun() && playable(), startDeadline: deadline, signal: controller.signal,
          onStatus: report, confirmAudible: true,
        });
        if (!started && !reported) report('cancelled', 'playback_declined');
      } catch (failure) {
        if (!valid()) { report('cancelled', 'state_changed'); return; }
        if (failure.status === 410) { report('expired', 'request_no_longer_current'); return; }
        report('failed', 'button_request_failed');
        latest.current.onError(failure.message);
      }
    }
    function connect() {
      socket = buttonSocket(apiBase);
      socket.onmessage = ({ data }) => {
        if (closed) return;
        const event = JSON.parse(data);
        if (event.ticket) answer(event);
        else if (event.error) latest.current.onError(event.error);
      };
      socket.onclose = () => { if (!closed) reconnect = setTimeout(connect, 2000); };
    }
    connect();
    return () => { closed = true; pending?.abort(); clearTimeout(reconnect); socket.close(); };
  }, [apiBase, enabled, owner]);
}
