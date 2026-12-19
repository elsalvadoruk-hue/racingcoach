import copy
import json
import unittest
from unittest.mock import patch

from slip_history import CHECKS, MAX_ROWS, clean_pass, digest
from slip_practical import build_practical_feedback, build_practical_exit_feedback, clean_practical_presentation
from test_slip_events import passes


def observations(count=5):
    rows = passes(count, source='IRACING_LIVE')
    for row in rows:
        row['checks'] = dict.fromkeys(CHECKS, False)
        row['checks']['source_verified'] = True
        row['practical'] = dict(schema_version=1, run_hash=digest('live-run'),
            producer_generation=3, stint_id=digest('stint'), window_complete=True,
            phase_complete=True, phase_method='native_input_phase_v1')
        # Native producer intentionally records an unknown tyre epoch per lap;
        # ordinary comparison uses its separate observed stint boundary.
        row['tyre_epoch'] = digest(['unknown-tyre', row['lap']])
    rows[-1]['validity'] = 'PROVISIONAL'
    return rows


def build(rows, **kwargs):
    options = dict(epoch=8, exit_at=2000., run_id='live-run', trusted_live=True)
    options.update(kwargs)
    return build_practical_feedback(rows[-1], rows[:-1], **options)


class SlipPracticalTests(unittest.TestCase):
    def test_skip_unrelated_trace_rows_before_cleaning_but_validate_all_possible_matches(self):
        import numpy as np
        rows = observations(5)
        expected = build(rows)
        others = [dict(rows[0], **changes) for changes in (
            dict(corner=digest('other')), dict(phase='exit'), dict(window=digest('other')),
            dict(corner=[]), dict(phase=None), dict(window={}), dict(corner=np.array(['a', 'b'])))] * 40
        same = [dict(rows[0], method='synthetic'), dict(rows[0], checks={}), dict(rows[0], validity='INVALID')]
        with patch('slip_practical.clean_pass', wraps=clean_pass) as validated:
            actual = build([*others, *same, *rows])
            self.assertEqual(validated.call_count, len(same)+len(rows))
        # The same-lap invalid duplicate conflicts and cannot be reused.
        self.assertEqual(actual['sample_count'], expected['sample_count']-1)
        self.assertEqual(build([*others, *rows]), expected)
        self.assertEqual(build([*others]*8 + rows)['reason_codes'], ['HISTORY_LIMIT_OR_FORMAT'])

    def test_first_corner_observation_preserves_unverified_physics(self):
        rows = observations(1); before = copy.deepcopy(rows)
        result = build(rows)
        self.assertEqual(result['status'], 'available')
        view = result['presentation']
        self.assertEqual(view['reference_state'], 'observation')
        self.assertEqual(view['comparison'], 'unreferenced')
        self.assertEqual(view['prior_count'], 0)
        self.assertIsNone(view['delta_deg']); self.assertIsNone(view['delta_s'])
        self.assertFalse(view['checks']['origin_verified'])
        self.assertFalse(view['checks']['full_window'])
        self.assertFalse(result['capabilities']['physical_validation'])
        self.assertFalse(result['learning_eligible'])
        self.assertEqual(rows, before)
        self.assertEqual(clean_practical_presentation(view, result['event']), view)
        json.dumps(result, allow_nan=False)

    def test_one_or_two_previous_passes_are_tentative(self):
        for count in (2, 3):
            with self.subTest(count=count):
                result = build(observations(count)); view = result['presentation']
                self.assertEqual(view['prior_count'], count-1)
                self.assertEqual(view['reference_state'], 'provisional')
                self.assertEqual(view['comparison'], 'provisional')
                self.assertIsNone(view['low_deg']); self.assertIsNone(view['high_deg'])
                self.assertIsNotNone(view['delta_deg'])

    def test_three_previous_passes_make_observed_range_not_fast_target(self):
        rows = observations(4)
        for row, peak, time in zip(rows, (5., 2., 3., 4.), (11., 10., 9., 10.5)):
            row['metrics'].update(peak_deg=peak, time_s=time)
        view = build(rows)['presentation']
        self.assertEqual(view['reference_state'], 'range')
        self.assertEqual((view['low_deg'], view['high_deg'], view['reference_peak_deg']), (2., 5., 3.))
        self.assertEqual(view['comparison'], 'within')
        self.assertEqual(view['delta_deg'], 1.)
        self.assertEqual(view['reference_time_s'], 10.)
        self.assertEqual(view['delta_s'], .5)
        self.assertEqual(view['reference_label'], '최근 같은 코너 통과')
        self.assertNotIn('fast_count', view)
        self.assertFalse(view['success_claim'])

    def test_range_direction_reports_magnitude_without_success(self):
        rows = observations(4)
        for row in rows[:-1]: row['metrics']['peak_deg'] = 3.
        for peak, expected in ((2.9, 'below'), (3., 'within'), (3.1, 'above')):
            rows[-1]['metrics']['peak_deg'] = peak
            view = build(rows)['presentation']
            self.assertEqual(view['comparison'], expected)
            self.assertFalse(view['success_claim'])

    def test_real_source_and_private_call_authentication_required(self):
        rows = observations()
        for trusted in (False, None, 1, 'true'):
            self.assertIsNone(build(rows, trusted_live=trusted)['event'])
        for source in ('SYNTHETIC', 'IRACING_IBT', 'LMU_PYTHON', 'LMU_DUCKDB'):
            changed = copy.deepcopy(rows); changed[-1]['source'] = source
            self.assertIsNone(build(changed)['event'])
        for key in ('sample', 'replay_only'):
            changed = copy.deepcopy(rows); changed[-1][key] = True
            self.assertIsNone(build(changed)['event'])

    def test_partial_invalid_or_unverified_current_is_withheld(self):
        for section, key, value in (('practical', 'window_complete', False),
                                    ('practical', 'phase_complete', False),
                                    ('checks', 'source_verified', False),
                                    ('metrics', 'peak_deg', None)):
            rows = observations(); rows[-1][section][key] = value
            self.assertIsNone(build(rows)['event'])
        rows = observations(); rows[-1]['validity'] = 'INVALID'
        self.assertIsNone(build(rows)['event'])

    def test_run_stint_setup_model_source_and_phase_do_not_mix(self):
        for key in ('session', 'scope', 'corner', 'window', 'geometry', 'calibration', 'setup'):
            rows = observations(2); rows[0][key] = digest(['other', key])
            self.assertEqual(build(rows)['sample_count'], 0, key)
        for key, value in (('source', 'IRACING_IBT'), ('phase', 'exit'), ('method', 'body_beta_v1')):
            rows = observations(2); rows[0][key] = value
            self.assertEqual(build(rows)['sample_count'], 0, key)
        for key, value in (('run_hash', digest('other')), ('stint_id', digest('pit-after')),
                           ('producer_generation', 4), ('phase_method', 'position_fallback_v1')):
            rows = observations(2); rows[0]['practical'][key] = value
            self.assertEqual(build(rows)['sample_count'], 0, key)
        self.assertIsNone(build(observations(), run_id='different-run')['event'])

    def test_unknown_conditions_and_fuel_change_keep_observation(self):
        rows = observations(5)
        for row in rows:
            row['conditions']['fuel'] = 70-row['lap']*3
            row['conditions']['wet'] = None
            row['controls']['bb'] = None
        view = build(rows)['presentation']
        self.assertEqual(view['prior_count'], 4)
        self.assertIn('FUEL_DIFFERENT', view['condition_notes'])
        self.assertIn('WET_UNKNOWN', view['condition_notes'])
        self.assertIn('BB_UNKNOWN', view['condition_notes'])
        self.assertEqual(view['condition_differences'][0]['reference_min'], 58.)

    def test_known_tyre_and_control_changes_exclude_prior_without_blocking_observation(self):
        for category, key in (('conditions', 'compound'), ('controls', 'bb'),
                               ('controls', 'abs'), ('controls', 'tc')):
            rows = observations(2); rows[0][category][key] += 1
            result = build(rows)
            self.assertEqual(result['status'], 'available')
            self.assertEqual(result['sample_count'], 0, key)
            rows[0][category][key] = None
            result = build(rows)
            self.assertEqual(result['sample_count'], 1, key)
            self.assertIn(key.upper()+'_UNKNOWN', result['presentation']['condition_notes'])

    def test_future_same_lap_overlap_and_incomplete_priors_do_not_count(self):
        mutations = (lambda r: r.update(lap=6),
                     lambda r: r.update(end_s=1500.), lambda r: r.update(validity='PROVISIONAL'),
                     lambda r: r.update(validity='INVALID'),
                     lambda r: r['practical'].update(phase_complete=False))
        for change in mutations:
            rows = observations(5); change(rows[0])
            self.assertEqual(build(rows)['sample_count'], 3)
        rows = observations(5); rows[0]['lap'] = 5
        self.assertEqual(build(rows)['reason_codes'], ['CURRENT_OBSERVATION_CONFLICT'])

    def test_duplicate_and_conflicting_references_do_not_inflate_count(self):
        rows = observations(5)
        result = build_practical_feedback(rows[-1], rows[:-1]*3, epoch=8, exit_at=2000.,
                                           run_id='live-run', trusted_live=True)
        self.assertEqual(result['sample_count'], 4)
        conflict = copy.deepcopy(rows[0]); conflict['metrics']['peak_deg'] = 50.
        result = build([*rows[:-1], conflict, rows[-1]])
        self.assertEqual(result['sample_count'], 3)
        invalid = copy.deepcopy(rows[0]); invalid['validity'] = 'INVALID'
        self.assertEqual(build([*rows[:-1], invalid, rows[-1]])['sample_count'], 3)

    def test_current_conflict_with_history_is_rejected(self):
        rows = observations(); conflict = copy.deepcopy(rows[-1]); conflict['metrics']['peak_deg'] = 8.
        self.assertIsNone(build([*rows[:-1], conflict, rows[-1]])['event'])
        self.assertEqual(build([*rows[:-1], copy.deepcopy(rows[-1]), rows[-1]])['sample_count'], 4)

    def test_local_invalid_other_corner_does_not_poison_normal_corner(self):
        rows = observations(); invalid = copy.deepcopy(rows[0])
        invalid['corner'] = digest('different-corner'); invalid['validity'] = 'INVALID'
        self.assertEqual(build([*rows[:-1], invalid, rows[-1]])['sample_count'], 4)

    def test_missing_time_only_withholds_time_comparison(self):
        for current in (False, True):
            rows = observations(); rows[-1 if current else 0]['metrics']['time_error_s'] = None
            result = build(rows); view = result['presentation']
            self.assertEqual(result['sample_count'], 4)
            self.assertIsNotNone(view['delta_deg'])
            self.assertIsNone(view['delta_s'])
            self.assertIsNone(view['metric_comparisons']['time_s']['delta'])

    def test_speed_and_input_metrics_compare_only_observed_fields(self):
        rows = observations(4)
        for row, speed, correction in zip(rows, (40, 42, 44, 46), (0, 2, None, 3)):
            row['metrics'].update(end_speed=speed, corrections=correction, settling_s=None)
        comparisons = build(rows)['presentation']['metric_comparisons']
        self.assertEqual(comparisons['end_speed'], dict(current=46., reference=42., delta=4., prior_count=3))
        self.assertEqual(comparisons['corrections'], dict(current=3., reference=1., delta=2., prior_count=2))
        self.assertEqual(comparisons['settling_s'], dict(current=None, reference=None, delta=None, prior_count=0))

    def test_history_is_bounded_and_uses_latest_120(self):
        rows = observations(125)
        result = build(rows)
        self.assertEqual(result['sample_count'], 120)
        self.assertEqual(result['support_laps'][0][1], 5)
        self.assertIsNone(build([rows[0]]*MAX_ROWS+[rows[-1], rows[-1]])['event'])

    def test_exit_is_transient_and_never_invents_completed_outcome(self):
        rows = observations(); current = copy.deepcopy(rows[-1])
        current.update(observation_kind='exit', outcome_ready=False, lap_valid_so_far=True,
                       corner_complete=False, phase_complete=False)
        for key in ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s'):
            current['metrics'][key] = None
        result = build_practical_exit_feedback(current, rows[:-1], epoch=8, exit_at=2000.,
                                                run_id='live-run', trusted_live=True)
        self.assertEqual(result['status'], 'available')
        view = result['presentation']
        self.assertEqual(view['kind'], 'border'); self.assertFalse(view['outcome_ready'])
        self.assertIsNone(view['delta_s']); self.assertEqual(view['prior_count'], 4)
        self.assertIsNone(view['metric_comparisons']['end_speed']['current'])
        self.assertIsNone(build([*rows[:-1], current])['event'])
        self.assertEqual(build([*rows[:-1], current, rows[-1]])['sample_count'], 4)
        current['lap_valid_so_far'] = False
        self.assertIsNone(build_practical_exit_feedback(current, rows[:-1], epoch=8, exit_at=2000.,
                            run_id='live-run', trusted_live=True)['event'])

    def test_renderer_rejects_mismatched_or_invented_numeric_claims(self):
        result = build(observations()); view = result['presentation']
        for key, value in (('prior_count', 0), ('comparison', 'below'), ('delta_deg', 99),
                           ('reference_state', 'observation'), ('success_claim', True),
                           ('delta_s', float('inf')), ('high_deg', None), ('time_error_s', -1),
                           ('source', 'SYNTHETIC'), ('learning_eligible', True)):
            changed = copy.deepcopy(view); changed[key] = value
            self.assertIsNone(clean_practical_presentation(changed, result['event']), key)
        changed = copy.deepcopy(view); changed['metric_comparisons']['end_speed']['delta'] = 12
        self.assertIsNone(clean_practical_presentation(changed, result['event']))

    def test_malformed_inputs_are_withheld_without_exceptions(self):
        for value in (None, [], {}, 7, 'row'):
            self.assertIsNone(build([value])['event'])
            self.assertIsNone(clean_practical_presentation(value))
        for key, value in (('peak_deg', 10**500), ('peak_deg', True), ('peak_deg', float('nan'))):
            rows = observations(); rows[-1]['metrics'][key] = value
            self.assertIsNone(build(rows)['event'])
        for key, value in (('schema_version', True), ('run_hash', []), ('producer_generation', True),
                           ('stint_id', 'unknown'), ('phase_complete', 1)):
            rows = observations(); rows[-1]['practical'][key] = value
            self.assertIsNone(build(rows)['event'])

    def test_malformed_render_containers_do_not_raise(self):
        view = build(observations())['presentation']
        for key in ('method', 'phase', 'condition_notes', 'checks', 'metric_comparisons'):
            for value in ([], {}, None, 10**500):
                with self.subTest(key=key, value_type=type(value).__name__):
                    if key == 'condition_notes' and value == []:
                        value = [None]
                    changed = copy.deepcopy(view); changed[key] = value
                    self.assertIsNone(clean_practical_presentation(changed))


if __name__ == '__main__':
    unittest.main()
