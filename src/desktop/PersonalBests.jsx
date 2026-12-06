import React, { useEffect, useState } from 'react';
import { History, RefreshCw, Trophy } from 'lucide-react';
import { requestJson } from '../analysis/analysisClient';
import { Button } from '../components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '../components/ui/dialog';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../components/ui/table';
import { Empty, EmptyHeader, EmptyTitle, EmptyDescription } from '../components/ui/empty';
import { Alert, AlertDescription } from '../components/ui/alert';
import { Skeleton } from '../components/ui/skeleton';
import './PersonalBests.css';

const ACTIVE = new Set(['QUEUED', 'RUNNING', 'WAITING']);
export function bestLapTime(milliseconds) {
  if (!Number.isInteger(milliseconds) || milliseconds <= 0) return '—';
  return `${Math.floor(milliseconds / 60000)}:${String(Math.floor(milliseconds / 1000) % 60).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`;
}
export function recordDate(value) {
  if (!value) return '날짜 미확인';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '날짜 미확인';
  return `${date.getFullYear()}/${String(date.getMonth() + 1).padStart(2, '0')}/${String(date.getDate()).padStart(2, '0')}`;
}

export default function PersonalBests({ game, filename, session }) {
  const contextKey = JSON.stringify([game, filename]);
  const [open, setOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [state, setState] = useState({ loading: true, data: null, error: '' });
  useEffect(() => {
    const controller = new AbortController();
    let active = true, timer;
    const options = { signal: controller.signal, timeoutMs: 15000 };
    const post = body => ({ ...options, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const read = async scope => {
      try {
        const payload = await requestJson(`/api/personal-bests/${scope}?game=${game}`, options);
        if (!active) return;
        if (payload.scope_id !== scope || payload.game !== game || !Array.isArray(payload.history)) throw new Error('최고기록 응답을 확인하지 못했습니다.');
        setState({ contextKey, loading: false, data: payload, error: '' });
        if (ACTIVE.has(payload.import?.status)) timer = setTimeout(() => read(scope), 2500);
      } catch (error) {
        if (active && error?.name !== 'AbortError') setState(previous => ({ contextKey, data: previous.contextKey === contextKey ? previous.data : null,
          loading: false, error: error.message || '최고기록을 읽지 못했습니다.' }));
      }
    };
    // A discarded StrictMode mount must not start a shared import operation.
    queueMicrotask(async () => {
      if (!active) return;
      try {
        const [context] = await Promise.all([
          requestJson('/api/personal-bests/context', post({ game, filename })),
          requestJson(`/api/personal-bests/library?game=${game}`, post({})),
        ]);
        if (active && context.game === game && /^[a-f0-9]{64}$/.test(context.scope_id)) await read(context.scope_id);
        else if (active) throw new Error('최고기록의 차량·코스를 확인하지 못했습니다.');
      } catch (error) {
        if (active && error?.name !== 'AbortError') setState(previous => ({ contextKey, data: previous.contextKey === contextKey ? previous.data : null,
          loading: false, error: error.message || '최고기록을 읽지 못했습니다.' }));
      }
    });
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, [game, filename, refresh, contextKey]);
  const current = state.contextKey === contextKey ? state : { loading: true, data: null, error: '' };
  const view = current.data, job = view?.import;
  const busy = current.loading || ACTIVE.has(job?.status);
  const courseVerified = ['SAME_CLASS', 'SAME_CAR'].includes(view?.course_best_scope);
  const courseBest = courseVerified ? view?.course_best : null;
  const courseLabel = view?.course_best_scope === 'SAME_CAR' ? '코스 내 최고기록 · 현재 차량' : '코스 내 최고기록 · 같은 클래스';
  const changeOpen = next => { setOpen(next); if (next) setRefresh(value => value + 1); };
  return <Dialog open={open} onOpenChange={changeOpen}>
    <DialogTrigger asChild><Button variant="ghost" className="personal-best-trigger" aria-label="내 최고기록 갱신 이력 보기">
      <span className="personal-best-label"><Trophy data-icon="inline-start" />내 최고기록</span>
      <strong>{view?.best ? bestLapTime(view.best.lap_time_ms) : current.error ? '확인 필요' : busy ? '확인 중' : '기록 없음'}</strong>
    </Button></DialogTrigger>
    <DialogContent className="personal-best-dialog" aria-busy={busy}>
      <DialogHeader><DialogTitle>내 최고기록 갱신 이력</DialogTitle><DialogDescription>
        {session.track_name}{session.track_config ? ` · ${session.track_config}` : ''}<br />{session.car_name}
      </DialogDescription></DialogHeader>
      <div className="personal-best-summary">
        <section className="personal-best-current" aria-label="이 차량 내 최고기록"><Trophy aria-hidden="true" /><div><span>이 차량 내 최고기록</span><strong>{bestLapTime(view?.best?.lap_time_ms)}</strong></div></section>
        <section className="personal-best-course" aria-label={courseLabel}><span>{courseLabel}</span><strong>{bestLapTime(courseBest?.lap_time_ms)}</strong><small className="text-muted-foreground">{courseBest ? courseBest.car_name || '차량 모델 미확인' : busy ? '기록 확인 중' : courseVerified ? '유효 완주 기록 없음' : '클래스 확인 필요'}</small>
          {view?.course_best_scope === 'SAME_CLASS' && <small className="text-muted-foreground">{view.course_class}</small>}
          {view?.course_best_scope === 'SAME_CAR' && <small className="text-muted-foreground">클래스 미확인 · 현재 차량만 비교</small>}</section>
      </div>
      <p className="text-sm text-muted-foreground">같은 코스·차량의 유효 완주 랩에서 최고기록을 갱신한 이력입니다. 가장 빠른 기록이 위에 표시됩니다.</p>
      {current.error && <Alert variant="destructive"><AlertDescription>{current.error}</AlertDescription></Alert>}
      {current.loading ? <Skeleton className="h-24 w-full" /> : view?.history?.length ? <div className="personal-best-table">
        <Table aria-label="날짜별 최고기록 갱신 이력"><TableHeader><TableRow><TableHead>갱신일</TableHead><TableHead className="text-right">최고기록</TableHead><TableHead className="text-right">단축</TableHead><TableHead className="text-right">랩</TableHead></TableRow></TableHeader>
          <TableBody>{view.history.map((row, index) => <TableRow key={row.event_id} data-best={index === 0 ? 'true' : undefined}>
            <TableCell>{recordDate(row.recorded_at)}</TableCell><TableCell className="text-right"><strong className="personal-best-time">{bestLapTime(row.lap_time_ms)}</strong><small className="block text-muted-foreground">{(row.lap_time_ms / 1000).toFixed(3)}초</small></TableCell>
            <TableCell className="text-right tabular-nums">{row.improvement_ms != null ? `−${(row.improvement_ms / 1000).toFixed(3)}초` : row.recorded_at ? '첫 기록' : '—'}</TableCell><TableCell className="text-right">{row.lap_number}랩</TableCell>
          </TableRow>)}</TableBody></Table>
      </div> : <Empty><EmptyHeader><History /><EmptyTitle>{busy ? '주행 파일에서 기록을 가져오고 있습니다.' : '저장된 유효 완주 기록이 없습니다.'}</EmptyTitle><EmptyDescription>기록을 확인하면 날짜별 최고기록을 여기에 표시합니다.</EmptyDescription></EmptyHeader></Empty>}
      <div className="personal-best-footer"><p className="text-xs text-muted-foreground">원본 IBT·DuckDB 파일을 지워도 저장된 기록은 유지됩니다.</p>
        <div className="flex items-center justify-between gap-3"><span role="status" className="text-xs text-muted-foreground">{job?.status === 'WAITING' ? '주행·분석이 끝나면 가져오기를 이어갑니다.' : busy ? `기록 확인 중 · ${job?.processed ?? 0}/${job?.total ?? 0}파일` : job?.failed ? `${job.failed}개 파일을 읽지 못했습니다. 다시 확인해 주세요.` : job?.status === 'FAILED' ? '전체 파일 확인을 완료하지 못했습니다.' : '개인 저장소에 보관됨'}</span>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => setRefresh(value => value + 1)}><RefreshCw data-icon="inline-start" />기록 다시 확인</Button></div>
      </div>
    </DialogContent>
  </Dialog>;
}
