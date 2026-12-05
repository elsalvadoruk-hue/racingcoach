"""Real service selection/delivery with explicit fixture or native-sample origins.

No SDK, synthesis, physical playback or real new driving is performed here.
"""
from copy import deepcopy
from contextlib import contextmanager
from unittest.mock import patch
import unittest

import numpy as np

from driving_observations import scope
from driving_phrases import VARIANTS
from driving_service import DrivingLearningService
from slip_history import clean_pass,digest
from slip_live_passes import SlipLivePassProducer,VERSION,corner_key
from slip_shadow import SlipShadow
from test_slip_practical_coaching_integration import source_fixture
from test_slip_pipeline import NOW
from test_slip_live_passes import IDENTITY as NATIVE_IDENTITY,SETUP,sample,feed
from test_slip_chain_producer import CORNERS as NATIVE_CORNERS


PHRASES={key:value[0] for key,value in VARIANTS.items()}


def publish(service,producer,shadow,rows,safety,now=NOW):
    cleaned=[clean_pass(row) for row in rows]
    assert all(cleaned)
    shadow.rows={row['id']:row for row in cleaned}
    shadow.processed+=1
    shadow.completed={(row['session'],row['lap']) for row in cleaned if row['validity']=='VALID'}
    service.slip_coaching.observe(shadow,dict(safety,practical_observed_at=now))
    service.slip_coaching.process(shadow,producer,service.definitions,now=now)
    return cleaned


def choose(service,now=NOW,ready=True):
    return service.choose(now,PHRASES,audio_ready=lambda text:ready,audio_seconds=lambda text:3.)


@contextmanager
def prepared(action='throttle_later',chain=None):
    service=DrivingLearningService()
    try:
        current,producer,shadow,rows,safety=source_fixture(service)
        release=action.startswith('release')
        feature='brake_release_m' if release else 'throttle_start_m'
        rate='brake_release_rate_per_s' if release else 'throttle_ramp_per_s'
        for row in rows:
            row['phase']='mid' if release else 'exit'
            earlier=row['lap']%2==1
            row['metrics'].update(brake_at_turnin=.2,**{rate:1.5,
                feature:(20. if earlier else 5.) if action.endswith('later') else (5. if earlier else 20.)})
        if chain is not None:
            definition=next(item for item in producer.definitions if item['kind']=='chain')
            additions=[]
            for row in rows:
                linked=deepcopy(row)
                linked.update(phase='entry',corner=corner_key(producer.corners['C1'],definition),
                    window=digest([VERSION,definition]),end_s=row['end_s']+10.)
                linked['practical'].update(window_kind='chain',members=definition['members'])
                linked['metrics'].update(time_s=(20. if row['lap']%2 else chain),
                    brake_release_m=None,throttle_start_m=None)
                additions.append(linked)
            rows+=additions
        rows=publish(service,producer,shadow,rows,safety)
        yield service,producer,shadow,rows,safety,current
    finally:
        service.close()


def generic(service,action):
    window=service.definitions[0]
    return dict(state='CONFIRMED',kind='corner',window=window['id'],members=window['members'],
        entry_pct=window['primary_entry_pct'],action=action,gain_s=2.,margin_s=.1,
        validation_pairs=3,evidence_ids=['generic-fixture'],text='synthetic generic instruction')


def delivered(service,item):
    service.queued(dict(id='fixture-event',expires_at=service.updated_at+8),item['token'])
    service.delivery('fixture-event','started')
    service.delivery('fixture-event','completed')
    return service.assessment


