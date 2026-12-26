"""Explicit recent-corner questions, finite source freshness and zero SDK calls."""
from copy import deepcopy
import io
import json
import time
import unittest
import zipfile
from unittest.mock import patch
from types import SimpleNamespace

import slip_question as slip
from local_question_intents import classify, VERSION
from local_question_answers import render, missing_reason
from local_question_dialogue import Dialogue
from local_speech import LocalQuestion
from local_speech_enhancement import select
import pit_voice_commands as pit
import test_local_speech as fixtures


def context(now=None):
    now = time.time() if now is None else now
    return {'connected':True, 'game':'iracing', 'captured_at':now,
            'snapshot':{'run_id':'run-one', 'lap_number':5, 'session_time':100.,
                        'on_track':True, 'is_replay':False, 'on_pit_road':False},
            'slip_question_scope':{'run_id':'run-one', 'game':'iracing', 'generation':2,
                                   'lap':5, 'corner_id':'1', 'corner_in_progress':False, 'observed_at':now-.01},
            'slip_question':{'schema_version':1, 'source':'IRACING_LIVE', 'game':'iracing', 'run_id':'run-one',
                'generation':2, 'lap':5, 'corner_id':'1', 'corner_label':'1번', 'completed_at':now-2,
                'expires_at':now+28, 'state':'completed', 'validity':'PROVISIONAL', 'method':'body_rear_v1',
                'checks':{'source_verified':True, 'origin_verified':False, 'geometry_verified':False,
                          'full_window':False},
                'observations':[{'phase':'entry', 'peak_deg':2.1, 'method':'body_rear_v1'},
                                {'phase':'mid', 'peak_deg':3.4, 'method':'body_rear_v1'}],
                'reason_codes':['ORIGIN_UNVERIFIED', 'GEOMETRY_UNVERIFIED', 'LAP_NOT_COMPLETED']}}


