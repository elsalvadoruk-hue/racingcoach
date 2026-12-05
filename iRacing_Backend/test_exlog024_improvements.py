"""Recorded-text regressions; temporary notes and prepared-audio mocks only."""
import unittest
import io
import json
import time
import zipfile
from unittest.mock import patch
import test_local_speech as fixtures
from local_speech import LocalQuestion
from local_question_intents import classify
from pit_voice_commands import parse
from radio_policy import TrackSpeechWindows, speech_ok, information_fits
from local_question_answers import missing_reason


class MissingAnswerTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def test_range_shortage_is_explained_and_audible_without_a_number(self):
        self.context['pit_wall'].update(fuel_laps=None, fuel_l=24, fuel_l_per_lap=None)
        with patch('pit_voice_commands.execute') as send:
            r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='shortage', text='연료 얼마나 갈 수 있지?'))
        detail = self.store.get('shortage')['context']['local_question']
        self.assertEqual(detail['result'], 'data_unavailable')
        self.assertTrue(detail['missing_data'])
        self.assertEqual(detail['missing_reasons'][0]['code'], 'fuel_consumption_missing')
        self.assertIn('소비', r['warning'])
        self.assertEqual(r['spoken_text'], '아직 데이터가 부족함.')
        self.assertTrue(r['audio_parts'])
        self.assertIsNone(r['dialogue'])
        self.assertEqual(self.store.get('shortage')['text'], '연료 얼마나 갈 수 있지?')
        send.assert_not_called()

    async def test_unavailable_audio_is_optional_and_never_synthesized(self):
        self.context['pit_wall']['fuel_laps'] = None
        self.buttons.read_clip = lambda *a: (_ for _ in ()).throw(FileNotFoundError())
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='absent', text='연료 얼마나 갈 수 있지?'))
        d = self.store.get('absent')['context']['local_question']
        self.assertEqual(d['result'], 'data_unavailable')
        self.assertTrue(d['missing_reasons'])
        self.assertTrue(d['missing_audio'])
        self.assertFalse(r['audio_parts'])
        self.assertEqual(r['spoken_text'], '')

    async def test_text_only_shortage_and_session_changed_during_audio_read(self):
        self.context['pit_wall']['fuel_laps'] = None
        with patch.object(self.buttons, 'read_clip') as read:
            r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='text', text='연료 얼마나 가', speak=False))
        read.assert_not_called()
        self.assertFalse(r['audio_parts'])
        self.assertIn('소비', r['warning'])
        def changed(*args):
            self.context['snapshot']['run_id'] = 'new-run'
            return 'prepared'
        self.buttons.read_clip = changed
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='stale', text='연료 얼마나 가'))
        self.assertEqual(r['note']['context']['local_question']['result'], 'stale')
        self.assertFalse(r['audio_parts'])
        self.assertFalse(r['spoken_text'])

    async def test_followup_shortage_is_neutral_and_guidance_clears_pending_confirmation(self):
        initial = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='parent', text='연료 얼마나 갈 수 있지?'))
        self.assertIsNotNone(initial['dialogue'])
        self.context['pit_wall']['fuel_laps'] = None
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='short-followup', text='다시 말해줘', dialogue_id=initial['dialogue']['id']))
        detail = r['note']['context']['local_question']
        self.assertEqual(detail['result'], 'data_unavailable')
        self.assertEqual(r['spoken_text'], '아직 데이터가 부족함.')
        self.assertNotIn('playback_check', detail)
        self.assertEqual(r['note']['reply_source'], 'LOCAL')
        initial = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='target-parent', text='차 간격 알려줘'))
        self.assertIsNotNone(self.service.dialogue.state)
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='target', text='2차 와의 간격 알려줘.', dialogue_id=initial['dialogue']['id']))
        self.assertIsNone(self.service.dialogue.state)
        self.assertIsNone(r['note']['context']['local_question']['topic'])
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='yes', text='응', dialogue_id=initial['dialogue']['id']))
        self.assertIsNone(r['note']['context']['local_question']['topic'])

    async def test_neutral_response_reads_existing_cache_only_and_respects_missing_custom_voice(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from radio_audio import RadioAudioCache
        from radio_buttons import ButtonRadio
        self.context['pit_wall']['fuel_laps'] = None
        synth = Mock()
        with patch.dict('os.environ', {'IRACING_RADIO_AUDIO_DIR': self.folder.name}):
            self.coach.fixed_audio = RadioAudioCache(synth, self.folder.name)
        self.coach.custom_packs = None
        cache = self.coach.fixed_audio
        path = cache.path('coach', '아직 데이터가 부족함.')
        path.write_bytes(b'fixture-audio' * 20)
        self.buttons.read_clip = ButtonRadio.read_clip.__get__(self.buttons)
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='cache', text='연료 얼마나 갈 수 있지?'))
        self.assertTrue(r['audio_parts'])
        self.coach.custom_packs = SimpleNamespace(selections={'coach': 'custom'}, is_builtin=lambda key: False, has=lambda *args: False)
        r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id='custom', text='연료 얼마나 갈 수 있지?'))
        self.assertFalse(r['audio_parts'])
        self.assertIn('음원 없음', r['warning'])
        synth.synthesize.assert_not_called()

    async def test_new_guidance_and_missing_reasons_survive_export_with_raw_words(self):
        from speech_diagnostics import batch
        self.context['pit_wall']['fuel_laps'] = None
        for key, text in [('missing', '연료 얼마나 갈 수 있지?'), ('unit', '피트40미터 주유.')]:
            await self.service.ask(LocalQuestion(owner='test-owner', capture_id=key, text=text))
        result = batch(self.store, {'given_at': 1000}, {}, time.time()+100, '2.6.5')
        with zipfile.ZipFile(io.BytesIO(result['data'])) as z:
            rows = [json.loads(s) for s in z.read('local-speech.jsonl').decode('utf8').splitlines()]
        self.assertEqual(rows[0]['text'], '연료 얼마나 갈 수 있지?')
        self.assertEqual(rows[0]['recognition']['missing_reasons'][0]['code'], 'fuel_consumption_missing')
        self.assertEqual(rows[0]['recognition']['result'], 'data_unavailable')
        self.assertEqual(rows[1]['text'], '피트40미터 주유.')
        self.assertEqual(rows[1]['recognition']['input_guidance'], {'kind': 'fuel_unit', 'version': 1})
        self.assertNotIn('test-owner', json.dumps(rows))

    async def test_target_and_unit_guidance_never_select_or_execute_a_command(self):
        for index, (raw, phrase) in enumerate([
            ('2차 와의 간격 알려줘.', '대상'),
            ('피트40미터 주유.', '리터'),
            ('히트 레이엔 타이 어로 바꿔 죠.', '타이어'),
            ('코팁트 사이 교체체취.', '전체'),
        ]):
            with self.subTest(raw=raw), patch('pit_voice_commands.execute') as send:
                r = await self.service.ask(LocalQuestion(owner='test-owner', capture_id=f'guidance-{index}',
                    text=raw, allow_pit_commands=True))
                detail = self.store.get(f'guidance-{index}')['context']['local_question']
                self.assertEqual(detail['result'], 'unsupported')
                self.assertIsNone(detail['topic'])
                self.assertIn(phrase, r['warning'])
                self.assertTrue(detail['input_guidance'])
                self.assertIsNone(r['dialogue'])
                self.assertIsNone(parse(raw))
                send.assert_not_called()


