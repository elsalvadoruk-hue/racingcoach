import React, { useId } from 'react';
import { Field, FieldGroup, FieldLabel } from '../components/ui/field';
import { Switch } from '../components/ui/switch';
import { Alert, AlertDescription } from '../components/ui/alert';
import Panel from './OverlayPanel';

export default function OverlaySlipPreview({ game, config, disabled, capabilities, onChange }) {
  const id = useId();
  const slip = config.slip || {border:true, card:true};
  const available = capabilities?.schema_version === 2 && capabilities.capability === 'estimated_observation';
  const supported = ['iracing', 'lmu'].includes(game);
  const state = capabilities?.comparison?.state;
  const status = !available ? '앱을 다시 실행하면 실제 주행 표시를 사용할 수 있습니다.'
    : !supported ? '지원하지 않는 게임입니다.'
      : state === 'waiting_connection' ? '주행 연결 대기 · 평소처럼 주행하면 자동으로 관측합니다.'
        : state === 'waiting_corners' ? '코너 구간 준비 필요 · 저장된 주행 기록을 한 번 분석하면 연결됩니다.'
        : '주행 관측 중 · 코너 통과 후 조작이 안정되면 표시합니다.';
  return <section aria-label="슬립앵글 주행 표시" className="my-4">
    <Panel title="슬립앵글 주행 표시" description="같은 코너의 슬립과 구간 시간을 비교해 다음 통과에 참고합니다.">
      <Alert className="mb-3" role="status"><AlertDescription>{status}</AlertDescription></Alert>
      <fieldset disabled={disabled || !available || !supported}><FieldGroup>
        <Field orientation="horizontal"><FieldLabel htmlFor={`${id}-border`}>출구 테두리 · 최대 1.5초</FieldLabel><Switch id={`${id}-border`} checked={slip.border === true} onCheckedChange={value => onChange({...slip,border:value})}/></Field>
        <Field orientation="horizontal"><FieldLabel htmlFor={`${id}-card`}>코너 복기 카드 · 최대 3초</FieldLabel><Switch id={`${id}-card`} checked={slip.card === true} onCheckedChange={value => onChange({...slip,card:value})}/></Field>
      </FieldGroup></fieldset>
      <p className="mt-3 text-sm text-muted-foreground">첫 통과부터 추정 슬립을 표시합니다. 이전 통과가 있으면 구간 시간과 조작 변화를 비교하고, 이전 기록이 3회 이상이면 최근 범위를 테두리로도 표시합니다.</p>
      <p className="mt-2 text-sm text-muted-foreground">빨라짐·느려짐은 같은 거리의 통과 시간으로 확인합니다. 슬립 범위는 내 최근 관측값이며 최적 각도나 그립 한계는 아닙니다.</p>
      {game === 'lmu' && <p className="mt-2 text-sm text-muted-foreground">LMU는 SDK 기준점의 차체 슬립각을 추정합니다. 타이어별 슬립각이나 뒷바퀴 슬립각을 뜻하지 않습니다.</p>}
      <p className="mt-2 text-sm text-muted-foreground">상단 저장·적용으로 차량별 설정을 저장합니다. 급격한 조작·차량 겹침·질문 또는 무전 중에는 표시를 미룹니다.</p>
    </Panel>
  </section>;
}
