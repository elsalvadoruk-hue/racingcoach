"""A selection changed during audio readback cannot return the old voice."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import test_race_radio as fixtures
from test_speech_duration import pcm


class RadioRenderVoiceSelectionTests(unittest.TestCase):
    setUp = fixtures.RadioRouteTests.setUp
    emit = fixtures.RadioRouteTests.emit

    def render_during(self, change):
        identifier = self.emit()
        self.audio = pcm(.8)
        def read(role,text):
            change()
            return self.audio
        with patch.object(self.coach,'radio_audio_mode',return_value=(True,True)), \
             patch.object(self.coach.fixed_audio,'phrase',side_effect=read), \
             TestClient(self.app) as client:
            return client.post(f'/api/live-coach/spotter/radio/{identifier}/render').json()

    def test_public_voice_change_during_read_withdraws_old_audio(self):
        with patch.dict(os.environ,{'IRACING_TTS_SPOTTER_VOICE':'ko-KR-Chirp3-HD-Fenrir'}):
            result = self.render_during(lambda:os.environ.update(IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Algieba'))
        self.assertEqual(result,{'event':None})
        self.speech.synthesize.assert_not_called()

    def test_private_pack_change_during_read_withdraws_old_audio(self):
        result = self.render_during(lambda:self.coach.custom_packs.selections.update(spotter='synthetic-private@1'))
        self.assertEqual(result,{'event':None})
        self.speech.synthesize.assert_not_called()

    def test_unrelated_role_selection_does_not_discard_the_current_spotter(self):
        result = self.render_during(lambda:self.coach.custom_packs.selections.update(coach='synthetic-private@1'))
        self.assertEqual(result['audio_base64'],self.audio)
        self.assertIsNotNone(result['event'])
        self.speech.synthesize.assert_not_called()

    def test_damage_detail_read_also_withdraws_a_changed_spotter_pack(self):
        event = self.live.radio.emit('repair_check',self.now[0],'synthetic detail',role='spotter',
            speech_parts=['synthetic prepared detail'],speech_text='synthetic prepared detail')
        def read(role,text):
            self.coach.custom_packs.selections['spotter'] = 'synthetic-private@1'
            return pcm(.8)
        with patch.object(self.coach.fixed_audio,'cached',return_value=True), \
             patch.object(self.coach.fixed_audio,'read_prepared',side_effect=read), \
             TestClient(self.app) as client:
            result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render').json()
        self.assertEqual(result,{'event':None})
        self.speech.synthesize.assert_not_called()

    def test_formation_prepared_audio_withdraws_a_changed_race_pack(self):
        self.live.radio.latest['session_state'] = 3
        event = self.live.radio.emit('formation_brief',self.now[0],'synthetic briefing',role='race',
            condition=('formation',None),prepared_only=True,speech_text='synthetic prepared briefing')
        def read(role,text):
            self.coach.custom_packs.selections['race'] = 'synthetic-private@1'
            return pcm(.8)
        with patch.object(self.coach,'radio_audio_mode',return_value=(True,True)), \
             patch.object(self.coach.fixed_audio,'read_prepared',side_effect=read), \
             TestClient(self.app) as client:
            result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render').json()
        self.assertEqual(result,{'event':None})
        self.speech.synthesize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
