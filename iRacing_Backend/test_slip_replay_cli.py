"""Integration of comparison evidence, delivery policy and replay CLI boundary."""
from copy import deepcopy
import unittest

from scripts.replay_slip_feedback import demo_input, replay_feedback, validate_input
from slip_history import finite


class SlipReplayIntegrationTests(unittest.TestCase):
    def test_demo_comparison_delivery_and_cancellation(self):
        result = replay_feedback(demo_input())
        self.assertFalse(result['live_coaching_enabled'])
        self.assertEqual(len(result['cases']), 10)
        self.assertEqual(result['learning']['input_passes'], 9)
        for case in result['cases']:
            with self.subTest(case=case['name']):
                first, interrupted, resumed = case['frames']
                self.assertTrue(first['offers'][0]['accepted'])
                self.assertEqual(first['active']['peak_deg'], 4.8)
                self.assertTrue(first['active']['replay_only'])
                self.assertIsNone(interrupted['active'])
                self.assertIsNone(resumed['active'])
                self.assertEqual(case['diagnostics']['payload_count'], 0)

    def test_missing_context_is_not_invented(self):
        value = demo_input()
        value['cases'] = value['cases'][:1]
        for step in value['cases'][0]['steps']:
            step['context'].pop('no_radio')
        result = replay_feedback(value)
        self.assertTrue(all(frame['active'] is None for frame in result['cases'][0]['frames']))

    def test_input_is_bounded_and_requires_explicit_contexts(self):
        good = demo_input()
        for change in (
            lambda v: v.update(version=True),
            lambda v: v.update(cases=[]),
            lambda v: v['cases'][0]['steps'][0].pop('context'),
            lambda v: v['cases'][0]['steps'][0].update(at=float('nan')),
            lambda v: v['cases'][0]['steps'][0].update(at=10**400),
            lambda v: v['rows'][0].update(source=[]),
            lambda v: v['cases'][0]['steps'][0]['offers'][0].update(row_index=True),
            lambda v: v['cases'][0]['steps'][0]['offers'][0].update(row_index=5000),
            lambda v: v['cases'][0].update(steps=v['cases'][0]['steps']*41),
        ):
            value = deepcopy(good)
            change(value)
            with self.assertRaises(ValueError):
                validate_input(value)

    def test_oversized_json_number_withholds_instead_of_crashing(self):
        self.assertIsNone(finite(10**400))
        value = demo_input()
        value['rows'][-1]['metrics']['peak_deg'] = 10**400
        result = replay_feedback(value)
        for case in result['cases']:
            self.assertTrue(all(frame['active'] is None for frame in case['frames']))


if __name__ == '__main__':
    unittest.main()
