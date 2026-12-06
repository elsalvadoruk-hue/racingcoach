"""Per-ID synthetic LMU safety/lifecycle tests; no live-validation claim."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch
from slip_history import digest
from slip_lmu_passes import SlipLmuPassProducer,analyze_lmu_pass
from slip_shadow import SlipShadow

IDENTITY=dict(game='lmu',car_id='synthetic',track_id='synthetic')
SOURCE=digest(['synthetic-lmu-session'])
CORNERS=[dict(id='C1',entry_pct=.3,apex_pct=.45,exit_pct=.65)]


def sample(i,*,lap=1,pct=None):
    stamp=100+i*.05;pct=i/400 if pct is None else pct
    clocks=dict(telemetry=stamp,scoring=stamp-.1,warning=stamp,wheel=stamp)
    obs=dict(source='LMU_PYTHON',source_contract_version=1,coordinate_version='lmu_forward_left_v1',
        source_session_key=SOURCE,player_id=77,session_epoch='run-lmu',timestamp_s=stamp,
        received_monotonic_s=stamp+1000,channel_timestamps_s=clocks,
        channel_ages_s=dict(telemetry=0.,scoring=.1,warning=0.,wheel=0.),
        telemetry_lap_start_s=100+(lap-1)*20,scoring_lap_start_s=100+(lap-1)*20,
        realtime=True,paused=False,control_code=0,lap_invalidated=False,count_lap_flag=2,
        overheating=False,parts_detached=False,last_impact_et_raw=0.,front_compound=2,rear_compound=2,
        vx_mps=40.,vy_mps=-1.,yaw_left_radps=.3,wheel_coordinates_verified=False,
        wheels=[dict(position=pos,longitudinal_ground_mps=40.,lateral_ground_mps=1.,load_n=3000.,
                     flat=False,detached=False,timestamp_s=stamp) for pos in ('LF','RF','LR','RR')])
    return dict(session_time=stamp,distance_pct=pct,lap_number=lap,on_track=True,on_pit_road=False,is_replay=False,
        speed_mps=40.,brake=.1 if pct<.4 else 0.,throttle=.1 if pct<.5 else .6,steering_rad=.1,
        fuel_l=30.,track_temp_c=25.,track_wetness=0.,brake_bias=55.,abs_setting=3.,tc_setting=3.,slip_observation=obs)


def producer(**kw):
    value=SlipLmuPassProducer()
    value.configure(IDENTITY,'run-lmu',CORNERS,1000.,source_key=SOURCE,player_id=77,**kw)
    return value


def feed(value,frames):
    jobs=[];invalid=[]
    for frame in frames:
        batch=value.ingest(frame,now=frame['session_time']+1000,occurred_at=frame['session_time']+1700000000)
        jobs.extend(batch['jobs']);invalid.extend(batch['invalidate_laps'])
    return jobs,invalid


class LmuPassTests(unittest.TestCase):
    def test_worker_measurements_are_provisional_and_cannot_authorize_display_or_learning(self):
        value=producer()
        with patch('slip_lmu_passes.corner_summary',side_effect=AssertionError('analysis on ingest')):
            jobs,_=feed(value,[sample(i) for i in range(401)])
        self.assertEqual([j.kind for j in jobs],['exit','outcome'])
        result=analyze_lmu_pass(jobs[-1]);self.assertTrue(result['rows'])
        for row in result['rows']:
            self.assertEqual(row['source'],'LMU_PYTHON');self.assertEqual(row['validity'],'PROVISIONAL')
            self.assertFalse(any(row['checks'].values()));self.assertGreater(row['metrics']['time_s'],0)
            self.assertGreater(row['metrics']['time_error_s'],0)
        self.assertFalse(result['learning_eligible']);self.assertFalse(result['live_enabled'])
        self.assertIsNone(result['observations'][0]['summary']['provenance'].get('rear_offset_m'))
        json.dumps(result,allow_nan=False)

    def test_A07_fresh_telemetry_with_stale_scoring_withholds_measurement(self):
        frames=[sample(i) for i in range(401)]
        for f in frames:f['slip_observation']['channel_timestamps_s']['scoring']-=1
        jobs,_=feed(producer(),frames);result=analyze_lmu_pass(jobs[-1])
        self.assertEqual(result['rows'],[]);self.assertIn('SCORING_STALE_OR_UNKNOWN',result['reason_codes'])

    def test_A11_dry_front_rear_actual_compounds_must_match(self):
        frames=[sample(i) for i in range(401)]
        for f in frames:f['slip_observation']['rear_compound']=3
        jobs,_=feed(producer(),frames);result=analyze_lmu_pass(jobs[-1])
        self.assertIn('COMPOUND_AXLES_MISMATCH_OR_UNKNOWN',result['reason_codes']);self.assertTrue(result['rows'])
        self.assertTrue(all(r['conditions']['compound'] is None for r in result['rows']))
        self.assertFalse(result['learning_eligible'])

    def test_A12_warning_and_unknown_impact_preserve_measurement_without_health_claim(self):
        for changes,reason in ((dict(overheating=True),'DAMAGE_OR_WARNING_UNVERIFIED'),
                               (dict(last_impact_et_raw=None),'IMPACT_STATE_UNVERIFIED'),
                               (dict(last_impact_et_raw=105.),'RECORDED_IMPACT_UNVERIFIED')):
            with self.subTest(changes=changes):
                frames=[sample(i) for i in range(401)]
                for f in frames:f['slip_observation'].update(changes)
                jobs,_=feed(producer(),frames);result=analyze_lmu_pass(jobs[-1])
                self.assertTrue(result['observations']);self.assertIn(reason,result['reason_codes'])
                self.assertFalse(any(r['checks']['undamaged'] for r in result['rows']))

    def test_A13_wheel_loss_cannot_stitch_modes_and_next_pass_has_separate_body_method(self):
        value=producer(preferred_method='wheel_pair_mean_v1')
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)]
        for f in frames:f['slip_observation']['wheel_coordinates_verified']=True # synthetic test-only injection
        frames[180]['slip_observation']['wheels'][0]['load_n']=0.
        jobs,_=feed(value,frames);outcomes=[j for j in jobs if j.kind=='outcome']
        first,next_=map(analyze_lmu_pass,outcomes)
        self.assertIn('METHOD_CHANGED_DURING_PASS',first['reason_codes']);self.assertFalse(first['rows'])
        self.assertTrue(next_['rows']);self.assertEqual({r['method'] for r in next_['rows']},{'body_beta_v1'})
        self.assertFalse(next_['learning_eligible'])

    def test_L17_late_scoring_duplicate_retracts_old_lap_even_if_queue_is_full(self):
        value=producer();jobs,_=feed(value,[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(420)])
        shadow=SlipShadow();job=shadow.job('run-lmu',dict(jobs=tuple(jobs)),{},value.status());shadow.process(job)
        before=shadow.view(details=True)['passes'];self.assertTrue(before)
        invalid=sample(419,lap=2,pct=19/400)
        invalid['slip_observation'].update(count_lap_flag=0,scoring_lap_start_s=100.)
        batch=value.ingest(invalid,now=1120.95,occurred_at=1700000120.95)
        self.assertIn((value.session,1),batch['invalidate_laps']);self.assertFalse(batch['jobs'])
        # job() applies invalidation before a queue may drop its return value.
        shadow.job('run-lmu',batch,{},value.status())
        after=shadow.view(details=True)['passes'];self.assertTrue(all(r['validity']=='INVALID' for r in after))
        self.assertEqual([r['metrics'] for r in before],[r['metrics'] for r in after])
        self.assertIsNone(shadow.question_context()['slip_question'])

    def test_R06_other_native_session_or_player_cannot_attach_to_current_summary(self):
        for change in (dict(source_session_key=digest(['other'])),dict(player_id=78),dict(source='LMU_REPLAY')):
            value=producer();feed(value,[sample(i) for i in range(200)])
            other=sample(201);other['slip_observation'].update(change)
            batch=value.ingest(other,now=1110.05,occurred_at=1700000110.05)
            self.assertFalse(batch['jobs']);self.assertIn((value.session,1),batch['invalidate_laps'])
            self.assertEqual(len(value.frames),0)

    def test_gaps_and_compound_or_control_changes_cannot_be_averaged_into_valid_conditions(self):
        frames=[sample(i) for i in range(401)]
        frames[200]['slip_observation'].update(front_compound=4,rear_compound=4)
        frames[201]['abs_setting']=5
        jobs,_=feed(producer(),frames[:150]+frames[152:]);result=analyze_lmu_pass(jobs[-1])
        self.assertIn('SOURCE_SAMPLE_GAP',result['reason_codes'])
        self.assertIn('CONDITION_CHANGED_DURING_PASS',result['reason_codes'])
        self.assertTrue(all(r['validity']=='INVALID' and r['conditions']['compound'] is None and r['controls']['abs'] is None for r in result['rows']))

    def test_bad_contracts_do_not_enable_measurement_or_raise(self):
        for changes in (dict(channel_timestamps_s='bad'),dict(source_contract_version=True),dict(control_code=False)):
            value=producer();frame=sample(1);frame['slip_observation'].update(changes)
            feed(value,[frame]);self.assertFalse(value.previous['measurement_valid'])
        value=SlipLmuPassProducer();value.configure(None,object(),None,-1)
        self.assertIn('RUN_ID_INVALID',value.config_reasons)

    def test_changed_telemetry_duplicate_and_monotonic_rewind_revoke_active_lap(self):
        for change in ('duplicate','receipt_rewind'):
            with self.subTest(change=change):
                value=producer();feed(value,[sample(100)])
                frame=sample(100 if change=='duplicate' else 101)
                if change=='duplicate':frame['slip_observation']['vx_mps']=41.
                else:frame['slip_observation']['received_monotonic_s']=1104.
                batch=value.ingest(frame,now=frame['slip_observation']['received_monotonic_s'],occurred_at=1700000105.05)
                self.assertIn((value.session,1),batch['invalidate_laps']);self.assertTrue(value.blocked)

    def test_boolean_lap_flag_is_unknown_not_native_invalid_verdict(self):
        value=producer();feed(value,[sample(100)])
        frame=sample(100);frame['slip_observation']['count_lap_flag']=False
        batch=value.ingest(frame,now=1105.,occurred_at=1700000105.)
        self.assertFalse(batch['invalidate_laps'])

    def test_exit_uses_observed_entry_and_reports_native_fallback_source(self):
        value=producer();frames=[sample(i) for i in range(401)]
        for f in frames:f['speed_mps']=50. if f['distance_pct']<.3 else 40.
        jobs,_=feed(value,frames);result=analyze_lmu_pass(jobs[0])
        self.assertTrue(result['exit_rows'])
        for row in result['exit_rows']:
            self.assertEqual(row['metrics']['entry_speed'],40.)
            self.assertEqual(row['start_s'],1700000106.)
            self.assertIsNone(row['metrics']['time_s'])
        fallback=sample(401,pct=.99);fallback['slip_observation']={'source':'LMU_NATIVE','supported':False}
        feed(value,[fallback])
        self.assertEqual(value.status()['source'],'LMU_NATIVE')

    def test_zero_load_retains_body_method_measurement_with_unknown_wheel_evidence(self):
        frames=[sample(i) for i in range(401)]
        for frame in frames:
            for wheel in frame['slip_observation']['wheels']:wheel.update(load_n=0.,sliding_patch_fraction=0.)
        value=producer();jobs,_=feed(value,frames)
        result=analyze_lmu_pass(jobs[-1]);self.assertTrue(result['rows'])
        self.assertIn('WHEEL_LOAD_ZERO_UNCONFIRMED',result['reason_codes'])
        self.assertIn('WHEEL_LOAD_ZERO_UNCONFIRMED',value.status()['reason_codes'])
        self.assertNotIn('WHEEL_UNLOADED',value.status()['reason_codes'])
        self.assertEqual({row['method'] for row in result['rows']},{'body_beta_v1'})
        self.assertFalse(result['live_enabled']);self.assertFalse(result['learning_eligible'])


if __name__=='__main__':unittest.main()
