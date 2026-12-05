"""Native slip summaries for the existing offline analysis pipeline."""
from __future__ import annotations

import numpy as np
from slip_angle import continuous_runs, gap_limit, sustained_peak
from slip_curves import VERSION as CURVE_VERSION, curve_band


def corner_summary(trace, entry_pct, apex_pct, exit_pct, *, raw=None, events=None):
    inside = (trace.distance_pct >= entry_pct) & (trace.distance_pct <= exit_pct)
    ids = np.flatnonzero(inside)
    result = dict(provenance=trace.provenance, quality='UNAVAILABLE', peak=None, phases={}, phase_quality={},
                  valid_time_s=0., total_time_s=None, coverage=0., sample_count=int(len(ids)),
                  comparison_eligible=False, coaching_eligible=False, reason_codes=[])
    if len(ids) < 2:
        result['reason_codes'] = ['INCOMPLETE_COVERAGE']
        return result
    lo, hi = int(ids[0]), int(ids[-1])+1
    time, pct = trace.time_s[lo:hi], trace.distance_pct[lo:hi]
    values, direction = trace.relative_deg[lo:hi].copy(), trace.direction[lo:hi]
    values[~inside[lo:hi]] = np.nan
    dt = np.diff(time)
    chronological = np.all(np.isfinite(time)) and np.all(dt > 0) and np.all(np.diff(pct) > 0)
    total = float(time[-1]-time[0]) if chronological else None
    valid_edges = (np.isfinite(values[:-1]) & np.isfinite(values[1:]) & (direction[:-1] == direction[1:])
                   & (dt > 0) & (dt <= gap_limit(trace.nominal_hz)+1e-9))
    valid_time = float(np.sum(dt[valid_edges]))
    coverage = min(1., valid_time/total) if total and total > 0 else 0.
    reasons = sorted(set(str(code) for code in trace.reason[lo:hi] if code))
    directions = set(direction[np.isfinite(values)].tolist())
    if len(directions) != 1:
        reasons.append('DIRECTION_TRANSITION')
    if not chronological or coverage < .9:
        reasons.append('INCOMPLETE_COVERAGE')
    if np.any(dt > gap_limit(trace.nominal_hz)+1e-9):
        reasons.append('TIME_GAP')

    # Raw input and slip must refer to exactly the same native samples. Equal
    # length alone is insufficient after a lap/session reset.
    aligned_raw = (raw is not None and np.shape(raw.time_s)==np.shape(trace.time_s)
                   and np.shape(raw.pct)==np.shape(trace.distance_pct)
                   and np.array_equal(raw.time_s,trace.time_s,equal_nan=True)
                   and np.array_equal(raw.pct,trace.distance_pct,equal_nan=True))
    if aligned_raw:
        aligned_raw=all(np.shape(raw.channels[key])==np.shape(trace.time_s)
                        for key in ('Throttle','Brake') if key in raw.channels)
    if raw is not None and not aligned_raw:
        reasons.append('INPUT_CLOCK_MISMATCH')
    release = (events or {}).get('brake_release') if raw is None or aligned_raw else None
    entry_end = release['pct'] if release and entry_pct <= release['pct'] <= apex_pct else apex_pct
    exit_start = exit_pct
    phase_method = 'position_fallback_v1'
    if (aligned_raw and 'Throttle' in raw.channels and 'Brake' in raw.channels
            and np.shape(raw.channels['Throttle'])==np.shape(trace.time_s)
            and np.shape(raw.channels['Brake'])==np.shape(trace.time_s)):
        throttle = raw.channels['Throttle'][lo:hi]
        eligible = np.where((pct >= apex_pct) & (pct <= exit_pct) & (throttle >= .2), throttle, np.nan)
        for a, b in continuous_runs(time, eligible, max_gap=gap_limit(trace.nominal_hz)):
            if time[b-1]-time[a] >= .2-1e-9:
                exit_start = max(apex_pct, float(pct[a])); break
        phase_method = 'native_input_phase_v1'
    phase = np.where(pct < entry_end, 0, np.where(pct < exit_start, 1, 2))
    phase_peaks = []
    missing_phase = False
    for code, name, begin, finish in ((0, 'entry', entry_pct, entry_end),
                                       (1, 'mid', entry_end, exit_start), (2, 'exit', exit_start, exit_pct)):
        if finish <= begin:
            continue
        masked = np.where(phase == code, values, np.nan)
        peak = sustained_peak(time, masked, nominal_hz=trace.nominal_hz, segments=direction)
        result['phases'][name] = peak.as_dict() if peak else None
        # Independent phase coverage allows a complete exit to remain useful
        # when entry was only partially observed. These are sample/definition
        # boundaries, never a claim that the physical corner is calibrated.
        phase_ids = np.flatnonzero(phase == code)
        phase_time, phase_values = time[phase_ids], values[phase_ids]
        phase_directions = direction[phase_ids]
        phase_dt = np.diff(phase_time)
        ordered = (len(phase_ids) >= 2 and np.all(np.isfinite(phase_time))
                   and np.all(phase_dt > 0) and np.all(np.diff(pct[phase_ids]) > 0))
        phase_total = float(phase_time[-1]-phase_time[0]) if ordered else None
        phase_edges = (np.isfinite(phase_values[:-1]) & np.isfinite(phase_values[1:])
            & (phase_directions[:-1] == phase_directions[1:])
            & (phase_dt > 0) & (phase_dt <= gap_limit(trace.nominal_hz)+1e-9))
        phase_valid = float(np.sum(phase_dt[phase_edges]))
        phase_coverage = min(1., phase_valid/phase_total) if phase_total else 0.
        before = np.flatnonzero(trace.distance_pct <= begin)
        after = np.flatnonzero(trace.distance_pct >= finish)
        bracket_complete = False
        if len(before) and len(after) and before[-1] < after[0]:
            boundary_dt = np.diff(trace.time_s[before[-1]:after[0]+1])
            boundary_pct = trace.distance_pct[before[-1]:after[0]+1]
            bracket_complete = bool(np.all(np.isfinite(boundary_dt))
                and np.all(boundary_dt > 0) and np.all(boundary_dt <= gap_limit(trace.nominal_hz)+1e-9)
                and np.all(np.diff(boundary_pct) > 0))
        phase_reasons = trace.reason[lo:hi][phase_ids]
        phase_complete = bool(peak and ordered and bracket_complete and phase_coverage >= .9
            and not any(phase_reasons)
            and len(set(phase_directions[np.isfinite(phase_values)].tolist())) == 1)
        result['phase_quality'][name] = dict(sample_count=int(len(phase_ids)),
            total_time_s=phase_total, valid_time_s=phase_valid, coverage=phase_coverage,
            window_complete=bracket_complete, complete=phase_complete)
        if peak:
            phase_peaks.append((peak, name))
        elif np.count_nonzero(phase == code) > 1 and time[phase == code][-1]-time[phase == code][0] >= .3:
            missing_phase = True
    if missing_phase:
        reasons.append('INCOMPLETE_PHASE')
    best = max(phase_peaks, key=lambda pair: (pair[0].value_deg, -pair[0].start_s)) if phase_peaks else None
    if best:
        result['peak'] = dict(**best[0].as_dict(), phase=best[1], center_s=(best[0].start_s+best[0].end_s)/2)
    else:
        reasons.append('NO_SUSTAINED_WINDOW')
    result.update(quality='MODEL_ESTIMATE' if not reasons else 'PARTIAL' if best else 'UNAVAILABLE',
                  valid_time_s=valid_time, total_time_s=total, coverage=coverage, phase_method=phase_method,
                  comparison_eligible=bool(best and not reasons), reason_codes=sorted(set(reasons)),
                  max_gap_s=float(np.max(dt)) if chronological else None)
    return result


