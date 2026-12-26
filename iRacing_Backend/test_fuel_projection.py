"""Live finish and refuelling regression tests. All samples are synthetic."""
from collections import deque
import math
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from race_engineer import RaceEngineer, fuel_advice
from live_telemetry import LiveTelemetry
from live_pit import PitKnowledge, PitLossWatch
from field_timing import FieldTiming, RivalVisit
from fuel_projection import FuelProfile


def scoring(t, *cars, **extra):
    return dict(dict(game='iracing', session_type='Race', player_idx=0, state=4, flags=0,
                     total_laps=None, session_duration_s=1800., sample_time=t,
                     time_remaining_s=1800.-t, track_length_m=5000., tank_capacity_l=60.,
                     cars=list(cars)), **extra)


def vehicle(idx, progress, pace=100., **extra):
    lap = math.floor(progress)
    pct = progress - lap
    return dict(dict(idx=idx, class_id=12, class_position=idx+1, position=idx+1,
                     track_surface=3, lap_completed=lap, distance_pct=pct,
                     is_pace_car=False, on_pit_road=False, est_time_s=pct*pace,
                     class_est_lap_s=pace, last_lap_s=pace+lap % 2 * .002 if lap else -1.), **extra)


def sample(t, progress, **extra):
    lap = math.floor(progress)
    pct = progress-lap
    return dict(dict(game='iracing', run_id='a', session_time=t, session_state=4, session_flags=0,
                     session_time_remaining_s=1800.-t, lap_completed=lap, lap_number=lap+1,
                     distance_pct=pct, on_pit_road=False, on_track=True, is_replay=False,
                     track_surface=3, incidents=0, speed_mps=50., brake=0., steering_rad=0.,
                     fuel_l=4., fuel_consumption_samples=[3., 3., 3.]), **extra)


