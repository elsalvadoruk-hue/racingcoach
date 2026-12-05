"""Independent entry-speed discovery/validation; no game or audio attachment."""
from pathlib import Path
import tempfile
import unittest

from slip_actions import evaluate
from slip_runtime import SlipPipeline
from test_slip_pipeline import NOW, passes


def speed_passes(count=8):
    rows = passes(count)
    for row in rows:
        row['metrics']['entry_speed'] = 38 if row['lap'] % 2 else 43
        row['metrics']['brake_at_turnin'] = .2
    return rows


class EntryActionTests(unittest.TestCase):
    def test_only_speed_candidate_omits_entry_matching(self):
        rows = speed_passes()
        result = evaluate(rows, feature='entry_speed', now=NOW)
        self.assertEqual(result['state'], 'CONFIRMED')
        self.assertEqual(result['preferred_input'], 'slower_entry')
        self.assertFalse(result['coaching_eligible'])
        self.assertFalse(result['causal'])
        for row in rows:
            row['metrics']['brake_at_turnin'] = .1 if row['lap'] % 2 else .3
        self.assertEqual(evaluate(rows, now=NOW)['reason_codes'], ['INSUFFICIENT_INDEPENDENT_PAIRS'])

    def test_other_conditions_and_lmu_restriction_remain(self):
        for category, key, value in (('conditions', 'fuel', 47), ('conditions', 'temp', 29),
                                     ('conditions', 'compound', 1), ('conditions', 'wet', 1),
                                     ('controls', 'bb', 51), ('controls', 'abs', 3), ('controls', 'tc', None)):
            rows = speed_passes()
            for row in rows:
                if row['lap'] % 2 == 0:
                    row[category][key] = value
            self.assertNotEqual(evaluate(rows, feature='entry_speed', now=NOW)['state'], 'CONFIRMED')
        rows = speed_passes()
        for row in rows: row['game'] = 'lmu'
        self.assertEqual(evaluate(rows, feature='entry_speed', now=NOW)['reason_codes'], ['FEATURE_GAME_UNSUPPORTED'])

    def test_disjoint_laps_fixed_discovery_and_terminal_validation(self):
        rows = speed_passes(12)
        trial = evaluate(rows[:4], feature='entry_speed', now=NOW)['trial']
        for row in rows[4:8]: row['metrics']['time_s'] = 11 if row['lap'] % 2 else 10
        failed = evaluate(rows[:8], trial, feature='entry_speed', now=NOW)
        self.assertEqual(failed['state'], 'INCONCLUSIVE')
        again = evaluate(rows, failed['trial'], feature='entry_speed', now=NOW)
        self.assertEqual(again['trial'], failed['trial'])
        self.assertEqual(again['trial']['split'], trial['split'])
        self.assertEqual(len(set(again['evidence_ids'])), 8)
        repeated = rows[:4]*3
        self.assertEqual(evaluate(repeated, feature='entry_speed', now=NOW)['state'], 'CANDIDATE')

    def test_contrast_error_stability_and_late_invalidation(self):
        rows = speed_passes()
        for row in rows: row['metrics']['entry_speed'] = 40 if row['lap'] % 2 else 41.9
        self.assertEqual(evaluate(rows, feature='entry_speed', now=NOW)['state'], 'OBSERVATIONAL')
        for metric, value in (('time_error_s', .5), ('end_speed', 44), ('corrections', 2),
                               ('relifts', 2), ('settling_s', .6)):
            rows = speed_passes(); rows[4]['metrics'][metric] = value
            self.assertEqual(evaluate(rows, feature='entry_speed', now=NOW)['state'], 'INCONCLUSIVE')
        rows = speed_passes(); trial = evaluate(rows, feature='entry_speed', now=NOW)['trial']
        rows[0]['validity'] = 'INVALID'
        self.assertEqual(evaluate(rows, trial, feature='entry_speed', now=NOW)['state'], 'STALE')

    def test_feature_protocols_cannot_be_mixed_and_persist_separately(self):
        rows = passes()
        for row in rows: row['metrics']['entry_speed'] = 39 if row['lap'] % 2 else 41
        brake = evaluate(rows, now=NOW)['trial']
        speed = evaluate(rows, feature='entry_speed', now=NOW)['trial']
        self.assertNotEqual(brake['group'], speed['group'])
        self.assertEqual(evaluate(rows, brake, feature='entry_speed', now=NOW)['reason_codes'], ['MODEL_STALE'])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            pipeline = SlipPipeline(path, clock=lambda: NOW)
            pipeline.process(pipeline.job(rows[:4]))
            self.assertEqual(len(pipeline.history.trials()), 2)
            second = SlipPipeline(path, clock=lambda: NOW)
            second.process(second.job(rows[4:]))
            models = second.view()['result']['models']
            self.assertEqual([r['feature'] for r in models], ['brake_at_turnin', 'entry_speed'])
            self.assertTrue(all(r['state'] == 'CONFIRMED' for r in models))
            second.process(second.job(invalidate_lap=(rows[0]['session'], 1)))
            self.assertTrue(all(r['state'] == 'STALE' for r in second.view()['result']['models']))


if __name__ == '__main__':
    unittest.main()
