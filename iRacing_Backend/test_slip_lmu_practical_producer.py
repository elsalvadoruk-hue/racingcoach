"""Source-owned LMU observations without promoting physical slip approval."""
from copy import deepcopy
import unittest

from slip_history import digest
from slip_lmu_passes import analyze_lmu_pass
from slip_live_passes import LiveSlipAttempt, VERSION as SHARED_VERSION, corner_key
from test_slip_lmu_passes import producer, sample


def frames(stop=801):
    return [sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(stop)]


def feed(value,items):
    jobs=[];invalid=[];completed=[];attempts=[]
    for f in items:
        o=f['slip_observation'];now=o['received_monotonic_s']
        result=value.ingest(f,now=now,occurred_at=f['session_time']+1700000000)
        jobs.extend(result['jobs']);invalid.extend(result['invalidate_laps'])
        completed.extend(result['completed_laps']);attempts.extend(result.get('attempts',()))
    return jobs,set(invalid),set(completed),attempts


class LmuPracticalProducerTests(unittest.TestCase):
    def test_metadata_uses_sdk_body_basis_but_strict_checks_remain_false(self):
        value=producer();items=frames(401)
        for f in items:
            for w in f['slip_observation']['wheels']:w['load_n']=0.
        jobs,_,_,attempts=feed(value,items)
        result=analyze_lmu_pass(jobs[-1]);self.assertTrue(result['rows'])
        for row in result['rows']:
            meta=row['practical'];self.assertTrue(meta['window_complete'])
            self.assertTrue(meta['phase_complete']);self.assertIsNone(meta['traffic_clear'])
            self.assertEqual(meta['source_basis'],'lmu_sdk_body_beta_v1')
            self.assertEqual(meta['run_hash'],digest('run-lmu'))
            self.assertEqual(row['corner'],corner_key(jobs[-1].corner,jobs[-1].window))
            self.assertEqual(row['window'],digest([SHARED_VERSION,jobs[-1].window]))
            self.assertFalse(any(row['checks'].values()));self.assertIsNone(row['setup'])
        self.assertTrue(all(isinstance(a,LiveSlipAttempt) for a in attempts))
        self.assertIn('SETUP_UNKNOWN',result['reason_codes'])
        self.assertFalse(result['learning_eligible']);self.assertFalse(result['live_enabled'])

    def test_processed_pedals_reuse_existing_measurements_without_raw_or_steering_fabrication(self):
        for steering in (True,False):
            value=producer();items=frames()
            for f in items:
                pct=f['distance_pct']
                f['brake']=.4 if pct<.28 else max(0.,.4*(.44-pct)/.16)
                f['throttle']=min(1.,max(0.,(pct-.4)/.2))
                f['steering_rad']=min(.2,max(0.,(pct-.28)/.07*.2)) if steering else None
            jobs,_,_,_=feed(value,items)
            result=analyze_lmu_pass(next(j for j in jobs if j.lap==2 and j.kind=='outcome'))
            self.assertTrue(result['rows'])
            for row in result['rows']:
                for key in ('brake_release_m','brake_release_rate_per_s','throttle_start_m','throttle_ramp_per_s'):
                    self.assertIsNotNone(row['metrics'][key],key)
                self.assertEqual(row['metrics']['brake_at_turnin'] is not None,steering)
                self.assertIsNone(row['metrics']['corrections']);self.assertIsNone(row['metrics']['settling_s'])
                self.assertIn('measurement_basis',row['practical']);self.assertIn('settling_state',row['practical'])
            self.assertEqual(result['observations'][0]['input_measurements']['pedal_method'],'processed_only_v1')

    def test_exit_flags_report_measured_completion_without_physical_promotion(self):
        value=producer();jobs,_,_,_=feed(value,frames())
        result=analyze_lmu_pass(next(j for j in jobs if j.lap==2 and j.kind=='exit'))
        self.assertTrue(result['exit_rows'])
        for row in result['exit_rows']:
            self.assertTrue(row['corner_complete']);self.assertTrue(row['phase_complete'])
            self.assertTrue(row['lap_valid_so_far']);self.assertFalse(row['checks']['full_window'])
            self.assertIsNone(row['metrics']['time_s'])

    def test_only_fully_witnessed_subsequent_lap_can_complete(self):
        value=producer();_,invalid,completed,_=feed(value,frames())
        self.assertNotIn((value.session,1),completed)
        self.assertIn((value.session,2),completed)
        self.assertNotIn((value.session,2),invalid)

    def test_short_gap_before_corner_does_not_revoke_later_measurement_or_stint(self):
        value=producer();items=frames();items=[f for i,f in enumerate(items) if i not in (430,431)]
        jobs,invalid,completed,_=feed(value,items)
        outcome=next(j for j in jobs if j.lap==2 and j.kind=='outcome')
        result=analyze_lmu_pass(outcome)
        self.assertTrue(result['rows']);self.assertTrue(all(r['validity']=='PROVISIONAL' for r in result['rows']))
        self.assertNotIn((value.session,2),invalid);self.assertIn((value.session,2),completed)
        self.assertEqual(len({j.practical_stint_id for j in jobs}),1)
        self.assertEqual(value.status()['source_gaps']['local'],1)

    def test_short_gap_inside_window_still_invalidates_its_measurement(self):
        value=producer();items=[f for i,f in enumerate(frames()) if i not in (600,601)]
        jobs,invalid,completed,_=feed(value,items)
        result=analyze_lmu_pass(next(j for j in jobs if j.lap==2 and j.kind=='outcome'))
        self.assertIn('SOURCE_SAMPLE_GAP',result['reason_codes'])
        self.assertTrue(result['rows']);self.assertTrue(all(r['validity']=='INVALID' for r in result['rows']))
        self.assertNotIn((value.session,2),invalid);self.assertIn((value.session,2),completed)

    def test_long_source_gap_or_delayed_receipt_splits_and_revokes_lap(self):
        for kind in ('source','receipt'):
            with self.subTest(kind=kind):
                value=producer();items=frames()
                if kind=='source':items=[f for i,f in enumerate(items) if not 480<=i<486]
                else:
                    for f in items[480:]:f['slip_observation']['received_monotonic_s']+=.4
                jobs,invalid,completed,_=feed(value,items)
                self.assertIn((value.session,2),invalid);self.assertNotIn((value.session,2),completed)
                self.assertGreater(len({j.practical_stint_id for j in jobs}),1)

    def test_short_hole_across_finish_line_cannot_prove_either_lap(self):
        value=producer();items=[f for i,f in enumerate(frames(850)) if i not in (799,800)]
        _,invalid,completed,_=feed(value,items)
        self.assertIn((value.session,2),invalid);self.assertIn((value.session,3),invalid)
        self.assertNotIn((value.session,2),completed)

    def test_gap_requires_known_matching_controls_compounds_and_source_state(self):
        for change in ('abs','compound','warning','scoring','setup_lost'):
            with self.subTest(change=change):
                value=producer();items=frames()
                if change=='setup_lost':
                    for f in items:f['setup_fingerprint']='a'*64
                f=items[482]
                if change=='abs':f['abs_setting']=None
                elif change=='compound':f['slip_observation']['rear_compound']=None
                elif change=='warning':f['slip_observation']['overheating']=True
                elif change=='scoring':f['slip_observation']['channel_timestamps_s']['scoring']-=1.
                else:f['setup_fingerprint']=None
                items=[f for i,f in enumerate(items) if i not in (480,481)]
                _,invalid,completed,_=feed(value,items)
                self.assertIn((value.session,2),invalid);self.assertNotIn((value.session,2),completed)

    def test_impact_timestamp_update_revokes_its_lap_but_observed_later_lap_can_recover(self):
        value=producer();items=frames(1201)
        for i,f in enumerate(items):
            if i>=500:f['slip_observation']['last_impact_et_raw']=125.
        jobs,invalid,completed,_=feed(value,items)
        self.assertIn((value.session,2),invalid);self.assertNotIn((value.session,2),completed)
        self.assertIn((value.session,3),completed);self.assertNotIn((value.session,3),invalid)
        later=analyze_lmu_pass(next(j for j in jobs if j.lap==3 and j.kind=='outcome'))
        self.assertTrue(later['rows']);self.assertTrue(all(not any(r['checks'].values()) for r in later['rows']))
        self.assertEqual(later['observations'][0]['native_conditions']['last_impact_et_raw'],125.)

    def test_unknown_future_or_reset_impact_cannot_prove_clean_traversal(self):
        for impact in (None,10000.,-1.):
            with self.subTest(impact=impact):
                value=producer();items=frames()
                for f in items:f['slip_observation']['last_impact_et_raw']=impact
                _,_,completed,_=feed(value,items)
                self.assertNotIn((value.session,2),completed)

    def test_late_scoring_warning_duplicate_retracts_without_new_measurements(self):
        value=producer();items=frames(600);feed(value,items)
        late=deepcopy(items[-1]);late['slip_observation']['overheating']=True
        result=value.ingest(late,now=late['slip_observation']['received_monotonic_s'],
                            occurred_at=late['session_time']+1700000000)
        self.assertIn((value.session,2),result['invalidate_laps'])
        self.assertFalse(result['jobs']);self.assertTrue(value.paused)

    def test_wheel_damage_is_not_confused_with_zero_load_observation(self):
        for field in ('flat','detached'):
            value=producer();items=frames()
            for f in items:
                for w in f['slip_observation']['wheels']:w['load_n']=0.
            items[500]['slip_observation']['wheels'][0][field]=True
            jobs,invalid,completed,_=feed(value,items)
            self.assertIn((value.session,2),invalid);self.assertNotIn((value.session,2),completed)
            result=analyze_lmu_pass(next(j for j in jobs if j.lap==2 and j.kind=='outcome'))
            self.assertTrue(all(not r['practical']['window_complete'] for r in result['rows']))

    def test_pause_pit_and_changed_settings_split_observed_stint(self):
        for change in ('pause','pit','compound','setup'):
            with self.subTest(change=change):
                value=producer();items=frames();before,_,_,_=feed(value,items[:401])
                rest=deepcopy(items[401:])
                if change=='pause':value.pause('UNKNOWN')
                elif change=='pit':rest[0]['on_pit_road']=True
                elif change=='compound':
                    for f in rest:f['slip_observation'].update(front_compound=3,rear_compound=3)
                else:
                    for f in rest:f['setup_fingerprint']='a'*64
                after,_,_,_=feed(value,rest)
                self.assertNotEqual(before[-1].practical_stint_id,after[-1].practical_stint_id)


if __name__=='__main__':unittest.main()
