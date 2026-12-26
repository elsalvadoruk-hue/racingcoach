import unittest

from spotter_context import PitBoxGuide


class PitGuidePrecisionTests(unittest.TestCase):
    META = {
        'game': 'iracing', 'player_idx': 1, 'track_length_m': 5000.,
        'pit_box_pct': 80 / 5000,
    }

    def feed(self, *, glitch=None, game='iracing', brake=None, dt=1 / 30,
             phase=0, end=205):
        meta = {**self.META, 'game': game}
        guide = PitBoxGuide()
        previous = {'on_pit_road': False}
        calls = []
        for j in range(-60, end):
            at = (j + 60) * dt
            distance = j * .5 + .1 + phase * .25
            sample = {
                'distance_pct': (distance / 5000) % 1,
                'speed_mps': 15., 'on_pit_road': True, 'on_track': True,
                'is_replay': False, 'tow_time_s': 0.,
                'pit_service_status': 0,
            }
            if glitch == j:
                sample['distance_pct'] = 1 + distance / 5000
            if glitch == ('far', j):
                sample['distance_pct'] = 1.001
            if glitch == ('reverse', j):
                sample['distance_pct'] = -.00009
            if glitch == ('jump', j):
                sample['distance_pct'] = .035
            if glitch == ('late', j):
                at += .13
            if glitch == ('stale-after', j):
                at += .23
            if brake is not None:
                sample['brake'] = brake(j)
                sample['throttle'] = 1.
            hit = guide.ingest(sample, previous, meta, at)
            if hit is not None:
                calls.append((at, hit))
            previous = sample
            if guide.blocked:
                break
        return guide, calls

    def test_finish_line_single_bad_sample_recovers_50m_only_after_next_frame(self):
        _, clean_calls = self.feed()
        self.assertEqual([m for _, m in clean_calls], [50, 10])

        guide, calls = self.feed(glitch=0, end=1)
        self.assertEqual(calls, [])
        self.assertIsNotNone(guide.boundary_pending)
        self.assertFalse(guide.view()['ready'])
        self.assertIsNone(guide.view()['distance_estimate_m'])
        # The first valid frame after the bad sample proves forward movement.
        guide, calls = self.feed(glitch=0, brake=lambda j: .25 if j >= 100 else 0.)
        self.assertEqual([m for _, m in calls], [50, 10])
        self.assertEqual(guide.crossed, {50, 10})

    def test_boundary_recovery_is_iRacing_only_and_rejects_unsafe_edges(self):
        for game in ('lmu', None):
            guide, calls = self.feed(game=game, glitch=0)
            self.assertFalse(calls)
            self.assertTrue(guide.blocked)
        for glitch in (('far', 0), ('reverse', 0), ('jump', 1),
                       ('late', 0), ('stale-after', 1)):
            guide, calls = self.feed(glitch=glitch)
            self.assertFalse(calls, glitch)
            self.assertTrue(guide.blocked, glitch)

    def test_pending_sample_requires_forward_motion_on_next_iracing_tick(self):
        for override in ({'distance_pct': .09/5000}, {'distance_pct': .1/5000},
                         {'distance_pct': 1.00003}, {'tow_time_s': 1.},
                         {'is_replay': True}, {'on_track': False},
                         {'dt': 0.}, {'dt': .15, 'distance_pct': 2.35/5000},
                         {'game': 'lmu'}):
            with self.subTest(override=override):
                guide, _ = self.feed(glitch=0, end=1)
                meta = dict(self.META, game=override.get('game', 'iracing'))
                sample = dict(distance_pct=.6/5000, on_pit_road=True, speed_mps=15.,
                              on_track=True, is_replay=False)
                sample.update(override)
                self.assertIsNone(guide.ingest(sample, {'on_pit_road': True}, meta,
                                               2. + override.get('dt', 1/30)))
                self.assertTrue(guide.blocked)
                self.assertFalse(guide.view()['ready'])

    def test_explicit_no_brake_through_pass_suppresses_10m(self):
        guide, calls = self.feed(brake=lambda _: 0.)
        self.assertEqual([m for _, m in calls], [50])
        self.assertEqual(guide.crossed, {50, 10})

    def test_early_speed_limit_brake_does_not_count_as_box_stop(self):
        guide, calls = self.feed(brake=lambda j: .25 if j < 0 else 0.)
        self.assertEqual([m for _, m in calls], [50])
        self.assertFalse(guide.brake_seen)

    def test_existing_stopping_entry_keeps_10m(self):
        guide, calls = self.feed(brake=lambda j: .25 if 60 <= j < 100 else 0.)
        self.assertEqual([m for _, m in calls], [50, 10])
        self.assertTrue(guide.brake_seen)

    def test_missing_brake_signal_does_not_change_legacy_countdown(self):
        guide, calls = self.feed()
        self.assertEqual([m for _, m in calls], [50, 10])
        self.assertFalse(guide.brake_observed)
        _, calls = self.feed(glitch=0)
        self.assertEqual([m for _, m in calls], [50])
        _, calls = self.feed(game='lmu', brake=lambda _: 0.)
        self.assertEqual([m for _, m in calls], [50, 10])

    def test_two_30hz_phases_keep_the_same_thresholds(self):
        for phase in (0, 1):
            # Both phase starts exercise the same 30 Hz boundary recovery
            # independently.  The guide must not carry a call between runs.
            guide, calls = self.feed(glitch=0, phase=phase, brake=lambda j: .4 if j >= 130 else 0.)
            self.assertEqual([m for _, m in calls], [50, 10], phase)
            self.assertFalse(guide.boundary_pending)


if __name__ == '__main__':
    unittest.main()
