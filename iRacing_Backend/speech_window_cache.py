"""Bounded persistence of the existing learner's observed clean speech windows.

Reader contract: configure(learner, identity=..., sample=..., run_id=...) before
learner.ingest(sample), then observe(learner) before learner.view(sample).
Both calls use memory only. File reads/writes belong to one lazy worker, which
never accesses the current learner. Unknown conditions retain ordinary local
learning but cannot authorize persistence or restoration.
"""
from collections import deque
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from radio_policy import LearnedLap


FORMAT = 'racingcoach-speech-windows'
VERSION = 1
# v1 missed initial flags; v2 could count a lap whose conditions changed near
# its start. Aggregated cells cannot revalidate either boundary retroactively.
MEASUREMENT_VERSION = 'track-speech-windows-v3-bins200-mask-c108-condition-boundaries'
MAX_SCOPES = 16
MAX_BYTES = 2 * 1024 * 1024
TTL_SECONDS = 7 * 24 * 60 * 60
# One missed 1 Hz setup refresh can recover, but prolonged uncertainty cannot
# authorize old windows. The unverified period itself never supplies a window.
CONDITION_GAP_SECONDS = 2.
_HEX = re.compile(r'[0-9a-f]{64}')


def _text(value, *, empty=False, limit=192):
    return (type(value) is str and len(value) <= limit and (empty or bool(value))
            and value == value.strip() and not any(ord(c) < 32 for c in value))


def _number(value, low, high):
    try:
        return type(value) in (int, float) and math.isfinite(value) and low <= value <= high
    except OverflowError:
        return False


def _conditions_for(sample):
    """Return individual observed values, so one missing field hides no change."""
    conditions = {}
    if not isinstance(sample, dict):
        return conditions
    setup = sample.get('setup_fingerprint')
    if type(setup) is str and _HEX.fullmatch(setup):
        conditions['setup_fingerprint'] = setup
    compound = sample.get('tire_compound')
    if _number(compound, 0, 255) and float(compound).is_integer():
        conditions['tire_compound'] = {'code': int(compound)}
    elif _text(compound, limit=80):
        conditions['tire_compound'] = {'name': compound}
    wetness = sample.get('track_wetness')
    if _number(wetness, 0, 7) and float(wetness).is_integer():
        conditions['track_wetness'] = int(wetness)
    declared = sample.get('declared_wet') if 'declared_wet' in sample else 'absent'
    if 'declared_wet' not in sample or type(declared) is bool:
        conditions['declared_wet'] = declared
    return conditions


def scope_for(identity, sample, *, measurement_version=MEASUREMENT_VERSION):
    """Only explicitly observed identities and conditions produce a cache key.

    Empty layout is a known default; missing/None layout is unknown. A missing
    optional declared-wet channel differs from an explicitly unknown/invalid
    value. Setup, compound and wetness are required measurements, never defaults.
    """
    if not isinstance(identity, dict) or not isinstance(sample, dict):
        return None
    game = identity.get('game')
    if game not in ('iracing', 'lmu') or not _text(measurement_version, limit=96):
        return None
    for name in ('track_path', 'car_path', 'track_config'):
        if not _text(identity.get(name), empty=name == 'track_config'):
            return None
    conditions = _conditions_for(sample)
    if len(conditions) != 4:
        return None
    return dict(game=game, track_path=identity['track_path'],
                track_config=identity['track_config'], car_path=identity['car_path'],
                **conditions,
                measurement_version=measurement_version)


def _key(scope):
    return hashlib.sha256(json.dumps(scope, sort_keys=True, ensure_ascii=True,
                                     separators=(',', ':')).encode('ascii')).hexdigest()


