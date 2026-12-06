const finite = Number.isFinite;
const integer = value => Number.isSafeInteger(value) && value >= 0;
const text = (value, limit) => typeof value === 'string' && value.length > 0 && value.length <= limit && value.trim() === value;

// Server authorization is checked before constructing this guard. It only
// narrows that authorization using the current source, never creates a result.
export function createSlipQuestionPlayback(value, readState, clock = Date.now) {
  const target = value && { ...value };
  let cancelled = !target || target.schema_version !== 1 || !['iracing', 'lmu'].includes(target.game)
    || !text(target.run_id, 256) || !integer(target.generation) || !integer(target.lap) || target.lap > 100000
    || !text(target.corner_id, 96) || typeof target.available !== 'boolean'
    || ![target.observed_pct, target.next_corner_pct, target.issued_at_s, target.source_observed_at_s, target.start_by_s, target.expires_at_s].every(finite)
    || target.observed_pct < 0 || target.observed_pct >= target.next_corner_pct || target.next_corner_pct > 1
    || target.issued_at_s < 0 || target.start_by_s <= target.issued_at_s || target.start_by_s > target.issued_at_s + 5
    || target.expires_at_s < target.start_by_s || target.expires_at_s > target.issued_at_s + 30
    || target.source_observed_at_s < 0 || target.source_observed_at_s > target.issued_at_s
    || target.issued_at_s - target.source_observed_at_s >= 1
    || (target.available && (!finite(target.completed_at) || target.completed_at < 0 || target.completed_at > target.issued_at_s))
    || (target.comparison_token != null && !text(target.comparison_token, 256));
  let admitted = false, lastNow = -Infinity, lastObserved = -Infinity, lastSession = -Infinity, highestPct = target?.observed_pct;
  const stop = () => { cancelled = true; return 'cancelled'; };
  const state = starting => {
    if (cancelled) return 'cancelled';
    const now = clock() / 1000;
    if (!finite(now) || now < lastNow || now < target.issued_at_s || now >= target.expires_at_s) return stop();
    lastNow = now;
    if (starting && now >= target.start_by_s) return 'expired';
    const current = readState(), snapshot = current?.snapshot, scope = current?.scope;
    if (current?.connected !== true || !snapshot || !scope || !finite(scope.observed_at)
      || scope.observed_at > now || now - scope.observed_at >= 2) return stop();
    // The previous poll can still name the previous corner. Its source time
    // identifies it as older than the authorized answer, not a new transition.
    if (!admitted && scope.observed_at < target.source_observed_at_s) return 'pending';
    if (snapshot.run_id !== target.run_id || snapshot.lap_number !== target.lap
      || scope.game !== target.game || scope.run_id !== target.run_id || scope.generation !== target.generation
      || scope.lap !== target.lap || scope.corner_id !== target.corner_id
      || scope.next_corner_pct !== target.next_corner_pct
      || snapshot.is_replay === true || snapshot.on_pit_road === true || snapshot.on_track === false
      || (target.available && scope.corner_in_progress !== false)) return stop();
    if (scope.observed_at < lastObserved) return stop();
    const packet = current.packet;
    if (target.available && (!packet || packet.state !== 'completed' || !['VALID', 'PROVISIONAL'].includes(packet.validity)
      || (target.game === 'lmu' && (packet.game !== 'lmu' || packet.source !== 'LMU_PYTHON'
        || packet.source_basis !== 'lmu_sdk_body_beta_v1' || packet.method !== 'body_beta_v1'))
      || packet.run_id !== target.run_id || packet.generation !== target.generation || packet.lap !== target.lap
      || packet.corner_id !== target.corner_id || packet.completed_at !== target.completed_at
      || (target.comparison_token != null && packet.comparison_token !== target.comparison_token))) return stop();
    let pct = snapshot.distance_pct, sessionTime = snapshot.session_time;
    const radio = current.radio;
    if (radio?.connected === true && radio.run_id === snapshot.run_id && finite(radio.session_time) && finite(snapshot.session_time)
      && radio.session_time >= snapshot.session_time) {
      if (radio.lap_number !== target.lap) return stop();
      pct = radio.distance_pct; sessionTime = radio.session_time;
    }
    if (!finite(pct) || pct < highestPct || pct >= target.next_corner_pct || !finite(sessionTime) || sessionTime < lastSession) return stop();
    highestPct = pct; lastObserved = scope.observed_at; lastSession = sessionTime; admitted = true;
    return 'ready';
  };
  return {
    startDeadline: cancelled ? 0 : target.start_by_s * 1000,
    valid: () => state(true) === 'ready',
    whilePlaying: () => state(false) === 'ready',
    async waitUntilReady(stillCurrent, sleep = ms => new Promise(resolve => setTimeout(resolve, ms))) {
      while (stillCurrent()) {
        const next = state(true);
        if (next === 'ready') return true;
        if (next !== 'pending') return false;
        await sleep(50);
      }
      return false;
    },
  };
}
