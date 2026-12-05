import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from local_speech import register
import test_local_speech as fixtures


class PersonalMappingServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp
    payload = fixtures.QuestionTests.payload

    async def test_history_delete_upgrades_old_mapping_database_only_on_write(self):
        app=FastAPI();router=APIRouter(prefix='/api/live-coach')
        service=register(router,self.coach,self.buttons);app.include_router(router)
        client=TestClient(app);prefix='/api/live-coach/local-speech/mappings'
        self.store.save('시간차.',{'game':'iracing','local_question':{}},'LOCAL_VOICE','old')
        saved=service.mappings.save(source='궈차랑',replacement='뒤차랑',game='both',
            example='궈차랑 거리',example_game='iracing',revision=0)
        with service.mappings._write() as db: db.execute('DROP TABLE dismissed_history')
        before=service.mappings.path.read_bytes()
        self.assertEqual(client.get(prefix+'/history').json()['notes'][0]['id'],'old')
        self.assertEqual(service.mappings.path.read_bytes(),before)
        self.assertEqual(client.post(prefix+'/history/old/delete',json={}).json()['stats']['unresolved'],0)
        self.assertEqual(service.mappings.snapshot(),saved)


    async def test_delete_history_is_persistent_per_record_and_keeps_mappings_and_command_receipts(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        client = TestClient(app); prefix='/api/live-coach/local-speech/mappings'
        saved = service.mappings.save(source='궈차랑', replacement='뒤차랑', game='both',
            example='궈차랑 거리', example_game='iracing', revision=0)
        for ident, text, detail in [
            ('mistake', '시간차.', {}), ('duplicate', '시간차.', {}),
            ('test-row', '피랑 거리.', {'test':True}),
            ('receipt', '피트 타이어 교체취.', {'command':{'id':'invalid'},'result':'command_pending'}),
        ]:
            self.store.save(text, {'game':'iracing','local_question':detail}, 'LOCAL_VOICE', ident)
        before = {row['id']:self.store.get(row['id']) for row in self.store.list()}
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            initial=client.get(prefix+'/history',params={'all_records':True}).json()
            self.assertEqual(initial['stats']['unresolved'],3)  # The promoted default recognizes the command.
            removed=client.post(prefix+'/history/mistake/delete',json={})
            self.assertEqual(removed.status_code,200,removed.text)
            self.assertEqual(removed.json()['deleted_id'],'mistake')
            self.assertEqual(removed.json()['stats']['unresolved'],2)
            self.assertEqual(client.post(prefix+'/history/mistake/delete',json={}).json()['stats']['unresolved'],2)
            self.assertEqual(client.post(prefix+'/history/test-row/delete',json={}).json()['stats']['unresolved'],1)
            self.assertEqual(client.post(prefix+'/history/receipt/delete',json={}).json()['stats']['unresolved'],1)
            self.assertEqual(service.mappings.snapshot(),saved)
            service._mappings=None  # Reopen the persisted private store.
            for params in ({'all_records':True},{'unresolved':True},{'search':'시간차.'}):
                remaining=client.get(prefix+'/history',params=params).json()
                self.assertEqual([row['id'] for row in remaining['notes']],['duplicate'])
                self.assertEqual(remaining['stats']['mappings'],1)
            self.assertEqual(client.get(prefix+'/history',params={'tests':True}).json()['notes'],[])
            for ident, original in before.items(): self.assertEqual(self.store.get(ident),original)
            payload=fixtures.LocalQuestion(owner='test-owner',capture_id='receipt',text='피트 타이어 교체취.',allow_pit_commands=True)
            self.assertTrue((await service.ask(payload))['reused'])
            execute.assert_not_called();send.assert_not_called()

    async def test_delete_history_rejects_other_sources_and_failed_write_keeps_review_visible(self):
        import sqlite3
        app=FastAPI();router=APIRouter(prefix='/api/live-coach')
        service=register(router,self.coach,self.buttons);app.include_router(router)
        client=TestClient(app);prefix='/api/live-coach/local-speech/mappings'
        self.store.save('시간차.',{'game':'iracing','local_question':{}},'LOCAL_VOICE','local')
        self.store.save('cloud',{'local_question':{}},'VOICE','cloud')
        self.store.save('memo',{},'TEXT','memo')
        for ident in ('cloud','memo','missing'):
            self.assertEqual(client.post(prefix+f'/history/{ident}/delete',json={}).status_code,404)
        self.assertFalse(service.mappings.path.exists())
        with patch.object(service.mappings,'dismiss_history',side_effect=sqlite3.OperationalError('locked')):
            self.assertEqual(client.post(prefix+'/history/local/delete',json={}).status_code,503)
        rows=client.get(prefix+'/history').json()['notes']
        self.assertEqual([row['id'] for row in rows],['local'])


    async def test_review_counts_all_records_and_hides_every_resolved_row_then_restores_on_delete(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        client = TestClient(app); prefix='/api/live-coach/local-speech/mappings'
        for i in range(125):
            self.store.save('궈차랑 거리' if i%2 else '궈차랑 몇 초야',
                {'game':'iracing','local_question':{'test':i%3==0,'topic_name':'','result':'unsupported'}},
                'LOCAL_VOICE', f'row-{i:03}')
        self.store.save('다른 미확인 표현', {'game':'iracing','local_question':{}}, 'LOCAL_VOICE', 'left')
        self.store.save('궈차랑 거리', {'game':'lmu','local_question':{}}, 'LOCAL_VOICE', 'other-game')
        self.store.save('뒤차 간격', {'game':'iracing','local_question':{}}, 'LOCAL_VOICE', 'data-missing')
        before = self.store.get('row-000')
        query = {'unresolved':True,'all_records':True}
        initial = client.get(prefix+'/history',params=query).json()
        self.assertEqual(initial['stats']['unresolved'],127)
        self.assertEqual(len(initial['notes']),50)
        self.assertIsNotNone(initial['next_cursor'])
        saved=service.mappings.save(source='궈차랑',replacement='뒤차랑',game='iracing',
            example='궈차랑 거리',example_game='iracing',revision=0)
        updated=client.get(prefix+'/history',params=query).json()
        self.assertEqual({row['id'] for row in updated['notes']},{'left','other-game'})
        self.assertEqual(updated['stats'],{'total':128,'unresolved':2,'resolved_by_mapping':125,'mappings':1,'revision':1})
        searched=client.get(prefix+'/history',params={**query,'search':'없는 검색'}).json()
        self.assertEqual(searched['notes'],[])
        self.assertEqual(searched['stats'],updated['stats'])
        service.mappings.delete(saved['mappings'][0]['id'],1)
        restored=client.get(prefix+'/history',params=query).json()
        self.assertEqual(restored['stats']['unresolved'],127)
        self.assertEqual(restored['stats']['mappings'],0)
        self.assertEqual(self.store.get('row-000'),before)

    async def test_review_removes_corrected_commands_without_game_and_preserves_partial_errors(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        client = TestClient(app); prefix = '/api/live-coach/local-speech/mappings'
        fixtures = [
            ('legacy', '피트 타이어 교체취.', None),
            ('offline-correct', '피트 타이어 교체.', None),
            ('complete-cancel', '피트 타이어 교체체 취소.', None),
            ('known', '히트 타이어 교체취.', 'iracing'),
            ('partial', '피트 타이이이어 교체취.', 'iracing'),
            ('incomplete', '타이어 교체취.', None),
            ('other-game', '피트 타이어 교체취.', 'lmu'),
            ('correct', '베스트랩 알려줘.', 'iracing'),
            ('best-typo', '스트랩 알려줘.', 'iracing'),
        ]
        for ident, text, game in fixtures:
            context = {'local_question': {'test': ident == 'known'}}
            if game is not None: context['game'] = game
            self.store.save(text, context, 'LOCAL_VOICE', ident)
        before = {ident: self.store.get(ident) for ident, _, _ in fixtures}
        query = {'all_records': True, 'unresolved': True}
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            for revision, (source, replacement, example) in enumerate([
                ('교체취', '교체 취소', '피트 타이어 교체취.'),
                ('스트랩', '베스트랩', '스트랩 알려줘.'),
                ('교체체취', '교체해줘', '피트 타이어 교체체취.'),
            ]):
                saved = client.post(prefix, json=dict(source=source, replacement=replacement,
                    example=example, game='both', example_game='iracing', revision=revision))
                self.assertEqual(saved.status_code, 200, saved.text)
            updated = client.get(prefix+'/history', params=query).json()
            self.assertEqual({row['id'] for row in updated['notes']}, {'partial', 'incomplete'})
            self.assertEqual(updated['stats']['unresolved'], 2)
            self.assertEqual(updated['stats']['resolved_by_mapping'], 4)
            partial = next(row for row in updated['notes'] if row['id'] == 'partial')['current_recognition']
            self.assertEqual(partial['mapping_preview_text'], '피트 타이이이어 교체 취소.')
            all_rows = client.get(prefix+'/history', params={'all_records': True}).json()['notes']
            self.assertEqual(len(all_rows), len(fixtures))
            legacy = next(row for row in all_rows if row['id'] == 'legacy')
            self.assertEqual(legacy['current_recognition']['topic_name'], '타이어 교체 취소')
            self.assertIsNone(legacy['context']['game'])
            execute.assert_not_called(); send.assert_not_called()
        for ident, original in before.items(): self.assertEqual(self.store.get(ident), original)


    async def test_explicit_cancel_mapping_previews_saves_and_applies_before_invalid_raw_command(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        service._runtime = self.runtime
        self.context.update(game='iracing'); self.live.game='iracing'
        self.context['snapshot'].update(on_track=True, is_replay=False)
        raw = '히트 타이어 교체취.'
        client = TestClient(app); prefix='/api/live-coach/local-speech'
        body = dict(source='교체취', replacement='교체 취소', game='both', example=raw, example_game='iracing')
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            preview = client.post(prefix+'/mappings/preview', json=body)
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(preview.json()['command']['id'], 'clear_tires')
            self.assertEqual(preview.json()['topic_name'], '타이어 교체 취소')
            saved = client.post(prefix+'/mappings', json={**body, 'revision':0})
            self.assertEqual(saved.status_code, 200, saved.text)
            ident = saved.json()['mappings'][0]['id']
            self.runtime.recognize = Mock(return_value={'text':raw, 'reason':'recognized'})
            tested = client.post(prefix+'/test',json={'owner':'test-owner','model':'base','game':'iracing','audio_base64':'fixture'})
            self.assertEqual(tested.json()['command']['id'], 'clear_tires')
            self.assertEqual(tested.json()['corrections'][0]['kind'], 'personal')
            self.assertIn('전송 안 함', tested.json()['topic_name'])
            execute.assert_not_called(); send.assert_not_called()
            disabled = await service.ask(self.payload(text=raw, speak=False))
            self.assertEqual(disabled['command_result']['result'], 'command_disabled')
            execute.assert_not_called()
            def check_receipt(command, *args):
                detail = self.store.get('mapped-command')['context']['local_question']
                self.assertEqual(detail['result'], 'command_pending')
                self.assertEqual(detail['personal_mapping']['ids'], [ident])
                self.assertEqual(command['calls'], [(7, 0)])
                return {'result':'command_applied', 'sent':[[7,0]], 'message':'타이어 교체 취소'}
            execute.side_effect = check_receipt
            payload = fixtures.LocalQuestion(owner='test-owner', capture_id='mapped-command', text=raw,
                                            allow_pit_commands=True, speak=False)
            answer = await service.ask(payload)
            self.assertEqual(answer['note']['text'], raw)
            self.assertIn('교체 취소', answer['note']['context']['local_question']['normalized_text'])
            self.assertTrue((await service.ask(payload))['reused'])
            execute.assert_called_once(); send.assert_not_called()
            client.post(prefix+f'/mappings/{ident}/delete',json={'revision':1})
            deleted = await service.ask(fixtures.LocalQuestion(owner='test-owner', capture_id='after-delete', text=raw,
                                                              allow_pit_commands=False, speak=False))
            self.assertEqual(deleted['command_result']['result'], 'command_disabled')
            self.assertEqual(deleted['note']['context']['local_question']['builtin_mapping']['status'], 'applied')
            execute.assert_called_once()

    async def test_numeric_unit_negation_and_short_cancel_mappings_preview_save_and_next_question(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        service._runtime = self.runtime
        self.context.update(game='iracing'); self.live.game='iracing'
        client = TestClient(app); prefix = '/api/live-coach/local-speech/mappings'
        cases = [
            ('시5', '십오', '피트 연료 시5 리터 주유.', 'fuel_set'),
            ('취소소', '취소', '피트 급유 취소소.', 'clear_fuel'),
            ('미터', '리터', '피트 급유 20미터.', 'fuel_set'),
            ('하지마', '취소', '피트 빠른 수리 하지마.', 'clear_repair'),
        ]
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            for revision, (source, replacement, text, command_id) in enumerate(cases):
                body = dict(source=source, replacement=replacement, example=text,
                            example_game='iracing', game='both')
                preview = client.post(prefix+'/preview', json=body)
                self.assertEqual(preview.status_code, 200, preview.text)
                self.assertEqual(preview.json()['command']['id'], command_id)
                saved = client.post(prefix, json={**body, 'revision':revision})
                self.assertEqual(saved.status_code, 200, saved.text)
                payload = fixtures.LocalQuestion(owner='test-owner', capture_id=f'explicit-{revision}',
                                                text=text, speak=False, allow_pit_commands=False)
                response = await service.ask(payload)
                self.assertEqual(response['command_result']['result'], 'command_disabled')
                detail = response['note']['context']['local_question']
                self.assertEqual(detail['command']['id'], command_id)
                self.assertEqual(detail['personal_mapping']['status'], 'applied')
                self.assertEqual(response['note']['text'], text)
            execute.assert_not_called(); send.assert_not_called()

    async def test_history_separates_test_records_from_normal_and_unanswered_pages(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        register(router, self.coach, self.buttons); app.include_router(router)
        client = TestClient(app); url='/api/live-coach/local-speech/mappings/history'
        for ident, detail, reply in [
            ('normal', {'test':False}, ''), ('legacy', {}, ''), ('answered', {}, '뒤차 2초'),
            ('test-question', {'test':True, 'topic_name':'뒤차 간격'}, ''),
            ('test-command', {'test':True, 'topic_name':'타이어 교체 취소', 'command':{'id':'clear_tires'}}, ''),
        ]:
            self.store.save(ident, {'game':'iracing', 'local_question':detail}, 'LOCAL_VOICE', ident)
            if reply: self.store.update(ident, reply=reply)
        self.assertEqual({n['id'] for n in client.get(url).json()['notes']}, {'normal','legacy','answered'})
        self.assertEqual({n['id'] for n in client.get(url,params={'unanswered':True}).json()['notes']}, {'normal','legacy'})
        tests = client.get(url,params={'tests':True}).json()['notes']
        self.assertEqual({n['id'] for n in tests}, {'test-question','test-command'})
        command = next(n for n in tests if n['id']=='test-command')
        self.assertTrue(command['context']['local_question']['is_command'])
        self.assertEqual(command['context']['local_question']['topic_name'], '타이어 교체 취소')
        self.assertEqual(client.get(url,params={'tests':True,'unanswered':True}).json()['notes'], [])
        self.assertEqual(self.store.get('test-question')['reply'], '')

    def saved(self):
        return self.service.mappings.save(source='궈차랑', replacement='뒷차랑', game='both',
            example='궈차랑 거리', example_game='lmu', revision=0)

    async def test_next_audio_uses_mapping_and_keeps_original_note(self):
        self.saved()
        self.runtime.recognize = Mock(return_value={'text':'궈차랑 거리.', 'reason':'recognized'})
        with patch('pit_voice_commands.execute') as execute:
            response = await self.service.ask(self.payload(audio_base64='synthetic-api-input', speak=False))
        self.runtime.recognize.assert_called_once()
        execute.assert_not_called()
        note = response['note']
        self.assertEqual(note['text'], '궈차랑 거리.')
        detail = note['context']['local_question']
        self.assertEqual(detail['topic'], 'behind')
        self.assertEqual(detail['personal_mapping']['revision'], 1)
        self.assertEqual(detail['corrections'][0]['kind'], 'personal')
        self.assertFalse(detail['audio_saved'])
        from speech_diagnostics import batch
        exported = batch(self.store, {'given_at':detail['log_consent_at']}, {}, note['created_at']+61, 'test')
        with zipfile.ZipFile(io.BytesIO(exported['data'])) as archive:
            row = json.loads(archive.read('local-speech.jsonl'))
            self.assertNotIn('speech-mappings.sqlite3', archive.namelist())
        self.assertEqual(row['text'], note['text'])
        self.assertEqual(row['recognition']['personal_mapping'], detail['personal_mapping'])
        self.assertNotIn('mappings', row['recognition'])

    async def test_edit_applies_without_restarting_service_and_delete_restores_builtin(self):
        row = self.saved()['mappings'][0]
        result = await self.service.classify_audio(self.payload(), '궈차랑 거리', 'lmu', {})
        self.assertEqual(result['topic'], 'behind')
        self.service.mappings.delete(row['id'], 1)
        result = await self.service.classify_audio(self.payload(), '궈차랑 거리', 'lmu', {})
        self.assertIsNone(result['topic'])
        self.assertNotIn('personal_mapping', result)

    async def test_no_speech_or_uncertainty_cannot_apply_a_mapping(self):
        self.saved()
        for reason in ('no_speech', 'uncertain_audio'):
            result = await self.service.classify_audio(self.payload(), '궈차랑 거리', 'lmu', {'reason':reason})
            self.assertIsNone(result['topic'])
            self.assertEqual(result['corrections'], [])

    async def test_rejected_mapping_cannot_be_reinterpreted_as_a_dialogue_question(self):
        self.saved()
        response = await self.service.ask(self.payload(text='아니 궈차랑 앞차 거리', speak=False))
        detail = response['note']['context']['local_question']
        self.assertIsNone(detail['topic'])
        self.assertEqual(detail['personal_mapping']['status'], 'withheld')

    async def test_followup_prefix_keeps_original_and_personal_correction_evidence(self):
        self.saved()
        response = await self.service.ask(self.payload(text='그럼 궈차랑 거리', speak=False))
        note = response['note']
        detail = note['context']['local_question']
        self.assertEqual(note['text'], '그럼 궈차랑 거리')
        self.assertEqual(detail['topic'], 'behind')
        self.assertEqual(detail['personal_mapping']['status'], 'applied')
        self.assertEqual(detail['normalized_text'], '그럼 뒤차랑 거리')
        self.assertEqual(detail['corrections'][0]['kind'], 'personal')
        self.assertEqual(detail['dialogue']['action'], 'explicit_followup')

    async def test_read_error_does_not_guess_the_subject(self):
        self.service.mappings.path.write_bytes(b'not a database')
        result = await self.service.classify_audio(self.payload(), '궈차랑 연료 얼마야', 'lmu', {})
        self.assertIsNone(result['topic'])
        self.assertIn('읽지 못했습니다', result['personal_mapping_note'])

    async def test_http_crud_preview_and_test_route_use_one_store_without_starting_mic(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        service = register(router, self.coach, self.buttons); app.include_router(router)
        service._runtime = self.runtime
        client = TestClient(app); prefix='/api/live-coach/local-speech'
        body = dict(source='궈차랑', replacement='뒷차랑', game='both', example='궈차랑 거리', example_game='lmu')
        with patch('local_speech.LocalSpeechRuntime') as runtime_factory, patch('pit_voice_commands.execute') as execute:
            self.assertEqual(client.get(prefix+'/mappings').json(), {'revision':0,'mappings':[]})
            preview = client.post(prefix+'/mappings/preview',json=body)
            self.assertEqual(preview.status_code,200)
            self.assertEqual(preview.json()['personal_mapping']['status'],'applied')
            self.assertFalse(service.mappings.path.exists())
            saved = client.post(prefix+'/mappings',json={**body,'revision':0}).json()
            self.assertEqual(saved['revision'],1)
            self.assertEqual(client.post(prefix+'/mappings',json={**body,'revision':0}).status_code,422)
            self.runtime.recognize = Mock(return_value={'text':'궈차랑 거리','reason':'recognized'})
            result = client.post(prefix+'/test',json={'owner':'test-owner','model':'base','game':'lmu','audio_base64':'fixture'})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()['topic'],'behind')
            self.assertEqual(result.json()['personal_mapping']['status'],'applied')
            self.assertEqual(self.store.list()[0]['text'],'궈차랑 거리')
            ident = saved['mappings'][0]['id']
            deleted = client.post(prefix+f'/mappings/{ident}/delete',json={'revision':1}).json()
            self.assertEqual(deleted['mappings'],[])
            runtime_factory.assert_not_called(); execute.assert_not_called()

    async def test_history_reads_all_pages_and_searches_original_answers_without_touching_notes(self):
        app = FastAPI(); router = APIRouter(prefix='/api/live-coach')
        register(router, self.coach, self.buttons); app.include_router(router)
        client = TestClient(app); url='/api/live-coach/local-speech/mappings/history'
        for i in range(215):
            self.store.save('사랑 거리.' if i==0 else f'인식 문장 {i}',
                {'game':'lmu', 'private_key':'excluded', 'recent':[{'private':'telemetry'}],
                 'local_question':{'test':False,'topic_name':'뒤차 간격','result':'text_only'}},
                'LOCAL_VOICE', f'local-{i:03}')
        self.store.update('local-000', reply='앞차와 2초 차.')
        self.store.save('cloud private', {'local_question':{}}, 'VOICE', 'cloud')
        with self.store.connect() as db:
            db.execute('UPDATE voice_notes SET created_at=100')
        with patch('local_speech.LocalSpeechRuntime') as runtime_factory:
            first = client.get(url).json()
            self.assertEqual(len(first['notes']), 50)
            self.store.save('new after first page', {'local_question':{}}, 'LOCAL_VOICE', 'new')
            notes = first['notes']; cursor=first['next_cursor']
            while cursor:
                page = client.get(url,params={'before_at':cursor['at'],'before_id':cursor['id']}).json()
                notes += page['notes']; cursor=page['next_cursor']
            self.assertEqual(len(notes), 215)
            self.assertEqual(len({r['id'] for r in notes}), 215)
            self.assertTrue(all(set(r['context'])=={'game','local_question'} for r in notes))
            found = client.get(url,params={'search':'앞차와'}).json()['notes']
            self.assertEqual([r['id'] for r in found], ['local-000'])
            self.assertEqual(found[0]['text'], '사랑 거리.')
            self.assertEqual(client.get(url,params={'search':'앞차와','unanswered':True}).json()['notes'], [])
            self.assertEqual(client.get(url,params={'before_at':'nan'}).status_code,422)
            runtime_factory.assert_not_called()
        self.assertEqual(self.store.get('local-000')['reply'],'앞차와 2초 차.')


if __name__ == '__main__':
    unittest.main()
