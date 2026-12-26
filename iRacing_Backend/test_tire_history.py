from dataclasses import replace
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import time
import unittest
from tire_reader.history import TireHistoryStore, TireHistoryWriter
from test_tire_advisor import snapshot


class HistoryTests(unittest.TestCase):
    def test_history_windows_retain_only_summary_inputs_and_preserve_boundary_values(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TireHistoryStore(Path(temp)/'compact.sqlite3')
            try:
                rows = []
                # Discard large nested payloads before converting and retaining a row.
                for i in range(8):
                    s = snapshot(float(i), weather_forecast={'owner':'forecast', 'entries':[{'air_c':21.}]},
                                 pit_snapshot={'stop':1}, installed_cold_kpa={'FL':159. if i < 7 else 161.},
                                 installed_cold_source={'FL':'garage_start'}, fuel_l=20.-i,
                                 air_temp_c=21.+i, track_temp_c=25.+i, fixed_setup=False,
                                 session_type='Race', installed_lap={'FL':1})
                    if i == 4:
                        s = replace(s, wheels={**s.wheels, 'FL':replace(s.wheels['FL'], temp_c=None, pressure_kpa=175.)})
                    rows.append(s)
                    store.append(s)
                self.assertEqual(store.summary(store.lap_rows), store.summary(rows))
                self.assertEqual(store.summary(store.stint_rows), store.summary(rows))
                self.assertIsNone(store.conditions(store.stint_rows)['installed_cold_kpa']['FL'])
                self.assertEqual(store.lap_rows.maxlen, 1800)
                self.assertEqual(store.stint_rows.maxlen, 14400)
                self.assertIs(store.lap_rows[-1], store.stint_rows[-1])
                self.assertIs(store.stint_rows[0].wheels, store.stint_rows[1].wheels)
                self.assertIsNot(store.stint_rows[3].wheels, store.stint_rows[4].wheels)
                self.assertIsNone(getattr(store.stint_rows[0], 'weather_forecast', None))
                self.assertIsNone(getattr(store.stint_rows[0], 'pit_snapshot', None))
                self.assertTrue(rows[0].weather_forecast and rows[0].pit_snapshot)
                store.append(None)
                self.assertFalse(store.lap_rows or store.stint_rows)
                store.append(rows[-1])
                store.append(replace(rows[0], session_key='different'))
                self.assertEqual(len(store.stint_rows), 1)
                self.assertEqual(store.summary(store.stint_rows), store.summary(rows[:1]))
            finally:
                store.close()

    def test_gap_checks_adjacent_measurements_even_when_window_is_full(self):
        from collections import deque
        with tempfile.TemporaryDirectory() as temp:
            store = TireHistoryStore(Path(temp)/'window.sqlite3')
            try:
                store.lap_rows = deque(maxlen=30)
                store.stint_rows = deque(maxlen=30)
                for i in range(31):
                    store.append(snapshot(float(i + (4 if i > 20 else 0)), session_type='Race'))
                self.assertEqual(len(store.stint_rows), 30)
                self.assertEqual(store.stint_rows[0].t, 1.)
                store.append(replace(snapshot(35.), lap=4, session_type='Race'))
                data = json.loads(store.db.execute('SELECT data FROM tire_laps').fetchone()[0])
                self.assertEqual(data['samples'], 30)
                self.assertIn('measurement_gap', data['excluded_reasons'])
            finally:
                store.close()

    def test_raw_numbers_and_lap_summary_keep_game_track_layout_and_exclude_quali(self):
        with tempfile.TemporaryDirectory() as temp:
            store=TireHistoryStore(Path(temp)/'history.sqlite3')
            try:
                for lap in range(3,7):
                    for tick in range(31):
                        store.append(replace(snapshot(float((lap-3)*40+tick)),lap=lap,session_type='Race'))
                laps=[(eligible,json.loads(data)) for eligible,data in store.db.execute('SELECT eligible,data FROM tire_laps')]
                self.assertEqual([e for e,_ in laps],[0,0,1])
                self.assertEqual(laps[-1][1]['wheels']['FL']['pressure_kpa']['median'],170.)
                for tick in range(31):
                    store.append(replace(snapshot(200.+tick),session_key='quali',lap=8,session_type='Open Qualify'))
                store.append(replace(snapshot(240.),session_key='quali',lap=9,session_type='Open Qualify'))
                last=store.db.execute('SELECT eligible,data FROM tire_laps ORDER BY id DESC LIMIT 1').fetchone()
                self.assertEqual(last[0],0);self.assertIn('session_type',json.loads(last[1])['excluded_reasons'])
                text=store.db.execute('SELECT data FROM tire_observations LIMIT 1').fetchone()[0]
                self.assertNotIn('image',text);self.assertNotIn('recognized',text)
                self.assertEqual(json.loads(text)['track'],'track-layout')
            finally:store.close()

    def test_missing_values_are_never_filled_and_pit_entry_finishes_stint(self):
        with tempfile.TemporaryDirectory() as temp:
            store=TireHistoryStore(Path(temp)/'history.sqlite3')
            try:
                s=snapshot(0.)
                s=replace(s,wheels={w:replace(v,pressure_kpa=None) if w=='FR' else v for w,v in s.wheels.items()})
                store.append(s);store.append(replace(s,t=1.,observed_at=1.,on_pit_road=True))
                row=json.loads(store.db.execute('SELECT data FROM tire_stints').fetchone()[0])
                self.assertNotIn('pressure_kpa',row['wheels']['FR'])
                self.assertEqual(row['wheels']['FL']['pressure_kpa']['samples'],1)
            finally:store.close()

    def test_a_stale_reading_does_not_take_over_the_last_run(self):
        for age, linked in ((1.,['r','r']),(180.,['r',''])):          # one failed look-up, or an old reading
            with tempfile.TemporaryDirectory() as temp:
                path=Path(temp)/'history.sqlite3';writer=TireHistoryWriter(path)
                now=time.monotonic()
                writer.submit(replace(snapshot(61.),observed_at=now),run_id='r')
                writer.submit(replace(snapshot(62.),observed_at=now-age));writer.close()
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual([r for r, in db.execute('SELECT coach_run FROM tire_observations ORDER BY id')],linked)

    def test_worker_flushes_owned_database_and_disk_failure_does_not_stop_measurement(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'history.sqlite3';writer=TireHistoryWriter(path)
            writer.submit(snapshot());writer.close()
            self.assertFalse(writer.thread.is_alive());self.assertFalse(writer.error)
            with closing(sqlite3.connect(path)) as db:self.assertEqual(db.execute('SELECT count(*) FROM tire_observations').fetchone()[0],1)
            bad=TireHistoryWriter(path/'cannot-create.sqlite3')
            bad.submit(snapshot());bad.close()
            self.assertTrue(bad.error)
