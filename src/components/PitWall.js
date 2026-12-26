import { Card, CardHeader, CardTitle, CardDescription, CardContent } from './ui/card';
import { Field, FieldGroup, FieldSet, FieldLegend, FieldLabel } from './ui/field';
import { Separator } from './ui/separator';
import { LiveHeader } from './LivePrimitives';
import { Play, RadioTower, Square, Volume2 } from 'lucide-react';
import { Button } from './ui/button';
import { NativeSelect } from './ui/native-select';
import { Input } from './ui/input';
import { Switch } from './ui/switch';
import React from 'react';
import { STANDBY_MESSAGE } from '../audioHost';
import { readGameItem } from '../lib/gameStorage';
import { GameSettingsNotice, useGame } from '../lib/gameContext';
import { readAlerts } from '../lib/voiceAlerts';
import VoiceAlertSettings from './VoiceAlertSettings';
import RoleVoiceSelect from './RoleVoiceSelect';
import VoiceLengthSelect from './VoiceLengthSelect';
import FuelStrategy from './FuelStrategy';
import { API_BASE } from '../analysis/analysisClient';

export const ENGINEERS = {
  coach: { label: '주행 코치', voice: 'Algenib', style: 'border-primary/30 bg-primary/10 text-primary', description: '코너 느낌과 다음 주행 행동' },
  race: { label: '레이스 엔지니어', voice: 'Charon', style: 'border-accent/30 bg-accent/10 text-foreground', description: '같은 클래스 순위·앞뒤 페이스' },
  strategy: { label: '전략 엔지니어', voice: 'Orus', style: 'border-warning/30 bg-warning/10 text-warning', description: '완주 연료·급유량·피트 복귀 예측' },
};

