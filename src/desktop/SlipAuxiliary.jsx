import React from 'react';
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from '../components/ui/table';

const REASONS = {
  SOURCE_CHANNEL_OR_UNIT_UNVERIFIED: '원천 채널 또는 단위 미확인', RWD_MODEL_UNVERIFIED: '지원 차량 확인 필요',
  LONGITUDINAL_UNAVAILABLE: '뒤 차축 속도 비율 미관측', LOW_SPEED_OR_WHEEL_INPUT_INVALID: '저속 또는 바퀴 속도 결측',
  INCOMPLETE_COVERAGE: '일부 구간 관측 부족', TIME_GAP: '기록 시각 공백', DISTANCE_GAP: '기록 거리 공백',
  SOURCE_CLOCK_OR_WINDOW_INVALID: '기록 시각 또는 구간 확인 필요',
  SUSTAINED_EXIT_ACCELERATION_UNOBSERVED: '조건에 맞는 지속 가속 구간 미관측',
  TC_SETTING_CHANGED: '구간 중 TC 설정 변경', TC_SETTING_UNVERIFIED: 'TC 설정 미관측',
  TC_SETTING_UNVERIFIED_OR_CHANGED: 'TC 설정 미확인 또는 구간 중 변경', REFERENCE_UNAVAILABLE: '기준 통과 자료 없음',
  SOURCE_OR_SCOPE_MISMATCH: '기록 원천·차량·구간·셋업 불일치', CONDITIONS_UNVERIFIED_OR_CHANGED: '속도·연료·온도·노면·타이어 조건 미확인 또는 차이',
  MEASUREMENT_POLICY_MISMATCH: '측정 조건 불일치', MEASUREMENT_CONTRACT_INVALID: '측정 자료 확인 필요',
  OCCURRENCE_TIME_UNVERIFIED: '기록 시각 미확인', SAME_OBSERVED_PASS: '같은 통과 기록',
};
const NOTE_CODES = new Set(['NO_CAUSAL_TC_EFFECT', 'TRAFFIC_TYRES_AND_INPUTS_NOT_CONTROLLED']);
const valid = value => value?.version === 'slip_auxiliary_v1' && value.source === 'IRACING_IBT' ? value : null;
const metric = (value, unit = '', digits = 2) => Number.isFinite(value) ? `${value.toFixed(digits)}${unit}` : '미관측';
const signed = (value, unit, digits = 2) => Number.isFinite(value)
  ? `${Number(value.toFixed(digits)) === 0 ? (0).toFixed(digits) : `${value > 0 ? '+' : ''}${value.toFixed(digits)}`}${unit}` : '미관측';
const describe = codes => [...new Set((Array.isArray(codes) ? codes : []).slice(0, 32)
  .filter(code => !NOTE_CODES.has(code)).map(code => REASONS[code] || '일부 원천 채널 또는 측정 조건 미확인'))].join(' · ');

function ratio(value, name) {
  const proportion = value?.[`${name}_ratio`], percent = value?.[`${name}_pct`];
  if (Number.isFinite(proportion) && Number.isFinite(percent) && Math.abs(proportion * 100 - percent) > 1e-6) return '단위 확인 필요';
  if (!Number.isFinite(proportion) && !Number.isFinite(percent)) return '미관측';
  return `${metric(percent, '%')} · 비율 ${metric(proportion, '', 4)}`;
}

function ConditionNote({ target, reference }) {
  const conditions = target?.rear_longitudinal?.p90_conditions || reference?.rear_longitudinal?.p90_conditions;
  if (conditions?.phase !== 'exit' || !['throttle_gt', 'brake_lt', 'abs_lat_accel_gt_mps2', 'minimum_continuous_s'].every(key => Number.isFinite(conditions[key]))) {
    return <p>p90 산출 조건을 확인할 수 없습니다.</p>;
  }
  return <p>p90: 탈출 단계에서 스로틀 &gt; {metric(conditions.throttle_gt * 100, '%', 0)}, 브레이크 &lt; {metric(conditions.brake_lt * 100, '%', 0)},
    {' '}|횡가속| &gt; {metric(conditions.abs_lat_accel_gt_mps2, 'm/s²')} 조건이 {metric(conditions.minimum_continuous_s, '초', 1)} 이상 이어진 구간의 90백분위값입니다.
    {conditions.lat_accel_includes_gravity === true ? ' 횡가속에는 중력이 포함됩니다.' : ''}</p>;
}

