import copy
import unittest

from slip_events import METHOD_LABELS, build_feedback, clean_presentation
from slip_history import CHECKS, MAX_ROWS, digest


def passes(count=9, source='SYNTHETIC', method='body_rear_v1'):
    rows = []
    for lap in range(1, count+1):
        row = dict(game='iracing' if not source.startswith('LMU') else 'lmu',
                   source=source, method=method, phase='entry', validity='VALID',
                   lap=lap, start_s=1000.+lap*100, end_s=1020.+lap*100,
                   checks=dict.fromkeys(CHECKS, True),
                   conditions=dict(fuel=40, temp=25, compound=0, wet=0),
                   controls=dict(bb=50, abs=2, tc=2),
                   metrics=dict(time_s=10.+lap*.01, time_error_s=.01, entry_speed=40,
                                end_speed=45, corrections=0, relifts=0, settling_s=.2,
                                brake_at_turnin=.1, peak_deg=3.+lap*.01))
        for key in ('session', 'scope', 'corner', 'window', 'geometry', 'calibration', 'tyre_epoch', 'setup'):
            row[key] = digest(['event-test', key])
        rows.append(row)
    return rows


def envelope(rows=None, **kwargs):
    rows = passes() if rows is None else rows
    return build_feedback(rows[-1], rows[:-1], epoch=3, exit_at=10., **kwargs)


