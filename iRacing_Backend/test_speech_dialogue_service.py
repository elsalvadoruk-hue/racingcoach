"""Integration with real temporary note storage; recognition and SDK are mocked."""
import unittest
from local_question_intents import VERSION
from unittest.mock import patch

from local_speech import LocalQuestion, DialogueEvent, SpeechDelivery
import test_local_speech as fixtures
from fastapi import FastAPI, APIRouter
from fastapi.testclient import TestClient
import local_speech


class DialogueServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def ask(self, text, capture, token=''):
        return await self.service.ask(LocalQuestion(owner='test-owner',capture_id=capture,text=text,dialogue_id=token))

    async def test_corrected_laps_deliver_measurement_and_preserve_original(self):
        self.context['snapshot']['session_laps_remaining'] = 4
        self.runtime.recognize = lambda *args: {'text':'몇냄 남았어.', 'asr_ms':90}
        with patch('pit_voice_commands.execute') as execute:
            reply = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='lap-mapping',
                                                        audio_base64=fixtures.wav()))
        stored = self.store.get('lap-mapping')
        detail = stored['context']['local_question']
        self.assertEqual(stored['text'], '몇냄 남았어.')
        self.assertEqual(detail['normalized_text'], '몇 랩 남았어.')
        self.assertEqual(detail['classifier_version'], VERSION)
        self.assertEqual(detail['topic'], 'laps')
        self.assertEqual(detail['result'], 'prepared')
        self.assertIn('4', reply['spoken_text'])
        self.assertEqual(stored['reply'], reply['spoken_text'])
        self.assertTrue(reply['audio_parts'])
        self.assertEqual(reply['dialogue']['state'], 'followup')
        execute.assert_not_called()

    async def test_lap_mapping_can_correct_a_pending_time_question(self):
        from local_question_intents import normalize
        first = await self.ask('얼마나 남았어', 'before-lap-correction')
        raw = '아니 몇냄 남았어'
        self.runtime.recognize = lambda *args: {'text':raw, 'asr_ms':90}
        with patch('pit_voice_commands.execute') as execute:
            reply = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='lap-correction',
                audio_base64=fixtures.wav(), dialogue_id=first['dialogue']['id']))
        stored = self.store.get('lap-correction')
        detail = stored['context']['local_question']
        self.assertEqual(stored['text'], raw)
        self.assertEqual(detail['topic'], 'laps')
        self.assertEqual(detail['dialogue']['action'], 'corrected')
        self.assertFalse(detail['dialogue']['confirmed'])
        self.assertEqual(normalize(detail['dialogue']['resolved_text']), '몇랩남았어')
        self.assertEqual(detail['spoken_text'], reply['spoken_text'])
        self.assertTrue(reply['audio_parts'])
        self.assertFalse(self.store.get('before-lap-correction')['context']['local_question']['dialogue_outcome']['confirmed'])
        execute.assert_not_called()

    async def test_recorded_rank_and_fuel_mappings_return_current_measurements(self):
        self.context['snapshot'].update(position_confirmed=9, fuel_l=17)
        for index, (raw, canonical, topic, number) in enumerate([
            ('몇디야.', '몇 등이야.', 'position', '9'),
            ('랩은 연료.', '남은 연료.', 'fuel', '17'),
        ]):
            with self.subTest(text=raw), patch('pit_voice_commands.execute') as execute:
                self.runtime.recognize = lambda *args: {'text':raw, 'asr_ms':90}
                capture = f'other-mapping-{index}'
                reply = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=capture,
                                                            audio_base64=fixtures.wav()))
                saved = self.store.get(capture)
                detail = saved['context']['local_question']
                self.assertEqual(saved['text'], raw)
                self.assertEqual(detail['normalized_text'], canonical)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertTrue(detail['corrections'][0]['reason'])
                self.assertEqual(saved['reply'], reply['spoken_text'])
                self.assertIn(number, reply['spoken_text'])
                self.assertTrue(reply['audio_parts'])
                execute.assert_not_called()

    async def test_null_last_lap_returns_answer_and_followup_over_http(self):
        self.context['corner_coach'] = {'last_lap': None}
        app, router = FastAPI(), APIRouter()
        service = local_speech.register(router, self.coach, self.buttons)
        service._runtime = self.runtime
        app.include_router(router)
        with patch('pit_voice_commands.execute') as execute, TestClient(app) as client:
            response = client.post('/local-speech/utterances', json={
                'owner': 'test-owner', 'capture_id': 'null-lap', 'text': '현재 연료.'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['audio_parts'])
        self.assertIn('연료', body['spoken_text'])
        self.assertEqual(body['dialogue']['state'], 'followup')
        self.assertEqual(self.store.get('null-lap')['text'], '현재 연료.')
        execute.assert_not_called()

    async def test_new_fuel_link_preserves_raw_and_saved_answer_without_commands(self):
        self.runtime.recognize = lambda *args: {'text':'남은 열료 얼마지?', 'asr_ms':100}
        with patch('pit_voice_commands.execute') as execute:
            reply = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='fuel-typo',
                                                        audio_base64=fixtures.wav()))
        stored = self.store.get('fuel-typo')
        detail = stored['context']['local_question']
        self.assertEqual(stored['text'], '남은 열료 얼마지?')
        self.assertEqual(detail['normalized_text'], '남은 연료 얼마지?')
        self.assertEqual(detail['classifier_version'], VERSION)
        self.assertEqual(detail['correction_status'], 'corrected')
        self.assertEqual(detail['topic'], 'fuel')
        self.assertEqual(detail['spoken_text'], reply['spoken_text'])
        self.assertTrue(reply['audio_parts'])
        execute.assert_not_called()

    async def test_understood_subject_and_pace_boundaries_preserve_raw_text_without_numbers_or_commands(self):
        from unittest.mock import Mock
        for index, text in enumerate(('앞차한테 잡히겠어?', '앞차가 나보다 몇 초 빨라?',
                                      '앞차 간격 안 궁금해')):
            with self.subTest(text=text), patch('pit_voice_commands.execute') as execute:
                previous = await self.ask('얼마나 남았어', f'boundary-before-{index}')
                token = previous['dialogue']['id']
                recognize = Mock(return_value={'text':text,'asr_ms':100})
                self.runtime.recognize = recognize
                capture = f'boundary-{index}'
                response = await self.service.ask(LocalQuestion(owner='test-owner',capture_id=capture,
                    audio_base64=fixtures.wav(),dialogue_id=token))
                stored = self.store.get(capture)
                detail = stored['context']['local_question']
                self.assertEqual(stored['text'],text)
                self.assertEqual(detail['normalized_text'],text)
                self.assertEqual(detail['classifier_version'],VERSION)
                self.assertEqual(detail['result'],'unsupported')
                self.assertIsNone(detail['topic'])
                self.assertTrue(detail['correction_note'])
                prompt = '' if '안 궁금해' in text else '원하는 정보를 다시 말씀해 주세요.'
                self.assertEqual(detail['spoken_text'], prompt)
                self.assertEqual(bool(response['audio_parts']), bool(prompt))
                self.assertEqual(stored['reply_source'], 'LOCAL')
                self.assertIsNone(response['dialogue'])
                self.assertTrue(response['warning'])
                self.assertEqual(recognize.call_count,1)
                execute.assert_not_called()

    async def test_car_gap_transcript_keeps_raw_text_and_requires_target_confirmation(self):
        for index, text in enumerate(('차 간격 알려 줘.', '차와 간격 알려 줘.', '차 안 기가 알려줘.')):
            with self.subTest(text=text), patch('pit_voice_commands.execute') as execute:
                capture=f'gap-{index}'
                self.runtime.recognize=lambda *args: {'text':text, 'asr_ms':100}
                first=await self.service.ask(LocalQuestion(owner='test-owner',capture_id=capture,audio_base64=fixtures.wav()))
                self.assertEqual(first['dialogue']['kind'],'clarification')
                self.assertEqual(first['spoken_text'],'앞차 간격이요?')
                stored=self.store.get(capture)
                self.assertEqual(stored['text'],text)
                self.assertEqual(stored['context']['local_question']['classifier_version'],VERSION)
                self.assertIsNone(stored['context']['local_question']['topic'])
                if text == '차 안 기가 알려줘.':
                    detail = stored['context']['local_question']
                    self.assertEqual(detail['normalized_text'], '차 간격 알려줘.')
                    self.assertEqual(detail['correction_status'], 'corrected')
                    self.assertTrue(detail['corrections'])
                reply=await self.ask('아니 뒤차 간격',capture+'-answer',first['dialogue']['id'])
                self.assertEqual(reply['note']['context']['local_question']['topic'],'behind')
                self.assertFalse(reply['note']['context']['local_question']['dialogue']['confirmed'])
                self.assertIn('뒤차',reply['spoken_text'])
                execute.assert_not_called()

    async def test_confirmation_and_timeout_are_saved_without_sdk(self):
        now=[100.]
        self.service.dialogue.clock=lambda:now[0]
        with patch('pit_voice_commands.execute') as execute:
            first=await self.ask('얼마나 남았어','first')
            self.assertEqual(first['dialogue']['kind'],'clarification')
            token=first['dialogue']['id']
            ready=await self.service.dialogue_event('ready',DialogueEvent(owner='test-owner',dialogue_id=token,capture_id='first'))
            self.assertEqual(ready['dialogue']['remaining_ms'],8000)
            second=await self.ask('응','second',token)
            self.assertEqual(second['note']['context']['local_question']['topic'],'race_time')
            self.assertTrue(self.store.get('first')['context']['local_question']['dialogue_outcome']['confirmed'])
            first=await self.ask('얼마나 남았어','third');token=first['dialogue']['id']
            await self.service.dialogue_event('ready',DialogueEvent(owner='test-owner',dialogue_id=token,capture_id='third'))
            now[0]+=8
            cancelled=await self.service.dialogue_event('cancel',DialogueEvent(owner='test-owner',dialogue_id=token,reason='timeout'))
            self.assertTrue(cancelled['cancelled'])
            late=await self.ask('맞아','fourth',token)
            self.assertIsNone(late['note']['context']['local_question']['topic'])
            self.assertFalse(late['audio_parts'])
            self.assertEqual(self.store.get('third')['context']['local_question']['dialogue_outcome']['status'],'timeout')
            execute.assert_not_called()

    async def test_recording_started_in_time_is_preserved_past_deadline(self):
        now=[100.];self.service.dialogue.clock=lambda:now[0]
        first=await self.ask('얼마나 남았어','first');token=first['dialogue']['id']
        await self.service.dialogue_event('ready',DialogueEvent(owner='test-owner',dialogue_id=token,capture_id='first'))
        now[0]+=7
        begin=await self.service.dialogue_event('begin',DialogueEvent(owner='test-owner',dialogue_id=token,capture_id='second'))
        self.assertTrue(begin['accepted'])
        now[0]+=6
        reply=await self.ask('아니 기름 몇 리터야','second',token)
        self.assertEqual(reply['note']['context']['local_question']['topic'],'fuel')
        self.assertEqual(reply['note']['text'],'아니 기름 몇 리터야')
        self.assertFalse(self.store.get('first')['context']['local_question']['dialogue_outcome']['confirmed'])

    async def test_repeat_uses_current_values_and_session_change_clears_context(self):
        first=await self.ask('연료 얼마나 남았어','first');token=first['dialogue']['id']
        self.context['snapshot']['fuel_l']=17
        second=await self.ask('다시 말해줘','second',token)
        self.assertIn('17',second['note']['reply'])
        self.assertEqual(second['note']['context']['local_question']['dialogue']['action'],'repeat')
        self.context['snapshot']['run_id']='another'
        third=await self.ask('응','third',second['dialogue']['id'])
        self.assertIsNone(third['note']['context']['local_question']['topic'])

    async def test_delivery_is_separate_from_preparation_and_not_proof_of_correctness(self):
        await self.ask('연료 얼마나 남았어','first')
        await self.service.delivery(SpeechDelivery(owner='test-owner',capture_id='first',event='completed',capture_end_to_start_ms=423))
        await self.service.delivery(SpeechDelivery(owner='test-owner',capture_id='first',event='started',capture_end_to_start_ms=999))
        log=self.store.get('first')['context']['local_question']
        self.assertEqual(log['delivery']['status'],'completed')
        self.assertEqual(log['delivery']['capture_end_to_start_ms'],423)
        self.assertIsNone(log['dialogue']['confirmed'])
        self.assertNotIn('audio_base64',str(log))

    async def test_pit_command_discards_question_context_and_yes_never_repeats_it(self):
        first=await self.ask('얼마나 남았어','first');token=first['dialogue']['id']
        with patch('pit_voice_commands.execute') as execute:
            command=await self.ask('피트 급유 15리터','command')
            self.assertEqual(command['command_result']['result'],'command_disabled')
            self.assertIsNone(self.service.dialogue.state)
            later=await self.ask('응','later',token)
            self.assertIsNone(later['note']['context']['local_question']['topic'])
            execute.assert_not_called()

    async def test_confirmation_with_second_question_is_bounded_and_does_not_keep_ambiguous_context(self):
        first=await self.ask('얼마나 남았어','first')
        reply=await self.ask('맞아 그리고 뒤차 간격도','second',first['dialogue']['id'])
        self.assertEqual(reply['note']['context']['local_question']['topic'],'race_time')
        self.assertEqual(reply['note']['context']['local_question']['additional_topics'],['behind'])
        self.assertIn('뒤차',reply['spoken_text'])
        self.assertIsNone(reply['dialogue'])

    async def test_yes_then_correction_uses_the_last_explicit_quantity(self):
        first=await self.ask('얼마나 남았어','first')
        reply=await self.ask('응 근데 시간 말고 몇 바퀴냐고','second',first['dialogue']['id'])
        self.assertEqual(reply['note']['context']['local_question']['topic'],'laps')
        self.assertFalse(reply['note']['context']['local_question']['dialogue']['confirmed'])

    async def test_combined_answer_revalidation_accepts_same_facts_and_rejects_changed_rival(self):
        app,router=FastAPI(),APIRouter()
        service=local_speech.register(router,self.coach,self.buttons)
        service._runtime=self.runtime;app.include_router(router)
        first=await service.ask(LocalQuestion(owner='test-owner',capture_id='first',text='얼마나 남았어'))
        await service.ask(LocalQuestion(owner='test-owner',capture_id='second',text='맞아 그리고 뒤차 간격도',dialogue_id=first['dialogue']['id']))
        with TestClient(app) as client:
            body={'owner':'test-owner','capture_id':'second'}
            self.assertTrue(client.post('/local-speech/readback-check',json=body).json()['valid'])
            self.context['pit_wall']['behind']['idx']=99
            self.assertFalse(client.post('/local-speech/readback-check',json=body).json()['valid'])

    async def test_uncertain_audio_does_not_confirm_pending_question(self):
        first=await self.ask('얼마나 남았어','first')
        self.runtime.recognize=lambda *a:{'text':'응','reason':'uncertain_audio'}
        reply=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='second',audio_base64=fixtures.wav(),dialogue_id=first['dialogue']['id']))
        self.assertIsNone(reply['note']['context']['local_question']['topic'])
        self.assertFalse(reply['audio_parts'])


if __name__=='__main__':
    unittest.main()
