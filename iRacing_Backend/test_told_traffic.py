"""One danger is called once: the blue flag for a car just named, and a hazard at the spot just called.

Numbers follow the LMU races of 2026-12-23 (22-25 blue calls each, most of them right after "빠른 클래스 접근").
"""
import unittest

from race_radio import RaceRadio, TOLD_S

OWN, FAST, SECOND = 0, 7, 8


def near(idx, gap, kind='faster_class', call=None):
    return {'idx': idx, 'side': 'behind', 'kind': kind, 'gap_estimate_s': gap, 'close': False, 'close_key': None,
            'approaching': bool(call), 'call_key': call}


class Radio(unittest.TestCase):
    def setUp(self):
        self.radio, self.now, self.cars, self.hazards = RaceRadio(), 100., [], []
        self.known, self.flags, self.rows = True, 4, []
        self.tick()                                          # a new run replaces both watches
        self.radio.traffic.view = lambda now: {'nearby': list(self.cars), 'available': self.known}
        self.radio.hazard.view = lambda now: list(self.hazards)

    def tick(self, seconds=.1, **more):
        for _ in range(max(1, round(seconds * 10))):
            self.now += .1
            self.radio.ingest(dict(session_time=self.now - 50, session_num=0, session_state=4, session_flags=self.flags,
                                   on_track=True, is_replay=False, on_pit_road=False, speed_mps=60., lap_completed=5, lap_number=6,
                                   distance_pct=.5, brake=0., throttle=1., steering_rad=0., track_surface=3, **more), 'run', self.now,
                              {'game': 'lmu', 'session_type': 'Race', 'track_length_m': 5000., 'player_idx': OWN, 'cars': self.rows})

    def event(self, key):
        """The call the driver is going to hear: one marked as already heard is played without sound."""
        return next((e for e in self.radio.view(self.now)['events'] if e['key'] == key and not e.get('already_heard')), None)

    def left_out(self, key):
        return next((e for e in self.radio.view(self.now)['events'] if e['key'] == key and e.get('already_heard')), None)

    def hear(self, key, status='completed'):
        event = self.event(key)
        self.assertIsNotNone(event, key)
        self.radio.delivery(event['id'], 'started', now=self.now)
        self.radio.delivery(event['id'], status, now=self.now)
        if status == 'completed':
            self.radio.ack(event['id'], self.now)
        else:
            self.radio.pending.clear()
        return event


