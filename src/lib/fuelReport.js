// Server owns the estimate. This only withdraws a prepared call or an old display.
export function fuelNumberCanStart(guard, frame) {
  return guard?.litres == null || guard.entry_at == null ||
    (Number.isFinite(frame?.session_time) && guard.entry_at - frame.session_time >= 6);
}

// Match the server's displayed precision, including ties such as 0.25 L.
// Only an exactly representable midpoint can differ from toFixed here.
function spokenValue(value, digits) {
  if (!Number.isFinite(value)) return null;
  const scale = 10 ** digits;
  const lower = Math.floor(value * scale);
  if (Number.isInteger(value * 2 ** (digits + 1)) && value * scale - lower === .5 && lower % 2 === 0) {
    return (lower / scale).toFixed(digits);
  }
  return value.toFixed(digits);
}

function sameFuelAnswer(guard, wall) {
  if (wall.fuel_quantity_status !== 'CURRENT' || wall.finish_provisional
      || wall.fuel_recommended_l !== guard.litres || !!wall.fuel_next_stop_full !== !!guard.full
      || (wall.finish_crossing_lap ?? null) !== (guard.endpoint ?? null)
      || !!wall.finish_may_extend !== !!guard.may_extend || !!wall.finish_may_shorten !== !!guard.may_shorten
      || (wall.fuel_extension_risk ?? null) !== (guard.extension_risk ?? null)
      || !!wall.fuel_no_stop_longer !== !!guard.no_stop_longer
      || (wall.reserve_laps ?? null) !== (guard.reserve ?? null)
      || (wall.fuel_evidence?.verdict ?? null) !== (guard.verdict ?? null)
      || (wall.fuel_finish_shortfall_l > 0) !== !!guard.short) return false;
  if (guard.purpose === 'saving') {
    return wall.fuel_save_mode === guard.mode && (wall.fuel_goal_save_pct > 0) === guard.saving
      && spokenValue(wall.fuel_save_target_l_per_lap, 2) === guard.target;
  }
  if (guard.purpose === 'advice') {
    return wall.stops_needed === guard.stops && wall.fuel_save_feasible === guard.feasible
      && spokenValue(wall.fuel_finish_shortfall_l, 1) === guard.shortfall
      && (!guard.short || !guard.feasible || spokenValue(wall.fuel_target_l_per_lap, 2) === guard.target);
  }
  return true;
}

export function fuelFrameCurrent(guard, frame, run, wall) {
  if (!guard) return true;
  // A fuel order belongs to one approach. A general advisory can still
  // be true across the line, within its original 15-second lifetime.
  const nextLap = guard.notice && Number.isInteger(guard.lap) && frame?.lap_number === guard.lap + 1
    && frame.session_time >= guard.at;
  if (!frame || !run || frame.run_id !== run || (guard.run != null && guard.run !== run)
      || (frame.lap_number !== guard.lap && !nextLap) || frame.fuel_recheck
      || (guard.approach_revision != null && frame.fuel_approach_revision !== guard.approach_revision)
      || ((guard.litres != null || guard.approach_revision == null)
        && guard.revision != null && frame.fuel_revision !== guard.revision)
      || frame.tow_time_s > 0
      || frame.session_state !== 4 || frame.on_pit_road !== false || frame.on_track !== true
      || frame.is_replay !== false || (frame.session_flags & 1)
      || (guard.entry_pct != null && (!Number.isFinite(frame.distance_pct)
        || frame.distance_pct < 0 || frame.distance_pct >= guard.entry_pct - 1e-9))
      || !Number.isFinite(frame.session_time) || !Number.isFinite(guard.at)
      || frame.session_time < guard.at - 1.5 || frame.session_time > guard.at + 15
      || !Number.isFinite(frame.fuel_l) || frame.fuel_l < 0
      || (frame.session_time >= guard.at && frame.fuel_l > guard.fuel + .05)) return false;
  if (guard.notice === 'tyre_plan' && frame.declared_wet) return false;
  if (guard.wheels !== undefined) {
    const flags = frame.pit_sv_flags;
    const wheels = Number.isInteger(flags) && flags >= 0 ? flags & 15 : null;
    if (wheels !== guard.wheels) return false;
  }
  // The reason for a box call can change even when the order and line
  // are identical. The server also supplies this decision for a bare call.
  if (wall?.race_plan?.run_id === run && Number.isFinite(wall.fuel_sample_time)
      && wall.fuel_sample_time >= guard.at) {
    if (guard.call && !guard.notice && wall.pit_entry_passed) return false;
    if (guard.call && (wall.fuel_call !== guard.call
        || (wall.fuel_call_save_pct ?? null) !== (guard.save_pct ?? null))) return false;
    if (guard.detail != null && wall.fuel_notices?.[guard.notice] !== guard.detail) return false;
    if (guard.call && guard.litres != null && (wall.fuel_quantity_status !== 'CURRENT'
        || wall.finish_provisional || wall.fuel_recommended_l !== guard.litres
        || !!wall.fuel_next_stop_full !== !!guard.full
        || (wall.finish_crossing_lap ?? null) !== (guard.endpoint ?? null)
        || (wall.own_stops ?? null) !== (guard.own_stops ?? null)
        || (wall.reserve_laps ?? null) !== (guard.reserve ?? null))) return false;
    if (guard.purpose && !sameFuelAnswer(guard, wall)) return false;
  }
  if (guard.litres == null) return true;
  // Only an explicit question asked under the same caution can be read back.
  const caution = guard.purpose ? guard.caution ?? 0 : 0;
  if (![2, 3].includes(frame.track_surface) || (frame.session_flags & 0xC119) !== caution) return false;
  const flags = frame.pit_sv_flags, litres = frame.pit_sv_fuel;
  const planned = Number.isInteger(flags) && flags >= 0 && Number.isFinite(litres) && litres >= 0
    ? ((flags & 16) ? litres : 0) : null;
  return planned === guard.setting;
}

export function currentFuelView(wall, status, game, run, connected, frame) {
  // The ordinary status stream continues when another radio owns the speakers.
  const selected = [wall, status?.connected && status.pit_wall].filter(v => v
    && v.game === game && v.race_plan?.run_id === run && Number.isFinite(v.fuel_sample_time))
    .sort((a, b) => b.fuel_sample_time - a.fuel_sample_time)[0];
  if (!selected) return wall?.fuel_quantity_status ? null : wall;
  if (!connected || !run || frame?.run_id !== run || !Number.isFinite(frame.session_time)
      || Math.abs(frame.session_time - selected.fuel_sample_time) >= 2) return null;
  if (frame.fuel_recheck || (selected.fuel_revision != null && selected.fuel_revision !== frame.fuel_revision)
      || frame.on_pit_road !== false || frame.on_track !== true || frame.is_replay !== false
      || frame.tow_time_s > 0 || !Number.isFinite(frame.fuel_l) || frame.fuel_l < 0
      || (frame.session_time >= selected.fuel_sample_time && Number.isFinite(selected.fuel_l)
        && frame.fuel_l > selected.fuel_l + .05)
      || ![2, 3].includes(frame.track_surface) || frame.session_state !== 4 || (frame.session_flags & 1)) {
    return { ...selected, fuel_recommended_l: null, fuel_quantity_status: frame.on_pit_road ? 'IN_PIT' : 'RECHECK' };
  }
  return selected;
}
