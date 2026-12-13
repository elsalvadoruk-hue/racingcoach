import copy
from dataclasses import replace
import json
import math
import unittest
from unittest.mock import patch
import numpy as np

# This fixture installs isolated database paths before importing the API.
from test_corner_comparison import api, telemetry
from test_slip_angle import weights
from slip_inputs import iracing_native
from slip_learning import personal_band
from slip_vehicle_geometry import front_weight_share
from telemetry_types import VariableHeader


def slip_telemetry():
    data = telemetry(count=6001)
    data.metadata['car_path'] = 'bmwm4gt3'
    data.session_text = weights()
    data.channels.update(VelocityX=np.full(6001, 50.), VelocityY=np.full(6001, -1.),
                         YawRate=np.full(6001, .3), PlayerTrackSurface=np.full(6001, 3),
                         OnPitRoad=np.zeros(6001))
    data.variables = {name: VariableHeader(5, 0, 1, False, name, '', unit) for name, unit in
                      (('SessionTime', 's'), ('VelocityX', 'm/s'), ('VelocityY', 'm/s'), ('YawRate', 'rad/s'))}
    return data


class SlipAnalysisTests(unittest.TestCase):
    def test_native_units_and_source_are_required(self):
        data = slip_telemetry()
        for source in ('lmu', 'LMU_DUCKDB', 'external'):
            data.metadata['game'] = source
            self.assertIsNone(iracing_native(data, data.laps[0]))
        data.metadata['game'] = 'iracing'
        data.variables['VelocityX'] = replace(data.variables['VelocityX'], unit='km/h')
        self.assertIsNone(iracing_native(data, data.laps[0]))

    def test_graph_summary_and_json_preserve_actual_zero_and_absent_reference(self):
        data = slip_telemetry(); data.channels['VelocityY'][:] = 0
        analyzer = api.TelemetryAnalyzer(data)
        grid = analyzer._lap_grid(data.laps[0])
        row = api.comparison_input_channels(grid, None, 100)
        self.assertEqual(row['target_body_beta_deg'], 0)
        self.assertIsNone(row['reference_body_beta_deg'])
        self.assertEqual(row['reference_body_beta_deg_reason'], 'CHANNEL_UNAVAILABLE')
        metrics = analyzer._corner_metrics(grid, 100, 500, 900)
        self.assertTrue(metrics['slip']['comparison_eligible'])
        self.assertFalse(metrics['slip']['coaching_eligible'])
        json.dumps(metrics['slip'], allow_nan=False)
        self.assertAlmostEqual(metrics['slip']['peak']['value_deg'], math.degrees(math.atan2(2.917*.5*.3, 50)), places=6)

    def test_missing_geometry_keeps_only_beta_and_legacy_values_unchanged(self):
        data = slip_telemetry(); data.metadata['car_path'] = 'unknown'
        legacy = copy.deepcopy(data); legacy.channels.pop('VelocityX'); legacy.channels.pop('VelocityY')
        analyzer = api.TelemetryAnalyzer(data); grid = analyzer._lap_grid(data.laps[0])
        self.assertIn('SlipBodyBeta', grid); self.assertNotIn('SlipRearBody', grid)
        old_analyzer = api.TelemetryAnalyzer(legacy); old_grid = old_analyzer._lap_grid(legacy.laps[0])
        self.assertNotIn('_slip', old_grid)
        old_metrics = old_analyzer._corner_metrics(old_grid, 100, 500, 900)
        new_metrics = analyzer._corner_metrics(grid, 100, 500, 900).copy(); new_metrics.pop('slip')
        self.assertEqual(old_metrics, new_metrics)

    def test_gap_is_not_projected_or_decimated_away(self):
        data = slip_telemetry(); data.channels['VelocityX'][3000:3004] = np.nan
        analyzer = api.TelemetryAnalyzer(data); grid = analyzer._lap_grid(data.laps[0])
        values = grid['SlipRearBody']; missing = np.flatnonzero(~np.isfinite(values))
        self.assertGreater(len(missing), 0)
        indices = api.visualization_indices(grid, None, 50)
        self.assertTrue(any(i in indices for i in missing))
        row = api.comparison_input_channels(grid, None, int(missing[len(missing)//2]))
        self.assertIsNone(row['target_rear_slip_deg'])

    def test_copied_or_external_grid_cannot_claim_native_peak(self):
        data = slip_telemetry(); analyzer = api.TelemetryAnalyzer(data)
        grid = analyzer._lap_grid(data.laps[0])
        self.assertNotIn('slip', analyzer._compute_corner_metrics(dict(grid), 100, 500, 900))

    def test_real_sdk_corner_names_and_alias_duplicates(self):
        text = weights().replace('LF:', 'LeftFront:').replace('RF:', 'RightFront:').replace('LR:', 'LeftRear:').replace('RR:', 'RightRear:')
        self.assertEqual(front_weight_share(text), (.5, None))
        self.assertIsNone(front_weight_share(text+'    LF:\n      CornerWeight: 200 kg\n')[0])

    def test_reader_scalar_repair_does_not_discard_valid_geometry(self):
        data = slip_telemetry()
        data.session_text = 'DriverInfo:\n  Initials: ?\n'+data.session_text
        trace = iracing_native(data, data.laps[0])
        self.assertEqual(trace.provenance['geometry']['rear_offset_m'], 2.917*.5)

    def test_expert_overlay_preserves_a_non_base_laps_slip_gap_and_provenance(self):
        from test_lap_overlay import three_laps
        data = three_laps()
        count = len(data.channels['SessionTime'])
        data.channels.update(SessionTime=100+np.arange(count)/60, VelocityX=np.full(count,40.),
                             VelocityY=np.full(count,1.), YawRate=np.full(count,.3))
        data.variables = slip_telemetry().variables
        data.metadata['car_path'] = 'bmwm4gt3'; data.session_text = weights()
        third = data.laps[2]
        data.channels['VelocityX'][third.start_idx+500:third.start_idx+505] = np.nan
        out = api.lap_overlay_payload(data, api.LapOverlayRequest(laps=[1,3], base_lap=1, points=100))
        values = out['series']['3']['rear_slip_deg']
        self.assertTrue(any(value is None for value in values))
        self.assertTrue(any(value is not None for value in values))
        self.assertEqual(out['laps'][1]['slip_source']['source'], 'IRACING_IBT')


class SlipBandTests(unittest.TestCase):
    def row(self, lap, **changes):
        return dict(dict(id=str(lap), lap=lap, ordinal=lap, scope='same-run-corner-method-phase',
                         eligible=True, peak_deg=3., time_s=10.+lap*.01, end_speed=40.,
                         fuel=30., temp=30., compound=0, wet=0, entry_speed=30.,
                         controls={'bb': 50, 'tc': 3}, corrections=0, relifts=0, settling_s=None), **changes)

    def test_current_lap_future_and_duplicate_import_do_not_add_support(self):
        target = self.row(20)
        rows = [self.row(i) for i in range(8)]
        result = personal_band(target, rows+rows+[target, self.row(21)])
        self.assertEqual(result['sample_count'], 8)
        self.assertEqual(result['fast_count'], 3)
        self.assertEqual(result['status'], 'within')
        self.assertFalse(result['coaching_eligible'])
        self.assertIn('STABILITY_UNCONFIRMED', result['reason_codes'])

    def test_missing_conditions_and_mixed_sources_remain_unavailable(self):
        target = self.row(20)
        for changes in ({'fuel': None}, {'fuel': 37}, {'scope': 'other-method'}, {'controls': {}}, {'entry_speed': 34}):
            result = personal_band(target, [self.row(i, **changes) for i in range(10)])
            self.assertEqual(result['status'], 'unavailable')

    def test_unrounded_boundary_low_angle_never_becomes_spare_grip(self):
        rows = [self.row(i) for i in range(8)]
        self.assertEqual(personal_band(self.row(20, peak_deg=3.5), rows)['status'], 'within')
        self.assertEqual(personal_band(self.row(20, peak_deg=3.50001), rows)['status'], 'above')
        low = personal_band(self.row(20, peak_deg=1.), rows)
        self.assertEqual(low['status'], 'below')
        self.assertNotIn('action', low)

    def test_faster_outlier_requests_reference_review(self):
        result = personal_band(self.row(20, peak_deg=5., time_s=9), [self.row(i) for i in range(8)])
        self.assertTrue(result['reference_review_needed'])
        self.assertLess(result['delta_s'], 0)

    def test_speed_degradation_excludes_fast_but_bad_outcomes(self):
        rows = [self.row(i) for i in range(8)] + [self.row(10, end_speed=38, time_s=5, peak_deg=10)]
        result = personal_band(self.row(20), rows)
        self.assertEqual(result['sample_count'], 8)
        self.assertEqual(result['high_deg'], 3)


class LmuSlipInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from lmu_sdk_layout import load_layout
        from lmu_shared_memory import resolve_sdk_dir
        import os
        from pathlib import Path
        import lmu_sdk_layout as sdk

        headers = os.environ.get('LMU_TEST_SDK_DIR')
        if not headers:
            cls.layout = load_layout(resolve_sdk_dir())
            return
        snapshot = Path(__file__).resolve().parents[1] / 'logs/full-code-voice-audit-20261211/global-backend-parallel-v1/diagnostic-sdk-headers'
        if headers != str(snapshot) or snapshot.resolve(strict=True) != snapshot:
            raise ValueError('Unexpected offline header fixture')
        with sdk._GUARD:
            saved = [(table, tuple((k, id(v)) for k, v in table.items()))
                     for table in (sdk._CACHE, sdk._DEPENDENCIES)]
            try:
                with patch.dict(sdk._CACHE, clear=True), patch.dict(sdk._DEPENDENCIES, clear=True):
                    layout = load_layout(snapshot, use_cache=False)
            finally:
                if any(tuple((k, id(v)) for k, v in table.items()) != before for table, before in saved):
                    raise AssertionError('Layout cache restoration failed')
        if layout.fingerprint != '3ebcde098c35f8a691d5a8b4205e3fb731a01560cad1a0151c18cbff704ab008' or tuple(layout.dependencies) != tuple(sdk.HEADERS):
            raise AssertionError('Unexpected offline layout')
        cls.layout = layout
        cls.addClassCleanup(delattr, cls, 'layout')

    def test_optional_decode_and_explicit_normalization_in_synthetic_frame(self):
        from lmu_python_reader import FrameProcessor
        from test_lmu_python_reader import base_frame
        frame = base_frame(self.layout)
        prefix = 'telemetry.telemInfo[0].'
        frame.set(prefix+'mLocalVel', dict(x=1., y=0., z=-30.))
        frame.set(prefix+'mLocalRot', dict(x=0., y=-.3, z=0.))
        frame.set(prefix+'mWheel[0].mLateralGroundVel', 1.25)
        frame.set(prefix+'mWheel[0].mLongitudinalGroundVel', 30.)
        frame.set(prefix+'mWheel[0].mGripFract', .2)
        old = FrameProcessor(self.layout).process_frame(frame.data)
        current = FrameProcessor(self.layout, include_slip=True).process_frame(frame.data)
        slip = current.pop('slip_observation')
        # Session IDs have independently generated UUIDs; all legacy values otherwise match.
        old.pop('session_id'); current.pop('session_id')
        self.assertEqual(old, current)
        self.assertEqual(slip['yaw_left_radps'], .3)
        self.assertEqual(current['yaw_rate'], -.3)
        self.assertEqual(slip['vx_mps'], 30)
        self.assertEqual(slip['wheels'][0]['position'], 'LF')
        self.assertEqual(slip['wheels'][0]['lateral_ground_mps'], 1.25)
        self.assertFalse(slip['wheel_coordinates_verified'])

    def test_missing_or_changed_optional_field_disables_only_that_field(self):
        from lmu_python_reader import FrameProcessor
        from test_lmu_python_reader import base_frame
        for kind in ('missing', 'integer', 'width'):
            layout = copy.deepcopy(self.layout)
            wheel = layout.types['TelemWheelV01']
            field = wheel.fields['mLateralGroundVel']
            if kind == 'missing':
                del wheel.fields['mLateralGroundVel']
            else:
                wheel.fields['mLateralGroundVel'] = replace(field, type=replace(field.type, kind='integer' if kind == 'integer' else 'float', size=4 if kind == 'width' else 8))
            result = FrameProcessor(layout, include_slip=True).process_frame(base_frame(self.layout).data)
            self.assertIsNone(result['slip_observation']['wheels'][0]['lateral_ground_mps'])
            self.assertEqual(result['speed_mps'], 5)


class SlipShadowTests(unittest.TestCase):
    def test_same_frozen_clock_units_and_missing_channels(self):
        from types import SimpleNamespace
        from slip_live import frozen_observation
        class Frozen(dict):
            _var_headers_dict = {key: SimpleNamespace(unit=unit, count=1) for key, unit in
                                 (('VelocityX','m/s'),('VelocityY','m/s'),('YawRate','rad/s'),('SessionTime','s'))}
        sdk = Frozen(VelocityX=30, VelocityY=0, YawRate=.2, SessionTime=10, SessionTick=600)
        sample = dict(session_time=10, yaw_rate=.2, on_track=True, is_replay=False, on_pit_road=False, lap_number=1, distance_pct=.4)
        result = frozen_observation(sdk, set(sdk), sample, 'iracing', 20)
        self.assertEqual(result['body_beta_deg'], 0)
        self.assertFalse(result['coaching_eligible'])
        self.assertEqual(result['source_contract_version'], 1)
        self.assertEqual(result['channel_units']['VelocityX'], 'm/s')
        self.assertEqual(result['unit_counts']['YawRate'], 1)
        self.assertNotIn('LatAccel', result['channel_units'])
        for changes in ({'is_replay': True}, {'on_pit_road': True}, {'on_track': None}):
            self.assertIsNone(frozen_observation(sdk, set(sdk), dict(sample, **changes), 'iracing', 20)['body_beta_deg'])
        self.assertFalse(frozen_observation(sdk, set(sdk)-{'VelocityY'}, sample, 'iracing', 20)['supported'])

    def test_native_fallback_and_stale_lmu_do_not_claim_support(self):
        from types import SimpleNamespace
        from slip_live import frozen_observation
        sdk = SimpleNamespace(snapshot={})
        self.assertFalse(frozen_observation(sdk, set(), {}, 'lmu', 20)['supported'])
        sdk.snapshot = {'slip_observation': {'timestamp_s':9, 'vx_mps':30, 'vy_mps':1, 'coaching_eligible':False}}
        result = frozen_observation(sdk, set(), dict(session_time=10,on_track=True,is_replay=False,on_pit_road=False), 'lmu',20)
        self.assertIsNone(result['body_beta_deg'])
        self.assertIn('STALE_CHANNEL', result['reason_codes'])


if __name__ == '__main__':
    unittest.main()