class BlueAfterApproachTests(Radio):
    def approach(self, *cars, status='completed'):
        self.cars = [near(idx, gap, call='traffic_faster_behind') for idx, gap in cars]
        self.tick()
        self.hear('traffic_faster_behind', status)

    def blue(self, seconds=2., *cars):
        self.cars, self.flags = [near(*car) for car in cars], 4 | 0x20
        self.tick(seconds)
        return self.event('blue') is not None

    def test_the_flag_for_the_car_just_named_is_silent(self):
        self.approach((FAST, 1.8))
        self.tick(8)
        self.assertFalse(self.blue(2., (FAST, .9)))
        self.assertFalse(self.blue(20., (FAST, .5)))         # it stays there under the same flag
        self.assertFalse(self.blue(2.))                      # alongside or gone, the flag still out
        self.assertTrue(self.blue(.2, (SECOND, 1.4)))        # the next one is news, without a new flag

    def test_the_call_stays_when_the_driver_was_not_told_enough(self):
        cases = {'not heard to the end': (dict(status='interrupted'), (FAST, 1.8), 5, (FAST, .9)),
                 'named while still far back': ({}, (FAST, 4.5), 5, (FAST, .9)),
                 'another car': ({}, (FAST, 1.8), 5, (SECOND, .9)),
                 'told too long ago': ({}, (FAST, 1.8), TOLD_S + 1, (FAST, .9))}
        for name, (how, told, wait, there) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.approach(told, **how)
                self.cars = []
                self.tick(wait)
                self.assertTrue(self.blue(2., there))

    def test_one_unnamed_car_among_named_ones_is_enough(self):
        self.approach((FAST, 1.8))
        self.assertTrue(self.blue(2., (FAST, .8), (SECOND, 1.7)))

    def test_unknown_traffic_never_silences_the_flag(self):
        self.approach((FAST, 1.8))
        self.assertTrue(self.blue(2.))
        self.setUp()
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(2., (FAST, .9)))
        self.known = False
        self.assertFalse(self.blue(1.))                      # they come once a second: maybe only a break
        self.assertTrue(self.blue(.7))                       # positions lost: the silence has no ground any more

    def test_a_flag_heard_for_a_car_covers_its_next_brief_flag(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.flags = 4
        self.tick(9)
        self.assertFalse(self.blue(2., (FAST, .7)))

    def blink(self, seconds, *cars):
        """The flag is heard for FAST, stays out for half a minute, goes away for a moment and is out again."""
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.assertFalse(self.blue(32., (FAST, .8)))
        self.flags = 4
        self.tick(seconds)
        return self.blue(3., *cars)

    def test_a_flag_that_blinks_under_the_same_car_is_one_flag(self):
        for seconds in (.1, .2, 1.3, 1.9):                   # 0.2 s and 1.3 s: Paul Ricard, 2026-12-25
            with self.subTest(seconds):
                self.setUp()
                self.assertFalse(self.blink(seconds, (FAST, .8)))
                self.assertFalse(self.blue(20., (FAST, .8)))
                self.flags = 4
                self.tick(.2)                                # and again, still the same flag
                self.assertFalse(self.blue(3., (FAST, .8)))
                self.assertTrue(self.blue(.2, (SECOND, 1.4)))   # another car is news at once

    def test_a_blink_never_hides_another_car_or_unknown_traffic(self):
        cases = {'another car': (.2, (SECOND, .9)), 'one of two': (.2, (FAST, .5), (SECOND, 1.8)),
                 'nobody close': (.2,), 'a real gap': (2.3, (FAST, .8))}
        for name, (seconds, *cars) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.assertTrue(self.blink(seconds, *cars))
        self.setUp()
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.blue(32., (FAST, .8))
        self.flags, self.known = 4, False
        self.tick(.2)
        self.assertTrue(self.blue(3., (FAST, .8)))

    def test_a_blink_does_not_hide_a_new_car_still_two_to_three_seconds_away(self):
        for call, kind in (('traffic_faster_behind', 'faster_class'), (None, 'faster_class'), (None, 'other_class')):
            for gap in (2.1, 2.5, 3.):
                with self.subTest((call, kind, gap)):
                    self.setUp()
                    self.assertTrue(self.blue(2., (FAST, .9)))
                    self.hear('blue')
                    self.blue(32., (FAST, .8))
                    self.flags = 4
                    self.tick(.2)
                    self.cars, self.flags = [near(FAST, .8), near(SECOND, gap, kind, call)], 4 | 0x20
                    self.tick(3.)
                    self.assertIsNotNone(self.event('blue') or call and self.event(call))

    def test_only_a_flag_seen_to_be_out_all_the_time_is_a_blink(self):
        for changes in (dict(session_flags=None), dict(on_pit_road=True), dict(session_state=5)):
            with self.subTest(changes):
                self.setUp()
                self.assertTrue(self.blue(2., (FAST, .9)))
                self.hear('blue')
                self.blue(32., (FAST, .8))
                self.flags = 4
                self.tick(.1)
                self.radio._blue_flag({'session_flags': 4, 'session_state': 4, 'on_pit_road': False,
                                       'session_time': 0., **changes}, self.now)
                self.assertTrue(self.blue(3., (FAST, .8)))

    def test_a_flag_that_went_out_in_a_hole_in_the_data_is_no_blink(self):
        for hole in ('silence', 'unknown'):
            with self.subTest(hole):
                self.setUp()
                self.assertTrue(self.blue(2., (FAST, .9)))
                self.hear('blue')
                self.blue(32., (FAST, .8))
                if hole == 'silence':
                    self.now += 1.
                else:
                    self.flags = None
                    self.tick(.6)
                self.flags = 4
                self.tick(1.2)
                self.assertTrue(self.blue(3., (FAST, .8)))

    def test_a_blink_does_not_hide_a_car_whose_position_is_missing_just_now(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.assertFalse(self.blue(30., (FAST, .8)))
        self.blue(1., (FAST, .8), (SECOND, 2.8))             # never named
        self.flags = 4
        self.tick(1.)
        self.assertTrue(self.blue(2., (FAST, .8)))

    def test_a_car_without_a_place_or_a_class_ends_the_blink(self):
        def row(idx, **more):
            return {'idx': idx, 'class_id': 2, 'lap_completed': 5, 'distance_pct': .3, 'on_pit_road': False, 'track_surface': 3, **more}
        cases = ((dict(distance_pct=-1.), 6, True), (dict(class_id=None), 6, True), (None, 6, True), ({}, 6, False),
                 (dict(on_pit_road=True), 6, False), (dict(distance_pct=-1.), 70, False))    # gone for good
        for change, seconds, called in cases:
            with self.subTest((change, seconds)):
                self.setUp()
                self.rows = [row(FAST), row(SECOND)]
                self.assertTrue(self.blue(2., (FAST, .9)))
                self.hear('blue')
                self.blue(30., (FAST, .8))
                self.rows = [row(FAST), *([] if change is None else [row(SECOND, **change)])]
                self.blue(seconds, (FAST, .8))
                self.flags = 4
                self.tick(1.)
                self.assertEqual(self.blue(1.7, (FAST, .8)), called)

    def test_a_car_behind_whose_gap_is_not_known_yet_ends_the_blink(self):
        for change in ('unmeasured', 'unmeasured but named', 'a lap ahead'):
            with self.subTest(change):
                self.setUp()
                self.assertTrue(self.blue(2., (FAST, .9)))
                self.hear('blue')
                self.blue(32., (FAST, .8))
                self.flags = 4
                self.tick(1.)
                if change != 'a lap ahead':
                    self.radio.traffic.ingest = lambda *args: None
                    self.radio.traffic.unmeasured = {SECOND if change == 'unmeasured' else FAST}
                    self.assertEqual(self.blue(1.7, (FAST, .8)), change == 'unmeasured')
                else:                                        # just out of three seconds, slower class
                    self.cars, self.flags = [near(FAST, .8), {**near(SECOND, 3.2, 'slower_class'), 'laps_ahead': 1}], 36
                    self.tick(1.7)
                    self.assertIsNotNone(self.event('blue'))

    def test_the_tracker_names_a_car_behind_it_cannot_measure(self):
        from spotter_context import TrafficApproach
        def ingest(t, tracker, **own):
            cars = [dict(idx=i, class_id=1, lap_completed=3, distance_pct=.5 + t / 100 - back, on_pit_road=False, track_surface=3,
                         last_lap_s=-1.) for i, back in ((0, 0.), (1, .015), (2, -.015))]
            cars[0].update(own)
            tracker.ingest(dict(player_idx=0, cars=cars, session_type='Race', sample_time=t), t)
        tracker = TrafficApproach()
        ingest(1., tracker, last_lap_s=100.)                 # an estimate from the last lap is no measurement
        self.assertEqual((tracker.unmeasured, len(tracker.nearby)), ({1}, 2))
        tracker = TrafficApproach()
        ingest(1., tracker)
        self.assertEqual((tracker.unmeasured, tracker.nearby), ({1}, []))
        for t in (2., 3.):
            ingest(t, tracker)
        self.assertEqual(tracker.unmeasured, set())
        self.assertIn(1, [c['idx'] for c in tracker.nearby])

    def test_one_long_lap_of_our_own_hides_no_car_close_behind(self):
        from spotter_context import TrafficApproach
        for pace, back, close in ((240., .0504, True), (240., .3, False), (60., .0504, False)):
            with self.subTest(pace=pace, back=back):
                tracker = TrafficApproach()
                for t in range(1, 13):
                    cars = [dict(idx=i, class_id=1, lap_completed=3, distance_pct=.4 + t / 60 - b, on_pit_road=False, track_surface=3,
                                 last_lap_s=p, class_est_lap_s=60.) for i, b, p in ((0, 0., pace), (1, back, 60.))]
                    tracker.ingest(dict(player_idx=0, cars=cars, session_type='Race', sample_time=float(t)), float(t))
                self.assertEqual(tracker.unmeasured, {1} if close else set())
        tracker = TrafficApproach()                          # no passage yet: the pace of the class tells
        cars = [dict(idx=i, class_id=1, lap_completed=3, distance_pct=.4 - b, on_pit_road=False, track_surface=3,
                     last_lap_s=240., class_est_lap_s=60.) for i, b in ((0, 0.), (1, .0504))]
        tracker.ingest(dict(player_idx=0, cars=cars, session_type='Race', sample_time=1.), 1.)
        self.assertEqual(tracker.unmeasured, {1})
        tracker = TrafficApproach()                          # nothing but two long laps is known: the passage tells
        for t in range(1, 13):
            cars = [dict(idx=i, class_id=1, lap_completed=3, distance_pct=.4 + t / 60 - b, on_pit_road=False, track_surface=3,
                         last_lap_s=270.) for i, b in ((0, 0.), (1, .0464))]
            tracker.ingest(dict(player_idx=0, cars=cars, session_type='Race', sample_time=float(t)), float(t))
        self.assertEqual(tracker.unmeasured, {1})

    def test_a_flag_that_changes_while_the_blue_one_is_back_ends_the_blink(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.blue(32., (FAST, .8))
        for self.flags, seconds in ((4, 1.), (36, .2), (44, .4), (36, 1.5)):
            self.tick(seconds)
        self.assertIsNotNone(self.event('blue'))

    def test_a_blink_together_with_another_flag_is_no_blink(self):
        for flags in ((4 | 8,), (4, 4 | 8, 4), (4, 4 | 8)):  # yellow with it, inside it, up to its end
            with self.subTest(flags):
                self.setUp()
                self.assertTrue(self.blue(2., (FAST, .9)))
                self.hear('blue')
                self.blue(32., (FAST, .8))
                for self.flags in flags:
                    self.tick(.3)
                self.assertTrue(self.blue(3., (FAST, .8)))

    def test_a_flag_shown_again_after_a_hole_is_a_new_one(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue')
        self.blue(30., (FAST, .8))
        self.flags = None
        self.tick(.5)
        self.assertIsNone(self.event('blue'))
        self.blue(1., (FAST, .8))
        self.flags = 4
        self.tick(1.)
        self.assertTrue(self.blue(3., (FAST, .8)))

    def test_a_blink_after_a_call_that_was_cut_off_is_called(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.hear('blue', 'interrupted')
        self.flags = 4
        self.tick(.2)
        self.cars, self.flags = [near(FAST, .8)], 4 | 0x20
        self.tick(11)                                        # ten seconds between two calls, as before
        self.assertIsNotNone(self.event('blue'))

    def test_a_new_arrival_keeps_its_own_call_while_the_flag_is_silent(self):
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(2., (FAST, .9)))
        self.cars = [near(FAST, .9), near(SECOND, 5., call='traffic_faster_behind')]
        self.radio.ack(self.left_out('blue')['id'], self.now, status='muted')
        self.tick()
        self.assertIsNotNone(self.event('traffic_faster_behind'))

    def test_a_new_arrival_does_not_lose_its_call_while_the_silent_flag_waits_for_its_turn(self):
        """As with a flag to be said: called meanwhile, it would run out unheard and be held back for 30 s."""
        self.approach((FAST, 1.8))
        self.cars, self.flags = [near(FAST, .9, 'other_class'), near(SECOND, 4.6, call='traffic_faster_behind')], 4 | 0x20
        self.tick(6)
        self.assertIsNotNone(self.left_out('blue'))
        self.assertIsNone(self.event('traffic_faster_behind'))
        self.flags = 4                                       # another car was alongside until the flag went in
        self.tick()
        self.assertIsNotNone(self.event('traffic_faster_behind'))

    def test_a_short_gap_does_not_restart_the_hold_of_a_silent_flag(self):
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(2., (FAST, .9)))
        self.now += 1.                                       # one second without samples
        self.tick()
        self.assertTrue(self.blue(.3, (FAST, .9), (SECOND, 1.7)))

    def test_a_flag_left_out_does_not_change_when_the_next_one_is_called(self):
        """The 10 s between two flags run from the moment the silent one would have been called, whatever came after."""
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(1.6, (FAST, .9)))
        silent = self.now
        self.assertTrue(self.blue(2., (FAST, .9), (SECOND, 1.8)))      # a new car under it: called at once, never played
        self.flags = 4
        self.tick(1)
        self.assertIsNone(self.event('blue'))
        self.cars, self.flags, self.known = [], 4 | 0x20, False        # the next flag, without positions
        while self.now - silent < 9.7:
            self.tick()
            self.assertIsNone(self.event('blue'))
        self.tick(.5)
        self.assertIsNotNone(self.event('blue'))

    def test_a_gap_in_the_data_ends_the_wait_of_a_flag_left_out_too(self):
        """The gap drops the 10 s of every flag; a call made up for after it must not start them again."""
        for before in (False, True):                                   # a call was already made up for before the gap
            with self.subTest(before=before):
                self.setUp()
                self.approach((FAST, 1.8))
                self.assertFalse(self.blue(1.8, (FAST, .9)))
                if before:
                    self.assertTrue(self.blue(.2, (FAST, .9), (SECOND, 1.8)))
                    self.hear('blue')
                    self.assertFalse(self.blue(.2, (FAST, .9)))
                self.now += 1.
                self.known = False
                self.tick(1.)
                self.assertIsNone(self.event('blue'))
                self.tick(1.)
                self.assertEqual(self.event('blue') is not None, not before)
                self.flags, self.known = 4, True
                self.tick(1)
                self.assertTrue(self.blue(2., (9, 1.4)))

    def test_a_silent_flag_that_took_its_turn_is_not_tried_again(self):
        """The page may report it lost with the connection, and play it after all when the same call comes back."""
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(1.8, (FAST, .9)))
        silent, called = self.left_out('blue'), self.radio.sent['blue']
        self.radio.ack(silent['id'], self.now, status='muted')
        self.radio.delivery(silent['id'], 'cancelled', now=self.now)
        self.tick(5)
        self.assertIsNone(self.left_out('blue'))
        self.assertEqual(self.radio.sent['blue'], called)
        self.assertTrue(self.blue(.2, (FAST, .9), (SECOND, 1.8)))              # a new car under it is still called

    def test_a_break_in_the_data_does_not_restart_the_time_without_positions(self):
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(1.8, (FAST, .9)))
        self.known = False
        self.assertFalse(self.blue(1.))
        self.now += 1.
        self.assertTrue(self.blue(.2))

    def test_a_silent_flag_stays_silent_when_a_farther_car_is_named_much_later(self):
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(20., (FAST, .9, 'other_class')))
        self.cars = [near(FAST, .9, 'other_class'), near(SECOND, 2.7, call='traffic_faster_behind')]
        self.tick(.2)
        self.hear('traffic_faster_behind')
        self.assertFalse(self.blue(1., (FAST, .9, 'other_class'), (SECOND, 2.7, 'other_class')))

    def test_the_15_s_run_to_the_moment_the_call_is_due(self):
        for wait, silent in ((TOLD_S - 2, True), (TOLD_S - 1, False)):          # the flag is held for 1.5 s first
            with self.subTest(wait):
                self.setUp()
                self.approach((FAST, 1.8))
                self.cars = []
                self.tick(wait)
                self.assertEqual(self.blue(2., (FAST, .9)), not silent)

    def test_an_old_call_does_not_take_a_flag_back(self):
        self.approach((FAST, 1.8))
        self.assertTrue(self.blue(1.7, (FAST, 2.1)))         # not close enough to be left out
        self.assertTrue(self.blue(.5, (FAST, 1.9)))          # nor is it withdrawn without a new call

    def test_a_flag_for_two_cars_is_not_taken_back_for_one(self):
        self.approach((FAST, 1.8))
        self.assertTrue(self.blue(1.7, (FAST, .9), (SECOND, 1.9)))
        self.assertTrue(self.blue(1., (FAST, .8), (SECOND, 2.1)))

    def test_a_car_of_unknown_pace_is_remembered_from_the_flag(self):
        self.assertTrue(self.blue(2., (FAST, .9, 'other_class')))
        self.hear('blue')
        self.flags = 4
        self.tick(9)
        self.assertFalse(self.blue(2., (FAST, .7, 'other_class')))

    def test_a_car_a_lap_ahead_counts_in_any_class(self):
        self.approach((FAST, 1.8))
        self.assertFalse(self.blue(2., (FAST, .9), (SECOND, 1.6, 'slower_class')))
        self.cars[1]['laps_ahead'] = 1
        self.tick(.2)
        self.assertIsNotNone(self.event('blue'))

    def test_the_flag_called_during_the_approach_call_is_taken_back(self):
        self.cars = [near(FAST, 1.8, call='traffic_faster_behind')]
        self.tick()
        said = self.event('traffic_faster_behind')['id']
        self.radio.delivery(said, 'started', now=self.now)
        self.assertTrue(self.blue(1.7, (FAST, 1.6)))
        self.radio.delivery(said, 'completed', now=self.now)
        self.assertFalse(self.blue(.2, (FAST, 1.5)))
        self.assertTrue(self.blue(.2, (FAST, 1.5), (SECOND, 1.9)))

    def test_a_started_flag_is_not_taken_back(self):
        self.assertTrue(self.blue(2., (FAST, .9)))
        self.radio.delivery(self.event('blue')['id'], 'started', now=self.now)
        self.radio.behind_told[FAST] = self.now - 50
        self.assertTrue(self.blue(.2, (FAST, .9)))

    def test_a_lapping_car_counts_the_same(self):
        self.cars = [near(FAST, 1.8, 'lapping_car', 'traffic_lapping_behind')]
        self.tick()
        self.hear('traffic_lapping_behind')
        self.assertFalse(self.blue(2., (FAST, .9, 'lapping_car')))


