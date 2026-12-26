"""Finish-only timing for the first fuel-only visit. All scoring is synthetic."""
from collections import deque
from unittest import TestCase
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from race_engineer import fuel_advice
from test_fuel_projection import sample, scoring, vehicle


class SprintFillTests(TestCase):
    def setUp(self):
        self.live = LiveTelemetry()
        self.addCleanup(self.live.stop)
        self.live.identity = dict(game='iracing', car_id='188', track_id='99', track_config='GP')
        self.live.run_id = 'a'
        self.live.fuel_history.extend([3.] * 4)
        self.wall = self.live.pit_wall
        self.wall.FLAG_HOLD_S = self.wall.FLAG_LATE_S = 0.

    def view(self, phase=.35, *, lane=29., duration=2400., manual=None, total=None, fuel=4.,
             observed=True, flags=16, tank=55., count=4, stops=0, reserve=.3, **changes):
        self.wall.reset()
        t = duration - 1200.
        frame = scoring(t, vehicle(0, 10+phase), vehicle(1, 10+phase-.1),
                        session_duration_s=duration, time_remaining_s=1200., total_laps=total, tank_capacity_l=tank)
        self.wall.ingest(frame, 'a', t)
        for i in (0, 1):
            self.wall.paces[i] = deque([100.]*3)
            self.wall.stints[i] = dict(since=0, observed_from_start=observed, stops=stops)
        self.wall.field_timing.transit = lane
        self.wall.field_timing.count = 5 if lane else 0
        s = sample(t, 10+phase, session_time_remaining_s=1200., fuel_l=fuel, pit_sv_flags=flags, pit_sv_fuel=0.)
        s.update(changes)
        return self.live._pit_view(s, 3., count, reserve_laps=reserve, pit_loss_s=manual)

    def test_new_driver_reprices_short_order_without_inventing_a_measurement(self):
        v = self.view()
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 32))
        self.assertEqual(v['finish_pit_loss_source'], 'GT3_ESTIMATE')
        self.assertAlmostEqual(v['finish_leader_stop_s'], 29 + 1.5 + 32/2.75, delta=.1)
        for key in ('fuel_rate_source', 'fuel_rate_lps', 'pit_stall_estimate_s', 'pit_loss_s',
                    'pit_loss_auto_s', 'pit_loss_source', 'rejoin_class_position_estimate'):
            self.assertIsNone(v[key], key)
        self.assertTrue(v['fuel_no_stop_longer'])
        self.assertAlmostEqual(v['fuel_reserve_l'], .9)
        self.assertIn('GT3', fuel_advice(v))
        self.assertIsNone(self.wall.auto_pit_loss_s)
        self.assertEqual(self.live.pit_knowledge.car(self.live.identity), {})

    def test_service_cycle_keeps_the_larger_order_and_its_warning(self):
        v = self.view(.425)
        self.assertTrue(v.get('finish_service_boundary'))
        self.assertEqual((v['fuel_recommended_l'], v['fuel_recommended_shorter_l']), (35, 32))
        self.assertTrue(v['finish_may_shorten'])
        self.assertIsNone(v['pit_loss_s'])
        self.assertEqual(v['finish_service_delta_s'], 1.1)
        self.assertIn('급유를 줄이면 정차가 약 1.1초', fuel_advice(v))
        self.assertEqual(self.view(.45)['fuel_recommended_l'], 35)

    def competing(self, left, mine, rival, pace, tank, lane, litres, *, other_class=False):
        wall = self.wall
        wall.reset()
        t = 2700. - left
        ahead = mine > rival
        for lag in range(60, -1, -1):
            a = vehicle(0, mine - lag/100., position=1 if ahead else 2,
                        class_position=1 if ahead or other_class else 2)
            b = vehicle(1, rival - lag/pace, pace, position=2 if ahead else 1,
                        class_position=1 if not ahead or other_class else 2, class_id=16 if other_class else 12)
            wall.ingest(scoring(t-lag, a, b, session_duration_s=2700., time_remaining_s=left+lag,
                                tank_capacity_l=tank), 'a', t-lag)
        for idx, speed in enumerate((100., pace)):
            wall.paces[idx] = deque([speed]*3)
            wall.stints[idx].update(since=0, observed_from_start=True, stops=0)
        wall.field_timing.transit = lane
        wall.field_timing.count = 5 if lane else 0
        s = sample(t, mine, session_time_remaining_s=left, fuel_l=litres, pit_sv_flags=16, pit_sv_fuel=0.)
        return self.live._pit_view(s, 3., 4, reserve_laps=.3)

    def test_no_extra_lap_or_hidden_order_from_pricing_only_the_nearby_leader(self):
        for fuel, order in ((2.5, 33), (7., 29)):
            v = self.competing(1100., 10.60, 10.63, 100., 55., None, fuel)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, order))
            self.assertFalse(v['finish_provisional'])
            self.assertIsNone(v['finish_leader_stop_s'])

    def test_known_lane_alone_does_not_justify_pricing_only_the_nearby_leader(self):
        v = self.competing(1100., 10.60, 10.63, 100., 55., 20., 2.5)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 33))
        self.assertTrue(v['finish_may_extend'])
        self.assertFalse(v['finish_provisional'])

    def test_rough_clock_and_guessed_fill_cannot_also_assume_a_late_crossing(self):
        # Use the real flag timing policy here. Constant pace still crosses
        # before zero after the stop, and there is no observed sector trace.
        del self.wall.FLAG_HOLD_S, self.wall.FLAG_LATE_S
        v = self.view(.45)
        self.assertNotEqual(v['finish_clock_basis'], 'LAP_PROFILE')
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (23, 35))
        self.assertIsNone(v.get('finish_service_boundary'))

    def test_one_tank_opponent_or_faster_class_can_still_add_a_lap(self):
        one = self.competing(1371.93, 10.186, 10.345, 100.277, 100., 20., 4.)
        chase = self.competing(906.2, 10.167, 10.067, 91.155, 55., 21.34, 3.54, other_class=True)
        lone = self.competing(1085.58, 10.879, 12.478, 93.728, 100., None, 1.697, other_class=True)
        for v, order in ((one, 42), (chase, 27), (lone, 36)):
            self.assertEqual(v['fuel_recommended_l'], order)
            self.assertNotEqual(v['finish_pit_loss_source'], 'GT3_ESTIMATE')

    def test_mandatory_sprint_stop_explains_the_rival_assumption(self):
        v = self.competing(1371.93, 10.186, 10.345, 100.277, 55., 20., 4.)
        self.assertEqual(v['finish_pit_loss_source'], 'GT3_ESTIMATE')
        self.assertTrue(v.get('finish_assumes_rival_stop'))
        self.assertIn('선두도', fuel_advice(v))

    def field(self, duration, left, rivals, mine, use, fuel, lane, *, mixed=False, stops=0):
        wall = self.wall
        wall.reset()
        self.live.fuel_history.clear()
        self.live.fuel_history.extend([use] * 4)
        t, idx = duration - left, len(rivals)
        paces = [85. if mixed else 100.] * idx + [100.]
        for lag in range(5, -1, -1):
            cars = [vehicle(i, distance - lag / paces[i], pace=paces[i], position=i+1,
                            class_position=1 if mixed and i == idx else i+1,
                            class_id=2 if mixed and i == idx else 1)
                    for i, distance in enumerate([*rivals, mine])]
            wall.ingest(scoring(t-lag, *cars, player_idx=idx, session_duration_s=duration,
                                time_remaining_s=left+lag, tank_capacity_l=100.), 'a', t-lag)
        for i, pace in enumerate(paces):
            wall.paces[i] = deque([pace] * 3)
            wall.stints[i].update(since=0, observed_from_start=True, stops=stops if i == idx else 0)
            wall.field_timing.cars[i].scale = pace
        wall.field_timing.transit = lane
        wall.field_timing.count = 5 if lane else 0
        snapshot = sample(t, mine, session_time_remaining_s=left, fuel_l=fuel, pit_sv_flags=16,
                          pit_sv_fuel=0., position=idx+1, class_position=1 if mixed else idx+1)
        return self.live._pit_view(snapshot, use, 4, reserve_laps=.3)

    def test_drive_through_cannot_force_an_unserviced_front_group_to_pit(self):
        for stops in (0, 1):
            v = self.field(2100., 900., [12.04, 12.02, 12.], 11.89, 3., 1., None, stops=stops)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 31))
            self.assertIsNone(v['finish_leader_stop_s'])

    def test_unserviced_other_class_retains_the_extra_lap_warning(self):
        v = self.field(2400., 800., [15.65, 15.60], 12.20, 3.5, 5., 29., mixed=True)
        self.assertEqual(v['finish_estimate_basis'], 'FIELD_TIMING')
        self.assertEqual((v['finish_leader_stop_s'], v['fuel_recommended_l']), (29., 27))
        self.assertTrue(v['finish_may_extend'])

    def test_first_unknown_lane_does_not_charge_the_other_class_our_gt3_fill(self):
        v = self.field(2400., 800., [15.65, 15.60], 12.20, 3.5, 5., None, mixed=True)
        self.assertEqual(v['finish_estimate_basis'], 'FIELD_TIMING')
        self.assertEqual(v['finish_leader_stop_s'], self.wall.SHORT_LANE_S)
        self.assertNotEqual(v['finish_leader_stop_s'], v['finish_own_stop_s'])
        self.assertTrue(v['finish_assumes_rival_stop'])
        self.assertTrue(v['finish_may_extend'])
        self.assertIsNone(v['pit_transit_loss_s'])

    def test_unseen_lane_counts_only_a_substantial_service(self):
        v = self.view(.08, lane=None)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 33))
        self.assertAlmostEqual(v['finish_leader_stop_s'], 1.5 + 33/2.75, delta=.1)
        self.assertIsNone(v['pit_transit_loss_s'])
        self.assertTrue(v['finish_may_extend'])
        self.assertIsNone(self.view(.08, lane=None, fuel=32.)['finish_leader_stop_s'])
        # A 25 L order initially clears 8 s. The resulting 22 L would not.
        short = self.view(.08, lane=None, fuel=15.)
        self.assertEqual(short['fuel_recommended_l'], 25)
        self.assertIsNone(short['finish_leader_stop_s'])
        self.assertFalse(short.get('finish_service_boundary'))
        self.assertIsNone(short.get('fuel_recommended_shorter_l'))
        self.assertNotIn('급유를 줄이면', fuel_advice(short))

    def test_manual_input_and_measured_service_take_precedence(self):
        v = self.view(manual=29.)
        self.assertEqual((v['finish_pit_loss_source'], v['fuel_recommended_l']), ('INPUT', 35))
        with patch.object(self.live.pit_stop, 'fuel_rate', return_value=5.):
            self.assertEqual(self.view()['fuel_rate_source'], 'SESSION')
        self.live.pit_knowledge.learn(self.live.identity, fuel_rate_lps=5.)
        self.assertEqual(self.view()['fuel_rate_source'], 'HISTORY')

    def test_no_guess_over_conflicting_or_rejected_records(self):
        for car, rate in (('1', 1.), ('2', 5.)):
            self.live.pit_knowledge.learn(dict(self.live.identity, car_id=car), fuel_rate_lps=rate)
        self.assertEqual(self.view()['finish_pit_loss_source'], 'TRANSIT_ONLY')

    def test_no_guess_over_saved_transit_or_unread_history(self):
        knowledge = self.live.pit_knowledge
        knowledge._protect_file = True
        self.assertEqual(self.view()['finish_pit_loss_source'], 'TRANSIT_ONLY')
        knowledge._protect_file = False
        knowledge.learn(self.live.identity, transit_loss_s=29.)
        self.assertEqual(self.view(lane=None)['finish_pit_loss_source'], 'TRANSIT_ONLY')

    def test_pass_through_is_not_a_measured_fill(self):
        self.assertEqual(self.view(stops=1)['finish_pit_loss_source'], 'GT3_ESTIMATE')
        self.live.pit_stop.last_fill = dict(gain_l=10.)
        self.assertNotEqual(self.view(stops=1)['finish_pit_loss_source'], 'GT3_ESTIMATE')

    def test_live_identity_and_recording_agree_and_do_not_cross_games(self):
        for key, path in (('132', 'bmwm4gt3'), ('188', 'mclaren720sgt3'), ('220', 'lamborghinitemerariogt3')):
            self.live.identity.update(car_id=key, car_path=path)
            self.assertEqual(self.view()['fuel_recommended_l'], 32)
        self.live.identity.update(game='lmu')
        self.assertNotEqual(self.view()['finish_pit_loss_source'], 'GT3_ESTIMATE')

    def test_clock_and_reserve_sweep_against_the_same_known_fast_pump(self):
        for reserve in (0., .3, .8, 1.5):
            for phase in (.28, .30, .35, .414, .42, .425, .43, .45, .55):
                with self.subTest(reserve=reserve, phase=phase):
                    first = self.view(phase, reserve=reserve)
                    with patch.object(self.live.pit_stop, 'fuel_rate', return_value=2.75):
                        measured = self.view(phase, reserve=reserve)
                    for k in ('fuel_recommended_l', 'finish_crossing_lap', 'fuel_reserve_l',
                              'fuel_finish_shortfall_l', 'finish_service_boundary', 'finish_service_delta_s'):
                        self.assertEqual(first.get(k), measured.get(k), k)

    def test_limits_and_missing_evidence(self):
        for kw in (dict(duration=1800.), dict(duration=3600.), dict(total=23), dict(flags=31),
                   dict(flags=None), dict(tank=20.), dict(observed=False), dict(count=2), dict(fuel=41.),
                   dict(is_replay=True), dict(on_pit_road=True), dict(tow_time_s=3.),
                   dict(session_flags=0x8), dict(session_time=1204.)):
            with self.subTest(kw=kw):
                self.assertNotEqual(self.view(**kw)['finish_pit_loss_source'], 'GT3_ESTIMATE')
        for track in ['0', '000', 'unknown', '-1']:
            self.live.identity.update(track_id=track)
            self.assertNotEqual(self.view()['finish_pit_loss_source'], 'GT3_ESTIMATE')
        self.live.identity.update(track_id='99', car_path='another-car')
        self.assertNotEqual(self.view()['finish_pit_loss_source'], 'GT3_ESTIMATE')
        self.live.identity.update(car_id='991', car_path='')
        self.assertNotEqual(self.view()['finish_pit_loss_source'], 'GT3_ESTIMATE')
