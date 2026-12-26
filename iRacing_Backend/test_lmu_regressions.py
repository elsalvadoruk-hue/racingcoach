"""LMU timing, connection and recording regressions on synthetic data only."""
import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
from live_corners import LiveCornerCoach
from live_telemetry import CHANNELS, session_identity
from lmu_ibt import LmuIbtReader
from lmu_imports import import_recording
from lmu_irsdk import LmuIrsdk
from lmu_lap_verdicts import LapVerdicts
from lmu_python_reader import PythonSharedMemorySource
import lmu_recordings
from lmu_telemetry import LmuTelemetryReader
from lmu_vehicle import vehicle_report
from test_lmu_irsdk import frame
from test_tire_lmu_source import frame as tire_frame
from tire_reader.coaching import live_context, TireCoaching
from tire_reader.lmu_source import LmuTireReader
from tire_reader.log_export import linked_run
from tire_reader.performance import TirePerformance
from tire_reader.snapshot import TireSnapshot


def channels(sdk):
    return {k:sdk[v] if v in sdk.var_headers_names else None for k,v in CHANNELS.items()}


class LmuRegression(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {f'IRACING_LMU_{name}_PATH':str(self.root/(name+'.json'))
                                     for name in ('LAP_VERDICTS','CAR_MODELS','STEERING')})
        env.start()
        self.addCleanup(env.stop)

    def test_a_finish(self):
        sdk = LmuIrsdk()
        from live_energy import EnergyWatch
        watch = EnergyWatch()
        for t,score,done,dist,start in ((1036.9625,1036.8,6,5766.46,921.9935),
                                        (1037.0025,1037.,7,-1.5615,1036.9895),
                                        (1037.0525,1037.,7,-1.5615,1036.9895)):
            sdk._apply_frame(frame(t,laps=done,distance=dist,speed=63.,track_length_m=5780.,
                                   scoring_et=score,lap_start_et=start,virtual_energy_raw=.7))
            watch.ingest(channels(sdk))
            if done == 7:
                self.assertLess(sdk['LapDistPct'],.001)
                self.assertEqual(sdk['LapDistPct'],sdk['CarIdxLapDistPct'][0])
        self.assertTrue(watch.lap['clean'])
        sdk._apply_frame(frame(1100.,laps=0,distance=-2.,lap_start_et=1099.99))
        self.assertGreater(sdk['LapDistPct'],.99)

    def test_b_corner(self):
        sdk = LmuIrsdk()
        coach = LiveCornerCoach(lambda _:[dict(id='C1',entry_pct=.08,apex_pct=.1,exit_pct=.12)])
        for i in range(330):
            t = 256+i/30
            sdk._apply_frame(frame(t,distance=250+i*50/30,last_impact_magnitude=0.,session=1))
            s = dict(channels(sdk),comparison_traffic_context='CLEAR',run_id='r',tire_set_id=1)
            identity = dict(session_identity(sdk['WeekendInfo'],sdk['DriverInfo']),game='lmu')
            coach.ingest(s,identity,t,5000)
        self.assertIsNone(s['incidents'])
        self.assertTrue(coach.last_pass['comparison_eligible'])
        for bad in (dict(lmu_scoring_sample_time=t-1),dict(lmu_parts_detached=True),
                    dict(lmu_lap_invalidated=True),dict(lmu_last_impact_magnitude=None)):
            self.assertFalse(coach._comparison_sample_known(dict(s,**bad)))

    def pair(self, prefix, session='1:2:0:10', vehicle=0, rear=2):
        now = [0.]
        def source(token, native, player):
            obj = object.__new__(PythonSharedMemorySource)
            obj._guard = threading.RLock()
            obj._connection_id = token*32
            obj.open = obj.close = lambda: None
            obj._copy_next_raw = lambda *a: memoryview(b'')
            obj._check_process = lambda *a: None
            def sample(*args):
                return frame(50+now[0],session_id=native,vehicle_id=player,
                             front_tyre_compound=2,rear_tyre_compound=rear,
                             last_impact_magnitude=0.,yaw_rate=.2,in_garage_stall=not now[0],
                             wheels=tire_frame()['wheels'])
            obj._processor = NS(validate_and_copy=lambda buf:(True, True),snapshot=sample)
            return obj
        reader = LmuTireReader(source_factory=lambda:source(prefix,session,vehicle),clock=lambda:now[0])
        for now[0] in (0.,1.,11.):
            snap = TireSnapshot.from_dict(reader.sample()['tire_snapshot'])
        sdk = LmuIrsdk()
        sdk._apply_frame(source('a','1:2:0:10',0).read())
        identity = dict(session_identity(sdk['WeekendInfo'],sdk['DriverInfo']),game='lmu')
        sample = dict(channels(sdk),run_id='r',wall_time=11.)
        live = NS(lock=threading.Lock(),run_id='r',identity=identity,samples=[sample],clock=lambda:11.)
        self.assertTrue(snap.active)
        self.enterContext(patch('tire_reader.log_export.monotonic',lambda:11.))
        return snap,live

    def test_c1_link(self):
        snap,live = self.pair('b')
        self.assertEqual(linked_run(live,snap),'r')
        for age, linked in ((4.9,'r'),(180.,''),(-1.,'')):        # another race can show the same second
            with patch('tire_reader.log_export.monotonic',lambda:11.+age):
                self.assertEqual(linked_run(live,snap),linked)
                self.assertEqual(bool(live_context(live,snap)),bool(linked))
        # The third number counts resets of one reader. A tyre window opened during the race never saw them.
        self.assertEqual(linked_run(*reversed(self.pair('b',session='1:2:1:10'))),'r')
        for changes in (dict(session='1:3:0:10'),dict(session='1:2:0:11'),dict(vehicle=1)):
            other,_ = self.pair('b',**changes)
            self.assertEqual(linked_run(live,other),'')

    def test_c1_readers_that_connected_at_different_moments(self):
        from lmu_frame import shared_session_key
        from lmu_python_reader import FrameProcessor
        from lmu_sdk_layout import load_layout
        from test_lmu_python_reader import base_frame
        layout, update = load_layout(), ('SME_UPDATE_TELEMETRY','SME_UPDATE_SCORING')
        def raw(et, session, *events):
            b = base_frame(layout)
            b.events(*events, *update)
            b.set('scoring.scoringInfo.mSession',session).set('scoring.scoringInfo.mCurrentET',et-.1)
            for i in range(3):
                b.set(f'telemetry.telemInfo[{i}].mElapsedTime',et)
            b.set('telemetry.playerHasVehicle',True)
            return bytes(b.data)
        practice = [raw(100+i/30,1) for i in range(3)]
        change = [raw(101,1,'SME_END_SESSION'),raw(.1,10,'SME_START_SESSION')]
        race = [raw(50+i/30,10) for i in range(3)]
        def key(token, frames):
            reader = FrameProcessor(layout,pid=4321,process_identity=123456789)
            for f in frames:
                r = reader.process_frame(memoryview(bytearray(f)))
            return shared_session_key(dict(r,session_id=token*32+':'+r['session_id']))
        driven = key('a',practice+change+race)
        self.assertIsNotNone(driven)
        self.assertEqual(key('b',race),driven)                       # tyre window opened during the race
        self.assertEqual(key('c',practice[-1:]+race[-1:]),driven)    # one reading a second missed the change
        self.assertNotEqual(key('a',practice),driven)

    def test_c2_compound(self):
        snap,live = self.pair('a')
        self.assertEqual(snap.tire_compound_index,2)
        self.assertIsNone(self.pair('a',rear=1)[0].tire_compound_index)
        context = live_context(live,snap)
        performance = TirePerformance()
        self.assertIsNotNone(performance._context_key(snap,context['samples'][0]))
        performance.observe(snap,context)
        self.assertEqual(performance.view['reason'],'lmu_acceleration_unavailable')
        coach = TireCoaching()
        coach.observe(snap,context)
        self.assertTrue(coach.row['clean'])
        context['samples'][0].update(lmu_overheating=True)
        coach = TireCoaching()
        coach.observe(snap,context)
        self.assertFalse(coach.row['clean'])

    def test_c2_temperature_trend(self):
        from dataclasses import replace
        from test_tire_coaching import drive
        def native(s,context):
            for r in context['samples']:
                t = r['session_time']
                r.update(incidents=None,session_state=4,track_surface=3,
                         lmu_telemetry_sample_time=t,lmu_scoring_sample_time=t,lmu_scoring_held=False,
                         lmu_parts_detached=False,lmu_overheating=False,lmu_count_lap_flag=2,
                         lmu_lap_invalidated=False,lmu_last_impact_magnitude=0.)
            return replace(s,game='lmu',track_wetness_fraction_lmu=0.,fuel_l=60-4*s.t/60),context
        coach,_,_ = drive('trend',patch=native)
        self.assertEqual(coach.candidate,'trend_front')
        self.assertIsNone(coach.view['pace_change_s'])

    def test_d_skew(self):
        source = NS(open=lambda:None,read=lambda **kwargs:raw)
        reader = LmuTireReader(source_factory=lambda:source,clock=lambda:t)
        ready = []
        for i in range(901):
            t = i/30
            raw = tire_frame(50+t,scoring_et=50+(i//6)/5+(.02 if (i//6)%25==0 else 0))
            ready.append(reader.sample()['overlay_ready'])
        self.assertTrue(all(ready[302:]))
        raw['vehicle_id'] += 1
        self.assertFalse(reader.sample()['overlay_ready'])

    def test_e_tail(self):
        from test_lmu_race_first_lap import make_race_file
        path = self.root/'race.duckdb'
        make_race_file(path)
        c = LmuIbtReader(path).parse().channels
        self.assertGreater(c['SessionTime'][-1],129.)
        self.assertEqual((c['Lap'][-1],c['LapCompleted'][-1]),(3,2))

    def test_f_motion(self):
        t = np.arange(6000)/60
        lat = 50+.01*np.sin(t/10)
        lon = 10+.01*np.cos(t/10)
        lat[2000:2018] = np.nan
        c = LmuIbtReader._motion(t,lat,lon,np.full(len(t),40.))
        for name in ('LatAccel','YawRate'):
            self.assertTrue(np.isnan(c[name][2000:2018]).all())
            self.assertTrue(np.isfinite(c[name][2100:]).all())

    def test_g_coverage(self):
        for stamps in ([119.8,120.],[0.,1.,119.8,120.]):
            watch = LapVerdicts(self.root/'verdict.json')
            for t in stamps:
                watch.observe(dict(session_key='x',car_name='Entry',track_name='Track',telemetry_et=t,
                                   total_laps=int(t==120),last_lap_time=120. if t==120 else 0.,
                                   lap_invalidated=False,count_lap_flag=2))
            self.assertNotIn('1',watch.session['laps'])

    def test_g_unconfirmed_verdict(self):
        watch = LapVerdicts(self.root/'unknown.json')
        for t in range(121):
            watch.observe(dict(session_key='x',car_name='Entry',track_name='Track',telemetry_et=t,
                               total_laps=int(t==120),last_lap_time=120. if t==120 else 0.,
                               lap_invalidated=None if t==60 else False,count_lap_flag=2))
        self.assertNotIn('1',watch.session['laps'])

    def test_h_clock(self):
        from test_lmu_ibt import make_circuit
        from dataclasses import replace
        path = self.root/'practice.duckdb'
        make_circuit(path)
        reader = LmuTelemetryReader(path)
        specs = reader._specs
        def wrong(*args):
            return tuple(replace(s,unit='ms') if s.name=='GPS Time' else s for s in specs(*args))
        with patch.object(reader,'_specs',wrong):
            report = vehicle_report(reader,2,'Fuel Level')
            self.assertEqual(report['status'],'UNAVAILABLE')

    def test_i_one_distance(self):
        laps = LmuTelemetryReader._laps((np.array([0.,120.]),np.array([1.,2.])),
            (np.array([120.]),np.array([120.])),None,np.array([0.]),np.array([0.]))
        self.assertEqual(laps[0].status,'INCOMPLETE')

    def test_j_empty(self):
        async def stream():
            yield b'fixture'
        with patch('lmu_imports.import_dir',return_value=self.root):
            result = asyncio.run(import_recording(NS(stream=stream),'test.duckdb',
                                 lambda p:NS(summary=lambda:NS(laps=[]))))
        self.assertFalse(result['file']['analyzable'])
        self.assertFalse(result['file']['selectable'])
        self.assertEqual(result['file']['complete_laps'],0)

    def test_k_collision(self):
        paths = [self.root/name/'race.duckdb' for name in ('a','b')]
        for p in paths:
            p.parent.mkdir()
            p.touch()
        with patch.object(lmu_recordings,'recordings',lambda limit=None:paths):
            rows = lmu_recordings.files_payload(lambda p:dict(analyzable=True))['files']
            self.assertEqual(lmu_recordings.resolve(rows[1]['name']),paths[1])
            self.assertIsNone(lmu_recordings.resolve('race.duckdb'))
            self.assertEqual(rows[1]['display_name'],'race.duckdb')
