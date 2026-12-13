"""Durable personal lap records, independent of the lifetime of recording files."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3

from personal_reference import identity

# Recheck retained source files once for the expanded exact class identity.
VERSION = 'personal-bests-v3-class'
GAMES = {'iracing', 'lmu'}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def scope_for(metadata, game):
    if game not in GAMES:
        raise ValueError('Unsupported game')
    key = identity(metadata)
    if not key['car'] or not key['track']:
        return None
    return dict(game=game, **key)


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _class_label(value):
    from driver_history_metrics import display_labels
    label = display_labels({'car_name': value})['car']
    return '' if label.casefold() in {'unknown class', 'unknown', 'none', 'null', 'n/a', '0'} else label


def classification_for(telemetry, game):
    """Use the recording's own class evidence, never a model-name substring."""
    if game == 'lmu':
        name = _class_label((telemetry.metadata or {}).get('car_class'))
        return dict(key='lmu:name:' + name.casefold(), name=name) if name else None
    from setup_capabilities import GT3, GTE, GTP
    # CarClassID describes event groupings and varies across series. Real files
    # also reuse one ID across unrelated cars. Use stable, exact vehicle paths.
    # Class identity alone does not establish documented setup permissions.
    families = {'GT3': (*GT3, 'lamborghinitemerariogt3'), 'GTE': GTE, 'GTP': GTP,
                'GT4': ('amvantagegt4', 'bmwm4gt4', 'bmwm4gt4g82', 'mclaren570sgt4', 'mercedesamggt4', 'porsche718gt4'),
                'LMP2': ('dallarap217',),
                'Porsche Cup': ('porsche991cup', 'porsche992cup', 'porsche9922cup')}
    keys = {'GT3':'gt3', 'GT4':'gt4', 'GTE':'gte', 'GTP':'gtp', 'LMP2':'lmp2', 'Porsche Cup':'porsche-cup'}
    path = str((telemetry.metadata or {}).get('car_path') or '').strip('/\\').casefold()
    for name, paths in families.items():
        if path in paths:
            return dict(key='iracing:class:' + keys[name], name=name)
    info = telemetry.session_info or {}
    drivers = info.get('DriverInfo', {}) if isinstance(info, dict) else {}
    if not isinstance(drivers, dict):
        return None
    own = _number(drivers.get('DriverCarIdx'))
    entries = drivers.get('Drivers')
    if own is None or own < 0 or not own.is_integer() or not isinstance(entries, list):
        return None
    matches = [driver for driver in entries if isinstance(driver, dict) and _number(driver.get('CarIdx')) == own]
    if len(matches) != 1:
        return None
    driver = matches[0]
    name = _class_label(driver.get('CarClassShortName') or driver.get('CarClassName'))
    exact_names = {label.casefold(): label for label in families}
    exact_names.update({'gt3 class':'GT3', 'gt4 class':'GT4', 'gte class':'GTE', 'gtp class':'GTP',
                        'lmp2 class':'LMP2', 'porsche cup class':'Porsche Cup'})
    family = exact_names.get(name.casefold())
    return dict(key='iracing:class:' + keys[family], name=family) if family else None


def _known_class(value, game):
    if not isinstance(value, dict):
        return None
    key, name = value.get('key'), _class_label(value.get('name'))
    if not isinstance(key, str) or not key.startswith(game + ':') or len(key) > 160 or not name:
        return None
    return dict(key=key, name=name)