class LapsAheadTests(unittest.TestCase):
    def test_race_laps_are_reported_for_every_class(self):
        from spotter_context import TrafficApproach
        def row(idx, cls, lap, pct, pace):
            return dict(idx=idx, class_id=cls, lap_completed=lap, distance_pct=pct, last_lap_s=pace, on_pit_road=False, track_surface=3)
        for session, wanted in (('Race', 1), ('Practice', None)):
            watch = TrafficApproach()
            watch.ingest(dict(game='iracing', session_type=session, sample_time=10., player_idx=0,
                              cars=[row(0, 1, 4, .50, 100.), row(8, 3, 5, .48, 110.)]), 10.)
            car, = watch.view(10.)['nearby']
            self.assertEqual((car['kind'], car['laps_ahead']), ('slower_class', wanted))


class HazardOnceTests(Radio):
    def seen(self, idx, pct, kind='hazard_slow_ahead', epoch=1):
        self.hazards = [{'idx': idx, 'name': None, 'kind': kind, 'evidence_epoch': epoch, 'gap_estimate_s': 4., 'distance_pct': pct}]
        self.tick()
        return self.event(kind) is not None

    def test_the_same_spot_is_called_once(self):
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead')
        self.tick(3)
        self.assertFalse(self.seen(3, .66, 'hazard_off_ahead'))        # the same car, now beside the track
        self.assertFalse(self.seen(4, .62, 'hazard_off_ahead'))        # 100 m on: the same incident
        self.assertTrue(self.seen(4, .70, 'hazard_off_ahead', 2))      # 500 m on: another one

    def test_the_start_finish_line_does_not_split_one_spot(self):
        self.assertTrue(self.seen(3, .99))
        self.hear('hazard_slow_ahead')
        self.assertFalse(self.seen(4, .01, 'hazard_off_ahead'))

    def test_a_cut_off_call_does_not_count(self):
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead', 'interrupted')
        self.assertTrue(self.seen(3, .60, 'hazard_off_ahead'))

    def car(self, kind):
        return next(e['condition'][1][0] for e in self.radio.pending if e['key'] == kind)

    def ids(self):
        return [e['id'] for e in self.radio.view(self.now)['events'] if e['group'] == 'hazard' and not e.get('already_heard')]

    def two(self, second, place=.65, far=9.):
        """A stopped car, and another danger beyond it."""
        self.hazards = [{'idx': i, 'name': None, 'kind': k, 'evidence_epoch': 1, 'gap_estimate_s': g, 'distance_pct': p}
                        for i, k, g, p in ((3, 'hazard_slow_ahead', 4., .60), (4, second, far, place))]

    def test_a_danger_beyond_is_called_once_it_is_the_nearest(self):
        for second in ('hazard_off_ahead',):                           # 250 m on: another danger
            with self.subTest(second):
                self.setUp()
                self.two(second)
                self.tick()
                first, = self.ids()
                self.radio.delivery(first, 'started', now=self.now)
                self.tick(.4)
                self.radio.delivery(first, 'interrupted', now=self.now)
                self.tick(.4)
                self.assertEqual(self.ids(), [first])                  # the page can resume it
                self.radio.delivery(first, 'started', now=self.now)
                self.radio.delivery(first, 'completed', now=self.now)
                self.radio.ack(first, self.now)
                self.tick(3)
                self.assertEqual(self.ids(), [])                       # its few seconds to be said do not run out early
                del self.hazards[0]
                self.tick()
                self.assertEqual(self.car(second), 4)

    def test_a_nearer_stopped_car_replaces_a_waiting_call(self):
        self.assertTrue(self.seen(4, .639, 'hazard_off_ahead'))
        self.two('hazard_off_ahead', .639)                             # 195 m apart, nothing said yet
        self.tick()
        self.assertEqual(self.car('hazard_slow_ahead'), 3)

    def test_a_car_beside_the_track_does_not_cover_one_stopped_on_it(self):
        self.assertTrue(self.seen(4, .60, 'hazard_off_ahead'))
        self.hear('hazard_off_ahead')
        self.assertFalse(self.seen(5, .61, 'hazard_off_ahead'))
        self.assertTrue(self.seen(3, .61, 'hazard_slow_ahead'))

    def test_a_late_completion_takes_back_the_waiting_repeat(self):
        self.assertTrue(self.seen(3, .60))
        first, = self.ids()
        self.radio.delivery(first, 'started', now=self.now)
        self.assertTrue(self.seen(3, .60, 'hazard_off_ahead'))         # it left the track while the call was being said
        self.radio.delivery(first, 'completed', now=self.now)
        self.tick()
        self.assertEqual(self.ids(), [])

    def test_a_muted_call_or_a_late_start_does_not_count(self):
        for how in ('muted', 'late'):
            with self.subTest(how):
                self.setUp()
                self.assertTrue(self.seen(3, .60))
                first, = self.ids()
                self.radio.delivery(first, 'started', now=self.now, session_time=self.now - 50)
                self.tick()
                self.radio.ack(first, self.now)
                self.radio.delivery(first, 'muted' if how == 'muted' else 'interrupted', now=self.now, session_time=self.now - 50)
                self.radio.delivery(first, 'started', now=self.now, session_time=self.now - 50.1)
                self.tick(2)
                self.assertTrue(self.seen(4, .61, 'hazard_off_ahead'))

    def test_exactly_200_m_is_the_same_spot(self):
        self.assertTrue(self.seen(3, .35))
        self.hear('hazard_slow_ahead')
        self.assertFalse(self.seen(4, .39, 'hazard_off_ahead'))
        self.assertTrue(self.seen(4, .3901, 'hazard_off_ahead', 2))

    def test_the_memory_stays_small(self):
        for i in range(300):
            self.radio.sent.pop('hazard_slow_ahead', None)
            self.assertTrue(self.seen(i, None, epoch=i))
            self.hear('hazard_slow_ahead')
        self.assertLessEqual(len(self.radio.hazards_told), 151)         # 15 s of them

    def test_a_repeat_left_out_is_queued_and_timed_like_any_other_call(self):
        """What the other calls do depends on the queue, so the repeat stays in it for as long as saying it would take."""
        for page in ('takes it', 'never gets to it'):
            with self.subTest(page):
                self.setUp()
                self.assertTrue(self.seen(3, .60))
                self.hear('hazard_slow_ahead')
                self.tick(1)
                self.assertFalse(self.seen(3, .60, 'hazard_off_ahead'))
                repeat = self.left_out('hazard_off_ahead')
                self.assertIsNotNone(repeat)
                if page == 'takes it':
                    self.assertTrue(self.radio.ack(repeat['id'], self.now, status='muted'))
                    self.tick(1.4)
                    self.assertIsNotNone(self.left_out('hazard_off_ahead'))
                    self.tick(.4)
                    self.assertIsNone(self.left_out('hazard_off_ahead'))
                    self.assertFalse(self.seen(9, .90, 'hazard_off_ahead'))    # said: the next one of the kind waits
                    self.assertNotIn(repeat['id'], [e['id'] for e in self.radio.history])
                else:
                    self.assertTrue(self.seen(9, .90, 'hazard_off_ahead'))     # passed before its turn: the wait is given back

    def test_two_repeats_in_a_row_take_the_time_of_two_calls(self):
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead')
        for kind in ('hazard_off_ahead', 'hazard_slow_ahead'):
            self.radio.sent.pop(kind, None)
            self.assertFalse(self.seen(3, .60, kind))
            self.radio.ack(self.left_out(kind)['id'], self.now, status='muted')
            self.radio.ack(self.left_out(kind)['id'], self.now, status='muted')      # said twice by the page: counted once
        self.tick(2.9)
        self.assertIsNotNone(self.left_out('hazard_slow_ahead'))
        self.radio.pending[-1]['expires_at'] += 9
        self.tick(.5)
        self.assertIsNone(self.left_out('hazard_slow_ahead'))

    def test_a_repeat_does_not_wait_for_a_silent_flag_it_would_have_cut(self):
        self.radio.behind_told[FAST] = self.now - 50
        self.cars, self.flags = [near(FAST, .9)], 4 | 0x20
        self.tick(1.8)
        self.assertTrue(self.radio.ack(self.left_out('blue')['id'], self.now, status='muted'))
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead')
        self.assertFalse(self.seen(3, .60, 'hazard_off_ahead'))
        self.radio.ack(self.left_out('hazard_off_ahead')['id'], self.now, status='muted')
        self.tick(1.5)
        self.assertIsNotNone(self.left_out('hazard_off_ahead'))
        self.assertNotIn('blue', [e['key'] for e in self.radio.pending])       # over, and gone although the flag is still out
        self.tick(.4)
        self.assertIsNone(self.left_out('hazard_off_ahead'))

    def test_the_time_of_a_repeat_ends_on_the_newest_positions(self):
        """Its car is passed on the very sample that ends it: the next danger of the kind must not wait for its 15 s."""
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead')
        self.tick(1)
        self.assertFalse(self.seen(3, .60, 'hazard_off_ahead'))
        self.radio.ack(self.left_out('hazard_off_ahead')['id'], self.now, status='muted')
        self.tick(1.5)
        self.assertIsNotNone(self.left_out('hazard_off_ahead'))
        self.radio.pending[-1]['unsaid_until'] = self.now + .05                # over on the next sample
        later = [{'idx': 9, 'name': None, 'kind': 'hazard_off_ahead', 'evidence_epoch': 1, 'gap_estimate_s': 9., 'distance_pct': .9}]
        check = self.radio._check_hazards
        def observe(*args):
            self.hazards = later                             # the watch learns of it only while this sample is taken in
            check(*args)
        self.radio._check_hazards = observe
        self.tick()
        self.assertIsNotNone(self.event('hazard_off_ahead'))

    def test_a_repeat_marked_after_the_page_took_it_is_settled_as_played(self):
        """The end of the first call, and every word about the second, can arrive after the second was played."""
        for order in ('started', 'completed', 'ack only'):
            with self.subTest(order):
                self.setUp()
                self.assertTrue(self.seen(3, .60))
                first = self.event('hazard_slow_ahead')
                self.radio.delivery(first['id'], 'started', now=self.now)
                self.radio.ack(first['id'], self.now)
                self.assertTrue(self.seen(3, .60, 'hazard_off_ahead'))
                second = self.event('hazard_off_ahead')
                if order != 'ack only':
                    self.radio.delivery(second['id'], 'started', now=self.now)
                if order == 'completed':
                    self.radio.delivery(second['id'], 'completed', now=self.now)
                self.radio.delivery(first['id'], 'completed', now=self.now)
                self.radio.ack(second['id'], self.now)
                self.assertEqual([h['id'] for h in self.radio.history], [second['id'], first['id']])
                self.assertNotIn(second['id'], [e['id'] for e in self.radio.pending])
                self.tick(4)
                self.assertFalse(self.seen(9, .90, 'hazard_off_ahead'))    # its 15 s stand, and end when they would have
                self.tick(12)
                self.assertTrue(self.seen(9, .90, 'hazard_off_ahead'))

    def test_a_call_already_being_said_is_not_cut_by_an_older_completion(self):
        self.assertTrue(self.seen(3, .60))
        first, = self.ids()
        self.assertTrue(self.seen(3, .60, 'hazard_off_ahead'))
        second, = self.ids()
        self.radio.delivery(second, 'started', now=self.now)
        self.radio.delivery(first, 'completed', now=self.now)
        self.assertEqual(self.ids(), [second])

    def test_it_is_called_again_later(self):
        self.assertTrue(self.seen(3, .60))
        self.hear('hazard_slow_ahead')
        self.hazards = []
        self.tick(TOLD_S + 1)
        self.assertTrue(self.seen(3, .60, epoch=2))


if __name__ == '__main__':
    unittest.main()
