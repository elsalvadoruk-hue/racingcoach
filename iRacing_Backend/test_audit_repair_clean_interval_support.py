"""Synthetic native interval controls; no private fixtures or application lifecycle."""
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import analysis_support
from analysis_support import clean_segment_context


def interval_support(coverage=(0., 40.1), unknown=(), pit=()):
    return {'schema_version': 1, 'policy': 'NATIVE_HELD_INTERVALS_V1',
            'source_name': 'In Pits', 'time_unit': 's', 'interval_semantics': '[start,end)',
            'coverage_s': list(coverage), 'unknown_intervals_s': [list(p) for p in unknown],
            'pit_intervals_s': [list(p) for p in pit]}


def recording(*, game='lmu', step=.5, offset=0., contract=True):
    time = np.arange(0., 40. + step / 2, step) + offset
    channels = {'SessionTime': time, 'LapDistPct': np.linspace(0., 1., len(time)),
                'Speed': np.full(len(time), 50.), 'PlayerTrackSurface': np.full(len(time), 3.),
                'OnPitRoad': np.zeros(len(time)), 'IsOnTrack': np.ones(len(time)),
                'PlayerIncidents': np.zeros(len(time)), 'YawRate': np.zeros(len(time))}
    metadata = {'game': game, 'track_length_m': 4000.,
                'lmu_lap_support': [{'full_native_pit_support': False, 'clean_claim_supported': False,
                                     'validity_authority': 'ANALYSIS_POLICY'}]}
    if contract:
        metadata['lmu_pit_interval_support'] = interval_support()
    lap = SimpleNamespace(lap_number=1, start_idx=0, end_idx=len(time)-1, valid=False,
                          status='VALIDITY_UNKNOWN', complete=True)
    return SimpleNamespace(channels=channels, metadata=metadata, laps=[lap])