class SlipQuestionContractTests(unittest.TestCase):
    def test_current_completed_observation_is_labelled_as_estimate_with_missing_phase(self):
        data = context(1000.)
        before = deepcopy(data)
        result = slip.evaluate(data, now=1000.)
        self.assertTrue(result['available'])
        text = ' '.join(result['display'])
        for expected in ('2.1도', '3.4도', '탈출 미관측', '추정', '비교는 보류', '검증 전'):
            self.assertIn(expected, text)
        self.assertEqual(result['facts']['missing_phases'], ['exit'])
        self.assertFalse(result['facts']['comparison_eligible'])
        self.assertFalse(result['facts']['learning_eligible'])
        self.assertIsNone(result['facts']['recommendation'])
        self.assertEqual(data, before)

    def test_all_identity_boundaries_block_old_corner_and_other_sources(self):
        mutations = [('snapshot','run_id','new-run'), ('snapshot','lap_number',6),
                     ('slip_question_scope','run_id','new-run'), ('slip_question_scope','generation',3),
                     ('slip_question_scope','lap',6), ('slip_question_scope','corner_id','2'),
                     ('slip_question_scope','corner_in_progress',True), ('slip_question_scope','corner_in_progress',None),
                     ('slip_question','state','pending'), ('slip_question','source','IRACING_IBT'),
                     ('slip_question','source','SYNTHETIC'), ('slip_question','schema_version',True),
                     ('slip_question','validity','INVALID'), ('snapshot','on_track',False),
                     ('snapshot','is_replay',True), ('snapshot','on_pit_road',True)]
        for section, key, value in mutations:
            with self.subTest(section=section, key=key, value=value):
                data=context(1000.); data[section][key]=value
                result=slip.evaluate(data,now=1000.)
                self.assertFalse(result['available'])
                self.assertFalse(result['display'])
                self.assertTrue(result['reason']['message'])

    def test_future_expired_and_stale_native_timestamps_never_extend_a_result(self):
        for field, value in (('completed_at',1000.1), ('completed_at',970.), ('expires_at',1000.),
                             ('expires_at',1030.), ('expires_at',float('inf')), ('completed_at',True)):
            with self.subTest(field=field,value=value):
                data=context(1000.); data['slip_question'][field]=value
                self.assertFalse(slip.evaluate(data,now=1000.)['available'])
        for observed in (999.,1000.1,None,float('nan')):
            data=context(1000.);data['slip_question_scope']['observed_at']=observed
            self.assertEqual(slip.evaluate(data,now=1000.)['reason']['code'],'slip_stale_source')
        self.assertFalse(slip.evaluate(context(1000.),now=1002.)['available'])
        self.assertFalse(slip.evaluate(context(1000.),now=999.999)['available'])

    def test_missing_nonfinite_duplicate_or_mixed_method_data_is_not_a_number(self):
        for observations in ([], None, {}, [None], [{'phase':'entry','peak_deg':float('nan'),'method':'body_rear_v1'}],
                             [{'phase':'entry','peak_deg':True,'method':'body_rear_v1'}],
                             [{'phase':'entry','peak_deg':10**1000,'method':'body_rear_v1'}],
                             [{'phase':'entry','peak_deg':181,'method':'body_rear_v1'}],
                             [{'phase':'entry','peak_deg':2,'method':'body_beta_v1'}]):
            data=context(1000.);data['slip_question']['observations']=observations
            self.assertFalse(slip.evaluate(data,now=1000.)['available'])
        data=context(1000.);data['slip_question']['observations']*=2
        self.assertFalse(slip.evaluate(data,now=1000.)['available'])
        for checks in ({}, [], {'source_verified':True,'origin_verified':'true'}):
            data=context(1000.);data['slip_question']['checks']=checks
            self.assertFalse(slip.evaluate(data,now=1000.)['available'])
        data=context(1000.);data['slip_question']['reason_codes']=['OUTCOME_NOT_COMPLETED']
        self.assertFalse(slip.evaluate(data,now=1000.)['available'])

    def test_method_label_does_not_conflate_beta_with_rear_axle_or_wheel(self):
        data=context(1000.);data['slip_question']['method']='body_beta_v1'
        for observation in data['slip_question']['observations']:
            observation['method']='body_beta_v1'
        result=slip.evaluate(data,now=1000.)
        self.assertTrue(result['available'])
        self.assertIn('차체 진행각',result['display'][0])
        self.assertNotIn('차량 형상',' '.join(result['display']))
        data['slip_question']['method']='wheel_pair_mean_v1'
        self.assertFalse(slip.evaluate(data,now=1000.)['available'])

    def test_renderer_reads_only_fixed_observation_and_preserves_numeric_display(self):
        calls=[]
        buttons=SimpleNamespace(coach=SimpleNamespace(),read_clip=lambda *args:calls.append(args) or 'prepared')
        result=render('slip_recent',context(),buttons)
        self.assertFalse(result['text_only'])
        self.assertEqual(result['parts'],['prepared'])
        self.assertEqual(result['spoken'],['방금 코너. 관측값 화면 표시.'])
        self.assertIn('2.1도',' '.join(result['display']))
        self.assertEqual(calls,[('slip_recent_observation','coach','방금 코너. 관측값 화면 표시.')])
        missing=context();missing['slip_question_scope']['corner_in_progress']=True
        self.assertEqual(missing_reason('slip_recent',missing)['code'],'slip_pending')


