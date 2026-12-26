import useVoiceAutoResume from '../useVoiceAutoResume';
import useCoachNotes from '../useCoachNotes';
import VoiceVolumeSlider from './VoiceVolumeSlider';
import { createClassApproaches } from '../lib/classApproaches';
import DrivingLearning from './DrivingLearning';
import { Card, CardContent } from './ui/card';
import { Badge } from './ui/badge';
import { ToggleGroup, ToggleGroupItem } from './ui/toggle-group';
import { LiveHeader, LiveMetric } from './LivePrimitives';
import { Button } from './ui/button';
import { NativeSelect } from './ui/native-select';
import { Input } from './ui/input';
import { Textarea } from './ui/textarea';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, MicOff, Radio, Route, Square, Volume2, VolumeX } from 'lucide-react';
import { HelpHint } from './HelpGuide';
import { encodeWav, VoiceRecorder, RESUMABLE, MAX_RESUMES, DEFAULT_RATE, MULTIPART_DEFAULT_RATE, RATE_MIN, RATE_MAX, informationFits } from '../voiceAudio';
import useAudioOutput from '../useAudioOutput';
import { useButtonRadio } from '../useButtonRadio';
import useLocalRadio from '../useLocalRadio';
import { createSlipQuestionPlayback } from '../lib/slipQuestionPlayback';
import useSlipSafety from '../useSlipSafety';
import { localSpeechRequest } from '../useLocalSpeech';
import useSpeechShortcut from '../useSpeechShortcut';
import LocalSpeechDialog from './LocalSpeechDialog';
import SpeechShortcutField from './SpeechShortcutField';
import { QUESTION_RESULTS } from './LocalSpeechSettings';
import { EFFECT_LEVELS, POP_MODES } from '../radioEffect';
import {playMicrophoneReady} from '../microphoneCue';
import PitWall, { ENGINEERS, PIT_WALL_KEY, readPitPreferences } from './PitWall';
import { voiceEventAllowed } from '../lib/voiceAlerts';
import { voiceSelections } from '../lib/voiceLibrary';
import useSpotter from '../useSpotter';
import useTireVoice from '../useTireVoice';
import SpotterPanel from './SpotterPanel';
import useRadioDiagnostics from '../useRadioDiagnostics';
import RadioDiagnostics from './RadioDiagnostics';
import RadioAudioPrepare from './RadioAudioPrepare';
import { useGame, useGameSettings } from '../lib/gameContext';
import { readGameItem, writeGameItem } from '../lib/gameStorage';
import { createRadioAttempt } from '../lib/radioDiagnostics';
import FuelStrategy from './FuelStrategy';
import { currentFuelView, fuelFrameCurrent, fuelNumberCanStart } from '../lib/fuelReport';

const readInput = game => readGameItem('iracing.voice.inputDevice', game) || '';
const storeInput = (game, value) => writeGameItem('iracing.voice.inputDevice', game, value);
const readWall = game => readPitPreferences(PIT_WALL_KEY, game);
const storeWall = (game, value) => writeGameItem(PIT_WALL_KEY, game, JSON.stringify(value));

const FEELINGS = { UNDERSTEER: '앞이 밀림', OVERSTEER: '뒤가 불안', BRAKING: '제동 불안', KERB: '연석 불안', DIFFICULT: '어려움', IMPROVED: '편해짐' };
const positionText = pct => Number.isFinite(pct) && pct >= 0 && pct <= 1 ? `${Math.round(pct * 100)}%` : '미확인';
const phaseText = (note) => {
  const snapshot = note.context?.snapshot;
  return snapshot?.lap_number != null ? `랩 ${snapshot.lap_number} · 위치 ${positionText(snapshot.distance_pct)}` : '위치 미확인 · 주행 후 직접 연결';
};
const errorMessage = (error) => error.name === 'NotAllowedError' ? '마이크 권한이 필요합니다. 브라우저 주소창의 마이크 권한을 확인하세요.' : error.message;
const SPOTTER_ROLE = { label: '스포터', style: 'border-success/30 bg-success/10 text-success' };

export function NoteText({ note }) {
  const engineer = note.context?.engineer === 'spotter' ? SPOTTER_ROLE : ENGINEERS[note.context?.engineer || 'coach'];
  return <><div className="coach-note-meta"><Badge variant="secondary">{engineer?.label || '엔지니어'}{note.source === 'AUTO_REPORT' ? note.context?.report_delivery === 'PREPARED' ? ' · 전달 대기' : ' · 자동 보고' : ''}</Badge><time className="text-xs text-muted-foreground">{new Date(note.created_at * 1000).toLocaleTimeString('ko-KR')}</time></div>
    <p className="mt-2 text-xs text-muted-foreground">{phaseText(note)}</p>
    {note.source !== 'AUTO_REPORT' && <p className="mt-3 text-sm font-medium">“{note.text}”</p>}
    {note.context?.local_question && <p className="text-sm text-muted-foreground">로컬 인식 · {note.context.local_question.topic_name || '질문 미확인'} · {QUESTION_RESULTS[note.context.local_question.result]} · {(note.context.local_question.total_ms / 1000).toFixed(2)}초</p>}
    {!!note.feelings?.length && <div className="mt-2 flex flex-wrap gap-2">{note.feelings.map(feeling => <Badge key={feeling} variant="outline">{FEELINGS[feeling] || feeling}</Badge>)}</div>}
    {note.reply && <div className="coach-note-reply"><p className="mb-1 text-xs text-muted-foreground">{note.reply_source === 'VERTEX_AI' ? 'AI 조언' : note.reply_source === 'MEASURED' ? '측정값 답변' : '안내'}</p><p>{note.reply}</p></div>}
    {note.source === 'AUTO_REPORT' && note.context?.spoken_text && <p className="mt-3 text-xs text-muted-foreground">자동 음성 문구: {note.context.spoken_text} · 정확한 수치는 위 기록 참조</p>}</>;
}

const cornerLine = (corner) => `${corner.number ?? '--'}번 구간 ${corner.delta_s > 0 ? '+' : ''}${corner.delta_s.toFixed(2)}초${corner.findings?.length ? ' · ' + corner.findings.join(' · ') : ''}`;

const cornerMetric = (corner) => {
  const note = '옆에 차량이 있었거나 옐로였던 통과는 제외합니다.';
  if (!corner) return { value: '--', note };
  const label = `${corner.number ?? '--'}번 구간`;
  if (corner.comparison_eligible === false || (corner.traffic_context && corner.traffic_context !== 'SOLO')) {
    if (corner.traffic_context === 'UNKNOWN') return { value: `${label} · 비교 보류`, note: '주변 차량 관측이 확인되지 않아 비교를 보류했습니다.' };
    return { value: `${label} · 비교 제외`, note: corner.traffic_context === 'TRAFFIC_PRESENT'
      ? '주변 차량이 있어 단독 주행 기준과 비교하지 않았습니다.' : '이번 통과는 단독 주행 기준과 비교하지 않았습니다.' };
  }
  return { value: corner.delta_s == null ? `${label} · 첫 기록` : cornerLine(corner).split(' · ')[0],
    note: corner.findings?.length ? corner.findings.join(' · ') : note };
};

const lapComparisonNote = (lap) => {
  if (!lap) return '비교할 완료 랩을 기다립니다.';
  if (lap.losses?.length) return `0.1초 이상 손실 합계 ${lap.total_loss_s.toFixed(2)}초`;
  if (lap.compared === 0) return '비교한 구간이 없어 이번 랩의 손실을 판단하지 않습니다.';
  if (!Number.isFinite(lap.compared) || lap.compared < 0) return '비교 구간 수가 확인되지 않아 전체 랩의 손실을 판단하지 않습니다.';
  return `비교한 ${lap.compared}개 구간에서 0.1초 이상 손실 없음`;
};

const CONTROL_LABELS = { brake_bias: '브레이크 바이어스', tc: 'TC', abs: 'ABS' };

export function CornerCoach({ coach, connected, controls }) {
  const lap = coach?.last_lap, last = coach?.last_corner;
  const lastMetric = cornerMetric(last);
  const lapValue = !lap ? '비교 대기' : Number.isFinite(lap.compared) && lap.compared >= 0
    ? `${lap.lap}랩 · ${lap.compared}개 구간 비교` : `${lap.lap}랩 · 비교 범위 미확인`;
  return <Card asChild><section aria-label="실시간 코너 비교" className="coach-panel">
    <LiveHeader title="실시간 코너 비교" icon={Route} description="각 구간을 이번 실행에서 조건이 맞는 내 통과 기록과 비교합니다. AI를 사용하지 않습니다." />
    <CardContent className="p-0">
      {!connected ? <p className="text-sm text-muted-foreground">차량 연결 대기</p>
        : !coach?.available ? <p className="text-sm text-muted-foreground">{coach?.reason || '구간 정의를 확인하고 있습니다.'}</p>
        : <>
          <div className="grid gap-3 sm:grid-cols-3">
            <LiveMetric label="비교 기준이 있는 구간" value={`${coach.reference_corners} / ${coach.corner_count}`} note="비교 가능한 조건의 통과 기록이 있어야 합니다." />
            <LiveMetric label="최근 비교 랩" value={lapValue} note={lapComparisonNote(lap)} />
            <LiveMetric label="방금 지난 구간" value={lastMetric.value} note={lastMetric.note} />
          </div>
          {!!lap?.losses?.length && <ul className="mt-4 flex flex-col gap-2 text-sm text-foreground">{lap.losses.map((corner) => <li key={corner.id} className="rounded-lg border border-border p-3">{cornerLine(corner)}</li>)}</ul>}
          {lap?.best_gain && <p className="mt-3 text-sm text-success">가장 줄인 구간: {cornerLine(lap.best_gain)}</p>}
          {coach.focus && <p role="status" className="mt-3 rounded-lg border border-primary/30 bg-primary/10 p-3 text-sm text-primary">다음 통과 전 안내 예정: {coach.focus.text}</p>}
          <p className="mt-3 text-xs leading-relaxed text-muted-foreground">구간 번호는 코너 비교 화면의 자동 구간 번호입니다. 같은 실행·레이아웃·타이어 스틴트·노면에서 연료·온도·진입 속도가 비교 가능한 통과를 사용합니다. 뒤차만 확인된 통과는 비교에만 사용하며 설정 학습에는 사용하지 않습니다. 최근 3랩의 반복 손실을 우선해 시간 차이를 안내하지만, 타이어 마모가 같거나 특정 조작이 원인이라는 판정은 아닙니다. “방금 랩 어때?”, “이전 코너 뭐 잘못했어?”로 물어볼 수도 있습니다.</p>
        </>}
      {connected && <div className="mt-5 border-t border-border pt-4">
        <h3 className="text-sm font-semibold text-foreground">ABS · TC · 브레이크 바이어스</h3>
        {controls?.ready ? <ul className="mt-2 flex flex-col gap-2 text-sm text-foreground">{controls.advice.map((item) => <li key={item.control} className={`rounded-lg border p-3 ${item.call ? 'border-warning/40 bg-warning/10' : 'border-border'}`}><span className="font-semibold">{CONTROL_LABELS[item.control]}</span> · {item.text}</li>)}{!controls.advice.length && <li className="text-muted-foreground">현재 표시할 설정 관측이 없습니다. 항목별 관측 조건을 더 확인합니다.</li>}</ul>
          : <p className="mt-2 text-sm text-muted-foreground">같은 설정과 확인된 조건에서 적격 제동·가속 통과를 모읍니다. 한 통과의 여러 흔들림은 근거 한 번으로 세며, 오염되거나 뒤늦게 무효가 된 구간은 제외합니다.</p>}
        <p className="mt-2 text-xs leading-relaxed text-muted-foreground">통과별 반대 조향 신호와 ABS 관측 시간입니다. 설정 변경 효과를 뜻하지 않으며, 조건에 맞는 근거와 준비 음원이 없으면 음성 안내를 보류합니다. “TC 어떻게 해?”처럼 물어볼 수도 있습니다.</p>
      </div>}
    </CardContent></section></Card>;
}

