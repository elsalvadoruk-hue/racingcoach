"""Observed speech windows are reused only under the same known conditions."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from radio_policy import TrackSpeechWindows
from speech_window_cache import SpeechWindowCache, MAX_BYTES, TTL_SECONDS, scope_for


def identity(**changes):
    return dict(game='iracing', track_path='test-track', track_config='',
                car_path='test-gt3', **changes)


def point(at=0., pct=0., lap=1, **changes):
    sample = dict(session_time=at, distance_pct=pct, lap_number=lap,
                  on_track=True, is_replay=False, on_pit_road=False,
                  speed_mps=50., throttle=1., brake=0., steering_rad=0.,
                  car_left_right=1, session_flags=0, incidents=0,
                  setup_fingerprint='a' * 64, tire_compound=0,
                  track_wetness=1, declared_wet=False)
    sample.update(changes)
    return sample


def drive_laps(learner, *, cache=None, scope=None, run='training', laps=3):
    """Feed actual learner boundaries; never seed its clean-lap deque directly."""
    for index in range(laps * 250 + 1):
        sample = point(index * .4, (index % 250) / 250., index // 250 + 1)
        if cache:
            cache.configure(learner, identity=scope or identity(), sample=sample, run_id=run)
        learner.ingest(sample)
        if cache:
            cache.observe(learner)
    return learner


class SpeechWindowCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'windows.json'
        self.now = [100000.]

    def cache(self):
        cache = SpeechWindowCache(self.path, clock=lambda: self.now[0])
        self.addCleanup(cache.close)
        return cache

    def train(self):
        cache = self.cache()
        learner = drive_laps(TrackSpeechWindows(), cache=cache)
        self.assertGreaterEqual(len(learner.laps), 2)
        self.assertTrue(cache.flush(3.))
        self.assertTrue(self.path.is_file())
        return cache, learner

    def restored(self, cache, scope=None, changes=None, *, run='new-run', rate=.01):
        learner = TrackSpeechWindows()
        for index in range(3):
            sample = point(index * .2, .1 + rate * index * .2, 1, **(changes or {}))
            cache.configure(learner, identity=scope or identity(), sample=sample, run_id=run)
            learner.ingest(sample)
            cache.observe(learner)
            cache.wait_ready(3.)
        return learner, sample

    def test_actual_clean_laps_round_trip_into_a_new_session(self):
        old_cache, _ = self.train()
        old_cache.close()
        new_cache = self.cache()
        learner, sample = self.restored(new_cache)
        self.assertGreaterEqual(len(learner.laps), 2)
        self.assertIsNotNone(learner.view(sample)['workload_in_s'])
        self.assertLessEqual(learner.view(sample)['workload_in_s'], 30.)

    def test_no_file_or_valid_windows_without_two_real_clean_laps(self):
        cache = self.cache()
        learner = drive_laps(TrackSpeechWindows(), cache=cache, laps=1)
        cache.flush(3.)
        self.assertLess(len(learner.laps), 2)
        self.assertFalse(self.path.exists())
        self.assertIsNone(learner.view(point(101., .1))['workload_in_s'])

    def test_invalid_flagged_laps_cannot_become_a_cache(self):
        cache = self.cache()
        learner = TrackSpeechWindows()
        for index in range(751):
            sample = point(index * .4, (index % 250) / 250., index // 250 + 1,
                           session_flags=0x8)
            cache.configure(learner, identity=identity(), sample=sample, run_id='run')
            learner.ingest(sample)
            cache.observe(learner)
        cache.flush(3.)
        self.assertFalse(self.path.exists())
        self.assertEqual(len(learner.laps), 0)

    def test_game_layout_car_and_track_mismatch_do_not_restore(self):
        cache, _ = self.train()
        for field, value in [('game', 'lmu'), ('track_path', 'another-track'),
                             ('track_config', 'short'), ('car_path', 'another-car')]:
            with self.subTest(field=field):
                scope = identity()
                scope[field] = value
                learner, sample = self.restored(cache, scope=scope, run=field)
                self.assertEqual(len(learner.laps), 0)
                self.assertIsNone(learner.view(sample)['workload_in_s'])

    def test_conditions_mismatch_or_unknown_do_not_restore(self):
        cache, _ = self.train()
        for field, value in [('setup_fingerprint', 'b' * 64), ('tire_compound', 1),
                             ('track_wetness', 2), ('declared_wet', True),
                             ('setup_fingerprint', None), ('tire_compound', None),
                             ('track_wetness', None), ('declared_wet', None)]:
            with self.subTest(field=field, value=value):
                learner, sample = self.restored(cache, changes={field: value}, run=repr((field, value)))
                self.assertEqual(len(learner.laps), 0)
                self.assertIsNone(learner.view(sample)['workload_in_s'])

    def test_invalid_conditions_do_not_alias_known_zero(self):
        for changes in ({'tire_compound': True}, {'track_wetness': float('nan')},
                        {'track_wetness': float('inf')}, {'setup_fingerprint': ''},
                        {'declared_wet': 0}, {'tire_compound': 10 ** 1000}):
            with self.subTest(changes=changes):
                self.assertIsNone(scope_for(identity(), point(**changes)))
        self.assertIsNotNone(scope_for(identity(), point(tire_compound=0)))

    def test_optional_absence_differs_from_declared_unknown(self):
        sample = point()
        del sample['declared_wet']
        absent = scope_for(identity(), sample)
        self.assertIsNotNone(absent)
        self.assertNotEqual(absent, scope_for(identity(), point(declared_wet=False)))
        self.assertIsNone(scope_for(identity(), point(declared_wet=None)))

    def test_missing_layout_is_unknown_while_explicit_empty_layout_is_valid(self):
        scope = identity()
        del scope['track_config']
        self.assertIsNone(scope_for(scope, point()))
        self.assertIsNotNone(scope_for(identity(), point()))

    def test_condition_change_withdraws_previous_cached_windows_immediately(self):
        cache, _ = self.train()
        learner, _ = self.restored(cache)
        self.assertGreaterEqual(len(learner.laps), 2)
        changed = point(1., .15, tire_compound=1)
        cache.configure(learner, identity=identity(), sample=changed, run_id='new-run')
        self.assertEqual(len(learner.laps), 0)
        self.assertIsNone(learner.view(changed)['workload_in_s'])

    def test_unknown_conditions_withdraw_previous_cached_windows(self):
        cache, _ = self.train()
        learner, _ = self.restored(cache)
        unknown = point(1., .15, setup_fingerprint=None)
        cache.configure(learner, identity=identity(), sample=unknown, run_id='new-run')
        self.assertEqual(len(learner.laps), 0)
        self.assertFalse(cache.observe(learner))

    def test_first_sample_does_not_restore_without_current_live_rate(self):
        cache, _ = self.train()
        learner = TrackSpeechWindows()
        sample = point(0., .1)
        cache.configure(learner, identity=identity(), sample=sample, run_id='new-run')
        learner.ingest(sample)
        self.assertFalse(cache.observe(learner))
        self.assertEqual(len(learner.laps), 0)

    def test_faster_current_progress_shortens_restored_window(self):
        cache, _ = self.train()
        normal, p1 = self.restored(cache, run='normal', rate=.01)
        normal_seconds = normal.view(p1)['workload_in_s']
        faster, p2 = self.restored(cache, run='faster', rate=.04)
        self.assertLess(faster.view(p2)['workload_in_s'], normal_seconds)
        self.assertLessEqual(faster.view(p2)['workload_in_s'], 25.)

    def test_restoring_does_not_refresh_ttl_or_resave_old_laps(self):
        cache, _ = self.train()
        before = self.path.read_bytes()
        self.now[0] += 100.
        learner, _ = self.restored(cache)
        for _ in range(5):
            cache.observe(learner)
        cache.flush(3.)
        self.assertEqual(self.path.read_bytes(), before)

    def test_expired_cache_is_not_restored(self):
        old, _ = self.train()
        old.close()
        self.now[0] += TTL_SECONDS + 1.
        learner, sample = self.restored(self.cache())
        self.assertEqual(len(learner.laps), 0)
        self.assertIsNone(learner.view(sample)['workload_in_s'])

    def test_corrupted_old_or_oversize_files_fall_back_to_learning(self):
        cache, _ = self.train()
        cache.close()
        valid = json.loads(self.path.read_text(encoding='utf-8'))
        variants = ['{broken', json.dumps({**valid, 'version': -1}), ' ' * (MAX_BYTES + 1)]
        for index, content in enumerate(variants):
            with self.subTest(index=index):
                self.path.write_text(content, encoding='utf-8')
                learner, sample = self.restored(self.cache(), run=str(index))
                self.assertEqual(len(learner.laps), 0)
                self.assertIsNone(learner.view(sample)['workload_in_s'])

    def test_invalid_numeric_cells_or_unproven_laps_are_rejected(self):
        old, _ = self.train()
        old.close()
        original = self.path.read_text(encoding='utf-8')
        for field in ('nan', 'quiet_above_total', 'one_lap', 'not_observed'):
            with self.subTest(field=field):
                payload = json.loads(original)
                entry = payload['scopes'][0]
                if field == 'nan':
                    entry['laps'][0][0][1] = float('nan')
                elif field == 'quiet_above_total':
                    entry['laps'][0][0][2] = entry['laps'][0][0][1] + 1.
                elif field == 'one_lap':
                    entry['laps'] = entry['laps'][:1]
                else:
                    entry['observed_clean_laps'] = False
                self.path.write_text(json.dumps(payload), encoding='utf-8')
                learner, _ = self.restored(self.cache(), run=field)
                self.assertEqual(len(learner.laps), 0)

    def test_reader_calls_do_not_perform_filesystem_io(self):
        old_cache, _ = self.train()
        old_cache.close()
        cache = self.cache()
        learner = TrackSpeechWindows()
        errors = []
        reader = threading.get_ident()
        real_read = Path.read_bytes
        real_stat = Path.stat
        real_open = Path.open
        def checked(operation):
            def call(*args, **kwargs):
                if threading.get_ident() == reader:
                    errors.append(operation.__name__)
                    raise AssertionError('reader-loop file I/O')
                return operation(*args, **kwargs)
            return call
        with patch.object(Path, 'read_bytes', checked(real_read)), \
             patch.object(Path, 'stat', checked(real_stat)), \
             patch.object(Path, 'open', checked(real_open)):
            cache.configure(learner, identity=identity(), sample=point(), run_id='new')
            learner.ingest(point())
            cache.observe(learner)
        self.assertEqual(errors, [])

    def test_loaded_scopes_remain_bounded_and_unknown_measurement_versions_are_rejected(self):
        cache, _ = self.train()
        cache.close()
        original = json.loads(self.path.read_text(encoding='utf-8'))
        too_many = {**original, 'scopes': original['scopes'] * 17}
        wrong_basis = {**original, 'measurement_version': 'another-version'}
        for index, payload in enumerate((too_many, wrong_basis)):
            with self.subTest(index=index):
                self.path.write_text(json.dumps(payload), encoding='utf-8')
                learner, _ = self.restored(self.cache(), run=str(index))
                self.assertEqual(len(learner.laps), 0)

    def test_writer_bounds_scopes_and_replaces_the_file_atomically(self):
        cache = self.cache()
        for index in range(17):
            scope = identity()
            scope['car_path'] = 'car-' + str(index)
            drive_laps(TrackSpeechWindows(), cache=cache, scope=scope,
                       run=str(index), laps=2)
        self.assertTrue(cache.flush(3.))
        payload = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(len(payload['scopes']), 16)
        self.assertLessEqual(self.path.stat().st_size, MAX_BYTES)
        self.assertEqual(list(self.path.parent.glob('.speech-windows-*.tmp')), [])

    def test_unknown_conditions_keep_current_session_learning(self):
        cache = self.cache()
        learner = TrackSpeechWindows()
        for index in range(501):
            sample = point(index * .4, (index % 250) / 250., index // 250 + 1,
                           setup_fingerprint=None)
            self.assertFalse(cache.configure(learner, identity=identity(), sample=sample,
                                             run_id='known-session'))
            learner.ingest(sample)
            self.assertFalse(cache.observe(learner))
        self.assertEqual(len(learner.laps), 2)
        self.assertIsNotNone(learner.view(sample)['workload_in_s'])
        self.assertFalse(self.path.exists())

    def test_closed_instance_cannot_import_late_worker_result(self):
        old, _ = self.train()
        old.close()
        cache = self.cache()
        started, resume = threading.Event(), threading.Event()
        real_read = cache._read_file
        def delayed_read():
            started.set()
            resume.wait(3.)
            return real_read()
        learner = TrackSpeechWindows()
        with patch.object(cache, '_read_file', delayed_read):
            cache.configure(learner, identity=identity(), sample=point(), run_id='closed')
            self.assertTrue(started.wait(3.))
            cache.close(wait=False)
            resume.set()
            self.assertTrue(cache.wait_ready(3.))
            learner.ingest(point())
            learner.ingest(point(.2, .002))
            self.assertFalse(cache.observe(learner))
            self.assertEqual(len(learner.laps), 0)

    def test_failed_persistence_never_raises_in_the_reader(self):
        cache = self.cache()
        with patch.object(cache, '_write_file', side_effect=OSError('test write failure')):
            learner = drive_laps(TrackSpeechWindows(), cache=cache)
            self.assertTrue(cache.flush(3.))
            self.assertGreaterEqual(len(learner.laps), 2)
        self.assertFalse(self.path.exists())

    def test_closed_cache_cannot_restart_background_work(self):
        cache = self.cache()
        cache.close()
        learner = TrackSpeechWindows()
        self.assertFalse(cache.configure(learner, identity=identity(), sample=point(), run_id='x'))
        self.assertFalse(cache.observe(learner))
        self.assertFalse(self.path.exists())


if __name__ == '__main__':
    unittest.main()
