"""Question feedback uses prepared clips and never dispatches a guessed command."""
import base64
import io
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import test_local_speech as fixtures
from local_speech import LocalQuestion
from radio_audio import RadioAudioCache


class AnswerFeedbackTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def ask(self, text, key, **kwargs):
        return await self.service.ask(LocalQuestion(owner='test-owner', capture_id=key, text=text, **kwargs))

    async def test_unsupported_and_ambiguous_get_audible_feedback_without_claiming_measurement(self):
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            for i, text in enumerate(('스트라압 알려줘.', '앞차 뒤차 간격', '연료 7 리터로 설정이 죠.')):
                result = await self.ask(text, f'feedback-{i}', allow_pit_commands=True)
                detail = result['note']['context']['local_question']
                self.assertIn(detail['result'], ('unsupported', 'ambiguous'))
                self.assertEqual(result['spoken_text'], '원하는 정보를 다시 말씀해 주세요.')
                self.assertTrue(result['audio_parts'])
                self.assertEqual(result['note']['text'], text)
                self.assertEqual(result['note']['reply_source'], 'LOCAL')
                self.assertIsNone(result['dialogue'])
            execute.assert_not_called()
            send.assert_not_called()

    async def test_silence_opt_out_and_disabled_speech_do_not_read_prompt_audio(self):
        with patch.object(self.buttons, 'read_clip') as read:
            for i, text in enumerate(('.', '알려주지 마', '앞차 뒤차 간격 말하지 마세요',
                                      '연료 알려 주지 말아 주세요', '연료 듣고 싶지 않아', '그만 알려줘')):
                result = await self.ask(text, f'quiet-{i}')
                self.assertFalse(result['audio_parts'])
                self.assertFalse(result['spoken_text'])
            result = await self.ask('스트라압 알려줘.', 'text-feedback', speak=False)
            self.assertFalse(result['audio_parts'])
            self.assertFalse(result['spoken_text'])
            read.assert_not_called()

    async def test_no_speech_and_uncertain_asr_never_trigger_generic_feedback(self):
        for reason in ('no_speech', 'uncertain_audio'):
            self.runtime.recognize = lambda *a, reason=reason: {'text':'스트랩 알려줘.', 'reason':reason}
            with patch.object(self.buttons, 'read_clip') as read:
                response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=reason, audio_base64=fixtures.wav()))
            read.assert_not_called()
            self.assertFalse(response['audio_parts'])

    async def test_private_pack_missing_prompt_never_changes_voice(self):
        self.coach.custom_packs = SimpleNamespace(selections={'strategy':'private'}, is_builtin=lambda key:False, has=lambda *a:False)
        with patch.object(self.buttons, 'read_clip') as read:
            result = await self.ask('차 간격 알려줘', 'private')
        read.assert_not_called()
        self.assertFalse(result['audio_parts'])
        self.assertFalse(result['spoken_text'])
        self.assertIn('질문 확인 안내', result['note']['context']['local_question']['missing_audio'])

    async def test_session_change_during_prompt_read_discards_audio(self):
        def read(*args):
            self.context['snapshot']['run_id'] = 'another-run'
            return 'prepared'
        self.buttons.read_clip = read
        result = await self.ask('스트랩 알려줘.', 'changed')
        self.assertFalse(result['audio_parts'])
        self.assertEqual(result['note']['context']['local_question']['result'], 'stale')

    async def test_real_prepared_prompt_bytes_and_export_without_synthesis(self):
        synth = Mock()
        # Existing fixture file is optional on other machines; all behavior
        # tests above use temporary stores and never touch the user's database.
        root = Path(__file__).resolve().parents[1]
        cache = RadioAudioCache(synth, root/'data/radio_audio')
        prompt = '원하는 정보를 다시 말씀해 주세요.'
        path = cache.path('strategy', prompt)
        if not path.is_file():
            self.skipTest('Prepared local recording is not installed.')
        self.buttons.read_clip = lambda item, role, text: cache.read_prepared(role, text)
        result = await self.ask('스트라압 알려줘.', 'real-prepared')
        self.assertEqual(base64.b64decode(result['audio_parts'][0]), path.read_bytes())
        self.assertEqual(result['spoken_text'], prompt)
        from speech_diagnostics import batch
        export = batch(self.store, {'given_at':1000}, {}, time.time()+100, '2.6.5')
        with zipfile.ZipFile(io.BytesIO(export['data'])) as archive:
            row = json.loads(archive.read('local-speech.jsonl').decode())
        self.assertEqual(row['text'], '스트라압 알려줘.')
        self.assertEqual(row['recognition']['spoken_text'], prompt)
        self.assertIn(row['recognition']['result'], ('unsupported', 'ambiguous'))
        synth.synthesize.assert_not_called()

    async def test_approved_unavailable_clip_preserves_the_missing_reason_and_local_source(self):
        self.context['snapshot']['position_confirmed'] = None
        self.context['pit_wall'].update(class_position=None, position_source='UNCONFIRMED',
            position_status={'class_position':None,'reason_code':'SCORING_PROGRESS_DISAGREEMENT'})
        response = await self.ask('현재 순위', 'position-unavailable')
        detail = response['note']['context']['local_question']
        self.assertEqual(detail['result'], 'data_unavailable')
        self.assertEqual(detail['missing_reasons'][0]['code'], 'position_reconciling')
        self.assertEqual(response['spoken_text'], '아직 데이터가 부족함.')
        self.assertEqual(response['note']['reply_source'], 'LOCAL')
        self.assertNotIn('playback_check', detail)

    async def test_unavailable_cache_never_synthesizes_or_marks_missing_private_clip_ready(self):
        from local_question_audio import UNAVAILABLE
        synth = Mock()
        cache = RadioAudioCache(synth, self.folder.name)
        with self.assertRaises(FileNotFoundError):
            cache.phrase(*UNAVAILABLE)
        path = cache.path(*UNAVAILABLE)
        path.write_bytes(b'test-prepared-audio' * 20)
        self.assertTrue(cache.cached(*UNAVAILABLE))
        cache.custom_packs = SimpleNamespace(selections={'coach':'private'},
            is_builtin=lambda key:False, has=lambda *a:False)
        self.assertFalse(cache.cached(*UNAVAILABLE))
        with self.assertRaises(FileNotFoundError):
            cache.phrase(*UNAVAILABLE)
        synth.synthesize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
