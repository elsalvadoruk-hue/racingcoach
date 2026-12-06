"""Frozen sample ingest -> worker -> live context -> question -> exported note."""
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from live_telemetry import LiveTelemetry
from local_speech import LocalQuestion, LocalQuestions
from radio_buttons import ButtonRadio
from voice_notes import VoiceNoteStore
from test_slip_live_passes import IDENTITY, CORNERS, SETUP, sample


class LiveQuestionIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = 1700000100.
        self.live = LiveTelemetry(clock=lambda:self.now)
        self.addCleanup(self.live.stop)
        self.live.corners.lookup = lambda _:deepcopy(CORNERS)
        self.live._slip_setup = deepcopy(SETUP)
        self.live.driving_learning.slip_shadow.path = Path(self.folder.name)/'shadow.json'
        self.store = VoiceNoteStore(Path(self.folder.name)/'voice.db')
        self.coach = SimpleNamespace(live=self.live, store=self.store, app_version='2.6.5',
                                    capture_context=lambda _:self.live.context(include_recent=False))
        self.buttons = ButtonRadio(self.coach)
        self.buttons.read_clip = lambda *args:'prepared-neutral'
        self.runtime = SimpleNamespace(owner='isolated', model='base', heartbeat=lambda _:None)
        self.service = LocalQuestions(self.coach, self.buttons, self.runtime)
        consent = patch('local_speech.require_logs', return_value=1000.)
        consent.start(); self.addCleanup(consent.stop)
        clock = patch('slip_question.time.time', side_effect=lambda:self.now)
        clock.start(); self.addCleanup(clock.stop)

    def feed(self, first, last):
        for index in range(first, last+1):
            frame = sample(index, lap=1+index//400, pct=index%400/400)
            self.now = 1700000000.+frame['session_time']
            # Session metadata normally arrives through read_race from the SDK.
            self.live.radio.metadata['track_length_m'] = 1000.
            with patch('driving_service.time.monotonic', return_value=frame['session_time']+1000):
                self.live.ingest(IDENTITY, frame)
            self.live.driving_learning.slip_queue.join()

    async def ask(self, capture='integration'):
        return await self.service.ask(LocalQuestion(owner='isolated',capture_id=capture,
                                                    text='방금 코너 어땠어?',allow_pit_commands=True))

    async def test_actual_live_worker_values_reach_fixed_answer_and_export_without_command(self):
        self.feed(0, 370)
        current = self.live.context(include_recent=False)
        packet = current['slip_question']
        self.assertIsNotNone(packet)
        self.assertEqual(packet['run_id'], current['snapshot']['run_id'])
        with patch('pit_voice_commands.execute') as execute, patch('pit_voice_commands.send_sdk') as sdk, \
             patch.object(self.buttons,'read_clip',return_value='prepared') as audio:
            reply = await self.ask()
        note = reply['note']; detail = note['context']['local_question']
        self.assertEqual(detail['result'], 'prepared')
        self.assertEqual(detail['topic'], 'slip_recent')
        for observed in packet['observations']:
            self.assertIn(f"{observed['peak_deg']:.1f}도", note['reply'])
        self.assertIn('이전 정상 통과 기준은 아직 없습니다', note['reply'])
        self.assertIn('검증 전', note['reply'])
        self.assertEqual(reply['audio_parts'],['prepared']); self.assertEqual(reply['spoken_text'],'방금 코너. 관측값 화면 표시.')
        self.assertFalse(detail['answer_facts']['comparison_eligible'])
        audio.assert_called_once_with('slip_recent_observation','coach','방금 코너. 관측값 화면 표시.'); execute.assert_not_called(); sdk.assert_not_called()
        from speech_diagnostics import batch
        exported = batch(self.store,{'given_at':1000},{},self.now+100,'2.6.5')
        with zipfile.ZipFile(io.BytesIO(exported['data'])) as archive:
            rows = [json.loads(line) for line in archive.read('local-speech.jsonl').decode().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['recognition']['answer_facts'], detail['answer_facts'])
        self.assertFalse(rows[0]['command']['calls'])

    async def test_next_corner_or_lap_does_not_answer_retained_completed_packet(self):
        self.feed(0,370)
        self.assertIsNotNone(self.live.context(include_recent=False)['slip_question'])
        self.feed(371,401)
        reply = await self.ask('lap-changed')
        self.assertEqual(reply['note']['context']['local_question']['result'],'data_unavailable')
        self.assertNotIn('도',reply['note']['reply'])
        self.assertFalse(reply['note']['context']['local_question']['answer_facts'])

    async def test_source_gap_or_stale_sample_never_answers_old_numbers(self):
        self.feed(0,370)
        self.now += 1.01
        reply = await self.ask('stale-sample')
        self.assertEqual(reply['note']['context']['local_question']['result'],'data_unavailable')
        self.assertIn('최신 주행 표본',reply['warning'])
        self.now -= 1.01
        self.feed(378,379)
        reply = await self.ask('gap')
        self.assertFalse(reply['note']['context']['local_question']['answer_facts'])
        self.assertNotIn('도',reply['note']['reply'])

    async def test_short_gap_after_corner_preserves_its_measured_answer(self):
        self.feed(0,370)
        self.feed(374,375)
        reply=await self.ask('local-gap')
        self.assertTrue(reply['note']['context']['local_question']['answer_facts'])
        self.assertIn('도',reply['note']['reply'])


if __name__ == '__main__':unittest.main()
