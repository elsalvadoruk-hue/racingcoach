"""Button request evidence survives API validation, storage and ZIP export."""
import io
import json
import unittest
import zipfile
from fastapi.testclient import TestClient
import session_log
import test_race_radio


class ButtonDiagnosticsTests(unittest.TestCase):
    setUp = test_race_radio.RadioRouteTests.setUp

    def test_request_and_missing_cause_survive_storage_and_export_without_spoken_text(self):
        diagnostics = {'items':['ahead_lap'], 'missing_data':['ahead_lap'], 'missing_audio':0}
        event = {'event_id':'button:qa', 'run_id':self.live.run_id, 'key':'radio_button',
                 'status':'cancelled', 'reason':'data_unavailable', 'button_request':diagnostics}
        with TestClient(self.app) as client:
            response = client.post('/api/live-coach/radio-delivery', json={'events':[event]})
        self.assertEqual(response.status_code, 200, response.text)
        stored = self.store.radio_log()[0]
        self.assertEqual(stored['button_request']['items'], ['ahead_lap'])
        self.assertEqual(stored['text'], '')
        _, content = session_log.export(self.store, self.live.run_id, '2.6.4')
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            exported = json.loads(archive.read('radio.jsonl').decode().splitlines()[0])
        self.assertEqual(exported['button_request'], stored['button_request'])
        self.assertEqual(exported['reason'], 'data_unavailable')
        self.speech.synthesize.assert_not_called()

    def test_unbounded_or_non_identifier_diagnostics_are_rejected(self):
        for value in ({'items':['x']*9}, {'items':['private sentence / path']}, {'missing_audio':-1}):
            with self.subTest(value=value), TestClient(self.app) as client:
                response=client.post('/api/live-coach/radio-delivery', json={'events':[{
                    'event_id':'button:qa', 'status':'cancelled', 'button_request':value}]})
                self.assertEqual(response.status_code, 422)