class SlipQuestionLanguageTests(unittest.TestCase):
    def test_only_explicit_current_corner_clauses_map_to_the_new_topic(self):
        for raw in ('방금 코너 어땠어?', '직전 코너 알려줘', '방금 코너 슬립앵글 알려줘',
                    '방금 통과한 코너 어땠나요?', '방금 코너 어땠는지 알려주세요'):
            with self.subTest(raw=raw):
                result=classify(raw)
                self.assertEqual(result['topic'],'slip_recent')
                self.assertEqual(result['normalized_text'],raw)
                self.assertFalse(result['corrections'])
                self.assertIsNone(pit.parse(raw))
                self.assertIsNone(select(raw,'피트 급유 15리터','iracing'))
        self.assertEqual(classify('방금 코너 어땠어','lmu')['topic'],'slip_recent')

    def test_other_subject_time_negation_compounds_and_pit_commands_are_not_recent_slip(self):
        for raw in ('방금 어땠어', '지난 랩 코너 어땠어', '어제 방금 코너 어땠어',
                    '앞차 방금 코너 어땠어', '뒤차 방금 코너 어땠어', '방금 코너 말하지 마',
                    '방금 코너 어땠어 그리고 연료', '방금 코너랑 연료 알려줘',
                    '방금 코너 몇 초야', '코너 말고 연료', '피트 방금 코너 어땠어',
                    '피트 타이어 취소', '방금 코너 15리터 설정'):
            with self.subTest(raw=raw):
                self.assertIsNone(classify(raw)['topic'])
        for raw,topic in (('방금 랩타임','last'),('앞차 방금 몇 초 찍었어','ahead_lap'),
                          ('지난 랩 가장 큰 손실','corner_loss'),('주행 가능 맵수','fuel_range'),
                          ('연료 몇 년 남았서','fuel_range'),('현재 패스트랩은','best')):
            self.assertEqual(classify(raw)['topic'],topic)
        self.assertEqual(pit.parse('피트 타이어 취소')['id'],'clear_tires')

    def test_vague_question_needs_its_own_same_corner_followup_and_correction_is_not_confirmation(self):
        dialogue=Dialogue(); scope=('test-owner','iracing','run-one',1000)
        data=context()
        vague,meta=dialogue.interpret('방금 어땠어',classify('방금 어땠어'),scope,context=data)
        self.assertIsNone(vague['topic']);self.assertEqual(vague['input_guidance']['kind'],'recent_target')
        offer=dialogue.offer(scope,'parent','slip_recent',context=data)
        reply,meta=dialogue.interpret('방금 어땠어',classify('방금 어땠어'),scope,context=data,dialogue_id=offer['id'])
        self.assertEqual(reply['topic'],'slip_recent');self.assertIsNone(meta['confirmed'])
        corrected,meta=dialogue.interpret('아니 방금 코너 어땠어',classify('아니 방금 코너 어땠어'),scope,
                                          context=data,dialogue_id=offer['id'])
        self.assertEqual(corrected['topic'],'slip_recent');self.assertFalse(meta['confirmed'])
        self.assertEqual(meta['action'],'corrected');self.assertIn('방금코너',meta['resolved_text'])
        changed=deepcopy(data);changed['slip_question_scope']['corner_id']='2'
        reply,meta=dialogue.interpret('다시 말해줘',classify('다시 말해줘'),scope,context=changed,dialogue_id=offer['id'])
        self.assertIsNone(reply['topic']);self.assertEqual(meta['action'],'target_changed')


class SlipQuestionServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixtures.QuestionTests.setUp(self)
        sample=context()
        self.context.update({key:value for key,value in sample.items() if key!='snapshot'})
        self.context['snapshot'].update(sample['snapshot'])
        self.live.game='iracing'

    async def test_new_question_persists_estimates_versions_and_actual_fixed_reply(self):
        raw='방금 코너 어땠어?'
        self.runtime.recognize=lambda *args:{'text':raw,'asr_ms':90}
        with patch.object(pit,'execute') as execute,patch.object(pit,'send_sdk') as send,patch.object(self.buttons,'read_clip',return_value='prepared') as read:
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='slip-question',
                                                        audio_base64=fixtures.wav(),allow_pit_commands=True))
        detail=result['note']['context']['local_question']
        self.assertEqual(result['note']['text'],raw)
        self.assertEqual(detail['normalized_text'],raw)
        self.assertEqual(detail['classifier_version'],VERSION)
        self.assertEqual(detail['topic'],'slip_recent');self.assertEqual(detail['result'],'prepared')
        self.assertIn('2.1도',result['note']['reply']);self.assertIn('검증 전',result['note']['reply'])
        self.assertEqual(result['spoken_text'],'방금 코너. 관측값 화면 표시.');self.assertEqual(result['audio_parts'],['prepared'])
        self.assertFalse(detail['answer_facts']['comparison_eligible'])
        self.assertTrue(detail['playback_check']['slip_target']['available'])
        read.assert_called_once_with('slip_recent_observation','coach','방금 코너. 관측값 화면 표시.');execute.assert_not_called();send.assert_not_called()
        from speech_diagnostics import batch
        exported=batch(self.store,{'given_at':1000},{},time.time()+100,'2.6.5')
        with zipfile.ZipFile(io.BytesIO(exported['data'])) as archive:
            row=json.loads(archive.read('local-speech.jsonl').decode('utf8'))
        self.assertEqual(row['text'],raw);self.assertEqual(row['recognition']['result'],'prepared')
        self.assertEqual(row['recognition']['answer_facts']['method'],'body_rear_v1')
        self.assertEqual(row['recognition']['spoken_text'],result['spoken_text']);self.assertFalse(row['command']['calls'])

    async def test_missing_corner_has_screen_reason_and_explicit_unavailable_answer(self):
        self.context['slip_question_scope']['corner_in_progress']=True
        calls=[]
        self.buttons.read_clip=lambda *args:calls.append(args) or 'prepared'
        with patch.object(pit,'execute') as execute,patch.object(pit,'send_sdk') as send:
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='slip-pending',text='방금 코너 어땠어'))
        self.assertEqual(result['note']['context']['local_question']['result'],'data_unavailable')
        self.assertIn('관측하는 중',result['warning'])
        self.assertEqual(result['spoken_text'],'방금 코너. 아직 비교 불가.')
        self.assertEqual(result['audio_parts'],['prepared'])
        self.assertEqual(calls,[('slip_recent_unavailable','coach','방금 코너. 아직 비교 불가.')])
        self.assertIsNone(result['dialogue']);execute.assert_not_called();send.assert_not_called()

    async def test_corner_change_during_recognition_cancels_instead_of_answering_the_next_one(self):
        def recognized(*args):
            self.context['slip_question']['corner_id']='2'
            self.context['slip_question_scope']['corner_id']='2'
            return {'text':'방금 코너 어땠어','asr_ms':90}
        self.runtime.recognize=recognized
        result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='recognition-switch',audio_base64=fixtures.wav()))
        self.assertEqual(result['note']['context']['local_question']['result'],'stale')
        self.assertFalse(result['note']['reply']);self.assertFalse(result['audio_parts'])

    async def test_corner_change_during_render_clears_numbers_and_cannot_restart_a_followup(self):
        from local_question_answers import render as actual_render
        def changed(*args,**kwargs):
            rendered=actual_render(*args,**kwargs)
            self.context['slip_question_scope']['corner_in_progress']=True
            return rendered
        with patch('local_speech.render_question',side_effect=changed):
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='render-switch',text='방금 코너 어땠어'))
        detail=result['note']['context']['local_question']
        self.assertEqual(detail['result'],'stale');self.assertFalse(detail['answer_facts'])
        self.assertFalse(result['note']['reply']);self.assertIsNone(result['dialogue'])

    async def test_explicit_correction_followup_keeps_false_confirmation_and_resolved_text(self):
        parent=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='question-parent',text='차 간격 알려줘'))
        result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='question-corrected',
            text='아니 방금 코너 어땠어',dialogue_id=parent['dialogue']['id']))
        detail=result['note']['context']['local_question']
        self.assertEqual(detail['topic'],'slip_recent');self.assertFalse(detail['dialogue']['confirmed'])
        self.assertEqual(detail['dialogue']['action'],'corrected')
        self.assertIn('방금코너',detail['dialogue']['resolved_text'])


if __name__=='__main__':
    unittest.main()
