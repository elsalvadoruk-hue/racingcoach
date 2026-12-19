import math
import unittest
from unittest.mock import patch
import weakref
import numpy as np

from slip_angle import (body_angles, rear_offset_sensitivity, stable_direction, sustained_peak, project_observed,
                        wheel_pair_angle)
from slip_inputs import lmu_dynamics
from slip_vehicle_geometry import geometry, front_weight_share


def weights(order=('LF', 'LR', 'RF', 'RR')):
    values = dict(LF=200, RF=300, LR=250, RR=250)
    return 'CarSetup:\n  Chassis:\n'+''.join(f'    {k}:\n      CornerWeight: {values[k]} kg\n' for k in order)


class SlipNumericsTests(unittest.TestCase):
    def test_straight_and_left_right_symmetry(self):
        beta, rear = body_angles([30]*3, [0, .5, -.5], [0, .3, -.3], 1.4)
        np.testing.assert_allclose(beta, [0, math.degrees(math.atan2(.5, 30)), -math.degrees(math.atan2(.5, 30))], atol=1e-6)
        self.assertAlmostEqual(rear[1], -math.degrees(math.atan2(.5-1.4*.3, 30)))
        self.assertEqual(rear[1], -rear[2])

    def test_missing_geometry_keeps_beta(self):
        beta, rear = body_angles([30], [0], [0])
        self.assertEqual(beta[0], 0)
        self.assertTrue(np.isnan(rear[0]))

    def test_speed_reverse_nonfinite_masks(self):
        beta, rear = body_angles([14.99, 15, -30, math.inf, 30], [1, 1, 1, 1, math.nan], [1]*5, 1)
        np.testing.assert_array_equal(np.isfinite(beta), [False, True, False, False, False])
        np.testing.assert_array_equal(np.isfinite(rear), np.isfinite(beta))

    def test_invalid_types_and_lengths(self):
        for value in (False, 30, [True], [True, 30], ['30'], [[30]]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                body_angles(value, [0], [0])
        with self.assertRaises(ValueError):
            body_angles([30, 30], [0], [0])

    def test_offset_sensitivity_agrees_with_independent_finite_difference(self):
        derivative = rear_offset_sensitivity([20], [0], [1], 1.4)[0]
        upper = -math.degrees(math.atan2(-1.400001,20))
        lower = -math.degrees(math.atan2(-1.399999,20))
        self.assertAlmostEqual(derivative, (upper-lower)/.000002, places=6)
        self.assertGreater(derivative*.05, .1)  # no universal <=0.1 degree claim

    def test_duration_uses_endpoints_at_30_and_60hz(self):
        for hz, count in ((30, 10), (60, 19)):
            self.assertIsNone(sustained_peak(np.arange(count-1)/hz, np.ones(count-1), nominal_hz=hz))
            peak = sustained_peak(np.arange(count)/hz, np.ones(count), nominal_hz=hz)
            self.assertAlmostEqual(peak.end_s-peak.start_s, .3)
            self.assertEqual(peak.value_deg, 1)

    def test_299ms_is_short_even_with_many_samples(self):
        self.assertIsNone(sustained_peak(np.linspace(0, .299, 60), np.ones(60), nominal_hz=60))

    def test_triangular_interior_window_optimum(self):
        t = np.arange(61)/100
        peak = sustained_peak(t, 3-10*np.abs(t-.303), nominal_hz=100)
        self.assertAlmostEqual(peak.value_deg, 1.5)
        self.assertAlmostEqual(peak.start_s, .153)  # optimum is between recorded samples

    def test_sustained_windows_batch_endpoints_without_losing_a_crossing(self):
        t = np.arange(721)/100.
        values = 5. - 2.*np.abs(t-3.557)
        with patch('slip_angle.np.interp', wraps=np.interp) as interp:
            peak = sustained_peak(t, values, nominal_hz=100)
        self.assertAlmostEqual(peak.start_s, 3.407)
        self.assertAlmostEqual(peak.end_s, 3.707)
        self.assertAlmostEqual(peak.value_deg, 4.7)
        self.assertLess(interp.call_count, 100)
        self.assertTrue(all(np.size(call.args[0]) <= 128 for call in interp.call_args_list))

    def test_sustained_minimum_keeps_first_tied_interior_sample(self):
        t = np.arange(10)/30.
        peak = sustained_peak(t, [3,3,1,2,1,1,5,5,2,1], nominal_hz=30)
        self.assertEqual(peak.start_s, 0.)
        self.assertEqual(peak.value_deg, 1.)
        self.assertEqual(peak.minimum_at_s, t[2])
        flat = sustained_peak(t, [1]*10, nominal_hz=30)
        self.assertEqual(flat.minimum_at_s, 0.)

    def test_spike_is_not_sustained(self):
        values = np.zeros(61); values[30] = 10
        self.assertEqual(sustained_peak(np.arange(61)/60, values, nominal_hz=60).value_deg, 0)

    def test_gaps_nan_rewind_duplicates_and_method_changes_split(self):
        base = np.arange(20)/60
        for kind in ('gap', 'nan', 'rewind', 'duplicate', 'method'):
            t, values, segments = base.copy(), np.ones(20), np.zeros(20)
            if kind == 'gap': t[10:] += .5
            if kind == 'nan': values[10] = np.nan
            if kind == 'rewind': t[10:] -= 1
            if kind == 'duplicate': t[10:] -= 1/60
            if kind == 'method': segments[10:] = 1
            with self.subTest(kind=kind):
                self.assertIsNone(sustained_peak(t, values, nominal_hz=60, segments=segments))

    def test_jitter_and_offset_clock(self):
        t = np.arange(50)/60 + np.sin(np.arange(50))*.001 + 12000
        peak = sustained_peak(t, np.ones(50)*2.5, nominal_hz=60)
        self.assertEqual(peak.value_deg, 2.5)
        self.assertAlmostEqual(peak.end_s-peak.start_s, .3)

    def test_direction_is_causal_and_resets_on_s_bend(self):
        t = np.arange(61)/60
        yaw = np.r_[np.ones(30)*.1, np.ones(31)*-.1]
        d = stable_direction(t, yaw, nominal_hz=60)
        self.assertTrue(np.all(d[:12] == 0))
        self.assertEqual(d[12], 1)
        self.assertTrue(np.all(d[30:42] == 0))
        self.assertEqual(d[42], -1)

    def test_projection_retains_invalid_interval(self):
        t = np.arange(61)/60
        values = np.ones(61); values[30] = np.nan
        grid = np.linspace(0, 1, 121)
        result = project_observed(t, t, values, grid, nominal_hz=60)
        self.assertTrue(np.isnan(result[59:62]).all())
        self.assertEqual(result[0], 1)

    def test_wheel_pair_is_gated_and_requires_both_wheels(self):
        kwargs = dict(coordinates_verified=True, left_valid=[True], right_valid=[True])
        self.assertTrue(np.isnan(wheel_pair_angle([30], [1], [30], [1])[0]))
        self.assertAlmostEqual(wheel_pair_angle([30], [1], [30], [1], **kwargs)[0], -math.degrees(math.atan2(1, 30)))
        kwargs['right_valid'] = [False]
        self.assertTrue(np.isnan(wheel_pair_angle([30], [1], [30], [1], **kwargs)[0]))

    def test_lmu_normalization_does_not_use_raw_right_yaw(self):
        value = lmu_dynamics((2, 0, -30), (0, -.5, 0), 123)
        self.assertEqual((value['vx_mps'], value['vy_mps'], value['yaw_left_radps']), (30, 2, .5))
        self.assertFalse(value['coaching_eligible'])


class SlipGeometryTests(unittest.TestCase):
    def test_decoded_weight_values_are_released_between_corners(self):
        class Weight(str):
            pass

        setup = {wheel: {'CornerWeight': Weight('250 kg')} for wheel in ('LF', 'LR', 'RF', 'RR')}
        marker = weakref.ref(setup['LF']['CornerWeight'])
        self.assertEqual(geometry('bmwm4gt3', None, setup=setup)['front_static_weight_share'], .5)
        del setup
        self.assertIsNone(marker())

    def test_named_weights_are_order_independent(self):
        for order in (('LF', 'LR', 'RF', 'RR'), ('RR', 'RF', 'LF', 'LR')):
            self.assertEqual(front_weight_share(weights(order)), (.5, None))

    def test_reject_missing_duplicate_mixed_units_and_bad_value(self):
        for text in (weights().replace('RR:', 'XX:'), weights()+'    LF:\n      CornerWeight: 200 kg\n',
                     weights().replace('300 kg', '300 N'), weights().replace('300 kg', '0 kg'),
                     weights().replace('300 kg', 'nan kg'), weights().replace('300 kg', '300')):
            self.assertIsNone(front_weight_share(text)[0])

    def test_recursive_or_excessively_nested_setup_cannot_break_analysis(self):
        self.assertIsNone(front_weight_share('CarSetup: &cycle\n  LF: *cycle\n')[0])
        deep = '\n'.join(' '*i+'nest:' for i in range(70))
        self.assertIsNone(front_weight_share(deep)[0])

    def test_unknown_exact_model_never_gets_default(self):
        self.assertIsNone(geometry('bmwm4gt3_new_unverified', weights())['rear_offset_m'])
        value = geometry('bmwm4gt3', weights())
        self.assertEqual(value['rear_offset_m'], 2.917*.5)
        self.assertFalse(value['coaching_eligible'])


if __name__ == '__main__':
    unittest.main()
