import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useGame, useGameSettings } from './lib/gameContext';
import { readGameItem, writeGameItem } from './lib/gameStorage';
import { RESUMABLE, MAX_RESUMES, DEFAULT_RATE, informationFits, informationWindow } from './voiceAudio';
import { eventSound, playBeep } from './drillBeeps';
import useVoiceLibrary, { cleanVoiceSettings, effectiveVoiceSettings, voiceSelectionKey, voiceSelections } from './lib/voiceLibrary';
import { readAlerts, voiceEventAllowed } from './lib/voiceAlerts';
import { banterObservation } from './banterObservation';
import { createRadioAttempt, radioDiagnostic, createRadioWait, observeRadioWait, snapshotRadioWait, observeRadioPreparation, observeRadioWindow, observeRadioMedia, observeRadioPath } from './lib/radioDiagnostics';
import { controlSpeechFits, radioSpeechBudget, selectedAudioTiming, speechPlaybackRate, straightSpeechFits } from './lib/radioSpeechTiming';
import { lapAlreadyStarted, rememberLapStart } from './lib/lapDeliveryLedger';
import { localTransportAge } from './lib/localTransportAge';
import { safetyAudioClass } from './lib/safetyAudio';
import { useVoiceMutationLane, VOICE_MUTATION_BUSY, VOICE_CONFIRMATION_DELAY, VOICE_CONFIRMATION_UNKNOWN } from './lib/voiceMutationLane';
export { VOICE_SELECTION_TIMEOUT_MS } from './lib/voiceMutationLane';

const SETTINGS_KEY = 'iracing.spotter.settings';
export const RADIO_RENDER_TIMEOUT_MS = 8000;
// Await the raw request. Only a received response permits the next mutation.
async function selectionJson(lane, url, body) {
  const response = await lane.request(url, { method: url.endsWith('/prepare') ? 'POST' : 'PUT',
    headers: PREPARE_HEADERS, body: JSON.stringify(body) });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result?.detail === 'string' ? result.detail : '음성팩을 적용하지 못했습니다.');
  if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('음성팩 적용 응답을 확인하지 못했습니다.');
  return result;
}
const MAX_PLAYBACK_ATTEMPTS = 3;
const MAX_RENDER_ATTEMPTS = 3;
const FRAME_FRESH_MS = 600;
const CURRENT_SIDE = new Map([[2, 'left'], [3, 'right'], [4, 'both'], [5, 'two_left'], [6, 'two_right']]);
const CONNECTION_RECOVERY_MS = 3000;
const CONNECTION_STABLE_MS = 3000;
const CONNECTION_HEALTH_TIMEOUT_MS = 1000;
const CONNECTION_RETRY_MS = 1000;
const MAX_HEALTH_RETRY_MS = 30000;
const PREPARE_HEADERS = { 'Content-Type': 'application/json', Accept: 'application/json; spotter=compact' };
const MISSING_SPOTTER_AUDIO = '스포터 음원을 찾지 못했습니다. 스포터를 껐다 켜서 다시 준비해 주세요.';
export const SPOTTER_VOICES = [['Fenrir', '남성 · 기본'], ['Algieba', '남성'], ['Schedar', '남성'], ['Aoede', '여성']];
const DEFAULT_SETTINGS = { voice: 'Fenrir', formation_calls: 5, repeat_seconds: 3, clear_delay: .15, traffic_enabled: true, pit_box_enabled: false };
const savedSettings = game => {
  try {
    const saved = JSON.parse(readGameItem(SETTINGS_KEY, game));
    const alerts = readAlerts('spotter', game, saved || {});
    const calls = saved?.formation_calls;
    return { alerts, voice: SPOTTER_VOICES.some(([name]) => name === saved?.voice) ? saved.voice : 'Fenrir',
      voice_packs: saved?.voice_packs && typeof saved.voice_packs === 'object' && !Array.isArray(saved.voice_packs) ? voiceSelections(saved) : undefined,
      custom_pack: typeof saved?.custom_pack === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}@[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(saved.custom_pack) ? saved.custom_pack : null,
      formation_calls: Number.isInteger(calls) && calls >= (alerts.formation ? 1 : 0) && calls <= 8 ? calls : DEFAULT_SETTINGS.formation_calls,
      repeat_seconds: [2, 3, 5].includes(saved?.repeat_seconds) ? saved.repeat_seconds : 3,
      clear_delay: [.15, .3, .5].includes(saved?.clear_delay) ? saved.clear_delay : .15,
      traffic_enabled: saved?.traffic_enabled !== false, pit_box_enabled: saved?.pit_box_enabled === true };
  } catch { return { ...DEFAULT_SETTINGS, alerts: readAlerts('spotter', game) }; }
};

const storeSettings = (game, value) => writeGameItem(SETTINGS_KEY, game, JSON.stringify(value));
const alertKey = value => value ? JSON.stringify(Object.entries(value).sort(([a], [b]) => a.localeCompare(b))) : '';

const occupied = (frame, alerts) => frame.occupied && alerts?.overlap !== false;
const currentSideEvent = (event, frame, alerts) => event && event.state === frame.raw_state && event.state === frame.state
  && event.run_id === frame.run_id && event.expires_in_ms > 0 && voiceEventAllowed(event, alerts);
const drillLinked = frame => frame.active && !['OFF_TRACK', 'REPLAY', 'DISCONNECTED'].includes(frame.link_state)
  && (!frame.radio || (frame.radio.connected && frame.radio.run_id === frame.run_id));
const drillClear = frame => !frame.occupied && frame.raw_state === 1 && frame.state === 1;

function restorePreparedClips(manifest) {
  for (const clip of Object.values(manifest.clips || {})) {
    if (clip.audio_base64 === undefined && clip.variants?.[0]?.audio_base64) {
      clip.audio_base64 = clip.variants[0].audio_base64;
    }
  }
  return manifest;
}

function rememberEvent(history, id) {
  history.add(id);
  if (history.size > 256) history.delete(history.values().next().value);
}

const rowObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const rowList = value => value == null || (Array.isArray(value) && value.every(rowObject));
const validFrameLists = frame => rowList(frame.events) && rowList(frame.radio?.events)
  && rowList(frame.drill?.events) && rowList(frame.banter_shadow) && rowList(frame.oval_shadow)
  && rowList(frame.radio?.traffic?.nearby);