class SlipEventTests(unittest.TestCase):
    def test_completed_pass_observation_and_provenance(self):
        result = envelope(corner_label='T7', window_label='진입→출구 100m 뒤')
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['sample_count'], 8)
        event, view = result['event'], result['presentation']
        self.assertEqual(event['exit_at'], 10.)
        self.assertEqual(event['comparison'], 'within')
        self.assertAlmostEqual(event['delta_s'], .07)
        self.assertEqual(view['corner_label'], 'T7')
        self.assertEqual(view['fast_count'], 3)
        self.assertEqual(view['method_label'], '뒤 슬립 추정')
        self.assertFalse(result['coaching_eligible'])
        self.assertIn('SYNTHETIC_EVIDENCE_ONLY', result['reason_codes'])
        self.assertEqual(clean_presentation(view, event), view)

    def test_color_uses_unrounded_half_degree_boundary(self):
        rows = passes()
        for row in rows[:-1]:
            row['metrics']['peak_deg'] = 3.
        for peak, expected in ((3.5, 'within'), (3.50001, 'above'), (2.5, 'within'), (2.49999, 'below')):
            with self.subTest(peak=peak):
                rows[-1]['metrics']['peak_deg'] = peak
                self.assertEqual(envelope(rows)['event']['comparison'], expected)

    def test_source_phase_geometry_window_setup_and_session_separate(self):
        for field in ('source', 'phase', 'method', 'scope', 'corner', 'window', 'geometry',
                      'calibration', 'tyre_epoch', 'setup', 'session'):
            with self.subTest(field=field):
                rows = passes()
                rows[0][field] = {'source': 'IRACING_IBT', 'phase': 'mid',
                                  'method': 'body_beta_v1'}.get(field, digest(['other', field]))
                self.assertIsNone(envelope(rows)['event'])

    def test_unknown_checks_or_measurements_withhold_current(self):
        fields = [('checks', k) for k in CHECKS]
        fields += [('conditions', 'fuel'), ('controls', 'abs'), ('metrics', 'peak_deg'),
                   ('metrics', 'end_speed'), ('metrics', 'time_s'), ('metrics', 'corrections')]
        for category, key in fields:
            for missing in (None, False, float('nan')):
                with self.subTest(category=category, key=key, missing=missing):
                    rows = passes(); rows[-1][category][key] = missing
                    self.assertIsNone(envelope(rows)['event'])

    def test_unknown_candidate_or_provisional_lap_does_not_count(self):
        for change in ('check', 'metric', 'PROVISIONAL', 'INVALID'):
            rows = passes()
            if change == 'check': rows[0]['checks']['solo'] = False
            elif change == 'metric': rows[0]['metrics']['settling_s'] = None
            else: rows[0]['validity'] = change
            self.assertEqual(envelope(rows)['sample_count'], 7)

    def test_future_overlap_and_current_lap_do_not_count(self):
        rows = passes()
        for replacement in (copy.deepcopy(rows[-1]), dict(rows[0], lap=10),
                            dict(rows[0], end_s=rows[-1]['start_s']),
                            dict(rows[0], start_s=3000., end_s=3020.)):
            changed = copy.deepcopy(rows); changed[0] = replacement
            self.assertIsNone(envelope(changed)['event'])

    def test_duplicates_cannot_supply_independent_evidence_and_conflicts_drop(self):
        rows = passes()
        self.assertEqual(build_feedback(rows[-1], rows[:7]*2, epoch=3, exit_at=10)['sample_count'], 7)
        exact = build_feedback(rows[-1], rows[:-1]*2, epoch=3, exit_at=10)
        self.assertEqual(exact['sample_count'], 8)
        conflicting = copy.deepcopy(rows[0]); conflicting['metrics']['peak_deg'] = 8.
        for previous in (rows[:-1]+[conflicting], [conflicting]+rows[:-1]):
            self.assertEqual(build_feedback(rows[-1], previous, epoch=3, exit_at=10)['sample_count'], 7)

    def test_late_invalidation_other_source_or_phase_withholds_lap(self):
        rows = passes()
        for invalid in (dict(rows[0], validity='INVALID', phase='mid'),
                        dict(rows[0], validity='INVALID', source='IRACING_IBT')):
            result = build_feedback(rows[-1], rows[:-1]+[invalid], epoch=3, exit_at=10.)
            self.assertEqual(result['sample_count'], 7)
        invalid = dict(rows[-1], validity='INVALID', phase='exit')
        result = build_feedback(rows[-1], rows[:-1]+[invalid], epoch=3, exit_at=10.)
        self.assertEqual(result['reason_codes'], ['INVALIDATED_LAP'])

    def test_condition_matching_and_stability_filters_are_kept(self):
        for container, key, value in (('conditions', 'fuel', 47), ('conditions', 'temp', 29),
                                      ('conditions', 'compound', 1), ('controls', 'tc', 3),
                                      ('metrics', 'entry_speed', 44), ('metrics', 'end_speed', 44),
                                      ('metrics', 'corrections', 2), ('metrics', 'relifts', 2),
                                      ('metrics', 'settling_s', .6)):
            with self.subTest(key=key):
                rows = passes(); rows[0][container][key] = value
                self.assertIsNone(envelope(rows)['event'])

    def test_bad_context_untrusted_container_and_history_limits(self):
        rows = passes()
        for value in (None, {}, 'bad', [rows[0]]*(MAX_ROWS+1)):
            self.assertIsNone(build_feedback(rows[-1], value, epoch=3, exit_at=10)['event'])
        for key, value in (('source', []), ('method', {}), ('game', []), ('lap', True)):
            invalid = dict(rows[-1]); invalid[key] = value
            self.assertIsNone(build_feedback(invalid, rows[:-1], epoch=3, exit_at=10)['event'])
        for args in (dict(epoch=True, exit_at=10), dict(epoch=3, exit_at=True),
                     dict(epoch=3, exit_at=-1), dict(epoch=3, exit_at=float('inf')),
                     dict(epoch=3, exit_at=10, kind=[]),
                     dict(epoch=3, exit_at=10, corner_label='T7\ncommand')):
            self.assertIsNone(build_feedback(rows[-1], rows[:-1], **args)['event'])

    def test_evidence_cap_and_model_snapshot_identity(self):
        rows = passes(140)
        result = envelope(rows)
        self.assertEqual(result['sample_count'], 120)
        self.assertEqual(result['presentation']['fast_count'], 30)
        model_id = result['event']['model_id']
        rows[0]['metrics']['peak_deg'] = 9.
        self.assertEqual(envelope(rows)['event']['model_id'], model_id)
        rows[-2]['metrics']['peak_deg'] = 9.
        # Only the selected reference support defines a model revision.
        self.assertEqual(envelope(rows)['event']['model_id'], model_id)
        rows[20]['metrics']['peak_deg'] = 9.
        self.assertNotEqual(envelope(rows)['event']['model_id'], model_id)

    def test_body_beta_and_wheel_method_do_not_claim_rear_axle(self):
        for method in METHOD_LABELS:
            result = envelope(passes(method=method))
            self.assertEqual(result['presentation']['method_label'], METHOD_LABELS[method])
        result = envelope(passes(source='LMU_DUCKDB', method='wheel_pair_mean_v1'))
        self.assertEqual(result['presentation']['method_label'], '바퀴 평균 슬립')

    def test_presentation_allowlist_correlation_and_no_policy_overwrite(self):
        result = envelope(); value = result['presentation']; event = result['event']
        merged = dict(value, until=999999, exit_at=999999, action='brake', live_enabled=True, private_path='private')
        self.assertEqual(clean_presentation(merged), value)
        for key in ('pass_id', 'model_id', 'corner', 'window', 'epoch', 'lap', 'kind', 'comparison', 'delta_s'):
            modified = copy.deepcopy(event)
            modified[key] = 1 if isinstance(event[key], (int, float)) else 'different'
            self.assertIsNone(clean_presentation(value, modified), key)

    def test_presentation_malformed_values_never_reach_renderer(self):
        original = envelope()['presentation']
        for key, invalids in {
            'schema_version': [True, 2], 'replay_only': [False, 1], 'sample': [True, 0],
            'success_claim': [True, 0], 'epoch': [True, -1], 'lap': [True, 100001],
            'source': [[], 'OTHER'], 'method': [{}, 'unknown'], 'method_label': ['뒤 슬립'],
            'phase_label': ['fake'], 'corner_label': ['', 'x'*33, 'x\n'],
            'window_label': ['x'*65], 'peak_deg': [True, float('nan'), 181],
            'low_deg': [180], 'delta_s': [None, float('inf'), 3601],
            'fast_count': [True, 2, 31], 'tolerance_deg': [.49], 'comparison': ['above'],
        }.items():
            for invalid in invalids:
                with self.subTest(key=key, invalid=invalid):
                    value = dict(original); value[key] = invalid
                    self.assertIsNone(clean_presentation(value))

    def test_inputs_are_not_mutated_and_border_uses_same_evidence(self):
        rows = passes(); before = copy.deepcopy(rows)
        result = envelope(rows, kind='border')
        self.assertEqual(result['event']['kind'], 'border')
        self.assertEqual(rows, before)


if __name__ == '__main__':
    unittest.main()