def recording_records(telemetry, source_id):
    """Use the existing reader's valid/complete policy; never infer from filenames."""
    import numpy as np
    from driver_history_index import _imported_reference
    from driver_history_metrics import display_labels
    from session_log_extras import recording_window

    metadata = telemetry.metadata or {}
    game = 'lmu' if metadata.get('game') == 'lmu' else 'iracing'
    scope = scope_for(metadata, game)
    result = dict(schema_version=1, source_id=source_id, game=game, observations=[],
                  scope=scope, labels=display_labels(metadata), classification=classification_for(telemetry, game), laps=[])
    if _imported_reference(telemetry):
        return {'skip_reason': 'IMPORTED_REFERENCE'}
    if scope is None:
        return result
    times = np.asarray(telemetry.channels.get('SessionTime', []), dtype=float)
    replay = telemetry.channels.get('IsReplayPlaying')
    nums = telemetry.channels.get('SessionNum')
    anchor = None
    window = recording_window(telemetry.path)
    rate = _number(telemetry.tick_rate)
    if (times.ndim == 1 and len(times) > 1 and window is not None
            and np.all(np.isfinite(times)) and np.all(np.diff(times) >= 0)
            and abs(times[-1] - times[0] - (window[1] - window[0])) <= max(.05, 3 / rate if rate and rate > 0 else .05)):
        anchor = window[0] - float(times[0])
    for lap in telemetry.laps:
        seconds = _number(lap.lap_time_s)
        start, end = lap.start_idx, lap.end_idx
        if (not lap.valid or not lap.complete or seconds is None or not 0 < seconds <= 86400
                or not 0 <= start < end < len(times)):
            continue
        stamp = times[start:end + 1]
        if not np.all(np.isfinite(stamp)) or np.any(np.diff(stamp) < 0):
            continue
        if replay is not None:
            states = np.asarray(replay)[start:end + 1]
            if len(states) != len(stamp) or np.any(~np.isin(states, [0, False])):
                continue
        if nums is not None:
            states = np.asarray(nums)[start:end + 1]
            if len(states) != len(stamp) or not np.all(np.isfinite(states)) or not np.all(states == states[0]):
                continue
        occurred = None
        if anchor is not None:
            try:
                occurred = datetime.fromtimestamp(anchor + float(times[end]), timezone.utc).isoformat(timespec='milliseconds')
            except (ValueError, OverflowError, OSError):
                pass
        milliseconds = round(seconds * 1000)
        # Content hashes deduplicate renamed copies; UTC laps also deduplicate
        # overlapping/split recordings without exposing names or paths.
        event = ([scope, occurred, lap.lap_number, milliseconds] if occurred else
                 [scope, source_id, start, end, lap.lap_number, milliseconds])
        result['laps'].append(dict(event_id=digest(event), recorded_at=occurred,
                                   lap_number=int(lap.lap_number), lap_time_ms=milliseconds))
    return result


