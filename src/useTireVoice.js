import { useEffect, useRef } from 'react';
import { createRadioAttempt } from './lib/radioDiagnostics';

const BACKOFF = [250, 1000];
const identity = event => JSON.stringify([event.id, event.run_id ?? null, event.key, event.text, !!event.post_pit]);

// Reservation protects asynchronous preparation. Only a native started callback
// consumes the event, and every retry keeps the first observed expiry.
export default function useTireVoice(apiBase, game, output, { busy = false, recordDelivery, postPit = true,
  runId, selectionIdentity = '' } = {}, fetcher = fetch) {
  const live = useRef({}); live.current = { output, busy, recordDelivery, postPit };
  const records = useRef(new Map()), owner = useRef(null), serial = useRef(0);
  const settings = output.applied || output;
  const ownerKey = JSON.stringify([apiBase, game, !!output.standby, settings.outputId, runId, selectionIdentity,
    !!settings.muted, settings.volume > 0, busy, postPit]);
  if (owner.current?.key !== ownerKey) owner.current = { key: ownerKey };
  const host = owner.current;
  useEffect(() => {
    let active = true, timer, flight, view = null, observed = 0;
    const eventRecords = records.current;
    const current = () => active && owner.current === host && !live.current.output.standby;
    const url = path => `${apiBase}/api/tire-overlay${path}?game=${game}`;
    const valid = record => {
      const audio = live.current.output.applied || live.current.output;
      return current() && !live.current.busy && (!record.event.post_pit || live.current.postPit)
        && view?.voice_enabled && view?.running && view?.voice_event?.quiet
        && identity(view.voice_event) === record.identity && Date.now() - observed < 1800
        && Date.now() < record.localExpires && !audio.muted && audio.volume > 0
        && !live.current.output.isPriorityBlocked?.();
    };
    const accept = result => {
      view = result; observed = Date.now();
      const event = view?.voice_event;
      if (!event) return null;
      const key = `${game}:${event.id}`, expires = observed + Math.max(0, event.remaining_s || 0) * 1000;
      let record = eventRecords.get(key);
      if (!record) {
        record = { event, identity: identity(event), localExpires: expires, attempts: 0, retryAt: 0 };
        eventRecords.set(key, record);
      } else {
        record.localExpires = Math.min(record.localExpires, expires);
        // Reusing an id with another numerical/run identity cannot renew it.
        if (record.identity !== identity(event)) record.invalid = true;
      }
      if (eventRecords.size > 256) for (const [id, old] of eventRecords) {
        if (old !== record && !old.reservation && Date.now() >= old.localExpires) eventRecords.delete(id);
      }
      return record;
    };
    const refresh = async () => {
      if (!active) return;
      const controller = new AbortController(); flight = controller;
      const deadline = setTimeout(() => controller.abort(), 4000);
      let record, attempt;
      const release = retry => {
        if (!attempt || record.reservation !== attempt) return;
        record.reservation = null;
        if (retry && !record.consumed && !record.invalid && record.attempts <= BACKOFF.length && valid(record)) {
          record.retryAt = Date.now() + BACKOFF[record.attempts - 1];
        }
      };
      try {
        const response = await fetcher(url(''), { signal: controller.signal });
        const result = await response.json();
        if (!active || !response.ok || result.version !== 1) return;
        record = accept(result);
        const audio = live.current.output;
        if (!record || record.invalid || record.consumed || record.missing || record.reservation
          || record.attempts > BACKOFF.length || Date.now() < record.retryAt
          || !valid(record) || audio.audioBusy?.() || audio.isPlaying) return;
        attempt = { host, controller, started: false, terminal: false };
        record.reservation = attempt; record.attempts += 1;
        const reserved = () => record.reservation === attempt && !record.invalid && !record.consumed && valid(record);
        const event = record.event;
        const rendered = await fetcher(url(`/voice/${encodeURIComponent(event.id)}/render`), { signal: controller.signal });
        const clip = await rendered.json();
        if (!rendered.ok || !reserved()) return;
        if (clip.missing_prepared_audio) { record.missing = true; return; }
        if (clip.event?.id !== event.id || !clip.event.quiet || !clip.audio_base64
          || (event.run_id && clip.event.run_id !== event.run_id)
          || (runId && clip.event.run_id !== runId)) return;
        // Recheck at the server after preparation; a new context or recovered
        // tire state invalidates an event before any sound starts.
        const checked = await fetcher(url(''), { signal: controller.signal });
        const checkedView = await checked.json();
        if (!active || !checked.ok || checkedView.version !== 1) return;
        accept(checkedView);
        if (!reserved() || live.current.output.audioBusy?.() || live.current.output.isPlaying) return;
        const diagnostics = createRadioAttempt(game, ++serial.current);
        const played = await live.current.output.play(clip.audio_base64, clip.audio_mime || 'audio/mpeg', {
          signal: controller.signal, channel: 'pitwall', priority: 0, interrupt: false,
          diagnostics, valid: reserved, workloadValid: reserved, startDeadline: record.localExpires,
          onStatus: (status, reason, playback) => {
            if (!current() || record.reservation !== attempt || attempt.terminal) return;
            if (status === 'started') {
              if (attempt.started || record.consumed) return;
              attempt.started = true; record.consumed = true;
              fetcher(url(`/voice/${encodeURIComponent(event.id)}/ack`), { method: 'POST' }).catch(() => {});
            }
            live.current.recordDelivery?.({ event_id: event.id, run_id: clip.event.run_id || `tire-${game}`, key: `tire_${event.key}`,
              engineer: 'coach', text: event.text, ...(playback ? { playback } : {}) }, status, reason);
            if (['failed', 'cancelled', 'not_played', 'completed', 'interrupted'].includes(status)) {
              attempt.terminal = true; release(!attempt.started);
            }
          },
        });
        if (played === false && !attempt.started) release(true);
      } catch { release(true); /* Unavailable tire services never stall other radio. */ }
      finally {
        clearTimeout(deadline);
        if (record?.reservation === attempt && attempt && !attempt.started) release(true);
        if (flight === controller) flight = null;
        if (active) {
          const retry = record?.retryAt;
          timer = setTimeout(refresh, retry > Date.now() ? Math.min(1000, retry - Date.now()) : 1000);
        }
      }
    };
    refresh();
    return () => {
      active = false; clearTimeout(timer); flight?.abort();
      for (const record of eventRecords.values()) if (record.reservation?.host === host) {
        record.reservation.controller.abort(); record.reservation = null;
      }
    };
  }, [apiBase, game, fetcher, host, runId]);
}