class NativeCleanIntervalTests(unittest.TestCase):
    def windows(self, telemetry):
        result = clean_segment_context(telemetry)
        self.assertEqual(result['official_laps_added'], 0)
        time = telemetry.channels['SessionTime']
        for row in result['segments']:
            self.assertEqual(row['scope'], 'COACHING_ONLY')
            self.assertIs(row['official_valid_lap'], False)
            self.assertGreaterEqual(row['duration_s'], 4.)
            self.assertGreaterEqual(row['distance_m'], 100.)
        return result, [(float(time[r['start_idx']]), float(time[r['end_idx']])) for r in result['segments']]

    def assert_unavailable(self, telemetry):
        result, windows = self.windows(telemetry)
        self.assertEqual(result['status'], 'UNAVAILABLE')
        self.assertFalse(result['coaching_ready'])
        self.assertEqual(windows, [])
        self.assertEqual(result['reason_code'], 'LMU_NATIVE_PIT_INTERVAL_SUPPORT_UNAVAILABLE')

    def test_current_supported_lmu_positive_preserves_diagnostic_authority(self):
        telemetry = recording()
        before = copy.deepcopy(telemetry.metadata)
        result, windows = self.windows(telemetry)
        self.assertEqual(result['status'], 'AVAILABLE')
        self.assertEqual(windows, [(0., 40.)])
        self.assertIs(telemetry.laps[0].valid, False)
        self.assertEqual(telemetry.laps[0].status, 'VALIDITY_UNKNOWN')
        self.assertEqual(telemetry.metadata, before)

    def test_iracing_positive_ignores_missing_or_malformed_lmu_metadata(self):
        telemetry = recording(game='iracing', contract=False)
        expected = clean_segment_context(telemetry)
        self.assertEqual(self.windows(telemetry)[1], [(0., 40.)])
        telemetry.metadata['lmu_pit_interval_support'] = {'schema_version': False}
        self.assertEqual(clean_segment_context(telemetry), expected)

    def test_subtick_unknown_and_pit_holes_split_windows_at_both_clock_phases(self):
        for field in ('unknown_intervals_s', 'pit_intervals_s'):
            for offset in (0., 1 / 120):
                with self.subTest(field=field, offset=offset):
                    telemetry = recording(step=1 / 60, offset=offset)
                    telemetry.metadata['lmu_pit_interval_support'][field] = [[15.001, 15.002]]
                    _, windows = self.windows(telemetry)
                    self.assertEqual(len(windows), 2)
                    time = telemetry.channels['SessionTime']
                    self.assertEqual(windows[0][1], float(time[time < 13.501][-1]))
                    self.assertEqual(windows[1][0], float(time[time >= 16.502][0]))
                    self.assertFalse(any(a < 15.002 and b > 15.001 for a,b in windows))
                    self.assertTrue(np.all(telemetry.channels['OnPitRoad'] == 0))

    def test_exact_half_open_buffer_start_end_and_right_restoration_once(self):
        telemetry = recording()
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(unknown=((15., 15.5),))
        _, windows = self.windows(telemetry)
        self.assertEqual(windows, [(0., 13.), (17., 40.)])
        # Both raw endpoints are known0; interval exclusion is eligibility only.
        for at in (15., 15.5, 17.):
            self.assertEqual(telemetry.channels['OnPitRoad'][int(at * 2)], 0.)

    def test_point_incident_padding_remains_independent_without_second_padding(self):
        telemetry = recording()
        telemetry.channels['PlayerIncidents'][60:] = 1
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(pit=((15., 15.5),))
        _, windows = self.windows(telemetry)
        self.assertEqual(windows, [(0., 13.), (17., 28.), (32., 40.)])

    def test_partial_coverage_never_extrapolates_at_either_boundary(self):
        telemetry = recording()
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(coverage=(10., 30.))
        self.assertEqual(self.windows(telemetry)[1], [(10., 29.5)])

    def test_unknown_prefix_tail_and_partial_coverage_preserve_safe_recovery(self):
        for coverage, unknown, expected in (
                ((0., 40.1), ((0., 5.),), [(6.5, 40.)]),
                ((0., 40.1), ((35., 40.1),), [(0., 33.)]),
                ((5., 35.), ((5., 8.), (32., 35.)), [(9.5, 30.)])):
            with self.subTest(coverage=coverage, unknown=unknown):
                telemetry = recording()
                telemetry.metadata['lmu_pit_interval_support'] = interval_support(coverage=coverage, unknown=unknown)
                self.assertEqual(self.windows(telemetry)[1], expected)

    def test_missing_interval_contract_cannot_be_certified_by_old_token(self):
        telemetry = recording(contract=False)
        telemetry.metadata['lmu_observation_contract_version'] = 'units-validity-support-segment-v1'
        self.assert_unavailable(telemetry)

    def test_fully_unknown_or_pit_coverage_yields_no_clean_claim(self):
        for field in ('unknown_intervals_s', 'pit_intervals_s'):
            with self.subTest(field=field):
                telemetry = recording()
                telemetry.metadata['lmu_pit_interval_support'][field] = [[0., 40.1]]
                result, windows = self.windows(telemetry)
                self.assertEqual(windows, [])
                self.assertFalse(result['coaching_ready'])

    def test_malformed_header_versions_policy_source_units_and_semantics_refuse(self):
        for key, values in {
                'schema_version': (None, False, True, 1., '1', 2),
                'policy': (None, 'OLD', 1), 'source_name': (None, 'OnPitRoad', 'InPits'),
                'time_unit': (None, 'ms', 'S'), 'interval_semantics': (None, '[start,end]', '(start,end)')}.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    telemetry = recording()
                    telemetry.metadata['lmu_pit_interval_support'][key] = value
                    self.assert_unavailable(telemetry)

    def test_missing_fields_and_nonobject_support_refuse(self):
        for value in (None, [], 'current', 1):
            telemetry = recording()
            telemetry.metadata['lmu_pit_interval_support'] = value
            self.assert_unavailable(telemetry)
        for key in interval_support():
            telemetry = recording()
            del telemetry.metadata['lmu_pit_interval_support'][key]
            self.assert_unavailable(telemetry)

    def test_malformed_finite_numeric_coverage_refuses(self):
        for bounds in (None, [], [0], [0,1,2], [0,0], [2,1], [False,40], [0,True],
                       ['0',40], [0,np.nan], [-np.inf,40], [0,np.inf], [0,10**400]):
            with self.subTest(bounds=bounds):
                telemetry = recording()
                telemetry.metadata['lmu_pit_interval_support']['coverage_s'] = bounds
                self.assert_unavailable(telemetry)

    def test_malformed_interval_pairs_order_overlap_and_outside_coverage_refuse(self):
        bad = (None, [None], [[1]], [[1,2,3]], [[2,2]], [[3,2]], [[False,2]],
               [['1',2]], [[1,np.nan]], [[1,np.inf]], [[-1,2]], [[39,41]],
               [[10,12],[5,7]], [[5,10],[9,12]], [[1,10**400]])
        for field in ('unknown_intervals_s','pit_intervals_s'):
            for intervals in bad:
                with self.subTest(field=field, intervals=intervals):
                    telemetry = recording()
                    telemetry.metadata['lmu_pit_interval_support'][field] = intervals
                    self.assert_unavailable(telemetry)

    def test_conflicting_unknown_and_pit_classification_refuses_but_adjacent_is_valid(self):
        telemetry = recording()
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(unknown=((10.,12.),), pit=((11.,13.),))
        self.assert_unavailable(telemetry)
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(unknown=((10.,12.),), pit=((12.,13.),))
        self.assertEqual(self.windows(telemetry)[1], [(0.,8.), (14.5,40.)])

    def test_multiple_expanded_intervals_union_without_losing_last_end(self):
        telemetry = recording()
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(unknown=((10.,10.5),(12.,13.)), pit=((20.,21.),))
        self.assertEqual(self.windows(telemetry)[1], [(0.,8.), (22.5,40.)])

    def test_raw_arrays_lap_and_native_validity_evidence_are_never_mutated(self):
        telemetry = recording(step=1 / 60)
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(unknown=((15.001,15.002),))
        channels = {name: values.copy() for name,values in telemetry.channels.items()}
        metadata, lap = copy.deepcopy(telemetry.metadata), copy.deepcopy(vars(telemetry.laps[0]))
        self.windows(telemetry)
        for name,values in channels.items():
            np.testing.assert_array_equal(telemetry.channels[name], values)
        self.assertEqual(telemetry.metadata, metadata)
        self.assertEqual(vars(telemetry.laps[0]), lap)

    def test_existing_point_channel_speed_surface_pit_yaw_and_clock_guards_remain(self):
        for name, value in (('Speed',3.), ('PlayerTrackSurface',0.), ('OnPitRoad',1.),
                            ('IsOnTrack',0.), ('YawRate',4.), ('SessionTime',np.nan)):
            with self.subTest(name=name):
                telemetry = recording()
                telemetry.channels[name][:] = value
                self.assertFalse(clean_segment_context(telemetry)['coaching_ready'])
        telemetry = recording()
        telemetry.channels.pop('OnPitRoad')
        self.assertFalse(clean_segment_context(telemetry)['coaching_ready'])

    def test_minimum_duration_distance_and_official_lap_policy_stay(self):
        telemetry = recording()
        telemetry.metadata['lmu_pit_interval_support'] = interval_support(coverage=(10.,13.5))
        self.assertFalse(clean_segment_context(telemetry)['coaching_ready'])
        telemetry = recording()
        telemetry.metadata['track_length_m'] = 90.
        self.assertFalse(clean_segment_context(telemetry)['coaching_ready'])
        telemetry = recording()
        telemetry.laps[0].valid = True
        result, windows = self.windows(telemetry)
        self.assertEqual(windows, [])
        self.assertIs(telemetry.laps[0].valid, True)

    def test_interval_contract_is_validated_once_before_multiple_laps(self):
        telemetry = recording()
        telemetry.laps = [SimpleNamespace(lap_number=i, start_idx=a, end_idx=b, valid=False,
                                          status='VALIDITY_UNKNOWN')
                          for i,a,b in ((1,0,20), (2,21,40), (3,41,80))]
        with patch.object(analysis_support, '_native_clean_interval_support',
                          wraps=analysis_support._native_clean_interval_support) as validate:
            result = clean_segment_context(telemetry)
        self.assertEqual(validate.call_count, 1)
        self.assertEqual(len(result['segments']), 3)


if __name__ == '__main__':
    unittest.main()
