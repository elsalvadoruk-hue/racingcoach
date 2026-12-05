"""Saved adjacent repetitions and bounded gap-target repair, never ASR truth."""
import unittest
from unittest.mock import patch

from local_question_intents import classify, VERSION
import pit_voice_commands as pit
import test_local_speech as fixtures
from local_speech import LocalQuestion


class ReleaseTargetTests(unittest.TestCase):
    def test_with_particle_keeps_one_current_gap_target(self):
        for raw, expected in (('앞차하고 간격', 'ahead'), ('뒤차하고 거리', 'behind'),
                              ('이차하고 시간차', 'behind'), ('기차하고 간격 알려줘', 'behind')):
            self.assertEqual(classify(raw)['topic'], expected)
        for raw in ('앞차하고 뒤차 간격', '뒤차하고 앞차 간격', '이차하고 앞차 간격',
                    '기차하고 뒤차 간격', '앞차하고 연료 알려줘', '뒤차하고 지난 랩 거리',
                    '기차하고 간격 말하지 마', '기차하고 시간표 알려줘'):
            self.assertIsNone(classify(raw)['topic'])

    def test_adjacent_recorded_target_variants_use_current_gap_only(self):
        for token, target in (('밥찰랑', 'ahead'), ('이차한', 'behind')):
            for suffix in ('거리.', '간격 알려줘', '시간차', '얼마나 차이나', '몇 초 차이야', '간겹 알려주세요'):
                for game in ('iracing', 'lmu'):
                    with self.subTest(token=token, suffix=suffix, game=game):
                        raw = token+' '+suffix; result = classify(raw, game)
                        self.assertEqual(result['topic'], target)
                        self.assertEqual(result['correction_status'], 'corrected')
                        self.assertEqual(result['corrections'][0]['kind'], 'anticipated_phonetic')
                        self.assertIn('원음 정답 미확인', result['corrections'][0]['reason'])
                        self.assertNotIn('사용자가 직접 확인한', result['corrections'][0]['reason'])
                        self.assertIsNone(pit.parse(raw))

    def test_extra_target_repairs_do_not_expand_to_other_rival_metrics(self):
        for token in ('밥찰랑', '이차한'):
            for suffix in ('지난 랩타임', '베스트 랩', '연료 얼마나 남았어', '타이어 몇 랩째야',
                           '피트 몇 번 했어', '어디서 빨라', '몇 랩 뒤에 따라잡아',
                           '지난 랩 거리', '다음 랩 시간차', '순위'):
                with self.subTest(token=token, suffix=suffix):
                    self.assertIsNone(classify(token+' '+suffix)['topic'])

    def test_repair_preserves_opposite_subject_negation_mixed_and_command_guards(self):
        for token in ('밥찰랑', '이차한'):
            for phrase in (f'{token} 거리 알려주지 마', f'{token} 거리 그리고 연료',
                           f'앞차 {token} 간격', f'뒤차 {token} 간격', f'{token} 앞차 간격',
                           f'{token} 뒤차 간격', f'{token} 간격 말고 뒤차', f'{token} 7리터 설정',
                           f'피트 {token} 거리', f'피트 {token} 타이어 교체',
                           f'{token} 거리와 시간차', f'{token} 간겹 시간자', f'{token} 여행 거리'):
                with self.subTest(phrase=phrase):
                    self.assertIsNone(classify(phrase)['topic'])
                    self.assertIsNone(pit.parse(phrase))


class ReleaseTargetServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def test_service_preserves_raw_normalized_target_and_version_without_command_dispatch(self):
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as send:
            for index, (raw, topic) in enumerate((('밥찰랑 거리.', 'ahead'), ('이차한 거리.', 'behind'))):
                response = await self.service.ask(LocalQuestion(owner='test-owner',capture_id=f'target-{index}',text=raw))
                detail = response['note']['context']['local_question']
                self.assertEqual(response['note']['text'], raw)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['correction_status'], 'corrected')
                self.assertTrue(detail['corrections'])
                self.assertEqual(response['note']['reply_source'], 'MEASURED')
                self.assertEqual(detail['result'], 'prepared')
                self.assertTrue(response['audio_parts'])
            execute.assert_not_called(); send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
