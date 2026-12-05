"""Read-only occurrence-time anchor from a bounded, matching live capture.

The returned wall-clock offset applies only inside the explicitly matched
session-time range. It never establishes physical slip accuracy or live safety.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import uuid

import numpy as np

from slip_history import digest, finite

MAX_BYTES = 128 * 1024 * 1024
MAX_ROWS = 120_000
MAX_LINE_BYTES = 65_536
MAX_IBT_ROWS = 2_000_000
MAX_CLOCK_SPREAD_S = .25
MAX_SOURCE_GAP_S = .25
TIME_TOLERANCE_S = 1e-5
DISTANCE_TOLERANCE = 1e-4
UNITS = {'SessionTime': 's', 'SessionTick': '', 'SessionNum': '', 'Lap': '',
         'LapDistPct': '%', 'VelocityX': 'm/s', 'VelocityY': 'm/s', 'YawRate': 'rad/s'}
LIVE_UNITS = {k: UNITS[k] for k in ('SessionTime', 'SessionTick', 'VelocityX', 'VelocityY', 'YawRate')}
RAW = (('vx_mps', 'VelocityX', 1e-4), ('vy_mps', 'VelocityY', 1e-4),
       ('yaw_left_radps', 'YawRate', 1e-6))


class _Withheld(ValueError):
    pass


def _require(value, reason):
    if not value:
        raise _Withheld(reason)


def _integer(value):
    number = finite(value)
    return int(number) if number is not None and number.is_integer() and 0 <= number <= 2**53 else None


def _id(value):
    if type(value) is int and value >= 0:
        return str(value)
    if isinstance(value, str) and len(value) <= 128 and value == value.strip() and value.isprintable():
        return value
    return ''


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _Withheld('CAPTURE_DUPLICATE_JSON_KEY')
        out[key] = value
    return out


def _decode(line):
    value = json.loads(line.decode('utf-8'), object_pairs_hook=_unique_pairs)
    _require(isinstance(value, dict), 'CAPTURE_INVALID_ROW')
    return value


def _expected_identity(telemetry):
    info = getattr(telemetry, 'session_info', None)
    _require(isinstance(info, dict), 'IBT_IDENTITY_MISSING')
    weekend, drivers = info.get('WeekendInfo'), info.get('DriverInfo')
    _require(isinstance(weekend, dict) and isinstance(drivers, dict), 'IBT_IDENTITY_MISSING')
    entries = drivers.get('Drivers')
    _require(isinstance(entries, list), 'IBT_IDENTITY_MISSING')
    player = drivers.get('DriverCarIdx')
    _require(type(player) is int and player >= 0, 'IBT_PLAYER_MISSING')
    own = [v for v in entries if isinstance(v, dict) and v.get('CarIdx') == player]
    _require(len(own) == 1, 'IBT_PLAYER_AMBIGUOUS')
    own = own[0]
    return dict(session_id=_id(weekend.get('SessionID')), subsession_id=_id(weekend.get('SubSessionID')),
                track_id=_id(weekend.get('TrackID')), track_path=_id(weekend.get('TrackName')),
                track_config=_id(weekend.get('TrackConfigName')),
                car_id=_id(own.get('CarID')), car_path=_id(own.get('CarPath')))


def _identity(value, expected):
    _require(isinstance(value, dict) and value.get('game') == 'iracing', 'CAPTURE_IDENTITY_MISSING')
    actual = {key: _id(value.get(key)) for key in expected}
    for key in ('track_id', 'track_path', 'car_id', 'car_path'):
        _require(actual[key] and expected[key] and actual[key] == expected[key], 'CAPTURE_IDENTITY_MISMATCH')
    _require(actual['track_config'] == expected['track_config'], 'CAPTURE_LAYOUT_MISMATCH')
    verified = True
    for key in ('session_id', 'subsession_id'):
        present = actual[key] not in ('', '0') and expected[key] not in ('', '0')
        _require(not present or actual[key] == expected[key], 'CAPTURE_SESSION_MISMATCH')
        verified = verified and present
    return actual, verified


def _capture_rows(path, expected):
    before = path.stat()
    _require(0 < before.st_size <= MAX_BYTES, 'CAPTURE_SIZE_LIMIT')
    rows, run, identity, session, verified = [], None, None, None, False
    with path.open('rb') as stream:
        line = stream.readline(MAX_LINE_BYTES+1)
        consumed = len(line)
        _require(len(line) <= MAX_LINE_BYTES, 'CAPTURE_LINE_LIMIT')
        header = _decode(line)
        _require(header.get('type') == 'header' and header.get('format') == 'slip-source-capture'
                 and type(header.get('version')) is int and header['version'] == 1
                 and header.get('game') == 'iracing'
                 and header.get('capture_method') == 'EXISTING_LIVE_TELEMETRY', 'CAPTURE_HEADER_UNSUPPORTED')
        started = header.get('started_utc')
        _require(isinstance(started, str), 'CAPTURE_WALL_CLOCK_MISSING')
        start = datetime.fromisoformat(started.replace('Z', '+00:00'))
        _require(start.utcoffset() is not None, 'CAPTURE_WALL_CLOCK_MISSING')
        start_s = start.timestamp()
        limit = finite(header.get('duration_limit_s'))
        _require(limit is not None and 1 <= limit <= 3600, 'CAPTURE_DURATION_INVALID')
        while line := stream.readline(MAX_LINE_BYTES+1):
            consumed += len(line)
            _require(consumed <= MAX_BYTES and len(line) <= MAX_LINE_BYTES, 'CAPTURE_SIZE_OR_LINE_LIMIT')
            row = _decode(line)
            _require(row.get('type') == 'sample', 'CAPTURE_UNEXPECTED_ROW')
            _require(len(rows) < MAX_ROWS, 'CAPTURE_ROW_LIMIT')
            run_value = row.get('run_id')
            _require(isinstance(run_value, str) and len(run_value) <= 36, 'CAPTURE_RUN_INVALID')
            canonical_run = str(uuid.UUID(run_value))
            _require(run is None or run == canonical_run, 'CAPTURE_MULTIPLE_RUNS')
            run = canonical_run
            current_identity, current_verified = _identity(row.get('identity'), expected)
            _require(identity is None or identity == current_identity, 'CAPTURE_IDENTITY_CHANGED')
            identity, verified = current_identity, current_verified
            sample = row.get('sample')
            _require(isinstance(sample, dict), 'CAPTURE_SAMPLE_INVALID')
            observation = sample.get('slip_observation')
            _require(isinstance(observation, dict) and observation.get('source') == 'IRACING_LIVE'
                     and observation.get('coordinate_version') == 'iracing_forward_left_v1'
                     and observation.get('session_epoch') == run_value
                     and type(observation.get('source_contract_version')) is int
                     and observation['source_contract_version'] == 1, 'CAPTURE_SOURCE_UNVERIFIED')
            units, counts = observation.get('channel_units'), observation.get('unit_counts')
            _require(isinstance(units, dict) and isinstance(counts, dict)
                     and all(units.get(k) == u and type(counts.get(k)) is int and counts[k] == 1
                             for k, u in LIVE_UNITS.items()), 'CAPTURE_UNITS_UNVERIFIED')
            stamp, wall, received = (finite(sample.get('session_time')), finite(sample.get('wall_time')),
                                     finite(observation.get('received_monotonic_s')))
            _require(stamp is not None and stamp >= 0 and wall is not None and wall >= 0
                     and received is not None and received >= 0
                     and finite(observation.get('timestamp_s')) == stamp, 'CAPTURE_CLOCK_MISSING_OR_MIXED')
            _require(start_s-2 <= wall <= start_s+limit+10, 'CAPTURE_WALL_CLOCK_OUTSIDE_RUN')
            _require(sample.get('on_track') is True and sample.get('is_replay') is False,
                     'CAPTURE_NOT_CURRENT_DRIVING')
            num, lap, tick = (_integer(sample.get('session_num')), _integer(sample.get('lap_number')),
                               _integer(observation.get('sample_seq')))
            distance = finite(sample.get('distance_pct'))
            values = [finite(observation.get(key)) for key, _, _ in RAW]
            _require(num is not None and lap is not None and tick is not None
                     and distance is not None and 0 <= distance <= 1
                     and all(v is not None for v in values), 'CAPTURE_MEASUREMENT_MISSING')
            _require(_integer(row['identity'].get('session_num')) == num, 'CAPTURE_SESSION_MISMATCH')
            _require(session is None or session == num, 'CAPTURE_MULTIPLE_SESSIONS')
            session = num
            if rows:
                prior = rows[-1]
                _require(stamp > prior[0] and wall > prior[1] and received > prior[2]
                         and tick > prior[3] and lap >= prior[4], 'CAPTURE_CLOCK_REWIND_OR_DUPLICATE')
                _require(stamp-prior[0] <= MAX_SOURCE_GAP_S, 'CAPTURE_SOURCE_GAP')
            rows.append((stamp, wall, received, tick, lap, distance, *values))
    after = path.stat()
    _require((before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns), 'CAPTURE_CHANGED_DURING_READ')
    _require(len(rows) >= 3, 'CAPTURE_TOO_FEW_SAMPLES')
    return np.asarray(rows, dtype=float), run, session, verified


def _anchor(telemetry, capture_path):
    metadata = getattr(telemetry, 'metadata', {})
    _require(isinstance(metadata, dict) and (metadata.get('game') or 'iracing') == 'iracing', 'IBT_GAME_UNSUPPORTED')
    expected = _expected_identity(telemetry)
    rows, run, session, verified = _capture_rows(Path(capture_path), expected)
    channels, headers = getattr(telemetry, 'channels', {}), getattr(telemetry, 'variables', {})
    _require(isinstance(channels, dict) and isinstance(headers, dict), 'IBT_CHANNELS_MISSING')
    _require(all(k in channels and getattr(headers.get(k), 'unit', None) == u
                 and getattr(headers.get(k), 'count', None) == 1 for k, u in UNITS.items()), 'IBT_UNITS_OR_CHANNELS_MISSING')
    arrays = {}
    count = None
    for key in UNITS:
        raw = np.asarray(channels[key])
        _require(raw.ndim == 1 and raw.dtype.kind in 'fiu' and 0 < len(raw) <= MAX_IBT_ROWS,
                 'IBT_CHANNEL_SHAPE_INVALID')
        _require(count is None or len(raw) == count, 'IBT_CHANNEL_LENGTH_MISMATCH')
        count = len(raw)
        arrays[key] = raw.astype(float, copy=False)
    selection = arrays['SessionNum'] == session
    _require(np.count_nonzero(selection) >= 3, 'IBT_SESSION_MISMATCH')
    arrays = {k: a[selection] for k, a in arrays.items()}
    stamps, ticks = arrays['SessionTime'], arrays['SessionTick']
    _require(np.all(np.isfinite(stamps)) and np.all(np.isfinite(ticks))
             and np.all(np.diff(stamps)>=0) and np.all(np.diff(ticks)>0)
             and np.all(ticks == np.floor(ticks)), 'IBT_CLOCK_REWIND_OR_AMBIGUOUS')
    duplicate_native_times = int(np.count_nonzero(np.diff(stamps) == 0))
    offsets = rows[:,1]-rows[:,0]
    relative = rows[:,2]-rows[:,0]
    wall_vs_monotonic = rows[:,1]-rows[:,2]
    _require(all(float(np.ptp(v)) <= MAX_CLOCK_SPREAD_S for v in (offsets, relative, wall_vs_monotonic)),
             'CAPTURE_CLOCK_DRIFT')
    inside = (rows[:,0] >= stamps[0]-TIME_TOLERANCE_S) & (rows[:,0] <= stamps[-1]+TIME_TOLERANCE_S)
    matched = rows[inside]
    _require(len(matched) >= 3 and matched[-1,0]-matched[0,0] >= .1-1e-9, 'ANCHOR_MATCH_INSUFFICIENT')
    indices = np.searchsorted(ticks, matched[:,3])
    _require(np.all(indices < len(ticks)), 'ANCHOR_NATIVE_TICK_MISSING')
    _require(np.all(ticks[indices] == matched[:,3]), 'ANCHOR_NATIVE_TICK_MISSING')
    _require(np.all(np.abs(stamps[indices]-matched[:,0]) <= TIME_TOLERANCE_S), 'ANCHOR_TICK_TIME_MISMATCH')
    _require(np.all(arrays['Lap'][indices] == matched[:,4])
             and np.all(np.abs(arrays['LapDistPct'][indices]-matched[:,5]) <= DISTANCE_TOLERANCE),
             'ANCHOR_LAP_OR_DISTANCE_MISMATCH')
    for column, (_, name, tolerance) in enumerate(RAW, start=6):
        _require(np.all(np.abs(arrays[name][indices]-matched[:,column]) <= tolerance), 'ANCHOR_RAW_VALUE_MISMATCH')
    # Matched range only: no wall-time assignment to earlier/later IBT passages.
    matched_offsets = matched[:,1]-matched[:,0]
    reasons = [] if verified else ['SESSION_IDENTITY_CONDITIONAL']
    if duplicate_native_times:
        # Exact tick matching disambiguates these rows for anchoring only. A
        # pass-window consumer must still split a duplicated timestamp window.
        reasons.append('IBT_DUPLICATE_TIME_DISTINCT_TICKS')
    session_identity = (['VERIFIED_IDS', expected['session_id'], expected['subsession_id'], session,
                         expected['track_id'], expected['track_path'], expected['track_config'],
                         expected['car_id'], expected['car_path']] if verified else ['CAPTURE_RUN', run])
    return dict(occurrence_offset_s=float(np.median(matched_offsets)),
                session_key=digest(['slip_capture_anchor_v1', session_identity]),
                session_start_s=float(matched[0,0]), session_end_s=float(matched[-1,0]),
                reason_codes=reasons,
                matched_rows=len(matched), identity_quality='VERIFIED_IDS' if verified else 'CONDITIONAL_CAPTURE_MATCH',
                captured_rows=len(rows), offset_spread_s=float(np.ptp(matched_offsets)),
                native_duplicate_times=duplicate_native_times,
                clock_tolerance_s=MAX_CLOCK_SPREAD_S, extrapolation_allowed=False)


def capture_anchor(telemetry, capture_path):
    """Return a bounded matching capture anchor, or explicit unavailable fields.

The caller must keep occurrence time unknown outside ``session_start_s`` through
``session_end_s``. Missing session IDs retain conditional identity even when
    every numerical channel matches. Verified session IDs share a key across
    captures; otherwise identity remains scoped to the capture run UUID. No
    path/import time enters ``session_key``.
"""
    try:
        return _anchor(telemetry, capture_path)
    except _Withheld as exc:
        reason = str(exc)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError, KeyError, AttributeError):
        reason = 'CAPTURE_OR_IBT_UNREADABLE'
    return dict(occurrence_offset_s=None, session_key=None, session_start_s=None, session_end_s=None,
                reason_codes=[reason], matched_rows=0, identity_quality='UNAVAILABLE', extrapolation_allowed=False)
