import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from './ui/button';

const STATE_TEXT = { CHECKING: '파일 확인 중', IDLE: '준비 전', RUNNING: '받는 중', COMPLETE: '최근 확인 완료', FAILED: '중단됨', STOPPED: '멈춤' };

// Fetches every engineer wording and number clip once, so nothing is synthesized while driving.
export default function RadioAudioPrepare({ apiBase, selectionGeneration }) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState('');
  const [now, setNow] = useState(() => performance.now());
  const receivedAt = useRef(performance.now());
  const owner = useRef(null);
  const call = useCallback(async (path = '', method = 'GET') => {
    const current = owner.current;
    if (!current || document.visibilityState === 'hidden') return;
    if (current.request) {
      if (method !== 'POST' || current.method !== 'GET') return;
      current.request.abort();
    }
    current.method = method;
    const controller = new AbortController();
    current.request = controller;
    try {
      const response = await fetch(`${apiBase}/api/live-coach/radio-audio${path}`, { method, signal: controller.signal });
      const data = await response.json();
      if (owner.current !== current || controller.signal.aborted) return;
      if (!response.ok) throw new Error('엔지니어 음성 준비 상태를 확인하지 못했습니다.');
      if (data.selection_generation != null && current.generation != null && data.selection_generation < current.generation) return;
      current.generation = data.selection_generation;
      receivedAt.current = performance.now();
      setNow(receivedAt.current);
      setStatus(data); setError('');
    } catch (failure) {
      if (owner.current === current && !controller.signal.aborted) setError(failure.message);
    } finally {
      if (current.request === controller) current.request = null;
    }
  }, [apiBase]);
  useEffect(() => {
    const current = { request: null, generation: null };
    owner.current = current;
    setStatus(null); setError('');
    call();
    const timer = setInterval(() => { setNow(performance.now()); call(); }, 1500);
    const visible = () => { if (document.visibilityState !== 'hidden') call(); };
    document.addEventListener('visibilitychange', visible);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', visible);
      current.request?.abort();
      if (owner.current === current) owner.current = null;
    };
  }, [call, selectionGeneration]);
  if (!status) return error ? <p role="alert" className="mt-3 text-sm text-warning">{error}</p> : null;

  const running = status.state === 'RUNNING';
  const age = status.evidence_age_s == null ? null : status.evidence_age_s + Math.max(0, now - receivedAt.current) / 1000;
  const expired = status.state === 'COMPLETE' && (age == null || age > 15);
  const complete = status.state === 'COMPLETE' && !error && !expired;
  return <div className="mt-4 rounded-lg border border-border p-4" aria-label="엔지니어·스포터 음성 미리 합성">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p className="text-sm font-semibold text-foreground">기본 음성 준비 · 엔지니어·스포터 음성 미리 합성 · {error || expired ? STATE_TEXT.CHECKING : STATE_TEXT[status.state] || status.state}</p>
      <Button type="button" variant={running ? 'outline' : 'default'} disabled={complete} onClick={() => call(running ? '/stop' : '/prepare', 'POST')}>
        {running ? '멈추기' : complete ? '준비 완료' : status.ready ? '빠진 음성 합성' : '전부 합성해 두기'}
      </Button>
    </div>
    <progress className="mt-3 h-2 w-full" max={status.total} value={status.ready} aria-label="준비된 음성" />
    <p role="status" className="mt-2 text-sm text-foreground">{status.ready} / {status.total}개 준비됨{status.missing ? ` · 남은 ${status.missing}개, 약 ${status.characters_missing}자` : ''}</p>
    <p className="mt-1 text-xs text-muted-foreground">{age == null ? '기본 음성 파일을 확인하고 있습니다.' : `최근 파일 확인 · ${Math.max(0, Math.floor(age))}초 전`}{status.unchecked ? ` · 미확인 ${status.unchecked}개` : ''} · 파일 존재 여부이며 재생·청취 확인은 별도입니다.</p>
    {Object.keys(status.voice_packs || {}).length > 0 && <p className="mt-2 text-xs text-muted-foreground">커스텀팩에 없는 문장은 준비된 기본 음성으로 보완합니다. 설정 → 업데이트의 “빠진 음성 받기”에서 무료 기본 음성을 먼저 받으세요.</p>}
    {status.spotter_voice && <p className="mt-1 text-xs text-muted-foreground">엔지니어 세 명과 지금 고른 스포터 목소리({status.spotter_voice})의 음성 수입니다. 다른 스포터 목소리를 고르면 그 목소리 기준으로 다시 셉니다.</p>}
    {status.message && <p className="mt-1 text-sm text-warning">{status.message}</p>}
    {error && <p role="alert" className="mt-1 text-sm text-warning">{error}</p>}
    <p className="mt-2 text-xs leading-relaxed text-muted-foreground">보통은 이 버튼이 필요 없습니다. 앱이 쓰는 음성은 설정 → 업데이트의 “빠진 음성 받기”로 GitHub에서 무료로 받습니다. 여기서는 Google 키로 음성을 직접 합성해 저장합니다. 모든 문구 변형과 숫자 문장(간격·순위·랩타임 등)을 한 번 받아 저장하면 주행 중에는 합성하지 않습니다. Google 음성 합성 요청이 발생하며 처음에는 수십 분 걸릴 수 있습니다. 받는 동안 다른 화면을 써도 되고, 중간에 멈춰도 받은 만큼 사용합니다. 준비 범위를 벗어난 숫자는 처음 쓰일 때 합성합니다.</p>
  </div>;
}
