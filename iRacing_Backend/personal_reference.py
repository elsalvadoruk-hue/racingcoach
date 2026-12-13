"""Compact automatic personal lap library. Raw telemetry stays in its original file.

This independent table shares the analysis database without changing explicitly
assigned session types or promoting observations to setup evidence.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sqlite3
from contextlib import contextmanager

import app_settings
from analysis_support import canonical_source, OBSERVATION_CONTRACT_VERSION
from reference_conditions import observed_weather

INDEX_VERSION = {game: game.lower() + '-' + OBSERVATION_CONTRACT_VERSION + ('-lmu7' if game == 'LMU' else '') + '-basis2'
                 for game in ('IRACING','LMU')}

IRACING_SAMPLE_BASIS = 'IRACING_NATIVE'
LMU_SHARED_SAMPLE_BASIS = 'LMU_SHARED_60HZ'
LMU_NATIVE_SAMPLE_BASIS = 'LMU_NATIVE_LAP_DIST'
LEGACY_SAMPLE_BASIS = 'LEGACY_UNVERIFIED'


def default_sample_basis(game):
    return LMU_SHARED_SAMPLE_BASIS if game == 'LMU' else IRACING_SAMPLE_BASIS



def identity(metadata):
    def token(value):
        return ' '.join(str(value or '').casefold().split())
    # LMU names the entry (team, year, number); its model key matches every livery of one car.
    car = (token(metadata.get('car_model_key')) or token(metadata.get('car_platform_id'))
           or token(metadata.get('car_path')) or token(metadata.get('car_name')))
    track_id = token(metadata.get('track_platform_id'))
    track = track_id or token(metadata.get('track_path')) or token(metadata.get('track_name'))
    # iRacing track IDs identify the layout. Names must retain the layout.
    layout = '' if track_id else token(metadata.get('track_config'))
    if car in ('unknown', 'unknown car', 'n/a'):
        car = ''
    if track in ('unknown', 'unknown track', 'n/a'):
        track = ''
    return {'car': car, 'track': track, 'layout': layout}


def _number(value):
    if isinstance(value,bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def _wet(conditions):
    observed = observed_weather(conditions)
    return 'UNKNOWN' if observed is None else 'WET' if observed else 'DRY'


def compatibility(current, reference, same_file=False):
    """Conservative pace comparison, with missing conditions explicitly reported."""
    wet_a, wet_b = _wet(current), _wet(reference)
    reasons, unknown = [], []
    if wet_a != 'UNKNOWN' and wet_b != 'UNKNOWN' and wet_a != wet_b:
        reasons.append('DRY_WET_MISMATCH')
    if 'UNKNOWN' in (wet_a, wet_b):
        unknown.append('SURFACE_CONDITION_UNKNOWN')
        if not same_file:
            reasons.append('SURFACE_CONDITION_UNKNOWN')
    for name, limit in (('track_temp_c', 12), ('air_temp_c', 10), ('precipitation_pct', 15),
                        ('track_wetness_pct', 20), ('minimum_path_wetness_pct', 20), ('track_wetness_code', 1), ('wind_speed_kph', 25)):
        a, b = _number(current.get(name)), _number(reference.get(name))
        if a is not None and b is not None and abs(a - b) > limit:
            reasons.append(name.upper() + '_DIFFERENCE')
    for name in ('tire_compound',):
        a, b = current.get(name), reference.get(name)
        if a is not None and b is not None and str(a) != str(b):
            reasons.append(name.upper() + '_MISMATCH')
    return {'compatible': not reasons, 'reasons': reasons, 'warnings': unknown,
            'surface': {'current': wet_a, 'reference': wet_b},
            'status': 'INCOMPATIBLE' if reasons else 'PARTIAL' if unknown else 'SIMILAR'}


def default_path():
    return Path(os.getenv('IRACING_PERSONAL_REFERENCE_DB_PATH') or os.getenv('IRACING_TUNER_DB_PATH')
                or os.getenv('IRACING_MEMORY_DB_PATH') or app_settings.data_dir() / 'iracing_tuner.sqlite3')


class PersonalReferenceIndex:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_path()

    @staticmethod
    def _ensure_schema(connection):
        columns={row[1] for row in connection.execute('PRAGMA table_info(personal_reference_laps)')}
        old=None
        if columns and 'sample_basis' not in columns:
            old='personal_reference_laps_legacy_v1' if 'segment_key' not in columns else 'personal_reference_laps_legacy_segments_v1'
            connection.execute('ALTER TABLE personal_reference_laps RENAME TO '+old)
        connection.execute("""CREATE TABLE IF NOT EXISTS personal_reference_laps (
            game TEXT NOT NULL,path TEXT NOT NULL,size INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,
            car TEXT NOT NULL,track TEXT NOT NULL,layout TEXT NOT NULL,
            lap INTEGER NOT NULL,lap_time_s REAL NOT NULL,conditions_json TEXT NOT NULL,
            start_idx INTEGER,end_idx INTEGER,segment_key TEXT NOT NULL,
            support_status TEXT NOT NULL,index_version TEXT NOT NULL,
            sample_basis TEXT NOT NULL,source_start_s REAL,source_end_s REAL,
            range_end TEXT NOT NULL,eligibility_authority TEXT NOT NULL,
            PRIMARY KEY(game,path,segment_key))""")
        if old:
            segment_fields=("start_idx,end_idx,segment_key,'LEGACY_UNVERIFIED',index_version"
                            if 'segment_key' in columns else "NULL,NULL,'legacy:' || lap,'LEGACY_UNVERIFIED',''")
            connection.execute("INSERT INTO personal_reference_laps SELECT game,path,size,mtime_ns,car,track,layout,lap,lap_time_s,conditions_json,"
                +segment_fields+",'LEGACY_UNVERIFIED',NULL,NULL,'UNKNOWN','LEGACY_UNVERIFIED' FROM "+old)
        connection.execute('CREATE INDEX IF NOT EXISTS personal_reference_identity_basis_v2 ON personal_reference_laps(game,sample_basis,car,track,layout,lap_time_s)')
        file_columns={row[1] for row in connection.execute('PRAGMA table_info(personal_reference_files)')}
        old_files=bool(file_columns and 'sample_basis' not in file_columns)
        if old_files:
            connection.execute('ALTER TABLE personal_reference_files RENAME TO personal_reference_files_legacy_basis_v1')
        connection.execute("""CREATE TABLE IF NOT EXISTS personal_reference_files (
            game TEXT NOT NULL,path TEXT NOT NULL,size INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,
            version TEXT NOT NULL,sample_basis TEXT NOT NULL,PRIMARY KEY(game,path,sample_basis))""")
        if old_files:
            connection.execute("INSERT INTO personal_reference_files SELECT game,path,size,mtime_ns,version,'LEGACY_UNVERIFIED' FROM personal_reference_files_legacy_basis_v1")

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection=sqlite3.connect(str(self.path),timeout=15)
        connection.row_factory=sqlite3.Row
        try:
            # DDL and copied legacy rows share the same transaction as the operation.
            connection.execute('BEGIN IMMEDIATE')
            self._ensure_schema(connection)
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def source_current(row):
        try:
            stat = Path(row['path']).stat()
            return stat.st_size == row['size'] and stat.st_mtime_ns == row['mtime_ns']
        except OSError:
            return False

    def has_recording(self, game, path, version=None, *, sample_basis=None):
        """Inspect membership; automatic consumers must also select their own basis."""
        version=INDEX_VERSION[game] if version is None else version
        with self._connect() as db:
            rows=db.execute('SELECT * FROM personal_reference_files WHERE game=? AND path=? AND version=?',
                            (game,canonical_source(path),version)).fetchall()
        return any((sample_basis is None or row['sample_basis']==sample_basis) and self.source_current(row) for row in rows)

    def current_recordings(self, game, paths, version=None, *, sample_basis=None):
        version=INDEX_VERSION[game] if version is None else version
        basis=sample_basis or default_sample_basis(game)
        with self._connect() as db:
            rows=db.execute('SELECT path,size,mtime_ns FROM personal_reference_files WHERE game=? AND version=? AND sample_basis=?',
                            (game,version,basis)).fetchall()
        indexed={row['path']:row for row in rows}
        current=set()
        for path in paths:
            try:
                key=canonical_source(path)
                if key in indexed and self.source_current(indexed[key]): current.add(key)
            except (OSError,ValueError):
                continue
        return current

    def index_recording(self, game, path, identity, laps, expected_signature=None, version=None, *, sample_basis=None):
        path=Path(path).resolve()
        source=canonical_source(path)
        stat=path.stat()
        version=INDEX_VERSION[game] if version is None else version
        basis=sample_basis or default_sample_basis(game)
        allowed={IRACING_SAMPLE_BASIS} if game=='IRACING' else {LMU_SHARED_SAMPLE_BASIS,LMU_NATIVE_SAMPLE_BASIS}
        if basis not in allowed: raise ValueError('Unsupported personal-reference sample basis')
        convention='EXCLUSIVE' if basis==LMU_NATIVE_SAMPLE_BASIS else 'INCLUSIVE'
        authority='NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN' if basis==LMU_NATIVE_SAMPLE_BASIS else 'SHARED_ANALYSIS_VALID_LAP'
        if expected_signature is not None and (canonical_source(expected_signature[0])!=source or
                (stat.st_size,stat.st_mtime_ns)!=tuple(expected_signature[-2:])):
            raise ValueError('Recording changed while indexing personal laps')
        rows=[]
        verified=True
        if identity.get('car') and identity.get('track'):
            for ordinal,lap in enumerate(laps):
                seconds=_number(lap.get('lap_time_s'))
                if not lap.get('eligible') or seconds is None or seconds<=0: continue
                if lap.get('sample_basis',basis)!=basis or lap.get('range_end',convention)!=convention:
                    raise ValueError('Personal-reference sample basis or endpoint convention mismatch')
                span=lap.get('sample_range')
                first,last=_number(lap.get('source_start_s')),_number(lap.get('source_end_s'))
                time_supported=first is not None and last is not None and 0<=first<last
                if span is not None:
                    if (len(span)!=2 or any(type(v) is not int for v in span) or not 0<=span[0]<=span[1]
                            or convention=='EXCLUSIVE' and span[0]==span[1]):
                        raise ValueError('Invalid recorded lap sample range')
                    start,end=span
                    segment=f"{basis}:{int(lap['lap'])}:{start}:{end}"
                    current=version==INDEX_VERSION[game] and (game!='LMU' or time_supported)
                    status='VERIFIED' if current else 'LEGACY_UNVERIFIED'
                else:
                    start=end=None
                    segment=f"{basis}:legacy:{int(lap['lap'])}:input:{ordinal}"
                    status='LEGACY_UNVERIFIED'
                verified &= status=='VERIFIED'
                rows.append((game,source,stat.st_size,stat.st_mtime_ns,identity['car'],identity['track'],
                    identity.get('layout',''),lap['lap'],seconds,
                    json.dumps(lap.get('conditions') or {},ensure_ascii=False,allow_nan=False),
                    start,end,segment,status,version,basis,first,last,convention,authority))
        with self._connect() as db:
            db.execute("DELETE FROM personal_reference_laps WHERE game=? AND path=? AND sample_basis=? AND support_status='VERIFIED'",(game,source,basis))
            db.executemany('INSERT OR REPLACE INTO personal_reference_laps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',rows)
            after=path.stat()
            if (after.st_size,after.st_mtime_ns)!=(stat.st_size,stat.st_mtime_ns):
                raise ValueError('Recording changed while indexing personal laps')
            membership='' if version==INDEX_VERSION[game] and not verified else version
            db.execute('INSERT OR REPLACE INTO personal_reference_files VALUES (?,?,?,?,?,?)',
                       (game,source,stat.st_size,stat.st_mtime_ns,membership,basis))
        return len(rows)

    def candidates(self, game, identity, *, sample_basis=None):
        if not identity.get('car') or not identity.get('track'): return []
        basis=sample_basis or default_sample_basis(game)
        with self._connect() as db:
            rows=db.execute("""SELECT laps.* FROM personal_reference_laps AS laps
                JOIN personal_reference_files AS files ON files.game=laps.game AND files.path=laps.path
                    AND files.sample_basis=laps.sample_basis AND files.size=laps.size
                    AND files.mtime_ns=laps.mtime_ns AND files.version=laps.index_version
                WHERE laps.game=? AND laps.car=? AND laps.track=? AND laps.layout=?
                    AND laps.support_status='VERIFIED' AND laps.index_version=? AND laps.sample_basis=?
                ORDER BY laps.lap_time_s,laps.path,laps.lap,laps.start_idx,laps.end_idx""",
                (game,identity['car'],identity['track'],identity.get('layout',''),INDEX_VERSION[game],basis)).fetchall()
        return [{**dict(row),'filename':Path(row['path']).name,'sample_range':[row['start_idx'],row['end_idx']],
                 'conditions':json.loads(row['conditions_json'])} for row in rows if self.source_current(row)]

    def previous_analysis_paths(self):
        """Seed pre-existing saved analyses when a library is first introduced."""
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()
            if not exists:
                return []
            columns = {row[1] for row in db.execute('PRAGMA table_info(sessions)')}
            if 'file_path' not in columns:
                return []
            return [Path(row[0]) for row in db.execute('SELECT DISTINCT file_path FROM sessions WHERE file_path IS NOT NULL')]
