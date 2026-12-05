// Ephemeral page-local identity; never derived from a device, account or recording.
const pageOwner = `radio-${Math.random().toString(36).slice(2, 12)}`;
let serial = 0;

export function createRadioAttempt(game, generation = 0) {
  serial += 1;
  return { attempt_id: `${pageOwner}:${serial}`, owner_generation: `${pageOwner}:${generation}`,
    game, created_at: Date.now() / 1000 };
}

export function radioDiagnostic(attempt, stage, started = false, details = {}) {
  return { ...attempt, stage, started, elapsed_ms: Math.max(0, Date.now() - attempt.created_at * 1000), ...details };
}

// Counts describe observed queue gates, not time spent or original SDK decisions.
const WAIT_REASONS = new Set(['radio_disconnected', 'overlap', 'stale_frame', 'processing',
  'playback_pending', 'preparing_audio', 'retry_backoff', 'alerts_disabled', 'close_battle',
  'level_filtered', 'specialists_disabled', 'coach_busy', 'audio_busy', 'workload', 'short_window',
  'call_spacing', 'render_busy', 'queue_priority', 'eligible', 'render_deferred',
  'audio_unavailable', 'playback_declined']);

export function createRadioWait(key, now, speechRequired, dynamic = false) {
  return dynamic || ['lap_time', 'personal_best'].includes(key) || Number.isFinite(speechRequired)
    ? { first: now, observations: 0, elapsed_ms: 0, reasons: {}, last_reason: null } : undefined;
}

export function observeRadioWait(wait, reason, now = Date.now()) {
  if (!wait || !WAIT_REASONS.has(reason)) return;
  wait.observations = Math.min(65535, wait.observations + 1);
  wait.reasons[reason] = Math.min(65535, (wait.reasons[reason] || 0) + 1);
  wait.elapsed_ms = Math.min(120000, Math.max(0, now - wait.first));
  wait.last_reason = reason;
}

export function snapshotRadioWait(wait) {
  return wait?.observations ? { scope: 'QUEUE_OBSERVATIONS', observations: wait.observations,
    elapsed_ms: wait.elapsed_ms, reasons: { ...wait.reasons }, last_reason: wait.last_reason,
    ...(wait.window ? { window: { ...wait.window } } : {}),
    ...(wait.preparation ? { preparation: { ...wait.preparation } } : {}) } : undefined;
}

// Latest and maximum observed budgets for this gate, not an exact SDK timeline.
export function observeRadioWindow(wait, gate, required, available, learnedLaps) {
  if (!wait || !['strict', 'brief', 'immediate'].includes(gate)) return;
  const seconds = value => Number.isFinite(value) && value >= 0 ? Math.min(120, value) : null;
  const current = seconds(available);
  const previous = wait.window?.gate === gate ? wait.window.max_available_s : null;
  wait.window = { gate, required_s: seconds(required), available_s: current,
    max_available_s: current == null ? previous : Math.max(current, previous ?? 0),
    learned_laps: Number.isInteger(learnedLaps) && learnedLaps >= 0 ? Math.min(3, learnedLaps) : null };
}

export function observeRadioPreparation(wait, status, now = Date.now(), details = {}) {
  if (!wait) return;
  const elapsed = Math.min(120000, Math.max(0, now - wait.first));
  wait.preparation = status === 'requested'
    ? { requests: Math.min(255, (wait.preparation?.requests || 0) + 1), requested_ms: elapsed, status, ...details }
    : { requests: 0, ...wait.preparation, response_ms: elapsed, status, ...details };
}
