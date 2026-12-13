"""Raw race timing, recorded to learn how iRacing's CarIdxF2Time behaves before any gap call uses it.

Once a second during a race session every car's lap, lap position, F2Time, EstTime, pit road flag and
positions are appended to a gzip'd JSON-lines file in the data folder (timing-logs/). Nothing is said
from it; scripts/read_timing_log.py compares the F2Time gaps with the app's own estimates afterwards.
No driver names are written: cars use their SDK index, number and class. The files stay local unless
the user sends a session log; they are excluded from share copies and patches.
"""
from __future__ import annotations

import gzip
from collections import deque
from dataclasses import dataclass
import json
import logging
import math
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

FORMAT = 'iracing-coach-timing'
VERSION = 1
FIELDS = ['idx', 'class_id', 'lap_completed', 'distance_pct', 'f2_time_s', 'est_time_s', 'on_pit_road',
          'position', 'class_position', 'last_lap_s', 'track_surface']
ROUND = {'distance_pct': 5, 'f2_time_s': 3, 'est_time_s': 3, 'last_lap_s': 3, 'time_remaining_s': 1}
FLUSH_ROWS = 30          # one write every ~30 s of race
KEEP_FILES = 30
logger = logging.getLogger('iRacingLive')


@dataclass(eq=False)
class _Run:
    path: Path
    header: dict
    written: bool = False
    failed: bool = False


