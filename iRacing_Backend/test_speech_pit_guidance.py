"""Recorded incomplete pit phrases must explain what is missing without acting."""
import io
import json
import time
import unittest
import zipfile
from unittest.mock import patch

from local_question_intents import classify, VERSION
from local_speech import LocalQuestion
from local_speech_enhancement import select
import pit_voice_commands as pit
import test_local_speech as fixtures


NEW_FRAGMENTS = (
    ('피트 타이어의 재취.', 'tire_action', '교체인지 취소인지'),
    ('피트 취소.', 'pit_cancel_target', '취소할 작업'),
    ('피트 연료 시5 리터 주유.', 'fuel_quantity', '급유 수량'),
    ('피트 급유 취소소.', 'fuel_action', '급유 설정인지 취소인지'),
)
HISTORICAL_FRAGMENTS = (
    ('급유의 15리터.', 'pit_trigger', '시작어'),
    ('피트 급유 시보리터.', 'fuel_quantity', '급유 수량'),
    ('피트 급  시보리터.', 'fuel_quantity', '급유 수량'),
    ('피트 연료 시보리터.', 'fuel_quantity', '급유 수량'),
    ('키트 슬리 타이어 교체.', 'tire_kind', '타이어 종류'),
    ('히트 레이 타이어로 교체!', 'tire_kind', '타이어 종류'),
    ('키트 슬립 타이이어로 교체.', 'tire_kind', '타이어 종류'),
    ('피트 타이어선 재교체.', 'tire_target', '대상 타이어'),
)
FRAGMENTS = NEW_FRAGMENTS + HISTORICAL_FRAGMENTS


class PitFragmentGuidanceTests(unittest.TestCase):
    def test_recorded_fragments_keep_raw_words_and_request_a_complete_command(self):
        for game in ('iracing', 'lmu'):
            for raw, kind, phrase in FRAGMENTS:
                with self.subTest(game=game, raw=raw):
                    result = classify(raw, game)
                    self.assertIsNone(result['topic'])
                    self.assertEqual(result['reason'], 'unsupported')
                    self.assertEqual(result.get('input_guidance'), {'kind':kind, 'version':1})
                    self.assertIn(phrase, result['correction_note'])
                    self.assertIn('전체', result['correction_note'])
                    self.assertEqual(result['normalized_text'], raw)
                    self.assertEqual(result['corrections'], [])
                    self.assertEqual(result['correction_status'], 'none')
                    self.assertIsNone(pit.parse(raw))
                    self.assertIsNone(select(raw, '피트 급유 15리터', game))
                    self.assertIsNone(select(raw, '피트 전체 취소', game))

    def test_guidance_does_not_expand_into_other_subjects_times_numbers_or_negation(self):
        for raw, _, _ in FRAGMENTS:
            base = raw.rstrip('.')
            for boundary in ('앞차 ' + base, '뒤차 ' + base, '어제 ' + base,
                             base + ' 하지 마', base + ' 그리고 연료',
                             base + ' 말고 순위', base + ' 15리터 설정'):
                with self.subTest(boundary=boundary):
                    self.assertFalse(classify(boundary).get('input_guidance'))
                    self.assertIsNone(classify(boundary)['topic'])
                    self.assertFalse((pit.parse(boundary) or {}).get('calls'))

    def test_quantity_guidance_never_suggests_an_inferred_fuel_amount(self):
        result = classify('피트 연료 시5 리터 주유.')
        self.assertIn('원하는 수량', result['correction_note'])
        self.assertNotIn('15', result['correction_note'])
        self.assertNotIn('5리터', result['correction_note'])
        self.assertNotIn('15', result['normalized_text'])

    def test_existing_clipped_action_protection_and_explicit_commands_are_unchanged(self):
        for raw in ('피트 타이어 교체취.', '피트 타이어 교체체취.'):
            command = pit.parse(raw)
            self.assertEqual(command['id'], 'invalid')
            self.assertTrue(command['ambiguous_action'])
            self.assertFalse(command.get('calls'))
        for raw, command_id, calls in (
            ('피트 타이어 교체 취소', 'clear_tires', [(7,0)]),
            ('피트 급유 취소', 'clear_fuel', [(11,0)]),
            ('피트 전체 취소', 'clear', [(0,0)]),
            ('피트 연료 5리터 주유', 'fuel_set', [(2,5)]),
            ('피트 연료 15리터 주유', 'fuel_set', [(2,15)]),
        ):
            command = pit.parse(raw)
            self.assertEqual(command['id'], command_id)
            self.assertEqual(command['calls'], calls)
            self.assertFalse(classify(raw).get('input_guidance'))


class PitFragmentServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def test_guidance_is_saved_and_exported_without_dispatch_or_synthesized_audio(self):
        from speech_diagnostics import batch
        # The user's confirmed spellings now have defaults. The remaining
        # incomplete commands must still request their missing information.
        unconfirmed = tuple(item for item in FRAGMENTS if item[0] in (
            '피트 타이어의 재취.', '피트 취소.', '급유의 15리터.',
            '피트 급  시보리터.', '피트 타이어선 재교체.'))
        self.context.update(game='iracing')
        self.live.game = 'iracing'
        self.context['snapshot'].update(on_track=True, is_replay=False, pit_sv_flags=0, pit_sv_fuel=0)
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index, (raw, kind, phrase) in enumerate(unconfirmed):
                self.runtime.recognize = lambda *args, raw=raw: {'text':raw, 'asr_ms':90}
                capture = f'pit-fragment-{index}'
                payload = LocalQuestion(owner='test-owner', capture_id=capture,
                                        audio_base64=fixtures.wav(), allow_pit_commands=True)
                response = await self.service.ask(payload)
                note = self.store.get(capture)
                detail = note['context']['local_question']
                self.assertEqual(note['text'], raw)
                self.assertEqual(detail['normalized_text'], raw)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['input_guidance'], {'kind':kind, 'version':1})
                self.assertEqual(detail['result'], 'unsupported')
                self.assertIn(phrase, response['warning'])
                self.assertIn('전체', response['warning'])
                self.assertIsNone(response['dialogue'])
                self.assertTrue(response['audio_parts'])
                self.assertEqual(note['reply'], response['spoken_text'])
                self.assertNotIn('리터', response['spoken_text'])
                self.assertTrue((await self.service.ask(payload))['reused'])
            execute.assert_not_called()
            send.assert_not_called()
        exported = batch(self.store, {'given_at':1000}, {}, time.time()+100, '2.6.5')
        with zipfile.ZipFile(io.BytesIO(exported['data'])) as archive:
            rows = [json.loads(line) for line in archive.read('local-speech.jsonl').decode('utf-8').splitlines()]
        self.assertEqual(len(rows), len(unconfirmed))
        for row, (raw, kind, _) in zip(rows, unconfirmed):
            self.assertEqual(row['text'], raw)
            self.assertEqual(row['recognition']['input_guidance'], {'kind':kind, 'version':1})
            self.assertEqual(row['recognition']['normalized_text'], raw)
            self.assertEqual(row['recognition']['classifier_version'], VERSION)
            self.assertFalse(row['command']['calls'])
        self.assertNotIn('test-owner', json.dumps(rows))

    async def test_fragment_clears_old_confirmation_and_cannot_be_confirmed_by_yes(self):
        parent = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='before-fragment',
                                                     text='차 간격 알려줘'))
        self.assertIsNotNone(parent['dialogue'])
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='fragment-followup',
                text='피트 취소.', dialogue_id=parent['dialogue']['id'], allow_pit_commands=True))
            self.assertIsNone(self.service.dialogue.state)
            self.assertIsNone(response['dialogue'])
            detail = response['note']['context']['local_question']
            self.assertEqual(detail['input_guidance']['kind'], 'pit_cancel_target')
            self.assertIsNone(detail['topic'])
            response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='fragment-yes',
                text='응', dialogue_id=parent['dialogue']['id'], allow_pit_commands=True))
            self.assertIsNone(response['note']['context']['local_question']['topic'])
            execute.assert_not_called()
            send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
