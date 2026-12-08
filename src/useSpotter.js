import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useGame, useGameSettings } from './lib/gameContext';
import { readGameItem, writeGameItem } from './lib/gameStorage';
import { RESUMABLE, MAX_RESUMES, DEFAULT_RATE, informationFits, informationWindow } from './voiceAudio';
import { eventSound, playBeep } from './drillBeeps';
import useVoiceLibrary, { cleanVoiceSettings, voiceSelections } from './lib/voiceLibrary';
import { readAlerts, voiceEventAllowed } from './lib/voiceAlerts';
import { banterObservation } from './banterObservation';
import { createRadioAttempt, radioDiagnostic, createRadioWait, observeRadioWait, snapshotRadioWait, observeRadioPreparation, observeRadioWindow } from './lib/radioDiagnostics';
import { radioSpeechBudget, selectedAudioTiming, speechPlaybackRate } from './lib/radioSpeechTiming';
import { lapAlreadyStarted, rememberLapStart } from './lib/lapDeliveryLedger';
import { safetyAudioClass } from './lib/safetyAudio';

const SETTINGS_KEY = 'iracing.spotter.settings';
export const RADIO_RENDER_TIMEOUT_MS = 8000;
const MAX_PLAYBACK_ATTEMPTS = 3;
const FRAME_FRESH_MS = 600;
const CONNECTION_RECOVERY_MS = 3000;
const CONNECTION_STABLE_MS = 3000;
const CONNECTION_HEALTH_TIMEOUT_MS = 1000;
const CONNECTION_RETRY_MS = 1000;
const PREPARE_HEADERS = { 'Content-Type': 'application/json', Accept: 'application/json; spotter=compact' };
const MISSING_SPOTTER_AUDIO = '스포터 음원을 찾지 못했습니다. 스포터를 껐다 켜서 다시 준비해 주세요.';
export const SPOTTER_VOICES = [['Fenrir', '남성 · 기본'], ['Algieba', '남성'], ['Schedar', '남성'], ['Aoede', '여성']];
const DEFAULT_SETTINGS = { voice: 'Fenrir', formation_calls: 5, repeat_seconds: 3, clear_delay: .15, traffic_enabled: true, pit_box_enabled: false };
const savedSettings = game => {
  try {
    const saved = JSON.parse(readGameItem(SETTINGS_KEY, game));
    return { alerts: readAlerts('spotter', game, saved || {}), voice: SPOTTER_VOICES.some(([name]) => name === saved?.voice) ? saved.voice : 'Fenrir',
      voice_packs: saved?.voice_packs && typeof saved.voice_packs === 'object' && !Array.isArray(saved.voice_packs) ? voiceSelections(saved) : undefined,
      custom_pack: typeof saved?.custom_pack === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}@[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(saved.custom_pack) ? saved.custom_pack : null,
      formation_calls: Number.isInteger(saved?.formation_calls) && saved.formation_calls >= 0 && saved.formation_calls <= 8 ? saved.formation_calls : 5,
      repeat_seconds: [2, 3, 5].includes(saved?.repeat_seconds) ? saved.repeat_seconds : 3,
      clear_delay: [.15, .3, .5].includes(saved?.clear_delay) ? saved.clear_delay : .15,
      traffic_enabled: saved?.traffic_enabled !== false, pit_box_enabled: saved?.pit_box_enabled === true };
  } catch { return { ...DEFAULT_SETTINGS, alerts: readAlerts('spotter', game) }; }
};

const storeSettings = (game, value) => writeGameItem(SETTINGS_KEY, game, JSON.stringify(value));

const occupied = (frame, alerts) => frame.occupied && alerts?.overlap !== false;

function restorePreparedClips(manifest) {
  for (const clip of Object.values(manifest.clips || {})) {
    if (clip.audio_base64 === undefined && clip.variants?.[0]?.audio_base64) {
      clip.audio_base64 = clip.variants[0].audio_base64;
    }
  }
  return manifest;
}

function restoreSpotterFrame(frame, previous) {
  const radio = frame.radio;
  if (!Object.hasOwn(frame, 'settings')) frame.settings = previous?.settings;
  if (!Object.hasOwn(radio, 'traffic')) {
    if (previous?.radio?.traffic) radio.traffic = previous.radio.traffic;
  } else if (radio.traffic === null) {
    delete radio.traffic;
  } else {
    const { columns, rows, ...traffic } = radio.traffic;
    const nearby = rows.map(values => Object.fromEntries(columns.map((key, index) => [key, values[index]])));
    radio.traffic = { ...traffic, nearby, ahead: nearby.find(car => car.side === 'ahead') ?? null,
      behind: nearby.find(car => car.side === 'behind') ?? null };
  }
  return frame;
}
// Optional oval clips never trigger a fetch or synthesis. Older packs keep their side calls.
const overlapClip = (clips, key, audioKey, variant, chooseReviewed) => {
  const clip = (audioKey && clips?.[audioKey]?.audio_base64 ? clips[audioKey] : clips?.[key]);
  if (clip?.reviewed && chooseReviewed) return chooseReviewed(key, clip);
  return clip?.variants?.length ? clip.variants[(variant ?? 0) % clip.variants.length] : clip;
};
// The existing bumper threshold is .7s. Include the car ahead as well as behind.
const closeBattle = frame => Boolean(frame.occupied) || (frame.radio?.traffic?.nearby || []).some(car => car.close === true
  || (typeof car.gap_estimate_s === 'number' && car.gap_estimate_s >= 0 && car.gap_estimate_s <= .7));
