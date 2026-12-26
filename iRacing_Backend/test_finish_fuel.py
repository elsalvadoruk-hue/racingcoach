import copy
import math
import unittest
from collections import deque

import radio_phrases
from instant_answers import instant_answer
from race_engineer import RaceEngineer
from test_race_engineer import race_fixture

LAP_S, USE = 100., 2.5


class TimedFinishTests(unittest.TestCase):
    """A timed race: the leader's first crossing after the clock runs out ends it; the player finishes at his next crossing."""

    def setUp(self):
        self.race = race_fixture()
        self.race.update(total_laps=None, session_duration_s=2700., tank_capacity_l=100.)
        self.wall = RaceEngineer()
        self.wall.ingest(self.race, 'timed', 0)
        self.wall.paces = {i: deque([LAP_S] * 3) for i in range(3)}

    def at(self, time_left, own_pct, leader_pct, fuel=30., lap=10, **snapshot):
        race = copy.deepcopy(self.race)
        race['time_remaining_s'] = time_left
        race['cars'][0].update(lap_completed=lap, distance_pct=leader_pct)          # the overall leader
        race['cars'][1].update(lap_completed=lap, distance_pct=own_pct)             # the player
        race['cars'][2].update(lap_completed=lap, distance_pct=(own_pct - .3) % 1)
        self.wall.race = race
        return {'session_time': 2700. - time_left, 'session_time_remaining_s': time_left, 'run_id': 'timed', 'lap_number': lap + 1,
                'distance_pct': own_pct, 'fuel_l': fuel, 'speed_mps': 60., 'brake': 0., 'steering_rad': 0., 'on_pit_road': False,
                'session_flags': 0, **snapshot}

    def view(self, *args, **kwargs):
        s = self.at(*args, **kwargs)
        return self.wall.view(s, USE, 3), s

    def test_pit_stop_with_stale_scored_leader_does_not_add_a_fuel_lap(self):
        self.race['game'] = 'iracing'
        sample = self.at(559.7667, .59219259, .08073, fuel=2.338697, lap=12)
        self.wall.race['cars'][0].update(lap_completed=13, class_id=2, position=1)
        self.wall.race['cars'][2].update(lap_completed=13, distance_pct=.33118, class_id=2, position=2)
        self.wall.paces = {0: deque([111.319, 113.393, 112.419]), 1: deque([119.8093, 119.5394, 119.9489]),
                           2: deque([111.123, 113.698, 112.4])}
        self.wall.race_at = sample['session_time']
        view = self.wall.view(sample, 3.992, 5, reserve_laps=.3, fuel_save_mode='reserve')
        self.assertEqual(view['finish_crossing_lap'], 18)
        self.assertEqual(self.wall._pit_fuel_litres(view, sample), 21)
        self.assertLess(view['fuel_next_stop_l'], 21)

    def test_laps_to_the_flag_follow_the_leader_and_the_margins_are_measured(self):
        # 950 s left. The leader is at 0.20 of his lap: 9.7 laps at the buzzer, so he finishes 30 s after it.
        # The player is at 0.50: when the leader finishes he is at 10.3, so he drives to the end of his eleventh lap from here.
        view, _ = self.view(950., .50, .20)
        self.assertEqual((view['finish_method'], view['finish_laps_to_go'], view['remaining_laps']), ('TIMED_ESTIMATE', 11, 10.5))
        self.assertEqual((view['finish_leader_margin_s'], view['finish_own_margin_s']), (30., 30.))
        self.assertFalse(view['finish_may_extend'] or view['finish_may_shorten'])
        self.assertIsNone(view['fuel_next_stop_longer_l'])

    def test_a_leader_about_to_cross_just_after_the_clock_may_add_a_lap(self):
        # The leader would cross 4 s after the clock: a little faster and he crosses before it, and the race runs a lap longer.
        view, _ = self.view(946., .20, .50)
        self.assertEqual((view['finish_leader_margin_s'], view['finish_may_extend'], view['finish_may_shorten']), (4., True, False))
        # Even the longer race fits in the 30 L already on board.
        self.assertEqual(view['fuel_next_stop_longer_l'], 0.)
        view, _ = self.view(946., .20, .50, fuel=12.)
        self.assertGreater(view['fuel_to_add_l'], 0.)
        self.assertEqual(view['fuel_next_stop_longer_l'], round(view['fuel_to_add_l'] + USE, 2))

    def test_the_player_just_ahead_of_the_leader_at_the_flag_may_save_a_lap(self):
        # The player crosses 5 s before the leader takes the flag and so has a whole lap more: if the leader catches him, a lap less.
        view, _ = self.view(950., .25, .20)
        self.assertEqual((view['finish_own_margin_s'], view['finish_may_shorten'], view['finish_may_extend']), (5., True, False))
        self.assertEqual(view['finish_laps_to_go'], 11)

    def test_overall_leader_uses_his_own_crossing_without_an_extra_lap(self):
        self.race['player_idx'] = 0
        for pace, time_left, pct in [(99., 323., .51), (99., 529., .11),
                                     (107., 529., .11), (100., 950., .2)]:
            with self.subTest(pace=pace, time_left=time_left, pct=pct):
                self.wall.paces[0] = deque([pace] * 3)
                crossings = math.floor(time_left / pace + pct) + 1
                view, _ = self.view(time_left, pct, pct, fuel=5.)
                self.assertEqual(view['finish_total_laps'], 10 + crossings)
                self.assertEqual(view['remaining_laps'], round(crossings - pct, 2))
                self.assertEqual(view['fuel_finish_shortfall_l'], round((crossings - pct) * USE - 5., 2))

    def test_overall_leader_has_no_independent_player_crossing_uncertainty(self):
        self.race['player_idx'] = 0
        view, _ = self.view(950., .2, .2, fuel=5.)
        self.assertFalse(view['finish_may_extend'] or view['finish_may_shorten'])
        self.assertIsNone(view['fuel_next_stop_longer_l'])
        # The leader/clock boundary can still add a lap.
        view, _ = self.view(946., .5, .5, fuel=5.)
        self.assertTrue(view['finish_may_extend'])

    def test_overall_leader_does_not_assume_a_stop_for_a_rounding_only_shortfall(self):
        self.race['player_idx'] = 0
        self.wall.paces[0] = deque([99.] * 3)
        self.wall.auto_pit_loss_s = 40.
        self.wall.stints[0] = {'since': 0, 'stops': 0}
        view, _ = self.view(323., .51, .51, fuel=9.)
        self.assertIsNone(view['finish_leader_stop_s'])  # 3.49 laps * 2.5 L < 9 L
        self.assertEqual(view['finish_total_laps'], 14)

    def test_overall_leaders_assumed_stop_is_not_added_to_his_progress_twice(self):
        self.race['player_idx'] = 0
        self.wall.auto_pit_loss_s = 40.
        self.wall.stints[0] = {'since': 0, 'stops': 0}
        view, _ = self.view(950., .2, .2, fuel=5.)
        self.assertEqual(view['finish_leader_stop_s'], 40.)
        self.assertEqual(view['finish_total_laps'], 20)
        self.assertEqual(view['remaining_laps'], 9.8)

    def test_a_different_cars_real_crossing_offset_is_preserved(self):
        for delta, crossings in [(-1e-10, 10), (0., 10), (1e-10, 11)]:
            with self.subTest(delta=delta):
                view, _ = self.view(950., .2 + delta, .2)
                self.assertEqual(view['finish_total_laps'], 10 + crossings)

    def test_lap_limited_and_lapped_multiclass_finishes_keep_their_rules(self):
        self.race.update(total_laps=20, session_duration_s=None)
        self.race['cars'][0]['class_id'] = 99
        self.wall.paces[1] = deque([120.] * 3)
        sample = self.at(950., .5, .2)
        self.wall.race['cars'][1]['lap_completed'] = 8
        view = self.wall.view(sample, USE, 3)
        self.assertEqual((view['finish_method'], view['remaining_laps']), ('LEADER_FINISH_ESTIMATE', 8.5))

    def test_a_leader_still_to_pit_finishes_later_by_our_pit_loss(self):
        # 2026-10-21 (the driver's decision): the leader's stop after the fuel call moved the finish by
        # a lap. With our car needing a stop and the leader seen from the start without one, the leader
        # is taken to lose what our stop loses: here 40 s carries him past the clock by a lap more.
        self.wall.auto_pit_loss_s = 40.
        for car in self.race['cars']:                             # seen from the start, no stops yet
            self.wall.stints[car['idx']] = {'since': 0, 'stops': 0}
        view, _ = self.view(946., .20, .50, fuel=5.)
        self.assertEqual(view['finish_leader_stop_s'], 40.)
        self.assertEqual(view['finish_laps_to_go'], 11)              # 10 without the leader's stop
        # Fuel to the finish: no stop of ours, so no stop assumed for the leader either.
        view, _ = self.view(946., .20, .50, fuel=60.)
        self.assertIsNone(view['finish_leader_stop_s'])
        self.assertEqual(view['finish_laps_to_go'], 10)
        # The leader in the pits now, or a leader whose stops are unknown: nothing assumed.
        self.race['cars'][0]['on_pit_road'] = True
        view, _ = self.view(946., .20, .50, fuel=5.)
        self.assertIsNone(view['finish_leader_stop_s'])
        self.race['cars'][0]['on_pit_road'] = False
        self.wall.stints[self.race['cars'][0]['idx']]['stops'] = None
        view, _ = self.view(946., .20, .50, fuel=5.)
        self.assertIsNone(view['finish_leader_stop_s'])

    def reports(self, *args, **kwargs):
        view, s = self.view(*args, **kwargs)
        return {r['key']: r for r in self.wall.candidates(view, s, {})}, view

    def test_the_last_stop_is_called_as_one_number_of_litres(self):
        reports, view = self.reports(946., .20, .50, fuel=5.5)       # two laps and a bit in the tank, 9.8 to go, half a lap in reserve
        plan = reports['pit_fuel_plan']
        self.assertEqual(view['fuel_to_add_l'], 20.25)
        # One number: include the configured reserve, then round litres up.
        self.assertEqual((plan['speech_text'], 'speech_parts' in plan), ('급유는 21리터입니다.', False))
        self.assertEqual((plan['engineer'], plan['priority']), ('strategy', 2))
        sure, _ = self.reports(950., .50, .20, fuel=5.5)
        self.assertEqual(sure['pit_fuel_plan']['speech_text'], '급유는 22리터입니다.')
        self.assertNotIn('pit_fuel_plan', self.reports(950., .50, .20, fuel=20.)[0])      # not near the stop yet

    def test_a_full_tank_names_the_maximum_addition_setting(self):
        self.race['tank_capacity_l'] = 30.
        reports, view = self.reports(2500., .50, .20, fuel=5.5, lap=1)
        self.assertTrue(view['fuel_next_stop_full'])
        self.assertEqual(reports['pit_fuel_plan']['speech_text'], '급유 설정은 30리터입니다. 가득 채워야 합니다.')

    def test_the_pit_window_opens_when_one_stop_reaches_the_flag(self):
        self.race['tank_capacity_l'] = 30.
        far, view = self.reports(2500., .50, .20, fuel=28., lap=1)
        self.assertNotIn('pit_window', far)                           # a full tank would not reach the flag yet
        self.assertTrue(view['fuel_next_stop_full'])
        near, view = self.reports(700., .50, .20, fuel=12., lap=8)
        self.assertEqual(near['pit_window']['speech_text'], '지금부터는 한 번 급유로 끝까지 갑니다.')
        self.assertEqual((view['stops_needed'], view['fuel_next_stop_full']), (1, False))

    def test_a_tank_that_only_just_reaches_must_be_run_down_before_the_stop(self):
        # 10.5 laps to go, 1.6 in the tank at mid-lap: the last possible stop is a lap and a half away and leaves
        # nine laps. A 23 litre tank holds 9.2 laps: one stop, but only from there. With the half lap of reserve
        # counted, the old sum asked for a second stop.
        self.race['tank_capacity_l'] = 23.
        reports, view = self.reports(950., .50, .20, fuel=4.)
        self.assertEqual((view['stops_needed'], view['fuel_run_dry'], view['fuel_next_stop_full']), (1, True, True))
        self.assertEqual(reports['pit_two']['speech_parts'], ['두 랩 안에 피트합니다.', '연료를 끝까지 쓰고 들어와야 합니다.'])
        # A bigger tank reaches from a lap sooner as well: nothing to add.
        self.race['tank_capacity_l'] = 30.
        reports, view = self.reports(950., .50, .20, fuel=4.)
        self.assertEqual((view['stops_needed'], view['fuel_run_dry']), (1, False))
        self.assertNotIn('speech_parts', reports['pit_two'])
        # Too small even from the last possible stop: two stops, as before.
        self.race['tank_capacity_l'] = 20.
        self.assertEqual(self.view(950., .50, .20, fuel=4.)[0]['stops_needed'], 2)

    def test_the_box_call_says_when_in_the_lap_it_applies(self):
        early, _ = self.reports(950., .05, .20, fuel=2.6)            # just over a lap left at the start of the lap
        self.assertEqual(early['fuel_critical']['speech_parts'][0], '이번 랩 끝나고 피트합니다.')
        self.assertIn('리터', early['fuel_critical']['speech_parts'][1])
        late, _ = self.reports(880., .80, .20, fuel=.8)
        self.assertEqual(late['fuel_critical']['speech_parts'][0], '이번 랩에 피트 들어오세요.')

    def test_a_lap_more_is_only_reported_when_it_leaves_the_tank_short(self):
        view, s = self.view(950., .50, .20)
        self.wall.candidates(view, s, {})
        self.assertEqual(self.wall.finish_seen['said'], 21)
        view, s = self.view(930., .80, .75)                           # the leader now makes it across before the clock
        self.assertEqual(view['finish_total_laps'], 22)
        self.assertNotIn('finish_laps', {r['key'] for r in self.wall.candidates(view, s, {})})   # only just changed: wait and see
        view, s = self.view(905., .05, .0, lap=11)
        self.assertNotIn('finish_laps', {r['key'] for r in self.wall.candidates(view, s, {})})   # the tank still reaches the flag: nothing to do
        view, s = self.view(905., .05, .0, lap=11, fuel=24.)          # the extra lap alone makes it short
        report = {r['key']: r for r in self.wall.candidates(view, s, {})}['finish_laps']
        self.assertEqual(report['speech_text'], '한 랩 늘었습니다. 연료가 모자랍니다.')
        self.assertEqual(report['priority'], 2)
        self.wall.delivered(report, s['session_time'])
        view, s = self.view(880., .30, .25, lap=11, fuel=23.)
        self.assertNotIn('finish_laps', {r['key'] for r in self.wall.candidates(view, s, {})})

    def test_a_lap_more_before_a_stop_that_was_due_is_no_shortage(self):
        from radio_audio import ONE_LAP_MORE, RadioAudioCache
        view, s = self.view(950., .50, .20, fuel=20.)                 # a stop is needed for 21 laps already
        self.wall.candidates(view, s, {})
        view, s = self.view(930., .80, .75, fuel=19.)
        self.wall.candidates(view, s, {})
        view, s = self.view(905., .05, .0, lap=11, fuel=18.)
        self.assertGreater(view['fuel_finish_shortfall_l'], 0)
        report = {r['key']: r for r in self.wall.candidates(view, s, {})}['finish_laps']
        self.assertEqual((report['text'], report['speech_text'], report['priority']),
                         ('한 랩 늘었습니다. 급유 계획에 반영했습니다.', '한 랩 늘었습니다.', 1))
        self.assertTrue(report['prepared_only'])
        self.assertTrue(RadioAudioCache(None, 'missing').cached(report['engineer'], ONE_LAP_MORE))   # shipped with the app
        self.wall.delivered(report, s['session_time'])
        view, s = self.view(880., .30, .25, lap=11, fuel=17.)
        self.assertNotIn('finish_laps', {r['key'] for r in self.wall.candidates(view, s, {})})

    def test_two_laps_more_before_a_due_stop_say_nothing_wrong(self):
        view, s = self.view(905., .05, .0, lap=11, fuel=15.)
        total = view['finish_total_laps']
        self.wall.finish_seen = {'said': total - 2, 'now': total, 'since': s['session_time'] - 30, 'due': (0, 15.1)}
        self.assertNotIn('finish_laps', {r['key'] for r in self.wall.candidates(view, s, {})})
        self.assertEqual(self.wall.finish_seen['said'], total)

    def drive(self, own, fuel, *, pit=None):
        """The leader tips over the line after the first look; the lap more stays for 20 s."""
        found, view = {}, None
        for t in range(0, 24, 2):
            view, s = self.view(950. - t, own + .01 * t, .499 if not t else .501 + .01 * t, fuel=fuel(t),
                                on_pit_road=bool(pit and pit(t)))
            if not t:
                start = view
            found.update({r['key']: r for r in self.wall.candidates(view, s, {})})
        self.assertEqual(view['finish_total_laps'], start['finish_total_laps'] + 1)
        return start, view, found.get('finish_laps')

    def test_a_driver_who_was_saving_to_the_flag_keeps_the_shortage(self):
        # Twenty seconds later the same tank would read as beyond saving, once by time and once by rounding.
        for own, start_fuel, burn in ((.28, 21.89, .024), (.274, 21.884, .0225)):
            with self.subTest(own=own):
                self.setUp()
                start, end, report = self.drive(own, lambda t: start_fuel - burn * t)
                self.assertIs(start['fuel_save_feasible'], True)
                self.assertIs(end['fuel_save_feasible'], False)
                self.assertEqual((report['speech_text'], report['priority']), ('한 랩 늘었습니다. 연료가 모자랍니다.', 2))

    def test_a_due_stop_is_judged_before_the_lap_was_added(self):
        start, _, report = self.drive(.28, lambda t: 18. - .024 * t)
        self.assertIs(start['fuel_save_feasible'], False)
        self.assertEqual((report['speech_text'], report['priority']), ('한 랩 늘었습니다.', 1))

    def test_only_a_clear_measured_judgement_of_this_stint_drops_the_shortage(self):
        def keys(seen_view, fuel=18., stop=0):
            self.setUp()
            view, s = self.view(950., .28, .499, fuel=18.)
            self.wall.candidates({**view, **seen_view}, s, {})
            self.wall.fuel_plan_stop = stop
            for t in (2, 24):
                view, s = self.view(950. - t, .28 + .01 * t, .501 + .01 * t, fuel=fuel - .02 * t)
                found = {r['key']: r for r in self.wall.candidates(view, s, {})}
            return found['finish_laps']['priority']
        self.assertEqual(keys({}), 1)
        # Not measured yet: "not feasible" alone is no proof of a stop.
        self.assertEqual(keys({'fuel_save_pct': None, 'fuel_save_feasible': False}), 2)
        # Exactly the limit, with the last bit against it.
        self.assertEqual(keys({'fuel_save_pct': 10., 'fuel_save_feasible': False}), 2)
        self.assertEqual(keys({}, stop=1), 2)        # another stint, seen while the reports were off
        self.assertEqual(keys({}, fuel=20.), 2)      # fuel came in and no stop was seen

    def test_a_judgement_from_an_older_use_does_not_drop_the_shortage(self):
        # Between two reports the thirsty lap leaves the last five: 11.4 % to save becomes 9.3 %, or nothing at all.
        for own, start_fuel, old_use in ((.28, 21.93, 2.56), (.28, 24.4, 2.85)):
            with self.subTest(old_use=old_use):
                self.setUp()
                s = self.at(950., own, .499, fuel=start_fuel)
                old = self.wall.view(s, old_use, 3)
                self.assertGreaterEqual(old['fuel_save_pct'], 11)
                self.assertLess(self.wall.view(s, USE, 3)['fuel_save_pct'], 10)
                self.wall.candidates(old, s, {})
                self.assertIsNotNone(self.wall.finish_seen['due'])
                for t in (2, 24):
                    view, s = self.view(950. - t, own + .01 * t, .501 + .01 * t, fuel=start_fuel - .025 * t)
                    found = {r['key']: r for r in self.wall.candidates(view, s, {})}
                self.assertEqual((found['finish_laps']['priority'], found['finish_laps']['speech_text']),
                                 (2, '한 랩 늘었습니다. 연료가 모자랍니다.'))

    def test_fuel_taken_after_the_judgement_brings_the_shortage_back(self):
        # The stop that was due is done, and the lap more came with it: now the tank really is short.
        self.wall.finish_seen = {'said': 20, 'now': 20, 'since': 1740., 'due': (0, 3.)}
        view, s = self.view(950., .28, .501, fuel=22., on_pit_road=True)
        self.wall.candidates(view, s, {})
        view, s = self.view(925., .53, .751, fuel=21.5)
        self.assertGreater(view['fuel_finish_shortfall_l'], .1)
        report = {r['key']: r for r in self.wall.candidates(view, s, {})}['finish_laps']
        self.assertEqual(report['priority'], 2)

    def test_laps_to_go_is_answered_at_once_as_one_number(self):
        view, s = self.view(946., .20, .50)
        self.assertEqual(instant_answer('몇 랩 남았어?', {'pit_wall': view, 'snapshot': s}), ('strategy', ['10랩 남았습니다.']))   # no maybes
        view, s = self.view(950., .50, .20)
        self.assertEqual(instant_answer('몇 랩 남았어?', {'pit_wall': view, 'snapshot': s})[1], ['11랩 남았습니다.'])

    def test_every_sentence_is_prepared(self):
        prepared = {text for _, text in radio_phrases.catalog()}
        for text in ('급유는 22리터입니다.', '지금부터는 한 번 급유로 끝까지 갑니다.', '한 랩 늘었습니다. 연료가 모자랍니다.', '11랩 남았습니다.',
                     '연료를 끝까지 쓰고 들어와야 합니다.', '이번 랩 끝나고 피트합니다.', '이번 랩에 피트 들어오세요.'):
            self.assertIn(text, prepared)


if __name__ == '__main__':
    unittest.main()
