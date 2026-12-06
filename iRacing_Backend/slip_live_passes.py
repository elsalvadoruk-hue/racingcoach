"""Bounded live pass capture and pure worker-side analysis; no SDK or I/O.

Call configure when run/definition/metadata changes, then ingest once for each
already-frozen sample. Analyze returned windows on the existing learning worker,
never while holding the SDK buffer or live-state lock. A completed lap only
confirms traversal quality; physical-origin/geometry/action checks stay false.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass
import json
import re
from statistics import median

import numpy as np

from corner_events import RawLap, corner_events
from driving_observations import windows
from slip_analysis import corner_summary
from slip_angle import VERSION as ANGLE_VERSION, body_angles, gap_limit, number, stable_direction
from slip_history import CHECKS, NUMERIC, clean_pass, digest
from slip_inputs import SlipTrace
from slip_pass_adapter import OPTIONAL_UNITS as PASS_OPTIONAL_UNITS, _window
from slip_measurements import VERSION as MEASUREMENT_VERSION, measure_inputs
from coaching_evidence import OPTIONAL_FIELDS as EVIDENCE_FIELDS, sample_optional
from slip_vehicle_geometry import geometry

VERSION = 'slip_live_pass_v6'
OPTIONAL_UNITS = {**PASS_OPTIONAL_UNITS, 'PlayerIncidents': ('irsdk_IncidentFlags',)}
MAX_SAMPLES = 4096
MAX_CORNERS = 128
MAX_JOBS_PER_INGEST = 8
MAX_WINDOW_SECONDS = 180.
# A bounded hole may leave independently measured corners usable. This limit
# grants traversal continuity only; gap_limit still rejects any measurement
# window crossing the hole. Both native and receipt clocks must satisfy it.
MAX_LOCAL_GAP_S = .25
MAX_BOUNDARY_POSITION_M = .1
FRAME_FIELDS = ('session_time', 'distance_pct', 'lap_number', 'session_num', 'speed_mps',
                'throttle_raw', 'brake_raw', 'gear', 'pitch_rate', 'roll_rate',
                'brake', 'throttle', 'steering_rad', 'fuel_l', 'track_temp_c',
                'tire_compound', 'track_wetness', 'brake_bias', 'abs_setting',
                'tc_setting', 'incidents', 'incident_severity', 'on_track', 'on_pit_road', 'is_replay',
                'traffic_context', 'setup_fingerprint', 'session_flags', 'track_surface',
                'vert_accel_mps2', 'LF_shock', 'RF_shock', 'LR_shock', 'RR_shock')
FIELD_CHANNELS = dict(EVIDENCE_FIELDS, speed_mps='Speed', brake='Brake', throttle='Throttle',
    steering_rad='SteeringWheelAngle', fuel_l='FuelLevel', track_temp_c='TrackTempCrew',
    yaw_left_radps='YawRate', vert_accel_mps2='VertAccel',
    **{f'{wheel}_shock':f'{wheel}shockDefl' for wheel in ('LF','RF','LR','RR')},
    tire_compound='PlayerTireCompound', track_wetness='TrackWetness', brake_bias='dcBrakeBias',
    abs_setting='dcABS', tc_setting='dcTractionControl', incidents='PlayerCarMyIncidentCount')
CORE = {'SessionTime':'s', 'LapDistPct':'%', 'VelocityX':'m/s', 'VelocityY':'m/s', 'YawRate':'rad/s'}


@dataclass(frozen=True)
class LiveSlipAttempt:
    run_id: str
    generation: int
    session: str
    lap: int
    corner: str
    window: str
    stint_id: str | None
    source_time_s: float


@dataclass(frozen=True)
class LiveSlipWindow:
    generation: int
    run_id: str
    session: str
    lap: int
    frames: tuple
    corner: dict
    window: dict
    identity: dict
    track_length_m: float
    nominal_hz: float | None
    session_text: str | None
    setup: dict | None
    boundaries_verified: bool
    reason_codes: tuple
    kind: str = 'outcome'
    exit_at: float | None = None
    finished_at: float | None = None
    practical_stint_id: str | None = None
    final_corner: dict | None = None


def corner_key(corner, window):
    """Keep chain passes distinct without changing strict corner row identity."""
    return digest([VERSION, corner, window] if window.get('kind') == 'chain' else [VERSION, corner])


class SlipLivePassProducer:
    def __init__(self, *, max_samples=MAX_SAMPLES):
        self.max_samples = min(MAX_SAMPLES, max(16, int(max_samples)))
        self.generation = 0
        self.reset()

    def reset(self):
        self.generation += 1
        self.run_id = None
        self.session = None
        self.key = None
        self.frames = deque(maxlen=self.max_samples)
        self.previous = None
        self.definitions = []
        self.ends = []
        self.cursor = 0
        self.blocked = False
        self.paused = False
        self.lap_started = False
        self.lap_clean = False
        self.lap_reasons = set()
        self.emitted = self.dropped = self.duplicates = 0
        self.last_reasons = []
        self.last_lap = None
        self.last_time = self.last_seq = self.last_now = None
        self.exit_times = {}
        self.cadence = deque(maxlen=32)
        self.cadence_gap = .1
        self.cadence_count = 0
        self.question_corners = ()
        self.question_entries = ()
        self.practical_stint_serial = 0
        self.practical_stint_id = None
        self.practical_disconnected = False
        self.gap_counts = dict(total=0, local=0, lap=0)
        self.gap_max_s = 0.
        self.gap_recent = deque(maxlen=8)
        self.pending_attempts = []
        self.boundary_positions = deque(maxlen=8)
        self.boundary_position_count = 0

    def configure(self, identity, run_id, corners, track_length_m, *, nominal_hz=None,
                  session_text=None, setup=None, boundaries_verified=False):
        """Immutable metadata snapshot. No geometry/YAML parsing is done here."""
        identity = identity if isinstance(identity, dict) else {}
        clean_identity = {key: value if isinstance(value, str) and len(value) <= 256 else
                          str(value) if type(value) is int else None for key, value in
                          ((key, identity.get(key)) for key in
                           ('game','car_path','car_id','track_path','track_id','track_config'))}
        length = number(track_length_m)
        reason = []
        if clean_identity['game'] != 'iracing': reason.append('SOURCE_UNSUPPORTED')
        if not isinstance(run_id, str) or not 0 < len(run_id) <= 256:
            reason.append('RUN_ID_INVALID'); run_id = None
        if length is None or not 0 < length <= 100000: reason.append('TRACK_LENGTH_MISSING')
        hz = number(nominal_hz)
        if nominal_hz is not None and (hz is None or not 10 <= hz <= 1000): reason.append('SOURCE_RATE_INVALID')
        definitions, conflicts = {}, set()
        if not isinstance(corners, (list, tuple)) or len(corners) > MAX_CORNERS:
            reason.append('CORNER_LIMIT_OR_FORMAT')
            corners = []
        for corner in corners:
            if not isinstance(corner, dict): reason.append('CORNER_DEFINITION_INVALID'); continue
            identifier = corner.get('id')
            values = [number(corner.get(k)) for k in ('entry_pct','apex_pct','exit_pct')]
            if (not isinstance(identifier, (str,int)) or isinstance(identifier, bool)
                    or not 0 < len(str(identifier)) <= 96 or any(v is None for v in values)
                    or not 0 <= values[0] < values[1] < values[2] <= 1):
                reason.append('CORNER_DEFINITION_INVALID'); continue
            cleaned = dict(id=str(identifier), entry_pct=values[0], apex_pct=values[1], exit_pct=values[2])
            if cleaned['id'] in definitions and definitions[cleaned['id']] != cleaned:
                conflicts.add(cleaned['id'])
            definitions[cleaned['id']] = cleaned
        if conflicts:
            reason.append('CORNER_ID_CONFLICT')
            definitions = {k:v for k,v in definitions.items() if k not in conflicts}
        if not definitions: reason.append('CORNER_DEFINITIONS_MISSING')
        # Setup is detached once per configuration and retained only in worker
        # envelopes. No personal session YAML is generated from the SDK here.
        try:
            setup_text = json.dumps(setup, allow_nan=False, separators=(',', ':')) if isinstance(setup, dict) else None
            if setup_text is not None and len(setup_text) > 256000: setup_text = None
        except (TypeError, ValueError, OverflowError, RecursionError):
            setup_text = None
        if not isinstance(session_text, str) or len(session_text) > 4*1024*1024: session_text = None
        key = digest([VERSION,MEASUREMENT_VERSION,clean_identity,run_id,list(definitions.values()),length,hz,
                      session_text,setup_text,boundaries_verified is True,reason])
        if self.key == key:
            return False
        old_run, old_blocked = self.run_id, self.blocked
        self.reset()
        self.key, self.run_id = key, run_id
        self.blocked = old_blocked and old_run == run_id
        self.identity, self.length, self.nominal_hz = clean_identity, length, hz
        if hz is not None: self.cadence_gap = gap_limit(hz)
        self.session = digest([VERSION, MEASUREMENT_VERSION, run_id, clean_identity])
        self._split_practical_stint()
        self.session_text = session_text
        self.setup = json.loads(setup_text) if setup_text else None
        self.boundaries_verified = boundaries_verified is True
        self.config_reasons = sorted(set(reason))
        self.last_reasons = self.config_reasons
        self.corners = definitions
        self.definitions = windows(list(definitions.values()), length) if length else []
        self.events = sorted((boundary, index, kind) for index, item in enumerate(self.definitions)
                             for boundary, kind in (((definitions[item['members'][0]]['exit_pct'], 'exit'),
                                                    (item['end_pct'], 'outcome')) if item['kind'] == 'corner'
                                                   else ((item['end_pct'], 'outcome'),)))
        self.ends = [event[0] for event in self.events]
        self.question_corners = tuple(sorted(self.corners.values(), key=lambda c: (c['entry_pct'], c['id'])))
        self.question_entries = tuple(c['entry_pct'] for c in self.question_corners)
        return True

    def _split_practical_stint(self):
        self.practical_stint_serial += 1
        self.practical_stint_id = digest(['observed_continuity_v1', self.key, self.generation,
                                         self.practical_stint_serial])

    def pause(self, reason):
        """End only the last observed live traversal; never ingest replay data."""
        if self.key is None or self.paused:
            return None
        self.paused = True
        self._split_practical_stint()
        self.frames.clear()
        self.previous = None
        self.exit_times.clear()
        self.lap_started = self.lap_clean = False
        self.lap_reasons.add('SOURCE_PAUSED')
        reason = reason if reason in ('REPLAY','OFF_TRACK','UNKNOWN') else 'UNKNOWN'
        self.last_reasons = sorted(set(self.config_reasons + ['SOURCE_PAUSED',reason]))
        invalid = ((self.session,self.last_lap),) if self.last_lap is not None else ()
        return dict(jobs=(),invalidate_laps=invalid,completed_laps=(),reason_codes=self.last_reasons)

    def _frame(self, sample, now, occurred_at):
        """Only finite scalar values and a bounded verified-channel set enter the ring."""
        obs = sample.get('slip_observation')
        if not isinstance(obs, dict): return None, ['SOURCE_OBSERVATION_MISSING']
        units, counts = obs.get('channel_units'), obs.get('unit_counts')
        if (obs.get('source') != 'IRACING_LIVE' or obs.get('coordinate_version') != 'iracing_forward_left_v1'
                or type(obs.get('source_contract_version')) is not int or obs.get('source_contract_version') != 1
                or not isinstance(units, dict) or not isinstance(counts, dict)
                or any(units.get(k) != unit or type(counts.get(k)) is not int or counts.get(k) != 1 for k,unit in CORE.items())):
            return None, ['SOURCE_CHANNEL_OR_UNIT_UNVERIFIED']
        stamp, pct = number(sample.get('session_time')), number(sample.get('distance_pct'))
        lap, seq, session_num = number(sample.get('lap_number')), number(obs.get('sample_seq')), number(sample.get('session_num'))
        if (stamp is None or stamp < 0 or pct is None or lap is None
                or not lap.is_integer() or not 0 <= lap <= 100000):
            return None, ['SOURCE_POSITION_INVALID']
        if (number(obs.get('timestamp_s')) != stamp or number(obs.get('distance_pct')) != pct
                or number(obs.get('lap')) != lap or obs.get('session_epoch') != self.run_id):
            return None, ['SOURCE_CLOCK_OR_SCOPE_MISMATCH']
        if not 0 <= pct <= 1:
            previous = self.previous
            # The recorded SDK can advance Lap while LapDistPct is still a
            # few centimetres negative. Use only a corroborated forward line
            # crossing, within 10 cm and one normal source/receipt interval.
            # Keep the original sample/observation intact; failure to verify
            # any other channel below still invalidates the lap normally.
            if (previous is None or previous['reason_codes'] or not -MAX_BOUNDARY_POSITION_M/self.length <= pct < 0
                    or lap != previous['lap_number']+1 or previous['distance_pct'] < .99
                    or not 0 < stamp-previous['session_time'] <= self.cadence_gap+1e-9
                    or not 0 < now-previous['observed_at'] <= .1+1e-9
                    or seq is None or seq <= previous['sample_seq']
                    or session_num != previous['session_num']
                    or number(obs.get('vx_mps')) is None or obs['vx_mps'] < 15
                    or sample.get('on_track') is not True or sample.get('on_pit_road') is not False
                    or sample.get('is_replay') is not False or sample.get('track_surface') != 3):
                return None, ['SOURCE_POSITION_INVALID']
            self.boundary_position_count += 1
            self.boundary_positions.append(dict(lap=int(lap),session_time=stamp,tick=seq,
                raw_distance_pct=pct,aligned_distance_pct=0.,correction_m=-pct*self.length))
            pct = 0.
        reasons = []
        received = number(obs.get('received_monotonic_s'))
        if received is None or not 0 <= now-received < 1: reasons.append('SOURCE_RECEIPT_UNVERIFIED')
        if (seq is None or not seq.is_integer() or seq < 0 or units.get('SessionTick') != ''
                or type(counts.get('SessionTick')) is not int or counts.get('SessionTick') != 1
                or session_num is None or not session_num.is_integer() or session_num < 0
                or units.get('SessionNum') != '' or type(counts.get('SessionNum')) is not int or counts.get('SessionNum') != 1):
            reasons.append('SOURCE_SEQUENCE_UNVERIFIED')
        frame = {key: number(sample.get(key)) for key in FRAME_FIELDS
                 if key not in ('on_track','on_pit_road','is_replay','traffic_context','setup_fingerprint')}
        frame.update({key: sample.get(key) if type(sample.get(key)) is bool else None
                      for key in ('on_track','on_pit_road','is_replay')})
        frame['traffic_context'] = sample.get('traffic_context') if sample.get('traffic_context') in ('SOLO','TRAFFIC_PRESENT') else 'UNKNOWN'
        fingerprint = sample.get('setup_fingerprint')
        frame['setup_fingerprint'] = fingerprint if isinstance(fingerprint, str) and re.fullmatch('[0-9a-f]{24}|[0-9a-f]{64}',fingerprint) else None
        frame.update(session_time=stamp,distance_pct=pct,lap_number=int(lap),sample_seq=seq,session_num=session_num,
                     vx_mps=number(obs.get('vx_mps')),vy_mps=number(obs.get('vy_mps')),
                     yaw_left_radps=number(obs.get('yaw_left_radps')),observed_at=now,occurred_at=number(occurred_at))
        optional = sample_optional(sample)
        frame.update({field:number(value) for field,value in optional.items()})
        frame['evidence_channels'] = tuple(EVIDENCE_FIELDS[field] for field in optional)
        verified_units = {**{key:(unit,) for key,unit in CORE.items()}, **OPTIONAL_UNITS}
        frame['verified_channels'] = tuple(k for k,allowed in verified_units.items()
                                            if units.get(k) in allowed and type(counts.get(k)) is int and counts.get(k) == 1)
        if frame['on_track'] is not True or frame['on_pit_road'] is not False or frame['is_replay'] is not False:
            reasons.append('NOT_CURRENT_TRACK_DRIVING')
        if frame['track_surface'] is None: reasons.append('SURFACE_STATE_UNVERIFIED')
        elif frame['track_surface'] != 3: reasons.append('OFF_TRACK_OR_PIT')
        if any(frame[k] is None for k in ('vx_mps','vy_mps','yaw_left_radps')): reasons.append('NONFINITE_INPUT')
        if frame['vx_mps'] is not None and frame['vx_mps'] < 15:
            reasons.append('REVERSE' if frame['vx_mps'] < 0 else 'LOW_SPEED')
        if frame['incidents'] is None or 'PlayerCarMyIncidentCount' not in frame['verified_channels']:
            reasons.append('INCIDENT_STATE_UNVERIFIED')
        # This field carries the original packed PlayerIncidents int32, not
        # an inferred severity or cumulative count. Match IBTReader's second
        # byte contract: 1 is 0x, 2 or more is a penalised incident event.
        event = sample.get('incident_severity')
        if ('PlayerIncidents' not in frame['verified_channels'] or type(event) is not int
                or not 0 <= event <= 0x7fffffff):
            frame['incident_severity'] = None
            reasons.append('INCIDENT_EVENT_UNVERIFIED')
        else:
            frame['incident_severity'] = event
            if (event >> 8 & 0xff) >= 2:
                reasons.append('INCIDENT_EVENT')
        frame['reason_codes'] = tuple(sorted(set(reasons)))
        return frame, reasons

    def _local_gap(self, previous, frame, now, reasons):
        """Attest unchanged observed state, never fill missing measurements."""
        rejected = set()
        dt = frame['session_time']-previous['session_time']
        receipt_dt = now-previous['observed_at']
        if not 0 < dt <= MAX_LOCAL_GAP_S+1e-9 or not 0 < receipt_dt <= MAX_LOCAL_GAP_S+1e-9:
            rejected.add('GAP_DURATION_OR_RECEIPT_LIMIT')
        if frame['lap_number'] != previous['lap_number']:
            rejected.add('GAP_LAP_BOUNDARY')
        if (set(reasons)-{'SOURCE_SAMPLE_GAP','LOW_SPEED'}
                or set(previous['reason_codes'])-{'LOW_SPEED'}):
            rejected.add('GAP_SOURCE_STATE_UNVERIFIED_OR_CHANGED')
        if (frame['setup_fingerprint'] is None
                or frame['setup_fingerprint'] != previous['setup_fingerprint']):
            rejected.add('GAP_SETUP_UNVERIFIED_OR_CHANGED')
        if (any('PlayerTireCompound' not in f['verified_channels']
                or f['tire_compound'] is None for f in (previous,frame))
                or frame['tire_compound'] != previous['tire_compound']
                or any(frame[key] != previous[key] for key in ('brake_bias','abs_setting','tc_setting'))):
            rejected.add('GAP_TIRE_OR_CONTROLS_CHANGED_OR_UNKNOWN')
        return not rejected, sorted(rejected)

    def _record_gap(self, previous, frame, now, local, rejected):
        dt = frame['session_time']-previous['session_time']
        scope = 'window' if local else 'lap'
        self.gap_counts['total'] += 1
        self.gap_counts['local' if local else 'lap'] += 1
        self.gap_max_s = max(self.gap_max_s,dt)
        # Bounded scalar evidence distinguishes a source hole from receipt
        # delay on a future drive; it contains no raw arrays or private paths.
        self.gap_recent.append(dict(scope=scope,dt_s=dt,receipt_dt_s=now-previous['observed_at'],
            previous_session_time=previous['session_time'],session_time=frame['session_time'],
            previous_tick=previous['sample_seq'],tick=frame['sample_seq'],
            previous_lap=previous['lap_number'],lap=frame['lap_number'],
            distance_m=(frame['distance_pct']-previous['distance_pct'])*self.length,
            threshold_s=self.cadence_gap,local_limit_s=MAX_LOCAL_GAP_S,reason_codes=list(rejected)))

    def ingest(self, sample, *, now, occurred_at=None):
        """Return jobs, invalidated laps, and proven completed laps; no analysis."""
        result = dict(jobs=(),invalidate_laps=(),completed_laps=(),attempts=(),reason_codes=[])
        self.pending_attempts = []
        now = number(now)
        if self.key is None or self.config_reasons:
            result['reason_codes'] = self.last_reasons = list(getattr(self,'config_reasons',['NOT_CONFIGURED']))
            return result
        if self.blocked:
            result['reason_codes'] = self.last_reasons = ['RUN_REWOUND']
            return result
        if now is None or now < 0 or not isinstance(sample, dict):
            frame, reasons = None, ['SOURCE_SAMPLE_INVALID']
        else:
            frame, reasons = self._frame(sample, now, occurred_at)
        invalid = set()
        if frame is None:
            if not self.practical_disconnected:
                self._split_practical_stint()
                self.practical_disconnected = True
            if self.last_lap is not None: invalid.add((self.session,self.last_lap))
            self.frames.clear(); self.previous = None; self.lap_clean = self.lap_started = False
            self.lap_reasons.update(reasons)
            result.update(invalidate_laps=tuple(sorted(invalid)),reason_codes=reasons)
            self.last_reasons = reasons
            return result
        self.paused = False
        self.practical_disconnected = False
        lap, stamp, seq = frame['lap_number'], frame['session_time'], frame['sample_seq']
        previous = self.previous
        # Exact repeated polls are ignored; changed values with the same source
        # sequence are an ambiguous rewind and cannot create another pass.
        if previous is not None and stamp == previous['session_time'] and seq == previous['sample_seq']:
            ignored = {'observed_at','occurred_at'}
            if all(frame[k] == previous[k] for k in frame if k not in ignored):
                self.duplicates += 1
                result['reason_codes'] = ['DUPLICATE_SAMPLE']
                return result
        backwards = (self.last_time is not None and stamp <= self.last_time
                     or self.last_lap is not None and lap < self.last_lap
                     or self.last_now is not None and now < self.last_now
                     or seq is not None and self.last_seq is not None and seq <= self.last_seq)
        if backwards:
            self.blocked = True
            self.frames.clear()
            invalid.update((self.session,value) for value in (lap,self.last_lap) if value is not None)
            result.update(invalidate_laps=tuple(sorted(invalid)),reason_codes=['SOURCE_RESET'])
            self.last_reasons = result['reason_codes']
            return result
        # The 15 m/s angle limit is local to an observation window. Forward,
        # on-track low-speed samples still prove source/lap continuity. Other
        # failures while moving slowly must invalidate this lap, without
        # turning physical reversing/jitter into a permanent run rewind.
        low_motion = any(code in ('LOW_SPEED','REVERSE') for code in reasons)
        resuming_motion = previous is not None and any(
            code in ('LOW_SPEED','REVERSE') for code in previous['reason_codes'])
        motion_unavailable = low_motion or resuming_motion
        if previous is not None and 'REVERSE' in previous['reason_codes'] and 'REVERSE' not in reasons:
            reasons.append('LAP_PARTIAL')
        rollover = False
        if previous is not None:
            dt = stamp-previous['session_time']
            rollover = (lap == previous['lap_number']+1 and previous['distance_pct'] > .9 and frame['distance_pct'] < .1)
            step = frame['distance_pct']-previous['distance_pct']+(1 if rollover else 0)
            if not 0 < dt <= self.cadence_gap+1e-9: reasons.append('SOURCE_SAMPLE_GAP')
            if self.nominal_hz is None and 0 < dt <= .1+1e-9:
                self.cadence.append(dt); self.cadence_count += 1
                if len(self.cadence) >= 8 and self.cadence_count % 8 == 0:
                    # Tiny fixed-size cadence update; no per-tick trace analysis.
                    self.cadence_gap = min(.1,1.5*median(self.cadence))
            if not 0 <= step*self.length <= 25.+1e-9: reasons.append('SOURCE_DISTANCE_RESET_OR_GAP')
            if lap != previous['lap_number'] and not rollover: reasons.append('LAP_TRANSITION_INVALID')
            if frame['session_num'] != previous['session_num']: reasons.append('SESSION_NUMBER_CHANGED')
            if frame['incidents'] is not None and previous['incidents'] is not None:
                if frame['incidents'] > previous['incidents']: reasons.append('INCIDENT_INCREASE')
                elif frame['incidents'] < previous['incidents']: reasons.append('INCIDENT_COUNTER_RESET')
            if (step < 0 and not motion_unavailable
                    or 'SESSION_NUMBER_CHANGED' in reasons or 'LAP_TRANSITION_INVALID' in reasons):
                self.blocked = True
                invalid.update((self.session,value) for value in (lap,previous['lap_number']))
        local_gap = False
        if previous is not None:
            if 'SOURCE_SAMPLE_GAP' in reasons:
                local_gap,rejected = self._local_gap(previous,frame,now,reasons)
                self._record_gap(previous,frame,now,local_gap,rejected)
            compound = lambda value: (value.get('tire_compound')
                if 'PlayerTireCompound' in value.get('verified_channels', ()) else None)
            if (frame['on_pit_road'] != previous['on_pit_road']
                    or frame['setup_fingerprint'] != previous['setup_fingerprint']
                    or compound(frame) != compound(previous)
                    or 'SOURCE_SAMPLE_GAP' in reasons and not local_gap
                    or any(code in reasons for code in ('SOURCE_DISTANCE_RESET_OR_GAP',
                        'INCIDENT_INCREASE', 'INCIDENT_COUNTER_RESET', 'SESSION_NUMBER_CHANGED'))):
                self._split_practical_stint()
        frame['practical_stint_id'] = self.practical_stint_id
        traversal_reasons = [reason for reason in reasons if reason != 'LOW_SPEED'
                             and not (reason == 'SOURCE_SAMPLE_GAP' and local_gap)]
        if traversal_reasons:
            self.lap_clean = False
            invalid.add((self.session,lap))
            if previous is not None: invalid.add((self.session,previous['lap_number']))
        if motion_unavailable and traversal_reasons and not self.blocked:
            self.frames.clear(); self.exit_times.clear()
            self.cursor = bisect_left(self.ends,frame['distance_pct'])
            self.lap_started = self.lap_clean = False
            self.lap_reasons.update(traversal_reasons)
            # Retain only the last frame for exact duplicate and source-clock,
            # sequence, session and lap checks; it is never an analysis frame.
            self.previous = frame
            self.last_lap, self.last_time, self.last_seq, self.last_now = lap,stamp,seq,now
            self.last_reasons = sorted(set(reasons))
            result.update(invalidate_laps=tuple(sorted(invalid)),reason_codes=self.last_reasons)
            return result
        prior_jobs = []
        if rollover:
            # The first sample after the finish line brackets an end_pct=1
            # window. Unwrap its distance solely in this previous-lap envelope;
            # keep the raw source lap/distance alongside it for diagnostics.
            crossing = dict(frame,distance_pct=1+frame['distance_pct'],
                            source_distance_pct=frame['distance_pct'],source_lap=lap)
            self.frames.append(crossing)
            prior_jobs = self._finish_windows(crossing,now,previous['lap_number'],reasons,
                                             boundary_limit=1.)
            if self.lap_started and self.lap_clean and not traversal_reasons:
                result['completed_laps'] = ((self.session,previous['lap_number']),)
            self.frames.clear(); self.cursor = 0; self.exit_times.clear()
            self.lap_started = not traversal_reasons
            self.lap_clean = not traversal_reasons
            self.lap_reasons = set(traversal_reasons)
        elif previous is None:
            self.cursor = bisect_left(self.ends,frame['distance_pct'])
            self.lap_started = self.lap_clean = False
            self.lap_reasons.add('LAP_PARTIAL')
        self.lap_reasons.update(traversal_reasons)
        self.last_lap, self.last_time, self.last_seq, self.last_now = lap,stamp,seq,now
        self.previous = frame
        if self.blocked:
            self.frames.clear()
            result.update(invalidate_laps=tuple(sorted(invalid)),reason_codes=sorted(set(reasons)))
            self.last_reasons = result['reason_codes']
            return result
        self.frames.append(frame)
        jobs = prior_jobs+self._finish_windows(frame,now,lap,reasons,
                                                limit=MAX_JOBS_PER_INGEST-len(prior_jobs))
        self.emitted += len(jobs)
        self.last_reasons = sorted(set(reasons))
        result.update(jobs=tuple(jobs),invalidate_laps=tuple(sorted(invalid)),
                      attempts=tuple(self.pending_attempts),reason_codes=self.last_reasons)
        return result

    def _finish_windows(self,frame,now,lap,reasons,*,boundary_limit=None,limit=MAX_JOBS_PER_INGEST):
        jobs = []
        boundary = frame['distance_pct'] if boundary_limit is None else boundary_limit
        while self.cursor < len(self.events) and self.events[self.cursor][0] <= boundary:
            _, index, kind = self.events[self.cursor]
            self.cursor += 1
            window = self.definitions[index]
            corner = self.corners[window['members'][0]]
            final_corner = self.corners[window['members'][-1]]
            if kind == 'exit': self.exit_times[corner['id']] = frame.get('occurred_at')
            if kind == 'outcome':
                # Even a bounded worker/ingest queue miss must supersede an old
                # cue for this window. No metric or success is fabricated.
                self.pending_attempts.append(LiveSlipAttempt(self.run_id,self.generation,self.session,lap,
                    corner_key(corner,window),digest([VERSION,window]),self.practical_stint_id,frame['session_time']))
            if len(jobs) >= limit:
                self.dropped += 1
                reasons.append('WINDOW_QUEUE_LIMIT')
                continue
            # Keep only this fixed window plus its immediately preceding native
            # bracket. The bounded ring is scanned only at boundary completion.
            frames = list(self.frames)
            start = next((i for i,item in enumerate(frames) if item['distance_pct'] >= window['start_pct']),len(frames))
            frames = frames[max(0,start-1):]
            # Local holes are evaluated on the exact retained native bracket
            # by analyze_live_pass, not carried into every later corner. A
            # rejected gap remains in lap_reasons and still invalidates a lap.
            why = set(self.lap_reasons) | (set(reasons)-{'SOURCE_SAMPLE_GAP'})
            if not self.lap_started: why.add('LAP_PARTIAL')
            why.add('LAP_NOT_COMPLETED')
            if not frames or frames[0]['distance_pct'] > window['start_pct']:
                why.add('OUTCOME_WINDOW_PARTIAL')
            if frames and frame['session_time']-frames[0]['session_time'] > MAX_WINDOW_SECONDS:
                why.add('OUTCOME_WINDOW_TOO_LONG')
            if len(frames) < 2:
                self.dropped += 1
                reasons.append('WINDOW_SAMPLES_MISSING')
                continue
            jobs.append(LiveSlipWindow(self.generation,self.run_id,self.session,lap,tuple(frames),
                        corner,window,self.identity,self.length,self.nominal_hz,self.session_text,self.setup,
                        self.boundaries_verified,tuple(sorted(why)),kind,
                        self.exit_times.get(final_corner['id']),frame.get('occurred_at'),self.practical_stint_id,
                        final_corner))
        return jobs

    def question_position(self):
        """Current source position only; it does not claim a completed corner."""
        frame = self.previous
        if (frame is None or self.blocked or self.paused or self.last_reasons
                or not self.question_corners or number(frame.get('occurred_at')) is None):
            return None
        index = bisect_right(self.question_entries, frame['distance_pct'])-1
        if index < 0:
            return None
        corner = self.question_corners[index]
        if index and self.question_entries[index] == self.question_entries[index-1]:
            return None  # Simultaneous definitions do not identify one last corner.
        return dict(lap=frame['lap_number'], corner_id=corner['id'],
                    inside_corner=frame['distance_pct'] <= corner['exit_pct'],
                    observed_at=frame['occurred_at'],distance_pct=frame['distance_pct'],
                    next_corner_pct=self.question_entries[index+1] if index+1<len(self.question_entries) else 1.)

    def status(self):
        return dict(mode='SHADOW', generation=self.generation, buffered=len(self.frames),
                    emitted=self.emitted, dropped=self.dropped, duplicates=self.duplicates,
                    blocked=self.blocked, paused=self.paused, reason_codes=list(self.last_reasons),
                    question_position=self.question_position(),
                    practical_stint_id=self.practical_stint_id,
                    source_gaps=dict(schema_version=1,**self.gap_counts,max_dt_s=self.gap_max_s,
                                     recent=[dict(row,reason_codes=list(row['reason_codes'])) for row in self.gap_recent]),
                    boundary_positions=dict(total=self.boundary_position_count,
                                            recent=[dict(row) for row in self.boundary_positions]),
                    learning_eligible=False, live_enabled=False)


def analyze_live_pass(job):
    """One completed window, analyzed on its caller's worker, with unknowns kept."""
    def unavailable(reasons):
        return dict(version=VERSION,measurement_version=MEASUREMENT_VERSION,
                    rows=[],exit_rows=[],observations=[],reason_codes=sorted(set(reasons)),
                    learning_eligible=False,live_enabled=False)
    if (not isinstance(job, LiveSlipWindow) or not isinstance(job.frames, tuple)
            or not 2 <= len(job.frames) <= MAX_SAMPLES or any(not isinstance(f,dict) for f in job.frames)
            or job.kind not in ('exit','outcome')):
        return unavailable(['LIVE_WINDOW_INVALID'])
    frames = job.frames
    stamp = np.array([number(f.get('session_time')) for f in frames],dtype=float)
    distance = np.array([number(f.get('distance_pct')) for f in frames],dtype=float)
    dt = np.diff(stamp)
    reasons = set(job.reason_codes)
    if (not np.all(np.isfinite(stamp)) or not np.all(np.isfinite(distance))
            or np.any(dt <= 0) or np.any(np.diff(distance) < 0)):
        return unavailable([*reasons,'SOURCE_RESET'])
    hz = number(job.nominal_hz)
    rate_source = 'DECLARED_CAPTURE_RATE' if hz is not None else 'OBSERVED_INTERVAL_MEDIAN'
    if hz is None:
        if len(dt) < 8: return unavailable([*reasons,'OBSERVED_RATE_UNVERIFIED'])
        hz = 1/float(np.median(dt))
    if not 10-1e-6 <= hz <= 1000+1e-6:
        return unavailable([*reasons,'OBSERVED_RATE_UNSUPPORTED'])
    hz = min(1000.,max(10.,hz))
    gap = gap_limit(hz)
    channels = {}
    for field, name in FIELD_CHANNELS.items():
        if all(name in f.get('verified_channels',()) for f in frames):
            channels[name] = np.array([number(f.get(field)) for f in frames],dtype=float)
        elif field in EVIDENCE_FIELDS and any(name in f.get('evidence_channels',()) for f in frames):
            channels[name] = np.full(len(frames),np.nan)
    raw = RawLap(stamp,distance,channels,1/hz,job.track_length_m,'IRACING_LIVE')
    # JSON is also a valid YAML mapping. Reuse the strict named-corner reader
    # with the already cached setup, never request another SDK session dump.
    session_text = job.session_text
    if session_text is None and isinstance(job.setup,dict):
        session_text = json.dumps({'CarSetup':job.setup},allow_nan=False)
    shape = geometry(job.identity.get('car_path'),session_text)
    vx,vy,yaw = (np.array([number(f.get(key)) for f in frames],dtype=float)
                 for key in ('vx_mps','vy_mps','yaw_left_radps'))
    beta,rear = body_angles(vx,vy,yaw,shape['rear_offset_m'])
    method = 'body_rear_v1' if shape['rear_offset_m'] is not None else 'body_beta_v1'
    quality = np.full(len(frames),'',dtype=object)
    quality[~np.isfinite(vx)|~np.isfinite(vy)|~np.isfinite(yaw)] = 'NONFINITE_INPUT'
    quality[vx < 15] = 'LOW_SPEED'
    quality[vx < 0] = 'REVERSE'
    off = np.array([f.get('on_track') is not True or f.get('on_pit_road') is not False
                    or f.get('is_replay') is not False or f.get('track_surface') != 3 for f in frames])
    quality[off] = 'OFF_TRACK_OR_PIT'
    for i,frame in enumerate(frames):
        reasons.update(frame.get('reason_codes',()))
        if 'SOURCE_RECEIPT_UNVERIFIED' in frame.get('reason_codes',()): quality[i] = 'STALE_CHANNEL'
    beta[quality != ''] = np.nan; rear[quality != ''] = np.nan
    angle = rear if method == 'body_rear_v1' else -beta
    directions = stable_direction(stamp,np.where(np.isfinite(angle),yaw,np.nan),nominal_hz=hz)
    relative = np.where(directions != 0,angle*directions,np.nan)
    provenance = dict(version=ANGLE_VERSION,source='IRACING_LIVE',coordinate_version='iracing_forward_left_v1',
                      input_measurement_version=MEASUREMENT_VERSION,
                      method=method,geometry=shape,quality='MODEL_ESTIMATE',coaching_eligible=False,
                      observed_hz=hz,rate_source=rate_source,source_rate_hz=None,
                      distance_unwrapped_at_finish=any('source_distance_pct' in frame for frame in frames),
                      peak_sign='corner_outward_positive',origin_verified=False,geometry_verified=False)
    trace = SlipTrace(stamp,distance,beta,rear,relative,directions,quality,hz,provenance)
    corner, window = job.corner,job.window
    events = corner_events(raw,corner['entry_pct'],corner['apex_pct'],corner['exit_pct'])
    summary = corner_summary(trace,corner['entry_pct'],corner['apex_pct'],corner['exit_pct'],raw=raw,events=events)
    # Exit measurements stop at the corner boundary. The downstream result
    # window is deliberately absent until its own separately emitted job.
    corner_bracket, corner_failures = _window(raw,corner['entry_pct'],corner['exit_pct'])
    final_corner = job.final_corner if job.window.get('kind') == 'chain' else corner
    final_bracket, final_failures = (_window(raw,final_corner['entry_pct'],final_corner['exit_pct'])
        if isinstance(final_corner,dict) else (None,['CHAIN_FINAL_CORNER_MISSING']))
    exit_speed_mps = None
    measured_speed = channels.get('Speed')
    if final_bracket is not None and not final_failures and measured_speed is not None:
        value = number(measured_speed[final_bracket[1]])
        if window.get('kind') == 'chain':
            value = number(float(np.interp(final_corner['exit_pct'],distance,measured_speed)))
        if value is not None and 0 <= value <= 200:
            exit_speed_mps = value
    if job.kind == 'exit':
        bracket, failures = None, []
    else:
        bracket, failures = _window(raw,window['start_pct'],window['end_pct'])
    reasons.update(failures); reasons.update(summary['reason_codes']); reasons.update(shape['reason_codes'])
    reasons.update(('TRAJECTORY_UNVERIFIED','INPUTS_NOT_ISOLATED','DAMAGE_STATE_UNVERIFIED',
                    'TYRE_EPOCH_UNVERIFIED','STABILITY_UNVERIFIED','TURNIN_UNVERIFIED','LAP_NOT_COMPLETED'))
    if not job.boundaries_verified: reasons.add('CORNER_BOUNDARIES_UNVERIFIED')
    if any(f.get('traffic_context') != 'SOLO' for f in frames): reasons.add('TRAFFIC_UNVERIFIED')
    else: reasons.add('TRAFFIC_OBSERVATION_ONLY')
    if job.kind == 'exit': reasons.add('OUTCOME_NOT_COMPLETED')
    if job.kind == 'exit' and (corner_bracket is None or corner_failures):
        reasons.add('CORNER_WINDOW_INCOMPLETE')
    if np.any(dt > gap+1e-9): reasons.add('SOURCE_SAMPLE_GAP')
    if np.any(np.diff(distance)*job.track_length_m > 25.+1e-9): reasons.add('SOURCE_DISTANCE_RESET_OR_GAP')
    if stamp[-1]-stamp[0] > MAX_WINDOW_SECONDS: reasons.add('OUTCOME_WINDOW_TOO_LONG')
    full = bracket is not None and not failures and job.kind == 'outcome'
    selected = frames[bracket[0]:bracket[1]+1] if bracket else frames
    traffic_states = [frame.get('traffic_context') for frame in selected]
    traffic_clear = (False if 'TRAFFIC_PRESENT' in traffic_states else
                     True if traffic_states and all(value == 'SOLO' for value in traffic_states) else None)
    def observed(field, *, constant=False):
        name = FIELD_CHANNELS[field]
        if any(name not in f.get('verified_channels',()) for f in selected): return None
        values = [number(f.get(field)) for f in selected]
        if not values or any(v is None for v in values) or constant and max(values)-min(values) > 1e-5:
            return None
        return float(median(values))
    conditions = dict(fuel=observed('fuel_l'),temp=observed('track_temp_c'),
                      compound=observed('tire_compound',constant=True),wet=observed('track_wetness',constant=True))
    controls = dict(bb=observed('brake_bias',constant=True),abs=observed('abs_setting',constant=True),
                    tc=observed('tc_setting',constant=True))
    for group, values in (('conditions',conditions),('controls',controls)):
        for key,value in values.items():
            lo,hi=NUMERIC[group][key]
            if value is not None and not lo <= value <= hi: values[key]=None
    if any(v is None for v in conditions.values()): reasons.add('CONDITIONS_UNVERIFIED')
    if any(v is None for v in controls.values()): reasons.add('CONTROLS_UNVERIFIED')
    fingerprints = {f.get('setup_fingerprint') for f in selected}
    setup = digest(job.setup) if isinstance(job.setup,dict) and job.setup else None
    if setup is None or None in fingerprints: reasons.add('SETUP_UNVERIFIED')
    if len(fingerprints) > 1: setup = None; reasons.add('SETUP_CHANGED')
    metrics = dict.fromkeys(NUMERIC['metrics'])
    input_measurements = None
    if full:
        input_measurements = measure_inputs(raw,corner,window)
        metrics.update(input_measurements['metrics'])
        reasons.update(input_measurements['reason_codes'])
        left,right = bracket
        metrics['time_s'] = float(stamp[right]-stamp[left])
        metrics['time_error_s'] = float(dt[left]+dt[right-1])
        if window.get('kind') == 'chain':
            metrics['time_s'] = float(np.interp(window['end_pct'],distance,stamp)
                                      -np.interp(window['start_pct'],distance,stamp))
        speed = channels.get('Speed')
        if speed is not None and np.all(np.isfinite(speed[left:right+1])):
            metrics['end_speed'] = float(speed[right])
            if window.get('kind') == 'chain':
                metrics['end_speed'] = float(np.interp(window['end_pct'],distance,speed))
            entered = np.flatnonzero(distance >= corner['entry_pct'])
            if len(entered): metrics['entry_speed'] = float(speed[entered[0]])
    elif job.kind == 'exit' and corner_bracket is not None and not corner_failures:
        speed = channels.get('Speed')
        entered = np.flatnonzero(distance >= corner['entry_pct'])
        if speed is not None and len(entered) and np.isfinite(speed[entered[0]]):
            metrics['entry_speed'] = float(speed[entered[0]])
    checks = dict.fromkeys(CHECKS,False)
    checks.update(source_verified=True,full_window=full and job.boundaries_verified)
    invalid_codes = {'SOURCE_SAMPLE_GAP','SOURCE_DISTANCE_RESET_OR_GAP','INCIDENT_INCREASE',
                     'INCIDENT_EVENT','INCIDENT_EVENT_UNVERIFIED',
                     'INCIDENT_COUNTER_RESET','SOURCE_RESET','LOW_SPEED','REVERSE','NOT_CURRENT_TRACK_DRIVING',
                     'OFF_TRACK_OR_PIT','OUTCOME_CLOCK_OR_DISTANCE_RESET','OUTCOME_SAMPLE_GAP',
                     'OUTCOME_WINDOW_TOO_LONG','SOURCE_RECEIPT_UNVERIFIED'}
    validity = 'INVALID' if reasons & invalid_codes else 'PROVISIONAL'
    occurrence = None
    if full:
        left,right = bracket
        begin,end = number(frames[left].get('occurred_at')),number(frames[right].get('occurred_at'))
        if begin is not None and end is not None and 0 <= begin < end and abs((end-begin)-metrics['time_s']) <= 1.:
            occurrence = begin,end
        elif begin is not None or end is not None: reasons.add('OCCURRENCE_CLOCK_MISMATCH')
    elif job.kind == 'exit' and corner_bracket is not None and not corner_failures:
        left,right = corner_bracket
        wall = [number(frame.get('occurred_at')) for frame in frames[left:right+1]]
        if (all(value is not None and value >= 0 for value in wall)
                and all(b > a for a,b in zip(wall,wall[1:]))
                and abs((wall[-1]-wall[0])-(stamp[right]-stamp[left])) <= 1.):
            occurrence = wall[0],wall[-1]
        elif any(value is not None for value in wall): reasons.add('OCCURRENCE_CLOCK_MISMATCH')
    if occurrence is None: reasons.add('OCCURRENCE_ANCHOR_MISSING')
    rows, exit_rows, phases = [],[],[]
    corner_complete = bool(corner_bracket is not None and not corner_failures and job.boundaries_verified)
    lap_valid_so_far = bool(not (set(job.reason_codes)-{'LAP_NOT_COMPLETED'}) and validity != 'INVALID')
    same_stint = bool(job.practical_stint_id and all(
        frame.get('practical_stint_id') == job.practical_stint_id for frame in frames))
    factual_window = bool(same_stint and (full if job.kind == 'outcome' else
        corner_bracket is not None and not corner_failures))
    for phase,peak in summary['phases'].items():
        if peak is None: continue
        phase_metrics = dict(metrics,peak_deg=peak['value_deg'])
        phases.append(dict(phase=phase,peak=peak,metrics=phase_metrics))
        if occurrence is None: continue
        row = clean_pass(dict(game='iracing',source='IRACING_LIVE',method=method,phase=phase,
            validity=validity,lap=job.lap,start_s=occurrence[0],end_s=occurrence[1],session=job.session,
            scope=digest(job.identity),corner=corner_key(corner,window),window=digest([VERSION,window]),
            geometry=digest(shape),calibration=digest([ANGLE_VERSION,'iracing_forward_left_v1',
                MEASUREMENT_VERSION,(input_measurements or {}).get('measurement_basis'),'ORIGIN_UNVERIFIED']),
            tyre_epoch=digest([job.session,job.lap,'UNKNOWN_TYRE_EPOCH']),setup=setup,
            checks=checks,conditions=conditions,controls=controls,metrics=phase_metrics,
            practical=dict(schema_version=1,run_hash=digest(job.run_id),producer_generation=job.generation,
                stint_id=job.practical_stint_id,window_complete=factual_window,
                phase_complete=summary.get('phase_quality',{}).get(phase,{}).get('complete') is True,
                phase_method=summary.get('phase_method'),traffic_clear=traffic_clear,
                **({ 'measurement_basis':input_measurements['measurement_basis'],
                     'settling_state':input_measurements['body_motion']['angular_state']}
                   if input_measurements and input_measurements.get('measurement_basis') else {}),
                exit_speed_mps=exit_speed_mps,window_kind=window.get('kind'),members=window.get('members'))))
        if row is not None:
            if job.kind == 'exit':
                exit_rows.append(dict(row,observation_kind='exit',outcome_ready=False,
                    corner_complete=corner_complete,phase_complete=summary['comparison_eligible'] is True,
                    lap_valid_so_far=lap_valid_so_far))
            else:
                rows.append(row)
        else: reasons.add('OCCURRENCE_OR_ROW_INVALID')
    observation = dict(lap=job.lap,kind=job.kind,corner_id=corner['id'],corner_definition=corner,
        window_definition=window,summary=summary,phases=phases,method=method,
        native_start_s=float(stamp[bracket[0]]) if bracket else None,
        native_end_s=float(stamp[bracket[1]]) if bracket else None,
        exit_at=job.exit_at,finished_at=job.finished_at,validity=validity,checks=checks,
        conditions=conditions,controls=controls,metrics=metrics,input_measurements=input_measurements,
        observed_hz=hz,rate_source=rate_source,
        reason_codes=sorted(reasons),row_count=len(rows),exit_row_count=len(exit_rows),
        learning_eligible=False,live_enabled=False)
    return dict(version=VERSION,measurement_version=MEASUREMENT_VERSION,
                rows=rows,exit_rows=exit_rows,observations=[observation],reason_codes=sorted(reasons),
                learning_eligible=False,live_enabled=False,aggregation='NON_ADDITIVE_INDIVIDUAL_WINDOWS')
