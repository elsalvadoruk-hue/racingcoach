"""Synthetic private approvals exercise manual comparison without live grants."""
from copy import deepcopy
from dataclasses import asdict,replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from slip_history import clean_pass,digest
from slip_live_passes import LiveSlipWindow,SlipLivePassProducer,VERSION
from slip_question_comparison import LiveSlipQuestionValidation,SlipQuestionComparison
import slip_question_comparison
from slip_question_context import completed_packet
from slip_shadow import SlipShadow
import slip_question
from test_driving_observations import IDENTITY,CORNERS
from test_slip_pipeline import NOW,passes


def fixture(status='above', *, method='body_rear_v1', phases=('entry','mid','exit')):
    producer=SlipLivePassProducer();producer.configure(IDENTITY,'run',CORNERS,1000,boundaries_verified=True)
    rows=[]
    for row in passes(9):
        for phase in phases:
            value=deepcopy(row)
            value.update(source='IRACING_LIVE',session=producer.session,scope=digest(producer.identity),method=method,
                corner=digest([VERSION,producer.corners['C1']]),window=digest([VERSION,producer.definitions[0]]),phase=phase)
            value['metrics'].update(time_s=10,peak_deg=3)
            if value['lap']==9:
                value.update(validity='PROVISIONAL',start_s=NOW-10,end_s=NOW-2)
                value['metrics'].update(time_s=9.5 if status=='review' else 10.1,
                    peak_deg={'above':4.,'within':3.,'below':2.,'review':4.}[status])
            rows.append(clean_pass(value))
    history=[r for r in rows if r['lap']<9];current=[r for r in rows if r['lap']==9]
    safe=dict(on_track=True,on_pit_road=False,is_replay=False,incidents=0)
    window=LiveSlipWindow(1,'run',producer.session,9,(safe,dict(safe)),producer.corners['C1'],producer.definitions[0],
        producer.identity,1000,None,None,None,True,('LAP_NOT_COMPLETED',),'outcome',NOW-5,NOW-2)
    shadow=SlipShadow();shadow.run_id='run'
    validation=LiveSlipQuestionValidation(run_id='run',generation=shadow.generation,setup_fingerprint='a'*24,
        **{k:current[0][k] for k in ('session','scope','setup','method','geometry','calibration')},
        **{k:digest(['SYNTHETIC_PRIVATE_APPROVAL',k]) for k in ('source_report','origin_report','geometry_report','reference_report')})
    comparison=SlipQuestionComparison(validation);shadow.question_comparison=comparison
    packet=completed_packet(current,window,run_id='run',generation=shadow.generation)
    proposal=comparison.build(packet,current,history,window)
    packet=comparison.publish(packet,proposal)
    context=dict(connected=True,game='iracing',identity=producer.identity,captured_at=NOW,
        snapshot=dict(run_id='run',lap_number=9,on_track=True,on_pit_road=False,is_replay=False,
            setup_fingerprint='a'*24,fuel_l=40,track_temp_c=25,tire_compound=0,track_wetness=0,brake_bias=50,abs_setting=2,tc_setting=2),
        slip_question=packet,slip_question_scope=dict(run_id='run',game='iracing',generation=shadow.generation,lap=9,
            corner_id='C1',corner_in_progress=False,observed_at=NOW-.01,distance_pct=.32,next_corner_pct=.36))
    context['snapshot']['distance_pct']=.32
    return comparison,context,current,history,window,shadow


