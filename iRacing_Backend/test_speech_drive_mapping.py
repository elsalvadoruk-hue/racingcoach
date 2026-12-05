"""Saved December 5 text routes and conservative clarification; no SDK calls."""
import unittest
import io
import json
import time
import zipfile
from unittest.mock import patch

from local_question_intents import classify, VERSION
from local_speech_enhancement import select
import pit_voice_commands as pit
from local_speech import LocalQuestion
import test_local_speech as fixtures


FUEL_CORRECTIONS = (
    ('다음은 연료알 요죠.', '남은 연료 알려줘.', 'fuel'),
    ('잠은 열료.', '남은 연료.', 'fuel'),
    ('나은 열료.', '남은 연료.', 'fuel'),
    ('연료 몇니터 넣어야 될까?', '연료 몇 리터 넣어야 될까?', 'fuel_add'),
)
GAP_FRAGMENTS = ('차량 간격.', '얼마 차이나?', '필한 간격.',
                 '차랑 간격.', '차랑 거리.',
                 '차랑 시간차.', '이랑 시간차.', '시간차.', '거리.', '얼마나 차이나?',
                 '피랑 거리.')
PIT_FRAGMENTS = (
    ('연료7리터.', 'pit_trigger'),
    ('연료 7 리터로 설정이 죠.', 'pit_command'),
    ('즉급유 7리터.', 'pit_command'),
    ('급여 리터로 설정해줘.', 'fuel_quantity'),
    ('트 급여 7리터.', 'pit_command'),
    ('연료 7 리 터로 설정 정해줘.', 'pit_command'),
    ('급여7리터.', 'pit_command'),
    ('트 타이어 교체.', 'pit_tire_trigger'),
    ('타이어 교체.', 'pit_tire_trigger'),
    ('피트 타이이어 교체취.', 'tire_action'),
    ('타이어 교체취소.', 'pit_tire_trigger'),
    ('급유 11 리터 설정.', 'pit_trigger'),
    ('급유 11리터.', 'pit_trigger'),
    ('급여 10리터.', 'pit_command'),
    ('피트 급유1리.', 'fuel_unit'),
    ('급유 10 리터.', 'pit_trigger'),
    ('트 급유 10터.', 'fuel_unit'),
)


