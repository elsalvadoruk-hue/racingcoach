"""Local fixtures for recovered history and transient failures."""
import http.client
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import analysis_support
import app_settings
import app_update
import backend_api as api
import garage61_api_collector as collector
import garage61_crawler as crawler


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_old_analysis_game_and_mixed_latest(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE sessions(car_path, track_name, track_config, best_lap_s, track_temp_c, recorded_at, analysis_json, filename)')
        identity = dict(car_path='bmwm4gt3', track_name='Fuji', game='iracing')
        with patch.object(api, 'memory_store', SimpleNamespace(_connect=lambda: db)):
            def insert(file, clock, lap):
                db.execute("INSERT INTO sessions VALUES ('bmwm4gt3','Fuji','',?,32,?,'{}',?)", (lap, clock, file))
            insert('unknown', 1, 100.)
            with self.subTest(unknown=True):
                self.assertIsNone(api.last_analysed_session(identity))
            insert('Fuji.ibt', 2, 97.)
            insert('Fuji.IBT', 3, None)
            insert('Fuji.duckdb', 4, 90.)
            history = api.last_analysed_session(identity)
            self.assertEqual((history['sessions'], history['best_lap_s']), (2, 97.))

    def test_locked_csv_retried_without_restart(self):
        path = self.root / 'Garage 61 - Fuji.csv'
        path.write_bytes(b'locked')
        disk = analysis_support.JsonCache(self.root / 'cache.json')
        with patch.object(api, '_REFERENCE_VALIDATION_DISK', disk), patch.object(api.Garage61ReferenceReader, 'parse',
                side_effect=[PermissionError(), SimpleNamespace(metadata={})]):
            self.assertFalse(api.external_reference_validation(path)['usable'])
            self.assertTrue(api.external_reference_validation(path)['usable'])

    def test_stale_ibt_failure_is_rechecked(self):
        index = analysis_support.FileMetadataIndex(self.root / 'index.sqlite3')
        sig = (str(self.root/'sample.ibt'), 20480000, 1234)
        with index._connect() as db:
            db.execute('INSERT INTO files VALUES(?,?,?,?,?)', (*sig, 6, '{"status":"ERROR"}'))
        self.assertIsNone(index.get(sig))

    def test_transient_recording_never_indexed(self):
        for err in (MemoryError(), OSError(121, 'timeout')):
            for quick in (False, True):
                with self.subTest(error=type(err), quick=quick):
                    path = self.root / f'{type(err).__name__}-{quick}.ibt'
                    path.write_bytes(bytes(144))
                    index = Mock()
                    index.get.return_value = None
                    with patch.object(api, '_FILE_METADATA_INDEX', index), patch.object(api, 'cached_file_visibility', return_value=None), \
                         patch.object(api.repository, 'load', side_effect=err), patch.object(api, 'IBTReader', side_effect=err):
                        check = api.quick_file_visibility if quick else api.telemetry_file_visibility
                        self.assertEqual(check(path), api.waiting_file_visibility())
                        index.put.assert_not_called()

    def test_unreadable_store_never_overwritten(self):
        for name in ('corner', 'settings', 'catalog', 'browser'):
            with self.subTest(store=name):
                path = self.root / (name + '.json')
                before = json.dumps({'version': 1, 'items': {}, 'laps': {'1': {}}, 'tracks': {'1': {}},
                                     'telemetry_dirs': ['D:/A', 'E:/B']})
                path.write_text(before, encoding='utf8')
                store = analysis_support.CornerDefinitionStore(path)
                with patch.object(app_settings, 'data_dir', return_value=self.root), patch.object(Path, 'read_text', side_effect=PermissionError()):
                    with self.assertRaises(OSError):
                        if name == 'corner':
                            store.set_track_names('999', '', [])
                        elif name == 'settings':
                            app_settings.save({'recording_memory_saver': True})
                        else:
                            module = crawler if name == 'browser' else collector
                            module.save_catalog(path, module.load_catalog(path))
                self.assertEqual(path.read_text(encoding='utf8'), before)

    def test_interrupted_network_releases_all_jobs(self):
        broken = Mock(side_effect=http.client.IncompleteRead(b'abc'))
        updater = app_update.AppUpdater('1.0.0', self.root, fetch=broken, stage=broken)
        with self.subTest(job='check'):
            updater.check(wait=True)
            self.assertFalse(updater._checking)
        with self.subTest(job='app'):
            updater._run_download({'version': '2.8.0'})
            self.assertEqual(updater._download['state'], 'FAILED')
        with self.subTest(job='voice'):
            voice = app_update.VoiceSync(lambda: {}, self.root, fetch=broken)
            voice._run_download()
            self.assertEqual(voice._job['state'], 'FAILED')

    def test_overlay_background_error_survives_until_success(self):
        from overlay_control import OverlayController
        controller = OverlayController(self.root/'overlay.json')
        child = controller.process = Mock()
        child.poll.return_value = None
        for error in ('style failure', None):
            child.stdout = [json.dumps(dict(state=dict(click_through=not error), error=error))]
            controller._read(child)
            self.assertEqual(controller.status()['error'], error)

    def test_tire_dirs_follow_settings(self):
        with patch.object(api, 'TELEMETRY_DIRS', [self.root]):
            dirs = api.tire_overlay_controller.controllers['iracing'].telemetry_dirs
            self.assertIn(self.root, dirs() if callable(dirs) else dirs)
