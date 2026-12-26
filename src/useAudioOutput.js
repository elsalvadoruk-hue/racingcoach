import { deviceIdentity } from './voiceDeviceIdentity';
import { useCallback, useEffect, useRef, useState } from 'react';
import useAudioHost, { STANDBY_MESSAGE } from './audioHost';
import { useGame, useGameSettings } from './lib/gameContext';
import { readGameItem, writeGameItem } from './lib/gameStorage';
import * as radioEffect from './radioEffect';
import { DEFAULT_RATE, MULTIPART_DEFAULT_RATE, RATE_MIN, RATE_MAX } from './voiceAudio';
import { radioDiagnostic } from './lib/radioDiagnostics';
import { probeAudioDecode } from './audioDecodeProbe';
import { safetyAudioRank } from './lib/safetyAudio';

const STORAGE_KEY = 'iracing.voice.outputDevice';
// Chrome on Windows also lists "communications", the output Windows keeps for calls. Playing there counts as a
// call: Windows turns the other sounds (the game) down, and a Bluetooth headset switches to its hands-free mode.
const COMMUNICATIONS = 'communications';
const storedOutput = game => readGameItem(STORAGE_KEY, game) || '';
const savedOutput = game => { const id = storedOutput(game); return id === COMMUNICATIONS ? '' : id; };
const storeOutput = (game, id) => writeGameItem(STORAGE_KEY, game, id);
const COMMUNICATIONS_MESSAGE = '“통신” 출력은 Windows가 통화로 처리해 게임 소리를 줄이거나 블루투스 헤드셋을 통화 모드로 바꿀 수 있어 Windows 기본 장치로 바꿨습니다. 필요하면 실제 장치를 직접 선택하세요.';
const HANDS_FREE = /hands[- ]?free/i;
// Only real outputs: the browser's "default" is the first choice of the list, and "communications" is never offered.
// A Bluetooth headset's hands-free output is offered with a warning: using it switches the whole headset to call mode.
const listedOutputs = (all) => all.filter((device) => device.kind === 'audiooutput' && device.deviceId
  && device.deviceId !== 'default' && device.deviceId !== COMMUNICATIONS)
  .map((device) => (HANDS_FREE.test(device.label || '') ? { deviceId: device.deviceId, groupId: device.groupId, kind: device.kind,
    label: `${device.label} · 통화용 연결(게임 소리도 바뀔 수 있음)` } : device));
// Windows can drop an output for a moment while a game reopens it (a session loading). Only a device that is
// still gone this long after it disappeared stops what is being said.
export const OUTPUT_GRACE_MS = 2000;
export const AUDIO_START_TIMEOUT_MS = 5000;
export const AUDIO_STALL_TIMEOUT_MS = 5000;
const disposePlayer = part => {
  part.onended = part.onerror = part.onplaying = part.onloadedmetadata = part.onloadeddata = part.oncanplay = null;
  part._effect?.release(false); part._effect = null;
  // Release the browser's decoder and media resource between calls and sentence parts.
  part.removeAttribute?.('src'); part.load?.();
  if (part._blobUrl) { URL.revokeObjectURL(part._blobUrl); part._blobUrl = null; }
};
const MISSING_OUTPUT_MESSAGE = '선택한 출력장치를 사용할 수 없어 임시로 Windows 기본 장치로 재생합니다. 저장된 선택은 유지하며 같은 장치가 연결되면 다음 안내부터 돌아갑니다.';
const PLAYBACK_KEY = 'iracing.voice.playback';
const clampVolume = (value) => typeof value === 'number' && Number.isFinite(value) ? Math.max(0, Math.min(1.3, value)) : 1;
export { DEFAULT_RATE, MULTIPART_DEFAULT_RATE, RATE_MIN, RATE_MAX };
const clampRate = (value, fallback = DEFAULT_RATE) => typeof value === 'number' && Number.isFinite(value)
  ? Math.round(Math.max(RATE_MIN, Math.min(RATE_MAX, value)) * 100) / 100 : fallback;
const savedPlayback = game => {
  try {
    const saved = JSON.parse(readGameItem(PLAYBACK_KEY, game));
    return { volume: clampVolume(saved?.volume), muted: saved?.muted === true, rate: clampRate(saved?.rate, MULTIPART_DEFAULT_RATE),
      spotterRate: clampRate(saved?.spotterRate), pitwallRate: clampRate(saved?.pitwallRate) };
  } catch { return { volume: 1, muted: false, rate: MULTIPART_DEFAULT_RATE, spotterRate: DEFAULT_RATE, pitwallRate: DEFAULT_RATE }; }
};

const storePlayback = (game, value) => writeGameItem(PLAYBACK_KEY, game, JSON.stringify(value));
const storeEffect = (game, value) => radioEffect.storeSettings(value, game);

// Driver answers outrank ordinary reports. Fresh safety calls use a separate
// rank below and may interrupt an answer, including side-by-side warnings.
export const ANSWER_PRIORITY = 4;
// Seconds of a sentence's silent tail to skip before the next sentence of the same call starts.
// Chosen by ear on artifacts/voice-pilot/joined.html (scripts/voice_pilot_joined.py).
export const PART_OVERLAP_S = 0;

