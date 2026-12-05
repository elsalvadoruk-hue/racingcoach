"""Personal corrections preserve explicit meaning and use existing command guards."""
import tempfile
from pathlib import Path
import unittest

from personal_speech_mappings import PersonalSpeechMappings, apply_mappings
from local_question_intents import classify


def rule(source='궈차랑', replacement='뒷차랑', **extra):
    return dict(id='one', source=source, replacement=replacement, game='both', **extra)


class PersonalMappingTests(unittest.TestCase):
    def test_correction_does_not_match_inside_its_own_replacement(self):
        for source, replacement, texts in [
            ('스트랩', '베스트랩', ['베스트랩.', '베스트랩 알려줘.', '베 스트 랩 알려줘.']),
            ('베스트', '베스트랩', ['베스트랩 알려줘.']),
            ('스트', '베스트랩', ['베스트랩 알려줘.']),
        ]:
            for text in texts:
                with self.subTest(source=source, text=text):
                    self.assertEqual(apply_mappings(text, 'iracing', [rule(source, replacement)], 1),
                                     classify(text, 'iracing'))
        self.assertEqual(apply_mappings('스트랩 알려줘.', 'iracing',
                         [rule('스트랩', '베스트랩')], 1)['personal_mapping']['status'], 'applied')
        # A completed spelling elsewhere must not suppress this typo's correction.
        mixed = apply_mappings('베스트랩 그리고 스트랩 알려줘.', 'iracing',
                               [rule('스트랩', '베스트랩')], 1)
        self.assertEqual(mixed['personal_mapping']['status'], 'withheld')

    def test_partial_correction_exposes_preview_without_applying_incomplete_command(self):
        result = apply_mappings('피트 타이이어 교체취.', 'iracing', [rule('교체취', '교체 취소')], 1)
        self.assertEqual(result['personal_mapping']['status'], 'withheld')
        self.assertEqual(result['mapping_preview_text'], '피트 타이이어 교체 취소.')
        self.assertEqual(result['normalized_text'], '피트 타이이어 교체취.')
        self.assertNotIn('command', result)
        self.assertIsNone(result['topic'])

    def test_explicit_command_mapping_keeps_complete_original_and_rejects_negated_or_compound_commands(self):
        rows = [rule('교체취', '교체 취소')]
        mapped = apply_mappings('히트 타이어 교체취.', 'iracing', rows, 1)
        self.assertEqual(mapped['command']['id'], 'clear_tires')
        self.assertEqual(mapped['personal_mapping']['status'], 'applied')
        for text in ['피트 타이어 교체 취소', '히트 타이어 교체취소.']:
            original = apply_mappings(text, 'iracing', rows, 1)
            self.assertEqual(original['command']['id'], 'clear_tires')
            self.assertNotIn('personal_mapping', original)
        for text in ['피트 타이어 교체취 하지마', '피트 타이어 교체취 그리고 급유 취소',
                     '타이어 교체취', '피트 타이어 교체취 할까?']:
            self.assertNotIn('command', apply_mappings(text, 'iracing', rows, 1))
        for source, replacement in [('시보', '십오'), ('15', '50'), ('리터', '퍼센트'), ('하지마', '해줘')]:
            self.assertEqual(PersonalSpeechMappings.validate(source, replacement, 'both')['source'], source)

        mapped = apply_mappings('피트 급유 시5 리터', 'iracing',
                                [rule('시5', '십오')], 1)
        self.assertEqual(mapped['command']['id'], 'fuel_set')
        self.assertEqual(mapped['command']['fuel'], 15)
        self.assertEqual(mapped['personal_mapping']['status'], 'applied')

    def test_cancel_command_is_recognized_without_a_mapping(self):
        for text, command_id in [('피트 급유 취소.', 'clear_fuel'),
                                 ('피트 타이어 교체 취소.', 'clear_tires'),
                                 ('피트 윈드실드 취소.', 'clear_windshield')]:
            result = apply_mappings(text, None, [], 0)
            self.assertEqual(result['command']['id'], command_id)

    def test_more_than_one_hundred_mappings_can_save_reload_and_apply(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'personal.sqlite3'
            store = PersonalSpeechMappings(path)
            for i in range(105):
                source = '궈' + chr(0xAC00+i)
                saved = store.save(source=source, replacement='뒤차', game='both',
                    example=source+' 거리', example_game='iracing', revision=i)
            self.assertEqual(len(saved['mappings']), 105)
            loaded = PersonalSpeechMappings(path)
            self.assertEqual(len(loaded.snapshot()['mappings']), 105)
            self.assertEqual(loaded.classify(source+' 거리', 'iracing')['topic'], 'behind')

    def test_new_spelling_generalizes_to_supported_questions_without_changing_raw(self):
        for text, topic in [('궈차랑 거리.', 'behind'), ('궈차랑 몇 초야?', 'behind')]:
            result = apply_mappings(text, 'iracing', [rule()], 4)
            self.assertEqual(result['topic'], topic)
            self.assertEqual(result['personal_mapping']['status'], 'applied')
            self.assertEqual(result['personal_mapping']['revision'], 4)
            self.assertEqual(result['corrections'][0]['kind'], 'personal')
            self.assertIn('뒤차', result['normalized_text'])

    def test_preserves_commands_negation_targets_time_and_literal_boundaries(self):
        for text in ['궈차랑 거리 말하지 마', '궈차랑 거리 그리고 연료',
                     '궈차랑 앞차 거리', '궈차랑 지난 랩타임', '궈차랑 연료 얼마야',
                     '피트 궈차랑 15리터 급유', '궈차랑 교체 취소', '궈차랑 시간표 거리']:
            with self.subTest(text=text):
                result = apply_mappings(text, 'iracing', [rule()], 1)
                self.assertNotEqual(result.get('personal_mapping', {}).get('status'), 'applied')
                self.assertIsNone(result['topic'])
        for source, target in [('앞차 거리', '뒤차 거리'), ('지난 랩타임', '내 베스트')]:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    PersonalSpeechMappings.validate(source, target, 'both')

    def test_explicit_numeric_unit_and_negative_mappings_save_reload_and_obey_command_limits(self):
        cases = [
            ('시5', '십오', '피트 연료 시5 리터 주유.', 'fuel_set', 15),
            ('5', '15', '피트 급유 5리터.', 'fuel_set', 15),
            ('미터', '리터', '피트 급유 15미터.', 'fuel_set', 15),
            ('하지마', '취소', '피트 급유 하지마.', 'clear_fuel', None),
            ('말하지 마', '알려줘', '뒤차 간격 말하지 마.', None, None),
        ]
        for source, replacement, text, command_id, fuel in cases:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as folder:
                store = PersonalSpeechMappings(Path(folder)/'mapping.sqlite3')
                saved = store.save(source=source, replacement=replacement, game='both',
                    example=text, example_game='iracing', revision=0)
                loaded = PersonalSpeechMappings(store.path).classify(text, 'iracing')
                self.assertEqual(loaded['personal_mapping']['status'], 'applied')
                self.assertEqual(loaded['personal_mapping']['ids'], [saved['mappings'][0]['id']])
                if command_id:
                    self.assertEqual(loaded['command']['id'], command_id)
                    self.assertEqual(loaded['command'].get('fuel'), fuel)
                else:
                    self.assertEqual(loaded['topic'], 'behind')
        for replacement in ('151', '0'):
            result = apply_mappings('피트 급유 시5 리터.', 'iracing', [rule('시5', replacement)], 1)
            self.assertEqual(result['personal_mapping']['status'], 'withheld')
            self.assertNotIn('command', result)

    def test_shorter_cancel_replacement_handles_every_supported_service(self):
        rows = [rule('취소소', '취소')]
        for subject, command_id in [('급유', 'clear_fuel'), ('타이어 교체', 'clear_tires'),
                                     ('빠른 수리', 'clear_repair'), ('윈드실드', 'clear_windshield'),
                                     ('전체', 'clear')]:
            with self.subTest(subject=subject):
                result = apply_mappings(f'피트 {subject} 취소소.', 'iracing', rows, 1)
                self.assertEqual(result['command']['id'], command_id)
                self.assertEqual(result['personal_mapping']['status'], 'applied')
                corrected = apply_mappings(f'피트 {subject} 취소.', 'iracing', rows, 1)
                self.assertEqual(corrected['command']['id'], command_id)
                self.assertNotIn('personal_mapping', corrected)

    def test_typo_mapping_does_not_consume_only_half_of_an_explicit_cancel_action(self):
        rows = [rule('교체체취', '교체해줘')]
        for text in ['피트 타이어 교체체 취소.', '히트 다이어 교체체 취소.']:
            result = apply_mappings(text, 'iracing', rows, 1)
            self.assertEqual(result['command']['id'], 'clear_tires')
            self.assertNotIn('personal_mapping', result)
        # An explicitly registered full cancellation phrase can still change.
        result = apply_mappings('피트 타이어 교체체 취소.', 'iracing',
                                 [rule('교체체취소', '교체해줘')], 1)
        self.assertEqual(result['command']['id'], 'tires_set')
        self.assertEqual(result['personal_mapping']['status'], 'applied')

    def test_no_cascade_or_regex_and_game_scope(self):
        rows = [rule('궈차랑', '새차랑'), dict(rule('새차랑', '뒷차랑'), id='two')]
        self.assertNotEqual(apply_mappings('궈차랑 거리', 'iracing', rows, 1).get('personal_mapping', {}).get('status'), 'applied')
        result = apply_mappings('궈차랑 거리', 'lmu', [dict(rule(), game='iracing')], 1)
        self.assertEqual(result, classify('궈차랑 거리', 'lmu'))
        with self.assertRaises(ValueError):
            PersonalSpeechMappings.validate('.*', '뒤차', 'both')

    def test_two_different_words_and_longest_phrase(self):
        rows = [rule(), dict(rule('거림', '거리'), id='two')]
        self.assertEqual(apply_mappings('궈차랑 거림', 'iracing', rows, 1)['topic'], 'behind')
        rows.append(dict(rule('궈차랑 거림', '뒤차 간격'), id='phrase'))
        result = apply_mappings('궈차랑 거림', 'iracing', rows, 2)
        self.assertEqual(result['personal_mapping']['ids'], ['phrase'])

    def test_save_reload_edit_delete_and_stale_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'personal.sqlite3'
            store = PersonalSpeechMappings(path)
            self.assertEqual(store.snapshot(), {'revision': 0, 'mappings': []})
            self.assertFalse(path.exists())
            saved = store.save(source='궈차랑', replacement='뒷차랑', game='both',
                               example='궈차랑 거리', example_game='iracing', revision=0)
            self.assertEqual(saved['revision'], 1)
            other = PersonalSpeechMappings(path)
            self.assertEqual(other.classify('궈차랑 거리', 'iracing')['topic'], 'behind')
            with self.assertRaises(ValueError):
                other.delete(saved['mappings'][0]['id'], 0)
            row = saved['mappings'][0]
            edited = other.save(source='궈차랑', replacement='뒤차랑', game='both',
                                example='궈차랑 거리', example_game='iracing', revision=1, mapping_id=row['id'])
            self.assertEqual(edited['revision'], 2)
            self.assertEqual(store.snapshot(), edited)
            other.delete(row['id'], 2)
            self.assertEqual(store.classify('궈차랑 거리', 'iracing'), classify('궈차랑 거리', 'iracing'))

    def test_invalid_example_and_duplicate_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PersonalSpeechMappings(Path(folder) / 'personal.sqlite3')
            kwargs = dict(source='궈차랑', replacement='뒷차랑', game='both', example='궈차랑 거리',
                          example_game='iracing', revision=0)
            with self.assertRaises(ValueError):
                store.save(**dict(kwargs, example='궈차랑 교체 취소'))
            self.assertEqual(store.snapshot(), {'revision': 0, 'mappings': []})
            saved = store.save(**kwargs)
            with self.assertRaises(ValueError):
                store.save(**dict(kwargs, source='궈 차랑.', revision=1))
            self.assertEqual(store.snapshot(), saved)

    def test_game_specific_rule_and_literal_escaping(self):
        rows = [rule(), dict(rule(), id='game', game='lmu')]
        self.assertEqual(apply_mappings('궈차랑 거리', 'lmu', rows, 3)['personal_mapping']['ids'], ['game'])
        self.assertEqual(apply_mappings('궈차랑 거리', 'iracing', rows, 3)['personal_mapping']['ids'], ['one'])

    def test_multiple_instances_preserve_unrelated_changes(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'personal.sqlite3'
            def write(source):
                try:
                    return PersonalSpeechMappings(path).save(source=source,replacement='뒤차랑',game='both',
                        example=source+' 거리',example_game='iracing',revision=0)
                except ValueError:
                    return None
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(write, ['궈차랑','궈챠랑']))
            self.assertEqual(sum(result is not None for result in results), 1)
            self.assertEqual(len(PersonalSpeechMappings(path).snapshot()['mappings']), 1)


if __name__ == '__main__':
    unittest.main()
