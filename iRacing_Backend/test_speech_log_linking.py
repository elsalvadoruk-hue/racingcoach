"""Recorded text regression and adversarial neighbours, without ASR or SDK writes."""
import unittest

from local_question_intents import classify
from pit_voice_commands import parse
from local_speech_enhancement import eligible, select


class SpeechLogLinkingTests(unittest.TestCase):
    def test_other_recorded_phrases_map_to_their_specific_question(self):
        cases = [
            ('너무넬료.', 'fuel'), ('랩은 연료.', 'fuel'), ('다음은 연료.', 'fuel'),
            ('땀은 열려 올려줘.', 'fuel'), ('남은 열 얼마지?', 'fuel'),
            ('몇디야.', 'position'), ('현재 몇 이야.', 'position'), ('순이?', 'position'),
            ('억찰랑 거리.', 'ahead'), ('주차의 간격.', 'behind'),
            ('지차보다 내가 어디 어디서 느야?', 'behind_loss'),
            ('연랩 더 달릴 수 있을까?', 'fuel_range'),
            ('평균 연기약.', 'fuel_average'), ('피트 후에 성복디수.', 'pit_rejoin'),
            ('뒤차가 랩담, 얼마나 좋지?', 'closing_behind'),
            ('이름으로 몇 바퀴습니다.', 'fuel_range'), ('연료.', 'fuel'),
        ]
        for raw, topic in cases:
            with self.subTest(text=raw):
                result = classify(raw)
                self.assertEqual(result['topic'], topic)
                self.assertEqual(result['correction_status'], 'corrected')
                self.assertTrue(result['corrections'][0]['reason'])
                self.assertIsNone(parse(raw))

    def test_other_mappings_do_not_erase_subject_negation_time_amount_or_actions(self):
        phrases = ('너무넬료', '랩은 연료', '다음은 연료', '땀은 열려 올려줘', '남은 열 얼마지',
                   '몇디야', '현재 몇 이야', '순이', '억찰랑 거리', '주차의 간격',
                   '지차보다 내가 어디 어디서 느야', '연랩 더 달릴 수 있을까', '평균 연기약',
                   '피트 후에 성복디수', '뒤차가 랩담 얼마나 좋지', '이름으로 몇 바퀴습니다', '연료')
        for phrase in phrases:
            for text in ('앞차 '+phrase, '어제 '+phrase, phrase+' 말하지 마', phrase+' 그리고 순위',
                         phrase+' 15리터 설정', phrase+' 취소'):
                with self.subTest(text=text):
                    result = classify(text)
                    self.assertNotEqual(result['correction_status'], 'corrected')
                    self.assertFalse((parse(text) or {}).get('calls'))
        for text in ('순이 어디 있어', '주차 간격 규정', '내가 지차보다 어디서 빨라',
                     '지차가 나보다 어디서 느려', '앞차 억찰랑 거리', '열 얼마야'):
            self.assertNotEqual(classify(text)['correction_status'], 'corrected')

    def test_confirmed_remaining_lap_misrecognitions(self):
        for game in ('iracing', 'lmu'):
            for text in ('몇냄 남았어.', '몇맴 남았어?', '연냄 남았어.', '몇넷 남았어.',
                         '몇년 남았어.', '몇 냄 남았나요?', '현재 레이스 몇 맴이나 남았어요?',
                         '몇냄 남았는지 알려 주세요', '몇냄 남았어 몇 남았어.'):
                with self.subTest(text=text, game=game):
                    result = classify(text, game)
                    self.assertEqual(result['topic'], 'laps')
                    self.assertEqual(result['correction_status'], 'corrected')
                    self.assertIn('몇 랩', result['normalized_text'])
                    self.assertTrue(result['corrections'][0]['reason'])
                    self.assertIsNone(parse(text))
                    self.assertFalse(eligible(text, game))

    def test_corrected_lap_word_preserves_fuel_quantity(self):
        for text in ('연료 몇냄 남았어', '지금 연료로 몇 맴 남았어요', '기름으로 몇넷 더 남았어'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertEqual(result['topic'], 'fuel_range')
                self.assertEqual(result['correction_status'], 'corrected')
                self.assertIsNone(parse(text))

    def test_lap_mapping_does_not_replace_arbitrary_words_targets_or_commands(self):
        for text in ('몇냄', '졸업까지 몇년 남았어', '계약 몇년 남았어', '몇 년 살았어',
                     '앞차 몇냄 남았어', '뒤차 몇맴 남았어', '앞차 연료 몇냄 남았어',
                     '몇냄 남았어 말하지 마', '몇냄 남았어 그리고 순위', '어제 몇냄 남았어',
                     '몇냄 남았어 취소', '피트 몇냄 남았어', '연료 몇냄 남았어 15리터 설정',
                     '몇냄 남았어 몇 분 남았어', '몇냄 남았어 몇 리터 남았어'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertIsNone(result['topic'])
                self.assertNotEqual(result['correction_status'], 'corrected')
                self.assertIsNone(parse(text))
                self.assertIsNone(select(text, '피트 급유 15리터', 'iracing'))
        for text, topic in (('몇 랩 남았어', 'laps'), ('몇 분 남았어', 'race_time'),
                            ('연료 몇 랩 남았어', 'fuel_range'), ('앞차 스틴트 몇 랩째야', 'stint_ahead')):
            self.assertEqual(classify(text)['topic'], topic)

    def test_recorded_fuel_typo_uses_only_a_complete_remaining_fuel_question(self):
        for text in ('남은 열료 알려줘.', '남은 열료 얼마지?', '현재 남은 열 료 알려 주세요'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertEqual(result['topic'], 'fuel')
                self.assertEqual(result['correction_status'], 'corrected')
                self.assertIn('연료', result['normalized_text'])
                self.assertIsNone(parse(text))
        for text in ('열료', '앞차 남은 열료 알려줘', '남은 열료 말하지 마',
                     '남은 열료 그리고 순위', '어제 남은 열료 얼마지', '남은 열료 15리터 설정',
                     '피트 남은 열료', '남은 열료 취소'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertIsNone(result['topic'])
                self.assertNotEqual(result['correction_status'], 'corrected')
                self.assertIsNone(parse(text))

        # December 5 explicitly adds anticipated phonetic families to complete
        # read-only questions, while retaining the quantity as range, not litres.
        result = classify('남은 열료로 몇 랩 갈 수 있어')
        self.assertEqual(result['topic'], 'fuel_range')
        self.assertEqual(result['corrections'][0]['kind'], 'anticipated_phonetic')
        self.assertIsNone(parse('남은 열료로 몇 랩 갈 수 있어'))

    def test_fragment_does_not_become_a_fuel_range_answer(self):
        for text in ('연료 랩', '랩 연료'):
            with self.subTest(text=text):
                self.assertIsNone(classify(text)['topic'])
                self.assertTrue(classify(text)['correction_note'])
                self.assertIsNone(select(text, '연료 몇 랩 남았어', 'iracing'))
        self.assertEqual(classify('연료 몇 랩 남았어')['topic'], 'fuel_range')
        self.assertEqual(classify('랩당 연료 소비량')['topic'], 'fuel_average')

    def test_bounded_recorded_question_corrections(self):
        for text, topic, corrected in [
            ('남은 열요.', 'fuel', '연료'),
            ('현재 남은 열 요 알려줘', 'fuel', '연료'),
            ('등기 상황 보고 해 줘.', 'report_race', '경기'),
            ('지금 등기 상황 보고해주세요', 'report_race', '경기'),
        ]:
            with self.subTest(text=text):
                result = classify(text)
                self.assertEqual(result['topic'], topic)
                self.assertEqual(result['correction_status'], 'corrected')
                self.assertIn(corrected, result['normalized_text'])
                self.assertTrue(result['corrections'])

    def test_new_corrections_do_not_expand_to_literals_commands_or_negation(self):
        for text in ('열요', '남은 열요 말하지 마', '남은 열요 그리고 순위',
                     '앞차 남은 열요', '남은 열요 15리터 설정', '피트 남은 열요',
                     '등기 서류 상황 보고', '등기 상황 보고 하지 마',
                     '부동산 등기 상황 보고해줘', '등기 상황 보고 그리고 연료',
                     '피트 등기 상황 보고', '등기 상황 보고 15리터'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertIsNone(result['topic'])
                self.assertNotEqual(result['correction_status'], 'corrected')
                self.assertIsNone(parse(text))

    def test_recent_rival_time_is_not_current_gap(self):
        for text in ('앞차 지난 몇 초야.', '앞차 지난 몇 초 나왔어.',
                     '앞차 최근 몇 초 나왔어요', '앞차 직전 몇 초 찍었어',
                     '앞차의 지난 랩은 몇 초야'):
            with self.subTest(text=text):
                self.assertEqual(classify(text)['topic'], 'ahead_lap')
        for text in ('뒤차 지난 몇 초 나왔어', '뒤차 최근 몇 초야',
                     '앞차 지난 몇 초 나왔어 간격도 알려줘',
                     '앞차 지난 랩 간격 몇 초야', '앞차 지난 몇 초 말하지 마'):
            with self.subTest(text=text):
                self.assertIsNone(classify(text)['topic'])
        for text, topic in [('앞차 간격 몇 초야', 'ahead'), ('뒤차랑 몇 초야', 'behind'),
                            ('앞차 지난 랩타임 알려줘', 'ahead_lap')]:
            self.assertEqual(classify(text)['topic'], topic)

    def test_incomplete_tire_action_requests_clarification_without_calls(self):
        for text in ('피트 레인 타이어.', '히트 웻 타이어', '키트 슬릭 타이어',
                     '피트 타이어', '피트 레인 타이어로'):
            with self.subTest(text=text):
                command = parse(text)
                self.assertIsNotNone(command)
                self.assertEqual(command['id'], 'invalid')
                self.assertTrue(command['ambiguous_action'])
                self.assertIn('다시', command['error'])
                self.assertNotIn('calls', command)
        for text in ('피트 레인 타이어?', '피트 레인 타이어 말고 슬릭',
                     '피트 레인 타이어 그리고 급유', '피트 슬리 타이어 교체',
                     '피트 급유 시보리터', '주차의 간격'):
            self.assertIsNone(parse(text))
        self.assertEqual(parse('피트 레인 타이어 교체')['compound_kind'], 'wet')
        self.assertEqual(parse('피트 레인 타이어 교체 취소')['id'], 'clear_tires')

    def test_current_pressure_has_specific_help_without_answer_or_command(self):
        for text in ('현재 타이어 암력.', '현재 타이어압력.', '타이어 공기압 지금 얼마야'):
            with self.subTest(text=text):
                result = classify(text)
                self.assertIsNone(result['topic'])
                self.assertEqual(result['reason'], 'unsupported')
                self.assertIn('실측', result['correction_note'])
                self.assertIn('지원하지', result['correction_note'])
                self.assertIsNone(parse(text))

    def test_noise_retry_cannot_erase_a_known_temporal_question_or_clarification(self):
        for raw, candidate in [('뒤차 지난 몇 초 나왔어', '뒤차 몇 초야'),
                               ('앞차 지난 랩 간격 몇 초야', '앞차 간격 몇 초야'),
                               ('현재 타이어 암력', '현재 연료 얼마나 남았어')]:
            with self.subTest(raw=raw):
                self.assertFalse(eligible(raw, 'iracing'))
                self.assertIsNone(select(raw, candidate, 'iracing'))


if __name__ == '__main__':
    unittest.main()
