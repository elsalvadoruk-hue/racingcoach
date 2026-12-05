"""Synthetic L03/L18/L19 protocol checks; not evidence of a driving benefit."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
import math
import unittest

from slip_actions import evaluate, matched
from slip_history import clean_pass, digest
from slip_learning import comparable, personal_band


NOW = 2_000_000_000.


def band_row(lap, **changes):
    row = dict(id=f'pass-{lap}', lap=lap, ordinal=lap,
               scope='synthetic-same-run-corner-method-phase', eligible=True,
               peak_deg=3., time_s=10., time_error_s=.01, end_speed=40.,
               fuel=30., temp=30., compound=0, wet=0, entry_speed=30.,
               controls={'bb': 50., 'abs': 2., 'tc': 3.},
               corrections=0, relifts=0, settling_s=.2)
    row.update(changes)
    return row


def action_rows(feature='brake_at_turnin', count=8):
    rows = []
    for lap in range(1, count+1):
        low = lap % 2 == 1
        row = dict(game='iracing', source='SYNTHETIC', method='body_rear_v1',
                   phase='entry', validity='VALID', lap=lap,
                   start_s=NOW-1000+10*lap, end_s=NOW-995+10*lap,
                   checks={key: True for key in (
                       'source_verified', 'origin_verified', 'geometry_verified',
                       'full_window', 'solo', 'undamaged', 'inputs_isolated',
                       'trajectory_verified')},
                   conditions=dict(fuel=40., temp=25., compound=0, wet=0),
                   controls=dict(bb=50., abs=2., tc=3.),
                   metrics=dict(time_s=10. if low else 10.4, time_error_s=.01,
                                entry_speed=(38. if low else 42.)
                                if feature == 'entry_speed' else 40.,
                                end_speed=45., corrections=0, relifts=0,
                                settling_s=.2, brake_at_turnin=.1 if low else .3,
                                peak_deg=2. if low else 8.))
        for key in ('session', 'scope', 'corner', 'window', 'geometry',
                    'calibration', 'tyre_epoch', 'setup'):
            row[key] = digest(['learning-edge-synthetic', key])
        rows.append(row)
    return rows


class SlipConditionBoundaryTests(unittest.TestCase):
    def test_l03_band_accepts_exact_signed_limits_and_rejects_next_float(self):
        target = band_row(100)
        for key, tolerance in (('fuel', 6.), ('temp', 3.), ('entry_speed', 3.)):
            for sign in (-1, 1):
                edge = target[key]+sign*tolerance
                outside = math.nextafter(edge, math.copysign(math.inf, sign))
                with self.subTest(key=key, sign=sign):
                    self.assertTrue(comparable(target, band_row(1, **{key: edge})))
                    self.assertFalse(comparable(target, band_row(1, **{key: outside})))

    def test_l03_action_condition_limits_apply_to_both_feature_protocols(self):
        for feature in ('brake_at_turnin', 'entry_speed'):
            for key, tolerance in (('fuel', 6.), ('temp', 3.)):
                for sign in (-1, 1):
                    rows = action_rows(feature)
                    base = rows[0]['conditions'][key]
                    edge = base+sign*tolerance
                    for row in rows[1::2]:
                        row['conditions'][key] = edge
                    with self.subTest(feature=feature, key=key, sign=sign):
                        result = evaluate(rows, now=NOW, feature=feature)
                        self.assertEqual(result['state'], 'CONFIRMED')
                        self.assertFalse(result['coaching_eligible'])
                        for row in rows[1::2]:
                            row['conditions'][key] = math.nextafter(
                                edge, math.copysign(math.inf, sign))
                        rejected = evaluate(rows, now=NOW, feature=feature)
                        self.assertEqual(rejected['state'], 'OBSERVATIONAL')
                        self.assertEqual(rejected['reason_codes'],
                                         ['INSUFFICIENT_INDEPENDENT_PAIRS'])

    def test_l03_unknown_conditions_do_not_match_even_when_both_missing(self):
        for key in ('fuel', 'temp', 'compound', 'wet'):
            for missing_sides in ((0,), (1,), (0, 1)):
                band = [band_row(100), band_row(1)]
                actions = [clean_pass(row) for row in action_rows()[:2]]
                for side in missing_sides:
                    band[side][key] = None
                    actions[side]['conditions'][key] = None
                with self.subTest(key=key, missing_sides=missing_sides):
                    self.assertFalse(comparable(*band))
                    for feature in ('brake_at_turnin', 'entry_speed'):
                        self.assertFalse(matched(*actions, feature=feature))

    def test_l03_wet_and_compound_require_exact_same_known_value(self):
        for key in ('compound', 'wet'):
            for left, right, expected in ((0, 0, True), (1, 1, True),
                                          (0, 1, False), (1, 0, False)):
                band = [band_row(100, **{key: left}), band_row(1, **{key: right})]
                actions = [clean_pass(row) for row in action_rows()[:2]]
                actions[0]['conditions'][key] = left
                actions[1]['conditions'][key] = right
                with self.subTest(key=key, left=left, right=right):
                    self.assertEqual(comparable(*band), expected)
                    for feature in ('brake_at_turnin', 'entry_speed'):
                        self.assertEqual(matched(*actions, feature=feature), expected)

    def test_l03_entry_speed_exception_does_not_change_brake_matching(self):
        for sign in (-1, 1):
            actions = [clean_pass(row) for row in action_rows()[:2]]
            edge = actions[0]['metrics']['entry_speed']+sign*3.
            actions[1]['metrics']['entry_speed'] = edge
            self.assertTrue(matched(*actions))
            actions[1]['metrics']['entry_speed'] = math.nextafter(
                edge, math.copysign(math.inf, sign))
            self.assertFalse(matched(*actions))
            self.assertTrue(matched(*actions, feature='entry_speed'))


class SlipBandSelectionBoundaryTests(unittest.TestCase):
    def test_l18_minimum_k_steps_and_recent_120_cap(self):
        # Explicit expectations at both sides of each selected K transition.
        for count, kept, fast in ((7, 7, 0), (8, 8, 3), (9, 9, 3), (12, 12, 3),
                                  (13, 13, 4), (16, 16, 4), (17, 17, 5),
                                  (119, 119, 30), (120, 120, 30), (121, 120, 30)):
            rows = [band_row(i) for i in range(1, count+1)]
            result = personal_band(band_row(1000), rows)
            with self.subTest(count=count):
                self.assertEqual((result['sample_count'], result['fast_count']), (kept, fast))
                self.assertEqual(result['status'], 'unavailable' if count == 7 else 'within')
                if fast:
                    first = 2 if count == 121 else 1
                    self.assertEqual(result['support_ids'],
                                     [f'pass-{i}' for i in range(first, first+fast)])

    def test_l18_candidate_filter_recomputes_minimum_and_k(self):
        for count, expected_count, expected_fast in ((8, 7, 0), (13, 12, 3)):
            rows = [band_row(i) for i in range(1, count+1)]
            rows[0].update(time_s=1., end_speed=39., peak_deg=20.)
            result = personal_band(band_row(1000), rows)
            with self.subTest(count=count):
                self.assertEqual((result['sample_count'], result['fast_count']),
                                 (expected_count, expected_fast))
                if expected_fast:
                    self.assertEqual(result['support_ids'], ['pass-2', 'pass-3', 'pass-4'])
                    self.assertEqual((result['low_deg'], result['high_deg']), (3., 3.))
                else:
                    self.assertEqual(result['status'], 'unavailable')

    def test_l18_equal_time_and_quantile_ties_are_order_independent(self):
        rows = [band_row(i) for i in range(1, 14)]
        for row, value in zip(rows, (1., 1., 3., 5.)):
            row['peak_deg'] = value
        expected = personal_band(band_row(1000), rows)
        self.assertEqual(expected['support_ids'], ['pass-1', 'pass-2', 'pass-3', 'pass-4'])
        self.assertEqual((expected['low_deg'], expected['high_deg']), (1., 3.5))
        for ordering in (list(reversed(rows)), rows[5:]+rows[:5], rows+rows):
            self.assertEqual(personal_band(band_row(1000), ordering), expected)

    def test_l18_both_unrounded_half_degree_edges_are_inclusive(self):
        rows = [band_row(i, peak_deg=3.06) for i in range(1, 9)]
        low, high = 3.06-.5, 3.06+.5
        cases = ((low, 'within'), (high, 'within'),
                 (math.nextafter(low, -math.inf), 'below'),
                 (math.nextafter(high, math.inf), 'above'))
        self.assertEqual(round(low, 1), round(cases[2][0], 1))
        self.assertEqual(round(high, 1), round(cases[3][0], 1))
        for peak, status in cases:
            with self.subTest(peak=peak, expected=status):
                result = personal_band(band_row(1000, peak_deg=peak), rows)
                self.assertEqual(result['status'], status)
                self.assertFalse(result['coaching_eligible'])


class SlipShuffledOutcomeControlTests(unittest.TestCase):
    def test_l19_all_balanced_outcome_permutations_keep_protocol_and_safety(self):
        # Enumerate 70 assignments of four fast/four slow outcomes to fixed inputs.
        # Chance confirmation is possible; this is not a measured false-positive rate.
        for feature in ('brake_at_turnin', 'entry_speed'):
            counts = Counter()
            for fast_positions in combinations(range(8), 4):
                rows = action_rows(feature)
                for index, row in enumerate(rows):
                    row['metrics']['time_s'] = 10. if index in fast_positions else 10.4
                result = evaluate(rows, now=NOW, feature=feature)
                counts[result['state']] += 1
                with self.subTest(feature=feature, fast_positions=fast_positions):
                    self.assertFalse(result['coaching_eligible'])
                    self.assertFalse(result['causal'])
                    trial = result['trial']
                    if trial is not None:
                        discovery = evaluate(rows[:4], now=NOW, feature=feature)['trial']
                        for key in ('id', 'split', 'preferred_low', 'margin_s',
                                    'cutoff_s', 'discovery_ids'):
                            self.assertEqual(trial[key], discovery[key])
                        self.assertEqual(len(set(result['evidence_ids'])), 8)
                        self.assertIn('SYNTHETIC_EVIDENCE_ONLY', result['reason_codes'])
            self.assertEqual(counts, {'OBSERVATIONAL': 58, 'INCONCLUSIVE': 10,
                                      'CONFIRMED': 2})

    def test_l19_frozen_discovery_checks_all_six_validation_outcome_orders(self):
        for feature in ('brake_at_turnin', 'entry_speed'):
            baseline = action_rows(feature)
            frozen = evaluate(baseline[:4], now=NOW, feature=feature)['trial']
            counts = Counter()
            for fast_positions in combinations(range(4), 2):
                rows = deepcopy(baseline)
                for index, row in enumerate(rows[4:]):
                    row['metrics']['time_s'] = 10. if index in fast_positions else 10.4
                result = evaluate(rows, frozen, now=NOW, feature=feature)
                counts[result['state']] += 1
                self.assertEqual(result['trial']['id'], frozen['id'])
                self.assertEqual(result['trial']['split'], frozen['split'])
                self.assertFalse(result['coaching_eligible'])
            self.assertEqual(counts, {'INCONCLUSIVE': 5, 'CONFIRMED': 1})

    def test_l19_slip_time_correlation_without_input_contrast_is_not_action_evidence(self):
        for feature, fixed_value in (('brake_at_turnin', .2), ('entry_speed', 40.)):
            rows = action_rows(feature)
            for row in rows:
                # Higher slip always has a faster outcome, but tested input is constant.
                row['metrics']['time_s'] = 10.4 if row['lap'] % 2 else 10.
                row['metrics'][feature] = fixed_value
            result = evaluate(rows, now=NOW, feature=feature)
            self.assertEqual(result['state'], 'OBSERVATIONAL')
            self.assertIsNone(result['trial'])
            self.assertFalse(result['coaching_eligible'])
            self.assertFalse(result['causal'])


if __name__ == '__main__':
    unittest.main()
