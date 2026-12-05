// Corner-level observational comparison. Never paint a peak band along a curve.
export const SLIP_STATES = {
  above: { label: '범위보다 높음', symbol: '↑', color: 'hsl(var(--warning))' },
  within: { label: '범위와 비슷함', symbol: '≈', color: 'hsl(var(--foreground))' },
  below: { label: '범위보다 낮음', symbol: '↓', color: 'hsl(var(--primary))' },
  review: { label: '기준 재검토 중', symbol: '?', color: 'hsl(var(--chart-reference))' },
  withheld: { label: '비교 보류', symbol: '·', color: 'hsl(var(--muted-foreground))' },
};

export function slipPresentation(slip) {
  if (!slip || typeof slip !== 'object') return null;
  const range = slip.reference, peak = slip.peak?.value_deg;
  const unavailable = { ...SLIP_STATES.withheld, state: 'withheld' };
  if (slip.comparison_eligible !== true || slip.provenance?.methods?.rear_slip_deg !== 'body_rear_v1'
    || range?.evidence !== 'OBSERVATIONAL' || !['above', 'within', 'below'].includes(range.status)
    || ![peak, range.low_deg, range.high_deg, range.tolerance_deg].every(Number.isFinite)
    || Math.abs(peak) > 180 || range.low_deg < -180 || range.high_deg > 180 || range.low_deg > range.high_deg
    || range.tolerance_deg < .5 || range.tolerance_deg > 180
    || !Number.isInteger(range.sample_count) || range.sample_count < 8 || range.sample_count > 120
    || !Number.isInteger(range.fast_count) || range.fast_count < 3 || range.fast_count > 30
    || range.fast_count > range.sample_count) return unavailable;
  const calculated = peak > range.high_deg + range.tolerance_deg ? 'above' : peak < range.low_deg - range.tolerance_deg ? 'below' : 'within';
  if (calculated !== range.status) return unavailable;
  // Faster outside the historical band is a model review, never a bad-input warning.
  const review = range.status !== 'within' && (range.reference_review_needed === true || (Number.isFinite(range.delta_s) && range.delta_s < 0));
  const state = review ? 'review' : range.status;
  return { ...SLIP_STATES[state], state, comparison: range.status, peak, low: range.low_deg, high: range.high_deg,
    delta: Number.isFinite(range.delta_s) ? range.delta_s : null, sampleCount: range.sample_count, fastCount: range.fast_count };
}
