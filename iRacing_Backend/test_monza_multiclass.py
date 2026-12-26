"""Multiclass speech and timed-stop regressions, using synthetic inputs."""
from collections import deque
import unittest

from race_engineer import RaceEngineer
from race_radio import RaceRadio
from test_audit_repair_live_ownership import sample, scoring


class ClassCalls(unittest.TestCase):
    def setUp(self):
        self.engineer = RaceEngineer()
        self.s = sample()

    def reports(self, pct, pace, **context):
        race = scoring(surface=3)
        race['cars'][0]['class_est_lap_s'] = 105.3245
        race['cars'][1].update(distance_pct=pct, class_est_lap_s=pace)
        self.engineer.ingest(race, 'run', 100.)
        self.engineer.paces[0] = deque([108.] * 3)
        view = self.engineer.view(self.s)
        self.assertTrue(view['other_class_traffic'])
        return [r for r in self.engineer.candidates(view, self.s, context) if r['key'] == 'class_traffic']

    def test_faster_car_ahead_is_not_a_target(self):
        for pace in (91.4081, 96.2529):
            self.assertFalse(self.reports(.52, pace))
        self.assertTrue(self.reports(.52, 115.))
        self.assertTrue(self.reports(.52, None))

    def test_recheck_pending_ahead(self):
        report, = self.reports(.52, None)
        self.reports(.52, 91.)
        self.assertNotEqual(self.engineer.report_validity(report, self.s)['status'], 'CURRENT')

    def test_rear_is_owned_by_approach_when_enabled(self):
        old, = self.reports(.48, None, class_approach_enabled=True)
        self.assertFalse(self.reports(.48, 91., class_approach_enabled=True))
        self.assertNotEqual(self.engineer.report_validity(old, self.s)['status'], 'CURRENT')
        self.assertTrue(self.reports(.48, 91., class_approach_enabled=False))
        self.assertTrue(self.reports(.48, 115., class_approach_enabled=True))

    def test_blue_cancels_generic_rear_but_not_slow_front(self):
        report, = self.reports(.48, None)
        self.s['session_flags'] = 32
        self.assertFalse(self.reports(.48, None))
        self.assertNotEqual(self.engineer.report_validity(report, self.s)['status'], 'CURRENT')
        self.assertTrue(self.reports(.48, None, blue_enabled=False))
        self.assertTrue(self.reports(.52, 115.))

    def test_approach_yields_to_blue_on_arrival_and_in_queue(self):
        for enabled in (False, True):
            radio = RaceRadio()
            radio.ingest(self.s, 'run', 100.)
            radio.alerts = {'blue': enabled}
            cars = [dict(idx=5, side='behind', kind='faster_class', gap_estimate_s=1.,
                         close=False, call_key='traffic_faster_behind')]
            radio.traffic.view = lambda now: dict(nearby=cars, ahead=None, behind=cars[0], available=True)
            def tick(t, flags):
                radio.ingest(sample(t, session_flags=flags), 'run', t)
                return [e['key'] for e in radio.view(t)['events']]
            self.assertIn('traffic_faster_behind', tick(100.1, 0))
            self.assertEqual('traffic_faster_behind' in tick(100.2, 32), not enabled)
            cars[0]['idx'] = 6
            self.assertEqual('traffic_faster_behind' in tick(100.3, 32), not enabled)
            for n in range(4, 20):
                keys = tick(100 + n/10, 32)
            self.assertEqual('blue' in keys, enabled)

    def test_brief_blue_releases_unplayed_approach_only_if_still_valid(self):
        for still_closing in (True, False):
            radio = RaceRadio()
            radio.ingest(self.s, 'run', 100.)
            car = dict(idx=5, side='behind', kind='faster_class', gap_estimate_s=1.,
                       close=False, call_key='traffic_faster_behind')
            radio.traffic.view = lambda now: dict(nearby=[car], ahead=None, behind=car, available=True)
            for n in range(1, 26):
                t = 100 + n / 10
                if n == 23 and not still_closing:
                    car['call_key'] = None
                radio.ingest(sample(t, session_flags=32 if 10 <= n <= 22 else 0), 'run', t)
                events = radio.view(t)['events']
                self.assertFalse(any(e['key'] == 'blue' for e in events))
                approaches = [e['id'] for e in events if e['key'] == 'traffic_faster_behind']
                if n == 1:
                    old, = approaches
            self.assertEqual(len(approaches), int(still_closing))
            self.assertNotIn(old, approaches)