class PersonalBestStore:
    def __init__(self, path=None):
        if path is None:
            from app_settings import data_dir
            path = os.getenv('IRACING_PERSONAL_BESTS_PATH') or data_dir() / 'personal-bests.sqlite3'
        self.path = Path(path)

    @contextmanager
    def connection(self, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=10)
            db.executescript('''
                CREATE TABLE IF NOT EXISTS scopes (
                    id TEXT PRIMARY KEY, game TEXT NOT NULL, identity_json TEXT NOT NULL, labels_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS laps (
                    event_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, source_id TEXT NOT NULL,
                    recorded_at TEXT, lap_number INTEGER NOT NULL, lap_time_ms INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS personal_best_scope ON laps(scope_id, recorded_at);
                CREATE TABLE IF NOT EXISTS files (
                    game TEXT NOT NULL, path_key TEXT NOT NULL, size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL, version TEXT NOT NULL, PRIMARY KEY(game,path_key));
            ''')
        else:
            db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
            db.execute('PRAGMA query_only=ON')
        db.row_factory = sqlite3.Row
        try:
            yield db
            if write:
                db.commit()
        except Exception:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def remember(self, payload, checkpoint=None):
        scope = payload.get('scope')
        if payload.get('skip_reason') or scope is None:
            return 0
        if (payload.get('game') not in GAMES or scope.get('game') != payload['game']
                or not scope.get('car') or not scope.get('track')
                or not isinstance(payload.get('source_id'), str) or len(payload['source_id']) != 64):
            raise ValueError('Invalid personal lap source')
        rows = []
        for lap in payload['laps']:
            stamp = lap['recorded_at']
            if stamp is not None:
                parsed = datetime.fromisoformat(stamp)
                if parsed.tzinfo is None:
                    raise ValueError('A UTC lap timestamp is required')
                stamp = parsed.astimezone(timezone.utc).isoformat(timespec='milliseconds')
            if (type(lap['lap_time_ms']) is not int or not 0 < lap['lap_time_ms'] <= 86400000
                    or type(lap['lap_number']) is not int or lap['lap_number'] < 0
                    or not isinstance(lap['event_id'], str) or len(lap['event_id']) != 64):
                raise ValueError('Invalid personal lap')
            rows.append((lap['event_id'], digest(scope), payload['source_id'], stamp,
                         lap['lap_number'], lap['lap_time_ms']))
        with self.connection(write=True) as db:
            # Enrich the existing scope without changing its ID or lap IDs. A
            # scope with conflicting class evidence cannot group other models.
            previous = db.execute('SELECT labels_json FROM scopes WHERE id=?', (digest(scope),)).fetchone()
            old_labels = json.loads(previous['labels_json']) if previous else {}
            labels = {key: value for key, value in payload.get('labels', {}).items()
                      if key not in {'class_key', 'class_name', 'class_conflict'}}
            old_class = _known_class(dict(key=old_labels.get('class_key'), name=old_labels.get('class_name')), scope['game'])
            new_class = _known_class(payload.get('classification'), scope['game'])
            if old_labels.get('class_conflict') or (old_class and new_class and old_class['key'] != new_class['key']):
                labels['class_conflict'] = True
            elif new_class or old_class:
                chosen = new_class or old_class
                labels.update(class_key=chosen['key'], class_name=chosen['name'])
            db.execute('INSERT INTO scopes VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET labels_json=excluded.labels_json',
                       (digest(scope), scope['game'], json.dumps(scope), json.dumps(labels, ensure_ascii=False)))
            before = db.total_changes
            db.executemany('INSERT OR IGNORE INTO laps VALUES(?,?,?,?,?,?)', rows)
            added = db.total_changes - before
            if checkpoint:
                self._checkpoint(db, *checkpoint)
        return added

    @staticmethod
    def _checkpoint(db, game, path_key, size, mtime):
        db.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?,?)', (game, path_key, size, mtime, VERSION))

    def checkpoint(self, game, path_key, size, mtime):
        with self.connection(write=True) as db:
            self._checkpoint(db, game, path_key, size, mtime)

    def checkpoints(self, game):
        if not self.path.exists():
            return {}
        with self.connection() as db:
            return {row['path_key']: (row['size'], row['mtime_ns']) for row in
                    db.execute('SELECT * FROM files WHERE game=? AND version=?', (game, VERSION))}

    def view(self, scope_id, game):
        output = dict(scope_id=scope_id, game=game, labels={}, best=None, course_best=None,
                      course_best_scope='UNAVAILABLE', course_class=None, history=[], lap_count=0)
        if not self.path.exists():
            return output
        with self.connection() as db:
            scope = db.execute('SELECT * FROM scopes WHERE id=? AND game=?', (scope_id, game)).fetchone()
            if scope is None:
                return output
            rows = [dict(row) for row in db.execute(
                'SELECT event_id,recorded_at,lap_number,lap_time_ms FROM laps WHERE scope_id=? ORDER BY recorded_at,lap_time_ms,event_id', (scope_id,))]
            key = json.loads(scope['identity_json'])
            own_labels = json.loads(scope['labels_json'])
            classification = None if own_labels.get('class_conflict') else _known_class(
                dict(key=own_labels.get('class_key'), name=own_labels.get('class_name')), game)
            output.update(course_best_scope='SAME_CLASS' if classification else 'SAME_CAR',
                          course_class=classification['name'] if classification else None)
            restriction = ("json_extract(scopes.labels_json,'$.class_key')=? AND COALESCE(json_extract(scopes.labels_json,'$.class_conflict'),0)=0"
                           if classification else 'laps.scope_id=?')
            course = db.execute('''
                SELECT laps.event_id,laps.recorded_at,laps.lap_number,laps.lap_time_ms,
                       laps.scope_id,scopes.labels_json,scopes.identity_json
                FROM laps JOIN scopes ON scopes.id=laps.scope_id
                WHERE scopes.game=? AND json_extract(scopes.identity_json,'$.track')=?
                    AND json_extract(scopes.identity_json,'$.layout')=?
                    AND (''' + restriction + ''')
                ORDER BY laps.lap_time_ms,laps.recorded_at IS NULL,laps.recorded_at,laps.event_id
                LIMIT 1
            ''', (game, key['track'], key['layout'], classification['key'] if classification else scope_id)).fetchone()
        if course is not None:
            from driver_history_metrics import display_labels
            course_best = dict(course)
            labels = json.loads(course_best.pop('labels_json'))
            course_key = json.loads(course_best.pop('identity_json'))
            car_name = labels.get('car', '')
            if game == 'lmu':
                from lmu_car_models import model_for
                car_name = model_for(car_name, course_key['car']) or car_name
            output['course_best'] = {**course_best, 'car_name': display_labels({'car_name': car_name})['car']}
        output.update(labels=json.loads(scope['labels_json']), lap_count=len(rows))
        best_ms, history = None, []
        # Every native dated improvement counts, even if an older recording was
        # imported later. Unknown dates never invent an update chronology.
        for row in sorted((row for row in rows if row['recorded_at']), key=lambda row: (row['recorded_at'], -row['lap_time_ms'], row['event_id'])):
            if best_ms is None or row['lap_time_ms'] < best_ms:
                history.append({**row, 'improvement_ms': best_ms - row['lap_time_ms'] if best_ms is not None else None})
                best_ms = row['lap_time_ms']
        unknown = [row for row in rows if not row['recorded_at']]
        if unknown:
            quickest = min(unknown, key=lambda row: (row['lap_time_ms'], row['event_id']))
            if best_ms is None or quickest['lap_time_ms'] < best_ms:
                history.append({**quickest, 'improvement_ms': None})
        history.sort(key=lambda row: (row['lap_time_ms'], row['recorded_at'] or '', row['event_id']))
        output.update(history=history, best=history[0] if history else None)
        return output