class TimedPitServiceTests(unittest.TestCase):
    def test_marginal_shortage_never_claims_the_driver_can_finish_or_must_box(self):
        from local_question_answers import _groups
        from race_engineer import fuel_answer_guard, fuel_answer_current
        w = self.wall
        w.ingest(scoring(600.,vehicle(0,5.6),time_remaining_s=1100.),'a',600.)
        w.paces[0] = deque([100.]*4)
        w.stints[0] = dict(since=0,stops=0,observed_from_start=True)
        for gap in (-.01, 0., .00002, .004, .01, .05, .10, .11):
            with self.subTest(shortage=gap):
                s = sample(600.,5.6,fuel_l=34.2-gap,pit_sv_flags=16,pit_sv_fuel=0.,
                           session_time_remaining_s=1100.,fuel_revision=w.fuel_revision)
                v = self.live._pit_view(s,3.,4,reserve_laps=.3)
                self.assertEqual(v['fuel_recommended_l'], 2 if gap > .1 else 1)
                self.assertEqual(v['fuel_finish_shortfall_l']>0, gap>0)
                self.assertEqual(v['fuel_goal_save_pct']>0, gap>0)
                ctx = dict(connected=True,game='iracing',pit_wall=v,snapshot=s)
                if gap == 0:
                    guard = fuel_answer_guard(ctx,'advice')
                    self.assertTrue(fuel_answer_current(guard,ctx))
                if gap <= 0:
                    self.assertIn('완주 연료는 예상',fuel_advice(v))
                    continue
                self.assertFalse(fuel_answer_current(guard,ctx))
                self.assertEqual(v['fuel_evidence']['verdict'],'SHORT')
                answer = fuel_advice(v)
                self.assertIn('부족',answer)
                self.assertNotIn('완주 연료는 예상',answer)
                self.assertNotIn('약 0퍼센트',answer)
                self.assertNotIn('0.0리터가 부족',answer)
                reports = w.candidates(v,s,dict(snapshot=s,prepared_fuel=True))
                keys = {r['key'] for r in reports}
                self.assertNotIn('fuel_reserve',keys)
                self.assertNotIn('fuel_critical',keys)
                words = [line for _,items in _groups('fuel_finish',ctx,'default','default') for _,line in items]
                self.assertEqual(sum(t.count('리터') for t in words),1)
                self.assertIn(f"{v['fuel_recommended_l']}리터",words[-1])
                if gap <= .1:
                    call = next(r for r in reports if r['key']=='fuel_short')
                    self.assertIn('부족 가능',call['spoken_text'])

    def test_a_drop_across_zero_expires_an_answer_with_equal_litres_and_verdict(self):
        from race_engineer import fuel_answer_guard, fuel_answer_current
        s = sample(600.,5.6,fuel_l=34.201,pit_sv_flags=16,pit_sv_fuel=0.)
        v = dict(active=True,fuel_quantity_status='CURRENT',fuel_recommended_l=1,
                 fuel_finish_shortfall_l=0.,fuel_evidence={'verdict':'UNKNOWN'})
        before = dict(connected=True,pit_wall=v,snapshot=s)
        after = dict(before,pit_wall=dict(v,fuel_finish_shortfall_l=.001),snapshot=dict(s,fuel_l=34.199))
        for purpose in ('add','advice','saving'):
            guard=fuel_answer_guard(before,purpose)
            self.assertTrue(fuel_answer_current(guard,before))
            self.assertFalse(fuel_answer_current(guard,after))

    def test_a_same_litre_reply_expires_if_the_flag_or_its_consequence_changed(self):
        from race_engineer import fuel_answer_current, fuel_answer_guard
        s = sample(600., 5.4, fuel_l=37., pit_sv_flags=16, pit_sv_fuel=0.)
        v = dict(active=True, fuel_quantity_status='CURRENT', fuel_recommended_l=0,
                 finish_may_extend=True, fuel_extension_risk='RESERVE', finish_crossing_lap=17)
        source = dict(connected=True, snapshot=s, pit_wall=v)
        for purpose in ('add', 'advice', 'saving'):
            guard = fuel_answer_guard(source, purpose)
            self.assertTrue(fuel_answer_current(guard, source))
            for change in (dict(fuel_extension_risk='SHORT'), dict(finish_may_extend=False),
                           dict(finish_may_shorten=True), dict(fuel_no_stop_longer=True)):
                self.assertFalse(fuel_answer_current(guard, dict(source, pit_wall=dict(v, **change))))

    def setUp(self):
        self.live = LiveTelemetry()
        self.live.identity = dict(game='iracing', car_id='188', track_id='596', track_config='Full')
        self.live.run_id = 'a'
        self.wall = self.live.pit_wall
        self.knowledge = self.live.pit_knowledge
        self.live.fuel_history.extend([3.]*4)
        self.knowledge.learn(self.live.identity, transit_loss_s=29.)

    def measured(self, rates=(2.5, 2.49, 2.51), car='188'):
        for i, rate in enumerate(rates):
            self.knowledge.learn(dict(self.live.identity, car_id=car, track_id=str(i+1)),
                                 fuel_rate_lps=rate, wear_pct_per_lap=1., transit_loss_s=70.)

    def test_hud_recalls_no_box_card_after_passing_the_measured_entry(self):
        from overlay_cards import SessionCards
        from test_overlay_cards import sample as hud_sample
        live = LiveTelemetry(clock=lambda: 100.)
        self.addCleanup(live.stop)
        identity = dict(self.live.identity)
        cards = [SessionCards(footer=b) for b in (True, False)]
        for tick in range(81):
            at = 380. + tick/5
            x = at / 100
            race = scoring(at, vehicle(0, x), total_laps=12)
            live.ingest(identity, hud_sample(at, session_type='Race', lap_number=4,
                        lap_completed=3, distance_pct=x-3, fuel_l=2.9, pit_sv_flags=16, pit_sv_fuel=1.), race)
            live.pit_wall.field_timing.entry = .93
            if tick not in (64, 65, 66, 80):
                continue
            live.fuel_history.clear()
            live.fuel_history.extend([3.] * 4)
            state = live.overlay_state()
            state['card_window'] = dict(at=at, lap=4, clear_s=12.)
            self.assertEqual(live._pit_view(live.samples[-1], 3., 4)['pit_entry_passed'], tick >= 65)
            for card in cards:
                notice = card.select(state)
                if tick == 64:
                    self.assertEqual(notice['kind'], 'fuel')
                else:
                    self.assertIsNone(notice)
            self.assertEqual(state['session_race'].get('pit_entry_passed', False), tick >= 65)

    def result(self, pct=.35, *, manual=None, flags=0, fixed=None, from_start=True, traces=()):
        race = scoring(600., vehicle(0, 5+pct), total_laps=fixed)
        self.wall.ingest(race, 'a', 600.)
        self.wall.paces[0] = deque([100.]*3)
        self.wall.stints[0] = dict(since=0, observed_from_start=from_start, stops=0)
        self.wall.fuel_profile.laps.extend(traces)
        self.s = sample(600., 5+pct, pit_sv_flags=flags, pit_sv_fuel=0.)
        return self.live._pit_view(self.s, 3., 4, reserve_laps=.3, pit_loss_s=manual)

    def test_late_convergence_is_not_a_service_cycle_or_a_veto_on_corrections(self):
        # A long pit can cost more than a lap. 18 -> 16 -> 17 -> 17.
        self.live.identity.update(track_id='8191')
        self.knowledge.learn(self.live.identity, transit_loss_s=112., fuel_rate_lps=2.)
        self.live.pit_rule = 'SEQUENTIAL'
        self.wall.FLAG_HOLD_S = self.wall.FLAG_LATE_S = 0.
        v = self.result(.538, flags=15)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (17, 32))
        self.assertEqual(v['finish_leader_stop_s'], 153.4)
        self.assertEqual(v['pit_loss_s'], 153.4)
        self.assertFalse(v.get('finish_service_boundary'))
        v = dict(v, pit_entry_in_s=25., finish_provisional=False)
        w = self.wall
        w.reported['pit_fuel_plan'] = dict(heard=True, token='35', fuel_plan_stop=(v['own_stops'], w.fuel_plan_stop),
                                            fuel_plan_full=False)
        for at in range(597, 601):
            w.observe_fuel_plan(v, dict(self.s, session_time=at))
        self.assertTrue(w._final_fuel_update(v, self.s, 32, v['fuel_laps'] - (1 - .538)))

    def test_exact_zero_is_not_the_crossing_after_zero(self):
        # At 32L the sequential stop costs exactly 41.4 seconds. One ulp
        # below 12.0 used to change the order on this particular fraction.
        self.live.identity.update(track_id='8192')
        self.knowledge.learn(self.live.identity, transit_loss_s=8., fuel_rate_lps=4.)
        self.live.pit_rule = 'SEQUENTIAL'
        self.wall.FLAG_HOLD_S = self.wall.FLAG_LATE_S = 0.  # the bare clock, without the seconds a leader can wait for
        for pct, lap, fuel in ((.41399999, 17, 32), (.414, 18, 35), (.41400001, 18, 35)):
            for manual in (None, 41.4):
                with self.subTest(pct=pct, manual=manual):
                    v = self.result(pct, flags=15, manual=manual)
                    self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (lap, fuel))
                    self.assertEqual(bool(v.get('finish_service_boundary')), manual is None and lap == 18)

    def _near_range(self, fuel, *, flags=16, manual=None, mode='finish', pct=.05):
        self.result(pct, flags=flags)
        return self.live._pit_view(dict(self.s, fuel_l=fuel), 3., 4, reserve_laps=.3,
                                   pit_loss_s=manual, fuel_save_mode=mode)

    def test_a_hypothetical_stop_cannot_remove_the_need_for_that_stop(self):
        # 12.95 laps without a stop need 38.85L. The shorter distance is
        # possible only if we actually enter the pits. There is no free time.
        for rate, flags, rule, manual in ((None, 16, None, None), (None, 16, None, 42.),
                                           (2.5, 31, None, None), (2.5, 31, 'CONCURRENT', None),
                                           (2.5, 31, 'SEQUENTIAL', None), (2.5, 16, None, None)):
            with self.subTest(rate=rate, flags=flags, rule=rule, manual=manual):
                if rate:
                    self.knowledge.learn(self.live.identity, fuel_rate_lps=rate)
                self.live.pit_rule = rule
                v = self._near_range(37., flags=flags, manual=manual)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (18, 3))
                self.assertEqual(v['fuel_finish_shortfall_l'], 1.85)
                self.assertEqual(v['fuel_target_l_per_lap'], 2.857)
                self.assertIsNone(v['finish_leader_stop_s'])
                self.assertNotIn('급유가 필요하지 않습니다', fuel_advice(v))
                self.assertIn('추가 3.0리터', fuel_advice(v))
                if manual:
                    self.assertEqual((v['pit_loss_s'], v['pit_loss_source']), (manual, 'INPUT'))
                full = self._near_range(40., flags=flags, manual=manual)
                self.assertEqual((full['fuel_finish_shortfall_l'], full['fuel_recommended_l']), (0., 0))
                self.assertFalse(full.get('finish_service_boundary'))

    def test_saving_without_a_stop_uses_the_uninterrupted_distance(self):
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        for fuel, fill, feasible in ((34.5, 3, False), (35., 2, True), (36., 1, True)):
            for mode in ('finish', 'reserve', 'off'):
                with self.subTest(fuel=fuel, mode=mode):
                    v = self._near_range(fuel, mode=mode)
                    # Calculate the order for the actual stop. Don't inflate it
                    # to the distance covered by a driver skipping that stop.
                    self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (17, fill))
                    self.assertEqual(v['fuel_finish_shortfall_l'], round(38.85 - fuel, 2))
                    self.assertEqual(v['fuel_target_l_per_lap'], round(fuel/12.95, 3))
                    self.assertEqual(v['fuel_save_feasible'], feasible)
                    dist = 13.25 if mode == 'reserve' else 12.95
                    self.assertEqual(v['fuel_goal_distance_laps'], dist)
                    goal = round(fuel/dist, 3) if mode != 'off' and fuel/dist >= 2.7 else None
                    self.assertEqual(v['fuel_save_target_l_per_lap'], goal)
                    self.assertTrue(v.get('fuel_no_stop_longer'))
                    self.assertNotIn('완주 연료는 예상됩니다', fuel_advice(v))
        same = self._near_range(35., pct=.70)
        self.assertFalse(same.get('fuel_no_stop_longer'))
        self.assertEqual(same['fuel_target_l_per_lap'], round(35./12.30, 3))

    def test_a_rivals_inferred_stop_cannot_make_our_own_fuel_shortage_vanish(self):
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.60, position=2, class_position=2),
                         vehicle(1, 6.05, 80., position=1, class_position=1)), 'a', 600.)
        for i, speed in enumerate((100., 80.)):
            w.paces[i] = deque([speed]*3)
            w.stints[i] = dict(since=0, observed_from_start=True, stops=0)
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        for manual in (None, 42.):
            for fuel, lap, order in ((38.21, 19, 3), (37.15, 18, 1)):
                s = sample(600., 5.60, fuel_l=fuel, pit_sv_flags=16, pit_sv_fuel=0.)
                v = self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=manual)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (lap, order))
                self.assertEqual(v['fuel_finish_shortfall_l'], round(40.2-fuel, 2))
                self.assertEqual(v['fuel_goal_distance_laps'], 13.4)

    def test_zero_order_keeps_the_rivals_crossing_uncertainty_without_an_own_stop(self):
        from race_engineer import measured_answer
        from race_plan import fuel_plan
        for own, lead, left, pace, other, fuel, transit, stops in (
                (15.453, 15.829, 1136.2, 101.2, 95.11, 35.59, 45., 0),
                (11.418, 11.542, 1271., 125.16, 122.33, 34.65, 45., 0),
                (11.17, 11.504, 681.87, 100., 97.34, 26.2, 44., 1),
                (17.373, 17.642, 506.7, 125.67, 119.15, 15.61, 53.6, 1),
                (17.373, 17.642, 516.7, 125.67, 119.15, 15.61, 53.6, 1)):
            with self.subTest(own=own):
                self.live.identity['track_id'] = str(own)
                self.knowledge.learn(self.live.identity, transit_loss_s=transit, fuel_rate_lps=2.5)
                at = own * pace
                w = self.wall
                w.ingest(scoring(at, vehicle(0, own, pace, position=2, class_position=2),
                                 vehicle(1, lead, other, position=1, class_position=1),
                                 time_remaining_s=left, session_duration_s=at+left), 'a', at)
                for i, speed in enumerate((pace, other)):
                    w.paces[i] = deque([speed]*3)
                    w.stints[i] = dict(since=0, observed_from_start=True, stops=0 if i else stops)
                s = sample(at, own, class_position=2, fuel_l=fuel, pit_sv_flags=16, pit_sv_fuel=0.,
                           session_time_remaining_s=left)
                v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
                self.assertEqual(v['fuel_recommended_l'], 0)
                for key in ('pit_loss_s', 'pit_loss_auto_s', 'pit_loss_source', 'rejoin_class_position_estimate'):
                    self.assertIsNone(v[key])
                self.assertTrue(v['finish_may_extend'])
                self.assertGreater(v['fuel_recommended_longer_l'], 0)
                self.assertFalse(fuel_plan(dict(v, fuel_l=fuel), [], 0).get('secured'))
                # Even measured saving routes cannot earn time on a zero-litre order.
                self.assertEqual(fuel_plan(dict(v, fuel_l=fuel), [(.05, .3, ('A',))], 0), {})
                self.assertEqual(v['fuel_extension_risk'], 'SHORT')
                for words in (measured_answer('strategy', '급유 몇 리터 넣어?', v), fuel_advice(v)):
                    self.assertEqual(words.count('한 랩'), 1)
                    self.assertNotIn('3리터를 권장', words)
                    self.assertIn('부족할 수', words)
                # An extra lap would consume the reserve, but would not
                # run the tank dry. The comparison precedes litre rounding.
                if fuel == 34.65:
                    enough = self.live._pit_view(dict(s, fuel_l=35.2), 3., 4, reserve_laps=.3)
                    self.assertEqual(enough['fuel_recommended_longer_l'], 1)
                    self.assertEqual(enough['fuel_extension_risk'], 'RESERVE')
                    self.assertIn('안전 여유가 줄', fuel_advice(enough))
                    self.assertNotIn('부족할 수', fuel_advice(enough))
                w.stints[1]['stops'] = 1
                settled = self.live._pit_view(s, 3., 4, reserve_laps=.3)
                # The second timing of the same car leaves only 2.6 s at
                # zero. The ordinary pace uncertainty applies even after service.
                self.assertEqual(settled['finish_may_extend'], left == 516.7)
                self.assertEqual(bool(fuel_plan(dict(settled, fuel_l=fuel), [], 0).get('secured')),
                                 left != 516.7)

    def _leader_visit(self, ahead=.50, stops=0, game='iracing', seen=True, loss=40., rival=None, held=0.):
        """The leader drives into its box, stands and leaves while we drive on. One view a second.

        It reaches line 21 with 25 s to spare without its stop, and misses the clock by 15 s with it."""
        left = (11.25 - ahead) * 100.
        w, out = RaceEngineer(), []
        real = loss + held                                               # what it does cost, against what we expect
        enter, leave = 1005., 1005. + real + 12.
        for t in range(1000, int(leave) + 11):
            into = min(max(t - enter, 0.), real + 12.)                   # the lane's 12 s of road take 12 s + the loss
            road = min(into, 6.) + max(0., into - real - 6.)
            lead = 10. + ahead + (t - 1000. - into + road) / 100.
            lane = enter <= t < leave
            boxed = lane and 6. < into < real + 6.
            own = 10. + (t - 1000.) / 100.
            w.ingest(scoring(t, vehicle(0, own, position=2, class_position=2),
                             vehicle(1, lead, position=1, class_position=1, on_pit_road=lane,
                                     track_surface=1 if boxed else 2 if lane else 3),
                             game=game, time_remaining_s=left - (t - 1000.), session_duration_s=2700.), 'a', float(t))
            if t == 1000:
                for idx in (0, 1):
                    w.stints[idx].update(since=0, observed_from_start=seen, stops=0 if idx else stops)
            for idx in (0, 1):
                w.paces[idx] = deque([100.] * 3)
            v = w.view(sample(float(t), own, fuel_l=(40. if stops else 20.) - (own - 10.) * 3., class_position=2,
                              session_time_remaining_s=left - (t - 1000.)), 3., 4, reserve_laps=.3, pit_loss_s=None if rival else loss, rival_visit=rival,
                       transit_only_s=loss if rival else None)
            out.append((t, 'lane' if lane else 'before' if t < enter else 'after', v))
        return out

    def test_the_leaders_visit_in_progress_does_not_change_the_finish(self):
        # 2026-12-24 Road America: the leader's stop vanished from the finish the moment it drove into the
        # lane, and the order went from 29 L to 33 L for as long as it stood there.
        for ahead, held in ((.10, 0.), (.30, 0.), (.50, 0.), (.60, 12.)):   # we pass it in its box twice: then the leader is us
            with self.subTest(ahead=ahead, held=held):
                rows = self._leader_visit(ahead, held=held)
                self.assertEqual({v['finish_crossing_lap'] for _, _, v in rows}, {21})
                left = [v['finish_leader_stop_s'] or 0. for _, where, v in rows
                        if where != 'after' and v['finish_leader_idx'] == 1]
                self.assertEqual(left[0], 40.)
                self.assertEqual(sorted(left, reverse=True), left)          # only ever counts down
                self.assertLess(left[-1], {.10: 31., .30: 11., .50: 1.1, .60: 1.1}[ahead])
                self.assertTrue(all(v['finish_leader_in_pit'] == (where == 'lane' and v['finish_leader_idx'] == 1)
                                    for _, where, v in rows))
                orders = [v['fuel_recommended_l'] for _, _, v in rows]
                self.assertLessEqual(max(orders) - min(orders), 1)

    def test_a_visit_in_progress_counts_only_where_the_first_stop_was_assumed(self):
        lane = lambda rows: {v['finish_leader_stop_s'] for _, where, v in rows
                             if where == 'lane' and v['finish_leader_idx'] == 1}
        self.assertEqual(lane(self._leader_visit(seen=False)), {None})
        self.assertEqual(lane(self._leader_visit(game='lmu')), {None})
        self.assertNotIn(None, lane(self._leader_visit(stops=1)))              # we have been in: the leader still owes it
        rival = RivalVisit(38., 60., None, ((40., 'PREVIOUS_STOP'), (45., 'LEADER_RELEASE')))
        lane_ = [v for _, where, v in self._leader_visit(stops=1, rival=rival) if where == 'lane']
        self.assertTrue(any(v['finish_leader_stop_s'] for v in lane_))
        self.assertEqual({v['finish_pit_loss_source'] for v in lane_ if v['finish_leader_stop_s']}, {None})
        done = lane_[-1]
        self.assertEqual(done['finish_leader_stop_s'], 0.)                     # not 45 s all over again
        rows = self._leader_visit(stops=1, rival=rival)                        # the longer stop could still come true: 22 until it is out
        self.assertEqual([{v['finish_crossing_lap'] for _, where, v in rows if where == part} for part in ('before', 'lane', 'after')],
                         [{22}, {22}, {21}])
        self.assertIsNone(done['finish_pit_loss_source'])                      # no stop of ours in it, and no whole one of theirs
        words = [fuel_advice(dict(v, finish_provisional=False)) for _, where, v in self._leader_visit()
                 if where == 'lane' and v['finish_leader_stop_s']]
        self.assertGreater(len(words), 35)
        self.assertTrue(all('선두가 지금 피트에 있어 남은 손실을' in line for line in words))

    def _same_road(self, gap, left=1044., until=8, asked=(28.7,), third=None, fuel=2.1, thirst=0.):
        """Both cars drive the same road `gap` seconds apart: a fast straight, the braking, the slow lane.

        The leader enters at i=0, 1.75 s up on its average a few seconds before that. A third car,
        6.4 s behind it, laps in `third` seconds. Asked with no loss the app works out its own, and
        `thirst` is what we burn a second beyond the average from i=-8 to 2."""
        def road(z):
            n = math.floor((z + 23) / 100)
            z -= n * 100
            return 100 * n + (-32 + (z + 23) + (z + 23) ** 2 / 16 if z < -19 else 1.5 * z + 1.5 if z < -5 else
                              z - (z + 1) ** 2 / 16 if z < -1 else z if z < 15 else z - (z - 15) ** 2 / 96 if z < 23 else
                              67 / 3 + (z - 23) * 5 / 6 if z < 69 else z - 9 + (77 - z) ** 2 / 96)
        drive = lambda i: 10.95 + (road(i + 1) if i < -6 else i / 2 - i * i / 12 if i < 0 else i / 2) / 100
        w, out = RaceEngineer(), []
        self.live.pit_wall = w
        for i in range(-20, until):
            t, own, front = 1056. + i, drive(min(i, 7) - gap) + max(0, i - 7) / 100, drive(min(i, 7))
            cars = [vehicle(0, own, position=2, class_position=1),
                    vehicle(1, front, position=1, class_position=1, class_id=13, on_pit_road=i >= 0, track_surface=2 if i >= 0 else 3)]
            if third:
                cars.append(vehicle(2, 10.95 + road((i - 6.4) * 100 / third + 1) / 100, third, position=3, class_position=2, class_id=13))
                for car in cars:                                              # the class time at this place on the road
                    car.update(class_est_lap_s=100., est_time_s=95. + min(
                        (z / 20 for z in range(-1900, 101)), key=lambda z: abs(road(z) - 100 * car['distance_pct'] + 95)))
            w.ingest(scoring(t, *cars, time_remaining_s=left - i, session_duration_s=2100., track_length_m=3300.), 'a', t)
            if i == -20:
                for idx, pace in ((0, 100.), (1, 100.), (2, third))[:len(cars)]:
                    w.paces[idx] = deque([pace] * 3)
                    if third:
                        w.field_timing.cars[idx].scale = 100.                 # measured over the laps before
                    w.stints[idx].update(since=0, observed_from_start=True, stops=0)
            if i >= -8:
                loss = asked[0] if i < 0 else asked[-1]
                s = sample(t, own, fuel_l=fuel - 3 * (own - drive(-gap)) - thirst * max(-8, min(i, 2)), position=2,
                           class_position=1, session_time_remaining_s=left - i, pit_sv_flags=0)
                v = (w.view if loss else self.live._pit_view)(s, 3., 4, reserve_laps=.3, pit_loss_s=loss)
                out.append((i, v['finish_crossing_lap'], v['fuel_recommended_l'], v))
        return w, out

    def test_two_cars_on_the_same_road_get_no_lap_more_as_the_leader_drives_in(self):
        # The spread of the leader's forecasts was put against our own position of now: 33 L on the
        # way in, 36 L from the entry (7.5 s behind) or three seconds later (8.8 s behind).
        for gap in (7.5, 8.8):
            with self.subTest(gap=gap):
                _, rows = self._same_road(gap)
                self.assertEqual({row[1:3] for row in rows}, {(22, 33)})
                self.assertTrue(all(v['finish_may_extend'] for i, *_, v in rows if i >= 3))    # it may still tip: say so

    def test_the_forecast_holds_whichever_car_it_had_taking_the_flag(self):
        # A faster third car was to win. With the leader in the lane the field is not projected any more, and
        # what had been said was looked up for the leader alone: 30 L where 31.6 were needed, or 36.
        for gap, pace, left in ((15., 98., 1025.), (7.5, 99., 1044.), (8.8, 99., 1044.)):
            with self.subTest(gap=gap):
                _, rows = self._same_road(gap, left=left, third=pace)
                self.assertEqual([v['finish_leader_idx'] for *_, v in rows], [2] * 8 + [1] * 8)
                self.assertEqual({row[1:3] for row in rows}, {(22, 33)})

    def test_the_forecast_holds_as_the_automatic_loss_moves_with_the_fuel(self):
        # A litre more to put in takes .4 s more: each such loss had forecasts of its own, and none
        # from before the entry. 31 L where 32.1 were needed, 36 where 32.
        self.measured()
        for _ in range(3):
            self.knowledge.learn(self.live.identity, transit_loss_s=14.)
        for gap, pace, left, fuel, orders in ((15., 98., 1025., 1.642, {33, 34}), (8.8, 99., 1044., 2.363, {32, 33})):
            with self.subTest(gap=gap):
                w, rows = self._same_road(gap, left=left, third=pace, asked=(None,), fuel=fuel, thirst=.005)
                self.assertEqual(({row[1] for row in rows}, {row[2] for row in rows}), ({22}, orders))
                self.assertEqual([len(said) for said in w.finish_said.values()], [16])      # what it settled on, not what it tried

    def test_what_the_driver_enters_is_not_mixed_with_the_automatic_loss(self):
        self.measured()
        w, _ = self._same_road(15., left=1025., third=98., until=-1, asked=(None,))
        s = sample(1054., w.race['cars'][0]['lap_completed'] + w.race['cars'][0]['distance_pct'], fuel_l=2.1, position=2,
                   class_position=1, session_time_remaining_s=1027., pit_sv_flags=0)
        for loss in (28.7, 40.):
            self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=loss)
        self.assertEqual(sorted((key[1] or 0., len(said)) for key, said in w.finish_said.items()), [(0., 7), (28.7, 1), (40., 1)])
        # The tyre advice asks with a reserve of its own. It took 21 laps for 22, and 41 L were ordered for 38.
        before = {key: dict(said) for key, said in w.finish_said.items()}
        self.live._pit_view(s, 3., 4, reserve_laps=3.)
        self.assertEqual({key: said for key, said in w.finish_said.items() if key in before}, before)
        self.assertEqual(len(w.finish_said), 4)

    def test_a_distance_without_an_order_was_never_said(self):
        # The leader's lap count was missing for a second: no order, but 22 laps were kept, and 33 L followed for 30.
        for direct in (True, False):
            for wrong in (dict(leader={'lap_completed': -1}), dict(own={'on_pit_road': True})):
                with self.subTest(direct=direct, wrong=wrong):
                    w, _ = self._same_road(15., left=1025., until=-1)
                    self.live.pit_wall = w
                    own, leader = w.race['cars'][:2]
                    s = sample(1054., own['lap_completed'] + own['distance_pct'], fuel_l=2.1, position=2,
                               class_position=1, session_time_remaining_s=1027., pit_sv_flags=0)
                    leader.update(wrong.get('leader', {}))
                    own.update(wrong.get('own', {}))
                    w.finish_said = {}
                    v = (w.view if direct else self.live._pit_view)(s, 3., 4, reserve_laps=.3, pit_loss_s=28.7)
                    self.assertIsNotNone(v['finish_crossing_lap'])
                    self.assertIsNone(v['fuel_recommended_l'])
                    self.assertEqual(w.finish_said, {})

    def test_the_forecast_that_was_given_is_remembered_not_the_last_one_tried(self):
        self.measured()
        settle, tried = self.live._with_service, []
        def longer(calculate, *args):
            found = settle(calculate, *args)
            tried.append(calculate(20.)['finish_crossing_lap'])               # a loss nobody settles on
            return found
        self.live._with_service = longer
        w, rows = self._same_road(15., left=1025., third=98., until=-1, asked=(None,))
        self.assertTrue(set(tried).isdisjoint({row[1] for row in rows}), tried)
        self.assertEqual([list(said.values()) for said in w.finish_said.values()], [[row[1] for row in rows]])

    def test_the_order_is_not_cut_as_the_leader_drives_in_either(self):
        _, rows = self._same_road(10., left=1028.)
        self.assertEqual([row[1] for row in rows], [21, 21] + [22] * 14)
        self.assertTrue(all(v['finish_may_shorten'] for i, *_, v in rows if i >= 0))

    def test_a_forecast_holds_only_for_its_own_question_and_its_own_visit(self):
        w, rows = self._same_road(10., left=1028.)
        leader = w.race['cars'][1]
        ask = lambda laps=21, asked=(28.7, True, False, .3), **over: w._hold_finish({'total_laps': laps, **over}, leader, asked)
        self.assertEqual((ask(), ask(23)), (22, 22))
        self.assertEqual(ask(asked=(28.7, True, False, .5)), 21)              # nor with another reserve, by another listener
        self.assertEqual(ask(asked=(40., True, False, .3)), 21)                   # another pit loss was never forecast
        self.assertEqual((ask(leader_idx=5), ask(23, leader_idx=5)), (22, 23))      # another car takes the flag: never less
        w.stints[1]['visit']['at'] += 30.
        self.assertEqual(ask(), 21)                                           # forecasts of long ago
        self.assertEqual(self._same_road(10., left=1028., asked=(28.7, 28.8))[1][-1][1], 21)
        key = (28.7, True, False, .3)
        w.finish_said[key] = {w.race_at - 9.: 23, w.race_at - 8.: 22}
        w.note_finish(key, 21)
        self.assertEqual(w.finish_said[key], {w.race_at - 8.: 22, w.race_at: 21})     # the last seconds only
        w.stints[1]['visit']['at'] = w.race_at - 30.
        w.finish_said[key] = {w.race_at - ago: 22 for ago in (39., 38., 31., 29., 9., 8.)}
        w.note_finish(key, 21)                                                # and those ahead of the visit in progress
        self.assertEqual(sorted(w.race_at - at for at in w.finish_said[key]), [0., 8., 31., 38.])
        w.ingest(w.race, 'b', 1064.)
        self.assertEqual(w.finish_said, {})                                   # another run, or a rewind

    def test_beside_the_leader_in_its_box_our_own_stop_is_still_to_come(self):
        for pos, own_stop in ((10.949, 40.), (10.951, 40.)):
            with self.subTest(pos=pos):
                self.setUp()
                v = self._leader_in_lane(*[10.95] * 20, pos=pos - .2, left=950., fuel=2.1)
                self.assertEqual((v['finish_leader_idx'], v['finish_own_stop_s']), (1, own_stop))

    def test_a_stop_longer_than_expected_does_not_change_the_finish(self):
        for left in (1033., 1037., 1040.):
            with self.subTest(left=left):
                _, rows = self._same_road(65., left=left, until=44)
                self.assertEqual({v['finish_leader_idx'] for *_, v in rows}, {1})
                self.assertEqual({laps for i, laps, *_ in rows if i >= 0}, {22})
        # 42 s in the lane where ours would take 28.7: a faster car was to win and still is, but 30 L
        # were ordered from the moment the leader had lost its 28.7 s, and 31.6 were needed.
        w, rows = RaceEngineer(), []
        lane = lambda i: i + 1.5 if i < -6 else i / 2 - i * i / 24 if i < 0 else i / 2 if i < 8 else 4.5 - max(0, 10 - i) ** 2 / 8
        for i in range(-20, 38):
            t, own = 1075. + i, 10.95 + (i - 44.5) / 97.4
            cars = [vehicle(0, own, 97.4, position=3 if i < 0 else 2, class_position=1),
                    vehicle(1, 10.95 + lane(i) / 100, position=1, class_position=1, class_id=13, on_pit_road=i >= 0,
                            track_surface=3 if i < 0 else 2 if i < 10 else 1),
                    vehicle(2, 10.95 + (i - 38.5) / 94, 94., position=2 if i < 0 else 3, class_position=2, class_id=13)]
            for car in cars:
                car.update(class_est_lap_s=100., est_time_s=100 * car['distance_pct'])
            w.ingest(scoring(t, *cars, time_remaining_s=1025. - i, session_duration_s=2100., track_length_m=3300.), 'a', t)
            if i == -20:
                for idx, pace in enumerate((97.4, 100., 94.)):
                    w.paces[idx] = deque([pace] * 3)
                    w.stints[idx].update(since=0, observed_from_start=True, stops=0)
                    w.field_timing.cars[idx].scale = 100.
            if i >= -8:
                v = w.view(sample(t, own, fuel_l=2.95 - 3 * (own - 10.95 + 44.5 / 97.4), position=2, class_position=1,
                                  session_time_remaining_s=1025. - i, pit_sv_flags=16), 3., 4, reserve_laps=.3, pit_loss_s=28.7)
                rows.append((v['finish_leader_idx'], v['finish_crossing_lap'], v['fuel_recommended_l']))
        self.assertEqual(rows, [(2, 22, 33)] * 8 + [(1, 22, 33)] * 38)

    def test_a_second_car_that_passes_the_leader_in_its_box_does_not_change_the_finish(self):
        # It came in 14 s after the leader and led from the lane. What was said with the first one in
        # the lane had not been kept: 30 L where 31.4 were needed, or 36.
        def lane(j, stand):
            return (j + 1.5 if j < -6 else j / 2 - j * j / 24 if j < 0 else j / 2 if j < stand - 2 else
                    (stand - 1) / 2 - max(0, stand - j) ** 2 / 8) / 100
        for left, box, gap, fuel, until in ((1037., 10, 32, 2.65, 26), (1057., 3, 21, 2.35, 21)):
            with self.subTest(left=left):
                w, rows = RaceEngineer(), []
                start = 10.95 + lane(-gap, 10)
                for i in range(-20, until):
                    t, own = 2100. - left + i, 10.95 + lane(i - gap, 10)
                    cars = [vehicle(0, own, position=3, class_position=1),
                            vehicle(1, 10.95 + lane(i, box), position=1, class_position=1, class_id=13,
                                    on_pit_road=i >= 0, track_surface=3 if i < 0 else 2),
                            vehicle(2, 10.95 + lane(i - 14, 14), position=2, class_position=2, class_id=13,
                                    on_pit_road=i >= 14, track_surface=3 if i < 14 else 2)]
                    w.ingest(scoring(t, *cars, time_remaining_s=left - i, session_duration_s=2100., track_length_m=3300.), 'a', t)
                    if i == -20:
                        for idx in range(3):
                            w.paces[idx] = deque([100.] * 3)
                            w.stints[idx].update(since=0, observed_from_start=True, stops=0)
                    if i >= -8:
                        v = w.view(sample(t, own, fuel_l=fuel - 3 * (own - start), position=3, class_position=1,
                                          session_time_remaining_s=left - i, pit_sv_flags=16), 3., 4, reserve_laps=.3, pit_loss_s=28.7)
                        rows.append((v['finish_leader_idx'], v['finish_crossing_lap'], v['fuel_recommended_l']))
                self.assertEqual({row[1:] for row in rows}, {(22, 33)})
                self.assertEqual((rows[0][0], rows[-1][0]), (1, 2))

    def _leader_in_lane(self, *trace, pos=10.5, lead=10.95, left=1030., fuel=3.5, stops=0, total=None, loss=40., third=None,
                        entry=None, before=None):
        """The leader of another class enters at t=1050; each trace entry is where it is a second later."""
        w = self.wall
        def tick(dt, b, lane, surface):
            t, own = 1050. + dt, pos + dt / 100.
            others = [] if third is None else [vehicle(2, third + dt / 100., position=3, class_position=2, class_id=13)]
            leader = [] if b is None else [vehicle(1, b, position=1, class_position=1, class_id=13, on_pit_road=lane,
                                                   track_surface=surface)]
            w.ingest(scoring(t, vehicle(0, own, position=2, class_position=1), *leader, *others, total_laps=total, time_remaining_s=left - dt, session_duration_s=2700.), 'a', t)
            return sample(t, own, fuel_l=fuel - (own - pos) * 3., class_position=1, session_time_remaining_s=left - dt,
                          pit_sv_flags=0)
        path = lambda dt: (before or {}).get(dt, lead + dt / 100.)
        tick(-12, path(-12), False, 3)
        for idx in w.stints:
            w.paces[idx] = deque([100.] * 3)
            w.stints[idx].update(since=0, observed_from_start=True, stops=(stops, 0, 1)[idx])
        for dt in range(-11, 0):
            tick(dt, path(dt), False, 3)
        s = tick(0, path(0) if entry is None else entry, True, 2)
        for i, b in enumerate(trace, 1):
            s = tick(i, b, True, 1)
        return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=loss)

    def test_what_is_left_of_a_visit_is_its_loss_minus_the_time_already_lost(self):
        for trace, left in (((), 40.), ([10.95] * 10, 30.), ([10.95 + .01 * i for i in range(1, 6)], 40.),
                            ([10.95 + .02 * i for i in range(1, 6)], 40.), ([10.95] * 42, 0.),
                            ([10.95] * 30 + [11.95], None),      # a lap number that jumps: nothing is taken off then
                            ([10.95] * 30 + [10.96, 10.96], 9.)):
            with self.subTest(trace=trace[-2:], n=len(trace)):
                self.setUp()
                v = self._leader_in_lane(*trace, left=1090.)
                self.assertEqual((v['finish_leader_stop_s'], v['finish_leader_in_pit']), (left, left is not None))
        self.assertEqual(self.wall._visit_left({'idx': 2}, 40.), 0.)

    def test_one_wrong_position_in_the_lane_does_not_move_the_order(self):
        # One sample .59 lap back kept 62 s as lost: 30 L where 33.48 were needed, and no warning.
        clean = [11.79] * 8
        for n in range(3, 9):
            for wrong in (11.20, 10.79, 12.79):
                with self.subTest(n=n, wrong=wrong):
                    self.setUp()
                    v = self._leader_in_lane(*[wrong if i == 2 else b for i, b in enumerate(clean[:n])],
                                             pos=10.84, fuel=1.8, left=1000., lead=11.79)
                    if n > 3:                                                  # a lap number that falls clears the pace: no order at all
                        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['finish_leader_stop_s']),
                                         (22, 33, 40. - n) if wrong == 11.20 else (None, None, None))
                    if n == 3 and wrong == 11.20:                              # (at 10.79 the leader would be us)
                        self.assertEqual((v['fuel_recommended_l'], v['finish_leader_stop_s']), (33, None))
                    if wrong == 11.20 or n == 3:
                        self.assertLessEqual(self.wall.stints[1]['visit']['lost'], n)
        # The lap number comes a sample late at a line that crosses the lane.
        self.setUp()
        road = [10.99 + .004 * i for i in range(1, 6)]
        self._leader_in_lane(*[b - (i == 2) for i, b in enumerate(road)], lead=10.99)
        self.assertAlmostEqual(self.wall.stints[1]['visit']['lost'], 3., 6)

        # Two samples it cannot have driven to: the longer order for as long as they last.
        for n, left in ((11, 29.), (12, None), (13, None), (14, 26.)):
            self.setUp()
            v = self._leader_in_lane(*[11.95 if i in (11, 12) else 11.79 for i in range(n)],
                                     pos=10.84, fuel=1.8, left=1000., lead=11.79)
            self.assertEqual((v['fuel_recommended_l'], v['finish_leader_stop_s']), (33, left))

    def test_a_visit_cannot_start_where_the_car_was_not(self):
        # The one wrong position was the entry: nine seconds too many were left for the whole visit.
        for wrong, seen in ((10.95, True), (10.86, False), (10.99, False), (10.945, True)):
            for n in (1, 5, 14, 25):
                with self.subTest(wrong=wrong, n=n):
                    self.setUp()
                    v = self._leader_in_lane(*[10.95] * n, entry=wrong, pos=10.70, fuel=1.95, left=1046.)
                    self.assertEqual('visit' in self.wall.stints[1], seen)
                    if n >= 14 or not seen:
                        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 33))

    def test_a_visit_is_not_timed_from_positions_that_just_jumped(self):
        # The last sample on the road and the entry were wrong together, and followed from each other.
        for before, seen in ((None, True), ({-1: 10.88, 0: 10.89}, False), ({-4: 10.85}, False), ({-10: 10.80}, True)):
            for n in (5, 14, 25):
                with self.subTest(before=before, n=n):
                    self.setUp()
                    v = self._leader_in_lane(*[10.95] * n, pos=10.48, fuel=2.1, left=1046., before=before)
                    self.assertEqual('visit' in self.wall.stints[1], seen)
                    if n >= 14 or not seen:
                        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 34))

    def test_the_braking_before_the_lane_is_part_of_the_stop(self):
        # A normal entry: 1.5 s gone before the line of the lane, and counted again after it.
        # 34 L on the road, 31 L in the lane, 1.46 L short with both cars stopping exactly as expected.
        slowing = {-5: .035, -4: .0255, -3: .017, -2: .010, -1: .005, 0: 0.}
        before = {i: 10.942 - slowing.get(i, .035 - (i + 5) * .01) for i in range(-12, 1)}
        lane = [10.942 + .005 * i for i in range(1, 9)] + [10.98575, 10.987] + [10.987] * 10
        for n in range(len(lane) + 1):
            with self.subTest(n=n):
                self.setUp()
                v = self._leader_in_lane(*lane[:n], pos=10.48, fuel=2.1, loss=24.5, before=before)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 34))
                self.assertAlmostEqual(v['finish_leader_stop_s'], 23. - n + (([10.942] + lane)[n] - 10.942) * 100, delta=.06)

    def test_the_last_moments_in_the_lane_are_not_rounded_up(self):
        # .17 s were left at the end of a normal stop. Counted as one second they moved the leader's
        # line past the clock: 31 L read out where 34 were needed.
        before = {i: 10.942 + .01 * i for i in range(-12, 1)}
        lane = [10.942 + .008 * i for i in range(1, 8)] + [11.006] * 15 + [11.006 + .008 * i for i in range(1, 8)]
        lost = lambda n: n - (([10.942] + lane)[n] - 10.942) * 100
        for n in (22, 27, 28, 29):
            with self.subTest(n=n):
                self.setUp()
                v = self._leader_in_lane(*lane[:n], pos=10.48, fuel=2.1, loss=lost(29) + .2, left=1005.8 + lost(29) + .3,
                                         before=before)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 34))
                self.assertAlmostEqual(v['finish_leader_stop_s'], lost(29) + .2 - lost(n), delta=.06)

    def test_the_entry_does_not_settle_on_the_shortest_forecast_of_the_way_in(self):
        # The forecasts on the way in differ by the shape of the road. On either side of a line the longer one holds:
        # of the player's own, and of the leader's against the clock, where it may also cross just before zero.
        shape = {-8: .062, -7: .054, -6: .046, -5: .038, -4: .029, -3: .020, -2: .011, -1: .004, 0: 0.}
        before = {i: 10.80 - shape.get(i, .062 - (i + 8) * .01) for i in range(-12, 1)}
        orders = {}
        for name, pos, left in (('short of our line', 10.74, 1010.), ('either side of it', 10.75, 1010.),
                                ('past it', 10.76, 1010.), ('either side of the clock', 10.755, 1025.)):
            self.setUp()
            v = self._leader_in_lane(pos=pos, fuel=2., lead=10.80, left=left, loss=6., before=before)
            orders[name] = v['finish_crossing_lap']
            self.assertAlmostEqual(self.wall.stints[1]['visit']['spread'], 1.2, 6)
        self.assertEqual(orders, {'short of our line': 21, 'either side of it': 22, 'past it': 22, 'either side of the clock': 23})

    def test_braking_for_the_lane_does_not_add_a_lap(self):
        # A level way in, 1.5 s lost braking, both stops exactly as expected: 33 L on the road and all through the visit.
        # With the entry itself among the forecasts it was 36 L, for a lap nobody drives.
        path = lambda i: 10.95 + (i + 1.5 if i < -6 else i / 2 - i * i / 24) / 100
        self.setUp()
        v = self._leader_in_lane(pos=10.873, fuel=2.1, lead=10.95, left=1038., loss=28.7,
                                 before={i: path(i) for i in range(-12, 1)})
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['finish_leader_stop_s'], v['finish_own_stop_s']),
                         (22, 33, 27.2, 28.7))

    def test_a_fast_way_in_does_not_hide_the_braking(self):
        # Flat out down the straight first, faster than the lap on average: that is no time in hand.
        behind = {-8: .097, -7: .079, -6: .061, -5: .043, -4: .029, -3: .018, -2: .010, -1: .005, 0: 0.}
        before = {i: 10.95 - behind.get(i, .097 - (i + 8) * .01) for i in range(-12, 1)}
        self.assertAlmostEqual(self._leader_in_lane(before=before, left=1090.)['finish_leader_stop_s'], 38.8, 6)     # 3 s for 1.8 s of road

    def test_a_row_missing_on_the_way_in_starts_no_visit(self):
        for missing, seen in ((-3, False), (-11, True)):
            self.setUp()
            self._leader_in_lane(10.95, before={missing: None})
            self.assertEqual('visit' in self.wall.stints[1], seen)

    def test_an_entry_without_a_lap_number_starts_no_visit(self):
        w = self.wall
        for t, lane in ((1050., False), (1051., True), (1052., True)):
            w.ingest(scoring(t, vehicle(0, 10.5, position=2), vehicle(1, 10.95, position=1, on_pit_road=lane, lap_completed=None)),
                     'a', t)
        self.assertNotIn('visit', w.stints[1])

    def test_a_first_visit_that_was_not_counted_is_still_the_first(self):
        # A row missing right before the first entry left 'stops' at 0: the second visit passed for the first.
        for missing in (None, -1, 139):
            self.setUp()
            w = self.wall
            for i in range(-12, 153):
                own, t = 9.42 + i / 100., 1050. + i
                lead = 10.95 + min(i, 0) / 100. + max(0, min(i, 140) - 40) / 100. + max(0, i - 140) * .004
                lane = 0 <= i <= 40 or i >= 140
                cars = [vehicle(0, own, position=2, class_position=1)]
                if i != missing:
                    cars.append(vehicle(1, lead, position=1, class_position=1, class_id=13, on_pit_road=lane,
                                        track_surface=2 if lane else 3))
                w.ingest(scoring(t, *cars, time_remaining_s=1176. - i, session_duration_s=2700.), 'a', t)
                if i == -12:
                    for idx in (0, 1):
                        w.paces[idx] = deque([100.] * 3)
                        w.stints[idx].update(since=0, observed_from_start=True, stops=0)
                if i >= 140:
                    self.assertNotIn('visit', w.stints[1]) if missing is not None else None
                    v = w.view(sample(t, own, fuel_l=6. - (own - 9.42) * 3., class_position=1,
                                      session_time_remaining_s=1176. - i), 3., 4, reserve_laps=.3, pit_loss_s=43.)
                    self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['finish_leader_stop_s']),
                                     (22, 33, None), (missing, i))

    def test_a_position_that_stays_out_of_reach_ends_the_evidence(self):
        for wrong in (12.79, 11.20):
            self.setUp()
            v = self._leader_in_lane(*[11.79] * 10 + [wrong] * 4, pos=10.84, fuel=1.8, left=1000., lead=11.79)
            self.assertNotIn('visit', self.wall.stints[1])
            self.assertIsNone(v['finish_leader_stop_s'])

    def test_the_first_visit_is_over_when_the_car_is_out(self):
        # The row before the second entry was missing: the first visit's clock made it 30 L instead of 33.
        w = self.wall
        for missing in (False, True):
            self.setUp()
            w = self.wall
            self._leader_in_lane(pos=9.44, fuel=6., left=1140., lead=11.79)
            for i in range(1, 141):
                own, lead, t = 9.44 + i / 100., 11.79 + max(0, i - 40) / 100., 1050. + i
                cars = [vehicle(0, own, position=2, class_position=1)]
                if not (missing and i == 139):
                    cars.append(vehicle(1, lead, position=1, class_position=1, class_id=13, on_pit_road=i <= 40 or i == 140,
                                        track_surface=1 if i <= 40 else 2 if i == 140 else 3))
                w.ingest(scoring(t, *cars, time_remaining_s=1140. - i, session_duration_s=2700.), 'a', t)
                if i == 41:
                    self.assertNotIn('visit', w.stints[1])
            v = w.view(sample(t, own, fuel_l=1.8, class_position=1, session_time_remaining_s=1000.), 3., 4,
                       reserve_laps=.3, pit_loss_s=40.)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['finish_leader_stop_s']), (22, 33, None))

    def test_a_leader_in_the_pits_may_be_out_again_sooner(self):
        # It may only drive through: the order for a full stop stays, and so does the warning that came with it.
        v = self._leader_in_lane(*[10.95 + .004 * i for i in range(1, 13)], pos=10.82, fuel=1.8, left=1040., loss=43.7)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['fuel_recommended_longer_l']), (21, 30, 33))
        self.assertTrue(v['finish_may_extend'])
        self.assertFalse(v['finish_provisional'])
        # With no loss at all we still make the same line; with some of it the leader is just in time for one more.
        self.setUp()
        v = self._leader_in_lane(pos=10.17)
        self.assertEqual((v['finish_crossing_lap'], v['finish_may_extend']), (21, True))
        # Nothing to add only if the stop takes as long as expected: said, never promised.
        self.setUp()
        v = self._leader_in_lane(pos=10.4, lead=11.95, fuel=33.1, stops=1)
        self.assertEqual((v['fuel_recommended_l'], v['fuel_extension_risk']), (0, 'SHORT'))
        self.assertIn('부족할 수', fuel_advice(v))
        self.assertNotIn('추가 급유가 필요하지 않습니다', fuel_advice(v))
        # Once it has stood there long enough, both ways end on the same line.
        self.setUp()
        v = self._leader_in_lane(*[10.95] * 35)
        self.assertEqual((v['finish_crossing_lap'], v['finish_may_extend']), (21, False))

    def test_another_car_that_ends_the_race_is_not_in_the_pits(self):
        v = self._leader_in_lane(*[10.95] * 10, third=10.80)
        self.assertEqual((v['finish_leader_idx'], v['finish_leader_stop_s'], v['finish_leader_in_pit']), (2, None, False))

    def test_a_visit_in_progress_leaves_a_lap_limit_alone(self):
        v = self._leader_in_lane(total=22)
        self.assertEqual((v['finish_method'], v['finish_crossing_lap'], v['fuel_recommended_l']), ('LAP_LIMIT', 22, 32))

    def test_a_visit_in_progress_near_the_end_is_not_compared_as_a_whole_stop(self):
        laps = []
        for n in (9, 10, 11, 12):                                          # 42..39 s to go, 31..28 s of the 40 left
            self.setUp()
            laps.append(self._leader_in_lane(*[10.85] * n, pos=10.35, lead=10.85, left=51., fuel=2.)['finish_crossing_lap'])
        self.assertEqual(laps, [11] * 4)
        # The same with the loss worked out by ourselves, after our own stop: it fell to 0 L, "enough".
        orders = []
        for n in (9, 10, 11):
            self.setUp()
            self.measured()
            v = self._leader_in_lane(*[11.63] * n, pos=10.45, lead=11.63, left=39., fuel=2.6, stops=1, loss=None)
            orders.append((v['finish_crossing_lap'], v['fuel_recommended_l']))
        self.assertEqual(orders, [(12, 3)] * 3)

    def test_the_rest_of_the_leaders_stop_is_never_quoted_as_our_own(self):
        self.live.identity.update(track_id='77', car_id='220')
        self.visits(*(('188', str(i), 2.5, 30.) for i in (1, 2, 3)))
        v = self._leader_in_lane(*[10.95] * 10, loss=None)
        self.assertEqual((v['finish_pit_loss_source'], v['finish_leader_stop_s'], v['finish_own_stop_s']),
                         ('TYPICAL_STOP', 33.1, 43.1))
        text = fuel_advice(v)
        self.assertIn('선두가 지금 피트에 있어 남은 손실을 33.1초로', text)
        self.assertIn('다른 트랙 기록으로 약 43초', text)
        self.assertNotIn('반영하지 못했습니다', text)
        only_theirs = fuel_advice(dict(v, finish_own_stop_s=None, fuel_no_stop_longer=True))
        self.assertIn('선두의 피트 정차로 줄어드는', only_theirs)
        both = fuel_advice(dict(v, fuel_no_stop_longer=True))
        self.assertNotIn('선두의 피트 정차로', both)
        self.assertIn('피트 정차로 줄어드는', both)

    def test_changing_our_wheels_cannot_change_the_other_leaders_service(self):
        w = self.wall
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        w.ingest(scoring(1000., vehicle(0, 10., position=2, class_position=2),
                         vehicle(1, 10.02, position=1, class_position=1),
                         time_remaining_s=1046., session_duration_s=2700.), 'a', 1000.)
        for idx in (0, 1):
            w.stints[idx] = dict(since=0, observed_from_start=True, stops=0)
            w.paces[idx] = deque([100.] * 3)
        for rule in ('CONCURRENT', 'SEQUENTIAL'):
            self.live.pit_rule = rule
            forecasts = [self.live._pit_view(sample(1000., 10., fuel_l=20., class_position=2,
                         pit_sv_flags=flags, pit_sv_fuel=25., session_time_remaining_s=1046.),
                         3., 4, reserve_laps=.5) for flags in (16, 31)]
            plain, tyres = forecasts
            self.assertGreater(tyres['pit_loss_auto_s'], plain['pit_loss_auto_s'])
            self.assertAlmostEqual(plain['finish_leader_stop_s'], tyres['finish_leader_stop_s'])
            self.assertLess(tyres['finish_leader_stop_s'], tyres['pit_loss_auto_s'])
            self.assertIsNotNone(tyres['finish_own_stop_s'])
            self.assertEqual(tyres['finish_pit_loss_source'], 'LEADER_FUEL')
            self.assertIn('선두가 급유만', fuel_advice(tyres))

    def test_rejoin_answer_names_the_actual_source_of_pit_time(self):
        from race_engineer import measured_answer
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        v = dict(self._near_range(35.), rejoin_class_position_estimate=3)
        for source, wording in (('AUTO', '자동으로 계산한'), ('INPUT', '입력한')):
            text = measured_answer('strategy', '피트하면 몇 위?', dict(v, pit_loss_source=source))
            self.assertIn(wording + ' 피트 총손실', text)
            self.assertIn('3위', text)

    def test_first_stop_of_rival_does_not_depend_on_our_next_order(self):
        w = self.wall
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        self.live.pit_rule = 'CONCURRENT'
        def forecast(fuel, flags=16, manual=None):
            s = sample(1200., 12.784, fuel_l=fuel, pit_sv_flags=flags, pit_sv_fuel=0.,
                       session_time_remaining_s=593.4, class_position=2)
            return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=manual)
        w.ingest(scoring(1200., vehicle(0, 12.784, position=2, class_position=2),
                         vehicle(1, 13.426, 94.04, position=1, class_position=1),
                         time_remaining_s=593.4, session_duration_s=1793.4), 'a', 1200.)
        for idx, pace in enumerate((100., 94.04)):
            w.paces[idx] = deque([pace]*3)
            w.stints[idx] = dict(since=0, observed_from_start=True, stops=1-idx)
        for flags in (16, 31):
            v = forecast(19.94, flags)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (20, 3))
            self.assertEqual(v['finish_leader_stop_s'], 29.)
            self.assertEqual(v['finish_pit_loss_source'], 'LEADER_TRANSIT')
            self.assertIn('선두의 피트 통과 손실 29.0초', fuel_advice(v))
            self.assertEqual(v['rejoin_class_position_estimate'], 2)
            self.assertFalse(v.get('finish_service_boundary'))
        enough = forecast(26.5)
        self.assertEqual((enough['fuel_recommended_l'], enough['finish_leader_stop_s']), (0, 29.))
        self.assertIsNone(enough['pit_loss_s'])
        self.assertIsNone(enough['rejoin_class_position_estimate'])
        self.live.pit_stop.last_fill = dict(entry_l=30., start_l=30., gain_l=30., flow_s=12., wait_s=1.5)
        measured = forecast(26.5)
        self.assertEqual(measured['finish_leader_stop_s'], 42.5)
        self.assertEqual(measured['finish_pit_loss_source'], 'PREVIOUS_STOP')
        self.assertIn('선두의 피트 손실을 42.5초', fuel_advice(measured))
        manual = forecast(19.94, manual=30.5)
        self.assertEqual((manual['finish_leader_stop_s'], manual['pit_loss_source']), (30.5, 'INPUT'))
        for stops in (1, None):
            w.stints[1]['stops'] = stops
            self.assertIsNone(forecast(26.5)['finish_leader_stop_s'])

    def test_a_faster_rival_stop_can_mean_a_later_finish(self):
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        for p,q,pace,left,fuel,measured,source in (
                (12.10265, 12.96142, 95.60415, 911.77638, 30.79006, False, 'LEADER_RELEASE'),
                (12.59349, 13.48782, 98.86238, 882.56566, 30.53675, True, 'LEADER_TRANSIT')):
            w = self.wall
            w.ingest(scoring(1200., vehicle(0,p,position=2,class_position=2),
                             vehicle(1,q,pace,position=1,class_position=1),
                             time_remaining_s=left,session_duration_s=1200.+left), 'a', 1200.)
            for i,t in enumerate((100.,pace)):
                w.paces[i] = deque([t]*3)
                w.stints[i] = dict(since=0, observed_from_start=True, stops=1-i)
            if measured:
                self.live.pit_stop.last_fill = dict(flow_s=12.,wait_s=1.5)
            s = sample(1200.,p,fuel_l=fuel,pit_sv_flags=16,pit_sv_fuel=0.,session_time_remaining_s=left)
            v = self.live._pit_view(s,3.,4,reserve_laps=.3)
            self.assertEqual(v['finish_crossing_lap'],23)
            self.assertEqual(v['finish_pit_loss_source'],source)
            self.assertGreater(v['fuel_recommended_l'],0)
            if not measured:
                self.assertIn('기본 대기 시간', fuel_advice(v))

    def test_initial_unknown_loss_is_not_a_cycle_between_two_possible_orders(self):
        w = self.wall
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        w.ingest(scoring(600., vehicle(0, 4.70, position=2, class_position=2),
                         vehicle(1, 5.05, position=1, class_position=1)), 'a', 600.)
        for i in (0, 1):
            w.stints[i] = dict(since=0, observed_from_start=True, stops=1-i)
            w.paces[i] = deque([100.]*3)
        s = sample(600., 4.70, fuel_l=38.5, pit_sv_flags=16, pit_sv_fuel=0., class_position=2)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (18, 3))
        self.assertFalse(v.get('finish_service_boundary'))
        self.assertEqual((v['pit_loss_s'], v['rejoin_class_position_estimate']), (31.7, 2))
        self.assertIsNone(v['finish_leader_stop_s'])
        self.assertTrue(v['finish_may_shorten'])

    def _last_to_box(self, rival, *, rival_stops=1, seen=True, flags=0, manual=None,
                     more=(), at=1578.7, left=1121.3, length=0):
        # The player at 14.96 crosses lap 26 in 1104s + our stop.
        # The first rival at 14.807 has already served and gets there in 1119.3s.
        w = self.wall
        positions = [vehicle(0, 14.96), rival, *more]
        for lag in range(length, -1, -1):
            cars = []
            for c in positions:
                pace = c['class_est_lap_s']
                p = c['lap_completed'] + c['distance_pct'] - lag / pace
                cars.append({**c, **vehicle(c['idx'], p, pace, **{
                    key: c[key] for key in ('track_surface', 'on_pit_road', 'is_pace_car')})})
            w.ingest(scoring(at-lag, *cars, session_duration_s=at+left,
                             time_remaining_s=left+lag, flags=flags), 'a', at-lag)
        for car in positions:
            idx = car['idx']
            w.stints[idx] = dict(since=10 if idx else 0, stops=rival_stops if idx else 0,
                                 observed_from_start=seen if idx else True)
            w.paces[idx] = deque([car['class_est_lap_s']] * 3)
        s = sample(at, 14.96, fuel_l=1.17, session_time_remaining_s=left,
                   pit_sv_flags=16, pit_sv_fuel=0., session_flags=flags)
        return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=manual)

    def test_temporary_lead_uses_the_serviced_rivals_flag_and_reprices_our_order(self):
        self.measured()
        v = self._last_to_box(vehicle(1, 14.807), length=320)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 36))
        self.assertEqual(v['finish_leader_idx'], 1)
        self.assertIsNone(v['finish_leader_stop_s'])
        self.assertAlmostEqual(v['finish_own_stop_s'], 29. + 36/2.5 + 1.5)
        self.assertEqual(v['pit_loss_s'], v['finish_own_stop_s'])
        self.assertEqual(v['finish_leader_margin_s'], 2.)
        self.assertTrue(v['finish_may_shorten'])
        self.assertFalse(v['fuel_no_stop_longer'])
        self.assertAlmostEqual(v['fuel_finish_shortfall_l'], 34.95)

    def test_temporary_lead_checks_all_serviced_rivals_even_without_a_flow_rate(self):
        for manual in (None, 45.):
            with self.subTest(loss=manual):
                v = self._last_to_box(vehicle(1, 14.76), manual=manual,
                                      more=[vehicle(2, 14.74, 99.4)])
                self.assertEqual((v['finish_leader_idx'], v['finish_crossing_lap'],
                                  v['fuel_recommended_l']), (2, 27, 36))
                self.assertEqual(v['finish_own_stop_s'], manual or 29.)
                if manual is None:
                    self.assertEqual(v['finish_pit_loss_source'], 'TRANSIT_ONLY')
                    self.assertIsNone(v['pit_loss_s'])

    def test_only_a_rival_who_reaches_the_line_by_zero_costs_an_extra_lap(self):
        # Crossing exactly at zero still leaves another lap for the leader.
        for p, line in ((14.787, 27), (14.786999, 26), (14.7, 26), (14.48, 26)):
            with self.subTest(p=p):
                v = self._last_to_box(vehicle(1, p), manual=45.)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']),
                                 (line, 36 if line == 27 else 33))
                self.assertEqual(v['fuel_no_stop_longer'], line == 26)
                if p == 14.786999:
                    self.assertTrue(v['finish_may_extend'])
                if p == 14.48:
                    self.assertEqual(v['finish_leader_idx'], 0)

    def test_ineligible_or_unserviced_car_cannot_force_a_bigger_order(self):
        for attrs, kwargs in (({}, dict(rival_stops=0)), ({}, dict(seen=False)),
                              (dict(on_pit_road=True), {}), (dict(is_pace_car=True), {}),
                              (dict(track_surface=0), {})):
            with self.subTest(attrs=attrs, kwargs=kwargs):
                v = self._last_to_box(vehicle(1, 14.807, **attrs), manual=45., **kwargs)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (26, 33))
                if kwargs.get('rival_stops') == 0:
                    self.assertTrue(v['finish_may_extend'])

    def test_temporary_lead_does_not_drop_a_lap_during_caution_or_pit_approach(self):
        self.measured()
        w = self.wall
        # Keep the two cars 15.3 seconds apart. Their positions keep
        # advancing during a local yellow. No new stop is observed.
        self._last_to_box(vehicle(1, 14.807), length=320)
        for dt in range(1, 30):
            now = 1578.7 + dt
            left = 2700. - now
            p = 14.96 + dt / 100
            flag = 8 if 3 <= dt <= 10 else 0
            with self.subTest(dt=dt):
                cars = [vehicle(0, p, track_surface=2 if dt >= 26 else 3),
                        vehicle(1, p-.153, track_surface=0 if dt == 18 else 3)]
                w.ingest(scoring(now, *cars, session_duration_s=2700., time_remaining_s=left,
                                 flags=flag), 'a', now)
                w.paces[1] = deque([100., 116. if dt >= 23 else 100., 100.])
                s = sample(now, p, fuel_l=1.17 - .03 * dt, session_time_remaining_s=left,
                           pit_sv_flags=16, pit_sv_fuel=0., session_flags=flag,
                           track_surface=2 if dt >= 25 else 3)
                v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 36))
                if flag:
                    self.assertIsNone(w.field_timing.at)
                    self.assertFalse(w.field_timing.stops)
                if dt == 16:
                    self.assertGreaterEqual(len(w.field_timing.cars[1].points), 5)
                    self.assertIsNone(w.field_timing.cars[1].score_only)

    def test_grid_placeholder_preserves_first_stop_and_real_lap_reversal_clears_pace(self):
        w = self.wall
        for t in range(2):
            w.ingest(scoring(t, vehicle(0, 0., lap_completed=-1, distance_pct=-1., track_surface=-1)),
                     'a', t)
        for t in range(2, 309):
            w.ingest(scoring(t, vehicle(0, (t-2)/100.)), 'a', t)
        self.assertEqual(w.stints[0]['stops'], 0)
        self.assertTrue(w.stints[0]['observed_from_start'])
        self.assertEqual(len(w.paces[0]), 3)
        w.ingest(scoring(309., vehicle(0, 2.09)), 'a', 309.)
        self.assertNotIn(0, w.paces)

    def test_a_missing_row_only_warns_temporarily_and_cannot_follow_a_new_identity(self):
        for reset in ('timeout', 'name', 'pit', 'source'):
            with self.subTest(reset=reset):
                w = self.live.pit_wall = self.wall = RaceEngineer()
                self._last_to_box(vehicle(1, 14.807), length=300, manual=45.)
                for dt in range(1, 17):
                    t = 1578.7 + dt
                    p = 14.96 + dt/100
                    cars = [vehicle(0, p)]
                    if dt >= 3 and reset in ('pit', 'name'):
                        cars.append(vehicle(1, p-.153, distance_pct=None, on_pit_road=reset=='pit',
                                            name='other' if reset=='name' else None))
                    run = 'b' if dt >= 3 and reset == 'source' else 'a'
                    w.ingest(scoring(t, *cars, session_duration_s=2700.,
                                     time_remaining_s=2700.-t), run, t)
                    retained = dt <= 15 and (reset == 'timeout' or dt < 3)
                    self.assertEqual(1 in w.field_timing.lost, retained)
                    if run == 'a':
                        s = sample(t, p, session_time_remaining_s=2700.-t, fuel_l=1.17-.03*dt)
                        v = w.view(s, 3., 4, reserve_laps=.3, pit_loss_s=45.)
                        self.assertEqual(v['fuel_recommended_l'], 33)
                        if retained:
                            self.assertTrue(v['finish_may_extend'])

    def test_repricing_a_stop_computes_rival_phases_once_and_refreshes_next_poll(self):
        self.measured()
        w = self.wall
        w.ingest(scoring(1257.7, vehicle(0, 11.75), vehicle(1, 11.597)), 'a', 1257.7)
        with patch.object(w.field_timing, '_scored_phase', wraps=w.field_timing._scored_phase) as score:
            first = self._last_to_box(vehicle(1, 14.807), length=320)
            self.assertEqual(first['fuel_recommended_l'], 36)
            self.assertEqual(score.call_count, 1)
            self.assertEqual(len(first['class_cars']), 2)
            first['class_cars'][1]['pace_s'] = 999.
            w.paces[1] = deque([102.]*3)
            s = sample(1578.7, 14.96, fuel_l=1.17, session_time_remaining_s=1121.3,
                       pit_sv_flags=16, pit_sv_fuel=0.)
            second = self.live._pit_view(s, 3., 4, reserve_laps=.3)
            self.assertEqual(score.call_count, 2)
            self.assertEqual(second['class_cars'][1]['pace_s'], 102.)
            self.assertEqual(second['fuel_recommended_l'], 33)

    def test_incomplete_leader_lap_holds_the_order_until_the_next_full_board(self):
        from race_plan import fuel_plan
        from race_engineer import ARRAYS, read_race
        for missing in (None, -1, .5, False, math.nan, math.inf, 'short'):
            with self.subTest(missing=missing):
                w = self.live.pit_wall = RaceEngineer()
                for t in (529, 530, 531):
                    rows = [vehicle(0, t/100., position=2, class_position=2),
                            vehicle(1, t/99., 99., position=1, class_position=1)]
                    sdk = dict(DriverInfo=dict(DriverCarIdx=0, Drivers=[
                                   dict(CarIdx=k, CarClassID=12) for k in range(2)]),
                               SessionInfo=dict(Sessions=[dict(SessionNum=0, SessionType='Race',
                                                               SessionTime='1800 sec')]),
                               WeekendInfo=dict(TrackLength='5 km'), SessionState=4,
                               SessionTime=t, SessionTimeRemain=1800-t, SessionFlags=0)
                    for key, name in ARRAYS.items():
                        sdk[name] = [r.get(key) for r in rows]
                    if t == 530:
                        if missing == 'short':
                            sdk['CarIdxLapCompleted'].pop()
                        else:
                            sdk['CarIdxLapCompleted'][1] = missing
                    w.ingest(read_race(sdk, set(sdk), 0), 'a', t)
                    if t == 529:
                        w.paces = {0: deque([100.]*3), 1: deque([99.]*3)}
                    s = sample(t, t/100., fuel_l=11., position=2, class_position=2)
                    v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
                    if t == 530:
                        self.assertIsNone(v['fuel_recommended_l'])
                        # The 99 s leader crosses at 1881, the player at 1900.
                        self.assertEqual(v['finish_crossing_lap'], 19)
                        self.assertEqual(v['fuel_quantity_status'], 'RECHECK')
                        self.assertEqual(fuel_plan(v, [], 0), {})
                        self.assertIn('다시 확인', fuel_advice(v))
                    else:
                        self.assertEqual(v['fuel_quantity_status'], 'CURRENT')
                        self.assertGreater(v['fuel_recommended_l'], 0)
                self.assertFalse(self.live._briefed.get('pit_facts_failed'))

    def test_only_current_score_can_raise_the_order_and_lost_rival_cannot_certify_zero(self):
        from race_engineer import fuel_answer_guard, fuel_answer_current
        from race_plan import fuel_plan
        for flags in (0, 8):
            for missing in ('est_time_s', 'distance_pct', 'lap_completed', 'position', 'absent'):
                with self.subTest(flags=flags, missing=missing):
                    w = RaceEngineer()
                    for t in range(1570, 1578):
                        dt = t-1570
                        own = 14.96 + dt/104.
                        rival = vehicle(2, 14.55 + dt/97., 97.)
                        cars = [vehicle(0, own, 104.), vehicle(1, 14.76 + dt/101.1, 101.1), rival]
                        if 2 <= dt <= 5:
                            if missing == 'absent':
                                cars.pop()
                            else:
                                rival[missing] = None
                        w.ingest(scoring(t, *cars, flags=flags, session_duration_s=2700.,
                                         time_remaining_s=2700.-t, tank_capacity_l=100.), 'a', t)
                        if not dt:
                            for c in cars:
                                k = c['idx']
                                w.stints[k] = dict(since=9 if k else 0, stops=int(k!=0),
                                                   observed_from_start=True)
                                w.paces[k] = deque([c['class_est_lap_s']]*3)
                        s = sample(t, own, fuel_l=34.8-dt*3/104., session_flags=flags,
                                   session_time_remaining_s=2700.-t, fuel_revision=w.fuel_revision,
                                   pit_sv_flags=16, pit_sv_fuel=0.)
                        v = w.view(s, 3., 4, reserve_laps=.3)
                        ctx = dict(connected=True, pit_wall=v, snapshot=s)
                        if not dt:
                            guard = fuel_answer_guard(ctx)
                        if missing == 'est_time_s' or dt < 2:
                            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 3))
                        if missing == 'est_time_s' and 2 <= dt <= 5:
                            self.assertFalse(w.field_timing.cars[2].points)
                        if v['fuel_recommended_l'] == 0:
                            self.assertTrue(v['finish_may_extend'])
                            self.assertEqual(v['fuel_extension_risk'], 'SHORT')
                            self.assertFalse(fuel_answer_current(guard, ctx))
                            self.assertNotIn('급유가 필요하지 않습니다', fuel_advice(v, brief=True))
                            self.assertNotIn('secured', fuel_plan(v, [], 0))
                        elif missing != 'est_time_s' and 2 <= dt <= 5:
                            self.fail('A lost timing row is evidence for a warning only.')

    def test_repeated_score_loss_cannot_certify_zero_after_a_single_good_row(self):
        from race_plan import fuel_plan
        for flags in (0, 8):
            for missing in ('absent', 'distance_pct', 'lap_completed', 'on_pit_road', 'placeholder'):
                with self.subTest(missing=missing, flags=flags):
                    w = RaceEngineer()
                    for dt in range(9):
                        t = 1570. + dt
                        own = 14.96 + dt/104.
                        rival = vehicle(2, 14.55 + dt/97., 97.)
                        cars = [vehicle(0, own, 104.), vehicle(1, 14.76 + dt/101.1, 101.1), rival]
                        gap = dt in (3, 5, 6)
                        if gap:
                            if missing == 'absent':
                                cars.pop()
                            elif missing == 'placeholder':
                                rival.update(lap_completed=-1, distance_pct=-1., track_surface=-1, est_time_s=-1.)
                            else:
                                rival[missing] = None
                        w.ingest(scoring(t, *cars, flags=flags, session_duration_s=2700.,
                                         time_remaining_s=2700.-t, tank_capacity_l=100.), 'a', t)
                        if not dt:
                            for k, pace in enumerate((104., 101.1, 97.)):
                                w.paces[k] = deque([pace]*3)
                                w.stints[k] = dict(stops=int(k!=0), since=9 if k else 0, observed_from_start=True)
                        s = sample(t, own, fuel_l=34.8-dt*3/104., session_flags=flags,
                                   session_time_remaining_s=2700.-t, pit_sv_flags=16, pit_sv_fuel=0.)
                        v = w.view(s, 3., 4, reserve_laps=.3)
                        if gap:
                            self.assertEqual((v['fuel_recommended_l'], v['fuel_extension_risk']), (0, 'SHORT'))
                            self.assertNotIn('secured', fuel_plan(v, [], 0))
                            self.assertNotIn('급유가 필요하지 않습니다', fuel_advice(v, brief=True))
                        else:
                            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 3))

    def test_repeated_loss_keeps_distance_separate_from_calibrated_time_and_line_rounding(self):
        from race_plan import fuel_plan
        cases = [(.05, 'moving', False), (-.05, 'moving', False), (0., 'line', False),
                 (-.05, 'curve', False)]
        cases.extend((0., state, back) for state in ('still', 'jump', 'offtrack') for back in (False, True))
        for bend, recovery, back in cases:
            with self.subTest(bend=bend, recovery=recovery, back=back):
                crossing = recovery == 'line'
                w = RaceEngineer()
                for dt in range(-330, 8):
                    t = 1570.+dt
                    own = 14.96+dt/104.
                    phase = (14.36 if recovery == 'curve' else 14.55)+dt/97.+(.41 if crossing else 0.)
                    p = phase + bend*math.sin(2*math.pi*phase)
                    rival = vehicle(2, p, 97., est_time_s=(phase%1)*97.)
                    if crossing and dt == 4:
                        rival.update(lap_completed=15, distance_pct=-.00002, est_time_s=.01)
                    if dt == 4 and recovery in ('still', 'jump'):
                        rival = vehicle(2, 14.55+2/97.+(.18 if recovery=='jump' else 0.), 97.)
                    if dt == 4 and recovery == 'offtrack':
                        rival['track_surface'] = 0
                    cars = [vehicle(0, own, 104.), vehicle(1, 14.76+dt/101.1, 101.1)]
                    gaps = (3, 6, 7) if back else (3, 5, 6)
                    if dt not in gaps:
                        cars.append(rival)
                    w.ingest(scoring(t, *cars, session_duration_s=2700., time_remaining_s=2700.-t,
                                     tank_capacity_l=100.), 'a', t)
                    if dt == -330:
                        for k, pace in enumerate((104., 101.1, 97.)):
                            w.paces[k] = deque([pace]*3, maxlen=3)
                            w.stints[k] = dict(stops=int(k!=0), since=9 if k else 0, observed_from_start=True)
                    if dt == 2:
                        self.assertAlmostEqual(w.field_timing.cars[2].scale, 97., places=3)
                    if back and dt == 5:
                        s = sample(t, own, fuel_l=34.8-dt*3/104., session_time_remaining_s=2700.-t)
                        v = w.view(s, 3., 4, reserve_laps=.3)
                        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 3))
                    if dt in gaps or recovery not in ('moving', 'curve') and dt == 4:
                        s = sample(t, own, fuel_l=34.8-dt*3/104., session_time_remaining_s=2700.-t)
                        v = w.view(s, 3., 4, reserve_laps=.3)
                        self.assertEqual((v['fuel_recommended_l'], v['fuel_extension_risk']), (0, 'SHORT'))
                        self.assertNotIn('secured', fuel_plan(v, [], 0))
                        if recovery == 'curve':
                            self.assertEqual(w.field_timing.lost_clocks[2][0], 1572.)
                        elif recovery != 'moving':
                            self.assertEqual(w.field_timing.lost[2][0], 1575. if back and dt > 5 else 1572.)

    def test_missing_rival_lap_counter_does_not_turn_a_pit_lap_into_a_clean_lap(self):
        for gap in (None, -1, .5):
            w = RaceEngineer()
            for dt in range(12):
                t = 500.+dt
                p = 5.9+dt/80.
                rival = vehicle(1, p, 80., last_lap_s=80. if p<6 else 111.)
                if dt in (1, 2, 3):
                    rival.update(on_pit_road=True, track_surface=2)
                if dt == 5:
                    rival['lap_completed'] = gap
                w.ingest(scoring(t, vehicle(0, t/124., 124.), rival), 'a', t)
                if not dt:
                    w.paces[1] = deque([80.]*3, maxlen=3)
            self.assertEqual(list(w.paces[1]), [80.]*3)

    def test_one_moving_row_can_refresh_a_warning_but_not_recover_a_long_gap(self):
        from race_plan import fuel_plan
        w = RaceEngineer()
        for dt in range(25):
            t = 1570. + dt
            own = 14.96 + dt/104.
            cars = [vehicle(0, own, 104.), vehicle(1, 14.76 + dt/101.1, 101.1)]
            if dt in (0, 1, 2, 8):
                cars.append(vehicle(2, 14.55 + dt/97., 97.))
            w.ingest(scoring(t, *cars, session_duration_s=2700., time_remaining_s=2700.-t,
                             tank_capacity_l=100.), 'a', t)
            if not dt:
                for k, pace in enumerate((104., 101.1, 97.)):
                    w.paces[k] = deque([pace]*3)
                    w.stints[k] = dict(stops=int(k!=0), since=9 if k else 0, observed_from_start=True)
            if 3 <= dt <= 23:
                s = sample(t, own, fuel_l=34.8-dt*3/104., session_time_remaining_s=2700.-t)
                v = w.view(s, 3., 4, reserve_laps=.3)
                self.assertEqual((v['fuel_recommended_l'], v['fuel_extension_risk']), (0, 'SHORT'))
                self.assertNotIn('secured', fuel_plan(v, [], 0))
            if dt >= 8:
                self.assertFalse(w.stints[2].get('observed_from_start'))
                self.assertNotIn('rival_visit', w.stints[2])
                self.assertEqual(2 in w.field_timing.lost, 8 < dt <= 23)

    def test_rival_visit_needs_same_moving_car_and_only_informs_arrival(self):
        for case in ('same', 'different', 'stopped', 'jump', 'pit', 'long', 'not_seen', 'no_stop', 'held'):
            with self.subTest(case=case):
                w = RaceEngineer()
                end = 7 if case == 'long' else 4
                for dt in range(end+1):
                    t = 1570.+dt
                    p = 14.55 + dt/97.
                    if dt == end and case in ('stopped', 'jump'):
                        p = 14.55 + 2/97. + (.2 if case == 'jump' else 0.)
                    rival = vehicle(2, p, 97., name='other' if case == 'different' and dt >= 3 else 'driver')
                    if 3 <= dt < end:
                        rival.update(lap_completed=None, on_pit_road=case == 'pit')
                    board = scoring(t, vehicle(0, 14.96+dt/104., 104.), rival)
                    if dt == 3 and case == 'held':
                        board['position_source'] = 'HELD'
                    w.ingest(board, 'a', t)
                    if not dt:
                        w.paces[2] = deque([97.]*3)
                        w.stints[2] = dict(stops=int(case != 'no_stop'), since=9,
                                           observed_from_start=case != 'not_seen')
                self.assertFalse(w.stints[2].get('observed_from_start'))
                arrivals = list(w.field_timing._rival_arrivals(board, w.paces, w.stints, t, 2700.-t, 0))
                self.assertEqual(any(bool(row[-1]) for row in arrivals), case == 'same')

    def test_actual_rewind_after_incomplete_leader_clears_the_old_pace(self):
        for missing in (-1, None, .5, False, math.nan):
            for restored in (4, 5):
                with self.subTest(missing=missing, restored=restored):
                    w = self.live.pit_wall = RaceEngineer()
                    for dt, lap in enumerate((5, missing, missing, restored)):
                        t = 529.+dt
                        w.ingest(scoring(t, vehicle(0, t/124., 124., position=2, class_position=2),
                                         vehicle(1, t/99., 99., position=1, class_position=1,
                                                 lap_completed=lap)), 'a', t)
                        if not dt:
                            w.paces = {0: deque([124.]*3), 1: deque([99.]*3)}
                    v = self.live._pit_view(sample(t, t/124., fuel_l=11., position=2, class_position=2),
                                            3., 4, reserve_laps=.3)
                    self.assertEqual(bool(w.paces.get(1)), restored == 5)
                    self.assertEqual(v['fuel_recommended_l'] is None, restored == 4)

    def test_missing_clock_with_a_stopped_rival_does_not_add_a_lap(self):
        w = self.wall
        for t in (1570, 1571):
            w.ingest(scoring(t, vehicle(0, 14.96 + (t-1570)/104., 104.),
                             vehicle(1, 14.55, 97., est_time_s=None), session_duration_s=2700.,
                             time_remaining_s=2700.-t), 'a', t)
        for k, rate in enumerate((104., 97.)):
            w.paces[k] = deque([rate]*3)
            w.stints[k] = dict(stops=k, since=k*9, observed_from_start=True)
        v = w.view(sample(1571., 14.96+1/104., fuel_l=34.8, session_time_remaining_s=1129.), 3., 4,
                   reserve_laps=.3)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (26, 0))

    def test_faster_serviced_car_can_set_the_flag_without_a_pending_stop(self):
        self.measured()
        for elapsed, own_pace, fuel in ((0., 104., 34.8), (62., 100., 33.66), (62., 100., 36.66)):
            for rival_pace in (97., 100.):
                for loss in (None, 45.):
                    with self.subTest(elapsed=elapsed, pace=rival_pace, fuel=fuel, loss=loss):
                        w = self.live.pit_wall = RaceEngineer()
                        at = 1570. + elapsed
                        left = 2700. - at
                        own = 14.96 + (elapsed-45.)/own_pace if elapsed else 14.96
                        pos = 3 if elapsed else 1
                        cars = [vehicle(0, own, own_pace, position=pos, class_position=pos),
                                vehicle(1, 14.76+elapsed/101.1, 101.1, position=1 if elapsed else 2,
                                        class_position=1 if elapsed else 2),
                                vehicle(2, 14.55+elapsed/rival_pace, rival_pace, position=2 if elapsed else 3,
                                        class_position=2 if elapsed else 3)]
                        w.ingest(scoring(at, *cars, time_remaining_s=left, session_duration_s=2700.,
                                         tank_capacity_l=60. if elapsed else 100.), 'a', at)
                        for idx, car in enumerate(cars):
                            served = bool(idx or elapsed)
                            w.stints[idx] = dict(stops=int(served), since=9 if idx else 15 if elapsed else 0,
                                                 observed_from_start=True)
                            w.paces[idx] = deque([car['class_est_lap_s']]*3)
                        s = sample(at, own, fuel_l=fuel, session_time_remaining_s=left,
                                   pit_sv_flags=16, pit_sv_fuel=0., position=pos, class_position=pos)
                        v = self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=loss)
                        # At 97 s/lap the third car reaches lap 26 at
                        # 2680.65 and takes the flag at 2777.65.
                        line = 27 if rival_pace == 97. else 26
                        need = (line-own) * 3. - fuel
                        self.assertEqual(v['finish_crossing_lap'], line)
                        self.assertEqual(v['fuel_recommended_l'], max(0, math.ceil(need+.9)))
                        self.assertAlmostEqual(v['fuel_finish_shortfall_l'], max(0., need), places=2)
                        self.assertIsNone(v['finish_own_stop_s'])

    def test_stopped_or_teleported_rival_during_yellow_is_not_a_future_winner(self):
        for p in (14.817, 14.90):
            with self.subTest(progress=p):
                w = RaceEngineer()
                for t, rival in enumerate([14.817, p]):
                    w.ingest(scoring(1577.7+t, vehicle(0, 14.95+t*.01), vehicle(1, rival),
                                     flags=8, session_duration_s=2700., time_remaining_s=1122.3-t),
                             'a', 1577.7+t)
                for idx in range(2):
                    w.paces[idx] = deque([100.]*3)
                    w.stints[idx] = dict(since=10 if idx else 0, stops=idx, observed_from_start=True)
                s = sample(1578.7, 14.96, fuel_l=1.17, session_flags=8, session_time_remaining_s=1121.3)
                v = w.view(s, 3., 4, reserve_laps=.3, pit_loss_s=45.)
                self.assertEqual((v['finish_leader_idx'], v['finish_crossing_lap']), (0, 26))
                self.assertIsNone(w.field_timing.at)

    def test_passing_the_serviced_leader_cannot_require_more_laps_than_the_winner(self):
        # At 780s remaining, P1 needs 870.62s to finish lap 22.
        # We would already take that flag in 858.33s. An optional
        # third car can arrive earlier still, after 854.4s.
        for extra, winner in (([], 0), ([vehicle(2, 13.1, 96.)], 2)):
            w = RaceEngineer()
            cars = [vehicle(0, 13.33, 99., position=2, class_position=2),
                    vehicle(1, 13.38, 101., position=1, class_position=1), *extra]
            w.ingest(scoring(1400., *cars, session_duration_s=2180., time_remaining_s=780.), 'a', 1400.)
            for car in cars:
                k = car['idx']
                w.stints[k] = dict(stops=1, since=9, observed_from_start=True)
                w.paces[k] = deque([car['class_est_lap_s']]*3)
            s = sample(1400., 13.33, fuel_l=27.21, session_time_remaining_s=780., class_position=2, position=2)
            v = w.view(s, 3., 4, reserve_laps=.3)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (22, 0))
            self.assertEqual(v['finish_leader_idx'], winner)
            self.assertEqual(v['fuel_finish_shortfall_l'], 0.)
            self.assertFalse(v['fuel_no_stop_longer'])
            # With no verified visit by the leader, the shorter estimate
            # is not justified by this single ordering alone.
            w.stints[1]['observed_from_start'] = False
            self.assertEqual(w.view(s, 3., 4, reserve_laps=.3)['finish_crossing_lap'], 23)

    def test_current_strategy_notices_survive_the_pit_entry_and_timing_line(self):
        for key, fuel, total in [('fuel_reserve', 12.2, 24), ('pit_soon', 13., 40),
                                 ('pit_window', 24., 32), ('fuel_short', 33., 32)]:
            with self.subTest(key=key):
                w = self.wall
                def state(dt):
                    p = 19.965 + dt / 100.
                    w.ingest(scoring(1000.+dt, vehicle(0, p), total_laps=total,
                                     time_remaining_s=None), 'a', 1000.+dt)
                    w.paces[0] = deque([100.]*3)
                    w.field_timing.entry = .975
                    s = sample(1000.+dt, p, fuel_l=fuel-.03*dt, session_time_remaining_s=None,
                               pit_sv_flags=16, pit_sv_fuel=0.)
                    return s, self.live._pit_view(s, 3., 5, reserve_laps=.3)
                s, view = state(0.)
                report = next(r for r in w.candidates(view, s, {'prepared_fuel': True}) if r['key'] == key)
                binding = w.report_validity(report, s, fuel_view=view)['binding']
                for dt in (2., 4.):
                    frame, wall = state(dt)
                    def valid(frame=frame, wall=wall):
                        return w.report_validity(report, frame, fuel_view=wall, binding=binding)['status'] == 'CURRENT'
                    self.assertTrue(valid())
                    self.assertFalse(valid(dict(frame, on_pit_road=True)))
                    self.assertFalse(valid(dict(frame, session_time=1016.)))
                    self.assertFalse(valid(dict(frame, lap_number=22)))
                    self.assertFalse(valid(wall=dict(wall, fuel_finish_shortfall_l=0., fuel_to_add_l=0.)))
                    if key == 'pit_window':
                        self.assertFalse(valid(wall=dict(wall, stops_needed=2)))
                    if key == 'pit_soon':
                        self.assertFalse(valid(wall=dict(wall, fuel_laps=3.4)))

    def test_muting_rejoin_keeps_the_countdown_but_not_an_expired_pit_window(self):
        from voice_alerts import reports_enabled
        self.measured()
        self.live.pit_rule = 'SEQUENTIAL'
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.60), vehicle(1, 5.15), total_laps=17), 'a', 600.)
        w.paces = {0: deque([100.]*3), 1: deque([100.]*3)}
        s = sample(600., 5.60, fuel_l=6., pit_sv_flags=31, pit_sv_fuel=0., declared_wet=False,
                   position=1, class_position=1)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        report = next(r for r in w.candidates(v, s, {}) if r['key'] == 'pit_two')
        cut = reports_enabled([report], {'rejoin': False})[0]
        self.assertNotIn('2위', cut['spoken_text'])
        self.assertIn('2위', report['spoken_text'])
        self.assertNotIn('wheels', cut['fuel_guard'])
        for update, current in [({}, True), ({'rejoin_class_position_estimate': 1}, True),
                                ({'rejoin_class_position_estimate': None}, True),
                                ({'fuel_laps': 2.6}, False), ({'fuel_laps': 1.2}, False)]:
            frame = dict(s, pit_sv_flags=16)
            latest = dict(v, **update)
            self.assertEqual(w.report_validity(cut, frame, fuel_view=latest)['status'] == 'CURRENT', current)
            self.assertNotEqual(w.report_validity(report, frame, fuel_view=latest)['status'], 'CURRENT')
        self.assertNotEqual(w.report_validity(cut, dict(s, on_pit_road=True), fuel_view=v)['status'], 'CURRENT')

    def test_rejoin_and_tyre_notices_recheck_their_actual_message(self):
        self.measured()
        self.live.pit_rule = 'SEQUENTIAL'
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.60), vehicle(1, 5.15), total_laps=17), 'a', 600.)
        w.paces = {0: deque([100.]*3), 1: deque([100.]*3)}
        s = sample(600., 5.60, fuel_l=6., pit_sv_flags=31, pit_sv_fuel=0., declared_wet=False,
                   position=1, class_position=1)
        view = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        old = {r['key']: r for r in w.candidates(view, s, {'prepared_fuel': True})}
        self.assertIn('2위', old['pit_two']['spoken_text'])
        self.assertIn('지금 설정', old['tyre_plan']['spoken_text'])
        for key in ('pit_two', 'tyre_plan'):
            r = old[key]
            issued = w.report_validity(r, s, fuel_view=view)
            self.assertEqual(issued['status'], 'CURRENT')
            for change in ({}, {'pit_sv_flags':16}, {'declared_wet':True}, {'on_pit_road':True}):
                with self.subTest(key=key, change=change):
                    frame = dict(s, session_time=600.2, distance_pct=.602, fuel_l=5.994, **change)
                    wall = self.live._pit_view(frame, 3., 4, reserve_laps=.3)
                    fresh = {q['key']: q['spoken_text'] for q in w.candidates(wall, frame, {'prepared_fuel':True})}
                    valid = w.report_validity(r, frame, binding=issued['binding'], fuel_view=wall)
                    self.assertEqual(valid['status'] == 'CURRENT', fresh.get(key) == r['spoken_text'])
            if key == 'pit_two':
                for update in (dict(fuel_run_dry=True), dict(rejoin_class_position_estimate=None),
                               dict(fuel_laps=2.6)):
                    self.assertNotEqual(w.report_validity(r, s, fuel_view=dict(view, **update))['status'], 'CURRENT')

    def test_current_radio_and_held_clock_recheck_wheels_and_wet_declaration(self):
        s = sample(600., 5.60, fuel_l=6., pit_sv_flags=31, pit_sv_fuel=0., declared_wet=False,
                   session_num=0, car_left_right=1, class_position=1, position=1)
        for change in (dict(declared_wet=True), dict(pit_sv_flags=16), dict(pit_sv_flags=47)):
            with self.subTest(change=change):
                w = RaceEngineer()
                revised = dict(s, **change)
                LiveTelemetry._check_fuel_revision(SimpleNamespace(pit_wall=w), s, revised, None)
                self.assertEqual(w.fuel_revision, 0 if change.get('pit_sv_flags') == 47 else 1)
        radio = self.live.radio
        for i, wet in enumerate((False, True, False)):
            now = 600. + i*.1
            radio.ingest(dict(s, session_time=now, declared_wet=wet), 'a', now,
                         dict(session_type='Race', total_laps=17., track_name='Test'))
            frame = radio.view(now)
            self.assertIs(frame['declared_wet'], wet)
            self.assertEqual(frame['pit_sv_flags'], 31)

    def test_two_serviced_rivals_can_swap_the_lead_during_our_last_stint(self):
        # The current leader will take 1104 s to reach lap 26. P2 reaches it
        # in 1096.9 s, just before zero. The player leaves with one more lap.
        w = self.wall
        self.measured()
        cars = [vehicle(0, 14.90, position=3, class_position=3),
                vehicle(1, 14.96, position=1, class_position=1),
                vehicle(2, 14.92, 99., position=2, class_position=2)]
        w.ingest(scoring(1600., *cars, session_duration_s=2700., time_remaining_s=1100.), 'a', 1600.)
        for car in cars:
            idx = car['idx']
            w.stints[idx] = dict(since=10 if idx else 0, stops=int(idx != 0), observed_from_start=True)
            w.paces[idx] = deque([car['class_est_lap_s']] * 3)
        s = sample(1600., 14.9, session_time_remaining_s=1100., fuel_l=1.35,
                   pit_sv_flags=16, pit_sv_fuel=0., position=3, class_position=3)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual((v['finish_leader_idx'], v['finish_crossing_lap'],
                          v['fuel_recommended_l']), (2, 27, 36))
        self.assertEqual(v['finish_own_stop_s'], v['pit_loss_s'])
        self.assertIsNone(v['finish_leader_stop_s'])
        w.paces[2] = deque([100.] * 3)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual((v['finish_leader_idx'], v['finish_crossing_lap'],
                          v['fuel_recommended_l']), (1, 26, 33))

    def test_same_order_and_serviced_line_cannot_keep_a_retracted_box_call(self):
        w = self.wall
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.)
        for step in range(6):
            t = 596. + step
            p = 5.56 + step/100 if step < 5 else 5.606
            left = 640.2 - t
            w.ingest(scoring(t, vehicle(0, p), time_remaining_s=left, session_duration_s=640.2), 'a', t)
            w.paces[0] = deque([100.] * 3)
            w.stints[0] = dict(since=0, stops=0, observed_from_start=True)
            s = sample(t, p, session_time_remaining_s=left, pit_sv_flags=16, pit_sv_fuel=0.,
                       fuel_l=1.65 + .03*(4-step) if step < 5 else 1.64)
            v = self.live._pit_view(s, 3., 4)
            w.observe_fuel_plan(v, s)
            if step >= 4:
                self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (6, 2))
            if step == 4:
                self.assertEqual(v['fuel_finish_shortfall_l'], 2.55)
                box = next(r for r in w.candidates(v, s, {'prepared_fuel':True}) if r['key']=='fuel_critical')
                self.assertEqual(box['fuel_guard']['litres'], 2)
                plain = dict(box, fuel_guard=dict(box['fuel_guard'], litres=None))
                for call in (box, plain):
                    self.assertEqual(w.report_validity(call, s, fuel_view=v)['status'], 'CURRENT')
        self.assertEqual(v['fuel_finish_shortfall_l'], 0.)
        self.assertNotIn('fuel_critical', [r['key'] for r in w.candidates(v, s, {})])
        for call in (plain, box):
            with self.subTest(litres=call['fuel_guard']['litres']):
                self.assertNotEqual(w.report_validity(call, s, fuel_view=v)['status'], 'CURRENT')

    def test_reserve_and_shortage_reports_expire_even_when_litres_stay_equal(self):
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.6), time_remaining_s=1100.), 'a', 600.)
        w.paces[0] = deque([100.] * 3)
        w.stints[0] = dict(since=0, stops=0, observed_from_start=True)
        last = None
        for i, fuel in enumerate((34.201, 34.18, 34.18)):
            s = sample(600. + i/2, 5.6 + i*.005, session_time_remaining_s=1100. - i/2,
                       fuel_l=fuel, pit_sv_flags=16, pit_sv_fuel=0.)
            v = self.live._pit_view(s, 3., 4)
            self.assertEqual(v['fuel_recommended_l'], 2)
            call = next(r for r in w.candidates(v, s, {}) if r['key'] in ('fuel_reserve', 'fuel_short'))
            self.assertEqual(call['key'], 'fuel_short' if i == 1 else 'fuel_reserve')
            self.assertEqual(w.report_validity(call, s, fuel_view=v)['status'], 'CURRENT')
            if last:
                self.assertNotEqual(w.report_validity(last, s, fuel_view=v)['status'], 'CURRENT')
            last = call

    def test_box_call_rechecks_range_and_a_viable_saving_choice_without_reading_audio(self):
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.6), total_laps=7), 'a', 600.)
        s = sample(600., 5.6, fuel_l=3.96, pit_sv_flags=16, pit_sv_fuel=0.)
        v = self.live._pit_view(s, 3., 4)
        urgent = dict(v, mandatory_stops_remaining=1)
        def box(view, **context):
            return next(r for r in w.candidates(view, s, context) if r['key']=='fuel_critical')
        def valid(call, view):
            return w.report_validity(call, s, fuel_view=view)['status'] == 'CURRENT'
        call = box(urgent)
        self.assertTrue(valid(call, urgent))
        self.assertFalse(valid(call, dict(urgent, fuel_laps=1.5)))
        self.assertFalse(valid(call, v))
        self.assertTrue(valid(box(v, finish_save_audio_ready=lambda _:False), v))
        self.assertTrue(valid(call, dict(v, energy_laps=1.)))
        self.assertTrue(valid(call, dict(v, fuel_save_mode='off')))

    def test_shortage_changes_cannot_restart_the_same_spoken_warning(self):
        w = self.wall
        s = sample(600., 5.6, speed_mps=45., throttle=.99, speech_window_s=15., brief_workload_in_s=15.)
        base = dict(active=True, fuel_laps=7.9, fuel_to_add_l=1.1, fuel_finish_shortfall_l=.2,
                    fuel_save_feasible=True, fuel_save_mode='finish', fuel_observed_laps=4, remaining_laps=8.)
        def warning(**changes):
            view = dict(base, **changes)
            return next(r for r in w.candidates(view, s, {}) if r['key'] in ('fuel_short', 'fuel_critical'))
        def select(r, t):
            return w.select([r], dict(s, session_time=t), 'all', cached_audio=True)
        small = warning(fuel_finish_shortfall_l=.05)
        borderline = warning(fuel_evidence={'verdict':'BORDERLINE'})
        self.assertEqual(small['spoken_text'], borderline['spoken_text'])
        self.assertIsNotNone(select(small, 600.))
        self.assertIsNotNone(select(borderline, 600.))  # Selection alone is not delivery.
        w.delivered(small, 600., audio_completed=True)
        self.assertIsNone(select(borderline, 620.))
        shortage = warning()
        self.assertIsNotNone(select(shortage, 620.))
        w.delivered(shortage, 620., audio_completed=True)
        self.assertIsNone(select(small, 640.))
        self.assertIsNone(select(borderline, 640.))
        save = warning(remaining_laps=1.2, fuel_laps=1.13, fuel_save_pct=6.)
        self.assertIsNotNone(select(save, 640.))
        w.delivered(save, 640., audio_completed=True)
        self.assertIsNone(select(shortage, 660.))
        self.assertIsNotNone(select(warning(fuel_laps=.8), 645.))
        self.assertIsNotNone(select(warning(remaining_laps=1.2, fuel_laps=1.09, fuel_save_pct=9.), 660.))
        self.assertIsNotNone(select(borderline, 1200.))
        w.delivered(borderline, 1200., audio_completed=True)
        self.assertIsNone(select(small, 1220.))
        w.change_tank()
        self.assertIsNotNone(select(small, 1220.))

    def test_close_race_for_the_same_lap_preserves_the_clock_boundary(self):
        self.wall.FLAG_LATE_S = 0.
        # Both would reach lap 26 just before zero. A pass four seconds
        # before our own lap 27 cannot cost the player lap 28.
        v = self._last_to_box(vehicle(1, 14.55), manual=45., left=1151.)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (27, 36))
        self.assertTrue(v['finish_may_shorten'])
        self.assertFalse(v['finish_may_extend'])
        self.assertEqual(v['finish_boundary'], 'CLOCK')
        self.assertEqual(v['finish_boundary_s'], 2.)

    def test_small_measured_shortage_without_reserve_can_warn_without_ordering_a_stop(self):
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.6), total_laps=17), 'a', 600.)
        for gap in (0., .01, .04, .10):
            with self.subTest(gap=gap):
                s = sample(600., 5.6, fuel_l=34.2-gap)
                v = self.live._pit_view(s, 3., 4, reserve_laps=0.)
                reports = w.candidates(v, s, {})
                self.assertNotIn('fuel_critical', [r['key'] for r in reports])
                warnings = [r for r in reports if r['key'] == 'fuel_short']
                self.assertEqual(len(warnings), int(gap > 0))
                if gap:
                    self.assertEqual(v['fuel_recommended_l'], 1)
                    self.assertIn('부족 가능', warnings[0]['spoken_text'])
                    self.assertEqual(warnings[0]['priority'], 1)
                    self.assertNotIn('fuel_short', [r['key'] for r in w.candidates(
                        dict(v, fuel_quantity_status='RECHECK', fuel_recommended_l=None), s, {})])

    def test_both_front_cars_still_need_to_stop_and_a_serviced_third_car_sets_the_flag(self):
        w = self.wall
        self.measured()
        # P1 and the player would both miss lap 26 by zero with service.
        # The serviced third car crosses at 2698, forcing lap 27.
        cars = [vehicle(0, 14.96, position=2, class_position=2),
                vehicle(1, 15.12, position=1, class_position=1), vehicle(2, 14.807)]
        w.ingest(scoring(1578.7, *cars, session_duration_s=2700., time_remaining_s=1121.3), 'a', 1578.7)
        for i in range(3):
            w.stints[i] = dict(since=10 if i==2 else 0, stops=int(i==2), observed_from_start=True)
            w.paces[i] = deque([100.] * 3)
        s = sample(1578.7, 14.96, session_time_remaining_s=1121.3, fuel_l=1.17,
                   pit_sv_flags=16, pit_sv_fuel=0., position=2, class_position=2)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual((v['finish_leader_idx'], v['finish_crossing_lap'],
                          v['fuel_recommended_l']), (2, 27, 36))
        self.assertFalse(v['fuel_no_stop_longer'])
        self.assertAlmostEqual(v['fuel_finish_shortfall_l'], 34.95)
        w.stints[2].update(since=0, stops=0)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (26, 33))
        self.assertTrue(v['fuel_no_stop_longer'])

    def test_fuel_short_warning_closes_the_gap_between_two_distances(self):
        w = self.wall
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        w.ingest(scoring(1600., vehicle(0, 15.05)), 'a', 1600.)
        w.paces[0] = deque([100.]*3)
        w.stints[0] = dict(since=0, observed_from_start=True, stops=0)
        s = sample(1600., 15.05, fuel_l=8.7, pit_sv_flags=16, pit_sv_fuel=0.)
        for mode in ('finish', 'reserve'):
            v = self.live._pit_view(s, 3., 4, reserve_laps=1., fuel_save_mode=mode)
            self.assertEqual((v['remaining_laps'], v['fuel_no_stop_laps']), (1.95, 2.95))
            self.assertIsNone(w.finish_save_percent(v,s))
            self.assertIn('fuel_short', [r['key'] for r in w.candidates(v, s, {})])

    def test_an_invalid_override_behaves_like_an_empty_input(self):
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        v = self.result()
        for value in (0., -100., True, float('nan'), float('inf')):
            other = self.result(manual=value)
            for k in ('pit_loss_s', 'pit_loss_source', 'finish_leader_stop_s',
                      'finish_crossing_lap', 'fuel_recommended_l'):
                self.assertEqual(v[k], other[k], (value, k))

    def test_field_estimate_does_not_discount_the_distance_used_for_saving(self):
        w = self.wall
        for t in range(900, 1301):
            cars = [vehicle(0, 10.4+(t-1300)/100., position=3)]
            cars.extend(vehicle(j, pos+(t-1300)/100., position=j, class_id=15)
                        for j, pos in ((1, 11.15), (2, 11.12)))
            w.ingest(scoring(t, *cars), 'a', t)
        for i in range(3):
            w.stints[i] = dict(since=0, observed_from_start=True, stops=1 if i else 0)
            w.paces[i] = deque([100.]*3)
        v = w.view(sample(1300, 10.4), 3., 4, reserve_laps=.3, pit_loss_s=41.)
        self.assertEqual(v['finish_estimate_basis'], 'FIELD_TIMING')
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (16, 14))
        # The faster class takes the flag in 585 s. At that point the
        # player reaches 15.84 with a stop, or 16.25 without one.
        self.assertTrue(v['fuel_no_stop_longer'])
        self.assertEqual(v['fuel_goal_distance_laps'], 6.6)
        self.assertEqual(v['fuel_finish_shortfall_l'], 15.8)

    def test_saving_verdict_and_order_range_use_their_respective_distances(self):
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        v = self._near_range(36.)
        self.assertEqual(v['fuel_evidence']['verdict'], 'SHORT')
        self.assertEqual(v['fuel_evidence']['finish_margin_range'], [-2.85]*2)
        self.assertEqual(v['fuel_evidence']['additional_range'], [.75]*2)
        self.assertIn('무정차', fuel_advice(v))
        self.assertIn('추가 1.0리터', fuel_advice(v))
        self.assertNotIn('추가 4.0리터', fuel_advice(v))

    def test_other_courses_supply_only_a_consistent_rate_not_wear_or_transit(self):
        self.measured()
        v = self.result()
        self.assertEqual(v['fuel_rate_lps'], 2.5)
        self.assertEqual((v['fuel_rate_source'], v['fuel_rate_samples']), ('SAME_CAR', 3))
        self.assertIsNone(v['tyre_wear_pct_per_lap'])
        self.assertEqual(v['pit_transit_loss_s'], 29.)
        self.assertEqual(v['finish_crossing_lap'], 17)
        self.assertEqual(v['fuel_recommended_l'], 32)
        self.assertEqual((v['pit_stall_estimate_s'],v['pit_loss_s'],v['finish_leader_stop_s']), (14.3,43.3,43.3))
        self.assertEqual(v['pit_loss_source'], 'AUTO')
        self.assertNotIn('fuel_rate_lps', self.knowledge.car(self.live.identity))
        self.knowledge.learn(self.live.identity, fuel_rate_lps=1.5)
        self.assertEqual(self.result()['fuel_rate_source'], 'HISTORY')
        self.assertEqual(self.result()['fuel_rate_lps'], 1.5)
        with patch.object(self.live.pit_stop, 'fuel_rate', return_value=2.):
            self.assertEqual(self.result()['fuel_rate_source'], 'SESSION')
            self.assertEqual(self.result()['fuel_rate_lps'], 2.)

    def test_no_rate_transfer_between_cars_games_or_inconsistent_histories(self):
        self.measured(car='18')
        self.measured(car='1880')
        # Another car's pump is an estimate and says so. It never becomes this car's record.
        self.assertEqual((self.result()['fuel_rate_lps'], self.result()['fuel_rate_source']), (2.5, 'TYPICAL'))
        self.measured((2.5, 2.5))
        self.assertEqual(self.result()['fuel_rate_source'], 'TYPICAL')
        self.measured((2.5, 2.5, 2.5))
        self.assertEqual(self.result()['fuel_rate_lps'],2.5)
        self.live.game = 'lmu'
        self.assertIsNone(self.live._pit_facts(dict(fuel_next_stop_l=25.), {})['fuel_rate_lps'])
        self.live.game = 'iracing'
        self.measured((.83,))
        self.assertEqual(self.result()['fuel_rate_source'], 'TYPICAL')

    def test_a_first_stop_is_priced_from_other_visits(self):
        # 2026-12-23, Road America in a new car: 33 L for a lap that was never driven.
        self.live.identity.update(track_id='77', car_id='220')
        v = self.result()
        self.assertEqual((v['fuel_rate_lps'], v['finish_leader_stop_s']), (None, None))
        for i, (pump, lane) in enumerate(((2.7, 20.), (2.74, 30.), (2.73, 24.))):
            self.knowledge.learn(dict(self.live.identity, car_id='188', track_id=str(i+1)),
                                 fuel_rate_lps=pump, transit_loss_s=lane)
        # Neither this lane nor this pump has been seen: a rough stop, and both finishes stay open.
        v = self.result()
        self.assertEqual((v['fuel_rate_source'], v['fuel_rate_lps'], v['fuel_rate_samples']), ('TYPICAL', 2.73, 3))
        self.assertEqual((v['finish_pit_loss_source'], v['pit_loss_s'], v['pit_loss_auto_s']), ('TYPICAL_STOP', None, None))
        self.assertAlmostEqual(v['finish_leader_stop_s'], 28. + v['fuel_recommended_l'] / 2.73, delta=1.5)
        self.assertIsNone(v['rejoin_class_position_estimate'])  # never a position from a guess
        self.assertIn('다른 트랙 기록', fuel_advice(v))
        # The field shows the lane: now the whole stop is known well enough to count.
        self.knowledge.learn(self.live.identity, transit_loss_s=29.)
        v = self.result()
        self.assertEqual(v['pit_loss_source'], 'AUTO')
        self.assertAlmostEqual(v['pit_loss_s'], 29. + 1.5 + v['fuel_recommended_l'] / 2.73, delta=.1)

    def visits(self, *rows):
        """(car, track, pump, lane): what other drives left behind."""
        for car, track, pump, lane in rows:
            self.knowledge.learn(dict(self.live.identity, car_id=car, track_id=track), fuel_rate_lps=pump, transit_loss_s=lane)

    def test_the_guessed_stop_is_as_long_as_the_order_it_leads_to(self):
        # 2026-12-23 review: 32 L were priced with the 14.0 s of 35 L, and came out 1.6 L short.
        self.live.identity.update(track_id='77', car_id='220')
        self.visits(*(('188', str(i), 2.5, 30.) for i in (1, 2, 3)))
        for flags in (0, 15):
            self.live.pit_rule = 'SEQUENTIAL'
            for k in range(100):
                v = self.result(k/100, flags=flags)
                if v['finish_pit_loss_source'] == 'TYPICAL_STOP' and not v.get('finish_service_boundary'):
                    self.assertAlmostEqual(v['finish_leader_stop_s'], 30. + v['pit_stall_estimate_s'] + 4. * (flags == 15), delta=.11)

    def test_a_guess_behind_another_leader_says_so_and_needs_room(self):
        # Our stop alone takes the lap off here. The guess is 8 s wide and the driver has to hear it is one.
        self.live.identity.update(track_id='77', car_id='220')
        self.visits(*(('188', str(i), 2.5, 30.) for i in (1, 2, 3)))
        seen = 0
        for k in range(100):
            own = 5 + k/100
            cars = [vehicle(0, own, position=2, class_position=2), vehicle(1, own + 1.4, position=1, class_position=1)]
            self.wall.ingest(scoring(600., *cars), 'a', 600.)
            for i in (0, 1):
                self.wall.paces[i] = deque([100.]*3)
                self.wall.stints[i] = dict(since=0, observed_from_start=True, stops=i)
            v = self.live._pit_view(sample(600., own, pit_sv_flags=0), 3., 4, reserve_laps=.3)
            if v['finish_own_stop_s'] and not v['finish_leader_stop_s']:
                seen += 1
                self.assertEqual(v['finish_pit_loss_source'], 'TYPICAL_STOP')
                self.assertIn('다른 트랙 기록', fuel_advice(v))
                if v['finish_own_margin_s'] < 16:
                    self.assertTrue(v['finish_may_extend'] or v['finish_may_shorten'])
        self.assertGreater(seen, 5)

    def test_a_race_one_tank_covers_does_not_guess_a_stop_for_the_leader(self):
        self.live.identity.update(track_id='77', car_id='220')
        self.visits(*(('188', str(i), 2.5, 30.) for i in (1, 2, 3)))
        for tank, stop in ((60., False), (40., True)):  # 19 laps at 3 L
            cars = [vehicle(0, 5.3, position=2, class_position=2), vehicle(1, 5.9, position=1, class_position=1)]
            self.wall.ingest(scoring(600., *cars, tank_capacity_l=tank), 'a', 600.)
            for i in (0, 1):
                self.wall.paces[i] = deque([100.]*3)
                self.wall.stints[i] = dict(since=0, observed_from_start=True, stops=0)
            v = self.live._pit_view(sample(600., 5.3, pit_sv_flags=0), 3., 4, reserve_laps=.3)
            self.assertEqual(bool(v['finish_leader_stop_s']), stop, tank)

    def test_the_second_stop_costs_time_as_well(self):
        # 2026-12-22 replayed one stop later: 35 L instead of 30 L.
        self.measured()
        first = self.result()
        for stops in (1, 2):
            race = scoring(600., vehicle(0, 5.35))
            self.wall.ingest(race, 'a', 600.)
            self.wall.stints[0] = dict(since=2, observed_from_start=True, stops=stops)
            v = self.live._pit_view(self.s, 3., 4, reserve_laps=.3)
            self.assertEqual((v['fuel_recommended_l'], v['finish_leader_stop_s']),
                             (first['fuel_recommended_l'], first['finish_leader_stop_s']))

    def test_an_unknown_tyre_rule_counts_the_shorter_stop(self):
        self.measured()
        v = self.result(flags=15)
        self.assertEqual(v['finish_pit_loss_source'], 'SHORTEST_STOP')
        # The cold set is part of the shortest stop too: 25 s in the box and 4 s on track.
        self.assertEqual((v['finish_leader_stop_s'], v['pit_loss_range_s'][0]), (54., 54.))
        self.assertIn('짧은 쪽', fuel_advice(v))

    def test_the_shortest_stop_belongs_to_the_order_it_leads_to(self):
        # 2026-12-23 review: 32 L were priced with the stop of 35 L and came out 1.6 L short.
        for pct, flags, order in ((.46, None, 35), (.535, 15, 32)):
            self.setUp()
            self.wall.FLAG_LATE_S = 0.
            self.measured()
            v = self.result(pct, flags=flags)
            self.assertEqual((v['fuel_recommended_l'], v['finish_pit_loss_source']), (order, 'SHORTEST_STOP'))
            for rule in ('CONCURRENT', 'SEQUENTIAL'):
                self.live.pit_rule = rule
                self.assertLessEqual(self.result(pct, flags=flags)['fuel_recommended_l'], order)
        self.setUp()
        self.measured()
        for k in range(100):
            v = self.result(k/100, flags=None)
            if v['finish_pit_loss_source'] == 'SHORTEST_STOP' and not v.get('finish_service_boundary'):
                self.assertEqual(v['finish_leader_stop_s'], v['pit_loss_range_s'][0], k)

    def test_the_leaders_earlier_stop_never_prices_our_second_one(self):
        # 38 s at the pump last time made our 5 s fill cost 68 s: a lap less, and 1.3 L short.
        for rule, source in ((None, 'SHORTEST_STOP'), ('CONCURRENT', 'AUTO')):
            self.setUp()
            cars = (vehicle(0, 60.90, position=2, class_position=2), vehicle(1, 61.32, position=1, class_position=1))
            self.wall.ingest(scoring(6200., *cars, session_duration_s=6700., time_remaining_s=500., tank_capacity_l=105.),
                             'a', 6200.)
            for i in (0, 1):
                self.wall.paces[i] = deque([100.]*4)
                self.wall.stints[i] = dict(since=30, observed_from_start=True, stops=1)
            self.live.pit_stop.rates = [2.5]
            self.live.pit_stop.last_fill = dict(flow_s=38., wait_s=1.5)
            self.live.pit_rule = rule
            v = self.live._pit_view(sample(6200., 60.90, pit_sv_flags=15, pit_sv_fuel=0., session_time_remaining_s=500.),
                                    3., 4, reserve_laps=.3)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l'], v['finish_own_stop_s'],
                              v['finish_pit_loss_source']), (67, 16, 54., source))
            self.assertTrue(v['finish_may_shorten'])

    def test_a_rival_who_can_take_the_line_first_costs_a_lap(self):
        # We would cross .4 s early. Lifting helps only if nobody else starts another lap.
        for other, position, laps in ((5.001, None, 8), (5.003, None, 8), (4.999, None, 8), (4.96, None, 7),
                                      (4.96, 2, 8), (4.004, None, 7)):
            self.setUp()
            self.wall.ingest(scoring(1600., vehicle(0, 5.004), vehicle(1, other)), 'a', 1600.)
            for i in (0, 1):
                self.wall.paces[i] = deque([100.]*4)
                self.wall.stints[i] = dict(since=0, observed_from_start=True, stops=0)
            v = self.live._pit_view(sample(1600., 5.004, fuel_l=7., pit_sv_flags=0, position=position), 3., 4, reserve_laps=.3)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (laps, 3 if laps == 8 else 0), (other, position))

    def test_a_disputed_lead_never_counts_on_lifting(self):
        # The table says P1, the car says P2 in class. The rival is slower on average but could take the line at our pace.
        for other, pace, place, laps in ((5.003, 101., 2, 8), (4.96, 100., 2, 8), (5.003, 101., 1, 8), (4.96, 101., 1, 7)):
            self.setUp()
            self.wall.ingest(scoring(1600., vehicle(0, 5.004, position=1, class_position=1), vehicle(1, other, position=2,
                                     class_position=2)), 'a', 1600.)
            for i, seconds in ((0, 100.), (1, pace)):
                self.wall.paces[i] = deque([seconds]*4)
                self.wall.stints[i] = dict(since=0, observed_from_start=True, stops=0)
            v = self.live._pit_view(sample(1600., 5.004, fuel_l=7., pit_sv_flags=0, position=None, class_position=place),
                                    3., 4, reserve_laps=.3)
            self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (laps, 3 if laps == 8 else 0), (other, place))

    def test_one_slow_pump_in_another_car_is_not_a_rate(self):
        # 69 s for the stop instead of 45 took a lap off the finish: 1.5 L short with the usual pump.
        other = dict(self.live.identity, car_id='189', track_id='2')
        self.knowledge.learn(other, fuel_rate_lps=.83)
        self.assertIsNone(self.knowledge.typical_rate(self.live.identity))
        self.assertEqual(self.result(.50)['fuel_recommended_l'], 35)
        self.knowledge.learn(dict(other, track_id='3'), fuel_rate_lps=.85)
        self.assertEqual(self.knowledge.typical_rate(self.live.identity), (.84, 2))

    def test_a_slow_pump_of_this_car_counts_once_another_course_agrees(self):
        self.knowledge.learn(dict(self.live.identity, track_id='2'), fuel_rate_lps=.83)
        self.assertIsNone(self.knowledge.typical_rate(self.live.identity))
        other = dict(self.live.identity, car_id='189', track_id='2')
        self.knowledge.learn(other, fuel_rate_lps=.85)                      # the same event proves nothing new
        self.assertIsNone(self.knowledge.typical_rate(self.live.identity))
        self.knowledge.learn(dict(other, car_id='190'), fuel_rate_lps=.85)  # nor does a third car there
        self.assertIsNone(self.knowledge.typical_rate(self.live.identity))
        self.assertEqual(self.result(.50)['fuel_recommended_l'], 35)
        self.knowledge.learn(dict(other, track_id='3'), fuel_rate_lps=.85)
        self.assertEqual(self.knowledge.typical_rate(self.live.identity), (.83, 1))
        self.assertEqual(self.result(.50)['fuel_recommended_l'], 32)

    def test_a_long_race_without_a_pump_still_drives_the_lane(self):
        self.live.identity.update(track_id='77', car_id='220')
        self.visits(*(('188', str(i), 2.5, 30.) for i in (1, 2, 3)))
        self.wall.ingest(scoring(600., vehicle(0, 5.35), session_duration_s=4500., time_remaining_s=3900.), 'a', 600.)
        self.wall.paces[0] = deque([100.]*3)
        self.wall.stints[0] = dict(since=0, observed_from_start=True, stops=0)
        v = self.live._pit_view(sample(600., 5.35, pit_sv_flags=0, session_time_remaining_s=3900.), 3., 4, reserve_laps=.3)
        self.assertIsNone(v['fuel_rate_lps'])
        self.assertEqual((v['finish_leader_stop_s'], v['finish_pit_loss_source']), (30., 'TYPICAL_STOP'))

    def test_a_new_release_of_the_track_keeps_its_pit_lane(self):
        # Road America 18 became 596: the 30.3 s lane was known all along.
        new = dict(self.live.identity, track_id='900')
        self.assertEqual(self.knowledge.track(new), {})
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.6)
        self.knowledge.releases = lambda track, config: ('596',) if (track, config) == ('900', 'Full') else ()
        self.assertEqual(self.knowledge.track(new)['transit_loss_s'], 29.)
        self.assertEqual(self.knowledge.car(new)['fuel_rate_lps'], 2.6)
        self.assertEqual(self.knowledge.track(dict(new, track_config='Short')), {})
        self.assertEqual(self.knowledge.track(dict(new, game='lmu')), {})
        self.knowledge.learn(new, transit_loss_s=33.)
        self.assertEqual(self.knowledge.track(new)['transit_loss_s'], 33.)
        self.assertEqual(self.knowledge.track(self.live.identity)['transit_loss_s'], 29.)

    def test_a_rough_lane_keeps_both_finishes_open(self):
        self.live.identity.update(track_id='77')
        for i in range(3):
            self.knowledge.learn(dict(self.live.identity, track_id=str(i+1)), fuel_rate_lps=2.5, transit_loss_s=22.)
        seen = set()
        for k in range(50):
            v = self.result(k/50)
            if v['finish_pit_loss_source'] == 'TYPICAL_STOP' and v['finish_leader_margin_s'] < 14 - 1e-9:
                self.assertTrue(v['finish_may_extend'] or v['finish_may_shorten'], v['finish_leader_margin_s'])
                seen.add(v['finish_crossing_lap'])
        self.assertEqual(len(seen), 2)

    def test_an_estimated_pump_needs_agreement(self):
        base = self.live.identity
        def learn(car, track, rate):
            self.knowledge.learn(dict(base, car_id=car, track_id=track), fuel_rate_lps=rate)
        learn('1', '5', 2.5)
        learn('2', '6', .83)
        self.assertIsNone(self.knowledge.typical_rate(base))  # their middle is no pump at all
        learn('3', '7', 2.6)
        self.assertEqual(self.knowledge.typical_rate(base), (2.5, 3))
        learn('188', '8', 2.7)
        self.assertEqual(self.knowledge.typical_rate(base), (2.7, 1))  # the same car elsewhere comes first
        learn('4', '596', .9)
        self.assertIsNone(self.knowledge.typical_rate(base))  # a slow pump was seen at this course
        self.assertIsNone(self.knowledge.typical_rate(dict(base, game='lmu')))
        k = self.knowledge = PitKnowledge()
        learn('lmu-car-proto', 'lmu-track-road', 1.5)  # LMU shares the file, not the pumps
        k.data['tracks'].update({f'lmu-{i}|': dict(transit_loss_s=20.) for i in range(3)})
        self.assertIsNone(k.typical_rate(base))
        self.assertIsNone(k.typical_transit())
        k.learn(dict(base, track_config='Short'), fuel_rate_lps=.83)
        self.assertIsNone(k.typical_rate(base))  # one slow visit may have been that event's rule
        for car in ('1', '2', '3'):
            learn(car, '9', 2.5)
        self.assertEqual(k.typical_rate(base), (2.5, 1))  # three cars, one course
        k.learn(dict(base, car_id='4'), fuel_rate_lps=2.5)
        k.data['cars'][k.car_key(dict(base, car_id='4'))]['fuel_rate_lps_samples'] = [.83, 2.5, 2.5]
        self.assertIsNone(k.typical_rate(base))  # the middle must not hide a slow one seen here
        self.assertIsNone(PitKnowledge().typical_rate(base))
        self.assertIsNone(PitKnowledge().typical_transit())

    def test_only_a_sprint_borrows_another_pump(self):
        self.measured(car='1880')
        facts = dict(fuel_next_stop_l=25., fuel_recommended_l=25.)
        for seconds, source in ((2400., 'TYPICAL'), (3600., None), (None, None)):
            with self.subTest(seconds=seconds):
                self.wall.race = dict(self.wall.race, session_duration_s=seconds, total_laps=None)
                self.assertEqual(self.live._pit_facts(facts, {})['fuel_rate_source'], source)

    def crossing(self, early, *, left=1100., fuel=10., leader=False, stops=1, laps=3.):
        """The clock runs out `early` seconds after the overall leader has crossed the line."""
        w = self.wall
        phase = (100. - (left - early) % 100.) / 100.
        own = 5 + phase - .1 * leader  # ten seconds clear of a tie at the line
        cars = [vehicle(0, own)] + ([vehicle(1, 6 + phase, position=1)] if leader else [])
        w.ingest(scoring(600., *cars, time_remaining_s=left), 'a', 600.)
        for car in cars:
            w.paces[car['idx']] = deque([100.]*3)
            w.stints[car['idx']] = dict(since=5, observed_from_start=True, stops=stops)
        s = sample(600., own, fuel_l=fuel, pit_sv_flags=0, session_time_remaining_s=left)
        return self.live._pit_view(s, laps, 4, reserve_laps=.3, pit_loss_s=.001)  # the line alone, without a stop

    def test_a_leader_does_not_buy_a_lap_for_a_second(self):
        longer = self.crossing(6.)
        self.assertFalse(longer['finish_may_extend'])
        for early in (.1, 1., 1.9):
            with self.subTest(early=early):
                v = self.crossing(early)
                self.assertEqual(v['finish_crossing_lap'], longer['finish_crossing_lap'] - 1)
                self.assertEqual(v['finish_leader_margin_s'], early)
                self.assertTrue(v['finish_may_extend'])
                self.assertEqual(v['fuel_recommended_longer_l'] - v['fuel_recommended_l'], 3)  # the lap stays on show
        self.assertEqual(self.crossing(2.1)['finish_crossing_lap'], longer['finish_crossing_lap'])

    def test_the_held_flag_shrinks_towards_the_end(self):
        # Two laps from the flag there is still time to lift or save, and none to be wrong.
        held, called = self.crossing(.4, left=200., fuel=7.), self.crossing(.6, left=200., fuel=7.)
        self.assertEqual(called['finish_crossing_lap'] - held['finish_crossing_lap'], 1)
        self.assertEqual(held['fuel_finish_shortfall_l'], 0)
        self.assertGreater(called['fuel_finish_shortfall_l'], .1)

    def test_a_flag_is_only_held_by_the_overall_leader_who_needs_it(self):
        rich = self.crossing(1., left=400., fuel=40.)
        self.assertEqual(rich['finish_crossing_lap'], self.crossing(6., left=400., fuel=40.)['finish_crossing_lap'])
        near, far = (self.crossing(e, leader=True)['finish_crossing_lap'] for e in (1., 6.))
        self.assertEqual(near, far)  # another car's crossing is not ours to delay

    def before_the_stop(self, early, *rivals, left=1100., fuel=10., reserve=.3, capacity=None, now=600., timed=True):
        """Leading with a 40 s stop to come: the clock runs out `early` seconds after our own crossing.

        A rival is (seconds behind us on the road, stops made, seconds its laps are quicker, in the lane)."""
        w = self.wall
        own = 5 + (100. - (left - 40. - early) % 100.) / 100.
        cars = [vehicle(0, own)] + [vehicle(i, own - gap / 100., position=i + 1, on_pit_road=lane)
                                    for i, (gap, _, _, lane) in enumerate(rivals, 1)]
        race = scoring(now, *cars, time_remaining_s=left, session_duration_s=2700.)
        w.ingest(dict(race, tank_capacity_l=capacity) if capacity else race, 'a', now)
        w.paces[0], w.stints[0] = deque([100.]*3), dict(since=0, observed_from_start=True, stops=0)
        for i, (gap, stops, quicker, lane) in enumerate(rivals, 1):
            w.paces[i] = deque([100. - quicker]*3)
            w.stints[i] = dict(since=3 if stops else 0, observed_from_start=True, stops=stops)
            if lane and timed:  # 5 s of its stop are over
                w.stints[i]['visit'] = dict(at=now - 5., entry=(now - 5., own - gap / 100.), last=(now, own - gap / 100.), spread=0., lost=5.)
        s = sample(now, own, fuel_l=fuel, pit_sv_flags=0, session_time_remaining_s=left)
        return self.live._pit_view(s, 3., 4, reserve_laps=reserve, pit_loss_s=40.)

    def test_the_lap_just_before_zero_is_left_out_while_our_stop_is_to_come(self):
        # 2026-12-24: 37 L where 31.3 were needed and 33 where 26.6 were, both to cross 1 to 3 s before zero.
        longer, after = self.before_the_stop(8.), self.before_the_stop(-1.)
        self.assertEqual(longer['finish_crossing_lap'] - after['finish_crossing_lap'], 1)
        self.assertEqual((longer['fuel_spare_l'], after['fuel_spare_l']), (0, 0))
        for early in (.5, 2.5, 4.8):
            with self.subTest(early=early):
                v = self.before_the_stop(early)
                self.assertEqual(v['finish_crossing_lap'], after['finish_crossing_lap'])
                self.assertEqual(v['finish_leader_margin_s'], early)
                self.assertTrue(v['finish_may_extend'])
                self.assertAlmostEqual(v['fuel_spare_l'], .3 * v['fuel_l_per_lap'], places=2)  # .6 laps with the reserve
                self.assertLess(v['fuel_recommended_l'], longer['fuel_recommended_l'])
                self.assertGreater(v['fuel_recommended_l'], after['fuel_recommended_l'] - 1)
                self.assertIn('한 랩을 빼고', fuel_advice(v))
        self.assertEqual(self.before_the_stop(5.2)['finish_crossing_lap'], longer['finish_crossing_lap'])
        self.assertNotIn('한 랩을 빼고', fuel_advice(longer))

    def test_the_lap_left_out_shrinks_with_the_time_left(self):
        held, called = self.before_the_stop(2.2, left=500., fuel=3.), self.before_the_stop(2.8, left=500., fuel=3.)
        self.assertEqual(called['finish_crossing_lap'] - held['finish_crossing_lap'], 1)

    def test_a_large_reserve_is_not_raised_and_the_spare_never_asks_for_another_stop(self):
        self.assertEqual(self.before_the_stop(2., reserve=.6)['fuel_spare_l'], 0)
        self.assertEqual(self.before_the_stop(2., reserve=1.)['fuel_spare_l'], 0)
        free = self.before_the_stop(2.)
        need = free['fuel_to_add_l'] - free['fuel_spare_l'] + 10.
        tight = self.before_the_stop(2., capacity=need + .2)
        self.assertAlmostEqual(tight['fuel_spare_l'], .2, places=2)
        self.assertEqual(tight['stops_needed'], 1)
        self.assertEqual(self.before_the_stop(2., capacity=need - 1.)['fuel_spare_l'], 0)

    def test_the_spare_counts_the_fuel_burned_before_the_pit_entry(self):
        # 50 L tank, 46.9 L to order: 46.3 fit now and 47.9 at the entry, so the spare of 0.9 fits too.
        w, end = self.wall, 3243.
        for i in range(1564):
            cars = [vehicle(0, i / 100.)]
            for j in (1, 2, 3):  # three stops that show where the pit entry is
                t = i - 1096 - j * 9
                p = ((i - j * 9) / 100. if t < 0 else 10.96 + t * .004 if t < 10 else 11. if t < 40
                     else 11. + (t - 40) * .004 if t < 50 else 11.04 + (t - 50) * .01)
                cars.append(vehicle(j, max(p, 0.), on_pit_road=0 <= t < 50,
                                    track_surface=1 if 10 <= t < 40 else 2 if 0 <= t < 50 else 3))
            w.ingest(scoring(i, *cars, tank_capacity_l=50., time_remaining_s=end - i, session_duration_s=end), 'a', i)
            f, fuel = w.fuel_profile, 50. - .03 * i
            if i:
                j = (i - 1) % 100 + 1
                began = dict(clean=True, at=i - 1, pct=(j - 1) / 100, fuel=fuel + .03, lap=(i - 1) // 100 + 1,
                             start_fuel=fuel + .03 * j)
                if j < 100:
                    f.advance(began, j / 100, i, fuel)
                else:
                    f.complete(began, i, fuel, True)
            if i % 100 == 0:
                f.start(0., i, fuel)
            if i in (1543, 1563):
                v = self.live._pit_view(sample(i, i / 100., fuel_l=fuel, pit_sv_flags=0, position=1, class_position=1,
                                               session_time_remaining_s=end - i), 3., 4, reserve_laps=.3, pit_loss_s=40.)
                self.assertAlmostEqual(v['fuel_spare_l'], .9, places=2)
                self.assertEqual((v['fuel_recommended_l'], v['stops_needed']), (48, 1))
                self.assertLessEqual(v['fuel_to_add_l'], v['fuel_entry_room_l'])

    def test_fuel_for_the_nearer_finish_makes_no_stop_and_leaves_no_lap_out(self):
        v = self.before_the_stop(3.)
        laps = v['remaining_laps']
        enough = self.before_the_stop(3., fuel=(laps + .31) * v['fuel_l_per_lap'])
        self.assertEqual(enough['fuel_spare_l'], 0)
        self.assertEqual(enough['finish_crossing_lap'], v['finish_crossing_lap'] + 1)

    def test_a_car_behind_that_owes_a_stop_or_stands_in_its_box_adds_no_lap(self):
        alone = self.before_the_stop(2.)['finish_crossing_lap']
        for name, rival in dict(owes=(1., 0, 0., False), quicker=(1., 0, 1., False), boxed=(12., 0, 0., True),
                                served=(38., 1, 0., False), served_early=(30., 1, 0., False)).items():
            with self.subTest(name):
                self.assertEqual(self.before_the_stop(2., rival)['finish_crossing_lap'], alone)
        # Nobody knows how much of an untimed visit is left. It may be on its way out.
        self.assertEqual(self.before_the_stop(2., (12., 0, 0., True), timed=False)['finish_crossing_lap'], alone + 1)

    def test_an_unseen_stop_of_ours_or_a_rival_missing_on_this_board_leaves_no_lap_out(self):
        """2026-12-24 review: 24 L where 26 were ordered before, after a hole in the scoring."""
        def play(mode, end=543):
            self.setUp()
            w, lane = self.wall, mode in ('own', 'own_hole')
            end += 40 if lane else 0
            for t in range(end + 1):
                if mode == 'own_hole' and 50 <= t < 91:
                    continue
                p = (t - (min(40, max(t - 50, 0)) if lane else 0)) / 100.
                cars = [vehicle(0, p, on_pit_road=lane and 50 <= t < 90)]
                if not lane and mode != 'alone':
                    q = max(0., (t - 10 - min(40, max(t - 96, 0)) + 40 * min(1, max(0, (t - 136) / 100))) / 100.)
                    cars.append(vehicle(1, q, on_pit_road=96 <= t < 136))
                    if t > end - 1 and mode == 'blank':
                        cars[1]['distance_pct'] = None
                    if t > end - 1 and mode == 'gone' or t > end - 40 and mode == 'left':
                        cars.pop()
                w.ingest(scoring(t, *cars, time_remaining_s=1100. + end - t, session_duration_s=1100. + end), 'a', t)
            s = sample(t, p, fuel_l=10., pit_sv_flags=0, session_time_remaining_s=1100., position=1, class_position=1)
            return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=40.)
        for mode, lap in dict(alone=16, own=17, own_hole=17, seen=17, blank=17, gone=17, left=16).items():
            with self.subTest(mode):
                self.assertEqual(play(mode)['finish_crossing_lap'], lap)

    def test_a_lap_is_only_left_out_on_proof_of_every_rival(self):
        """2026-12-24, second review: each of these ordered 2 L less than before and came out .7 L short."""
        def play(mode, *, end=510, left=1133., lane=(96, 136), quick=False):
            self.setUp()
            w = self.wall
            for t in range(end + 1):
                if quick:  # laps of 98 s from 12 s behind, and no stop yet
                    q = max(0., t - 12) / 98.
                else:
                    q = max(0., (t - 10 - min(40, max(t - lane[0], 0)) + 40 * min(1, max(0, (t - lane[1]) / 100))) / 100.)
                rival = vehicle(1, q, 98. if quick else 100., on_pit_road=not quick and lane[0] <= t < lane[1])
                if t == end:
                    rival.update(dict(negative=dict(distance_pct=-.00002), beyond=dict(lap_completed=4, distance_pct=1.00001),
                                      blank=dict(distance_pct=None)).get(mode, {}))
                if mode == 'unpaced':
                    rival['last_lap_s'] = -1
                cars = [vehicle(0, t / 100.), rival]
                if mode == 'entry' and t == lane[0] - 1:
                    cars.pop()
                w.ingest(scoring(t, *cars, time_remaining_s=left + end - t, session_duration_s=left + end), 'a', t)
            s = sample(t, t / 100., fuel_l=10., pit_sv_flags=0, session_time_remaining_s=left, position=1, class_position=1)
            return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=40.)
        for mode in ('seen', 'negative', 'beyond', 'blank', 'entry'):
            with self.subTest(mode):
                v = play(mode)
                self.assertEqual((v['finish_crossing_lap'], v['fuel_spare_l']), (17, 0))
        for mode in ('paced', 'unpaced'):
            with self.subTest(mode):
                self.assertEqual(play(mode, end=543, left=1100., quick=True)['finish_crossing_lap'], 17)

    def test_a_car_clearly_quicker_or_ahead_after_its_stop_still_adds_the_lap(self):
        alone = self.before_the_stop(2.)['finish_crossing_lap']
        for name, rival in dict(quicker=(1., 0, 2., False), served=(15., 1, 0., False)).items():
            with self.subTest(name):
                self.assertEqual(self.before_the_stop(2., rival)['finish_crossing_lap'], alone + 1)

    def test_layout_with_a_different_service_rule_vetoes_only_the_borrowed_estimate(self):
        self.measured((2.73, 2.74, 2.75))
        other = dict(self.live.identity, car_id='12')
        self.measured((2.49, 2.50, 2.51), car='12')
        self.knowledge.learn(dict(other, track_config='Short'), fuel_rate_lps=.833)
        self.assertEqual(self.result()['fuel_rate_source'], 'SAME_CAR')
        # The comparison is within the other car, never between makes.
        # Learning a new visit must invalidate the already cached estimate.
        self.knowledge.learn(other, fuel_rate_lps=.833)
        v = self.result()
        self.assertIsNone(v['fuel_rate_lps'])
        self.assertIsNone(v['pit_loss_s'])
        self.assertIsNone(v['pit_fuel_flow_s'])
        self.assertEqual(v['finish_pit_loss_source'], 'TRANSIT_ONLY')
        self.assertEqual(self.result(manual=60.)['pit_loss_s'], 60.)
        self.knowledge.learn(self.live.identity, fuel_rate_lps=.90)
        self.assertEqual(self.result()['fuel_rate_source'], 'HISTORY')
        self.assertEqual(self.result()['fuel_rate_lps'], .9)

    def test_different_cars_have_different_standard_rates_even_on_a_normal_course(self):
        self.measured((2.73, 2.74, 2.75))
        self.measured((2.49, 2.50, 2.51), car='12')
        self.knowledge.learn(dict(self.live.identity, car_id='12'), fuel_rate_lps=2.49)
        self.assertEqual(self.result()['fuel_rate_source'], 'SAME_CAR')
        self.assertAlmostEqual(self.result()['fuel_rate_lps'], 2.74)

    def test_other_track_pump_is_only_a_sprint_estimate_even_after_cache_warmup(self):
        self.measured()
        self.assertEqual(self.result()['fuel_rate_source'], 'SAME_CAR')
        def service(duration, laps=None, pace=None):
            self.wall.race.update(session_duration_s=duration, total_laps=laps)
            return self.live._pit_facts(dict(fuel_next_stop_l=35., pace_s=pace), dict(pit_sv_flags=0))
        for length in (3600., 21600., None, float('nan'), 0., True):
            with self.subTest(length=length):
                view = service(length)
                self.assertIsNone(view['fuel_rate_source'])
                self.assertIsNone(view['pit_fuel_flow_s'])
                self.assertIsNone(view['pit_stall_estimate_s'])
                self.assertIsNone(view['pit_loss_auto_s'])
                self.assertEqual(view['pit_transit_loss_s'], 29.)
        self.assertEqual(service(3599.)['fuel_rate_source'], 'SAME_CAR')
        self.assertIsNone(service(None, 36, 100.)['fuel_rate_source'])
        self.assertEqual(service(None, 30, 100.)['fuel_rate_source'], 'SAME_CAR')

    def test_endurance_keeps_the_current_car_and_course_measurements(self):
        self.measured()
        self.result()
        self.wall.race.update(session_duration_s=7200.)
        def service():
            return self.live._pit_facts(dict(fuel_next_stop_l=35.), dict(pit_sv_flags=0))
        self.assertIsNone(service()['fuel_rate_lps'])
        self.knowledge.learn(self.live.identity, fuel_rate_lps=1., fuel_timing=dict(
            gain_l=30., flow_s=30., before_s=.5, after_s=1.5))
        local = service()
        self.assertEqual((local['fuel_rate_source'], local['pit_fuel_flow_s'], local['pit_loss_auto_s']),
                         ('HISTORY', 35., 66.))
        self.live.pit_stop.rates.append(1.25)
        session = service()
        self.assertEqual((session['fuel_rate_source'], session['pit_fuel_flow_s']), ('SESSION', 28.))

    def test_actual_per_litre_and_non_pumping_time_are_separate_in_the_finish_clock(self):
        timing = dict(flow_s=12., gain_l=30., before_s=.8, after_s=1.2)
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5, fuel_timing=timing)
        v = self.result()
        self.assertEqual(v['fuel_seconds_per_litre'], .4)
        self.assertEqual((v['fuel_rate_samples'], v['fuel_wait_samples']), (1,1))
        self.assertEqual((v['pit_fuel_flow_s'],v['pit_fuel_wait_s']), (12.8,2.))
        self.assertEqual((v['pit_stall_estimate_s'],v['pit_loss_s'],v['finish_leader_stop_s']), (14.8,43.8,43.8))
        self.assertEqual(self.result(manual=36.)['finish_leader_stop_s'], 36.)
        self.live.identity.update(track_config='Alternate')
        v = self.result()
        self.assertEqual((v['fuel_rate_source'], v['pit_fuel_wait_s'], v['fuel_wait_samples']), ('TYPICAL', 1.5, 0))

    def test_mixed_local_event_lengths_must_not_produce_an_invented_pump_rate(self):
        self.result()
        for length, flow in ((2700., 14.), (21600., 42.)):
            visit = dict(flow_s=flow, gain_l=35., before_s=.6, after_s=flow/20, race_duration_s=length)
            self.knowledge.learn(self.live.identity, fuel_rate_lps=35./flow, fuel_timing=visit)
        def read(length):
            self.wall.race.update(session_duration_s=length)
            return self.live._pit_facts(dict(fuel_next_stop_l=35.), dict(pit_sv_flags=16))
        for length, flow, wait in ((2700., 14., 1.3), (3600., 42., 2.7)):
            v = read(length)
            self.assertEqual(v['fuel_rate_samples'], 1)
            self.assertEqual((v['pit_fuel_flow_s'], v['pit_fuel_wait_s']), (flow, wait))
        self.assertIsNone(read(None)['pit_fuel_flow_s'])
        self.assertIsNone(read(None)['pit_loss_auto_s'])
        self.live.pit_stop.rates.append(2.)
        v = read(None)
        self.assertEqual((v['fuel_rate_source'], v['pit_fuel_flow_s']), ('SESSION', 17.5))
        self.assertEqual(v['fuel_wait_samples'], 0)

    def test_same_two_stops_cost_the_same_before_and_after_restart(self):
        for rate in (2., 3.):
            self.knowledge.learn(self.live.identity, fuel_rate_lps=rate)
            self.live.pit_stop.rates.append(rate)
        session = self.result()
        self.live.pit_stop.reset()
        history = self.result()
        self.assertEqual(session['fuel_rate_source'], 'SESSION')
        self.assertEqual(history['fuel_rate_source'], 'HISTORY')
        self.assertAlmostEqual(session['fuel_seconds_per_litre'], (.5 + 1/3)/2, places=6)
        for key in ('fuel_seconds_per_litre', 'pit_fuel_flow_s', 'pit_stall_estimate_s',
                    'pit_loss_auto_s', 'finish_leader_stop_s', 'fuel_recommended_l'):
            self.assertEqual(session[key], history[key], key)

    def test_transit_alone_is_a_finish_estimate_not_a_rejoin_or_stall_time(self):
        v = self.result(.15)
        self.assertIsNone(v['pit_loss_s'])
        self.assertIsNone(v['pit_loss_auto_s'])
        self.assertIsNone(v['pit_stall_estimate_s'])
        self.assertEqual(v['finish_pit_loss_source'], 'TRANSIT_ONLY')
        self.assertEqual(v['finish_leader_stop_s'], 29.)
        self.assertIsNone(v['rejoin_class_position_estimate'])
        self.assertEqual(v['finish_crossing_lap'], 17)
        # Leading, our own tank proves the stop even when the start was missed.
        self.assertEqual(self.result(.15, from_start=False)['finish_leader_stop_s'], 29.)

    def test_service_that_changes_its_own_distance_keeps_both_fills(self):
        self.measured()
        self.wall.FLAG_HOLD_S = self.wall.FLAG_LATE_S = 0.
        v = self.result(.44)
        self.assertTrue(v.get('finish_service_boundary'))
        self.assertTrue(v['finish_may_shorten'])
        self.assertEqual(v['finish_crossing_lap'], 18)
        self.assertEqual((v['fuel_recommended_l'],v['fuel_recommended_shorter_l']), (35,32))
        self.assertEqual(v['finish_assumed_pit_loss_s'], 43.3)
        self.assertEqual(v['pit_loss_s'], 44.5)
        self.assertEqual(v['pit_stall_estimate_s'],15.5)

    def test_manual_loss_wins_and_lap_limit_stays_fixed(self):
        self.measured()
        v = self.result(manual=12.)
        self.assertEqual((v['pit_loss_source'],v['finish_leader_stop_s'],v['finish_crossing_lap']), ('INPUT',12.,18))
        v = self.result(fixed=16)
        self.assertEqual(v['finish_crossing_lap'],16)
        self.assertIsNone(v['finish_leader_stop_s'])

    def test_unavailable_order_does_not_confirm_the_suggested_tyre_choice(self):
        self.measured()
        self.live.pit_rule = 'CONCURRENT'
        for flags in (None, -1, 2.5):
            v = self.result(flags=flags)
            self.assertEqual(v['tyre_decision'], 'keep')
            self.assertIsNone(v['pit_tyres_ordered'])
            self.assertIsNone(v['pit_fuel_wait_s'])
            self.assertIsNone(v['pit_stall_estimate_s'])
            self.assertIsNone(v['pit_loss_auto_s'])

    def test_full_tank_with_a_small_shortage_does_not_mean_zero_demand(self):
        from race_engineer import measured_answer
        from race_plan import fuel_plan
        from local_question_answers import wordings
        for reserve in (.3, 0.):
            capacity = 34.2 + 3*reserve - .05
            self.wall.ingest(scoring(600., vehicle(0,5.6), tank_capacity_l=capacity,
                                     time_remaining_s=1100.), 'a', 600.)
            self.wall.paces[0] = deque([100.]*3)
            self.wall.stints[0] = dict(since=0, observed_from_start=True, stops=0)
            for space in (0., .004, .01):
                with self.subTest(reserve=reserve, space=space):
                    s = sample(600., 5.6, fuel_l=capacity-space, pit_sv_flags=31, session_time_remaining_s=1100.)
                    v = self.live._pit_view(s,3.,4,reserve_laps=reserve)
                    answer = measured_answer('strategy', '이번 피트에 몇 리터 넣어?', v)
                    self.assertGreater(v['fuel_to_add_l'], 0)
                    if space:
                        self.assertEqual((v['fuel_quantity_status'], v['fuel_recommended_l']), ('CURRENT', 1))
                    else:
                        self.assertEqual((v['fuel_quantity_status'], v['fuel_recommended_l']), ('TANK_FULL', None))
                        self.assertIn('가득', answer)
                        self.assertNotIn('필요하지 않습니다', answer)
                        self.assertEqual(fuel_plan(v, [], 0), {})
                        self.assertIsNone(v['pit_loss_auto_s'])
                        self.assertEqual(wordings('fuel_add', dict(connected=True, snapshot=s, pit_wall=v)), [])

    def test_full_tank_service_boundary_ignores_roundoff(self):
        for short, expected in ((0., 0), (.1, None), (.10001, 35)):
            with self.subTest(short=short):
                capacity = 35.1 - short
                self.wall.ingest(scoring(600., vehicle(0,5.6), tank_capacity_l=capacity,
                                         time_remaining_s=1100.), 'a', 600.)
                self.wall.paces[0] = deque([100.]*3)
                self.wall.stints[0] = dict(since=0, observed_from_start=True, stops=0)
                s = sample(600.,5.6,fuel_l=capacity,pit_sv_flags=16,session_time_remaining_s=1100.)
                v = self.live._pit_view(s,3.,4,reserve_laps=.3)
                self.assertEqual(v['fuel_recommended_l'], expected)
                self.assertEqual(v['fuel_next_stop_full'], short > .1)
                self.assertEqual(v['stops_needed'], int(short > .1))

    def test_no_stop_shortage_is_not_spoken_as_the_order_on_a_shorter_race(self):
        self.knowledge.learn(self.live.identity, fuel_rate_lps=2.5)
        self.wall.ingest(scoring(600., vehicle(0,5.05)), 'a', 600.)
        self.wall.paces[0] = deque([100.]*3)
        self.wall.stints[0] = dict(since=0, observed_from_start=True, stops=0)
        s = sample(600., 5.05, fuel_l=36., pit_sv_flags=16, pit_sv_fuel=0.)
        v = self.live._pit_view(s,3.,4,reserve_laps=.3)
        self.assertTrue(v['fuel_no_stop_longer'])
        self.assertEqual((v['fuel_finish_shortfall_l'], v['fuel_recommended_l']), (2.85, 1))
        from race_engineer import measured_answer
        detail = measured_answer('strategy','이 연료로 완주할 수 있어?',v)
        self.assertIn('무정차',detail)
        self.assertIn('추가 1.0리터',detail)
        self.assertNotIn('리터가 부족',detail)
        call = next(c for c in self.wall.candidates(v, s, {}) if c['key'] == 'fuel_short')
        self.assertIn('무정차', call['text'])
        for key in ('spoken_text', 'short_text'):
            self.assertNotIn('리터', call[key] or '')

    def test_tank_full_now_is_not_a_tyres_only_order_for_the_next_stint(self):
        self.live.tyres.stints, self.live.tyres.fitted_lap = 1, 0
        self.wall.ingest(scoring(600., vehicle(0, 5.4), session_duration_s=21600.,
                                 time_remaining_s=21000.), 'a', 600.)
        self.wall.paces[0] = deque([100.]*3)
        self.wall.stints[0] = dict(since=0, observed_from_start=True, stops=0)
        for rate in (None, 2.5):
            if rate:
                self.knowledge.learn(self.live.identity, fuel_rate_lps=rate)
            for fuel in (60.,59.996):
                for rule in ('CONCURRENT','SEQUENTIAL'):
                    self.live.pit_rule = rule
                    s = sample(600.,5.4,fuel_l=fuel,pit_sv_flags=31,pit_sv_fuel=60.,
                               session_time_remaining_s=21000.)
                    v = self.live._pit_view(s,3.,4,reserve_laps=.3)
                    self.assertTrue(v['fuel_next_stop_full'])
                    self.assertEqual((v['fuel_recommended_l'],v['fuel_next_stop_l']), (60,0.))
                    self.assertEqual((v['pit_rule'],v['pit_transit_loss_s']), (rule,29.))
                    self.assertIsNone(v['pit_fuel_flow_s'])
                    self.assertIsNone(v['pit_loss_auto_s'])
                    self.assertIsNone(v['pit_stall_estimate_s'])
                    self.assertFalse(self.live._briefed.get('pit_facts_failed'))

    def test_paid_wait_does_not_turn_a_zero_fill_into_a_stop(self):
        self.measured()
        self.result()
        facts = self.live._pit_facts(dict(active=True, fuel_next_stop_l=0., fuel_recommended_l=0), self.s)
        self.assertIsNone(facts['pit_loss_auto_s'])
        self.assertEqual(facts['pit_stall_estimate_s'], 1.5)  # Hypothetical stationary release only.

    def test_four_tyres_with_no_fuel_do_not_need_a_pump_measurement(self):
        self.result(flags=15)
        def facts(amount=0., flags=15):
            return self.live._pit_facts(dict(active=False, fuel_next_stop_l=amount), dict(self.s, pit_sv_flags=flags))
        for rule, stop in [('CONCURRENT', 21.), ('SEQUENTIAL', 21.4)]:
            with self.subTest(rule=rule):
                self.live.pit_rule = rule
                v = facts()
                self.assertEqual(v['pit_stall_estimate_s'], stop)
                self.assertEqual(v['pit_loss_auto_s'], 29. + stop + 4.)
                self.assertIsNone(v['fuel_seconds_per_litre'])
                self.assertIsNone(v['pit_fuel_wait_s'])
                for unavailable in (facts(None), facts(5.), facts(flags=0), facts(flags=3)):
                    self.assertIsNone(unavailable['pit_loss_auto_s'])
        self.live.pit_rule = None
        self.assertIsNone(facts()['pit_loss_auto_s'])
        self.assertEqual(facts()['pit_stall_range_s'], [21., 21.4])
        self.assertEqual(facts()['pit_loss_range_s'], [54., 54.4])
        self.assertIsNone(facts(flags=None)['pit_stall_range_s'])
        self.assertIsNone(facts(flags=3)['pit_stall_range_s'])
        self.live.game = 'lmu'
        self.live.pit_rule = 'CONCURRENT'
        self.assertIsNone(facts()['pit_stall_estimate_s'])
        self.assertIsNone(facts()['pit_loss_auto_s'])

    def test_service_uses_the_tyre_order_even_when_the_sprint_advice_is_to_keep(self):
        self.measured()
        self.live.pit_rule = 'CONCURRENT'
        v = self.result(flags=31)
        self.assertEqual(v['tyre_decision'], 'keep')
        self.assertEqual(v['pit_stall_estimate_s'], 21.)
        self.assertIsNone(v['pit_fuel_wait_s'])
        self.assertEqual(v['pit_loss_auto_s'], 54.)
        self.assertEqual(self.result(flags=16)['pit_loss_auto_s'], 43.3)
        for flags in (17, 19):
            self.assertIsNone(self.result(flags=flags)['pit_loss_auto_s'])
        self.live.pit_rule = None
        self.assertIsNone(self.result(flags=31)['pit_stall_estimate_s'])

    def test_consistent_elapsed_time_uses_the_scored_position(self):
        self.wall.FLAG_LATE_S = 0.
        # 35% of the track takes only 28% of the lap. The next 12.28 laps
        # include a 32 second stop. A distance-only clock would add a lap.
        traces = [[v for i in range(201) for v in (1-i/200, min(1-i*.004, (200-i)*.006))]
                  for _ in range(4)]
        v = self.result(manual=32., traces=traces)
        self.assertEqual(v['finish_crossing_lap'], 17)
        self.assertTrue(v['finish_may_extend'])
        self.assertEqual(v['finish_leader_margin_s'], 4.)
        self.assertEqual(v['finish_clock_basis'], 'LAP_PROFILE')
        self.assertEqual(v['fuel_recommended_longer_l'], 35)
        self.wall.fuel_profile.laps[0][141] = .6
        self.assertEqual(self.result(manual=32.)['finish_crossing_lap'], 18)

    def test_pace_before_a_necessary_stop_covers_the_stint(self):
        self.wall.FLAG_LATE_S = 0.
        self.measured()
        self.result(.46)
        profile = self.wall.fuel_profile
        # Six representative laps including a quicker pair on a light tank.
        profile.clock_laps.extend(enumerate([101., 101., 101., 101., 100., 100.], start=2))
        profile.laps.extend([[v for i in range(201) for v in (1-i/200, 1-i/200)] for _ in range(3)])
        self.wall.race['cars'][0].update(lap_completed=7)
        self.s.update(lap_completed=7, lap_number=8)
        v = self.live._pit_view(self.s, 3., 4, reserve_laps=.3)
        self.assertEqual(v['pace_s'], 100.)
        self.assertAlmostEqual(v['finish_pace_s'], 100.667, places=3)
        self.assertEqual(v['finish_crossing_lap'], 19)
        self.assertEqual(v['fuel_recommended_l'], 32)
        profile.reset()
        self.assertIsNone(profile.stop_pace(7, 100.))
        self.assertEqual(self.live._pit_view(self.s, 3., 4, reserve_laps=.3)['finish_crossing_lap'], 20)

    def test_rejoining_leader_uses_stint_pace_until_a_new_flying_lap(self):
        w = self.wall
        w.FLAG_HOLD_S = w.FLAG_LATE_S = 0.
        w.ingest(scoring(900., vehicle(0, 8.01), time_remaining_s=500.,
                         session_duration_s=1400.), 'a', 900.)
        w.paces[0] = deque([101., 100., 100.])
        w.stints[0] = dict(since=8, observed_from_start=True, stops=1)
        profile = w.fuel_profile
        profile.clock_laps.extend(enumerate([101., 101., 101., 101., 100., 100.], start=2))
        profile.laps.extend([[v for i in range(201) for v in (1-i/200, 1-i/200)] for _ in range(3)])
        s = sample(900., 8.01, fuel_l=17., pit_sv_flags=16, session_time_remaining_s=500.)
        v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertEqual(v['pace_s'], 100.)
        self.assertAlmostEqual(v['finish_pace_s'], 100.667, places=3)
        self.assertEqual((v['finish_crossing_lap'], v['fuel_recommended_l']), (13, 0))
        self.assertTrue(v['finish_may_extend'])
        w.stints[0]['since'] = 6
        settled = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertIsNone(settled['finish_pace_s'])
        self.assertEqual(settled['finish_crossing_lap'], 14)
        w.stints[0].update(since=8, observed_from_start=False)
        self.assertIsNone(self.live._pit_view(s, 3., 4)['finish_pace_s'])
        w.stints[0]['observed_from_start'] = True
        self.assertIsNone(self.live._pit_view(dict(s, session_flags=8), 3., 4)['finish_pace_s'])

    def test_pit_exit_measurement_defers_only_an_unconfirmed_second_visit(self):
        from race_plan import fuel_plan
        w = self.wall
        w.ingest(scoring(900., vehicle(0, 8.02), time_remaining_s=500.,
                         session_duration_s=1400.), 'a', 900.)
        w.paces[0] = deque([100.] * 3)
        w.stints[0] = dict(since=8, observed_from_start=True, stops=1)
        self.live.pit_loss.gates = [(851., 8, .89), (859., 8, .97), (898., 9, .01)]
        def calls(fuel):
            s = sample(900., 8.02, fuel_l=fuel, pit_sv_flags=16, session_time_remaining_s=500.)
            v = self.live._pit_view(s, 3., 4, reserve_laps=.3)
            return v, {c['key'] for c in w.candidates(v, s, {'prepared_fuel': True, 'snapshot': s})}
        w.finish_seen = dict(said=13, now=14, since=870.)
        v, keys = calls(17.)
        self.assertTrue(v['finish_provisional'])
        self.assertGreater(v['fuel_finish_shortfall_l'], .1)
        self.assertFalse(keys & {'fuel_short', 'pit_window', 'pit_soon', 'finish_laps'})
        self.assertEqual(w.finish_seen['since'], 900.)
        self.assertEqual(fuel_plan(v, [(.05, .1, ('A',))], 0), {})
        self.assertIn('fuel_critical', calls(3.)[1])
        self.assertIn('pit_soon', calls(12.)[1])
        self.live.pit_loss.gates = None
        v, keys = calls(17.)
        self.assertFalse(v['finish_provisional'])
        self.assertIn('fuel_short', keys)

    def test_rejoin_clock_fallback_requires_this_tick_and_the_same_lap(self):
        w = self.wall
        for tick in range(408):
            w.ingest(scoring(tick, vehicle(0, tick/100.)), 'a', tick)
        w.stints[0] = dict(since=1, observed_from_start=True, stops=1)
        s = sample(407., 4.07, fuel_l=43.)
        self.assertEqual(w.view(s, 3., 5)['finish_clock_basis'], 'SCORING_PROFILE')
        self.assertIsNone(w.field_timing.elapsed_fraction(0, 406., 4, 100.))
        self.assertIsNone(w.field_timing.elapsed_fraction(0, 407., 3, 100.))
        self.assertIsNone(w.view(dict(s, session_flags=8), 3., 5)['finish_clock_basis'])
        w.field_timing.cars[0].break_motion()
        self.assertIsNone(w.view(s, 3., 5)['finish_clock_basis'])

    def test_a_shorter_fill_can_put_us_ahead_of_a_serviced_leader_at_race_pace(self):
        # The lead pair can finish in 585 s. At our recent 99.5s pace
        # 5.45 laps plus a 41s visit take 583.275s, so we still have to
        # cover one more lap. Adding three litres reverses that ordering.
        self.live.identity['track_id'] = '200'
        self.knowledge.learn(self.live.identity, transit_loss_s=27.5, fuel_rate_lps=1.)
        w = self.wall
        for t in range(900, 1301):
            offset = (t - 1300) / 100.
            w.ingest(scoring(t, vehicle(0, 10.55+offset, position=3),
                             vehicle(1, 11.15+offset, position=1, class_id=15),
                             vehicle(2, 11.12+offset, position=2, class_id=15)), 'a', t)
        for i in range(3):
            w.stints[i] = dict(since=0, observed_from_start=True, stops=1 if i else 0)
            w.paces[i] = deque([101., 101., 100.] if i else [100., 100., 99.5])
        w.field_timing.transit = 27.5
        s = sample(1300, 10.55, fuel_l=6., pit_sv_flags=16, pit_sv_fuel=0.)
        def forecast(loss=None):
            return self.live._pit_view(s, 3., 4, reserve_laps=.3, pit_loss_s=loss)
        self.assertEqual(forecast(41.)['finish_crossing_lap'], 17)
        self.assertEqual(forecast(44.)['finish_crossing_lap'], 16)
        v = forecast()
        self.assertEqual(v['finish_estimate_basis'], 'FIELD_TIMING')
        self.assertTrue(v['finish_service_boundary'])
        self.assertEqual((v['fuel_recommended_l'], v['pit_loss_s']), (15, 44.))
        for speed in (100., 96.):
            # No evidence of a faster competitive pace, or an outlier.
            w.paces[0][-1] = speed
            self.assertEqual(forecast()['fuel_recommended_l'], 12)

    def test_stop_pace_needs_recent_consistent_flying_laps_and_ignores_outliers(self):
        profile = FuelProfile()
        profile.clock_laps.extend(enumerate([110., 101., 101., 130., 101., 100., 100.], start=1))
        self.assertAlmostEqual(profile.stop_pace(7, 100.), 100.6)
        self.assertIsNone(profile.stop_pace(7, 95.))
        self.assertIsNone(profile.stop_pace(6, 100.))
        self.assertIsNone(profile.stop_pace(8, 100.))
        profile.clock_laps.extend([(8, None), (9, None), (10, 90.)])
        self.assertIsNone(profile.stop_pace(10, 100.))

    def test_a_short_starting_fill_need_not_put_the_other_leaders_in_the_pits(self):
        # Three unserviced cars are about to reach the line just before
        # time runs out. Our own tank will need a stop, theirs may not.
        def forecast(*, capacity=100., same=True, seen=True, stops=0, count=3, field=None, second_pace=100.):
            w = RaceEngineer()
            cars = [vehicle(0, 15.8, position=4)]
            cars += [vehicle(i, 16.05-.02*(i-1), second_pace if i==2 else 100., position=i, class_id=12 if same else 13)
                     for i in (1, 2, 3)]
            race = scoring(1500., *cars, tank_capacity_l=capacity)
            w.ingest(race, 'a', 1500.)
            for i in range(4):
                w.stints[i] = dict(since=0, observed_from_start=i!=2 or seen, stops=stops if i==2 else 0)
                w.paces[i] = deque([second_pace if i==2 else 100.] * 3)
            w.field_timing.transit = field
            group = [(16.-i*.02, car, 100., 100.) for i, car in enumerate(cars[1:count+1])]
            with patch.object(w.field_timing, 'front', return_value=group):
                return w.view(sample(1500., 15.8), 3., 4, reserve_laps=.3, pit_loss_s=20.)
        view = forecast()
        self.assertIsNone(view['finish_leader_stop_s'])
        self.assertEqual((view['finish_crossing_lap'], view['finish_own_stop_s']), (20, 20.))
        for change in (dict(capacity=50.), dict(capacity=None), dict(same=False), dict(seen=False),
                       dict(stops=1, second_pace=110.), dict(count=2), dict(field=15.)):
            with self.subTest(change=change):
                self.assertEqual(forecast(**change)['finish_leader_stop_s'], 20.)
        # At the same pace a serviced P2 reaches lap 19 in 297 seconds.
        # The original P1 takes 315 with the stop and no longer sets the flag.
        served = forecast(stops=1)
        self.assertEqual((served['finish_leader_idx'], served['finish_crossing_lap']), (2, 20))
        self.assertEqual(served['finish_own_stop_s'], 20.)
        self.assertIsNone(served['finish_leader_stop_s'])

    def test_partial_player_pit_time_cannot_reduce_a_different_leaders_estimate(self):
        w = self.wall
        w.ingest(scoring(600., vehicle(0, 5.05, position=2), vehicle(1, 5.10, position=1)), 'a', 600.)
        for i in (0, 1):
            w.stints[i] = dict(since=0, observed_from_start=True, stops=0)
            w.paces[i] = deque([100.]*3)
        s = sample(600., 5.05, pit_sv_flags=0)
        base = w.view(s, 3., 4, reserve_laps=.3)
        forecast = self.live._pit_view(s, 3., 4, reserve_laps=.3)
        self.assertIsNone(forecast['finish_leader_stop_s'])
        self.assertEqual(forecast['finish_crossing_lap'], base['finish_crossing_lap'])