// Chrome and Edge list the output devices only once the page may use the microphone. When the driver
// presses "목록 갱신" and nothing is listed, the browser is asked once; the microphone stream is closed
// straight away and nothing is recorded.
const askDevicePermission = async () => {
  try {
    const state = await navigator.permissions?.query?.({ name: 'microphone' });
    if (state?.state === 'denied') return 'denied';
  } catch { /* not every browser can query this */ }
  if (!navigator.mediaDevices?.getUserMedia) return 'unavailable';
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((track) => track.stop());
    return 'granted';
  } catch (error) {
    return error?.name === 'NotAllowedError' ? 'denied' : 'unavailable';
  }
};

// A clip joined on the server from cut pieces comes as a whole data URL (a WAV between MP3 sentences).
const clipSource = (clip, mime) => (String(clip).startsWith('data:') ? clip : `data:${mime};base64,${clip}`);

const clipPlayer = (clip, mime, useBlob) => {
  let source = clipSource(clip, mime), blobUrl;
  const match = /^data:([^;,]+)(?:;[^,]*)?;base64,(.*)$/s.exec(source);
  const type = match?.[1] || mime;
  const payload = match?.[2];
  const bytes = payload ? Math.max(0, Math.floor(payload.length * 3 / 4) - (payload.match(/=+$/)?.[0].length || 0)) : 0;
  if (useBlob && payload && typeof URL.createObjectURL === 'function') {
    try {
      const raw = atob(payload), buffer = Uint8Array.from(raw, value => value.charCodeAt(0));
      blobUrl = URL.createObjectURL(new Blob([buffer], { type })); source = blobUrl;
    } catch { /* Keep the normal media error path if the payload cannot be converted. */ }
  }
  const part = new Audio(source);
  part._blobUrl = blobUrl;
  part._source = { source_kind: blobUrl ? 'blob' : 'data',
    source_mime: ['audio/mpeg', 'audio/wav', 'audio/ogg'].includes(type) ? type : 'other',
    source_bytes: Math.min(16777216, bytes) };
  return part;
};

const loadPitEntry = clip => {
  const part = clipPlayer(clip, 'audio/mpeg', true);
  part.preload = 'auto';
  part.load?.();
  return part;
};