const STATUS_MAX_AGE = 2000;
// Drop the transport before the second active poll. Sample freshness is independent.
const STATUS_REQUEST_TIMEOUT = 2300;
const DELAYED_STATUS = '실시간 상태 확인이 늦어져 다시 연결하고 있습니다.';

function useLiveStatus(apiBase, interval, setLiveGame, setStatus) {
  const [error, setError] = useState('');
  const last = useRef(null);
  useEffect(() => {
    if (!interval || last.current?.source !== apiBase) {
      last.current = null;
      setStatus(null);
      setError('');
    }
    if (!interval) return undefined;
    let pending, timeout, expiry;
    const unavailable = () => {
      clearTimeout(expiry);
      last.current = null;
      setStatus({ connected: false, state: 'STALE', snapshot: null, message: DELAYED_STATUS });
      setError(DELAYED_STATUS);
    };
    // Changing panel visibility must not grant extra time to an old sample.
    const arm = () => {
      clearTimeout(expiry);
      if (!Number.isFinite(last.current?.until) || interval >= STATUS_MAX_AGE) return;
      const left = last.current.until - performance.now();
      if (left <= 0) unavailable();
      else expiry = setTimeout(unavailable, left);
    };
    arm();
    const load = async () => {
      if (pending) return;
      const controller = new AbortController();
      pending = controller;
      const start = performance.now();
      const expire = () => {
        if (pending !== controller) return;
        pending = null;
        controller.abort();
        unavailable();
      };
      timeout = setTimeout(expire, STATUS_REQUEST_TIMEOUT);
      try {
        const response = await fetch(`${apiBase}/api/live-coach/status`, {
          cache: 'no-store', headers: { Accept: 'application/json; profile=live-panel' }, signal: controller.signal,
        });
        if (pending !== controller) return;
        if (!response.ok) { unavailable(); return; }
        const data = await response.json();
        if (pending !== controller) return;
        // Server wall clocks are compared with each other. Bound local delivery
        // separately so a late poll cannot renew a previous car or session.
        const elapsed = performance.now() - start;
        const timed = data.connected && Number.isFinite(data.captured_at) && Number.isFinite(data.snapshot?.wall_time);
        const age = timed ? (data.captured_at - data.snapshot.wall_time) * 1000 : 0;
        const remaining = STATUS_MAX_AGE - age - elapsed;
        if (age < 0 || elapsed < 0 || elapsed >= STATUS_REQUEST_TIMEOUT || (timed && remaining <= 0)) {
          unavailable();
          return;
        }
        // The quiet desktop monitor checks drive completion every 2.5 seconds.
        last.current = { source: apiBase, until: timed ? start + STATUS_MAX_AGE - age : null };
        setStatus(data);
        setError('');
        arm();
        setLiveGame?.(['iracing', 'lmu'].includes(data.game) ? data.game : null);
      } catch {
        if (pending === controller) unavailable();
      } finally {
        if (pending === controller) {
          pending = null;
          clearTimeout(timeout);
        }
      }
    };
    load();
    const timer = setInterval(load, interval);
    return () => {
      clearInterval(timer);
      clearTimeout(timeout);
      clearTimeout(expiry);
      const current = pending;
      pending = null;
      current?.abort();
    };
  }, [apiBase, interval, setLiveGame, setStatus]);
  return error;
}

// This is the optional hotkey readiness and report heartbeat stream. Safety
// audio and the reliable button queue have their own owners.
function useCoachEvents(apiBase, enabled, reportPoll, setReady) {
  useEffect(() => {
    setReady(false);
    if (!enabled || typeof WebSocket !== 'function') return undefined;
    let retry, dispose, stopped = false;
    const open = () => {
      if (stopped) return;
      let socket, watchdog, closed = false;
      const drop = () => {
        if (closed) return;
        closed = true;
        clearTimeout(watchdog);
        try { socket?.close(); } catch { /* Already detached. */ }
        if (!stopped) {
          setReady(false);
          retry = setTimeout(open, 2000);
        }
      };
      dispose = drop;
      // Server heartbeat is once a second. Also covers a stalled handshake.
      const watch = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(drop, 4000);
      };
      try {
        const url = new URL(`${apiBase}/api/live-coach/events`, window.location.href);
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        socket = new WebSocket(url);
        watch();
        socket.onmessage = ({ data }) => {
          if (closed || stopped) return;
          let event;
          try { event = JSON.parse(data); } catch { drop(); return; }
          if (event?.type === 'ready') { watch(); setReady(true); }
          if (event?.type === 'heartbeat') { watch(); reportPoll.current?.(); }
        };
        socket.onclose = drop;
        socket.onerror = drop;
      } catch { drop(); }
    };
    open();
    return () => { stopped = true; clearTimeout(retry); dispose?.(); };
  }, [apiBase, enabled, reportPoll, setReady]);
}

