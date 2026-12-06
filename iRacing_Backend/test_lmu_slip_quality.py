"""Channel observations must not turn absent LMU contact data into physics."""
from copy import deepcopy
import unittest

from lmu_slip_quality import wheel_quality


def wheels(load=3000., sliding=.1):
    return [dict(position=p, load_n=load, sliding_patch_fraction=sliding,
                 longitudinal_ground_mps=-40., lateral_ground_mps=.5)
            for p in ('LF', 'RF', 'LR', 'RR')]


class WheelQualityTests(unittest.TestCase):
    def test_all_zero_load_and_grip_are_unconfirmed_and_raw_values_are_preserved(self):
        values=wheels(0.,0.);before=deepcopy(values)
        result=wheel_quality(values)
        self.assertEqual(result['load_state'],'ALL_ZERO_UNCONFIRMED')
        self.assertEqual(result['sliding_fraction_state'],'ALL_ZERO_UNCONFIRMED')
        self.assertFalse(result['positive_load_observed'])
        self.assertEqual(values,before)

    def test_positive_load_observation_does_not_approve_wheel_physics(self):
        result=wheel_quality(wheels())
        self.assertEqual(result['load_state'],'POSITIVE_OBSERVED')
        self.assertTrue(result['positive_load_observed'])
        self.assertFalse(result['physics_verified'])

    def test_a_single_zero_is_distinct_from_all_zero_and_missing(self):
        values=wheels();values[1]['load_n']=0.
        self.assertEqual(wheel_quality(values)['load_state'],'PARTIAL_ZERO_UNCONFIRMED')
        values[1]['load_n']=None
        self.assertEqual(wheel_quality(values)['load_state'],'MISSING')

    def test_negative_nonfinite_boolean_and_reordered_values_never_confirm_load(self):
        for value,state in ((-1.,'INVALID'),(float('nan'),'MISSING'),(True,'MISSING'),(10**400,'MISSING')):
            with self.subTest(value=value):
                rows=wheels();rows[0]['load_n']=value
                self.assertEqual(wheel_quality(rows)['load_state'],state)
                self.assertFalse(wheel_quality(rows)['positive_load_observed'])
        self.assertEqual(wheel_quality(list(reversed(wheels())))['load_state'],'MISSING')
        self.assertEqual(wheel_quality('bad')['load_state'],'MISSING')

    def test_sliding_fraction_outside_native_fraction_range_is_invalid(self):
        for value in (-.01,1.01):
            self.assertEqual(wheel_quality(wheels(sliding=value))['sliding_fraction_state'],'INVALID')
        self.assertEqual(wheel_quality(wheels(sliding=0.))['sliding_fraction_state'],'ALL_ZERO_UNCONFIRMED')


if __name__=='__main__':unittest.main()