export const PIT_WALL_KEY = 'iracing.voice.pitWall.v1';
export function readPitPreferences(storageKey = PIT_WALL_KEY, game = 'iracing') {
  try {
    const saved = JSON.parse(readGameItem(storageKey, game));
    return { alerts: readAlerts('pitwall', game, saved || {}), level: saved?.level === 'all' ? 'all' : 'important',
      plan_run: saved?.plan_run ?? null, pit_lap: saved?.pit_lap ?? null, minimum_stops: saved?.minimum_stops ?? null,
      fuel_save_mode: ['off', 'finish', 'reserve'].includes(saved?.fuel_save_mode) ? saved.fuel_save_mode : 'finish',
      reserve_laps: typeof saved?.reserve_laps === 'number' && saved.reserve_laps >= 0 && saved.reserve_laps <= 3 ? saved.reserve_laps : .5,
      pit_loss_s: typeof saved?.pit_loss_s === 'number' && saved.pit_loss_s > 0 && saved.pit_loss_s <= 600 ? saved.pit_loss_s : null,
      pit_rule: ['CONCURRENT', 'SEQUENTIAL'].includes(saved?.pit_rule) ? saved.pit_rule : 'UNKNOWN',
      hold_enabled: saved?.hold_enabled !== false,
      hold_lead_s: typeof saved?.hold_lead_s === 'number' && saved.hold_lead_s >= 0 && saved.hold_lead_s <= 5 ? saved.hold_lead_s : 1 };
  } catch { return { alerts: readAlerts('pitwall', game), level: 'important', reserve_laps: .5, pit_loss_s: null, fuel_save_mode: 'finish', pit_rule: 'UNKNOWN', hold_enabled: true, hold_lead_s: 1 }; }
}
export function PitWallSettings({ preferences, onChange, view, provider = 'iRacing' }) {
  const lmu = provider === 'LMU';
  const run = view?.race_plan?.run_id;
  const sameRun = !!run && preferences.plan_run === run;
  function changePlan(key, raw, min, max) {
    const value = raw === '' ? null : Number(raw);
    if (value !== null && (!Number.isInteger(value) || value < min || value > max)) return;
    onChange({ pit_lap: sameRun ? preferences.pit_lap : null, minimum_stops: sameRun ? preferences.minimum_stops : null,
      plan_run: run, [key]: value });
  }
  return (
    <FieldSet><FieldLegend>보고와 연료 전략</FieldLegend>
      <FieldGroup className="coach-live-fields">
        <Field><FieldLabel htmlFor="race-plan-lap">예정 피트 진입 랩</FieldLabel><Input id="race-plan-lap" type="number" min="1" max="2000" placeholder="자동" disabled={!run} value={(sameRun && preferences.pit_lap) || ''} onChange={e => changePlan('pit_lap', e.target.value, 1, 2000)} /></Field>
        <Field><FieldLabel htmlFor="race-plan-stops">경기 전체 의무 정차 횟수</FieldLabel><Input id="race-plan-stops" type="number" min="0" max="20" placeholder="규칙 미확인" disabled={!run} value={sameRun ? preferences.minimum_stops ?? '' : ''} onChange={e => changePlan('minimum_stops', e.target.value, 0, 20)} /></Field>
        <Field><FieldLabel htmlFor="wall-fuel-mode">연료 절약 목표</FieldLabel><NativeSelect id="wall-fuel-mode" aria-label="연료 절약 목표" value={preferences.fuel_save_mode || 'finish'} onChange={e => onChange({ fuel_save_mode: e.target.value })}><option value="finish">무급유 완주</option><option value="reserve">무급유 완주 + 안전 여유</option><option value="off">절약 피드백 끄기</option></NativeSelect></Field>
        <Field><FieldLabel htmlFor="wall-reserve">완주 여유 연료 · 랩</FieldLabel><Input id="wall-reserve" aria-label="완주 여유 연료 랩" type="number" min="0" max="3" step="0.1" value={preferences.reserve_laps} onChange={e => { const n = Number(e.target.value); if (e.target.value !== '' && Number.isFinite(n) && n >= 0 && n <= 3) onChange({ reserve_laps: n }); }} /></Field>
        <Field><FieldLabel htmlFor="wall-pit-loss">예상 피트 총손실 · 초</FieldLabel>
          <Input id="wall-pit-loss" aria-label="예상 피트 총손실 초" aria-describedby={lmu ? undefined : 'wall-pit-loss-help'} type="number" min="0" max="600" step="any" placeholder={Number.isFinite(view?.pit_loss_auto_s) ? `자동 ${view.pit_loss_auto_s.toFixed(1)}초` : '진입 + 작업 + 복귀'} value={preferences.pit_loss_s ?? ''} onChange={e => { const n = Number(e.target.value); if (e.target.value === '') onChange({ pit_loss_s: null }); else if (Number.isFinite(n) && n > 0 && n <= 600) onChange({ pit_loss_s: n }); }} />
          {!lmu && <p id="wall-pit-loss-help" className="mt-1 text-xs text-muted-foreground">
            {preferences.pit_loss_s != null ? '직접 입력한 총손실을 사용합니다. 자동 계산으로 돌아가려면 비워 주세요.'
              : '비워 두면 코스별 통과 손실과 코스·차량별 급유 기록으로 계산합니다. 1시간 미만 경기와 그 이상을 구분하고, 다른 트랙의 급유 속도는 1시간 미만일 때만 참고합니다.'}
          </p>}
        </Field>
        <Field><FieldLabel htmlFor="wall-pit-rule">피트 작업 방식 · 인듀런스</FieldLabel><NativeSelect id="wall-pit-rule" aria-label="피트 작업 방식" value={preferences.pit_rule || 'UNKNOWN'} onChange={e => onChange({ pit_rule: e.target.value })}><option value="UNKNOWN">{view?.pit_rule_source === 'RECORD' ? `자동 · 지난 경기 기록: ${view.pit_rule === 'SEQUENTIAL' ? '순차' : '동시'} 교체` : '자동 · 지난 경기 기록 따르기'}</option><option value="CONCURRENT">동시 교체 (급유와 타이어 같이)</option><option value="SEQUENTIAL">순차 교체 (급유 뒤 타이어)</option></NativeSelect>
          {!lmu && (preferences.pit_rule || 'UNKNOWN') === 'UNKNOWN' && <p className="mt-1 text-xs text-muted-foreground" data-testid="pit-rule-note">{view?.pit_rule_source === 'RECORD' ? '이 시리즈의 지난 경기 피트 기록대로 타이어 계획을 세웁니다.' : '이 시리즈의 공식 경기 기록이 있으면 그대로 따르고, 없으면 타이어 안내를 하지 않습니다.'}</p>}</Field>
        <Field><FieldLabel htmlFor="wall-hold">제동·조향 앞에서 말 시작 보류</FieldLabel><NativeSelect id="wall-hold" aria-label="제동 조향 앞에서 말 시작 보류" value={preferences.hold_enabled === false ? 'off' : 'on'} onChange={e => onChange({ hold_enabled: e.target.value === 'on' })}><option value="on">켜기</option><option value="off">끄기 · 언제든 말함</option></NativeSelect></Field>
        <Field><FieldLabel htmlFor="wall-hold-lead">보류 시작 · 제동·조향 몇 초 전</FieldLabel><Input id="wall-hold-lead" aria-label="보류 시작 초" type="number" min="0" max="5" step="0.1" disabled={preferences.hold_enabled === false} value={preferences.hold_lead_s ?? 1} onChange={e => { const n = Number(e.target.value); if (e.target.value !== '' && Number.isFinite(n) && n >= 0 && n <= 5) onChange({ hold_lead_s: n }); }} /></Field>
      </FieldGroup>
      <a className="text-sm underline" href={`${API_BASE}/api/live-coach/race-radio/index.html`} target="_blank" rel="noreferrer">새 레이스 무전 기본·짧은 음성 듣기</a>
      <p className="mt-3 text-xs leading-relaxed text-muted-foreground">켜면 제동·조향 중이거나 설정한 초 안에 제동·조향이 다가올 때 새 안내를 시작하지 않습니다. 이미 말하고 있는 안내는 끊지 않습니다. 좌우 차량·깃발 같은 급한 호출은 이 설정과 관계없이 바로 나옵니다. 다가오는 제동·조향 지점은 필요한 주행 데이터와 깨끗한 랩이 쌓인 경우에만 예측합니다.</p>
    </FieldSet>
  );
}

