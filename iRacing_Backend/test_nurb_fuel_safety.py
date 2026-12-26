"""Timed Nürburgring finishes with synthetic scoring and no learned route."""
from collections import deque
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from nurb_finish import Contender, Crossings, _finish
from race_engineer import fuel_advice, fuel_answer_current, fuel_answer_guard

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from scripts.drive_audit.telemetry import strategist


class NurbFuelSafetyTests(unittest.TestCase):
    def quote(self, *, left=65., fuel=1.28, pct=.90, pace=480., transit=25., rate=.832,
              manual=None, leader_eta=None, flags=0, state=4, track='262', changes=None,
              race_changes=None, setup=None, challenger=None):
        # Three prior stops establish a lane loss, but tell us nothing about
        # how much of this stop happens before the first timing line.
        knowledge = {'tracks': {f'{track}|': dict(transit_loss_s_samples=[transit] * 3)}} if transit else {}
        live = strategist('sim', dict(track_id=track, car_id='sim'), knowledge, .5)
        me = dict(idx=1, position=1 if leader_eta is None else 2, class_position=1, class_id=1,
                  distance_pct=pct, lap_completed=28, last_lap_s=pace, on_pit_road=False, track_surface=3)
        cars = [me]
        if leader_eta is not None:
            cars.append(dict(me, idx=2, position=1, class_id=2, lap_completed=31,
                             distance_pct=1 - leader_eta / 450., last_lap_s=450.))
        if challenger:
            cars.append(dict(me, idx=3, position=3, class_id=2, **challenger))
        now = 14400. - left
        race = dict(game='iracing', session_type='Race', session_duration_s=14400., player_idx=1,
                    cars=cars, state=state, flags=flags, time_remaining_s=left,
                    track_length_m=24154., tank_capacity_l=98.)
        race.update(race_changes or {})
        wall = live.pit_wall
        wall.ingest(race, 'sim', now)
        for car in cars:
            wall.paces[car['idx']] = deque([car['last_lap_s']] * 5)
            wall.stints[car['idx']].update(since=23, stops=3, observed_from_start=True)
        live.pit_stop.rates.extend([rate] * 3)
        live.fuel_history.extend([13.] * 5)
        sample = dict(me, game='iracing', run_id='sim', session_state=state, session_flags=flags,
                      session_time=now, session_time_remaining_s=left, lap_number=29, on_track=True,
                      is_replay=False, fuel_l=fuel, pit_sv_flags=16)
        sample.update(changes or {})
        if setup:
            setup(live, sample)
        view = live._pit_view(sample, 13., 5, reserve_laps=.5, pit_loss_s=manual)
        self.assertFalse(live._briefed.get('pit_facts_failed'))
        self.assertFalse(live._briefed.get('nurb_finish_failed'))
        return view

    def assert_order(self, view, litres, remaining):
        self.assertEqual((view['finish_crossing_lap'], view['fuel_recommended_l']), (30, litres))
        self.assertEqual(view['finish_total_laps'], 30)
        self.assertEqual(view['remaining_laps'], remaining)
        self.assertEqual(view['fuel_quantity_status'], 'CURRENT')
        self.assertFalse(view['finish_provisional'])

    def test_auto_service_after_line_cannot_remove_a_lap(self):
        # 48 s to the line with 65 s left. ceil((1.1 + .5) * 13 - 1.28) = 20.
        view = self.quote()
        self.assertGreater(view['pit_loss_auto_s'], 0)
        self.assert_order(view, 20, 1.1)

    def test_class_leader_crosses_before_overall_leader(self):
        view = self.quote(left=55., fuel=1.15, leader_eta=70.)
        self.assertEqual(view['finish_leader_idx'], 2)
        self.assert_order(view, 20, 1.1)

    def test_manual_loss_is_not_all_before_the_line(self):
        view = self.quote(pct=.95, pace=500., fuel=2., transit=35., rate=1., manual=60.)
        self.assert_order(view, 19, 1.05)

    def test_forecast_is_separate_from_protected_distance(self):
        view = self.quote()
        self.assertIn(view.get('finish_forecast_lap'), (29, 30))
        self.assertEqual(view['finish_protected_lap'], 30)
        self.assertEqual(view['finish_crossing_lap'], view['finish_protected_lap'])

    def test_existing_long_orders_survive(self):
        self.assert_order(self.quote(fuel=1.31), 20, 1.1)
        self.assert_order(self.quote(transit=None), 20, 1.1)
        self.assert_order(self.quote(left=72., pct=.95, pace=500., fuel=.60, transit=35., rate=1.), 20, 1.05)

    def test_close_leader_cannot_erase_existing_extension_protection(self):
        # A two-second gap can reverse. A promoted order must retain the
        # same reserve as the old longer alternative.
        view = self.quote(left=0., leader_eta=46., fuel=2.72)
        self.assertEqual(view['fuel_quantity_status'], 'CURRENT')
        if view['finish_crossing_lap'] == 29:
            self.assertTrue(view['finish_may_extend'])
            self.assertGreaterEqual(view['fuel_recommended_longer_l'], 19)
        else:
            self.assert_order(view, 19, 1.1)

    def test_white_flag_at_zero_still_waits_for_overall_leader(self):
        for manual in (None, 60.):
            with self.subTest(manual=manual):
                view = self.quote(left=0., flags=2, leader_eta=300., pct=.992, pace=500.,
                                  fuel=2., transit=35., rate=1., manual=manual)
                self.assertEqual(view['finish_leader_idx'], 2)
                self.assert_order(view, 18, 1.01)

    def test_checkered_state_closes_the_order(self):
        view = self.quote(left=300., state=5, leader_eta=2., pct=.992, pace=500.,
                          fuel=2., transit=35., rate=1., manual=60.)
        self.assertEqual(view['finish_crossing_lap'], 29)
        self.assertEqual(view['fuel_quantity_status'], 'CLOSED')
        self.assertIsNone(view['fuel_recommended_l'])
        self.assertFalse(view['finish_may_extend'])

    def test_only_timed_nurburgring_with_current_scoring(self):
        for kw in (dict(track='268'), dict(track=''), dict(race_changes=dict(total_laps=30)),
                   dict(changes=dict(is_replay=True)), dict(changes=dict(on_pit_road=True)),
                   dict(changes=dict(tow_time_s=9)), dict(changes=dict(session_time=14400.)),
                   dict(changes=dict(session_time_remaining_s=3.)), dict(state=5)):
            with self.subTest(kw=kw):
                self.assertNotIn('finish_protected_lap', self.quote(**kw))
        self.assertEqual(self.quote(track='268')['fuel_recommended_l'], 7)

    def test_reprice_both_sides_and_keep_one_order_when_the_answer_cycles(self):
        # 20 L puts the second crossing at 578.5 s, 33 L at 594.2 s.
        short = self.quote(left=584, changes=dict(pit_sv_fuel=20))
        long = self.quote(left=584, changes=dict(pit_sv_fuel=33))
        self.assertEqual((short['finish_configured_lap'], long['finish_configured_lap']), (31, 30))
        for v in (short, long):
            self.assertTrue(v['finish_order_reversal'])
            self.assertEqual((v['finish_forecast_lap'], v['finish_protected_lap']), (30, 31))
            self.assertEqual(v['fuel_recommended_l'], 33)
            self.assertEqual(v['pit_loss_auto_s'], 66.2)
            self.assertIn('33.0리터', fuel_advice(v))
        self.assertFalse(self.quote(left=620)['finish_order_reversal'])

    def test_faster_challenger_passes_scored_p1(self):
        # P1 is 0.2 laps from the line and loses the race at expiration.
        # P3 starts behind P1, runs a faster lap and crosses just before zero.
        v = self.quote(left=85, leader_eta=90, challenger=dict(
            lap_completed=31, distance_pct=.79, last_lap_s=390.))
        self.assertEqual(v['finish_forecast_leader_idx'], 3)

    def test_pricing_a_configured_fill_can_only_protect_more(self):
        short = self.quote(left=560., changes={'pit_sv_fuel': 1})
        regular = self.quote(left=560.)
        self.assertEqual(regular['fuel_recommended_l'], 20)
        self.assertEqual((short['finish_forecast_lap'], short['finish_configured_lap']), (30, 31))
        self.assertEqual((short['finish_protected_lap'], short['fuel_recommended_l']), (31, 33))
        self.assertTrue(short['finish_order_reversal'])
        self.assertEqual(self.quote(left=560., changes={'pit_sv_fuel': 98})['fuel_recommended_l'], 20)

    def test_late_challenger_cannot_hold_up_an_earlier_winner(self):
        own = Crossings(28, 80, 500)
        early = Crossings(31, 75, 450)
        late = Crossings(31, 90, 450)
        rivals = [Contender(2, early, early, early), Contender(3, late, late, late)]
        for order in (rivals, rivals[::-1]):
            self.assertEqual(_finish(own, order, 70, own), (29, 29, 2))

    def test_rival_can_refuel_after_crossing_just_before_zero(self):
        # P1 on lap 32 crosses in four seconds, takes a minute to service,
        # and finishes in 544 seconds. We can cross for lap 30 first.
        def pending(live, sample):
            live.pit_wall.paces[2] = deque([480.] * 5)
            live.pit_wall.stints[2]['stops'] = 0

        for manual in (None, 45.):
            v = self.quote(left=10., fuel=2.5, leader_eta=3.75, pct=.97,
                           manual=manual, setup=pending)
            self.assertEqual((v['finish_protected_lap'], v['fuel_recommended_l']), (31, 31))

    def test_an_uncertain_extra_lap_cannot_send_a_no_stop_driver_into_the_pits(self):
        for args, risk, longer in ((dict(left=40., fuel=12.), 'SHORT', 9),
                                   (dict(left=0., fuel=8., leader_eta=40.), 'SHORT', 13),
                                   (dict(left=40., fuel=16.), 'RESERVE', 5)):
            with self.subTest(**args):
                v = self.quote(**args)
                self.assertEqual((v['fuel_recommended_l'], v['stops_needed']), (0, 0))
                self.assertIsNone(v['fuel_call'])
                self.assertTrue(v['finish_may_extend'])
                self.assertEqual(v['fuel_extension_risk'], risk)
                self.assertEqual(v['fuel_recommended_longer_l'], longer)

    def test_a_clock_gap_must_not_restore_the_short_quantity(self):
        for left in (64.4, None):
            v = self.quote(changes=dict(session_time_remaining_s=left))
            self.assertEqual(v['fuel_quantity_status'], 'RECHECK')
            self.assertIsNone(v['fuel_recommended_l'])
            self.assertIsNone(v['fuel_call'])
        self.assert_order(self.quote(), 20, 1.1)

    def test_partial_service_and_rival_prices_keep_their_own_explanation(self):
        v = self.quote(changes={'pit_sv_flags': 31})
        self.assertEqual(v['finish_pit_loss_source'], 'SHORTEST_STOP')
        self.assertEqual(v['finish_own_stop_s'], v['pit_loss_range_s'][0])
        self.assertIn('타이어 작업 순서', fuel_advice(v))
        v = self.quote(setup=lambda live, sample: live.pit_stop.rates.clear())
        self.assertEqual((v['finish_own_stop_s'], v['finish_pit_loss_source']), (25, 'TRANSIT_ONLY'))
        self.assertIsNone(v['pit_loss_auto_s'])
        self.assertIn('통과 손실 25.0초', fuel_advice(v))

        def unserved(live, sample):
            for stint in live.pit_wall.stints.values():
                stint['stops'] = 0

        v = self.quote(left=55., fuel=1.15, leader_eta=10., setup=unserved)
        self.assertEqual(v['finish_pit_loss_source'], 'LEADER_FUEL')
        self.assertEqual((v['finish_leader_stop_s'], v['finish_own_stop_s']), (50.5, 66.2))
        self.assertIn('선두가 급유만', fuel_advice(v))

    def test_unconfirmed_order_does_not_silence_the_low_fuel_box_call(self):
        for surface, left in ((0, 65.), (3, 64.4)):
            with self.subTest(surface=surface, remaining=left):
                def setup(live, sample):
                    self.live, self.sample = live, sample
                    live.pit_wall.race['cars'][1]['track_surface'] = surface

                v = self.quote(leader_eta=70., changes=dict(session_time_remaining_s=left), setup=setup)
                self.assertEqual((v['fuel_quantity_status'], v['fuel_recommended_l']), ('RECHECK', None))
                self.assertEqual(v['fuel_call'], 'BOX')
                calls = self.live.pit_wall.candidates(v, self.sample, dict(prepared_fuel=False))
                self.assertTrue(any(c['key'] == 'fuel_critical' and c['priority'] == 3 for c in calls))
                self.assertFalse(any('리터' in c['text'] for c in calls))

    def test_an_unconfirmed_short_finish_cannot_replace_a_box_call_with_saving(self):
        def off_track(live, sample):
            self.live, self.sample = live, sample
            live.pit_wall.race['cars'][1]['track_surface'] = 0

        v = self.quote(left=0., leader_eta=35., fuel=1.18, setup=off_track)
        self.assertEqual(v['fuel_quantity_status'], 'RECHECK')
        for field in ('fuel_call_save_pct', 'fuel_save_pct', 'fuel_goal_save_pct', 'fuel_save_target_l_per_lap'):
            self.assertIsNone(v[field])
        calls = self.live.pit_wall.candidates(v, self.sample, dict(prepared_fuel=False))
        self.assertTrue(any(c['key'] == 'fuel_critical' and c['priority'] == 3 for c in calls))
        self.assertFalse(any(c.get('finish_save_pct') for c in calls))

    def test_expired_clock_matches_zero_while_racing(self):
        negative = self.quote(left=-1., leader_eta=70.)
        zero = self.quote(left=0., leader_eta=70.)
        for field in ('finish_forecast_lap', 'finish_protected_lap', 'fuel_recommended_l'):
            self.assertEqual(negative[field], zero[field])

    def test_clocks_include_loss_once_and_consider_both_sides_of_zero(self):
        clock = Crossings(28, 28, 500, 57)
        self.assertEqual([clock.at(lap) for lap in (29, 30, 31)], [28, 585, 1085])
        self.assertEqual([clock.after(t) for t in (27.99, 28, 584, 585)], [29, 30, 30, 31])
        own = Crossings(28, 80, 500)
        leader = Contender(2, Crossings(31, 76, 450), Crossings(31, 66, 450), Crossings(31, 96, 450))
        self.assertEqual(_finish(own, [leader], 70, own), (29, 30, 2))

    def test_measured_road_and_pit_clocks_do_not_share_the_stall(self):
        from test_nurb_route import approach, stop

        def teach(live, sample):
            frames = list(approach(2, True, .12))
            for frame in (*approach(), *frames, *stop(frames[-1])):
                live._track_fuel(dict(frame, lap_number=frame['lap_completed']+1))

        v = self.quote(left=33., fuel=1., pct=.94, setup=teach, changes=dict(track_wetness=1))
        self.assertEqual((v['finish_road_to_line_s'], v['finish_pit_to_line_s']), (30., 36.))
        self.assertEqual(v['finish_route_samples'], 1)
        self.assertEqual((v['finish_forecast_lap'], v['finish_protected_lap']), (29, 30))
        self.assertGreaterEqual(v['fuel_recommended_l'], 20)
        v = self.quote(left=33., fuel=1., pct=.94, setup=teach, changes=dict(track_wetness=2))
        self.assertEqual(v['finish_route_samples'], 0)
        self.assertIsNone(v['finish_pit_to_line_s'])

    def test_route_history_stays_in_the_same_race_and_tank(self):
        from test_nurb_route import approach
        sample = next(approach())
        for track in ('268', 262):
            live = strategist('sim', dict(track_id=track, car_id='sim'), {}, .5)
            for reset in (live.pit_wall.change_tank, live.pit_wall.reset):
                live._track_fuel(sample)
                self.assertEqual(live.pit_wall.nurb_route is not None, track == 262)
                reset()
                self.assertIsNone(live.pit_wall.nurb_route)

    def test_box_order_and_stale_voice_are_tied_to_the_protected_endpoint(self):
        v = self.quote()
        self.assertEqual(v['fuel_call'], 'BOX')
        self.assertAlmostEqual(v['fuel_finish_shortfall_l'], 13.02)
        self.assertAlmostEqual(v['fuel_reserve_l'], 6.5)
        self.assertIn('20.0리터', fuel_advice(v))
        sample = dict(session_state=4, on_track=True, is_replay=False, run_id='sim',
                      track_surface=3, on_pit_road=False, session_time=14335., lap_number=29,
                      fuel_l=1.28, fuel_revision=v['fuel_revision'])
        context = dict(connected=True, snapshot=sample, pit_wall=v)
        guard = fuel_answer_guard(context)
        self.assertEqual((guard['litres'], guard['endpoint']), (20, 30))
        self.assertTrue(fuel_answer_current(guard, context))
        self.assertFalse(fuel_answer_current(dict(guard, litres=7, endpoint=29), context))


if __name__ == '__main__':
    unittest.main()
