"""Versioned pedal evidence keeps legacy reads and physical response independent."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from analysis_external import ExternalAnalysis
from analysis_models import SessionMode
from closed_loop_coach import detailed_corner_diagnosis, first_deviation
from corner_measurements import CornerMeasurements
from driver_history import DriverHistoryStore
from driver_history_inputs import current_inputs, measure_source_inputs, outdated_input_sources
from driver_history_summary import build_source_summary
from driver_style import build_style, validate_inputs
from ibt_reader import IBTReader
from live_drill import measured_inputs
from pedal_intent import telemetry_pedal
from telemetry_types import VariableHeader
from test_driver_history_worker import synthetic_ibt
from test_driver_style import drive, measured_input, telemetry


CURRENT = 'driver-inputs-v3'
PREVIOUS = 'driver-inputs-v2'
GUARDED = 'shift_guarded_processed_v1'
PROCESSED = 'processed_only_v1'


def style(rows):
    return build_style(rows, {row['drive_id']: (row['test_laps'], set()) for row in rows})


def pedal_telemetry():
    sample = telemetry()
    sample.channels.update(ThrottleRaw=sample.channels['Throttle'].copy(),
                           Gear=np.full(len(sample.channels['SessionTime']), 3.))
    sample.variables = {name: VariableHeader(4, 0, 1, False, name, '', unit)
                        for name, unit in [('SessionTime', 's'), ('Throttle', '%'),
                                           ('ThrottleRaw', '%'), ('Gear', '')]}
    return sample


def drill_trace(*, raw=True):
    result = []
    for stamp in np.arange(0., 10.0001, .02):
        pct = .1 + stamp * .04
        driver = 1. if pct >= .28 else 0.
        processed = .4 if .298 <= pct <= .306 else driver
        sample = dict(distance_pct=float(pct), session_time=float(stamp), throttle=processed,
                      brake=.4 if pct < .25 else 0., steering_rad=.1, yaw_rate=.1,
                      lat_accel=3., abs_active=False, speed_mps=30. + stamp * 2.)
        if raw:
            sample.update(throttle_raw=driver, gear=3. if pct < .302 else 4.,
                slip_observation=dict(source='IRACING_LIVE', timestamp_s=float(stamp),
                    source_contract_version=1, coordinate_version='iracing_forward_left_v1',
                    channel_units={'SessionTime': 's', 'Throttle': '%', 'ThrottleRaw': '%', 'Gear': ''},
                    unit_counts={'SessionTime': 1, 'Throttle': 1, 'ThrottleRaw': 1, 'Gear': 1}))
        result.append(sample)
    return result


def corner(*, method=GUARDED, issue='DRIVER_VARIANCE'):
    common = dict(brake_start_pct=.15, brake_release_pct=.22, min_speed_pct=.25,
                  min_speed_kph=110., exit_speed_kph=160., avg_abs_steer_deg=5.,
                  steering_efficiency=1., steering_corrections=0, avg_abs_yaw_rate=.1,
                  abs_duty_pct=0., distance_resolution_m=.5)
    target = dict(common, driver_input_method=method, throttle_first_pct=.31,
                  full_throttle_pct=.33, coast_time_s=.2, throttle_relifts=3)
    reference = dict(common, throttle_first_pct=.28, full_throttle_pct=.30,
                     coast_time_s=0., throttle_relifts=0)
    return dict(id='C1', label='C1', speed_class='HIGH', delta_s=.1, entry_pct=.1,
                issue_type=issue, target=target, reference=reference,
                reference_consensus=dict(loss_agreement_ratio=.9))


class PedalBodyCompatibilityTests(unittest.TestCase):
    def test_previous_input_payload_still_reads_and_renders_without_relabeling(self):
        previous = measured_input(input_version=PREVIOUS)
        self.assertEqual(validate_inputs(previous), previous)
        report = style([drive(1, inputs=previous)])
        self.assertEqual(report['items'][0]['value'], previous['brake_steer']['overlap_pct'])
        self.assertEqual(report['items'][0]['event_count'], 6)
        self.assertNotIn('INPUT_SUMMARY_OUTDATED', report['items'][0]['reason_codes'])
        self.assertFalse(current_inputs(dict(input_version=PREVIOUS)))

    def test_current_input_evidence_cannot_pool_previous_sessions_in_either_order(self):
        previous = measured_input(input_version=PREVIOUS)
        current = measured_input(input_version=CURRENT)
        current['brake_steer'].update(overlap_pct=0., linked_count=0, separated_count=3)
        rows = [drive(i, inputs=previous) for i in (1, 2, 3)] + [drive(4, inputs=current)]
        before = deepcopy(rows)
        for ordered in (rows, list(reversed(rows))):
            item = style(ordered)['items'][0]
            self.assertEqual(item['value'], 0.)
            self.assertEqual(item['event_count'], 6)
            self.assertEqual(item['session_count'], 1)
            self.assertEqual(item['status'], 'OBSERVATION_ONLY')
            self.assertIn('INPUT_SUMMARY_OUTDATED', item['reason_codes'])
        self.assertEqual(rows, before)

    def test_one_drive_with_mixed_lap_versions_uses_only_current_laps(self):
        previous = measured_input(input_version=PREVIOUS)
        current = measured_input(input_version=CURRENT)
        current['brake_steer'].update(overlap_pct=0., linked_count=0, separated_count=3)
        row = drive(1, inputs=current)
        row['test_laps'] = [dict(inputs=previous, replay_status='CONFIRMED_NON_REPLAY'),
                            dict(inputs=current, replay_status='CONFIRMED_NON_REPLAY')]
        item = style([row])['items'][0]
        self.assertEqual(item['event_count'], 3)
        self.assertEqual(item['value'], 0.)

    def test_unavailable_current_inputs_do_not_reactivate_previous_style_evidence(self):
        sample = telemetry()
        from driver_style import measure_inputs
        current = measure_inputs(sample, 0, 240, measurable=False,
                                 replay_status='UNKNOWN', game='iracing')
        rows = [drive(i, inputs=measured_input(input_version=PREVIOUS)) for i in (1, 2, 3)]
        rows.append(drive(4, inputs=current))
        self.assertTrue(all(item['status'] == 'UNAVAILABLE' for item in style(rows)['items']))

    def test_previous_history_is_read_only_and_v3_enrichment_changes_only_inputs(self):
        with tempfile.TemporaryDirectory(prefix='pedal-compat-history-') as folder:
            path = Path(folder) / 'synthetic.ibt'
            source_id = synthetic_ibt(path)
            sample = IBTReader(path).parse()
            summary = build_source_summary(sample, source_id)
            for row in summary['observations']:
                row['metrics']['input_version'] = PREVIOUS
                for lap in row['metrics']['laps']:
                    lap['inputs']['input_version'] = PREVIOUS
            store = DriverHistoryStore(Path(folder) / 'history.sqlite3')
            store.record_source(summary)
            saved_bytes = store.path.read_bytes()
            before = DriverHistoryStore(store.path).report_snapshot('iracing')
            self.assertEqual(store.path.read_bytes(), saved_bytes)
            self.assertEqual(outdated_input_sources(before), {source_id})
            observations = [row for d in before['drives'] for row in d['observations']]
            payload = measure_source_inputs(sample, source_id, observations)
            self.assertEqual(payload['input_version'], CURRENT)
            store.enrich_source_inputs(payload)
            after = store.report_snapshot('iracing')
            self.assertEqual(outdated_input_sources(after), set())
            for snapshot in (before, after):
                for d in snapshot['drives']:
                    for row in d['observations']:
                        expected = PREVIOUS if snapshot is before else CURRENT
                        self.assertEqual(row['metrics'].pop('input_version'), expected)
                        for lap in row['metrics']['laps']:
                            self.assertEqual(lap.pop('inputs')['input_version'], expected)
            self.assertEqual(after, before)

    def test_current_enrichment_rejects_previous_lap_without_partial_write(self):
        with tempfile.TemporaryDirectory(prefix='pedal-compat-atomic-') as folder:
            path = Path(folder) / 'synthetic.ibt'
            source_id = synthetic_ibt(path)
            sample = IBTReader(path).parse()
            summary = build_source_summary(sample, source_id)
            store = DriverHistoryStore(Path(folder) / 'history.sqlite3')
            store.record_source(summary)
            payload = measure_source_inputs(sample, source_id, summary['observations'])
            payload['observations'][-1]['laps'][-1]['inputs']['input_version'] = PREVIOUS
            original = store.path.read_bytes()
            with self.assertRaises(ValueError):
                store.enrich_source_inputs(payload)
            self.assertEqual(store.path.read_bytes(), original)

    def test_telemetry_wrapper_declared_bad_raw_is_unknown_not_processed_fallback(self):
        for mode in ('wrong_unit', 'missing_array', 'wrong_count', 'missing_header'):
            with self.subTest(mode=mode):
                sample = pedal_telemetry()
                if mode == 'wrong_unit': sample.variables['ThrottleRaw'] = replace(sample.variables['ThrottleRaw'], unit='percent')
                if mode == 'missing_array': sample.channels.pop('ThrottleRaw')
                if mode == 'wrong_count': sample.variables['ThrottleRaw'] = replace(sample.variables['ThrottleRaw'], count=2)
                if mode == 'missing_header': sample.variables.pop('ThrottleRaw')
                original = sample.channels['Throttle'].copy()
                result = telemetry_pedal(sample, 0, 240)
                self.assertFalse(np.any(result['valid']))
                self.assertTrue(np.all(np.isnan(result['values'])))
                np.testing.assert_array_equal(sample.channels['Throttle'], original)

    def test_telemetry_wrapper_absent_raw_preserves_processed_values(self):
        sample = telemetry()
        result = telemetry_pedal(sample, 0, 240)
        self.assertEqual(result['method'], PROCESSED)
        np.testing.assert_array_equal(result['values'], sample.channels['Throttle'])
        self.assertTrue(np.all(result['valid']))

    def test_live_drill_corrects_input_events_but_preserves_processed_drive_zone(self):
        captured = []
        original = CornerMeasurements._compute_corner_metrics
        def collect(engine, grid, *indices):
            value = original(engine, grid, *indices)
            captured.append((grid, value))
            return value
        plan = dict(start_pct=.1, entry_pct=.2, apex_pct=.3, exit_pct=.4,
                    grid_points=1001, base_metrics=dict(driver_input_method=GUARDED))
        samples = drill_trace()
        old = deepcopy(samples)
        with patch.object(CornerMeasurements, '_compute_corner_metrics', collect):
            measured_inputs(samples, plan, 1000.)
            measured_inputs(drill_trace(raw=False), dict(plan, base_metrics={}), 1000.)
        self.assertEqual(samples, old)
        observed, baseline = captured
        at_apex = int(np.argmin(abs(observed[0]['distance_pct'] - .3)))
        self.assertLess(observed[0]['Throttle'][at_apex], .5)
        self.assertGreater(observed[0]['_driver_throttle'][at_apex], .95)
        self.assertLess(observed[1]['full_throttle_pct'], baseline[1]['full_throttle_pct'])
        for key in ('drive_distance_m', 'drive_top_speed_kph', 'drive_speed_time',
                    'min_speed_kph', 'exit_speed_kph', 'braking_distance_m'):
            self.assertEqual(observed[1][key], baseline[1][key], key)
        self.assertIsNotNone(observed[1]['drive_speed_time'])

    def test_live_drill_mismatched_base_holds_input_goals_and_keeps_physical_guards(self):
        plan = dict(start_pct=.1, entry_pct=.2, apex_pct=.3, exit_pct=.4,
                    grid_points=1001, base_metrics={})
        measured = measured_inputs(drill_trace(), plan, 1000.)
        for key in ('full_throttle_pct', 'throttle_relifts', 'coast_time_s'):
            self.assertIsNone(measured[key], key)
        self.assertIsNotNone(measured['exit_speed_kph'])
        self.assertIsNotNone(measured['braking_distance_m'])

    def test_first_deviation_and_diagnosis_cannot_reintroduce_mismatched_throttle(self):
        data = corner()
        before = deepcopy(data)
        self.assertIsNone(first_deviation(data, 1000.))
        diagnosis = detailed_corner_diagnosis(data, 1000., 'GARAGE61')
        self.assertEqual(diagnosis['root_cause'], 'DRIVER_VARIANCE')
        self.assertIsNone(diagnosis['first_deviation'])
        self.assertEqual(data, before)
        data['reference']['driver_input_method'] = GUARDED
        self.assertEqual(first_deviation(data, 1000.)['event'], 'throttle_first')
        self.assertEqual(detailed_corner_diagnosis(data, 1000., 'GARAGE61')['root_cause'],
                         'THROTTLE_RETURN_LATE')

    def test_mismatched_cached_mid_corner_hint_cannot_resurrect_coasting_advice(self):
        data = corner(issue='MID_CORNER')
        diagnosis = detailed_corner_diagnosis(data, 1000., 'GARAGE61')
        self.assertEqual(diagnosis['root_cause'], 'DRIVER_VARIANCE')
        data['reference']['driver_input_method'] = GUARDED
        self.assertEqual(detailed_corner_diagnosis(data, 1000., 'GARAGE61')['root_cause'],
                         'THROTTLE_RETURN_LATE')

    def test_mismatched_pedal_keeps_independent_braking_deviation_and_diagnosis(self):
        data = corner()
        data['target'].update(brake_start_pct=.14, min_speed_kph=105.)
        self.assertEqual(first_deviation(data, 1000.)['event'], 'brake_start')
        self.assertEqual(detailed_corner_diagnosis(data, 1000., 'GARAGE61')['root_cause'],
                         'BRAKE_POINT_EARLY')

    def test_external_risk_and_setup_paths_do_not_reuse_mismatched_relifts(self):
        engine = ExternalAnalysis()
        engine.track_length_m = 1000.
        data = corner()
        external = dict(corners=[data, dict(deepcopy(data), id='C2', label='C2')],
                        top_losses=[data], decision_ready=True, decision_reference_count=4,
                        unique_driver_count=3, strong_consensus=True)
        before = deepcopy(external)
        self.assertFalse(engine._high_speed_stability_risk(external)['high_speed_stability_risk'])
        self.assertEqual(engine._external_setup_candidates(SessionMode.BASELINE_3LAP,
                         external, dict(rear_arb_blades=4.)), [])
        self.assertEqual(external, before)
        for item in external['corners']:
            item['reference']['driver_input_method'] = GUARDED
        self.assertTrue(engine._high_speed_stability_risk(external)['high_speed_stability_risk'])
        candidates = engine._external_setup_candidates(SessionMode.BASELINE_3LAP,
                     external, dict(rear_arb_blades=4.))
        self.assertTrue(any(item['category'] == 'EXIT_TRACTION' for item in candidates))

    def test_external_missing_relift_measurement_is_not_a_measured_zero(self):
        external = dict(corners=[corner(method=PROCESSED), corner(method=PROCESSED)])
        for item in external['corners']:
            item['reference']['throttle_relifts'] = None
        result = ExternalAnalysis._high_speed_stability_risk(external)
        self.assertEqual(result['risk_count'], 0)


if __name__ == '__main__':
    unittest.main()
