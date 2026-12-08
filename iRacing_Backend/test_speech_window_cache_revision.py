"""Clean-lap policy changes must not restore caches made under the old policy."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from radio_policy import TrackSpeechWindows
from speech_window_cache import SpeechWindowCache, MEASUREMENT_VERSION
from test_speech_window_cache import drive_laps, identity, point

LEGACY_MEASUREMENT = 'track-speech-windows-v1-bins200-mask-c108'
LEGACY_MEASUREMENTS = (LEGACY_MEASUREMENT,
                       'track-speech-windows-v2-bins200-mask-c108-initial-flags')


class SpeechWindowCacheRevisionTests(unittest.TestCase):
    def legacy_file(self, path, version=LEGACY_MEASUREMENT):
        # Even an old cache containing sound observations must be rejected:
        # its format cannot distinguish a lap with the missed first flag.
        legacy = SpeechWindowCache(path,measurement_version=version)
        try:
            learner = drive_laps(TrackSpeechWindows(),cache=legacy,laps=2)
            self.assertEqual(len(learner.laps),2)
            self.assertTrue(legacy.flush(3.))
        finally:
            legacy.close()
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['measurement_version'],version)
        return path.read_bytes()

    def observe_start(self, cache, learner):
        for index in range(3):
            sample = point(index*.2,.1+index*.002,1)
            cache.configure(learner,identity=identity(),sample=sample,run_id='new-policy')
            learner.ingest(sample)
            cache.observe(learner)
            self.assertTrue(cache.wait_ready(3.))
        return sample

    def test_pre_fix_cache_is_not_restored_or_modified_on_open(self):
        for version in LEGACY_MEASUREMENTS:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'windows.json'
                before = self.legacy_file(path, version)
                metadata = path.stat()
                cache = SpeechWindowCache(path)
                try:
                    learner = TrackSpeechWindows()
                    sample = self.observe_start(cache,learner)
                    self.assertEqual(len(learner.laps),0)
                    self.assertIsNone(learner.view(sample)['workload_in_s'])
                    self.assertTrue(cache.flush(3.))
                    self.assertEqual(path.read_bytes(),before,'Merely rejecting an old cache must not rewrite it')
                    self.assertEqual(path.stat().st_mtime_ns, metadata.st_mtime_ns)
                finally:
                    cache.close()

    def test_two_new_clean_laps_replace_old_basis_and_restore_on_restart(self):
        for version in LEGACY_MEASUREMENTS:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'windows.json'
                before = self.legacy_file(path, version)
                cache = SpeechWindowCache(path)
                try:
                    learner = drive_laps(TrackSpeechWindows(),cache=cache,run='new-policy',laps=1)
                    self.assertTrue(cache.flush(3.))
                    self.assertEqual(path.read_bytes(), before, 'One new lap must not replace the old cache')
                    with patch('speech_window_cache.os.replace', wraps=os.replace) as replace:
                        for index in range(251, 501):
                            sample = point(index*.4, (index % 250)/250., index//250+1)
                            cache.configure(learner, identity=identity(), sample=sample, run_id='new-policy')
                            learner.ingest(sample)
                            cache.observe(learner)
                        self.assertEqual(len(learner.laps),2)
                        self.assertTrue(cache.flush(3.))
                        replace.assert_called_once()
                        self.assertEqual(Path(replace.call_args.args[1]), path)
                        self.assertEqual(Path(replace.call_args.args[0]).parent, path.parent)
                    data = json.loads(path.read_text(encoding='utf-8'))
                    self.assertNotEqual(data['measurement_version'],version)
                    self.assertEqual(data['measurement_version'],MEASUREMENT_VERSION)
                finally:
                    cache.close()
                restarted = SpeechWindowCache(path)
                try:
                    learner = TrackSpeechWindows()
                    sample = self.observe_start(restarted,learner)
                    self.assertGreaterEqual(len(learner.laps),2)
                    self.assertIsNotNone(learner.view(sample)['workload_in_s'])
                finally:
                    restarted.close()


if __name__ == '__main__':
    unittest.main()