class StopLoss(unittest.TestCase):
    def setUp(self):
        self.wall = RaceEngineer()
        self.r = scoring(surface=3)
        self.r.update(total_laps=None, time_remaining_s=950., session_duration_s=2700., tank_capacity_l=55.)
        self.r['cars'][0].update(distance_pct=.35, position=2, lap_completed=10)
        self.r['cars'][1].update(distance_pct=.20, position=1, lap_completed=11)
        self.wall.ingest(self.r, 'run', 100.)
        self.wall.paces = {i: deque([100.] * 3) for i in (0, 1)}
        self.wall.stints = {i: dict(since=0, stops=1 if i else 0, observed_from_start=True) for i in (0, 1)}
        self.s = sample(distance_pct=.35, lap_completed=10, fuel_l=4.)

    def view(self, loss=40., reserve=.5):
        return self.wall.view(self.s, 3.85, 5, reserve_laps=reserve, pit_loss_s=loss)

    def test_stop_moves_player_behind_finish_and_keeps_reserve(self):
        self.assertEqual(self.view(None)['finish_total_laps'], 21)
        self.assertEqual(self.view()['finish_total_laps'], 20)
        self.assertEqual(self.view()['fuel_to_add_l'], round((9.65 + .5)*3.85 - 4, 2))
        self.assertEqual(self.view(reserve=1.)['fuel_to_add_l'], round((9.65 + 1)*3.85 - 4, 2))
        self.wall.stints[1]['stops'] = 0
        self.assertEqual(self.view()['finish_total_laps'], 21)

    def test_do_not_shorten_on_marginal_or_unverified_stop(self):
        self.assertEqual(self.view(17.)['finish_total_laps'], 21)
        # A second stop costs as much as the first. Only an unknown count proves nothing.
        for stops, laps in ((None, 21), (1, 20)):
            self.wall.stints[0]['stops'] = stops
            self.assertEqual(self.view()['finish_total_laps'], laps)
        self.wall.stints[0]['stops'] = 0
        for change in (dict(fuel_l=36.), dict(on_pit_road=True), dict(session_time=104.)):
            with self.subTest(change):
                self.assertEqual(self.wall.view(dict(self.s, **change), 3.85, 5, pit_loss_s=40.)['finish_total_laps'], 21)

    def test_no_more_laps_warning_during_refuel(self):
        self.wall.finish_seen = dict(said=20, now=21, since=65.)
        view = self.view(None)
        for pit in (True, False):
            events = self.wall.candidates(view, dict(self.s, on_pit_road=pit), {})
            self.assertEqual('finish_laps' in [e['key'] for e in events], not pit)

    def test_unknown_leader_stops_do_not_reduce_fuel(self):
        self.wall.stints[1]['stops'] = None
        self.assertEqual(self.view()['finish_total_laps'], 21)

    def test_missing_or_invisible_scored_leader_never_reduces_fuel(self):
        leader = self.r['cars'][1]
        for patch in (dict(lap_completed=None), dict(lap_completed=-1), dict(track_surface=-1)):
            self.r['cars'][1] = dict(leader, **patch)
            self.assertEqual(self.view()['finish_total_laps'], 21)

    def test_first_lap_visibility_and_continuity_required(self):
        for start, gap, expected in ((-1, 1, 21), (0, 1, 20), (0, 5, 21)):
            with self.subTest(start=start, gap=gap):
                self.wall = RaceEngineer()
                first = dict(self.r, sample_time=100.-gap, scoring_sample_time=100.-gap,
                             cars=[dict(car, lap_completed=0) for car in self.r['cars']])
                if start == -1:
                    first['cars'][1].update(lap_completed=-1, distance_pct=-1, track_surface=-1)
                self.wall.ingest(first, 'run', 100.-gap)
                self.wall.ingest(self.r, 'run', 100.)
                self.wall.paces = {i: deque([100.] * 3) for i in (0, 1)}
                self.wall.stints[1]['stops'] = 1
                self.assertEqual(self.view()['finish_total_laps'], expected)

    def test_leader_nonstop_alternative_keeps_separate_extra_lap(self):
        self.wall.stints[1]['stops'] = 0
        self.r.update(time_remaining_s=995.)
        self.s.update(distance_pct=.90, fuel_consumption_samples=[3.84, 3.85, 3.84])
        self.r['cars'][0]['distance_pct'] = .90
        view = self.view()
        self.assertTrue(view['finish_may_extend'])
        self.assertEqual(view['finish_total_laps'], 21)
        self.assertEqual(view['fuel_next_stop_longer_l'], 40.66)
        self.assertIsNotNone(view['fuel_evidence']['extra_lap_additional_range'])

    def test_unseen_leader_before_first_lap_is_not_a_zero_stop_leader(self):
        for unseen in (None, -1, False):
            wall = RaceEngineer()
            for i in range(466):
                r = scoring(100.+i, surface=3)
                r.update(total_laps=None, time_remaining_s=1460.-i, session_duration_s=2700., tank_capacity_l=55.)
                for j, car in enumerate(r['cars']):
                    lap, pct = divmod(i + 55*j, 100)
                    car.update(lap_completed=lap, distance_pct=pct/100, position=2-j, last_lap_s=100.+lap%2*.001)
                if i < 75 and unseen is not False:
                    r['cars'][1].update(lap_completed=unseen, distance_pct=-1, track_surface=-1)
                wall.ingest(r, 'run', 100.+i)
            view = wall.view(sample(565., lap_completed=4, distance_pct=.65, fuel_l=4.), 3.85, 5, pit_loss_s=40.)
            if unseen is False:
                self.assertEqual(view['finish_total_laps'], 15)
                self.assertTrue(view['finish_may_extend'])
            else:
                self.assertIsNone(view['finish_leader_stop_s'])
                self.assertEqual(view['finish_total_laps'], 16)
                self.assertEqual(view['fuel_next_stop_l'], 41.62)

    def test_late_leader_stop_alternative_during_service(self):
        wall = RaceEngineer()
        for i in range(529):
            r = scoring(100.+i, surface=3)
            r.update(total_laps=None, time_remaining_s=1478.-i, session_duration_s=2700., tank_capacity_l=55.)
            for j, car in enumerate(r['cars']):
                lap, pct = divmod(i+92 if j else min(i, 498), 100)
                car.update(lap_completed=lap, distance_pct=pct/100, position=2-j, last_lap_s=100.+lap%2*.001)
            if i < 75:
                r['cars'][1].update(lap_completed=-1, distance_pct=-1, track_surface=-1)
            if i >= 493:
                r['cars'][0].update(on_pit_road=True, track_surface=2 if i < 498 else 1)
            wall.ingest(r, 'run', 100.+i)
        s = sample(628., lap_completed=4, distance_pct=.98, on_pit_road=True, fuel_l=4.)
        v = wall.view(s, 3.85, 5, pit_loss_s=40.)
        self.assertEqual(v['finish_total_laps'], 15)
        self.assertEqual(v['fuel_next_stop_l'], 36.50)
        self.assertIsNone(v['finish_own_stop_s'])
        self.assertTrue(v['finish_may_extend'])
        self.assertEqual(v['fuel_next_stop_longer_l'], 40.35)
        for fuel, expected in [(42., 2.35), (45., 0.)]:
            filled = wall.view(dict(s, fuel_l=fuel), 3.85, 5, pit_loss_s=40.)
            self.assertEqual(filled['fuel_next_stop_l'], 0.)
            self.assertEqual(filled['fuel_next_stop_longer_l'], expected)
