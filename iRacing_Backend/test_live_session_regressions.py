"""Offline regressions for live traffic, session corrections and persistence."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
import unittest
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from live_formation import RaceHistory
from race_radio import RaceRadio
from spotter_context import TrafficApproach, HazardWatch, traffic_context, lap_traffic_context


IDENTITY = dict(game='iracing', car_id='1', track_id='2', track_config='', car_path='sample', track_path='sample')


def frame(t, lr=1):
    return dict(session_time=t, session_state=4, session_flags=0x10040000, on_track=True,
                on_pit_road=False, is_replay=False, car_left_right=lr, track_surface=3,
                speed_mps=30., distance_pct=.2+.006*t, lap_number=6, lap_completed=5,
                session_num=1, class_position=2, position=2, incidents=0, brake=0, throttle=.5)


def car(i, p, cls=1, pace=100.):
    return dict(idx=i, class_id=cls, lap_completed=5, distance_pct=p, last_lap_s=pace,
                class_est_lap_s=pace, on_pit_road=False, track_surface=3, position=2-i, class_position=2-i)


def meta(t):
    return dict(session_type='Race', game='iracing', sample_time=t, state=4, player_idx=0,
                track_length_m=5000., flags=0x10040000, cars=[car(0,.2+.006*t), car(1,.212+.006*t)])


class LiveRegressionTests(unittest.TestCase):
    def live(self):
        self.now = 0
        live = LiveTelemetry(clock=lambda: self.now)
        live.speech_window_cache = None
        live.slip_shadow_enabled = False
        self.addCleanup(live.driving_learning.close)
        return live

    def test_g01_shared_traffic_initial_session_change_and_gap(self):
        live = self.live()
        for identity in (IDENTITY, dict(IDENTITY, track_id='3')):
            for i in range(121):
                self.now += 1/30
                t = i/30
                race = meta(t) if i%30 == 0 else None
                live.ingest(identity, frame(t), race)
            self.assertIs(live.pit_wall.traffic, live.radio.traffic)
            self.assertEqual(live.pit_wall.traffic.view(self.now)['ahead']['time_gap_s'], 2.)
            self.now += .8
            live.ingest(identity, frame(4.8))
            self.assertIs(live.pit_wall.traffic, live.radio.traffic)
            self.assertFalse(live.pit_wall.traffic.view(self.now)['available'])

    def test_g02_short_oval(self):
        watch = HazardWatch()
        for t in (0, 1):
            p = .25 + t/19
            race = dict(meta(t), track_length_m=780.3, cars=[car(0,p,1,19), car(1,p+.03,1,19)])
            with self.subTest(context=t):
                self.assertEqual(traffic_context(race,t), 'TRAFFIC_PRESENT')
                self.assertEqual(lap_traffic_context(race,t), 'BLOCKED')
            race['cars'][1]['distance_pct'] = .25 + 1/19 + 130/780.3
            watch.ingest(race,t)
        with self.subTest(hazard=True):
            self.assertEqual([h['kind'] for h in watch.hazards], ['hazard_slow_ahead'])
        for pace in (0., 1., 1800.):
            race['cars'][0].update(last_lap_s=pace, class_est_lap_s=pace)
            with self.subTest(invalid=pace):
                self.assertEqual(traffic_context(race,1), 'UNKNOWN')

    def test_g03_held_revokes_pending_and_context(self):
        for same_time in (True, False):
            radio = RaceRadio()
            for i in range(241):
                t = i/30
                sample = dict(frame(t), session_flags=0, distance_pct=.2+.01*t, speed_mps=50, lmu_scoring_held=False)
                race = dict(meta(t), game='lmu', flags=0, cars=[car(0,sample['distance_pct']), car(1,.175+.011*t,2,90.)])
                radio.ingest(sample,'r',t,race if i%30 == 0 else None,game='lmu')
            self.assertIn('traffic_faster_behind', [e['key'] for e in radio.view(t)['events']])
            sample['lmu_scoring_held'] = True
            if same_time:
                radio.revoke_lmu_scoring(sample, None, t+.01)
            else:
                radio.ingest(dict(sample, session_time=t+.03),'r',t+.03,None,game='lmu')
            with self.subTest(same_time=same_time):
                self.assertFalse(radio.view(t+.03)['traffic']['available'])
                self.assertFalse(any(e['key']=='traffic_faster_behind' for e in radio.pending))
        race['cars'][1]['distance_pct'] = .45
        for changes in (dict(position_source='HELD'), dict(scoring_sample_time=t-3)):
            with self.subTest(**changes):
                self.assertEqual(traffic_context(dict(race, **changes),t),'UNKNOWN')

    def test_race_history_damaged_inside_is_kept_and_starts_again(self):
        key = RaceHistory.key(IDENTITY)
        for damage in (dict(races=None, records={}), dict(races={key: None}, records={}), dict(races={key: [1]}, records={}),
                       dict(races={}, records=[]), dict(races={}, records={key: {}}),
                       dict(races={}, records={key: dict(best_s='x', recent=[], seen=[])})):
            with self.subTest(damage=damage), TemporaryDirectory() as folder:
                path = Path(folder)/'history.json'
                raw = json.dumps(dict(damage, version=1))
                path.write_text(raw, encoding='utf8')
                history = RaceHistory(path)
                self.assertIsNone(history.last(IDENTITY))
                for n in ('1', '2'):
                    self.assertTrue(history.add(IDENTITY, dict(id=n, valid_laps=[dict(lap=1, time=90)])))
                self.assertEqual(RaceHistory(path).count(IDENTITY), 2)
                kept, = Path(folder).glob('history.damaged-*.json')
                self.assertEqual(kept.read_text(encoding='utf8'), raw)

    def test_g04_history_retry_and_failed_replace(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            old = RaceHistory(path)
            self.assertTrue(old.add(IDENTITY, dict(id='1',valid_laps=[dict(lap=1,time=90)])))
            history = RaceHistory(path)
            with patch.object(Path,'read_text',side_effect=PermissionError()):
                self.assertEqual(history.count(IDENTITY),0)
                with self.subTest(read='blocked'):
                    self.assertFalse(history.add(IDENTITY,dict(id='2')))
            self.assertTrue(history.add(IDENTITY,dict(id='2',valid_laps=[dict(lap=2,time=98)])))
            with self.subTest(read='retried'):
                self.assertEqual(RaceHistory(path).count(IDENTITY),2)
                self.assertEqual(history.records(IDENTITY)['best_s'],90)
            with patch.object(Path,'replace',side_effect=PermissionError()):
                self.assertFalse(history.add(IDENTITY,dict(id='3',valid_laps=[dict(lap=3,time=84)])))
            self.assertEqual(history.count(IDENTITY),2)
            self.assertEqual(history.records(IDENTITY), RaceHistory(path).records(IDENTITY))

    def test_a_damaged_race_history_is_kept_and_starts_again(self):
        for damage in (bytes(200), b'{"version": 1, "races": {', b'[]'):
            with self.subTest(damage=damage[:9]), TemporaryDirectory() as folder:
                path = Path(folder)/'history.json'
                path.write_bytes(damage)
                history = RaceHistory(path)
                self.assertEqual([history.add(IDENTITY,dict(id=str(i))) for i in range(3)],[True]*3)
                self.assertEqual(RaceHistory(path).count(IDENTITY),3)
                kept, = Path(folder).glob('history.damaged-*.json')
                self.assertEqual(kept.read_bytes(),damage)

    def test_g04_async_save_requires_disk_success(self):
        live = self.live()
        live.identity = IDENTITY
        live.run_id = 'race'
        self.addCleanup(live.formation_archive.close)
        with TemporaryDirectory() as folder, patch.object(live.race_result,'view',return_value=dict(id='r',finish_position=2)):
            live.race_history = RaceHistory(Path(folder)/'history.json')
            with self.assertLogs('iRacingLive','ERROR'), patch.object(Path,'replace',side_effect=PermissionError()):
                live._keep_result({})
                live.formation_archive.jobs.join()
            self.assertIsNone(live._history_saved)
            self.now += 3
            live._keep_result({})
            live.formation_archive.jobs.join()
            self.assertIsNotNone(live._history_saved)
            self.assertEqual(live.race_history.count(IDENTITY),1)

    def test_g05_approach_recovers_after_jump(self):
        tracker = TrafficApproach()
        for t in range(10):
            race = meta(t)
            race['cars'] = [car(0,.2+.01*t), car(1,.21 if t==0 else .175+.011*t,2,90.)]
            tracker.ingest(race,t)
        self.assertEqual(tracker.view(9)['behind']['call_key'],'traffic_faster_behind')
        race['cars'][1]['track_surface'] = 0
        self.assertEqual(traffic_context(race,9),'TRAFFIC_PRESENT')

    def test_g06_lmu_native_evidence(self):
        from live_corners import LiveCornerCoach
        for impact, valid in ((0., True), (None, False), (2., False)):
            coach = LiveCornerCoach(lambda _: [dict(id='C1',entry_pct=.1,apex_pct=.12,exit_pct=.14)])
            for i in range(6500):
                t = i/30
                s = dict(frame(t), session_flags=0, run_id='r', lap_number=i//3000+1,
                         distance_pct=(i%3000)/3000, speed_mps=50., tire_set_id=0, tire_compound=0,
                         track_wetness=1, fuel_l=30-t*.02, track_temp_c=25, traffic_context='SOLO',
                         comparison_traffic_context='CLEAR', lmu_count_lap_flag=2,
                         lmu_telemetry_sample_time=t, lmu_scoring_sample_time=t, lmu_scoring_held=False,
                         lmu_parts_detached=False, lmu_overheating=False,
                         lmu_lap_invalidated=False, lmu_last_impact_magnitude=impact, incidents=None)
                coach.ingest(s,dict(IDENTITY,game='lmu'),t,5000)
            with self.subTest(impact=impact):
                self.assertEqual(coach.last_pass['comparison_eligible'],valid)
                if valid:
                    self.assertEqual(coach.last_pass['delta_s'],0.)
                else:
                    self.assertTrue(coach.view()['comparison_skipped_reason'])

    def test_g07_reset_before_start(self):
        from test_live_drill import Driver, CornerDrill, plan, L
        drill = CornerDrill()
        drill.start(plan(),warmup=False)
        driver = Driver(drill)
        start, end = drill.plan['start_pct']-20/L, drill.plan['end_pct']+.002
        driver.drive(.2,end)
        for _ in range(5):
            driver.reset_to(start)
            driver.drive(start+50/30/L,end)
        view = drill.view()
        self.assertTrue(view['done'])
        self.assertEqual(view['recent_ok'],5)
        self.assertAlmostEqual(view['attempts'][-1]['full_throttle_m'],482.5,delta=2)

    def test_g08_opt_out_during_result_save(self):
        import session_log_auto as auto
        import speech_diagnostics, speech_mapping_diagnostics
        with TemporaryDirectory() as folder, patch.object(auto,'path',return_value=Path(folder)/'auto.json'), \
                patch.object(auto.app_settings,'log_upload_url',return_value='mock'), \
                patch.object(auto.session_log,'sessions',return_value=[dict(run_id='fake',started_at=100,ended_at=5000,calls=100)]), \
                patch.object(auto.session_log,'export',return_value=('fake',b'')), \
                patch.object(speech_diagnostics,'batch',return_value=None), patch.object(speech_mapping_diagnostics,'batch',return_value=None):
            auto.set_enabled(True,auto.CONSENT_VERSION,now=1)
            uploader = auto.AutoUploader(None,'test',send=lambda *args:None,clock=lambda:1000000)
            original = auto.save
            done = threading.Event()
            def disable():
                auto.set_enabled(False)
                done.set()
            thread = threading.Thread(target=disable)
            def interleave(state):
                if state['consent'] and state['runs']:
                    thread.start()
                    done.wait(.3)
                original(state)
            with patch.object(auto,'save',side_effect=interleave):
                uploader.run_once()
                thread.join(2)
            self.assertTrue(done.is_set())
            self.assertFalse(auto.status()['enabled'])

    def test_g09_finish_line_offsets(self):
        from live_corners import compare
        values = dict(id='C1', apex_pct=.02, duration_s=5, min_speed_mps=30)
        result = compare(dict(values,brake_pct=.001,throttle_pct=.999),
                         dict(values,brake_pct=.999,throttle_pct=.001),5000)
        self.assertEqual((result['brake_delta_m'],result['throttle_delta_m']),(10,-10))
        self.assertNotIn('4990',str(result['findings']))

    def test_g10_same_time_overlap_cancels_clear(self):
        live = self.live()
        for i in range(25):
            self.now = i/30
            sample = dict(frame(self.now,2 if i<=16 else 1),session_tick=i)
            live.ingest(IDENTITY,sample,meta(self.now) if i==0 else None)
        self.assertIn('clear_left',[e['key'] for e in live.spotter_status()['events']])
        self.now += .033
        live.ingest(IDENTITY,dict(sample,car_left_right=2,session_tick=i+1))
        self.assertTrue(live.spotter_status()['occupied'])
        self.assertFalse(live.spotter_status()['events'])
        self.now += .033
        live.ingest(IDENTITY,dict(sample,session_tick=i+2))
        self.assertFalse(live.spotter_status()['events'])

    def test_g11_expired_assignment_keeps_grid(self):
        from formation_text import FormationContext, official_context
        ctx = FormationContext()
        for row in (2,-1):
            fields = {'CarIdxPaceLine':[1,1], 'CarIdxPaceRow':[row,1]}
            race = official_context(fields,set(fields),{},'iracing',meta(0)['cars'],0,3)
            if row == 2:
                race['official_grid'] = {'overall':4}
            data = ctx.ingest(race,'run')
            self.assertEqual(data.get('formation_assignment'),race['formation_assignment'])
            self.assertEqual(data['official_grid'],{'overall':4})
