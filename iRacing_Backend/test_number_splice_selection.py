"""Voice changes cannot mix numeric pieces or poison voice-specific caches."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import number_splice
from test_number_splice import PausedSpeech, tone


class NumberSpliceSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.environment = patch.dict(os.environ, IRACING_TTS_RACE_VOICE='voice-a')
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.speech = PausedSpeech()
        self.cache = number_splice.Pieces(self.speech, self.directory)
        self.text = '이번 랩 1분 42초 3입니다.'
        self.first = number_splice.plan(self.text)[0][0]

    def change_voice(self):
        os.environ['IRACING_TTS_RACE_VOICE'] = 'voice-b'

    def test_switch_during_synthesis_never_saves_another_voice_under_old_path(self):
        old_path = self.cache.path('race', self.first.key)
        synthesize = self.speech.synthesize
        def changing(*args, **kwargs):
            self.change_voice()
            return synthesize(*args, **kwargs)
        with patch.object(self.speech, 'synthesize', side_effect=changing):
            with self.assertRaisesRegex(ValueError, '목소리'):
                self.cache.piece('race', self.first)
        self.assertFalse(old_path.exists())
        self.assertFalse(list(self.directory.glob('usual-*')))
        self.assertFalse(self.cache.busy)
        self.cache.piece('race', self.first)
        self.assertTrue(self.cache.path('race', self.first.key).exists())
        self.assertFalse(old_path.exists())

    def test_switch_during_recognition_does_not_write_new_voice_pitch_history(self):
        def recognize(*args, **kwargs):
            self.change_voice()
            return None
        with patch.object(self.speech, 'recognize', side_effect=recognize):
            with self.assertRaisesRegex(ValueError, '목소리'):
                self.cache.piece('race', self.first)
        self.assertFalse(list(self.directory.iterdir()))
        self.assertFalse(self.cache.busy)
        self.assertFalse(any(self.cache._usual.values()))

    def store_both_voices(self):
        for voice in ('voice-a', 'voice-b'):
            os.environ['IRACING_TTS_RACE_VOICE'] = voice
            for part in number_splice.plan(self.text)[0]:
                self.cache.path('race', part.key).with_suffix('.wav').write_bytes(number_splice.write_wav(tone(.2)))
        os.environ['IRACING_TTS_RACE_VOICE'] = 'voice-a'

    def test_switch_during_prepared_read_withdraws_whole_sentence(self):
        self.store_both_voices()
        load = number_splice.load
        def changing(path):
            result = load(path)
            self.change_voice()
            return result
        with patch.object(number_splice, 'load', side_effect=changing):
            with self.assertRaisesRegex(ValueError, '목소리'):
                self.cache.sentence('race', self.text)
        self.assertEqual(self.speech.calls, [])

    def test_unrelated_role_switch_preserves_exact_requested_voice(self):
        synthesize = self.speech.synthesize
        def changing(*args, **kwargs):
            os.environ['IRACING_TTS_STRATEGY_VOICE'] = 'unrelated'
            return synthesize(*args, **kwargs)
        with patch.dict(os.environ), patch.object(self.speech, 'synthesize', side_effect=changing):
            audio = self.cache.sentence('race', self.text)
        self.assertTrue(audio.startswith('data:audio/wav;base64,'))
        self.assertTrue(self.cache.on_disk('race', self.text))

    def test_voice_switch_between_pieces_cannot_return_a_mixed_sentence(self):
        self.store_both_voices()
        original = self.cache.piece
        def changing(*args, **kwargs):
            result = original(*args, **kwargs)
            self.change_voice()
            return result
        with patch.object(self.cache, 'piece', side_effect=changing):
            with self.assertRaisesRegex(ValueError, '목소리'):
                self.cache.sentence('race', self.text)

    def test_waiter_rechecks_voice_after_original_producer_finishes(self):
        self.store_both_voices()
        old_path = self.cache.path('race', self.first.key)
        pending = Mock()
        pending.wait.side_effect = lambda seconds: (self.change_voice(), True)[1]
        self.cache.busy[old_path.name] = pending
        with self.assertRaisesRegex(ValueError, '목소리'):
            self.cache.piece('race', self.first)
        pending.wait.assert_called_once_with(120)
        self.assertIs(self.cache.busy[old_path.name], pending)
        self.assertEqual(self.speech.calls, [])

    def test_wait_timeout_does_not_load_missing_file_or_take_producer_ownership(self):
        old_path = self.cache.path('race', self.first.key)
        pending = Mock()
        pending.wait.return_value = False
        self.cache.busy[old_path.name] = pending
        with self.assertRaises(TimeoutError):
            self.cache.piece('race', self.first)
        pending.wait.assert_called_once_with(120)
        self.assertIs(self.cache.busy[old_path.name], pending)
        self.assertEqual(self.speech.calls, [])


if __name__ == '__main__':
    unittest.main()
