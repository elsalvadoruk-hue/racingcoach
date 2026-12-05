"""Readiness explains existing policy; positive evidence here is synthetic QA."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from slip_events import build_exit_feedback, build_feedback, EXIT_FLAGS
from slip_history import CHECKS, MAX_ROWS
from slip_history import clean_pass
from slip_shadow import SlipShadow
from test_slip_events import passes
from test_slip_exit_feedback import exit_observation


def completed(row=None, history=None, **context):
    rows = passes()
    return build_feedback(rows[-1] if row is None else row,
                          rows[:-1] if history is None else history,
                          **dict(dict(epoch=1, exit_at=10.), **context))


class SlipReadinessTests(unittest.TestCase):
    def test_available_count_is_actual_band_count_and_not_live_authorization(self):
        result = completed()
        diagnostic = result['readiness']
        self.assertEqual(diagnostic['schema_version'], 1)
        self.assertTrue(diagnostic['current_evaluated'])
        self.assertEqual(diagnostic['prior_comparable_count'], result['sample_count'])
        self.assertEqual(diagnostic['prior_comparable_count'], 8)
        self.assertEqual(diagnostic['count_basis'], 'PERSONAL_BAND_SAMPLE_COUNT')
        self.assertEqual(diagnostic['minimum_required_count'], 8)
        self.assertEqual(diagnostic['reason_codes'], [])
        for key in ('failed_checks', 'failed_exit_flags', 'missing_conditions',
                    'missing_controls', 'missing_metrics'):
            self.assertEqual(diagnostic[key], [], key)
        self.assertTrue(result['replay_only'])
        self.assertFalse(result['coaching_eligible'])

    def test_current_missing_evidence_explains_without_counting_history(self):
        row = passes()[-1]
        row['checks']['origin_verified'] = False
        row['checks']['geometry_verified'] = None
        row['conditions']['fuel'] = None
        row['conditions']['temp'] = float('nan')
        row['controls']['abs'] = False
        row['metrics']['end_speed'] = None
        row['metrics']['settling_s'] = -1
        row.update(setup=None, validity='PROVISIONAL')
        result = completed(row)
        diagnostic = result['readiness']
        self.assertEqual(result['reason_codes'], ['PASS_NOT_COMPARABLE'])
        self.assertEqual(diagnostic['reason_codes'], result['reason_codes'])
        self.assertEqual(diagnostic['failed_checks'], ['origin_verified', 'geometry_verified'])
        self.assertEqual(diagnostic['missing_conditions'], ['fuel', 'temp'])
        self.assertEqual(diagnostic['missing_controls'], ['abs'])
        self.assertEqual(diagnostic['missing_metrics'], ['end_speed', 'settling_s'])
        self.assertFalse(diagnostic['setup_present'])
        self.assertFalse(diagnostic['validity_ready'])
        self.assertIsNone(diagnostic['prior_comparable_count'])
        self.assertEqual(result['sample_count'], 0)
        self.assertIsNone(result['event'])

    def test_each_failed_verification_is_reported(self):
        for key in CHECKS:
            with self.subTest(key=key):
                row = passes()[-1]; row['checks'][key] = False
                self.assertEqual(completed(row)['readiness']['failed_checks'], [key])

    def test_exit_requires_only_exit_metrics_and_explicit_completeness(self):
        row = exit_observation()
        good = build_exit_feedback(row, passes()[:-1], epoch=1, exit_at=10.)
        self.assertEqual(good['status'], 'available')
        self.assertEqual(good['readiness']['missing_metrics'], [])
        self.assertEqual(good['readiness']['failed_checks'], [])
        self.assertEqual(good['readiness']['prior_comparable_count'], 8)
        self.assertIsNone(good['event']['delta_s'])
        self.assertFalse(good['event']['outcome_ready'])
        row['corner_complete'] = False
        row['metrics']['entry_speed'] = None
        bad = build_exit_feedback(row, passes()[:-1], epoch=1, exit_at=10.)
        self.assertEqual(bad['readiness']['failed_exit_flags'], ['corner_complete'])
        self.assertEqual(bad['readiness']['missing_metrics'], ['entry_speed'])
        self.assertNotIn('full_window', bad['readiness']['failed_checks'])
        self.assertIsNone(bad['readiness']['prior_comparable_count'])

    def test_exit_contract_error_does_not_invent_evidence(self):
        row = exit_observation(); row['metrics']['time_s'] = 10.
        result = build_exit_feedback(row, passes()[:-1], epoch=1, exit_at=10.)
        self.assertEqual(result['reason_codes'], ['INVALID_EXIT_OBSERVATION'])
        self.assertFalse(result['readiness']['current_evaluated'])
        self.assertIsNone(result['readiness']['prior_comparable_count'])

    def test_malformed_context_history_and_current_keep_unknown_count(self):
        for result, expected in (
            (completed(epoch=True), 'INVALID_EVENT_CONTEXT'),
            (completed(history='private-path'), 'HISTORY_LIMIT_OR_FORMAT'),
            (completed(history=[passes()[0]]*(MAX_ROWS+1)), 'HISTORY_LIMIT_OR_FORMAT'),
            (completed(row={}), 'INVALID_PASS'),
        ):
            self.assertEqual(result['reason_codes'], [expected])
            self.assertEqual(result['readiness']['reason_codes'], [expected])
            self.assertIsNone(result['readiness']['prior_comparable_count'])
            self.assertEqual(result['readiness']['minimum_required_count'], 8)
            self.assertIsNone(result['event'])

    def test_duplicates_conflicts_current_future_overlap_and_invalid_laps(self):
        rows = passes()
        conflict = deepcopy(rows[0]); conflict['metrics']['peak_deg'] = 9.
        cases = (
            (rows[:-1]*2, 8),
            (rows[:7]*2, 7),
            (rows[:-1]+[conflict], 7),
            ([conflict]+rows[:-1], 7),
            (rows[:-1]+[rows[-1], dict(rows[-1], lap=10)], 8),
            ([dict(rows[0], end_s=rows[-1]['start_s'])]+rows[1:-1], 7),
            (rows[:-1]+[dict(rows[0], validity='INVALID', phase='exit')], 7),
        )
        for history, count in cases:
            with self.subTest(count=count, history_len=len(history)):
                result = completed(history=history)
                self.assertEqual(result['sample_count'], count)
                self.assertEqual(result['readiness']['prior_comparable_count'], count)
                self.assertEqual(result['status'], 'available' if count == 8 else 'unavailable')

    def test_condition_control_entry_and_stability_filters_share_band_count(self):
        for container, key, value in (
            ('conditions', 'fuel', 47), ('conditions', 'temp', 29),
            ('conditions', 'compound', 1), ('conditions', 'wet', 1),
            ('controls', 'tc', 3), ('metrics', 'entry_speed', 44),
            ('metrics', 'end_speed', 44), ('metrics', 'corrections', 2),
            ('metrics', 'relifts', 2), ('metrics', 'settling_s', .6),
        ):
            with self.subTest(key=key):
                history = passes()[:-1]; history[0][container][key] = value
                result = completed(history=history)
                self.assertEqual(result['sample_count'], 7)
                self.assertEqual(result['readiness']['prior_comparable_count'], 7)
                self.assertEqual(result['readiness']['reason_codes'], ['REFERENCE_LEARNING'])

    def test_empty_evaluated_history_differs_from_unknown_count(self):
        result = completed(history=[])
        self.assertEqual(result['readiness']['prior_comparable_count'], 0)
        self.assertEqual(result['readiness']['reason_codes'], ['REFERENCE_LEARNING'])

    def test_current_lap_invalidated_stops_selection(self):
        rows = passes()
        result = completed(history=rows[:-1]+[dict(rows[-1], validity='INVALID', phase='exit')])
        self.assertEqual(result['reason_codes'], ['INVALIDATED_LAP'])
        self.assertIsNone(result['readiness']['prior_comparable_count'])

    def test_cap_kept_and_no_private_or_arbitrary_values_are_returned(self):
        rows = passes(140)
        rows[-1]['private_path'] = 'SECRET_PRIVATE_PATH'
        rows[-1]['checks']['SECRET_ARBITRARY_KEY'] = False
        result = completed(rows[-1], rows[:-1])
        diagnostic = result['readiness']
        self.assertEqual(diagnostic['prior_comparable_count'], 120)
        encoded = json.dumps(diagnostic, allow_nan=False)
        self.assertLess(len(encoded), 2000)
        self.assertNotIn('SECRET', encoded)
        self.assertNotIn(rows[-1]['session'], encoded)

    def test_inputs_are_unchanged_and_diagnostic_lists_are_not_shared(self):
        rows = passes(); before = deepcopy(rows)
        first = completed(rows[-1], rows[:-1])
        first['readiness']['failed_checks'].append('UNTRUSTED')
        second = completed(rows[-1], rows[:-1])
        self.assertEqual(second['readiness']['failed_checks'], [])
        self.assertEqual(rows, before)


class ShadowReadinessTests(unittest.TestCase):
    def fixture(self, kind='outcome'):
        shadow = SlipShadow()
        rows = passes(source='IRACING_LIVE')
        row = exit_observation(rows[-1]) if kind == 'exit' else rows[-1]
        window = SimpleNamespace(lap=row['lap'], corner={'id':'C1'}, kind=kind, exit_at=10.)
        job = shadow.job('run', dict(jobs=(window,)), {}, {})
        shadow.rows = {clean_pass(r)['id']:clean_pass(r) for r in rows[:-1]}
        return shadow, job, row

    def test_worker_persists_maximum_three_phase_diagnostics_without_enabling(self):
        for kind in ('outcome', 'exit'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                shadow, job, row = self.fixture(kind)
                shadow.path = Path(folder)/'shadow.json'
                result = {'exit_rows' if kind == 'exit' else 'rows':[row]*4}
                with patch('slip_shadow.analyze_live_pass', return_value=result): shadow.process(job)
                latest = shadow.view()['latest']
                self.assertEqual(len(latest['readiness']), 3)
                for diagnostic in latest['readiness']:
                    self.assertEqual(diagnostic['phase'], 'entry')
                    self.assertEqual(diagnostic['prior_comparable_count'], 8)
                self.assertFalse(latest['would_display'])
                self.assertFalse(latest['automatic_display'])
                self.assertFalse(latest['learning_eligible'])
                stored = json.loads(shadow.path.read_text(encoding='utf-8'))
                self.assertEqual(stored['latest']['readiness'], latest['readiness'])
                self.assertNotIn('event', latest['readiness'][0])
                self.assertEqual(shadow.view()['rows'], 8 if kind == 'exit' else 9)

    def test_missing_physical_evidence_reaches_live_diagnostic(self):
        shadow, job, row = self.fixture()
        row['checks']['origin_verified'] = False
        row['checks']['geometry_verified'] = False
        with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[row])): shadow.process(job)
        diagnostic = shadow.view()['latest']['readiness'][0]
        self.assertEqual(diagnostic['failed_checks'], ['origin_verified', 'geometry_verified'])
        self.assertIsNone(diagnostic['prior_comparable_count'])
        self.assertEqual(diagnostic['reason_codes'], ['PASS_NOT_COMPARABLE'])

    def test_slow_selection_leaves_status_and_invalidation_unlocked(self):
        shadow, job, row = self.fixture()
        entered, release, read = threading.Event(), threading.Event(), threading.Event()
        def selection(*args, **kwargs):
            entered.set(); release.wait(3)
            return build_feedback(*args, **kwargs)
        with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[row])), \
             patch('slip_shadow.build_feedback', side_effect=selection):
            worker = threading.Thread(target=shadow.process, args=(job,)); worker.start()
            try:
                self.assertTrue(entered.wait(2))
                def invalidate():
                    shadow.view()
                    shadow.job('run', dict(invalidate_laps=((row['session'],row['lap']),)), {}, {})
                    read.set()
                reader = threading.Thread(target=invalidate); reader.start()
                self.assertTrue(read.wait(.5), 'readiness selection held shared lock')
                reader.join(1)
            finally:
                release.set(); worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertIsNone(shadow.publication)
        latest = shadow.view()['latest']
        self.assertEqual(latest['readiness'], [])
        self.assertIn('READINESS_SUPERSEDED', latest['reason_codes'])

    def test_reset_during_readiness_cannot_republish_or_save_old_generation(self):
        shadow, job, row = self.fixture()
        def reset(*args, **kwargs):
            shadow.reset()
            return build_feedback(*args, **kwargs)
        with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[row])), \
             patch('slip_shadow.build_feedback', side_effect=reset), patch.object(shadow, '_save') as save:
            shadow.process(job)
        self.assertIsNone(shadow.view()['latest'])
        self.assertIsNone(shadow.publication)
        save.assert_not_called()

    def test_readiness_replaces_events_without_mutating_prior_snapshot(self):
        shadow, job, row = self.fixture()
        snapshots = []
        def inspect(*args, **kwargs):
            with shadow.lock:
                snapshots.append(shadow._snapshot(details=True))
            return build_feedback(*args, **kwargs)
        with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[row])), \
             patch('slip_shadow.build_feedback', side_effect=inspect):
            shadow.process(job)
        self.assertEqual(snapshots[0]['latest']['readiness'], [])
        self.assertEqual(snapshots[0]['recent'][-1]['readiness'], [])
        self.assertEqual(shadow.view()['latest']['readiness'][0]['prior_comparable_count'], 8)


if __name__ == '__main__':
    unittest.main()
