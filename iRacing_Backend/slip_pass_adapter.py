"""Pure native IBT-to-pass adapter; unverified observations never enable learning.

No game, file, worker, profile or audio I/O. The caller proves the occurrence
anchor; input SessionTime is never mistaken for a Unix timestamp.
"""
from __future__ import annotations

from collections import Counter
import re
from types import SimpleNamespace
import numpy as np

from corner_events import raw_lap, corner_events
from driving_observations import windows
from slip_analysis import corner_summary
from slip_angle import gap_limit, number
from slip_history import CHECKS, NUMERIC, MAX_ROWS, clean_pass, digest
from slip_inputs import iracing_native
from slip_measurements import VERSION as MEASUREMENT_VERSION, measure_inputs
from coaching_evidence import OPTIONAL_UNITS as EVIDENCE_UNITS, verified_optional

VERSION = 'slip_native_pass_v2'
MAX_CORNERS = 128
MAX_LAPS = 120
MAX_OBSERVATIONS = 1800
CORE_UNITS = {'SessionTime': ('s',), 'LapDistPct': ('%',), 'VelocityX': ('m/s',),
              'VelocityY': ('m/s',), 'YawRate': ('rad/s',)}
OPTIONAL_UNITS = {**EVIDENCE_UNITS, 'Speed': ('m/s',), 'Brake': ('%',), 'Throttle': ('%',),
                  'SteeringWheelAngle': ('rad',), 'FuelLevel': ('l', 'L'),
                  'VertAccel': ('m/s^2',),
                  **{f'{wheel}shockDefl': ('m',) for wheel in ('LF','RF','LR','RR')},
                  'TrackTempCrew': ('C',), 'TrackTemp': ('C',),
                  'PlayerTireCompound': ('',), 'TireCompound': ('',),
                  'TrackWetness': ('irsdk_TrackWetness', ''), 'dcBrakeBias': ('%', ''),
                  'dcABS': ('',), 'dcTractionControl': ('',),
                  'PlayerCarMyIncidentCount': ('',), 'SessionTick': ('',), 'SessionNum': ('',)}


def _channel(telemetry, name, units):
    header = telemetry.variables.get(name)
    values = telemetry.channels.get(name)
    if (header is None or type(getattr(header, 'count', None)) is not int or header.count != 1
            or getattr(header, 'unit', None) not in units
            or values is None or np.ndim(values) != 1 or np.asarray(values).dtype.kind not in 'fiu'
            or len(values) != len(telemetry.channels.get('SessionTime', ()))):
        return None
    values = np.asarray(values, dtype=float)
    # iRacing also records percent points without a unit. Reject ambiguous fractions.
    if name == 'dcBrakeBias' and header.unit == '':
        return np.where((values > 1) & (values <= 100), values, np.nan)
    return values


def _hash(value):
    try:
        return digest(value)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def _result(rows, observations, reasons):
    return dict(version=VERSION, measurement_version=MEASUREMENT_VERSION, rows=rows, observations=observations,
                reason_codes=sorted(set(reasons)), learning_eligible=False,
                live_enabled=False, aggregation='NON_ADDITIVE_INDIVIDUAL_WINDOWS')


def _window(raw, start, end):
    """Bracket both fixed boundaries with native samples; do not interpolate."""
    inside = np.flatnonzero(np.isfinite(raw.pct) & (raw.pct >= start) & (raw.pct <= end))
    if not len(inside):
        return None, ['OUTCOME_WINDOW_MISSING']
    left, right = int(inside[0]), int(inside[-1])
    if raw.pct[left] > start:
        left -= 1
    if raw.pct[right] < end:
        right += 1
    if left < 0 or right >= len(raw.pct) or not raw.pct[left] <= start < end <= raw.pct[right]:
        return None, ['OUTCOME_WINDOW_PARTIAL']
    sl = slice(left, right+1)
    time, distance = raw.time_s[sl], raw.pct[sl]
    if (len(time) < 2 or not np.all(np.isfinite(time)) or not np.all(np.isfinite(distance))
            or np.any(np.diff(time) <= 0) or np.any(np.diff(distance) <= 0)):
        return (left, right), ['OUTCOME_CLOCK_OR_DISTANCE_RESET']
    if (np.any(np.diff(time) > 1.5*raw.tick_s+1e-9)
            or np.any(np.diff(distance)*raw.track_length_m > 25.)):
        return (left, right), ['OUTCOME_SAMPLE_GAP']
    if time[-1]-time[0] > 3600:
        return (left, right), ['OUTCOME_WINDOW_TOO_LONG']
    return (left, right), []


