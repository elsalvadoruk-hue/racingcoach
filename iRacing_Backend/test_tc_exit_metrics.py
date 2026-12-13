"""Synthetic, offline tests; no product imports, SDK, audio, DB or services."""
import copy
import json
import unittest

from tc_exit_metrics import CALIBRATION, MAX_POINTS, PEDAL_EPSILON, measure, windows


def samples(times=None, *, gear=1, proxy=10., wheels=None):
    times = [i / 30 for i in range(46)] if times is None else times
    result = []
    for i, t in enumerate(times):
        row = dict(session_time=t, speed_mps=25., gear=gear,
                   rpm=25 * CALIBRATION.get(gear, 150.) * (1 + proxy / 100),
                   clutch=1., throttle_raw=1., throttle=1., brake=0.,
                   steering_rad=.2, yaw_rate=.3, vert_accel_mps2=9.81,
                   distance_pct=.17 + i * .0001)
        if wheels is not None:
            row.update(LF_wheel_speed=25., RF_wheel_speed=25.,
                       LR_wheel_speed=25 * (1 + wheels / 100),
                       RR_wheel_speed=25 * (1 + wheels / 100))
        result.append(row)
    return result


class TCExitMetricsTests(unittest.TestCase):
    def test_low_gears_work_without_wheels_and_return_json_facts(self):
        for gear in (1, 2):
            with self.subTest(gear=gear):
                points = samples(gear=gear)
                points[0]['speed_mps'] = 20.
                points[-1]['speed_mps'] = 35.
                points[-1]['rpm'] = 35 * CALIBRATION[gear] * 1.1
                value = measure(points)
                self.assertEqual(set(value), {'entry_kph', 'exit_kph', 'elapsed_s',
                                 'gear', 'lift_pct', 'correction', 'proxy_pct', 'measured_pct'})
                self.assertEqual(value['entry_kph'], 72.)
                self.assertEqual(value['exit_kph'], 126.)
                self.assertEqual(value['elapsed_s'], 1.5)
                self.assertEqual(value['gear'], gear)
                self.assertAlmostEqual(value['proxy_pct'], 10.)
                self.assertIsNone(value['measured_pct'])
                self.assertFalse(value['correction'])
                json.dumps(value, allow_nan=False)

    def test_sources_are_independent_including_uncalibrated_gear(self):
        points = samples(proxy=12., wheels=4.)
        value = measure(points)
        self.assertAlmostEqual(value['proxy_pct'], 12.)
        self.assertAlmostEqual(value['measured_pct'], 4.)
        for row in points:
            row['rpm'] = None
        self.assertIsNone(measure(points)['proxy_pct'])
        self.assertAlmostEqual(measure(points)['measured_pct'], 4.)
        for rpm in (0., -1., float('nan'), float('inf'), True, 30001.):
            for row in points:
                row['rpm'] = rpm
            with self.subTest(rpm=rpm):
                self.assertIsNone(measure(points)['proxy_pct'])
                self.assertAlmostEqual(measure(points)['measured_pct'], 4.)
        self.assertIsNone(measure(samples(gear=3))['proxy_pct'])
        self.assertAlmostEqual(measure(samples(gear=3, wheels=6.))['measured_pct'], 6.)

    def test_signed_estimate_is_not_fabricated_zero(self):
        self.assertAlmostEqual(measure(samples(proxy=-2.))['proxy_pct'], -2.)

    def test_float32_pedal_epsilon_is_clamped_and_larger_excursions_rejected(self):
        points = samples(wheels=5.)
        for row in points:
            row.update(throttle_raw=1 + PEDAL_EPSILON, throttle=1 + PEDAL_EPSILON,
                       clutch=1 + PEDAL_EPSILON, brake=-PEDAL_EPSILON)
        value = measure(points)
        self.assertEqual(value['lift_pct'], 0.)
        self.assertAlmostEqual(value['proxy_pct'], 10.)
        self.assertAlmostEqual(value['measured_pct'], 5.)
        for key in ('throttle_raw', 'throttle', 'brake', 'clutch'):
            for value in (-2 * PEDAL_EPSILON, 1 + 2 * PEDAL_EPSILON):
                changed = copy.deepcopy(points)
                for row in changed:
                    row[key] = value
                result = measure(changed)
                with self.subTest(key=key, value=value):
                    if key == 'clutch':
                        self.assertIsNone(result['proxy_pct'])
                        self.assertIsNone(result['measured_pct'])
                    else:
                        self.assertIsNone(result)

    def test_brief_neutral_preserves_facts_but_restarts_both_sources(self):
        points = samples([i / 30 for i in range(70)], wheels=5.)
        points[25]['gear'] = 0
        points[25]['rpm'] = 0.
        points[25]['throttle_raw'] = points[25]['throttle'] = .8
        value = measure(points)
        self.assertEqual(value['gear'], 1)
        self.assertEqual(value['elapsed_s'], 69/30)
        self.assertAlmostEqual(value['lift_pct'], 20.)
        for window in windows(points):
            if window['end_s'] >= 25/30:
                self.assertGreater(window['start_s'], 26/30 + .3)
                self.assertIsNotNone(window['proxy_pct'])
                self.assertIsNotNone(window['measured_pct'])
        self.assertTrue(any(window['end_s'] > 1.6 for window in windows(points)))

    def test_neutral_endpoints_sustained_neutral_and_reverse_reject_pass(self):
        for indices, gear in (([0], 0), ([-1], 0), (range(20, 26), 0), ([25], -1)):
            points = samples()
            for i in indices:
                points[i]['gear'] = gear
            with self.subTest(indices=indices, gear=gear):
                self.assertIsNone(measure(points))
                self.assertEqual(windows(points), [])

    def test_neutral_cannot_begin_power_or_deliberate_countersteer(self):
        points = samples()
        for row in points:
            row['throttle_raw'] = row['throttle'] = .4
        points[20].update(gear=0, throttle_raw=1., throttle=1., steering_rad=-.3)
        self.assertEqual(measure(points)['lift_pct'], 0.)
        self.assertFalse(measure(points)['correction'])

    def test_exact_time_weighted_windows_with_jitter_and_boundary_interpolation(self):
        times = [0., .1, .2, .3, .31, .4, .49, .59, .68, .78, .87, .97]
        points = samples(times, wheels=5.)
        for row in points:
            row['rpm'] = 25 * CALIBRATION[1] * (1 + .1 * row['session_time'])
        result = windows(points)
        self.assertTrue(result)
        for window in result:
            self.assertEqual(set(window), {'start_s', 'end_s', 'proxy_pct', 'measured_pct'})
            self.assertGreaterEqual(window['start_s'], .31 - 1e-9)
            self.assertAlmostEqual(window['end_s'] - window['start_s'], .3)
            self.assertAlmostEqual(window['proxy_pct'],
                                   10 * (window['start_s'] + window['end_s']) / 2)
            self.assertAlmostEqual(window['measured_pct'], 5.)

    def test_stable_gear_strictly_more_than_point_three_then_full_window(self):
        self.assertEqual(windows(samples([i / 30 for i in range(19)])), [])
        points = samples([i / 30 for i in range(20)])
        self.assertEqual(len(windows(points)), 1)
        self.assertAlmostEqual(windows(points)[0]['start_s'], 1/3)
        for row in points[12:]:
            row['gear'] = 2
        self.assertEqual(windows(points), [])

    def test_gear_change_restarts_warmup_and_never_mixes_calibration(self):
        points = samples([i / 30 for i in range(70)])
        for row in points[24:]:
            row['gear'] = 2
            row['rpm'] = 25 * CALIBRATION[2] * 1.07
        result = windows(points)
        self.assertTrue(any(row['end_s'] < .8 for row in result))
        for row in result:
            if row['end_s'] >= .8:
                self.assertGreater(row['start_s'], 1.1)
                self.assertAlmostEqual(row['proxy_pct'], 7.)

    def test_quality_guards_exclude_affected_windows_and_recover(self):
        for key, value in [('clutch', .99), ('clutch', None), ('clutch', 0.),
                           ('clutch', 1.1), ('vert_accel_mps2', 20.),
                           ('vert_accel_mps2', -20.), ('vert_accel_mps2', None),
                           ('brake', .02), ('throttle', .64), ('throttle_raw', .64),
                           ('speed_mps', 15.)]:
            with self.subTest(key=key, value=value):
                points = samples(wheels=5.)
                points[25][key] = value
                bad_t = points[25]['session_time']
                result = windows(points)
                self.assertTrue(any(row['end_s'] < bad_t for row in result))
                self.assertTrue(any(row['start_s'] > bad_t for row in result))
                self.assertFalse(any(row['start_s'] <= bad_t <= row['end_s'] for row in result))

    def test_sharp_release_above_power_threshold_is_not_spin_evidence(self):
        points = samples()
        for row in points[25:]:
            row['throttle_raw'] = row['throttle'] = .8
        result = windows(points)
        self.assertFalse(any(row['start_s'] <= 25/30 <= row['end_s'] for row in result))
        self.assertAlmostEqual(measure(points)['lift_pct'], 20.)

    def test_direct_wheel_sanity_never_uses_partial_or_untrusted_wheels(self):
        for key, value in [('LF_wheel_speed', None), ('RF_wheel_speed', float('nan')),
                           ('LR_wheel_speed', -1.), ('RR_wheel_speed', 50.),
                           ('LF_wheel_speed', 28.)]:
            with self.subTest(key=key, value=value):
                points = samples(wheels=8.)
                for row in points:
                    row[key] = value
                value = measure(points)
                self.assertIsNone(value['measured_pct'])
                self.assertAlmostEqual(value['proxy_pct'], 10.)

    def test_missing_source_never_bridges_otherwise_valid_neighbors(self):
        points = samples(wheels=6.)
        points[25]['rpm'] = None
        points[25]['LF_wheel_speed'] = None
        for row in windows(points):
            self.assertFalse(row['start_s'] <= 25/30 <= row['end_s'])

    def test_source_gap_preserves_only_the_independent_source_window(self):
        for key, absent, present in [('rpm', 'proxy_pct', 'measured_pct'),
                                    ('LF_wheel_speed', 'measured_pct', 'proxy_pct')]:
            points = samples(wheels=6.)
            points[25][key] = None
            crossing = [row for row in windows(points) if row['start_s'] <= 25/30 <= row['end_s']]
            self.assertTrue(crossing)
            for row in crossing:
                self.assertIsNone(row[absent])
                self.assertIsNotNone(row[present])

    def test_maxima_are_independent_and_may_occur_at_different_times(self):
        points = samples(wheels=3., proxy=12.)
        for row in points[30:]:
            row['rpm'] = 25 * CALIBRATION[1] * 1.02
            row['LR_wheel_speed'] = row['RR_wheel_speed'] = 25 * 1.15
        value = measure(points)
        self.assertAlmostEqual(value['proxy_pct'], 12.)
        self.assertAlmostEqual(value['measured_pct'], 15.)

    def test_lift_uses_largest_chronological_drop_after_power_onset(self):
        points = samples()
        for row, raw in zip(points, [.4, .2, .7, 1., .8, .9, .5] + [.8] * 39):
            row['throttle_raw'] = row['throttle'] = raw
        self.assertAlmostEqual(measure(points)['lift_pct'], 50.)
        for row in points:
            row['throttle_raw'] = row['throttle'] = .5
        self.assertEqual(measure(points)['lift_pct'], 0.)

    def test_deliberate_countersteer_requires_turning_power_and_duration(self):
        points = samples()
        for row in points[20:30]:
            row['steering_rad'] = -.2
        self.assertTrue(measure(points)['correction'])
        for key, value in [('throttle_raw', .3), ('throttle', .3), ('brake', .1),
                           ('yaw_rate', .01), ('steering_rad', -.01),
                           ('clutch', 0.), ('vert_accel_mps2', 30.)]:
            changed = copy.deepcopy(points)
            for row in changed[20:30]:
                row[key] = value
            with self.subTest(key=key):
                self.assertFalse(measure(changed)['correction'])
        for row in points[21:30]:
            row['steering_rad'] = .2
        self.assertFalse(measure(points)['correction'])

    def test_invalid_core_gap_order_and_distance_reject_entire_pass(self):
        for key, value in [('session_time', float('nan')), ('speed_mps', float('inf')),
                           ('gear', 1.5), ('gear', -1), ('gear', True), ('brake', '0'),
                           ('throttle_raw', None), ('throttle', 1.1),
                           ('steering_rad', None), ('yaw_rate', float('nan')),
                           ('distance_pct', -.1), ('speed_mps', -1.), ('speed_mps', 10 ** 400)]:
            points = samples()
            points[20][key] = value
            with self.subTest(key=key, value=value):
                self.assertIsNone(measure(points))
                self.assertEqual(windows(points), [])
        for key, value in [('session_time', 19/30), ('session_time', .2),
                           ('session_time', 20/30 + .121), ('distance_pct', .17)]:
            points = samples()
            points[20][key] = value
            self.assertIsNone(measure(points))

    def test_inputs_are_bounded_unmodified_and_maxima_follow_windows(self):
        for points in (None, {}, [], [None], [None, None], [None] * (MAX_POINTS + 1)):
            self.assertIsNone(measure(points))
            self.assertEqual(windows(points), [])
        points = samples([i / 30 for i in range(MAX_POINTS)], wheels=5.)
        snapshot = copy.deepcopy(points)
        value = measure(points)
        result = windows(points)
        self.assertEqual(points, snapshot)
        self.assertLessEqual(len(result), MAX_POINTS)
        self.assertEqual(value['proxy_pct'], max(row['proxy_pct'] for row in result))
        self.assertEqual(value['measured_pct'], max(row['measured_pct'] for row in result))


if __name__ == '__main__':
    unittest.main()