class QuestionComparisonTests(unittest.TestCase):
    def render(self,context,buttons=None):
        with patch('slip_question.time.time',return_value=NOW):
            return slip_question.render(context,buttons=buttons)

    def test_four_exact_whole_corner_states_choose_prepared_approved_phrase(self):
        from slip_audio import LINES
        for status in ('above','within','below','review'):
            owner,context,current,history,window,shadow=fixture(status)
            before=deepcopy(current)
            buttons=SimpleNamespace(coach=SimpleNamespace(),read_clip=Mock(return_value='fixture-audio'))
            rendered=self.render(context,buttons)
            key='slip_reference_review' if status=='review' else 'slip_recent_'+status
            self.assertEqual(rendered['spoken'],[LINES[key][1]])
            buttons.read_clip.assert_called_once_with(key,*LINES[key])
            facts=rendered['answer_evidence']
            self.assertTrue(facts['comparison_eligible'])
            self.assertFalse(facts['learning_eligible'])
            self.assertFalse(facts['comparison']['current_lap_validated'])
            self.assertIsNone(facts['recommendation'])
            self.assertEqual(facts['comparison']['whole_corner_status'],status)
            self.assertEqual(current,before)
            self.assertTrue(all(row['validity']=='PROVISIONAL' for row in current))

    def test_mixed_partial_and_body_beta_keep_observation_voice_with_phase_details(self):
        for scenario in ('mixed','partial','beta'):
            owner,context,current,history,window,shadow=fixture('above',method='body_beta_v1' if scenario=='beta' else 'body_rear_v1',
                phases=('entry','mid') if scenario=='partial' else ('entry','mid','exit'))
            if scenario=='mixed':
                current[1]['metrics']['peak_deg']=2.
                packet=completed_packet(current,window,run_id='run',generation=shadow.generation)
                context['slip_question']=owner.publish(packet,owner.build(packet,current,history,window))
            buttons=SimpleNamespace(coach=SimpleNamespace(),read_clip=Mock(return_value='fixture'))
            result=self.render(context,buttons)
            self.assertEqual(result['spoken'],['방금 코너. 관측값 화면 표시.'])
            self.assertTrue(result['answer_evidence']['comparison_eligible'])
            self.assertIn('턴인:', ' '.join(result['display']))

    def test_no_validation_json_forgery_unknown_origin_and_invalid_current_block(self):
        owner,context,current,history,window,shadow=fixture()
        validation=owner.validation
        for value in (None,asdict(validation),replace(validation,origin_report='')):
            adapter=SlipQuestionComparison(value)
            self.assertIsNone(adapter.build(context['slip_question'],current,history,window))
        for change in ('origin_verified','geometry_verified','source_verified','full_window'):
            bad=deepcopy(current);bad[0]['checks'][change]=False
            self.assertIsNone(owner.build(context['slip_question'],bad,history,window))
        forged=deepcopy(context);forged['slip_question']['observations'][0]['peak_deg']=8.
        self.assertFalse(slip_question.evaluate(forged,now=NOW)['facts']['comparison_eligible'])
        forged=deepcopy(context);forged['slip_question']['comparison_token']='invented'
        self.assertFalse(slip_question.evaluate(forged,now=NOW)['facts']['comparison_eligible'])

    def test_references_require_eight_prior_independent_valid_live_passes(self):
        owner,context,current,history,window,shadow=fixture()
        for scenario in ('seven','duplicate','provisional','other_source','different_setup','future','conflict'):
            previous=deepcopy(history)
            if scenario=='seven': previous=[r for r in previous if r['lap']<8]
            elif scenario=='duplicate': previous=previous[:3]*10
            elif scenario=='provisional':
                for row in previous: row['validity']='PROVISIONAL'
            elif scenario=='other_source':
                for row in previous: row['source']='IRACING_IBT'
            elif scenario=='different_setup':
                for row in previous: row['setup']=digest('other')
            elif scenario=='future':
                for row in previous: row['lap']+=9
            else:
                for row in deepcopy(previous[-3:]):
                    row['metrics']['peak_deg']=6;previous.append(row)
            self.assertIsNone(owner.build(context['slip_question'],current,previous,window),scenario)

    def test_changed_current_conditions_generation_expiry_and_invalidation_revoke(self):
        owner,context,current,history,window,shadow=fixture()
        for field,value in (('setup_fingerprint','b'*24),('fuel_l',47),('track_temp_c',29),('brake_bias',51),('tc_setting',None)):
            changed=deepcopy(context);changed['snapshot'][field]=value
            self.assertFalse(slip_question.evaluate(changed,now=NOW)['facts']['comparison_eligible'])
            with patch('slip_question.time.time',return_value=NOW):
                self.assertTrue(slip_question.changed(context,changed))
        owner.invalidate([(history[0]['session'],history[0]['lap'])])
        self.assertFalse(slip_question.evaluate(context,now=NOW)['facts']['comparison_eligible'])
        with patch('slip_question.time.time',return_value=NOW):
            self.assertTrue(slip_question.changed(context,deepcopy(context)))
        self.assertFalse(slip_question.evaluate(context,now=NOW+30)['available'])

    def test_selected_pack_missing_never_synthesizes_or_changes_voice(self):
        owner,context,*_=fixture()
        packs=SimpleNamespace(selections={'coach':'private'},is_builtin=lambda _:False,has=lambda *_:False)
        buttons=SimpleNamespace(coach=SimpleNamespace(custom_packs=packs),read_clip=Mock())
        result=self.render(context,buttons)
        self.assertEqual(result['parts'],[])
        self.assertTrue(result['text_only'])
        self.assertTrue(result['missing_audio'])
        buttons.read_clip.assert_not_called()

    def test_receipt_reset_between_registry_lookup_and_resolution_fails_closed(self):
        owner,context,*_=fixture()
        class ResetOnSecondRead(SlipQuestionComparison):
            def __getattribute__(self,name):
                if name=='receipt':
                    count=object.__getattribute__(self,'read_count')+1
                    object.__setattr__(self,'read_count',count)
                    if count==2:
                        receipt=object.__getattribute__(self,'receipt')
                        slip_question_comparison._RECEIPTS.pop(receipt['token'],None)
                        object.__setattr__(self,'receipt',None)
                return object.__getattribute__(self,name)
        owner.read_count=0;owner.__class__=ResetOnSecondRead
        self.assertIsNone(slip_question_comparison.resolve(context['slip_question'],context))

    def test_reset_or_validation_change_during_result_copy_revokes_receipt(self):
        for action in ('reset','validation','registry'):
            owner,context,*_=fixture()
            original=deepcopy
            def revoke(value):
                result=original(value)
                if action=='reset':owner.reset()
                elif action=='validation':owner.validation=replace(owner.validation,reference_report=digest('new'))
                else:slip_question_comparison._RECEIPTS.pop(owner.receipt['token'],None)
                return result
            with patch('slip_question_comparison.deepcopy',side_effect=revoke):
                self.assertIsNone(slip_question_comparison.resolve(context['slip_question'],context),action)

    def test_actual_worker_publishes_receipt_and_late_invalidation_never_restores(self):
        owner,context,current,history,window,shadow=fixture()
        shadow.rows={row['id']:row for row in history}
        position=dict(lap=9,corner_id='C1',inside_corner=False,observed_at=NOW-.01)
        job=shadow.job('run',dict(jobs=(window,),invalidate_laps=(),completed_laps=()),{},dict(question_position=position))
        result=dict(rows=current,observations=[],reason_codes=['LAP_NOT_COMPLETED'])
        with patch('slip_shadow.analyze_live_pass',return_value=result):shadow.process(job)
        context.update(shadow.question_context())
        self.assertTrue(slip_question.evaluate(context,now=NOW)['facts']['comparison_eligible'])
        self.assertTrue(all(r['validity']=='PROVISIONAL' for r in shadow.rows.values() if r['lap']==9))
        shadow.job('run',dict(jobs=(),invalidate_laps=((current[0]['session'],9),),completed_laps=()),{},dict(question_position=position))
        with patch('slip_shadow.analyze_live_pass',return_value=result):shadow.process(job)
        self.assertIsNone(shadow.question_context()['slip_question'])
        self.assertFalse(slip_question.evaluate(context,now=NOW)['facts']['comparison_eligible'])

    def test_late_comparison_calculation_cannot_publish_after_generation_reset(self):
        owner,context,current,history,window,shadow=fixture()
        shadow.rows={row['id']:row for row in history}
        job=shadow.job('run',dict(jobs=(window,),invalidate_laps=(),completed_laps=()),{},dict(question_position={}))
        original=owner.build
        def late(*args,**kwargs):
            proposed=original(*args,**kwargs);shadow.reset();return proposed
        with patch('slip_shadow.analyze_live_pass',return_value=dict(rows=current,observations=[],reason_codes=[])), \
             patch.object(owner,'build',side_effect=late):shadow.process(job)
        self.assertIsNone(shadow.question)
        self.assertIsNone(owner.receipt)

    def test_playback_start_deadline_and_next_corner_are_separate_from_answer_expiry(self):
        owner,context,*_=fixture()
        guard=slip_question.playback_target(context,available=True)
        self.assertEqual(guard['start_by_s'],NOW+5)
        self.assertEqual(guard['expires_at_s'],NOW+28)
        self.assertTrue(slip_question.playback_valid(guard,context,now=NOW))
        for key,value in (('distance_pct',.36),('distance_pct',.31),('generation',2),('corner_id','C2')):
            changed=deepcopy(context);changed['slip_question_scope'][key]=value
            self.assertFalse(slip_question.playback_valid(guard,changed,now=NOW),key)
        changed=deepcopy(context);changed['captured_at']=NOW+5
        self.assertFalse(slip_question.playback_valid(guard,changed,now=NOW+5))

    def test_unavailable_readback_requires_complete_current_driving_scope(self):
        owner,context,*_=fixture();context['slip_question']=None
        guard=slip_question.playback_target(context,available=False)
        self.assertTrue(slip_question.playback_valid(guard,context,now=NOW))
        for container,key,value in (('snapshot','on_track',False),('snapshot','is_replay',True),
                ('snapshot','on_pit_road',True),('slip_question_scope','observed_at',NOW-3),
                ('slip_question_scope','observed_at',NOW+1),('slip_question_scope','distance_pct',None),
                ('slip_question_scope','next_corner_pct',None)):
            changed=deepcopy(context);changed[container][key]=value
            self.assertFalse(slip_question.playback_valid(guard,changed,now=NOW),(container,key,value))
        for key,value in (('schema_version',True),('available',None),('observed_pct',None),
                ('next_corner_pct',None),('generation',True),('corner_id',None)):
            changed=deepcopy(guard);changed[key]=value
            self.assertFalse(slip_question.playback_valid(changed,context,now=NOW),(key,value))


class QuestionComparisonServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import test_local_speech as fixtures
        fixtures.QuestionTests.setUp(self)
        self.owner,context,*_=fixture()
        self.context.update(context)
        self.live.game='iracing'
        clock=patch('slip_question.time.time',return_value=NOW)
        clock.start();self.addCleanup(clock.stop)

    async def test_explicit_question_saves_phase_facts_and_readback_guard_without_sdk(self):
        from local_speech import LocalQuestion
        with patch('pit_voice_commands.execute') as execute,patch('pit_voice_commands.send_sdk') as sdk, \
             patch.object(self.buttons,'read_clip',return_value='prepared'):
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='compared',text='방금 코너 어땠어'))
        detail=result['note']['context']['local_question']
        self.assertEqual(result['spoken_text'],'방금 코너. 뒤 슬립 기준보다 높음.')
        self.assertEqual(len(detail['answer_facts']['comparison']['phases']),3)
        self.assertTrue(detail['playback_check']['slip_target']['available'])
        execute.assert_not_called();sdk.assert_not_called()

    async def test_revoke_during_prepared_read_cancels_old_comparison(self):
        from local_speech import LocalQuestion
        def revoke(*args):
            self.owner.reset();return 'old-comparison-clip'
        with patch.object(self.buttons,'read_clip',side_effect=revoke):
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='revoked',text='방금 코너 어땠어'))
        self.assertEqual(result['note']['context']['local_question']['result'],'stale')
        self.assertFalse(result['audio_parts'])
        self.assertFalse(result['note']['context']['local_question']['answer_facts'])

    async def test_readback_api_checks_receipt_target_and_unavailable_target(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from local_speech import LocalQuestion,register
        app=FastAPI();api_service=register(app,self.coach,self.buttons);api_service._runtime=self.runtime
        with patch.object(self.buttons,'read_clip',return_value='prepared'):
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='api-compare',text='방금 코너 어땠어'))
            with TestClient(app) as client:
                response=client.post('/local-speech/readback-check',json=dict(owner='test-owner',capture_id=result['note']['id'])).json()
                self.assertTrue(response['valid']);self.assertTrue(response['slip_target']['available'])
                self.owner.reset()
                response=client.post('/local-speech/readback-check',json=dict(owner='test-owner',capture_id=result['note']['id'])).json()
                self.assertFalse(response['valid'])
            self.context['slip_question']=None
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='api-unavailable',text='방금 코너 어땠어'))
            self.assertFalse(result['note']['context']['local_question']['playback_check']['slip_target']['available'])
            with TestClient(app) as client:
                payload=dict(owner='test-owner',capture_id=result['note']['id'])
                self.assertTrue(client.post('/local-speech/readback-check',json=payload).json()['valid'])
                self.context['slip_question_scope']['corner_id']='C2'
                self.assertFalse(client.post('/local-speech/readback-check',json=payload).json()['valid'])


if __name__=='__main__':unittest.main()
