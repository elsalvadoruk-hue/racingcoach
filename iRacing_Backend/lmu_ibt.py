"""An LMU DuckDB recording presented as a parsed iRacing IBT file.

``LmuIbtReader(path).parse()`` returns the same ``ParsedTelemetry`` the IBT
reader does: one uniform 60 Hz time axis with iRacing channel names, the
session-info structure and lap segments. The whole iRacing analysis (corner
causes, coaching, practice tasks, consistency, overlays) then runs unchanged.

What LMU does not record is left out rather than invented:
  * LMU's own G-force channels do not follow the car's motion in real files,
    so LatAccel/LongAccel/YawRate are derived from speed and the GPS path.
  * Steering is recorded as % of lock. It becomes an angle through the car's
    wheel range when the live coach has measured it (``lmu_steering``), else
    through a nominal range; ``metadata['steering_scale']`` says which.
  * Lap validity (cuts, penalties) is not in the file. Laps whose recorded
    time matches their boundaries require known pit state and measured track
    edges throughout the lap before an analysis clean-lap claim is available.
"""
from __future__ import annotations

import math
from pathlib import Path
from dataclasses import replace

import numpy as np

from analysis_numeric import file_signature
from ibt_reader import IBTReader
from lmu_analysis import CHANNELS as NATIVE_CHANNELS
from lmu_irsdk import stable_id
from lmu_lap_verdicts import game_verdict
from lmu_telemetry import LmuTelemetryClockError, LmuTelemetryFormatError, LmuTelemetryReader
from telemetry_types import LapSegment, ParsedTelemetry

TICK_RATE = 60
OFF_TRACK_MARGIN_M = 1.5     # beyond the measured track edge counts as off track
# LMU main layouts that iRacing also scans: their official maps give the corner
# number page a map and an automatic number suggestion (corner_names.suggest).
OFFICIAL_MAPS = (('monza', 239), ('sarthe', 268), ('le mans', 268), ('spa-francorchamps', 523), ('imola', 266),
                 ('enzo e dino', 266), ('algarve', 509), ('portim', 509), ('sebring', 95), ('americas', 229),
                 ('carlos pace', 212), ('interlagos', 212), ('fuji', 444), ('silverstone', 341))
SESSION_TYPES = {'race': 'Race', 'practice': 'Practice', 'qualify': 'Open Qualify', 'qualifying': 'Open Qualify',
                 'warmup': 'Warmup', 'test': 'Offline Testing'}

# Reuse native declared-unit/range policy without adopting its UNFILTERED
# preference: the shared adapter has always consumed GAME_PROCESSED inputs.
_DECLARED = {
    name: (NATIVE_CHANNELS[key][1], NATIVE_CHANNELS[key][2], NATIVE_CHANNELS[key][3], outputs)
    for name, key, outputs in (
        ('Ground Speed', 'speed_mps', ('Speed',)),
        ('Throttle Pos', 'throttle_ratio', ('Throttle',)),
        ('Brake Pos', 'brake_ratio', ('Brake',)),
        ('Steering Pos', 'steering_ratio', ('SteeringWheelAngle',)),
        ('GPS Latitude', 'latitude_deg', ('Lat',)), ('GPS Longitude', 'longitude_deg', ('Lon',)))
}
_DECLARED.update({
    'Engine RPM': ({'rpm': 1., 'RPM': 1.}, 'rpm', (0, None), ('RPM',)),
    'Fuel Level': ({'L': 1.}, 'L', (0, None), ('FuelLevel',)),
    'Lap Dist': ({'m': 1.}, 'm', (0, None), ('LapDist', 'LapDistPct')),
    'Path Lateral': ({'m': 1.}, 'm', (None, None), ()),
    'Track Edge': ({'m': 1.}, 'm', (None, None), ()),
    'Track Temperature': ({'C': 1., 'degC': 1., '°C': 1.}, 'C', (-100, 200), ('TrackTempCrew',)),
    'Ambient Temperature': ({'C': 1., 'degC': 1., '°C': 1.}, 'C', (-100, 200), ('AirTemp',)),
    'Wind Speed': ({'m/s': 1., 'km/h': 1/3.6}, 'm/s', (0, None), ('WindVel',)),
})
# Change-event tables have no channelsList unit declaration in the native
# format. Their closed event schema supplies units; any explicit declaration
# still has to agree. Unknown values break the held state instead of casting.
_EVENTS = {
    'Lap': ({'lap': 1., '1': 1.}, 'lap', (0, None), True),
    'Current Sector': ({'1': 1., 'sector': 1.}, 'sector', (0, 3), True),
    'Gear': ({'gear': 1.}, 'gear', (-1, 10), True),
    'ABS': ({'bool': 1., '1': 1.}, 'bool', (0, 1), True),
    'ABSLevel': ({'1': 1., 'level': 1.}, 'level', (0, None), True),
    'TCLevel': ({'1': 1., 'level': 1.}, 'level', (0, None), True),
    'Brake Bias Rear': ({'ratio': 1., '1': 1., '%': .01}, 'ratio', (0, 1), False),
    'In Pits': ({'bool': 1., '1': 1.}, 'bool', (0, 1), True),
    'Lap Time': ({'s': 1.}, 's', (0, None), False),
    'Best LapTime': ({'s': 1.}, 's', (0, None), False),
}