def _clean_scope(scope, measurement_version):
    if not isinstance(scope, dict):
        return None
    compound = scope.get('tire_compound')
    if not isinstance(compound, dict) or len(compound) != 1:
        return None
    sample = dict(setup_fingerprint=scope.get('setup_fingerprint'),
                  tire_compound=compound.get('code', compound.get('name')),
                  track_wetness=scope.get('track_wetness'))
    if scope.get('declared_wet') != 'absent':
        sample['declared_wet'] = scope.get('declared_wet')
    expected = scope_for(scope, sample, measurement_version=measurement_version)
    return expected if expected == scope else None


def _lap(lap, *, encoded=False):
    if encoded:
        if not isinstance(lap, list) or not 188 <= len(lap) <= 200:
            return None
        pairs = []
        for row in lap:
            if not isinstance(row, list) or len(row) != 4:
                return None
            pairs.append((row[0], row[1:]))
    else:
        if not isinstance(lap, (dict, LearnedLap)) or not 188 <= len(lap) <= 200:
            return None
        pairs = list(lap.items())
    cleaned = {}
    for cell, values in pairs:
        if type(cell) is not int or not 0 <= cell < 200 or cell in cleaned:
            return None
        if not isinstance(values, (tuple, list)) or len(values) != 3:
            return None
        if not all(_number(value, 0., 30.) for value in values):
            return None
        total, quiet, brief = values
        if total <= 0 or not 0 <= quiet <= brief <= total:
            return None
        cleaned[cell] = (float(total), float(quiet), float(brief))
    if not 10. <= sum(values[0] for values in cleaned.values()) <= 1800.:
        return None
    return cleaned


def _encode(laps):
    return [[[cell, *values] for cell, values in sorted(lap.items())] for lap in laps]


