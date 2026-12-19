"""Capture explicit iRacing source diagnostics through the existing live reader.

This standalone developer tool is the sole game reader while running. It does
not load backend_api, personal stores, speech, HUD, or send SDK commands. Start
only while the app backend is closed; creating OUT/stop ends the capture.
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import socket
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'iRacing_Backend'))

MAX_BYTES = 128 * 1024 * 1024
MAX_BUFFER = 5400
IDENTITY_FIELDS = ('session_id', 'subsession_id', 'track_id', 'track_path', 'track_name',
                   'track_config', 'car_id', 'car_path', 'car_name', 'session_num', 'game')
SAMPLE_FIELDS = ('session_time', 'session_num', 'lap_number', 'distance_pct', 'steering_rad',
                 'speed_mps', 'lat_accel_mps2', 'long_accel_mps2', 'brake', 'throttle',
                 'on_track', 'on_pit_road', 'is_replay', 'track_surface', 'session_state',
                 'session_flags', 'car_left_right', 'incidents', 'yaw_rate', 'wall_time',
                 'fuel_l', 'track_temp_c', 'air_temp_c', 'tire_compound', 'track_wetness',
                 'brake_bias', 'abs_setting', 'tc_setting', 'lap_completed')
OBSERVATION_FIELDS = ('source', 'coordinate_version', 'timestamp_s', 'received_monotonic_s',
                      'sample_seq', 'vx_mps', 'vy_mps', 'yaw_left_radps', 'origin_verified',
                      'live_validated', 'coaching_eligible', 'body_beta_deg', 'supported',
                      'lap', 'distance_pct', 'session_epoch', 'source_contract_version')
UNIT_CHANNELS = ('SessionTime', 'VelocityX', 'VelocityY', 'YawRate', 'SessionTick',
                 'LatAccel', 'LongAccel', 'SteeringWheelAngle', 'Speed')


def scalar(value):
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        try:
            return value if math.isfinite(value) else None
        except OverflowError:
            return None
    if isinstance(value, str) and len(value) <= 256 and all(c.isprintable() for c in value):
        return value
    return None


def identity_copy(value):
    value = value if isinstance(value, dict) else {}
    return {key: scalar(value.get(key)) for key in IDENTITY_FIELDS}


def sample_copy(value):
    sample = {key: scalar(value.get(key)) for key in SAMPLE_FIELDS}
    raw = value.get('slip_observation')
    if isinstance(raw, dict):
        observation = {key: scalar(raw.get(key)) for key in OBSERVATION_FIELDS}
        observation['reason_codes'] = [v for v in raw.get('reason_codes', [])[:16]
                                       if isinstance(v, str) and len(v) <= 96 and v.isprintable()] if isinstance(raw.get('reason_codes'), list) else []
        for field in ('channel_units', 'unit_counts'):
            values = raw.get(field)
            if isinstance(values, dict):
                observation[field] = {key: scalar(values[key]) for key in UNIT_CHANNELS if key in values}
        sample['slip_observation'] = observation
    return sample


def row_key(value):
    obs = value.get('slip_observation')
    obs = obs if isinstance(obs, dict) else {}
    return tuple(scalar(v) for v in (value.get('run_id'), value.get('session_time'),
                                    obs.get('sample_seq'), obs.get('received_monotonic_s')))


class BufferDrain:
    """Only unseen allowlisted rows are copied while holding the existing lock."""
    def __init__(self):
        self.seen = set()
        self.keys = deque()
        self.last_key = None
        self.last_run = None
        self.overruns = 0

    def copy(self, collector):
        rows = []
        with collector.lock:
            identity = identity_copy(collector.identity)
            buffer = collector.samples
            if len(buffer) > MAX_BUFFER:
                raise ValueError('Collector buffer exceeds the existing 5400 sample limit')
            run = scalar(collector.run_id)
            latest = []
            found_previous = False
            for item in reversed(buffer):
                key = row_key(item)
                if key == self.last_key and self.last_run == run:
                    found_previous = True
                    break
                latest.append((item, key))
            if self.last_run == run and self.last_key is not None and len(buffer) == MAX_BUFFER and not found_previous:
                self.overruns += 1
            for item, key in reversed(latest):
                if key in self.seen:
                    continue
                rows.append(dict(type='sample', run_id=scalar(item.get('run_id')),
                                 identity=dict(identity), sample=sample_copy(item)))
                self.seen.add(key)
                self.keys.append(key)
                while len(self.keys) > MAX_BUFFER:
                    self.seen.discard(self.keys.popleft())
            if buffer:
                self.last_key, self.last_run = row_key(buffer[-1]), run
            prepared = getattr(collector, 'overlay_preparation', None)
            if isinstance(prepared, dict) and isinstance(prepared.get('view'), dict):
                preparation = identity_copy(prepared['view'].get('identity'))
            else:
                preparation = None
            state = scalar(collector.state)
            message = scalar(collector.message)
        return rows, dict(state=state, message=message, identity=identity,
                          preparation_identity=preparation, buffer_overruns=self.overruns)


def backend_running():
    try:
        with socket.create_connection(('127.0.0.1', 24158), timeout=.15):
            return True
    except OSError:
        return False


def make_collector():
    import irsdk
    from live_telemetry import LiveTelemetry
    # The diagnostic drain may fall behind and needs the original slip rows.
    collector = LiveTelemetry(sdk_factory=irsdk.IRSDK, retain_full_history=True)
    collector.slip_shadow_enabled = True
    collector.speech_shortcuts_managed = True
    return collector


def atomic_status(folder, value):
    temporary = folder/'status.tmp'
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
    temporary.replace(folder/'status.json')


def capture(out, seconds=1800, *, collector_factory=None, clock=time.monotonic,
            wait=time.sleep, port_check=backend_running, max_bytes=MAX_BYTES):
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 1 <= seconds <= 3600:
        raise ValueError('Duration must be 1..3600 seconds')
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise ValueError('Invalid capture byte limit')
    injected = collector_factory is not None
    if not injected and port_check():
        raise RuntimeError('App backend is running on port 24158; close it before standalone capture')
    folder = Path(out).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    started = clock()
    status = dict(format='slip-source-capture', version=1, state='STARTING', samples=0,
                  supported_rows=0, laps=[], elapsed_s=0., bytes=0, errors=[],
                  live_coaching_enabled=False, stop_file=str(folder/'stop'),
                  source_dt_max_s=None, poll_gap_max_s=0., buffer_overruns=0)
    atomic_status(folder, status)
    collector = None
    drain = BufferDrain()
    laps, prior_source, prior_poll = set(), None, None
    reason = 'DURATION_COMPLETE'
    def record_rows(stream):
        nonlocal prior_source
        rows, current = drain.copy(collector)
        status.update(current)
        for row in rows:
            data = (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':'))+'\n').encode('utf-8')
            if status['bytes']+len(data) > max_bytes:
                return False
            stream.write(data)
            status['bytes'] += len(data)
            status['samples'] += 1
            sample = row['sample']
            obs = sample.get('slip_observation') or {}
            if obs.get('supported') is True:
                status['supported_rows'] += 1
            lap = sample.get('lap_number')
            if type(lap) is int and 0 <= lap <= 100000 and len(laps) < 256:
                laps.add((row['run_id'], lap))
            stamp = sample.get('session_time')
            if type(stamp) in (int, float):
                if prior_source and prior_source[0] == row['run_id']:
                    delta = stamp-prior_source[1]
                    if delta >= 0:
                        status['source_dt_max_s'] = max(status['source_dt_max_s'] or 0., delta)
                prior_source = (row['run_id'], stamp)
        stream.flush()
        status['laps'] = [dict(run_id=run, lap=lap) for run, lap in sorted(laps, key=lambda pair: (str(pair[0]), pair[1]))]
        return True
    try:
        collector = (collector_factory or make_collector)()
        with (folder/'source.jsonl').open('xb') as stream:
            header = dict(type='header', format='slip-source-capture', version=1, game='iracing',
                          started_utc=datetime.now(timezone.utc).isoformat(),
                          duration_limit_s=seconds, byte_limit=max_bytes,
                          sample_fields=list(SAMPLE_FIELDS), capture_method='EXISTING_LIVE_TELEMETRY',
                          live_coaching_enabled=False, source_units='PER_OBSERVATION_VERIFIED_HEADERS')
            encoded = (json.dumps(header, ensure_ascii=False, allow_nan=False)+'\n').encode('utf-8')
            stream.write(encoded)
            status['bytes'] = len(encoded)
            collector.start()
            while clock()-started < seconds:
                now = clock()
                if prior_poll is not None:
                    status['poll_gap_max_s'] = max(status['poll_gap_max_s'], now-prior_poll)
                prior_poll = now
                if (folder/'stop').exists():
                    reason = 'STOP_REQUESTED'
                    break
                if not injected and port_check():
                    reason = 'APP_BACKEND_STARTED'
                    break
                if not record_rows(stream):
                    reason = 'BYTE_LIMIT'
                    break
                status['elapsed_s'] = max(0., clock()-started)
                atomic_status(folder, status)
                wait(min(.25, max(0., seconds-(clock()-started))))
            collector.stop()
            if reason != 'BYTE_LIMIT' and not record_rows(stream):
                reason = 'BYTE_LIMIT'
    except KeyboardInterrupt:
        reason = 'INTERRUPTED'
    except Exception as exc:
        reason = 'ERROR'
        status['errors'].append(type(exc).__name__)
        raise
    finally:
        if collector is not None:
            collector.stop()
        status.update(state='STOPPED', stop_reason=reason, elapsed_s=max(0., clock()-started))
        atomic_status(folder, status)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=1800)
    args = parser.parse_args()
    try:
        status = capture(args.out, args.seconds)
    except (ValueError, RuntimeError, FileExistsError) as exc:
        parser.error(str(exc))
    print(json.dumps(status, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
