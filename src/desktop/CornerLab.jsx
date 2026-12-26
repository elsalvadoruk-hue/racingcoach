import { lapKeyForRows, parseLapChoice, selectionProvenance, requireSelectorBasis } from '../analysis/analysisShared';
import React, { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import packageInfo from '../../package.json';
import { Activity, ArrowDownWideNarrow, ArrowLeft, ArrowRight, AudioLines, Award, BookOpen, ChevronDown, Columns3, Flag, FlaskConical, Focus, History, Layers, Pause, Play, Settings2, Target } from 'lucide-react';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Separator } from '../components/ui/separator';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../components/ui/tabs';
import { ToggleGroup, ToggleGroupItem } from '../components/ui/toggle-group';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '../components/ui/dialog';
import { Empty, EmptyHeader, EmptyTitle, EmptyDescription, EmptyContent } from '../components/ui/empty';
import { Table, TableHeader, TableBody, TableRow, TableCell, TableHead } from '../components/ui/table';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '../components/ui/tooltip';
import { cn } from '../lib/utils';
import { isSelectableRecording } from '../lib/recordingFiles';
import CornerMap from '../components/CornerMap';
import LapOverlay, { PanBar } from '../components/LapOverlay';
import { CHANNELS, data, laps, length, comparisonFor, loadOverlay, signed, number, lapTime, durationTime, distanceDifference, cornerLabel, readNames, activateSession, labRequest, rememberSession, currentSessionResult, measurableLap, workspaceRequestIntent } from './sessionData';
import { TelemetryChart, TrackMap, ControlLegend } from './Telemetry';
import CornerNamesPage from './CornerNamesPage';
import CornerNote, { useCornerNotes } from './CornerNotes';
import LapAnalysis from './LapAnalysis';
import SourcePicker from './SourcePicker';
import SetupInfluenceNotice from './SetupInfluenceNotice';
import Insights from './Insights';
import { HandlingBadges } from './HandlingViews';
import Measurements from './Measurements';
import DrivingSummary from './DrivingSummary';
import SetupWorkbench from './SetupWorkbench';
import UtilityWorkspace, { workspaceLabels } from './UtilityWorkspace';
import { RuntimeControls, useLabControls } from './RuntimePreview';
import { workspaceFromHash } from './labControlState';
import { cornerAnnotations, cornerAtWindow } from './cornerAnnotations';
import { timeline, heldPositionAt, replayPair } from '../lib/ghost';
import { createReplayMotion } from '../lib/replayMotion';
import { CHANNEL_ORDER_KEY, readChannelOrder, moveChannel, timelineHeights, lapCounts, fileLapLabel, isBestLap, sessionTypeLabel, sessionTypeTone, availableChannels } from './labPreferences';
import AnalysisDetails from './AnalysisDetails';
import { desktopDestination, requestedCornerLocation, openVoiceCorner } from './desktopNavigation';
import AppFooter from './AppFooter';
import LmuWorkspacePanel from './LmuWorkspacePanel';
import LmuAnalysisPanels from './LmuAnalysisPanels';
import { writeGameItem } from '../lib/gameStorage';
import { useAnalysisProgress } from './AnalysisProgress';
import StartupLoading from './StartupLoading';
import PersonalBests from './PersonalBests';

const EMPTY_TRACE = [];
const UTILITY_WORKSPACES = ['driver', 'setup', 'live', 'overlay', 'history', 'settings', 'guide'];
const RacePositionChart = lazy(() => import('./RacePositionChart'));
const DriverReport = lazy(() => import('./DriverReport'));
const OverlayStudio = lazy(() => import('./OverlayStudio'));

function IconButton({ label, icon: Icon, onClick }) {
  return <Tooltip><TooltipTrigger asChild><Button variant="ghost" size="icon" aria-label={label} onClick={onClick}><Icon /></Button></TooltipTrigger><TooltipContent>{label}</TooltipContent></Tooltip>;
}
function Metric({ title, value, sub, tone }) { return <div className="metric"><span>{title}</span><strong className={tone}>{value}</strong><small>{sub}</small></div>; }
function ExpertPanels({ lmu, ...props }) {
  if (!lmu) return <LapOverlay {...props} />;
  const otherReference = data.reference_filename && data.reference_filename !== data.filename && data.defaultReference != null;
  const overlayProps = otherReference ? { ...props, preferredLaps: [data.defaultTarget],
    preferredExtras: [{ source: 'IBT', filename: data.reference_filename, lap: data.defaultReference }],
    preferredBaseKey: `ibt:${data.reference_filename}#${data.defaultReference}` } : props;
  return <Tabs defaultValue="overlay" className="flex min-h-0 flex-1 flex-col">
    <TabsList aria-label="전문가 분석 종류"><TabsTrigger value="overlay">여러 랩 겹쳐 보기</TabsTrigger><TabsTrigger value="vehicle">차량 상태·제동·일관성</TabsTrigger></TabsList>
    <TabsContent value="overlay" className="min-h-0 flex-1 flex-col data-[state=active]:flex"><LapOverlay {...overlayProps} /></TabsContent>
    <TabsContent value="vehicle" className="min-h-0 flex-1 overflow-auto"><div className="flex flex-col gap-4"><LmuAnalysisPanels mode="summary" /><LmuAnalysisPanels mode="expert" /></div></TabsContent>
  </Tabs>;
}
function RailButton({ label, icon: Icon, active, onClick, badge }) {
  return <Button variant={active ? 'secondary' : 'ghost'} className={cn('rail-link', badge && 'relative')} aria-current={active ? 'page' : undefined} onClick={onClick}><Icon /><span>{label}</span>{badge && <Badge variant="outline" className="absolute -top-1 right-0 px-1 py-0 text-[8px] leading-3">{badge}</Badge>}</Button>;
}


