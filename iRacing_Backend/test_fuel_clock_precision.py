"""Timing on a fast straight and immediately after leaving the pits."""
from collections import deque
import unittest

from race_engineer import RaceEngineer
from test_fuel_projection import sample, scoring, vehicle


class TimedFinishClockTests(unittest.TestCase):
    def rival(self, distance, elapsed):
        wall = RaceEngineer()
        for t in range(401):
            own = vehicle(0, 4.6 + (t - 400) / 100)
            other = vehicle(1, 4 + distance + (t - 400) / 100)
            if t >= 396:
                other['est_time_s'] = elapsed + t - 400
            wall.ingest(scoring(t, own, other), 'a', t)
        for idx in (0, 1):
            wall.stints[idx] = dict(since=0, observed_from_start=True, stops=idx)
            wall.paces[idx] = deque([100.] * 3)
        return wall

    def leads(self, wall):
        # Five lines ahead. A rival over 6.125 s ahead of zero can still add a lap.
        return wall._leads_field(
            sample(400., 4.6, position=1), wall.race['cars'][0], 4.6, 5, 490., 40.,
            lambda c: c['lap_completed'] + c['distance_pct'], lambda c: 100.)

    def test_recent_rival_clock_avoids_a_false_extra_lap_on_a_straight(self):
        self.assertTrue(self.leads(self.rival(.18, 14.)))

    def test_fast_rival_after_a_slow_section_is_not_missed(self):
        self.assertFalse(self.leads(self.rival(.14, 18.)))

    def test_no_clock_substitution_for_missing_or_stale_evidence(self):
        for case in ('time', 'lap', 'samples', 'track', 'clock'):
            wall = self.rival(.18, 14.)
            if case == 'time':
                wall.race_at += 1
            elif case == 'lap':
                wall.race['cars'][1]['lap_completed'] += 1
            elif case == 'samples':
                wall.paces[1].pop()
            elif case == 'track':
                wall.race['cars'][1]['track_surface'] = 2
            else:
                wall.field_timing.cars[1].break_motion()
            with self.subTest(case=case):
                self.assertFalse(self.leads(wall))

    def estimate(self, pit_at=None, *, loss=41., left=500., exit_only=False):
        wall = RaceEngineer()
        for t in range(900, 1301):
            offset = (t - 1300) / 100.
            wall.ingest(scoring(t, vehicle(0, 10.55 + offset, position=3),
                                 vehicle(1, 11.15 + offset, position=1, class_id=15,
                                         on_pit_road=t == pit_at and not exit_only,
                                         track_surface=(2 if exit_only else 1) if t == pit_at else 3),
                                 vehicle(2, 11.12 + offset, position=2, class_id=15)), 'a', t)
        for idx in range(3):
            wall.stints[idx] = dict(since=0, observed_from_start=True, stops=int(idx != 0))
            wall.paces[idx] = deque([101., 101., 100.] if idx == 1 else [100.] * 3)
        wall.field_timing.transit = 27.
        return wall.field_timing.project(wall.race, wall.paces, wall.stints, 1300., left, 6., 3.,
                                         loss, drift=wall.FINISH_DRIFT, save_limit=.1)

    def test_rejoining_rival_cannot_immediately_shorten_order_on_pre_stop_best(self):
        # 545 + 41 = 586 s to our line. The returning car's best lap gives
        # 585 s, its normal pace gives 591 s. The other car needs 588 s.
        for exit_only in (False, True):
            estimate = self.estimate(pit_at=1294, exit_only=exit_only)
            self.assertEqual(estimate['total_laps'], 17)
            self.assertTrue(estimate['may_shorten'])

    def test_rejoin_cannot_hide_a_possible_extra_lap_before_zero(self):
        # In 486 s the returning car can cover 4.85 laps at its best.
        # At median pace neither rival makes that crossing before zero.
        self.assertEqual(self.estimate(1294, left=486.)['total_laps'], 16)

    def test_clear_laps_and_decisive_crossing_keep_their_normal_forecast(self):
        for pit_at in (None, 1250):
            self.assertEqual(self.estimate(pit_at)['total_laps'], 16)
        self.assertEqual(self.estimate(1294, loss=55.)['total_laps'], 16)


if __name__ == '__main__':
    unittest.main()