class BriefWindowTests(unittest.TestCase):
    def test_radio_view_and_engineer_use_the_same_brief_window(self):
        from race_radio import RaceRadio
        from race_engineer import RaceEngineer
        radio = RaceRadio()
        sample = dict(on_track=True, is_replay=False, on_pit_road=False, speed_mps=40,
            brake=0, throttle=1, steering_rad=.17, car_left_right=1, workload_in_s=0,
            brief_workload_in_s=10, speech_learned_laps=3, session_time=100, distance_pct=.5)
        radio.ingest(sample, 'synthetic', 1, {'session_type': 'Practice'})
        view = radio.view(1)
        self.assertTrue(view['brief_quiet'])
        self.assertFalse(view['quiet'])
        self.assertEqual(view['brief_workload_in_s'], 10)
        report = dict(key='approach', text='뒤차 접근.', engineer='race', priority=1)
        self.assertIsNotNone(RaceEngineer().select([report], sample, 'all', cached_audio=True, fit_audio=True))
        self.assertIsNone(RaceEngineer().select([report], {**sample, 'brief_workload_in_s': 1}, 'all', cached_audio=True, fit_audio=True))

    def train(self, lmu=False):
        model = TrackSpeechWindows()
        for lap in range(1, 4):
            for i in range(1000):
                s = dict(session_time=(lap-1)*100+i/10, lap_number=lap, distance_pct=i/1000,
                    on_track=True, is_replay=False, on_pit_road=False, car_left_right=1, speed_mps=40,
                    brake=0 if .1 <= i/1000 < .3 else .3, throttle=1, incidents=0,
                    steering_rad=None if lmu else .17, steering_lock_ratio=.06 if lmu else None)
                model.ingest(s)
        return model

    def test_brief_learning_matches_the_gate_and_preserves_strict_windows(self):
        for lmu in (False, True):
            model=self.train(lmu)
            s=dict(distance_pct=.15, speed_mps=40, brake=0, throttle=1, car_left_right=1,
                steering_rad=None if lmu else .17, steering_lock_ratio=.06 if lmu else None)
            view=model.view(s)
            self.assertEqual(view['workload_in_s'], 0)
            self.assertGreater(view['brief_workload_in_s'], 9)
            self.assertTrue(speech_ok({**s,**view}, brief=True))
            self.assertFalse(speech_ok({**s,**view}))
            self.assertTrue(information_fits({**s,**view}, 4, brief=True))
            self.assertFalse(information_fits({**s,**view}, 4))
            for patch in ({'brake':.1},{'throttle':.8},{'car_left_right':2},{'distance_pct':.299}):
                changed={**s,**patch};v=model.view(changed)
                self.assertFalse(speech_ok({**changed,**v}, brief=True))
            model.reset()
            self.assertIsNone(model.view(s)['brief_workload_in_s'])


