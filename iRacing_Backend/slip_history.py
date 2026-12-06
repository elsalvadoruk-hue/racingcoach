"""Bounded numeric slip history. No SDK, personal names, paths or raw arrays.

The caller owns the worker thread. Unknown/corrupt files are read-only failures;
an unsuccessful save never replaces the last good in-memory snapshot.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid

MAX_ROWS = 1800
MAX_BYTES = 4_000_000
RETENTION_S = 30 * 86400
MAX_SESSIONS = 50
MAX_CORNERS = 64
_LOCK = threading.RLock()
_ANY_REVISION = object()
_HASH = re.compile(r'[0-9a-f]{64}\Z')
SOURCES = {'IRACING_IBT', 'IRACING_LIVE', 'LMU_PYTHON', 'LMU_DUCKDB', 'SYNTHETIC'}
METHODS = {'body_rear_v1', 'body_beta_v1', 'wheel_pair_mean_v1'}
NUMERIC = {
    'conditions': {'fuel': (0, 10000), 'temp': (-100, 150), 'compound': (0, 10000), 'wet': (0, 100)},
    'controls': {'bb': (0, 100), 'abs': (0, 100), 'tc': (0, 100)},
    'metrics': {'time_s': (0.000001, 3600), 'time_error_s': (0, 60), 'entry_speed': (0, 200),
                'end_speed': (0, 200), 'corrections': (0, 10000), 'relifts': (0, 10000),
                'settling_s': (0, 3600), 'brake_at_turnin': (0, 1), 'peak_deg': (-180, 180),
                'brake_release_m': (-100000, 100000), 'brake_release_rate_per_s': (0, 1000),
                'throttle_start_m': (-100000, 100000), 'throttle_ramp_per_s': (0, 1000)},
}
CHECKS = ('source_verified', 'origin_verified', 'geometry_verified', 'full_window',
          'solo', 'undamaged', 'inputs_isolated', 'trajectory_verified')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode('utf-8')).hexdigest()


def finite(value):
    if type(value) not in (float, int):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def clean_pass(row):
    if not isinstance(row, dict):
        return None
    hashes = ('session', 'scope', 'corner', 'window', 'geometry', 'calibration', 'tyre_epoch')
    if any(not isinstance(row.get(k), str) or not _HASH.fullmatch(row[k]) for k in hashes):
        return None
    if row.get('game') not in ('iracing', 'lmu') or row.get('source') not in SOURCES:
        return None
    if (row['source'].startswith('IRACING') and row['game'] != 'iracing'
            or row['source'].startswith('LMU') and row['game'] != 'lmu'):
        return None
    if row.get('method') not in METHODS or row.get('phase') not in ('entry', 'mid', 'exit'):
        return None
    if row.get('validity') not in ('VALID', 'PROVISIONAL', 'INVALID'):
        return None
    if type(row.get('lap')) is not int or not 0 <= row['lap'] <= 100000:
        return None
    start, end = finite(row.get('start_s')), finite(row.get('end_s'))
    if start is None or end is None or not 0 <= start < end or end-start > 3600:
        return None
    result = {k: row[k] for k in (*hashes, 'game', 'source', 'method', 'phase', 'validity', 'lap')}
    result.update(start_s=start, end_s=end)
    setup = row.get('setup')
    result['setup'] = setup if isinstance(setup, str) and _HASH.fullmatch(setup) else None
    result['physical_id'] = digest([result[k] for k in ('game', 'session', 'lap', 'corner')])
    result['id'] = digest([result['physical_id'], result['source'], result['method'], result['phase']])
    checks = row.get('checks')
    result['checks'] = {k: isinstance(checks, dict) and checks.get(k) is True for k in CHECKS}
    for key, fields in NUMERIC.items():
        values = row.get(key)
        if not isinstance(values, dict):
            return None
        result[key] = {}
        for name, (lo, hi) in fields.items():
            value = finite(values.get(name))
            result[key][name] = value if value is not None and lo <= value <= hi else None
    practical = row.get('practical')
    if isinstance(practical,dict):
        if ('measurement_basis' in practical) != ('settling_state' in practical):
            return None
        if 'measurement_basis' in practical:
            basis=practical['measurement_basis']
            if not isinstance(basis,str) or not _HASH.fullmatch(basis):return None
        if ('settling_state' in practical and (not isinstance(practical['settling_state'],str)
                or practical['settling_state'] not in ('not_observed','unavailable','unsettled','settled'))):
            return None
    if (isinstance(practical, dict) and type(practical.get('schema_version')) is int
            and practical['schema_version'] == 1
            and all(isinstance(practical.get(k), str) and _HASH.fullmatch(practical[k])
                    for k in ('run_hash', 'stint_id'))
            and type(practical.get('producer_generation')) is int
            and 0 <= practical['producer_generation'] <= 2**53-1
            and all(type(practical.get(k)) is bool for k in ('window_complete', 'phase_complete'))
            and practical.get('phase_method') in ('native_input_phase_v1', 'position_fallback_v1')):
        # This is observed continuity, not certification of physical geometry,
        # tire state, causal input effects or strict reference eligibility.
        result['practical'] = {k: practical[k] for k in ('schema_version', 'run_hash',
            'producer_generation', 'stint_id', 'window_complete', 'phase_complete', 'phase_method')}
        for key in ('measurement_basis','settling_state'):
            if key in practical:result['practical'][key]=practical[key]
        if practical.get('source_basis') == 'lmu_sdk_body_beta_v1':
            result['practical']['source_basis'] = practical['source_basis']
        if 'traffic_clear' in practical:
            value = practical['traffic_clear']
            result['practical']['traffic_clear'] = value if type(value) is bool else None
        if 'exit_speed_mps' in practical:
            value = finite(practical['exit_speed_mps'])
            result['practical']['exit_speed_mps'] = value if value is not None and 0 <= value <= 200 else None
        if practical.get('window_kind') in ('corner', 'chain'):
            result['practical']['window_kind'] = practical['window_kind']
        members = practical.get('members')
        if (isinstance(members, (list, tuple)) and 1 <= len(members) <= 3
                and all(isinstance(value, str) and 0 < len(value) <= 96 for value in members)
                and len(set(members)) == len(members)):
            result['practical']['members'] = list(members)
    return result


def group_key(row):
    return digest([row.get(k) for k in ('game', 'source', 'scope', 'corner', 'window', 'phase',
                                      'method', 'geometry', 'calibration', 'tyre_epoch')])


def _strict_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('Duplicate key')
        result[key] = value
    return result


class SlipHistory:
    def __init__(self, path=None, *, clock=time.time, limit=MAX_ROWS, max_bytes=MAX_BYTES):
        self.path = Path(path) if path is not None else None
        self.clock = clock
        self.limit = min(MAX_ROWS, max(1, int(limit)))
        self.max_bytes = min(MAX_BYTES, max(256, int(max_bytes)))
        self._rows = []
        self._trials = []
        self._invalid_laps = []
        self.status = 'NOT_LOADED'
        self.revision = None
        self.trimmed = 0

    def _retained(self, rows):
        now = self.clock()
        return sorted((r for r in rows if 0 <= now-r['end_s'] <= RETENTION_S),
                      key=lambda r: (r['start_s'], r['id']))[-self.limit:]

    def _load(self):
        if self.path is None:
            self.status = 'MEMORY_ONLY'
            return True
        try:
            if self.path.stat().st_size > self.max_bytes:
                self.status = 'STORE_TOO_LARGE'
                return False
            with self.path.open('rb') as stream:
                data = stream.read(self.max_bytes+1)
            if len(data) > self.max_bytes:
                self.status = 'STORE_TOO_LARGE'
                return False
            value = json.loads(data, object_pairs_hook=_strict_pairs,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
            if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1:
                self.status = 'STORE_VERSION_UNSUPPORTED'
                return False
            rows = value.get('rows')
            if not isinstance(rows, list) or len(rows) > MAX_ROWS:
                raise ValueError('Invalid rows')
            cleaned = [clean_pass(r) for r in rows]
            if any(r is None for r in cleaned) or len({r['id'] for r in cleaned}) != len(cleaned):
                raise ValueError('Invalid pass')
            from slip_actions import clean_trial
            trials = value.get('trials', [])
            if not isinstance(trials, list) or len(trials) > 64:
                raise ValueError('Invalid trials')
            trials = [clean_trial(t) for t in trials]
            if any(t is None for t in trials) or len({t['group'] for t in trials}) != len(trials):
                raise ValueError('Invalid trial')
            invalid = value.get('invalid_laps', [])
            if not isinstance(invalid, list) or len(invalid) > MAX_ROWS:
                raise ValueError('Invalid lap tombstones')
            for item in invalid:
                if (not isinstance(item, dict) or set(item) != {'session', 'lap', 'at_s'}
                        or not isinstance(item['session'], str) or not _HASH.fullmatch(item['session'])
                        or type(item['lap']) is not int or not 0 <= item['lap'] <= 100000
                        or finite(item['at_s']) is None or item['at_s'] < 0):
                    raise ValueError('Invalid lap tombstone')
            self._rows = cleaned
            self._trials = trials
            self._invalid_laps = invalid
            self.revision = hashlib.sha256(data).hexdigest()
            self.status = 'READY'
            return True
        except FileNotFoundError:
            self._rows, self._trials, self._invalid_laps = [], [], []
            self.revision = None
            self.status = 'MISSING'
            return True
        except (ValueError, TypeError, RecursionError, UnicodeError):
            self.status = 'STORE_CORRUPT'
            return False
        except OSError:
            self.status = 'STORE_UNAVAILABLE'
            return False

    def rows(self):
        with _LOCK:
            self._load()
            return deepcopy(self._retained(self._rows))

    def trials(self):
        with _LOCK:
            self._load()
            return deepcopy(self._trials)

    def snapshot(self):
        with _LOCK:
            readable = self._load()
            return dict(readable=readable, rows=deepcopy(self._retained(self._rows)),
                        trials=deepcopy(self._trials), revision=self.revision, status=self.status)

    def update(self, rows=(), *, invalidate_lap=None, trials=None, expected_revision=_ANY_REVISION):
        with _LOCK:
            if not self._load():
                return False
            if expected_revision is not _ANY_REVISION and self.revision != expected_revision:
                self.status = 'STORE_CHANGED'
                return False
            from slip_actions import clean_trial
            proposed = self._trials if trials is None else trials
            if not isinstance(proposed, list) or len(proposed) > 64:
                self.status = 'INPUT_INVALID'
                return False
            proposed = [clean_trial(t) for t in proposed]
            if any(t is None for t in proposed) or len({t['group'] for t in proposed}) != len(proposed):
                self.status = 'INPUT_INVALID'
                return False
            invalid = {(r['session'], r['lap']): r for r in self._invalid_laps
                       if 0 <= self.clock()-r['at_s'] <= RETENTION_S}
            if invalidate_lap is not None:
                if (not isinstance(invalidate_lap, tuple) or len(invalidate_lap) != 2
                        or not isinstance(invalidate_lap[0], str) or not _HASH.fullmatch(invalidate_lap[0])
                        or type(invalidate_lap[1]) is not int or not 0 <= invalidate_lap[1] <= 100000):
                    self.status = 'INPUT_INVALID'
                    return False
                invalid[invalidate_lap] = dict(session=invalidate_lap[0], lap=invalidate_lap[1], at_s=self.clock())
            if len(invalid) > MAX_ROWS:
                self.status = 'STORE_TOO_LARGE'
                return False  # Never drop a still-relevant invalidation to make room.
            merged = {r['id']: deepcopy(r) for r in self._rows}
            for raw in rows:
                row = clean_pass(raw)
                if row is None:
                    self.status = 'INPUT_INVALID'
                    return False
                if row['validity'] == 'INVALID':
                    invalid[(row['session'], row['lap'])] = dict(session=row['session'], lap=row['lap'], at_s=self.clock())
                old = merged.get(row['id'])
                if old is not None:
                    # Reimports cannot rewrite measurements or resurrect invalid laps.
                    if old['validity'] == 'INVALID':
                        continue
                    expected = dict(old, validity=row['validity'])
                    if row != expected:
                        self.status = 'PASS_CONFLICT'
                        return False
                    if old['validity'] == 'VALID' and row['validity'] == 'PROVISIONAL':
                        continue
                merged[row['id']] = row
            for row in merged.values():
                if (row['session'], row['lap']) in invalid:
                    row['validity'] = 'INVALID'
            if len(invalid) > MAX_ROWS:
                self.status = 'STORE_TOO_LARGE'
                return False
            retained = self._retained(merged.values())
            def encode():
                return json.dumps({'version': 1, 'rows': retained, 'trials': proposed,
                                   'invalid_laps': list(invalid.values())}, allow_nan=False,
                                  separators=(',', ':')).encode('utf-8')
            payload = encode()
            if expected_revision is not _ANY_REVISION and len(payload) > self.max_bytes:
                self.status = 'STORE_TOO_LARGE'
                return False  # A fitted model must not evict its own snapshot while committing.
            while retained and len(payload) > self.max_bytes:
                retained.pop(0)
                payload = encode()
            if len(payload) > self.max_bytes:
                self.status = 'STORE_TOO_LARGE'
                return False
            if self.path is not None:
                temporary = self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with temporary.open('xb') as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    temporary.replace(self.path)
                except OSError:
                    self.status = 'STORE_UNAVAILABLE'
                    return False
                finally:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
            self.trimmed += len(merged)-len(retained)
            self._rows = retained
            self._trials = proposed
            self._invalid_laps = list(invalid.values())
            self.revision = hashlib.sha256(payload).hexdigest()
            self.status = 'SAVED' if self.path else 'MEMORY_ONLY'
            return True

    def summaries(self, rows=None):
        """Retained physical passes only; never a whole-session success rate."""
        rows = self.rows() if rows is None else rows
        sessions = {}
        for row in rows:
            sessions.setdefault(row['session'], {}).setdefault(row['physical_id'], []).append(row)
        result = []
        for session, passes in list(sessions.items())[-MAX_SESSIONS:]:
            values = [r for records in passes.values() for r in records]
            corners = {}
            for records in passes.values():
                item = corners.setdefault(records[0]['corner'], {'retained': 0, 'valid': 0})
                item['retained'] += 1
                item['valid'] += all(r['validity'] == 'VALID' for r in records)
            result.append(dict(session=session, coverage='RETAINED_PASSES_ONLY', count=len(passes),
                               start_s=min(r['start_s'] for r in values), end_s=max(r['end_s'] for r in values),
                               corners=dict(list(corners.items())[-MAX_CORNERS:])))
        return result
