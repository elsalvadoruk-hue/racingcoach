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
from lmu_slip_quality import wheel_quality

ROOT = Path(__file__).resolve().parents[1]
LIMIT_SECONDS = 15 * 60
LIMIT_FRAMES = 100_000
LIMIT_BYTES = 128 * 1024 * 1024
PROFILES = ('standard', 'slip-test')
# The test collects our original source/state, not a full-field radio replay.
# In a 35-car real drive scoring_cars alone consumed 72% of the byte budget.
SLIP_PAYLOAD = 'slip-source-v2'
SLIP_FIELDS = frozenset(('game_version vehicle_id session_key telemetry_et scoring_et lap_start_et '
    'scoring_lap_start_et total_laps count_lap_flag lap_invalidated last_lap_time best_lap_time '
    'track_length_m lap_distance_m speed_mps brake_ratio throttle_ratio steering_ratio steering_rad '
    'yaw_rate gear brake_bias tc_setting abs_setting fuel_l track_temp_c rain_ratio track_wetness_ratio '
    'front_tyre_compound rear_tyre_compound realtime paused control_code in_pits in_garage_stall '
    'finish_status session_type_code session_phase telemetry_updated scoring_updated overheating '
    'parts_detached last_impact_et last_impact_magnitude wheels slip_test_identity').split())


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

    def status(self):
        with self.lock:
            return {'recording': self.handle is not None, 'path': str(self.path) if self.path else None,
                    'frames': self.frames, 'seconds': round(self.clock() - self.started, 1) if self.handle else None,
                    'reason': self.reason, 'profile': self.profile,
                    'supported_profiles': list(PROFILES),
                    'slip_body_rows': self.slip_body_rows, 'slip_wheel_rows': self.slip_wheel_rows,
                    'slip_wheel_positive_load_rows': self.slip_wheel_positive_load_rows,
                    'slip_wheel_zero_load_rows': self.slip_wheel_zero_load_rows}

    def start(self, *, profile='standard', require_idle=False):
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
                self._row({'type': 'LIFECYCLE', 'reason_code': 'STARTED', **(
                    {'capture_profile': profile, 'live_coaching_enabled': False,
                     'capture_payload': SLIP_PAYLOAD, 'radio_replay_supported': False,
                     'test_plan': 'monza-m4-source-v1'} if profile == 'slip-test' else {})})
        return self.status()

    def stop(self, reason='STOPPED', *, expected_profile=None, expected_path=None):
        with self.lock:
            if expected_profile is not None and expected_profile != self.profile:
                raise ValueError('종료하려는 LMU 테스트 기록 방식이 현재 기록과 다릅니다.')
            if expected_path is not None and expected_path != str(self.path):
                raise ValueError('종료하려는 LMU 테스트 기록 파일이 현재 기록과 다릅니다.')
            self._close(reason)
        return self.status()

    def _close(self, reason):
        if self.handle is None:
            return
        try:
            self._row({'type': 'LIFECYCLE', 'reason_code': reason})
        finally:
            self.handle.close()
            self.handle, self.reason = None, reason

    def _row(self, row):
        row = {**row, 'schema_version': 3, 'sequence': self.frames,
               'observed_elapsed_s': round(self.clock() - self.started, 3),
               'observed_utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}
        text = json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n'
        self.handle.write(text)
        self.bytes += len(text.encode('utf-8'))

    def write(self, snapshot, *, slip_observation=None):
        """Called from the live thread for every new frame."""
        with self.lock:
            if self.handle is None:
                return
            try:
                if self.profile == 'slip-test':
                    snapshot = {key: value for key, value in snapshot.items() if key in SLIP_FIELDS}
                    snapshot['slip_observation'] = slip_observation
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
