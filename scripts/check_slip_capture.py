"""Read-only comparison of a shadow capture with its recorded iRacing IBT.

Exact native ticks/timestamps are compared without interpolation. Numeric
agreement never validates the physical velocity origin or enables coaching.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'iRacing_Backend'))
from ibt_reader import IBTReader
from slip_angle import number

MAX_CAPTURE_BYTES = 128*1024*1024
MAX_ROWS = 120_000
MAX_IBT_BYTES = 4*1024*1024*1024
MAX_IBT_ROWS = 2_000_000
UNITS = {'SessionTime': 's', 'VelocityX': 'm/s', 'VelocityY': 'm/s', 'YawRate': 'rad/s'}
CHANNELS = set(UNITS) | {'SessionTick', 'SessionNum', 'Lap', 'LapDistPct', 'Speed',
                         'SteeringWheelAngle', 'LatAccel', 'LongAccel', 'OnPitRoad', 'PlayerTrackSurface'}
RAW = {'vx_mps': 'VelocityX', 'vy_mps': 'VelocityY', 'yaw_left_radps': 'YawRate'}
IDENTITY = {'session_id': ('WeekendInfo', 'SessionID'), 'subsession_id': ('WeekendInfo', 'SubSessionID'),
            'track_id': ('WeekendInfo', 'TrackID'), 'track_path': ('WeekendInfo', 'TrackName'),
            'track_config': ('WeekendInfo', 'TrackConfigName'), 'car_id': ('driver', 'CarID'),
            'car_path': ('driver', 'CarPath')}


def _integer(value):
    value = number(value)
    return int(value) if value is not None and value.is_integer() and abs(value) <= 2**53 else None


def _id(value):
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ''


def _flag_is_false(value):
    """IBT bool channels are numpy booleans, not numeric measurements."""
    if isinstance(value, (bool, np.bool_)):
        return not bool(value)
    return number(value) == 0


def _stats(values):
    if not values:
        return dict(count=0, median=None, p95=None, maximum=None)
    array = np.asarray(values, dtype=float)
    return dict(count=len(values), median=float(np.median(array)),
                p95=float(np.percentile(array, 95)), maximum=float(np.max(array)))


def read_capture(path):
    path = Path(path)
    if path.stat().st_size > MAX_CAPTURE_BYTES:
        raise ValueError('Capture exceeds 128 MiB')
    rows = []
    with path.open('rb') as stream:
        line = stream.readline(65537)
        consumed = len(line)
        if len(line) > 65536:
            raise ValueError('Capture header too large')
        header = json.loads(line.decode('utf-8'))
        if (not isinstance(header, dict) or header.get('format') != 'slip-source-capture'
                or type(header.get('version')) is not int or header['version'] != 1
                or header.get('game') != 'iracing'):
            raise ValueError('Expected iRacing slip-source-capture version 1')
        while line := stream.readline(65537):
            consumed += len(line)
            if consumed > MAX_CAPTURE_BYTES:
                raise ValueError('Capture grew beyond 128 MiB during reading')
            if len(line) > 65536:
                raise ValueError('Capture row too large')
            row = json.loads(line.decode('utf-8'))
            if not isinstance(row, dict):
                raise ValueError('Capture row must be an object')
            if row.get('type') == 'sample':
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    raise ValueError('Capture exceeds 120000 samples')
            elif row.get('type') not in ('status', 'summary', 'footer'):
                raise ValueError('Unknown capture row type')
    return header, rows


def _ibt_identity(telemetry):
    info = getattr(telemetry, 'session_info', {})
    if not isinstance(info, dict):
        return {}
    weekend, drivers = info.get('WeekendInfo'), info.get('DriverInfo')
    weekend = weekend if isinstance(weekend, dict) else {}
    drivers = drivers if isinstance(drivers, dict) else {}
    driver = next((row for row in drivers.get('Drivers', []) if isinstance(row, dict)
                   and row.get('CarIdx') == drivers.get('DriverCarIdx')), {})
    sections = {'WeekendInfo': weekend, 'driver': driver}
    return {key: _id(sections[section].get(field)) for key, (section, field) in IDENTITY.items()}


def _identity_state(identity, expected):
    if not isinstance(identity, dict) or identity.get('game') != 'iracing':
        return False, False, 'GAME_OR_IDENTITY_MISSING'
    missing = False
    for key in IDENTITY:
        actual, wanted = _id(identity.get(key)), expected.get(key, '')
        if actual and wanted and actual != wanted:
            return False, False, 'IDENTITY_MISMATCH_'+key.upper()
        if key in ('track_id', 'track_path', 'car_id', 'car_path') and (not actual or not wanted):
            return False, False, 'CORE_IDENTITY_MISSING'
        if key != 'track_config' and (not actual or not wanted):
            missing = True
    # Local test sessions can use zero/empty IDs. They do not uniquely establish
    # that a manually supplied IBT is the same recording; retain conditional
    # numerical diagnostics, but never label the source pairing verified.
    if any(_id(identity.get(key)) in ('', '0') or expected.get(key) in ('', '0')
           for key in ('session_id', 'subsession_id')):
        missing = True
    return True, not missing, 'PROVENANCE_UNVERIFIED' if missing else None


def compare_capture(header, rows, telemetry):
    if not isinstance(rows, (list, tuple)) or len(rows) > MAX_ROWS:
        raise ValueError('Capture sample limit or format')
    if (not isinstance(header, dict) or header.get('format') != 'slip-source-capture'
            or type(header.get('version')) is not int or header['version'] != 1 or header.get('game') != 'iracing'):
        raise ValueError('Invalid capture header')
    channels, variables = telemetry.channels, telemetry.variables
    required = set(UNITS) | {'SessionNum', 'Lap', 'LapDistPct'}
    bad_headers = [key for key, unit in UNITS.items()
                   if key not in channels or getattr(variables.get(key), 'unit', None) != unit
                   or getattr(variables.get(key), 'count', None) != 1]
    if bad_headers or not required.issubset(channels):
        return dict(status='WITHHELD_IBT_CHANNELS', missing_channels=sorted(required-set(channels)),
                    invalid_units=bad_headers, live_enabled=False, activation_eligible=False,
                    input_samples=len(rows), matched_samples=0)
    count = len(channels['SessionTime'])
    if count > MAX_IBT_ROWS or any(len(channels[k]) != count for k in required):
        raise ValueError('IBT sample count or alignment invalid')
    expected = _ibt_identity(telemetry)
    has_ticks = 'SessionTick' in channels and len(channels['SessionTick']) == count
    by_tick, by_time = defaultdict(list), defaultdict(list)
    for index in range(count):
        stamp = number(channels['SessionTime'][index])
        session = _integer(channels['SessionNum'][index])
        lap = _integer(channels['Lap'][index])
        if stamp is None or session is None or lap is None:
            continue
        by_time[(session, lap, round(stamp, 6))].append(index)
        tick = _integer(channels['SessionTick'][index]) if has_ticks else None
        if tick is not None:
            by_tick[(session, lap, tick)].append(index)
    exclusions, warnings = Counter(), Counter()
    raw_differences = {key: [] for key in RAW}
    beta_differences, calculated_differences = [], []
    strata = {key: [] for key in ('left', 'right', 'straight')}
    speed_bands = {key: [] for key in ('15_to_30_mps', '30_to_50_mps', '50_plus_mps')}
    source_steps, receive_steps, observed_rates = [], [], []
    matched_ids, methods = set(), Counter()
    previous = {}
    provenance_verified = 0
    eligible = 0
    for row in rows:
        if not isinstance(row, dict):
            exclusions['INVALID_ROW'] += 1
            continue
        identity, sample, run = row.get('identity'), row.get('sample'), row.get('run_id')
        allowed, verified, reason = _identity_state(identity, expected)
        if not allowed:
            exclusions[reason] += 1
            continue
        if not verified:
            warnings[reason] += 1
        if not isinstance(sample, dict) or not isinstance(run, str) or not run or len(run) > 96:
            exclusions['INVALID_SAMPLE_OR_RUN'] += 1
            continue
        obs = sample.get('slip_observation')
        if (not isinstance(obs, dict) or obs.get('source') != 'IRACING_LIVE'
                or obs.get('coordinate_version') != 'iracing_forward_left_v1'
                or obs.get('session_epoch') != run):
            exclusions['SOURCE_PROVENANCE_MISSING'] += 1
            continue
        units, counts = obs.get('channel_units'), obs.get('unit_counts')
        if (type(obs.get('source_contract_version')) is not int or obs['source_contract_version'] != 1
                or not isinstance(units, dict) or not isinstance(counts, dict)
                or any(units.get(key) != unit or type(counts.get(key)) is not int or counts[key] != 1
                       for key, unit in UNITS.items())):
            exclusions['LIVE_UNITS_UNVERIFIED'] += 1
            continue
        stamp, source_stamp = number(sample.get('session_time')), number(obs.get('timestamp_s'))
        received = number(obs.get('received_monotonic_s'))
        session, lap = _integer(sample.get('session_num')), _integer(sample.get('lap_number'))
        tick, distance = _integer(obs.get('sample_seq')), number(sample.get('distance_pct'))
        if (stamp is None or source_stamp != stamp or received is None or received < 0
                or session is None or lap is None or distance is None):
            exclusions['INVALID_OR_MIXED_CLOCK'] += 1
            continue
        before = previous.get(run)
        previous[run] = (stamp, received, tick)
        if before:
            ds, dr = stamp-before[0], received-before[1]
            if ds <= 0 or dr <= 0 or tick is not None and before[2] is not None and tick <= before[2]:
                exclusions['CLOCK_REWIND_OR_DUPLICATE'] += 1
                continue
            source_steps.append(ds)
            receive_steps.append(dr)
            if tick is not None and before[2] is not None:
                observed_rates.append((tick-before[2])/ds)
            if ds > .1:
                warnings['SOURCE_GAP_OVER_100MS'] += 1
            if dr > .1:
                warnings['RECEIVE_GAP_OVER_100MS'] += 1
        # Cadence describes source capture, not the subset eligible for angle
        # comparison. Low-speed or safety exclusions must not manufacture gaps.
        if obs.get('supported') is not True:
            exclusions['LIVE_SOURCE_UNSUPPORTED'] += 1
            continue
        if (sample.get('on_track') is not True or sample.get('on_pit_road') is not False
                or sample.get('is_replay') is not False):
            exclusions['NOT_CURRENT_TRACK_DRIVING'] += 1
            continue
        values = {key: number(obs.get(key)) for key in RAW}
        beta = number(obs.get('body_beta_deg'))
        if any(value is None for value in values.values()) or beta is None or values['vx_mps'] < 15:
            exclusions['MISSING_OR_LOW_SPEED_MEASUREMENT'] += 1
            continue
        eligible += 1
        mode = 'session_tick' if tick is not None and has_ticks else 'exact_session_time'
        indices = by_tick.get((session, lap, tick), []) if mode == 'session_tick' else by_time.get((session, lap, round(stamp, 6)), [])
        indices = [index for index in indices if abs(float(channels['SessionTime'][index])-stamp) <= 1e-5]
        if len(indices) != 1:
            exclusions['NO_EXACT_NATIVE_SAMPLE' if not indices else 'AMBIGUOUS_NATIVE_SAMPLE'] += 1
            continue
        index = indices[0]
        identity_key = (run, session, lap, index)
        if identity_key in matched_ids:
            exclusions['DUPLICATE_CAPTURE_SAMPLE'] += 1
            continue
        ibt = {key: number(channels[channel][index]) for key, channel in RAW.items()}
        d = number(channels['LapDistPct'][index])
        if any(value is None for value in ibt.values()) or ibt['vx_mps'] < 15 or d is None:
            exclusions['IBT_INVALID_MEASUREMENT'] += 1
            continue
        if abs(d-distance) > 1e-4:
            exclusions['DISTANCE_MISMATCH'] += 1
            continue
        if ('OnPitRoad' in channels and not _flag_is_false(channels['OnPitRoad'][index])
                or 'PlayerTrackSurface' in channels and number(channels['PlayerTrackSurface'][index]) != 3):
            exclusions['IBT_OFF_TRACK_OR_PIT'] += 1
            continue
        matched_ids.add(identity_key)
        methods[mode] += 1
        provenance_verified += int(verified)
        for key in RAW:
            raw_differences[key].append(abs(values[key]-ibt[key]))
        ibt_beta = math.degrees(math.atan2(ibt['vy_mps'], ibt['vx_mps']))
        live_calculated = math.degrees(math.atan2(values['vy_mps'], values['vx_mps']))
        error = abs(beta-ibt_beta)
        beta_differences.append(error)
        calculated_differences.append(abs(beta-live_calculated))
        direction = 'left' if ibt['yaw_left_radps'] > .02 else 'right' if ibt['yaw_left_radps'] < -.02 else 'straight'
        strata[direction].append(error)
        band = '15_to_30_mps' if ibt['vx_mps'] < 30 else '30_to_50_mps' if ibt['vx_mps'] < 50 else '50_plus_mps'
        speed_bands[band].append(error)
    beta_stats = _stats(beta_differences)
    matched = beta_stats['count']
    target_met = matched > 0 and beta_stats['median'] <= .2 and beta_stats['p95'] <= .5
    raw_tolerances = dict(vx_mps=1e-4, vy_mps=1e-4, yaw_left_radps=1e-6)
    raw_ok = matched > 0 and all(max(values) <= raw_tolerances[key] for key, values in raw_differences.items())
    calculation_ok = matched > 0 and max(calculated_differences) <= 1e-9
    agreement = target_met and raw_ok and calculation_ok
    all_verified = matched > 0 and provenance_verified == matched
    return dict(status='NO_COMPARABLE_SAMPLES' if not matched else 'NUMERIC_TARGETS_MET' if agreement and all_verified
                else 'CONDITIONAL_AGREEMENT' if agreement else 'NUMERIC_DISCREPANCY',
                live_enabled=False, activation_eligible=False, source_pairing_verified=all_verified,
                numerical_targets_met=target_met, raw_channel_agreement=raw_ok,
                raw_agreement_tolerances=raw_tolerances, live_calculation_consistent=calculation_ok,
                input_samples=len(rows), eligible_samples=eligible,
                matched_samples=matched, provenance_verified_samples=provenance_verified,
                matched_fraction_of_input=matched/len(rows) if rows else 0.,
                alignment=dict(methods=dict(methods), interpolation=False, time_tolerance_s=1e-5,
                               distance_tolerance_pct=1e-4),
                beta_abs_error_deg=beta_stats, live_calculation_abs_error_deg=_stats(calculated_differences),
                raw_abs_error={key: _stats(values) for key, values in raw_differences.items()},
                direction_beta_abs_error_deg={key: _stats(values) for key, values in strata.items()},
                speed_beta_abs_error_deg={key: _stats(values) for key, values in speed_bands.items()},
                timing=dict(population='valid_source_clock_rows_before_measurement_and_driving_filters',
                            source_step_s=_stats(source_steps), received_step_s=_stats(receive_steps),
                            inferred_native_tick_hz=_stats(observed_rates)),
                exclusions=dict(exclusions), warnings=dict(warnings),
                limitations=['Numeric source agreement does not establish physical axis or velocity origin.',
                             'Local zero/missing session IDs retain only conditional source pairing.',
                             'No interpolation across native gaps; unmatched samples remain excluded.',
                             'No rear-slip geometry or live coaching activation is validated by this report.'])


def fingerprint(path):
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    return dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns, sha256=digest.hexdigest())


def read_ibt(path):
    if not 0 < path.stat().st_size <= MAX_IBT_BYTES:
        raise ValueError('IBT size limit is 4 GiB')
    with path.open('rb') as stream:
        raw = stream.read(112)
    if len(raw) != 112:
        raise ValueError('Truncated IBT')
    version, _, hz, _, length, offset, variables, _, _, buffer_size = struct.unpack('<10i', raw[:40])
    if (version <= 0 or not 10 <= hz <= 1000 or not 0 < length <= 8*1024*1024
            or not 0 < variables <= 4096 or not 0 < buffer_size <= 1024*1024):
        raise ValueError('IBT header exceeds bounded parser dimensions')
    reader = IBTReader(path)
    data_offset = reader._detect_data_offset(header=raw, session_offset=offset, session_len=length, buffer_len=buffer_size)
    if (path.stat().st_size-data_offset)//buffer_size > MAX_IBT_ROWS:
        raise ValueError('IBT exceeds 2000000 native samples')
    return reader.parse(requested_channels=CHANNELS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture', required=True, type=Path)
    parser.add_argument('--ibt', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()
    if args.report.exists() or args.report.resolve() in (args.capture.resolve(), args.ibt.resolve()):
        parser.error('Report must be a new file distinct from inputs')
    try:
        if args.capture.stat().st_size > MAX_CAPTURE_BYTES or args.ibt.stat().st_size > MAX_IBT_BYTES:
            raise ValueError('Input exceeds capture/IBT size limit')
        before = {name: fingerprint(path) for name, path in (('capture', args.capture), ('ibt', args.ibt))}
        header, rows = read_capture(args.capture)
        telemetry = read_ibt(args.ibt)
        result = compare_capture(header, rows, telemetry)
        after = {name: fingerprint(path) for name, path in (('capture', args.capture), ('ibt', args.ibt))}
        if before != after:
            raise ValueError('Input changed during comparison; finish recording before comparison')
        result['input_fingerprints'] = before
        result['inputs_preserved'] = True
        with args.report.open('x', encoding='utf-8') as stream:
            json.dump(result, stream, ensure_ascii=False, allow_nan=False, indent=2)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps({key: result.get(key) for key in
                      ('status', 'input_samples', 'matched_samples', 'beta_abs_error_deg',
                       'source_pairing_verified', 'live_enabled')}, ensure_ascii=False))
    print(str(args.report))


if __name__ == '__main__':
    main()
