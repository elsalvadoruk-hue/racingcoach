import React from 'react';
import { number } from './sessionData';
import SlipCurve from './SlipCurve';
import SlipAuxiliary from './SlipAuxiliary';

const reasons = {
  LOW_SPEED: '지원 속도 미만', REVERSE: '후진', OFF_TRACK_OR_PIT: '트랙 밖 또는 피트',
  INCOMPLETE_COVERAGE: '코너 관측 부족', INCOMPLETE_PHASE: '일부 단계 관측 부족',
  INPUT_CLOCK_MISMATCH: '조작·슬립 기록 시각 불일치',
  DIRECTION_TRANSITION: '회전 방향 전환', TIME_GAP: '기록 공백', NO_SUSTAINED_WINDOW: '연속 0.3초 관측 없음',
  NONFINITE_INPUT: '운동 채널 결측', MIXED_CLOCK: '기록 시각 확인 필요',
};
export default function SlipSummary({ slip, auxiliary, referenceAuxiliary, auxiliaryComparison }) {
  if (!slip) return <SlipAuxiliary target={auxiliary} reference={referenceAuxiliary} comparison={auxiliaryComparison} />;
  const range = slip.reference;
  return <section className="measurement-bands" aria-label="슬립앵글 관측">
    <h4>뒤 슬립 추정 · 0.3초 유지값</h4>
    <p>{number(slip.peak?.value_deg, 1)}° · 코너 바깥 방향 + · 관측 {number(Number.isFinite(slip.coverage) ? slip.coverage * 100 : null, 1)}%</p>
    {slip.phases && <p>{[['entry', '턴인'], ['mid', '회전'], ['exit', '탈출']].map(([key, label]) =>
      `${label} ${Number.isFinite(slip.phases[key]?.value_deg) ? `${slip.phases[key].value_deg.toFixed(1)}°` : '미관측'}`).join(' · ')}</p>}
    <p>{range?.status && range.status !== 'unavailable'
      ? `내 빠른 통과 범위 ${number(range.low_deg, 1)}–${number(range.high_deg, 1)}° · ${{ above: '범위보다 높음', within: '범위와 비슷함', below: '범위보다 낮음' }[range.status]} · 관측 ${range.sample_count}회 / 빠른 통과 ${range.fast_count}회`
      : `비교 보류 · 조건이 맞는 통과 ${range?.sample_count ?? 0}회 / 최소 8회`}</p>
    {range?.reference_review_needed && <p>범위를 벗어났지만 더 빠른 통과입니다. 기준 재검토 중입니다.</p>}
    {Number.isFinite(range?.delta_s) && <p>비교 통과들의 결과 구간 중앙시간 대비 {range.delta_s > 0 ? '+' : ''}{range.delta_s.toFixed(3)}초 · {range.outcome_window?.kind === 'chain' ? '연결 코너와 뒤쪽 구간' : '코너와 뒤쪽 구간'} 포함</p>}
    <SlipCurve curve={range?.curve_reference_band} />
    {slip.provenance?.geometry?.rear_offset_m == null && <p>뒤 슬립 계산에 필요한 차량 제원 또는 정적 무게 배분이 없습니다.</p>}
    {!!slip.reason_codes?.length && <p>{slip.reason_codes.map(reason => reasons[reason] || '측정 조건 확인 필요').join(' · ')}</p>}
    <p>차량 제원과 차체 운동으로 계산한 모델 추정입니다. 각도 차이는 그립 여유나 조작 지시를 뜻하지 않습니다.</p>
    <SlipAuxiliary target={auxiliary} reference={referenceAuxiliary} comparison={auxiliaryComparison} />
  </section>;
}