const needsClearTraffic = event => event.immediate || event.deferred_lap || event.group === 'control_advice';
export default function useSpotter(apiBase, audioOutput, { busy = false, specialists = true, racePlanEnabled = false, level = 'all', wallAlerts: requestedWallAlerts, recordDelivery, classApproaches } = {}) {
  const wallAlerts = useMemo(() => !requestedWallAlerts || specialists ? requestedWallAlerts
    : Object.fromEntries(Object.keys(requestedWallAlerts).map(key => [key, key === 'race_tire_push' && requestedWallAlerts[key]])), [requestedWallAlerts, specialists]);
  const { selectedGame, activeGame } = useGame();
  const { play, setPriorityGate, cancelPriority, audioBusy, preparePitEntry } = audioOutput;
  const { muted, volume, outputId } = audioOutput.applied || audioOutput;
  // The drill beeps follow the radio's output device and volume without reconnecting the socket.
  const outputRef = useRef(outputId); outputRef.current = outputId;
  const volumeRef = useRef(volume); volumeRef.current = volume ?? 1;
  const mutedRef = useRef(muted); mutedRef.current = Boolean(muted);
  const [enabled, setEnabled] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const planOnly = !enabled && !preparing && racePlanEnabled && specialists;
  const [view, setView] = useState(null);
  const [error, setError] = useState('');
  const [storedSettings, setSettings, storedApplied] = useGameSettings(savedSettings, storeSettings);
  const library = useVoiceLibrary(apiBase);
  const trackSelection = library.trackSelection;
  const settings = cleanVoiceSettings(storedSettings), appliedSettings = cleanVoiceSettings(storedApplied);
  const applied = useRef(appliedSettings); applied.current = appliedSettings;
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [readyGame, setReadyGame] = useState(activeGame);
  const previousGame = useRef(activeGame);
  const [voice, setVoice] = useState(settings.custom_pack || settings.voice);
  const overlapPending = useRef(null);
  const clips = useRef(null), clipsRevision = useRef(null), epoch = useRef(0), mounted = useRef(true);
  // A download/list refresh must not remove the active safety clips. Apply the
  // new library at the next explicit start; voice edits still replace it immediately.
  useEffect(() => {
    const choices = voiceSelections(applied.current);
    if (!Object.keys(choices).length) return undefined;
    const controller = new AbortController(); setSettingsBusy(true);
    // Strict Mode replays mount effects. Let its discarded setup cancel before
    // starting a shared selection operation or sending a settings request.
    Promise.resolve().then(() => controller.signal.aborted ? undefined : trackSelection(() => fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT', signal: controller.signal,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...applied.current, voice_packs: choices }) })
      .then(async response => { const v = await response.json(); if (!response.ok) throw Error(typeof v.detail === 'string' ? v.detail : '저장한 목소리를 적용하지 못했습니다.'); })
    ))
      .catch(e => { if (!controller.signal.aborted) setError(e.message); })
      .finally(() => { if (!controller.signal.aborted) setSettingsBusy(false); });
    return () => controller.abort();
  }, [apiBase, trackSelection]);
  const state = useRef({ active: false }), lastFrame = useRef(0), release = useRef(null);
  const standby = Boolean(audioOutput.standby);
  const preparePitEntryClips = useCallback(() => {
    const clip = clips.current?.pit_enter;
    const takes = clip?.variants?.length ? clip.variants : [clip];
    preparePitEntry?.(takes.map(take => take?.audio_base64));
  }, [preparePitEntry]);
  useEffect(() => {
    if (!enabled || standby || readyGame !== activeGame) return undefined;
    preparePitEntryClips();
    return () => preparePitEntry?.();
  }, [enabled, standby, readyGame, activeGame, preparePitEntryClips, preparePitEntry]);
  const output = useRef(null);
  output.current = { play, muted, volume, busy, specialists, racePlanEnabled, audioBusy, canStartLap: audioOutput.canStartLap, level, wallAlerts, recordDelivery, classApproaches, standby, activeGame,
    playback: audioOutput.applied || audioOutput };
  const alertRevision = useRef(0);
  const reentryStarted = useRef({ run: null, cars: new Map() });
  const rendered = useRef(new Map()), lastView = useRef(0);
  const startedLaps = useRef(new Map());
  const logEvent = useCallback((event, status, reason = '', droppedParts, playback) => {
    rememberLapStart(startedLaps.current, event, status);
    const radio = state.current.radio || {};
    const omitted = droppedParts ?? rendered.current.get(event.id)?.droppedParts;
    const waiting = snapshotRadioWait(event.queueWait);
    output.current.recordDelivery?.({ event_id: event.id, run_id: event.run_id || '', key: event.key,
      backend_version: event.backend_version || null,
      engineer: event.engineer || 'spotter', text: rendered.current.get(event.id)?.spokenText ?? event.spoken_text ?? event.text ?? '', session_time: radio.session_time,
      lap_number: radio.lap_number, distance_pct: radio.distance_pct,
      ...(playback ? { playback } : {}),
      ...(event.connection ? { connection: event.connection } : {}),
      ...(waiting ? { waiting } : {}),
      ...(Number.isInteger(omitted) && omitted >= 0 ? { dropped_parts: omitted } : {}) }, status, reason);
  }, []);
  const radioQueue = useRef(new Map()), heard = useRef(new Set()), rendering = useRef(null), processing = useRef(new Set()), lastCall = useRef(0), resumed = useRef(new Map());
  const playbackFailures = useRef(new Map());
  const pendingPlayback = useRef(new Map());
  const takeCursors = useRef(new Map()), eventTakes = useRef(new Map());
  const chooseReviewed = useCallback((key, clip, id) => {
    if (!clip?.reviewed || !clip.variants?.length) return null;
    if (id && eventTakes.current.has(id)) return eventTakes.current.get(id);
    const index = (takeCursors.current.get(key) || 0) % clip.variants.length;
    const chosen = clip.variants[index]; takeCursors.current.set(key, index + 1);
    if (id) {
      eventTakes.current.set(id, chosen);
      if (eventTakes.current.size > 256) eventTakes.current.delete(eventTakes.current.keys().next().value);
    }
    return chosen;
  }, []);
  // One prepared-only lap request can bypass a slow routine render. This does
  // not change playback priority, safety gates or either event's deadline.
  const lapRendering = useRef(null);
  const shadowSeen = useRef(new Set());
  const cancelRender = useCallback(reason => {
    rendering.current?.cancel(reason);
    lapRendering.current?.cancel(reason);
    eventTakes.current.clear();
    if (!['condition_or_session_changed', 'session_changed'].includes(reason)) {
      for (const pending of pendingPlayback.current.values()) {
        if (pending.cancelled) continue;
        pending.cancelled = true; pending.controller.abort();
        logEvent(pending.event, 'cancelled', reason, undefined, pending.playback);
        pending.logged = true;
      }
    }
  }, [logEvent]);
  const previousWallAlerts = useRef(wallAlerts);
  useEffect(() => {
    const wallChanged = previousWallAlerts.current !== wallAlerts;
    previousWallAlerts.current = wallAlerts;
    alertRevision.current += 1;
    cancelRender('alerts_changed');
    rendered.current.clear();
    if (overlapPending.current && !voiceEventAllowed({ key: overlapPending.current.key }, applied.current.alerts, wallAlerts)) overlapPending.current = null;
    for (const event of radioQueue.current.values()) {
      if (!voiceEventAllowed(event, applied.current.alerts, wallAlerts)) {
        heard.current.add(event.id); radioQueue.current.delete(event.id);
      }
    }
    if (applied.current.alerts?.overlap === false) { cancelPriority?.(3); setPriorityGate?.(false); }
    if (!wallChanged || !(enabled || planOnly) || readyGame !== activeGame) return;
    let cancelled = false;
    fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...applied.current, wall_alerts: wallAlerts }) })
      .then(response => { if (!response.ok) throw new Error('음성 안내 설정을 적용하지 못했습니다.'); })
      .catch(failure => { if (!cancelled && mounted.current) setError(failure.message); });
    return () => { cancelled = true; };
    // Enabling and a game transition apply all values in their existing handlers.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [appliedSettings.alerts, wallAlerts]);
  const disable = useCallback(() => {
    epoch.current += 1;
    cancelRender('spotter_disabled');
    state.current = { active: false };
    overlapPending.current = null;
    for (const event of radioQueue.current.values()) if (!output.current.standby && !heard.current.has(event.id)
      && !pendingPlayback.current.get(event.id)?.logged) logEvent(event, 'cancelled', 'spotter_disabled');
    radioQueue.current.clear(); heard.current.clear(); rendered.current.clear(); playbackFailures.current.clear();
    clearTimeout(release.current);
    cancelPriority?.();
    setEnabled(false); setPreparing(false); setView(null);
  }, [cancelPriority, logEvent, cancelRender]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; epoch.current += 1; cancelRender('page_closed'); overlapPending.current = null; clearTimeout(release.current); cancelPriority?.(); };
  }, [cancelPriority, cancelRender]);
  const enable = async () => {
    if (enabled || preparing) { disable(); return; }
    const ticket = ++epoch.current;
    setError(''); setPreparing(true);
    try {
      if (!clips.current || clipsRevision.current !== library.revision) {
        const response = await fetch(`${apiBase}/api/live-coach/spotter/prepare`, { method: 'POST',
          headers: PREPARE_HEADERS, body: JSON.stringify({ ...applied.current, wall_alerts: output.current.wallAlerts }) });
        const manifest = restorePreparedClips(await response.json());
        if (!response.ok) throw new Error(manifest.detail || '스포터 음성 준비 실패');
        if (!manifest.clips?.test?.audio_base64) throw new Error('스포터 음성을 확인하지 못했습니다.');
        if (!mounted.current || ticket !== epoch.current) return;
        clips.current = manifest.clips;
        clipsRevision.current = library.revision;
        setVoice((manifest.voice || 'Fenrir').replace('ko-KR-Chirp3-HD-', ''));
      } else {
        const response = await fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT',
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...applied.current, wall_alerts: output.current.wallAlerts }) });
        if (!response.ok) throw new Error('스포터 설정을 적용하지 못했습니다.');
        if (!mounted.current || ticket !== epoch.current) return;
      }
      if (mounted.current && ticket === epoch.current) { setReadyGame(activeGame); setEnabled(true); setPreparing(false); }
    } catch (failure) {
      if (mounted.current && ticket === epoch.current) { setError(failure.message); setPreparing(false); }
    }
  };
  const changeSettings = async (patch) => {
    const next = { ...settings, ...patch }, ticket = epoch.current;
    setSettings(next);
    if (selectedGame !== activeGame) return;
    applied.current = next;
    setSettingsBusy(true);
    try {
      if (('voice' in patch && patch.voice !== settings.voice) || ('custom_pack' in patch && patch.custom_pack !== settings.custom_pack) || ('voice_packs' in patch && JSON.stringify(patch.voice_packs) !== JSON.stringify(settings.voice_packs))) {
        // A changed voice/pack owns different bytes and durations. In-flight
        // old responses must lose ownership even if alert settings are equal.
        alertRevision.current += 1;
        cancelRender('voice_changed'); rendered.current.clear();
        // Another voice is another set of clips: fetched now when the spotter is on, at the next start otherwise.
        await library.trackSelection(async () => {
        if (enabled) {
          const response = await fetch(`${apiBase}/api/live-coach/spotter/prepare`, { method: 'POST',
            headers: PREPARE_HEADERS, body: JSON.stringify({ ...next, wall_alerts: output.current.wallAlerts }) });
          const manifest = restorePreparedClips(await response.json());
          if (!response.ok || !manifest.clips?.test?.audio_base64) throw new Error(manifest.detail || '이 목소리의 스포터 음성을 준비하지 못했습니다.');
          if (!mounted.current || ticket !== epoch.current) return;
          clips.current = manifest.clips;
          clipsRevision.current = library.revision;
          if (!output.current.standby) preparePitEntryClips();
        } else {
          clips.current = null;
          const response = await fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...next, wall_alerts: output.current.wallAlerts }) });
          const result = await response.json();
          if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '목소리 선택을 적용하지 못했습니다.');
        }
        });
        setVoice(next.custom_pack || next.voice);
      } else if (enabled) {
        const response = await fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT',
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...next, wall_alerts: output.current.wallAlerts }) });
        if (!response.ok) throw new Error('스포터 설정을 적용하지 못했습니다.');
      }
      if (!mounted.current || ticket !== epoch.current) return;
      setSettings(next); setError('');
    } catch (failure) {
      if (mounted.current && ticket === epoch.current) { setSettings(settings); setError(failure.message); }
    }
    finally { if (mounted.current) setSettingsBusy(false); }
  };
  useEffect(() => {
    if (previousGame.current === activeGame) return;
    previousGame.current = activeGame;
    cancelRender('game_changed');
    const ticket = ++epoch.current;
    setReadyGame(null); clips.current = null; state.current = { active: false };
    overlapPending.current = null; radioQueue.current.clear(); heard.current.clear(); rendered.current.clear(); playbackFailures.current.clear();
    clearTimeout(release.current); cancelPriority?.(); setView(null);
    const apply = async () => {
      setSettingsBusy(true);
      try {
        const response = await library.trackSelection(() => fetch(`${apiBase}/api/live-coach/spotter/settings`, { method: 'PUT',
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...applied.current, wall_alerts: output.current.wallAlerts }) }));
        if (!response.ok) throw new Error('스포터 설정을 적용하지 못했습니다.');
        if (!mounted.current || ticket !== epoch.current) return;
        if (enabled) {
          const prepared = await fetch(`${apiBase}/api/live-coach/spotter/prepare`, { method: 'POST',
            headers: PREPARE_HEADERS, body: JSON.stringify({ ...applied.current, wall_alerts: output.current.wallAlerts }) });
          const manifest = restorePreparedClips(await prepared.json());
          if (!prepared.ok || !manifest.clips?.test?.audio_base64) throw new Error('스포터 음성을 확인하지 못했습니다.');
          if (!mounted.current || ticket !== epoch.current) return;
          clips.current = manifest.clips;
          clipsRevision.current = library.revision;
        }
        if (mounted.current && ticket === epoch.current) { setVoice(applied.current.custom_pack || applied.current.voice); setReadyGame(activeGame); setError(''); }
      } catch (failure) {
        if (mounted.current && ticket === epoch.current) { setError(failure.message); setEnabled(false); }
      } finally { if (mounted.current && ticket === epoch.current) { setSettingsBusy(false); setPreparing(false); } }
    };
    apply();
    // Enabling and edits use their own explicit handlers; this effect resends only on a game transition.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeGame, apiBase, cancelPriority]);
  const announce = useCallback(async (key, valid, variant = null, onStatus, audioKey = null, source = state.current, connection = null) => {
    // Link loss is recorded silently. Never play a cached/older connection notice.
    if (key === 'unavailable') return false;
    if (output.current.standby) return false;
    if (key !== 'test' && !voiceEventAllowed({ key }, applied.current.alerts)) return false;
    const selected = overlapClip(clips.current, key, audioKey, variant, chooseReviewed);
    const audio = selected?.audio_base64;
    const settings = output.current;
    const run = source.run_id || source.radio?.run_id;
    const event = { id: `${run || 'local'}:overlap:${Date.now()}:${key}`, run_id: run,
      backend_version: source.backend_version, key, text: selected?.text, ...(connection ? { connection } : {}) };
    const diagnostics = createRadioAttempt(output.current.activeGame, epoch.current);
    const status = (value, reason, playback) => {
      logEvent(event, value, reason, undefined, playback || radioDiagnostic(diagnostics, 'preparation'));
      onStatus?.(value, reason);
    };
    if (audio && !settings.muted && settings.volume > 0) {
      try { return await settings.play(audio, 'audio/mpeg', { priority: 3, interrupt: true,
        safety: safetyAudioClass({ key, priority: 3 }), channel: 'spotter', valid, onStatus: status, diagnostics }); }
      catch { status('failed', 'playback_error'); return false; }
    }
    if (!audio && mounted.current && valid()) {
      clipsRevision.current = null;
      setError(MISSING_SPOTTER_AUDIO);
    }
    status(audio ? 'muted' : 'failed', audio ? 'volume_or_mute' : 'missing_clip');
    return false;
  }, [logEvent, chooseReviewed]);
  const pumpOverlap = useCallback(() => {
    if (output.current.standby) return;
    const pending = overlapPending.current;
    if (!pending || pending.inFlight || pending.delivered || !pending.valid() || Date.now() < pending.retryAt) return;
    if (output.current.muted || output.current.volume === 0) {
      if (!pending.muteLogged) {
        pending.muteLogged = true; announce(pending.key, pending.valid, pending.variant, undefined, pending.audioKey);
        if (mounted.current) setView((v) => ({ ...v, delivery_status: 'muted' }));
      }
      return;
    }
    pending.muteLogged = false; pending.inFlight = true; pending.status = null; pending.attempts += 1;
    if (mounted.current) setView((v) => ({ ...v, delivery_status: 'pending' }));
    const retry = () => {
      pending.delivered = false;
      pending.retryAt = Date.now() + Math.min(2000, 250 * 2 ** Math.min(3, pending.attempts - 1));
    };
    announce(pending.key, pending.valid, pending.variant, (status) => {
      if (overlapPending.current !== pending || !mounted.current) return;
      pending.status = status;
      if (status === 'completed' || status === 'started') pending.delivered = true;
      else if (['interrupted', 'failed', 'cancelled'].includes(status)) retry();
      setView((v) => ({ ...v, delivery_status: status }));
    }, pending.audioKey).then((started) => {
      if (overlapPending.current !== pending || !mounted.current) return;
      pending.inFlight = false;
      if (started && !['failed', 'cancelled', 'interrupted'].includes(pending.status)) {
        pending.delivered = true;
        if (!pending.status) setView((v) => ({ ...v, delivery_status: 'started' }));
      } else retry();
    });
  }, [announce]);
  const pumpRadio = useCallback(async () => {
    const settings = output.current, current = state.current;
    // A standby tab neither renders nor acknowledges: the speaking tab owns every call.
    if (settings.standby) return;
    const workloadFor = (e) => e.brief ? (state.current.radio?.brief_quiet ?? state.current.radio?.quiet) : state.current.radio?.quiet;
    // The server applies the driver's hold (no start while braking/steering or shortly before it).
    const cachedTiming = e => {
      const clip = clips.current?.[e.audio_key || e.key];
      const chosen = eventTakes.current.get(e.id);
      const variants = chosen ? [chosen] : clip?.reviewed ? clip.variants : [clip?.variants?.[e.variant] || clip];
      // Before a reviewed take is chosen, reserve the longest measured take.
      // Once selected, the exact take replaces it before playback is allowed.
      if (!variants?.length || variants.some(variant => !selectedAudioTiming(variant?.audio_timing, variant?.audio_base64))) return undefined;
      const variant = variants.reduce((longest, item) => item.audio_timing.duration_s > longest.audio_timing.duration_s ? item : longest);
      return { audio: variant.audio_base64, audioTiming: variant.audio_timing };
    };
    const requiredFor = (e, rate) => radioSpeechBudget(e,
      rendered.current.get(e.id) || (e.cached ? cachedTiming(e) : undefined), output.current.playback, rate);
    const fits = (e, rate) => informationFits(state.current.radio, requiredFor(e, rate), e.brief === true);
    const observeWindow = (e) => observeRadioWindow(e.queueWait, e.immediate ? 'immediate' : e.brief ? 'brief' : 'strict',
      requiredFor(e), informationWindow(state.current.radio, e.brief === true), state.current.radio?.speech_learned_laps);
    const quietFor = (e, rate) => e.immediate || (workloadFor(e) && fits(e, rate));
    // Reuse each queue entry's bounded summary across fresh frames. No additional
    // state updates, timers, delivery rows or requests are made for observations.
    const observeQueue = (selected, globalReason) => {
      const now = Date.now();
      for (const e of radioQueue.current.values()) {
        if (!e.queueWait || heard.current.has(e.id) || now >= e.local_expires) continue;
        observeWindow(e);
        let reason = globalReason;
        if (!reason) {
          if (processing.current.has(e.id)) reason = pendingPlayback.current.has(e.id) ? 'playback_pending'
            : (e.immediate ? lapRendering : rendering).current?.event.id === e.id ? 'preparing_audio' : 'processing';
          else if (now < (playbackFailures.current.get(e.id)?.retryAt || 0)) reason = 'retry_backoff';
          else if (!voiceEventAllowed(e, applied.current.alerts, settings.wallAlerts)) reason = 'alerts_disabled';
          else if (needsClearTraffic(e) && closeBattle(current)) reason = 'close_battle';
          else if (!settings.wallAlerts && !e.key?.startsWith('drill_') && settings.level !== 'all'
            && ['pace_detail', 'incident_coaching', 'corner_focus', 'straight_brief'].includes(e.key)) reason = 'level_filtered';
          else if (!settings.wallAlerts && !settings.specialists && e.engineer !== 'spotter' && !e.key?.startsWith('drill_')) reason = 'specialists_disabled';
          else if (e.priority < 2 && settings.busy) reason = 'coach_busy';
          else if (e.priority < 2 && settings.audioBusy?.() && !(e.immediate && settings.canStartLap?.())) reason = 'audio_busy';
          else if (e.priority < 2 && (e.cached || rendered.current.has(e.id)) && !quietFor(e)) reason = fits(e) ? 'workload' : 'short_window';
          else if (e.priority < 2 && !e.immediate && now - lastCall.current <= 1200) reason = 'call_spacing';
          else if (!e.cached && (e.immediate ? lapRendering : rendering).current) reason = 'render_busy';
          else reason = selected?.id === e.id ? 'eligible' : 'queue_priority';
        }
        observeRadioWait(e.queueWait, reason, now);
      }
    };
    const globalReason = !current.radio?.connected ? 'radio_disconnected'
      : occupied(current, applied.current.alerts) ? 'overlap'
        : Date.now() - lastFrame.current > 600 ? 'stale_frame' : null;
    if (globalReason) { observeQueue(null, globalReason); return; }
    const events = [...radioQueue.current.values()].filter((event) => !heard.current.has(event.id)
      && !lapAlreadyStarted(startedLaps.current, event)
      && !processing.current.has(event.id) && Date.now() < event.local_expires
      && Date.now() >= (playbackFailures.current.get(event.id)?.retryAt || 0)
      && voiceEventAllowed(event, applied.current.alerts, settings.wallAlerts)
      && (event.key === 'blue' || event.group === 'race_plan' || !settings.classApproaches?.heard(event.run_id, event.class_notice))
      && (!needsClearTraffic(event) || !closeBattle(current))
      // The corner drill's warm-up voice is part of a drill the driver started: always played.
      && (settings.wallAlerts || event.key?.startsWith('drill_') || settings.level === 'all' || !['pace_detail', 'incident_coaching', 'corner_focus', 'straight_brief'].includes(event.key))
      && (settings.wallAlerts || settings.specialists || event.engineer === 'spotter' || event.key?.startsWith('drill_')))
      .sort((a, b) => b.priority - a.priority || Number(a.key === 'reentry_approach') - Number(b.key === 'reentry_approach')
        || Number(Boolean(b.immediate)) - Number(Boolean(a.immediate)) || a.serial - b.serial);
    // Prepare a short call before its driving window; cloud latency must not
    // consume the only quiet moment after crossing the line.
    const readyEvent = events.find((e) => (e.cached || rendered.current.has(e.id) || !(e.immediate ? lapRendering : rendering).current)
      && (e.priority >= 2 || (!settings.busy && (!settings.audioBusy?.() || (e.immediate && settings.canStartLap?.()))
      && ((!e.cached && !rendered.current.has(e.id)) || quietFor(e)) && (e.immediate || Date.now() - lastCall.current > 1200))));
    // Read prepared clips while another call owns playback. The server's
    // prepared=1 route never synthesizes; playback still uses every live gate.
    const event = readyEvent || events.find(e => !e.cached && !rendered.current.has(e.id)
      && !(e.immediate ? lapRendering : rendering).current && e.local_expires - Date.now() >= 250
      && Date.now() >= (e.prepareAfter || 0));
    const preparingOnly = Boolean(event && !readyEvent);
    observeQueue(event);
    if (!event) return;
    const renderSlot = event.immediate ? lapRendering : rendering;
    const ticket = epoch.current;
    const revision = alertRevision.current;
    const reentry = event.key === 'reentry_approach';
    const rival = event.key === 'class_pass_rival';
    const routineStrategy = event.group === 'race_plan'
      && (event.key.startsWith('pit_cycle_') || event.key.startsWith('fuel_defence'));
    const arrivalSeconds = () => ((radioQueue.current.get(event.id)?.local_expires || 0) - Date.now()) / 1000;
    const rivalSeconds = () => {
      const live = state.current.radio;
      const contactAt = radioQueue.current.get(event.id)?.class_pass_contact_at;
      if (!live || (Number.isFinite(contactAt) && !Number.isFinite(live.session_time))) return 0;
      const contact = Number.isFinite(contactAt) ? contactAt - live.session_time : Infinity;
      const workload = Number.isFinite(live.workload_in_s) && !(live.speech_hold_s < 0) ? live.workload_in_s : Infinity;
      return Math.min(contact, workload) - (Date.now() - lastFrame.current) / 1000;
    };
    const announcedSeconds = reentry && Number(event.reentry_take?.split('_')[1]);
    const valid = () => mounted.current && !output.current.standby && ticket === epoch.current && state.current.radio?.connected
      && !lapAlreadyStarted(startedLaps.current, event)
      && (!reentry || ((!announcedSeconds || arrivalSeconds() >= announcedSeconds)
        && !(reentryStarted.current.run === event.run_id && event.reentry_contacts?.some(id => {
          const earlier = reentryStarted.current.cars.get(id);
          return earlier && earlier !== event.id;
        }))))
      && (event.key === 'blue' || event.group === 'race_plan' || !output.current.classApproaches?.heard(event.run_id, event.class_notice))
      && (event.group !== 'race_plan' || output.current.racePlanEnabled)
      && revision === alertRevision.current && voiceEventAllowed(event, applied.current.alerts, output.current.wallAlerts)
      && state.current.radio.run_id === event.run_id && !occupied(state.current, applied.current.alerts)
      && (!rival || state.current.raw_state === 1)
      && (!needsClearTraffic(event) || !closeBattle(state.current))
      && (output.current.wallAlerts || output.current.specialists || event.engineer === 'spotter' || event.key?.startsWith('drill_'))
      && (preparingOnly || event.priority >= 2 || !output.current.busy)
      && radioQueue.current.has(event.id) && Date.now() < event.local_expires && Date.now() - lastFrame.current < 600;
    processing.current.add(event.id);
    const diagnostics = createRadioAttempt(settings.activeGame, ticket);
    const preparation = () => radioDiagnostic(diagnostics, 'preparation', false, { ended_at: Date.now() / 1000 });
    let flight, pending;
    try {
      let audio, droppedParts, mime = 'audio/mpeg', text = event.text;
      if (event.cached) {
        const clip = clips.current?.[event.audio_key || event.key];
        const variant = chooseReviewed(event.audio_key || event.key, clip, event.id) || clip?.variants?.[event.variant] || clip;
        audio = variant?.audio_base64;
        // The neutral finish clip is shared; its measured/provisional rank stays on screen.
        if (!event.audio_key) text = variant?.text || text;
        if (!audio) {
          if (valid()) {
            logEvent(event, 'failed', 'missing_clip', undefined, preparation());
            clipsRevision.current = null;
            setError(MISSING_SPOTTER_AUDIO); heard.current.add(event.id);
          }
          return;
        }
        rendered.current.set(event.id, { audio, audioTiming: variant?.audio_timing });
      } else if (rendered.current.has(event.id)) {
        ({ audio, mime, droppedParts } = rendered.current.get(event.id));
      } else if (!settings.muted && settings.volume > 0) {
        const remaining = Math.max(0, event.local_expires - Date.now());
        const deadlineLimited = remaining <= RADIO_RENDER_TIMEOUT_MS;
        const budget = Math.min(RADIO_RENDER_TIMEOUT_MS, remaining);
        const preparationDetails = { deadline_remaining_ms: Math.min(120000, remaining), budget_ms: budget,
          limit: deadlineLimited ? 'event_deadline' : 'request_timeout',
          server_expires_in_ms: Number.isFinite(event.expires_in_ms) ? Math.max(0, Math.min(120000, event.expires_in_ms)) : null,
          frame_age_ms: Math.max(0, Math.min(120000, Date.now() - lastFrame.current)),
          transport_age_ms: event.transport_age_ms ?? null };
        const expirePreparation = () => {
          if (mounted.current && ticket === epoch.current && state.current.radio?.run_id === event.run_id && !heard.current.has(event.id)) {
            logEvent(event, 'expired', 'event_deadline_expired', undefined, preparation());
            heard.current.add(event.id);
          }
        };
        // A nearly exhausted event cannot benefit from another HTTP request.
        if (remaining < 250) {
          observeRadioPreparation(event.queueWait, 'deadline_expired', Date.now(), preparationDetails);
          expirePreparation(); return;
        }
        observeRadioWait(event.queueWait, 'preparing_audio');
        observeRadioPreparation(event.queueWait, 'requested', Date.now(), preparationDetails);
        const controller = new AbortController();
        let timer, cancel;
        const cancelled = new Promise(resolve => { cancel = reason => resolve({ cancelled: reason }); });
        flight = { event, cancel: reason => {
          observeRadioPreparation(event.queueWait, reason === 'request_timeout' ? 'request_timeout'
            : reason === 'event_deadline' ? 'deadline_expired' : 'cancelled');
          clearTimeout(timer); controller.abort(); cancel(reason);
          if (renderSlot.current === flight) renderSlot.current = null;
        } };
        renderSlot.current = flight;
        timer = setTimeout(() => flight.cancel(deadlineLimited ? 'event_deadline' : 'request_timeout'), Math.ceil(budget));
        const request = async () => {
          const response = await fetch(`${apiBase}/api/live-coach/spotter/radio/${encodeURIComponent(event.id)}/render${preparingOnly ? '?prepared=1' : ''}`, { method: 'POST', signal: controller.signal });
          if (!controller.signal.aborted) observeRadioPreparation(event.queueWait, 'requested_response', Date.now(),
            { http_status: Number.isInteger(response.status) ? response.status : null });
          const result = await response.json();
          if (!controller.signal.aborted) observeRadioPreparation(event.queueWait,
            !response.ok ? 'error' : result.busy ? 'deferred' : !result.event ? 'unavailable' : 'ready');
          return { response, result };
        };
        let renderedResponse;
        try { renderedResponse = await Promise.race([request(), cancelled]); }
        finally { clearTimeout(timer); }
        if (renderedResponse.cancelled) {
          if (renderedResponse.cancelled === 'event_deadline') expirePreparation();
          else if (renderedResponse.cancelled === 'request_timeout' && valid()) {
            logEvent(event, 'failed', 'audio_preparation_timeout', undefined, preparation()); heard.current.add(event.id);
            setError('음성 준비 응답이 지연되어 이번 안내를 건너뛰었습니다. 다음 안내는 다시 시도합니다.');
          }
          return;
        }
        if (!valid()) return;
        const { response, result } = renderedResponse;
        if (!response.ok) throw new Error(result.detail || '경기 안내 음성 준비 실패');
        if (result.missing_prepared_audio) {
          logEvent(event, 'cancelled', 'missing_prepared_audio', undefined, preparation()); heard.current.add(event.id); return;
        }
        if (result.busy || !result.event) {
          if (preparingOnly && radioQueue.current.has(event.id)) radioQueue.current.get(event.id).prepareAfter = Date.now() + 2000;
          observeRadioWait(event.queueWait, 'render_deferred'); return;
        }
        // Only retained whole sentences count toward the multipart playback rate.
        audio = result.audio_parts?.length ? result.audio_parts : result.audio_base64; mime = result.audio_mime || 'audio/mpeg';
        droppedParts = result.dropped_parts;
        let spokenText = result.spoken_text ?? result.event.spoken_text ?? result.event.speech_text;
        if (['mandatory_repair', 'optional_repair'].includes(result.audio_fallback_key)) {
          const clip = clips.current?.[result.audio_fallback_key];
          if (!clip?.audio_base64) {
            logEvent(event, 'cancelled', 'missing_prepared_audio', droppedParts, preparation());
            heard.current.add(event.id); setError(MISSING_SPOTTER_AUDIO); return;
          }
          audio = [clip.audio_base64, ...(result.audio_parts || [])];
          spokenText = [clip.text, result.spoken_text].filter(Boolean).join(' ');
        }
        if (audio) rendered.current.set(event.id, { audio, mime, droppedParts, spokenText,
          // A client-prepended fallback is not the server's measured payload.
          // Retain the estimate unless every selected part is accounted for.
          audioTiming: result.audio_fallback_key ? undefined : result.audio_timing,
          speechRequiredS: result.event.speech_required_s });
      }
      // Rendering is complete before native playback starts. Expiring a pending
      // media element must not relabel a ready HTTP response as preparation failure.
      if (flight && renderSlot.current === flight) renderSlot.current = null;
      if (!valid() || preparingOnly) return;
      observeWindow(event);
      if (event.priority < 2 && (output.current.busy || !quietFor(event))) {
        observeRadioWait(event.queueWait, output.current.busy ? 'coach_busy' : fits(event) ? 'workload' : 'short_window'); return;
      }
      const silent = output.current.muted || output.current.volume === 0;
      if (!silent && !audio) { observeRadioWait(event.queueWait, 'audio_unavailable'); return; }
      const acknowledge = () => fetch(`${apiBase}/api/live-coach/spotter/radio/${encodeURIComponent(event.id)}/ack`, { method: 'POST' }).catch(() => {});
      let began = false;
      pending = { controller: new AbortController(), cancelled: false, event };
      pendingPlayback.current.set(event.id, pending);
      observeRadioWait(event.queueWait, 'playback_pending');
      const measuredTiming = selectedAudioTiming(rendered.current.get(event.id)?.audioTiming, audio);
      const playbackRate = event.key === 'formation_brief' ? DEFAULT_RATE
        : measuredTiming ? speechPlaybackRate(event, audio, output.current.playback) : undefined;
      const started = silent || await output.current.play(audio, mime, {
        diagnostics,
        confirmAudible: reentry || rival || ['race_plan', 'control_advice', 'rain_advice'].includes(event.group) || Boolean(event.class_notice),
        signal: pending.controller.signal,
        pitEntry: event.key === 'pit_enter' && event.cached === true,
        pitBoxDistance: /^pit_box_\d+$/.test(event.key) ? Number(event.key.slice(8)) : undefined,
        channel: event.engineer === 'spotter' ? 'spotter' : 'pitwall',
        // Keep the formation briefing at the pace chosen by listening.
        rate: playbackRate,
        priority: routineStrategy ? 0 : reentry ? 1.5 : event.priority, routineReport: routineStrategy,
        interrupt: event.priority >= 2 || Boolean(event.immediate && output.current.canStartLap?.()),
        safety: safetyAudioClass(event),
        valid: () => valid() && (event.priority >= 2 || quietFor(event, playbackRate)),
        windowSeconds: reentry ? arrivalSeconds : rival ? rivalSeconds : undefined,
        startDeadline: event.local_expires,
        workloadValid: event.immediate ? undefined : event.key.startsWith('pit_box_') || event.key.startsWith('traffic_') ? valid : event.priority < 2 ? () => workloadFor(event) && !occupied(state.current, applied.current.alerts)
          && Date.now() - lastFrame.current < 600 : undefined,
        // Expiry alone never cuts a started sentence. A newer pit distance can
        // replace the older distance; other calls retain their existing priorities.
        onStatus: (status, reason, playback) => {
          // The queue owner emits one terminal row, carrying the actual attempt evidence.
          if (pending.cancelled) { pending.playback = playback; return; }
          if (status === 'completed' && !droppedParts && !output.current.muted && output.current.volume > 0) {
            output.current.classApproaches?.remember(event.run_id, event.class_notice);
          }
          logEvent(event, status, reason, droppedParts, playback);
          if (status === 'started') {
            began = true; pendingPlayback.current.delete(event.id); playbackFailures.current.delete(event.id);
            if (reentry) {
              if (reentryStarted.current.run !== event.run_id) reentryStarted.current = { run: event.run_id, cars: new Map() };
              const cars = reentryStarted.current.cars;
              for (const id of event.reentry_contacts || []) cars.set(id, event.id);
              while (cars.size > 128) cars.delete(cars.keys().next().value);
            }
            heard.current.add(event.id);
            if (heard.current.size > 256) heard.current.delete(heard.current.values().next().value);
          }
          if (!began && status === 'cancelled' && !valid()) {
            heard.current.add(event.id);
            if (heard.current.size > 256) heard.current.delete(heard.current.values().next().value);
          }
          if (!began && status === 'failed' && ticket === epoch.current && radioQueue.current.has(event.id)) {
            const attempts = (playbackFailures.current.get(event.id)?.attempts || 0) + 1;
            // Refresh failed media, then retry on fresh frames after 0.5/1 seconds.
            // Each event owns its budget; other calls and safety warnings stay free.
            rendered.current.delete(event.id);
            playbackFailures.current.set(event.id, { attempts,
              retryAt: attempts >= MAX_PLAYBACK_ATTEMPTS ? Infinity : Date.now() + 500 * 2 ** (attempts - 1) });
            if (attempts >= MAX_PLAYBACK_ATTEMPTS) {
              heard.current.add(event.id);
              if (heard.current.size > 256) heard.current.delete(heard.current.values().next().value);
              acknowledge();
            }
          }
          if (!began || !['completed', 'interrupted', 'failed', 'muted'].includes(status)) return;
          const resumes = resumed.current.get(event.id) || 0;
          if (!event.immediate && status === 'interrupted' && RESUMABLE.includes(reason) && resumes < MAX_RESUMES) {
            // Cut off by a more urgent call or by the driving: keep it pending on the server
            // and say it again from the start, if its condition still holds by then.
            resumed.current.set(event.id, resumes + 1);
            heard.current.delete(event.id);
            if (resumed.current.size > 64) resumed.current.delete(resumed.current.keys().next().value);
          } else acknowledge();
        },
      });
      if (!started) { observeRadioWait(event.queueWait, 'playback_declined'); return; }
      if (!valid()) return;
      heard.current.add(event.id);
      if (silent) logEvent(event, 'muted', 'volume_or_mute', droppedParts);
      if (heard.current.size > 256) heard.current.delete(heard.current.values().next().value);
      lastCall.current = Date.now();
      setView((v) => ({ ...v, last_text: text, last_spoken_text: rendered.current.get(event.id)?.spokenText ?? event.spoken_text ?? text, last_engineer: event.engineer }));
      if (silent) acknowledge();
    } catch (failure) {
      if (valid()) {
        logEvent(event, 'failed', 'audio_preparation', undefined, preparation());
        setError(failure.message); heard.current.add(event.id);
        setView((v) => ({ ...v, last_text: event.text, last_spoken_text: null, last_engineer: event.engineer }));
      }
    } finally {
      if (pendingPlayback.current.get(event.id) === pending) pendingPlayback.current.delete(event.id);
      processing.current.delete(event.id); if (flight && renderSlot.current === flight) renderSlot.current = null;
    }
  }, [apiBase, logEvent, chooseReviewed]);
  useEffect(() => {
    if (!(enabled || planOnly) || readyGame !== activeGame) return undefined;
    let socket, retry, closeWait, stopped = false;
    const ticket = epoch.current;
    let serverOffset = null;
    let lastSerial = -1;
    let drillSerial = null;                 // the corner drill's beeps (live_drill): only those newer than the first frame
    let outage = null, stableSince = null, lossChecked = false, transportStale = false, closing = false, healthProbe = null;
    let frameLag = null, connections = 0, lastObservedFrame = null, lastConnectAt = null;
    const bounded = value => Math.max(0, Math.min(120000, Number.isFinite(value) ? value : 0));
    const connectionFacts = pending => ({ scope: 'SPOTTER_CONNECTION', trigger: pending.trigger,
      outage_ms: bounded(Date.now() - pending.since), frame_age_ms: bounded(Date.now() - (lastObservedFrame ?? lastFrame.current)),
      frame_lag_ms: frameLag == null ? null : bounded(frameLag),
      socket_state: Number.isInteger(socket?.readyState) && socket.readyState >= 0 && socket.readyState <= 3 ? socket.readyState : null,
      reconnects: Math.min(255, Math.max(0, connections - 1)), ...pending.health });
    const outageCurrent=pending=>!stopped && !output.current.standby && ticket===epoch.current && outage===pending
      && !state.current.active && !state.current.radio?.connected;
    const recordLoss=pending=>{
      if(outageCurrent(pending)){
        pending.verifiedLive=false;pending.verifiedAt=null;
        const source=pending.source,run=source.run_id || source.radio?.run_id;
        logEvent({id:`${run || 'local'}:connection-health:${Date.now()}`,run_id:run,
          backend_version:source.backend_version,key:'unavailable',connection:connectionFacts(pending)},
          'cancelled','connection_notice_suppressed');
      }
    };
    const verifySource=pending=>{
      if(!outageCurrent(pending) || healthProbe)return;
      const controller=new AbortController();
      const started=Date.now();
      let settled=false;
      const probe={cancel:null};
      healthProbe=probe;
      new Promise(resolve=>{
        const finish=(health,result,httpStatus=null)=>{
          if(settled)return;
          settled=true;clearTimeout(timer);
          if(healthProbe===probe)healthProbe=null;
          resolve({health,result,httpStatus,elapsed:Date.now()-started});
        };
        const timer=setTimeout(()=>{controller.abort();finish(null,'timeout');},CONNECTION_HEALTH_TIMEOUT_MS);
        probe.cancel=()=>{controller.abort();finish(null,'cancelled');};
        Promise.resolve().then(()=>settled?null:fetch(`${apiBase}/api/live-coach/spotter/link-health`,{signal:controller.signal,cache:'no-store'}))
          .then(response=>{
            if(settled)return;
            const status=Number.isInteger(response?.status) && response.status>=100 && response.status<=599?response.status:null;
            if(!response?.ok){finish(null,'http_error',status);return;}
            Promise.resolve().then(()=>response.json()).then(value=>finish(value,'response',status),()=>finish(null,'invalid_response',status));
          },()=>finish(null,'network_error'));
      }).then(({health,result,httpStatus,elapsed})=>{
        if(!outageCurrent(pending))return;
        const checked=result==='response' && health?.version===1 && elapsed>=0 && elapsed<CONNECTION_HEALTH_TIMEOUT_MS;
        const gameMatches=checked && ['iracing','lmu'].includes(health.game) ? health.game===output.current.activeGame : null;
        // Disconnected pause responses intentionally omit game/run. A known
        // different game must never cancel this game's outage.
        const paused=checked && ['REPLAY','OFF_TRACK'].includes(health.link_state) && gameMatches!==false
          && (health.connected===false || gameMatches===true);
        const run=pending.source.run_id || pending.source.radio?.run_id;
        const runMatches=checked && typeof health.run_id==='string' && run ? health.run_id===run : null;
        const live=checked && health.connected===true && health.state==='CONNECTED' && health.link_state==='DRIVING'
          && gameMatches && typeof health.run_id==='string' && health.run_id.length>0
          && Number.isFinite(health.sample_age_s) && health.sample_age_s>=0 && health.sample_age_s+elapsed/1000<.5;
        pending.health={health_result:live?'live':paused?'paused':!checked
          ?result==='response'?(elapsed>=CONNECTION_HEALTH_TIMEOUT_MS?'timeout':'invalid_response'):result
          :health.connected===true && !['iracing','lmu'].includes(health.game)?'invalid_response'
          :gameMatches===false?'wrong_game':'source_unavailable',
          health_elapsed_ms:bounded(elapsed),health_http_status:httpStatus,
          health_sample_age_s:Number.isFinite(health?.sample_age_s) && health.sample_age_s>=0?Math.min(120,health.sample_age_s):null,
          health_game_matches:gameMatches,health_run_matches:runMatches};
        if(live || paused){
          const source=pending.source;
          logEvent({id:`${run || 'local'}:connection-health:${Date.now()}`,run_id:run,
            backend_version:source.backend_version,key:'unavailable',connection:connectionFacts(pending)},
            'cancelled',paused?'source_paused':runMatches===false?'source_session_changed':'source_still_live');
          if(live){
            pending.verifiedLive=true;pending.verifiedAt=Date.now();
            // The previous drive ended. A later failure before the new stream
            // arrives cannot reuse that old run's outage diagnosis.
            if(runMatches===false)outage=null;
            setView(current=>({...current,state_label:'스포터 연결 복구 중'}));
            // A healthy source with either a frozen or inconsistent stream
            // needs a new socket. Old close/message callbacks lose ownership.
            if(socket===pending.sourceSocket){
              retireSocket();
              clearTimeout(retry);connect();
            }
          }
          else outage=null;
          return;
        }
        // Unknown/failed health reads remain diagnostic only; recovery continues.
        // A healthy SDK does not restore stale directions; only a fresh frame can.
        recordLoss(pending);
      });
    };
    const beginOutage = (previous, trigger = 'inactive_frame') => {
      stableSince = null;
      if (!outage) outage = { since: Date.now(), eligible: enabled && Boolean(previous.active || previous.radio?.connected), source: previous, trigger, sourceSocket:socket };
    };
    const lost = (trigger = 'frame_timeout') => {
      beginOutage(state.current, trigger);
      if (transportStale) return;
      transportStale = true;
      cancelRender('connection_lost');
      state.current = { active: false };
      overlapPending.current = null;
      for (const event of radioQueue.current.values()) if (!output.current.standby && !heard.current.has(event.id)
        && !pendingPlayback.current.get(event.id)?.logged) logEvent(event, 'cancelled', 'connection_lost');
      radioQueue.current.clear(); rendered.current.clear();
      // Side-by-side calls stop with the data; a sentence already being spoken (the race result
      // as the driver leaves the car) is allowed to finish.
      clearTimeout(release.current); cancelPriority?.(3); setPriorityGate?.(false);
      if (!stopped) {
        setView({ active: false, state_label: '스포터 연결 대기' });
      }
    };
    const retireSocket = () => {
      if(closing)return;
      closing=true;
      const previous=socket;
      previous?.close();
      // Do not wait for a broken close handshake. Keep the existing minimum
      // interval between attempts; only a fresh new frame restores guidance.
      if(socket===previous && retry==null){
        clearTimeout(closeWait);
        closeWait=setTimeout(()=>{
          if(!stopped && ticket===epoch.current && socket===previous)connect();
        },Math.max(0,CONNECTION_RETRY_MS-(Date.now()-lastConnectAt)));
      }
    };
    const connect = () => {
      clearTimeout(retry);clearTimeout(closeWait);
      const url = new URL(`${apiBase}/api/live-coach/spotter/events`);
      url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
      url.searchParams.set('compact', '1');
      let compact = false, previousFrame = null;
      const currentSocket = new WebSocket(url.href);
      connections+=1;lastConnectAt=Date.now();
      socket = currentSocket; closing = false; retry = null;
      lastFrame.current = Date.now(); serverOffset = null; lastSerial = -1; frameLag = null;
      socket.onmessage = ({ data }) => {
        if (stopped || closing || socket !== currentSocket || ticket !== epoch.current) return;
        let frame;
        try { frame = JSON.parse(data); } catch { return; }
        if (!['ready', 'spotter'].includes(frame.type)) return;
        if (frame.type === 'ready') {
          compact = frame.compact === true;
          previousFrame = null;
        }
        if (compact) {
          frame = restoreSpotterFrame(frame, previousFrame);
          previousFrame = frame;
        }
        const radioEvents = (frame.radio?.events || []).filter(e => e.key !== 'unavailable' && (
          e.group === 'race_plan' ? output.current.racePlanEnabled : enabled || (planOnly && e.group === 'control_advice')));
        if (frame.radio) frame = { ...frame, radio: { ...frame.radio, events: radioEvents } };
        if (planOnly) frame = { ...frame, events: [], drill: null, banter_shadow: [], oval_shadow: [] };
        const now = Date.now();
        if (typeof frame.sent_at === 'number') {
          const offset = now - frame.sent_at * 1000;
          serverOffset = serverOffset == null ? offset : Math.min(serverOffset, offset);
          frameLag=offset-serverOffset;
          if (frameLag > 500) { lost('frame_delayed'); return; }
        }
        lastFrame.current = now;
        lastObservedFrame=now;
        const previous = state.current;
        transportStale = false;
        if (['REPLAY', 'OFF_TRACK'].includes(frame.link_state)) {
          // An explicit end-of-drive observation is not a connection failure.
          // Discard the pending outage diagnosis and its health probe.
          outage = null;
          stableSince = null;
          healthProbe?.cancel();
        } else if (frame.active || frame.radio?.connected) {
          outage = null;
          healthProbe?.cancel();
          if (stableSince == null) stableSince = now;
        } else if(outage?.verifiedLive){
          // A fresh authoritative source loss starts its own grace period;
          // an earlier healthy HTTP observation cannot hide a later failure.
          outage={since:now,eligible:outage.eligible,source:outage.source,trigger:'inactive_frame',sourceSocket:socket};
          stableSince=null;lossChecked=false;healthProbe?.cancel();
        } else beginOutage(previous);
        for (const slot of [rendering, lapRendering]) {
          if (slot.current && slot.current.event.run_id !== frame.radio?.run_id) slot.current.cancel('session_changed');
        }
        // A brief raw 'clear' candidate must not cut off a confirmed overlap call.
        const replaced = (previous.active && !frame.active) || previous.run_id !== frame.run_id || previous.state !== frame.state
          || previous.profile !== frame.profile;
        if (replaced || (frame.raw_state > 1 && frame.raw_state !== frame.state && previous.raw_state !== frame.raw_state)) cancelPriority?.(3);
        if (replaced) overlapPending.current = null;
        if (previous.run_id !== frame.run_id && previous.run_id && !frame.radio?.connected) { cancelPriority?.(3); setPriorityGate?.(false); }
        state.current = frame;
        // Shadow diagnostics have no render, play, acknowledgement or priority-gate path.
        if (!output.current.standby && output.current.recordDelivery?.observeBanter) {
          for (const candidate of frame.banter_shadow || []) {
            if (candidate.run_id !== frame.radio?.run_id || shadowSeen.current.has(candidate.candidate_id)) continue;
            shadowSeen.current.add(candidate.candidate_id);
            if (shadowSeen.current.size > 128) shadowSeen.current.delete(shadowSeen.current.values().next().value);
            try {
              output.current.recordDelivery.observeBanter(banterObservation(candidate, frame, output.current,
                rendering.current || lapRendering.current || overlapPending.current || radioQueue.current.size));
            } catch { /* Optional diagnostics cannot interrupt existing radio delivery. */ }
          }
        }
        // Calls run from state.current; the panel only needs changes and a slow refresh.
        if (!output.current.standby && output.current.recordDelivery?.observeOval) {
          for (const candidate of frame.oval_shadow || []) {
            if (candidate.run_id !== frame.radio?.run_id || shadowSeen.current.has(candidate.candidate_id)) continue;
            shadowSeen.current.add(candidate.candidate_id);
            if (shadowSeen.current.size > 128) shadowSeen.current.delete(shadowSeen.current.values().next().value);
            try {
              output.current.recordDelivery.observeOval(banterObservation(candidate, frame, output.current,
                rendering.current || lapRendering.current || overlapPending.current || radioQueue.current.size));
            } catch { /* Diagnostics cannot interrupt radio delivery. */ }
          }
        }
        const changed = replaced || frame.type === 'ready' || previous.raw_state !== frame.raw_state || previous.occupied !== frame.occupied
          || frame.events?.length > 0 || previous.radio?.connected !== frame.radio?.connected
          || (previous.radio?.events?.length || 0) !== (frame.radio?.events?.length || 0);
        if (changed || now - lastView.current >= 250) {
          lastView.current = now;
          setView((current) => ({ ...frame, last_text: current?.last_text, last_spoken_text: current?.last_spoken_text, last_engineer: current?.last_engineer,
            delivery_status: replaced ? null : current?.delivery_status }));
        }
        const nextQueue = new Map((frame.radio?.events || []).map((event) => [event.id, { ...event,
          backend_version: event.backend_version || frame.backend_version || null,
          queueWait: radioQueue.current.get(event.id)?.run_id === event.run_id
            ? radioQueue.current.get(event.id).queueWait : createRadioWait(event.key, now, event.speech_required_s, !event.cached),
          prepareAfter: radioQueue.current.get(event.id)?.prepareAfter || 0,
          transport_age_ms: typeof frame.sent_at === 'number' ? Math.min(120000, Math.max(0, now - frame.sent_at * 1000 - serverOffset)) : null,
          local_expires: Math.min(radioQueue.current.get(event.id)?.local_expires ?? Infinity,
            now + Math.min(120000, event.expires_in_ms) - (typeof frame.sent_at === 'number' ? Math.max(0, now - frame.sent_at * 1000 - serverOffset) : 0)) }]));
        for (const slot of [rendering, lapRendering]) {
          if (slot.current && !nextQueue.has(slot.current.event.id)) {
            const event = radioQueue.current.get(slot.current.event.id) || slot.current.event;
            slot.current.cancel(now >= event.local_expires ? 'event_deadline' : 'condition_or_session_changed');
          }
        }
        for (const event of radioQueue.current.values()) {
          if (!output.current.standby && !nextQueue.has(event.id) && !heard.current.has(event.id)) {
            const pending = pendingPlayback.current.get(event.id);
            if (pending) { pending.cancelled = true; pending.controller.abort(); pendingPlayback.current.delete(event.id); }
            const expired = now >= event.local_expires;
            const preparationExpired = expired && event.queueWait?.preparation?.status === 'deadline_expired';
            if (!pending?.logged) logEvent(event, expired ? 'expired' : 'cancelled',
              preparationExpired ? 'event_deadline_expired' : expired ? 'no_playback_window' : 'condition_or_session_changed', undefined, pending?.playback);
            if (preparationExpired) heard.current.add(event.id);
          }
        }
        radioQueue.current = nextQueue;
        for (const id of rendered.current.keys()) if (!radioQueue.current.has(id)) rendered.current.delete(id);
        for (const id of playbackFailures.current.keys()) if (!radioQueue.current.has(id)) playbackFailures.current.delete(id);
        clearTimeout(release.current);
        if (occupied(frame, applied.current.alerts)) setPriorityGate?.(true);
        else if (occupied(previous, applied.current.alerts) || frame.events?.length) {
          release.current = setTimeout(() => { if (!occupied(state.current, applied.current.alerts)) setPriorityGate?.(false); }, 700);
        } else setPriorityGate?.(false);
        pumpRadio();
        if (planOnly) return;
        if (frame.drill) {
          if (drillSerial != null && frame.drill.serial > drillSerial) {
            for (const event of frame.drill.events || []) {
              const sound = event.serial > drillSerial ? eventSound(event) : null;
              if (sound) playBeep(sound, { outputId: outputRef.current, volume: volumeRef.current, muted: mutedRef.current });
            }
          }
          drillSerial = frame.drill.serial ?? drillSerial;
        }
        if (!frame.active) {
          return;
        }
        const events = (frame.type === 'ready' && frame.current_key
          ? [{ key: frame.current_key, audio_key: frame.current_audio_key, state: frame.state, run_id: frame.run_id, expires_in_ms: 600 }]
          : (frame.events || []).filter((event) => event.serial > lastSerial))
          .filter((event) => event.key !== 'unavailable');
        lastSerial = Math.max(lastSerial, frame.serial ?? -1);
        // The newest authoritative state replaces pending/playing old calls.
        const event = events.at(-1);
        if (!event || !voiceEventAllowed(event, applied.current.alerts) || event.state !== frame.raw_state || event.state !== frame.state
          || event.run_id !== frame.run_id || !(event.expires_in_ms > 0)) { pumpOverlap(); return; }
        const expires = now + Math.min(600, event.expires_in_ms);
        setView((current) => ({ ...current, last_text: overlapClip(clips.current, event.key, event.audio_key, event.variant)?.text || event.text, last_spoken_text: null, last_engineer: 'spotter' }));
        const pending = { key: event.key, audioKey: event.audio_key, variant: event.variant, delivered: false, inFlight: false,
          retryAt: 0, attempts: 0, valid: () => overlapPending.current === pending && !stopped && ticket === epoch.current && state.current.active
            && voiceEventAllowed(event, applied.current.alerts)
            && state.current.state === event.state && state.current.run_id === event.run_id
            && state.current.profile === frame.profile
            && (state.current.raw_state === event.state || (event.state > 1 && state.current.raw_state === 1))
            && (event.state > 1 || Date.now() < expires) && Date.now() - lastFrame.current < 600 };
        overlapPending.current = pending;
        pumpOverlap();
      };
      socket.onclose = () => {
        if (stopped || socket !== currentSocket || ticket !== epoch.current) return;
        closing = true; lost('socket_closed'); clearTimeout(closeWait); clearTimeout(retry); retry = setTimeout(connect, CONNECTION_RETRY_MS);
      };
      socket.onerror = () => {
        if (!stopped && socket === currentSocket && !closing) { lost('socket_error'); retireSocket(); }
      };
    };
    connect();
    const watchdog = setInterval(() => {
      const now = Date.now(), age = now - lastFrame.current;
      // Stale directions are unsafe immediately. A brief gap can recover on the
      // existing socket; closing it here would add the one-second retry delay.
      if (age > FRAME_FRESH_MS) {
        lost();
        if (age > CONNECTION_RECOVERY_MS && !closing)retireSocket();
      } else pumpOverlap();
      if (stableSince != null && now - stableSince >= CONNECTION_STABLE_MS) lossChecked = false;
      const verificationExpired=outage?.verifiedAt!=null && now-outage.verifiedAt>=CONNECTION_RECOVERY_MS;
      if (outage?.eligible && (!lossChecked || verificationExpired) && now - outage.since >= CONNECTION_RECOVERY_MS) {
        const pending = outage;
        lossChecked = true;pending.verifiedAt=null;
        verifySource(pending);
      }
    }, 100);
    return () => { stopped = true; healthProbe?.cancel(); cancelRender('connection_closed'); overlapPending.current = null; clearTimeout(retry); clearTimeout(closeWait); clearTimeout(release.current); clearInterval(watchdog); socket?.close(); cancelPriority?.(); };
  }, [enabled, planOnly, readyGame, activeGame, apiBase, announce, cancelPriority, setPriorityGate, pumpRadio, pumpOverlap, logEvent, cancelRender]);
  const test = () => {
    if (!state.current.occupied) announce('test', () => !state.current.occupied);
  };
  // The spotter speaks from this tab: closing or reloading it while on asks first (the browser shows its own wording).
  useEffect(() => {
    if (!enabled || readyGame !== activeGame) return undefined;
    const ask = (event) => { event.preventDefault(); event.returnValue = ''; return ''; };
    window.addEventListener('beforeunload', ask);
    return () => window.removeEventListener('beforeunload', ask);
  }, [enabled, readyGame, activeGame]);

  return { enabled, preparing, view, error, voice, settings, settingsBusy, library, changeSettings, toggle: enable, test };
}