def _validated(values, limits, *, integer=False):
    values = np.asarray(values, dtype=float).copy()
    good = np.isfinite(values)
    low, high = limits
    if low is not None:
        good &= values >= low
    if high is not None:
        good &= values <= high
    if integer:
        good &= values == np.floor(values)
    values[~good] = np.nan
    return values


def _safety_gaps(out, axis, values, time):
    """Retain both endpoint dependencies of continuous safety interpolation."""
    missing = axis[~np.isfinite(values)]
    missing = missing[(missing >= time[0]) & (missing <= time[-1])]
    indices = np.searchsorted(time, missing)
    out[indices] = np.nan
    out[np.maximum(0, indices-1)] = np.nan
    return out


def _pit_interval_support(source, start, end):
    """Exact native held intervals, independent of the uniform output ticks."""
    unknown, pit = [], []
    axis, values = source if source is not None else (np.array([]), np.array([]))
    index = int(np.searchsorted(axis, start, side='right'))-1
    value = values[index] if index >= 0 else np.nan
    left = start

    def append(right):
        intervals = unknown if not np.isfinite(value) else pit if value == 1 else None
        if intervals is not None and left < right:
            if intervals and intervals[-1][1] == left:
                intervals[-1][1] = float(right)
            else:
                intervals.append([float(left), float(right)])

    for index in range(index+1, len(axis)):
        stamp = float(axis[index])
        if stamp >= end:
            break
        append(stamp)
        left, value = stamp, values[index]
    append(end)
    return dict(schema_version=1, policy='NATIVE_HELD_INTERVALS_V1', source_name='In Pits',
                time_unit='s', interval_semantics='[start,end)', coverage_s=[float(start), float(end)],
                unknown_intervals_s=unknown, pit_intervals_s=pit)


def _native_span_supported(source, start, end, *, held=False):
    if source is None or not len(source[0]):
        return False
    axis, values = source
    first = int(np.searchsorted(axis, start, side='right'))-1
    if first < 0:
        return False
    last = int(np.searchsorted(axis, end, side='left'))
    if held:
        # A change-event state holds until its next event; include every
        # transition inside the requested half-open native lap interval.
        last = max(first+1, last)
    else:
        if last >= len(axis):
            return False
        last += 1  # both interpolation endpoints must be supported
    return bool(np.all(np.isfinite(values[first:last])))


def official_track_id(track, layout=''):
    """The iRacing official map of an LMU track's main layout, or None."""
    name = str(track or '').casefold()
    if layout and str(layout).casefold() != name:
        return None
    return next((track_id for key, track_id in OFFICIAL_MAPS if key in name), None)


def _session_type(text):
    key = str(text or '').strip().casefold()
    return next((value for name, value in SESSION_TYPES.items() if key.startswith(name)), str(text or '') or None)


def _smooth(values, width):
    if len(values) < width or width < 2:
        return values
    kernel = np.ones(width) / width
    filled = np.where(np.isfinite(values), values, 0.)
    weight = np.convolve(np.isfinite(values).astype(float), kernel, mode='same')
    out = np.convolve(filled, kernel, mode='same') / np.maximum(weight, 1e-9)
    out[weight < .5] = np.nan
    return out