class DriveQuestionMappingTests(unittest.TestCase):
    def test_user_confirmed_rear_targets_apply_only_to_supported_racing_clauses(self):
        for token in ('이차랑', '기차랑', '귀차랑', '사랑'):
            for suffix, topic in ((' 간격.', 'behind'), (' 거리.', 'behind'),
                                  (' 시간차.', 'behind'), (' 얼마나 차이나?', 'behind'),
                                  (' 몇 초야?', 'behind'), (' 비교해서 내가 어디서 빨라?', 'behind_gain'),
                                  (' 비교해서 어디서 느려?', 'behind_loss')):
                raw = token+suffix
                with self.subTest(raw=raw):
                    result = classify(raw)
                    self.assertEqual(result['topic'], topic)
                    self.assertEqual(result['normalized_text'], '뒤차랑'+suffix)
                    self.assertEqual(result['correction_status'], 'corrected')
                    self.assertIn('사용자가 직접 확인', result['corrections'][0]['reason'])
                    self.assertEqual(result['corrections'][0]['from'], token)
                    self.assertIsNone(pit.parse(raw))
            self.assertEqual(classify('현재'+token+'시간차')['topic'], 'behind')

    def test_confirmed_rear_target_never_erases_conflicting_targets_or_action(self):
        for token in ('이차랑', '기차랑', '귀차랑', '사랑'):
            for raw in (token+' 간격 말하지 마', token+' 간격 그리고 순위',
                        token+' 앞차 간격', token+' 뒤차 간격', '앞차 '+token+' 간격',
                        token+' 연료 얼마나 남았어', token+' 순위', token+' 지난 랩타임',
                        token+' 시간차 3초야', token+' 간격 어제 알려줘',
                        '피트 '+token+' 급유 7리터', token+' 타이어 교체',
                        token+' 시간표 간격', token+' 비교해서 앞차가 어디서 빨라'):
                with self.subTest(raw=raw):
                    result = classify(raw)
                    self.assertIsNone(result['topic'])
                    self.assertNotEqual(result['correction_status'], 'corrected')
                    self.assertFalse((pit.parse(raw) or {}).get('calls'))
        for raw in ('사랑해', '사랑해요', '첫사랑 거리', '기차랑 여행', '전기차랑 거리',
                    '사랑 이야기', '귀차랑', '차랑 거리', '이랑 시간차'):
            result = classify(raw)
            self.assertIsNone(result['topic'])
            self.assertNotEqual(result['correction_status'], 'corrected')

    def test_whole_recorded_fuel_corrections_preserve_provenance(self):
        self.assertGreaterEqual(VERSION, 19)
        for game in ('iracing', 'lmu'):
            for raw, canonical, topic in FUEL_CORRECTIONS:
                with self.subTest(game=game, raw=raw):
                    result = classify(raw, game)
                    self.assertEqual(result['topic'], topic)
                    self.assertEqual(result['normalized_text'], canonical)
                    self.assertEqual(result['correction_status'], 'corrected')
                    self.assertIn('원음 정답 미확인', result['corrections'][0]['reason'])
                    self.assertIsNone(pit.parse(raw))

    def test_fuel_add_natural_endings_remain_read_only(self):
        for raw in ('연료 몇 리터 넣어야 될까', '연료 몇 리터 넣어야 될까요',
                    '기름 얼마나 채워야 하나요', '피트에서 연료 몇 리터 넣어야 하나요',
                    '지금 연료 얼마나 넣어야 할까요', '연료 얼마나 채워야 되나요'):
            with self.subTest(raw=raw):
                self.assertEqual(classify(raw)['topic'], 'fuel_add')
                self.assertIsNone(pit.parse(raw))
        for raw in ('앞차 연료 몇 리터 넣어야 될까', '뒤차 연료 얼마나 넣어야 할까요',
                    '연료 7리터 넣어야 될까', '연료 몇 니터 넣어야 될까 말하지 마',
                    '연료 몇 리터 넣어야 될까 그리고 순위', '어제 연료 몇 리터 넣어야 될까',
                    '연료 몇 리터 넣지 말아야 될까', '피트 연료 몇니터 설정'):
            with self.subTest(raw=raw):
                self.assertIsNone(classify(raw)['topic'])
                self.assertFalse((pit.parse(raw) or {}).get('calls'))

    def test_missing_gap_targets_request_target_without_guessing_side(self):
        for raw in GAP_FRAGMENTS + ('차량 시간차 알려줘',):
            with self.subTest(raw=raw):
                result = classify(raw)
                self.assertIsNone(result['topic'])
                self.assertEqual(result['input_guidance']['kind'], 'target')
                self.assertIn('앞차인지 뒤차인지', result['correction_note'])
                self.assertEqual(result['corrections'], [])
        for raw, topic in (('앞차랑 거리', 'ahead'), ('뒤차랑 거리', 'behind'),
                           ('앞차랑 시간차', 'ahead'), ('뒤차 시간차 알려 주세요', 'behind')):
            self.assertEqual(classify(raw)['topic'], topic)

    def test_existing_gap_confirmation_is_preserved(self):
        from local_question_dialogue import Dialogue
        for raw in ('차 간격 알려 주세요', '차와 간격 알려줘', '간격 몇 초야', '차 안 기가 알려줘.'):
            initial = classify(raw)
            self.assertFalse(initial.get('input_guidance'))
            result, _ = Dialogue(lambda: 0).interpret(raw, initial, ('owner', 'iracing', 'run', 1))
            self.assertEqual(result['reason'], 'clarification_needed')
            self.assertEqual(result['choices'], ['ahead', 'behind'])
            self.assertIsNone(result['topic'])

    def test_incomplete_lap_words_and_temporal_rank_are_not_present_answers(self):
        for raw in ('드랩은.', '스트랩 알려줘.'):
            result = classify(raw)
            self.assertIsNone(result['topic'])
            self.assertEqual(result['input_guidance']['kind'], 'lap_metric')
            self.assertEqual(result['corrections'], [])
        for raw in ('언제 몇 등이이야.', '언제 몇 등이야', '다음 랩 몇 등이야',
                    '방금 내 순위', '지난 랩 몇 위였어'):
            result = classify(raw)
            self.assertIsNone(result['topic'])
            self.assertEqual(result['input_guidance']['kind'], 'question_time')
        for raw in ('현재 몇 등이야', '지금 몇 위야', '현재 순위위.'):
            self.assertEqual(classify(raw)['topic'], 'position')
        self.assertEqual(classify('지금 피트하면 몇 등으로 나와')['topic'], 'pit_rejoin')
        self.assertEqual(classify('베스트랩븐.')['topic'], 'best')

    def test_corrections_never_erase_other_subject_time_negation_or_command(self):
        for raw, _, _ in FUEL_CORRECTIONS:
            base = raw.rstrip('.?')
            for text in ('앞차 '+base, '뒤차 '+base, '어제 '+base, '피트 '+base,
                         base+' 말하지 마', base+' 취소', base+' 그리고 순위', base+' 7리터 설정'):
                with self.subTest(text=text):
                    result = classify(text)
                    self.assertNotEqual(result['correction_status'], 'corrected')
                    self.assertIsNone(result['topic'])
                    self.assertFalse((pit.parse(text) or {}).get('calls'))


