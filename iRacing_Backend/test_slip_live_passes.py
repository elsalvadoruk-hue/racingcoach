"""Pure streaming producer tests. No game, SDK, files, or new worker thread."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from slip_history import clean_pass
from slip_live_passes import SlipLivePassProducer, analyze_live_pass, CORE, OPTIONAL_UNITS


IDENTITY = dict(game='iracing',car_path='bmwm4gt3',car_id='132',track_path='fixture',track_id='7',track_config='gp')
CORNERS = [dict(id='T1',entry_pct=.25,apex_pct=.45,exit_pct=.65)]
SETUP = dict(Chassis={wheel:dict(CornerWeight='250 kg') for wheel in ('LF','RF','LR','RR')})


def sample(index, *, lap=1, pct=None, stamp=None, incidents=0):
    stamp = 100+index*.05 if stamp is None else stamp
    pct = index/400 if pct is None else pct
    units = {**CORE,**{name:values[0] for name,values in OPTIONAL_UNITS.items()},
             'PlayerIncidents':'irsdk_IncidentFlags'}
    for name in ('ThrottleRaw','BrakeRaw','PitchRate','RollRate','Gear'):
        units.pop(name,None)  # This fixture predates these optional source observations.
    obs = dict(source='IRACING_LIVE',coordinate_version='iracing_forward_left_v1',source_contract_version=1,
               channel_units=units,unit_counts=dict.fromkeys(units,1),timestamp_s=stamp,
               distance_pct=pct,lap=lap,session_epoch='run-live',received_monotonic_s=stamp+1000,
               sample_seq=10000+index,vx_mps=50.,vy_mps=-.5,yaw_left_radps=.3,
               origin_verified=False,live_validated=False,coaching_eligible=False)
    return dict(slip_observation=obs,session_time=stamp,distance_pct=pct,lap_number=lap,session_num=0,
        on_track=True,on_pit_road=False,is_replay=False,speed_mps=50.,brake=.3 if .2 <= pct < .38 else 0.,
        throttle=.6 if pct >= .5 else 0.,steering_rad=.2,fuel_l=35.,track_temp_c=25.,tire_compound=0,
        track_wetness=0,brake_bias=50.,abs_setting=2.,tc_setting=2.,incidents=incidents,incident_severity=0,session_flags=0,track_surface=3,
        traffic_context='SOLO',setup_fingerprint='a'*24)


def producer(**kwargs):
    value=SlipLivePassProducer(**kwargs)
    value.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP,boundaries_verified=True)
    return value


def feed(value, samples):
    jobs,invalid,complete = [],[],[]
    for frame in samples:
        result=value.ingest(frame,now=frame['session_time']+1000,occurred_at=frame['session_time']+1700000000)
        jobs.extend(result['jobs']); invalid.extend(result['invalidate_laps']); complete.extend(result['completed_laps'])
    return jobs,invalid,complete


class LivePassTests(unittest.TestCase):
    def test_worker_uses_detached_setup_without_reparsing_and_respects_explicit_yaml(self):
        from slip_vehicle_geometry import geometry
        value = producer()
        jobs, _, _ = feed(value, [sample(i) for i in range(401)])
        def shape(job):
            return analyze_live_pass(job)['observations'][0]['summary']['provenance']['geometry']

        altered = deepcopy(SETUP)
        altered['Chassis']['LF']['CornerWeight'] = '310 kg'
        for setup in (SETUP, altered, {}, {'Chassis': {'LF': {'CornerWeight': 'bad'}}}):
            text = json.dumps({'CarSetup': setup})
            expected = geometry(IDENTITY['car_path'], text)
            with patch('slip_vehicle_geometry.yaml.load', side_effect=AssertionError('redundant setup parse')):
                for job in jobs:
                    result = shape(replace(job, setup=setup))
                    self.assertEqual(result, expected)
                    result['reason_codes'].clear()
        # An explicitly supplied SDK dump still takes precedence over detached data.
        duplicate = 'CarSetup:\n  LF: {}\n  LF: {}\n'
        self.assertEqual(shape(replace(jobs[-1], session_text=duplicate)),
                         geometry(IDENTITY['car_path'], duplicate))

    def test_once_per_exit_and_result_boundary_and_no_tick_analysis(self):
        value=producer()
        with patch('slip_live_passes.corner_summary',side_effect=AssertionError('analysis on ingest')):
            jobs,invalid,complete=feed(value,[sample(i) for i in range(401)])
        self.assertEqual([job.kind for job in jobs],['exit','outcome'])
        self.assertEqual(invalid,[]); self.assertEqual(complete,[])
        self.assertLess(jobs[0].finished_at,jobs[1].finished_at)
        self.assertEqual(jobs[0].exit_at,jobs[1].exit_at)
        results=[analyze_live_pass(job) for job in jobs]
        self.assertEqual(results[0]['rows'],[])
        self.assertIn('OUTCOME_NOT_COMPLETED',results[0]['reason_codes'])
        self.assertTrue(results[1]['rows'])
        for row in results[1]['rows']:
            self.assertEqual(clean_pass(row),row)
            self.assertEqual(row['source'],'IRACING_LIVE')
            self.assertEqual(row['validity'],'PROVISIONAL')
            self.assertFalse(row['checks']['origin_verified'])
            self.assertFalse(row['checks']['geometry_verified'])
            self.assertFalse(row['checks']['solo'])
        self.assertIn('LAP_PARTIAL',results[1]['reason_codes'])
        self.assertAlmostEqual(results[1]['observations'][0]['observed_hz'],20)
        json.dumps(results,allow_nan=False)

    def test_clean_lap_requires_observed_start_and_next_rollover(self):
        value=producer()
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)]
        _,invalid,complete=feed(value,frames)
        self.assertEqual(invalid,[])
        self.assertEqual(complete,[(value.session,2)])

    def test_unknown_incidents_and_long_gap_or_incident_never_complete_lap(self):
        for failure in ('unknown','incident','gap','off_track','surface_unknown','grass'):
            with self.subTest(failure=failure):
                value=producer(); frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)]
                if failure=='unknown': frames[500]['incidents']=None
                elif failure=='incident':
                    for frame in frames[500:]: frame['incidents']=1
                elif failure=='gap': frames=frames[:500]+frames[506:]
                elif failure=='surface_unknown': frames[500]['track_surface']=None
                elif failure=='grass': frames[500]['track_surface']=0
                else: frames[500]['on_track']=False
                _,invalid,complete=feed(value,frames)
                self.assertFalse(complete)
                self.assertIn((value.session,2),invalid)

    def test_duplicate_poll_ignored_changed_duplicate_and_rewind_block_run(self):
        value=producer(); frame=sample(100)
        feed(value,[frame,deepcopy(frame)])
        self.assertEqual(value.status()['duplicates'],1)
        changed=deepcopy(frame); changed['brake']=.8
        _,invalid,_=feed(value,[changed])
        self.assertTrue(value.blocked)
        self.assertIn((value.session,1),invalid)
        self.assertFalse(feed(value,[sample(i) for i in range(101,401)])[0])
        value.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP,boundaries_verified=False)
        self.assertTrue(value.blocked)

    def test_source_unit_clock_and_session_contracts_are_required(self):
        for mutate in (lambda f:f['slip_observation']['channel_units'].update(VelocityX='km/h'),
                       lambda f:f['slip_observation']['unit_counts'].update(YawRate=2),
                       lambda f:f['slip_observation'].update(timestamp_s=0),
                       lambda f:f['slip_observation'].update(session_epoch='other')):
            value=producer(); frame=sample(1); mutate(frame)
            result=value.ingest(frame,now=1100.05)
            self.assertFalse(result['jobs']); self.assertTrue(result['reason_codes'])

    def test_observed_twenty_hz_with_small_jitter_and_large_gap(self):
        value=producer(); frames=[sample(i,stamp=100+i*.05+(.01 if i%2 else 0)) for i in range(401)]
        jobs,_,_=feed(value,frames)
        result=analyze_live_pass(jobs[-1])
        self.assertTrue(result['rows'])
        self.assertNotIn('SOURCE_SAMPLE_GAP',result['reason_codes'])
        changed=list(jobs[-1].frames)
        for i in range(20,len(changed)):
            changed[i]=dict(changed[i],session_time=changed[i]['session_time']+.3)
        result=analyze_live_pass(replace(jobs[-1],frames=tuple(changed)))
        self.assertIn('SOURCE_SAMPLE_GAP',result['reason_codes'])
        self.assertEqual(result['observations'][0]['validity'],'INVALID')

    def test_optional_units_and_missing_metadata_stay_unknown(self):
        value=producer(); frames=[sample(i) for i in range(401)]
        for frame in frames:
            frame['slip_observation']['channel_units']['FuelLevel']='gal'
            frame['slip_observation']['channel_units'].pop('dcABS')
            frame['traffic_context']='UNKNOWN'
        jobs,_,_=feed(value,frames)
        result=analyze_live_pass(jobs[-1])
        row=result['rows'][0]
        self.assertIsNone(row['conditions']['fuel']); self.assertIsNone(row['controls']['abs'])
        self.assertEqual(row['metrics']['corrections'],0.); self.assertFalse(row['checks']['solo'])
        self.assertIsNone(row['metrics']['settling_s'])
        self.assertIn('TRAFFIC_UNVERIFIED',result['reason_codes'])

    def test_unknown_geometry_falls_back_to_body_angle_without_default_rear_offset(self):
        value=SlipLivePassProducer()
        value.configure(dict(IDENTITY,car_path='unknown'),'run-live',CORNERS,1000.,boundaries_verified=True)
        jobs,_,_=feed(value,[sample(i) for i in range(401)])
        result=analyze_live_pass(jobs[-1])
        self.assertTrue(result['rows'])
        self.assertTrue(all(row['method']=='body_beta_v1' for row in result['rows']))
        self.assertIsNone(result['observations'][0]['summary']['provenance']['geometry']['rear_offset_m'])

    def test_partial_window_and_ring_overflow_never_gain_complete_outcome(self):
        for start,limit in ((200,4096),(0,16)):
            value=producer(max_samples=limit)
            jobs,_,_=feed(value,[sample(i) for i in range(start,401)])
            self.assertLessEqual(value.status()['buffered'],limit)
            result=analyze_live_pass(jobs[-1])
            self.assertEqual(result['rows'],[])
            self.assertIn('OUTCOME_WINDOW_PARTIAL',result['reason_codes'])

    def test_configuration_detaches_corners_and_jobs_have_fixed_bounds(self):
        value=SlipLivePassProducer(); corners=deepcopy(CORNERS); setup=deepcopy(SETUP)
        value.configure(IDENTITY,'run-live',corners,1000.,setup=setup)
        corners[0]['exit_pct']=.99; setup.clear()
        jobs,_,_=feed(value,[sample(i) for i in range(401)])
        self.assertEqual(jobs[-1].corner['exit_pct'],.65)
        self.assertTrue(jobs[-1].setup)
        self.assertLessEqual(len(jobs[-1].frames),4096)
        self.assertFalse(analyze_live_pass(jobs[-1])['live_enabled'])

    def test_finish_line_bracket_finishes_last_window_without_lap_number_alias(self):
        value=SlipLivePassProducer()
        corner=dict(id='last',entry_pct=.7,apex_pct=.8,exit_pct=.95)
        value.configure(IDENTITY,'run-live',[corner],1000.,setup=SETUP,boundaries_verified=True)
        jobs,_,complete=feed(value,[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)])
        outcomes=[job for job in jobs if job.kind=='outcome']
        self.assertEqual([job.lap for job in outcomes],[1,2])
        self.assertEqual(complete,[(value.session,2)])
        result=analyze_live_pass(outcomes[-1])
        self.assertTrue(result['rows'])
        self.assertEqual({row['lap'] for row in result['rows']},{2})
        self.assertTrue(result['observations'][0]['summary']['provenance']['distance_unwrapped_at_finish'])

    def test_wall_occurrence_and_monotonic_receipt_are_never_mixed(self):
        value=producer(); jobs,_,_=feed(value,[sample(i) for i in range(401)])
        self.assertGreater(jobs[-1].exit_at,1700000000)
        self.assertGreater(jobs[-1].finished_at,1700000000)
        result=analyze_live_pass(jobs[-1])
        self.assertTrue(all(row['start_s']>1700000000 for row in result['rows']))
        value=producer(); jobs=[]
        for i in range(401):
            frame=sample(i)
            jobs.extend(value.ingest(frame,now=frame['session_time']+1000)['jobs'])
        self.assertIsNone(jobs[-1].exit_at); self.assertIsNone(jobs[-1].finished_at)
        self.assertEqual(analyze_live_pass(jobs[-1])['rows'],[])

    def test_nonfinite_or_boolean_metadata_is_not_a_source_contract(self):
        for mutate in (lambda f:f['slip_observation'].update(source_contract_version=True),
                       lambda f:f['slip_observation']['unit_counts'].update(VelocityX=True)):
            value=producer(); frame=sample(1); mutate(frame)
            self.assertFalse(feed(value,[frame])[0])
            self.assertIn('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED',value.last_reasons)
        value=SlipLivePassProducer()
        value.configure(IDENTITY,object(),CORNERS,1000.)
        self.assertIn('RUN_ID_INVALID',value.ingest(sample(1),now=1100.05)['reason_codes'])


if __name__=='__main__':
    unittest.main()
