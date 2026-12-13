"""Units, unknown support and segment contracts; synthetic controls, no device lifecycle."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import copy
import math
import unittest
import numpy as np

from analysis_laps import LapAnalysis
from analysis_corners import CornerAnalysis
from analysis_vehicle import VehicleAnalysis
from analysis_lap_identity import lap_key, resolve_lap, source_lap_key
from analysis_models import AnalyzeRequest, ComparisonDetailRequest
from analysis_support import OBSERVATION_CONTRACT_VERSION, legacy_observation_view
from telemetry_types import LapSegment, VariableHeader
from setup_units import setup_value
from setup_analysis import extract_setup_summary, ride_aero_items
from setup_evidence import canonical_setup_changes, setup_learning_eligibility, setup_event_view
from closed_loop_coach import _outcome_direction_for_setting
from reference_conditions import observed_weather, reference_condition_similarity, external_reference_compatibility
from garage61_api_collector import api_lap_metadata, condition_score
from garage61_crawler import parse_row


def segment(number=1, start=0, end=99, seconds=100.):
    return LapSegment(number,start,end,True,True,'VALID',seconds,0.,1.,1.,0,None)


class SegmentContracts(unittest.TestCase):
    def analyzer(self):
        a=LapAnalysis()
        a.valid_laps=[segment(1,0,99,100.),segment(1,100,199,100.1),segment(2,200,299,102.)]
        a.telemetry=SimpleNamespace(laps=a.valid_laps)
        a.channels={}
        a._lap_grid=lambda lap: {'distance_pct':np.linspace(0,1,100),
                                'time_s':np.linspace(0,lap.lap_time_s,100),'_coverage':np.ones(100,dtype=bool)}
        return a

    def test_repeated_labels_have_separate_profiles_and_peer_counts(self):
        a=self.analyzer()
        result=a._lap_reproducibility_profiles()
        self.assertEqual(len(result['profiles']),3)
        first,second=result['profiles'][:2]
        self.assertNotEqual(first['sample_range'],second['sample_range'])
        self.assertEqual(first['support_count'],1)
        self.assertEqual(second['support_count'],1)
        self.assertEqual(first['peer_segments'],[[1,100,199]])
        target,reference,selection=a._select_laps(None,None)
        self.assertNotEqual(lap_key(target),lap_key(reference))
        self.assertEqual(selection['target_sample_range'],[0,99])
        rows=a._lap_table(selection)
        self.assertEqual(rows[0]['selection_roles'],['TARGET'])
        self.assertEqual(rows[1]['selection_roles'],['REFERENCE'])

    def test_ambiguous_legacy_selection_refuses_and_exact_range_never_falls_back(self):
        a=self.analyzer()
        with self.assertRaisesRegex(ValueError,'여러 개'):
            a._select_laps(1,None)
        target,reference,_=a._select_laps(1,1,[0,99],[100,199])
        self.assertEqual(lap_key(target),(1,0,99))
        self.assertEqual(lap_key(reference),(1,100,199))
        with self.assertRaisesRegex(ValueError,'일치하지'):
            a._select_laps(1,None,[0,199])
        self.assertEqual(a._select_laps(2,None)[0].lap_number,2)

    def test_model_ranges_are_exact_ordered_integers(self):
        for cls in (AnalyzeRequest,ComparisonDetailRequest):
            self.assertEqual(cls(target_lap=1,target_sample_range=[0,99]).target_sample_range,(0,99))
            for span in ([-1,99],[99,0],[0,1.5],[0,1,2]):
                with self.assertRaises(ValueError):
                    cls(target_sample_range=span)

    def test_source_identity_is_path_and_segment(self):
        lap=segment()
        self.assertNotEqual(source_lap_key(Path('a/same.ibt'),lap),source_lap_key(Path('b/same.ibt'),lap))
        self.assertIs(resolve_lap([lap],1),lap)


class PhaseSupportKeyContracts(unittest.TestCase):
    WINDOWS = {'approach': (.1, .2, 11), 'braking': (.2, .4, 21),
               'rotation': (.4, .6, 21), 'drive': (.6, .8, 21),
               'straight_after': (.8, .9, 11)}

    def fixture(self):
        target, reference, corner = ObservationContracts().grids()
        for side, grid in (('target', target), ('reference', reference)):
            grid.pop('_coverage')
            grid['_sample_range'] = [0, 100] if side == 'target' else [101, 201]
            grid['_source_file'] = side + '.ibt'
        return target, reference, corner

    def phases(self, target, reference, corner):
        return CornerAnalysis()._corner_phases(target, reference, corner, {'entry_pct': .9})

    def assert_named_support(self, phases, unavailable=None):
        """Check the public named map against real phase values and fixed fixture windows."""
        unavailable = unavailable or {}
        self.assertEqual(set(phases['support']), set(self.WINDOWS))
        for phase_name, (start, end, total) in self.WINDOWS.items():
            with self.subTest(phase=phase_name):
                named = phases['support'][phase_name]
                self.assertEqual(named['observation_contract_version'], OBSERVATION_CONTRACT_VERSION)
                missing = unavailable.get(phase_name, {})
                self.assertEqual(named['status'], 'UNAVAILABLE' if missing else 'AVAILABLE')
                if missing:
                    self.assertIsNone(phases[phase_name])
                else:
                    value = phases[phase_name]
                    self.assertEqual((value['start_pct'], value['end_pct']), (start, end))
                    self.assertEqual(value['delta_s'], 0.)
                    self.assertEqual(value['support'], {side: named[side] for side in ('target', 'reference')})
                for side in ('target', 'reference'):
                    support = named[side]
                    count = total - missing.get(side, 0)
                    self.assertEqual(support['status'], 'UNAVAILABLE' if count < total else 'AVAILABLE')
                    self.assertEqual(support['sample_count'], count)
                    self.assertEqual(support['total_count'], total)
                    self.assertEqual(support['coverage'], count / total)
                    self.assertEqual(support['required_channels'], ['SessionTime'])
                    self.assertEqual(support['source_units'], {'SessionTime': 's'})
                    self.assertEqual(support['source_stage'], 'DISTANCE_GRID_FROM_SOURCE_TIME')
                    self.assertEqual(support['observation_contract_version'], OBSERVATION_CONTRACT_VERSION)
                    self.assertEqual(support['reason'], 'INSUFFICIENT_OBSERVED_SUPPORT' if count < total else None)
                    self.assertEqual(support['window'], {'distance_pct': [start, end],
                        'sample_range': [0, 100] if side == 'target' else [101, 201],
                        'source': side + '.ibt'})

    def test_clean_supported_zero_has_only_named_matching_phase_descriptors(self):
        self.assert_named_support(self.phases(*self.fixture()))

    def test_each_optional_mask_absent_full_partial_preserves_both_sides(self):
        states = ('absent', 'full', 'partial')
        for target_coverage in states:
            for target_analysis in states:
                for reference_coverage in states:
                    for reference_analysis in states:
                        modes = (target_coverage, target_analysis, reference_coverage, reference_analysis)
                        with self.subTest(masks=modes):
                            target, reference, corner = self.fixture()
                            missing = {}
                            for side, grid, pair in (('target', target, modes[:2]),
                                                     ('reference', reference, modes[2:])):
                                for field, state, hole in zip(('_coverage', '_analysis_coverage'), pair, (45, 55)):
                                    if state != 'absent':
                                        grid[field] = np.ones(101, dtype=bool)
                                        if state == 'partial':
                                            grid[field][hole] = False
                                count = pair.count('partial')
                                if count:
                                    missing[side] = count
                            self.assert_named_support(self.phases(target, reference, corner),
                                                      {'rotation': missing} if missing else None)

    def test_each_phase_keeps_its_own_interior_hole_reason_and_window(self):
        for field in ('time_s', '_coverage', '_analysis_coverage'):
            for side in ('target', 'reference'):
                for phase_name, hole in zip(self.WINDOWS, (15, 30, 50, 70, 85)):
                    with self.subTest(field=field, side=side, phase=phase_name):
                        target, reference, corner = self.fixture()
                        grid = target if side == 'target' else reference
                        if field != 'time_s':
                            grid[field] = np.ones(101, dtype=bool)
                        grid[field][hole] = np.nan if field == 'time_s' else False
                        self.assert_named_support(self.phases(target, reference, corner),
                                                  {phase_name: {side: 1}})

    def test_independent_target_reference_holes_cannot_overwrite_earlier_phases(self):
        target, reference, corner = self.fixture()
        target['time_s'][30] = np.nan
        reference['_analysis_coverage'] = np.ones(101, dtype=bool)
        reference['_analysis_coverage'][70] = False
        self.assert_named_support(self.phases(target, reference, corner),
                                  {'braking': {'target': 1}, 'drive': {'reference': 1}})

    def test_missing_clock_retains_independent_observations_on_other_side(self):
        for side in ('target', 'reference'):
            with self.subTest(side=side):
                target, reference, corner = self.fixture()
                (target if side == 'target' else reference).pop('time_s')
                self.assert_named_support(self.phases(target, reference, corner),
                                          {name: {side: total} for name, (_, _, total) in self.WINDOWS.items()})

    def test_missing_boundary_keeps_own_refusal_without_later_phase_overwrite(self):
        target, reference, corner = self.fixture()
        corner['reference']['brake_release_pct'] = None
        phases = self.phases(target, reference, corner)
        self.assertEqual(set(phases['support']), set(self.WINDOWS))
        for name, window in (('braking', [.2, None]), ('rotation', [None, .6])):
            self.assertIsNone(phases[name])
            support = phases['support'][name]
            self.assertEqual(support['status'], 'UNAVAILABLE')
            self.assertEqual(support['reason'], 'MISSING_PHASE_BOUNDARY')
            self.assertEqual(support['window'], {'distance_pct': window})
            self.assertEqual((support['sample_count'], support['total_count'], support['coverage']), (0, 0, 0.))
        for name in ('approach', 'drive', 'straight_after'):
            self.assertEqual(phases['support'][name]['status'], 'AVAILABLE')
            self.assertEqual(phases[name]['support'], {side: phases['support'][name][side]
                                                     for side in ('target', 'reference')})

    def test_explicit_data_gap_and_unusable_measurement_keep_each_own_refusal(self):
        for refusal in ({'issue_type': 'DATA_GAP'}, {'measurement_usable': False},
                        {'issue_type': 'DATA_GAP', 'measurement_usable': False}):
            with self.subTest(refusal=refusal):
                target, reference, corner = self.fixture()
                corner.update(refusal)
                phases = self.phases(target, reference, corner)
                self.assertEqual(set(phases['support']), set(self.WINDOWS))
                self.assertIsNone(phases['unexplained_s'])
                for name, (start, end, _) in self.WINDOWS.items():
                    self.assertIsNone(phases[name])
                    support = phases['support'][name]
                    self.assertEqual(support['status'], 'UNAVAILABLE')
                    self.assertEqual(support['reason'], 'DATA_GAP')
                    self.assertEqual(support['window'], {'distance_pct': [start, end]})
                    self.assertEqual((support['sample_count'], support['total_count']), (0, 0))

    def test_nonapplicable_approach_has_no_invented_descriptor(self):
        target, reference, corner = self.fixture()
        corner['reference']['brake_start_pct'] = corner['entry_pct']
        phases = self.phases(target, reference, corner)
        self.assertIsNone(phases['approach'])
        self.assertEqual(set(phases['support']), set(self.WINDOWS) - {'approach'})
        for name in set(self.WINDOWS) - {'approach'}:
            self.assertEqual(phases['support'][name]['status'], 'AVAILABLE')
            self.assertEqual(phases[name]['support'], {side: phases['support'][name][side]
                                                     for side in ('target', 'reference')})


class ObservationContracts(unittest.TestCase):
    def grids(self):
        pct=np.linspace(0,1,101)
        grid={'distance_pct':pct,'time_s':pct*100,'speed_kph':np.full(101,120.),
              '_coverage':np.ones(101,dtype=bool)}
        corner={'entry_pct':.2,'exit_pct':.8,'delta_s':0.,'measurement_usable':True,
                'reference':{'brake_start_pct':.1,'brake_release_pct':.4,'throttle_first_pct':.6}}
        return grid,copy.deepcopy(grid),corner

    def test_supported_zero_is_measured_with_positive_window_support(self):
        left,right,corner=self.grids()
        phases=CornerAnalysis()._corner_phases(left,right,corner,None)
        self.assertEqual(phases['rotation']['delta_s'],0.)
        for side in ('target','reference'):
            support=phases['rotation']['support'][side]
            self.assertEqual(support['status'],'AVAILABLE')
            self.assertGreater(support['sample_count'],0)
            self.assertEqual(support['coverage'],1.)
            self.assertEqual(support['observation_contract_version'],OBSERVATION_CONTRACT_VERSION)

    def test_interior_clock_or_coverage_gap_with_finite_endpoints_withdraws_phase(self):
        for field in ('time_s','_coverage','_analysis_coverage'):
            left,right,corner=self.grids()
            if field=='_analysis_coverage': left[field]=np.ones(101,dtype=bool)
            left[field][50]=np.nan if field=='time_s' else False
            phases=CornerAnalysis()._corner_phases(left,right,corner,None)
            self.assertIsNone(phases['rotation'])
            self.assertEqual(phases['unexplained_reason'],'missing_boundary')
            self.assertIsNotNone(phases['braking'])

    def test_explicit_data_gap_withdraws_all_causal_phase_values(self):
        left,right,corner=self.grids()
        corner.update(issue_type='DATA_GAP',measurement_usable=False)
        phases=CornerAnalysis()._corner_phases(left,right,corner,None)
        self.assertTrue(all(phases[name] is None for name in ('braking','rotation','drive','straight_after')))

    def test_legacy_view_preserves_raw_evidence_and_independent_thermal_values(self):
        raw={'analysis_version':'2.7.3','drive_id':'keep','phases':{'rotation':{'delta_s':.2}},
             'runs':[{'brake_events':0,'steering_work_deg':0.,'surface_temp_delta_c':7.3,'pressure_delta_kpa':7.1}]}
        before=copy.deepcopy(raw)
        view=legacy_observation_view(raw)
        self.assertEqual(raw,before)
        self.assertEqual(view['drive_id'],'keep')
        self.assertIsNone(view['phases']['rotation'])
        self.assertIsNone(view['runs'][0]['brake_events'])
        self.assertEqual(view['runs'][0]['surface_temp_delta_c'],7.3)
        self.assertNotIn('observation_contract_version',view)

    def warmup(self,missing=()):
        a=CornerAnalysis()
        a.channels={'SessionTime':np.arange(100)/10,'Speed':np.full(100,40.),'Brake':np.zeros(100),
                    'Throttle':np.zeros(100),'SteeringWheelAngle':np.zeros(100),
                    'LFtempL':np.linspace(20,30,100),'LFpressure':np.linspace(160,170,100)}
        for name in missing: a.channels.pop(name)
        a.telemetry=SimpleNamespace(path=Path('synthetic.ibt'),tick_rate=10,variables={},
                                   laps=[replace(segment(),status='OUT_LAP')])
        return a

    def test_missing_controls_are_independently_unavailable_and_thermal_survives(self):
        for missing,absent in ((('Brake',),('brake_events','brake_energy_proxy')),
            (('Throttle',),('full_throttle_ratio',)),(('SteeringWheelAngle',),('steering_work_deg',)),
            (('Brake','Throttle','SteeringWheelAngle'),('brake_events','brake_energy_proxy','full_throttle_ratio','steering_work_deg'))):
            result=self.warmup(missing)._out_lap_fingerprint()
            run=result['runs'][0]
            for key in absent:
                self.assertIsNone(run[key])
                self.assertEqual(run['support'][key]['status'],'UNAVAILABLE')
            self.assertGreater(run['surface_temp_delta_c'],0)
            self.assertGreater(run['pressure_delta_kpa'],0)

    def test_supported_control_zero_and_aggregate_support_remain_zero(self):
        result=self.warmup()._out_lap_fingerprint()
        for key in ('brake_events','brake_energy_proxy','full_throttle_ratio','steering_work_deg'):
            self.assertEqual(result['runs'][0][key],0)
            self.assertEqual(result['runs'][0]['support'][key]['status'],'AVAILABLE')
        self.assertEqual(result['aggregate']['brake_events_median'],0)
        self.assertEqual(result['aggregate']['support']['brake_events_median']['sample_count'],1)

    def test_missing_or_nonmonotonic_time_does_not_certify_activity(self):
        for a in (self.warmup(('SessionTime',)),self.warmup()):
            if 'SessionTime' in a.channels: a.channels['SessionTime'][50]=0
            run=a._out_lap_fingerprint()['runs'][0]
            self.assertIsNone(run['brake_events'])
            self.assertGreater(run['pressure_delta_kpa'],0)

    def test_nullable_channels_and_missing_grid_clock_are_unknown_without_exceptions(self):
        a=self.warmup()
        a.channels.update(Brake=None,Throttle=None,SteeringWheelAngle=None)
        run=a._out_lap_fingerprint()['runs'][0]
        self.assertIsNone(run['brake_events'])
        self.assertIsNone(run['full_throttle_ratio'])
        self.assertIsNone(run['steering_work_deg'])
        left,right,corner=self.grids()
        left.pop('time_s')
        phases=CornerAnalysis()._corner_phases(left,right,corner,None)
        self.assertIsNone(phases['rotation'])
        self.assertEqual(phases['support']['rotation']['status'],'UNAVAILABLE')

    def test_bottoming_requires_supported_center_or_complete_front_pair(self):
        for channels,expected in (({},False),({'LFrideHeight':np.full(100,.02)},False),
              ({'CFSRrideHeight':np.full(100,np.nan)},False),({'LRrideHeight':np.full(100,.03)},False),
              ({'CFSRrideHeight':np.full(100,.02)},True),
              ({'LFrideHeight':np.full(100,.02),'RFrideHeight':np.full(100,.02)},True)):
            a=VehicleAnalysis();a.channels={'Speed':np.full(100,40.),**channels}
            a.telemetry=SimpleNamespace(tick_rate=10);a.valid_laps=[segment()]
            result=a._ride_height_diagnostics()
            self.assertEqual(result['status']=='VALID',expected)
            if expected:
                self.assertFalse(result['bottoming_detected'])
            else:
                self.assertIsNone(result['bottoming_detected'])
                self.assertFalse(any('미검출' in text for text in ride_aero_items({'ride_height':result})))
        a.channels={'Speed':np.full(100,40.),'CFSRrideHeight':np.full(100,.001)}
        self.assertTrue(a._ride_height_diagnostics()['bottoming_detected'])
        a.channels['Speed'][:]=1.
        self.assertEqual(a._ride_height_diagnostics()['status'],'NO_HIGH_SPEED_SAMPLES')


class UnitsAndProvenance(unittest.TestCase):
    def test_historical_direction_view_rederives_raw_units_without_rewriting_event(self):
        raw={'setting':'front_ride_height','direction':-1,'baseline_value':50.8,'candidate_value':2.1,
             'delta_value':-48.7,'unit':'mm','event_id':'same','created_at':'original'}
        before=copy.deepcopy(raw)
        diff={'Chassis.LeftFront.RideHeight':{'baseline':'50.8 mm','candidate':'2.1 in'}}
        comparison={'conditions_quality':{'status':'MATCHED'},'effect_confirmed':True,'verdict':'KEEP'}
        view=setup_event_view(raw,diff,comparison)
        self.assertEqual(view['direction'],1)
        self.assertEqual(view['candidate_value'],53.34)
        self.assertTrue(view['learning_eligible'])
        self.assertEqual(view['event_id'],'same')
        self.assertEqual(view['created_at'],'original')
        self.assertEqual(raw,before)
        unknown=setup_event_view(raw,{'Chassis.LeftFront.RideHeight':{'baseline':50.8,'candidate':2.1}},comparison)
        self.assertFalse(unknown['learning_eligible'])
        self.assertIsNone(unknown['candidate_value'])

    def test_declared_units_are_shared_by_extraction_aliases_and_causal_direction(self):
        for setting,raw in (('abs_setting','3 (ABS)'),('tc_setting','3 (TC)')):
            self.assertEqual(setup_value(setting,raw),3.)
        self.assertIsNone(setup_value('front_ride_height','3 (ABS)'))
        self.assertIsNone(setup_value('abs_setting','3 (TC)'))
        self.assertEqual(setup_value('front_ride_height','2 in'),50.8)
        self.assertAlmostEqual(setup_value('starting_pressure_kpa','25 psi'),172.368932325)
        self.assertEqual(setup_value('front_spring_n_per_mm','100 kN/m'),100.)
        self.assertAlmostEqual(setup_value('rear_wing_angle_deg',f'{math.pi/2} rad'),90.)
        summary=extract_setup_summary({'Chassis':{'LeftFront':{'RideHeight':'2 in'},'RightFront':{'RideHeight':'50.8 mm'},
            'Rear':{'WingAngle':'1 rad'}},'TiresAero':{'LeftFront':{'StartingPressure':'25 psi'}}})
        self.assertEqual(summary['front_ride_height_mm'],50.8)
        self.assertAlmostEqual(summary['rear_wing_angle_deg'],180/math.pi)
        diff={key:{'baseline':'50.8 mm','candidate':'2.1 in'} for key in ('Chassis.LeftFront.RideHeight','Chassis.RightFront.RideHeight')}
        canonical=canonical_setup_changes(diff)
        self.assertEqual(canonical[0]['direction'],1)
        self.assertEqual(canonical[0]['candidate_value'],53.34)
        self.assertEqual(_outcome_direction_for_setting({'setup_diff':diff},'front_ride_height'),1)
        self.assertTrue(setup_learning_eligibility({'conditions_quality':{'status':'MATCHED'},'effect_confirmed':True,'verdict':'KEEP'},diff)['eligible'])

    def test_equivalent_units_have_no_change_and_ambiguous_units_are_not_metric_evidence(self):
        self.assertEqual(canonical_setup_changes({'Chassis.LeftFront.RideHeight':{'baseline':'2 in','candidate':'50.8 mm'}}),[])
        for setting,raw in (('front_toe_mm','1 deg'),('front_ride_height','50.8'),('starting_pressure_kpa',25.),('diff_preload_nm','10 bananas')):
            self.assertIsNone(setup_value(setting,raw))
        self.assertEqual(setup_value('front_arb_blades',2),2.)
        diff={'Chassis.LeftFront.RideHeight':{'baseline':50.8,'candidate':53.34}}
        result=setup_learning_eligibility({'conditions_quality':{'status':'MATCHED'},'effect_confirmed':True,'verdict':'KEEP'},diff)
        self.assertFalse(result['eligible'])
        self.assertTrue(result['unsupported_unit_changes'])

    def test_producers_missing_weather_and_observed_dry_wet_controls(self):
        api=api_lap_metadata({'id':'synthetic','lapTime':100.,'clean':True})
        browser=parse_row({'text':'1 01:40.000','hrefs':['/lap/01M3HJNV67E0C95DYS6DXM80Q1']},'https://fixture.invalid/')
        for item in (api,browser):
            self.assertIsNone(item['weather_declared_wet'])
            self.assertNotIn('Dry/Wet 일치',reference_condition_similarity(item,{'weather_declared_wet':False})['reasons'])
        self.assertIs(api_lap_metadata({'id':'x','trackWetness':0})['weather_declared_wet'],False)
        self.assertIs(api_lap_metadata({'id':'x','trackWetness':2})['weather_declared_wet'],True)
        self.assertIs(observed_weather({'weather_declared_wet':False,'precipitation_pct':5}),True)
        self.assertIsNone(observed_weather({'source':'GARAGE61_API','weather_declared_wet':False}))
        self.assertIs(observed_weather({'source':'GARAGE61_API','weather_declared_wet':False,
                                       'weather_observation_source':'EXPLICIT_DECLARATION'}),False)
        self.assertIs(observed_weather({'source':'GARAGE61_API','weather_declared_wet':False,'track_wetness_pct':0}),False)
        self.assertNotIn('Dry/Wet 일치',condition_score(api,{'weather_declared_wet':False})[2])

    def test_simulator_identity_precedes_matching_platform_ids(self):
        ref={'source':'GARAGE61_API','car_platform_id':'42','track_platform_id':'100'}
        target={'game':'iRacing','car_platform_id':'42','track_platform_id':'100'}
        self.assertTrue(external_reference_compatibility(ref,target)['compatible'])
        self.assertEqual(external_reference_compatibility(ref,{**target,'game':'Le Mans Ultimate'})['reason'],'SIMULATOR_MISMATCH')
        target.pop('game')
        self.assertEqual(external_reference_compatibility(ref,target)['reason'],'SIMULATOR_UNKNOWN')


if __name__=='__main__': unittest.main()
