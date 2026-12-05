import copy
from dataclasses import replace
import unittest
import numpy as np
from slip_inputs import SlipTrace
from slip_curves import curve_band
from types import SimpleNamespace


def trace(value=2.):
    t = np.arange(601)/60
    values = np.full(len(t), value)
    return SlipTrace(t, t/10, values.copy(), values.copy(), values.copy(), np.ones(len(t)),
        np.full(len(t), '', dtype=object), 60., dict(source='IRACING_IBT', version='v1',
        coordinate_version='iracing_forward_left_v1', methods={'rear_slip_deg':'body_rear_v1'},
        geometry=dict(version='geometry1', car_path='car', rear_offset_m=1.4)))


class CurveTests(unittest.TestCase):
    def curve(self, supports=None, target=None):
        return curve_band(target or trace(), supports if supports is not None else [('1', trace(1)), ('2', trace(2)), ('3', trace(3))],
                          start_pct=.2, end_pct=.8, track_length_m=1000.)

    def test_native_pointwise_quartiles_are_distinct_from_peak_band(self):
        result = self.curve()
        self.assertEqual(result['status'], 'observational')
        self.assertEqual(len(result['points']),128)
        point = result['points'][40]
        self.assertEqual((point['low_deg'], point['high_deg'],point['sample_count']), (1.5,2.5,3))
        self.assertFalse(result['coaching_eligible'])
        self.assertEqual(result['sign'],'corner_outward_positive')

    def test_tiny_source_hole_breaks_band_even_between_display_grid_points(self):
        missing = trace()
        missing.relative_deg[301] = np.nan
        result = self.curve([('1',trace(1)),('2',trace(2)),('3',missing)])
        points = result['points']
        edges = [point for point in points[1:] if not point['connected']]
        self.assertTrue(edges)
        self.assertTrue(any(.49 < point['pct'] < .52 for point in edges))

    def test_two_passes_or_duplicate_source_cannot_make_a_curve(self):
        for supports in ([('1',trace()),('2',trace())], [('1',trace()),('1',trace()),('3',trace())]):
            self.assertEqual(self.curve(supports)['status'],'unavailable')

    def test_missing_point_has_null_quartiles_without_zero_filling(self):
        missing = trace(); missing.relative_deg[200:400]=np.nan
        result=self.curve([('1',trace()),('2',trace()),('3',missing)])
        point=next(row for row in result['points'] if row['pct']>.5)
        self.assertEqual(point['sample_count'],2)
        self.assertIsNone(point['low_deg']);self.assertIsNone(point['high_deg'])
        self.assertFalse(point['connected'])

    def test_source_method_geometry_changes_and_live_summary_are_not_blended(self):
        for key,value in (('source','IRACING_LIVE'),('version','v2'),('coordinate_version','other')):
            bad=trace();bad.provenance[key]=value
            self.assertEqual(self.curve([('1',trace()),('2',trace()),('3',bad)])['status'],'unavailable')
        bad=trace();bad.provenance['geometry']['rear_offset_m']=2.
        self.assertEqual(self.curve([('1',trace()),('2',trace()),('3',bad)])['status'],'unavailable')

    def test_model_changes_with_native_evidence_and_target_holes_remain_disconnected(self):
        target=trace();target.relative_deg[301]=np.nan
        result=self.curve(target=target)
        self.assertTrue(any(not row['target_connected'] for row in result['points'][1:]))
        changed=self.curve([('1',trace(1)),('2',trace(2)),('3',trace(4))])
        self.assertNotEqual(result['model_id'],changed['model_id'])

    def test_offline_selection_uses_only_prior_selected_fast_native_passes(self):
        from slip_analysis import offline_reference, corner_summary
        laps = [SimpleNamespace(lap_number=i+1,start_idx=i*601,end_idx=(i+1)*601-1,
                                valid=True,pit_samples=0) for i in range(10)]
        grids = {lap.lap_number:dict(_lap_number=lap.lap_number,distance_pct=trace().distance_pct,
            time_s=trace().time_s*(1+.01*lap.lap_number),Speed=np.full(601,40.)) for lap in laps}
        native = {lap.lap_number:trace(float(lap.lap_number)) for lap in laps}
        channels = {key:np.full(6010,value) for key,value in
                    (('FuelLevel',30.),('TrackTempCrew',25.),('PlayerTireCompound',0.),('TrackWetness',0.),
                     ('dcBrakeBias',50.),('dcABS',2.),('dcTractionControl',2.))}
        variables={key:SimpleNamespace(unit={'FuelLevel':'l','TrackTempCrew':'C'}.get(key,'')) for key in channels}
        telemetry=SimpleNamespace(laps=laps,metadata={'car_path':'car'},setup={},channels=channels,variables=variables)
        analyzer=SimpleNamespace(telemetry=telemetry,track_length_m=1000.,
            _lap_grid=lambda lap:grids[lap.lap_number],_slip_for_lap=lambda lap:native[lap.lap_number])
        analyzer._grid_ids = {id(grids[lap.lap_number]): (grids[lap.lap_number],
            ('lap', lap.lap_number, lap.start_idx, lap.end_idx)) for lap in laps}
        analyzer._corner_metrics=lambda grid,*_:dict(slip=corner_summary(native[grid['_lap_number']],.2,.5,.8),
                                                     steering_corrections=0,throttle_relifts=0)
        corner=dict(entry_pct=.2,apex_pct=.5,exit_pct=.8)
        window=dict(id='window',kind='corner',members=['1'],start_pct=.2,end_pct=.9)
        result=offline_reference(analyzer,grids[10],corner,window)
        self.assertEqual(result['sample_count'],9)
        self.assertEqual(result['support_ids'],['1:window','2:window','3:window'])
        self.assertEqual(result['curve_reference_band']['support_count'],3)
        self.assertAlmostEqual(result['curve_reference_band']['points'][40]['low_deg'],1.5)
        self.assertAlmostEqual(result['curve_reference_band']['points'][40]['high_deg'],2.5)


if __name__=='__main__':unittest.main()