def offline_reference(analyzer, target_grid, corner, window):
    """One file/run only. Unknown traffic and stability remain explicitly unknown."""
    from analysis_numeric import canonical_hash
    from slip_learning import personal_band
    telemetry = analyzer.telemetry
    from analysis_lap_identity import grid_lap,lap_key
    target_lap = grid_lap(analyzer,target_grid)
    if target_lap is None or not target_lap.valid or window is None:
        return None
    cache = getattr(analyzer, '_slip_reference_cache', None)
    if cache is None:
        analyzer._slip_reference_cache = cache = {}
    key = (CURVE_VERSION, lap_key(target_lap), corner['entry_pct'], corner['apex_pct'], corner['exit_pct'], window['id'])
    if key in cache:
        return cache[key]
    # Restrict to the same uninterrupted run; do not guess tyre or repair history.
    barrier = max((lap.end_idx for lap in telemetry.laps if lap.end_idx < target_lap.start_idx
                   and (lap.pit_samples or not lap.valid)), default=-1)
    candidates = [lap for lap in telemetry.laps if lap.valid and barrier < lap.start_idx <= target_lap.start_idx][-121:]
    scope = canonical_hash([telemetry.metadata.get('car_path'), telemetry.setup, window,
                            corner['entry_pct'], corner['apex_pct'], corner['exit_pct'], barrier])

    def record(lap):
        grid = analyzer._lap_grid(lap)
        distance = grid['distance_pct']
        indices = [int(np.clip(np.searchsorted(distance, corner[k]), 0, len(distance)-1))
                   for k in ('entry_pct', 'apex_pct', 'exit_pct')]
        metrics = analyzer._corner_metrics(grid, *indices)
        summary = metrics.get('slip') or {}
        native = analyzer._slip_for_lap(lap)
        if native is None:
            return None
        lo, hi = np.searchsorted(distance, [window['start_pct'], window['end_pct']])
        hi = min(int(hi), len(distance)-1); lo = int(lo)
        times = grid['time_s'][lo:hi+1]
        speeds = grid.get('Speed', np.full(len(distance), np.nan))[lo:hi+1]
        outcome_ok = len(times) > 1 and np.all(np.isfinite(times)) and np.all(np.diff(times) > 0) and np.all(np.isfinite(speeds))
        native_mask = ((native.distance_pct >= window['start_pct']) & (native.distance_pct <= window['end_pct']))
        native_times = native.time_s[native_mask]
        outcome_ok = bool(outcome_ok and len(native_times) > 1 and np.all(np.diff(native_times) > 0)
                          and np.all(np.diff(native_times) <= gap_limit(native.nominal_hz)+1e-9))
        span = slice(lap.start_idx, lap.end_idx+1)
        def observed(names, units=None, constant=False):
            for name in names:
                header = telemetry.variables.get(name)
                if name not in telemetry.channels or header is None or (units and header.unit not in units):
                    continue
                values = telemetry.channels[name][span][native_mask]
                if not len(values) or not np.all(np.isfinite(values)):
                    return None
                if constant and np.max(values)-np.min(values) > 1e-5:
                    return None
                return float(np.median(values))
            return None
        controls = {name: observed((name,), constant=True) for name in ('dcBrakeBias', 'dcABS', 'dcTractionControl')
                    if name in telemetry.channels}
        geometry_key = {k: v for k, v in native.provenance['geometry'].items() if k != 'offset_sensitivity_max_deg_per_m'}
        # The peak phase must be identical, not chosen anew to improve agreement.
        peak = summary.get('peak') or {}
        return dict(id=f'{lap.lap_number}:{window["id"]}', lap=lap.lap_number, ordinal=lap.start_idx,
                    scope=canonical_hash([scope, geometry_key, peak.get('phase'), native.provenance['version']]),
                    eligible=bool(summary.get('comparison_eligible') and outcome_ok),
                    peak_deg=peak.get('value_deg'), time_s=float(times[-1]-times[0]) if outcome_ok else None,
                    end_speed=float(speeds[-1]) if outcome_ok else None,
                    entry_speed=float(grid['Speed'][indices[0]]) if 'Speed' in grid else None,
                    fuel=observed(('FuelLevel',), ('l', 'L')), temp=observed(('TrackTempCrew', 'TrackTemp'), ('C',)),
                    compound=observed(('PlayerTireCompound', 'TireCompound'), constant=True),
                    wet=observed(('TrackWetness',), constant=True), controls=controls,
                    corrections=metrics.get('steering_corrections'), relifts=metrics.get('throttle_relifts'),
                    settling_s=None, outcome_window={k: window[k] for k in ('kind', 'members', 'start_pct', 'end_pct')})
    target = record(target_lap)
    rows = [row for lap in candidates if lap.lap_number != target_lap.lap_number and (row := record(lap)) is not None]
    result = personal_band(target, rows) if target else None
    if result and result.get('status') in ('within', 'above', 'below'):
        selected = set(result.get('support_ids', ()))
        supports = [(f'{lap.lap_number}:{window["id"]}', analyzer._slip_for_lap(lap))
                    for lap in candidates if lap.lap_number != target_lap.lap_number
                    and f'{lap.lap_number}:{window["id"]}' in selected]
        result['curve_reference_band'] = curve_band(analyzer._slip_for_lap(target_lap), supports,
            start_pct=corner['entry_pct'], end_pct=corner['exit_pct'], track_length_m=analyzer.track_length_m)
    cache[key] = result
    return result
