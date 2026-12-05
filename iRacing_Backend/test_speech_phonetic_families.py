"""Generated, unrecorded ASR spelling scenarios; not an accuracy benchmark."""
import unittest
from unittest.mock import patch

from local_question_intents import classify
from local_question_phonetics import FAMILIES
import pit_voice_commands as pit


FRONT = ('압차', '앞짜', '압짜', '앞착')
REAR = ('디차', '뒷짜', '뒤짜', '딧차', '귀차')


def positives():
    for token in FRONT:
        yield token+' 간격 알려줘', 'ahead'
        yield token+' 지난 랩타임 알려주세요', 'ahead_lap'
        yield token+'보다 내가 어디서 빨라', 'ahead_gain'
        yield token+' 타이어 몇 랩째야', 'stint_ahead'
    for token in REAR:
        yield token+' 간격 알려줘', 'behind'
        yield token+'가 랩당 얼마나 빨라', 'closing_behind'
        yield token+' 피트 몇 번 했어', 'stops_behind'
    for token in FAMILIES['fuel']:
        yield '남은 '+token+' 알려줘', 'fuel'
        yield token+'로 몇 바퀴 더 갈 수 있어', 'fuel_range'
    for token in FAMILIES['lap_metric']:
        yield '지난 '+token+' 알려줘', 'last'
    for token in FAMILIES['best_metric']:
        yield '내 '+token+' 알려줘', 'best'
    for token in FAMILIES['position']:
        yield '현재 '+token+' 알려줘', 'position'
    for token in FAMILIES['gap']:
        yield '앞차 '+token+' 알려줘', 'ahead'
        yield '뒤차 '+token+' 알려주세요', 'behind'
    yield '앞차 시간자 알려줘', 'ahead'
    yield '뒤차 시간자 알려줘', 'behind'
    yield '연료 몇니터 더 넣어야 할까', 'fuel_add'
    yield '연료 몇니터 넣어야 돼', 'fuel_add'
    yield '이번 피트에 연료 몇니터 넣어야 할까', 'fuel_add'
    yield '잠은 열료 알려줘', 'fuel'
    yield '나은 열료 알려줘', 'fuel'
    yield '앞착이랑 몇 초 차이야', 'ahead'


class AnticipatedPhoneticFamilyTests(unittest.TestCase):
    def test_generated_single_slots_preserve_expected_subject_and_metric(self):
        for raw, expected in positives():
            for game in ('iracing', 'lmu'):
                with self.subTest(raw=raw, game=game):
                    result = classify(raw, game)
                    self.assertEqual(result['topic'], expected)
                    self.assertTrue(result['corrections'])
                    self.assertIsNone(pit.parse(raw))

    def test_two_independent_slots_are_composed_without_nearest_question_search(self):
        for target in FRONT+REAR:
            for metric in ('간겹', '강격', '간결', '시간자'):
                raw=target+' '+metric+' 알려주세요'
                with self.subTest(raw=raw):
                    result=classify(raw)
                    self.assertEqual(result['topic'], 'ahead' if target in FRONT else 'behind')
                    self.assertEqual(len(result['corrections']), 2)
                    self.assertTrue(all(c['kind']=='anticipated_phonetic' for c in result['corrections']))
                    self.assertIsNone(pit.parse(raw))

    def test_confirmed_and_anticipated_slots_keep_distinct_provenance(self):
        for raw in ('이차랑 간겹', '기차랑 간겹', '귀차랑 간겹', '사랑 간겹'):
            result=classify(raw)
            self.assertEqual(result['topic'], 'behind')
            self.assertEqual([c['kind'] for c in result['corrections']], ['context', 'anticipated_phonetic'])
            self.assertIn('사용자가 직접 확인', result['corrections'][0]['reason'])
            self.assertIn('미관측 예상 발음', result['corrections'][1]['reason'])
        for raw in ('귀차와 간격', '이차와 간격', '디차 간격', '연뇨로 몇 바퀴 갈 수 있어'):
            result=classify(raw)
            self.assertTrue(result['topic'])
            self.assertTrue(all(c['kind']=='anticipated_phonetic' for c in result['corrections']))
        observed=classify('앞착 간겹')['corrections']
        self.assertIn('기존 로그 관측 단어', observed[0]['reason'])
        self.assertIn('미관측 예상 발음', observed[1]['reason'])

    def test_raw_boundaries_are_not_erased_by_successful_candidate_words(self):
        for raw, _ in positives():
            for guarded in ('어제 '+raw, raw+' 말하지 마', raw+' 취소', raw+' 그리고 순위',
                            raw+' 7리터 설정', '피트 '+raw):
                with self.subTest(raw=guarded):
                    self.assertIsNone(classify(guarded)['topic'])
                    self.assertFalse((pit.parse(guarded) or {}).get('calls'))

    def test_damaged_rival_never_falls_back_to_player_fuel_best_or_last(self):
        for target in FRONT+REAR:
            for suffix in (' 연료 얼마나 남았어', ' 연뇨 얼마나 남았어', ' 베스트 랩타임'):
                with self.subTest(target=target, suffix=suffix):
                    self.assertIsNone(classify(target+suffix)['topic'])
            if target in REAR:
                self.assertIsNone(classify(target+' 방금 랩타임')['topic'])
            for explicit in ('앞차 ', '뒤차 '):
                self.assertIsNone(classify(explicit+target+' 간격')['topic'])
        for target in ('이차랑','기차랑','귀차랑','사랑'):
            self.assertIsNone(classify(target+' 직전 랩 시간차')['topic'])

    def test_temporal_mixed_metric_and_too_many_slots_are_withheld(self):
        for raw in ('앞차 지난 랩 간겹', '앞차 지난 랩 강격', '앞차 지난 랩 간결',
                    '뒤차 다음 랩 간격', '다음 렙타임', '다음 랩타인', '내일 배스트랩',
                    '압짜 간겹 시간자', '압짜 앞짜 간격', '디차 뒤짜 간격',
                    '남은 연뇨 현재 수니', '내 배스트랩 지난 랩타인', '이랑 시간차',
                    '차랑 거리', '드랩은', '스트랩 알려줘'):
            with self.subTest(raw=raw):
                self.assertIsNone(classify(raw)['topic'])
                self.assertFalse((pit.parse(raw) or {}).get('calls'))

    def test_everyday_homophones_are_not_racing_facts(self):
        for raw in ('사랑해요', '첫사랑 거리', '순이 학교 어디야', '수니 생일 언제야',
                    '강의 수위 알려줘', '태풍 수위가 올라가', '기차랑 여행',
                    '전기차랑 거리', '연뇨 검사 결과', '앞짜리 좌석 바꿔줘'):
            with self.subTest(raw=raw):
                self.assertIsNone(classify(raw)['topic'])
                self.assertFalse((pit.parse(raw) or {}).get('calls'))

    def test_question_quantity_repair_never_guesses_numeric_units_or_a_command(self):
        for raw in ('연료 7니터 넣어야 할까', '피트 연료 7니터 설정', '피트 급유 시니터',
                    '피트 연료 몇니터 설정', '연료 몇니터 넣지 말아야 할까',
                    '앞차 연료 몇니터 넣어야 돼', '연료 몇니터 그리고 순위',
                    '잠은 열료 알려줘 취소', '뒤차 잠은 열료 알려줘',
                    '앞착이랑 뒤차 몇 초 차이야', '랩타인이랑 현재 수니'):
            with self.subTest(raw=raw):
                self.assertIsNone(classify(raw)['topic'])
                self.assertFalse((pit.parse(raw) or {}).get('calls'))


if __name__=='__main__':
    unittest.main()
