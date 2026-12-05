"""Offline pair comparisons cannot manufacture missing measurements or evidence."""
from copy import deepcopy
import json
import unittest

from slip_pair_review import compare_report


def fixture():
    corner = dict(id='C1', entry_pct=.2, apex_pct=.3, exit_pct=.4)
    window = dict(id='same-window', kind='corner', members=['C1'], start_pct=.1,
                  end_pct=.5, primary_entry_pct=.2, apex_pct=.3, first_exit_pct=.4)
    geometry = dict(version='geometry-v1', source='research', rear_offset_m=1.3,
                    origin_verified=False, offset_sensitivity_max_deg_per_m=1.)
    provenance = dict(version='model-v1', source='IRACING_IBT', coordinate_version='forward-left',
        methods=dict(rear_slip_deg='body_rear_v1'), channel_units=dict(rear_slip_deg='deg'),
        rear_sign='left_positive', peak_sign='corner_outward_positive', native_hz=60, geometry=geometry)
    observations = []
    for lap, duration in ((26, 4.), (27, 3.8)):
        phases = {phase: dict(value_deg=float(index)+(lap-26)*.1, start_s=lap*100.+index,
                             end_s=lap*100.+index+.3, duration_s=.3)
                  for index, phase in enumerate(('entry', 'mid', 'exit'))}
        observations.append(dict(lap=lap, corner_id='C1', segment_start_idx=(lap-26)*1000,
            segment_end_idx=(lap-25)*1000-1, corner_definition=deepcopy(corner), window_definition=deepcopy(window),
            summary=dict(provenance=deepcopy(provenance), phases=phases, comparison_eligible=True,
                         coverage=1., reason_codes=[], phase_method='native_input_phase_v1'),
            metrics=dict(time_s=duration, time_error_s=.0333333333), native_start_s=lap*100.,
            native_end_s=lap*100.+duration, checks=dict(source_verified=True, origin_verified=False,
            geometry_verified=False, full_window=False), validity='PROVISIONAL',
            reason_codes=['ORIGIN_UNVERIFIED', 'GEOMETRY_UNVERIFIED']))
    return dict(laps=[dict(lap_number=lap, start_idx=(lap-26)*1000, end_idx=(lap-25)*1000-1,
                         valid=True, complete=True, lap_time_s=84.-(lap-26)) for lap in (26, 27)],
                corners=[corner], observations=observations, vehicle='fixture', track='fixture')