export default function CornerLab({ analysisWorkspace, game = 'iracing', onGameChange }) {
  const runtime = useLabControls();
  const [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [sessionAttempt, setSessionAttempt] = useState(0);
  const { view: sessionProgress, begin: beginProgress, end: endProgress } = useAnalysisProgress();
  const adopted = useRef(null);
  const analysis = analysisWorkspace.analysis;
  const [workspace, setWorkspace] = useState(() => workspaceFromHash(window.location.hash));
  const generation = `${version}-${analysisWorkspace.revision || 0}`;
  const [displayGeneration, setDisplayGeneration] = useState(generation);
  useEffect(() => {
    const change = () => setWorkspace(workspaceFromHash(window.location.hash));
    window.addEventListener('hashchange', change);
    return () => window.removeEventListener('hashchange', change);
  }, []);
  // Background analysis must not discard an open overlay form. Adopt its new
  // generation before rendering analysis again, when its derived state resets.
  if (workspace !== 'overlay' && displayGeneration !== generation) setDisplayGeneration(generation);
  useEffect(() => {
    if (!analysis || analysis === adopted.current) return undefined;
    const controller = new AbortController();
    const snapshot = analysisWorkspace.analysisSnapshot;
    if (!snapshot?.filename) return undefined;
    try { requireSelectorBasis(game, snapshot.requestIntent?.targetSegment, snapshot.requestIntent?.referenceSegment); }
    catch (failure) { setLoading(false); setError(failure.message); return undefined; }
    setLoading(true); setError('');
    const progressId = beginProgress();
    const body = { progress_id: progressId, filename: snapshot.filename, target_lap: snapshot.requestIntent ? snapshot.requestIntent.targetLap : analysis.comparison?.target_lap,
      target_sample_range: snapshot.requestIntent?.targetRange, reference_sample_range: snapshot.requestIntent?.referenceRange,
      reference_lap: snapshot.referenceSelection === 'AUTO' || snapshot.referenceLap == null ? null : snapshot.referenceLap,
      reference_selection: snapshot.referenceSelection || (snapshot.referenceLap == null ? 'AUTO' : 'MANUAL'),
      ...(snapshot.referenceFilename ? { reference_filename: snapshot.referenceFilename } : {}), reference_mode: snapshot.referenceMode,
      external_reference_files: snapshot.references || [], session_mode: analysisWorkspace.sessionMode,
      pit_rule: analysisWorkspace.pitRule, user_feedback: snapshot.userFeedback || '',
      feedback_phase: snapshot.feedbackPhase || null, feedback_speed: snapshot.feedbackSpeed || null,
      feedback_symptom: snapshot.feedbackSymptom || null, setup_mode: snapshot.setupMode || 'EXPLORE' };
    labRequest('session', body, controller.signal).then(next => {
      if (controller.signal.aborted) return;
      const requestIntent = workspaceRequestIntent({ ...next, file_signature: snapshot.requestIntent?.signature,
        target_segment: snapshot.requestIntent?.targetSegment, reference_segment: snapshot.requestIntent?.referenceSegment,
        reference_signature: snapshot.requestIntent?.referenceSignature, reference_source: snapshot.referenceSource }, body, analysisWorkspace, game);
      requireSelectorBasis(game, selectionProvenance(next, 'target'), selectionProvenance(next, 'reference'));
      activateSession(currentSessionResult({ ...next, requestIntent, reference_source: snapshot.referenceSource }, next.initialComparison, body.external_reference_files)); setVersion(v => v + 1);
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); })
      .finally(() => { endProgress(progressId); if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); endProgress(progressId); };
    // Existing workspace owns all automatic analysis and telemetry event decisions.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis, sessionAttempt, beginProgress, endProgress]);
  const retryStartup = () => {
    if (error && analysis) { setError(''); setLoading(true); setSessionAttempt(value => value + 1); }
    else analysisWorkspace.retryInitialization?.();
  };
  const accept = (next, operation) => {
    if (operation && !operation.current()) return;
    setLoading(false); setError('');
    const result = next.initialComparison;
    const current = currentSessionResult(next, result, next.external);
    adopted.current = current.analysisResult;
    analysisWorkspace.adoptDesktopAnalysis(current, result || {});
    activateSession(current); setVersion(v => v + 1);
  };
  return <Workspace key={`${game}-${displayGeneration}`} game={game} onGameChange={onGameChange} runtime={runtime} analysisWorkspace={analysisWorkspace}
    busy={loading || analysisWorkspace.loading || analysisWorkspace.initialLoading}
    progress={loading ? sessionProgress : analysisWorkspace.analysisProgress} onRetry={retryStartup}
    failure={error || analysisWorkspace.error} onSession={accept} />;
}
function Workspace({ onSession, runtime, analysisWorkspace, busy, progress, failure, onRetry, game, onGameChange }) {
  const lmu = game === 'lmu';
  const lap = data.defaultTarget == null ? '' : String(data.defaultTarget);
  const reference = data.defaultReference == null ? '' : String(data.defaultReference);
  const [selected, setSelected] = useState(data.corners[0]?.id || null);
  const [sort, setSort] = useState('track');
  const [tab, setTab] = useState('telemetry');
  const [workspace, setWorkspace] = useState(() => workspaceFromHash(window.location.hash));
  const [raceChart, setRaceChart] = useState(false);
  const raceEligible = ['race', 'endurance', 'endurance race'].includes(String(data.session.session_type || '').trim().toLowerCase());
  const utility = UTILITY_WORKSPACES.includes(workspace);
  const [channelMode, setChannelMode] = useState('basic');
  const [focus, setFocus] = useState(false);
  const [dialog, setDialog] = useState(null);
  const sourceDialogOpener = useRef(null);
  const [practice, setPractice] = useState(null);
  // The comparison-point panel is a short summary in the sidebar; clicking it enlarges it over the
  // map and pushes the graphs left (corner list hidden). A click outside or Esc shrinks it again.
  const [insightWide, setInsightWide] = useState(false);
  useEffect(() => {
    if (!insightWide) return undefined;
    // Moving to another section (lap timeline, previous/next corner) keeps the widened explanation.
    const outside = event => { if (!event.target.closest?.('.insight-sidebar, .lap-timeline, [data-keep-insight], [role=dialog], [data-radix-popper-content-wrapper]')) setInsightWide(false); };
    const escape = event => { if (event.key === 'Escape') setInsightWide(false); };
    document.addEventListener('mousedown', outside);
    window.addEventListener('keydown', escape);
    return () => { document.removeEventListener('mousedown', outside); window.removeEventListener('keydown', escape); };
  }, [insightWide]);
  const [notice, setNotice] = useState(lmu ? 'LMU 기록 · iRacing과 같은 분석 · 기록 좌표 개략도(위성 없음)' : '실제 IBT 측정값 · GPS 주행선을 비교하세요.');
  const [position, setPosition] = useState(0);
  const [graphPlaying, setGraphPlaying] = useState(false);
  const [graphTime, setGraphTime] = useState(null);
  const graphClock = useRef(null);
  const listRef = useRef(null);
  const timelineRef = useRef(null);
  const [pedalOverlay, setPedalOverlay] = useState(false);
  const [activeNote, setActiveNote] = useState(null);
  const [channelOrders, setChannelOrders] = useState(() => ({ iracing: readChannelOrder('iracing'), lmu: readChannelOrder('lmu') }));
  const channelOrder = channelOrders[game];
  const setChannelOrder = useCallback(update => setChannelOrders(current => ({ ...current, [game]: typeof update === 'function' ? update(current[game]) : update })), [game]);
  const [draggingChannel, setDraggingChannel] = useState(null);
  const channelDrag = useRef(null);
  useEffect(() => { writeGameItem(CHANNEL_ORDER_KEY, game, JSON.stringify(channelOrder)); }, [channelOrder, game]);
  useEffect(() => {
    const stop = () => { channelDrag.current = null; setDraggingChannel(null); };
    const move = event => {
      const start = channelDrag.current;
      if (!start) return;
      if (!(event.buttons & 1)) { stop(); return; }
      if (event.pointerId !== start.pointerId || Math.abs(event.clientY - start.y) < 5) return;
      event.preventDefault();
      const row = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-channel-row]');
      if (row) setChannelOrder(order => moveChannel(order, start.key, row.dataset.channelRow));
    };
    // A new gesture supersedes any label move whose release was missed outside the page.
    window.addEventListener('pointerdown', stop, true);
    window.addEventListener('dragstart', stop, true);
    window.addEventListener('pointermove', move, { passive: false }); window.addEventListener('pointerup', stop); window.addEventListener('pointercancel', stop); window.addEventListener('blur', stop);
    return () => { window.removeEventListener('pointerdown', stop, true); window.removeEventListener('dragstart', stop, true); window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', stop); window.removeEventListener('pointercancel', stop); window.removeEventListener('blur', stop); };
  }, [setChannelOrder]);
  const [names, setNames] = useState(readNames);
  const [namesPage, setNamesPage] = useState(window.location.hash === '#corner-names');
  useEffect(() => { const change = () => setNamesPage(window.location.hash === '#corner-names'); window.addEventListener('hashchange', change); return () => window.removeEventListener('hashchange', change); }, []);
  useEffect(() => { const change = () => { if (window.location.hash !== '#corner-names') setWorkspace(workspaceFromHash(window.location.hash)); }; window.addEventListener('hashchange', change); return () => window.removeEventListener('hashchange', change); }, []);
  const navigateDesktop = useCallback(section => {
    setRaceChart(false);
    const destination = desktopDestination(section);
    setWorkspace(destination.workspace); setNamesPage(Boolean(destination.names));
    window.history.replaceState(null, '', `#${destination.names ? 'corner-names' : destination.workspace}`);
    window.dispatchEvent(new Event('hashchange'));
    if (destination.anchor) requestAnimationFrame(() => requestAnimationFrame(() => {
      document.getElementById(destination.anchor)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }));
  }, []);
  function changeWorkspace(value) { navigateDesktop(value); }
  useEffect(() => {
    const navigate = event => navigateDesktop(event.detail);
    window.addEventListener('coach-navigate', navigate); window.addEventListener('coach-reveal-section', navigate);
    return () => { window.removeEventListener('coach-navigate', navigate); window.removeEventListener('coach-reveal-section', navigate); };
  }, [navigateDesktop]);
  const external = data.external || EMPTY_TRACE;
  const comparison = useMemo(() => comparisonFor(), []);
  const [overlaySources, setOverlaySources] = useState({ files: [], references: [] });
  const [lapRange, setLapRange] = useState(null);
  const [chosenLaps, setChosenLaps] = useState(() => laps.filter(measurableLap).map(lapKeyForRows(laps)).map(String));
  const overlayLaps = data.kind === 'LIVE_LOCAL' ? data.laps : laps;
  const overlayKey = lapKeyForRows(overlayLaps);
  const [lapTab, setLapTab] = useState('time');
  useEffect(() => {
    if (!data.filename) return;
    let live = true;
    Promise.all([labRequest('files'), labRequest('references', { filename: data.filename })]).then(([catalog, refs]) => {
      const sameTrack = f => f.track_platform_id && data.session.track_platform_id ? String(f.track_platform_id) === String(data.session.track_platform_id) : f.track_name === data.session.track_name && f.track_config === data.session.track_config;
      if (live) setOverlaySources({ files: catalog.files.filter(f => f.name !== data.filename && isSelectableRecording(f) && sameTrack(f)), references: (refs.files || []).filter(r => r.usable !== false && r.compatible !== false).map(r => ({ ...r, label: `${r.driver_name || 'Garage61'} · ${lapTime(r.lap_time_s)}` })) });
    }).catch(e => { if (live) setNotice(e.message); });
    return () => { live = false; };
  }, []);
  const loadLaps = useMemo(() => filename => labRequest('file-laps', { filename }), []);
  async function applyComparison(session, target, base, files, result, operation) {
    if (operation && !operation.current()) return;
    const own = parseLapChoice(target, session.laps), reference = parseLapChoice(base, session.reference_laps || session.laps);
    if (own.number == null || reference.ambiguous) return;
    requireSelectorBasis(game, { ...selectionProvenance(session, 'target'), ...own.provenance }, { ...selectionProvenance(session, 'reference'), ...reference.provenance });
    const remembered = await rememberSession(session, target, base, files, operation);
    if (remembered === false) return;
    if (operation && !operation.current()) return;
    await onSession({ ...session, defaultTarget: own.number, target_sample_range: own.range || session.target_sample_range,
      target_segment: { ...selectionProvenance(session, 'target'), ...own.provenance },
      reference_segment: { ...selectionProvenance(session, 'reference'), ...reference.provenance },
      defaultReference: reference.number, reference_sample_range: reference.range || session.reference_sample_range,
      external: files, initialComparison: result }, operation);
    if (operation && !operation.current()) return;
  }
  const { corners, paths, loss } = comparison;
  const referenceCount = comparison.aggregate?.reference_analysis_weights?.length || external.length;
  const corner = corners.find(item => item.id === selected);
  const cornerNotes = useCornerNotes(data.session, game, workspace === 'corners' || namesPage);
  const ordered = useMemo(() => [...corners].sort((a, b) => sort === 'loss' ? (b.delta_s ?? -Infinity) - (a.delta_s ?? -Infinity) : a.apex_pct - b.apex_pct), [corners, sort]);
  const notes = useMemo(() => cornerAnnotations(corner, comparison.rows, length, comparison.controlEvents), [corner, comparison.rows, comparison.controlEvents]);
  const worst = [...corners].sort((a, b) => (b.delta_s ?? -Infinity) - (a.delta_s ?? -Infinity))[0] || { id: '', delta_s: null, target: {}, reference: {} };
  const cornerRange = useMemo(() => corner ? [Math.max(0, corner.entry_pct - 75 / length), Math.min(1, corner.exit_pct + 75 / length)] : [0, 1], [corner]);
  const [customRange, setCustomRange] = useState(null);
  const history = useRef([]);
  const rangePct = customRange || cornerRange;
  const range = useMemo(() => rangePct.map(value => value * length), [rangePct]);
  const changeWindow = next => { setCustomRange(next); setSelected(cornerAtWindow(corners, next, selected)); setPosition((next[0] + next[1]) / 2 * length); setActiveNote(null); };
  const setChartRange = (next, remember = false) => { if (remember) history.current.push(rangePct); changeWindow(next.map(v => v / length)); };
  const zoomBack = (dragFraction = .25) => {
    const previous = history.current.pop();
    if (previous) return changeWindow(previous);
    const [from, to] = rangePct;
    const width = to - from;
    const expansion = Math.min(1.75, Math.max(.12, dragFraction * 1.7));
    const nextWidth = Math.min(1, width * (1 + expansion));
    const center = (from + to) / 2;
    const nextStart = Math.max(0, Math.min(1 - nextWidth, center - nextWidth / 2));
    return changeWindow([nextStart, nextStart + nextWidth]);
  };
  useEffect(() => { setCustomRange(null); history.current = []; setActiveNote(null); setPosition(length * .5); }, [comparison]);
  useEffect(() => { setPosition(value => Math.max(range[0], Math.min(range[1], value))); }, [range]);
  const targetTimeline = useMemo(() => timeline(paths.target), [paths.target]);
  const referenceTimeline = useMemo(() => timeline(paths.reference), [paths.reference]);
  const scopedReplay = rangePct[0] !== 0 || rangePct[1] !== 1;
  const graphReplay = useMemo(() => replayPair(targetTimeline, referenceTimeline, scopedReplay ? rangePct : null), [targetTimeline, referenceTimeline, rangePct, scopedReplay]);
  const graphTarget = graphReplay?.target || EMPTY_TRACE, graphReference = graphReplay?.reference || EMPTY_TRACE;
  const graphSpan = graphReplay?.span;
  const graphMotion = useMemo(() => createReplayMotion(), []);
  const graphGhost = useMemo(() => Number.isFinite(graphTime) ? {
    target: heldPositionAt(graphTarget, graphTime)?.pct * length,
    reference: heldPositionAt(graphReference, graphTime)?.pct * length,
  } : null, [graphTime, graphTarget, graphReference]);
  useEffect(() => {
    if (!graphPlaying || !graphSpan) return undefined;
    let frame = 0, last = null, committed = 0;
    const tick = now => {
      const next = Math.min(graphSpan[1], (graphClock.current ?? graphSpan[0]) + (last === null ? 0 : (now - last) / 1000));
      last = now; graphClock.current = next;
      graphMotion.publish({ target: heldPositionAt(graphTarget, next)?.pct * length,
        reference: heldPositionAt(graphReference, next)?.pct * length });
      const done = next >= graphSpan[1];
      if (done || now - committed >= 100) {
        committed = now; setGraphTime(next);
        const here = heldPositionAt(graphTarget, next);
        if (here) setPosition(Math.max(range[0], Math.min(range[1], here.pct * length)));
      }
      if (done) setGraphPlaying(false); else frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [graphPlaying, graphSpan, graphTarget, graphReference, graphMotion, range]);
  useEffect(() => { setGraphPlaying(false); setGraphTime(null); graphClock.current = null; graphMotion.publish(null); }, [comparison, selected, customRange, workspace, tab, namesPage, graphMotion]);
  function playGraph() {
    if (graphPlaying) { setGraphTime(graphClock.current); setGraphPlaying(false); return; }
    if (!graphSpan) return;
    if (!Number.isFinite(graphClock.current) || graphClock.current >= graphSpan[1]) {
      graphClock.current = graphSpan[0]; setGraphTime(graphSpan[0]);
      graphMotion.publish({ target: heldPositionAt(graphTarget, graphSpan[0])?.pct * length,
        reference: heldPositionAt(graphReference, graphSpan[0])?.pct * length });
    }
    setGraphPlaying(true);
  }
  function moveCursor(next) { setGraphPlaying(false); setGraphTime(null); graphClock.current = null; graphMotion.publish(null); setPosition(next); }
  const rows = useMemo(() => {
    const visible = comparison.rows.filter(row => row.distance >= range[0] && row.distance <= range[1]);
    if (!scopedReplay) return visible;
    // Use the chart's own baseline (which may be a Garage61 aggregate), not the map's representative lap.
    const afterIndex = comparison.rows.findIndex(row => row.distance >= range[0]);
    const after = comparison.rows[afterIndex], before = comparison.rows[Math.max(0, afterIndex - 1)];
    const offset = after && before && Number.isFinite(after.delta) && Number.isFinite(before.delta)
      ? before.delta + (after.delta - before.delta) * (after.distance === before.distance ? 0 : (range[0] - before.distance) / (after.distance - before.distance)) : null;
    return visible.map(row => ({ ...row, delta: Number.isFinite(offset) && Number.isFinite(row.delta) ? row.delta - offset : null }));
  }, [comparison.rows, range, scopedReplay]);
  const channelCatalog = [...CHANNELS.map(channel => lmu && channel.key === 'steering' ? { ...channel, label: '조향 입력', unit: '%', domain: [-100, 100] } : channel), { key: 'pedals', label: '페달', unit: '%', domain: [0, 100] }];
  const supportedChannels = useMemo(() => availableChannels(channelOrder, [...CHANNELS, { key: 'pedals' }], comparison.rows), [channelOrder, comparison.rows]);
  const channels = supportedChannels.map(c => channelCatalog.find(item => item.key === c.key)).filter(item => item && (channelMode === 'all' || !['steering', 'gear', 'rearSlip', 'bodyBeta'].includes(item.key)) && (pedalOverlay ? !['brake', 'throttle'].includes(item.key) : item.key !== 'pedals')).map(item => item.key === 'delta' && scopedReplay ? { ...item, label: '구간 내 차이' } : item);
  const bars = timelineHeights(corners);
  const isOwnBest = isBestLap(data.laps.find(l => String(l.lap_number) === lap && l.status === 'VALID'), data.laps);
  const isReferenceBest = !external.length && isBestLap(data.laps.find(l => String(l.lap_number) === reference && l.status === 'VALID'), data.laps);
  useEffect(() => {
    const item = listRef.current?.querySelector('[aria-pressed="true"]');
    if (item) { const list = listRef.current; if (item.offsetTop < list.scrollTop) list.scrollTop = item.offsetTop; else if (item.offsetTop + item.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = item.offsetTop + item.offsetHeight - list.clientHeight; }
  }, [ordered, selected, workspace]);
  useEffect(() => {
    const host = timelineRef.current;
    const item = host?.querySelector('[aria-pressed="true"]');
    if (host && item) host.scrollLeft = item.offsetLeft + item.offsetWidth / 2 - host.clientWidth / 2;
  }, [selected, workspace, corners]);
  useEffect(() => {
    const host = timelineRef.current;
    if (!host) return undefined;
    const scroll = event => {
      if (host.scrollWidth <= host.clientWidth) return;
      event.preventDefault(); host.scrollLeft += event.deltaY + event.deltaX;
    };
    host.addEventListener('wheel', scroll, { passive: false });
    return () => host.removeEventListener('wheel', scroll);
  }, [workspace]);
  const choose = useCallback(id => { setSelected(id); setCustomRange(null); history.current = []; setActiveNote(null); setPosition((corners.find(c => c.id === id)?.apex_pct ?? .5) * length); }, [corners]);
  const appliedCornerRequest = useRef(null);
  useEffect(() => {
    const request = analysisWorkspace.requestedCorner;
    if (!request || appliedCornerRequest.current === request || busy || (request.lap_number != null && Number(request.lap_number) !== Number(lap))) return;
    const location = requestedCornerLocation(corners, request);
    if (!location) return;
    appliedCornerRequest.current = request;
    choose(location.id); navigateDesktop('corners'); setTab('telemetry'); setPosition(location.pct * length);
    if (location.pct < location.corner.entry_pct || location.pct > location.corner.exit_pct) {
      setCustomRange([Math.max(0, Math.min(location.corner.entry_pct, location.pct) - 75 / length), Math.min(1, Math.max(location.corner.exit_pct, location.pct) + 75 / length)]);
    }
  }, [analysisWorkspace.requestedCorner, busy, corners, choose, lap, navigateDesktop]);
  const showVoiceCorner = note => openVoiceCorner(analysisWorkspace, note);
  function jumpToNote(note) { const at = note.jumpAt ?? note.at; if (!Number.isFinite(at)) return; moveCursor(at * length); setActiveNote(note.id); setTab('telemetry'); if (['steering', 'gear'].includes(note.channel)) setChannelMode('all'); if (at * length < range[0] || at * length > range[1]) { setCustomRange([Math.max(0, Math.min(cornerRange[0], at - 30 / length)), Math.min(1, Math.max(cornerRange[1], at + 30 / length))]); } }
  const step = useCallback(direction => { if (!corners.length) return; const index = corners.findIndex(item => item.id === selected); choose(corners[(index + direction + corners.length) % corners.length].id); }, [corners, selected, choose]);
  useEffect(() => {
    function keydown(event) {
      if (raceChart || dialog || namesPage || workspace !== 'corners' || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.target.closest('a, button, input, select, textarea, [role="tab"], [role="button"], [role="radio"], [role="slider"], [role="scrollbar"], [contenteditable]')) return;
      if (corners.length && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) { event.preventDefault(); step(event.key === 'ArrowRight' ? 1 : -1); }
      if (event.key.toLowerCase() === 'f') setFocus(value => !value);
    }
    window.addEventListener('keydown', keydown); return () => window.removeEventListener('keydown', keydown);
  }, [corners, selected, dialog, namesPage, workspace, step, raceChart]);
  async function fullscreen() { try { if (document.fullscreenElement) await document.exitFullscreen(); else await document.documentElement.requestFullscreen(); } catch { setNotice('F11로 전체화면으로 전환할 수 있습니다.'); } }
  const openNames = () => { window.location.hash = 'corner-names'; };
  const release = corner ? distanceDifference(corner.target.brake_release_pct, corner.reference.brake_release_pct) : null;
  const throttle = corner ? distanceDifference(corner.target.full_throttle_pct, corner.reference.full_throttle_pct) : null;
  const mapProps = { schematic: lmu, mapStatus: paths.mapStatus, projected: paths.target, referenceProjected: paths.reference, geographic: paths.geographic, geographicOrigin: paths.origin, referenceLineSource: comparison.reference_line_source, geographicMetersPerUnit: paths.metersPerUnit, corners, selected: corner, selectedRange: scopedReplay ? rangePct : null, activePct: position / length, onSelect: choose, onHover: pct => { if (Number.isFinite(pct)) setPosition(pct * length); }, onFullLap: () => choose(null), referenceLabel: comparison.reference_label || `${reference}랩`, loss, traceRows: comparison.rows };

  return <TooltipProvider delayDuration={150}><div data-game={game} className={cn('corner-lab', workspace === 'driver' && 'driver-view', focus && !raceChart && workspace === 'corners' && 'focus-mode')}>
    <header className="lab-header"><div className="lab-brand"><div className="brand-symbol"><span /><span /><span /></div><strong role="heading" aria-level="1">{lmu ? 'LMU' : 'iRacing'} <span>주행 코치</span></strong><span className="header-divider" /><span className="breadcrumb">{workspace === 'driver' ? '드라이버' : '주행 분석'} <span>/</span> <b>{namesPage ? '코너 번호 확인' : workspaceLabels[workspace]}</b></span></div><ToggleGroup type="single" variant="outline" size="sm" value={game} onValueChange={onGameChange} aria-label="게임 선택"><ToggleGroupItem value="iracing">iRacing</ToggleGroupItem><ToggleGroupItem value="lmu">LMU</ToggleGroupItem></ToggleGroup><RuntimeControls runtime={runtime} /></header>
    {namesPage ? <CornerNamesPage cornerNotes={cornerNotes.notes} game={game} corners={corners} points={paths.target} names={names} onSaved={setNames} initialSelected={selected} onBack={() => changeWorkspace('corners')} /> : <div className="lab-body"><aside className="app-rail" aria-label="작업 보기"><div className="rail-upper">
      <RailButton label="드라이버" icon={Award} active={workspace === 'driver'} onClick={() => changeWorkspace('driver')} />
      <RailButton label="주행 분석" icon={Target} active={!utility} onClick={() => changeWorkspace(utility ? 'summary' : workspace)} />
      {[[FlaskConical, 'setup'], [AudioLines, 'live'], [Layers, 'overlay']].map(([Icon, key]) => <RailButton key={key} label={workspaceLabels[key]} icon={Icon} badge={lmu && key === 'setup' ? '준비 중' : undefined} active={workspace === key} onClick={() => changeWorkspace(key)} />)}</div><div className="rail-lower">{[[History, 'history'], [Settings2, 'settings'], [BookOpen, 'guide']].map(([Icon, key]) => <RailButton key={key} label={workspaceLabels[key]} icon={Icon} active={workspace === key} onClick={() => changeWorkspace(key)} />)}<span className="rail-version">LOCAL</span></div></aside>
    <main className={cn('lab-main', (raceChart || workspace !== 'corners') && 'wide-main', raceChart && !utility && 'race-main', utility && 'utility-main', !utility && !data.filename && 'empty-main', workspace === 'live' && 'voice-main', workspace === 'setup' && 'setup-main', workspace === 'driver' && 'driver-main')} key={utility ? workspace : 'analysis'}>
      {workspace === 'driver' ? <Suspense fallback={<div role="status">드라이버 리포트를 준비하는 중…</div>}><DriverReport game={game} apiBase={runtime.apiBase} onNavigate={navigateDesktop} onChooseSource={() => setDialog('laps')} /></Suspense> : workspace === 'overlay' ? <Suspense fallback={<p role="status">오버레이 설정을 준비하는 중…</p>}><OverlayStudio key={game} apiBase={runtime.apiBase} /></Suspense> : lmu && utility && workspace !== 'live' ? <LmuWorkspacePanel runtime={runtime} analysisWorkspace={analysisWorkspace} onOpenSession={onSession} workspace={workspace} onNavigate={navigateDesktop} onChooseSource={() => setDialog('laps')} /> : workspace === 'setup' ? <SetupWorkbench analysisWorkspace={analysisWorkspace} onChooseSource={() => setDialog('laps')} onCorner={id => { choose(id); changeWorkspace('corners'); }} /> : utility ? <UtilityWorkspace analysisWorkspace={analysisWorkspace} workspace={workspace} runtime={runtime} onNavigate={navigateDesktop} onOpenCorner={showVoiceCorner} /> : !data.filename ? (busy || failure ? <StartupLoading game={game} busy={busy} progress={progress} error={failure} onRetry={onRetry} onChoose={() => setDialog('laps')} onSettings={() => changeWorkspace('settings')} /> : <Empty className="desktop-empty"><EmptyHeader><EmptyTitle role="heading" aria-level={2}>분석할 주행을 선택하세요.</EmptyTitle><EmptyDescription>{lmu ? 'LMU DuckDB 주행 파일을 선택하세요.' : '설정에서 IBT 폴더를 확인하고 주행 파일을 선택하세요.'}</EmptyDescription></EmptyHeader><EmptyContent className="max-w-none flex-row flex-wrap justify-center"><Button onClick={() => setDialog('laps')}>주행 선택</Button><Button variant="outline" onClick={() => changeWorkspace('guide')}>처음 사용 가이드 열기</Button><Button variant="outline" onClick={() => changeWorkspace('settings')}>연결 상태 확인</Button></EmptyContent></Empty>) : <>
      <section className="session-bar" aria-label="비교 세션"><div className="session-title"><div className="eyebrow">LOCAL TELEMETRY / {lmu ? 'LMU DUCKDB' : 'IBT'}</div><h1>{data.session.track_name}</h1><div className="session-subtitle">{data.session.car_name} <span>·</span> {data.session.track_config} <Badge variant="outline" className={`session-badge session-${sessionTypeTone(data.session)}`}>{sessionTypeLabel(data.session)}</Badge><span className="session-duration-inline" aria-label="파일 총 주행시간" title="선택한 파일의 전체 기록 시간입니다. 피트·대기 구간이 포함될 수 있습니다.">파일 총 주행시간 <strong>{durationTime(data.analysisResult?.file?.duration_s)}</strong></span></div></div><div className="session-file-time"><PersonalBests key={`${game}:${data.filename}`} game={game} filename={data.filename} session={data.session} /><Separator orientation="vertical" className="session-time-divider" /></div><div className="lap-pair"><button className={cn("lap-choice", isOwnBest && "best-lap-choice")} onClick={() => setDialog('laps')} aria-label="비교할 내 랩 변경"><span className="lap-label"><i className="target-swatch" />내 주행 <b>{lap}랩{isOwnBest && " ★ 베스트"}</b><ChevronDown size={14} /></span><strong>{lapTime(comparison.targetTime)}</strong></button><span className="versus">vs</span><button className={cn("lap-choice", isReferenceBest && "best-lap-choice")} onClick={() => setDialog('laps')} aria-label="기준 랩 변경"><span className="lap-label"><i className="reference-swatch" />{external.length ? `G61 선택 ${external.length}랩` : (reference ? `기준 ${reference}랩${isReferenceBest ? ' ★ 베스트' : ''}` : '기준 없음')}<ChevronDown size={14} /></span><strong>{lapTime(comparison.referenceTime)}</strong></button><div className="lap-total"><span>전체 랩 차이</span><strong className={cn(comparison.delta < 0 && 'gain')}>{signed(comparison.delta)}<small> s</small></strong></div></div><Button variant="outline" size="sm" onClick={() => setDialog('laps')}><Settings2 data-icon="inline-start" />비교 변경</Button></section>
      <SetupInfluenceNotice comparison={comparison} external={external} game={game} />
      <div className="workspace-navigation"><Tabs value={workspace} onValueChange={changeWorkspace}><TabsList aria-label="작업 화면">{['summary', 'corners', 'laps', 'expert'].map(value => <TabsTrigger key={value} value={value} onClick={() => setRaceChart(false)}>{workspaceLabels[value]}</TabsTrigger>)}</TabsList></Tabs><span>{fileLapLabel(lapCounts(data.laps))} · 자동 구간 {corners.length}개</span><div className="race-navigation-actions">{analysisWorkspace.analysis && <AnalysisDetails workspace={analysisWorkspace} onNavigate={changeWorkspace} />}{raceEligible && <Button variant={raceChart ? "secondary" : "outline"} size="sm" aria-pressed={raceChart} onClick={() => { setRaceChart(value => !value); setGraphPlaying(false); }}><Activity data-icon="inline-start" />순위 변화</Button>}<Button disabled={!corners.length} variant="outline" size="sm" onClick={openNames}>코너 번호 확인<ArrowRight data-icon="inline-end" /></Button></div></div>
      {raceChart ? <Suspense fallback={<div role="status">순위 그래프를 준비하는 중…</div>}><RacePositionChart filename={data.filename} onClose={() => setRaceChart(false)} /></Suspense> : workspace === 'summary' ? <DrivingSummary analysisWorkspace={analysisWorkspace} onPractice={() => navigateDesktop('history')} key={JSON.stringify([lap, reference, external])} comparison={comparison} names={names} context={JSON.stringify([data.filename || '', data.session.track_platform_id, lap, reference, external])} onCompare={() => setDialog('laps')} onCorner={id => { choose(id); changeWorkspace('corners'); }} /> : workspace === 'laps' ? <LapAnalysis target={lap} names={names} range={lapRange} onRange={setLapRange} chosen={chosenLaps} onChosen={setChosenLaps} tab={lapTab} onTab={setLapTab} onCorner={id => { choose(id); changeWorkspace('corners'); }} /> : workspace === 'expert' ? <section className="wide-workspace expert-workspace"><div className="wide-heading"><div><h2>전문가 보기</h2><p>여러 랩을 겹쳐 보고 채널·기준 랩을 바꿔 비교하세요.</p></div><Badge variant="outline">{data.laps.length}랩 · 외부 랩 추가 가능</Badge></div><ExpertPanels lmu={lmu} laps={overlayLaps} corners={corners.map(c => ({ ...c, label: cornerLabel(c, names) }))} preferredLaps={[overlayKey({ lap_number: Number(lap), sample_range: data.target_sample_range }), overlayKey({ lap_number: Number(reference), sample_range: data.reference_sample_range })]} load={loadOverlay} otherFiles={overlaySources.files} references={overlaySources.references} loadLaps={loadLaps} fillHeight readoutGroupSize={3} /></section> : <>
      <div className={cn("workspace-grid", insightWide && "insight-wide")}><aside className="corner-sidebar" aria-label="코너 목록"><div className="sidebar-heading"><h2>코너 탐색</h2><Badge variant="secondary">{corners.length}구간</Badge></div><ToggleGroup type="single" size="sm" variant="outline" value={sort} onValueChange={value => value && setSort(value)} aria-label="코너 정렬" className="sort-controls"><ToggleGroupItem value="track">주행순</ToggleGroupItem><ToggleGroupItem value="loss">손실순</ToggleGroupItem></ToggleGroup><Button variant={!corner ? 'secondary' : 'ghost'} size="sm" className="full-lap-button" aria-pressed={!corner} onClick={() => choose(null)}><span className="flex items-center gap-2"><Flag />전체 랩</span><span className="numeric">{signed(comparison.delta)}</span></Button><small className="corner-handling-caption">차 거동 · 내 다른 랩 대비</small><div className="corner-list" ref={listRef} aria-label="코너별 시간 차이 목록">{ordered.map(item => <button key={item.id} aria-pressed={item.id === selected} className={cn('corner-item', item.id === selected && 'selected')} onClick={() => choose(item.id)}><span className="corner-number">{item.id}</span><span className="corner-name"><b>{cornerLabel(item, names)}</b><small>{Math.round(item.apex_pct * length).toLocaleString()} m</small></span><span className={cn('corner-delta numeric', item.delta_s < 0 && 'gain')}>{signed(item.delta_s)}<i style={{ width: `${Math.min(100, Math.max(8, Math.abs(item.delta_s || 0) / Math.max(.01, worst.delta_s) * 100))}%` }} /></span><HandlingBadges items={item.handling} /></button>)}</div><div className="sidebar-bottom"><span>C = 자동 감지 구간</span><span>+ 느림 / − 빠름</span></div></aside>
      <section className="analysis-desk" aria-label="선택 구간 분석"><div className="selection-heading"><div><div className="eyebrow">{corner ? 'CORNER COMPARISON' : 'LAP OVERVIEW'}</div><h2>{corner ? <><span>{corner.id}</span>{cornerLabel(corner, names)}</> : '전체 랩 비교'}{corner?.id === worst.id && worst.delta_s > 0 && <Badge variant="secondary">가장 큰 손실</Badge>}</h2></div><div className="flex gap-1"><span className="flex gap-1" data-keep-insight><IconButton label="이전 코너" icon={ArrowLeft} onClick={() => step(-1)} /><IconButton label="다음 코너" icon={ArrowRight} onClick={() => step(1)} /></span><IconButton label="그래프 집중 모드 · F" icon={focus ? Columns3 : Focus} onClick={() => setFocus(v => !v)} /></div></div>
      <section className="metrics-strip" aria-label="선택 구간 핵심 수치"><Metric title={corner ? '구간 시간 차이' : '전체 랩 시간 차이'} value={`${signed(corner ? corner.delta_s : comparison.delta)} s`} tone={(corner ? corner.delta_s : comparison.delta) < 0 ? 'gain' : 'loss'} sub={external.length ? `Garage61 적용 ${referenceCount}랩 대비` : `기준 ${reference}랩 대비`} /><Metric title={corner ? '최저 속도' : '가장 큰 시간 차이'} value={corner ? `${number(corner.target.min_speed_kph)} km/h` : worst.id} sub={corner ? `기준 ${number(corner.reference.min_speed_kph)} km/h` : `${signed(worst.delta_s)} s`} /><Metric title={corner ? '제동 해제 차이' : lmu ? '기록 주행 길이' : 'GPS 주행 길이'} value={corner ? `${signed(release, 0)} m` : `${(length / 1000).toFixed(3)} km`} sub={corner ? '+ 기준보다 뒤 / − 앞' : lmu ? 'LMU 기록 거리 기준' : 'IBT 기록 기준'} /><Metric title={corner ? '풀스로틀 차이' : '기준보다 빠른 구간'} value={corner ? `${signed(throttle, 0)} m` : `${corners.filter(c => c.delta_s < 0).length}구간`} sub={corner ? '+ 기준보다 뒤 / − 앞' : '측정된 코너 통과 시간'} /></section>
      <Tabs value={tab} onValueChange={setTab} className="analysis-tabs"><div className="trace-toolbar"><TabsList aria-label="비교 보기"><TabsTrigger value="telemetry">조작 비교</TabsTrigger><TabsTrigger value="line">{lmu ? '주행선 · 고스트' : 'GPS · 고스트'}</TabsTrigger><TabsTrigger value="metrics">상세 수치</TabsTrigger></TabsList><div className="trace-legend"><span><i className="target-swatch" />{lap}랩</span><span><i className="reference-swatch" />{external.length ? `G61 적용 ${referenceCount}랩` : `${reference}랩`}</span></div>{tab === 'telemetry' && <Button variant={graphPlaying ? 'secondary' : 'outline'} size="sm" data-testid="graph-ghost-play" disabled={!graphSpan} aria-pressed={graphPlaying} title={graphSpan ? (scopedReplay ? '표시 구간 시작에서 동시 출발 · 실선 내 랩 / 점선 기준 랩' : '실측 랩 경과 시간 기준 · 실선 내 랩 / 점선 기준 랩') : '재생할 시간 자료가 없습니다.'} onClick={playGraph}>{graphPlaying ? <Pause data-icon="inline-start" /> : <Play data-icon="inline-start" />}{graphPlaying ? '재생 일시정지' : '그래프 고스트 재생'}</Button>}<Button variant={pedalOverlay ? 'secondary' : 'outline'} size="sm" aria-pressed={pedalOverlay} onClick={() => setPedalOverlay(v => !v)}>페달 겹쳐 보기</Button><Button variant="ghost" size="sm" onClick={() => setChannelMode(v => v === 'all' ? 'basic' : 'all')}><Activity data-icon="inline-start" />{channelMode === 'all' ? '기본 채널' : '조향·기어 추가'}</Button></div>
      <TabsContent value="telemetry" className="telemetry-panel"><div className="chart-context"><span>정지: 같은 거리 비교 · 고스트: 같은 경과 시간 · 오른쪽 드래그 확대 · 휠 이동</span><Button variant="ghost" size="sm" onClick={() => { setCustomRange(null); history.current = []; setGraphPlaying(false); }}>구간 맞춤</Button><span>{Math.round(position).toLocaleString()} m</span></div><div className="chart-note-legend"><span>번호 = 비교 포인트 · ABS: 내 랩 노랑·빨강 선 / 기준 음영</span><ControlLegend controls={comparison.controlEvents} range={range} />{pedalOverlay && <span className="pedal-legend"><i className="brake-key" />브레이크<i className="throttle-key" />스로틀</span>}</div><div className="chart-stack" id="lap-overlay-chart">{channels.map((channel, i) => <TelemetryChart key={channel.key} channel={channel} dragging={draggingChannel === channel.key} onLabelDown={event => { if (event.button !== 0) return; event.preventDefault(); event.currentTarget.focus(); channelDrag.current = { key: channel.key, y: event.clientY, pointerId: event.pointerId }; setDraggingChannel(channel.key); }} onNudge={direction => { const index = channels.findIndex(c => c.key === channel.key); const other = channels[index + direction]; if (other) setChannelOrder(order => moveChannel(order, channel.key, other.key)); }} rows={rows} position={position} onPosition={moveCursor} ghost={graphGhost} ghostMotion={graphMotion} range={range} apex={corner ? corner.apex_pct * length : null} onRange={setChartRange} onZoomBack={zoomBack} notes={notes} controls={comparison.controlEvents} activeNote={activeNote} onNote={jumpToNote} last={i === channels.length - 1} />)}</div><PanBar range={rangePct} onChange={changeWindow} /></TabsContent>
      <TabsContent value="line" className="line-panel"><CornerMap key={`${lap}-${reference}-${external.join()}`} {...mapProps} compactControls /></TabsContent>
      <TabsContent value="metrics" className="details-panel"><h3>{corner ? `${cornerLabel(corner, names)} · 수치 비교` : '코너별 수치 비교'}</h3><p>{lmu ? 'LMU 측정값 · 유효성 확인 필요' : 'IBT 측정값'} · — 표시는 측정값 없음</p><Table><TableHeader><TableRow><TableHead>구간</TableHead><TableHead>시간 차이</TableHead><TableHead>최저 속도 · 내 랩</TableHead><TableHead>최저 속도 · 기준</TableHead><TableHead>제동 해제 차이</TableHead></TableRow></TableHeader><TableBody>{(corner ? [corner] : ordered).map(item => <TableRow key={item.id}><TableCell>{item.id}</TableCell><TableCell>{signed(item.delta_s)} s</TableCell><TableCell>{number(item.target.min_speed_kph)} km/h</TableCell><TableCell>{number(item.reference.min_speed_kph)} km/h</TableCell><TableCell>{signed(distanceDifference(item.target.brake_release_pct, item.reference.brake_release_pct), 0)} m</TableCell></TableRow>)}</TableBody></Table>{corner && <Measurements corner={corner} quality={comparison.quality} warnings={comparison.warnings} />}{corner && <div className="detail-notes"><h4>측정 근거</h4>{corner.evidence.map((text, i) => <p key={i}>{text}</p>)}<p>연료·타이어·노면 조건이 다르면 차이를 셋업 효과로 단정하지 않습니다.</p></div>}{!corner && <p>전체 {corners.length}구간입니다. 표와 코너 목록 안에서 스크롤할 수 있습니다.</p>}</TabsContent></Tabs>
      {tab !== 'line' && <div className="cursor-control"><label htmlFor="distance-cursor">비교 위치</label><input id="distance-cursor" type="range" min={range[0]} max={range[1]} step="1" value={position} onChange={event => moveCursor(Number(event.target.value))} /><output htmlFor="distance-cursor">{Math.round(position).toLocaleString()} m</output></div>}</section>
      <aside className="insight-sidebar" aria-label="지도와 다음 연습"><section className="map-panel"><div className="panel-heading"><h2>트랙 위치</h2><Button variant="ghost" size="sm" onClick={() => setTab('line')}>지도·고스트 열기<ArrowRight data-icon="inline-end" /></Button></div><TrackMap schematic={lmu} points={paths.target} loss={loss} corners={corners} selected={corner} onSelect={choose} position={position} names={names} /></section><div className={cn("insight-detail-scroll", corner && !insightWide && "is-compact")} role="region" tabIndex={0} aria-label="코너 설명과 메모" data-wide={insightWide ? "true" : "false"} key={corner?.id || 'lap'} onClick={event => { if (corner && !insightWide && !event.target.closest('button, a, input, textarea, select')) setInsightWide(true); }} onKeyDown={event => { if (corner && !insightWide && event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); setInsightWide(true); } }}><Insights compact={!insightWide} notes={notes} activeNote={activeNote} onNote={jumpToNote} corner={corner} corners={corners} names={names} onJump={(id, pct) => { choose(id); setTab('telemetry'); setCustomRange(null); requestAnimationFrame(() => setPosition(pct * length)); }} practice={lmu ? null : practice} onPractice={id => { if (lmu) { changeWorkspace('history'); setNotice(`${id} 반복성을 확인하려면 기록 화면에서 같은 차량·트랙의 측정 랩 3~6개를 골라 연습 기준을 저장하세요.`); } else { setPractice(practice === id ? null : id); setNotice(`${id} 연습 구간을 선택했습니다. 주행 요약에서 과제를 시작하세요.`); } }} />{(insightWide || !corner) && <CornerNote corner={corner} store={cornerNotes} />}</div></aside></div>
      <section className="lap-timeline" aria-label="한눈에 보는 전체 코너 손실"><div className="timeline-heading"><strong>한 랩 한눈에</strong><span>자동 구간별 시간 차이 · 초</span><Button variant="ghost" size="sm" onClick={() => { choose(worst.id); setSort('loss'); }}><ArrowDownWideNarrow />가장 큰 손실로 이동</Button></div><div className="timeline-scroll" ref={timelineRef} role="region" aria-label="전체 자동 구간 탐색" tabIndex={0}><div className="timeline-corners" style={{ gridTemplateColumns: `repeat(${corners.length}, minmax(48px, 1fr))` }}>{corners.map((item, index) => <button key={item.id} aria-label={`타임라인 ${item.id} 선택`} aria-pressed={item.id === selected} onClick={() => choose(item.id)} className={cn('timeline-cell', item.delta_s < 0 && 'is-gain', item.id === selected && 'selected')}><span>{item.id}</span><div className="timeline-bar"><i style={{ height: `${bars[index]}px` }} /></div><strong>{signed(item.delta_s, 2)}</strong></button>)}</div></div></section></>}
    </> }</main></div>}
    <AppFooter version={packageInfo.version} busy={busy} message={failure || notice} workspace={analysisWorkspace} onNavigate={navigateDesktop} onFullscreen={fullscreen} />
    <Dialog open={dialog === 'laps'} onOpenChange={open => !open && setDialog(null)}><DialogContent className="desktop-source-dialog"
      onOpenAutoFocus={() => { sourceDialogOpener.current = document.activeElement; }}
      onCloseAutoFocus={event => { if (sourceDialogOpener.current?.isConnected) { event.preventDefault(); sourceDialogOpener.current.focus(); } }}>
      <DialogHeader><DialogTitle>비교할 주행 선택</DialogTitle><DialogDescription>{lmu ? 'LMU 기록 파일에서 내 랩과 비교 기준 랩을 선택하세요.' : '내 주행과 비교할 기준 랩을 선택하세요.'}</DialogDescription></DialogHeader><SourcePicker analysisWorkspace={analysisWorkspace} target={lap} reference={reference} external={external} onApply={applyComparison} /></DialogContent></Dialog>
  </div></TooltipProvider>;
}

