import React, { useMemo } from 'react';

function drawing(curve) {
  if (curve?.version !== 'slip_native_curve_band_v1' || curve.status !== 'observational'
    || curve.source !== 'IRACING_IBT' || curve.method !== 'body_rear_v1' || curve.sign !== 'corner_outward_positive'
    || !Array.isArray(curve.points) || curve.points.length < 2 || curve.points.length > 128) return null;
  const points = curve.points;
  if (points.some((p, i) => !p || !Number.isFinite(p.pct) || p.pct < 0 || p.pct > 1 || (i && p.pct <= points[i - 1].pct))) return null;
  const bandValid = p => Number.isInteger(p.sample_count) && p.sample_count >= 3 && p.sample_count <= 30
    && Number.isFinite(p.low_deg) && Number.isFinite(p.high_deg) && p.low_deg <= p.high_deg && p.low_deg >= -180 && p.high_deg <= 180;
  const targetValid = p => Number.isFinite(p.target_deg) && Math.abs(p.target_deg) <= 180;
  const numbers = points.flatMap(p => [...(bandValid(p) ? [p.low_deg, p.high_deg] : []), ...(targetValid(p) ? [p.target_deg] : [])]);
  if (!numbers.length || !points.some(bandValid)) return null;
  const low = Math.min(0, ...numbers), high = Math.max(1, ...numbers);
  const x = p => 34 + 278 * (p.pct - points[0].pct) / (points.at(-1).pct - points[0].pct);
  const y = v => 82 - 68 * (v - low) / (high - low);
  const area = points.slice(1).flatMap((p, i) => p.connected === true && bandValid(p) && bandValid(points[i])
    ? [`M${x(points[i])},${y(points[i].low_deg)} L${x(p)},${y(p.low_deg)} L${x(p)},${y(p.high_deg)} L${x(points[i])},${y(points[i].high_deg)} Z`] : []);
  const line = points.map((p, i) => targetValid(p) ? `${i && p.target_connected === true && targetValid(points[i - 1]) ? 'L' : 'M'}${x(p)},${y(p.target_deg)}` : '').join(' ');
  return { area, line, low, high };
}

export default function SlipCurve({ curve }) {
  const graph = useMemo(() => drawing(curve), [curve]);
  if (!graph) return null;
  return <figure aria-label="위치별 개인 슬립 관측 범위">
    <svg viewBox="0 0 330 108" role="img" aria-label="뒤 슬립 추정 곡선 · 코너 바깥 방향 양수" style={{ width: '100%', maxWidth: 460 }}>
      <text x="2" y="18" fill="currentColor" fontSize="10">{graph.high.toFixed(1)}°</text>
      <text x="2" y="84" fill="currentColor" fontSize="10">{graph.low.toFixed(1)}°</text>
      {graph.area.map((path, i) => <path key={i} data-testid="slip-curve-band" d={path} fill="hsl(var(--chart-reference))" fillOpacity=".25" />)}
      <path data-testid="slip-curve-target" d={graph.line} fill="none" stroke="hsl(var(--primary))" strokeWidth="1.5" />
      <text x="34" y="103" fill="currentColor" fontSize="10">코너 진입</text>
      <text x="312" y="103" fill="currentColor" fontSize="10" textAnchor="end">코너 탈출</text>
    </svg>
    <figcaption>선: 이번 통과 · 띠: 이전 빠른 통과의 위치별 25–75% 범위. 해당 위치와 연결 구간에 3회 미만이면 띠를 끊습니다. 피크 범위와 구분한 관측값입니다.</figcaption>
  </figure>;
}