class DrivePitGuidanceTests(unittest.TestCase):
    def test_fragments_preserve_raw_quantity_and_require_complete_command(self):
        for game in ('iracing', 'lmu'):
            for raw, kind in PIT_FRAGMENTS:
                with self.subTest(game=game, raw=raw):
                    result = classify(raw, game)
                    self.assertIsNone(result['topic'])
                    self.assertEqual(result['input_guidance']['kind'], kind)
                    self.assertEqual(result['normalized_text'], raw)
                    self.assertEqual(result['corrections'], [])
                    self.assertIn('전체', result['correction_note'])
                    self.assertIsNone(pit.parse(raw))
                    self.assertIsNone(select(raw, '피트 급유 15리터', game))

    def test_guidance_never_expands_to_negation_other_target_or_compound_request(self):
        for raw, _ in PIT_FRAGMENTS:
            base = raw.rstrip('.')
            for text in ('앞차 '+base, '어제 '+base, base+' 하지 마', base+' 그리고 순위',
                         base+' 말고 순위', base+' 15리터 설정'):
                with self.subTest(text=text):
                    self.assertFalse(classify(text).get('input_guidance'))
                    self.assertIsNone(classify(text)['topic'])
                    self.assertFalse((pit.parse(text) or {}).get('calls'))

    def test_complete_commands_and_existing_clipped_cancel_remain_unchanged(self):
        for raw, command_id, calls in (
            ('피트 급유 7리터', 'fuel_set', [(2, 7)]),
            ('키트 급유 11리터', 'fuel_set', [(2, 11)]),
            ('피트 급유 취소', 'clear_fuel', [(11, 0)]),
            ('히트 타이어 교체취소', 'clear_tires', [(7, 0)]),
            ('피트 타이어 교체체 취소', 'clear_tires', [(7, 0)]),
        ):
            result = pit.parse(raw)
            self.assertEqual((result['id'], result['calls']), (command_id, calls))
        for raw in ('피트 타이어 교체취.', '히트 타이어 교체취.'):
            result = pit.parse(raw)
            self.assertEqual(result['id'], 'invalid')
            self.assertFalse(result.get('calls'))


class DriveMappingServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def ask(self, text, capture):
        self.runtime.recognize = lambda *args: {'text': text, 'asr_ms': 90}
        return await self.service.ask(LocalQuestion(owner='test-owner', capture_id=capture,
            audio_base64=fixtures.wav(), allow_pit_commands=True))

    async def test_corrected_questions_save_raw_correction_and_measured_reply(self):
        self.context['snapshot']['fuel_l'] = 34.
        self.context['pit_wall']['fuel_next_stop_l'] = 5.2
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index, (raw, canonical, topic) in enumerate(FUEL_CORRECTIONS):
                capture = f'drive-fuel-{index}'
                response = await self.ask(raw, capture)
                note = self.store.get(capture)
                detail = note['context']['local_question']
                self.assertEqual(note['text'], raw)
                self.assertEqual(detail['normalized_text'], canonical)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['correction_status'], 'corrected')
                self.assertIn('원음 정답 미확인', detail['corrections'][0]['reason'])
                self.assertEqual(detail['result'], 'prepared')
                self.assertEqual(note['reply'], response['spoken_text'])
                self.assertTrue(response['audio_parts'])
                self.assertIn('34리터' if topic == 'fuel' else '6리터', response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()

    async def test_guidance_stays_a_request_and_never_dispatches_pit_command(self):
        # Confirmed defaults now recognize 타이이어/교체취 and 스트랩.
        samples = [item for item in PIT_FRAGMENTS if item[0] != '피트 타이이어 교체취.']+[(s, 'target') for s in GAP_FRAGMENTS]
        samples += [('언제 몇 등이이야.', 'question_time')]
        self.context['snapshot'].update(position_confirmed=9, on_track=True, is_replay=False)
        self.context['game'] = self.live.game = 'iracing'
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index, (raw, kind) in enumerate(samples):
                capture = f'drive-guide-{index}'
                response = await self.ask(raw, capture)
                note = self.store.get(capture)
                detail = note['context']['local_question']
                self.assertEqual(note['text'], raw)
                self.assertEqual(detail['normalized_text'], raw)
                self.assertEqual(detail['input_guidance']['kind'], kind)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['result'], 'unsupported')
                self.assertIsNone(detail['topic'])
                self.assertIsNone(response['dialogue'])
                self.assertEqual(note['reply'], response['spoken_text'])
                self.assertTrue(response['audio_parts'])
                self.assertIn('전체', response['warning'])
                self.assertNotIn('9위', response['spoken_text'])
                self.assertNotIn('리터', response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()

    async def test_correct_fuel_add_with_missing_measurement_never_uses_reserved_amount(self):
        self.context['pit_wall']['fuel_next_stop_l'] = None
        self.context['snapshot'].update(fuel_l=34., pit_sv_fuel=17.)
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            response = await self.ask(FUEL_CORRECTIONS[-1][0], 'drive-fuel-missing')
            detail = self.store.get('drive-fuel-missing')['context']['local_question']
            self.assertEqual(detail['topic'], 'fuel_add')
            self.assertEqual(detail['result'], 'data_unavailable')
            self.assertEqual(response['spoken_text'], '아직 데이터가 부족함.')
            self.assertNotIn('17', response['spoken_text'])
            self.assertNotIn('34', response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()

    async def test_anticipated_slots_save_and_export_raw_words_and_provenance(self):
        from speech_diagnostics import batch
        self.context['snapshot'].update(fuel_l=34., position_confirmed=9, lap_last_s=81.2)
        samples=(('남은 연뇨 알려줘', 'fuel'), ('현재 수니 알려줘', 'position'),
                 ('지난 랩타인 알려줘', 'last'), ('압짜 강격 알려줘', 'ahead'))
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index,(raw,topic) in enumerate(samples):
                response=await self.ask(raw, f'anticipated-{index}')
                note=self.store.get(f'anticipated-{index}')
                detail=note['context']['local_question']
                self.assertEqual(note['text'], raw)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertTrue(all(c['kind']=='anticipated_phonetic' for c in detail['corrections']))
                self.assertEqual(note['reply'], response['spoken_text'])
                self.assertTrue(response['audio_parts'])
            execute.assert_not_called()
            send.assert_not_called()
        exported=batch(self.store, {'given_at':1000}, {}, time.time()+100, '2.6.5')
        with zipfile.ZipFile(io.BytesIO(exported['data'])) as archive:
            rows=[json.loads(line) for line in archive.read('local-speech.jsonl').decode('utf8').splitlines()]
        self.assertEqual(len(rows), len(samples))
        for row,(raw,topic) in zip(rows,samples):
            self.assertEqual(row['text'], raw)
            self.assertEqual(row['recognition']['topic'], topic)
            self.assertEqual(row['recognition']['classifier_version'], VERSION)
            self.assertTrue(all(c['kind']=='anticipated_phonetic' for c in row['recognition']['corrections']))
            self.assertFalse(row['command']['calls'])


if __name__ == '__main__':
    unittest.main()
