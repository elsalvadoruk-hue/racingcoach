"""Real desktop cross-file comparisons and fallback, all files/stores synthetic."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from test_rolling_best import BackToBackLaps, api

reference_catalog = api.list_external_reference_metadata


class WorkspacePersonalReferenceTests(BackToBackLaps, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.sources = {}
        for name, seconds in (('current.ibt', 55), ('best.ibt', 50), ('rain.ibt', 45)):
            source = self.telemetry([(seconds, seconds), (seconds + 2, seconds + 2)])
            path = Path(self.work.name) / name
            path.write_bytes(name.encode())
            pct = source.channels['LapDistPct']
            source.channels.update(SteeringWheelAngle=np.sin(pct * 2 * np.pi) * .2,
                TrackTemp=np.full(len(pct), 30.), AirTemp=np.full(len(pct), 20.),
                TrackWetness=np.full(len(pct), 5 if name == 'rain.ibt' else 1),
                Precipitation=np.full(len(pct), .2 if name == 'rain.ibt' else 0.),
                WeatherDeclaredWet=np.full(len(pct), name == 'rain.ibt'))
            source.metadata.update(car_platform_id='42', track_platform_id='100', car_path='gt3', track_path='monza full', track_config='GP')
            self.sources[name] = replace(source, path=path, signature=api.file_signature(path))
        self.state = {'analysis_result': None, 'last_analysis_time': None, 'file_signature': None}
        patches = self.enterContext(ExitStack())
        patches.enter_context(patch.dict(os.environ, {'IRACING_PERSONAL_REFERENCE_DB_PATH': str(Path(self.work.name) / 'library.sqlite3')}))
        patches.enter_context(patch.object(api, 'shared_sync_state', self.state))
        patches.enter_context(patch.object(api, 'memory_store', None))
        patches.enter_context(patch.object(api, 'refresh_live_practice'))
        patches.enter_context(patch.object(api, 'review_notes', return_value={'notes': [], 'pending': []}))
        patches.enter_context(patch.object(api, 'resolve_telemetry_file', side_effect=lambda name: self.sources[name].path if name in self.sources else None))
        patches.enter_context(patch.object(api.repository, 'load', side_effect=lambda path: self.sources[path.name]))
        patches.enter_context(patch.object(api, 'list_ibt_files', side_effect=lambda limit: [source.path for source in self.sources.values()]))
        # Older already-analyzed file metadata cache lacks platform IDs.
        patches.enter_context(patch.object(api, 'quick_file_visibility', side_effect=lambda path:
            {key: value for key, value in self.sources[path.name].metadata.items() if not key.endswith('_platform_id')}))
        patches.enter_context(patch.object(api, 'list_external_reference_metadata', return_value={'files': []}))
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)

    def post(self, route='session', **extra):
        return self.client.post('/api/workspace/' + route, json={'filename': 'current.ibt', 'target_lap': 2, **extra})

    def test_auto_uses_faster_other_file_and_all_charts_corners_times_agree(self):
        response = self.post(reference_selection='AUTO')
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result['defaultReferenceFile'], 'best.ibt')
        self.assertEqual(result['reference_selection'], 'AUTO')
        comparison = result['initialComparison']
        self.assertEqual(comparison['referenceTime'], 100)
        self.assertEqual(comparison['targetTime'], 110)
        self.assertEqual(comparison['delta'], 10)
        self.assertEqual(comparison['reference_filename'], 'best.ibt')
        self.assertTrue(comparison['reference_track_path'] == [] or isinstance(comparison['reference_track_path'], list))
        finite = [row['delta_s'] for row in comparison['trace'] if row['delta_s'] is not None]
        self.assertAlmostEqual(finite[-1], 10, delta=.1)
        self.assertEqual(result['analysisResult']['comparison']['reference_filename'], 'best.ibt')
        self.assertEqual(result['analysisResult']['setup_recommendation'], {})
        self.assertEqual(self.state['analysis_result']['comparison']['reference_filename'], 'best.ibt')

    def test_current_fastest_is_allowed_as_explicit_zero_baseline(self):
        self.sources.pop('best.ibt')
        response = self.post(reference_selection='AUTO')
        self.assertEqual(response.status_code, 200, response.text)
        comparison = response.json()['initialComparison']
        self.assertEqual(comparison['reference_filename'], 'current.ibt')
        self.assertEqual(comparison['delta'], 0)
        self.assertTrue(comparison['personalReference']['same_lap'])

    def test_garage61_missing_falls_back_to_condition_matched_personal_best(self):
        response = self.post(reference_mode='SINGLE', external_reference_files=['disconnected.csv'])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['defaultReferenceFile'], 'best.ibt')
        self.assertEqual(response.json()['referenceFallback'], 'GARAGE61_UNAVAILABLE')

    def test_no_token_keeps_an_explicitly_chosen_imported_garage61_lap(self):
        # A driver without a token can bring laps in from the Garage61 website.
        # Choosing one explicitly must not be silently replaced by a personal lap;
        # automatic selection stays off without a token (see useAnalysisWorkspace).
        cached = Path(self.work.name) / 'cached.csv'
        with patch.object(api, 'list_external_reference_metadata', return_value={
                'api_token_configured': False,
                'files': [{'name': 'cached.csv', 'usable': True, 'compatible': True}],
                'recommended_selection': ['cached.csv']}) as catalog, \
             patch.object(api, '_external_reference_paths', return_value=[cached]), \
             patch.object(api.external_reference_repository, 'load', side_effect=FileNotFoundError('synthetic')) as load:
            response = self.post(reference_mode='SINGLE', external_reference_files=['cached.csv'])
        # A compatible import reaches the repository even without an API token.
        catalog.assert_called_once()
        self.assertEqual(catalog.call_args.kwargs['retained_files'], ['cached.csv'])
        load.assert_called_with(cached)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()['detail'], '사용 가능한 Garage61 기준 랩이 없습니다.')
        self.assertNotEqual(response.json().get('referenceFallback'), 'GARAGE61_UNAVAILABLE', response.text)

    def test_no_token_health_is_normal_personal_mode_without_collection(self):
        with patch.object(api.garage61_collector, 'api_token_configured', return_value=False), \
                patch.object(api, 'GARAGE61_AUTO_COLLECT_ENABLED', True), \
                patch.object(api, '_external_reference_paths', return_value=[]):
            catalog = reference_catalog(self.sources['current.ibt'])
            health = api.garage61_reference_health(self.sources['current.ibt'], 'current.ibt', catalog)
        self.assertFalse(catalog['api_token_configured'])
        self.assertFalse(health['needs_collection'])
        self.assertEqual(health['recommendation'], 'USE_PERSONAL')

    def test_manual_other_file_revalidated_and_weather_mismatch_rejected(self):
        response = self.post('comparison', reference_selection='MANUAL', reference_filename='best.ibt', reference_lap=2)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['referenceTime'], 100)
        response = self.post('comparison', reference_selection='MANUAL', reference_filename='rain.ibt', reference_lap=2)
        self.assertEqual(response.status_code, 422, response.text)
        response = self.post('comparison', reference_selection='MANUAL', reference_filename='../best.ibt', reference_lap=2)
        self.assertEqual(response.status_code, 422, response.text)

    def reference_with_partial_duplicate(self):
        data = self.sources['best.ibt']
        full = data.laps[0]
        fragment = replace(full, end_idx=full.start_idx + 20, complete=False, valid=False,
                           status='PARTIAL', lap_time_s=None, end_pct=.003)
        data.laps.insert(0, fragment)
        return data, fragment, full

    def test_manual_cross_file_reference_skips_same_number_partial_fragment(self):
        data, fragment, full = self.reference_with_partial_duplicate()
        response = self.post('comparison', reference_selection='MANUAL',
                             reference_filename='best.ibt', reference_lap=full.lap_number)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['referenceTime'], full.lap_time_s)
        self.assertEqual(response.json()['reference_filename'], 'best.ibt')
        self.assertEqual(data.laps[:2], [fragment, full])

    def test_auto_cross_file_reference_skips_same_number_partial_fragment(self):
        _, _, full = self.reference_with_partial_duplicate()
        response = self.post(reference_selection='AUTO')
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result['defaultReferenceFile'], 'best.ibt')
        self.assertEqual(result['initialComparison']['referenceTime'], full.lap_time_s)

    def test_cross_file_detail_uses_complete_reference_and_rejects_partial_only(self):
        data, fragment, full = self.reference_with_partial_duplicate()
        request = api.ComparisonDetailRequest(target_lap=2, reference_lap=full.lap_number,
                                              start_pct=.2, end_pct=.3)
        result = api.comparison_detail_payload(self.sources['current.ibt'], request,
                                               reference_telemetry=data)
        self.assertTrue(any(row['reference_speed_kph'] is not None for row in result['trace']))
        data.laps = [fragment]
        with self.assertRaisesRegex(ValueError, '유효하게 완주한'):
            api.comparison_detail_payload(self.sources['current.ibt'], request,
                                          reference_telemetry=data)

    def test_cross_file_unknown_surface_excluded_until_observed(self):
        self.sources['best.ibt'].channels.pop('TrackWetness')
        self.sources['best.ibt'].channels.pop('WeatherDeclaredWet')
        response = self.post(reference_selection='AUTO')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['defaultReferenceFile'], 'current.ibt')

    def test_ambiguous_complete_cross_file_number_requires_exact_segment(self):
        data=self.sources['best.ibt']
        data.laps=[replace(lap,lap_number=1) for lap in data.laps]
        response=self.post('comparison',reference_selection='MANUAL',reference_filename='best.ibt',reference_lap=1)
        self.assertEqual(response.status_code,422,response.text)

    def test_exact_cross_file_range_selects_only_that_segment(self):
        data=self.sources['best.ibt']
        data.laps=[replace(lap,lap_number=1) for lap in data.laps]
        selected=data.laps[1]
        span=[selected.start_idx,selected.end_idx]
        response=self.post('comparison',reference_selection='MANUAL',reference_filename='best.ibt',
                           reference_lap=1,reference_sample_range=span)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['referenceTime'],selected.lap_time_s)
        self.assertEqual(response.json()['personalReference']['sample_range'],span)
        response=self.post('comparison',reference_selection='MANUAL',reference_filename='best.ibt',
                           reference_lap=1,reference_sample_range=[span[0]+1,span[1]])
        self.assertEqual(response.status_code,422,response.text)


if __name__ == '__main__':
    unittest.main()
