"""Bounded local numeric history, written away from the API/OCR threads."""
from collections import Counter, defaultdict, deque
from dataclasses import replace
from itertools import pairwise
from typing import NamedTuple
import json
from pathlib import Path
from queue import Queue, Empty, Full
import sqlite3
import statistics
import threading
import time
import uuid
from .log_export import recent
from .snapshot import WHEELS


class _SummarySample(NamedTuple):
    """Only values consumed by lap/stint summaries. Never retain a forecast or a stop."""
    t: float | None
    lap: int | None
    game: str
    car: str
    track: str
    session_type: str | None
    on_pit_road: bool | None
    air_temp_c: float | None
    track_temp_c: float | None
    fuel_l: float | None
    session_time_of_day_s: float | None
    fixed_setup: bool | None
    tire_compound_index: float | None
    track_wetness_iracing: float | None
    track_wetness_fraction_lmu: float | None
    installed_cold_kpa: dict
    installed_cold_source: dict
    installed_lap: dict
    wheels: dict

    @classmethod
    def capture(cls, s, previous):
        # An identical observation is still a new sample. Share only equal
        # mapping contents within the current stint. WheelState is frozen.
        def mapping(key):
            current = getattr(s, key)
            if previous is not None:
                last = getattr(previous, key)
                if current == last:
                    return last
            return current.copy()
        owner = previous or s
        return cls(s.t, s.lap, owner.game, owner.car, owner.track, s.session_type, s.on_pit_road,
                   s.air_temp_c, s.track_temp_c, s.fuel_l, s.session_time_of_day_s, s.fixed_setup,
                   s.tire_compound_index, s.track_wetness_iracing, s.track_wetness_fraction_lmu,
                   mapping('installed_cold_kpa'), mapping('installed_cold_source'),
                   mapping('installed_lap'), mapping('wheels'))