def native_service(action):
    """All slip metrics/flags come from native producer analysis, never row edits."""
    service=DrivingLearningService()
    producer=SlipLivePassProducer()
    producer.configure(NATIVE_IDENTITY,'run-live',NATIVE_CORNERS,1000.,setup=SETUP)
    frames=[]
    stamp=100.
    for index in range(1201):
        lap=1+index//400;p=(index%400)/400
        slow=lap==3
        if index:stamp+=.053 if slow else .05
        current=sample(index,lap=lap,pct=p,stamp=stamp)
        current['slip_observation']['vy_mps']=-1.5 if slow else -.5
        if action=='chain_entry_slower' and slow and p<.24:
            current['speed_mps']=53.
        if action=='release_earlier':
            end=.35 if slow else .32
            current['brake']=float(np.interp(p,[0,.12,end-.08,end,1],[0,.6,.6,0,0]))
            current['throttle']=float(np.interp(p,[0,.32,.36,1],[0,0,1,1]))
        else:
            start=.285 if slow else .32
            current['brake']=float(np.interp(p,[0,.12,.22,.27,1],[0,.6,.6,0,0]))
            current['throttle']=float(np.interp(p,[0,start,start+.04,1],[0,0,1,1]))
        frames.append(current)
    jobs,invalid,completed=feed(producer,frames)
    now=frames[-1]['session_time']+1700000000
    current=dict(frames[-1],distance_pct=.01,speed_mps=20.,steering_rad=0.,brake=0.,throttle=1.,
        car_left_right=1,engine_warnings=0,pit_repair_left_s=0.,speech_hold_s=1.,
        workload_in_s=None,speech_window_s=None)
    service.ingest(NATIVE_IDENTITY,current,'run-live',NATIVE_CORNERS,1000.,now)
    service.slip_live=producer;service._slip_producer=producer
    shadow=service.slip_shadow
    shadow.process(shadow.job('run-live',dict(jobs=tuple(jobs),invalidate_laps=invalid,
        completed_laps=completed),{},producer.status()))
    safety=dict(practical_observed_at=now,source_fresh=True,on_track=True,not_replay=True,
        solo=True,practical_no_flags=True,no_warning=True,outside_corner=True,quiet_inputs=True,
        quiet_s=1.,practical_clear_s=10.,practical_no_overlap=True,practical_no_question=True,
        practical_no_radio=True,practical_no_urgent=True,practical_no_radio_without_pending=True,
        practical_no_urgent_without_pending=True)
    service.slip_coaching.observe(shadow,safety)
    service.slip_coaching.process(shadow,producer,service.definitions,now=now)
    return service,producer,shadow,safety,now


