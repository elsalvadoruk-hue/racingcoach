"""Saved task/fuel and spoken notes keep the recorded segment, not just its number."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import test_voice_coach as voice_fixture
from practice_live import bundle

api = voice_fixture.api


class SavedSegmentTests(unittest.TestCase):
    def fuel_fixture(self):
        full = api.LapSegment(3, 100, 199, True, True, 'VALID', 100., 0., 1., 1., 0, None)
        partial = replace(full, start_idx=0, end_idx=20, complete=False, valid=False,
                          status='PARTIAL', lap_time_s=None, end_pct=.003)
        telemetry = SimpleNamespace(laps=[partial, full],
            channels={'FuelLevel': np.r_[np.full(100, 60.), np.full(100, 41.3)]})
        result = {'comparison': {'target_lap': 3},
                  'laps': [{'status': 'VALID', 'fuel_used_l': 2.4}, {'status': 'VALID', 'fuel_used_l': 2.6}]}
        return telemetry, result, full, partial

    def fuel(self, telemetry, result):
        with patch.object(api, 'resolve_telemetry_file', return_value=Path('fixture.ibt')), \
             patch.object(api.repository, 'load', return_value=telemetry):
            return api.drill_fuel(result, 'fixture.ibt')

    def test_legacy_fuel_uses_valid_complete_lap_start_not_partial_start(self):
        telemetry, result, _, _ = self.fuel_fixture()
        fuel = self.fuel(telemetry, result)
        self.assertEqual(fuel['lap_start_l'], 41.3)
        self.assertEqual(fuel['suggest_l'], 47)

    def test_saved_fuel_span_matches_exactly_and_never_falls_back(self):
        telemetry, result, full, partial = self.fuel_fixture()
        result['lap_selection'] = {'target_sample_range': [full.start_idx, full.end_idx]}
        self.assertEqual(self.fuel(telemetry, result)['suggest_l'], 47)
        for span in ([partial.start_idx, partial.end_idx], [101, 199], [-1, 199],
                     [True, 199], [100, '199'], [100], [199, 100], '100,199'):
            with self.subTest(span=span):
                result['lap_selection']['target_sample_range'] = span
                self.assertIsNone(self.fuel(telemetry, result))
        telemetry.laps = [partial]
        result.pop('lap_selection')
        self.assertIsNone(self.fuel(telemetry, result))

    def test_practice_bundle_carries_both_saved_segment_spans(self):
        task = {'id': 'task', 'identity': {}, 'source_file': 'fixture.ibt',
                'reference_source': 'GARAGE61_REFERENCE_CONSENSUS', 'corners': []}
        result = {'comparison': {'target_lap': 3, 'reference_lap': 4},
                  'lap_selection': {'target_sample_range': [100, 199], 'reference_sample_range': [200, 299]}}
        reference = bundle(task, result)['reference']
        self.assertEqual(reference['target_sample_range'], [100, 199])
        self.assertEqual(reference['reference_sample_range'], [200, 299])

    def test_pinned_garage61_target_uses_exact_saved_segment_and_legacy_valid_lap(self):
        telemetry, _, full, partial = self.fuel_fixture()
        telemetry.metadata = {'car_path': 'car', 'track_platform_id': '179'}
        selection = {'file': 'fixture.ibt', 'source': 'GARAGE61',
                     'identity': {'car': 'car', 'track': '179', 'config': ''},
                     'target_lap': 3, 'files': ['selected.csv']}
        analyzer = Mock()
        analyzer._external_detail_grid = {'distance_pct': np.linspace(0, 1, 501), 'time_s': np.linspace(0, 90, 501)}
        analyzer._external_reference_analysis.return_value = {
            'status': 'READY', 'selected_files': selection['files'], 'selected_reference_count': 1,
            'errors': [], 'aggregate': {'reference_time_s': 90.}}
        with patch.object(api, 'resolve_telemetry_file', return_value=Path('fixture.ibt')), \
             patch.object(api.repository, 'load', return_value=telemetry), \
             patch.object(api, 'TelemetryAnalyzer', return_value=analyzer):
            api.load_task_overlay_reference(selection)
            self.assertIs(analyzer._external_reference_analysis.call_args.args[0], full)
            selection['target_sample_range'] = [full.start_idx, full.end_idx]
            api.load_task_overlay_reference(selection)
            self.assertIs(analyzer._external_reference_analysis.call_args.args[0], full)
            selection['target_sample_range'] = [101, 199]
            with self.assertRaises(ValueError):
                api.load_task_overlay_reference(selection)
            selection['target_sample_range'] = [partial.start_idx, partial.end_idx]
            api.load_task_overlay_reference(selection)
            self.assertIs(analyzer._external_reference_analysis.call_args.args[0], partial)


class SpokenSegmentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = voice_fixture.VoiceCoachTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_sample_matched_note_measures_complete_segment_after_same_number_fragment(self):
        data = self.fixture.telemetry()
        full = replace(data.laps[0], valid=True, status='VALID', lap_time_s=100.)
        partial = replace(full, end_idx=20, complete=False, valid=False,
                          status='PARTIAL', lap_time_s=None, end_pct=.003)
        data.laps = [partial, full]
        data.channels['PlayerTrackSurface'][:] = 3
        self.fixture.store.save('fixture corner note', self.fixture.live.context())
        analyzer = api.TelemetryAnalyzer(data)
        request = api.AnalyzeRequest()
        result = analyzer.analyze(request)
        review = voice_fixture.review_notes(self.fixture.store, analyzer, result, request)
        self.assertEqual(review['linked_count'], 1)
        self.assertTrue(review['notes'][0]['measurement_usable'])

    def test_notes_on_distinct_same_number_segments_do_not_share_measurement_cache(self):
        data = self.fixture.telemetry()
        count = data.record_count
        channels = {name: np.concatenate([values, values.copy()]) for name, values in data.channels.items()}
        channels['SessionTime'][count:] += 200
        channels['PlayerTrackSurface'][:] = 3
        partial = replace(data.laps[0], end_idx=2500, complete=False, valid=False,
                          status='PARTIAL', lap_time_s=None, end_pct=float(channels['LapDistPct'][2500]))
        full = replace(data.laps[0], start_idx=count, end_idx=2*count-1,
                       valid=True, status='VALID', lap_time_s=100.)
        data = replace(data, channels=channels, record_count=2*count, laps=[partial, full])
        first = self.fixture.store.save('partial segment note', self.fixture.live.context())
        second_context = deepcopy(self.fixture.live.context())
        second_context['snapshot'] = {**second_context['snapshot'],
            'session_time': second_context['snapshot']['session_time'] + 200}
        second_context['recent'] = [{**sample, 'session_time': sample['session_time'] + 200}
                                    for sample in second_context['recent']]
        second = self.fixture.store.save('complete segment note', second_context)
        analyzer = api.TelemetryAnalyzer(data)
        request = api.AnalyzeRequest()
        result = analyzer.analyze(request)
        with patch.object(analyzer, '_corner_analysis', wraps=analyzer._corner_analysis) as measure:
            review = voice_fixture.review_notes(self.fixture.store, analyzer, result, request)
        self.assertEqual(review['linked_count'], 2)
        self.assertEqual({note['id'] for note in review['notes']}, {first['id'], second['id']})
        self.assertTrue(all(note['measurement_usable'] for note in review['notes']))
        self.assertEqual(measure.call_count, 2)

    def test_manual_link_without_sample_owner_is_pending_when_two_segments_match(self):
        data = self.fixture.telemetry()
        full = data.laps[0]
        partial = replace(full, end_idx=2000, complete=False, status='PARTIAL', end_pct=.34)
        data.laps = [partial, full]
        note = self.fixture.store.save('manual anchor', {'identity': {}, 'snapshot': None})
        self.fixture.store.link(note['id'], data.path.name, voice_fixture.recording_key(data), 'MANUAL', 2, .25)
        analyzer = api.TelemetryAnalyzer(data)
        request = api.AnalyzeRequest()
        review = voice_fixture.review_notes(self.fixture.store, analyzer, analyzer.analyze(request), request)
        self.assertEqual(review['linked_count'], 0)
        self.assertEqual(review['pending'][0]['id'], note['id'])


if __name__ == '__main__':
    unittest.main()
