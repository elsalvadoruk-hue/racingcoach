"""Synthetic pit learning with no SDK, live reader or personal storage."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from application_runtime import stop_live_resources
from live_pit import PitKnowledge
from live_telemetry import LiveTelemetry


IDENTITY = {'track_id': 't', 'car_id': 'c'}


class PitStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'pit.json'
        self.store = PitKnowledge(self.path)

    def test_standalone_remains_synchronous(self):
        self.store.learn(IDENTITY, transit_loss_s=21)
        self.assertEqual(PitKnowledge(self.path).track(IDENTITY)['transit_loss_s'], 21)
        self.store.remember_series_rule(7, 'CONCURRENT')
        self.assertEqual(PitKnowledge(self.path).series_rule(7), 'CONCURRENT')

    def make_live(self):
        noop = SimpleNamespace(ingest=lambda *args: None)
        live = SimpleNamespace(
            lock=threading.RLock(), thread=None, stop_event=threading.Event(), _loop=Mock(return_value=None),
            speech_window_cache=Mock(), timing_log=Mock(), driving_learning=Mock(), formation_archive=Mock(),
            traffic_log=Mock(), _flush_timing=Mock(), pit_knowledge=self.store,
            lap_sectors=noop, damage=noop, tyres=SimpleNamespace(ingest=lambda s: s['wear']),
            pit_loss=noop, formation_records=SimpleNamespace(records=[]), pit_wall=SimpleNamespace(race={}),
            pit_stop=SimpleNamespace(ingest=noop.ingest, rates=[]), radio=SimpleNamespace(laps=[]), _stint={})
        live.stop = lambda: LiveTelemetry.stop(live)
        return live

    def test_failed_startup_read_keeps_original_file_after_permissions_recover(self):
        PitKnowledge(self.path).learn(IDENTITY, transit_loss_s=22)
        before = self.path.read_bytes()
        live = self.make_live()
        with patch.object(Path, 'read_text', side_effect=PermissionError):
            LiveTelemetry.start(live)
        try:
            self.store.learn(IDENTITY, wear_pct_per_lap=.5)
            self.assertEqual(self.store.car(IDENTITY)['wear_pct_per_lap'], .5)
        finally:
            with patch('live_telemetry.logger.warning') as warning:
                live.stop()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.store.flush())
        warning.assert_called_once()
        live._loop.assert_called_once_with(monitor=True)

    def test_unreadable_or_incompatible_json_is_preserved(self):
        for raw in (b'[' * 5000 + b']' * 5000, b'{', b'\xff', b'{"version":2}', b'{"version":1,"tracks":[]}'):
            with self.subTest(size=len(raw)):
                self.path.write_bytes(raw)
                store = PitKnowledge(self.path)
                store.enable_background()
                store.remember_series_rule(7, 'CONCURRENT')
                self.assertFalse(store.flush())
                self.assertEqual(self.path.read_bytes(), raw)

    def test_standalone_read_failure_never_replaces_original(self):
        self.path.write_bytes(b'{')
        self.store.learn(IDENTITY, transit_loss_s=22)
        self.assertEqual(self.path.read_bytes(), b'{')
        self.assertFalse(self.store.flush())

    def test_flush_error_does_not_hide_primary_close_error(self):
        live = self.make_live()
        live.traffic_log.close.side_effect = OSError('traffic')
        with patch.object(self.store, 'flush', side_effect=RuntimeError('flush')):
            with self.assertRaisesRegex(OSError, 'traffic') as caught:
                live.stop()
        self.assertTrue(any('flush' in note for note in getattr(caught.exception, '__notes__', ())))

    def test_pit_flush_runs_even_when_another_store_fails(self):
        live = self.make_live()
        live.timing_log.close.side_effect = OSError('timing')
        with patch.object(self.store, 'flush', return_value=True) as flush:
            with self.assertRaisesRegex(OSError, 'timing'):
                live.stop()
            flush.assert_called_once_with()

    def test_stalled_writer_prevents_successful_shutdown_until_drained(self):
        live = self.make_live()
        self.store.enable_background()
        started, release = threading.Event(), threading.Event()

        def stalled(data):
            started.set()
            release.wait(5)

        with patch.object(self.store, '_write', stalled):
            try:
                self.store.learn(IDENTITY, transit_loss_s=22)
                self.assertTrue(started.wait(2))
                with self.assertRaisesRegex(TimeoutError, 'Pit knowledge'):
                    stop_live_resources(live)
                self.assertTrue(self.store.writer_alive())
            finally:
                release.set()
                self.assertTrue(self.store.flush(timeout=2))
        self.assertFalse(self.store.writer_alive())
        self.assertTrue(stop_live_resources(live)['closed'])

    def test_finished_failed_write_warns_without_reporting_a_live_worker(self):
        live = self.make_live()
        self.store.enable_background()
        with patch.object(self.store, '_write', side_effect=OSError):
            self.store.learn(IDENTITY, transit_loss_s=22)
            with self.assertLogs('iRacingLive', 'WARNING'):
                self.assertTrue(stop_live_resources(live)['closed'])
            self.assertGreater(self.store.save_failures, 0)
        self.assertTrue(self.store.flush())

    def test_live_ticks_continue_and_coalesce_during_blocked_write(self):
        PitKnowledge(self.path).learn(IDENTITY, transit_loss_s=21)
        live = self.make_live()
        LiveTelemetry.start(live)
        self.addCleanup(LiveTelemetry.stop, live)
        live.thread.join(1)
        live._loop.assert_called_once_with(monitor=True)
        self.assertIsNotNone(self.store.data)
        started, release = threading.Event(), threading.Event()
        writes = []
        original = Path.write_text

        def stalled(path, data, **kwargs):
            writes.append(json.loads(data))
            started.set()
            if not release.wait(3):
                raise TimeoutError()
            return original(path, data, **kwargs)

        def ingest(wear):
            with live.lock:
                LiveTelemetry._track_sectors(live, IDENTITY, {'wear': wear}, None, 0)

        with patch.object(Path, 'write_text', stalled):
            try:
                ingest(.3)
                self.assertTrue(started.wait(2))
                self.assertFalse(self.store.flush(timeout=.01))
                for value in (.5, .7):
                    ingest(value)
                self.store.remember_series_rule(7, 'SEQUENTIAL')
                self.assertEqual(self.store.car(IDENTITY)['wear_pct_per_lap'], .5)
                self.assertEqual(self.store.series_rule(7), 'SEQUENTIAL')
                self.assertEqual(len(writes), 1)
                self.assertEqual(self.store.save_failures, 0)
            finally:
                release.set()
                self.assertTrue(self.store.flush(timeout=2))
        self.assertEqual([w['cars']['c|t|']['wear_pct_per_lap_samples'] for w in writes],
                         [[.3], [.3, .5, .7]])
        self.assertEqual(writes[0]['series'], {})
        again = PitKnowledge(self.path)
        self.assertEqual(again.series_rule(7), 'SEQUENTIAL')
        self.assertEqual(again.car(IDENTITY), self.store.car(IDENTITY))
        self.assertEqual(again.track(IDENTITY)['transit_loss_s'], 21)

    def test_replace_failure_preserves_previous_file_and_retries_latest(self):
        self.store.learn(IDENTITY, transit_loss_s=25)
        self.store.enable_background()
        self.addCleanup(self.store.flush)
        with patch.object(Path, 'replace', side_effect=OSError):
            self.store.learn(IDENTITY, transit_loss_s=35)
            self.assertFalse(self.store.flush())
        self.assertGreater(self.store.save_failures, 0)
        self.assertEqual(PitKnowledge(self.path).track(IDENTITY)['transit_loss_s'], 25)
        self.assertEqual(self.store.track(IDENTITY)['transit_loss_s'], 30)
        self.assertTrue(self.store.flush())
        self.assertEqual(PitKnowledge(self.path).track(IDENTITY)['transit_loss_s'], 30)

    def test_unavailable_thread_never_falls_back_to_reader_io(self):
        self.store.enable_background()
        self.addCleanup(self.store.flush)
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError):
            self.assertTrue(self.store.learn(IDENTITY, fuel_rate_lps=2))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.save_failures, 1)
        self.store.learn(IDENTITY, fuel_rate_lps=3)
        self.assertTrue(self.store.flush())
        self.assertEqual(PitKnowledge(self.path).car(IDENTITY)['fuel_rate_lps'], 2.5)
