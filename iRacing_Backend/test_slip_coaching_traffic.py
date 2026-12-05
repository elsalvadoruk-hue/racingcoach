"""Observed traffic accompanies source rows; physical flags stay unchanged."""
from dataclasses import replace
import unittest

from slip_history import clean_pass
from slip_live_passes import analyze_live_pass
from slip_practical import _clean
from test_slip_practical_producer import configured
from test_slip_live_passes import sample, feed


class CoachingTrafficTests(unittest.TestCase):
    def test_source_window_records_observed_traffic_separately_from_physical_checks(self):
        jobs, _, _ = feed(configured(), [sample(i) for i in range(401)])
        job = next(item for item in jobs if item.kind == 'outcome')
        for traffic, expected in (('SOLO', True), ('TRAFFIC_PRESENT', False), ('UNKNOWN', None)):
            with self.subTest(traffic=traffic):
                frames = tuple(dict(frame, traffic_context=traffic) for frame in job.frames)
                rows = analyze_live_pass(replace(job, frames=frames))['rows']
                self.assertTrue(rows)
                for row in rows:
                    self.assertIs(row['practical'].get('traffic_clear'), expected)
                    self.assertFalse(row['checks']['solo'])
                    self.assertFalse(row['checks']['origin_verified'])
                    self.assertFalse(row['checks']['geometry_verified'])
                    self.assertIs(clean_pass(row)['practical'].get('traffic_clear'), expected)
                    self.assertIs(_clean(row)['practical'].get('traffic_clear'), expected)

    def test_one_known_traffic_sample_is_not_a_solo_window(self):
        jobs, _, _ = feed(configured(), [sample(i) for i in range(401)])
        job = next(item for item in jobs if item.kind == 'outcome')
        frames = [dict(frame, traffic_context='SOLO') for frame in job.frames]
        frames[len(frames)//2]['traffic_context'] = 'TRAFFIC_PRESENT'
        for row in analyze_live_pass(replace(job, frames=tuple(frames)))['rows']:
            self.assertIs(row['practical'].get('traffic_clear'), False)

    def test_exit_speed_is_measured_at_corner_exit_not_the_later_result_boundary(self):
        jobs, _, _ = feed(configured(), [sample(i) for i in range(401)])
        job = next(item for item in jobs if item.kind == 'outcome')
        frames = [dict(frame, speed_mps=40.+20.*frame['distance_pct']) for frame in job.frames]
        expected = next(frame['speed_mps'] for frame in frames
                        if frame['distance_pct'] >= job.corner['exit_pct'])
        rows = analyze_live_pass(replace(job, frames=tuple(frames)))['rows']
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row['practical']['exit_speed_mps'], expected)
            self.assertGreater(row['metrics']['end_speed'], expected)
            self.assertEqual(clean_pass(row)['practical']['exit_speed_mps'], expected)
            self.assertEqual(_clean(row)['practical']['exit_speed_mps'], expected)
        missing = [dict(frame, verified_channels=tuple(name for name in frame['verified_channels']
                                                      if name != 'Speed')) for frame in frames]
        for row in analyze_live_pass(replace(job, frames=tuple(missing)))['rows']:
            self.assertIsNone(row['practical']['exit_speed_mps'])


if __name__ == '__main__':
    unittest.main()
