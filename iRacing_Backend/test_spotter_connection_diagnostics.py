"""Bounded connection facts survive the real radio API/store/export; no game access."""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import session_log
import voice_coach
from voice_notes import VoiceNoteStore


class SpotterConnectionDiagnosticsTests(unittest.TestCase):
    def facts(self, **patches):
        return dict(scope='SPOTTER_CONNECTION', trigger='inactive_frame', outage_ms=3200,
                    frame_age_ms=100, socket_state=1, reconnects=0, health_result='live',
                    health_elapsed_ms=120, health_http_status=200, health_sample_age_s=.02,
                    health_game_matches=True, health_run_matches=True, **patches)

    def test_rejects_identifiers_unbounded_values_and_unknown_codes(self):
        for fields in ({'device_id': 'private'}, {'trigger': 'USB headset'}, {'outage_ms': float('nan')},
                       {'frame_age_ms': -1}, {'reconnects': True}, {'socket_state': 4},
                       {'health_result': 'C:/private/log'}, {'health_game_matches': 'true'},
                       {'health_http_status': 999}, {'health_elapsed_ms': 120001},
                       {'health_sample_age_s': float('inf')}, {'health_run_matches': 1}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                voice_coach.SpotterConnectionDiagnostics(**{**self.facts(), **fields})

    def test_connection_facts_survive_api_store_and_existing_session_zip(self):
        with tempfile.TemporaryDirectory() as folder:
            store = VoiceNoteStore(str(Path(folder) / 'notes.sqlite3'))
            live = SimpleNamespace(lock=threading.Lock(), run_id='synthetic-run',
                identity={'game': 'lmu', 'track_name': 'Monza', 'car_name': 'M4'},
                pit_wall=SimpleNamespace(race={'session_type': 'Practice'}))
            coach = SimpleNamespace(live=live, store=store, speech=None)
            app = FastAPI()
            with patch.object(voice_coach, 'SpotterAudio'):
                voice_coach.register_voice_routes(app, coach, None, None, None, None)
            event = dict(event_id='synthetic-connection', run_id='synthetic-run', key='unavailable',
                         status='cancelled', reason='source_still_live', connection=self.facts())
            response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': [event]})
            self.assertEqual(response.status_code, 200)
            _, payload = session_log.export(store, 'synthetic-run', '2.7.0')
            _, radio, _ = session_log.read(payload)
            self.assertEqual(radio[0]['connection'], self.facts())
            self.assertEqual(radio[0]['reason'], 'source_still_live')


if __name__ == '__main__':
    unittest.main()