export default function LiveCoach({ apiBase, visible, onSaved, children, monitor = false }) {
  const { selectedGame, activeGame, setLiveGame } = useGame();
  const [notes, setNotes, refreshNotes] = useCoachNotes(apiBase);
  const [armed, setArmed] = useState(false);
  const [openedMicrophone, setOpenedMicrophone] = useState(null);
  const [inputDevice, setInputDevice, appliedInput] = useGameSettings(readInput, storeInput);
  const [phase, setPhase] = useState('idle');
  const [mode, setMode] = useState('measured');
  const [speak, setSpeak] = useState(true), [wallSpeak, setWallSpeak] = useState(true);
  // Turning one switch off ends only the speech that switch owns.
  // The count also separates speech made before the switch from speech made after it is on again.
  const speechOff = useRef({ answer: 0, wall: 0 });
  const [wallOff, setWallOff] = useState(0);
  const reportSpeech = useRef(new Map());
  const [text, setText] = useState('');
  const [actionError, setError] = useState('');
  const [socketReady, setSocketReady] = useState(false);
  const [lastAudio, setLastAudio] = useState(null);
  const replayOwner = useRef(null);
  const [wallEnabled, setWallEnabled] = useState(false);
  const [wallPreferences, setWallPreferences, appliedWall] = useGameSettings(readWall, storeWall);
  const [lastWall, setWallView] = useState(null);
  const [sample, setSample] = useState(null);
  const status = sample?.source === apiBase ? sample?.data : null;
  const setStatus = useCallback(data => setSample(data && { source: apiBase, data }), [apiBase]);
  const audioOutput = useAudioOutput();
  const microphoneOutput=useRef(audioOutput);microphoneOutput.current=audioOutput;
  const cloudReadyCue=useRef(null);
  const microphoneReady=useCallback(valid=>playMicrophoneReady(microphoneOutput.current.applied || microphoneOutput.current,
    {valid:()=>valid() && !microphoneOutput.current.standby && !microphoneOutput.current.isPriorityBlocked?.()}),[]);
  const localResult = useRef();
  const localRadio = useLocalRadio({ apiBase, game: activeGame, standby: audioOutput.standby,
    inputDevice: appliedInput, status, cloudBusy: phase !== 'idle',
    stopAudio: audioOutput.stopNormal || audioOutput.stop, onReady:microphoneReady,
    onResult: (...args) => localResult.current?.(...args) });
  const localRadioRef = useRef(localRadio); localRadioRef.current = localRadio;
  const standbyRef = useRef(false); standbyRef.current = Boolean(audioOutput.standby);
  const recordDelivery = useRadioDiagnostics(apiBase);
  const [classApproaches] = useState(createClassApproaches);
  const deliveryEvent = useCallback((note, spokenText) => ({ event_id: String(note.id), run_id: note.context?.snapshot?.run_id || '',
    backend_version: note.context?.backend_version || null,
    key: note.context?.report_key || 'answer', engineer: note.context?.engineer || 'coach', text: spokenText || note.reply || '',
    session_time: note.context?.snapshot?.session_time, lap_number: note.context?.snapshot?.lap_number,
    distance_pct: note.context?.snapshot?.distance_pct }), []);
  const { outputId, devices: outputDevices, supported: outputSupported, message: outputMessage, refresh: refreshOutputs, changeOutput, play, volume, muted, changeVolume, toggleMute, rate, changeRate, spotterRate, changeSpotterRate, pitwallRate, changePitwallRate, effect, changeEffect, isPlaying, isPriorityBlocked } = audioOutput;
  const appliedAudio = audioOutput.applied || audioOutput;
  const stopSpeaking = audioOutput.stopNormal || audioOutput.stop;
  const blocked = useRef(null), busyAudio = useRef(null), reportResumes = useRef(new Map());
  const reportFailures = useRef(new Map());
  const recoveryGeneration = useRef(null); recoveryGeneration.current = audioOutput.recoveryGeneration;
  blocked.current = audioOutput.isPriorityBlocked; busyAudio.current = audioOutput.audioBusy;
  const recorder = useRef(null), microphoneEpoch = useRef(0), state = useRef({ phase: 'idle', armed: false });
  const textCapture = useRef(null);
  const spotter = useSpotter(apiBase, audioOutput, { busy: phase !== 'idle' || localRadio.busy, specialists: wallEnabled && appliedWall.level !== 'off',
    racePlanSpeak: wallSpeak, racePlanOff: wallOff, racePlanEnabled: wallEnabled && wallSpeak && !appliedAudio.muted && appliedAudio.volume > 0,
    level: appliedWall.level, wallAlerts: appliedWall.alerts, recordDelivery, classApproaches });
  const statusInterval = visible || armed || wallEnabled || spotter.enabled ? 1200 : monitor ? 2500 : 0;
  const statusError = useLiveStatus(apiBase, statusInterval, setLiveGame, setStatus);
  const error = actionError || statusError;
  useEffect(() => { if (spotter.enabled) setWallEnabled(true); }, [spotter.enabled]);
  const autoResumeMessage = useVoiceAutoResume({game:activeGame,input:appliedInput,audio:audioOutput,spotter,localRadio,wallEnabled,setWallEnabled});
  useSlipSafety({apiBase,enabled:status?.slip_safety?.available === true,game:activeGame,
    runId:status?.snapshot?.run_id,connected:status?.connected,
    cloudPhase:phase,localPhase:localRadio.phase,dialoguePending:!!localRadio.dialogue,
    localPreparing:localRadio.headerBusy,standby:audioOutput.standby,
    audioBusy:audioOutput.audioBusy,isPriorityBlocked:audioOutput.isPriorityBlocked,
    isPlaying,spotterPreparing:spotter.preparing});
  const turn = useRef(null), stopRequested = useRef(false), timeout = useRef(null);
  const mounted = useRef(true), options = useRef({ mode, speak }), saved = useRef(onSaved);
  const answerTurn = useRef(0), answerTimers = useRef(new Set()), answerContext = useRef(null);
  const invalidateAnswer = useCallback(() => {
    answerTurn.current += 1;
    for (const timer of answerTimers.current) clearInterval(timer);
    answerTimers.current.clear();
  }, []);
  options.current = { mode, speak }; saved.current = onSaved;
  const reportEpoch = useRef(0), wallOptions = useRef(null), playing = useRef(false), reportPoll = useRef(null);
  wallOptions.current = { ...appliedWall, level: wallEnabled ? appliedWall.level : 'off', speak: wallSpeak && !appliedAudio.muted && appliedAudio.volume > 0, basic_spotter: spotter.enabled };
  playing.current = isPlaying;
  const voicePreviewEpoch = useRef(0);
  const voicePending = spotter.preparing || spotter.settingsBusy || spotter.library?.operation?.state === 'RUNNING';
  const voiceSelectionReady = spotter.voiceSelectionReady === true;
  const voiceConfirmationGeneration = spotter.selectionSync?.generation;
  const previewReady = useRef(false); previewReady.current = voiceSelectionReady && !voicePending;
  // cleanVoiceSettings may allocate on every render; only effective voice values
  // and real application/preparation transitions invalidate an in-flight preview.
  const { spotter: spotterPack, coach: coachPack, race: racePack, strategy: strategyPack } = voiceSelections(spotter.settings);
  const spotterVoice = spotter.settings.voice;
  useButtonRadio(apiBase, Boolean(status?.radio_buttons_enabled), audioOutput, status, localRadio.busy ? 'recording' : phase, setError, recordDelivery, {
    game: activeGame, selectionReady: voiceSelectionReady && !voicePending,
    selectionGeneration: voiceConfirmationGeneration,
    selectionIdentity: JSON.stringify([spotterVoice, spotterPack, coachPack, racePack, strategyPack]),
  });
  useEffect(() => {
    voicePreviewEpoch.current += 1;
  }, [selectedGame, activeGame, spotterVoice, spotterPack, coachPack, racePack, strategyPack, voicePending, voiceSelectionReady, voiceConfirmationGeneration]);
  const lastActiveGame = useRef(activeGame);
  useEffect(() => {
    if (lastActiveGame.current === activeGame) return;
    lastActiveGame.current = activeGame; reportEpoch.current += 1; microphoneEpoch.current += 1;
    state.current.armed = false; setArmed(false); clearTimeout(timeout.current);
    recorder.current?.close(); recorder.current = null;
    const textPending=textCapture.current;textCapture.current=null;
    if (textPending || state.current.phase !== 'sending') { state.current.phase = 'idle'; setPhase('idle'); }
  }, [activeGame]);
  const driving = useRef(null);
  driving.current = spotter.enabled && spotter.view?.radio?.connected ? spotter.view.radio : status?.snapshot;
  const drivingConnected = useRef(true);
  drivingConnected.current = !!(spotter.enabled && spotter.view?.radio?.connected) || status?.connected !== false;
  // Render-owned identities cannot be renewed by a later matching selection
  // after an observed game/run/host or voice-selection ABA transition.
  const reportContext = useRef(null), reportSelection = useRef(null), answerSelection = useRef(null);
  const reportRun = driving.current?.run_id;
  const reportConnected = !!(spotter.enabled && spotter.view?.radio?.connected) || status?.connected === true;
  const wallView = currentFuelView(lastWall, status, activeGame, reportRun, reportConnected, driving.current);
  const liveFuelView = useRef(null);
  liveFuelView.current = wallView;
  const reportContextKey = JSON.stringify([apiBase, activeGame, reportRun, reportConnected, audioOutput.standby]);
  if (reportContext.current?.key !== reportContextKey) reportContext.current = { key: reportContextKey,
    game: activeGame, run: reportRun, connected: reportConnected, host: !audioOutput.standby,
    ready: ['iracing', 'lmu'].includes(activeGame) && reportConnected
      && typeof reportRun === 'string' && reportRun.length > 0 && !audioOutput.standby };
  const reportVoiceSettings = spotter.activeVoiceSettings;
  const reportVoiceReady = spotter.activeVoiceSelectionReady === true;
  const reportVoice = reportVoiceSettings?.voice;
  const { spotter: reportSpotterPack, coach: reportCoachPack, race: reportRacePack, strategy: reportStrategyPack } = voiceSelections(reportVoiceSettings ?? {});
  const reportSelectionKey = JSON.stringify([reportContextKey, reportVoiceReady, voicePending,
    voiceConfirmationGeneration, reportVoice, reportSpotterPack, reportCoachPack, reportRacePack, reportStrategyPack, wallOptions.current.speak, wallOff]);
  if (reportSelection.current?.key !== reportSelectionKey) reportSelection.current = { key: reportSelectionKey,
    identity: JSON.stringify([activeGame, reportRun, reportVoice, reportSpotterPack, reportCoachPack, reportRacePack, reportStrategyPack]),
    ready: reportVoiceReady && !voicePending && Number.isFinite(voiceConfirmationGeneration)
      && typeof reportVoice === 'string' && reportVoice.length > 0 };
  // A fuel answer keeps its own owner, so the pit wall switch cannot end its replay.
  const answerSelectionKey = JSON.stringify([reportContextKey, reportVoiceReady, voicePending, voiceConfirmationGeneration,
    reportVoice, reportSpotterPack, reportCoachPack, reportRacePack, reportStrategyPack, appliedAudio.muted || !(appliedAudio.volume > 0)]);
  if (answerSelection.current?.key !== answerSelectionKey) answerSelection.current = { key: answerSelectionKey };
  const answerContextKey = JSON.stringify([activeGame, driving.current?.run_id ?? null,
    localRadio.engine?.owner ?? null, appliedInput, !!audioOutput.standby]);
  if (answerContext.current?.key !== answerContextKey) {
    invalidateAnswer();
    answerContext.current = { key: answerContextKey, game: activeGame, run: driving.current?.run_id };
  }
  const localCapturing = useRef(false);
  if (localRadio.busy && !localCapturing.current) invalidateAnswer();
  localCapturing.current = Boolean(localRadio.busy);
  useTireVoice(apiBase, activeGame, audioOutput, { busy: phase !== 'idle' || localRadio.busy, recordDelivery,
    postPit: appliedWall.alerts?.race_tire_push !== false, runId: driving.current?.run_id,
    selectionIdentity: JSON.stringify([spotterVoice, spotterPack, coachPack, racePack, strategyPack, voiceConfirmationGeneration]) });
  const slipPlaybackState = useRef(null);
  slipPlaybackState.current = { connected: status?.connected === true, snapshot: status?.snapshot,
    scope: status?.slip_question_scope, packet: status?.slip_question, radio: spotter.enabled ? spotter.view?.radio : null };
  localResult.current = async (response, stillEnabled, timing) => {
    if (!mounted.current) return;
    setNotes(current => [response.note, ...current.filter(n => n.id !== response.note.id)].slice(0, 200));
    saved.current?.(response.note);
    const baseValid = () => mounted.current && stillEnabled() && !standbyRef.current && drivingConnected.current && driving.current?.run_id === response.note.context?.snapshot?.run_id;
    const isSlip = response.note.context?.local_question?.topic === 'slip_recent';
    let slipGuard = null;
    const fuelGuard = response.note.context?.local_question?.playback_check?.fuel_guard;
    const fuelCurrent = () => fuelFrameCurrent(fuelGuard, driving.current, response.note.context?.snapshot?.run_id, liveFuelView.current);
    const valid = () => baseValid() && fuelCurrent() && (!isSlip || slipGuard?.valid() === true);
    const whilePlaying = () => baseValid() && fuelCurrent() && (!isSlip || slipGuard?.whilePlaying() === true);
    const parts = response.audio_parts;
    let startedAt=null,terminal=false,promptOffered=false;
    const promptReady=()=>{
      if(response.dialogue && !promptOffered && whilePlaying()){
        promptOffered=true;timing?.onPromptReady?.();
      }
    };
    const reportPlayback=(event,reason='')=>{
      const now=performance.now();
      if(event==='started' && startedAt===null)startedAt=now;
      if(['completed','failed','cancelled','not_played'].includes(event)){
        if(terminal)return;terminal=true;
      }
      const data={owner:localRadio.engine.owner,capture_id:response.note.id,event,reason,
        ...(timing?{client_response_ms:Math.max(0,Math.round(timing.responseAt-timing.captureEnd))}:{}),
        ...(startedAt!==null && timing?{capture_end_to_start_ms:Math.max(0,Math.round(startedAt-timing.captureEnd)),
          response_to_start_ms:Math.max(0,Math.round(startedAt-timing.responseAt))}:{}),
        ...(startedAt!==null && event!=='started'?{playback_ms:Math.max(0,Math.round(now-startedAt))}:{})};
      localSpeechRequest(apiBase,'/delivery',data).catch(()=>{});
    };
    if (parts?.length && (isSlip || response.command_result || response.note.context?.local_question?.topic === 'race_focus' || response.note.context?.local_question?.playback_check)) {
      try {
        const check = await localSpeechRequest(apiBase, '/readback-check', {
          owner: localRadio.engine.owner, capture_id: response.note.id,
        });
        if (!check.valid) {reportPlayback('cancelled','state_changed');return false;}
        if (isSlip) {
          slipGuard = createSlipQuestionPlayback(check.slip_target, () => slipPlaybackState.current);
          if (!await slipGuard.waitUntilReady(baseValid)) {reportPlayback('cancelled','state_changed');return false;}
        }
      } catch {reportPlayback('not_played','validation_failed');return false;}
    }
    if (!parts?.length) {
      const result=response.note.context?.local_question?.result;
      reportPlayback('not_played',['no_speech','uncertain_audio','recognition_failed','not_connected'].includes(result)
        ?result:response.warning?'no_playable_answer':'text_only');
      return baseValid();
    }
    if (!valid()) {reportPlayback('cancelled','state_changed');return false;}
    const played=await play(parts.length === 1 ? parts[0] : parts, 'audio/mpeg', {
      priority: 4, channel: 'pitwall', valid, whilePlaying, startDeadline: isSlip ? slipGuard.startDeadline : Date.now() + 5000,
      onStatus: (state, reason, playback) => {
        recordDelivery({ ...deliveryEvent(response.note, response.spoken_text), ...(playback ? { playback } : {}) }, state, reason);
        if(state==='started'||state==='completed'||state==='failed')reportPlayback(state,reason);
        else if(state==='interrupted'||state==='expired'||state==='cancelled')reportPlayback('cancelled',reason || state);
        else if(state==='muted'||state==='skipped')reportPlayback('not_played',reason || state);
        if(['completed','failed','muted','skipped'].includes(state))promptReady();
      },
    });
    if(!played && !terminal){
      reportPlayback('not_played','playback_not_started');
      promptReady();
    }
    return whilePlaying();
  };
  const request = useCallback(async (path, body, signal) => {
    const options = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    if (signal) options.signal = signal;
    const response = await fetch(`${apiBase}/api/live-coach${path}`, options);
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '음성 코치 요청을 완료하지 못했습니다.');
    return data;
  }, [apiBase]);
  const changePhase = (value) => { state.current.phase = value; if (mounted.current) setPhase(value); };
  const testOutput = () => {
    const rate = 16000, samples = new Float32Array(rate * .6);
    for (let i = 0; i < samples.length; i += 1) {
      const fade = Math.min(1, i / 400, (samples.length - i - 1) / 400);
      samples[i] = .15 * fade * Math.sin(2 * Math.PI * 440 * i / rate);
    }
    stopSpeaking();   // the driver's own button replaces an answer that is still playing
    play(encodeWav([samples], rate), 'audio/wav', { outputTest: true });
  };
  // Same value as ANSWER_PRIORITY in useAudioOutput (kept here because tests replace that module).
  const ANSWER = 4;
  const speakAnswer = useCallback((audio, note, fuelGuard) => {
    invalidateAnswer();
    const ticket = ++answerTurn.current;
    const context = answerContext.current, run = note.context?.snapshot?.run_id;
    const valid = () => mounted.current && ticket === answerTurn.current && answerContext.current === context
      && !standbyRef.current && (!run || !context.run || context.run === run)
      && (!fuelGuard || (drivingConnected.current && fuelFrameCurrent(fuelGuard, driving.current, run, liveFuelView.current)));
    let resumes = 0, resumeUntil = null, pending = false;
    const off = speechOff.current.answer;
    const startAnswer = () => play(audio, 'audio/mpeg', { priority: ANSWER, valid,
      whilePlaying: () => off === speechOff.current.answer && (!fuelGuard || valid()),
      diagnostics: createRadioAttempt(context.game, ticket),
      channel: note.context?.engineer === 'spotter' ? 'spotter' : 'pitwall', onStatus: (status, reason, playback) => {
      recordDelivery({ ...deliveryEvent(note), ...(playback ? { playback } : {}) }, status, reason);
      // A side-by-side call cut the answer off: say it again from the start once the radio is free.
      if (status !== 'interrupted' || !['preempted', 'nearby_car'].includes(reason) || resumes >= MAX_RESUMES || pending || !valid()) return;
      resumeUntil ??= Date.now() + 20000; pending = true;
      const clear = () => { clearInterval(timer); answerTimers.current.delete(timer); pending = false; };
      const timer = setInterval(() => {
        if (!valid() || state.current.phase !== 'idle' || Date.now() >= resumeUntil) { clear(); return; }
        if (blocked.current?.() || busyAudio.current?.()) return;
        clear(); resumes += 1;
        // A resume is a fresh start; the validity closure also crosses output awaits.
        startAnswer();
      }, 300);
      answerTimers.current.add(timer);
    } });
    return startAnswer();
  }, [play, recordDelivery, deliveryEvent, invalidateAnswer]);
  const submit = useCallback(async (body, isCurrent = () => true, off = speechOff.current.answer) => {
    changePhase('sending');
    try {
      const response = await request('/utterances', { ...body, reply: options.current.mode !== 'memo',
        analysis_mode: options.current.mode === 'ai' ? 'ai' : 'measured', speak: options.current.speak });
      if (!mounted.current || !isCurrent()) return;
      setNotes((current) => [response.note, ...current.filter((note) => note.id !== response.note.id)].slice(0, 200));
      // An answer made of prepared sentences arrives as several clips and plays as one call.
      const answerAudio = response.audio_parts?.length > 1 ? response.audio_parts : response.audio_base64;
      setError(response.warning || '');
      setLastAudio(answerAudio ? { audio: answerAudio, mime: 'audio/mpeg',
        channel: response.note.context?.engineer === 'spotter' ? 'spotter' : 'pitwall',
        owns: 'answer', guard: response.fuel_guard, owner: answerSelection.current, run: response.note.context?.snapshot?.run_id } : null);
      saved.current?.(response.note);
      if (answerAudio && options.current.speak && off === speechOff.current.answer) await speakAnswer(answerAudio, response.note, response.fuel_guard);
    } catch (failure) { if (mounted.current && isCurrent()) setError(errorMessage(failure)); }
    finally { if(isCurrent()){turn.current = null;changePhase('idle');} }
  }, [request, speakAnswer, setNotes]);
  const cloudCapture = useRef(null);
  const captureCloudAudio = useCallback(capture => {
    if(!capture.audio){
      capture.audio=Promise.resolve(capture.microphone.finish());
      capture.audio.catch(()=>{});
    }
    return capture.audio;
  },[]);
  const finish = useCallback(async () => {
    cloudReadyCue.current?.pause();cloudReadyCue.current=null;
    // The driver sent the question now; everything after this may wait on the device or the server.
    if (cloudCapture.current) cloudCapture.current.off ??= speechOff.current.answer;
    if (state.current.phase === 'starting') {
      stopRequested.current = true;
      const pending=cloudCapture.current;
      if(pending?.inputReady)captureCloudAudio(pending);
      else if(pending){
        cloudCapture.current=null;clearTimeout(timeout.current);
        pending.microphone.cancelCapture();changePhase('idle');
      }
      return;
    }
    if (state.current.phase !== 'recording') return;
    clearTimeout(timeout.current);
    const capture = recorder.current, position = turn.current, ticket = microphoneEpoch.current, operation=cloudCapture.current;
    const current = () => mounted.current && ticket === microphoneEpoch.current && state.current.armed && recorder.current === capture && cloudCapture.current===operation;
    changePhase('sending');
    try {
      const encoded = await captureCloudAudio(operation);
      if (!current()) return;
      await submit({ capture_id: position?.capture_id, audio_base64: encoded },current,operation.off);
    } catch (failure) { if (current()) setError(errorMessage(failure)); }
    finally { if (cloudCapture.current===operation) {cloudCapture.current=null;if(mounted.current)changePhase('idle');} }
  }, [submit,captureCloudAudio]);
  const start = useCallback(async (serial) => {
    if (!state.current.armed || state.current.phase !== 'idle' || localRadioRef.current.busy) return;
    invalidateAnswer();
    reportEpoch.current += 1;
    textCapture.current=null;
    stopSpeaking(); setError(''); stopRequested.current = false; changePhase('starting');
    const microphone = recorder.current, ticket = microphoneEpoch.current;
    const operation={microphone};cloudCapture.current=operation;
    const current=()=>mounted.current && state.current.armed && ticket===microphoneEpoch.current
      && recorder.current===microphone && cloudCapture.current===operation;
    timeout.current=setTimeout(()=>{
      if(!current())return;
      if(state.current.phase==='starting'){
        cloudReadyCue.current?.pause();cloudReadyCue.current=null;
        cloudCapture.current=null;microphone.cancelCapture();
        setError('질문 위치 준비가 지연되어 녹음을 취소했습니다. 다시 시도하세요.');changePhase('idle');
      }else finish();
    },44000);
    try {
      // Freeze position at the configured shortcut edge, independently of STT delay.
      const [capture] = await Promise.all([
        request(`/captures${serial ? `?hotkey_serial=${serial}` : ''}`, {}),
        microphone.start().then(()=>{
          if(!current())return;
          operation.inputReady=true;
          const valid=()=>current() && !stopRequested.current && ['starting','recording'].includes(state.current.phase);
          if(valid())cloudReadyCue.current=microphoneReady(valid);
        }),
      ]);
      if (!current()) return;
      turn.current = capture;
      changePhase('recording');
      if (stopRequested.current) await finish();
    } catch (failure) {
      if (current()) { clearTimeout(timeout.current);cloudReadyCue.current?.pause();cloudReadyCue.current=null;cloudCapture.current=null;microphone.cancelCapture();setError(errorMessage(failure));changePhase('idle'); }
    }
  }, [request, finish, stopSpeaking, microphoneReady, invalidateAnswer]);
  const startRef = useRef(start), finishRef = useRef(finish);
  startRef.current = start; finishRef.current = finish;
  const cloudShortcut = useSpeechShortcut(apiBase, 'cloud', armed && !audioOutput.standby,
    () => startRef.current(), () => finishRef.current(), setError);

  useEffect(() => {
    mounted.current = true;
    const currentState = state.current;
    return () => { mounted.current = false; invalidateAnswer(); microphoneEpoch.current += 1; currentState.armed = false; clearTimeout(timeout.current);cloudReadyCue.current?.pause(); recorder.current?.close(); stopSpeaking(); };
  }, [stopSpeaking, invalidateAnswer]);
  useEffect(() => { if (visible || armed) refreshOutputs(); }, [visible, armed, refreshOutputs]);
  useEffect(() => {
    if (visible) refreshNotes().catch(() => {});
  }, [visible, refreshNotes]);
  useEffect(() => {
    if (!visible && !wallEnabled) return undefined;
    let stopped = false, running = false, lastPoll = 0, lastContext, lastSelection;
    let cancelRequest;
    const reportRequest = async (path, body, limit = 15000) => {
      const controller = new AbortController();
      let timer;
      const deadline = new Promise((_, reject) => {
        cancelRequest = () => {
          reject(new Error('자동 보고 응답이 지연되어 다음 보고를 확인합니다.'));
          controller.abort();
        };
        timer = setTimeout(cancelRequest, limit);
      });
      try { return await Promise.race([request(path, body, controller.signal), deadline]); }
      finally { clearTimeout(timer); cancelRequest = null; }
    };
    const poll = async () => {
      const changedOwner = lastContext !== reportContext.current || lastSelection !== reportSelection.current;
      if (running || (!changedOwner && Date.now() - lastPoll < 1800) || state.current.phase !== 'idle' || localRadioRef.current.busy || playing.current || isPriorityBlocked?.()) return;
      if (standbyRef.current) return;   // the speaking tab takes the reports
      running = true;
      lastPoll = Date.now();
      const epoch = reportEpoch.current;
      const context = reportContext.current, selection = reportSelection.current;
      lastContext = context; lastSelection = selection;
      const issuedOptions = { ...wallOptions.current };
      let audible = issuedOptions.speak;
      const sameOperation = () => !stopped && mounted.current && epoch === reportEpoch.current && context === reportContext.current;
      const owns = (audio = audible) => sameOperation() && context.ready
        && (!audio || (selection === reportSelection.current && selection.ready));
      try {
        const recovered = recoveryGeneration.current?.() || 0;
        const deferred = [...reportFailures.current.values()].filter(item => issuedOptions.speak && item.owner === selection.identity
          && (Date.now() < item.next || (item.count >= 3 && (item.count >= 4 || recovered <= item.recovery))));
        const response = await reportRequest('/reports', { ...issuedOptions,
          deferred_report_ids: deferred.map(item => String(item.id)) });
        if (!sameOperation()) return;
        if (!response.report) {
          if (context.connected && context.host && ['iracing', 'lmu'].includes(context.game)) setWallView(response.pit_wall);
          return;
        }
        const { note, warning } = response.report;
        const noteId = note.id;
        const audio = response.report.audio_parts?.length > 1 ? response.report.audio_parts : response.report.audio_base64;
        // The backend offers an unacknowledged report again. One first offered before the switch went off stays text.
        const spokenKey = `${note.context?.snapshot?.run_id}:${noteId}`, off = speechOff.current.wall;
        if (!reportSpeech.current.has(spokenKey)) reportSpeech.current.set(spokenKey, off);
        if (reportSpeech.current.size > 256) reportSpeech.current.delete(reportSpeech.current.keys().next().value);
        audible = Boolean(audio && issuedOptions.speak && reportSpeech.current.get(spokenKey) === off);
        const playingAudio = audible;
        const event = deliveryEvent(note, playingAudio ? response.report.spoken_text : undefined);
        const reportRun = note.context?.snapshot?.run_id;
        const reportCurrent = () => owns() && reportRun === context.run;
        const fuelGuard = response.report.fuel_guard;
        const fuelCurrent = () => fuelFrameCurrent(fuelGuard, driving.current, reportRun, liveFuelView.current);
        if (!reportCurrent()) return;
        setWallView(response.pit_wall);
        if (state.current.phase !== 'idle' || localRadioRef.current.busy || playing.current || isPriorityBlocked?.()) return;
        const attemptKey = `${context.game}:${reportRun}:${noteId}`;
        // A prepared report can be rendered with a different spoken string on a
        // later poll while it remains the same backend note. Resume ownership
        // must follow that note and run, otherwise each text variant starts a
        // fresh budget and an interrupted call can loop indefinitely.
        const resumeKey = attemptKey;
        const previousFailure = reportFailures.current.get(attemptKey);
        if (playingAudio && previousFailure?.owner === selection.identity && (Date.now() < previousFailure.next
          || (previousFailure.count >= 3 && (previousFailure.count >= 4 || recovered <= previousFailure.recovery)))) return;
        const failedAttempt = () => {
          if (!reportCurrent()) return;
          const previous = reportFailures.current.get(attemptKey);
          const count = Math.min(4, (previous?.owner === selection.identity ? previous.count : 0) + 1);
          reportFailures.current.set(attemptKey, { id: noteId, count, owner: selection.identity,
            recovery: recoveryGeneration.current?.() || 0, next: Date.now() + Math.min(30000, 5000 * 2 ** (count - 1)) });
          if (count >= 3) setError('자동 보고 음성 재생이 반복 실패해 이 보고서의 자동 재시도를 멈췄습니다. 내용은 대화 기록에서 확인하고 “테스트 소리”로 출력을 확인하세요.');
          if (reportFailures.current.size > 32) reportFailures.current.delete(reportFailures.current.keys().next().value);
        };
        const reportAllowed = () => voiceEventAllowed({ key: note.context?.report_key || '',
          alert_categories: response.report.alert_categories }, {}, wallOptions.current.alerts);
        if (!reportAllowed()) return;
        setNotes((current) => [note, ...current.filter((n) => n.id !== note.id)].slice(0, 200));
        if (warning) setError(warning);
        saved.current?.(note);
        const mime = response.report.audio_mime || 'audio/mpeg';
        const notice = response.report.class_notice;
        if (playingAudio) {
          if (classApproaches.heard(reportRun, notice)) return;
          let startDeadline;
          if (fuelGuard) {
            if (!fuelCurrent()) return;
            const startedAt = Date.now();
            const check = await reportRequest(`/reports/${encodeURIComponent(noteId)}/fuel-current`, {}, 1000);
            if (!check.current || check.run_id !== reportRun || check.note_id !== noteId
              || Date.now() - startedAt > 1000 || !reportCurrent() || !reportAllowed() || !fuelCurrent()
              || state.current.phase !== 'idle' || localRadioRef.current.busy || playing.current || isPriorityBlocked?.()) return;
            startDeadline = startedAt + 1500;
          }
          setLastAudio({ audio, mime, channel:'pitwall', owns:'wall', guard:fuelGuard, owner:selection, run:reportRun });
          const urgent = response.report.priority >= 3;
          const workloadValid = () => {
            if (!reportCurrent()) return false;
            const current = driving.current;
            if (!current) return true;
            if (wallOptions.current.hold_enabled === false) return true;
            if (!informationFits(current, response.report.speech_required_s, response.report.brief === true)) return false;
            if (current.quiet != null) return response.report.brief ? (current.brief_quiet ?? current.quiet) : current.quiet;
            return current.on_pit_road === true || (current.speed_mps != null && current.speed_mps < 2)
              || (current.brake != null && current.brake < .05 && current.steering_rad != null
                && (Math.abs(current.steering_rad) < .12 || (response.report.brief && current.throttle >= .9 && Math.abs(current.steering_rad) < .30)));
          };
          let finish, terminal;
          const finished = new Promise((resolve) => { finish = resolve; });
          const started = await play(audio, mime, {
            diagnostics: createRadioAttempt(context.game, epoch),
            confirmAudible: Boolean(notice || fuelGuard), startDeadline,
            priority: urgent ? 3 : 0, routineReport: !urgent,
            valid: () => reportCurrent() && reportAllowed() && fuelCurrent() && fuelNumberCanStart(fuelGuard, driving.current)
              && !classApproaches.heard(reportRun, notice) && (urgent ? reportCurrent() : workloadValid()),
            canStartPart: fuelGuard ? () => fuelCurrent() && fuelNumberCanStart(fuelGuard, driving.current) : undefined,
            whilePlaying: () => reportCurrent() && reportAllowed() && fuelCurrent(),
            workloadValid: urgent ? undefined : workloadValid,
            onStatus: (status, reason, playback) => {
              if (status === 'completed' && reportCurrent()) classApproaches.remember(reportRun, notice);
              recordDelivery({ ...event, ...(playback ? { playback } : {}) }, status, reason);
              if (status !== 'started') { terminal = { status, reason }; finish(terminal); }
            },
          });
          if (!started) { if (terminal?.status === 'failed') failedAttempt(); return; }
          // The report counts as delivered when it was heard to the end. One that was cut off stays
          // undelivered, so the next poll offers it again if it is still true.
          let timeout;
          const outcome = await Promise.race([finished, new Promise((resolve) => {
            timeout = setTimeout(() => resolve({ status: 'failed', reason: 'completion_timeout' }), 30000);
          })]);
          clearTimeout(timeout);
          if (!reportCurrent()) return;
          if (outcome.status === 'failed') { failedAttempt(); return; }
          const previousResume = reportResumes.current.get(resumeKey);
          const resumes = previousResume?.owner === selection.identity ? previousResume.count : 0;
          if (outcome.status === 'interrupted' && RESUMABLE.includes(outcome.reason)) {
            if (resumes < MAX_RESUMES) {
              reportResumes.current.set(resumeKey, { owner: selection.identity, count: resumes + 1 });
              if (reportResumes.current.size > 32) reportResumes.current.delete(reportResumes.current.keys().next().value);
            } else failedAttempt();
            return;
          }
          if (outcome.status !== 'completed') return;
          reportResumes.current.delete(resumeKey);
          reportFailures.current.delete(attemptKey);
        } else recordDelivery(event, 'muted', 'text_only');
        if (!reportCurrent()) return;
        // An ACK may already have committed. Resume polling without resending it here.
        const delivered = await reportRequest(`/reports/${noteId}/ack`, { audio_completed: playingAudio });
        if (reportCurrent() && delivered.note && String(delivered.note.id) === String(noteId)
          && (!delivered.note.context?.snapshot?.run_id || delivered.note.context.snapshot.run_id === reportRun))
          setNotes((current) => current.map((n) => n.id === noteId ? delivered.note : n));
      } catch (failure) { if (owns() && wallOptions.current.level !== 'off') setError(errorMessage(failure)); }
      finally {
        running = false;
        // A confirmed new owner gets a fresh request, never the old response.
        // Keep the current-owner polling/backoff rules for steady retries.
        if (!stopped && mounted.current && epoch === reportEpoch.current && issuedOptions.speak && wallOptions.current.speak
          && reportContext.current.ready && reportSelection.current.ready
          && (context !== reportContext.current || selection !== reportSelection.current)) poll();
      }
    };
    reportPoll.current = poll;
    poll(); const timer = setInterval(poll, 2000);
    return () => { stopped = true; cancelRequest?.(); reportPoll.current = null; clearInterval(timer); };
  }, [visible, wallEnabled, activeGame, request, play, isPriorityBlocked, recordDelivery, deliveryEvent, classApproaches, setNotes]);
  useEffect(() => { reportPoll.current?.(); }, [reportContextKey, reportSelectionKey]);
  useCoachEvents(apiBase, armed || wallEnabled, reportPoll, setSocketReady);

  const prepare = async () => {
    textCapture.current=null;
    const microphoneTicket = ++microphoneEpoch.current;
    setError('');
    if (armed) {
      state.current.armed = false; setArmed(false); clearTimeout(timeout.current);
      recorder.current?.close(); recorder.current = null;
      if (state.current.phase !== 'sending') changePhase('idle');
      stopSpeaking(); return;
    }
    changePhase('arming');
    try {
      const capture = new VoiceRecorder(); recorder.current = capture;
      const opened = await capture.open(appliedInput);
      if (!mounted.current || microphoneTicket !== microphoneEpoch.current || recorder.current !== capture) { capture.close(); return; }
      setOpenedMicrophone(opened || null);
      state.current.armed = true; setArmed(true); changePhase('idle');
    } catch (failure) { if (microphoneTicket === microphoneEpoch.current && mounted.current) { setError(errorMessage(failure)); recorder.current?.close(); recorder.current = null; changePhase('idle'); } }
  };
  const submitText = async () => {
    if (!text.trim() || state.current.phase !== 'idle') return;
    invalidateAnswer();
    reportEpoch.current += 1; stopSpeaking();
    setError('');
    const value = text, off = speechOff.current.answer;
    const operation={},ticket=microphoneEpoch.current;textCapture.current=operation;
    const current=()=>mounted.current && textCapture.current===operation && ticket===microphoneEpoch.current;
    changePhase('starting');
    try {
      const capture = await request('/captures', {});
      if(!current())return;
      setText('');await submit({ capture_id: capture.capture_id, text: value },current,off);
    }catch (failure) { if(current())setError(errorMessage(failure)); }
    finally { if(textCapture.current===operation){textCapture.current=null;if(mounted.current)changePhase('idle');} }
  };
  const changeWallPreferences = (patch) => {
    if (selectedGame === activeGame) reportEpoch.current += 1;
    setWallPreferences(current => ({ ...current, ...patch }));
  };
  const changeSpeak = (value) => {
    setSpeak(value);
    if (!value) { speechOff.current.answer += 1; invalidateAnswer(); }
  };
  const changeWallSpeak = (value) => {
    setWallSpeak(value);
    if (!value) { speechOff.current.wall += 1; setWallOff(speechOff.current.wall); }
  };
  const toggleWall = () => { reportEpoch.current += 1; setWallEnabled((current) => !current); stopSpeaking(); };
  const changeInputDevice = (value) => {
    // Editing another game must not close the active game's stream.
    if (selectedGame !== activeGame) { setInputDevice(value === 'default' ? '' : value); return; }
    if (state.current.phase === 'sending') return;
    textCapture.current=null;
    microphoneEpoch.current += 1;
    state.current.armed = false; setArmed(false); clearTimeout(timeout.current);
    recorder.current?.close(); recorder.current = null; changePhase('idle');
    setInputDevice(value === 'default' ? '' : value);
  };
  const testVoice = async (role) => {
    if (state.current.phase !== 'idle' || selectedGame !== activeGame || !previewReady.current) return;
    const epoch = voicePreviewEpoch.current;
    const current = () => mounted.current && previewReady.current && epoch === voicePreviewEpoch.current;
    reportEpoch.current += 1; stopSpeaking(); setError(''); changePhase('sending');
    try {
      const response = await request(`/voices/${role}/test`, {});
      if (current()) { setLastAudio({ audio:response.audio_base64, mime:'audio/mpeg', channel:'pitwall' }); await play(response.audio_base64, 'audio/mpeg', { valid: current }); }
    } catch (failure) { if (current()) setError(errorMessage(failure)); }
    finally { changePhase('idle'); }
  };
  const snapshot = status?.snapshot || {}, speech = status?.speech || {};
  const active = phase === 'recording' || phase === 'starting';
  // A manual replay keeps the original run, settings and expiry. A saved
  // desktop callback must not stop the radio after losing that ownership.
  replayOwner.current = lastAudio;
  const replayCurrent = () => mounted.current && lastAudio === replayOwner.current &&
    (!lastAudio?.guard || (lastAudio.owner === (lastAudio.owns === 'answer' ? answerSelection : reportSelection).current && drivingConnected.current &&
      fuelFrameCurrent(lastAudio.guard, driving.current, lastAudio.run, liveFuelView.current)));
  const replayStart = () => replayCurrent() && fuelNumberCanStart(lastAudio?.guard, driving.current);
  const replay = lastAudio?.audio && replayStart() ? () => {
    if (!replayStart()) return;
    stopSpeaking();
    const off = speechOff.current[lastAudio.owns], on = () => off === speechOff.current[lastAudio.owns];
    play(lastAudio.audio, lastAudio.mime, { channel:lastAudio.channel, valid:() => on() && replayStart(),
      whilePlaying:() => on() && (!lastAudio.guard || replayCurrent()),
      ...(lastAudio.guard ? { canStartPart:replayStart } : {}) });
  } : null;
  // The desktop surface reuses this host so audio priorities and expiry have one owner.
  if (typeof children === 'function') return children({ apiBase, status, notes, armed, phase, mode, speak, wallSpeak, error, socketReady,
    localRadio, cloudShortcut, autoResumeMessage,
    inputDevice, activeMicrophone: armed ? openedMicrophone : null, changeInputDevice, audioOutput, spotter, wallEnabled, wallPreferences, wallView,
    prepare, start: () => start(), finish, setMode, setSpeak: changeSpeak, setWallSpeak: changeWallSpeak,
    toggleWall, changeWallPreferences, testVoice, testOutput, stopSpeaking,
    refreshNotes,
    replay });
  return <section id="live-coach" hidden={!visible} aria-label="실시간 음성 코치" className="flex flex-col gap-5">
    <SpotterPanel voiceLocked={wallEnabled} apiBase={apiBase} spotter={spotter} muted={muted} volume={volume} audioError={outputMessage} />
    <PitWall spotter={spotter} speak={wallSpeak} onSpeakChange={changeWallSpeak} textOnly={!wallOptions.current.speak} enabled={wallEnabled} onToggle={toggleWall} preferences={wallPreferences} onChange={changeWallPreferences} view={wallView} engineers={status?.engineers} onTestVoice={testVoice} busy={phase !== 'idle'} speaking={isPlaying} standby={audioOutput.standby} />
    {visible && <Card asChild><section aria-label="엔지니어 음성 준비" className="coach-panel"><CardContent className="p-0"><RadioAudioPrepare apiBase={apiBase} /></CardContent></section></Card>}
    <CornerCoach coach={status?.corner_coach} controls={status?.controls} connected={!!status?.connected} />
    <DrivingLearning learning={status?.driving_learning} connected={!!status?.connected} />
    <RadioDiagnostics apiBase={apiBase} />
    <LocalSpeechDialog apiBase={apiBase} radio={localRadio} notes={notes} />
    <SpeechShortcutField apiBase={apiBase} shortcut={cloudShortcut} disabled={armed || phase !== 'idle'} label="Google 질문 단축키" />
    <Card asChild><section aria-label="주행 중 대화와 코너 메모" className="coach-panel">
      <LiveHeader title="주행 중 대화와 코너 메모" topic="voiceCoach" icon={Radio} description="질문과 코너 느낌을 말한 순간의 주행 위치와 함께 기록합니다." />
      <CardContent className="p-0">
      <div className="grid gap-3 sm:grid-cols-3">
        <LiveMetric label="실시간 차량 연결" value={status?.connected ? '차량 연결됨' : '차량 연결 대기'} note={status?.message || '연결 상태 확인 중'} />
        <LiveMetric label="한국어 음성 인식" value={speech.recognition_state === 'SUCCESS' ? '연결 확인됨' : speech.recognition_state === 'FAILED' ? '연결 확인 필요' : speech.enabled && speech.recognition_installed ? '패키지 준비됨' : '설치 또는 연결 필요'} note="Chirp 3 · 한국어 · 전문 용어 힌트" />
        <LiveMetric label="주행 위치" value={status?.connected ? `랩 ${snapshot.lap_number ?? '--'} · ${positionText(snapshot.distance_pct)}` : '위치 미확인'} note={status?.connected ? `${status.identity?.car_name || ''} · ${snapshot.speed_mps != null ? Math.round(snapshot.speed_mps * 3.6) : '--'}km/h` : '주행 후 직접 연결할 수 있습니다.'} />
      </div>
      <div className="mt-5 flex flex-wrap items-center gap-3">
        <Button variant="default" type="button" onClick={prepare} disabled={phase === 'sending' || phase === 'arming'} className="coach-primary-action flex items-center gap-2 px-4 py-3">{armed ? <MicOff size={17} /> : <Mic size={17} />}{armed ? '마이크 끄기' : phase === 'arming' ? '마이크 연결 중' : '마이크 준비'}</Button>
        <Button type="button" data-help="voicePtt" disabled={!armed || phase === 'sending'} onClick={() => active ? finish() : start()} variant={active ? 'destructive' : 'outline'}>{active ? <Square size={16} /> : <Mic size={16} />}{active ? '녹음 완료 · 전송' : '녹음 시작'}</Button>
        <p role="status" className="text-sm text-foreground">{phase === 'sending' ? '인식·저장·답변 중…' : active ? '듣고 있습니다 · 최대 45초' : armed ? socketReady ? '설정한 단축키를 누른 채 말하고 놓으세요.' : '화면 녹음 버튼 사용 가능' : '먼저 마이크를 준비하세요.'}</p>
      </div>
      <p className="mt-3 text-xs leading-relaxed text-muted-foreground">Google 질문 단축키에 키보드 조합이나 휠 버튼을 연결할 수 있습니다. 앱 페이지는 열어두세요. 음성 인식과 합성은 요청할 때 Google Cloud 사용료가 발생합니다.</p>
      <p className="mt-2 text-xs leading-relaxed text-primary">기본은 측정값 답변입니다. 원리나 가능한 이유를 더 알고 싶을 때 AI 원인 분석을 선택하세요. AI 분석 모드에서만 생성형 AI 토큰을 사용하며, 측정값으로 답할 수 있는 질문은 계산으로 처리합니다.</p>
      <div className="mt-4 flex flex-wrap items-center gap-4">
        <ToggleGroup type="multiple" variant="outline" value={[mode]} onValueChange={values => setMode(values.find(key => key !== mode) || mode)} disabled={phase !== 'idle'} aria-label="질문 답변 방식" className="flex flex-wrap justify-start gap-2">{[['measured', '측정값 답변'], ['ai', 'AI 원인 분석'], ['memo', '메모만 기록']].map(([key, label]) => <ToggleGroupItem key={key} value={key} className="min-h-11 px-3">{label}</ToggleGroupItem>)}</ToggleGroup>
        <label className="flex items-center gap-2 text-sm text-foreground"><input type="checkbox" checked={speak} onChange={(event) => changeSpeak(event.target.checked)} />Google 질문 답변을 음성으로 듣기</label>
        <Button variant="outline" type="button" onClick={stopSpeaking} className="flex items-center gap-1  border  px-3 py-2 text-sm "><VolumeX size={15} />답변 중단</Button>
        {replay && <Button variant="outline" type="button" onClick={replay} className="flex items-center gap-1 text-sm "><Volume2 size={15} />답변 다시 듣기</Button>}
      </div>
      <div className="mt-5 rounded-lg border bg-muted/30 p-5">
        <label htmlFor="voice-output" className="flex items-center gap-2 text-sm font-semibold text-success"><Volume2 size={17} />오디오 출력장치<HelpHint topic="voiceOutput" /></label>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <NativeSelect id="voice-output" value={outputSupported ? outputId : ''} onChange={(event) => changeOutput(event.target.value)} disabled={!outputSupported} aria-describedby="voice-output-help" className="min-h-[44px] min-w-0 w-full sm:w-auto sm:max-w-md sm:flex-1">
            <option value="">Windows 기본 장치</option>
            {outputSupported && outputId && !outputDevices.some((device) => device.deviceId === outputId) && <option value={outputId}>저장된 장치 · 연결 및 권한 확인 필요</option>}
            {outputDevices.map((device, index) => <option key={device.deviceId} value={device.deviceId}>{device.label || `출력장치 ${index + 1}`}</option>)}
          </NativeSelect>
          <Button variant="outline" type="button" onClick={() => refreshOutputs({ ask: true })} disabled={!outputSupported} className="min-h-[44px]  border  px-3 py-2 text-sm  disabled:opacity-50">목록 갱신</Button>
          <Button variant="outline" type="button" onClick={testOutput} disabled={active || phase === 'arming' || phase === 'sending'} className="flex min-h-[44px] items-center gap-2  border  px-3 py-2 text-sm  disabled:opacity-50"><Volume2 size={15} />테스트 소리</Button>
        </div>
        <p id="voice-output-help" className="mt-2 text-xs leading-relaxed text-muted-foreground">{outputSupported ? '자동 답변과 다시 듣기에 적용하며 선택은 이 브라우저에 저장합니다. 장치가 안 보이면 “목록 갱신”을 누르세요. 브라우저가 마이크 허용을 물으면 허용해 주세요(장치 목록을 읽는 데만 쓰고 바로 끕니다). 장치를 바꾸면 재생 중인 답변이 중단됩니다.' : '이 브라우저는 출력장치 선택을 지원하지 않아 Windows 기본 장치로 재생합니다. 최신 Chrome 또는 Edge에서 선택할 수 있습니다.'}</p>
        <div className="mt-4 border-t border-success/20 pt-4">
          <div className="flex items-center justify-between gap-3"><label htmlFor="voice-volume" className="flex items-center gap-2 text-sm font-semibold text-success">답변 볼륨<HelpHint topic="voiceVolume" /></label><output htmlFor="voice-volume" className="min-w-[60px] text-right font-mono text-sm text-success">{muted ? '음소거' : `${Math.round(volume * 100)}%`}</output></div>
          <div className="mt-2 flex items-center gap-3">
            <VoiceVolumeSlider id="voice-volume" value={Math.round(volume * 100)} onChange={value => changeVolume(value / 100)} aria-valuetext={`${Math.round(volume * 100)}%${muted ? ' · 음소거' : ''}`} aria-describedby="voice-volume-help" className="h-11 min-w-0 flex-1" />
            <Button variant="outline" type="button" onClick={toggleMute} aria-pressed={muted} className={`flex min-h-[44px] shrink-0 items-center gap-2  border px-3 py-2 text-sm ${muted ? '  ' : ' '}`}>{muted ? <VolumeX size={15} /> : <Volume2 size={15} />}{muted ? '음소거 해제' : '음소거'}</Button>
          </div>
          <p id="voice-volume-help" className="mt-1 text-xs leading-relaxed text-muted-foreground">0~130%로 조절하며 빨간 구간은 100% 초과 증폭입니다. 소리가 찌그러지면 낮추세요. 재생 중에도 바로 적용하며 볼륨과 음소거 상태를 저장합니다. 슬라이더를 움직이면 음소거가 해제됩니다. 마이크 입력과 게임 볼륨은 별도로 조절하세요.</p>
        </div>
        <div className="mt-4 border-t border-success/20 pt-4">
          {[[spotterRate, changeSpotterRate, 'spotter', '스포터 속도'], [pitwallRate, changePitwallRate, 'pitwall', '피트월 속도'], [rate, changeRate, 'multiple', '여러 문장 속도']].map(([value, change, id, label]) => <div key={id} className="mt-2">
            <div className="flex items-center justify-between gap-3"><label htmlFor={`voice-rate-${id}`} className="text-sm font-semibold text-success">{label}</label><output htmlFor={`voice-rate-${id}`} className="min-w-[60px] text-right font-mono text-sm text-success">{(value ?? (id === 'multiple' ? MULTIPART_DEFAULT_RATE : DEFAULT_RATE)).toFixed(2)}배</output></div>
            <input id={`voice-rate-${id}`} type="range" min={RATE_MIN} max={RATE_MAX} step="0.05" value={value ?? (id === 'multiple' ? MULTIPART_DEFAULT_RATE : DEFAULT_RATE)} onChange={event => change?.(Number(event.target.value))} aria-valuetext={`${(value ?? (id === 'multiple' ? MULTIPART_DEFAULT_RATE : DEFAULT_RATE)).toFixed(2)}배`} aria-describedby="voice-rate-help" className="mt-2 h-11 w-full cursor-pointer accent-emerald-400" />
          </div>)}
          <p id="voice-rate-help" className="mt-1 text-xs leading-relaxed text-muted-foreground">각각 1.0~1.4배입니다. 기본은 스포터·피트월 1.15배, 여러 문장 1.30배입니다. 여러 문장 안내는 담당 속도와 곱하지 않고 ‘여러 문장 속도’만 적용합니다. 포메이션 브리핑은 1.15배 고정입니다. 음높이를 유지하며 다음 안내부터 적용됩니다.</p>
        </div>
        {effect && <div className="mt-4 border-t border-success/20 pt-4" aria-label="무전 효과">
          <div className="flex flex-wrap items-center gap-3">
            <label htmlFor="radio-effect" className="text-sm font-semibold text-success">무전 효과</label>
            <NativeSelect id="radio-effect" value={effect.level} onChange={(event) => changeEffect({ level: event.target.value })} className="min-h-[44px] w-auto">
              {EFFECT_LEVELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </NativeSelect>
            <label className="flex items-center gap-2 text-sm text-foreground"><input type="checkbox" checked={effect.squelch} disabled={effect.level === 'off'} onChange={(event) => changeEffect({ squelch: event.target.checked })} />시작·끝 무전 잡음(칙)</label>
            <label className="flex items-center gap-2 text-sm text-foreground"><input type="checkbox" checked={effect.hiss} disabled={effect.level === 'off'} onChange={(event) => changeEffect({ hiss: event.target.checked })} />말하는 동안 바탕 잡음</label>
            <div className="flex items-center gap-3 sm:ml-4 sm:border-l sm:border-border sm:pl-6">
              <label htmlFor="radio-pops" className="text-sm text-foreground">팝노이즈</label>
              <NativeSelect id="radio-pops" value={effect.pops} disabled={effect.level === 'off'} onChange={(event) => changeEffect({ pops: event.target.value })} className="min-h-[44px] w-auto">
                {POP_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </NativeSelect>
            </div>
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="flex items-center gap-3 text-sm text-foreground">음성 크기
              <input type="range" min="20" max="150" step="5" value={effect.voice} disabled={effect.level === 'off'} onChange={(event) => changeEffect({ voice: Number(event.target.value) })} aria-valuetext={`${effect.voice}%`} className="h-11 min-w-0 flex-1" />
              <output className="min-w-[48px] text-right font-mono text-sm">{effect.voice}%</output></label>
            <label className="flex items-center gap-3 text-sm text-foreground">잡음 크기
              <input type="range" min="0" max="400" step="10" value={effect.noise} disabled={effect.level === 'off'} onChange={(event) => changeEffect({ noise: Number(event.target.value) })} aria-valuetext={`${effect.noise}%`} className="h-11 min-w-0 flex-1" />
              <output className="min-w-[48px] text-right font-mono text-sm">{effect.noise}%</output></label>
          </div>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">스포터와 엔지니어의 모든 음성에 무전기 느낌의 필터를 겁니다. 음성 파일은 그대로이고 다음 안내부터 적용됩니다. “테스트 소리”로 들어 보세요. 세기가 강하면 숫자가 덜 또렷할 수 있습니다.</p>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">팝노이즈: 마이크에 입을 바짝 대고 말할 때 ㅂ·ㅍ 소리에서 숨이 마이크에 부딪혀 “퍽” 하고 목소리가 잠깐 깨지는 소리입니다. 실제 무전처럼 들리게 넣었습니다. 켜 두면 무전이 저음을 조금 더 살립니다.</p>
        </div>}
        {outputMessage && <p role="status" className="mt-3 text-sm text-warning">{outputMessage}</p>}
      </div>
      <div className="mt-5 border-t border-border pt-4"><label htmlFor="voice-text" className="mb-2 block text-sm font-semibold text-foreground">텍스트로 질문하거나 느낌 남기기</label><div className="flex flex-wrap gap-2"><Input id="voice-text" value={text} onChange={(event) => setText(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter' && !event.nativeEvent.isComposing) submitText(); }} maxLength={2000} placeholder="예: 방금 코너에서 앞이 밀려서 어려웠어" className="min-w-0 flex-1  border   px-3 py-3 text-sm" /><Button variant="default" type="button" onClick={submitText} disabled={!text.trim() || phase !== 'idle'} className="coach-primary-action px-4 py-3 text-sm">기록 보내기</Button></div></div>
      {error && <p role="alert" className="mt-4 rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm text-warning">{error}</p>}
      <details className="mt-4 rounded-lg border border-border p-3 text-sm"><summary className="text-foreground">처음 연결하기 · 인식이 잘 안 될 때</summary><div className="mt-3 flex flex-col gap-2 leading-relaxed text-muted-foreground"><p>패키지는 음성코치_설치.bat로 설치합니다. 기존 Vertex AI와 같은 GCP 프로젝트에서 Cloud Speech-to-Text API와 Cloud Text-to-Speech API를 활성화하고, 서비스 계정의 Speech 사용 권한을 확인하세요.</p><p>헤드셋 마이크로 한 문장씩 말하세요. 마이크 준비는 사용자가 켤 때만 이루어집니다. 녹음 원본은 DB에 저장하지 않으며, 녹음한 구간만 인식 서비스로 전송합니다.</p><p>인식된 문장이 틀리면 주행 후 대화 기록에서 수정할 수 있습니다. 차량 연결이 끊기면 위치를 추정하지 않고 직접 연결 대기로 남깁니다.</p></div></details>
      </CardContent></section></Card>
    <Card asChild><section aria-label="최근 대화 기록" className="coach-panel"><LiveHeader title="최근 대화 기록" description="최신 5개 대화를 표시합니다. 주행 후 같은 랩과 코너의 분석 결과에 연결됩니다." action={<Badge variant="secondary">{Math.min(notes.length, 5)}개</Badge>} /><CardContent className="p-0">
      {notes.length ? notes.slice(0, 5).map(note => <article key={note.id} className="coach-live-note"><NoteText note={note} /></article>) : <p className="py-4 text-sm text-muted-foreground">아직 대화 기록이 없습니다. 마이크 또는 텍스트로 첫 메모를 남겨보세요.</p>}
    </CardContent></section></Card>
  </section>;
}

export function VoiceReview({ review, filename, laps = [], corners = [], apiBase, onRefresh, onNavigate, onOpenCorner }) {
  const [editing, setEditing] = useState(null), [text, setText] = useState(''), [lap, setLap] = useState(''), [corner, setCorner] = useState('');
  const [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const notes = review?.notes || [], pending = review?.pending || [];
  const open = (note) => { setEditing(note.id); setText(note.text); setLap(String(note.lap_number || laps[0]?.lap_number || '')); setCorner(''); setError(''); };
  const save = async () => {
    setBusy(true); setError('');
    try {
      const selected = corners.find((item) => item.id === corner);
      const payload = { text };
      if (selected) { payload.filename = filename; payload.lap_number = Number(lap); payload.distance_pct = selected.apex_pct; }
      const response = await fetch(`${apiBase}/api/live-coach/notes/${editing}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '기록 수정 실패');
      setEditing(null); await onRefresh();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };
  const editor = (note) => editing === note.id && <div className="mt-3 rounded-xl border border-accent/30 bg-accent/10 p-3">
    <label className="block text-xs text-foreground">인식된 문장 수정<Textarea aria-label="대화 내용 수정" value={text} onChange={(event) => setText(event.target.value)} maxLength={2000} className="mt-2 min-h-[72px] w-full border   p-3 text-sm" /></label>
    <div className="mt-3 grid gap-3 sm:grid-cols-2"><label className="text-xs text-foreground">메모를 남긴 랩<NativeSelect aria-label="대화 연결 랩" value={lap} onChange={(event) => setLap(event.target.value)} className="mt-1 w-full">{laps.map((item) => <option key={item.lap_number} value={item.lap_number}>랩 {item.lap_number}</option>)}</NativeSelect></label><label className="text-xs text-foreground">코너 위치 확인<NativeSelect aria-label="대화 연결 코너" value={corner} onChange={(event) => setCorner(event.target.value)} className="mt-1 w-full"><option value="">위치 유지 · 문장만 수정</option>{corners.map((item) => <option key={item.id} value={item.id}>{item.label || item.id}</option>)}</NativeSelect></label></div>
    <div className="mt-3 flex gap-3"><Button variant="default" type="button" disabled={busy || !text.trim()} onClick={save} className="coach-primary-action px-3 py-2 text-sm">저장하고 분석 갱신</Button><Button variant="outline" type="button" onClick={() => setEditing(null)} className="text-sm ">닫기</Button></div>{error && <p role="alert" className="mt-2 text-sm text-warning">{error}</p>}
  </div>;
  return <section id="voice-review" aria-label="대화로 남긴 코너" className="coach-panel">
    <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="flex items-center gap-2 text-xl font-bold"><Mic className="text-foreground" />대화로 남긴 코너<HelpHint topic="voiceReview" /></h2><Button variant="outline" type="button" onClick={onRefresh} className=" border  px-3 py-2 text-sm ">대화 기록 다시 연결</Button></div>
    <p className="mt-2 text-sm leading-relaxed text-muted-foreground">드라이버의 느낌 → 해당 랩의 측정 → 다음 주행 → 셋업 가설 순서로 확인하세요. 자동 구간 번호는 공식 턴 번호가 아닙니다.</p>
    {review?.error && <p role="alert" className="mt-3 text-sm text-warning">{review.error}</p>}
    {!notes.length && <p className="mt-4 rounded-lg bg-background p-4 text-sm text-muted-foreground">이 파일에 연결된 대화가 없습니다. 음성 코치에서 메모를 남기거나 아래 연결 대기 기록의 랩·코너를 지정하세요.</p>}
    <div className="mt-4 flex flex-col gap-4">{notes.map((note) => <article key={note.id} className="rounded-xl border border-accent/30 bg-accent/20 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-bold text-foreground">랩 {note.lap_number} · {note.corner_label}</span><Button variant="outline" type="button" onClick={() => open(note)} className="text-xs ">문장·위치 수정</Button></div>
      <p className="mt-1 text-xs text-muted-foreground">{note.anchor_source === 'RECENT_CORNER' ? '발언 직전 코너에 연결' : note.link_method === 'MANUAL' ? '직접 확인한 위치' : '세션·주행 위치로 연결'} · {note.comparison_note}</p>
      <div className="mt-3"><NoteText note={note} /></div>
      {note.is_engineer_report && <FuelStrategy view={note.report_context} />}
      {note.is_engineer_report ? <div className="mt-3 rounded-lg border border-accent/25 bg-accent/10 p-3 text-sm text-foreground">당시 계산 근거: 클래스 {note.report_context?.class_position ?? '--'}위 · 연료 {note.report_context?.fuel_l?.toFixed(1) ?? '--'}L · 예상 남은 거리 {note.report_context?.remaining_laps?.toFixed(1) ?? '--'}랩 · 추가 급유 {note.report_context?.fuel_to_add_l?.toFixed(1) ?? '--'}L<p className="mt-2 text-xs text-muted-foreground">경기 중 보고와 당시 추정값입니다. 상대의 피트 계획이나 셋업 효과를 증명하지 않습니다.</p></div> : <div className="mt-4 grid gap-3 md:grid-cols-2"><div className="rounded-lg border border-primary/25 bg-primary/10 p-3"><h3 className="text-sm font-bold text-primary">해당 랩에서 관측한 내용</h3><div className="mt-2 flex flex-col gap-1 text-sm leading-relaxed text-foreground">{note.evidence?.length ? note.evidence.map((item, i) => <p key={i}>{item}</p>) : <p>코너 위치 또는 측정 데이터가 부족합니다.</p>}</div><p className="mt-3 text-sm text-primary">다음 주행: {note.driving_action}</p>{note.corner_id && <Button variant="outline" type="button" onClick={() => onOpenCorner ? onOpenCorner(note) : onNavigate('corner-inputs', { distance_pct: note.distance_pct })} className="mt-3  border  px-3 py-2 text-xs ">메모를 남긴 랩·위치 비교</Button>}</div>
      <div className="rounded-lg border border-warning/25 bg-warning/10 p-3"><h3 className="text-sm font-bold text-warning">시험할 셋업 가설 · 효과 미확정</h3>{note.setup_candidates?.map((candidate, index) => <div key={index} className="mt-3 text-sm"><p className="font-semibold text-foreground">{candidate.label || candidate.setting}</p><p className="mt-1 font-mono text-warning">{candidate.original_value ?? '--'} → {candidate.value ?? candidate.step_text ?? '차고에서 작은 변경 확인'} {candidate.unit || ''}</p>{candidate.reason && <p className="mt-1 text-foreground">{candidate.reason}</p>}</div>)}<p className="mt-3 text-sm leading-relaxed text-foreground">{note.setup_note}</p><Button variant="outline" type="button" onClick={() => onNavigate('briefing')} className="mt-3  border  px-3 py-2 text-xs ">셋업 실험에서 증상 구체화</Button></div></div>}
      {editor(note)}
    </article>)}</div>
    {!!pending.length && <details className="mt-4 rounded-xl border border-border p-4"><summary className="font-semibold text-foreground">파일·위치 연결 대기 {review.pending_count ?? pending.length}개</summary><p className="mt-2 text-xs leading-relaxed text-muted-foreground">자동 연결 근거가 부족한 기록입니다. 현재 파일의 랩·코너를 직접 선택할 수 있습니다.</p><div className="mt-3 flex flex-col gap-3">{pending.map((note) => <article key={note.id} className="rounded-lg bg-background p-3"><NoteText note={note} /><Button variant="outline" type="button" onClick={() => open(note)} className="mt-3 text-sm  ">현재 파일에 연결·내용 수정</Button>{editor(note)}</article>)}</div></details>}
  </section>;
}
