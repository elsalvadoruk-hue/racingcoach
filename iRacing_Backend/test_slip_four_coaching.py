"""Observed timing, conflicting cues and connected outcomes (source fixtures)."""
from copy import deepcopy
import unittest

from slip_history import clean_pass, digest
from slip_live_passes import VERSION as SOURCE_VERSION, corner_key
from slip_practical_coaching import _select
from test_slip_practical_coaching import NOW, prepared, candidates


def action_fixture(action='throttle_later'):
    fixture=prepared()
    coach,shadow,producer,rows,safety,current=fixture
    release=action.startswith('release')
    phase='mid' if release else 'exit'
    feature='brake_release_m' if release else 'throttle_start_m'
    rate='brake_release_rate_per_s' if release else 'throttle_ramp_per_s'
    for row in rows:
        row['phase']=phase
        row['metrics'].update(brake_at_turnin=.2,**{rate:1.5})
    rows[0]['metrics'][feature]=20. if action.endswith('later') else 5.
    rows[1]['metrics'][feature]=5. if action.endswith('later') else 20.
    return publish(fixture,rows)


def publish(fixture,rows,now=NOW):
    coach,shadow,producer,_,safety,current=fixture
    rows=[clean_pass(row) for row in rows]
    assert all(rows)
    shadow.rows={row['id']:row for row in rows}
    shadow.completed={(row['session'],row['lap']) for row in rows if row['validity']=='VALID'}
    shadow.processed+=1
    coach.observe(shadow,dict(safety,practical_observed_at=now))
    coach.process(shadow,producer,producer.definitions,now=now)
    return coach,shadow,producer,rows,safety,current


def add_chain(fixture,earlier=20.,latest=20.6):
    coach,shadow,producer,rows,safety,current=fixture
    window=next(window for window in producer.definitions if window['kind']=='chain')
    chains=[]
    for index,row in enumerate(rows[:2]):
        chain=deepcopy(row)
        chain.update(phase='entry',corner=corner_key(producer.corners['C1'],window),
                     window=digest([SOURCE_VERSION,window]),end_s=row['end_s']+10.)
        chain['practical'].update(window_kind='chain',members=window['members'])
        chain['metrics'].update(time_s=(earlier,latest)[index],brake_at_turnin=.2,
                                brake_release_m=None,throttle_start_m=None)
        chains.append(chain)
    return publish(fixture,rows+chains)


def assessment(model):
    model.update(_run='ordinary-run',_lap=3,_delivered_at=NOW)
    return dict(state='OBSERVING',_model=model,_seen=set(),_deltas=[],_followed=[],
                _safe=[],_errors=[],compared_passes=0,excluded_passes=0)


def subsequent(fixture,model,*,feature_followed=True,chain_delta=-.3,missing_chain=False):
    coach,shadow,producer,rows,safety,current=fixture
    later=[]
    for index in range(3):
        row=deepcopy(model['_trial_reference'] if feature_followed else model['_trial_baseline'])
        row.update(lap=3+index,start_s=NOW+10+index*40,end_s=NOW+20+index*40)
        row['metrics']['time_s']=model['_trial_baseline']['metrics']['time_s']-.2
        later.append(row)
        if model.get('_chain_context') and not missing_chain:
            chain=deepcopy(model['_chain_context']['reference'])
            chain.update(lap=row['lap'],start_s=row['start_s'],end_s=row['end_s']+10.)
            chain['metrics']['time_s']=model['_chain_context']['baseline']['metrics']['time_s']+chain_delta
            later.append(chain)
    return publish(fixture,rows+later,now=NOW+120)