class ForecastTests(unittest.TestCase):
    def test_missing_flags_are_not_a_green_sample(self):
        for before, after in ((0, None), (None, 0), (0x20, None), (None, None)):
            for same in (True, False):
                with self.subTest(before=before, after=after, same=same):
                    wall = RaceEngineer()
                    live = SimpleNamespace(pit_wall=wall, game='iracing')
                    old = sample(10., 3.4, session_flags=before)
                    new = dict(old, session_flags=after, session_time=10. if same else 10.04)
                    if same:
                        LiveTelemetry._check_fuel_revision(live, old, new, None)
                    else:
                        LiveTelemetry._check_fuel_transition(live, old, new)
                    self.assertEqual(wall.fuel_revision, int(before != after))

    def test_lmu_second_scoring_update_cannot_hide_a_reversed_pit_exit(self):
        from live_damage import PitStopWatch
        wall = RaceEngineer()
        wall.ingest(scoring(99.6, vehicle(0, 3.5), game='lmu'), 'a', 99.6)
        live = SimpleNamespace(game='lmu', pit_wall=wall, pit_stop=PitStopWatch(), pit_loss=PitLossWatch(),
                               lap_fuel=None, _fuel_measured_at=None)
        old = sample(100., 3.5, game='lmu', lmu_telemetry_sample_time=100.,
                     lmu_scoring_sample_time=99.6, lmu_scoring_held=False, on_pit_road=True, track_surface=2)
        new = dict(old, lmu_telemetry_updated=False, lmu_scoring_updated=True, lmu_scoring_sample_time=99.8,
                   on_pit_road=False, track_surface=3)
        live.pit_stop._lmu_flow = {'start': 90.}
        LiveTelemetry._check_fuel_revision(live, old, new, None)
        self.assertIs(live.pit_stop._expected_lmu_lane, False)
        LiveTelemetry._check_fuel_revision(live, old, dict(new, on_pit_road=True, track_surface=2,
                                                          lmu_scoring_sample_time=100.), None)
        self.assertIsNone(live.pit_stop._lmu_flow)
        self.assertIsNone(live.pit_stop._expected_lmu_lane)

    def test_only_fuel_relevant_flag_edges_withdraw_an_answer(self):
        for delta in (0, 0x20, 0x10000, 0x8, 0x10, 1, 0x4000):
            with self.subTest(delta=delta):
                wall = RaceEngineer()
                old = sample(10., 3.4, session_flags=0x4000)
                new = dict(old, session_time=10.04, session_flags=0x4000 ^ delta)
                LiveTelemetry._check_fuel_transition(SimpleNamespace(pit_wall=wall), old, new)
                self.assertEqual(wall.fuel_revision, int(bool(delta & 0xC119)))
                wall = RaceEngineer()
                LiveTelemetry._check_fuel_revision(SimpleNamespace(pit_wall=wall), old,
                                                    dict(new, session_time=10.), None)
                self.assertEqual(wall.fuel_revision, int(bool(delta & 0xC119)))

    def test_lmu_delayed_line_requires_fresh_consistent_motion_and_owner(self):
        from live_damage import PitStopWatch
        old = sample(100., 3.9999, game='lmu', speed_mps=80., lmu_telemetry_sample_time=100.,
                     lmu_scoring_sample_time=99.8, lmu_scoring_held=False)
        new = dict(old, distance_pct=.0026, lap_number=5, lap_completed=4, lmu_scoring_sample_time=100.,
                   lmu_scoring_updated=True, lmu_telemetry_updated=False)
        for change in ({}, dict(distance_pct=.0035), dict(lmu_scoring_held=True), dict(fuel_l=4.01),
                       dict(speed_mps=90.), dict(lap_completed=5), dict(session_flags=0x10),
                       dict(is_replay=True), dict(track_surface=2), dict(lmu_telemetry_updated=True)):
            with self.subTest(change=change):
                wall = RaceEngineer()
                wall.ingest(scoring(99.8, vehicle(0, 3.997), game='lmu'), 'a', 99.8)
                d = SimpleNamespace(game='lmu', pit_wall=wall, pit_stop=PitStopWatch(), pit_loss=PitLossWatch(),
                                    lap_fuel={'at':100.}, _fuel_measured_at=None)
                LiveTelemetry._check_fuel_revision(d, old, dict(new, **change), None)
                self.assertEqual(d.lap_fuel is None, bool(change))
                self.assertEqual(wall.fuel_recheck_at, 100.)

    def test_lmu_fast_crossing_waits_for_physics_after_late_scoring(self):
        from test_lmu_irsdk import adapter, frame
        frames = []
        for i in range(1570):
            last = i - i % 5
            # At 80 m/s the new anchor can exceed 0.2% before the next score.
            for tick in ([last-5, last] if i == 1565 else [last]):
                lap, distance = divmod((tick+1)*3.2, 5000.)
                frames.append(frame(100+i/25, steering=0., speed=80., laps=3+int(lap),
                    distance=distance, fuel_l=60.-3*i*3.2/5000,
                    telemetry_updated=i != 1565 or tick < i, scoring_updated=tick == i,
                    scoring_et=100+tick/25, lap_start_et=99.96+lap*62.5))
        sdk, now = adapter(frames)
        live = LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(sdk.shutdown)
        self.addCleanup(live.formation_archive.close)
        self.addCleanup(live.driving_learning.close)
        live.speech_window_cache = None
        for item in frames:
            now[0] += .04 if item['telemetry_updated'] else .001
            live._tick(sdk)
            if not item['telemetry_updated']:
                self.assertFalse(live.fuel_history)
                self.assertEqual(live.pit_wall.fuel_recheck_at, item['telemetry_et'])
        self.assertEqual(len(live.fuel_history), 1)
        self.assertAlmostEqual(live.fuel_history[0], 3., delta=.01)

    def test_lmu_scoring_alone_cannot_replace_physics_or_break_a_tank_lap(self):
        from test_lmu_irsdk import adapter, frame
        # 25 Hz telemetry and 5 Hz scoring, occasionally delivered separately.
        frames = []
        for i in range(2510):
            delayed = i % 250 == 125 or i == 2500
            last = i - i % 5
            for score in ([last-5, last] if delayed else [last]):
                frames.append(frame(100+i/25, steering=0., speed=50., laps=3+score//2500,
                    distance=score%2500*2+.007*(score%11), fuel_l=60.-3*i/2500,
                    telemetry_updated=not delayed or score < last, scoring_updated=i==score,
                    scoring_et=100+score/25, lap_start_et=100+100*(score//2500)))
        sdk, now = adapter(frames)
        live = LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(sdk.shutdown)
        self.addCleanup(live.formation_archive.close)
        self.addCleanup(live.driving_learning.close)
        live.speech_window_cache = None
        for item in frames:
            now[0] += .04 if item['telemetry_updated'] else .001
            previous = live.samples[-1] if live.samples else None
            live._tick(sdk)
            if not item['telemetry_updated']:
                self.assertIs(live.samples[-1], previous)
        self.assertEqual(list(live.fuel_history), [3.])

    def test_lmu_rate_survives_adapter_without_iRacing_pit_service_flags(self):
        for split in ((), (35,), (275,), (35, 275)):
            with self.subTest(split=split):
                self._lmu_adapter_stop(split)

    def test_lmu_scoring_line_inside_the_pit_lane_preserves_only_measured_flow(self):
        for line in (38, 262):
            with self.subTest(line=line):
                self._lmu_adapter_stop((line,), line)

    def _lmu_adapter_stop(self, split, line=None):
        from test_lmu_irsdk import adapter, frame, car
        frames = []
        for i in range(320):
            pit = 35 <= i < 275
            speed = 0. if 42 <= i < 250 else 12.
            level = 10.+min(max(i-50, 0), 150)*.1
            distance = 1000.+min(i, 42)*.48+max(0, i-250)*.48
            if line is not None:
                anchor = min(line, 42)*.48+max(0, line-250)*.48
                distance = 5000. + (distance-1000.-anchor) + .1
                if i == line:
                    frames.append(frame(100+i/25, steering=0., speed=speed, fuel_l=level, distance=distance-.48,
                        in_pits=True, scoring_et=100+(i-1)/25, scoring_updated=False,
                        scoring_cars=[car(0, 1, distance-.48, pits=True, speed=speed)]))
                laps = 3+int(i >= line)
                distance %= 5000.
                frames.append(frame(100+i/25, steering=0., speed=speed, fuel_l=level, distance=distance,
                    in_pits=pit, laps=laps, telemetry_updated=i != line,
                    scoring_cars=[car(0, 1, distance, laps=laps, pits=pit, speed=speed)]))
                continue
            if i in split:
                frames.append(frame(100+i/25, steering=0., speed=speed, fuel_l=level, distance=distance-.48,
                    in_pits=not pit, scoring_et=100+(i-1)/25, scoring_updated=False,
                    scoring_cars=[car(0, 1, distance-.48, pits=not pit, speed=speed)]))
            frames.append(frame(100+i/25, steering=0., speed=speed, fuel_l=level, distance=distance,
                                in_pits=pit, telemetry_updated=i not in split,
                                scoring_cars=[car(0, 1, distance, pits=pit, speed=speed)]))
        sdk, now = adapter(frames)
        live = LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(sdk.shutdown)
        self.addCleanup(live.formation_archive.close)
        self.addCleanup(live.driving_learning.close)
        live.speech_window_cache = None
        for item in frames:
            now[0] += .04 if item['telemetry_updated'] else .001
            live._tick(sdk)
            if not item['telemetry_updated']:
                self.assertIsNone(live.pit_stop.fuel_rate())
        self.assertEqual(live.game, 'lmu')
        self.assertEqual(live.pit_stop.fuel_rate(), 2.5)
        self.assertEqual(live.pit_knowledge.car(live.identity)['fuel_rate_lps'], 2.5)
        self.assertIsNone(live.pit_stop.last_fill)
        self.assertFalse(live.race_view()['pit_service_supported'])

    def test_lmu_scoring_only_adjustment_never_accepts_held_fuel_or_a_different_lap(self):
        from live_damage import PitStopWatch
        old = sample(100., 4.2, game='lmu', lmu_telemetry_sample_time=100.,
                     lmu_scoring_sample_time=99.8, lmu_scoring_held=False)
        new = dict(old, distance_pct=.2001, lmu_scoring_sample_time=100.,
                   lmu_scoring_updated=True, lmu_telemetry_updated=False)
        for change in ({}, dict(fuel_l=3.99), dict(distance_pct=.3), dict(lap_number=6),
                       dict(lmu_scoring_sample_time=99.7), dict(lmu_scoring_held=True),
                       dict(on_pit_road=True), dict(lmu_telemetry_updated=True),
                       dict(lmu_telemetry_sample_time=101.), dict(lmu_scoring_sample_time=101.)):
            with self.subTest(change=change):
                w = RaceEngineer()
                d = SimpleNamespace(game='lmu', pit_wall=w, pit_stop=PitStopWatch(), pit_loss=PitLossWatch(),
                                    lap_fuel={'at':100.}, _fuel_measured_at=None)
                LiveTelemetry._check_fuel_revision(d, old, dict(new, **change), None)
                self.assertEqual(d.lap_fuel is None, bool(change))
                self.assertEqual(w.fuel_recheck_at is not None, bool(change))

    def test_entry_crossing_expires_the_box_call_and_amount_until_the_next_lap(self):
        from overlay_cards import SessionCards
        from test_overlay_cards import fuel_view
        w = RaceEngineer()
        for t in range(385):
            w.ingest(scoring(t, vehicle(0, t / 100), total_laps=12), 'a', t)
        w.field_timing.entry = .93
        def options(t, pct):
            s = sample(t, pct, fuel_l=2.9, pit_sv_flags=16, pit_sv_fuel=1.)
            v = w.view(s, 3., 3)
            calls = {r['key']:r for r in w.candidates(v, s, {'prepared_fuel':True})}
            return s, v, calls
        s, v, calls = options(384, 3.84)
        box = calls['fuel_critical']
        plan = calls['pit_fuel_plan']
        self.assertEqual(v['pit_entry_in_s'], 9.)
        self.assertEqual(w.report_validity(box, s, fuel_view=v)['status'], 'CURRENT')
        w.ingest(scoring(390, vehicle(0, 3.90), total_laps=12), 'a', 390.)
        early, _, calls = options(390, 3.90)
        plain = calls['fuel_critical']
        self.assertIsNone(plain['fuel_guard']['litres'])
        self.assertEqual(w.report_validity(plain, early)['status'], 'CURRENT')
        for t in (393, 394, 396, 398):
            w.ingest(scoring(t, vehicle(0, t/100), total_laps=12), 'a', t)
            s, v, calls = options(t, t / 100)
            self.assertTrue(v['pit_entry_passed'])
            self.assertEqual(v['fuel_quantity_status'], 'CURRENT')  # the next stop remains calculable
            self.assertFalse(set(calls) & {'fuel_critical', 'pit_fuel_plan', 'pit_fuel_check'})
            for r in (plan, plain):
                self.assertNotEqual(w.report_validity(r, s, fuel_view=v)['status'], 'CURRENT')
        w.ingest(scoring(401, vehicle(0, 4.01), total_laps=12), 'a', 401.)
        self.assertIn('fuel_critical', options(401, 4.01)[2])
        for footer in (True, False):
            cards = SessionCards(footer=footer)
            self.assertEqual(cards.select(fuel_view())['kind'], 'fuel')
            self.assertIsNone(cards.select(fuel_view(10.1, pit_entry_passed=True)))

    def test_a_delayed_box_call_also_stops_when_scoring_is_no_longer_aligned(self):
        w = RaceEngineer()
        w.ingest(scoring(101., vehicle(0, 3.9), total_laps=12), 'a', 101.)
        w.field_timing.entry = .93
        s = sample(101., 3.90, fuel_l=2.9)
        v = w.view(s, 3., 3)
        r = next(x for x in w.candidates(v, s, {}) if x['key']=='fuel_critical')
        self.assertNotEqual(w.report_validity(r, dict(s, distance_pct=.95))['status'], 'CURRENT')
        self.assertNotEqual(w.report_validity(r, dict(s, distance_pct=None))['status'], 'CURRENT')
        late = dict(s, session_time=104., distance_pct=.96)
        self.assertNotIn('fuel_critical', [x['key'] for x in w.candidates(w.view(late, 3., 3), late, {})])

    def test_answers_use_the_same_single_rounded_setting_as_the_pit_wall(self):
        from race_engineer import fuel_advice
        from local_question_answers import wordings
        for verdict, shortage, feasible in (('BORDERLINE', .7, True), ('SHORT', .7, True),
                                            ('SHORT', 8., False), ('SUFFICIENT_IN_OBSERVED_RANGE', 0., True)):
            with self.subTest(verdict=verdict, feasible=feasible):
                # 3.0002 L can be shown as 3.00 L, but must be set to 4 L.
                v = dict(active=True, fuel_to_add_l=3., fuel_next_stop_l=3., fuel_recommended_l=4,
                         fuel_save_feasible=feasible, fuel_finish_shortfall_l=shortage,
                         fuel_evidence={'verdict':verdict}, remaining_laps=4.1, finish_method='LAPS',
                         fuel_quantity_status='CURRENT')
                answer = fuel_advice(v)
                self.assertIn('추가 4.0리터', answer)
                self.assertNotIn('리터가 부족', answer)
                self.assertNotIn('3.0리터', answer)
                self.assertIn('4리터', wordings('fuel_add', {'pit_wall':v})[0][1])
                v.update(fuel_next_stop_full=True, tank_capacity_l=30., fuel_recommended_l=30)
                self.assertIn('가득', fuel_advice(v))
                self.assertNotIn('추가 30', fuel_advice(v))

    def test_finish_advice_never_uses_a_shorter_distance_when_the_no_stop_value_is_missing(self):
        view = dict(active=True, fuel_to_add_l=1., fuel_recommended_l=1, fuel_finish_shortfall_l=2.45,
                    remaining_laps=11.95, fuel_no_stop_longer=True, finish_method='TIMED_ESTIMATE')
        result = fuel_advice(view)
        self.assertNotIn('11.9랩', result)
        self.assertIn('추가 1.0리터', result)
        result = fuel_advice(dict(view, fuel_no_stop_laps=12.97))
        self.assertIn('무정차 완주까지 예상 거리는 약 13.0랩', result)

    def test_estimated_refuelling_is_not_the_finish_only_shortage(self):
        from race_engineer import fuel_advice
        v = dict(active=True, fuel_to_add_l=0., fuel_next_stop_l=0., fuel_recommended_l=0,
                 fuel_finish_shortfall_l=0., remaining_laps=3.2, finish_method='LAPS',
                 fuel_quantity_status='CURRENT')
        self.assertIn('추가 급유가 필요하지 않습니다', fuel_advice(v))
        v.update(fuel_recommended_l=1)
        self.assertIn('추가 1.0리터', fuel_advice(v))

    def test_direct_amount_precedes_explanations_and_preserves_uncertainty(self):
        from race_engineer import measured_answer
        v = dict(active=True, fuel_to_add_l=8.15, fuel_next_stop_l=8.15, fuel_recommended_l=9,
                 fuel_finish_shortfall_l=6., remaining_laps=7.4, finish_method='TIMED_ESTIMATE',
                 fuel_evidence=dict(consumption_range=[3.2, 3.5], observed_laps=5, verdict='BORDERLINE'),
                 fuel_quantity_status='CURRENT')
        answer = measured_answer('strategy', '이번에 몇 리터 넣어?', v)
        self.assertIn('9리터', answer[:35])
        self.assertIn('달라질 수', answer)
        self.assertNotIn('8.2리터', answer)
        self.assertIn('관측', measured_answer('strategy', '급유 계산 근거 자세히', v))
        v.update(fuel_next_stop_full=True, fuel_recommended_l=60, tank_capacity_l=60.)
        self.assertIn('가득', measured_answer('strategy', '급유량 알려줘', v))
        v.update(finish_provisional=True)
        self.assertNotIn('가득', measured_answer('strategy', '급유량 알려줘', v))

    def test_overlay_retains_only_current_litres_through_the_late_lap_change(self):
        from overlay_cards import SessionCards
        from test_overlay_cards import fuel_view
        for footer in (True, False):
            cards = SessionCards(footer=footer)
            data = fuel_view(fuel_recommended_l=22, fuel_quantity_status='CURRENT')
            self.assertIn('22', cards.select(data)['right'])
            data = fuel_view(10.1, fuel_recommended_l=25, fuel_quantity_status='CURRENT')
            data['snapshot']['distance_pct'] = .75
            for p in data['points']:
                p['distance_pct'] += .35
            current = cards.select(data)
            self.assertIn('25', current['right'])
            if footer:
                self.assertIn('추가 25L', current['text'])
            data['session_race']['finish_provisional'] = True
            hidden = cards.select(data)
            self.assertEqual(hidden['right'], '급유량 —')
            self.assertNotIn('25', hidden.get('text', ''))

    def test_setting_card_crosses_the_line_with_live_numbers_and_original_duration(self):
        from overlay_cards import SessionCards
        from test_overlay_cards import fuel_view
        for footer in (True, False):
            cards = SessionCards(footer=footer)
            def crossing(t, lap, pct, actual, recommended):
                data = fuel_view(t, fuel_laps=2.4, fuel_recommended_l=recommended,
                                 fuel_next_stop_l=recommended-.35, fuel_quantity_status='CURRENT')
                data['snapshot'].update(lap_number=lap, distance_pct=pct, pit_sv_flags=16, pit_sv_fuel=actual)
                data['card_window']['lap'] = lap
                for p in data['points']:
                    p['distance_pct'] = (pct-(t-p['session_time'])*.008) % 1.
                return cards.select(data)
            first = crossing(10., 3, .9996, 9, 20)
            self.assertEqual(first['kind'], 'fuel_setting')
            current = crossing(10.1, 4, .0004, 12, 19)
            self.assertEqual(current['expires_at'], first['expires_at'])
            self.assertEqual((current['left'], current['right']), ('설정 12L', '필요 급유 19.0L'))
            self.assertFalse(any(c['kind']=='fuel_setting' for c in cards.pending.values()))
            self.assertIsNone(crossing(10.2, 4, .0012, 19, 19))

    def test_leading_car_has_a_clock_margin_and_never_a_self_margin(self):
        w = RaceEngineer()
        w.ingest(scoring(300, vehicle(0, 3.03)), 'a', 300.)
        w.paces[0] = deque([100.,100.,100.])
        v = w.view(sample(300, 3.03), 3., 4)
        self.assertTrue(v['finish_may_shorten'])
        self.assertEqual(v['finish_own_margin_s'], 0.)
        self.assertEqual(v['finish_boundary'], 'CLOCK')
        self.assertEqual(v['finish_boundary_s'], 3.)

    def test_pre_entry_straight_uses_late_token_once_even_after_a_setting_change(self):
        w = RaceEngineer()
        v = dict(active=True, game='iracing', fuel_to_add_l=15, fuel_laps=.9,
                 fuel_finish_shortfall_l=13., remaining_laps=4.35, fuel_next_stop_l=15,
                 finish_method='TIMED_ESTIMATE', fuel_recommended_l=15, finish_crossing_lap=8,
                 fuel_quantity_status='CURRENT', fuel_next_stop_full=False, pit_entry_in_s=35, own_stops=0)
        def at(t, n, window):
            s = sample(t, 3.65, fuel_l=3.6, brief_workload_in_s=window, pit_sv_flags=16, pit_sv_fuel=n)
            w.observe_fuel_plan(v, s)
            reports = w.candidates(v, s, {'prepared_fuel':True})
            return w.select(reports, s, 'all', cached_audio=True, fit_audio=True)
        for t in range(10):
            at(t, 20, 1.)
        for t in range(10, 13):
            self.assertNotIn('fuel_plan_token', at(t, 19, 6.))
        r = at(13, 19, 6.)
        self.assertEqual(r['token'], '4:True')
        self.assertEqual(r['fuel_plan_token'], '15')
        w.delivered(r, 13., audio_completed=True)
        self.assertIsNone(at(20, 18, 0.))

    def test_timed_number_restarts_after_a_provisional_or_stale_observation(self):
        w = RaceEngineer()
        v = dict(active=True, game='iracing', fuel_to_add_l=15, fuel_laps=.9,
                 fuel_finish_shortfall_l=13., remaining_laps=4.5, fuel_next_stop_l=15,
                 finish_method='TIMED_ESTIMATE', fuel_recommended_l=15, finish_crossing_lap=8,
                 fuel_quantity_status='CURRENT', fuel_next_stop_full=False, pit_entry_in_s=52, own_stops=0)
        def calls(at, update=True, hold=False):
            s = sample(at, 3.5, fuel_l=3.6)
            current = dict(v, finish_provisional=hold)
            if update:
                w.observe_fuel_plan(current, s)
            return {r['key']:r for r in w.candidates(current, s, dict(prepared_fuel=True))}
        for t in range(7):
            calls(t, hold=True)
        self.assertNotIn('pit_fuel_plan', calls(6.1, update=False))
        for t in (7, 8, 9):
            r = calls(t)
            self.assertNotIn('pit_fuel_plan', r)
            self.assertFalse(r['fuel_critical'].get('fuel_plan_token'))
        first = calls(10)
        self.assertEqual(first['pit_fuel_plan']['token'], '15')
        w.delivered(first['pit_fuel_plan'], 10., audio_completed=True)
        self.assertNotIn('fuel_plan_token', calls(11)['fuel_critical'])
        self.assertNotIn('pit_fuel_plan', calls(13, update=False))

    def test_only_full_tank_for_last_stint_warns_of_unattainable_reserve(self):
        w = RaceEngineer()
        w.ingest(scoring(100., vehicle(0, 3.5), tank_capacity_l=16.2, total_laps=8), 'a', 100.)
        s = sample(100, 3.5, fuel_l=2.3)
        v = w.view(s, 4., 4, reserve_laps=.5)
        self.assertEqual(v['stops_needed'], 1)
        self.assertTrue(v['fuel_next_stop_full'])
        self.assertEqual(v['fuel_recommended_l'], 17)
        self.assertEqual(v['fuel_reserve_deficit_l'], 1.5)
        self.assertIsNone(w.view(s, 4., 4, reserve_laps=0.)['fuel_reserve_deficit_l'])
        self.assertIsNone(w.view(dict(s, session_time=120), 4., 4)['fuel_reserve_deficit_l'])

    def test_voice_low_setting_is_one_prepared_integer_with_current_setting_in_text(self):
        w = RaceEngineer()
        w.ingest(scoring(100, vehicle(0, 3.52), total_laps=8), 'a', 100.)
        s = sample(100, 3.52, pit_sv_flags=0, pit_sv_fuel=55., fuel_l=6.)
        v = w.view(s, 4., 4)
        reports = w.candidates(v, s, {'prepared_fuel': True})
        numbers = [r for r in reports if r.get('fuel_plan_stop') and r['key'] != 'fuel_critical']
        self.assertEqual(len(numbers), 1)
        number = numbers[0]
        self.assertEqual(number['speech_specs'], [('phrase', 'pit_fuel_add', {'liters': 14})])
        self.assertTrue(number['prepared_only'])
        self.assertIn('0리터', number['text'])
        self.assertNotIn('0리터', number['spoken_text'])
        self.assertEqual(w.report_validity(number, s)['status'], 'CURRENT')
        for change in (dict(on_pit_road=True), dict(fuel_l=10.), dict(session_state=5),
                       dict(pit_sv_flags=16), dict(track_surface=0), dict(is_replay=True)):
            self.assertNotEqual(w.report_validity(number, dict(s, **change))['status'], 'CURRENT')

    def test_final_correction_requires_stable_changed_amount_and_same_stop(self):
        w = RaceEngineer()
        def reports(at, n, eta, **kw):
            s = sample(at, 4.83, pit_sv_flags=16, pit_sv_fuel=30., fuel_l=2., **kw)
            v = dict(active=True, game='iracing', fuel_to_add_l=n, fuel_laps=.5,
                     fuel_finish_shortfall_l=20., remaining_laps=7.17, fuel_next_stop_l=n,
                     fuel_recommended_l=n, finish_crossing_lap=12, fuel_quantity_status='CURRENT',
                     fuel_next_stop_full=False, pit_entry_in_s=eta, own_stops=0)
            w.observe_fuel_plan(v, s)
            return s, [r for r in w.candidates(v, s, {'prepared_fuel':True}) if r['key']=='pit_fuel_plan']
        s, r = reports(100, 30, 57)
        w.delivered(r[0], 100, audio_completed=True)
        for at, n in [(120, 29), (121, 26), (122, 30), (123, 26), (124, 26), (125, 26)]:
            s, r = reports(at, n, 157-at)
            self.assertIsNone(w.select(r, s, 'all', cached_audio=True, fit_audio=True))
        s, r = reports(126, 26, 31, brake=.8)
        self.assertIsNone(w.select(r, s, 'all', cached_audio=True, fit_audio=True))
        s, r = reports(127, 26, 30)
        update = w.select(r, s, 'all', cached_audio=True, fit_audio=True)
        self.assertEqual(update['token'], '26')
        self.assertTrue(update['fuel_final_update'])
        w.delivered(update, 127, audio_completed=True)
        for at in range(128, 155):
            s, r = reports(at, 22, 157-at)
            self.assertIsNone(w.select(r, s, 'all', cached_audio=True, fit_audio=True))

    def test_white_crossing_after_overall_checker_is_personal_not_global(self):
        for flags, surface, prior, expected in [(2, 3, 16.99, 18), (1, 3, 16.99, 17),
                                                (2, 0, 16.99, 17), (2, 3, 16.71, 17)]:
            with self.subTest(flags=flags, surface=surface, prior=prior):
                wall = RaceEngineer()
                wall.ingest(scoring(100, vehicle(0, prior), state=5, flags=2), 'a', 100.)
                self.assertEqual(wall.final_progress, 17)
                wall.ingest(scoring(101, vehicle(0, 17.001, track_surface=surface),
                                    state=5, flags=flags), 'a', 101.)
                self.assertEqual(wall.final_progress, expected)
                wall.confirm_white_crossing(sample(102, 18.01), 2, sample(101, 17.99))
                self.assertEqual(wall.final_progress, expected)

    def test_live_quantity_withheld_when_stale_off_road_in_pit_or_replayed(self):
        wall = RaceEngineer()
        wall.ingest(scoring(100, vehicle(0, 2.5), total_laps=8), 'a', 100.)
        for change in (dict(session_time=102.01), dict(game='lmu'), dict(run_id='b'),
                       dict(is_replay=True), dict(on_track=False), dict(on_pit_road=True),
                       dict(track_surface=0), dict(track_surface=None), dict(distance_pct=.8)):
            with self.subTest(change=change):
                s = sample(100, 2.5, pit_sv_flags=16, pit_sv_fuel=0., **change)
                view = wall.view(s, 4., 4)
                self.assertIsNone(view['fuel_recommended_l'])
                self.assertIsNone(wall._pit_fuel_litres(view, s))
                self.assertFalse([r for r in wall.candidates(view, s, {}) if r.get('fuel_plan_stop')
                                  or r['key'] == 'pit_fuel_check'])
        s = sample(100, 2.5)
        self.assertEqual(wall.view(s, 4., 4)['fuel_recommended_l'], 20)

    def test_field_cannot_keep_pace_or_pit_evidence_across_driver_or_track_change(self):
        w = RaceEngineer()
        for t in range(401):
            w.ingest(scoring(t, vehicle(0, t/100), vehicle(1, (t+2)/100, name='A')), 'a', t)
        self.assertEqual(len(w.paces[1]), 3)
        w.field_timing.stops.update({k:(26., .965, 10.) for k in (1, 2, 3)})
        w.field_timing._update_transit()
        w.ingest(scoring(401, vehicle(0, 4.01), vehicle(1, 4.03, name='B')), 'a', 401)
        self.assertFalse(w.paces.get(1))
        self.assertIsNone(w.stints[1]['stops'])
        self.assertIsNone(w.field_timing.transit)
        w.field_timing.ingest(scoring(402, vehicle(0, 4.02), track_length_m=4200.), 402, True, {})
        self.assertFalse(w.field_timing.stops)

    def test_stale_scoring_cannot_move_approach_or_front(self):
        timing = FieldTiming()
        for t in range(401):
            race = scoring(t, vehicle(0, t/100), vehicle(1, (t+10)/100))
            timing.ingest(race, t, True, {})
        paces = {i: [100.] * 3 for i in (0, 1)}
        self.assertTrue(timing.front(race, paces, 400))
        timing.ingest(race, 400, True, paces)
        self.assertFalse(timing.front(race, paces, 400))
        self.assertIsNone(timing.cars[0].aligned_phase(400, 100.))

    def test_stop_rates_keep_reserve_bound_and_earlier_long_stint(self):
        p = FuelProfile()
        values = [3., 3.05, 3.01, 3., 2.99]
        self.assertEqual(p.stop_rate(values, 3.05, 10., .3, 70., 2., 4), (3., 'ISOLATED_PEAK'))
        self.assertEqual(p.stop_rate(values, 3.05, 10., .1, 70., 2., 4), (3.05, 'RECENT_MAX'))
        self.assertEqual(p.stop_rate(values, 3.05, 10., .3, 70., 2., 1), (3.05, 'RECENT_MAX'))
        p.long_rates.extend([3.1]*20+[2.8]*5)
        self.assertEqual(p.stop_rate([2.8]*5, 2.8, 37., .3, 115., 2., 3), (3.1, 'LONG_STINT'))
        p.reset()
        self.assertEqual(p.stop_rate([2.8]*5, 2.8, 37., .3, 115., 2., 3), (2.8, 'RECENT_MAX'))

    def test_tiny_negative_line_residual_needs_a_real_forward_crossing(self):
        for at_line, after, valid in [(-.00001, .01, True), (-.003, .01, False), (-.00001, .7, False)]:
            with self.subTest(at_line=at_line, after=after):
                wall = RaceEngineer()
                for t, pos in enumerate([.99, 1., 1.+after]):
                    car = vehicle(0, pos)
                    if t == 1:
                        car['distance_pct'] = at_line
                    wall.ingest(scoring(t, car), 'a', t)
                self.assertEqual(wall.stints[0]['observed_from_start'], valid)

    def test_out_of_car_or_stale_sample_cannot_move_endpoint(self):
        wall = RaceEngineer()
        for t in range(401):
            wall.ingest(scoring(t, vehicle(0, (t+10)/100)), 'a', t)
        for change in (dict(session_time=404), dict(on_track=False), dict(is_replay=True),
                       dict(run_id='b'), dict(on_pit_road=True)):
            v = wall.view(sample(400, 4.1, **change), 3., 3)
            self.assertNotEqual(v.get('finish_estimate_basis'), 'FIELD_TIMING')

    def test_disappeared_scored_leader_with_two_verified_live_front_runners(self):
        wall = RaceEngineer()
        for t in range(531):
            cars = [vehicle(0, t/105, 105., position=4, class_position=4),
                    vehicle(1, (t+40)/100, position=1, class_position=1),
                    vehicle(2, (t+20)/100, position=2, class_position=2),
                    vehicle(3, (t+15)/100, position=3, class_position=3)]
            if t > 500:
                cars[1].update(distance_pct=-1, lap_completed=-1, track_surface=-1)
            wall.ingest(scoring(t, *cars), 'a', t)
        s = sample(530, 530/105, fuel_l=50.)
        v = wall.view(s, 3., 3)
        self.assertEqual(v.get('finish_estimate_basis'), 'FIELD_TIMING')
        self.assertEqual(v['finish_crossing_lap'], 18)
        self.assertNotEqual(v.get('finish_leader_idx'), 1)
        self.assertGreaterEqual(v['finish_field_cars'], 2)
        self.assertIsNone(wall.view(dict(s, session_time=534.), 3., 3)['finish_crossing_lap'])
        wall.race['cars'] = [car for car in wall.race['cars'] if car['idx'] != 1]      # its row is gone altogether
        self.assertEqual(wall.view(s, 3., 3)['finish_crossing_lap'], 18)

    def test_stalled_p1_cannot_override_a_faster_pitted_pair(self):
        wall = RaceEngineer()
        for t in range(551):
            leader = vehicle(1, min(t+46, 570)/100, position=1)
            others = [vehicle(i, (t+offset)/100, position=i) for i, offset in ((2, 12), (3, 10))]
            wall.ingest(scoring(t, vehicle(0, t/105, 105., position=4), leader, *others), 'a', t)
        v = wall.view(sample(550, 550/105, fuel_l=55.), 3., 3)
        self.assertIn(v.get('finish_leader_idx'), (2, 3))

    def test_current_tank_and_fresh_player_distance_use_the_same_instant(self):
        wall = RaceEngineer()
        wall.ingest(scoring(100, vehicle(0, 1.4), total_laps=10), 'a', 100.)
        fresh = wall.view(sample(101, 1.41, fuel_l=4.), 4., 3, .3)
        self.assertEqual(fresh['remaining_laps'], 8.59)
        self.assertEqual(fresh['fuel_to_add_l'], 31.56)
        for p in (1.21, 1.98, 2.4):
            self.assertEqual(wall.view(sample(101, p), 4., 3)['remaining_laps'], 8.6)
        self.assertEqual(wall.view(sample(100, 1.4, run_id='other'), 4., 3)['remaining_laps'], 8.6)

    def test_partial_join_cannot_supply_a_short_lap_but_next_crossing_can_start_one(self):
        for start in (.0021, .01, .029, .4):
            for game in ('iracing', 'lmu'):
                with self.subTest(start=start, game=game):
                    d = SimpleNamespace(fuel_history=deque(maxlen=5), lap_fuel=None, fuel_feedback=deque(maxlen=3),
                                        pit_wall=RaceEngineer(), race_options={}, game=game)
                    for x in [start] + [i/100 for i in range(100) if i/100 > start] + [1.01]:
                        LiveTelemetry._track_fuel(d, sample(x*100, x, game=game, fuel_l=28.-4.*x))
                    self.assertFalse(d.fuel_history)
                    self.assertFalse(d.fuel_feedback)
                    self.assertAlmostEqual(d.lap_fuel['start_fuel'], 24.)
                    for t in range(102, 201):
                        LiveTelemetry._track_fuel(d, sample(t, t/100, game=game, fuel_l=28.-.04*t))
                    self.assertEqual(list(d.fuel_history), [4.])
                    self.assertEqual(len(d.fuel_feedback), 1)
                    self.assertIsNotNone(d.pit_wall.fuel_profile.laps[0])

    def test_line_reconstruction_after_earlier_pit_or_gap_requires_two_good_adjacent_endpoints(self):
        for change, valid in (({}, True), (dict(on_pit_road=True), False), (dict(is_replay=True), False),
                              (dict(fuel_l=None), False), (dict(fuel_l=22.), False), (dict(session_time=97.), False),
                              (dict(track_wetness=3), False), (dict(lap_number=True), False)):
            d = SimpleNamespace(fuel_history=deque(maxlen=5), lap_fuel=None, fuel_feedback=deque(maxlen=3),
                                pit_wall=RaceEngineer(), race_options={}, game='iracing')
            with self.subTest(change=change):
                for t in range(100):
                    s = sample(t, t/100, fuel_l=28.-.04*t, track_wetness=1, on_pit_road=t <= 94)
                    if t==99:
                        s.update(change)
                    LiveTelemetry._track_fuel(d, s)
                LiveTelemetry._track_fuel(d, sample(101, 1.01, fuel_l=23.96, track_wetness=1))
                self.assertFalse(d.fuel_history)
                self.assertEqual(d.lap_fuel['measured'], valid)
                if valid:
                    self.assertAlmostEqual(d.lap_fuel['start_fuel'], 24.)

    def test_slow_fuel_rise_does_not_leave_an_old_saving_report_or_lower_lap_use(self):
        for on_pit in (True, False):
            d = SimpleNamespace(fuel_history=deque([4.], maxlen=5), lap_fuel=None,
                                fuel_feedback=deque([{'lap': 1}], maxlen=3),
                                pit_wall=RaceEngineer(), race_options={}, game='iracing')
            for i in range(60):
                LiveTelemetry._track_fuel(d, sample(10+i/60, 2.+i/6000, fuel_l=4.+.004*i, on_pit_road=on_pit))
            self.assertFalse(d.fuel_feedback)
            self.assertFalse(d.lap_fuel['measured'])
            self.assertFalse(d.lap_fuel['clean'])
            self.assertEqual(list(d.fuel_history), [4.])

    def test_roundoff_at_the_line_requires_a_forward_crossing_and_never_alters_raw_position(self):
        for before, after, valid in ((1., 0., True), (1., .001, True), (.9999, -.00006, True),
                                     (1.00016, .0005, True), (1.003, .0001, False),
                                     (.9999, -.01, False), (.9999, -1., False)):
            with self.subTest(before=before, after=after):
                d = SimpleNamespace(fuel_history=deque(maxlen=5), lap_fuel=None,
                                     fuel_feedback=deque(maxlen=3), pit_wall=RaceEngineer(),
                                     race_options={}, game='iracing')
                for t in range(100):
                    LiveTelemetry._track_fuel(d, sample(t, t/100, fuel_l=28.-.04*t))
                for lap, t, pct, fuel in ((1, 100., before, 24.), (2, 100.05, after, 24.)):
                    s = sample(t, .99, lap_number=lap, distance_pct=pct, fuel_l=fuel)
                    LiveTelemetry._track_fuel(d, s)
                    self.assertEqual(s['distance_pct'], pct)
                self.assertEqual(list(d.fuel_history), [4.] if valid else [])
                if valid:
                    self.assertIsNotNone(d.pit_wall.fuel_profile.laps[0])

    def test_both_ends_use_the_same_line_even_when_the_first_tick_is_late(self):
        for shift in (0., .001, .003):
            wall = RaceEngineer()
            live = SimpleNamespace(fuel_history=deque(maxlen=5), lap_fuel=None, fuel_feedback=deque(maxlen=3),
                                   pit_wall=wall, race_options={}, game='iracing')
            for step in range(401):
                x = step/100 + (shift if (step//100) % 2 else 0.)
                LiveTelemetry._track_fuel(live, sample(step, x, fuel_l=30.-4*x))
            self.assertEqual(list(live.fuel_history), [4.]*4)
            self.assertAlmostEqual(live.lap_fuel['start_fuel'], 14.)

    def test_sector_fuel_is_observed_at_the_same_distance(self):
        # First half costs three litres, last half costs only one litre.
        w = RaceEngineer()
        live = SimpleNamespace(fuel_history=deque(maxlen=5), lap_fuel=None, fuel_feedback=deque(maxlen=3),
                               pit_wall=w, race_options={}, game='iracing')
        for t in range(551):
            n, f = divmod(t, 100)
            amount = 28. - 4*n - (min(50, f)*.06 + max(0, f-50)*.02)
            s = sample(t, t/100, fuel_l=amount, track_wetness=1)
            w.ingest(scoring(t, vehicle(0, t/100), total_laps=8), 'a', t)
            LiveTelemetry._track_fuel(live, s)
        v = w.view(s, 4., 5, reserve_laps=.3)
        self.assertEqual(v.get('fuel_profile_laps'), 5)
        self.assertAlmostEqual(v['fuel_remaining_lap_l'], 1., places=2)
        self.assertEqual(v['fuel_to_add_l'], 5.2)
        self.assertEqual(v['fuel_l_per_lap'], 4.)
        self.assertEqual(v['fuel_reserve_l'], 1.2)
        LiveTelemetry._track_fuel(live, dict(s, session_time=551, track_wetness=3))
        self.assertFalse(live.fuel_history)
        self.assertFalse(w.view(s, 4., 5).get('fuel_profile_laps'))
        w.reset()
        self.assertFalse(w.view(s, 4., 5).get('fuel_profile_laps'))

    def test_round_only_after_the_unrounded_litres_have_been_selected(self):
        w = RaceEngineer()
        w.ingest(scoring(100., vehicle(0, 3.5), total_laps=8), 'a', 100.)
        s = sample(100, 3.5, fuel_l=4.999)
        v = w.view(s, 4., 4)
        self.assertEqual(w._pit_fuel_litres(v, s), 16)
        s['fuel_l'] = 5.
        self.assertEqual(w._pit_fuel_litres(w.view(s, 4., 4), s), 15)


class FillTests(unittest.TestCase):
    """Only a continuous visit with a confirmed completed service can teach a rate."""
    def setUp(self):
        from live_damage import PitStopWatch
        self.watch = PitStopWatch()
        self.wall = RaceEngineer()
        self.wall.ingest(scoring(0, vehicle(0, 3.)), 'a', 0.)

    def visit(self, start=0, changes=None, track=None):
        for i in range(76):
            at = start + i/10
            level = 3. + min(60, max(0, i-8)) * .4 - max(0, i-68) * .01
            s = sample(at, 3., fuel_l=level, on_pit_road=0 < i < 75,
                       track_surface=1 if 5 <= i < 72 else 2,
                       tow_time_s=0., speed_mps=0. if 5 <= i < 72 else 12.,
                       pit_repair_left_s=0., pit_optional_repair_left_s=0.,
                       pit_sv_fuel=22. if i < 4 else 27., pit_sv_flags=16 if i < 69 else 0,
                       pit_service_status=0 if i < 11 else 1 if i < 70 else 2)
            if i % 10 == 0:
                self.wall.ingest(scoring(at, vehicle(0, 3., on_pit_road=s['on_pit_road'])), 'a', at)
            if changes and i in changes:
                if changes[i] is None:
                    continue
                s.update(changes[i])
            if track:
                track(s)
            else:
                self.watch.ingest(s, 60., self.wall)

    def test_tyres_repairs_and_discontinuous_parking_cannot_teach_normal_wait(self):
        for bad in (dict(pit_sv_flags=31), dict(pit_repair_left_s=2.),
                    dict(pit_optional_repair_left_s=3.), dict(pit_repair_left_s=None)):
            with self.subTest(bad=bad):
                self.setUp()
                self.visit(changes={20: bad})
                self.assertIsNone(self.watch.new_timing)
                self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
                self.assertEqual(self.watch.new_timing, dict(gain_l=24.,flow_s=6.))

    def test_tyre_or_repair_flags_already_present_at_entry_exclude_the_wait(self):
        for bad in (dict(pit_sv_flags=31), dict(pit_repair_left_s=1.),
                    dict(pit_optional_repair_left_s=None)):
            with self.subTest(bad=bad):
                self.setUp()
                self.visit(changes={1: bad})
                self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
                self.assertEqual(self.watch.new_timing, dict(gain_l=24., flow_s=6.))

    def test_conflicting_tank_or_service_observation_cancels_live_measurement(self):
        live = LiveTelemetry()
        live.pit_loss.block = {'time': 1., 'laps': 0, 'stall': 0.}
        live.pit_loss.gates = [(1., 1, .96)]
        live._forget_tank()
        self.assertIsNone(live.pit_loss.gates)
        self.assertIsNone(live.pit_loss.block)
        live.pit_loss.gates = [(1., 1, .96)]
        frame = sample(1.1, 2., on_pit_road=True, pit_service_status=1)
        live._check_fuel_revision(frame, dict(frame, pit_service_status=2), None)
        self.assertIsNone(live.pit_loss.gates)

    def test_on_track_corrections_do_not_discard_continuous_pit_timing(self):
        live = LiveTelemetry()
        live._fuel_measured_at = live._fuel_previous_at = None
        frame = sample(520., 5.2, track_wetness=1, tow_time_s=0.)
        for game in ('lmu', 'iracing'):
            live.game = game
            for correction in (dict(track_wetness=2), dict(fuel_l=4.01), dict(distance_pct=.203)):
                with self.subTest(game=game, correction=correction):
                    live.pit_loss.lap_started = 500.
                    live.pit_loss.block = dict(stall=10., time=135., laps=1)
                    live.pit_loss.approach.append((520., 6, .2))
                    live._check_fuel_revision(frame, dict(frame, **correction), None)
                    self.assertEqual(live.pit_loss.lap_started, 500.)
                    self.assertEqual(live.pit_loss.block['stall'], 10.)
                    if 'distance_pct' in correction:
                        self.assertFalse(live.pit_loss.approach)
            for correction in (dict(on_pit_road=True), dict(tow_time_s=5.), dict(lap_number=7),
                               dict(track_surface=0), dict(is_replay=True)):
                live.pit_loss.block = dict(stall=10., time=135., laps=1)
                live._check_fuel_revision(frame, dict(frame, **correction), None)
                self.assertIsNone(live.pit_loss.block)

    def test_same_clock_correction_cannot_teach_a_clean_wait_or_transit(self):
        live = LiveTelemetry()
        frame = sample(2.1, 2., on_pit_road=True, pit_service_status=1, speed_mps=0.,
                       pit_sv_flags=16, pit_sv_fuel=30., pit_repair_left_s=0., pit_optional_repair_left_s=0.)
        for update in (dict(pit_sv_flags=31), dict(pit_optional_repair_left_s=4.),
                       dict(pit_repair_left_s=None), dict(speed_mps=6.), dict(session_state=5)):
            with self.subTest(update=update):
                live.pit_loss.gates = [(1., 1, .96)]
                live.pit_stop._visit = dict(normal_wait=True)
                live._check_fuel_revision(frame, dict(frame, **update), None)
                self.assertIsNone(live.pit_loss.gates)
                self.assertIsNone(live.pit_stop._visit)

    def test_advancing_repair_timer_on_a_held_clock_keeps_only_the_observed_fill(self):
        live = LiveTelemetry()
        live.pit_stop, live.pit_wall = self.watch, self.wall
        def track(s):
            self.watch.ingest(s, 60., self.wall)
            if s['session_time'] == 2.:
                self.assertFalse(self.watch._visit['normal_wait'])
                live._check_fuel_revision(s,dict(s, session_tick=121, pit_optional_repair_left_s=4.-1/60.,
                                                 fuel_l=s['fuel_l']+.04166), None)
        self.visit(changes={20:dict(session_tick=120, pit_optional_repair_left_s=4.)}, track=track)
        self.watch.ingest(sample(7.6,3.,tow_time_s=0.),60.,self.wall)
        self.assertEqual(self.watch.new_timing, dict(gain_l=24.,flow_s=6.))
        self.assertNotIn('wait_s', self.watch.last_fill)

    def test_repair_corrections_still_cancel_a_measurement(self):
        live = LiveTelemetry()
        live._forget_tank()
        s = sample(2., 3., on_pit_road=True, track_surface=1, speed_mps=.0, session_tick=120,
                   pit_sv_fuel=30., pit_sv_flags=16, pit_service_status=1, pit_repair_left_s=5.,
                   pit_optional_repair_left_s=0.)
        step = dict(s, session_tick=121, pit_repair_left_s=4.99)
        for update in (dict(session_tick=120), dict(session_tick=123), dict(pit_service_status=2),
                       dict(pit_repair_left_s=4.), dict(pit_repair_left_s=5.1), dict(pit_repair_left_s=None),
                       dict(pit_optional_repair_left_s=.4), dict(pit_sv_flags=31), dict(speed_mps=.51)):
            with self.subTest(update=update):
                live.pit_stop._visit = dict(normal_wait=False)
                live._check_fuel_revision(s, dict(step,**update), None)
                self.assertIsNone(live.pit_stop._visit)

    def test_a_different_session_cannot_confirm_a_pending_rate(self):
        for change in (dict(run_id='other'), dict(game='lmu'), dict(is_replay=True)):
            with self.subTest(change=change):
                self.setUp()
                self.visit()
                self.watch.ingest(sample(7.6, 3., tow_time_s=0., **change), 60., self.wall)
                self.assertIsNone(self.watch.new_rate)
                self.assertIsNone(self.watch.last_fill)

    def test_other_service_can_show_confirmed_pump_time_without_a_normal_wait(self):
        self.visit(changes={54: dict(pit_sv_flags=31)})
        self.assertNotIn('flow_s', self.watch.last_fill)
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertEqual(self.watch.last_fill['flow_s'], 6.)
        self.assertEqual(self.watch.last_fill['seconds_per_litre'], .25)
        self.assertIsNone(self.watch.last_fill.get('wait_s'))

    def test_short_pre_service_bounce_restarts_wait_but_a_second_stop_cannot_teach_wait(self):
        self.visit(changes={6:dict(speed_mps=.65)})
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertEqual(self.watch.new_timing, dict(gain_l=24., flow_s=6., before_s=.1, after_s=.4))
        self.setUp()
        self.visit(changes={69:dict(speed_mps=1.)})
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertEqual(self.watch.new_timing, dict(gain_l=24., flow_s=6.))

    def test_last_completed_audio_entry_setting_initial_flow_and_tank_are_distinct(self):
        self.wall.delivered(dict(key='pit_fuel_plan', token='23', fuel_plan_stop=(0, 0),
                                 fuel_plan_full=False), 0., audio_completed=True)
        self.visit()
        self.assertEqual(self.watch.last_fill, dict(entry_l=22., start_l=27., gain_l=24., heard_l=23))
        self.assertIsNone(self.watch.fuel_rate())
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertAlmostEqual(self.watch.fuel_rate(), 4.)
        self.assertEqual(self.watch.new_timing, dict(gain_l=24.,flow_s=6.,before_s=.3,after_s=.4))
        self.assertEqual(self.watch.last_fill['flow_s'], 6.)
        self.assertEqual(self.watch.last_fill['seconds_per_litre'], .25)
        self.assertEqual(self.watch.last_fill['wait_s'], .7)
        self.visit(10, {70: dict(pit_service_status=1), 71: dict(pit_service_status=0)})
        self.assertIsNone(self.watch.last_fill)
        self.assertEqual(len(self.watch.rates), 1)

    def test_cannot_learn_from_missing_or_ambiguous_service(self):
        for change in ({i:None for i in range(1, 9)}, {i:None for i in range(16, 22)},
                       {12: dict(is_replay=True)}, {9:dict(pit_sv_flags=0)}, {7:dict(tow_time_s=2.)},
                       {9:dict(speed_mps=6.)}, {14:dict(session_time=1.3)}, {50:dict(fuel_l=None)},
                       {23:dict(pit_service_status=102)}, {34:dict(fuel_l=51.)},
                       {30:dict(pit_service_status=2)}, {3:dict(on_track=False)},
                       {68:dict(track_surface=2)}, {17:dict(pit_sv_fuel=26.)},
                       {70:dict(pit_service_status=1), 71:dict(on_pit_road=False)},
                       {70:dict(pit_service_status=1), 71:dict(pit_service_status=1)},
                       {17:dict(run_id='new')}, {17:dict(game='lmu')}):
            with self.subTest(change=change):
                self.watch.reset()
                self.visit(changes=change)
                self.assertIsNone(self.watch.last_fill)
                self.assertIsNone(self.watch.fuel_rate())

    def test_a_restart_before_flow_can_teach_the_pump_but_not_the_normal_wait(self):
        self.visit(changes={i:dict(pit_service_status=1) for i in (5, 6)})
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertEqual(self.watch.new_timing, dict(gain_l=24., flow_s=6.))
        self.assertEqual(self.watch.fuel_rate(), 4.)

    def test_an_idle_crew_after_confirmed_completion_preserves_wait(self):
        for idle in (71, 72, 74, 75):
            with self.subTest(idle=idle):
                self.setUp()
                self.visit(changes={i:dict(pit_service_status=0) for i in range(idle, 76)})
                self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
                self.assertEqual(self.watch.new_timing, dict(gain_l=24., flow_s=6., before_s=.3, after_s=.4))

    def test_status_pulse_before_any_tank_increase_is_not_a_second_service(self):
        self.visit(changes={5:dict(pit_service_status=1)})
        self.assertEqual(self.watch.last_fill['gain_l'], 24.)
        self.assertIsNone(self.watch.last_fill['heard_l'])
        self.wall.ingest(scoring(8., vehicle(0, 3.1, number='99')), 'a', 8.)
        self.watch.ingest(sample(8., 3.1, tow_time_s=0.), 60., self.wall)
        self.assertIsNone(self.watch.last_fill)

    def test_only_corrected_position_errors_before_flow_are_recoverable(self):
        for code in (100, 101, 102, 103, 104, 105):
            for i in (4, 6, 9, 50):
                with self.subTest(status=code, tick=i):
                    self.setUp()
                    self.visit(changes={i:dict(pit_service_status=code)})
                    self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
                    self.assertEqual(self.watch.fuel_rate(), 4. if code != 105 and i < 9 else None)

    def test_lmu_stationary_flow_only_learns_a_rate_without_iracing_service_or_heard_amount(self):
        for bad in (None, dict(missing_player=True), dict(false_exit=True), dict(lmu_scoring_held=True),
                    dict(speed_mps=9.), dict(fuel_l=None),
                    dict(tow_time_s=1.), dict(fuel_l=3.),
                    dict(on_track=False), dict(is_replay=True), dict(run_id='new'), dict(game='iracing'),
                    dict(lmu_telemetry_sample_time=0.), dict(lmu_telemetry_updated=False), dict(track_surface=1)):
            with self.subTest(bad=bad):
                self.setUp()
                learned = []
                for i in range(85):
                    at = i/10
                    if i % 10 == 0:
                        self.wall.ingest(scoring(at, vehicle(0, 3., on_pit_road=1<=i<80), game='lmu'), 'a', at)
                    s = sample(at, 3., game='lmu', fuel_l=5.+min(max(i-7, 0), 60)*.25,
                               on_pit_road=1<=i<80, speed_mps=0. if 2<=i<76 else 13.,
                               track_surface=2 if 1<=i<80 else 3, lmu_telemetry_updated=True,
                               lmu_telemetry_sample_time=at, lmu_scoring_sample_time=at, lmu_scoring_held=False)
                    if i == 35 and bad:
                        if bad.get('missing_player'):
                            self.wall.ingest(scoring(at, vehicle(1, 3.), game='lmu'), 'a', at)
                        elif bad.get('false_exit'):
                            self.watch.expect_lmu_lane(False)
                        else:
                            s.update(bad)
                    self.watch.ingest(s, 60., self.wall)
                    if self.watch.new_rate is not None:
                        learned.append((i, self.watch.new_rate))
                self.assertIsNone(self.watch.last_fill)
                self.assertEqual(learned, [] if bad else [(81, 2.5)])
                self.assertEqual(self.watch.fuel_rate(), None if bad else 2.5)

    def test_fill_screen_only_reports_a_call_that_finished(self):
        for litres, audible in ((23, True), (20, False), (20, True), (29, True)):
            self.setUp()
            self.wall.delivered(dict(key='pit_fuel_plan', token=str(litres), fuel_plan_stop=(0, 0),
                                     fuel_plan_full=False), 0., audio_completed=audible)
            self.visit()
            self.assertEqual(self.watch.last_fill['heard_l'], litres if audible else None)
            self.assertEqual(self.watch.last_fill['gain_l'], 24.)

    def test_fill_never_inherits_an_earlier_stops_number_or_full_tank_capacity(self):
        for stop,full in (((0, 9), False), ((0, 0), True)):
            self.watch.reset()
            self.wall.delivered(dict(key='pit_fuel_plan', token='60', fuel_plan_stop=stop,
                                     fuel_plan_full=full), 0., audio_completed=True)
            self.visit()
            self.assertIsNone(self.watch.last_fill['heard_l'])

    def test_published_rate_carries_only_a_confirmed_iracing_race_duration(self):
        from unittest.mock import Mock
        noop = SimpleNamespace(ingest=lambda *a: None)
        timing = dict(gain_l=25., flow_s=10.)
        class Completed:
            new_rate, new_timing = 2.5, timing
            def ingest(self, *args):
                return None
        learn = Mock()
        live = SimpleNamespace(lap_sectors=noop, damage=noop, pit_stop=Completed(), pit_wall=self.wall,
                 tyres=noop, formation_records=SimpleNamespace(records=[]), pit_loss=noop, rival_sectors=noop,
                 radio=SimpleNamespace(laps=[]), pit_knowledge=SimpleNamespace(learn=learn), _stint={})
        for game, update, expected in [
                ('iracing', None, 1800.), ('iracing', scoring(0, session_duration_s=21600.), 21600.),
                ('iracing', scoring(0, session_type='Practice'), None),
                ('iracing', scoring(0, session_duration_s=None), None),
                ('iracing', scoring(0, session_duration_s=True), None),
                ('iracing', scoring(0, session_duration_s=float('inf')), None),
                ('iracing', scoring(0, game='lmu'), None), ('lmu', None, None)]:
            with self.subTest(game=game, update=update):
                LiveTelemetry._track_sectors(live, dict(game=game), sample(.1, 3.), update, .1)
                saved = learn.call_args.kwargs['fuel_timing']
                self.assertEqual(saved.get('race_duration_s'), expected)
                self.assertNotIn('race_duration_s', timing)

    def test_rate_publication_continues_when_recent_window_is_full(self):
        from unittest.mock import Mock
        noop = SimpleNamespace(ingest=lambda *a: None)
        learn = Mock()
        live = SimpleNamespace(lap_sectors=noop, damage=noop, pit_stop=self.watch, pit_wall=self.wall,
                 tyres=noop, formation_records=SimpleNamespace(records=[]), pit_loss=noop,
                 radio=SimpleNamespace(laps=[]), pit_knowledge=SimpleNamespace(learn=learn), _stint={})
        self.watch.rates.extend([2.] * 5)
        self.wall.delivered(dict(key='pit_fuel_plan', token='23', fuel_plan_stop=(0, 0),
                                 fuel_plan_full=False), 0., audio_completed=False)
        self.visit(track=lambda s: LiveTelemetry._track_sectors(live, {}, s, None, s['session_time']))
        # Wait for an advancing road sample before committing a new flow
        # rate. An exit correction can otherwise escape into saved data.
        learn.assert_not_called()
        LiveTelemetry._track_sectors(live, {}, sample(7.6, 3., tow_time_s=0.), None, 7.6)
        LiveTelemetry._track_sectors(live, {}, sample(7.7, 3., tow_time_s=0.), None, 7.7)
        self.assertEqual(len(self.watch.rates), 5)
        learn.assert_called_once()
        self.assertAlmostEqual(learn.call_args.kwargs['fuel_rate_lps'], 4.)
        self.assertEqual(learn.call_args.kwargs['fuel_timing'], dict(gain_l=24.,flow_s=6.,before_s=.3,after_s=.4))
        self.assertIsNone(self.watch.last_fill['heard_l'])

    def test_an_exit_correction_cannot_publish_a_service_rate(self):
        self.watch.rates.extend([2.] * 5)
        self.visit()
        self.watch.revoke_visit()
        self.watch.ingest(sample(7.6, 3., tow_time_s=0.), 60., self.wall)
        self.assertFalse(self.watch.last_fill)
        self.assertIsNone(self.watch.new_rate)
        self.assertEqual(list(self.watch.rates), [2.] * 5)


class FuelDeliveryTests(unittest.TestCase):
    def setUp(self):
        import base64
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from test_race_engineer import PitWallIntegrationTests
        from voice_alerts import IDS
        from voice_coach import register_voice_routes
        self.fixture = f = PitWallIntegrationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.race = scoring(101., vehicle(0, 3.5), total_laps=8)
        f.sample.update(sample(101., 3.5, fuel_l=4.2, pit_sv_flags=16, pit_sv_fuel=1.))
        f.sample.pop('run_id')
        f.live.ingest(f.live.identity, f.sample, f.race)
        f.live.fuel_history.clear()
        f.live.fuel_history.extend([2.] * 3)
        self.alerts = dict.fromkeys(IDS['pitwall'], False)
        self.alerts.update(fuel_plan=True, fuel_critical=True)
        cache = f.coach.fixed_audio
        cache.cached = lambda role, text: True
        cache.read_prepared = lambda *args, **kwargs: base64.b64encode(b'ID3'+b'x'*512).decode()
        app = FastAPI()
        register_voice_routes(app, f.coach, None, None, None, None)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.path = '/api/live-coach/reports'

    def prepare(self):
        r = self.client.post(self.path, json={'alerts': self.alerts, 'speak': True}).json()
        self.assertIsNotNone(r['report'], r['pit_wall'])
        self.assertTrue(r['report']['audio_base64'])
        self.assertEqual(r['report']['fuel_guard']['litres'], 6)
        self.assertIn('6리터', r['report']['spoken_text'])
        self.assertNotIn('1리터', r['report']['spoken_text'])
        self.fixture.speech.synthesize.assert_not_called()
        return self.path + '/' + r['report']['note']['id']

    def test_measured_fuel_reply_rechecks_pit_entry_after_synthesis(self):
        from voice_coach import Utterance
        import asyncio
        f = self.fixture
        def render(*args):
            f.live.ingest(f.live.identity, dict(f.sample, session_time=101.2, on_pit_road=True))
            return 'old_number'
        with patch.object(f.coach, 'synthesize_answer', side_effect=render) as synth:
            reply = asyncio.run(f.coach.utterance(Utterance(text='이번 피트 급유 몇 리터야?', speak=True)))
        synth.assert_called_once()
        self.assertFalse(reply['audio_base64'])
        self.assertIn('다시', reply['warning'])

    def test_same_recommendation_cannot_validate_a_changed_saving_target(self):
        import asyncio
        from voice_coach import Utterance
        f = self.fixture
        first = f.live.context()
        first['pit_wall'].update(fuel_save_target_l_per_lap=1.92, fuel_save_mode='finish')
        after = dict(first, pit_wall=dict(first['pit_wall'], fuel_save_target_l_per_lap=1.85))
        with patch.object(f.coach, 'capture_context', return_value=first), \
                patch.object(f.live, 'context', return_value=after), \
                patch.object(f.coach, 'synthesize_answer', return_value='old_target') as synth:
            reply = asyncio.run(f.coach.utterance(Utterance(text='연료 절약 목표 얼마야?', speak=True)))
        self.assertIn('1.92리터', synth.call_args.args[0])
        self.assertFalse(reply['audio_base64'])

    def test_a_stable_direct_question_is_playable(self):
        import asyncio
        from voice_coach import Utterance
        f = self.fixture
        with patch.object(f.coach, 'synthesize_answer', return_value='new_number'):
            reply = asyncio.run(f.coach.utterance(Utterance(text='급유 몇 리터야?', speak=True)))
        self.assertEqual(reply['audio_base64'], 'new_number')
        self.assertEqual(reply['fuel_guard']['litres'], 6)

    def test_invalid_plan_does_not_suggest_a_quantity_or_saving_target(self):
        from race_engineer import measured_answer
        from local_question_answers import wordings
        f = self.fixture
        for status in ('RECHECK', 'CLOSED', 'IN_PIT'):
            context = f.live.context()
            view = context['pit_wall']
            view.update(fuel_quantity_status=status, fuel_save_target_l_per_lap=1.9)
            for question in ('급유량 알려줘', '절약 목표 얼마야'):
                self.assertNotIn('리터', measured_answer('strategy', question, view))
            for topic in ('fuel_add', 'fuel_save', 'fuel_finish'):
                self.assertEqual(wordings(topic, context), [])

    def test_valid_now_cannot_be_acknowledged_after_pit_entry(self):
        path = self.prepare()
        self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(self.path+'/another/fuel-current').json()['current'])
        f = self.fixture
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.1, on_pit_road=True))
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
        self.assertNotIn('pit_fuel_plan', f.live.pit_wall.reported)

    def test_playback_cannot_start_an_expiring_number_but_a_heard_number_can_complete(self):
        f = self.fixture
        original = f.live.race_view
        eta = 6.3
        def read(**kwargs):
            return dict(original(**kwargs), pit_entry_in_s=eta)
        with patch.object(f.live, 'race_view', side_effect=read):
            path = self.prepare()
            self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
            guard = f.coach.pending_report['decision']['fuel_guard']
            self.assertAlmostEqual(guard['entry_at'], 107.3)
            eta = 5.99
            self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
            # A clip which already started can finish until the approach changes.
            self.assertTrue(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])

    def test_broken_optional_litre_audio_does_not_consume_or_hide_the_box_call(self):
        f = self.fixture
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.1, fuel_l=1.9))
        audio = f.coach.fixed_audio
        original = audio.read_prepared
        def read(role, text):
            if '리터' in text:
                raise ValueError('unreadable quantity')
            return original(role, text)
        with patch.object(audio, 'read_prepared', side_effect=read):
            data = self.client.post(self.path, json={'alerts': self.alerts, 'speak': True}).json()
        report = data['report']
        self.assertIsNotNone(report)
        self.assertEqual(len(report['audio_parts']), 1)
        self.assertIn('피트', report['spoken_text'])
        self.assertNotIn('리터', report['spoken_text'])
        self.assertIsNone(report['fuel_guard']['litres'])
        path = self.path + '/' + report['note']['id']
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.2, fuel_l=1.89, pit_sv_fuel=8.))
        self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        self.assertTrue(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
        self.assertIn('fuel_critical', f.live.pit_wall.reported)
        self.assertNotIn('pit_fuel_plan', f.live.pit_wall.reported)
        f.speech.synthesize.assert_not_called()

    def test_missing_number_keeps_only_the_original_approach_lease(self):
        f = self.fixture
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.1, fuel_l=1.9))
        audio = f.coach.fixed_audio
        with patch.object(audio, 'cached', side_effect=lambda role, text: '리터' not in text):
            item = self.client.post(self.path, json={'alerts': self.alerts, 'speak': True}).json()['report']
        self.assertIn('피트', item['spoken_text'])
        self.assertNotIn('리터', item['spoken_text'])
        self.assertIsNone(item['fuel_guard']['litres'])
        path = self.path + '/' + item['note']['id']
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.2, fuel_l=1.89, pit_sv_fuel=8.))
        self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.3, fuel_l=1.89, on_pit_road=True))
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.4, fuel_l=1.89))
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
        self.assertNotIn('pit_fuel_plan', f.live.pit_wall.reported)

    def prepare_box_only(self):
        f = self.fixture
        self.alerts['fuel_plan'] = False
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.1, fuel_l=1.9))
        item = self.client.post(self.path, json={'alerts': self.alerts, 'speak': True}).json()['report']
        self.assertIn('피트', item['spoken_text'])
        self.assertNotIn('리터', item['spoken_text'])
        self.assertIsNone(item['fuel_guard']['litres'])
        return self.path + '/' + item['note']['id']

    def test_box_without_litres_rechecks_the_latest_need_before_start_and_ack(self):
        f = self.fixture
        path = self.prepare_box_only()
        v = f.live.race_view(**f.live.race_options)
        self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        # The order is still positive for reserve, but a stop is no longer required.
        with patch.object(f.live, 'race_view', return_value=dict(v, fuel_finish_shortfall_l=0.)) as read:
            self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
            self.assertFalse(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
        self.assertGreaterEqual(read.call_count, 2)
        self.assertNotIn('fuel_critical', f.live.pit_wall.reported)

    def test_setting_dials_do_not_cancel_a_box_call_without_litres(self):
        f = self.fixture
        path = self.prepare_box_only()
        for t, setting in ((101.2, 6.), (101.3, 7.)):
            f.live.ingest(f.live.identity, dict(f.sample, session_time=t, fuel_l=1.89, pit_sv_fuel=setting))
            self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        self.assertTrue(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
        self.assertIn('fuel_critical', f.live.pit_wall.reported)
        self.assertNotIn('pit_fuel_plan', f.live.pit_wall.reported)

    def test_box_only_still_dies_on_a_transient_pit_or_tow_before_ack(self):
        for change in (dict(on_pit_road=True), dict(tow_time_s=10.), dict(is_replay=True)):
            with self.subTest(change=change):
                f = self.fixture
                path = self.prepare_box_only()
                f.live.ingest(f.live.identity, dict(f.sample, session_time=101.2, fuel_l=1.89, **change))
                f.live.ingest(f.live.identity, dict(f.sample, session_time=101.3, fuel_l=1.89))
                self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
                self.assertFalse(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])

    def test_new_fuel_history_invalidates_original_plan(self):
        path = self.prepare()
        self.fixture.live.fuel_history.append(2.7)
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(path+'/ack').json()['accepted'])

    def test_same_timestamp_veto_survives_recovery_without_consuming_the_plan(self):
        f = self.fixture
        path = self.prepare()
        n = len(f.live.samples)
        old = f.live.samples[-1]
        for change in (dict(pit_sv_fuel=8.), dict(pit_sv_fuel=1.)):
            f.live.ingest(f.live.identity, dict(f.sample, **change))
            view = f.live.race_view()
            self.assertEqual(len(f.live.samples), n)
            self.assertIs(f.live.samples[-1], old)
            self.assertEqual(view['fuel_quantity_status'], 'RECHECK')
            self.assertIsNone(view['fuel_recommended_l'])
            self.assertTrue(f.live.spotter_status()['radio']['fuel_recheck'])
            self.assertTrue(f.live.report_context()['snapshot']['fuel_recheck'])
            self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.1))
        self.assertEqual(f.live.race_view()['fuel_quantity_status'], 'CURRENT')
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(path+'/ack', json={'audio_completed': True}).json()['accepted'])
        self.assertNotIn('pit_fuel_plan', f.live.pit_wall.reported)
        self.assertEqual(list(f.live.fuel_history), [2.]*3)

    def test_transient_setting_change_before_ack_permanently_cancels_the_old_number(self):
        path = self.prepare()
        f = self.fixture
        for t, litres in ((101.1, 8.), (101.2, 1.)):
            f.live.ingest(f.live.identity, dict(f.sample, session_time=t, pit_sv_fuel=litres))
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertFalse(self.client.post(path+'/ack', json={'audio_completed': True}).json()['accepted'])
        self.assertEqual(f.live.race_view()['fuel_recommended_l'], 6)

    def test_repeated_line_correction_retracts_exactly_one_lap_and_keeps_previous_age(self):
        f = self.fixture
        f.live.fuel_history.clear()
        for t in range(201):
            s = dict(f.sample, session_time=102.+t, lap_number=5+t//100, lap_completed=4+t//100,
                     distance_pct=t%100/100., fuel_l=22.-t*.02)
            f.live.ingest(f.live.identity, s)
        self.assertEqual(list(f.live.fuel_history), [2., 2.])
        for _ in range(2):
            f.live.ingest(f.live.identity, dict(s, fuel_l=16.))
        self.assertEqual(list(f.live.fuel_history), [2.])
        self.assertEqual(f.live._fuel_measured_at, 202.)
        self.assertEqual(len(f.live.fuel_feedback), 1)
        self.assertFalse(f.live.pit_wall.fuel_profile.laps)

    def test_repeat_physics_is_not_a_correction_and_the_unchanged_plan_can_complete(self):
        f = self.fixture
        s = dict(f.sample, session_time=101.1, session_tick=6066)
        f.live.ingest(f.live.identity, s)
        path = self.prepare()
        for change in ({}, dict(session_tick=6067, distance_pct=.50018, fuel_l=4.198)):
            f.live.ingest(f.live.identity, dict(s, **change))
            self.assertEqual(f.live.race_view()['fuel_quantity_status'], 'CURRENT')
            self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
        self.assertTrue(self.client.post(path+'/ack', json={'audio_completed': True}).json()['accepted'])

    def test_driver_or_player_slot_change_cannot_keep_another_tank_or_pit_call(self):
        f = self.fixture
        for i, (idx, extra) in enumerate(((0, dict(number='201')), (1, dict(number='201')))):
            with self.subTest(idx=idx):
                w = f.live.pit_wall
                f.live.fuel_history.extend([2.]*3)
                w.delivered(dict(key='pit_fuel_plan', token='6', fuel_plan_stop=(0, 0),
                                 fuel_plan_full=False), 101., audio_completed=True)
                t = 101.2+i
                f.live.ingest(f.live.identity, dict(f.sample, session_time=t),
                              scoring(t, vehicle(idx, 3.5, **extra), player_idx=idx, total_laps=8))
                self.assertFalse(f.live.fuel_history)
                self.assertFalse(f.live.fuel_feedback)
                self.assertIsNone(f.live.race_view()['fuel_recommended_l'])
                self.assertNotIn('pit_fuel_plan', w.reported)

    def test_conflicting_held_samples_veto_only_the_affected_evidence(self):
        f = self.fixture
        for i, change in enumerate((dict(on_pit_road=True), dict(is_replay=True), dict(on_track=False),
                                    dict(fuel_l=None), dict(fuel_l=5.), dict(tow_time_s=10.),
                                    dict(lap_number=5), dict(distance_pct=.1), dict(session_flags=1))):
            with self.subTest(change=change):
                s = dict(f.sample, session_time=101.02 + i*.05)
                f.live.ingest(f.live.identity, s)
                self.assertEqual(f.live.race_view()['fuel_quantity_status'], 'CURRENT')
                f.live.ingest(f.live.identity, dict(s, **change))
                self.assertEqual(f.live.race_view()['fuel_quantity_status'], 'RECHECK')
                self.assertIsNone(f.live.race_view()['fuel_recommended_l'])
                self.assertEqual(list(f.live.fuel_history), [2.]*3)

    def test_scoring_only_owner_correction_invalidates_history_until_fresh_scoring(self):
        f = self.fixture
        path = self.prepare()
        f.live.ingest(f.live.identity, dict(f.sample), scoring(101., vehicle(0, 3.5, number='202')))
        self.assertFalse(f.live.fuel_history)
        f.live.ingest(f.live.identity, dict(f.sample, session_time=101.2))
        self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])
        self.assertIsNone(f.live.race_view()['fuel_recommended_l'])
        self.assertFalse(self.client.post(path+'/ack', json={'audio_completed': True}).json()['accepted'])

    def test_validation_and_ack_do_not_rebuild_recent_history(self):
        f = self.fixture
        with patch.object(f.live, '_recent_samples', wraps=f.live._recent_samples) as recent:
            path = self.prepare()
            self.assertTrue(self.client.post(path+'/fuel-current').json()['current'])
            self.assertTrue(self.client.post(path+'/ack', json={'audio_completed':True}).json()['accepted'])
            self.assertEqual(recent.call_count, 1)
            self.assertFalse(self.client.post(path+'/fuel-current').json()['current'])


if __name__ == '__main__':
    unittest.main()