export default function useAudioOutput() {
  const host = useAudioHost();
  const hostRef = useRef(host); hostRef.current = host;
  const { selectedGame, activeGame } = useGame();
  const supported = typeof HTMLMediaElement.prototype.setSinkId === 'function' && !!navigator.mediaDevices?.enumerateDevices;
  const [outputId, setOutputId, appliedOutput] = useGameSettings(savedOutput, storeOutput);
  const [refreshing, setRefreshing] = useState(false);
  const [devices, setDevices] = useState([]);
  const [message, setMessage] = useState(() => (storedOutput(selectedGame) === COMMUNICATIONS ? COMMUNICATIONS_MESSAGE : ''));
  const [failureMessage, setFailureMessage] = useState('');
  const [testMessage, setTestMessage] = useState('');
  const lastOutputTest = useRef(null);
  const health = useRef({ failures: 0, plainUntil: 0, blobUntil: 0, recoveredAt: -Infinity });
  const recovery = useRef({ generation: 0, needed: false, probeAt: -Infinity, probe: undefined, serial: 0 });
  const recoveryGeneration = useCallback(() => recovery.current.generation, []);
  const [playback, setPlayback, appliedPlayback] = useGameSettings(savedPlayback, storePlayback);
  const [isPlaying, setIsPlaying] = useState(false);
  const [playbackConfirmed, setPlaybackConfirmed] = useState(null);
  const playbackSettings = useRef(appliedPlayback); playbackSettings.current = appliedPlayback;
  const [effect, setEffect, appliedEffect] = useGameSettings(radioEffect.savedSettings, storeEffect);
  const effectSettings = useRef(appliedEffect); effectSettings.current = appliedEffect;
  const selected = useRef(appliedOutput), knownDevices = useRef([]), player = useRef(null);
  const preparedPitEntry = useRef(new Map());
  selected.current = appliedOutput;
  const unavailableOutput = useRef(''), removalTimer = useRef(null);
  const priorityGate = useRef(false);
  const mounted = useRef(true), refreshSerial = useRef(0);
  const permissionFlight = useRef(null), refreshQueued = useRef(false);
  const preparePitEntry = useCallback((clips = []) => {
    const prepared = preparedPitEntry.current;
    const wanted = new Set(hostRef.current ? clips.filter(Boolean).slice(0, 8) : []);
    for (const [clip, part] of prepared) {
      if (wanted.has(clip)) continue;
      if (part) disposePlayer(part);
      prepared.delete(clip);
    }
    for (const clip of wanted) {
      if (!prepared.has(clip)) prepared.set(clip, loadPitEntry(clip));
    }
  }, []);
  const stop = useCallback((reason = 'stopped') => {
    if (typeof reason !== 'string') reason = 'driver_or_radio_pause';
    const current = player.current;
    player.current = null;
    if (current) {
      current.pause(); current._stop?.(reason); disposePlayer(current);
      const clip = current._pitEntryClip;
      if (mounted.current && hostRef.current && preparedPitEntry.current.get(clip) === null) {
        preparedPitEntry.current.set(clip, loadPitEntry(clip));
      }
    }
    if (mounted.current && !player.current) setIsPlaying(false);
  }, []);
  // The driver's own stop (a new question, the stop button) ends routine speech and his answer,
  // but never a warning that is being spoken.
  const stopNormal = useCallback((reason = 'driver_or_radio_pause') => {
    const priority = player.current?._priority || 0;
    if (priority < 2 || priority >= ANSWER_PRIORITY) stop(reason);
  }, [stop]);
  const setPriorityGate = useCallback((blocked) => {
    priorityGate.current = blocked;
    if (blocked && (player.current?._priority || 0) < 2) stop('nearby_car');
  }, [stop]);
  const cancelPriority = useCallback((minimum = 1, owner) => {
    if (minimum <= 1) priorityGate.current = false;
    if (owner && player.current?._priority === 0 && player.current._cancelOwner === owner) return stop('spotter_disabled');
    // An answer to the driver's question is not a realtime call and outlives the state it was asked in.
    if (player.current && player.current._priority >= minimum && player.current._priority < ANSWER_PRIORITY) stop('realtime_state_changed');
  }, [stop]);
  const isPriorityBlocked = useCallback(() => priorityGate.current || !!player.current?._priority, []);
  const audioBusy = useCallback(() => !!player.current, []);
  const canStartLap = useCallback(() => !priorityGate.current && (!player.current || player.current._routineReport === true), []);
  const updatePlayback = useCallback((patch) => {
    const next = setPlayback(current => {
      const value = { ...current, ...patch };
      value.volume = clampVolume(value.volume); value.rate = clampRate(value.rate, MULTIPART_DEFAULT_RATE);
      value.spotterRate = clampRate(value.spotterRate); value.pitwallRate = clampRate(value.pitwallRate);
      return value;
    });
    if (selectedGame !== activeGame) return;
    playbackSettings.current = next;
    if (player.current) {
      player.current.volume = Math.min(1, next.volume); player.current.muted = next.muted;
      if (next.muted || next.volume === 0) player.current._silenced = true;
      player.current._effect?.update?.(next);
      if (next.volume > 1 && !player.current._effect?.boosted) setMessage('현재 음성은 100%로 재생됩니다. 증폭은 다음 안내부터 적용되며 최신 Chrome 또는 Edge가 필요합니다.');
    }
  }, [setPlayback, selectedGame, activeGame]);
  const changeVolume = useCallback((volume) => {
    radioEffect.warm(effectSettings.current, selected.current);
    updatePlayback({ volume, muted: false });
  }, [updatePlayback]);
  // From the next clip on; a call already being spoken keeps its speed.
  const changeRate = useCallback((rate) => updatePlayback({ rate }), [updatePlayback]);
  const changeSpotterRate = useCallback((spotterRate) => updatePlayback({ spotterRate }), [updatePlayback]);
  const changePitwallRate = useCallback((pitwallRate) => updatePlayback({ pitwallRate }), [updatePlayback]);
  // The radio effect applies from the next clip on. Changing it is a click, which lets the audio context start.
  const changeEffect = useCallback((patch) => {
    const next = radioEffect.cleanSettings({ ...effect, ...patch });
    setEffect(next);
    if (selectedGame === activeGame) { effectSettings.current = next; radioEffect.warm(next, selected.current); }
  }, [effect, setEffect, selectedGame, activeGame]);
  const toggleMute = useCallback(() => updatePlayback({ muted: !playback.muted }), [updatePlayback, playback.muted]);
  const saveOutput = useCallback((id) => {
    setOutputId(id);
    if (selectedGame === activeGame) {
      unavailableOutput.current = ''; clearTimeout(removalTimer.current); removalTimer.current = null;
      selected.current = id;
    }
  }, [setOutputId, selectedGame, activeGame]);
  // The chosen device left the list OUTPUT_GRACE_MS ago: if it is still gone, stop the call on it. Calls cut off
  // this way are said again once the radio is free (RESUMABLE), on Windows default while the device stays away.
  const confirmRemoval = useCallback(async (id) => {
    removalTimer.current = null;
    try {
      const outputs = listedOutputs(await navigator.mediaDevices.enumerateDevices());
      if (!mounted.current || selected.current !== id || !outputs.length || outputs.some((device) => device.deviceId === id)) return;
      unavailableOutput.current = id;
      stop('output_removed');
      setMessage('선택한 출력장치의 연결이 끊겼습니다. 저장된 선택은 유지하며 사용할 수 없는 동안에는 임시로 Windows 기본 장치로 재생합니다.');
    } catch { /* The next device change checks again. */ }
  }, [stop]);
  const refresh = useCallback(({ ask = false } = {}) => {
    if (!supported) return;
    // Permission can itself trigger devicechange/focus. Finish the user's request first,
    // then recheck any connection change without opening another permission prompt.
    if (permissionFlight.current) {
      if (!ask) refreshQueued.current = true;
      return permissionFlight.current;
    }
    const serial = ++refreshSerial.current;
    if (ask) setRefreshing(true);
    const run = async () => {
      try {
        let all = await navigator.mediaDevices.enumerateDevices();
        if (!mounted.current || serial !== refreshSerial.current) return;
        if (ask && !listedOutputs(all).length) {
          const permission = await askDevicePermission();
          if (!mounted.current || serial !== refreshSerial.current) return;
          if (permission === 'denied') {
            setMessage('브라우저가 이 화면의 마이크 사용을 막고 있어 출력장치 목록을 읽을 수 없습니다. 주소창 왼쪽의 사이트 정보에서 마이크를 허용한 뒤 목록을 다시 갱신하세요.');
            return;
          }
          if (permission === 'granted') all = await navigator.mediaDevices.enumerateDevices();
          if (!mounted.current || serial !== refreshSerial.current) return;
        }
        const outputs = listedOutputs(all);
        if (ask) setMessage(outputs.length ? '' : '이 브라우저가 알려 준 출력장치가 Windows 기본 장치뿐입니다. 장치를 연결했는지 확인하세요.');
        // Before microphone permission, browsers can hide saved device IDs. Only
        // classify removal when a previously visible device actually disappears.
        const removed = selected.current && outputs.length > 0 && knownDevices.current.some((device) => device.deviceId === selected.current)
          && !outputs.some((device) => device.deviceId === selected.current);
        knownDevices.current = outputs; setDevices(outputs);
        if (removed) {
          // Bluetooth endpoints may disappear briefly. Only an explicit user choice changes storage.
          const missing = selected.current;
          clearTimeout(removalTimer.current);
          removalTimer.current = setTimeout(() => confirmRemoval(missing), OUTPUT_GRACE_MS);
        } else if (unavailableOutput.current === selected.current && outputs.some((device) => device.deviceId === selected.current)) {
          unavailableOutput.current = '';
          setMessage('선택한 출력장치가 다시 연결되었습니다. 다음 안내부터 이 장치로 재생합니다.');
        }
      } catch { if (mounted.current && serial === refreshSerial.current) setMessage('출력장치 목록을 읽지 못했습니다. 장치 연결과 브라우저 권한을 확인하고 목록을 갱신하세요.'); }
    };
    const flight = run();
    if (ask) {
      permissionFlight.current = flight;
      flight.finally(() => {
        if (permissionFlight.current !== flight) return;
        permissionFlight.current = null;
        if (!mounted.current) return;
        setRefreshing(false);
        if (refreshQueued.current) { refreshQueued.current = false; refresh(); }
      });
    }
    return flight;
  }, [supported, confirmRemoval]);
  useEffect(() => {
    mounted.current = true;
    const recoveryState = recovery.current;
    refresh();
    // The radio effect's audio context lost its device: what it was carrying is said again from the start.
    const unsubscribe = radioEffect.onLost(() => {
      if (!player.current?._effect) return;
      setMessage('출력장치가 잠시 끊겨 안내를 멈췄습니다. 장치가 돌아오면 처음부터 다시 말합니다.');
      stop('output_error');
    });
    const media = navigator.mediaDevices;
    const visible = () => { if (document.visibilityState === 'visible') refresh(); };
    media?.addEventListener?.('devicechange', refresh);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', visible);
    return () => {
      mounted.current = false; refreshSerial.current += 1; refreshQueued.current = false;
      recoveryState.serial += 1;
      clearTimeout(removalTimer.current); removalTimer.current = null; unsubscribe();
      media?.removeEventListener?.('devicechange', refresh);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', visible);
      preparePitEntry();
      stop('page_closed');
    };
  }, [refresh, stop, preparePitEntry]);
  useEffect(() => {
    if (storedOutput(selectedGame) === COMMUNICATIONS) storeOutput(selectedGame, '');
  }, [selectedGame]);
  useEffect(() => {
    unavailableOutput.current = ''; clearTimeout(removalTimer.current); removalTimer.current = null;
    lastOutputTest.current = null; setTestMessage('');
  }, [activeGame]);
  const changeOutput = useCallback((id) => {
    saveOutput(id); setMessage(''); lastOutputTest.current = null; setTestMessage('');
    if (selectedGame === activeGame) { stop('output_changed'); radioEffect.warm(effectSettings.current, id); }
  }, [stop, saveOutput, selectedGame, activeGame]);
  // Would a call have to let the current owner finish first?
  const mustWait = useCallback(({ priority = 0, interrupt = true, safety, pitBoxDistance } = {}) => {
    const nearerPitBox = priority === 2 && player.current?._priority === 2 && Number.isFinite(pitBoxDistance)
      && pitBoxDistance > 0 && pitBoxDistance < player.current._pitBoxDistance;
    const safetyRank = safetyAudioRank(safety), currentSafety = player.current?._safetyRank || 0;
    const blockedByPriority = player.current && (safetyRank > 0
      ? currentSafety >= safetyRank
      : currentSafety > 0 || (priority > 0 && priority <= player.current._priority && !nearerPitBox)
        || (priority === 0 && player.current._priority > 0));
    return Boolean((priority < 3 && priorityGate.current)
      || (player.current && (!interrupt || blockedByPriority)));
  }, []);
  const play = useCallback(async (encoded, mime = 'audio/mpeg', { priority = 0, valid = () => true, interrupt = true, safety, onStatus, diagnostics, windowSeconds, workloadValid, whilePlaying, canStartPart, rate, channel = 'pitwall', startDeadline, signal, pitBoxDistance, pitEntry = false, routineReport = false, cancelOwner, outputTest = false, confirmAudible = false } = {}) => {
    // Multipart calls use their own absolute rate, never a multiplier of the role's rate.
    // Capture it once so every sentence keeps the same speed until this call ends.
    const multipart = Array.isArray(encoded) && encoded.length > 1;
    const speed = clampRate(rate ?? (multipart ? playbackSettings.current.rate
      : channel === 'spotter' ? playbackSettings.current.spotterRate : playbackSettings.current.pitwallRate));
    if (!hostRef.current) return false;   // another tab is the one that speaks
    const safetyRank = safetyAudioRank(safety);
    if (signal?.aborted || !valid() || mustWait({ priority, interrupt, safety, pitBoxDistance })) {
      if (outputTest) setTestMessage('무전이 끝나면 테스트 소리를 다시 눌러주세요.');
      return false;
    }
    stop('preempted'); setMessage('');
    if (outputTest && recovery.current.needed) {
      // A user gesture can reopen the output context. Retain the chosen device,
      // speed and volume; a resolved play() promise alone cannot confirm recovery.
      radioEffect.recover();
      health.current.plainUntil = Infinity;
      health.current.blobUntil = Infinity;
      setFailureMessage('출력 연결을 다시 준비했습니다. 테스트 소리의 재생 진행을 확인해 주세요.');
    }
    setTestMessage(outputTest ? '테스트 소리의 재생 진행을 확인하고 있습니다.' : '');
    const plain = Date.now() < health.current.plainUntil;
    const useBlob = Date.now() < health.current.blobUntil;
    // A list is one call of several whole sentences: they play back to back and nothing slips in between.
    const rest = Array.isArray(encoded) ? encoded.slice(1) : [];
    const first = Array.isArray(encoded) ? encoded[0] : encoded;
    const prepared = pitEntry && mime === 'audio/mpeg' && preparedPitEntry.current.get(first);
    const current = prepared || clipPlayer(first, mime, useBlob);
    if (prepared) {
      preparedPitEntry.current.set(first, null);
      current._pitEntryClip = first;
      current._metadataReceived = current.readyState >= 1;
      current._dataReceived = current.readyState >= 2;
      current._canPlay = current.readyState >= 3;
    }
    current._silenced = playbackSettings.current.muted || playbackSettings.current.volume === 0;
    current._priority = priority;
    current._safetyRank = safetyRank;
    current._pitBoxDistance = pitBoxDistance;
    current._routineReport = priority === 0 && routineReport;
    current._cancelOwner = cancelOwner;
    let terminal = false, monitor, metadataReady, deadlineTimer, settle;
    let stage = 'routing', stageAt = Date.now(), began = false, startedLogged = false, partIndex = 0;
    let partStarted = false, lastProgress = Date.now(), lastPosition = 0;
    const times = { routing_at: stageAt / 1000 };
    const outputRoute = () => !supported ? 'unsupported' : sinkId ? 'selected' : unavailableOutput.current ? 'fallback' : 'default';
    let activePart = current;
    const setStage = value => {
      if (stage !== value) { stage = value; stageAt = Date.now(); }
      times[`${value}_at`] ??= stageAt / 1000;
    };
    const reportStatus = (value, reason = '') => {
      if (!diagnostics) { onStatus?.(value, reason); return; }
      const part = activePart;
      onStatus?.(value, reason, radioDiagnostic(diagnostics, stage, began, {
        stage_elapsed_ms: Math.max(0, Date.now() - stageAt), part_index: partIndex,
        output_route: outputRoute(),
        ...lastOutputTest.current,
        media_time_s: Number.isFinite(part.currentTime) ? part.currentTime : null,
        duration_s: Number.isFinite(part.duration) ? part.duration : null,
        ready_state: Number.isInteger(part.readyState) ? part.readyState : null,
        network_state: Number.isInteger(part.networkState) ? part.networkState : null,
        media_error: Number.isInteger(part.error?.code) ? part.error.code : null,
        paused: typeof part.paused === 'boolean' ? part.paused : null,
        effect_attached: !!part._effect, context_state: radioEffect.contextState(),
        recovery_plain: plain, start_failures: health.current.failures,
        ...part._source, metadata_received: !!part._metadataReceived,
        data_received: !!part._dataReceived, can_play: !!part._canPlay,
        ...(recovery.current.probe ? { decode_probe: recovery.current.probe,
          ...(recovery.current.probeAttempt ? { decode_probe_attempt_id: recovery.current.probeAttempt } : {}) } : {}),
        ...times,
        ...(['completed', 'cancelled', 'failed', 'interrupted'].includes(value) ? { ended_at: Date.now() / 1000 } : {}),
      }));
    };
    const finished = new Promise(resolve => { settle = resolve; });
    const wait = operation => Promise.race([operation, finished]);
    const finish = (value, reason = '') => {
      if (terminal) return;
      terminal = true;
      clearInterval(monitor); clearTimeout(deadlineTimer); signal?.removeEventListener('abort', abortPending); metadataReady?.(); settle();
      if (outputTest && mounted.current) {
        const loaded = current._metadataReceived || current.readyState >= 1;
        const advanced = current.currentTime > .01 || lastPosition > .01;
        const outcome = value === 'cancelled' || value === 'interrupted' ? 'interrupted'
          : stage === 'routing' ? 'routing_failed' : !loaded ? 'no_metadata'
          : !advanced ? 'no_progress' : value === 'completed' ? 'progressed' : 'stalled';
        if (outcome !== 'interrupted') {
          lastOutputTest.current = { output_test: outcome, output_test_at: Date.now() / 1000, output_test_route: outputRoute() };
        }
        const routeName = !supported ? '기본 장치' : sinkId ? '선택한 장치' : unavailableOutput.current ? '임시 기본 장치' : '기본 장치';
        const results = { interrupted: '다른 무전이나 장치 변경으로 테스트가 중단됐습니다.',
          routing_failed: '출력장치 연결에 실패했습니다.', no_metadata: '테스트 음원 정보를 불러오지 못했습니다.',
          no_progress: '음원을 불러왔지만 재생 시간이 흐르지 않았습니다.', stalled: '재생 시간이 흐르다가 멈췄습니다.',
          progressed: '테스트 음원의 재생 시간이 정상적으로 진행됐습니다.' };
        setTestMessage(routeName + ' · ' + results[outcome]
          + (outcome === 'progressed' && (current.muted || current.volume === 0) ? ' 현재 음소거 또는 볼륨 0입니다.' : ''));
        if (outcome === 'progressed') confirmedProgress();
      }
      // Diagnostics are captured before stop releases the current media element.
      reportStatus(value, reason);
    };
    const startFailed = () => {
      recovery.current.needed = true;
      health.current.failures = Math.min(255, health.current.failures + 1);
      // A new media resource avoids reusing the data-URL loading path seen
      // stuck at HAVE_NOTHING. Retry budgets and the saved output stay intact.
      health.current.blobUntil = Date.now() + 30000;
      setFailureMessage(health.current.failures < 2
        ? '음성 재생을 시작하지 못했습니다. 다음 안내에서 다시 시도합니다.'
        : '음성 재생 시작이 연속 실패했습니다. 임시로 효과 없이 다시 시도합니다. 계속 조용하면 “테스트 소리”를 누르거나 앱을 다시 실행하세요.');
      if (health.current.failures >= 2 && Date.now() - health.current.recoveredAt >= 30000) {
        health.current.recoveredAt = Date.now();
        // Do not oscillate back to the failed route after thirty seconds when
        // every intervening call was still silent. Real media progress ends it.
        health.current.plainUntil = Infinity; health.current.blobUntil = Infinity;
        // finish/stop first: an old player must not close a new owner's route.
        return true;
      }
      return false;
    };
    const diagnose = () => {
      const state = recovery.current;
      if (Date.now() - state.probeAt < 30000 || state.probe === 'timeout') return;
      state.probeAt = Date.now(); state.probe = 'pending';
      state.probeAttempt = diagnostics?.attempt_id;
      const serial = ++state.serial;
      const source = Array.isArray(encoded) ? encoded[partIndex] : encoded;
      probeAudioDecode(source).then(result => {
        if (!mounted.current || serial !== recovery.current.serial || !recovery.current.needed) return;
        state.probe = result;
        if (result === 'source_failed') setFailureMessage('문제 음원은 해독하지 못했고 테스트 음원은 정상입니다. 이 안내는 건너뛰며 반복 실패하면 내보낸 로그와 함께 음성 준비 상태를 확인하세요.');
        else if (health.current.failures >= 2) setFailureMessage('음성 재생 복구 후에도 시작하지 못했습니다. “테스트 소리”로 출력 상태를 확인하세요. 선택한 장치 연결을 확인한 뒤 필요하면 앱을 다시 실행하세요.');
      });
    };
    current._finish = finish;
    current._stop = reason => finish(began ? 'interrupted' : 'cancelled', reason);
    player.current = current;
    setIsPlaying(true);
    // Keep every sentence and its Web Audio effect on the same actual output for this call.
    // Try the saved device again on each new call, even if devicechange was missed.
    let sinkId = selected.current;
    setStage('routing');
    const active = (part) => mounted.current && !terminal && player.current === part;
    const cancelPending = (reason = 'condition_changed') => {
      if (began || !active(current)) return;
      finish('cancelled', reason); stop();
    };
    const abortPending = () => {
      cancelPending('event_cancelled');
    };
    signal?.addEventListener('abort', abortPending, { once: true });
    const mayStart = () => {
      if (!active(current)) return false;
      if (!began && (signal?.aborted || !valid() || (priority < 3 && priorityGate.current))) {
        cancelPending(); return false;
      }
      if (!began && stage === 'play' && windowSeconds
          && !(current.duration / current.playbackRate + .5 <= windowSeconds())) {
        cancelPending('speech_window_too_short'); return false;
      }
      return true;
    };
    const progress = part => {
      partStarted = true;
      if (part === current) { began = true; clearTimeout(deadlineTimer); }
      lastProgress = Date.now(); lastPosition = Number(part.currentTime) || 0;
    };
    const confirmedProgress = () => {
      if (!recovery.current.needed || !(activePart.currentTime > .01 || lastPosition > .01)) return;
      recovery.current.needed = false; recovery.current.generation += 1;
      health.current.failures = 0;
      health.current.plainUntil = 0; health.current.blobUntil = 0;
      setFailureMessage('');
      recovery.current.serial += 1;
      // Keep a finished comparison with its original attempt ID so the next
      // status can persist it even when native playback has just recovered.
      if (recovery.current.probe === 'pending') recovery.current.probe = undefined;
      recovery.current.probeAt = -Infinity;
    };
    const reportStarted = () => {
      if (!startedLogged && active(current)) { startedLogged = true; times.started_at = Date.now() / 1000; reportStatus('started'); }
    };
    // Every awaited browser operation is also settled by stop/expiry. No single media
    // element, output route or missing ended event may occupy the radio indefinitely.
    monitor = setInterval(() => {
      const part = player.current;
      if (terminal || !part || part._finish !== finish) return;
      if (!began && !mayStart()) return;
      const position = Number(part.currentTime);
      if (partStarted && Number.isFinite(position) && position > lastPosition + .01) {
        confirmedProgress();
        lastPosition = position; lastProgress = Date.now();
      }
      if (partStarted && part.ended) { follow(part); return; }
      if (whilePlaying && !whilePlaying()) { stop('condition_changed'); return; }
      if (Date.now() - lastProgress < (partStarted ? AUDIO_STALL_TIMEOUT_MS : AUDIO_START_TIMEOUT_MS)) return;
      const reason = partStarted ? 'playback_stalled' : 'playback_start_timeout';
      console.warn('[RacingCoach audio]', { reason, stage, priority, channel,
        current_time_s: Number.isFinite(position) ? position : null, duration_s: Number.isFinite(part.duration) ? part.duration : null });
      setMessage('음성 재생이 멈춰 이번 안내를 건너뛰었습니다. 다음 안내에서 출력장치 연결을 다시 확인합니다.');
      const recover = !partStarted && stage === 'play' ? startFailed() : false;
      recovery.current.needed = true;
      if (!outputTest && (stage === 'play' || stage === 'playing')) diagnose();
      finish('failed', reason); if (player.current === part) stop();
      if (recover && !player.current) radioEffect.recover();
    }, 250);
    if (Number.isFinite(startDeadline)) deadlineTimer = setTimeout(() => {
      if (!began && active(current)) { finish('cancelled', 'start_deadline'); stop(); }
    }, Math.max(0, startDeadline - Date.now()));
    const routingFailed = (part, failure) => {
      if (!active(part)) return false;
      recovery.current.needed = true;
      setMessage(failure?.name === 'NotAllowedError'
        ? '선택한 출력장치의 사용 권한이 없습니다. 마이크 준비로 권한을 허용한 뒤 장치를 다시 선택하세요.'
        : '선택한 출력장치로 연결하지 못했습니다. 장치 연결을 확인하거나 Windows 기본 장치를 선택하세요.');
      current._finish('failed', 'output_routing'); stop(); return false;
    };
    const route = async (part) => {
      if (!supported) return active(part);
      try {
        setStage('routing');
        await wait(part.setSinkId(sinkId));
        if (active(part) && sinkId && unavailableOutput.current === sinkId) unavailableOutput.current = '';
      } catch (failure) {
        if (!active(part)) return false;
        if (failure?.name !== 'NotFoundError' || !sinkId) return routingFailed(part, failure);
        unavailableOutput.current = sinkId;
        sinkId = '';
        try { await wait(part.setSinkId(sinkId)); }
        catch (fallbackFailure) { return routingFailed(part, fallbackFailure); }
        if (!active(part)) return false;
        setMessage(MISSING_OUTPUT_MESSAGE);
      }
      return active(part);
    };
    const followed = new Set();
    const follow = (part) => {
      if (terminal || player.current !== part || followed.has(part)) return;
        followed.add(part);
        if (part._silenced) current._silenced = true;
        part._effect?.release(!rest.length);
        part._effect = null;
        if (!rest.length) {
          if (confirmAudible && current._silenced) finish('muted', 'volume_or_mute');
          else finish('completed');
          stop(); return;
        }
        if (canStartPart && !canStartPart(partIndex + 1)) { stop('condition_changed'); return; }
        if (whilePlaying && !whilePlaying()) { stop('condition_changed'); return; }
        part.pause(); disposePlayer(part);
        const next = clipPlayer(rest.shift(), mime, useBlob);
        next._priority = priority; next._safetyRank = safetyRank; next._finish = finish; next._stop = current._stop;
        next._pitBoxDistance = pitBoxDistance; next._routineReport = current._routineReport;
        next._cancelOwner = cancelOwner;
        partIndex += 1; partStarted = false; lastProgress = Date.now(); lastPosition = 0;
        next.playbackRate = speed; next.preservesPitch = true;
        next.volume = Math.min(1, playbackSettings.current.volume); next.muted = playbackSettings.current.muted;
        chain(next);
        activePart = next; player.current = next;
        const start = async () => {
          try {
            if (!await route(next)) return;
            setStage('effect'); if (!plain) await wait(radioEffect.warm(effectSettings.current, sinkId));
            if (!active(next)) return;
            if (canStartPart && !canStartPart(partIndex)) { stop('condition_changed'); return; }
            if (whilePlaying && !whilePlaying()) { stop('condition_changed'); return; }
            next._effect = plain ? null : radioEffect.attach(next, effectSettings.current, { sinkId, ...playbackSettings.current });
            next.volume = Math.min(1, playbackSettings.current.volume); next.muted = playbackSettings.current.muted;
            next._effect?.start(false);
            setStage('play'); await wait(next.play());
            if (active(next)) { setStage('playing'); progress(next); }
          } catch {
            if (active(next)) { finish('failed', 'playback_error'); stop(); }
          }
        };
        start();
    };
    const chain = (part) => {
      part.onloadedmetadata = () => { part._metadataReceived = true; metadataReady?.(); };
      part.onloadeddata = () => { part._dataReceived = true; };
      part.oncanplay = () => { part._canPlay = true; };
      part.onended = () => { if (active(part)) confirmedProgress(); follow(part); };
      part.onerror = () => {
        // Failing after it was heard is the output going away under it (a device taken or reset), not the clip:
        // the call is said again from the start once the radio is free.
        if (part._heard && player.current === part) {
          recovery.current.needed = true;
          setMessage('출력장치가 잠시 끊겨 안내를 멈췄습니다. 장치가 돌아오면 처음부터 다시 말합니다.');
          stop('output_error'); return;
        }
        if (active(part)) {
          recovery.current.needed = true; if (!outputTest) diagnose();
          finish('failed', 'media_error'); setMessage('음성을 재생하지 못했습니다. 출력장치를 확인하세요.'); stop();
        }
      };
      // The silent tail of a clip can be skipped so the sentences sit closer together.
      part.onplaying = () => {
        if (!active(part) || (part === current && !mayStart())) return;
        if (part !== current && !part._heard && canStartPart && !canStartPart(partIndex)) { stop('condition_changed'); return; }
        // Continuations retain their original situation/owner check after native wait.
        // First-start freshness and workload limits do not expire a call already begun.
        if (part !== current && whilePlaying && !whilePlaying()) { stop('condition_changed'); return; }
        part._heard = true;
        if (!part.muted && part.volume > 0) deviceIdentity('', selected.current).then(value => {
          if (mounted.current && value?.speaker) setPlaybackConfirmed(value.speaker);
        }).catch(() => {});
        confirmedProgress();
        setStage('playing');
        progress(part);
        if (part === current) reportStarted();
        if (PART_OVERLAP_S > 0 && rest.length && Number.isFinite(part.duration)) setTimeout(() => follow(part),
          Math.max(0, (part.duration - part.currentTime - PART_OVERLAP_S) / part.playbackRate * 1000));
      };
    };
    chain(current);
    current.playbackRate = speed; current.preservesPitch = true;
    current.volume = Math.min(1, playbackSettings.current.volume); current.muted = playbackSettings.current.muted;
    try {
      if (!await route(current)) return false;
      // A later reply, output change, stop, or unmount cancels pending routing.
      if (!mounted.current || player.current !== current) return false;
      if (!valid() || (priority < 3 && priorityGate.current)) { stop(); return false; }
      if (windowSeconds?.() != null) {
        if (!Number.isFinite(current.duration)) {
          setStage('metadata');
          await new Promise((resolve) => {
            const timer = setTimeout(resolve, 1500);
            metadataReady = () => { clearTimeout(timer); resolve(); };
          });
        }
        if (!mounted.current || player.current !== current || terminal) return false;
        const budget = windowSeconds();
        if (!valid() || budget == null || !Number.isFinite(current.duration)
          || current.duration / current.playbackRate + .5 > budget) {
          current._finish('cancelled', 'speech_window_too_short'); stop(); return false;
        }
      }
      if (workloadValid && !workloadValid()) { current._finish('cancelled', 'driving_workload'); stop(); return false; }
      // Routed through the radio effect only when that is certain to be heard on the chosen device.
      setStage('effect'); if (!plain) await wait(radioEffect.warm(effectSettings.current, sinkId));
      if (!mounted.current || player.current !== current || terminal) return false;
      if (!valid() || (priority < 3 && priorityGate.current) || (workloadValid && !workloadValid())) { stop(); return false; }
      if (windowSeconds && !(current.duration / current.playbackRate + .5 <= windowSeconds())) {
        current._finish('cancelled', 'speech_window_too_short'); stop(); return false;
      }
      current._effect = plain ? null : radioEffect.attach(current, effectSettings.current, { sinkId, ...playbackSettings.current });
      current.volume = Math.min(1, playbackSettings.current.volume); current.muted = playbackSettings.current.muted;
      if (playbackSettings.current.volume > 1 && !current._effect?.boosted) setMessage('이 브라우저 또는 출력장치에서는 증폭을 사용할 수 없어 100%로 재생합니다. 최신 Chrome 또는 Edge와 출력장치 설정을 확인하세요.');
      current._effect?.start(true);
      if (Number.isFinite(startDeadline) && Date.now() >= startDeadline) {
        finish('cancelled', 'start_deadline'); stop(); return false;
      }
      // Explicitly reload a fresh Blob after a native loading failure. This
      // remains HTML audio, preserving the selected output and voice pitch.
      if (useBlob && !prepared) { current.preload = 'auto'; current.load?.(); }
      current.playbackRate = speed; current.preservesPitch = true;
      setStage('play'); await wait(current.play());
      if (!mayStart()) return false;
      setStage('playing'); progress(current);
      reportStarted();
      // Braking or steering never cuts a call that has started: a half sentence distracts more
      // than a whole one. Only a call whose situation is over (whilePlaying) is stopped.
      return true;
    } catch (failure) {
      if (!mounted.current || player.current !== current) return;
      const recover = !began && stage === 'play' && failure.name !== 'NotAllowedError' ? startFailed() : false;
      if (!outputTest && failure.name !== 'NotAllowedError' && stage === 'play') diagnose();
      if (failure.name === 'NotAllowedError') setFailureMessage('음성 자동 재생이 차단되었습니다. “답변 다시 듣기” 또는 “테스트 소리”를 눌러주세요.');
      setMessage(failure.name === 'NotAllowedError'
        ? '음성 자동 재생이 차단되었습니다. “답변 다시 듣기” 또는 “테스트 소리”를 눌러주세요.'
        : '소리를 재생하지 못했습니다. 출력장치 연결을 확인하고 다시 시도하세요.');
      current._finish('failed', failure.name || 'playback_error'); stop();
      if (recover && !player.current) radioEffect.recover();
    }
  }, [supported, stop, mustWait]);
  return { playbackConfirmed, recoveryRequired: host && recovery.current.needed,
    applied: { ...appliedPlayback, outputId: appliedOutput }, outputId, devices, supported, standby: !host,
    message: host ? testMessage || failureMessage || message : STANDBY_MESSAGE, testMessage: host ? testMessage : '', refresh, refreshing, changeOutput, play, preparePitEntry, stop, stopNormal,
    setPriorityGate, cancelPriority, isPriorityBlocked, audioBusy, mustWait, canStartLap, isPlaying, recoveryGeneration,
    volume: playback.volume, muted: playback.muted, changeVolume, toggleMute, rate: playback.rate, changeRate,
    spotterRate: playback.spotterRate, changeSpotterRate, pitwallRate: playback.pitwallRate, changePitwallRate, effect, changeEffect };
}
