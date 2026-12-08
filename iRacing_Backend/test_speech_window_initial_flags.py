"""A flag on the first observed sample still disqualifies that learned lap."""
from pathlib import Path
import tempfile
import unittest

from radio_policy import TrackSpeechWindows
from speech_window_cache import SpeechWindowCache
from test_speech_window_cache import identity, point


class InitialFlagSpeechWindowTests(unittest.TestCase):
    def test_first_sample_flagged_lap_cannot_supply_the_second_clean_cache_lap(self):
        for flags in (0x8, 0x100, 0x4000, 0x8000):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as folder:
                learner = TrackSpeechWindows()
                path = Path(folder)/'windows.json'
                cache = SpeechWindowCache(path)
                try:
                    for index in range(501):
                        sample = point(index*.4, (index % 250)/250., index//250+1,
                                       session_flags=flags if index==0 else 0)
                        cache.configure(learner, identity=identity(), sample=sample, run_id='synthetic')
                        learner.ingest(sample)
                        cache.observe(learner)
                    self.assertEqual(len(learner.laps), 1)
                    self.assertTrue(cache.flush(3.))
                    self.assertFalse(path.exists(), 'The first flagged lap was persisted as normal')
                    self.assertIsNone(learner.view(sample)['workload_in_s'])
                finally:
                    cache.close()

    def test_two_later_clean_laps_recover_after_a_flag_on_first_sample(self):
        with tempfile.TemporaryDirectory() as folder:
            learner = TrackSpeechWindows()
            path = Path(folder)/'windows.json'
            cache = SpeechWindowCache(path)
            try:
                for index in range(751):
                    sample = point(index*.4, (index % 250)/250., index//250+1,
                                   session_flags=0x8 if index==0 else 0)
                    cache.configure(learner, identity=identity(), sample=sample, run_id='synthetic')
                    learner.ingest(sample)
                    cache.observe(learner)
                self.assertEqual(len(learner.laps), 2)
                self.assertTrue(cache.flush(3.))
                self.assertTrue(path.exists())
                self.assertIsNotNone(learner.view(sample)['workload_in_s'])
            finally:
                cache.close()


if __name__ == '__main__':
    unittest.main()