def _value(key, value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and math.isfinite(value):
        return round(value, ROUND[key]) if key in ROUND else value
    return None


class TimingLog:
    MAX_PENDING_ROWS = 300
    CLOSE_TIMEOUT_S = 2.

    def __init__(self, folder: Optional[Path | str] = None, *, background=False):
        self.folder = Path(folder) if folder else None   # None: nothing is written (tests, LiveTelemetry alone)
        self.run_id: Optional[str] = None
        self._run: Optional[_Run] = None
        self.rows: list[str] = []
        self.last_time: Optional[float] = None
        self.finish_marker = None
        self.background = bool(background and self.folder is not None)
        self._condition = threading.Condition()
        self._queue = deque()
        self._pending_rows = 0
        self._ticket = self._written_ticket = 0
        self._closed = False
        self.dropped_rows = self.write_failures = 0
        self._unavailable_runs = deque(maxlen=2 * KEEP_FILES)
        self._worker_exited = True
        self.worker = None
        if self.background:
            self.resume()

    @property
    def path(self):
        return self._run.path if self._run is not None else None

    @path.setter
    def path(self, value):
        # Synchronous offline tools may choose a deterministic filename before flushing.
        if self._run is not None:
            self._run.path = value

    @property
    def queued_rows(self):
        with self._condition:
            return self._pending_rows

    def resume(self):
        if not self.background:
            self._closed = False
            return
        with self._condition:
            self._closed = False
            if self.worker is not None and self.worker.is_alive() and not self._worker_exited:
                return
            self._worker_exited = False
            self.worker = threading.Thread(target=self._write, name='timing-log-writer', daemon=True)
            self.worker.start()

    def record(self, race: dict[str, Any], run_id: str, session_time: float, *, identity=None, wall_time=None) -> None:
        if self._closed or self.folder is None or not race or str(race.get('session_type') or '').lower() != 'race':
            return
        if run_id != self.run_id:
            self.flush()
            self.run_id, self._run, self.last_time = run_id, None, None
            self.finish_marker = None
        if (self._run is not None and self._run.failed) or (self.last_time is not None and session_time <= self.last_time):
            return
        self.last_time = session_time
        if self.path is None:
            header = self._header(race, run_id)
            if identity and isinstance(wall_time, (int, float)) and math.isfinite(wall_time):
                header['identity'] = {key: identity.get(key) for key in ('game', 'car_path', 'track_path')}
                header['identity']['session_type'] = race.get('session_type')
                header['session_utc_offset'] = round(wall_time - session_time, 3)
            self._run = _Run(self._new_file(race), header)
        cars = [[_value(key, car.get(key)) for key in FIELDS] for car in (race.get('cars') or [])[:128]]
        row = {'t': round(session_time, 3), 'state': race.get('state'), 'flags': race.get('flags'),
               'own': race.get('player_idx'), 'remain_s': _value('time_remaining_s', race.get('time_remaining_s')),
               'c': cars}
        if race.get('game') == 'lmu':
            # A projected or held position needs its own clock, even when telemetry advances.
            source = race.get('position_source')
            row['position_source'] = source if source in ('OBSERVED', 'EXTRAPOLATED', 'HELD') else None
            for key, digits in (('scoring_sample_time', 3), ('position_age_s', 9)):
                value = race.get(key)
                row[key] = round(value, digits) if type(value) in (int, float) and math.isfinite(value) else None
        self.rows.append(json.dumps(row, separators=(',', ':')))
        state = race.get('state')
        marker = None
        if state in (5, 6):
            own = next((car for car in race.get('cars') or [] if car.get('idx') == race.get('player_idx')), {})
            marker = (state, _value('lap_completed', own.get('lap_completed')))
        finished = marker is not None and marker != self.finish_marker
        self.finish_marker = marker
        if len(self.rows) >= FLUSH_ROWS or finished:
            self.flush()

    def flush(self) -> None:
        """Request a bounded write. Production never waits for disk under the live lock."""
        if not self.rows or self.path is None:
            self.rows = []
            return
        rows, self.rows = self.rows, []
        if not self.background:
            self._write_rows(self._run, rows)
            return
        with self._condition:
            if self._closed or self._run.failed:
                return
            while self._queue and self._pending_rows + len(rows) > self.MAX_PENDING_ROWS:
                discarded_run, discarded, _ = self._queue.popleft()
                self._pending_rows -= len(discarded)
                self.dropped_rows += len(discarded)
                self._mark_unavailable(discarded_run)
            self._ticket += 1
            self._queue.append((self._run, rows, self._ticket))
            self._pending_rows += len(rows)
            self._condition.notify()

    def _mark_unavailable(self, run):
        identifier = run.header['run_id']
        if identifier not in self._unavailable_runs:
            self._unavailable_runs.append(identifier)

    def flush_wait(self, timeout=2., *, run_id=None) -> bool:
        """Export barrier, called outside LiveTelemetry.lock after flush()."""
        if not self.background:
            self.flush()
            return True
        with self._condition:
            ticket = self._ticket
            identifier = self.run_id if run_id is None else run_id
            done = self._condition.wait_for(lambda: self._written_ticket >= ticket, timeout=timeout)
            return done and identifier not in self._unavailable_runs

    def _write_rows(self, run, rows):
        if not run.written:
            run.path.parent.mkdir(parents=True, exist_ok=True)
            folder = run.path.parent.resolve()
            files = sorted(folder.glob('timing-*.jsonl.gz'), key=lambda p: p.stat().st_mtime_ns)
            for old in files[:max(0, len(files) - KEEP_FILES + 1)]:
                if old.resolve().parent != folder:
                    raise ValueError('Timing log path leaves its folder')
                old.unlink(missing_ok=True)
        with gzip.open(run.path, 'at', encoding='utf-8') as handle:
            if not run.written:
                handle.write(json.dumps(run.header, ensure_ascii=False) + '\n')
            handle.write('\n'.join(rows) + '\n')
        run.written = True

    def _write(self):
        reported_drops = 0
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._queue or self._closed)
                if not self._queue:
                    self._worker_exited = True
                    return
                run, rows, ticket = self._queue.popleft()
                self._pending_rows -= len(rows)
                dropped = self.dropped_rows
            if dropped != reported_drops:
                logger.warning('Timing log queue full; oldest rows discarded (total %d)', dropped)
                reported_drops = dropped
            if not run.failed:
                try:
                    self._write_rows(run, rows)
                except Exception:
                    run.failed = True
                    self.write_failures += 1
                    logger.exception('Race timing log failed; recording stopped for this run')
            with self._condition:
                if run.failed:
                    self._mark_unavailable(run)
                self._written_ticket = ticket
                self._condition.notify_all()

    def close(self):
        self.flush()
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        if self.worker is not None and self.worker is not threading.current_thread():
            self.worker.join(timeout=self.CLOSE_TIMEOUT_S)

    def _header(self, race, run_id):
        classes = {}
        for car in race.get('cars') or []:
            if car.get('class_id') is not None:
                classes[str(car['class_id'])] = {'name': car.get('class_name'), 'est_lap_s': car.get('class_est_lap_s')}
        return {'format': FORMAT, 'version': VERSION, 'run_id': run_id, 'track': race.get('track_name'),
                'track_length_m': race.get('track_length_m'), 'session_duration_s': race.get('session_duration_s'),
                'total_laps': race.get('total_laps'), 'classes': classes, 'fields': FIELDS,
                'entries': [{'idx': c.get('idx'), 'number': c.get('number'), 'is_pace_car': bool(c.get('is_pace_car'))}
                            for c in (race.get('cars') or [])[:128]],
                'written': time.strftime('%Y-%m-%d %H:%M:%S')}

    def _new_file(self, race):
        # Name selection only: filesystem access belongs to the writer.
        track = re.sub(r'[^\w-]+', '-', str(race.get('track_name') or 'track')).strip('-')[:40] or 'track'
        return self.folder / f"timing-{time.strftime('%Y%m%d-%H%M%S')}-{track}-{uuid.uuid4().hex[:8]}.jsonl.gz"


def read(path: Path | str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Header and rows of one timing file (rows' cars as dicts)."""
    header, rows = {}, []
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        for line in handle:
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get('format') == FORMAT:
                header = item
                continue
            fields = header.get('fields') or FIELDS
            item['c'] = [dict(zip(fields, car)) for car in item.get('c') or []]
            rows.append(item)
    return header, rows