class FourServiceTests(unittest.TestCase):
    def test_new_actions_cross_service_selection_validity_and_completed_delivery(self):
        for action in ('release_earlier','release_later','throttle_earlier','throttle_later'):
            with self.subTest(action=action),prepared(action) as (service,*_):
                item=choose(service)
                self.assertEqual(item['action'],action)
                self.assertTrue(service.valid(item['token'],NOW))
                self.assertIn(item['speech'],VARIANTS[action])
                service.queued(dict(id='partial',expires_at=NOW+8),item['token'])
                service.delivery('partial','completed',dropped_parts=1)
                self.assertIsNone(service.assessment)
                result=delivered(service,item)
                self.assertEqual(result['state'],'OBSERVING')
                self.assertEqual(result['action'],action)
                self.assertIsNone(choose(service))

    def test_contrary_generic_is_rejected_at_selection_even_without_slip_audio(self):
        with prepared() as (service,*_):
            opposite=generic(service,'throttle_earlier')
            service.results={scope(service.current[0],'LIVE'):dict(technique=[opposite])}
            with patch('driving_service.applicable',return_value=True):
                self.assertIsNone(choose(service,ready=False))
                self.assertEqual(choose(service)['action'],'throttle_later')

    def test_new_contradiction_revokes_already_queued_generic_before_completion(self):
        with prepared() as (service,producer,shadow,rows,safety,_):
            published=service.slip_coaching._published
            service.slip_coaching._published=None
            service.results={scope(service.current[0],'LIVE'):dict(technique=[generic(service,'throttle_earlier')])}
            with patch('driving_service.applicable',return_value=True):
                item=choose(service)
                self.assertIsNotNone(item)
                service.queued(dict(id='generic',expires_at=NOW+8),item['token'])
                service.slip_coaching._published=published
                self.assertFalse(service.valid(item['token'],NOW))
                service.delivery('generic','completed')
                self.assertIsNone(service.assessment)

    def test_unknown_slip_preserves_supported_generic_model(self):
        for state in ('missing','stale','invalidated'):
            with self.subTest(state=state),prepared() as (service,producer,shadow,rows,safety,_):
                if state=='missing':service.slip_coaching._published=None
                elif state=='stale':service.slip_coaching.observe(shadow,dict(safety,practical_observed_at=NOW-2))
                else:
                    shadow.invalidated.add((rows[-1]['session'],rows[-1]['lap']))
                    service.slip_coaching.observe(shadow,safety)
                service.results={scope(service.current[0],'LIVE'):dict(technique=[generic(service,'throttle_earlier')])}
                with patch('driving_service.applicable',return_value=True):
                    item=choose(service)
                    self.assertIsNotNone(item,state)
                    self.assertFalse(item.get('_slip',False))

    def test_source_invalidation_revokes_selected_new_action_without_assessment(self):
        with prepared('release_later') as (service,producer,shadow,rows,safety,_):
            item=choose(service)
            service.queued(dict(id='invalidated',expires_at=NOW+8),item['token'])
            shadow.invalidated.add((rows[-1]['session'],rows[-1]['lap']))
            service.slip_coaching.observe(shadow,safety)
            self.assertFalse(service.valid(item['token'],NOW))
            service.delivery('invalidated','completed')
            self.assertIsNone(service.assessment)

    def test_known_whole_chain_loss_blocks_matching_generic_member_advice(self):
        with prepared(chain=19.8) as (service,*_):
            service.results={scope(service.current[0],'LIVE'):dict(technique=[generic(service,'throttle_later')])}
            with patch('driving_service.applicable',return_value=True):
                self.assertIsNone(choose(service))
            self.assertTrue(service.slip_coaching._published['vetoes'])

    def test_member_followup_waits_for_complete_chain_and_uses_total_result(self):
        for delta,expected in ((-.3,'IMPROVED'),(.2,'NO_CLEAR_CHANGE')):
            with self.subTest(delta=delta),prepared(chain=20.6) as (service,producer,shadow,rows,safety,current):
                item=choose(service)
                self.assertEqual(item['evaluation_scope'],'connected_section')
                assessment=delivered(service,item)
                public=service.view()['assessment']
                self.assertEqual(public['members'],['C1'])
                self.assertEqual(public['evaluation_scope'],'connected_section')
                self.assertEqual(public['evaluation_members'],['C1','C2'])
                model=assessment['_model']
                later=[];chains=[]
                for index in range(3):
                    row=deepcopy(model['_trial_reference'])
                    row.update(lap=5+index,start_s=NOW+10+index*40,end_s=NOW+20+index*40)
                    row['metrics']['time_s']=model['_trial_baseline']['metrics']['time_s']-.2
                    later.append(row)
                    chain=deepcopy(model['_chain_context']['reference'])
                    chain.update(lap=row['lap'],start_s=row['start_s'],end_s=row['end_s']+10.)
                    chain['metrics']['time_s']=model['_chain_context']['baseline']['metrics']['time_s']+delta
                    chains.append(chain)
                publish(service,producer,shadow,rows+later,safety,now=NOW+120)
                service._assess_completed()
                self.assertEqual(assessment['compared_passes'],0)
                publish(service,producer,shadow,rows+later+chains,safety,now=NOW+120)
                service._assess_completed()
                self.assertEqual(assessment['state'],expected)
                self.assertEqual(assessment['delta_s'],delta)
                self.assertEqual(assessment['compared_passes'],3)
                shadow.invalidated.add((chains[-1]['session'],chains[-1]['lap']))
                service.slip_coaching.observe(shadow,dict(safety,practical_observed_at=NOW+120))
                service._assess_completed()
                self.assertEqual(assessment['state'],'CONDITIONS_CHANGED')

    def test_actual_native_producer_rows_reach_extended_coaching_service(self):
        for action in ('release_earlier','throttle_later','chain_entry_slower'):
            with self.subTest(action=action):
                service,producer,shadow,safety,now=native_service(action)
                try:
                    self.assertTrue(shadow.rows)
                    valid=[row for row in shadow.rows.values() if row['validity']=='VALID']
                    self.assertTrue(valid)
                    self.assertTrue(all(not row['checks']['origin_verified'] and not row['checks']['geometry_verified'] for row in valid))
                    item=choose(service,now)
                    self.assertIsNotNone(item,service.slip_coaching.status(service.current,now))
                    self.assertEqual(item['action'],action)
                    self.assertEqual(item['evaluation_scope'],'connected_section')
                    self.assertTrue(service.valid(item['token'],now))
                finally:service.close()


if __name__=='__main__':unittest.main()