export default function PitWall({ enabled, onToggle, preferences, onChange, view, engineers, onTestVoice, busy, speaking, standby = false, textOnly = false, speak = true, onSpeakChange, statusText, spotter }) {
  const { selectedGame, activeGame } = useGame();
  const provider = selectedGame === 'lmu' ? 'LMU' : 'iRacing';
  const voicePending = spotter?.preparing || spotter?.settingsBusy || spotter?.library?.operation?.state === 'RUNNING';
  const previewNotice = selectedGame !== activeGame
    ? '목소리 들어보기는 선택한 게임의 설정이 실제 적용된 뒤 사용할 수 있습니다.'
    : spotter?.selectionSync?.message || (voicePending ? '목소리 적용·준비가 끝난 뒤 들어볼 수 있습니다.'
      : spotter?.voiceSelectionReady !== true ? '목소리 적용을 확인한 뒤 들어볼 수 있습니다.' : '');
  return <Card asChild><section aria-label="레이스 피트월" className="coach-panel">
    <LiveHeader title="레이스 피트월" topic="pitWall" icon={RadioTower} description="주행 코치 · 레이스 엔지니어 · 전략 엔지니어"
      action={<Button variant={enabled ? 'outline' : 'default'} aria-pressed={enabled} onClick={onToggle}>{enabled ? <Square data-icon="inline-start" /> : <Play data-icon="inline-start" />}{enabled ? '자동 보고 중지' : '자동 보고 시작'}</Button>} />
    <p className="text-sm font-medium">{provider} 피트월 설정</p>
    <GameSettingsNotice />
    <p role="status" className="text-sm text-muted-foreground">{spotter?.streamSync?.message || statusText || (enabled && preferences.level !== 'off' ? standby ? STANDBY_MESSAGE : textOnly ? '자동 보고 문자 전용 · 레이스 계획 음성 꺼짐' : speaking ? '엔지니어 발화 중 · 다음 보고는 순서대로 전달' : view?.active ? '자동 보고 활성 · 상황 변화를 확인 중' : '자동 보고 활성 · 진행 중인 Race 세션 대기' : '자동 보고 꺼짐 · 질문은 인식기·API 설정과 측정 데이터에 따라 사용할 수 있습니다.')}</p>
    {onSpeakChange && <Field orientation="horizontal" className="my-3"><FieldLabel htmlFor="wall-speak">자동 보고·레이스 계획을 음성으로 듣기</FieldLabel><Switch id="wall-speak" checked={speak} onCheckedChange={onSpeakChange} /></Field>}
    {spotter?.streamSync?.canRetry && <Button type="button" variant="outline" size="sm" onClick={spotter.retryStream}>기본 보고 연결 다시 준비</Button>}
    <details className="voice-basic-settings"><summary>연료·발화 설정</summary>
    <PitWallSettings preferences={preferences} onChange={onChange} view={view} provider={provider} />
    </details>
    <FuelStrategy view={view} />
    <Separator className="my-6" />
    <h3 className="text-sm font-medium">엔지니어 목소리</h3>
    {previewNotice && <p role="status" className="text-sm text-muted-foreground">{previewNotice}</p>}
    {selectedGame === activeGame && spotter?.selectionSync?.canRetry && <Button type="button" variant="outline" size="sm" onClick={spotter.retrySelection}>목소리 다시 적용</Button>}
    {spotter?.library && <FieldGroup className="mt-3 mb-4"><VoiceLengthSelect scope="pitwall" library={spotter.library} settings={spotter.settings} onChange={spotter.changeSettings} disabled={busy || enabled || spotter.enabled || spotter.preparing || spotter.settingsBusy} /></FieldGroup>}
    <div className="coach-role-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))' }}>{Object.entries(ENGINEERS).map(([key, role]) => <Card key={key} className="min-w-0 bg-muted/40 shadow-none"><CardHeader className="p-4 pb-3"><CardTitle className="text-sm">{role.label}</CardTitle><CardDescription>{role.description}</CardDescription></CardHeader><CardContent className="p-4 pt-0">
      {spotter?.library ? <RoleVoiceSelect role={key} library={spotter.library} settings={spotter.settings} onChange={spotter.changeSettings} disabled={busy || enabled || spotter.enabled || spotter.preparing || spotter.settingsBusy} defaults={[["", `기본 · ${role.voice}`]]} /> : <p className="text-xs text-muted-foreground">{((selectedGame === activeGame && engineers?.[key]?.voice) || role.voice).replace('ko-KR-Chirp3-HD-', '')} · 공통 재생 속도</p>}<Button variant="outline" size="sm" onClick={() => onTestVoice(key)} disabled={busy || !!previewNotice} className="mt-3"><Volume2 data-icon="inline-start" />목소리 들어보기</Button></CardContent></Card>)}</div>
    <div className="coach-live-info">
      <p>자동 보고는 AI 토큰을 사용하지 않습니다. 고정 음성은 준비된 음원을 재사용합니다. 로컬 음성 질문은 인식기 설치 후, Google 음성 질문·AI 답변은 API 설정 후 사용할 수 있으며 새 답변의 음성 합성에는 비용이 발생할 수 있습니다.</p>
      <p>일반 보고는 제동·조향 부담이 적을 때 전달합니다. 질문·녹음·옆 차량 접근 중에는 기다리고, 깃발은 스포터가 안내합니다. 상황별 안내와 목소리 설정은 게임별로 저장됩니다.</p>
      <p>연료·완주 거리·피트 전략은 측정 데이터가 있는 항목만 표시합니다. 연료 목표와 복귀 순위는 추정이며, 상대 피트 계획·추월·교통 변화는 반영하지 않습니다.</p>
    </div>
    <VoiceAlertSettings scope="pitwall" game={selectedGame} alerts={preferences.alerts} onChange={alerts => onChange({ alerts, level: preferences.level === 'off' ? 'all' : preferences.level })} />
  </section></Card>;
}
