"""Voice switches during preparation cannot poison another voice's disk cache."""
import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from radio_audio import RadioAudioCache
from spotter import SpotterAudio


class AudioCacheSelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, IRACING_RADIO_AUDIO_DIR='',
            IRACING_SPOTTER_AUDIO_DIR=str(self.root/'spotter'), IRACING_TTS_STRATEGY_VOICE='voice-a')
        env.start()
        self.addCleanup(env.stop)
        self.speech = Mock()
        self.audio = base64.b64encode(b'ID3' + b'x'*500).decode()

    def test_radio_voice_change_during_synthesis_is_not_cached_as_old_voice(self):
        cache = RadioAudioCache(self.speech, self.root/'radio')
        text = '합성 검수 문장.'
        old_path = cache.path('strategy', text)
        def synthesize(*args, **kwargs):
            os.environ['IRACING_TTS_STRATEGY_VOICE'] = 'voice-b'
            return self.audio
        self.speech.synthesize.side_effect = synthesize
        with self.assertRaises(ValueError):
            cache.phrase('strategy', text)
        self.assertFalse(old_path.exists())
        self.assertFalse(cache.memory)
        self.assertFalse(cache.pending)
        self.speech.synthesize.side_effect = None
        self.speech.synthesize.return_value = self.audio
        self.assertEqual(cache.phrase('strategy', text), self.audio)
        self.assertTrue(cache.path('strategy', text).is_file())

    def test_unrelated_voice_change_still_caches_requested_role(self):
        cache = RadioAudioCache(self.speech, self.root/'radio')
        def synthesize(*args, **kwargs):
            os.environ['IRACING_TTS_RACE_VOICE'] = 'voice-b'
            return self.audio
        with patch.dict(os.environ):
            self.speech.synthesize.side_effect = synthesize
            self.assertEqual(cache.phrase('strategy', '합성 검수 문장.'), self.audio)
            self.assertTrue(cache.path('strategy', '합성 검수 문장.').is_file())

    def test_spotter_voice_change_during_prepare_does_not_write_or_mix_manifest(self):
        voice = ['voice-a']
        audio = SpotterAudio(self.speech, lambda: voice[0])
        def synthesize(*args, **kwargs):
            voice[0] = 'voice-b'
            return self.audio
        self.speech.synthesize.side_effect = synthesize
        with self.assertRaises(ValueError):
            audio.prepare()
        self.assertEqual(list((self.root/'spotter').glob('*.mp3')), [])

    def test_waiting_for_hung_identical_clip_stops_at_existing_timeout(self):
        cache = RadioAudioCache(self.speech, self.root/'radio')
        text = '합성 검수 문장.'
        pending = Mock()
        pending.wait.return_value = False
        cache.pending[cache.path('strategy', text).name] = pending
        with self.assertRaises(TimeoutError):
            cache.phrase('strategy', text)
        pending.wait.assert_called_once_with(30)
        self.assertEqual(len(cache.pending), 1)  # the original producer still owns it
        self.speech.synthesize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
