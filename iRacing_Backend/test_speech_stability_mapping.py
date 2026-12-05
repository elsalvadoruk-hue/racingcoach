"""Recorded whole-clause corrections and explicit fuel synonyms; no live SDK."""
import unittest
from unittest.mock import patch

from local_question_intents import classify, VERSION
from local_speech import LocalQuestion
from local_speech_enhancement import select
import pit_voice_commands as pit
import test_local_speech as fixtures


QUESTIONS = (
    ('의료로 몇 바퀴 돌 수 있어.', '연료로 몇 바퀴 돌 수 있어.', 'fuel_range'),
    ('남은 열려 얼마지?', '남은 연료 얼마지?', 'fuel'),
    ('남은 열여 얼마지?', '남은 연료 얼마지?', 'fuel'),
)
COMMANDS = (
    ('피트 15리터 주유.', 'fuel_set', [(2, 15)]),
    ('키트 주유취소.', 'clear_fuel', [(11, 0)]),
)
FRAGMENTS = ('타이어 교체취', '15리터 주유', '피트', '피트15리터주유치소', '피트급유취소소')
BOUNDARIES = (
    '15리터 주유', '피트', '피트 1 5리터 주유', '피트 1,5리터 주유',
    '피트 15리터 주유하지 마', '피트 15리터 주유 그리고 타이어 교체',
    '피트 15리터 주유하면', '피트 15리터 주유할까', '피트 주유 취소하지 마',
    '피트 15미터 주유', '피트 15 주유', '피트 시보리터 주유',
    '피트15리터주유치소', '피트급유취소소', '피트 주유취소소', '피트 주유 취',
    '피트 주유 15리터 취소', '피트 15리터 주유 취소', '피트 주유 취소?',
    '피트 타이어 교체취', '타이어 교체취', '피트 타이어 주유 취소',
)


class StabilityMappingTests(unittest.TestCase):
    def test_recorded_questions_preserve_correction_evidence(self):
        for game in ('iracing', 'lmu'):
            for raw, canonical, topic in QUESTIONS:
                with self.subTest(raw=raw, game=game):
                    result = classify(raw, game)
                    self.assertEqual(result['topic'], topic)
                    self.assertEqual(result['normalized_text'], canonical)
                    self.assertEqual(result['correction_status'], 'corrected')
                    self.assertTrue(result['corrections'][0]['reason'])
                    self.assertIsNone(pit.parse(raw))

    def test_recorded_question_guards_do_not_erase_subject_time_numbers_or_commands(self):
        for phrase, _, _ in QUESTIONS:
            base = phrase.rstrip('.?')
            for raw in ('앞차 ' + base, '뒤차 ' + base, '어제 ' + base, base + ' 말하지 마',
                        base + ' 그리고 순위', base + ' 15리터 설정', '피트 ' + base, base + ' 취소'):
                with self.subTest(raw=raw):
                    self.assertIsNone(classify(raw)['topic'])
                    self.assertNotEqual(classify(raw)['correction_status'], 'corrected')
                    self.assertFalse((pit.parse(raw) or {}).get('calls'))
        self.assertIsNone(classify('몇 바퀴 돌 수 있어')['topic'])
        self.assertIsNone(classify('의료 보험 얼마지')['topic'])

    def test_explicit_fuel_synonym_keeps_exact_command_amount_and_cancel(self):
        for raw, command_id, calls in COMMANDS:
            with self.subTest(raw=raw):
                command = pit.parse(raw)
                self.assertIsNotNone(command)
                self.assertEqual(command['id'], command_id)
                self.assertEqual(command['calls'], calls)
                receipt = pit.recognition_fields(command, raw)
                self.assertEqual(receipt['correction_status'], 'normalized')
                self.assertEqual(receipt['corrections'][0]['kind'], 'synonym')
                self.assertIn('급유', receipt['normalized_text'])
        for value in (1, 15, 50, 150):
            for raw in (f'피트 {value}리터 주유', f'피트 주유 {value}리터', f'피트 {value}리터 주 유'):
                self.assertEqual(pit.parse(raw)['calls'], [(2, value)])
        for raw in ('피트 0리터 주유', '피트 151리터 주유', '피트 1.5리터 주유'):
            self.assertEqual(pit.parse(raw)['id'], 'invalid')

    def test_incomplete_or_compound_commands_never_gain_sdk_calls(self):
        for raw in BOUNDARIES:
            with self.subTest(raw=raw):
                self.assertFalse((pit.parse(raw) or {}).get('calls'))
                self.assertIsNone(select(raw, '피트 급유 15리터', 'iracing'))

    def test_recorded_fragments_have_concrete_whole_command_guidance(self):
        for raw in FRAGMENTS:
            with self.subTest(raw=raw):
                result = classify(raw)
                self.assertIsNone(result['topic'])
                self.assertIn('전체', result['correction_note'])
                self.assertIn('input_guidance', result)
                self.assertFalse((pit.parse(raw) or {}).get('calls'))


class StabilityMappingServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def test_corrected_questions_save_raw_answer_and_versions_without_command_dispatch(self):
        self.context['snapshot']['fuel_l'] = 17
        self.context['pit_wall']['fuel_laps'] = 8.2
        for index, (raw, canonical, topic) in enumerate(QUESTIONS):
            with self.subTest(raw=raw), patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
                self.runtime.recognize = lambda *args, raw=raw: {'text': raw, 'asr_ms': 90}
                capture = f'stability-question-{index}'
                response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=capture,
                                                                audio_base64=fixtures.wav()))
                saved = self.store.get(capture)
                detail = saved['context']['local_question']
                self.assertEqual(saved['text'], raw)
                self.assertEqual(detail['normalized_text'], canonical)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(saved['reply'], response['spoken_text'])
                self.assertIn('8' if topic == 'fuel_range' else '17', response['spoken_text'])
                self.assertTrue(response['audio_parts'])
                execute.assert_not_called()
                send.assert_not_called()

    async def test_new_commands_remain_disabled_and_ambiguous_actions_never_dispatch(self):
        self.context.update(game='iracing')
        self.live.game = 'iracing'
        self.context['snapshot'].update(on_track=True, is_replay=False, pit_sv_flags=0, pit_sv_fuel=0)
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index, (raw, _, _) in enumerate(COMMANDS):
                response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=f'disabled-new-{index}', text=raw))
                self.assertEqual(response['command_result']['result'], 'command_disabled')
                detail = self.store.get(f'disabled-new-{index}')['context']['local_question']
                self.assertEqual(detail['command_parser_version'], pit.VERSION)
                self.assertEqual(detail['correction_status'], 'normalized')
            for index, raw in enumerate(BOUNDARIES):
                promoted = raw in ('피트 시보리터 주유','피트급유취소소','피트 주유취소소','피트 타이어 교체취')
                response = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=f'blocked-new-{index}', text=raw,
                                                     allow_pit_commands=not promoted))
                if promoted:
                    self.assertEqual(response['command_result']['result'],'command_disabled')
                    self.assertEqual(response['note']['context']['local_question']['builtin_mapping']['status'],'applied')
            execute.assert_not_called()
            send.assert_not_called()

    async def test_explicit_commands_reach_only_mock_dispatch_with_receipt_and_duplicate_protection(self):
        self.context.update(game='iracing')
        self.live.game = 'iracing'
        self.context['snapshot'].update(on_track=True, is_replay=False, pit_sv_flags=0, pit_sv_fuel=0)
        for index, (raw, command_id, calls) in enumerate(COMMANDS):
            capture = f'explicit-new-{index}'
            payload = LocalQuestion(owner='test-owner', capture_id=capture, text=raw, allow_pit_commands=True)
            def dispatch(command, *args):
                detail = self.store.get(capture)['context']['local_question']
                self.assertEqual(detail['result'], 'command_pending')
                self.assertEqual(command['id'], command_id)
                self.assertEqual(command['calls'], calls)
                return {'result': 'command_unconfirmed', 'sent': [], 'message': '검증용 무전송'}
            with self.subTest(raw=raw), patch.object(pit, 'execute', side_effect=dispatch) as execute, patch.object(pit, 'send_sdk') as send:
                response = await self.service.ask(payload)
                detail = self.store.get(capture)['context']['local_question']
                self.assertEqual(response['note']['text'], raw)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['command_parser_version'], pit.VERSION)
                self.assertEqual(detail['correction_status'], 'normalized')
                self.assertEqual(detail['sent'], [])
                self.assertTrue((await self.service.ask(payload))['reused'])
                execute.assert_called_once()
                send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
