"""User-selected log026 phrases; preserve full-clause and command boundaries."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from local_question_intents import classify
from personal_speech_mappings import PersonalSpeechMappings
import pit_voice_commands as pit
import test_local_speech as fixtures


class SelectedMappingTests(unittest.TestCase):
    def test_five_selected_phrases_work_without_private_dictionary_or_writes(self):
        cases=[('에스트랩.','best'),('피트 시버리터 주유.','fuel_set'),
               ('기차와의 거리.','behind'),('다음은 열료.','fuel'),
               ('트 타이어 교체취.','clear_tires')]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'absent.sqlite3';store=PersonalSpeechMappings(path)
            for game in ('iracing','lmu'):
                for text,target in cases:
                    with self.subTest(game=game,text=text):
                        result=store.classify(text,game)
                        self.assertEqual(result.get('topic') or (result.get('command') or {}).get('id'),target)
                        self.assertTrue(result['corrections'])
                        if target=='fuel_set':self.assertEqual(result['command']['fuel'],15)
                        if target=='clear_tires':self.assertEqual(result['command']['wanted'],0)
            self.assertFalse(path.exists())

    def test_whole_phrase_rules_accept_spacing_and_terminal_punctuation(self):
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'absent.sqlite3')
            for text in ('기차와의거리','  기 차 와 의 거 리?! '):
                with self.subTest(text=text):self.assertEqual(store.classify(text,'iracing')['topic'],'behind')
            for text in ('트타이어교체취','  트 타 이 어 교 체 취! '):
                with self.subTest(text=text):self.assertEqual(store.classify(text,'iracing')['command']['id'],'clear_tires')

    def test_missing_pit_prefix_is_authorized_only_for_the_selected_whole_phrase(self):
        blocked=['타이어 교체.','타이이어 교체체취.','트 타이어 교체.',
                 '트 타이어 교체취 하지마','트 타이어 교체취 그리고 급유 15리터',
                 '앞차 트 타이어 교체취','트 타이어 교체취 15리터',
                 '트 타이어 교체취 레인','트 타이어 교체취啊','트 타이어 교체취소',
                 '트 타이어 교체취 아니야','트 연료 시버리터 주유',
                 '트 타이어 교체취?','트 타이어 교체취?!']
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'absent.sqlite3')
            for text in blocked:
                with self.subTest(text=text):
                    result=store.classify(text,'iracing')
                    self.assertNotIn('command',result)
                    self.assertIsNone(result['topic'])

    def test_selected_train_question_does_not_consume_unrelated_or_opposite_subjects(self):
        blocked=['앞차 기차와의 거리','기차와의 거리 그리고 순위','기차와의 거리 말하지마',
                 '기차와의 거리 15미터','전기차와의 거리','기차와의 거리 시간표',
                 '기차와의 거리啊','피트 기차와의 거리']
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'absent.sqlite3')
            for text in blocked:
                with self.subTest(text=text):self.assertIsNone(store.classify(text,'iracing')['topic'])

    def test_selected_fuel_phrase_does_not_relax_time_subject_number_or_negation_guards(self):
        for game in ('iracing','lmu'):
            self.assertEqual(classify('다음은 열료.',game)['topic'],'fuel')
            for text in ('다음은 열료 15리터','앞차 다음은 열료','다음은 열료 말하지마',
                         '다음은 열료 그리고 순위',
                         '다음 랩 기록 알려줘','다음은 열료 없어'):
                with self.subTest(game=game,text=text):self.assertIsNone(classify(text,game)['topic'])
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'absent.sqlite3')
            with self.assertRaises(ValueError):
                store.preview(source='다음',replacement='남은',game='both',
                    example='다음은 열료',example_game='iracing')

    def test_new_defaults_keep_personal_overrides_and_unselected_meanings(self):
        with tempfile.TemporaryDirectory() as folder:
            store=PersonalSpeechMappings(Path(folder)/'personal.sqlite3')
            store.save(source='시버리터',replacement='십육리터',game='both',
                       example='피트 시버리터 주유.',example_game='iracing',revision=0)
            self.assertEqual(store.classify('피트 시버리터 주유.','iracing')['command']['fuel'],16)
            result=store.classify('평균례.','iracing')
            self.assertIsNone(result['topic'])
            for text in ('방금 코너 슬립 어땠어','레이스 상황 보고','슬립 각도 알려줘'):
                self.assertEqual(store.classify(text,'iracing'),classify(text,'iracing'))


class SelectedMappingServiceTests(unittest.IsolatedAsyncioTestCase):
    setUp=fixtures.QuestionTests.setUp

    async def test_selected_questions_preserve_original_and_never_execute_pit_commands(self):
        for index,(text,topic) in enumerate((('에스트랩.','best'),('기차와의 거리.','behind'),('다음은 열료.','fuel'))):
            with patch('pit_voice_commands.execute') as execute,patch('pit_voice_commands.send_sdk') as send:
                response=await self.service.ask(fixtures.LocalQuestion(owner='test-owner',capture_id=f'log026-{index}',text=text))
                note=response['note'];detail=note['context']['local_question']
                self.assertEqual(note['text'],text)
                self.assertEqual(detail['topic'],topic)
                self.assertTrue(detail['corrections'])
                execute.assert_not_called();send.assert_not_called()

    async def test_selected_commands_still_require_the_pit_command_switch(self):
        for index,text in enumerate(('피트 시버리터 주유.','트 타이어 교체취.')):
            with patch('pit_voice_commands.execute') as execute,patch('pit_voice_commands.send_sdk') as send:
                response=await self.service.ask(fixtures.LocalQuestion(owner='test-owner',capture_id=f'disabled-{index}',
                    text=text,speak=False,allow_pit_commands=False))
                self.assertEqual(response['command_result']['result'],'command_disabled')
                self.assertEqual(response['note']['text'],text)
                execute.assert_not_called();send.assert_not_called()

    async def test_selected_commands_do_not_enable_lmu_game_control(self):
        self.context['game']='lmu'
        self.live.game='lmu'
        for index,text in enumerate(('피트 시버리터 주유.','트 타이어 교체취.')):
            with patch('pit_voice_commands.execute') as execute,patch('pit_voice_commands.send_sdk') as send:
                response=await self.service.ask(fixtures.LocalQuestion(owner='test-owner',capture_id=f'lmu-{index}',
                    text=text,speak=False,allow_pit_commands=True))
                self.assertEqual(response['command_result']['result'],'command_blocked')
                execute.assert_not_called();send.assert_not_called()

    async def test_selected_commands_preserve_pending_receipts_and_duplicate_protection(self):
        self.context['game']='iracing';self.live.game='iracing'
        self.context['snapshot'].update(on_track=True,is_replay=False)
        for index,text in enumerate(('피트 시버리터 주유.','트 타이어 교체취.')):
            capture=f'allowed-{index}'
            def fake_execute(command,*args):
                detail=self.store.get(capture)['context']['local_question']
                self.assertEqual(detail['result'],'command_pending')
                self.assertEqual(detail['builtin_mapping']['status'],'applied')
                return dict(result='command_applied',sent=[list(call) for call in command['calls']],message='QA')
            with patch('pit_voice_commands.execute',side_effect=fake_execute) as execute,patch('pit_voice_commands.send_sdk') as send:
                payload=fixtures.LocalQuestion(owner='test-owner',capture_id=capture,text=text,speak=False,allow_pit_commands=True)
                response=await self.service.ask(payload)
                self.assertEqual(response['command_result']['result'],'command_applied')
                self.assertTrue((await self.service.ask(payload))['reused'])
                execute.assert_called_once();send.assert_not_called()


if __name__=='__main__':unittest.main()
