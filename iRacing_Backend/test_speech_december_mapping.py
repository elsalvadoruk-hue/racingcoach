"""Observed question routes, measured answers and command boundaries; no SDK."""
import io
import json
import time
import unittest
from unittest.mock import patch
import zipfile

from local_question_intents import classify, normalize, VERSION
from local_speech import LocalQuestion
from local_speech_enhancement import select
import pit_voice_commands as pit
import speech_diagnostics
import test_local_speech as fixtures


CASES = (
    ('주행 가능 랩수.', '주행 가능 랩수.', 'fuel_range', 'none'),
    ('주행 가능 맵수.', '주행 가능 랩수.', 'fuel_range', 'corrected'),
    ('연료 몇 년 남았서.', '연료 몇 랩 남았어.', 'fuel_range', 'corrected'),
    ('현재 패스트랩은.', '현재 베스트랩은.', 'best', 'corrected'),
    ('지한 랩타임.', '지난 랩타임.', 'last', 'corrected'),
)


class DecemberMappingTests(unittest.TestCase):
    def test_recorded_complete_phrases_and_existing_route_provenance(self):
        for game in ('iracing', 'lmu'):
            for raw, canonical, topic, status in CASES:
                with self.subTest(game=game, raw=raw):
                    result = classify(raw, game)
                    self.assertEqual(result['topic'], topic)
                    self.assertEqual(result['normalized_text'], canonical)
                    self.assertEqual(result['correction_status'], status)
                    if status == 'corrected':
                        self.assertIn('원음 정답 미확인', result['corrections'][0]['reason'])
                    self.assertIsNone(pit.parse(raw))

    def test_range_shorthand_preserves_quantity_and_natural_request(self):
        for raw in ('주행 가능 랩 수 알려 주세요', '지금 주행가능랩수는',
                    '현재 남은 연료로 주행 가능 랩 수', '기름으로 주행 가능한 랩 수'):
            with self.subTest(raw=raw):
                self.assertEqual(classify(raw)['topic'], 'fuel_range')
        for raw, topic in (('연료 몇 리터 남았어', 'fuel'), ('몇 랩 남았어', 'laps'),
                           ('경기 몇 년 남았어', 'laps'), ('연료 몇 년 남았어', 'fuel_range'),
                           ('베스트랩', 'best'), ('지난 랩타임', 'last'), ('앞차 랩타임', 'ahead_lap')):
            self.assertEqual(classify(raw)['topic'], topic)

    def test_new_corrections_never_erase_target_time_negation_amount_or_action(self):
        for raw, _, _, _ in CASES:
            base = raw.rstrip('.')
            for text in ('앞차 '+base, '뒤차 '+base, '어제 '+base, base+' 말하지 마',
                         base+' 그리고 순위', base+' 15리터 설정', '피트 '+base, base+' 취소'):
                with self.subTest(text=text):
                    result = classify(text)
                    self.assertNotEqual(result['correction_status'], 'corrected')
                    # The explicit ahead-car lap question remains supported.
                    self.assertEqual(result['topic'], 'ahead_lap' if text == '앞차 지한 랩타임' else None)
                    self.assertFalse((pit.parse(text) or {}).get('calls'))
                    self.assertIsNone(select(text, '피트 급유 15리터', 'iracing'))
        for text in ('연료 유통기한 몇년 남았서', '연료 몇 년 남았서 몇 리터야',
                     '연료 몇 년 남았서 몇 분 남았어', '주행 가능 맵수 20',
                     '맵수', '패스트랩', '선두 현재 패스트랩은',
                     '다른 차 지한 랩타임', '상대차 지한 랩타임',
                     '주행 가능 랩수와 연료 얼마야', '주행 가능 맵수와 연료 얼마야',
                     '주행 가능 랩수랑 연료 얼마야'):
            self.assertIsNone(classify(text)['topic'])
            self.assertFalse((pit.parse(text) or {}).get('calls'))


class DecemberMappingServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def ask(self, text, capture, **kwargs):
        self.runtime.recognize = lambda *args: {'text': text, 'asr_ms': 90}
        return await self.service.ask(LocalQuestion(owner='test-owner', capture_id=capture,
            audio_base64=fixtures.wav(), **kwargs))

    async def test_actual_answer_raw_correction_version_and_local_export(self):
        self.context['pit_wall']['fuel_laps'] = 8.2
        self.context['snapshot'].update(fuel_l=50, lap_best_s=81.9, lap_last_s=125.8)
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            for index, (raw, canonical, topic, status) in enumerate(CASES):
                response = await self.ask(raw, f'december-{index}', allow_pit_commands=True)
                saved = self.store.get(f'december-{index}')
                detail = saved['context']['local_question']
                self.assertEqual(saved['text'], raw)
                self.assertEqual(detail['normalized_text'], canonical)
                self.assertEqual(detail['topic'], topic)
                self.assertEqual(detail['correction_status'], status)
                self.assertEqual(detail['classifier_version'], VERSION)
                self.assertEqual(detail['result'], 'prepared')
                self.assertEqual(saved['reply'], response['spoken_text'])
                self.assertTrue(response['audio_parts'])
                if topic == 'fuel_range':
                    self.assertIn('8.2랩', response['spoken_text'])
                    self.assertNotIn('50리터', response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()
        export = speech_diagnostics.batch(self.store, {'given_at':1000}, {}, time.time()+120, 'test')
        with zipfile.ZipFile(io.BytesIO(export['data'])) as archive:
            rows = [json.loads(line) for line in archive.read('local-speech.jsonl').decode('utf8').splitlines()]
        self.assertEqual(len(rows), len(CASES))
        for row, (raw, canonical, topic, status) in zip(rows, CASES):
            self.assertEqual(row['text'], raw)
            self.assertEqual(row['recognition']['normalized_text'], canonical)
            self.assertEqual(row['recognition']['topic'], topic)
            self.assertEqual(row['recognition']['classifier_version'], VERSION)
            self.assertEqual(row['reply'], row['recognition']['spoken_text'])
            self.assertFalse(row['audio_saved'])

    async def test_missing_consumption_is_not_a_litre_answer_or_prepared_success(self):
        self.context['pit_wall'].update(fuel_laps=None, fuel_l_per_lap=None)
        self.context['snapshot']['fuel_l'] = 50
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            response = await self.ask('연료 몇 년 남았서.', 'range-missing')
            detail = self.store.get('range-missing')['context']['local_question']
            self.assertEqual(detail['topic'], 'fuel_range')
            self.assertEqual(detail['result'], 'data_unavailable')
            self.assertIn('fuel_consumption_missing', [x['code'] for x in detail['missing_reasons']])
            self.assertNotIn('50', response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()

    async def test_correcting_pending_question_keeps_unconfirmed_interpretation(self):
        first = await self.ask('얼마나 남았어', 'pending')
        raw = '아니 연료 몇 년 남았서'
        with patch.object(pit, 'execute') as execute, patch.object(pit, 'send_sdk') as send:
            response = await self.ask(raw, 'corrected-range', dialogue_id=first['dialogue']['id'])
            detail = self.store.get('corrected-range')['context']['local_question']
            self.assertEqual(self.store.get('corrected-range')['text'], raw)
            self.assertEqual(detail['topic'], 'fuel_range')
            self.assertEqual(detail['dialogue']['action'], 'corrected')
            self.assertFalse(detail['dialogue']['confirmed'])
            self.assertEqual(normalize(detail['dialogue']['resolved_text']), '연료몇랩남았어')
            self.assertEqual(detail['spoken_text'], response['spoken_text'])
            execute.assert_not_called()
            send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