function closeSocket(socket) {
  try { socket?.close(); } catch { /* Retry is independent of the old socket's close handshake. */ }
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
    if (!Array.isArray(columns) || !Array.isArray(rows) || !columns.every(key => typeof key === 'string')
      || !rows.every(values => Array.isArray(values) && values.length === columns.length)) {
      throw new Error('Incomplete spotter traffic frame');
    }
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
const isLap = event => event.immediate || event.deferred_lap;
const NUMERIC_LAP_KEYS = new Set(['lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred']);
const NUMERIC_LAP_ENGINEERS = new Set(['spotter', 'coach', 'race', 'strategy']);
const numericBriefLap = (event, radio) => NUMERIC_LAP_KEYS.has(event.key) && event.lap_content === 'numeric_only'
  && radio?.lap_window?.basis === 'measured_numeric_brief' && radio.lap_window.traffic === 'CLEAR';
// Explicit null is unknown; only legacy producers lacking the field fall back.
const lapWindow = (radio, event) => radio?.lap_window?.basis === 'measured_numeric_brief' && !numericBriefLap(event, radio)
  ? radio.workload_in_s : radio && Object.hasOwn(radio, 'lap_workload_in_s') ? radio.lap_workload_in_s : radio?.workload_in_s;
const numericLapValue = text => {
  if (typeof text !== 'string') return null;
  const match = text.match(/(?:(\d+)\s*분\s*)?(\d+(?:\.\d+)?)\s*초(?:\s*(\d)(?!\d))?/);
  return match ? Number(match[1] || 0) * 60 + Number(match[2]) + Number(match[3] || 0) / 10 : null;
};
const numericOnlyLap = event => event && NUMERIC_LAP_KEYS.has(event.key) && isLap(event) && event.lap_content === 'numeric_only';
// A declared numeric request or policy basis must not fall through to the
// unmarked legacy receipt path when its identity is incomplete.
const markedNumericLap = (event, radio) => NUMERIC_LAP_KEYS.has(event.key) && event.lap_content === 'numeric_only'
  && (Object.hasOwn(event, 'speech_text') || Object.hasOwn(radio?.lap_window || {}, 'basis'));
const numericLapIdentity = event => {
  const value = numericLapValue(event?.speech_text);
  return numericOnlyLap(event)
    && typeof event.id === 'string' && event.id && typeof event.run_id === 'string' && event.run_id
    && Object.hasOwn(event, 'engineer') && typeof event.engineer === 'string' && NUMERIC_LAP_ENGINEERS.has(event.engineer)
    && typeof event.lap_delivery_key === 'string' && event.lap_delivery_key && event.lap_delivery_key.length <= 200
    && Number.isFinite(value) && value > 0
    ? { id: event.id, run_id: event.run_id, key: event.key, engineer: event.engineer,
      lap_delivery_key: event.lap_delivery_key, lap_content: event.lap_content, value } : null;
};
const sameNumericLap = (identity, event) => {
  const current = numericLapIdentity(event);
  return Boolean(identity && current && Object.keys(identity).every(key => identity[key] === current[key]));
};
const numericSource = source => source === 'prepared_numeric' || source === 'selected_sentence';
const completeNumericResponse = (identity, result) => {
  const audio = result.audio_parts?.length ? result.audio_parts : result.audio_base64;
  const measured = selectedAudioTiming(result.audio_timing, audio);
  const text = result.spoken_text ?? result.event?.spoken_text;
  const spoken = numericLapValue(text);
  if (result.event?.speech_source === 'selected_sentence') {
    const e = result.event;
    // Only the selected pack's single approved, measured same-number lap sentence.
    const wording = typeof text === 'string' && text.replace(/(?:\d+분 )?\d+초 \d/, '{lap}');
    if (typeof e.key !== 'string') return false;
    const templates = e.key.startsWith('personal_best')
      ? ['세션 베스트입니다. {lap}입니다.', '베스트 랩 나왔습니다. {lap}입니다.']
      : ['{lap}입니다.', '랩타임. {lap}.', '이번 랩 {lap}입니다.', '방금 랩 {lap}입니다.', '{lap} 나왔습니다.', '랩타임은 {lap}입니다.'];
    if (text !== e.spoken_text || text !== e.speech_text || !Array.isArray(e.speech_parts)
      || e.speech_parts.length !== 1 || text !== e.speech_parts[0] || result.dropped_parts
      || !templates.includes(wording)) return false;
  }
  return sameNumericLap(identity, result.event) && !result.audio_fallback_key
    && numericSource(result.event.speech_source) && result.event.numeric_audio_missing === false
    && (!Object.hasOwn(result, 'audio_parts') || Array.isArray(result.audio_parts))
    && measured?.parts === 1 && Number.isFinite(spoken) && Math.abs(spoken - identity.value) <= .051;
};
// Only a fresh, single official numeric lap may start without a predicted straight.
const immediateRoad = (event, frame) => {
  const road = frame.radio?.lap_window;
  if (event.immediate !== true || event.deferred_lap || event.priority !== 1 || frame.occupied
    || !['lap_time', 'personal_best'].includes(event.key) || event.lap_content !== 'numeric_only'
    || road?.basis !== 'measured_numeric_brief' || road.immediate_safe !== true) return false;
  if (road.traffic === 'CLEAR') return !closeBattle(frame);
  // Only the server's full-field check can distinguish proximity from overlap.
  if (road.traffic === 'FRONT_NEAR') return (frame.radio.traffic?.nearby || []).every(car =>
    car.side === 'ahead' || car.side === 'behind');
  return road.traffic === 'REAR_ONLY' && (frame.radio.traffic?.nearby || []).every(car =>
    car.side === 'behind' || (!car.close && car.gap_estimate_s > .7));
};
const immediateLap = (event, frame) => immediateRoad(event, frame) && Boolean(event.id)
  && frame.radio.lap_window.immediate_id === event.id && frame.radio.run_id === event.run_id;
const trafficAllowed = (event, frame) => isLap(event)
  ? immediateLap(event, frame) || (!frame.occupied && (frame.radio?.lap_window?.basis === 'measured_numeric_brief' && !numericBriefLap(event, frame.radio)
    ? frame.radio.lap_window.strict_safe : frame.radio?.lap_window?.safe) === true && ['CLEAR', 'REAR_ONLY'].includes(frame.radio.lap_window.traffic)
    && (frame.radio.lap_window.traffic !== 'REAR_ONLY' || event.lap_content === 'numeric_only'))
  : event.group !== 'control_advice' || !closeBattle(frame);
// Only selected media can attest to spoken content. Keep this value local to
// its invocation, so queue eviction and later selection changes cannot edit it.
const renderedAudioReceipt = (audio, prepared) => {
  const parts = Array.isArray(audio) ? audio : [audio];
  if (typeof prepared?.spokenText !== 'string' || !parts.length || parts.length > 32
    || parts.some(part => typeof part !== 'string' || !part)) return undefined;
  return Object.freeze({ spoken_text: prepared.spokenText.slice(0, 2000),
    ...(typeof prepared.speechSource === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(prepared.speechSource) ? { source: prepared.speechSource } : {}),
    ...(typeof prepared.numericAudioMissing === 'boolean' ? { numeric_audio_missing: prepared.numericAudioMissing } : {}),
    retained_parts: parts.length });
};
export default function useSpotter(apiBase, audioOutput, { busy = false, specialists = true, racePlanEnabled = false, racePlanSpeak = true, racePlanOff = 0, level = 'all', wallAlerts: requestedWallAlerts, recordDelivery, classApproaches } = {}) {
  const requestedWallKey = alertKey(requestedWallAlerts);
  const wallAlerts = useMemo(() => {
    const entries = requestedWallKey ? JSON.parse(requestedWallKey) : null;
    return entries ? Object.fromEntries(entries.map(([key, value]) => [key, specialists ? value : key === 'race_tire_push' && value])) : undefined;
  }, [requestedWallKey, specialists]);
  const { selectedGame, activeGame } = useGame();
  const { play, setPriorityGate, cancelPriority, audioBusy, mustWait, preparePitEntry } = audioOutput;
  const { muted, volume, outputId } = audioOutput.applied || audioOutput;
  // The drill beeps follow the radio's output device and volume without reconnecting the socket.
  const outputRef = useRef(outputId); outputRef.current = outputId;
  const volumeRef = useRef(volume); volumeRef.current = volume ?? 1;
  const mutedRef = useRef(muted); mutedRef.current = Boolean(muted);
  const [enabled, setEnabled] = useState(false);
  const enabledNow = useRef(enabled); enabledNow.current = enabled;
  const [preparing, setPreparing] = useState(false);
  const planOnly = !enabled && !preparing && racePlanEnabled && specialists;
  const [view, setView] = useState(null);
  const [error, setError] = useState('');
  const [storedSettings, setSettings, storedApplied, transformSettingsMemory] = useGameSettings(savedSettings, storeSettings);
  const localApplied = useRef(storedApplied); localApplied.current = storedApplied;
  const library = useVoiceLibrary(apiBase, () => transformSettingsMemory(cleanVoiceSettings));
  const [lane, mutation] = useVoiceMutationLane(apiBase);
  // Remember removal canonicalization in memory, without migrating stored values.
  // Reinstalling a removed key must not resurrect an old hook snapshot.
  const canonical = useRef({});
  const canonicalSettings = (game, value) => {
    const previous = canonical.current[game];
    const clean = cleanVoiceSettings(previous?.source === value ? previous.value : value);
    canonical.current[game] = { source: value, value: clean };
    return clean;
  };
  const settings = canonicalSettings(selectedGame, storedSettings);
  const appliedSettings = canonicalSettings(activeGame, storedApplied);
  const applied = useRef(appliedSettings); applied.current = appliedSettings;
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [confirmation, setConfirmation] = useState(null);
  const [syncError, setSyncError] = useState('');
  const selectionTransaction = useRef(null), selectionGeneration = useRef(0);
  const owner = useRef({}), startIntent = useRef(false), lastRequested = useRef(null);
  const desired = useRef(null);
  const syncRequest = useRef(null);
  const [readyGame, setReadyGame] = useState(activeGame);
  const previousGame = useRef(activeGame), previousApi = useRef(apiBase), previousRemoval = useRef(library.removalRevision);
  const [voice, setVoice] = useState(settings.custom_pack || settings.voice);
  const overlapPending = useRef(null), frameDeadline = useRef(0);
  const clips = useRef(null), clipsRevision = useRef(null), clipsIdentity = useRef(null), epoch = useRef(0), mounted = useRef(true);
  const hasUsableClips = key => Boolean(clips.current?.test?.audio_base64 && clipsIdentity.current === key);
  const activeVoiceKey = voiceSelectionKey(activeGame, appliedSettings);
  const selectedVoiceKey = voiceSelectionKey(selectedGame, settings);
  const state = useRef({ active: false }), lastFrame = useRef(0), release = useRef(null);
  const lapApproach = useRef(null);
  const standby = Boolean(audioOutput.standby);
  const toneOwner = useRef(null), tones = useRef(new Set());
  const toneOwnerKey = JSON.stringify([standby, activeGame, enabled, outputId]);
  if (toneOwner.current?.key !== toneOwnerKey) toneOwner.current = { key: toneOwnerKey };
  const cancelTones = useCallback(() => {
    for (const controller of tones.current) controller.abort();
    tones.current.clear();
  }, []);
  useEffect(() => { cancelTones(); return cancelTones; }, [standby, activeGame, enabled, outputId, muted, volume, cancelTones]);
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
  output.current = { play, muted, volume, busy, specialists, racePlanEnabled, racePlanSpeak, racePlanOff, audioBusy, mustWait, canStartLap: audioOutput.canStartLap, level, wallAlerts, recordDelivery, classApproaches, standby, activeGame, spotterOn: enabled,
    playback: audioOutput.applied || audioOutput, isPriorityBlocked: audioOutput.isPriorityBlocked };
  const briefRate = speechPlaybackRate({}, ['one', 'two'], output.current.playback);
  const briefSpotterRate = speechPlaybackRate({ engineer: 'spotter' }, 'one', output.current.playback);
  const briefPitwallRate = speechPlaybackRate({ engineer: 'race' }, 'one', output.current.playback);
  const briefPlayback = useRef(null);
  briefPlayback.current = { rate: briefRate, spotterRate: briefSpotterRate, pitwallRate: briefPitwallRate };
  const previousBriefRate = useRef(`${briefRate}:${briefSpotterRate}:${briefPitwallRate}`);
  useEffect(() => {
    const signature = `${briefRate}:${briefSpotterRate}:${briefPitwallRate}`;
    if (previousBriefRate.current === signature) return undefined;
    previousBriefRate.current = signature;
    if (!enabled || standby || readyGame !== activeGame) return undefined;
    const controller = new AbortController();
    fetch(`${apiBase}/api/live-coach/spotter/brief-playback`, { method: 'PUT', signal: controller.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(briefPlayback.current) }).catch(() => {});
    return () => controller.abort();
  }, [apiBase, enabled, standby, readyGame, activeGame, briefRate, briefSpotterRate, briefPitwallRate]);
  // Once the pit wall voice is switched off, a plan offered before that stays silent after it is on again.
  const planOffers = useRef(new Map());
  // Control advice belongs to the pit wall only while the spotter is off.
  const wallCall = useCallback(event => event.group === 'race_plan'
    || (event.group === 'control_advice' && !output.current.spotterOn), []);
  const planOwned = useCallback((event, owned = wallCall(event)) => {
    if (!owned) return true;
    const offers = planOffers.current;
    if (!offers.has(event.id)) offers.set(event.id, output.current.racePlanOff);
    if (offers.size > 256) offers.delete(offers.keys().next().value);
    return offers.get(event.id) === output.current.racePlanOff;
  }, [wallCall]);
  const alertRevision = useRef(0);
  const reentryStarted = useRef({ run: null, cars: new Map() });
  const rendered = useRef(new Map()), lastView = useRef(0);
  const pathObservations = useRef({});
  const recordPath = useCallback(reason => {
    const run = state.current.radio?.run_id || '';
    const generation = `${epoch.current}:${alertRevision.current}:${run}`;
    if (pathObservations.current.generation !== generation) pathObservations.current = { generation };
    const observation = observeRadioPath(pathObservations.current, reason);
    if (!observation) return;
    const attempt = createRadioAttempt(output.current.activeGame, epoch.current);
    output.current.recordDelivery?.observePath?.({ event_id: attempt.attempt_id, run_id: run, key: 'radio_path_observation',
      observation: { ...observation, game: output.current.activeGame, generation: epoch.current, selection_generation: alertRevision.current },
      backend_version: state.current.backend_version || state.current.radio?.backend_version || null,
      session_time: state.current.radio?.session_time ?? null }, reason);
  }, []);
  const startedLaps = useRef(new Map());
  // A reconnect or a settings toggle may reset the ordinary heard list.
  // Only a new server id can authorize another control playback.
  const settledControls = useRef(new Set());
  // An edit or reconnect can recreate queueWait. It cannot grant a fresh
  // preparation budget to a formation opener already requested on this page.
  const openingRequests = useRef(new Map());
  const logEvent = useCallback((event, status, reason = '', droppedParts, playback, renderedAudio) => {
    rememberLapStart(startedLaps.current, event, status);
    // A render can fail after the driver muted the current owner. A transient
    // failure receipt would authorize another attempt after unmuting.
    if (event.control_attempt && !settledControls.current.has(event.id)
      && (status === 'failed' || status === 'expired') && !playback?.started && !playback?.part_index
      && (output.current.muted || output.current.volume === 0)) {
      status = 'muted';
      reason = 'volume_or_mute';
    }
    if (event.control_attempt && ['started', 'completed', 'expired', 'failed', 'cancelled', 'interrupted', 'muted'].includes(status)) {
      const ids = settledControls.current;
      ids.add(event.id);
      if (ids.size > 64) ids.delete(ids.values().next().value);
    }
    const radio = state.current.radio || {};
    const waiting = snapshotRadioWait(event.queueWait);
    output.current.recordDelivery?.({ event_id: event.id, run_id: event.run_id || '', key: event.key,
      ...(event.lap_delivery_key ? { lap_delivery_key: event.lap_delivery_key } : {}),
      backend_version: event.backend_version || null,
      engineer: event.engineer || 'spotter', text: renderedAudio?.spoken_text ?? event.spoken_text ?? event.text ?? '', session_time: radio.session_time,
      lap_number: radio.lap_number, distance_pct: radio.distance_pct,
      ...(playback ? { playback } : {}),
      ...(renderedAudio ? { rendered_audio: renderedAudio } : {}),
      ...(event.connection ? { connection: event.connection } : {}),
      ...(waiting ? { waiting } : {}),
      ...(Number.isInteger(droppedParts) && droppedParts >= 0 ? { dropped_parts: droppedParts } : {}) }, status, reason);
  }, []);
  const radioQueue = useRef(new Map()), heard = useRef(new Set()), rendering = useRef(null), processing = useRef(new Set()), lastCall = useRef(0), resumed = useRef(new Map());
  const playbackFailures = useRef(new Map());
  const missingAudio = useRef(new Set());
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
        logEvent(pending.event, 'cancelled', reason, pending.droppedParts, pending.playback, pending.renderedAudio);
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
        rememberEvent(heard.current, event.id); radioQueue.current.delete(event.id);
      }
    }
    if (applied.current.alerts?.overlap === false) { cancelPriority?.(3); setPriorityGate?.(false); }
    if (!wallChanged || !(enabled || planOnly || startIntent.current)) return;
    syncRequest.current?.({ mode: 'settings' });
    // Enabling and a game transition apply all values in their existing handlers.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [appliedSettings.alerts, wallAlerts]);
  const disable = useCallback(() => {
    recordPath('disabled');
    epoch.current += 1;
    if (selectionTransaction.current) selectionGeneration.current += 1;
    startIntent.current = false; lastRequested.current = null; desired.current = null;
    lane.release(owner.current); selectionTransaction.current = null; setSettingsBusy(false);
    cancelRender('spotter_disabled');
    state.current = { active: false };
    overlapPending.current = null;
    for (const event of radioQueue.current.values()) if (!output.current.standby && !heard.current.has(event.id)
      && !pendingPlayback.current.get(event.id)?.logged) {
      const prepared = rendered.current.get(event.id);
      logEvent(event, 'cancelled', 'spotter_disabled', prepared?.droppedParts, undefined, renderedAudioReceipt(prepared?.audio, prepared));
    }
    radioQueue.current.clear(); heard.current.clear(); rendered.current.clear(); playbackFailures.current.clear();
    clearTimeout(release.current);
    cancelPriority?.(1, owner.current);
    enabledNow.current = false; setEnabled(false); setPreparing(false); setView(null);
  }, [cancelPriority, logEvent, cancelRender, recordPath, lane]);
  const lifecycle = useRef(null); lifecycle.current = { cancelRender, cancelPriority };
  useEffect(() => {
    mounted.current = true; owner.current = {}; lastRequested.current = null; desired.current = null;
    const currentOwner = owner.current;
    return () => {
      mounted.current = false; epoch.current += 1; selectionGeneration.current += 1;
      lane.release(currentOwner); selectionTransaction.current = null;
      lifecycle.current.cancelRender('page_closed'); overlapPending.current = null; clearTimeout(release.current); lifecycle.current.cancelPriority?.();
    };
  }, [lane]);

  const requestSelection = ({ value, mode = 'sync', save, rollback, explicit = false } = {}) => {
    if (explicit && lane.snapshot().busy) { setError(VOICE_MUTATION_BUSY); return Promise.resolve(false); }
    const prior = desired.current?.game === activeGame ? desired.current : null;
    value = value || prior?.value || applied.current;
    // Automatic alert updates retain the user's pending voice and its writer.
    // Only the latest generation may commit either settings or prepared clips.
    if (prior && !explicit) {
      save = save || prior.save;
      if (prior.mode === 'edit') mode = 'edit';
    }
    const currentOwner = owner.current, generation = ++selectionGeneration.current, ticket = epoch.current, game = activeGame;
    const task = { accepted: lane.snapshot().busy && lane.snapshot().operation?.kind !== 'install' }; selectionTransaction.current = task;
    const target = effectiveVoiceSettings(value);
    desired.current = { value: target, mode, save, rollback, game, generation };
    lastRequested.current = { owner: currentOwner, key: voiceSelectionKey(game, target) };
    const owns = () => mounted.current && owner.current === currentOwner && generation === selectionGeneration.current
      && ticket === epoch.current && output.current.activeGame === game;
    setConfirmation(null); setSyncError(''); setSettingsBusy(true);
    const execute = async () => {
      if (!owns()) return;
      task.accepted = true;
      // Removal may finish while this latest target waits behind its raw request.
      const current = effectiveVoiceSettings(target);
      const key = voiceSelectionKey(game, current);
      const body = { ...current, wall_alerts: output.current.wallAlerts, brief_playback: briefPlayback.current };
      const wantsStart = startIntent.current;
      const wasEnabled = enabledNow.current;
      // Coalescing can replace a transition with a settings-only request, but
      // cannot discard its missing-media requirement. A list revision alone
      // does not invalidate usable active safety clips of the same identity.
      const needsClips = wantsStart || (wasEnabled && (mode !== 'settings' || !hasUsableClips(key)));
      const prepared = async val => {
        const result = await selectionJson(lane, `${apiBase}/api/live-coach/spotter/prepare`, val);
        const manifest = restorePreparedClips(result);
        if (!manifest.clips?.test?.audio_base64) throw new Error('스포터 음성을 확인하지 못했습니다.');
        return manifest;
      };
      const commit = (val, manifest, writer, fulfillStart = false) => {
        if (!owns()) return;
        const confirmedKey = voiceSelectionKey(game, val);
        if (manifest) {
          clips.current = manifest.clips; clipsRevision.current = library.revision; clipsIdentity.current = confirmedKey;
          if (!output.current.standby) preparePitEntryClips();
        }
        // Check before publishing readiness. Rollback cannot fulfill a start;
        // successful enabled commits must have media for the current target.
        if (fulfillStart && (enabledNow.current || wantsStart)
          && (!hasUsableClips(key) || (wantsStart && clipsRevision.current !== library.revision))) {
          throw new Error('스포터 음성을 확인하지 못했습니다. 다시 켜서 준비해 주세요.');
        }
        if (writer) { applied.current = val; writer(val); }
        setVoice(val.custom_pack || val.voice);
        setConfirmation({ key: confirmedKey, game, generation, owner: currentOwner, apiBase, version: lane.snapshot().selectionVersion });
        setReadyGame(game);
        if (fulfillStart && wantsStart) {
          startIntent.current = false; enabledNow.current = true; setEnabled(true);
        }
      };
      if (mode === 'edit') {
        alertRevision.current += 1; cancelRender('voice_changed'); rendered.current.clear();
      }
      try {
        let manifest = null;
        const cachedStart = mode === 'start' && hasUsableClips(key) && clipsRevision.current === library.revision;
        if (needsClips && (mode === 'edit' || mode === 'start') && !cachedStart) manifest = await prepared(body);
        else {
          await selectionJson(lane, `${apiBase}/api/live-coach/spotter/settings`, body);
          if (!owns()) return;
          if (needsClips && !cachedStart) manifest = await prepared(body);
        }
        if (!owns()) return;
        commit(current, manifest, save, true);
        if (mode === 'edit') {
          for (const id of missingAudio.current) heard.current.delete(id);
          missingAudio.current.clear(); rendered.current.clear();
          for (const event of radioQueue.current.values()) {
            event.queueWait = createRadioWait(event.key, Date.now(), event.speech_required_s, !event.cached);
            event.prepareAfter = 0; playbackFailures.current.delete(event.id);
          }
        }
        setError('');
      } catch (failure) {
        if (!owns()) return;
        // Preserve the existing single rollback for a rejected explicit edit.
        // A lost transport cannot be undone by assuming that it stopped.
        if (rollback && mode !== 'edit' && localApplied.current === rollback.expected) {
          // Ordinary settings failure restores only local preferences. A failed
          // server rollback must never silence usable same-game safety clips.
          applied.current = rollback.value; localApplied.current = rollback.value; rollback.save(rollback.value);
        }
        if (mode === 'edit' && !lane.snapshot().uncertain) {
          const old = effectiveVoiceSettings(rollback?.value || applied.current);
          const oldBody = { ...old, wall_alerts: output.current.wallAlerts, brief_playback: briefPlayback.current };
          try {
            const manifest = wasEnabled ? await prepared(oldBody)
              : (await selectionJson(lane, `${apiBase}/api/live-coach/spotter/settings`, oldBody), null);
            commit(old, manifest, rollback?.save);
          } catch {
            if (owns()) { setSyncError(failure.message); setError('목소리 적용 상태를 확인하지 못했습니다. 스포터를 다시 켜서 준비해 주세요.'); disable(); }
          }
        }
        throw failure;
      }
    };
    const promise = explicit ? lane.run('selection', execute) : lane.schedule(currentOwner, execute);
    return promise.catch(failure => {
      if (owns()) {
        setConfirmation(null); setSyncError(failure.message); startIntent.current = false;
        if (enabledNow.current && !hasUsableClips(voiceSelectionKey(game, applied.current))) {
          // A failed transition/removal cannot leave ON with missing or stale
          // target media. Keep usable same-game safety and the separate plan toggle.
          enabledNow.current = false; setEnabled(false); setReadyGame(null); setView(null);
          setError('스포터 음성을 준비하지 못해 꺼졌습니다. 다시 켜서 준비해 주세요.');
        } else setError(failure.message);
      }
      return false;
    }).finally(() => {
      if (owns()) { desired.current = null; selectionTransaction.current = null; setSettingsBusy(false); setPreparing(false); }
    });
  };
  syncRequest.current = requestSelection;
  const enable = () => {
    if (enabled || startIntent.current) { disable(); return Promise.resolve(); }
    startIntent.current = true; setPreparing(true); setError('');
    return requestSelection({ mode: 'start' });
  };
  const changeSettings = patch => {
    const pending = desired.current?.game === activeGame ? desired.current : null;
    const previous = selectedGame === activeGame ? pending?.value || applied.current : settings;
    const next = { ...previous, ...patch };
    if (selectedGame !== activeGame) { setSettings(next); return Promise.resolve(); }
    const voiceChanged = voiceSelectionKey(activeGame, next) !== voiceSelectionKey(activeGame, previous);
    if (voiceChanged) return requestSelection({ value: next, mode: 'edit', save: setSettings, explicit: true });
    if (pending?.mode === 'edit') return requestSelection({ value: next, mode: 'edit', save: pending.save });
    const unchanged = Object.keys(patch).every(key => key === 'alerts' ? alertKey(next.alerts) === alertKey(previous.alerts)
      : ['voice_packs', 'custom_pack'].includes(key) ? true : next[key] === previous[key]);
    setSettings(next); applied.current = next; localApplied.current = next;
    if (unchanged) return Promise.resolve();
    return requestSelection({ value: next, mode: 'settings', rollback: { value: previous, expected: next, save: setSettings } });
  };
  const retrySelection = () => {
    if (lane.snapshot().busy || lane.snapshot().uncertain) return Promise.resolve();
    return requestSelection();
  };
  const retryStream = () => {
    if (lane.snapshot().busy || readyGame === activeGame || !racePlanEnabled || !specialists) return Promise.resolve();
    return requestSelection({ mode: 'settings' });
  };
  useEffect(() => {
    const gameChanged = previousGame.current !== activeGame || previousApi.current !== apiBase;
    const removalChanged = previousRemoval.current !== library.removalRevision;
    previousRemoval.current = library.removalRevision;
    previousGame.current = activeGame; previousApi.current = apiBase;
    if (gameChanged) {
      desired.current = null;
      lifecycle.current.cancelRender('game_changed'); epoch.current += 1;
      setReadyGame(null); clips.current = null; clipsIdentity.current = null; state.current = { active: false };
      overlapPending.current = null; radioQueue.current.clear(); heard.current.clear(); rendered.current.clear(); playbackFailures.current.clear();
      clearTimeout(release.current); lifecycle.current.cancelPriority?.(); setView(null);
    }
    if (!gameChanged && !removalChanged && lastRequested.current?.owner === owner.current && lastRequested.current.key === activeVoiceKey) return;
    const unchangedTarget = lastRequested.current?.owner === owner.current && lastRequested.current.key === activeVoiceKey;
    syncRequest.current({ mode: removalChanged && !gameChanged && unchangedTarget ? 'settings' : 'sync' });
    // Identity changes and completed removals reconcile once through the same
    // coalescing lane. Errors/list rerenders never schedule automatic retries.
  }, [activeGame, apiBase, activeVoiceKey, library.removalRevision]);

  const activeVoiceSelectionReady = !mutation.busy && !mutation.uncertain && !settingsBusy && !preparing
    && confirmation?.owner === owner.current && confirmation.apiBase === apiBase && confirmation.game === activeGame
    && confirmation.key === activeVoiceKey
    && confirmation.generation === selectionGeneration.current && confirmation.version === mutation.selectionVersion;
  const voiceSelectionReady = selectedGame === activeGame && activeVoiceSelectionReady
    && confirmation.key === selectedVoiceKey;
  const selectionStatus = mutation.uncertain ? 'unknown' : mutation.delayed ? 'delayed'
    : settingsBusy || mutation.busy || preparing ? 'pending' : syncError ? 'error' : voiceSelectionReady ? 'ready' : 'unconfirmed';
  const selectionSync = { status: selectionStatus, generation: confirmation?.generation ?? 0,
    message: mutation.uncertain ? VOICE_CONFIRMATION_UNKNOWN : mutation.delayed ? VOICE_CONFIRMATION_DELAY
      : selectionStatus === 'pending' ? '선택한 목소리를 적용·확인하고 있습니다.'
        : selectionStatus === 'error' ? '목소리 적용을 확인하지 못했습니다. 다시 적용해 주세요.'
          : selectionStatus === 'unconfirmed' ? '미리듣기 전에 선택한 목소리를 다시 적용해 주세요.' : '',
    canRetry: !mutation.busy && !mutation.uncertain && ['error', 'unconfirmed'].includes(selectionStatus) };
  const streamSync = racePlanEnabled && specialists && readyGame !== activeGame ? {
    message: settingsBusy || mutation.busy ? '기본 보고 연결을 준비하고 있습니다.' : '기본 보고 연결을 준비하지 못했습니다. 다시 준비해 주세요.',
    canRetry: !settingsBusy && !mutation.busy,
  } : null;
  const announce = useCallback(async (key, valid, variant = null, onStatus, audioKey = null, startDeadline, source = state.current, connection = null) => {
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
    const renderedAudio = renderedAudioReceipt(audio, { spokenText: selected?.spoken ?? selected?.text, speechSource: 'client_cached' });
    const status = (value, reason, playback) => {
      logEvent(event, value, reason, undefined, playback || radioDiagnostic(diagnostics, 'preparation'), renderedAudio);
      onStatus?.(value, reason);
    };
    if (audio && !settings.muted && settings.volume > 0) {
      try { return await settings.play(audio, 'audio/mpeg', { priority: 3, interrupt: true,
        safety: safetyAudioClass({ key, priority: 3 }), channel: 'spotter', valid, startDeadline, onStatus: status, diagnostics }); }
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
    }, pending.audioKey, pending.expires).then((started) => {
      if (overlapPending.current !== pending || !mounted.current) return;
      pending.inFlight = false;
      if (started && !['failed', 'cancelled', 'interrupted'].includes(pending.status)) {
        pending.delivered = true;
        if (!pending.status) setView((v) => ({ ...v, delivery_status: 'started' }));
      } else retry();
    });
  }, [announce]);
  // A silent pass has no occupied gate. Hold only the rear call while the
  // clear settles, waits for its first start/retry, or owns the player.
  const waitForClear = useCallback(event => {
    if (event.key !== 'close_behind') return false;
    const pending = overlapPending.current, alerts = applied.current.alerts;
    return (state.current.clear_pending === true && alerts?.clear !== false && alerts?.overlap !== false)
      || (pending?.key?.startsWith('clear_') && (pending.status === 'started' || (!pending.delivered && pending.valid())));
  }, []);
  // Use a single read-only selection pass for the current player and any
  // optional voice competing for the same gap between two telemetry frames.
  const radioSelection = useCallback((settings, current) => {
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
    const fits = (e, rate) => e.control_attempt
      ? controlSpeechFits(e, rendered.current.get(e.id), state.current.radio, lapApproach.current,
        Date.now(), output.current.playback, rate)
      : e.key === 'straight_brief'
      ? straightSpeechFits(state.current.radio, requiredFor(e, rate), (Date.now() - lastFrame.current) / 1000)
      : informationFits(state.current.radio, requiredFor(e, rate), e.brief === true);
    const observeWindow = (e) => observeRadioWindow(e.queueWait, e.key === 'straight_brief' ? 'strict' : e.immediate ? 'immediate' : e.brief ? 'brief' : 'strict',
      requiredFor(e), isLap(e) ? lapWindow(state.current.radio, e) : informationWindow(state.current.radio, e.key !== 'straight_brief' && e.brief === true), state.current.radio?.speech_learned_laps);
    const canPrepareLap = e => {
      const live = state.current.radio, approach = lapApproach.current;
      const received = (Date.now() - approach?.receivedAt) / 1000;
      return isLap(e) && numericBriefLap(e, live) && live.lap_window.preparable === true
        && [live.source_age_s, approach?.transportAge, received].every(Number.isFinite)
        && live.source_age_s >= 0 && approach.transportAge >= 0 && received >= 0
        && live.source_age_s + approach.transportAge + received < .5;
    };
    const quietFor = (e, rate) => {
      if (e.control_attempt) return output.current.muted || output.current.volume === 0 || fits(e, rate);
      if (e.key === 'straight_brief') return state.current.radio?.quiet
        && (output.current.muted || output.current.volume === 0 || fits(e, rate));
      if (!isLap(e)) return workloadFor(e) && fits(e, rate);
      const prepared = rendered.current.get(e.id) || (e.cached ? cachedTiming(e) : undefined);
      const measured = selectedAudioTiming(prepared?.audioTiming, prepared?.audio);
      const live = state.current.radio;
      const available = lapWindow(live, e);
      const atLine = immediateLap(e, state.current);
      const boundedNumeric = atLine || numericBriefLap(e, live) || (live?.lap_window?.basis !== 'measured_numeric_brief' && live?.lap_window?.single_lap === true);
      let age = (Date.now() - lastFrame.current) / 1000;
      let required = requiredFor(e, rate);
      if (boundedNumeric) {
        const approach = lapApproach.current;
        const sourceAge = live.source_age_s, transportAge = approach?.transportAge;
        const receivedAge = (Date.now() - approach?.receivedAt) / 1000;
        const hold = live.speech_hold_s;
        const spoken = numericLapValue(prepared?.spokenText), requested = numericLapValue(e.speech_text);
        if (!approach?.advancing || approach.run !== live.run_id || approach.at !== live.session_time
          || ![sourceAge, transportAge, receivedAge, required, hold].every(Number.isFinite)
          || sourceAge < 0 || transportAge < 0 || receivedAge < 0 || sourceAge + transportAge + receivedAge >= .5
          || measured?.parts !== 1 || prepared?.numericAudioMissing !== false || prepared?.lapContent !== 'numeric_only'
          || e.lap_content !== 'numeric_only' || spoken === null || requested === null || Math.abs(spoken - requested) > .051) return false;
        if (atLine && measured.duration <= 4 && numericLapIdentity(e)
          && e.run_id === live.run_id && numericSource(prepared.speechSource)) return true;
        if (live.lap_window.traffic === 'FRONT_NEAR') return false;
        age = sourceAge + transportAge + receivedAge;
        required += Math.max(0, hold);
      }
      return trafficAllowed(e, state.current) && measured && Number.isFinite(available)
        && Number.isFinite(age) && age >= 0 && available - age >= required
        && (state.current.radio.lap_window.traffic !== 'REAR_ONLY' || (measured.parts === 1 && prepared.lapContent === 'numeric_only' && !prepared.numericAudioMissing));
    };
    const select = () => {
      const events = [...radioQueue.current.values()].filter((event) => !heard.current.has(event.id)
        && !waitForClear(event)
        && (!selectionTransaction.current?.accepted || (event.priority >= 2 && event.cached))
        && !lapAlreadyStarted(startedLaps.current, event, true)
        && !processing.current.has(event.id) && Date.now() < event.local_expires
        && Date.now() >= (playbackFailures.current.get(event.id)?.retryAt || 0)
        && Date.now() >= (event.prepareAfter || 0)
        && voiceEventAllowed(event, applied.current.alerts, settings.wallAlerts)
        && (!markedNumericLap(event, current.radio) || numericLapIdentity(event))
        && (event.key === 'blue' || event.group === 'race_plan' || !settings.classApproaches?.heard(event.run_id, event.class_notice))
        && (trafficAllowed(event, current) || canPrepareLap(event))
        // The corner drill's warm-up voice is part of a drill the driver started: always played.
        && (settings.wallAlerts || event.key?.startsWith('drill_') || settings.level === 'all' || !['pace_detail', 'incident_coaching', 'corner_focus', 'straight_brief'].includes(event.key))
        && (settings.wallAlerts || settings.specialists || event.engineer === 'spotter' || event.key?.startsWith('drill_')))
        .sort((a, b) => b.priority - a.priority || Number(a.key === 'reentry_approach') - Number(b.key === 'reentry_approach')
          || Number(Boolean(b.immediate)) - Number(Boolean(a.immediate)) || a.serial - b.serial);
      // Prepare a short call before its driving window; cloud latency must not
      // consume the only quiet moment after crossing the line.
      const readyEvent = events.find((e) => trafficAllowed(e, current) && (e.cached || rendered.current.has(e.id) || !(e.immediate ? lapRendering : rendering).current)
        && (e.priority >= 2 || (!settings.busy && (!settings.audioBusy?.() || (e.immediate && settings.canStartLap?.()))
        && ((!e.cached && !rendered.current.has(e.id)) || quietFor(e)) && (e.immediate || Date.now() - lastCall.current > 1200))));
      return { events, readyEvent };
    };
    return { workloadFor, fits, observeWindow, canPrepareLap, quietFor, select };
  }, [waitForClear]);
  const pumpRadio = useCallback(async () => {
    const settings = output.current, current = state.current;
    // A standby tab neither renders nor acknowledges: the speaking tab owns every call.
    if (settings.standby) { recordPath('standby_skip'); return; }
    const { workloadFor, fits, observeWindow, canPrepareLap, quietFor, select } = radioSelection(settings, current);
    // Reuse each queue entry's bounded summary across fresh frames. No additional
    // state updates, timers, delivery rows or requests are made for observations.
    const observeQueue = (selected, globalReason) => {
      const now = Date.now();
      for (const e of radioQueue.current.values()) {
        if (!e.queueWait || heard.current.has(e.id) || now >= e.local_expires) continue;
        if (e.priority < 2) observeWindow(e);
        let reason = globalReason;
        if (!reason) {
          if (processing.current.has(e.id)) reason = pendingPlayback.current.has(e.id) ? 'playback_pending'
            : (e.immediate ? lapRendering : rendering).current?.event.id === e.id ? 'preparing_audio' : 'processing';
          else if (now < Math.max(playbackFailures.current.get(e.id)?.retryAt || 0, e.prepareAfter || 0)) reason = 'retry_backoff';
          else if (!voiceEventAllowed(e, applied.current.alerts, settings.wallAlerts)) reason = 'alerts_disabled';
          else if (waitForClear(e)) reason = 'overlap';
          else if (!trafficAllowed(e, current)) reason = isLap(e)
            ? !current.radio?.lap_window || current.radio.lap_window.traffic === 'UNKNOWN' ? 'lap_traffic_unknown'
              : !current.radio.lap_window.safe ? 'lap_safety_hold' : 'close_battle'
            : 'close_battle';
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
        : Date.now() >= frameDeadline.current ? 'stale_frame' : null;
    if (globalReason) {
      recordPath(globalReason === 'overlap' ? 'safety_hold' : globalReason === 'radio_disconnected' ? 'disconnected' : 'stale_frame');
      observeQueue(null, globalReason); return;
    }
    recordPath(radioQueue.current.size ? 'candidate' : 'no_candidate');
    const { events, readyEvent } = select();
    // Read prepared clips while another call owns playback. The server's
    // prepared=1 route never synthesizes; playback still uses every live gate.
    const event = readyEvent || events.find(e => !e.cached && !rendered.current.has(e.id)
      && !(e.immediate ? lapRendering : rendering).current && e.local_expires - Date.now() >= 250
      && !openingRequests.current.get(e.id)?.deferred
      && Date.now() >= (e.prepareAfter || 0));
    const preparingOnly = Boolean(event && !readyEvent);
    observeQueue(event);
    if (!event) return;
    const formationPath = event.key === 'formation_brief' && event.formation_opening === true;
    const minimalPath = isLap(event) || event.key === 'straight_brief' || formationPath;
    const renderSlot = event.immediate ? lapRendering : rendering;
    const ticket = epoch.current;
    const revision = alertRevision.current;
    const numericIdentity = rendered.current.get(event.id)?.lapIdentity
      || numericLapIdentity(event);
    const selectionTicket = selectionGeneration.current, selectedClips = clipsIdentity.current, selectedRevision = clipsRevision.current;
    const opening = openingRequests.current.get(event.id);
    const sameOpening = item => item?.id === event.id && item.run_id === event.run_id
      && item.key === 'formation_brief' && item.engineer === 'race' && item.formation_opening === true;
    const ownsOpening = () => {
      const live = radioQueue.current.get(event.id);
      const original = openingRequests.current.get(event.id);
      return original && sameOpening(live) && live.queueWait === original.wait && live.run_id === original.run
        && original.epoch === epoch.current && original.alerts === alertRevision.current
        && original.selection === selectionGeneration.current && original.game === output.current.activeGame
        && original.clips === clipsIdentity.current && original.revision === clipsRevision.current;
    };
    if ((opening && !ownsOpening()) || (formationPath && !sameOpening(event))) {
      rememberEvent(heard.current, event.id);
      rendered.current.delete(event.id);
      logEvent(event, 'cancelled', 'condition_or_session_changed');
      return;
    }
    const formationFallback = formationPath && opening?.fallbackReason;
    // A temporary driving hold blocks speech, but does not revoke this request.
    const ownsOpeningResponse = () => mounted.current && enabledNow.current && !output.current.standby
      && ownsOpening() && !heard.current.has(event.id) && state.current.radio?.run_id === event.run_id
      && Date.now() < event.local_expires && Date.now() < radioQueue.current.get(event.id).local_expires;
    if (formationPath && opening && (settings.muted || settings.volume === 0)) {
      logEvent(event, 'muted', 'volume_or_mute');
      rememberEvent(heard.current, event.id);
      return;
    }
    // Completed immutable media belongs to the request and canonical queue,
    // independently of a temporary current driving/preparation hold.
    const ownsNumericResponse = () => {
      const canonical = radioQueue.current.get(event.id), now = Date.now();
      return Boolean(numericIdentity && Number.isSafeInteger(now) && now >= 0 && mounted.current && enabledNow.current && !output.current.standby
        && ticket === epoch.current && revision === alertRevision.current
        && selectionTicket === selectionGeneration.current && !selectionTransaction.current?.accepted
        && typeof selectedClips === 'string' && selectedClips === clipsIdentity.current && selectedRevision === clipsRevision.current
        && output.current.activeGame === settings.activeGame && state.current.radio?.run_id === event.run_id
        && sameNumericLap(numericIdentity, canonical)
        && Number.isFinite(event.local_expires) && now < event.local_expires
        && Number.isFinite(canonical.local_expires) && now < canonical.local_expires
        && voiceEventAllowed(canonical, applied.current.alerts, output.current.wallAlerts)
        && !lapAlreadyStarted(startedLaps.current, event) && !lapAlreadyStarted(startedLaps.current, canonical));
    };
    const reentry = event.key === 'reentry_approach';
    const rival = event.key === 'class_pass_rival';
    const routineStrategy = event.key === 'position' || (event.group === 'race_plan'
      && (event.key.startsWith('pit_cycle_') || event.key.startsWith('fuel_defence')));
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
      && (event.group !== 'race_plan' || output.current.racePlanEnabled) && planOwned(event)
      && (!selectionTransaction.current?.accepted || (event.priority >= 2 && event.cached))
      && revision === alertRevision.current && voiceEventAllowed(event, applied.current.alerts, output.current.wallAlerts)
      && state.current.radio.run_id === event.run_id && !occupied(state.current, applied.current.alerts)
      && (!rival || state.current.raw_state === 1)
      && (trafficAllowed(event, state.current) || (preparingOnly && canPrepareLap(event)))
      && (output.current.wallAlerts || output.current.specialists || event.engineer === 'spotter' || event.key?.startsWith('drill_'))
      && (preparingOnly || event.priority >= 2 || !output.current.busy)
      && (!numericIdentity || ownsNumericResponse())
      && (!formationPath || ownsOpening() || (!openingRequests.current.has(event.id) && sameOpening(radioQueue.current.get(event.id))))
      && (!event.control_attempt || (selectionTicket === selectionGeneration.current
        && selectedClips === clipsIdentity.current && selectedRevision === clipsRevision.current))
      && Date.now() < event.local_expires && Date.now() < radioQueue.current.get(event.id)?.local_expires
      && Date.now() < frameDeadline.current;
    processing.current.add(event.id);
    const diagnostics = createRadioAttempt(settings.activeGame, ticket);
    const preparation = () => radioDiagnostic(diagnostics, 'preparation', false, { ended_at: Date.now() / 1000 });
    const retryPreparation = (reason, fallbackReason) => {
      const queued = radioQueue.current.get(event.id);
      if (!queued || !(formationPath ? ownsOpeningResponse() : valid())) return;
      if (formationPath) {
        if (output.current.muted || output.current.volume === 0) {
          logEvent(event, 'muted', 'volume_or_mute', undefined, preparation());
          rememberEvent(heard.current, event.id);
          return;
        }
        if (fallbackReason && !formationFallback && !heard.current.has(event.id)
          && !event.queueWait.preparation?.media_attempts) {
          const owner = openingRequests.current.get(event.id);
          owner.fallbackReason = fallbackReason;
          owner.deferred = false;
          queued.prepareAfter = Date.now() + 500;
          return;
        }
      }
      if (formationPath || !minimalPath || (event.queueWait?.preparation?.requests || 0) >= MAX_RENDER_ATTEMPTS) {
        logEvent(event, 'failed', reason, pending?.droppedParts, pending?.playback ?? preparation(), pending?.renderedAudio); rememberEvent(heard.current, event.id);
      } else queued.prepareAfter = Date.now() + 500 * 2 ** Math.max(0, (event.queueWait?.preparation?.requests || 1) - 1);
    };
    let flight, pending;
    try {
      let audio, droppedParts, mime = 'audio/mpeg', text = event.text;
      if (event.cached) {
        const clip = clips.current?.[event.audio_key || event.key];
        // A partial pack can move the flag-only take to a different index.
        const white = event.key === 'white' && settings.activeGame === 'iracing';
        // Explicit null means the pack and the prepared defaults both lack a safe call.
        const variant = white && clip?.flag_only !== undefined ? clip.flag_only
          : (white && clip?.variants?.find(take => take.text === event.text || take.source_text === event.text))
            || chooseReviewed(event.audio_key || event.key, clip, event.id) || clip?.variants?.[event.variant] || clip;
        audio = variant?.audio_base64;
        // The neutral finish clip is shared; its measured/provisional rank stays on screen.
        if (!event.audio_key) text = variant?.text || text;
        if (!audio) {
          if (valid()) {
            logEvent(event, 'failed', 'missing_clip', undefined, preparation());
            clipsRevision.current = null;
            setError(MISSING_SPOTTER_AUDIO); rememberEvent(heard.current, event.id);
          }
          return;
        }
        rendered.current.set(event.id, { audio, audioTiming: variant?.audio_timing,
          spokenText: variant?.spoken ?? variant?.text, speechSource: 'client_cached' });
      } else if (rendered.current.has(event.id)) {
        ({ audio, mime, droppedParts, displayText: text = event.text } = rendered.current.get(event.id));
      } else if (!settings.muted && settings.volume > 0) {
        if (formationPath ? opening && !formationFallback && !opening.deferred
          : minimalPath && (event.queueWait?.preparation?.requests || 0) >= MAX_RENDER_ATTEMPTS) {
          logEvent(event, 'failed', 'render_attempts_exhausted', undefined, preparation()); rememberEvent(heard.current, event.id); return;
        }
        const remaining = Math.max(0, event.local_expires - Date.now());
        const deadlineLimited = remaining <= RADIO_RENDER_TIMEOUT_MS;
        const budget = Math.min(RADIO_RENDER_TIMEOUT_MS, remaining);
        const preparationDetails = { deadline_remaining_ms: Math.min(120000, remaining), budget_ms: budget,
          render_attempt_id: diagnostics.attempt_id, selection_generation: revision,
          limit: deadlineLimited ? 'event_deadline' : 'request_timeout',
          ...(formationFallback ? { formation_fallback: true, formation_fallback_reason: formationFallback } : {}),
          server_expires_in_ms: Number.isFinite(event.expires_in_ms) ? Math.max(0, Math.min(120000, event.expires_in_ms)) : null,
          frame_age_ms: Math.max(0, Math.min(120000, Date.now() - lastFrame.current)),
          transport_age_ms: event.transport_age_ms ?? null };
        const expirePreparation = () => {
          if (mounted.current && ticket === epoch.current && state.current.radio?.run_id === event.run_id && !heard.current.has(event.id)) {
            logEvent(event, 'expired', 'event_deadline_expired', undefined, preparation());
            rememberEvent(heard.current, event.id);
          }
        };
        // A first local-only numeric read can still fit inside the final
        // quarter-second. Reserve two 30 Hz frames and never extend expiry.
        const tightLap = numericIdentity && !preparingOnly && immediateLap(event, state.current)
          && !event.queueWait?.preparation?.requests && lapApproach.current?.advancing;
        if (remaining < (tightLap ? 2000 / 30 : 250)) {
          observeRadioPreparation(event.queueWait, 'deadline_expired', Date.now(), preparationDetails);
          expirePreparation(); return;
        }
        if (formationPath) {
          if (opening) {
            opening.fallbackReason = null;
            opening.deferred = false;
          }
          else {
            const requests = openingRequests.current;
            requests.set(event.id, { wait: event.queueWait, run: event.run_id, epoch: ticket, alerts: revision,
              selection: selectionTicket, clips: selectedClips, revision: selectedRevision, game: settings.activeGame });
            if (requests.size > 64) requests.delete(requests.keys().next().value);
          }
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
          const query = new URLSearchParams();
          if (preparingOnly || formationFallback) query.set('prepared', '1');
          if (formationFallback) query.set('formation_fallback', '1');
          const suffix = query.toString() ? `?${query.toString()}` : '';
          const response = await fetch(`${apiBase}/api/live-coach/spotter/radio/${encodeURIComponent(event.id)}/render${suffix}`, { method: 'POST', signal: controller.signal });
          if (!controller.signal.aborted) observeRadioPreparation(event.queueWait, 'requested_response', Date.now(),
            { http_status: Number.isInteger(response.status) ? response.status : null });
          let result;
          try { result = await response.json(); }
          catch (error) {
            if (!formationPath) throw error;
            result = {};
          }
          if (formationPath && !result) result = {};
          if (!controller.signal.aborted) observeRadioPreparation(event.queueWait,
            !response.ok ? 'error' : result.missing_custom_audio ? 'missing_custom' : result.missing_prepared_audio ? 'missing_prepared'
              : result.busy ? 'deferred' : result.pending ? 'pending' : !result.event ? 'unavailable' : 'ready');
          return { response, result };
        };
        let renderedResponse;
        try { renderedResponse = await Promise.race([request(), cancelled]); }
        finally { clearTimeout(timer); }
        if (renderedResponse.cancelled) {
          if (renderedResponse.cancelled === 'event_deadline') expirePreparation();
          else if (renderedResponse.cancelled === 'request_timeout') {
            retryPreparation('audio_preparation_timeout', 'timeout');
          }
          return;
        }
        const { response, result } = renderedResponse;
        const readyNumeric = numericIdentity && response.ok && result.event && !result.busy && !result.pending
          && !result.missing_prepared_audio && !result.missing_custom_audio
          && (result.audio_parts?.length || result.audio_base64);
        if (readyNumeric) {
          if (controller.signal.aborted || renderSlot.current !== flight || !ownsNumericResponse()) return;
          if (response.status !== 200 || !completeNumericResponse(numericIdentity, result)) {
            retryPreparation('render_numeric_invalid'); return;
          }
        } else if (formationPath) {
          // A temporary driving hold can block playback without invalidating
          // the completed render. Keep the bytes until a fresh, safe frame.
          if (controller.signal.aborted || renderSlot.current !== flight || !ownsOpeningResponse()) return;
        } else if (!valid()) return;
        if (formationPath && (output.current.muted || output.current.volume === 0)) {
          logEvent(event, 'muted', 'volume_or_mute', undefined, preparation());
          rememberEvent(heard.current, event.id);
          return;
        }
        if (!response.ok) {
          if (minimalPath) {
            const failedOpening = response.status === 422 && result.detail?.code === 'formation_preparation_failed';
            const serverError = response.status >= 500 && response.status < 600;
            retryPreparation('audio_preparation_http_error', failedOpening ? 'render_failed' : serverError ? 'server_error' : null);
            return;
          }
          throw new Error(result.detail || '경기 안내 음성 준비 실패');
        }
        if (formationPath && !formationFallback && !result.missing_custom_audio
          && (result.busy === true || (preparingOnly && result.missing_prepared_audio))) {
          // A cache probe miss or an occupied synth did not try the detailed
          // call. Wait for a normal speaking window, under the original TTL.
          const owner = openingRequests.current.get(event.id);
          owner.deferred = true;
          owner.backoff = Math.min(2000, (owner.backoff || 250) * 2);
          radioQueue.current.get(event.id).prepareAfter = Date.now() + owner.backoff;
          observeRadioWait(event.queueWait, 'render_deferred');
          return;
        }
        if (result.missing_prepared_audio || result.missing_custom_audio) {
          missingAudio.current.add(event.id);
          if (missingAudio.current.size > 256) missingAudio.current.delete(missingAudio.current.values().next().value);
          logEvent(event, 'cancelled', result.missing_custom_audio ? 'missing_custom_audio' : 'missing_prepared_audio', undefined, preparation()); rememberEvent(heard.current, event.id); return;
        }
        if (formationPath) {
          const parts = result.audio_parts?.length ? result.audio_parts : [result.audio_base64];
          const validIntro = formationFallback
            ? result.audio_fallback_key === 'formation_intro' && result.event?.speech_source === 'prepared_fallback'
              && parts.length === 1 && typeof result.event?.spoken_text === 'string' && result.event.spoken_text.trim()
            : !result.audio_fallback_key;
          if (!sameOpening(result.event) || !validIntro || result.busy || result.pending
            || !Array.isArray(parts) || parts.some(part => typeof part !== 'string' || !part)) {
            retryPreparation(formationFallback ? 'formation_fallback_invalid' : 'formation_render_invalid');
            return;
          }
        }
        if (event.control_attempt) {
          const renderedEvent = result.event;
          const selected = result.audio_parts?.length ? result.audio_parts : result.audio_base64;
          const busy = result.busy && !result.prepared_unavailable;
          if (result.busy || !renderedEvent || result.dropped_parts
            || ['run_id','id','key','engineer','control_parts','control_window','control_level','control_attempt']
              .some(field => event[field] !== renderedEvent[field])
            || selectedAudioTiming(result.audio_timing, selected)?.parts !== event.control_parts) {
            // A busy renderer must not receive a request on every frame. The
            // server can re-evaluate only a confirmed transient failure.
            logEvent(event, busy ? 'failed' : 'cancelled', busy ? 'audio_preparation_busy' : 'control_render_invalid',
              result.dropped_parts, preparation());
            rememberEvent(heard.current, event.id);
            return;
          }
        }
        if (result.busy || (numericIdentity && result.pending) || !result.event) {
          observeRadioWait(event.queueWait, 'render_deferred');
          if (minimalPath) retryPreparation(result.busy ? 'render_busy_exhausted' : result.pending ? 'render_pending_exhausted' : 'render_unavailable');
          else if (preparingOnly && radioQueue.current.has(event.id)) radioQueue.current.get(event.id).prepareAfter = Date.now() + 2000;
          return;
        }
        // Only retained whole sentences count toward the multipart playback rate.
        audio = result.audio_parts?.length ? result.audio_parts : result.audio_base64; mime = result.audio_mime || 'audio/mpeg';
        droppedParts = result.dropped_parts;
        if (result.audio_fallback_key === 'formation_intro' && typeof result.event?.text === 'string') text = result.event.text;
        // speech_text is a requested candidate on legacy responses, not a receipt.
        let spokenText = result.spoken_text ?? result.event.spoken_text;
        let speechSource = result.event.speech_source;
        if (['mandatory_repair', 'optional_repair'].includes(result.audio_fallback_key)) {
          const clip = clips.current?.[result.audio_fallback_key];
          if (!clip?.audio_base64) {
            logEvent(event, 'cancelled', 'missing_prepared_audio', droppedParts, preparation());
            rememberEvent(heard.current, event.id); setError(MISSING_SPOTTER_AUDIO); return;
          }
          audio = [clip.audio_base64, ...(result.audio_parts || [])];
          const prefix = clip.spoken ?? clip.text;
          // An unknown retained tail cannot be represented as prefix-only speech.
          spokenText = typeof prefix === 'string' && (!(result.audio_parts?.length) || typeof spokenText === 'string')
            ? [prefix, ...(result.audio_parts?.length ? [spokenText] : [])].join(' ') : undefined;
          speechSource = 'client_combined';
        }
        if (!audio && minimalPath) {
          observeRadioPreparation(event.queueWait, 'pending'); retryPreparation('render_pending_exhausted'); return;
        }
        if (audio) rendered.current.set(event.id, { audio, mime, droppedParts, spokenText, speechSource,
          ...(formationFallback ? { displayText: text } : {}),
          ...(numericIdentity ? { lapIdentity: numericIdentity, lapExpires: event.local_expires,
            lapSelection: selectionTicket, lapClips: selectedClips, lapClipsRevision: selectedRevision } : {}),
          numericAudioMissing: typeof result.event.numeric_audio_missing === 'boolean' ? result.event.numeric_audio_missing : undefined,
          lapContent: result.event.lap_content,
          // The server measured the complete prepared formation fallback. A
          // client-prepended repair prefix remains intentionally unmeasured.
          audioTiming: result.audio_fallback_key && result.audio_fallback_key !== 'formation_intro'
            ? undefined : result.audio_timing,
          speechRequiredS: result.event.speech_required_s });
      }
      // Rendering is complete before native playback starts. Expiring a pending
      // media element must not relabel a ready HTTP response as preparation failure.
      if (flight && renderSlot.current === flight) renderSlot.current = null;
      if (!valid() || preparingOnly) return;
      if (event.priority < 2) observeWindow(event);
      if (event.priority < 2 && (output.current.busy || !quietFor(event))) {
        observeRadioWait(event.queueWait, output.current.busy ? 'coach_busy' : fits(event) ? 'workload' : 'short_window'); return;
      }
      // The server marks a repeat of something just heard. It takes its turn, so later calls keep theirs, without sound.
      // With the sound off nothing would have been said anyway: that stays the ordinary muted call.
      const soundOff = output.current.muted || output.current.volume === 0;
      const alreadyHeard = event.already_heard === true && !soundOff;
      if (alreadyHeard && output.current.mustWait?.({ priority: event.priority, safety: safetyAudioClass(event) })) {
        observeRadioWait(event.queueWait, 'playback_declined'); return;
      }
      const silent = alreadyHeard || soundOff;
      if (!silent && !audio) { observeRadioWait(event.queueWait, 'audio_unavailable'); return; }
      const acknowledge = (status, playback) => fetch(`${apiBase}/api/live-coach/spotter/radio/${encodeURIComponent(event.id)}/ack`, {
        method: 'POST', ...(event.key === 'straight_brief' || alreadyHeard ? { headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status, ...(playback ? { playback } : {}) }) } : {}),
      }).catch(() => {});
      let began = false;
      const renderedAudio = renderedAudioReceipt(audio, rendered.current.get(event.id));
      const showPlayback = () => setView(v => ({ ...v, last_text: text,
        last_spoken_text: renderedAudio?.spoken_text ?? null, last_engineer: event.engineer }));
      pending = { controller: new AbortController(), cancelled: false, event, renderedAudio, droppedParts };
      pendingPlayback.current.set(event.id, pending);
      observeRadioWait(event.queueWait, 'playback_pending');
      const measuredTiming = selectedAudioTiming(rendered.current.get(event.id)?.audioTiming, audio);
      const playbackRate = event.key === 'formation_brief' ? DEFAULT_RATE
        : measuredTiming ? speechPlaybackRate(event, audio, output.current.playback) : undefined;
      if (!silent) observeRadioMedia(event.queueWait, diagnostics, revision);
      const started = silent || await output.current.play(audio, mime, {
        diagnostics,
        confirmAudible: reentry || rival || ['race_plan', 'control_advice', 'rain_advice', 'hazard'].includes(event.group)
          // The server stays quiet about a car or a danger it takes as heard.
          || ['blue', 'traffic_lapping_behind'].includes(event.key) || Boolean(event.class_notice),
        signal: pending.controller.signal,
        pitEntry: event.key === 'pit_enter' && event.cached === true,
        pitBoxDistance: /^pit_box_\d+$/.test(event.key) ? Number(event.key.slice(8)) : undefined,
        channel: event.engineer === 'spotter' ? 'spotter' : 'pitwall',
        // Keep the formation briefing at the pace chosen by listening.
        rate: playbackRate,
        priority: routineStrategy ? 0 : reentry ? 1.5 : event.priority, routineReport: routineStrategy,
        // Position yields to immediate laps but still belongs to the spotter toggle.
        cancelOwner: event.key === 'position' ? owner.current : undefined,
        interrupt: event.priority >= 2 || Boolean(event.immediate && output.current.canStartLap?.()),
        safety: safetyAudioClass(event),
        valid: () => valid() && !waitForClear(event) && (event.priority >= 2 || quietFor(event, playbackRate)),
        windowSeconds: reentry ? arrivalSeconds : rival ? rivalSeconds : undefined,
        startDeadline: event.local_expires,
        // A started sentence keeps the owner it started with.
        ...(wallCall(event) ? { whilePlaying: () => planOwned(event, true) } : {}),
        workloadValid: isLap(event) ? () => (trafficAllowed(event, state.current)
          || (began && immediateRoad(event, state.current))) && !occupied(state.current, applied.current.alerts)
          && Date.now() - lastFrame.current < 600 : event.key.startsWith('pit_box_') || event.key.startsWith('traffic_') ? valid : event.priority < 2 ? () => workloadFor(event) && !occupied(state.current, applied.current.alerts)
          && Date.now() - lastFrame.current < 600 : undefined,
        // Expiry alone never cuts a started sentence. A newer pit distance can
        // replace the older distance; other calls retain their existing priorities.
        onStatus: (status, reason, playback) => {
          // The queue owner emits one terminal row, carrying the actual attempt evidence.
          if (pending.cancelled) { pending.playback = playback; return; }
          if (status === 'completed' && !droppedParts && !output.current.muted && output.current.volume > 0) {
            output.current.classApproaches?.remember(event.run_id, event.class_notice);
          }
          // A control retry needs a new server decision and a distinct queue id.
          // A missing start receipt alone cannot prove that playback never began.
          const controlFailed = event.control_attempt && !began && status === 'failed';
          logEvent(event, status, controlFailed && playback?.started === false ? 'control_start_failed' : reason,
            droppedParts, playback, renderedAudio);
          if ((event.control_attempt || (formationPath && (status !== 'failed' || playback?.started !== false))) && !began && ['failed', 'cancelled', 'interrupted', 'muted'].includes(status)) {
            rememberEvent(heard.current, event.id);
            acknowledge(status, playback);
            return;
          }
          if (status === 'started') {
            showPlayback();
            began = true; pendingPlayback.current.delete(event.id); playbackFailures.current.delete(event.id);
            if (reentry) {
              if (reentryStarted.current.run !== event.run_id) reentryStarted.current = { run: event.run_id, cars: new Map() };
              const cars = reentryStarted.current.cars;
              for (const id of event.reentry_contacts || []) cars.set(id, event.id);
              while (cars.size > 128) cars.delete(cars.keys().next().value);
            }
            rememberEvent(heard.current, event.id);
          }
          if (!began && status === 'cancelled' && !valid()) {
            rememberEvent(heard.current, event.id);
          }
          if (!began && status === 'failed' && ticket === epoch.current && radioQueue.current.has(event.id)) {
            const attempts = (playbackFailures.current.get(event.id)?.attempts || 0) + 1;
            // Refresh failed media, then retry on fresh frames after 0.5/1 seconds.
            // Each event owns its budget; other calls and safety warnings stay free.
            if (!formationPath) rendered.current.delete(event.id);
            playbackFailures.current.set(event.id, { attempts,
              retryAt: attempts >= MAX_PLAYBACK_ATTEMPTS ? Infinity : Date.now() + 500 * 2 ** (attempts - 1) });
            if (attempts >= MAX_PLAYBACK_ATTEMPTS) {
              rememberEvent(heard.current, event.id);
              acknowledge(status, playback);
            }
          }
          if (!began || !['completed', 'interrupted', 'failed', 'muted'].includes(status)) return;
          const resumes = resumed.current.get(event.id) || 0;
          if (!event.control_attempt && !isLap(event) && event.key !== 'position' && status === 'interrupted' && RESUMABLE.includes(reason) && resumes < MAX_RESUMES) {
            // Cut off by a more urgent call or by the driving: keep it pending on the server
            // and say it again from the start, if its condition still holds by then.
            resumed.current.set(event.id, resumes + 1);
            heard.current.delete(event.id);
            if (resumed.current.size > 64) resumed.current.delete(resumed.current.keys().next().value);
          } else acknowledge(status, playback);
        },
      });
      if (!started) { observeRadioWait(event.queueWait, 'playback_declined'); return; }
      if (!valid()) return;
      rememberEvent(heard.current, event.id);
      if (silent) logEvent(event, 'muted', alreadyHeard ? 'already_heard' : 'volume_or_mute', droppedParts,
        radioDiagnostic(diagnostics, 'preparation', false), renderedAudio);
      lastCall.current = Date.now();
      if (!began && !alreadyHeard) showPlayback();
      // A silent brief is locally consumed, but its original server TTL remains.
      // No media started and no consume ACK may cancel a later owner's guard.
      if (silent && event.key !== 'straight_brief') acknowledge('muted');
    } catch (failure) {
      if (formationPath ? ownsOpeningResponse() : valid()) {
        observeRadioPreparation(event.queueWait, 'network_error');
        if (minimalPath) retryPreparation('audio_preparation_network_error', pending ? null : 'network_error');
        else {
          logEvent(event, 'failed', 'audio_preparation', pending?.droppedParts, pending?.playback ?? preparation(), pending?.renderedAudio); rememberEvent(heard.current, event.id);
          setError(failure.message);
          setView((v) => ({ ...v, last_text: event.text, last_spoken_text: pending?.renderedAudio?.spoken_text ?? null, last_engineer: event.engineer }));
        }
      }
    } finally {
      if (pendingPlayback.current.get(event.id) === pending) pendingPlayback.current.delete(event.id);
      processing.current.delete(event.id); if (flight && renderSlot.current === flight) renderSlot.current = null;
    }
  }, [apiBase, logEvent, chooseReviewed, recordPath, radioSelection, planOwned, wallCall, waitForClear]);
  useEffect(() => {
    if (!(enabled || planOnly) || readyGame !== activeGame) return undefined;
    let socket, retry, stopped = false;
    const ticket = epoch.current;
    let serverOffset = null;
    let lastSerial = -1;
    let drillSerial = null;                 // the corner drill's beeps (live_drill): only those newer than the first frame
    let drillGeneration = 0;
    let outage = null, stableSince = null, lossReported = false, transportStale = false, closing = false, healthProbe = null;
    let frameLag = null, connections = 0, lastObservedFrame = null, lastConnectAt = null;
    let recoverSide = false, sideTimer = null, sideWakeAt = Infinity;
    const clearSideTimer = () => {
      clearTimeout(sideTimer);
      sideTimer = null;
      sideWakeAt = Infinity;
    };
    // A direction may already be playing. Its evidence can expire before
    // the next 100ms recovery check, even while the socket is healthy.
    const expireSide = now => {
      const pending = overlapPending.current;
      if (!pending || now < pending.evidenceUntil) return;
      clearSideTimer();
      overlapPending.current = null;
      // An ordinary event may be followed by one confirmed recovery. Aging
      // evidence must not keep replaying that recovery on the same socket.
      // New event serials and an actual transport gap rearm independently.
      recoverSide = !pending.fromSnapshot || !pending.delivered;
      cancelPriority?.(3);
    };
    const watchSide = () => {
      const pending = overlapPending.current;
      // Keep one timer. Continuing samples usually extend the deadline,
      // so only shorten the scheduled wait on the hot frame path.
      if (!pending || sideWakeAt <= pending.evidenceUntil) return;
      clearSideTimer();
      const now = Date.now();
      if (now >= pending.evidenceUntil) { expireSide(now); return; }
      sideWakeAt = pending.evidenceUntil;
      sideTimer = setTimeout(() => {
        sideTimer = null;
        sideWakeAt = Infinity;
        if (!stopped && ticket === epoch.current) watchSide();
      }, Math.ceil(sideWakeAt - now));
    };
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
        pending.verifiedLive = false;
        // Inactive heartbeats keep the socket watchdog satisfied. A failed
        // probe must not disable repair for the rest of the session.
        const delay = pending.retryDelay ?? CONNECTION_RECOVERY_MS;
        pending.nextProbeAt = Date.now() + delay;
        pending.retryDelay = Math.min(MAX_HEALTH_RETRY_MS, delay * 2);
        if (lossReported) return;
        lossReported = true;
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
      const probe={cancel:null, timeout:null, deadline:started + CONNECTION_HEALTH_TIMEOUT_MS};
      healthProbe=probe;
      new Promise(resolve=>{
        const finish=(health,result,httpStatus=null)=>{
          if(settled)return;
          settled=true;clearTimeout(timer);
          resolve({health,result,httpStatus,elapsed:Date.now()-started});
        };
        probe.timeout=()=>{controller.abort();finish(null,'timeout');};
        const timer=setTimeout(probe.timeout,CONNECTION_HEALTH_TIMEOUT_MS);
        probe.cancel=()=>{controller.abort();finish(null,'cancelled');};
        Promise.resolve().then(()=>settled?null:fetch(`${apiBase}/api/live-coach/spotter/link-health`,{signal:controller.signal,cache:'no-store'}))
          .then(response=>{
            if(settled)return;
            const status=Number.isInteger(response?.status) && response.status>=100 && response.status<=599?response.status:null;
            if(!response?.ok){finish(null,'http_error',status);return;}
            Promise.resolve().then(()=>response.json()).then(value=>finish(value,'response',status),()=>finish(null,'invalid_response',status));
          },()=>finish(null,'network_error'));
      }).then(({health,result,httpStatus,elapsed})=>{
        if (healthProbe === probe) healthProbe = null;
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
            pending.verifiedLive = true;
            pending.retryDelay = CONNECTION_RECOVERY_MS;
            pending.nextProbeAt = Date.now() + CONNECTION_RECOVERY_MS;
            // The previous drive ended. A later failure before the new stream
            // arrives cannot reuse that old run's outage diagnosis.
            if(runMatches===false)outage=null;
            setView(current=>({...current,state_label:'스포터 연결 복구 중'}));
            // A healthy source with either a frozen or inconsistent stream
            // needs a new socket. Old close/message callbacks lose ownership.
            if(socket===pending.sourceSocket && !closing)retireSocket();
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
      const since = trigger === 'frame_timeout' ? lastFrame.current + FRAME_FRESH_MS : Date.now();
      if (!outage) outage = { since, eligible: enabled && Boolean(previous.active || previous.radio?.connected), source: previous, trigger, sourceSocket:socket };
    };
    const lost = (trigger = 'frame_timeout') => {
      beginOutage(state.current, trigger);
      if (transportStale) return;
      transportStale = true;
      drillSerial = null;
      frameDeadline.current = 0;
      clearSideTimer();
      cancelTones();
      cancelRender('connection_lost');
      state.current = { active: false };
      overlapPending.current = null;
      for (const event of radioQueue.current.values()) if (!output.current.standby && !heard.current.has(event.id)
        && !pendingPlayback.current.get(event.id)?.logged) {
        const prepared = rendered.current.get(event.id);
        logEvent(event, 'cancelled', 'connection_lost', prepared?.droppedParts, undefined, renderedAudioReceipt(prepared?.audio, prepared));
      }
      radioQueue.current.clear(); rendered.current.clear();
      // Side-by-side calls stop with the data; a sentence already being spoken (the race result
      // as the driver leaves the car) is allowed to finish.
      clearTimeout(release.current); cancelPriority?.(3); setPriorityGate?.(false);
      if (!stopped) {
        setView({ active: false, state_label: '스포터 연결 대기' });
      }
    };
    // Close and a stalled close handshake share one retry. Avoid a timer
    // altogether when the minimum delay has elapsed in a background tab.
    const reconnect = previous => {
      if (stopped || ticket !== epoch.current || socket !== previous) return;
      const remaining = CONNECTION_RETRY_MS - Math.max(0, Date.now() - lastConnectAt);
      if (remaining <= 0) connect();
      else if (retry == null) retry = setTimeout(() => {
        if (!stopped && ticket === epoch.current && socket === previous) connect();
      }, remaining);
    };
    const retireSocket = () => {
      if(closing)return;
      closing=true;
      const previous=socket;
      closeSocket(previous);
      reconnect(previous);
    };
    // Timers may be throttled while WebSocket messages still arrive.
    // Process fresh frames first so they can cancel a pending probe.
    const checkRecovery = now => {
      const age = now - lastFrame.current;
      if (age > FRAME_FRESH_MS) {
        lost();
        if (age > CONNECTION_RECOVERY_MS && !closing) retireSocket();
      }
      if (stableSince != null && now - stableSince >= CONNECTION_STABLE_MS) lossReported = false;
      if (healthProbe && now >= healthProbe.deadline) healthProbe.timeout();
      if (outage?.eligible && now >= (outage.nextProbeAt ?? outage.since + CONNECTION_RECOVERY_MS)) {
        verifySource(outage);
      }
    };
    const connect = () => {
      clearTimeout(retry);
      retry = null;
      recoverSide = false;
      drillSerial = null;
      let compact = false, previousFrame = null, currentSocket;
      connections += 1;
      lastConnectAt = Date.now();
      try {
        const url = new URL(`${apiBase}/api/live-coach/spotter/events`);
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        url.searchParams.set('compact', '1');
        currentSocket = new WebSocket(url.href);
      } catch {
        socket = null;
        closing = true;
        lost('socket_error');
        reconnect(null);
        return;
      }
      socket = currentSocket;
      closing = false;
      lastFrame.current = Date.now(); lapApproach.current = null; serverOffset = null; lastSerial = -1; frameLag = null;
      socket.onmessage = ({ data }) => {
        if (stopped || closing || socket !== currentSocket || ticket !== epoch.current) return;
        let frame;
        try {
          frame = JSON.parse(data);
          if (!rowObject(frame)) throw new Error('Invalid spotter snapshot');
          if (!['ready', 'spotter'].includes(frame.type)) return;
          if (frame.type === 'ready') {
            compact = frame.compact === true;
            previousFrame = null;
          }
          if (compact) frame = restoreSpotterFrame(frame, previousFrame);
          if (!validFrameLists(frame)) throw new Error('Invalid spotter events');
          if (compact) previousFrame = frame;
        } catch {
          // The following compact delta cannot repair an unknown baseline.
          lost('socket_error');
          retireSocket();
          return;
        }
        // Ownership is recorded first: a plan that arrives while muted is still one from before the switch.
        const radioEvents = (frame.radio?.events || []).filter(e => e.key !== 'unavailable' && planOwned(e) && (
          e.group === 'race_plan' ? output.current.racePlanEnabled : enabled || (planOnly && e.group === 'control_advice')));
        if (frame.radio) frame = { ...frame, radio: { ...frame.radio, events: radioEvents } };
        if (planOnly) frame = { ...frame, events: [], drill: null, banter_shadow: [], oval_shadow: [] };
        const now = Date.now();
        const transportAge = localTransportAge(frame.sent_at, now);
        // Missing timestamps are legacy. Invalid timestamps cannot establish an
        // offset or authorize a start. Keep prepared lap media for a valid frame.
        if (Object.hasOwn(frame, 'sent_at') && transportAge == null) {
          frameDeadline.current = 0;
          drillSerial = null;
          clearSideTimer();
          recoverSide = true;
          overlapPending.current = null;
          cancelPriority?.(3);
          cancelTones();
          checkRecovery(now);
          return;
        }
        if (transportAge != null) {
          const offset = now - frame.sent_at * 1000;
          serverOffset = serverOffset == null ? offset : Math.min(serverOffset, offset);
          frameLag=offset-serverOffset;
          if (frameLag > 500 || transportAge * 1000 >= FRAME_FRESH_MS) {
            frameLag = Math.max(frameLag, transportAge * 1000);
            lost('frame_delayed'); checkRecovery(now); return;
          }
        }
        // A fresh message can beat the first timer after a background gap.
        // Expire directions before overwriting the timestamp. Let this fresh
        // frame reconcile prepared radio by event ID and original deadline.
        const drillGap = now < lastFrame.current || now - lastFrame.current >= FRAME_FRESH_MS;
        if (!transportStale && now - lastFrame.current > FRAME_FRESH_MS) {
          beginOutage(state.current, 'frame_timeout');
          clearSideTimer();
          recoverSide = true;
          overlapPending.current = null;
          cancelPriority?.(3);
          cancelTones();
        }
        lastFrame.current = now;
        const sentAt = now - (transportAge ?? 0) * 1000;
        frameDeadline.current = sentAt + FRAME_FRESH_MS;
        // A message can win the race with a throttled timer. Never use it
        // to renew a direction that has already lost its evidence.
        expireSide(now);
        const sampleAge = frame.radio?.run_id === frame.run_id ? frame.radio?.source_age_s : undefined;
        const sampleMs = sampleAge === undefined ? 0
          : Number.isFinite(sampleAge) && sampleAge >= 0 ? Math.ceil(sampleAge * 1000) : Infinity;
        const evidenceUntil = frameDeadline.current - sampleMs;
        if (overlapPending.current) {
          overlapPending.current.evidenceUntil = evidenceUntil;
          expireSide(now);
        }
        const recovering = transportStale || recoverSide || frame.type === 'ready';
        // A ready heartbeat can be inactive. Wait for the first active
        // snapshot, and allow its raw state to settle during an overlap.
        recoverSide = recovering && (!frame.active || (frame.occupied && frame.state > 1));
        lastObservedFrame=now;
        const road = frame.radio, approach = lapApproach.current;
        // This local app's sender and browser use the same machine wall clock.
        // The general relative-lag baseline can absorb a constant delivery delay;
        // all start deadlines must debit the actual sent timestamp instead.
        if (!approach || approach.run !== road?.run_id || approach.at !== road?.session_time) {
          const dt = road?.session_time - approach?.at, delta = road?.distance_pct - approach?.pct;
          lapApproach.current = { run: road?.run_id, at: road?.session_time, pct: road?.distance_pct,
            lap: road?.lap_number, receivedAt: now, transportAge,
            advancing: Boolean(approach && approach.run === road?.run_id && road?.lap_number === approach.lap
              && [road?.session_time, road?.distance_pct, road?.lap_number, approach.at, approach.pct, approach.lap].every(Number.isFinite)
              && Number.isFinite(dt) && dt > 0 && dt <= .5 && Number.isFinite(delta) && delta > 0 && delta < .05) };
        }
        const previous = state.current;
        // A reconnect snapshot and the first frame after a gap only establish
        // the serial. Never turn the previous attempt's history into new cues.
        const drill = frame.drill;
        const linked = drill && drill.active !== false && drillLinked(frame) && evidenceUntil > now
          && Number.isSafeInteger(drill.serial) && drill.serial >= 0;
        const drillCurrent = linked && drillClear(frame);
        const continuous = linked && drillSerial != null && drill.serial >= drillSerial
          && frame.type !== 'ready' && !drillGap && !transportStale
          && previous.run_id === frame.run_id && previous.radio?.run_id === frame.radio?.run_id;
        if (!drillCurrent || !continuous) {
          cancelTones();
          drillGeneration += 1;
          // Traffic mutes all cues. On an uninterrupted run, consume serials
          // seen in traffic without suppressing the next new cue after it clears.
          drillSerial = continuous && frame.occupied && frame.run_id
            && (CURRENT_SIDE.has(frame.raw_state) || CURRENT_SIDE.has(frame.state)) ? drill.serial : null;
        } else if (drill.cue_serial === null && tones.current.size) {
          cancelTones();
          drillGeneration += 1;
        }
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
          stableSince=null;healthProbe?.cancel();
        } else {
          beginOutage(previous);
          // Only a frame received from a replacement can make that socket
          // eligible for a new probe. Never retarget an in-flight response.
          if (!healthProbe) outage.sourceSocket = currentSocket;
        }
        for (const slot of [rendering, lapRendering]) {
          if (slot.current && slot.current.event.run_id !== frame.radio?.run_id) slot.current.cancel('session_changed');
        }
        // A brief raw 'clear' candidate must not cut off a confirmed overlap call.
        const replaced = (previous.active && !frame.active) || previous.run_id !== frame.run_id || previous.state !== frame.state
          || previous.profile !== frame.profile;
        if (replaced || (frame.raw_state > 1 && frame.raw_state !== frame.state && previous.raw_state !== frame.raw_state)) cancelPriority?.(3);
        if (replaced) { clearSideTimer(); overlapPending.current = null; }
        if (previous.run_id !== frame.run_id && previous.run_id && !frame.radio?.connected) { cancelPriority?.(3); setPriorityGate?.(false); }
        const events = (frame.events || []).filter(event => event.serial > lastSerial && event.key !== 'unavailable');
        const incoming = events.at(-1);
        // Radio selection runs before the side call is installed in overlapPending.
        if (frame.active && frame.state === 1 && currentSideEvent(incoming, frame, applied.current.alerts)
          && now < Math.min(evidenceUntil, sentAt + incoming.expires_in_ms)) frame.clear_pending = true;
        state.current = frame;
        checkRecovery(now);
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
        const nextQueue = new Map((frame.radio?.events || []).filter(event =>
          !event.control_attempt || !settledControls.current.has(event.id)).map((event) => [event.id, { ...event,
          backend_version: event.backend_version || frame.backend_version || null,
          queueWait: radioQueue.current.has(event.id) && radioQueue.current.get(event.id).run_id === event.run_id
            ? radioQueue.current.get(event.id).queueWait : createRadioWait(event.key, now, event.speech_required_s, !event.cached),
          prepareAfter: radioQueue.current.get(event.id)?.prepareAfter || 0,
          transport_age_ms: transportAge == null ? null : Math.min(120000, Math.round(transportAge * 1000)),
          local_expires: Math.min(radioQueue.current.get(event.id)?.local_expires ?? Infinity,
            sentAt + Math.min(120000, event.expires_in_ms)) }]));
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
            const prepared = rendered.current.get(event.id);
            if (!pending?.logged) logEvent(event, expired ? 'expired' : 'cancelled',
              preparationExpired ? 'event_deadline_expired' : expired ? 'no_playback_window' : 'condition_or_session_changed',
              pending ? pending.droppedParts : prepared?.droppedParts, pending?.playback,
              pending ? pending.renderedAudio : renderedAudioReceipt(prepared?.audio, prepared));
            if (preparationExpired) rememberEvent(heard.current, event.id);
          }
        }
        radioQueue.current = nextQueue;
        for (const [id, prepared] of rendered.current) {
          const canonical = radioQueue.current.get(id);
          if (!canonical || (prepared.lapIdentity && (!sameNumericLap(prepared.lapIdentity, canonical)
            || prepared.lapSelection !== selectionGeneration.current || prepared.lapClips !== clipsIdentity.current
            || prepared.lapClipsRevision !== clipsRevision.current
            || now >= prepared.lapExpires || now >= canonical.local_expires))) rendered.current.delete(id);
        }
        for (const id of playbackFailures.current.keys()) if (!radioQueue.current.has(id)) playbackFailures.current.delete(id);
        clearTimeout(release.current);
        if (occupied(frame, applied.current.alerts)) setPriorityGate?.(true);
        else if (occupied(previous, applied.current.alerts) || frame.events?.length) {
          release.current = setTimeout(() => { if (!occupied(state.current, applied.current.alerts)) setPriorityGate?.(false); }, 700);
        } else setPriorityGate?.(false);
        pumpRadio();
        if (planOnly) return;
        if (drillCurrent) {
          if (drillSerial != null && drill.serial > drillSerial) {
            cancelTones();
            const drillTicket = ++drillGeneration, host = toneOwner.current;
            const run = frame.run_id, radioRun = frame.radio?.run_id, game = activeGame;
            const generationCurrent = () => !stopped && drillTicket === drillGeneration;
            for (const event of drill.events || []) {
              if (!event || !Number.isSafeInteger(event.serial) || event.serial <= drillSerial || event.serial > drill.serial
                || (Object.hasOwn(drill, 'cue_serial') && drill.cue_serial !== event.serial)) continue;
              const sound = eventSound(event);
              const ttl = event.expires_in_ms === undefined ? FRAME_FRESH_MS : event.expires_in_ms;
              if (!Number.isFinite(ttl) || ttl <= 0) continue;
              const expires = Math.min(evidenceUntil, sentAt + Math.min(FRAME_FRESH_MS, ttl));
              const valid = () => generationCurrent() && mounted.current && enabledNow.current && ticket === epoch.current
                && toneOwner.current === host && !output.current.standby && output.current.activeGame === game
                && state.current.run_id === run && state.current.radio?.run_id === radioRun
                && drillLinked(state.current) && drillClear(state.current) && state.current.drill?.active !== false
                && state.current.drill?.serial >= event.serial && Date.now() >= now && Date.now() < expires
                && Date.now() < frameDeadline.current && !mutedRef.current && volumeRef.current > 0
                && !output.current.isPriorityBlocked?.()
                && !output.current.audioBusy?.();
              if (sound && valid()) {
                const controller = new AbortController(); tones.current.add(controller);
                playBeep(sound, { outputId: outputRef.current, volume: volumeRef.current, muted: mutedRef.current,
                  signal: controller.signal, startDeadline: expires, valid, onDone: () => tones.current.delete(controller) });
              }
            }
          }
          drillSerial = drill.serial;
        }
        if (!frame.active) {
          return;
        }
        const prior = overlapPending.current;
        if (prior) watchSide();
        // A fresh snapshot can replace a missed side call, never an inferred clear.
        // Prefer the explicit event and its shorter deadline when present.
        const retrySide = prior && !prior.delivered && !prior.inFlight && now >= prior.expires && now >= prior.retryAt;
        if (!events.length && (recovering || retrySide)
          && frame.occupied && frame.run_id && frame.current_key && CURRENT_SIDE.get(frame.state) === frame.current_key
          && frame.raw_state === frame.state) {
          events.push({ key: frame.current_key, audio_key: frame.current_audio_key, state: frame.state,
            run_id: frame.run_id, expires_in_ms: FRAME_FRESH_MS, fromSnapshot: true });
        }
        // Legacy streams only confirm a continuing side via raw and confirmed state.
        if (prior?.legacy && prior.inFlight && transportAge == null && frame.state > 1 && frame.raw_state === frame.state
          && now < (prior.confirmedUntil ?? prior.expires)) prior.confirmedUntil = frameDeadline.current;
        lastSerial = Math.max(lastSerial, frame.serial ?? -1);
        // The newest authoritative state replaces pending/playing old calls.
        const event = events.at(-1);
        if (!currentSideEvent(event, frame, applied.current.alerts)) { pumpOverlap(); return; }
        // The server's TTL already includes event age. Independently cap it by
        // the sample age so a fresh snapshot cannot renew stale side evidence.
        const expires = Math.min(evidenceUntil, sentAt + event.expires_in_ms);
        if (now >= expires) {
          recoverSide = event.state > 1 && !prior?.delivered;
          return;
        }
        setView((current) => ({ ...current, last_text: overlapClip(clips.current, event.key, event.audio_key, event.variant)?.text || event.text, last_spoken_text: null, last_engineer: 'spotter' }));
        recoverSide = false;
        const pending = { expires, evidenceUntil, legacy: transportAge == null, fromSnapshot: event.fromSnapshot === true,
          key: event.key, audioKey: event.audio_key, variant: event.variant, delivered: false, inFlight: false,
          retryAt: 0, attempts: 0, valid: () => overlapPending.current === pending && !stopped && ticket === epoch.current && state.current.active
            && voiceEventAllowed(event, applied.current.alerts)
            && state.current.state === event.state && state.current.run_id === event.run_id
            && state.current.profile === frame.profile
            && (state.current.raw_state === event.state || (event.state > 1 && state.current.raw_state === 1))
            && Date.now() < (pending.inFlight ? pending.confirmedUntil ?? expires : expires)
            && Date.now() < pending.evidenceUntil };
        overlapPending.current = pending;
        watchSide();
        pumpOverlap();
      };
      socket.onclose = () => {
        if (stopped || socket !== currentSocket || ticket !== epoch.current) return;
        closing = true; lost('socket_closed'); reconnect(currentSocket);
      };
      socket.onerror = () => {
        if (!stopped && socket === currentSocket && !closing) { lost('socket_error'); retireSocket(); }
      };
    };
    connect();
    const watchdog = setInterval(() => {
      checkRecovery(Date.now());
      if (!transportStale) pumpOverlap();
    }, 100);
    return () => { stopped = true; clearSideTimer(); cancelTones(); healthProbe?.cancel(); cancelRender('connection_closed'); overlapPending.current = null; clearTimeout(retry); clearTimeout(release.current); clearInterval(watchdog); closeSocket(socket);
      // Only the pit wall voice switch went off (not mute or volume): its own calls end by themselves
      // and another answer keeps playing.
      if (!enabled && output.current.activeGame === activeGame && output.current.racePlanSpeak === false) setPriorityGate?.(false);
      else cancelPriority?.();
    };
  }, [enabled, planOnly, readyGame, activeGame, apiBase, announce, cancelPriority, setPriorityGate, pumpRadio, pumpOverlap, logEvent, cancelRender, cancelTones, planOwned]);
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

  return { enabled, preparing, startPending: startIntent.current, view, error, voice, settings,
    settingsBusy: settingsBusy && !mutation.delayed, selectionSync, streamSync, voiceSelectionReady, activeVoiceSelectionReady, activeVoiceSettings: appliedSettings, retrySelection, retryStream, library, changeSettings, toggle: enable, test };
}