class TireHistoryStore:
    def __init__(self, path):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path,timeout=.5)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS tire_observations (
                id INTEGER PRIMARY KEY, created REAL NOT NULL, run TEXT NOT NULL,
                game TEXT NOT NULL, car TEXT NOT NULL, track TEXT NOT NULL,
                lap INTEGER, t REAL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS tire_lookup ON tire_observations(game,car,track);
            CREATE TABLE IF NOT EXISTS tire_laps (
                id INTEGER PRIMARY KEY, run TEXT NOT NULL, lap INTEGER,
                eligible INTEGER NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tire_stints (
                id INTEGER PRIMARY KEY, run TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tire_diagnostics (
                id INTEGER PRIMARY KEY, created REAL NOT NULL, coach_run TEXT NOT NULL,
                data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS tire_diagnostic_run ON tire_diagnostics(coach_run);
        ''')
        # Additive migration: existing unlinked rows stay unlinked.
        for table in ('tire_observations','tire_laps','tire_stints'):
            if 'coach_run' not in {r[1] for r in self.db.execute(f'PRAGMA table_info({table})')}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN coach_run TEXT NOT NULL DEFAULT ''")
            self.db.execute(f'CREATE INDEX IF NOT EXISTS {table}_coach ON {table}(coach_run)')
        self.db.commit()
        self.identity=None;self.last_t=None;self.run=None;self.lap=None
        self.coach_run=''
        self.last_link_t=None
        self.lap_rows=deque(maxlen=1800);self.first_lap=None;self.stint_rows=deque(maxlen=14400);self.was_pit=None;self.count=0
        self.stint_laps=[];self.last_stint_id=None;self.attached_stop=None
        self.last_stint_owner=None

    def close(self):
        try:
            if self.stint_laps:
                self._finish_stint()
                self.db.commit()
        finally:
            self.db.close()

    def _finish_stint(self):
        if not self.stint_rows:
            return
        summary=self.summary(self.stint_rows)
        summary.update(zip(('game','car','track','session_key','epoch'),self.identity))
        summary['eligible_laps']=self.stint_laps
        cursor=self.db.execute('INSERT INTO tire_stints(run,data,coach_run) VALUES(?,?,?)',
            (self.run,json.dumps(summary,allow_nan=False),self.coach_run))
        self.last_stint_id=cursor.lastrowid
        self.last_stint_owner=(self.identity,self.run,self.coach_run)
        self.attached_stop=None
        self.stint_rows.clear();self.stint_laps=[]

    @staticmethod
    def summary(rows):
        result={}
        for wheel in WHEELS:
            fields={}
            for attr in ('pressure_kpa','temp_c','wear_fraction'):
                values=[getattr(s.wheels[wheel],attr) for s in rows if getattr(s.wheels[wheel],attr) is not None]
                if values:
                    fields[attr]={'median':statistics.median(values),'min':min(values),'max':max(values),'samples':len(values)}
            kinds={s.wheels[wheel].temp_kind for s in rows if s.wheels[wheel].temp_c is not None}
            fields['temp_kind']=next(iter(kinds)) if len(kinds)==1 else None
            result[wheel]=fields
        return {'wheels':result,'samples':len(rows),
            'duration_observed_s':max(0,rows[-1].t-rows[0].t) if rows and all(s.t is not None for s in (rows[0],rows[-1])) else None,
            'conditions':TireHistoryStore.conditions(rows) if rows else {}}

    @staticmethod
    def conditions(rows):
        """Track/air temperature, fuel, laps and the evidenced installed cold pressure of the rows."""
        def values(attr):return [getattr(s,attr) for s in rows if getattr(s,attr,None) is not None]
        def middle(attr):
            found=values(attr);return statistics.median(found) if found else None
        track=values('track_temp_c');laps=sorted({s.lap for s in rows if s.lap is not None})
        fuel=values('fuel_l');tod=values('session_time_of_day_s')
        installed,sources={},{}
        for w in WHEELS:
            # Only a value that held for every row describes this lap/stint.
            seen={(s.installed_cold_kpa.get(w),s.installed_cold_source.get(w)) for s in rows}
            installed[w],sources[w]=next(iter(seen)) if len(seen)==1 else (None,None)
        states={w:{field:dict(Counter(getattr(s.wheels[w],attr) for s in rows if getattr(s.wheels[w],attr)))
                   for field,attr in (('pressure','pressure_state'),('temperature','temp_state'))} for w in WHEELS}
        return {'air_temp_c':middle('air_temp_c'),'track_temp_c':middle('track_temp_c'),
            'track_temp_range_c':[min(track),max(track)] if track else None,
            'session_types':sorted({s.session_type for s in rows if s.session_type}),
            'fuel_start_l':fuel[0] if fuel else None,'fuel_end_l':fuel[-1] if fuel else None,
            'first_lap':laps[0] if laps else None,'last_lap':laps[-1] if laps else None,'laps':len(laps),
            'time_of_day_s':[tod[0],tod[-1]] if tod else None,
            'installed_cold_kpa':installed,'installed_cold_source':sources,
            'installed_lap':{w:rows[-1].installed_lap.get(w) for w in WHEELS},
            'fixed_setup':rows[-1].fixed_setup,'compound':rows[-1].tire_compound_index,
            'wet':rows[-1].track_wetness_iracing if rows[-1].game=='iracing' else rows[-1].track_wetness_fraction_lmu,
            'states':states}

    def _finish_lap(self):
        if not self.lap_rows:
            return
        rows=self.lap_rows;data=self.summary(rows)
        reasons=[]
        if not all(s.session_type in ('Race','Practice','Offline Testing') for s in rows):reasons.append('session_type')
        if any(s.on_pit_road is not False for s in rows):reasons.append('pit_or_unknown')
        if self.first_lap is None or self.lap is None or self.lap-self.first_lap<2:reasons.append('warmup')
        if len(rows)<30:reasons.append('insufficient_samples')
        gaps=[b.t-a.t for a,b in pairwise(rows) if a.t is not None and b.t is not None]
        # One dashboard reacquisition takes about 5.4 s. Require a full minute of other samples.
        if any(g<0 or g>6 for g in gaps) or sum(g>3 for g in gaps)>int(len(rows)>=60):
            reasons.append('measurement_gap')
        if any(data['wheels'][w].get('pressure_kpa',{}).get('samples',0)<30 for w in WHEELS):reasons.append('partial_pressure')
        data.update(game=rows[0].game,car=rows[0].car,track=rows[0].track,excluded_reasons=reasons)
        self.db.execute('INSERT INTO tire_laps(run,lap,eligible,data,coach_run) VALUES(?,?,?,?,?)',
            (self.run,self.lap,int(not reasons),json.dumps(data,allow_nan=False),self.coach_run))
        if not reasons:
            # Eligible laps of this stint: the evidence later used for pressure advice.
            self.stint_laps.append({'lap':self.lap,**{f'{w}_{key}':data['wheels'][w].get(attr,{}).get('median')
                for w in WHEELS for key,attr in (('kpa','pressure_kpa'),('c','temp_c'))}})

    def _attach_pit_snapshot(self, s):
        """iRacing measures temperatures/wear at the stop that ends a stint; keep them with it."""
        stop=s.pit_snapshot
        if not isinstance(stop,dict) or stop.get('stop')==self.attached_stop or self.last_stint_id is None:
            return
        owner=(s.identity,self.run,self.coach_run)
        if owner != self.last_stint_owner:
            return
        row=self.db.execute('SELECT data FROM tire_stints WHERE id=? AND run=? AND coach_run=?',
                            (self.last_stint_id,self.run,self.coach_run)).fetchone()
        if row:
            data=json.loads(row[0])
            if any(data.get(k)!=v for k,v in zip(('game','car','track','session_key','epoch'),s.identity)):
                return
            data['pit_snapshot']=stop
            self.db.execute('UPDATE tire_stints SET data=? WHERE id=? AND run=? AND coach_run=?',
                            (json.dumps(data,allow_nan=False),self.last_stint_id,self.run,self.coach_run))
            self.attached_stop=stop.get('stop')

    def append(self, snapshot, *, run_id='', diagnostics=None, created=None):
        """run_id '' is a link that could not be looked up; None belongs to no run and does not take over the last one."""
        s=snapshot
        refused,run_id=run_id is None,run_id or ''
        created=time.time() if created is None else created
        if diagnostics is not None:
            self.db.execute('INSERT INTO tire_diagnostics(created,coach_run,data) VALUES(?,?,?)',
                (created,run_id,json.dumps(diagnostics,allow_nan=False)))
        self.count+=1
        if self.count%60==0:
            for table,limit in (('tire_observations',200000),('tire_diagnostics',200000),('tire_laps',10000),('tire_stints',2000)):
                self.db.execute(f'DELETE FROM {table} WHERE id <= (SELECT max(id)-? FROM {table})',(limit,))
        if s is None:
            if self.stint_laps:
                self._finish_stint()
            self.last_stint_id=self.last_stint_owner=self.attached_stop=None
            self.identity=None;self.last_t=None
            self.lap_rows.clear();self.stint_rows.clear();self.stint_laps=[]
            self.db.commit()
            return
        if run_id:
            self.last_link_t=s.t
        elif (not refused and s.identity==self.identity and self.coach_run and s.active and s.t is not None
              and self.last_link_t is not None and 0<=s.t-self.last_link_t<=8):
            run_id=self.coach_run
        changed=s.identity!=self.identity or run_id!=self.coach_run or self.last_t is not None and s.t is not None and s.t<self.last_t
        if changed or not s.active:
            if self.stint_laps:
                self._finish_stint()
            self.last_stint_id=self.last_stint_owner=self.attached_stop=None
            self.identity=s.identity;self.run=uuid.uuid4().hex;self.lap=None
            self.lap_rows.clear();self.stint_rows.clear();self.first_lap=None;self.was_pit=None;self.stint_laps=[]
        self.coach_run=run_id
        self._attach_pit_snapshot(s)
        self.last_t=s.t
        if s.active:
            if self.lap is not None and s.lap!=self.lap:
                if s.lap is not None and s.lap==self.lap+1:self._finish_lap()
                self.lap_rows.clear()
            self.lap=s.lap
            if self.first_lap is None:self.first_lap=s.lap
            if s.on_pit_road is True and self.was_pit is False and self.stint_rows:
                self._finish_stint()
                self.first_lap=s.lap
                self.lap_rows.clear()
                self._attach_pit_snapshot(s)
            self.was_pit=s.on_pit_road
        numeric=any(any(fields.values()) for fields in s.source_ok.values())
        cold=any(v is not None for v in s.cold_pressure_kpa.values())
        if not s.car or not s.track or not (s.active and numeric or cold):
            self.db.commit()
            return
        # Strip nested payloads before asdict traverses them. The stop still
        # belongs to its exact owner and is attached once when it arrives.
        raw = replace(s, pit_snapshot=None, weather_forecast=None) if s.pit_snapshot or s.weather_forecast else s
        observation=raw.to_dict();observation.pop('pit_snapshot',None)
        observation.pop('weather_forecast',None)  # the whole forecast does not belong in every 1 s row
        self.db.execute('INSERT INTO tire_observations(created,run,game,car,track,lap,t,data,coach_run) VALUES(?,?,?,?,?,?,?,?,?)',
            (created,self.run,s.game,s.car,s.track,s.lap,s.t,json.dumps(observation,allow_nan=False),run_id))
        if not s.active or not numeric:
            self.db.commit()
            return
        row = _SummarySample.capture(s, self.stint_rows[-1] if self.stint_rows else None)
        self.lap_rows.append(row)
        if s.on_pit_road is False:self.stint_rows.append(row)
        self.db.commit()


class TireHistoryWriter:
    def __init__(self, path):
        self.path=path;self.queue=Queue(maxsize=64);self.stop=threading.Event()
        self.error=False;self.thread=None
        self.deadline=None
        self.dropped=0

    def submit(self, snapshot, *, run_id='', diagnostics=None):
        if self.stop.is_set():
            self.error = True
            return False
        if self.thread is None:
            self.thread=threading.Thread(target=self._run,name='tire-history',daemon=True);self.thread.start()
        if diagnostics is not None:
            diagnostics={**diagnostics,'writer_dropped_total':self.dropped}
        if not run_id and snapshot is not None and not recent(snapshot):
            run_id=None
        try:self.queue.put_nowait((snapshot,run_id,diagnostics,time.time()))
        except Full:self.error=True;self.dropped+=1

    def flush(self, timeout=1.):
        """Export-only barrier; never called by a sampler or while holding its lock."""
        if self.thread is None:
            return True
        done=threading.Event()
        try:self.queue.put(done,timeout=min(timeout,.25))
        except Full:return False
        return done.wait(timeout) and not self.error

    def _run(self):
        store=None
        try:
            while not self.stop.is_set() or not self.queue.empty():
                if self.deadline is not None and time.monotonic()>=self.deadline:
                    self.error |= not self.queue.empty()
                    break
                try:item=self.queue.get(timeout=.1)
                except Empty:continue
                if isinstance(item,threading.Event):
                    item.set();continue
                snapshot,run_id,diagnostics,created=item
                if store is None:
                    try:store=TireHistoryStore(self.path)
                    except (OSError,sqlite3.Error):self.error=True;continue
                try:store.append(snapshot,run_id=run_id,diagnostics=diagnostics,created=created)
                except (ValueError,sqlite3.Error):self.error=True
        finally:
            if store is not None:
                try:store.close()
                except (ValueError,sqlite3.Error):self.error=True

    def close(self):
        self.deadline=time.monotonic()+2
        self.stop.set()
        if self.thread is not None and self.thread.ident is not None:self.thread.join(timeout=3)
        return {'closed': self.thread is None or not self.thread.is_alive(),
                'shutdown_debt': bool(self.thread is not None and self.thread.is_alive())}