class InputBoundaryTests(unittest.TestCase):
    def test_missing_evidence_does_not_invent_a_cause_or_confuse_audio_range(self):
        cases = [({}, 'fuel_level_missing'),
            ({'fuel_l': -1, 'fuel_l_per_lap': 2}, 'fuel_level_missing'),
            ({'fuel_l': 24, 'fuel_l_per_lap': None}, 'fuel_consumption_missing'),
            ({'fuel_l': 24, 'fuel_l_per_lap': float('nan')}, 'fuel_consumption_missing'),
            ({'fuel_l': 24, 'fuel_l_per_lap': 2}, 'measurement_missing'),
            ({'fuel_l': 24, 'fuel_l_per_lap': 2, 'fuel_laps': 201}, 'prepared_range_exceeded')]
        for pit, code in cases:
            self.assertEqual(missing_reason('fuel_range', {'pit_wall': pit})['code'], code)

    def test_guidance_does_not_override_negation_compounds_or_other_subjects(self):
        for text in ('2차 간격 말하지 마', '2차 간격 그리고 연료', '어제 2차 간격',
                     '피트40미터 주유하지 마', '피트40미터 주유 그리고 타이어 교체',
                     '피트에서 연료 몇 리터 넣으면 돼', '앞차 연료 얼마나 남았어'):
            with self.subTest(text=text):
                self.assertFalse(classify(text).get('input_guidance'))


class WindowDiagnosticsTests(unittest.TestCase):
    def test_budget_schema_and_actual_api_export(self):
        from pydantic import ValidationError
        from voice_coach import RadioWindowDiagnostics
        from test_radio_end_wait import QueueWaitTests
        window = dict(gate='brief', required_s=4., available_s=2., max_available_s=7., learned_laps=3)
        self.assertEqual(RadioWindowDiagnostics(**window).model_dump(), window)
        for change in ({'gate': 'device'}, {'required_s': float('inf')}, {'available_s': -1},
                       {'max_available_s': 121}, {'learned_laps': True}, {'learned_laps': 4}, {'device_id': 'private'}):
            with self.assertRaises(ValidationError):
                RadioWindowDiagnostics(**{**window, **change})
        fixture = QueueWaitTests()
        expected = {**fixture.waiting(), 'window': window}
        with patch.object(fixture, 'waiting', return_value=expected):
            fixture.test_actual_api_store_and_export_preserve_waiting_and_legacy_rows()
