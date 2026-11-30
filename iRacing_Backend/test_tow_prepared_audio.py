"""Tow countdowns must not request synthesis or speak stale seconds."""
import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from radio_audio import CALLS
from voice_coach import register_voice_routes
import test_race_radio


class TowPreparedAudioTests(unittest.TestCase):
    setUp = test_race_radio.RadioRouteTests.setUp

    def tow(self, seconds):
        self.now[0] += .1
        self.sample.update(session_time=1.1, on_pit_road=True, tow_time_s=0.)
        self.live.ingest({}, self.sample)
        self.now[0] += .1
        self.sample.update(session_time=1.2, tow_time_s=seconds)
        self.live.ingest({}, self.sample)
        return next(e for e in self.live.radio.pending if e['key'] == 'tow')['id']

    def test_tow_uses_existing_neutral_recording_and_never_synthesizes(self):
        for seconds in (1., 45., 379., 2000.):
            with self.subTest(seconds=seconds):
                self.setUp()
                identifier = self.tow(seconds)
                role, wording = CALLS['tow']
                path = self.coach.fixed_audio.path(role, wording)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'ID3' + b'x' * 500)
                with TestClient(self.app) as client:
                    result = client.post(f'/api/live-coach/spotter/radio/{identifier}/render').json()
                self.assertEqual(result['event']['spoken_text'], wording)
                self.assertIn(str(round(seconds)), result['event']['text'])
                self.assertTrue(result['event']['prepared_only'])
                self.speech.synthesize.assert_not_called()

    def test_missing_tow_recording_is_immediate_and_does_not_synthesize(self):
        identifier = self.tow(379.)
        with TestClient(self.app) as client:
            result = client.post(f'/api/live-coach/spotter/radio/{identifier}/render').json()
        self.assertEqual(result, {'event': None, 'missing_prepared_audio': True})
        self.speech.synthesize.assert_not_called()

    def test_latest_tow_seconds_update_screen_without_changing_spoken_recording(self):
        identifier = self.tow(379.)
        before = self.live.radio.get(identifier, self.now[0])
        self.now[0] += .1
        self.sample.update(session_time=1.3, tow_time_s=374.)
        self.live.ingest({}, self.sample)
        current = self.live.radio.get(identifier, self.now[0])
        self.assertIn('374', current['text'])
        self.assertNotIn('379', current['text'])
        self.assertEqual(current['spoken_text'], before['spoken_text'])

    def test_end_of_tow_while_reading_discards_prepared_audio(self):
        identifier = self.tow(45.)
        def read(*args):
            self.now[0] += .1
            self.sample.update(session_time=1.3, tow_time_s=0.)
            self.live.ingest({}, self.sample)
            return base64.b64encode(b'ID3' + b'x'*500).decode()
        with patch.object(self.coach.fixed_audio, 'cached', return_value=True), \
             patch.object(self.coach.fixed_audio, 'read_prepared', side_effect=read), TestClient(self.app) as client:
            self.assertEqual(client.post(f'/api/live-coach/spotter/radio/{identifier}/render').json(), {'event': None})
        self.speech.synthesize.assert_not_called()

    def test_tow_does_not_wait_for_cloud_question(self):
        identifier = self.tow(379.)
        app = SimpleNamespace(include_router=lambda router: setattr(app, 'routes', router.routes))
        register_voice_routes(app, self.coach, None, None, None, None)
        endpoint = next(r.endpoint for r in app.routes if r.path.endswith('/radio/{identifier}/render'))
        async def during_question():
            async with self.coach.cloud_lock:
                return await asyncio.wait_for(endpoint(identifier), .5)
        with patch.object(self.coach.fixed_audio, 'cached', return_value=True), \
             patch.object(self.coach.fixed_audio, 'read_prepared', return_value='prepared'):
            result = asyncio.run(during_question())
        self.assertEqual(result['audio_base64'], 'prepared')
        self.speech.synthesize.assert_not_called()
