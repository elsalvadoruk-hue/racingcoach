"""A short unverified condition gap cannot erase or mislabel clean history."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from live_telemetry import LiveTelemetry
from radio_policy import TrackSpeechWindows
from speech_window_cache import SpeechWindowCache
from test_speech_window_cache import drive_laps, identity, point


class SpeechWindowConditionGapTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.path = Path(self.scratch.name) / 'windows.json'
        self.training_serial = 0

    def cache(self):
        cache = SpeechWindowCache(self.path)
        self.addCleanup(cache.close)
        return cache

    def tick(self, cache, learner, sample, *, run='run', context=None):
        known = cache.configure(learner, identity=context or identity(), sample=sample, run_id=run)
        learner.ingest(sample)
        cache.observe(learner)
        return known

    def train(self, *, laps=2):
        self.training_serial += 1
        self.path = Path(self.scratch.name) / f'windows-{self.training_serial}.json'
        cache = self.cache()
        learner = drive_laps(TrackSpeechWindows(), cache=cache, run='run', laps=laps)
        self.assertEqual(len(learner.laps), laps)
        self.assertTrue(cache.flush(3.))
        return cache, learner

    def test_single_missing_condition_hides_then_recovers_only_fresh_clean_laps(self):
        for field in ('setup_fingerprint', 'tire_compound', 'track_wetness', 'declared_wet'):
            with self.subTest(field=field):
                cache, learner = self.train()
                original = list(learner.laps)
                before = self.path.read_bytes()
                unknown = point(200.4, .004, 3, **{field: None})
                self.assertFalse(self.tick(cache, learner, unknown))
                self.assertEqual(len(learner.laps), 0)
                self.assertIsNone(learner.view(unknown)['workload_in_s'])
                restored = point(201.2, .012, 3)
                self.assertTrue(self.tick(cache, learner, restored))
                self.assertEqual(len(learner.laps), 0)
                self.assertIsNone(learner.view(restored)['workload_in_s'])
                restored = point(201.6, .016, 3)
                self.assertTrue(self.tick(cache, learner, restored))
                self.assertEqual([id(lap) for lap in learner.laps], [id(lap) for lap in original])
                self.assertIsNotNone(learner.view(restored)['workload_in_s'])
                self.assertTrue(cache.flush(3.))
                self.assertEqual(self.path.read_bytes(), before, 'recovery is not a fresh lap/TTL refresh')
                cache.close()
                self.path.unlink()

    def test_restored_history_is_withdrawn_and_not_retained_as_local_history(self):
        trained, _ = self.train()
        trained.close()
        cache = self.cache()
        learner = TrackSpeechWindows()
        self.tick(cache, learner, point(0., .1))
        self.assertTrue(cache.wait_ready(3.))
        self.tick(cache, learner, point(.2, .102))
        self.assertGreaterEqual(len(learner.laps), 2)
        self.tick(cache, learner, point(.4, .104, setup_fingerprint=None))
        self.assertEqual(len(learner.laps), 0)
        self.tick(cache, learner, point(.6, .106))
        # Fresh samples/rates can authorize a normal exact-scope disk restore
        # later, but configure itself must never call old restored laps fresh.
        self.assertEqual(len(learner.laps), 0)

    def test_unknown_gap_crossing_finish_does_not_promote_partial_lap(self):
        cache = self.cache()
        learner = drive_laps(TrackSpeechWindows(), cache=cache, run='run', laps=1)
        for index in range(251, 499):
            self.tick(cache, learner, point(index * .4, (index % 250) / 250., 2))
        self.tick(cache, learner, point(199.6, .996, 2, setup_fingerprint=None))
        self.tick(cache, learner, point(200., 0., 3, setup_fingerprint=None))
        self.tick(cache, learner, point(200.4, .004, 3))
        self.assertEqual(len(learner.laps), 0)
        self.tick(cache, learner, point(200.8, .008, 3))
        self.assertEqual(len(learner.laps), 1)
        for index in range(503, 751):
            self.tick(cache, learner, point(index * .4, (index % 250) / 250., index // 250 + 1))
        self.assertEqual(len(learner.laps), 1, 'the lap crossing unknown must remain incomplete')
        self.assertTrue(cache.flush(3.))
        self.assertFalse(self.path.exists())

    def test_more_than_two_seconds_unknown_cannot_recover_old_history(self):
        cache, learner = self.train()
        self.tick(cache, learner, point(200.4, .004, 3, setup_fingerprint=None))
        self.tick(cache, learner, point(202.4, .024, 3, setup_fingerprint=None))
        self.tick(cache, learner, point(202.8, .028, 3))
        self.assertEqual(len(learner.laps), 0)

    def test_backward_or_unknown_clock_cannot_recover_old_history(self):
        for at in (199., None, float('nan')):
            with self.subTest(at=at):
                cache, learner = self.train()
                cache.configure(learner, identity=identity(),
                                sample=point(at, .004, 3, setup_fingerprint=None), run_id='run')
                self.tick(cache, learner, point(200.8, .008, 3))
                self.assertEqual(len(learner.laps), 0)
                cache.close()
                self.path.unlink()

    def test_observed_condition_change_resets_even_with_another_condition_missing(self):
        for changes in ({'track_wetness': 2, 'setup_fingerprint': None},
                        {'setup_fingerprint': 'b' * 64, 'track_wetness': None},
                        {'tire_compound': 1, 'setup_fingerprint': None},
                        {'declared_wet': True, 'setup_fingerprint': None}):
            with self.subTest(changes=changes):
                cache, learner = self.train()
                self.tick(cache, learner, point(200.4, .004, 3, **changes))
                self.assertEqual(len(learner.laps), 0)
                self.tick(cache, learner, point(200.8, .008, 3))
                self.assertEqual(len(learner.laps), 0, 'confirmed contradictory conditions cannot be bridged')
                self.assertFalse(learner.clean, 'a condition conflict cannot relabel the partial lap as clean')
                cache.close()
                self.path.unlink()

    def test_unknown_from_start_keeps_local_learning_but_detects_confirmed_changes(self):
        cache = self.cache()
        learner = TrackSpeechWindows()
        for index in range(501):
            self.tick(cache, learner, point(index * .4, (index % 250) / 250.,
                                           index // 250 + 1, setup_fingerprint=None))
        self.assertEqual(len(learner.laps), 2)
        changed = point(200.4, .004, 3, setup_fingerprint=None, track_wetness=2)
        self.tick(cache, learner, changed)
        self.assertEqual(len(learner.laps), 0)
        self.assertFalse(self.path.exists())

    def test_known_condition_change_near_start_requires_two_later_whole_laps(self):
        cache, learner = self.train()
        for index in range(501, 1251):
            sample = point(index * .4, (index % 250) / 250., index // 250 + 1,
                           setup_fingerprint='b' * 64)
            self.tick(cache, learner, sample)
            if index == 501:
                self.assertFalse(learner.clean, 'actual change inside a lap must disqualify that lap')
            elif index == 750:
                self.assertEqual(len(learner.laps), 0)
            elif index == 1000:
                self.assertEqual(len(learner.laps), 1)
            elif index == 1250:
                self.assertEqual(len(learner.laps), 2)
        self.assertTrue(cache.flush(3.))

    def test_recovery_waits_for_current_rate_then_shortens_faster_approach(self):
        cache, learner = self.train()
        original = list(learner.laps)
        self.tick(cache, learner, point(200.4, .004, 3, setup_fingerprint=None))
        first = point(200.8, .05, 3, speed_mps=100.)
        self.tick(cache, learner, first)
        self.assertIsNone(learner.view(first)['workload_in_s'],
                          'first return has no current approach rate and cannot reuse 100 s/lap history')
        second = point(201., .07, 3, speed_mps=100.)
        self.tick(cache, learner, second)
        self.assertEqual([id(lap) for lap in learner.laps], [id(lap) for lap in original])
        self.assertLessEqual(learner.view(second)['workload_in_s'], 10.)

    def test_another_short_gap_before_rate_confirmation_keeps_original_fresh_identity(self):
        cache, learner = self.train()
        original = list(learner.laps)
        self.assertTrue(cache.flush(3.))
        before = self.path.read_bytes()
        for at, pct, setup in ((200.4, .004, None), (200.8, .008, 'a' * 64),
                               (201.2, .012, None), (201.6, .016, 'a' * 64)):
            sample = point(at, pct, 3, setup_fingerprint=setup)
            self.tick(cache, learner, sample)
            self.assertEqual(len(learner.laps), 0)
            self.assertIsNone(learner.view(sample)['workload_in_s'])
        self.tick(cache, learner, point(202., .02, 3))
        self.assertEqual([id(lap) for lap in learner.laps], [id(lap) for lap in original])
        self.assertTrue(cache.flush(3.))
        self.assertEqual(self.path.read_bytes(), before)

    def test_context_or_run_change_cannot_bridge_a_condition_gap(self):
        for values in ({'run': 'other'}, {'context': {**identity(), 'car_path': 'other-car'}},
                       {'context': {**identity(), 'game': 'lmu'}}):
            with self.subTest(values=values):
                cache, learner = self.train()
                self.tick(cache, learner, point(200.4, .004, 3, setup_fingerprint=None))
                self.tick(cache, learner, point(200.8, .008, 3), **values)
                self.assertEqual(len(learner.laps), 0)
                cache.close()
                self.path.unlink()

    def test_real_live_ingest_hides_unknown_windows_and_recovers_same_run_history(self):
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                self.path = Path(self.scratch.name) / f'{game}-live.json'
                cache = self.cache()
                with patch('live_telemetry.SpeechWindowCache', return_value=cache):
                    live = LiveTelemetry(clock=lambda: 1000.)
                self.addCleanup(live.stop)
                context = {**identity(), 'game': game}
                for index in range(501):
                    live.ingest(context, point(index * .4, (index % 250) / 250.,
                                               index // 250 + 1, session_state=4,
                                               session_num=0, lap_completed=index // 250))
                run = live.run_id
                original = list(live.speech_windows.laps)
                self.assertEqual(len(original), 2)
                live.ingest(context, point(200.4, .004, 3, setup_fingerprint=None,
                                           session_state=4, session_num=0, lap_completed=2))
                self.assertEqual(live.samples[-1]['speech_learned_laps'], 0)
                self.assertIsNone(live.samples[-1]['workload_in_s'])
                live.ingest(context, point(201.2, .012, 3, session_state=4,
                                           session_num=0, lap_completed=2))
                self.assertEqual(live.run_id, run)
                self.assertEqual(live.samples[-1]['speech_learned_laps'], 0)
                self.assertIsNone(live.samples[-1]['workload_in_s'])
                live.ingest(context, point(201.6, .016, 3, session_state=4,
                                           session_num=0, lap_completed=2))
                self.assertEqual(live.samples[-1]['speech_learned_laps'], 2)
                self.assertIsNotNone(live.samples[-1]['workload_in_s'])
                self.assertEqual([id(lap) for lap in live.speech_windows.laps],
                                 [id(lap) for lap in original])
                self.assertFalse(live.speech_windows.clean)


class SpeechWindowShutdownTests(unittest.TestCase):
    def test_live_stop_finishes_a_pending_atomic_write_before_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'windows.json'
            cache = SpeechWindowCache(path)
            self.addCleanup(cache.close)
            writing = threading.Event()
            release = threading.Event()
            real_write = cache._write_file

            def delayed_write(entries):
                writing.set()
                if not release.wait(3.):
                    raise OSError('test writer was not released')
                real_write(entries)

            live = LiveTelemetry.__new__(LiveTelemetry)
            live.stop_event = threading.Event()
            live.thread = None
            live.speech_window_cache = cache
            live.traffic_log = MagicMock()
            live.driving_learning = MagicMock()
            live.formation_archive = MagicMock()
            live.timing_log = MagicMock()
            live.lock = threading.RLock()
            stopped = threading.Event()

            def stop():
                live.stop()
                stopped.set()

            with patch.object(cache, '_write_file', delayed_write):
                drive_laps(TrackSpeechWindows(), cache=cache, laps=2)
                self.assertTrue(writing.wait(3.))
                closer = threading.Thread(target=stop)
                closer.start()
                try:
                    self.assertFalse(stopped.wait(.1), 'stop returned before its pending cache write')
                finally:
                    release.set()
                    closer.join(3.)
                self.assertTrue(stopped.is_set())
            self.assertIsNone(live.speech_window_cache)
            reopened = SpeechWindowCache(path)
            self.addCleanup(reopened.close)
            learner = TrackSpeechWindows()
            reopened.configure(learner, identity=identity(), sample=point(0., .1), run_id='new')
            self.assertTrue(reopened.wait_ready(3.))
            learner.ingest(point(0., .1))
            learner.ingest(point(.2, .102))
            self.assertTrue(reopened.observe(learner))
            self.assertEqual(len(learner.laps), 2)

    def test_idle_cache_shutdown_does_not_start_or_wait_for_a_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = SpeechWindowCache(Path(folder) / 'unused.json')
            started = time.perf_counter()
            cache.close(wait=True)
            self.assertIsNone(cache._thread)
            self.assertLess(time.perf_counter() - started, .1)


if __name__ == '__main__':
    unittest.main()