class SlipPairReviewTests(unittest.TestCase):
    def test_real_nanosecond_file_metadata_is_preserved_without_metric_promotion(self):
        report = fixture()
        expected = compare_report(report, 26, 27)
        report['input_integrity'] = dict(ibt=dict(mtime_ns=1796397547861241200,
                                                size_bytes=147215731))
        original = deepcopy(report)
        self.assertEqual(compare_report(report, 26, 27), expected)
        self.assertEqual(report, original)
        # Metadata-size integers are still invalid as physical measurements.
        report['observations'][1]['metrics']['time_s'] = 1796397547861241200
        result = compare_report(report, 26, 27)
        self.assertIsNone(result['corners'][0]['outcome']['delta_s'])
        for value in (2**63, -(2**63)-1):
            report['input_integrity']['ibt']['mtime_ns'] = value
            with self.assertRaises(ValueError):
                compare_report(report, 26, 27)

    def test_same_phase_numeric_differences_preserve_zero_without_permissions(self):
        report = fixture(); original = deepcopy(report)
        result = compare_report(report, 26, 27)
        phases = result['corners'][0]['phases']
        self.assertEqual([p['phase'] for p in phases], ['entry', 'mid', 'exit'])
        self.assertEqual(phases[0]['baseline_deg'], 0.)
        for phase in phases:
            self.assertAlmostEqual(phase['delta_deg'], .1)
        outcome = result['corners'][0]['outcome']
        self.assertAlmostEqual(outcome['delta_s'], -.2)
        self.assertAlmostEqual(outcome['boundary_error_s'], .0666666666)
        self.assertEqual(outcome['status'], 'shorter')
        for flag in ('live_enabled', 'learning_eligible', 'card_enabled', 'border_enabled'):
            self.assertIs(result[flag], False)
        self.assertEqual(result['reference']['minimum_prior_passes'], 8)
        self.assertEqual(result['reference']['earlier_valid_laps'], 1)
        self.assertEqual(report, original)
        json.dumps(result, allow_nan=False)

    def test_peak_from_another_phase_never_substitutes_for_missing_phase(self):
        report = fixture()
        report['observations'][1]['summary']['phases']['entry'] = None
        report['observations'][1]['summary']['peak'] = dict(value_deg=80., phase='exit')
        phases = compare_report(report, 26, 27)['corners'][0]['phases']
        self.assertIsNone(phases[0]['target_deg'])
        self.assertIsNone(phases[0]['delta_deg'])
        self.assertIsNotNone(phases[2]['delta_deg'])

    def test_partial_coverage_and_direction_transition_withhold_angles_only(self):
        for changes in (dict(coverage=.89), dict(comparison_eligible=False),
                        dict(reason_codes=['DIRECTION_TRANSITION']), dict(comparison_eligible=1)):
            report = fixture(); report['observations'][1]['summary'].update(changes)
            row = compare_report(report, 26, 27)['corners'][0]
            self.assertTrue(all(p['delta_deg'] is None for p in row['phases']))
            self.assertIsNotNone(row['outcome']['delta_s'])

    def test_real_model_change_blocks_angles_but_sensitivity_change_does_not(self):
        report = fixture()
        report['observations'][1]['summary']['provenance']['geometry']['offset_sensitivity_max_deg_per_m'] = 9.
        self.assertEqual(compare_report(report, 26, 27)['counts']['phase_differences'], 3)
        report['observations'][1]['summary']['provenance']['geometry']['rear_offset_m'] = 1.31
        result = compare_report(report, 26, 27)
        self.assertEqual(result['counts']['phase_differences'], 0)
        self.assertEqual(result['counts']['outcome_differences'], 1)
        self.assertIn('MODEL_IDENTITY_MISMATCH', result['corners'][0]['phases'][0]['reason_codes'])

    def test_duplicate_export_not_an_independent_lap_and_conflict_rejects_pair(self):
        report = fixture(); report['observations'].append(deepcopy(report['observations'][0]))
        report['laps'].append(deepcopy(report['laps'][0]))
        result = compare_report(report, 26, 27)
        self.assertEqual(result['counts']['duplicate_observations'], 1)
        self.assertEqual(result['reference']['earlier_valid_laps'], 1)
        report['observations'][-1]['summary']['phases']['entry']['value_deg'] = 4.
        row = compare_report(report, 26, 27)['corners'][0]
        self.assertIn('OBSERVATION_CONFLICT', row['reason_codes'])
        self.assertIsNone(row['outcome']['delta_s'])
        self.assertTrue(all(p['delta_deg'] is None for p in row['phases']))

    def test_changed_boundaries_windows_and_segments_are_not_the_same_pair(self):
        for field, changes in (('corner_definition', dict(exit_pct=.41)),
                               ('window_definition', dict(end_pct=.6))):
            report = fixture(); report['observations'][1][field].update(changes)
            result = compare_report(report, 26, 27)
            self.assertEqual(result['counts']['phase_differences'], 0)
            self.assertEqual(result['counts']['outcome_differences'], 0)
        report = fixture(); report['observations'][1]['segment_start_idx'] += 1
        self.assertEqual(compare_report(report, 26, 27)['counts']['outcome_differences'], 0)

    def test_native_boundary_error_sum_covers_small_differences(self):
        for duration, status in ((4.05, 'within_sampling_error'), (4.0666666666, 'within_sampling_error'),
                                 (4.1, 'longer'), (3.9, 'shorter')):
            report = fixture(); row = report['observations'][1]
            row['metrics']['time_s'] = duration; row['native_end_s'] = row['native_start_s']+duration
            self.assertEqual(compare_report(report, 26, 27)['corners'][0]['outcome']['status'], status)

    def test_missing_error_partial_window_and_inconsistent_duration_withhold_time(self):
        for change in ('missing', 'zero', 'partial', 'mismatch'):
            report = fixture(); row = report['observations'][1]
            if change == 'missing': row['metrics']['time_error_s'] = None
            elif change == 'zero': row['metrics']['time_error_s'] = 0
            elif change == 'partial': row['reason_codes'].append('OUTCOME_WINDOW_PARTIAL')
            else: row['native_end_s'] += 1
            self.assertIsNone(compare_report(report, 26, 27)['corners'][0]['outcome']['delta_s'])

    def test_invalid_or_partial_laps_are_rejected(self):
        for field in ('valid', 'complete'):
            report = fixture(); report['laps'][1][field] = False
            with self.assertRaises(ValueError): compare_report(report, 26, 27)
        for baseline, target in ((26, 26), (True, 27), (26, 28)):
            with self.assertRaises(ValueError): compare_report(fixture(), baseline, target)

    def test_malformed_json_and_containers_fail_without_runtime_type_errors(self):
        for value in ('native', ['native'], True):
            report = fixture(); report['observations'][1]['summary']['provenance'] = value
            with self.assertRaises(ValueError): compare_report(report, 26, 27)
        for value in (float('nan'), float('inf'), 10**1000, object()):
            report = fixture(); report['observations'][1]['metrics']['time_s'] = value
            with self.assertRaises(ValueError): compare_report(report, 26, 27)
        report = fixture(); report['observations'] *= 901
        with self.assertRaises(ValueError): compare_report(report, 26, 27)
        report = fixture(); report['cyclic'] = report
        with self.assertRaises(ValueError): compare_report(report, 26, 27)

    def test_wrong_source_unknown_source_check_and_short_peak_cannot_compare(self):
        report = fixture(); report['observations'][1]['summary']['provenance']['source'] = 'IRACING_LIVE'
        result = compare_report(report, 26, 27)
        self.assertEqual(result['counts']['phase_differences'], 0)
        self.assertEqual(result['counts']['outcome_differences'], 0)
        report = fixture(); report['observations'][1]['checks']['source_verified'] = False
        self.assertEqual(compare_report(report, 26, 27)['counts']['phase_differences'], 0)
        report = fixture(); report['observations'][1]['summary']['phases']['entry']['duration_s'] = .1
        self.assertIsNone(compare_report(report, 26, 27)['corners'][0]['phases'][0]['delta_deg'])

    def test_absent_corner_observation_keeps_three_unavailable_phases(self):
        report = fixture(); report['observations'].pop()
        row = compare_report(report, 26, 27)['corners'][0]
        self.assertEqual(len(row['phases']), 3)
        self.assertIsNone(row['outcome']['delta_s'])
        self.assertIn('OBSERVATION_MISSING', row['reason_codes'])


if __name__ == '__main__':
    unittest.main()
