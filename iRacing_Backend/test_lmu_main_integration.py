"""Main-app LMU composition without game access, personal stores or DuckDB."""
import builtins
from contextlib import asynccontextmanager, closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient

try:
    from application_runtime import create_application
except ModuleNotFoundError as exc:
    if exc.name != 'yaml':
        raise
    create_application = None
from lmu_practice_store import LmuPracticeStore
from lmu_shared_memory import LmuLiveUnavailable, SharedMemorySource


@asynccontextmanager
async def idle_lifespan(_app):
    yield


@unittest.skipIf(create_application is None, 'Main-app tests require the iRacing environment (PyYAML).')
class LmuMainIntegrationTests(unittest.TestCase):
    def test_optional_duckdb_does_not_break_main_routes_or_attach_to_the_game(self):
        original_import = builtins.__import__

        def without_duckdb(name, *args, **kwargs):
            if name == 'duckdb' or name.startswith('duckdb.'):
                raise ModuleNotFoundError('DuckDB deliberately absent')
            return original_import(name, *args, **kwargs)

        probed, closed = [], []
        real_close = SharedMemorySource.close

        def track_close(source):
            real_close(source)
            closed.append(source)

        def not_built(self):
            probed.append(self)
            raise LmuLiveUnavailable('NATIVE_NOT_BUILT', 'build first')

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'recording.duckdb'
            source.write_bytes(b'not opened without optional dependency')
            store = root / 'lmu-practice.sqlite3'
            sdk_dir = root / 'sdk'
            with (patch.dict(os.environ, {'LMU_TELEMETRY_DIRS': str(root), 'IRACING_LMU_READER': 'bridge',
                                          'LMU_SDK_DIR': str(sdk_dir)}),
                  patch('lmu_bridge_downloads.downloads.status', autospec=True,
                        return_value={'state': 'CONNECTION_NEEDED'}) as download_status,
                  patch('lmu_irsdk._shared', None),
                  patch('builtins.__import__', side_effect=without_duckdb),
                  patch.object(LmuPracticeStore, '__init__', lambda self: setattr(self, 'path', store)),
                  patch('lmu_bridge_downloads.downloads.request', side_effect=AssertionError('no download')) as request,
                  patch.object(SharedMemorySource, 'probe', not_built),
                  patch.object(SharedMemorySource, 'close', track_close),
                  patch.object(SharedMemorySource, 'open', side_effect=AssertionError('game attach forbidden')) as attach):
                app = create_application('test', idle_lifespan, Mock(status=Mock(return_value={'state': 'STOPPED'})))
                with closing(TestClient(app)) as client, client:
                    status = client.get('/api/lmu/status')
                    self.assertEqual(status.status_code, 200)
                    self.assertEqual(status.json()['dependency'], 'MISSING')
                    self.assertEqual(status.json()['bridge']['state'], 'CONNECTION_NEEDED')
                    self.assertFalse(status.json()['bridge']['buildable'])
                    self.assertFalse(status.json()['diagnostic']['recording'])
                    listing = client.get('/api/lmu/telemetry/files')
                    self.assertEqual(listing.status_code, 200)
                    file_id = listing.json()['files'][0]['file_id']
                    self.assertEqual(client.get('/api/lmu/telemetry/file', params={'file_id': file_id}).status_code, 503)
                    self.assertEqual(client.get('/api/lmu/practice/tasks').json()['tasks'], [])
                    cors = client.options('/api/lmu/status', headers={
                        'Origin': 'http://localhost:24157', 'Access-Control-Request-Method': 'GET'})
                    self.assertEqual(cors.headers['access-control-allow-origin'], 'http://localhost:24157')
                    download_status.assert_called_once_with(sdk_dir.resolve())

                    with self.subTest(fallback='READY'):
                        download_status.return_value = {'state': 'READY'}
                        bridge = client.get('/api/lmu/status').json()['bridge']
                        self.assertEqual(bridge['state'], 'CONNECTION_DOWNLOAD_FAILED')

                    with self.subTest(fallback='unexpected'):
                        defect = RuntimeError('unexpected status failure')
                        download_status.side_effect = defect
                        with self.assertRaises(RuntimeError) as raised:
                            client.get('/api/lmu/status')
                        self.assertIs(raised.exception, defect)

                    with self.subTest(fallback='SDK_UNAVAILABLE'):
                        # The probe found no bridge. The SDK vanished before the status lookup.
                        download_status.side_effect = LmuLiveUnavailable('SDK_UNAVAILABLE', 'headers disappeared')
                        response = client.get('/api/lmu/status')
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()['dependency'], 'MISSING')
                        self.assertEqual(response.json()['bridge'], {
                            'state': 'SDK_UNAVAILABLE', 'message': 'headers disappeared',
                            'sdk_dir': str(sdk_dir.resolve()), 'buildable': False, 'reader': 'bridge',
                        })
                self.assertTrue(client.is_closed)
                self.assertEqual(download_status.call_args_list, [call(sdk_dir.resolve())] * 4)
                self.assertEqual(len(probed), 4)
                self.assertEqual(len(set(probed)), 4)
                self.assertEqual(closed, probed)
                request.assert_not_called()
                attach.assert_not_called()
                self.assertFalse(store.exists())
                self.assertEqual(source.read_bytes(), b'not opened without optional dependency')

    def test_lmu_has_no_second_live_coach(self):
        # Spotter, pit wall, questions and the overlay are the shared iRacing routes.
        app = create_application('test', idle_lifespan, Mock())
        paths = set(app.openapi()['paths'])
        self.assertFalse({p for p in paths if p.startswith(('/api/lmu/spotter', '/api/lmu/voice', '/api/lmu/questions',
                                                            '/api/lmu/overlay', '/api/lmu/live/connection'))})
        self.assertIn('/api/lmu/live/bridge', paths)
        self.assertIn('/api/lmu/live/journal/start', paths)


if __name__ == '__main__':
    unittest.main()
