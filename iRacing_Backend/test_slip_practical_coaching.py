"""Ordinary-driving coaching contracts; all source states here are fixtures."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from slip_history import CHECKS, clean_pass, digest
from slip_live_passes import SlipLivePassProducer, VERSION as SOURCE_VERSION
from slip_shadow import SlipShadow
from test_driving_observations import CORNERS, IDENTITY, frames
from test_slip_events import passes
from slip_practical_coaching import PracticalSlipCoaching

NOW = 2000.


def prepared():
    coach = PracticalSlipCoaching()
    producer = SlipLivePassProducer()
    producer.configure(IDENTITY, 'ordinary-run', CORNERS, 1000.)
    current = (dict(IDENTITY), dict(frames()[0], lap_number=3, setup_fingerprint='a'*24), 'ordinary-run')
    producer.previous = dict(current[1])
    shadow = SlipShadow()
    shadow.run_id = producer.run_id
    shadow.producer = producer.status()
    rows = passes(2, source='IRACING_LIVE')
    for row in rows:
        row.update(session=producer.session,scope=digest(producer.identity),
                   corner=digest([SOURCE_VERSION,producer.corners['C1']]),
                   window=digest([SOURCE_VERSION,producer.definitions[0]]))
        row['checks'] = dict.fromkeys(CHECKS, False)
        row['checks']['source_verified'] = True
        row['conditions'].update(temp=35.)
        row['controls'].update(bb=52.,abs=3.,tc=5.)
        row['practical'] = dict(schema_version=1,run_hash=digest(producer.run_id),
            producer_generation=producer.generation,stint_id=producer.practical_stint_id,
            window_complete=True,phase_complete=True,phase_method='native_input_phase_v1',traffic_clear=True,
            exit_speed_mps=45.)
    rows[0]['metrics'].update(time_s=10.,peak_deg=3.,brake_at_turnin=.1)
    rows[1]['metrics'].update(time_s=10.4,peak_deg=4.,brake_at_turnin=.3)
    rows = [clean_pass(row) for row in rows]
    shadow.rows = {row['id']:row for row in rows}
    shadow.completed = {(row['session'],row['lap']) for row in rows}
    shadow.processed=1
    safety = dict(practical_observed_at=NOW,source_fresh=True,on_track=True,not_replay=True,
        solo=True,practical_no_flags=True,no_warning=True,outside_corner=True,quiet_inputs=True,
        quiet_s=1.,practical_clear_s=10.,practical_no_overlap=True,
        practical_no_question=True,practical_no_radio=True,practical_no_urgent=True,
        practical_no_radio_without_pending=True,practical_no_urgent_without_pending=True,
        # Unavailable physical/reference gates deliberately remain false.
        observed_at=None,no_flags=False,reference_covered=False)
    coach.observe(shadow,safety)
    coach.process(shadow,producer,producer.definitions,now=NOW)
    return coach,shadow,producer,rows,safety,current


def candidates(fixture):
    coach,_,producer,_,_,current=fixture
    return coach.candidates(current,producer.definitions,NOW,lambda text:True,lambda text:3.)


class PracticalCoachingTests(unittest.TestCase):
    def test_incomplete_latest_pass_blocks_reuse_without_cleaning_twice(self):
        import slip_history
        from slip_practical import _clean
        for field in ('phase_complete', 'window_complete'):
            with self.subTest(field=field):
                fixture = prepared()
                coach, shadow, producer, rows, _, _ = fixture
                self.assertTrue(candidates(fixture))
                latest = deepcopy(rows[-1])
                latest.update(lap=latest['lap']+1, start_s=latest['start_s']+30, end_s=latest['end_s']+30)
                latest['practical'][field] = False
                latest = clean_pass(latest)
                self.assertIsNone(_clean(latest))
                shadow.rows[latest['id']] = latest
                shadow.processed += 1
                with patch.object(slip_history, 'digest', wraps=slip_history.digest) as digests:
                    coach.process(shadow, producer, producer.definitions, now=NOW)
                self.assertEqual(candidates(fixture), [])
                self.assertEqual(coach._published['readiness'][0]['stage'], 'SOURCE_INVALID')
                self.assertEqual(digests.call_count, 2 * len(shadow.rows))
                self.assertNotEqual(latest['validity'], 'INVALID')

    def test_malformed_source_rejected_without_second_unprotected_parse(self):
        coach, shadow, producer, rows, _, _ = prepared()
        for field in ('method', 'source'):
            with self.subTest(field=field):
                shadow.rows['broken'] = dict(rows[-1], **{field: []})
                coach.process(shadow, producer, producer.definitions, now=NOW)
                self.assertEqual(sum(coach._published['source_rejections'].values()), 1)
                self.assertEqual(len(coach._published['models']), 1)

    def test_selection_and_diagnostics_use_one_evaluation_per_action_and_pass(self):
        import slip_practical_coaching as coaching
        fixture = prepared()
        coach, shadow, producer, rows, _, _ = fixture
        expected = deepcopy(coach._published)
        with patch.object(coaching, '_pair_checks', wraps=coaching._pair_checks) as checks:
            coach.process(shadow, producer, producer.definitions, now=NOW)
        self.assertEqual(coach._published, expected)
        comparisons = [item for item in expected['readiness'][0]['actions'] if not item['shadow_only']]
        self.assertEqual(checks.call_count, sum(item['comparison_count'] for item in comparisons))
        self.assertEqual([m['action'] for m in candidates(fixture)], ['slip_turnin_brake_lower'])
        rows[-1]['practical']['traffic_clear'] = False
        coach.process(shadow, producer, producer.definitions, now=NOW)
        self.assertEqual(candidates(fixture), [])
        self.assertIn('LATEST_TRAFFIC_UNCONFIRMED', coach._published['readiness'][0]['actions'][0]['failed_checks'])

    def test_two_ordinary_passes_enable_prepared_trial_without_physical_flags(self):
        fixture=prepared();coach,_,_,rows,_,_=fixture
        before=deepcopy(rows)
        found=candidates(fixture)
        self.assertEqual([row['action'] for row in found],['slip_turnin_brake_lower'])
        self.assertEqual(found[0]['state'],'OBSERVATIONAL_TRIAL')
        self.assertFalse(found[0]['causal'])
        self.assertIsNone(coach.validation)
        self.assertTrue(coach.status()['automatic_enabled'])
        self.assertFalse(coach.status()['live_validated'])
        self.assertEqual(rows,before)

    def test_requires_actual_input_slip_and_time_contrast(self):
        for field,value in (('time_s',10.01),('peak_deg',3.1),('brake_at_turnin',.12),
                            ('time_error_s',1.),('time_s',9.),('brake_at_turnin',None),('end_speed',None)):
            fixture=prepared();coach,shadow,producer,rows,_,_=fixture
            rows[-1]['metrics'][field]=value
            coach.process(shadow,producer,producer.definitions,now=NOW)
            self.assertEqual(candidates(fixture),[],(field,value))

    def test_entry_speed_trial_uses_real_speed_and_keeps_brake_confounder_visible(self):
        fixture=prepared();coach,shadow,producer,rows,_,_=fixture
        rows[0]['metrics'].update(brake_at_turnin=.2,entry_speed=38.)
        rows[1]['metrics'].update(brake_at_turnin=.2,entry_speed=42.)
        coach.process(shadow,producer,producer.definitions,now=NOW)
        self.assertEqual([m['action'] for m in candidates(fixture)],['slip_entry_speed_lower'])

    def test_faster_lower_slip_latest_pass_no_longer_requests_reduction(self):
        fixture=prepared();coach,shadow,producer,rows,_,_=fixture
        rows[0]['metrics'],rows[1]['metrics']=rows[1]['metrics'],rows[0]['metrics']
        coach.process(shadow,producer,producer.definitions,now=NOW)
        self.assertEqual(candidates(fixture),[])

    def test_source_context_and_complete_window_are_required(self):
        for change in ('source','run','generation','stint','phase','window','invalid','prior_provisional'):
            fixture=prepared();coach,shadow,producer,rows,_,_=fixture
            if change=='source': rows[-1]['source']='IRACING_IBT'
            elif change=='run': rows[-1]['practical']['run_hash']=digest('other')
            elif change=='generation': rows[-1]['practical']['producer_generation']+=1
            elif change=='stint': rows[-1]['practical']['stint_id']=digest('other')
            elif change=='phase': rows[-1]['practical']['phase_complete']=False
            elif change=='window': rows[-1]['practical']['window_complete']=False
            elif change=='invalid': rows[-1]['validity']='INVALID'
            else: rows[0]['validity']='PROVISIONAL'
            coach.process(shadow,producer,producer.definitions,now=NOW)
            self.assertEqual(candidates(fixture),[],change)

    def test_known_settings_wet_or_large_condition_change_rejects_pair(self):
        for category,key,value in (('controls','tc',6.),('controls','bb',53.),
                                    ('conditions','compound',1.),('conditions','wet',1.),
                                    ('conditions','fuel',60.),('conditions','temp',45.)):
            fixture=prepared();coach,shadow,producer,rows,_,_=fixture
            rows[-1][category][key]=value
            coach.process(shadow,producer,producer.definitions,now=NOW)
            self.assertEqual(candidates(fixture),[],(category,key))

    def test_historical_traffic_or_unknown_cannot_motivate_a_trial(self):
        for index in (0,1):
            for value in (False,None):
                fixture=prepared();coach,shadow,producer,rows,_,_=fixture
                rows[index]['practical']['traffic_clear']=value
                coach.process(shadow,producer,producer.definitions,now=NOW)
                self.assertEqual(candidates(fixture),[],(index,value))

    def test_unknown_optional_condition_does_not_fabricate_or_require_repeat_drives(self):
        fixture=prepared();coach,shadow,producer,rows,_,_=fixture
        for row in rows:
            row['setup']=None;row['controls']['abs']=None;row['conditions']['temp']=None
            row['metrics']['settling_s']=None
        coach.process(shadow,producer,producer.definitions,now=NOW)
        found=candidates(fixture)
        self.assertEqual(len(found),1)
        self.assertIn('TEMP_UNKNOWN',found[0]['condition_notes'])
        self.assertIsNone(found[0]['support'][0]['conditions']['temp'])

    def test_end_speed_or_measured_stability_worsening_rejects_reference(self):
        for field,value in (('end_speed',40.),('corrections',3.),('relifts',3.),('settling_s',1.)):
            fixture=prepared();coach,shadow,producer,rows,_,_=fixture
            rows[0]['metrics'][field]=value
            coach.process(shadow,producer,producer.definitions,now=NOW)
            self.assertEqual(candidates(fixture),[],field)

    def test_stale_source_and_each_practical_busy_signal_veto(self):
        for field,value in (('practical_observed_at',NOW-2),('practical_no_question',False),
                            ('practical_no_radio',False),('practical_no_urgent',False),
                            ('practical_no_overlap',False),('quiet_inputs',False),('solo',False),
                            ('practical_no_flags',False),('no_warning',False),('quiet_s',.1)):
            fixture=prepared();coach,shadow,_,_,safety,_=fixture
            coach.observe(shadow,dict(safety,**{field:value}))
            self.assertEqual(candidates(fixture),[],field)

    def test_current_setup_scope_lap_and_source_stint_changes_revoke(self):
        for change in ('scope','setup','lap','stint','pause','invalidated'):
            fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
            found=candidates(fixture)[0]
            if change=='scope': current[0]['car_id']='other'
            elif change=='setup': current[1]['setup_fingerprint']='b'*24
            elif change=='lap': current[1]['lap_number']=1
            elif change=='stint': shadow.producer['practical_stint_id']=digest('other')
            elif change=='pause': shadow.producer['paused']=True
            else: shadow.invalidated.add((rows[0]['session'],rows[0]['lap']))
            coach.observe(shadow,safety)
            self.assertFalse(coach.applicable(found,current,NOW),change)

    def test_only_own_pending_token_is_exempt_and_question_still_vetoes(self):
        fixture=prepared();coach,shadow,_,_,safety,current=fixture
        model=candidates(fixture)[0];model['_slip_token']='own'
        busy=dict(safety,practical_no_radio=False,practical_no_urgent=False,sole_driving_token='own')
        coach.observe(shadow,busy)
        self.assertTrue(coach.applicable(model,current,NOW))
        for change in ({'sole_driving_token':'other'},{'practical_no_question':False},
                       {'practical_no_radio_without_pending':False},{'practical_no_urgent_without_pending':False}):
            coach.observe(shadow,dict(busy,**change))
            self.assertFalse(coach.applicable(model,current,NOW),change)

    def test_same_action_cooldown_is_two_laps_and_does_not_depend_on_physical_frequency(self):
        fixture=prepared();coach,_,_,_,_,current=fixture
        model=candidates(fixture)[0];model['_lap']=3
        self.assertTrue(coach.claim_cue(model))
        current[1]['lap_number']=4
        self.assertFalse(coach.applicable(candidates_model:=dict(model,_slip_cue_claimed=False),current,NOW))
        current[1]['lap_number']=5
        self.assertTrue(coach.applicable(candidates_model,current,NOW))

    def test_late_worker_generation_cannot_replace_publication(self):
        fixture=prepared();coach,shadow,producer,_,_,_=fixture
        old=coach._published
        from slip_practical_coaching import _select as original
        def changed(*args,**kwargs):
            found=original(*args,**kwargs);shadow.generation+=1;return found
        with patch('slip_practical_coaching._select',side_effect=changed):
            coach.process(shadow,producer,producer.definitions,now=NOW)
        self.assertIs(coach._published,old)

    def test_missing_or_long_audio_does_not_start_automatic_synthesis(self):
        fixture=prepared();coach,_,producer,_,_,current=fixture
        for ready,duration in ((False,3.),(True,None),(True,4.01)):
            self.assertEqual(coach.candidates(current,producer.definitions,NOW,
                lambda text:ready,lambda text:duration),[])

    def test_clearance_counts_actual_clip_and_elapsed_source_age(self):
        fixture=prepared();coach,shadow,producer,_,safety,current=fixture
        for clear,age,allowed in ((3.49,0.,False),(3.5,0.,True),(3.5,.01,False),(3.6,.05,True)):
            coach.observe(shadow,dict(safety,practical_clear_s=clear,practical_observed_at=NOW-age))
            found=coach.candidates(current,producer.definitions,NOW,lambda text:True,lambda text:3.)
            self.assertEqual(bool(found),allowed,(clear,age))

    def test_result_has_separate_pending_token_and_survives_candidate_disappearance(self):
        fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
        model=candidates(fixture)[0]
        improved=deepcopy(rows[0]);improved.update(lap=3,start_s=1950.,end_s=1970.)
        improved=clean_pass(improved);shadow.rows[improved['id']]=improved;shadow.processed+=1
        coach.process(shadow,producer,producer.definitions,now=NOW)
        self.assertEqual(coach._published['models'],())
        busy=dict(safety,practical_no_radio=False,practical_no_urgent=False,sole_driving_result_token='result')
        coach.observe(shadow,busy)
        self.assertTrue(coach.result_safe(model,current,NOW,token='result',required_s=4.))
        self.assertFalse(coach.result_safe(model,current,NOW,token='other',required_s=4.))
        coach.observe(shadow,dict(busy,sole_driving_result_token=None,sole_driving_token='result'))
        self.assertFalse(coach.result_safe(model,current,NOW,token='result',required_s=4.))

    def test_changed_owner_cannot_reuse_same_numeric_source_key(self):
        fixture=prepared();coach,shadow,_,_,safety,_=fixture
        other=SlipShadow();other.run_id=shadow.run_id;other.generation=shadow.generation
        other.producer=deepcopy(shadow.producer)
        coach.observe(other,safety)
        self.assertIsNone(coach._published)
        self.assertEqual(candidates(fixture),[])

    def test_result_after_three_normal_passes_and_late_invalidation(self):
        fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
        model=candidates(fixture)[0]
        model.update(_run='ordinary-run',_lap=3,_delivered_at=NOW)
        assessment=dict(state='OBSERVING',_model=model,_seen=set(),_deltas=[],_followed=[],
                        _safe=[],_errors=[],compared_passes=0,excluded_passes=0)
        later=[]
        for index in range(3):
            row=deepcopy(rows[0]);row.update(lap=3+index,start_s=NOW+10+index*30,end_s=NOW+20+index*30)
            later.append(clean_pass(row))
        shadow.rows.update({r['id']:r for r in later});shadow.processed+=1
        coach.process(shadow,producer,producer.definitions,now=NOW+85)
        coach.observe(shadow,dict(safety,practical_observed_at=NOW+85))
        coach.assess(assessment)
        self.assertEqual(assessment['state'],'IMPROVED')
        self.assertEqual(assessment['compared_passes'],3)
        shadow.invalidated.add((later[-1]['session'],later[-1]['lap']))
        coach.observe(shadow,dict(safety,practical_observed_at=NOW+85))
        coach.assess(assessment)
        self.assertEqual(assessment['state'],'CONDITIONS_CHANGED')

    def test_actual_corner_exit_speed_is_required_for_success_wording(self):
        for case in ('baseline_missing','result_missing','exit_slower'):
            fixture=prepared();coach,shadow,producer,rows,safety,_=fixture
            if case=='baseline_missing':
                rows[-1]['practical']['exit_speed_mps']=None
                coach.process(shadow,producer,producer.definitions,now=NOW)
            model=candidates(fixture)[0]
            model.update(_run='ordinary-run',_lap=3,_delivered_at=NOW)
            assessment=dict(state='OBSERVING',_model=model,_seen=set(),_deltas=[],_followed=[],
                            _safe=[],_errors=[],compared_passes=0,excluded_passes=0)
            later=[]
            for index in range(3):
                row=deepcopy(rows[0]);row.update(lap=3+index,start_s=NOW+10+index*30,end_s=NOW+20+index*30)
                if case=='result_missing' and index==1:row['practical']['exit_speed_mps']=None
                if case=='exit_slower':row['practical']['exit_speed_mps']=43.
                later.append(clean_pass(row))
            shadow.rows.update({r['id']:r for r in later});shadow.processed+=1
            coach.process(shadow,producer,producer.definitions,now=NOW+85)
            coach.observe(shadow,dict(safety,practical_observed_at=NOW+85))
            coach.assess(assessment)
            self.assertEqual(assessment['compared_passes'],3,case)
            self.assertEqual(assessment['delta_s'],-.4,case)
            self.assertEqual(assessment['state'],
                'NO_CLEAR_CHANGE' if case=='exit_slower' else 'INSUFFICIENT_COMPARISONS',case)
            if case!='exit_slower':
                self.assertEqual(assessment['missing_reasons'],['CORNER_EXIT_SPEED_MISSING'])


if __name__=='__main__':unittest.main()