class SpeechWindowCache:
    """At most 16 exact scopes, seven days old, with no reader-loop file I/O."""
    def __init__(self, path=None, *, clock=time.time, measurement_version=MEASUREMENT_VERSION):
        if path is None:
            from app_settings import data_dir
            configured = os.getenv('IRACING_SPEECH_WINDOW_CACHE_PATH', '').strip()
            path = Path(configured) if configured else data_dir() / 'speech-windows.json'
        self.path = Path(path)
        self.clock = clock
        self.measurement_version = measurement_version
        self._lock = threading.Condition()
        self._wake = threading.Event()
        self._ready = threading.Event()
        self._thread = None
        self._closed = False
        self._entries = {}
        self._pending = {}
        self._submitted = self._finished = 0
        self._learner = self._token = self._scope = None
        self._context = None
        self._conditions = {}
        self._scope_at = None
        self._suspended = None
        self._resuming_refs = []
        self._unverified = False
        self._discard_partial = False
        self._restored_refs = []
        self._saved_signature = None
        self.last_error = None

    def configure(self, learner, *, identity, sample, run_id):
        """Fence unverified windows, retaining only brief same-run local history."""
        if self._closed:
            return False
        scope = scope_for(identity, sample, measurement_version=self.measurement_version)
        if not _text(run_id, limit=256):
            scope = None
        cache_key = _key(scope) if scope is not None else None
        identity = identity if isinstance(identity, dict) else {}
        context = (run_id if _text(run_id, limit=256) else None,
                   identity.get('game') if identity.get('game') in ('iracing', 'lmu') else None,
                   *(identity.get(name) if _text(identity.get(name), empty=name == 'track_config')
                     else None for name in ('track_path', 'track_config', 'car_path')))
        conditions = _conditions_for(sample)
        new_context = learner is not self._learner or context != self._context
        changed = any(name in self._conditions and value != self._conditions[name]
                      for name, value in conditions.items())
        at = sample.get('session_time') if isinstance(sample, dict) else None
        at = at if _number(at, 0., 1e12) else None
        if new_context or changed:
            learner.reset()
            # A confirmed change remains a boundary even if another condition
            # is missing. Incomplete-from-start sessions (LMU setup) can still
            # learn locally, but cannot inherit a formerly known scope.
            self._unverified = (not new_context and scope is None
                                and (self._scope is not None or self._unverified))
            self._suspended = None
            self._resuming_refs = []
            self._discard_partial = (not new_context and changed
                                     or learner is self._learner
                                     and self._scope is None and scope is not None)
            self._restored_refs = []
            self._saved_signature = None
            if new_context:
                self._conditions = {}
        elif self._scope is not None and scope is None:
            restored_ids = {id(lap) for lap in self._restored_refs}
            fresh = [*self._resuming_refs,
                     *(lap for lap in learner.laps if id(lap) not in restored_ids)]
            self._suspended = (self._scope, fresh, self._scope_at)
            self._resuming_refs = []
            self._unverified = True
            learner.reset()
            self._restored_refs = []
        elif self._scope is None and scope is not None:
            retained = []
            if self._suspended is not None:
                previous_scope, fresh, since = self._suspended
                if (previous_scope == scope and since is not None and at is not None
                        and 0 <= at - since <= CONDITION_GAP_SECONDS):
                    retained = fresh
            learner.reset()
            # Keep identities/TTL, but wait for a new measured approach rate
            # before exposing a window, just as for a normal disk restore.
            self._resuming_refs = retained
            self._suspended = None
            self._restored_refs = []
            # Even a return in the first 3% of a lap crossed uncertainty.
            # ingest would otherwise accept it as a normal first frame.
            self._discard_partial = True
            if not retained:
                self._saved_signature = None
        elif scope is None and self._unverified:
            # No unknown-period lap or partial may later be labelled as known.
            learner.reset()
        if self._suspended is not None:
            since = self._suspended[2]
            if since is None or at is None or not 0 <= at - since <= CONDITION_GAP_SECONDS:
                self._suspended = None
        if scope is not None:
            self._unverified = False
        self._learner, self._context = learner, context
        self._token, self._scope = (run_id, cache_key), scope
        self._conditions.update(conditions)
        self._scope_at = at if scope is not None else None
        if scope is not None:
            self._start()
        return scope is not None

    def _start(self):
        with self._lock:
            if self._closed or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._worker,
                                            name='speech-window-cache', daemon=True)
            self._thread.start()

    def observe(self, learner):
        """Restore matching history or enqueue newly observed clean laps only."""
        if self._closed or learner is not self._learner:
            return False
        if self._discard_partial:
            learner.clean = False
            self._discard_partial = False
        if self._scope is None or getattr(learner, 'BINS', None) != 200:
            return False
        current_rate = (learner.previous is not None and learner.rates
                        and all(_number(rate, 1e-12, 1.) for rate in learner.rates))
        if self._resuming_refs and current_rate:
            learner.laps = deque([*self._resuming_refs, *learner.laps], maxlen=3)
            self._resuming_refs = []
        restored = False
        restored_ids = {id(lap) for lap in self._restored_refs}
        fresh = [lap for lap in learner.laps if id(lap) not in restored_ids]
        # Two fresh current samples establish a measured approach rate before
        # old history can produce a window. Current rates are never imported.
        if not self._restored_refs and len(fresh) < 2 and current_rate:
            with self._lock:
                entry = self._entries.get(self._token[1]) if self._ready.is_set() else None
            if entry is not None and self._valid_entry(entry) is not None:
                slots = 3 - len(fresh)
                restored_laps = [LearnedLap(lap, learner.BINS) for lap in entry['clean_laps'][-slots:]]
                learner.laps = deque([*restored_laps, *fresh], maxlen=3)
                self._restored_refs = restored_laps
                restored = True
        if len(fresh) >= 2:
            signature = tuple(id(lap) for lap in fresh)
            if signature != self._saved_signature:
                clean_laps = [_lap(lap) for lap in fresh[-3:]]
                if all(lap is not None for lap in clean_laps):
                    entry = dict(scope=dict(self._scope), updated_at=self.clock(),
                                 observed_clean_laps=True, clean_laps=clean_laps)
                    with self._lock:
                        if self._closed:
                            return restored
                        self._pending[self._token[1]] = entry
                        while len(self._pending) > MAX_SCOPES:
                            self._pending.pop(next(iter(self._pending)))
                        self._submitted += 1
                    self._saved_signature = signature
                    self._wake.set()
        return restored

    def _valid_entry(self, entry):
        if not isinstance(entry, dict) or entry.get('observed_clean_laps') is not True:
            return None
        scope = _clean_scope(entry.get('scope'), self.measurement_version)
        updated = entry.get('updated_at')
        now = self.clock()
        if scope is None or not _number(updated, 0., now + 60.) or now - updated > TTL_SECONDS:
            return None
        laps = entry.get('clean_laps')
        if not isinstance(laps, list) or not 2 <= len(laps) <= 3:
            return None
        cleaned = [_lap(lap) for lap in laps]
        return {**entry, 'scope': scope, 'clean_laps': cleaned} if all(lap is not None for lap in cleaned) else None

    def _read_file(self):
        try:
            if self.path.stat().st_size > MAX_BYTES:
                return {}
            with self.path.open('rb') as stream:
                content = stream.read(MAX_BYTES + 1)
            if len(content) > MAX_BYTES:
                return {}
            data = json.loads(content)
            if (not isinstance(data, dict) or data.get('format') != FORMAT
                    or type(data.get('version')) is not int or data['version'] != VERSION
                    or data.get('measurement_version') != self.measurement_version
                    or not isinstance(data.get('scopes'), list) or len(data['scopes']) > MAX_SCOPES):
                return {}
            entries = {}
            for item in data['scopes']:
                if not isinstance(item, dict) or not isinstance(item.get('laps'), list):
                    continue
                laps = [_lap(lap, encoded=True) for lap in item['laps']]
                if not all(lap is not None for lap in laps):
                    continue
                entry = self._valid_entry({**item, 'clean_laps': laps})
                if entry is not None:
                    entries[_key(entry['scope'])] = entry
            return entries
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            return {}

    def _write_file(self, entries):
        scopes = [{k: entry[k] for k in ('scope', 'updated_at', 'observed_clean_laps')}
                  | {'laps': _encode(entry['clean_laps'])} for entry in entries.values()]
        payload = json.dumps(dict(format=FORMAT, version=VERSION,
                                  measurement_version=self.measurement_version,
                                  scopes=scopes), ensure_ascii=True, allow_nan=False,
                             separators=(',', ':')).encode('utf-8')
        if len(payload) > MAX_BYTES:
            raise ValueError('speech-window cache exceeds byte limit')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix='.speech-windows-',
                                             suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _worker(self):
        entries = self._read_file()
        with self._lock:
            self._entries = entries
            self._ready.set()
            self._lock.notify_all()
        while True:
            self._wake.wait()
            self._wake.clear()
            with self._lock:
                pending, self._pending = self._pending, {}
                revision = self._submitted
                closed = self._closed
            if pending:
                entries = {key: entry for key, entry in entries.items()
                           if self._valid_entry(entry) is not None}
                entries.update(pending)
                entries = dict(sorted(entries.items(), key=lambda item: item[1]['updated_at'])[-MAX_SCOPES:])
                try:
                    self._write_file(entries)
                    self.last_error = None
                except (OSError, ValueError, TypeError, OverflowError):
                    self.last_error = 'write_failed'
                with self._lock:
                    self._entries = entries
            with self._lock:
                self._finished = revision
                self._lock.notify_all()
                if closed and not self._pending:
                    return

    def wait_ready(self, timeout=2.):
        """Startup/tests only; never call from the telemetry reader."""
        return self._thread is not None and self._ready.wait(timeout)

    def flush(self, timeout=2.):
        """Shutdown/tests only; wait for already submitted writes."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._finished < self._submitted:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._lock.wait(remaining)
        return True

    def close(self, *, wait=True):
        with self._lock:
            self._closed = True
            worker = self._thread
        self._wake.set()
        if wait and worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3.)