class FourCoachingTests(unittest.TestCase):
    def test_each_timing_direction_uses_correct_phase_measurements_and_existing_audio(self):
        for action in ('release_earlier','release_later','throttle_earlier','throttle_later'):
            with self.subTest(action=action):
                fixture=action_fixture(action)
                found=candidates(fixture)
                self.assertEqual([row['action'] for row in found],[action])
                model=found[0]
                self.assertEqual(model['phase'],'mid' if action.startswith('release') else 'exit')
                self.assertTrue(model['_prepared_speech'])
                self.assertFalse(model['causal'])
                self.assertFalse(model['learning_eligible'])
                self.assertEqual(model['validation_pairs'],0)

    def test_entry_slip_alone_never_explains_exit_acceleration(self):
        fixture=action_fixture()
        rows=deepcopy(fixture[3])
        for row in rows:row['phase']='entry'
        self.assertEqual(candidates(publish(fixture,rows)),[])

    def test_timing_difference_needs_rate_measured_and_similar(self):
        for action,rate in (('release_earlier','brake_release_rate_per_s'),
                            ('throttle_later','throttle_ramp_per_s')):
            for value in (None,0.,5.):
                fixture=action_fixture(action);rows=deepcopy(fixture[3])
                rows[0]['metrics'][rate]=value
                self.assertEqual(candidates(publish(fixture,rows)),[],(action,value))

    def test_rate_only_difference_visible_without_inaccurate_timing_instruction(self):
        fixture=action_fixture();rows=deepcopy(fixture[3])
        for row in rows:row['metrics']['throttle_start_m']=10.
        rows[-1]['metrics']['throttle_ramp_per_s']=5.
        fixture=publish(fixture,rows)
        coach,*_,current=fixture
        self.assertEqual(candidates(fixture),[])
        view=coach.status(current,NOW)
        self.assertEqual(view['observed_candidates'],[])
        comparison=view['measured_comparisons'][0]
        self.assertEqual(comparison['reason'],'RATE_CHANGED')
        self.assertFalse(comparison['actionable'])
        evidence=next(row for row in comparison['comparison_evidence'] if row['field']=='throttle_ramp_per_s')
        self.assertEqual((evidence['latest'],evidence['reference'],evidence['unit']),(5.,1.5,'fraction/s'))

    def test_throttle_timing_rejects_more_relifts_and_lower_actual_exit(self):
        for change in ('relifts','missing_relifts','exit_lower','exit_unknown'):
            fixture=action_fixture();rows=deepcopy(fixture[3])
            if change=='relifts':rows[0]['metrics']['relifts']=1.
            elif change=='missing_relifts':rows[0]['metrics']['relifts']=None
            else:rows[0]['practical']['exit_speed_mps']=43. if change=='exit_lower' else None
            self.assertEqual(candidates(publish(fixture,rows)),[],change)

    def test_known_faster_latest_and_small_time_or_input_change_withhold(self):
        for field,value in (('time_s',9.),('time_s',10.04),('throttle_start_m',18.),('peak_deg',3.1)):
            fixture=action_fixture();rows=deepcopy(fixture[3])
            rows[-1]['metrics'][field]=value
            self.assertEqual(candidates(publish(fixture,rows)),[],(field,value))

    def test_nearest_qualifying_direction_wins_over_older_opposite(self):
        fixture=action_fixture('throttle_later')
        latest=deepcopy(fixture[3][-1]);latest.update(lap=3,start_s=1400.,end_s=1420.)
        latest['metrics'].update(throttle_start_m=12.,time_s=11.,peak_deg=5.)
        older,newer=deepcopy(fixture[3])
        older['metrics'].update(throttle_start_m=25.,time_s=10.,peak_deg=3.)
        newer['metrics'].update(throttle_start_m=2.,time_s=10.,peak_deg=3.)
        self.assertEqual([m['action'] for m in _select([older,newer,latest],NOW)],['throttle_earlier'])

    def test_current_contrary_source_evidence_blocks_only_opposing_generic_action(self):
        fixture=action_fixture();coach,_,producer,_,_,current=fixture
        window=producer.definitions[0]['id']
        models=[dict(action='throttle_earlier',window=window),dict(action='throttle_later',window=window),
                dict(action='release_earlier',window=window),dict(action='throttle_earlier',window='other')]
        self.assertEqual(coach.reconcile(models,current,NOW),models[1:])
        self.assertFalse(coach.conflicts(models[0],current,NOW+1.1))

    def test_missing_audio_does_not_enable_known_conflicting_generic_cue(self):
        fixture=action_fixture();coach,_,producer,_,_,current=fixture
        self.assertEqual(coach.candidates(current,producer.definitions,NOW,lambda text:False,lambda text:3.),[])
        self.assertTrue(coach.conflicts(dict(action='throttle_earlier',window=producer.definitions[0]['id']),current,NOW))

    def test_invalidated_or_new_generation_evidence_has_no_veto_or_public_diagnostic(self):
        for change in ('invalidated','generation','setup','scope'):
            fixture=action_fixture();coach,shadow,producer,rows,safety,current=fixture
            model=dict(action='throttle_earlier',window=producer.definitions[0]['id'])
            if change=='invalidated':shadow.invalidated.add((rows[0]['session'],rows[0]['lap']))
            elif change=='generation':shadow.generation+=1
            elif change=='setup':current[1]['setup_fingerprint']='b'*24
            else:current[0]['car_id']='other'
            coach.observe(shadow,safety)
            self.assertFalse(coach.conflicts(model,current,NOW),change)
            self.assertEqual(coach.status(current,NOW)['observed_candidates'],[],change)

    def test_newer_invalid_traversal_never_reuses_old_contrary_pair(self):
        fixture=action_fixture();rows=deepcopy(fixture[3])
        newest=deepcopy(rows[-1]);newest.update(lap=3,start_s=1400.,end_s=1420.,validity='INVALID')
        fixture=publish(fixture,rows+[newest]);coach,_,producer,_,_,current=fixture
        self.assertEqual(candidates(fixture),[])
        self.assertFalse(coach.conflicts(dict(action='throttle_earlier',window=producer.definitions[0]['id']),current,NOW))

    def test_newer_incomplete_source_window_is_tombstone_not_stale_advice(self):
        for field in ('window_complete','phase_complete'):
            fixture=action_fixture();rows=deepcopy(fixture[3])
            newest=deepcopy(rows[-1]);newest.update(lap=3,start_s=1400.,end_s=1420.)
            newest['practical'][field]=False
            fixture=publish(fixture,rows+[newest]);coach,_,producer,_,_,current=fixture
            self.assertEqual(candidates(fixture),[],field)
            self.assertFalse(coach.conflicts(dict(action='throttle_earlier',window=producer.definitions[0]['id']),current,NOW),field)

    def test_chain_entry_action_uses_whole_section_actual_time(self):
        fixture=add_chain(prepared());rows=deepcopy(fixture[3])
        for row in rows:
            row['metrics']['brake_at_turnin']=.2
            if row['practical'].get('window_kind')=='chain':
                row['metrics']['entry_speed']=38. if row['lap']==1 else 42.
        fixture=publish(fixture,rows)
        found=candidates(fixture)
        self.assertEqual([row['action'] for row in found],['chain_entry_slower'])
        self.assertEqual(found[0]['kind'],'chain')
        self.assertAlmostEqual(found[0]['gain_s'],.6)
        self.assertEqual(found[0]['members'],['C1','C2'])
        self.assertEqual(found[0]['evaluation_scope'],'connected_section')

    def test_member_timing_rank_and_outcome_use_complete_chain_not_summed_windows(self):
        fixture=add_chain(action_fixture(),earlier=20.,latest=20.15)
        model=candidates(fixture)[0]
        self.assertAlmostEqual(model['gain_s'],.15)
        self.assertEqual(model['evaluation_members'],['C1','C2'])
        metric=next(row for row in model['comparison_evidence'] if row['field']=='time_s')
        self.assertEqual(metric['scope'],'connected_section')
        self.assertEqual((metric['reference'],metric['latest']),(20.,20.15))
        self.assertEqual(model['_trial_baseline']['metrics']['time_s'],10.4)

    def test_local_gain_cannot_win_when_connected_total_same_or_worse(self):
        for latest in (19.8,20.,20.04):
            fixture=add_chain(action_fixture(),earlier=20.,latest=latest)
            coach,_,producer,_,_,current=fixture
            self.assertEqual(candidates(fixture),[],latest)
            self.assertTrue(coach.conflicts(dict(action='throttle_later',window=producer.definitions[0]['id']),current,NOW))

    def test_missing_chain_pair_never_fabricates_connected_outcome(self):
        fixture=add_chain(action_fixture());rows=deepcopy(fixture[3])
        rows=rows[:-1]
        fixture=publish(fixture,rows)
        model=candidates(fixture)[0]
        self.assertNotIn('_chain_context',model)
        self.assertEqual(model['evaluation_scope'],'corner')
        self.assertAlmostEqual(model['gain_s'],.4)

    def test_new_chain_context_revokes_queued_member_only_receipt(self):
        fixture=action_fixture();old=candidates(fixture)[0]
        old.update(_run='ordinary-run',_lap=3)
        fixture=add_chain(fixture)
        coach,_,_,_,_,current=fixture
        self.assertNotEqual(old['_slip_trial'],candidates(fixture)[0]['_slip_trial'])
        self.assertFalse(coach.receipt_current(old,current))

    def test_timing_followup_respects_positive_and_negative_directions(self):
        for action in ('release_earlier','release_later','throttle_earlier','throttle_later'):
            for followed in (True,False):
                fixture=action_fixture(action);model=candidates(fixture)[0];result=assessment(model)
                fixture=subsequent(fixture,model,feature_followed=followed)
                fixture[0].assess(result)
                self.assertEqual(result['state'],'IMPROVED' if followed else 'NO_CLEAR_CHANGE',(action,followed))
                self.assertEqual(result['compared_passes'],3)

    def test_member_followup_waits_for_chain_and_never_reports_local_gain_as_total_gain(self):
        for delta,state in ((-.3,'IMPROVED'),(.2,'NO_CLEAR_CHANGE')):
            fixture=add_chain(action_fixture());model=candidates(fixture)[0];result=assessment(model)
            pending=subsequent(fixture,model,missing_chain=True)
            pending[0].assess(result)
            self.assertEqual(result['compared_passes'],0)
            self.assertEqual(result['state'],'OBSERVING')
            complete=subsequent(fixture,model,chain_delta=delta)
            complete[0].assess(result)
            self.assertEqual(result['state'],state)
            self.assertEqual(result['delta_s'],delta)

    def test_chain_final_exit_not_first_member_exit_controls_success(self):
        fixture=add_chain(action_fixture());model=candidates(fixture)[0];result=assessment(model)
        fixture=subsequent(fixture,model)
        rows=deepcopy(fixture[3])
        for row in rows:
            if row['lap']>=3 and row['practical'].get('window_kind')=='chain':
                row['practical']['exit_speed_mps']=42.
        fixture=publish(fixture,rows,now=NOW+120)
        fixture[0].assess(result)
        self.assertEqual(result['state'],'NO_CLEAR_CHANGE')
        self.assertEqual(result['compared_passes'],3)

    def test_chain_reference_invalidation_revokes_member_candidate(self):
        fixture=add_chain(action_fixture());model=candidates(fixture)[0]
        coach,shadow,_,_,safety,current=fixture
        row=model['_chain_context']['reference']
        shadow.invalidated.add((row['session'],row['lap']))
        coach.observe(shadow,safety)
        self.assertFalse(coach.applicable(model,current,NOW))

    def test_status_exposes_only_bounded_sanitized_current_evidence(self):
        fixture=action_fixture();coach,_,_,_,_,current=fixture
        view=coach.status(current,NOW)
        self.assertEqual(len(view['observed_candidates']),1)
        public=view['observed_candidates'][0]
        self.assertIn('comparison_evidence',public)
        self.assertNotIn('support',public)
        self.assertFalse(any(field.startswith('_') for field in public))
        self.assertEqual(coach.status(current,NOW+1.1)['observed_candidates'],[])


if __name__=='__main__':unittest.main()
