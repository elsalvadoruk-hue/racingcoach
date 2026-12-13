"""Diagnostic journal of the LMU frames the live coach actually read.

Each row is one normalised frame (``lmu_frame.normalise``) with the traffic
the adapter used, so ``scripts/replay_lmu_live.py`` replays a drive through
the live coach exactly as it happened. Recording is explicit and bounded.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid
from live_input_channels import (sanitize_run_metadata, valid_bool_flag, valid_clutch,
                                 valid_individual_phase, valid_rpm, valid_wheel_rotation_radps)
from lmu_slip_quality import wheel_quality

ROOT = Path(__file__).resolve().parents[1]
LIMIT_SECONDS = 15 * 60
LIMIT_FRAMES = 100_000
LIMIT_BYTES = 128 * 1024 * 1024
PROFILES = ('standard', 'slip-test')
MAX_RUN_METADATA_ENTRIES = 16
# The test collects our original source/state, not a full-field radio replay.
# In a 35-car real drive scoring_cars alone consumed 72% of the byte budget.
SLIP_PAYLOAD = 'slip-source-v2'
SLIP_FIELDS_REVISION = 2
SLIP_FIELDS = frozenset(('game_version vehicle_id session_key telemetry_et scoring_et lap_start_et '
    'scoring_lap_start_et total_laps count_lap_flag lap_invalidated last_lap_time best_lap_time '
    'track_length_m lap_distance_m speed_mps brake_ratio throttle_ratio steering_ratio steering_rad '
    'yaw_rate gear brake_bias tc_setting abs_setting fuel_l track_temp_c rain_ratio track_wetness_ratio '
    'front_tyre_compound rear_tyre_compound realtime paused control_code in_pits in_garage_stall '
    'finish_status session_type_code session_phase individual_phase telemetry_updated scoring_updated '
    'overheating parts_detached last_impact_et last_impact_magnitude wheels slip_test_identity '
    'tc_active abs_active engine_rpm clutch_ratio speed_limiter_active').split())


def default_directory():
    return Path(os.environ.get('IRACING_LMU_JOURNAL_DIR') or ROOT / 'logs' / 'lmu-live')


class FrameJournal:
    def __init__(self, directory=None, clock=time.monotonic):
        self.directory = Path(directory) if directory else None
        self.clock = clock
        self.lock = threading.Lock()
        self.handle = None
        self.path = None
        self.started = None
        self.frames = 0
        self.bytes = 0
        self.reason = None
        self.profile = 'standard'
        self.slip_body_rows = self.slip_wheel_rows = 0
        self.slip_wheel_positive_load_rows = self.slip_wheel_zero_load_rows = 0
        self._run_metadata = None
        self._observed_identities = []
        self._observed_versions = []
        self._observed_sessions = []

    def status(self):
        with self.lock:
            return {'recording': self.handle is not None, 'path': str(self.path) if self.path else None,
                    'frames': self.frames, 'seconds': round(self.clock() - self.started, 1) if self.handle else None,
                    'reason': self.reason, 'profile': self.profile,
                    'supported_profiles': list(PROFILES),
                    'slip_body_rows': self.slip_body_rows, 'slip_wheel_rows': self.slip_wheel_rows,
                    'slip_wheel_positive_load_rows': self.slip_wheel_positive_load_rows,
                    'slip_wheel_zero_load_rows': self.slip_wheel_zero_load_rows}

    def start(self, *, profile='standard', require_idle=False, run_metadata=None):
        if profile not in PROFILES:
            raise ValueError('지원하지 않는 LMU 진단 기록 방식입니다.')
        with self.lock:
            if self.handle is not None:
                if require_idle:
                    raise ValueError('다른 LMU 진단 기록이 먼저 시작됐습니다. 기존 기록을 유지합니다.')
                if profile != self.profile:
                    raise ValueError('다른 LMU 진단 기록이 진행 중입니다. 해당 기록을 먼저 종료하세요.')
            else:
                directory = self.directory or default_directory()
                directory.mkdir(parents=True, exist_ok=True)
                self.path = directory / f'{uuid.uuid4().hex}.jsonl'
                self.handle = self.path.open('w', encoding='utf-8', newline='\n')
                self.started, self.frames, self.bytes, self.reason = self.clock(), 0, 0, None
                self.profile = profile
                self.slip_body_rows = self.slip_wheel_rows = 0
                self.slip_wheel_positive_load_rows = self.slip_wheel_zero_load_rows = 0
                self._run_metadata = sanitize_run_metadata(run_metadata)
                self._observed_identities = []
                self._observed_versions = []
                self._observed_sessions = []
                header = {'type': 'LIFECYCLE', 'reason_code': 'STARTED', **(
                    {'capture_profile': profile, 'live_coaching_enabled': False,
                     'capture_payload': SLIP_PAYLOAD, 'slip_fields_revision': SLIP_FIELDS_REVISION,
                     'radio_replay_supported': False, 'test_plan': 'monza-m4-source-v1'}
                    if profile == 'slip-test' else {})}
                if self._run_metadata:
                    header['run_metadata'] = dict(self._run_metadata)
                self._row(header)
        return self.status()

    def stop(self, reason='STOPPED', *, expected_profile=None, expected_path=None):
        with self.lock:
            if expected_profile is not None and expected_profile != self.profile:
                raise ValueError('종료하려는 LMU 테스트 기록 방식이 현재 기록과 다릅니다.')
            if expected_path is not None and expected_path != str(self.path):
                raise ValueError('종료하려는 LMU 테스트 기록 파일이 현재 기록과 다릅니다.')
            self._close(reason)
        return self.status()

    def _record_run_metadata(self, snapshot):
        if not isinstance(snapshot, dict):
            return
        ident = sanitize_run_metadata(snapshot.get('slip_test_identity'))
        if ident and ident not in self._observed_identities and len(self._observed_identities) < MAX_RUN_METADATA_ENTRIES:
            self._observed_identities.append(ident)
        version = snapshot.get('game_version')
        if (type(version) is int and version > 0 and version not in self._observed_versions
                and len(self._observed_versions) < MAX_RUN_METADATA_ENTRIES):
            self._observed_versions.append(version)
        session_key = snapshot.get('session_key')
        if (isinstance(session_key, str) and len(session_key) == 64
                and all(c in '0123456789abcdef' for c in session_key)
                and session_key not in self._observed_sessions
                and len(self._observed_sessions) < MAX_RUN_METADATA_ENTRIES):
            self._observed_sessions.append(session_key)

    def _close(self, reason):
        if self.handle is None:
            return
        try:
            meta = {}
            if self._run_metadata:
                meta['initial'] = dict(self._run_metadata)
            if self._observed_identities:
                meta['identities'] = list(self._observed_identities)
            if self._observed_versions:
                meta['game_versions'] = list(self._observed_versions)
            if self._observed_sessions:
                meta['session_keys'] = list(self._observed_sessions)
            footer = {'type': 'LIFECYCLE', 'reason_code': reason}
            if meta:
                footer['run_metadata'] = meta
            self._row(footer)
        finally:
            self.handle.close()
            self.handle, self.reason = None, reason

    def _row(self, row):
        row = {**row, 'schema_version': 3, 'sequence': self.frames,
               'observed_elapsed_s': round(self.clock() - self.started, 3),
               'observed_utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}
        text = json.dumps(row, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n'
        self.handle.write(text)
        self.bytes += len(text.encode('utf-8'))

    def write(self, snapshot, *, slip_observation=None):
        """Called from the live thread for every new frame."""
        with self.lock:
            if self.handle is None:
                return
            try:
                if self.profile == 'slip-test':
                    filtered = {key: value for key, value in snapshot.items() if key in SLIP_FIELDS}
                    for key in ('tc_active', 'abs_active', 'speed_limiter_active'):
                        if key in filtered:
                            filtered[key] = valid_bool_flag(filtered[key])
                    if 'engine_rpm' in filtered:
                        filtered['engine_rpm'] = valid_rpm(filtered['engine_rpm'])
                    if 'clutch_ratio' in filtered:
                        filtered['clutch_ratio'] = valid_clutch(filtered['clutch_ratio'])
                    if 'individual_phase' in filtered:
                        filtered['individual_phase'] = valid_individual_phase(filtered['individual_phase'])
                    self._record_run_metadata(filtered)
                    filtered['slip_observation'] = slip_observation
                    snapshot = filtered
                self._row({'type': 'SNAPSHOT', 'snapshot': snapshot})
                self.frames += 1
                if self.profile == 'slip-test' and isinstance(slip_observation, dict):
                    finite = lambda v: type(v) in (int, float) and math.isfinite(v)
                    if all(finite(slip_observation.get(k)) for k in ('vx_mps', 'vy_mps', 'yaw_left_radps')):
                        self.slip_body_rows += 1
                    wheels = slip_observation.get('wheels')
                    if (isinstance(wheels, list) and len(wheels) == 4 and all(
                            isinstance(w, dict) and all(finite(w.get(k)) for k in
                            ('lateral_ground_mps', 'longitudinal_ground_mps', 'load_n')) for w in wheels)):
                        self.slip_wheel_rows += 1
                    quality = wheel_quality(wheels)
                    self.slip_wheel_positive_load_rows += quality['positive_load_observed']
                    self.slip_wheel_zero_load_rows += quality['load_state'] == 'ALL_ZERO_UNCONFIRMED'
            except (OSError, TypeError, ValueError):
                self.handle.close()
                self.handle, self.reason = None, 'WRITE_FAILED'
                return
            if (self.clock() - self.started >= LIMIT_SECONDS or self.frames >= LIMIT_FRAMES
                    or self.bytes >= LIMIT_BYTES):
                self._close('LIMIT_REACHED')


def read_journal_summary(path, *, max_rows=None):
    """Read-only summary across standard, legacy slip-test, and slip-source-v2 journals.

    Never mutates files and never coerces absent/invalid fields to 0 or False.
    """
    path = Path(path)
    header = None
    footer = None
    snapshot_rows = 0
    rotation_rows = 0
    bool_fields = ('tc_active', 'abs_active', 'speed_limiter_active')
    num_fields = ('engine_rpm', 'clutch_ratio')
    field_counts = {
        **{k: {'true': 0, 'false': 0, 'missing': 0, 'invalid': 0} for k in bool_fields},
        **{k: {'present': 0, 'zero': 0, 'missing': 0, 'invalid': 0} for k in num_fields},
        'individual_phase': {'present': 0, 'missing': 0, 'invalid': 0},
    }
    with path.open('r', encoding='utf-8') as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            row_type = row.get('type')
            if row_type == 'LIFECYCLE':
                if header is None:
                    header = row
                else:
                    footer = row
                continue
            if row_type != 'SNAPSHOT':
                continue
            if max_rows is not None and snapshot_rows >= max_rows:
                break
            snapshot_rows += 1
            snap = row.get('snapshot') if isinstance(row.get('snapshot'), dict) else {}
            for key in bool_fields:
                raw = snap.get(key)
                if raw is None:
                    field_counts[key]['missing'] += 1
                else:
                    cleaned = valid_bool_flag(raw)
                    if cleaned is True:
                        field_counts[key]['true'] += 1
                    elif cleaned is False:
                        field_counts[key]['false'] += 1
                    else:
                        field_counts[key]['invalid'] += 1
            for key, validator in (('engine_rpm', valid_rpm), ('clutch_ratio', valid_clutch)):
                raw = snap.get(key)
                if raw is None:
                    field_counts[key]['missing'] += 1
                else:
                    cleaned = validator(raw)
                    if cleaned is None:
                        field_counts[key]['invalid'] += 1
                    else:
                        field_counts[key]['present'] += 1
                        if cleaned == 0.0:
                            field_counts[key]['zero'] += 1
            raw_phase = snap.get('individual_phase')
            if raw_phase is None:
                field_counts['individual_phase']['missing'] += 1
            elif valid_individual_phase(raw_phase) is not None:
                field_counts['individual_phase']['present'] += 1
            else:
                field_counts['individual_phase']['invalid'] += 1
            obs = snap.get('slip_observation')
            wheels = obs.get('wheels') if isinstance(obs, dict) else None
            if (isinstance(wheels, list) and len(wheels) == 4
                    and all(isinstance(w, dict) and valid_wheel_rotation_radps(w.get('rotation_radps')) is not None
                            for w in wheels)):
                rotation_rows += 1
    return {
        'schema_version': header.get('schema_version') if isinstance(header, dict) else None,
        'capture_profile': header.get('capture_profile', 'standard') if isinstance(header, dict) else None,
        'capture_payload': header.get('capture_payload') if isinstance(header, dict) else None,
        'slip_fields_revision': header.get('slip_fields_revision') if isinstance(header, dict) else None,
        'run_metadata': (footer.get('run_metadata') if isinstance(footer, dict) and 'run_metadata' in footer
                         else header.get('run_metadata') if isinstance(header, dict) else None),
        'snapshot_rows': snapshot_rows,
        'rotation_rows': rotation_rows,
        'field_counts': field_counts,
        'physics_verified': False,
    }
