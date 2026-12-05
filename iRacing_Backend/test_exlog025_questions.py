"""Recorded log025 phrases and independent subject/action boundaries."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from local_question_intents import classify
from local_question_dialogue import Dialogue
from personal_speech_mappings import PersonalSpeechMappings
import pit_voice_commands as pit
import test_local_speech as fixtures


class Log025QuestionTests(unittest.TestCase):
    def test_recorded_phonetic_questions_have_one_whole_clause_meaning(self):
        cases={'만주까지 연료 충분해.':'fuel_finish','아아 완주까지 열려 충해.':'fuel_finish',
               '방금넥타일.':'last','열료 면 남 았 어?':'fuel'}
        for game in ('iracing','lmu'):
            for text,topic in cases.items():
                with self.subTest(game=game,text=text):
                    answer=classify(text,game)
                    self.assertEqual(answer['topic'],topic)
                    self.assertTrue(answer['corrections'])
                    self.assertIsNone(pit.parse(text))

    def test_phonetic_candidates_do_not_erase_rivals_negation_actions_or_numbers(self):
        cases=['앞차 만주까지 연료 충분해','만주까지 연료 충분해 말하지마',
               '만주까지 연료 충분해 그리고 내 순위','만주까지 연료 15리터 충분해',
               '피트 만주까지 연료 충분해','방금 넥타일 샀어','넥타일 가격 알려줘',
               '뒤차 방금넥타일','안주까지 별로려 충해','연료 러시아','인시던트 러시아']
        for game in ('iracing','lmu'):
            for text in cases:
                with self.subTest(game=game,text=text):self.assertIsNone(classify(text,game)['topic'])

    def test_lap_record_fragments_request_confirmation_and_allow_best_correction(self):
        for game in ('iracing','lmu'):
            for text in ('랩 기록.','내 기록.'):
                d=Dialogue(lambda:100);scope=('owner',game,'run',7)
                q,meta=d.interpret(text,classify(text,game),scope,context={})
                self.assertEqual(q['reason'],'clarification_needed')
                self.assertIsNone(q['topic'])
                self.assertIn('best',q['choices'])
                token=d.offer(scope,'capture','last',prompt=q['prompt'],choices=q['choices'])['id']
                d.ready(scope,token)
                answer,meta=d.interpret('베스트랩',classify('베스트랩',game),scope,dialogue_id=token,capture_id='next',context={})
                self.assertEqual(answer['topic'],'best')
        for text in ('앞차 기록','어제 내 기록','내 기록 말하지마','랩 키로'):
            q,_=Dialogue().interpret(text,classify(text),('owner','iracing','run',7))
            self.assertNotEqual(q.get('reason'),'clarification_needed')

    def test_explicit_fuel_quantity_mapping_can_save_edit_and_apply_without_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'mapping.sqlite3')
            for game in ('iracing','lmu'):
                body=dict(source='열료면남았어',replacement='연료 몇 남았어',game=game,
                          example='열료 면 남 았 어?',example_game=game)
                preview=store.preview(**body)
                self.assertEqual(preview['topic'],'fuel')
                saved=store.save(**body,revision=store.snapshot()['revision'])
                self.assertEqual(store.classify(body['example'],game)['personal_mapping']['status'],'applied')
                self.assertEqual(saved['revision'],store.snapshot()['revision'])
            for text in ('앞차 연료 몇 남았어','연료 몇 남았어 말하지마','연료 몇 남았어 그리고 순위'):
                self.assertIsNone(classify(text)['topic'])


class Log025ServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp=fixtures.QuestionTests.setUp

    async def test_recorded_phrases_keep_original_and_mapping_evidence_without_sdk(self):
        for index,(text,topic) in enumerate((('만주까지 연료 충분해.','fuel_finish'),
                ('아아 완주까지 열려 충해.','fuel_finish'),('방금넥타일.','last'),('열료 면 남 았 어?','fuel'))):
            with patch('pit_voice_commands.execute') as execute,patch('pit_voice_commands.send_sdk') as send:
                result=await self.service.ask(fixtures.LocalQuestion(owner='test-owner',capture_id=f'log025-{index}',text=text))
                note=result['note'];detail=note['context']['local_question']
                self.assertEqual(note['text'],text)
                self.assertEqual(detail['topic'],topic)
                self.assertTrue(detail['corrections'])
                execute.assert_not_called();send.assert_not_called()
