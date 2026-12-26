from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import garage61_crawler
import ibt_reader
import overlay_reference
import test_overlay_presentation
import test_race_plan
import test_race_positions
from test_tire_advisor import snapshot
from tire_reader.advisor import TireAdvisor
from tire_reader.history import TireHistoryStore
from tire_reader.installed import InstalledPressure
from tire_reader.pressure_advice import evidence
from tire_reader.snapshot import WHEELS


class RecordingBoundaries(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_service_allowed_is_green(self):
        advisor = TireAdvisor(clock=lambda: 100.)
        advisor.post_enabled = True
        advisor.post_pit = ('s', 'c', 1, 50.)
        advisor.quiet = lambda now: True
        advisor.latest = snapshot(60., session_type='Race')
        advisor.performance.view.update(status='ready', mode='combined')
        advisor.performance.last_good_at = 55.
        for flag, expected in ((0x10040008, None), (0x10040000, 'tire_push')):
            advisor.performance.previous = dict(session_flags=flag, session_state=4, car_left_right=1)
            self.assertEqual(advisor._post_call(100.), expected)

    def test_exit_lane_then_track_counts_once_and_allows_measured_rejoin(self):
        tracker = test_race_plan.TrafficTests().curves()
        zones = [dict(key='T1', entry=.10, end=.12)]
        for tick in range(10):
            cars = []
            for idx in range(3):
                car = test_race_plan.racer(idx, 5.01 + .01*tick, 1 if idx == 0 else 2)
                car.update(on_pit_road=tick == 0, track_surface=2 if tick < 3 else 3)
                cars.append(car)
            tracker.update(dict(cars=cars, player_idx=0, track_length_m=4000), float(tick), zones)
            if tick in (1, 2):
                self.assertFalse(tracker.positions)
        self.assertEqual(len(tracker.exit_samples), 3)
        self.assertEqual(len(tracker.exit_to_brake['T1']), 1)
        tracker.positions[1]['distance_pct'] = .01
        tracker.positions[2]['distance_pct'] = .07
        call = tracker.rejoin(test_race_plan.view(pace_s=100), dict(distance_pct=.85, session_time=9.), zones)
        self.assertEqual(call[0], 'pit_now_gap')

    def test_pressure_evidence_survives_boundaries(self):
        for end in ('blank', 'disconnect', 'reset', 'close', 'one_gap'):
            with self.subTest(end=end):
                path = self.root / (end + '.sqlite3')
                store = TireHistoryStore(path)
                source = snapshot(0., session_type='Race', track_temp_c=32.,
                    installed_cold_kpa=dict.fromkeys(WHEELS, 159.),
                    installed_cold_source=dict.fromkeys(WHEELS, 'garage_start'))
                try:
                    for tick in range(450):
                        t = tick + (4.4 if end == 'one_gap' and tick > 220 else 0)
                        store.append(replace(source, t=t, lap=1+tick//90), run_id='r1')
                    blank = {w: replace(v, pressure_kpa=None, temp_c=None) for w, v in source.wheels.items()}
                    if end == 'disconnect':
                        store.append(replace(source, t=t+5., lap=6, wheels=blank), run_id='')
                    if end in ('reset', 'close'):
                        store.append(replace(source, t=t+1., lap=6), run_id='r1')
                        if end == 'reset':
                            store.append(None)
                    else:
                        store.append(replace(source, t=t+6., lap=6, on_pit_road=True,
                                             wheels=blank if end == 'blank' else source.wheels), run_id='r1')
                finally:
                    store.close()
                points = evidence(path, source.game, source.car, source.track)
                self.assertEqual([len(points[w]) for w in WHEELS], [1]*4)

    def test_short_straight_and_next_lap_expiration(self):
        case = test_overlay_presentation.PresentationTests()
        case.setUp()
        case.corner('T1', .4)
        case.tick(46., brake=.3, session_flags=0x10040000)
        card = case.tick(2.2, brake=0., throttle=1., workload_in_s=5.)
        self.assertEqual(card['state'], 'holding')
        self.assertEqual(card['label'], 'T1')
        self.assertEqual(card['read_s'], 3.)
        self.assertEqual(case.tick(.1, workload_in_s=1.9)['state'], 'busy')

    def test_new_session_setup_only_at_grid(self):
        tracker = InstalledPressure()
        base = dict(generation=1, car_path='bmwm4gt3', track_id=1, track_config='', session_id=5,
                    subsession_id=6, LFcoldPressure=159., RFcoldPressure=159., LRcoldPressure=159., RRcoldPressure=159.)
        tracker.update(dict(base, SessionNum=1, SessionTime=10., IsInGarage=True))
        tracker.update(dict(base, SessionNum=1, SessionTime=20., IsOnTrack=True, Lap=0))
        result = tracker.update(dict(base, SessionNum=2, SessionTime=5., IsOnTrack=True, Lap=0))
        self.assertEqual(set(result['installed_cold_source'].values()), {'session_start_setup'})
        other = tracker.update(dict(base, SessionNum=3, SessionTime=91., IsOnTrack=True, Lap=2))
        self.assertEqual(set(other['installed_cold_source'].values()), {None})

    def test_nested_fixed_setup(self):
        reader = object.__new__(ibt_reader.IBTReader)
        for fixed in (0, 1):
            with self.subTest(fixed=fixed):
                data = dict(WeekendInfo=dict(WeekendOptions=dict(IsFixedSetup=fixed)))
                self.assertIs(reader._extract_metadata(data, '')['is_fixed_setup'], bool(fixed))

    def test_drying_track(self):
        for level, wet in ((1, False), (2, False), (3, True), (0, None)):
            request = overlay_reference.live_request({'snapshot': {'track_wetness': level}})
            self.assertIs(request['conditions']['weather_declared_wet'], wet)

    def test_cache_miss_reloads_only_missing_list(self):
        old = dict(cars=[dict(id=1, platform_id='132')], tracks=[dict(id=9, platform_id='18')])
        (self.root / 'garage61_api_content_cache.json').write_text(json.dumps(old), encoding='utf8')
        obj = object.__new__(overlay_reference.OverlayReference)
        obj.directory, obj.clock, obj.network_retry_at = self.root, lambda: 10., 0
        obj._active, obj._candidates = lambda key: True, lambda context: []
        obj._json = Mock(side_effect=lambda name, *args: {'items': [dict(id=11, platform_id='596')] if name == 'tracks' else []})
        context = dict(car_platform_id='132', track_platform_id='596', conditions={})
        with patch.dict(os.environ, GARAGE61_AUTO_COLLECT='1'), patch.object(overlay_reference.g61, '_token_from_sources',
                return_value=('fixture', 'test')), patch.object(overlay_reference.g61, 'query_passes', return_value=[('strict', {})]), \
                patch.object(obj, '_download', return_value=None):
            for _ in range(2):
                obj._prepare_garage('key', context, 6000.)
        self.assertEqual([call.args[0] for call in obj._json.call_args_list], ['tracks', 'laps', 'laps'])

    def test_truncated_timing_retains_complete_lines(self):
        case = test_race_positions.RacePositionsTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        telemetry = case.own_native()
        file = case.log()
        file.write_bytes(file.read_bytes()[:-40])
        result = case.history(telemetry)
        self.assertEqual([row['id'] for row in result['series']], ['0', '2'])
        self.assertIn('일부', result['reason'])

    def test_browser_rejects_class_mismatch(self):
        for name, target in [('BMW M4 GT4', 'BMW M4 GT3 EVO'), ('Porsche 911 GT3 Cup (992)', 'Porsche 911 GT3 R (992)'),
                             ('Ford Mustang GT4', 'Ford Mustang GT3'), ('Aston Martin Vantage GT4', 'Aston Martin Vantage GT3 EVO')]:
            with self.subTest(name=name):
                self.assertFalse(garage61_crawler._car_label_matches(name, target))
        self.assertTrue(garage61_crawler._car_label_matches('BMW M4 GT3', 'BMW M4 GT3 EVO'))
