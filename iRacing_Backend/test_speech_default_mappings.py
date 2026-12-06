from pathlib import Path
import tempfile
import unittest

from local_question_intents import classify
from personal_speech_mappings import PersonalSpeechMappings
from speech_default_mappings import DEFAULTS


class DefaultMappingsTests(unittest.TestCase):
    def test_all_promoted_examples_work_without_a_private_dictionary(self):
        examples = [
            ('피트 연료 시보리터.', 'fuel_set'), ('키트 슬리 타이어 교체.', 'tires_set'),
            ('키트 슬립 타이이어로 교체.', 'tires_set'), ('피트 연료 시5 리터 주유.', 'fuel_set'),
            ('피트 급유 취소소.', 'clear_fuel'), ('히트 레이 타이어로 교체!', 'tires_set'),
            ('피트 타이어 교체체취.', 'tires_set'), ('피트 타이이어 교체취.', 'clear_tires'),
            ('현재 패스트랩은.', 'best'), ('베스트랩븐.', 'best'),
            ('스트랩 알려줘.', 'best'), ('피트 타이어 교체취.', 'clear_tires'),
            ('밥찰랑 거리.', 'ahead'),
            ('에스트랩.', 'best'), ('피트 시버리터 주유.', 'fuel_set'),
            ('기차와의 거리.', 'behind'), ('트 타이어 교체취.', 'clear_tires'),
        ]
        self.assertEqual(len(DEFAULTS), len(examples))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'absent.sqlite3'; mappings = PersonalSpeechMappings(path)
            for text, target in examples:
                with self.subTest(text=text):
                    result = mappings.classify(text, 'iracing')
                    self.assertEqual(result.get('topic') or result.get('command',{}).get('id'), target)
                    self.assertEqual(result['builtin_mapping']['status'], 'applied')
                    self.assertNotIn('personal_mapping', result)
                    self.assertTrue(all(change['kind'] == 'builtin' or change['kind'] in ('context','anticipated_phonetic','synonym')
                                        for change in result['corrections']))
            self.assertFalse(path.exists())

    def test_personal_rule_overrides_default_and_delete_restores_default(self):
        with tempfile.TemporaryDirectory() as folder:
            mappings = PersonalSpeechMappings(Path(folder)/'personal.sqlite3')
            saved = mappings.save(source='시5', replacement='십육', game='both', example='피트 급유 시5 리터',
                                  example_game='iracing', revision=0)
            self.assertEqual(mappings.classify('피트 급유 시5 리터','iracing')['command']['fuel'],16)
            mappings.delete(saved['mappings'][0]['id'],1)
            result=mappings.classify('피트 급유 시5 리터','iracing')
            self.assertEqual(result['command']['fuel'],15)
            self.assertEqual(result['builtin_mapping']['status'],'applied')

    def test_pit_defaults_do_not_rewrite_slip_or_race_questions(self):
        with tempfile.TemporaryDirectory() as folder:
            mappings=PersonalSpeechMappings(Path(folder)/'absent.sqlite3')
            for text in ('방금 코너 슬립 어땠어','레이스 상황 보고','슬립 각도 알려줘'):
                self.assertEqual(mappings.classify(text,'iracing'),classify(text,'iracing'))
            for text in ('피트 급유 시6 리터','피트 타이어 교체취 하지마','피트 급유 시5 리터 그리고 타이어 교체'):
                result=mappings.classify(text,'iracing')
                self.assertNotIn('command',result)
                self.assertIsNone(result['topic'])

    def test_identical_saved_rule_keeps_its_id_and_inherits_the_default_command_context(self):
        with tempfile.TemporaryDirectory() as folder:
            mappings=PersonalSpeechMappings(Path(folder)/'personal.sqlite3')
            saved=mappings.save(source='슬립',replacement='슬릭',game='both',
                                example='피트 슬립 타이어 교체',example_game='iracing',revision=0)
            result=mappings.classify('피트 슬립 타이어 교체','iracing')
            self.assertEqual(result['personal_mapping']['ids'],[saved['mappings'][0]['id']])
            self.assertEqual(mappings.classify('방금 코너 슬립 어땠어','iracing'),
                             classify('방금 코너 슬립 어땠어','iracing'))