class LmuIbtReader:
    def __init__(self, path):
        self.path = Path(path)

    # ------------------------------------------------------------------
    def parse(self) -> ParsedTelemetry:
        reader = LmuTelemetryReader(self.path)
        with reader._connection() as connection:
            tables = reader._tables(connection)
            summary = reader._summary(connection, tables)
            specs = {spec.name.casefold(): spec for spec in summary.channels}
            clock_limited = False
            support = {}

            def native(name):
                spec = specs.get(name.casefold())
                scales, unit, limits, outputs = _DECLARED[name]
                info = support[name] = dict(source_name=name, source_unit=spec.unit if spec else None,
                    unit=unit, output_channels=list(outputs), status='MISSING', sampling='NATIVE_UNIFORM')
                if name in ('Throttle Pos', 'Brake Pos', 'Steering Pos'):
                    info['input_stage'] = 'GAME_PROCESSED'
                if spec is None:
                    return None
                info['frequency_hz'] = spec.frequency_hz
                if spec.unit not in scales:
                    info['status'] = 'UNSUPPORTED_UNIT'
                    return None
                try:
                    values = reader._channel(connection, tables, spec.name)
                except LmuTelemetryClockError:
                    raise  # A declared bad clock is not an absent optional channel.
                except LmuTelemetryFormatError:
                    info['status'] = 'UNAVAILABLE'
                    return None  # per-wheel tables etc.
                values = _validated(values * scales[spec.unit], limits)
                axis = start + np.arange(len(values)) / spec.frequency_hz
                if clock_limited:
                    # Never let values beyond the unverified clock boundary
                    # participate in interpolation or distance unwrapping.
                    keep = axis <= end
                    axis, values = axis[keep], values[keep]
                count = int(np.count_nonzero(np.isfinite(values)))
                info.update(status='AVAILABLE' if count == len(values) and count else 'PARTIAL' if count else 'UNAVAILABLE',
                            sample_count=len(values), valid_samples=count)
                return axis, values

            def events(name):
                scales, unit, limits, integer = _EVENTS[name]
                spec = specs.get(name.casefold())
                info = support[name] = dict(source_name=name, source_unit=spec.unit if spec else unit,
                    unit=unit, status='MISSING', sampling='CHANGE_EVENTS',
                    unit_provenance='DECLARED' if spec else 'NATIVE_EVENT_SCHEMA')
                if spec is not None and spec.unit not in scales:
                    info['status'] = 'UNSUPPORTED_UNIT'
                    return None
                try:
                    source = reader._events(connection, tables, name)
                except LmuTelemetryFormatError:
                    return None
                if source is None:
                    return None
                stamps, values = source
                values = _validated(values * (scales[spec.unit] if spec else 1.), limits, integer=integer)
                count = int(np.count_nonzero(np.isfinite(values)))
                info.update(status='AVAILABLE' if count == len(values) and count else 'PARTIAL' if count else 'UNAVAILABLE',
                            sample_count=len(values), valid_samples=count)
                return stamps, values

            gps = reader._channel(connection, tables, specs['gps time'].name) if 'gps time' in specs else None
            if gps is None or len(gps) < 2 or not np.isfinite(gps[0]):
                raise LmuTelemetryFormatError('GPS Time이 없는 LMU 기록은 분석할 수 없습니다.')
            gps_spec = specs['gps time']
            if gps_spec.unit != 's':
                raise LmuTelemetryFormatError('GPS Time의 초 단위를 확인할 수 없는 LMU 기록입니다.')
            proof = reader.verified_clock_prefix(gps, gps_spec.frequency_hz)
            support['GPS Time'] = dict(source_name=gps_spec.name, source_unit=gps_spec.unit,
                unit='s', status=proof['status'], frequency_hz=gps_spec.frequency_hz,
                sample_count=len(gps), valid_samples=proof['verified_samples'], output_channels=['SessionTime'])
            clock_verified = proof['status'] == 'VERIFIED'
            start, end = float(gps[0]), float(gps[-1])
            if not clock_verified and summary.laps:
                verified_laps = tuple(lap for lap in summary.laps
                    if lap.status != 'SOURCE_CLOCK_UNVERIFIED' and proof['verified_end_s'] is not None
                    and lap.end_time_s <= proof['verified_end_s']+1e-5)
                if not any(lap.status == 'VALIDITY_UNKNOWN' for lap in verified_laps):
                    raise LmuTelemetryFormatError('GPS Time의 연속 시간 축을 확인한 완주 랩이 없습니다.')
                summary = replace(summary, laps=verified_laps)
                end = proof['verified_end_s']
                clock_limited = True
            duration = end - start
            if not math.isfinite(duration) or duration <= 0:
                raise LmuTelemetryFormatError('GPS Time의 시작·끝 시각이 올바르지 않습니다.')
            if duration > (10_000_000 - 1) / TICK_RATE:
                raise LmuTelemetryFormatError('LMU 시간 범위가 너무 커 분석 시간 축을 안전하게 만들 수 없습니다.')
            sample_count = int(duration * TICK_RATE) + 1
            time = start + np.arange(sample_count) / TICK_RATE
            sources = {name: native(name) for name in (
                'Ground Speed', 'Throttle Pos', 'Brake Pos', 'Steering Pos', 'Engine RPM', 'Fuel Level',
                'Lap Dist', 'GPS Latitude', 'GPS Longitude', 'Path Lateral', 'Track Edge',
                'Track Temperature', 'Ambient Temperature', 'Wind Speed')}
            event_names = tuple(_EVENTS)
            changes = {name: events(name) for name in event_names}
            # Native lap construction is retained, including the independently
            # corroborated initial Race start, but only validated inputs enter it.
            source = sources['Lap Dist']
            distance_axis, distance_values = source if source is not None else (None, np.array([]))
            checked_laps = reader._laps(changes['Lap'], changes['Lap Time'], changes['In Pits'],
                distance_values, distance_axis, session_type=summary.metadata.get('session_type'),
                sectors=changes['Current Sector'])
            if proof['status'] != 'VERIFIED':
                checked_laps = tuple(replace(lap, status='SOURCE_CLOCK_UNVERIFIED')
                    if proof['status'] != 'VERIFIED_PREFIX' or lap.end_time_s > proof['verified_end_s']+1e-5 else lap
                    for lap in checked_laps)
            if clock_limited:
                checked_laps = tuple(lap for lap in checked_laps if lap.end_time_s <= end+1e-5)
            summary = replace(summary, laps=checked_laps)

        def at(name):
            source = sources.get(name)
            if source is None:
                return None
            axis, values = source
            if not len(axis):
                return None
            out = np.interp(time, axis, values, left=np.nan, right=np.nan)
            if name in ('Path Lateral', 'Track Edge'):
                out = _safety_gaps(out, axis, values, time)
            support[name]['uniform_grid_support'] = dict(sample_count=len(out),
                supported_samples=int(np.count_nonzero(np.isfinite(out))),
                full_coverage=bool(np.all(np.isfinite(out))), mask='FINITE_OUTPUT_SAMPLE')
            return out

        def step(name, default=np.nan):
            source = changes.get(name)
            out = np.full(len(time), default, dtype=float)
            if source is None or not len(source[0]):
                return out
            stamps, values = source
            index = np.searchsorted(stamps, time, side='right') - 1
            known = index >= 0
            out[known] = values[index[known]]
            # Each native event governs [stamp,next_stamp). A sub-tick gap
            # must not poison a restored known tick. Native span checks and
            # interval metadata retain gaps that contain no output tick.
            support[name]['uniform_grid_support'] = dict(sample_count=len(out),
                supported_samples=int(np.count_nonzero(np.isfinite(out))),
                full_coverage=bool(np.all(np.isfinite(out))), mask='FINITE_OUTPUT_SAMPLE')
            return out

        length = self._track_length(summary, sources.get('Lap Dist'))
        channels = {'SessionTime': time}
        speed = at('Ground Speed')
        channels.update(Speed=speed, Throttle=at('Throttle Pos'), Brake=at('Brake Pos'),
                        RPM=at('Engine RPM'), FuelLevel=at('Fuel Level'),
                        TrackTempCrew=at('Track Temperature'), AirTemp=at('Ambient Temperature'),
                        WindVel=at('Wind Speed'), Gear=step('Gear'),
                        BrakeABSactive=step('ABS'), dcABS=step('ABSLevel'),
                        dcTractionControl=step('TCLevel'))
        bias = step('Brake Bias Rear')
        channels['dcBrakeBias'] = np.where(np.isfinite(bias), 100. * (1. - bias), np.nan)
        from lmu_steering import half_range_rad
        from lmu_car_models import model_for
        half_range, steering_scale = half_range_rad(summary.metadata.get('car_name'),
                                                    model_for(summary.metadata.get('car_name'), summary.metadata.get('car_model_key')))
        steer = at('Steering Pos')
        if steer is not None:
            # LMU: positive steers right; iRacing: positive steers left.
            channels['SteeringWheelAngle'] = -steer * half_range
        travelled = self._lap_distance(time, sources.get('Lap Dist'), length)
        distance = np.mod(travelled, length) if length is not None else travelled
        channels['LapDist'] = distance
        # Keep measured inputs from partial recordings, but never turn their
        # last distance into a whole course or a usable comparison percentage.
        channels['LapDistPct'] = distance / length if length is not None else np.full(len(time), np.nan)
        pits = step('In Pits')
        channels['OnPitRoad'] = pits
        surface = np.full(len(time), np.nan)
        lateral, edge = at('Path Lateral'), at('Track Edge')
        known_edge = np.zeros(len(time), dtype=bool)
        if lateral is not None and edge is not None:
            known_edge = np.isfinite(lateral) & np.isfinite(edge)
            off = known_edge & (np.abs(lateral) > np.abs(edge) + OFF_TRACK_MARGIN_M)
            surface[off] = 0.
            surface[known_edge & ~off & (pits == 0)] = 3.
        surface[pits == 1] = 2.
        channels['PlayerTrackSurface'] = surface
        # Analysis-derived presence only, never a native cockpit/replay verdict.
        channels['IsOnTrack'] = np.where(np.isfinite(surface), (surface == 3).astype(float), np.nan)
        latitude, longitude = at('GPS Latitude'), at('GPS Longitude')
        if latitude is not None and longitude is not None:
            channels['Lat'], channels['Lon'] = latitude, longitude
            if speed is not None:
                channels.update(self._motion(time, latitude, longitude, speed))
        channels['LapLastLapTime'] = step('Lap Time')
        channels['LapBestLapTime'] = step('Best LapTime')
        channels = {name: values for name, values in channels.items() if values is not None}

        from lmu_lap_verdicts import verdicts_for
        try:
            ended = self.path.stat().st_mtime
        except OSError:
            ended = None
        meta = summary.metadata
        verdicts = verdicts_for(meta.get('track_name'), meta.get('car_name'), meta.get('recording_time'), ended)
        lap_support = []
        laps = self._laps(summary, time, channels, length, travelled, verdicts, lap_support, known_edge,
            {'pit': changes['In Pits'], 'lateral': sources['Path Lateral'], 'edge': sources['Track Edge']})
        lap_numbers = step('Lap')
        if any((lap.timing_provenance or {}).get('method') == 'RACE_INITIAL_RECORDED_TIME_CORROBORATED_V1'
               for lap in summary.laps):
            # Preserve the verified race counter offset on the final unfinished lap.
            lap_numbers[time < summary.laps[0].start_time_s] = np.nan
            lap_numbers += 1
        lap_start = np.full(len(time), np.nan)
        for lap in laps:
            lap_numbers[lap.start_idx:lap.end_idx + 1] = lap.lap_number
            lap_start[lap.start_idx:lap.end_idx + 1] = time[lap.start_idx]
        channels['Lap'] = lap_numbers
        channels['LapCompleted'] = np.maximum(lap_numbers - 1, 0)
        channels['LapCurrentLapTime'] = time - lap_start

        metadata_in = summary.metadata
        session_info = self._session_info(metadata_in, length)
        metadata = IBTReader._extract_metadata(None, session_info, '')
        layout = metadata_in.get('track_layout') or ''
        metadata.update(game='lmu', car_class=metadata_in.get('car_class') or None,
                        track_length_source='COMPLETED_LAPS' if length is not None else 'UNCONFIRMED',
                        recorded_distance_max_m=(float(np.nanmax(distance)) if np.any(np.isfinite(distance)) else None),
                        driver_name=str(metadata_in.get('driver_name') or '').strip() or None,
                        car_model_key=metadata_in.get('car_model_key') or None,
                        steering_scale=steering_scale, steering_half_range_deg=round(math.degrees(half_range), 1),
                        accel_source='DERIVED_GPS_SPEED', validity_source='LMU_TIMING_PIT_AND_TRACK_EDGE',
                        track_layout=layout, recording_time=metadata_in.get('recording_time'),
                        official_track_id=official_track_id(metadata_in.get('track_name'), layout))
        metadata.update(observation_contract_version='units-validity-support-segment-v1',
                        lmu_channel_support=support, lmu_lap_support=lap_support,
                        on_track_source='ANALYSIS_TRACK_EDGE_AND_PIT_NOT_NATIVE_COCKPIT')
        if proof['verified_end_s'] is not None and proof['verified_end_s'] > start:
            metadata['lmu_pit_interval_support'] = _pit_interval_support(
                changes['In Pits'], start, proof['verified_end_s'])
        # Clock-only/partial sources can still supply history diagnostics. They
        # do not acquire valid comparison laps through uniform resampling.
        metadata['analysis_clock_status'] = 'VERIFIED_PREFIX' if clock_limited else 'VERIFIED' if clock_verified else 'UNVERIFIED'
        if clock_limited:
            metadata['analysis_clock_scope'] = dict(proof,
                excluded_tail_samples=len(gps)-proof['verified_samples'],
                original_last_s=float(gps[-1]) if np.isfinite(gps[-1]) else None,
                policy='ORIGINAL_UNIFORM_PREFIX_ONLY_NO_REPAIR')
        from lmu_personal_reference import recording_conditions
        metadata['lmu_lap_conditions'] = recording_conditions(reader, summary)
        # The report must not mistake the 60 Hz interpolation grid for native
        # input resolution. These compact facts reuse the already-read specs.
        input_names = {'Speed': 'Ground Speed', 'Brake': 'Brake Pos', 'Throttle': 'Throttle Pos',
                       'SteeringWheelAngle': 'Steering Pos', 'RPM': 'Engine RPM'}
        def first_known_event(name):
            source = changes.get(name)
            if source is None:
                return None
            stamps, values = source
            known = np.flatnonzero(np.isfinite(values) & (stamps <= end))
            return float(stamps[known[0]]) if len(known) else None
        gear_start, pit_start = first_known_event('Gear'), first_known_event('In Pits')
        metadata['history_input_sampling'] = dict(
            native_hz={name: specs[raw.casefold()].frequency_hz for name, raw in input_names.items()
                       if raw.casefold() in specs and sources.get(raw) is not None},
            native_units={name: specs[raw.casefold()].unit for name, raw in input_names.items()
                          if raw.casefold() in specs and sources.get(raw) is not None},
            input_stages={name: 'GAME_PROCESSED' for name in ('Throttle', 'Brake', 'SteeringWheelAngle')
                          if name in channels},
            interpolated=True, steering_half_range_rad=half_range,
            gear_events_available=gear_start is not None,
            gear_event_start_s=gear_start,
            pit_state_available=bool(np.any(np.isfinite(pits))),
            pit_state_start_s=pit_start)
        telemetry = ParsedTelemetry(path=self.path, signature=file_signature(self.path), tick_rate=TICK_RATE,
                                    buffer_length=0, record_count=len(time), data_offset=0, session_text='',
                                    session_info=session_info, variables={}, channels=channels,
                                    metadata=metadata, setup={}, laps=laps)
        # The uniform analysis axis hides native gaps/resets and changes the
        # sample count. Keep only compact facts from the GPS array read above;
        # the history adapter must never reopen this DuckDB to reconstruct it.
        from driver_history_summary import compact_lmu_clock
        gps_spec = specs['gps time']
        try:
            telemetry._driver_history_lmu_clock = compact_lmu_clock(
                gps if gps_spec.unit == 's' else None, gps_spec.frequency_hz, metadata_in.get('recording_time'))
        except Exception:
            # Optional history evidence must never make an otherwise usable
            # analysis fail. Missing proof is explicitly UNAVAILABLE downstream.
            telemetry._driver_history_lmu_clock = None
        return telemetry

    # ------------------------------------------------------------------
    @staticmethod
    def _track_length(summary, distance):
        travelled = [lap.distance_m for lap in summary.laps
                     if lap.status == 'VALIDITY_UNKNOWN' and lap.distance_m is not None
                     and math.isfinite(lap.distance_m) and lap.distance_m > 0]
        if travelled:
            return float(np.median(travelled))
        return None

    @staticmethod
    def _lap_distance(time, source, length):
        if source is None:
            return np.full(len(time), np.nan)
        axis, values = source
        if not len(axis):
            return np.full(len(time), np.nan)
        values = np.asarray(values, dtype=float)
        if length is None:
            return np.interp(time, axis, values, left=np.nan, right=np.nan)
        # Unwrap the start/finish reset so interpolation never sweeps the lap backwards.
        resets = np.r_[0, np.cumsum(np.diff(values) < -length / 2)]
        unwrapped = values + resets * length
        return np.interp(time, axis, unwrapped, left=np.nan, right=np.nan)

    @staticmethod
    def _motion(time, latitude, longitude, speed):
        """Accelerations and yaw rate from the measured path and speed (iRacing signs: left +)."""
        lat0 = np.nanmedian(latitude)
        x = np.radians(longitude) * 6371000 * math.cos(math.radians(lat0))
        y = np.radians(latitude) * 6371000
        dt = 1 / TICK_RATE
        yaw = np.full(len(time), np.nan)
        valid = np.isfinite(x) & np.isfinite(y)
        edges = np.flatnonzero(np.diff(np.r_[False, valid, False]))
        for start, end in edges.reshape(-1, 2):
            if end-start < 3:
                continue
            dx = np.gradient(_smooth(x[start:end], 31), dt)
            dy = np.gradient(_smooth(y[start:end], 31), dt)
            heading = np.unwrap(np.arctan2(dy, dx))
            yaw[start:end] = _smooth(np.gradient(heading, dt), 15)
        moving = speed > 5 if speed is not None else np.zeros(len(time), dtype=bool)
        known = np.isfinite(latitude) & np.isfinite(longitude) & np.isfinite(speed)
        yaw = np.where(known, np.where(moving, yaw, 0.), np.nan)
        result = {'YawRate': yaw}
        if speed is not None:
            result['LatAccel'] = speed * yaw
            result['LongAccel'] = _smooth(np.gradient(_smooth(speed, 9), dt), 9)
        for values in result.values():
            values[~known] = np.nan
        return result

    @staticmethod
    def _laps(summary, time, channels, length, travelled, verdicts=None, support=None, edge_support=None,
              native_safety=None):
        # LMU's lap event and its distance reset can be up to a second apart.
        # Cut laps where the distance actually crosses the line (as an IBT does)
        # when that crossing is close to the event; keep the recorded lap time.
        crossings = np.flatnonzero(np.diff(np.floor(travelled / length)) > 0) + 1 if length is not None and np.any(
            np.isfinite(travelled)) else np.array([], dtype=int)

        def boundary(stamp):
            index = int(np.searchsorted(time, stamp))
            if len(crossings):
                nearest = crossings[np.argmin(np.abs(crossings - index))]
                if abs(nearest - index) <= 2 * TICK_RATE:
                    return int(nearest)
            return index
        segments = []
        pct, surface, pits = channels['LapDistPct'], channels['PlayerTrackSurface'], channels['OnPitRoad']
        fuel = channels.get('FuelLevel')
        for lap in summary.laps:
            first, last = boundary(lap.start_time_s), boundary(lap.end_time_s) - 1
            if last <= first:
                continue
            window = slice(first, last + 1)
            track_known = np.isfinite(surface[window])
            pit_known = np.isfinite(pits[window])
            full_track, full_pit = bool(np.all(track_known)), bool(np.all(pit_known))
            full_edge = bool(np.all(edge_support[window])) if edge_support is not None else full_track
            native_pit, native_edge = full_pit, full_edge
            if native_safety is not None:
                left = min(float(time[first]), lap.start_time_s)
                right = max(float(time[last]), np.nextafter(lap.end_time_s, -np.inf))
                native_pit = _native_span_supported(native_safety['pit'], left, right, held=True)
                native_edge = all(_native_span_supported(native_safety[name], left, right)
                                  for name in ('lateral', 'edge'))
                full_pit &= native_pit
                full_edge &= native_edge
                full_track &= native_edge
            on_track = float(np.mean(surface[window] == 3)) if full_track else float('nan')
            observed_pits = int(np.count_nonzero(pits[window] == 1))
            pit_samples = observed_pits if full_pit else None
            game = game_verdict(verdicts, lap.lap_number, lap.recorded_lap_time_s)
            complete = length is not None and lap.status not in ('INCOMPLETE', 'DISTANCE_DISCONTINUITY') and (
                lap.distance_m or 0) >= .9 * length
            reason = None
            if not complete:
                status = 'OUT_LAP' if observed_pits or lap.status == 'PIT_LAP' else 'PARTIAL'
            elif lap.status == 'PIT_LAP' or observed_pits:
                status, reason = 'INVALID', 'pit road samples present'
            elif lap.status != 'VALIDITY_UNKNOWN':
                status, reason = 'INVALID', 'LMU recorded no matching lap time'
            elif game is True:
                status, reason = 'INVALID', 'LMU invalidated the lap'
            elif not full_pit or not full_track or not full_edge:
                status, reason = 'VALIDITY_UNKNOWN', 'pit or track-edge evidence unavailable'
            elif game is False:
                # Preserve the matching game's authority over noisy edges;
                # that verdict cannot supply absent independent measurements.
                status = 'VALID'
            elif on_track < .995:
                status, reason = 'INVALID', 'beyond the measured track edge'
            else:
                status = 'VALID'
            if support is not None:
                support.append(dict(lap_number=int(lap.lap_number), sample_range=[first, last],
                    sample_count=last-first+1, pit_supported_samples=int(np.count_nonzero(pit_known)),
                    surface_supported_samples=int(np.count_nonzero(track_known)),
                    full_pit_support=full_pit, full_surface_support=full_track,
                    full_edge_support=full_edge,
                    full_native_pit_support=native_pit, full_native_edge_support=native_edge,
                    edge_supported_samples=int(np.count_nonzero(edge_support[window])) if edge_support is not None else None,
                    observed_pit_samples=observed_pits, native_verdict_invalid=game,
                    native_verdict_provenance='MATCHED_LIVE_LAP_NUMBER_AND_TIME' if game is not None else None,
                    clean_claim_supported=full_pit and full_track and full_edge, status=status,
                    validity_authority='MATCHED_NATIVE_VERDICT' if game is not None else 'ANALYSIS_POLICY'))
            used = None
            if fuel is not None and np.isfinite(fuel[first]) and np.isfinite(fuel[last]):
                used = max(0., float(fuel[first] - fuel[last])) if fuel[first] - fuel[last] >= -.1 else None
            lap_pct = pct[window]
            segments.append(LapSegment(
                lap_number=int(lap.lap_number), start_idx=first, end_idx=last, complete=complete,
                valid=status == 'VALID', status=status,
                lap_time_s=lap.recorded_lap_time_s if lap.recorded_lap_time_s else None,
                start_pct=float(lap_pct[0]) if np.isfinite(lap_pct[0]) else 0.,
                end_pct=float(lap_pct[-1]) if np.isfinite(lap_pct[-1]) else 0.,
                on_track_ratio=on_track, pit_samples=pit_samples, fuel_used_l=used, invalid_reason=reason))
        return segments

    @staticmethod
    def _session_info(metadata, length):
        track, car = metadata.get('track_name') or 'LMU', metadata.get('car_name') or 'LMU'
        layout = metadata.get('track_layout') or ''
        # One car per model, whatever the livery (lmu_car_models); the live coach uses the same key.
        from lmu_car_models import car_key, learn
        learn(car, fingerprint=metadata.get('car_model_key'))
        car_id, name = car_key(car, fingerprint=metadata.get('car_model_key'))
        return {
            'WeekendInfo': {'TrackDisplayName': track, 'TrackName': stable_id('track', track),
                            'TrackID': stable_id('track', track),
                            'TrackConfigName': '' if layout in ('', track) else layout,
                            'TrackLength': f'{length / 1000:.4f} km' if length is not None else '',
                            'EventType': metadata.get('session_type') or ''},
            'DriverInfo': {'DriverCarIdx': 0, 'DriverSetupName': 'LMU recording',
                           'Drivers': [{'CarIdx': 0, 'CarScreenName': name, 'CarPath': car_id, 'CarID': car_id}]},
            'SessionInfo': {'Sessions': [{'SessionNum': 0, 'SessionType': _session_type(metadata.get('session_type')),
                                          'SessionLaps': 'unlimited', 'SessionTime': 'unlimited'}]},
        }
