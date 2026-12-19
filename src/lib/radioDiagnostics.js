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
  'audio_unavailable', 'playback_declined', 'lap_traffic_unknown', 'lap_safety_hold']);

export function createRadioWait(key, now, speechRequired, dynamic = false) {
  return dynamic || ['lap_time', 'personal_best', 'hazard_off_ahead', 'hazard_slow_ahead', 'formation_brief'].includes(key) || Number.isFinite(speechRequired)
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
    first_seen_at: wait.first / 1000, clock: 'browser_wall_s',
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
  const previous = wait.preparation || { requests: 0, responses: 0, media_attempts: 0 };
  if (status === 'requested') {
    delete previous.response_ms;
    delete previous.http_status;
    delete previous.ended_ms;
    if (previous.first_requested_ms == null) previous.first_requested_ms = elapsed;
  }
  wait.preparation = status === 'requested'
    ? { ...previous, requests: Math.min(255, previous.requests + 1), requested_ms: elapsed, elapsed_clock: 'wall_ms', status, ...details }
    : { ...previous, ...(status === 'requested_response' ? { responses: Math.min(255, (previous.responses || 0) + 1) } : {}),
      ...(status === 'requested_response' ? { response_ms: elapsed,
        ...(previous.first_response_ms == null ? { first_response_ms: elapsed } : {}) } : {}),
      ...(['request_timeout', 'deadline_expired', 'cancelled', 'network_error'].includes(status)
        ? { ended_ms: elapsed, ...(previous.first_ended_ms == null ? { first_ended_ms: elapsed } : {}) } : {}),
      ...(status === 'ready' && previous.ready_ms == null ? { ready_ms: elapsed } : {}),
      status, ...details };
}

// This counts play() invocations, including declined starts; queue snapshots
// and native media 'playing' callbacks are deliberately separate denominators.
export function observeRadioMedia(wait, attempt, generation = 0) {
  if (!wait) return;
  wait.preparation = { requests: 0, status: 'ready', ...wait.preparation,
    media_attempts: Math.min(255, (wait.preparation?.media_attempts || 0) + 1), media_attempt_id: attempt.attempt_id,
    selection_generation: generation };
}

// State transitions and 5-second deltas only, not a log row per frame. This
// path receives WebSocket frames; it does not pretend to count HTTP voice polls.
export function observeRadioPath(state, reason, now = Date.now()) {
  if (!['disabled', 'standby_skip', 'no_candidate', 'candidate', 'disconnected', 'stale_frame', 'safety_hold'].includes(reason)) return null;
  state.first ??= now;
  state.counts ??= {};
  state.counts[reason] = Math.min(65535, (state.counts[reason] || 0) + 1);
  if (reason !== 'disabled' && state.last !== undefined && now - state.last < 1000) return null;
  if (state.reason === reason && now - state.last < 5000) return null;
  const snapshot = { scope: 'SPOTTER_QUEUE', transport: 'websocket_push', elapsed_clock: 'wall_ms',
    elapsed_ms: Math.min(120000, Math.max(0, now - state.first)), counts: { ...state.counts }, reason,
    counter_limit: 65535, feedback_capacity: 512 };
  state.reason = reason; state.last = now; state.first = now; state.counts = {};
  return snapshot;
}