export default function SlipAuxiliary({ target: rawTarget, reference: rawReference, comparison }) {
  if (!rawTarget && !rawReference) return null;
  const target = valid(rawTarget), reference = valid(rawReference);
  const longitudinal = target?.rear_longitudinal, baseline = reference?.rear_longitudinal;
  const rows = [
    ['탈출 가속 p90', ratio(longitudinal, 'p90'), ratio(baseline, 'p90')],
    ['코너 최대 비율', ratio(longitudinal, 'peak'), ratio(baseline, 'peak')],
    ['코너 0.3초 유지 비율', ratio(longitudinal, 'sustained'), ratio(baseline, 'sustained')],
    ['유효 구간 관측', metric(Number.isFinite(longitudinal?.coverage) ? longitudinal.coverage * 100 : null, '%', 1),
      metric(Number.isFinite(baseline?.coverage) ? baseline.coverage * 100 : null, '%', 1)],
    ['TC 설정 번호', metric(target?.tc_observation?.setting, '', 0), metric(reference?.tc_observation?.setting, '', 0)],
  ];
  const shadowRows = [['차체 β 절대 피크', 'body_beta_peak_abs_deg', '°'], ['탈출 뒤 슬립 유지값', 'exit_rear_slip_deg', '°'],
    ['평균 조향 크기', 'mean_abs_steering_rad', 'rad'], ['평균 회전 속도 크기', 'mean_abs_yaw_radps', 'rad/s']];
  const comparisonKnown = target && reference && comparison?.version === 'slip_auxiliary_v1' && comparison.status === 'OBSERVATION_ONLY';
  return <details aria-label="슬립 보조 관측 상세">
    <summary>휠 속도·TC·차체 관측 상세</summary>
    {!target && !reference ? <p>지원되는 보조 관측 자료가 없습니다.</p> : <>
      <Table aria-label="휠 속도와 TC 설정 관측">
        <TableCaption>뒤 차축 평균 바퀴 속도와 전방 속도의 차이입니다. 비율 0.07은 7%이며, 회전 반경과 타이어 유효 반경의 영향도 포함됩니다.</TableCaption>
        <TableHeader><TableRow><TableHead scope="col">관측 항목</TableHead><TableHead scope="col">이번 통과</TableHead><TableHead scope="col">기준 통과</TableHead></TableRow></TableHeader>
        <TableBody>{rows.map(([label, current, previous]) => <TableRow key={label}>
          <TableHead scope="row">{label}</TableHead><TableCell>{current}</TableCell><TableCell>{previous}</TableCell>
        </TableRow>)}</TableBody>
      </Table>
      <ConditionNote target={target} reference={reference} />
      {[['이번 통과', target], ['기준 통과', reference]].map(([label, value]) => {
        const rear = value?.rear_longitudinal;
        const reason = describe(value?.reason_codes);
        return <p key={label}>{label} 가속 관측: {metric(rear?.p90_observed_s, '초')} · {metric(rear?.p90_sample_count, '표본', 0)}.
          {reason ? ` 보류·확인 사유: ${reason}` : !value ? ' 자료 없음.' : ''}</p>;
      })}
      <p>{comparisonKnown ? `이번 − 기준 통과 p90 차이 ${signed(comparison.delta_p90_pct, '%p')} · 탈출 뒤 슬립 차이 ${signed(comparison.delta_exit_rear_slip_deg, '°')}`
        : `통과 간 비교 보류${describe(comparison?.reason_codes) ? ` · ${describe(comparison.reason_codes)}` : ''}`}</p>
      <p>TC 번호는 기록된 설정이며 실제 개입량이 아닙니다. 관측 차이로 TC 변경의 효과나 설정 조작을 권고하지 않습니다.</p>
      <Table aria-label="차체와 조향 보조 관측">
        <TableCaption>차체·조향 관측값입니다. 앞 타이어 한계나 차량 성향을 확정하지 않습니다.</TableCaption>
        <TableHeader><TableRow><TableHead scope="col">관측 항목</TableHead><TableHead scope="col">이번 통과</TableHead><TableHead scope="col">기준 통과</TableHead></TableRow></TableHeader>
        <TableBody>{shadowRows.map(([label, key, unit]) => <TableRow key={key}>
          <TableHead scope="row">{label}</TableHead><TableCell>{metric(target?.handling_shadow?.[key], unit)}</TableCell><TableCell>{metric(reference?.handling_shadow?.[key], unit)}</TableCell>
        </TableRow>)}</TableBody>
      </Table>
    </>}
  </details>;
}