def _observed(channels, name, span, window, *, constant=False):
    values = channels.get(name)
    if values is None or window is None:
        return None
    left, right = window
    selected = values[span][left:right+1]
    if not len(selected) or not np.all(np.isfinite(selected)):
        return None
    if constant and np.ptp(selected) > 1e-5:
        return None
    return float(np.median(selected))


def build_passes(telemetry, corners, *, session_key, occurrence_offset_s=None,
                 boundaries_verified=False, occurrence_range_s=None):
    """Return normalized pass rows plus separately retained observation evidence.

    Only individual corner windows are used. Native boundary brackets and their
    uncertainty are retained; phase summaries reuse the existing sustained peak
    and verified input-event definitions. Unknown safety/stability stays unknown.
    """
    reasons, rows, observations = set(), [], []
    session_verified = isinstance(session_key, str) and re.fullmatch('[0-9a-f]{64}', session_key) is not None
    if session_key is not None and not session_verified:
        return _result([], [], ['SESSION_KEY_INVALID'])
    if not session_verified:
        reasons.add('SESSION_KEY_MISSING')
    if (telemetry.metadata.get('game') or 'iracing').lower() != 'iracing':
        return _result([], [], ['SOURCE_UNSUPPORTED'])
    if not isinstance(corners, (list, tuple)) or len(corners) > MAX_CORNERS:
        return _result([], [], ['CORNER_LIMIT_OR_FORMAT'])
    length = number(telemetry.metadata.get('track_length_m'))
    if length is None or length <= 0:
        return _result([], [], ['TRACK_LENGTH_MISSING'])
    if telemetry.metadata.get('track_length_source') == 'UNCONFIRMED':
        boundaries_verified = False
        reasons.add('TRACK_LENGTH_UNCONFIRMED')
    try:
        gap_limit(telemetry.tick_rate)
    except (ValueError, TypeError):
        return _result([], [], ['SOURCE_RATE_INVALID'])
    native = {name: _channel(telemetry, name, units) for name, units in {**CORE_UNITS, **OPTIONAL_UNITS}.items()}
    if any(native[name] is None for name in CORE_UNITS):
        return _result([], [], ['SOURCE_CHANNEL_OR_UNIT_UNVERIFIED'])
    native = {name: values for name, values in native.items() if values is not None}
    for name in EVIDENCE_UNITS:
        value = verified_optional(telemetry, name)
        if value is not None:
            native[name] = value
    # Pass only verified inputs into event/phase calculations. Geometry's reader
    # uses the original native channels, whose core contract was checked above.
    analyzer = SimpleNamespace(channels=native, telemetry=telemetry, track_length_m=length)
    definitions, duplicates = {}, set()
    for corner in corners:
        if not isinstance(corner, dict):
            reasons.add('CORNER_DEFINITION_INVALID'); continue
        identifier = corner.get('id')
        values = [number(corner.get(key)) for key in ('entry_pct', 'apex_pct', 'exit_pct')]
        if (not isinstance(identifier, (str, int)) or isinstance(identifier, bool) or not 0 < len(str(identifier)) <= 96
                or any(value is None for value in values) or not 0 <= values[0] < values[1] < values[2] <= 1):
            reasons.add('CORNER_DEFINITION_INVALID'); continue
        cleaned = dict(id=str(identifier), entry_pct=values[0], apex_pct=values[1], exit_pct=values[2])
        if cleaned['id'] in definitions and definitions[cleaned['id']] != cleaned:
            duplicates.add(cleaned['id'])
        definitions[cleaned['id']] = cleaned
    if duplicates:
        reasons.add('CORNER_ID_CONFLICT')
        definitions = {key: value for key, value in definitions.items() if key not in duplicates}
    outcomes = [item for item in windows(list(definitions.values()), length) if item['kind'] == 'corner']
    offset = number(occurrence_offset_s)
    if offset is None:
        reasons.add('OCCURRENCE_ANCHOR_MISSING')
    anchor_range = None
    if occurrence_range_s is not None:
        if (not isinstance(occurrence_range_s, (tuple, list)) or len(occurrence_range_s) != 2
                or any(number(value) is None for value in occurrence_range_s)
                or not occurrence_range_s[0] <= occurrence_range_s[1]):
            reasons.add('ANCHOR_RANGE_INVALID')
            offset = None
        else:
            anchor_range = tuple(float(value) for value in occurrence_range_s)
    scope = digest(['iracing', telemetry.metadata.get('car_path'), telemetry.metadata.get('car_platform_id'),
                    telemetry.metadata.get('track_path'), telemetry.metadata.get('track_platform_id'),
                    telemetry.metadata.get('track_config')])
    setup = _hash(telemetry.setup) if isinstance(telemetry.setup, dict) and telemetry.setup else None
    laps = list(telemetry.laps)
    if len(laps) > MAX_LAPS:
        reasons.add('LAP_LIMIT'); laps = laps[-MAX_LAPS:]
    segments_by_lap = {}
    for lap in laps:
        if (type(getattr(lap, 'lap_number', None)) is not int
                or not 0 <= lap.start_idx < lap.end_idx < len(native['SessionTime'])):
            continue
        stamps = native['SessionTime'][lap.start_idx:lap.end_idx+1]
        finite_stamps = stamps[np.isfinite(stamps)]
        overlaps_anchor = (anchor_range is None or not len(finite_stamps)
                           or max(finite_stamps) >= anchor_range[0] and min(finite_stamps) <= anchor_range[1])
        if overlaps_anchor:
            segments_by_lap.setdefault(lap.lap_number, set()).add((lap.start_idx, lap.end_idx))
    ambiguous_laps = {lap for lap, segments in segments_by_lap.items() if len(segments) > 1}
    if ambiguous_laps:
        reasons.add('DUPLICATE_LAP_SEGMENT')
    for lap in laps:
        lap_number = getattr(lap, 'lap_number', None)
        if (type(lap_number) is not int or not 0 <= lap_number <= 100000
                or not 0 <= lap.start_idx < lap.end_idx < len(native['SessionTime'])):
            reasons.add('LAP_BOUNDS_INVALID'); continue
        span = slice(lap.start_idx, lap.end_idx+1)
        raw = raw_lap(analyzer, lap)
        trace = iracing_native(telemetry, lap)  # exactly once per lap
        if raw is None or trace is None:
            reasons.add('NATIVE_TRACE_UNAVAILABLE'); continue
        lap_reasons = set()
        invalid = lap.valid is False
        provisional = lap.valid is not True or lap.complete is not True or boundaries_verified is not True
        if lap.valid is not True:
            lap_reasons.add('LAP_INVALID_OR_UNCONFIRMED')
        if lap.complete is not True:
            lap_reasons.add('LAP_PARTIAL')
        if boundaries_verified is not True:
            lap_reasons.add('CORNER_BOUNDARIES_UNVERIFIED')
        if not session_verified:
            lap_reasons.add('SESSION_KEY_MISSING')
        if lap_number in ambiguous_laps:
            lap_reasons.add('DUPLICATE_LAP_SEGMENT')
        if (not np.all(np.isfinite(raw.time_s)) or not np.all(np.isfinite(raw.pct))
                or np.any(np.diff(raw.time_s) < 0) or np.any(np.diff(raw.pct) < 0)):
            lap_reasons.add('LAP_CLOCK_OR_DISTANCE_RESET'); invalid = True
        elif np.any(np.diff(raw.time_s) == 0):
            # Keep independent windows observable. The affected native bracket
            # is rejected locally by _window and the sustained-peak machinery.
            lap_reasons.add('LAP_HAS_REPEATED_TIMESTAMP')
        incidents = native.get('PlayerCarMyIncidentCount')
        if incidents is None or not np.all(np.isfinite(incidents[span])):
            lap_reasons.add('INCIDENT_STATE_UNVERIFIED'); provisional = True
        elif np.any(np.diff(incidents[span]) > 0):
            lap_reasons.add('INCIDENT_INCREASE'); invalid = True
        elif np.any(np.diff(incidents[span]) < 0):
            lap_reasons.add('INCIDENT_COUNTER_RESET'); invalid = True
        for channel in ('SessionTick', 'SessionNum'):
            sequence = native.get(channel)
            if sequence is None:
                lap_reasons.add('SOURCE_SEQUENCE_UNVERIFIED'); provisional = True
            elif (not np.all(np.isfinite(sequence[span]))
                    or np.any(np.diff(sequence[span]) <= 0 if channel == 'SessionTick' else np.diff(sequence[span]) != 0)):
                lap_reasons.add('SOURCE_SEQUENCE_RESET'); invalid = True
        shape = trace.provenance['geometry']
        geometry_key = {key: value for key, value in shape.items() if key != 'offset_sensitivity_max_deg_per_m'}
        geometry_hash = _hash(geometry_key)
        if geometry_hash is None:
            reasons.add('GEOMETRY_PROVENANCE_INVALID'); continue
        calibration_hash = digest([trace.provenance['version'], trace.provenance['coordinate_version'],
                                   MEASUREMENT_VERSION, 'ORIGIN_UNVERIFIED'])
        for window in outcomes:
            if len(observations) >= MAX_OBSERVATIONS:
                reasons.add('OBSERVATION_LIMIT'); break
            corner = definitions[window['members'][0]]
            corner_reasons = set(lap_reasons)
            events = corner_events(raw, corner['entry_pct'], corner['apex_pct'], corner['exit_pct'])
            summary = corner_summary(trace, corner['entry_pct'], corner['apex_pct'], corner['exit_pct'], raw=raw, events=events)
            summary['provenance'] = dict(summary['provenance'], input_measurement_version=MEASUREMENT_VERSION)
            bracket, failures = _window(raw, window['start_pct'], window['end_pct'])
            corner_reasons.update(failures)
            corner_reasons.update(summary['reason_codes'])
            corner_reasons.update(('ORIGIN_UNVERIFIED', 'GEOMETRY_UNVERIFIED', 'TRAJECTORY_UNVERIFIED',
                                   'INPUTS_NOT_ISOLATED', 'TRAFFIC_UNVERIFIED', 'DAMAGE_STATE_UNVERIFIED',
                                   'TYRE_EPOCH_UNVERIFIED', 'STABILITY_UNVERIFIED', 'TURNIN_UNVERIFIED'))
            if setup is None:
                corner_reasons.add('SETUP_UNVERIFIED')
            full = bracket is not None and not failures
            outcome_start = float(raw.time_s[bracket[0]]) if bracket and np.isfinite(raw.time_s[bracket[0]]) else None
            outcome_end = float(raw.time_s[bracket[1]]) if bracket and np.isfinite(raw.time_s[bracket[1]]) else None
            anchored = (session_verified and offset is not None and lap_number not in ambiguous_laps
                        and outcome_start is not None and outcome_end is not None)
            if anchored and anchor_range is not None and not anchor_range[0] <= outcome_start < outcome_end <= anchor_range[1]:
                corner_reasons.add('ANCHOR_RANGE_EXCEEDED'); anchored = False
            if not anchored and offset is None:
                corner_reasons.add('OCCURRENCE_ANCHOR_MISSING')
            conditions = {key: None for key in NUMERIC['conditions']}
            for key, names in (('fuel', ('FuelLevel',)), ('temp', ('TrackTempCrew', 'TrackTemp')),
                               ('compound', ('PlayerTireCompound', 'TireCompound')), ('wet', ('TrackWetness',))):
                for name in names:
                    if name in native:
                        conditions[key] = _observed(native, name, span, bracket, constant=key in ('compound', 'wet'))
                        break
            controls = {key: _observed(native, name, span, bracket, constant=True)
                        for key, name in (('bb', 'dcBrakeBias'), ('abs', 'dcABS'), ('tc', 'dcTractionControl'))}
            for group, values in (('conditions', conditions), ('controls', controls)):
                for key, value in values.items():
                    lo, hi = NUMERIC[group][key]
                    if value is not None and not lo <= value <= hi:
                        values[key] = None
            if any(value is None for value in conditions.values()):
                corner_reasons.add('CONDITIONS_UNVERIFIED')
            if any(value is None for value in controls.values()):
                corner_reasons.add('CONTROLS_UNVERIFIED')
            metrics = {key: None for key in NUMERIC['metrics']}
            input_measurements = None
            if full:
                input_measurements = measure_inputs(raw, corner, window)
                metrics.update(input_measurements['metrics'])
                corner_reasons.update(input_measurements['reason_codes'])
                left, right = bracket
                metrics['time_s'] = outcome_end-outcome_start
                metrics['time_error_s'] = float((raw.time_s[left+1]-raw.time_s[left])+(raw.time_s[right]-raw.time_s[right-1]))
                speed = raw.channels.get('Speed')
                if speed is not None and np.all(np.isfinite(speed[left:right+1])):
                    metrics['end_speed'] = float(speed[right])
                    entered = np.flatnonzero((raw.pct[left:right+1] >= corner['entry_pct']))
                    if len(entered):
                        metrics['entry_speed'] = float(speed[left+int(entered[0])])
            checks = dict.fromkeys(CHECKS, False)
            checks.update(source_verified=True, full_window=full and boundaries_verified is True)
            validity = 'INVALID' if invalid or any(code in corner_reasons for code in
                         ('OUTCOME_CLOCK_OR_DISTANCE_RESET', 'OUTCOME_SAMPLE_GAP', 'TIME_GAP', 'OFF_TRACK_OR_PIT', 'REVERSE')) else 'PROVISIONAL' if provisional or not full or not summary['comparison_eligible'] else 'VALID'
            phases, emitted = [], 0
            for phase, peak in summary['phases'].items():
                if peak is None:
                    continue
                phase_metrics = dict(metrics, peak_deg=peak['value_deg'])
                phases.append(dict(phase=phase, peak=peak, metrics=phase_metrics))
                if not anchored or not outcome_start < outcome_end or len(rows) >= MAX_ROWS:
                    if len(rows) >= MAX_ROWS:
                        corner_reasons.add('ROW_LIMIT')
                    continue
                candidate = dict(game='iracing', source='IRACING_IBT', method='body_rear_v1', phase=phase,
                                 validity=validity, lap=lap_number, start_s=offset+outcome_start, end_s=offset+outcome_end,
                                 session=session_key, scope=scope, corner=digest([VERSION, corner]),
                                 window=digest([VERSION, window]), geometry=geometry_hash,
                                 calibration=digest([calibration_hash,(input_measurements or {}).get('measurement_basis')]),
                                 tyre_epoch=digest([session_key, lap_number, 'UNKNOWN_TYRE_EPOCH']),
                                 setup=setup, checks=checks, conditions=conditions, controls=controls, metrics=phase_metrics)
                cleaned = clean_pass(candidate)
                if cleaned is None:
                    corner_reasons.add('OCCURRENCE_OR_ROW_INVALID')
                else:
                    rows.append(cleaned); emitted += 1
            observations.append(dict(lap=lap_number, segment_start_idx=int(lap.start_idx),
                                     segment_end_idx=int(lap.end_idx), corner_id=corner['id'], corner_definition=corner,
                                     window_definition=window, summary=summary, phases=phases,
                                     native_start_s=outcome_start, native_end_s=outcome_end,
                                     validity=validity, checks=checks, conditions=conditions, controls=controls,
                                     metrics=metrics, input_measurements=input_measurements,
                                     reason_codes=sorted(corner_reasons), row_count=emitted,
                                     learning_eligible=False, live_enabled=False))
            reasons.update(corner_reasons)
    return _result(rows, observations, reasons)
