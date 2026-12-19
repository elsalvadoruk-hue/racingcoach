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

    def opening(self):
        self.live.radio.latest['session_state'] = 3
        event = self.live.radio.emit('formation_brief', self.now[0], 'detailed formation briefing', role='race',
                                     condition=('formation', None), speech_text='detailed formation briefing',
                                     speech_parts=['introduction', 'details'])
        event['formation_opening'] = True
        endpoint = f'/api/live-coach/spotter/radio/{event["id"]}/render'
        return event, endpoint

    def test_formation_retry_can_use_one_prepared_generic_introduction(self):
        event, endpoint = self.opening()
        audio = pcm(.8)
        take = {'audio_base64': audio, 'spoken_text': '무전 연결됐습니다.', 'source': 'prepared_default'}
        with patch.object(self.coach, 'radio_audio_mode') as mode, \
             patch.object(self.coach.fixed_audio, 'cached', return_value=True), \
             patch.object(self.coach.fixed_audio, 'rendition', return_value=take) as read, \
             TestClient(self.app) as client:
            result = client.post(endpoint + '?prepared=1&formation_fallback=1').json()
        mode.assert_not_called()
        self.assertTrue(read.call_args.kwargs['prepared_only'])
        self.assertEqual(result['event']['id'], event['id'])
        self.assertEqual(result['dropped_parts'], 1)
        self.assertNotIn('speech_parts', result['event'])
        self.assertEqual(result['event']['speech_text'], take['spoken_text'])
        self.assertIsNone(result['audio_parts'])
        import radio_phrases
        self.assertIn(read.call_args.args, set(radio_phrases.catalog()))
        self.assertEqual(event['speech_parts'], ['introduction', 'details'])
        self.assertEqual(result['audio_fallback_key'], 'formation_intro')
        self.assertTrue(result['event']['text'].startswith('무전 연결됐습니다.'))
        self.assertEqual(result['event']['speech_source'], 'prepared_fallback')
        self.speech.synthesize.assert_not_called()

    def test_fallback_request_never_delegates_to_normal_renderer(self):
        event, endpoint = self.opening()
        with patch.object(self.coach, 'radio_audio_mode') as mode, \
             patch.object(self.coach.fixed_audio, 'rendition') as read, TestClient(self.app) as client:
            self.assertEqual(client.post(endpoint + '?formation_fallback=1').json(), {'event': None})
            for key, value in [('formation_opening', False), ('engineer', 'spotter'), ('key', 'straight_brief')]:
                with patch.dict(event, {key: value}):
                    result = client.post(endpoint + '?prepared=1&formation_fallback=1')
                    self.assertEqual(result.json(), {'event': None})
        mode.assert_not_called()
        read.assert_not_called()
        self.speech.synthesize.assert_not_called()

    def test_opening_render_failure_is_distinct_from_request_validation(self):
        event, endpoint = self.opening()
        with patch.object(self.coach, 'radio_audio_mode', return_value=(False, False)), \
             patch.object(self.coach, 'radio_audio_parts', side_effect=TimeoutError('synthetic timeout')), \
             TestClient(self.app) as client:
            response = client.post(endpoint)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()['detail'], {'code': 'formation_preparation_failed'})
            event.pop('formation_opening')
            self.assertNotEqual(client.post(endpoint).json()['detail'], response.json()['detail'])

    def test_opening_requires_selected_clip_and_rechecks_event_after_timing(self):
        event, endpoint = self.opening()
        url = endpoint + '?prepared=1&formation_fallback=1'
        packs = self.coach.custom_packs
        take = {'audio_base64': pcm(.8), 'spoken_text': 'hello', 'source': 'prepared_default'}
        def green(audio):
            self.live.radio.latest['session_state'] = 4
            return {'seconds': .8}
        with patch.object(packs, 'has_selection', return_value=True), \
             patch.object(packs, 'has', return_value=False) as available, \
             patch.object(self.coach.fixed_audio, 'cached', return_value=True), \
             patch.object(self.coach.fixed_audio, 'rendition', return_value=take) as read, \
             TestClient(self.app) as client:
            self.assertTrue(client.post(url).json()['missing_custom_audio'])
            read.assert_not_called()
            available.return_value = True
            with patch('voice_coach.prepared_audio_timing', side_effect=green):
                self.assertEqual(client.post(url).json(), {'event': None})
            self.assertTrue(read.call_args.kwargs['require_selected'])
        self.speech.synthesize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
