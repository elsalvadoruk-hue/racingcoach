"""Runtime consumers use exact source segments and explicit unavailable outcomes."""
import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import test_analysis_state as fixtures
api = fixtures.api
from driver_history_scheduling import HistoryActivity
from telemetry_repository import TelemetryRepository
from analysis_support import OBSERVATION_CONTRACT_VERSION


class ApiContractsTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AnalysisStateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.source=self.fixture.sources['baseline.ibt']
        self.client=self.fixture.client

    def repeated(self):
        self.source.laps[1]=replace(self.source.laps[1],lap_number=self.source.laps[0].lap_number)
        return self.source.laps[:2]

    def test_retired_live_service_is_absent_and_old_clients_get_only_standard_logs(self):
        import session_log

        self.assertFalse(any(getattr(route, 'path', '').startswith('/api/live-coach/engineer')
                             for route in api.app.routes))
        for suffix in ('', '/memory', '/parked', '/logs'):
            self.assertEqual(self.client.get('/api/live-coach/engineer' + suffix).status_code, 404)
        self.assertFalse(hasattr(api.live_telemetry, 'engineer_feed'))
        self.assertIsNotNone(api.live_telemetry.pit_wall)
        with (patch.object(session_log, 'sessions', return_value=[]),
              patch.object(session_log, 'export', return_value=('record.zip', b'ordinary')) as export,
              patch.object(session_log, 'send') as send):
            self.assertNotIn('engineer', self.client.get('/api/session-logs').json())
            url = '/api/session-logs/test-run'
            response = self.client.get(url + '/export?engineer=true')
            self.assertEqual(response.content, b'ordinary')
            self.assertEqual(response.headers['X-Log-File-Name'], 'record.zip')
            self.assertNotIn('X-Engineer-Included', response.headers)
            self.assertFalse(export.call_args.kwargs['include_questions'])
            response = self.client.post(url + '/send', json={'engineer': True, 'questions': True})
            self.assertEqual(response.json(), {'sent': True, 'name': 'record.zip'})
            self.assertTrue(export.call_args.kwargs['include_questions'])
            send.assert_called_once()
            self.assertEqual(send.call_args.args[2], b'ordinary')

    def test_first_signature_failure_never_seeds_foreign_cache_and_files_remains_available(self):
        api._FILE_VISIBILITY_CACHE.clear()
        with patch.object(api,'list_ibt_files',return_value=[self.source.path]),patch.object(api,'file_signature',side_effect=FileNotFoundError('removed')):
            result=self.client.get('/api/files?fast=false')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['files'][0]['status'],'UNAVAILABLE')
        self.assertFalse(api._FILE_VISIBILITY_CACHE)
        self.assertEqual(api.telemetry_file_visibility(self.source.path,self.source)['status'],'READY')

    def test_removed_file_during_metadata_read_leaves_other_rows_and_events_usable(self):
        other = self.fixture.sources['candidate.ibt'].path
        for url in ('/api/files?fast=true', '/api/files?fast=false', '/api/status'):
            with self.subTest(url=url):
                vanished = other.with_name('vanished.ibt')
                vanished.write_bytes(b'fixture')

                def visibility(path):
                    if path == vanished:
                        path.unlink()
                    return {'status': 'PENDING'}

                with patch.object(api, 'list_ibt_files', return_value=[vanished, other]), \
                     patch.object(api, 'quick_file_visibility', side_effect=visibility), \
                     patch.object(api, 'telemetry_file_visibility', side_effect=visibility):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    if url.startswith('/api/files'):
                        self.assertEqual([f['name'] for f in response.json()['files']], [other.name])
                    else:
                        self.assertIsNone(response.json()['telemetry'])

    def test_directory_metadata_reads_do_not_block_the_event_loop(self):
        on_loop = []
        original = Path.stat

        async def fetch():
            tid = threading.get_ident()

            def checked(path, *args, **kwargs):
                if path == self.source.path and threading.get_ident() == tid:
                    on_loop.append(path)
                return original(path, *args, **kwargs)

            with patch.object(api, 'list_ibt_files', return_value=[self.source.path]), \
                 patch.object(api, 'quick_file_visibility', return_value={'status': 'PENDING'}), \
                 patch.object(Path, 'stat', new=checked):
                self.assertEqual((await api.get_files(1, fast=True))['files'][0]['name'], self.source.path.name)
                self.assertEqual((await api.get_status(fast=True))['telemetry']['file_name'], self.source.path.name)

        asyncio.run(fetch())
        self.assertFalse(on_loop)

    def test_status_handlers_do_not_do_database_or_csv_io_on_the_event_loop(self):
        async def probe():
            loop_thread = threading.get_ident()
            calls = []

            def record(label, value):
                calls.append((label, loop_thread == threading.get_ident()))
                return value

            store = NS(recent_sessions=lambda *_: [], get_session=lambda _: {'id': 'one'})
            with patch.object(api, 'list_ibt_files', return_value=[]), \
                    patch.object(api, 'resolve_telemetry_file', return_value=None), \
                    patch.object(api, '_external_reference_paths', lambda: record('csv', [])), \
                    patch.object(api, 'memory_runtime_info', lambda: record('memory', {'enabled': True})), \
                    patch.object(api, 'memory_store', store):
                self.assertEqual((await api.health())['external_references']['csv_files'], 0)
                for fast in (True, False):
                    self.assertTrue((await api.get_status(fast))['memory']['enabled'])
                self.assertTrue((await api.get_memory_status())['enabled'])
                self.assertTrue((await api.get_memory_sessions(1))['memory']['enabled'])
                self.assertTrue((await api.get_memory_session('one'))['memory']['enabled'])
            self.assertEqual(calls.count(('memory', False)), 6)
            self.assertEqual(calls.count(('csv', False)), 1)
            self.assertFalse(any(on_loop for _, on_loop in calls))

        asyncio.run(probe())

    def test_busy_and_malformed_parse_remain_distinct(self):
        api._FILE_VISIBILITY_CACHE.clear()
        with patch.object(api,'file_signature',side_effect=PermissionError('busy')):
            self.assertEqual(api.telemetry_file_visibility(self.source.path)['status'],'WAITING_FILE')
        with patch.object(api,'cached_file_visibility',return_value=None),patch.object(api.repository,'load',side_effect=ValueError('malformed')):
            self.assertEqual(api.telemetry_file_visibility(self.source.path)['status'],'ERROR')

    def test_registered_legacy_and_workspace_experiment_loads_own_foreground(self):
        activity=HistoryActivity(live_state=lambda:{'active_drive':False},pressure=lambda:False,idle_seconds=0)
        seen=[]
        def load(path):
            seen.append(activity.reason())
            return self.fixture.sources[path.name]
        with patch.object(api,'_history_activity',activity),patch.object(api.repository,'load',side_effect=load):
            for route in ('/api/experiments/compare','/api/workspace/setup-compare'):
                seen.clear()
                result=self.client.post(route,json={'baseline_file':'baseline.ibt','candidate_file':'candidate.ibt'})
                self.assertEqual(result.status_code,200,result.text)
                self.assertTrue(seen)
                self.assertEqual(set(seen),{'ANALYZING'})
                self.assertIsNone(activity.reason())

    def test_explicit_analyze_range_selects_second_segment_and_bad_range_is_422(self):
        first,second=self.repeated()
        span=[second.start_idx,second.end_idx]
        result=self.client.post('/api/analyze',json={'filename':'baseline.ibt','target_lap':second.lap_number,'target_sample_range':span})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['lap_selection']['target_sample_range'],span)
        self.assertEqual(result.json()['observation_contract_version'],OBSERVATION_CONTRACT_VERSION)
        for span in (None,[1,3]):
            body={'filename':'baseline.ibt','target_lap':first.lap_number}
            if span is not None: body['target_sample_range']=span
            result=self.client.post('/api/analyze',json=body)
            self.assertEqual(result.status_code,422,result.text)

    def test_repeated_number_memory_save_refuses_before_writer_and_read_only_survives(self):
        first,second=self.repeated()
        store=Mock()
        body={'filename':'baseline.ibt','target_lap':first.lap_number,
              'target_sample_range':[first.start_idx,first.end_idx],'persist_memory':True}
        with patch.object(api,'memory_store',store):
            result=self.client.post('/api/analyze',json=body)
        self.assertEqual(result.status_code,422,result.text)
        self.assertIn('구간',result.json()['detail'])
        store.save_analysis.assert_not_called()
        body['persist_memory']=False
        self.assertEqual(self.client.post('/api/analyze',json=body).status_code,200)

    def test_success_then_removed_second_file_cannot_overwrite_first_signature(self):
        api._FILE_VISIBILITY_CACHE.clear()
        other=self.fixture.sources['candidate.ibt'].path
        actual=api.file_signature
        def signature(path):
            if path==other: raise FileNotFoundError('removed second file')
            return actual(path)
        with patch.object(api,'list_ibt_files',return_value=[self.source.path,other]), \
                patch.object(api,'cached_file_visibility',return_value=None),patch.object(api,'file_signature',side_effect=signature):
            result=self.client.get('/api/files?fast=false')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual([row['status'] for row in result.json()['files']],['READY','UNAVAILABLE'])
        self.assertEqual(api._FILE_VISIBILITY_CACHE[actual(self.source.path)]['status'],'READY')
        self.assertEqual(len(api._FILE_VISIBILITY_CACHE),1)

    def test_registered_format_error_and_cancellation_release_foreground_owner(self):
        activity=HistoryActivity(live_state=lambda:{'active_drive':False},pressure=lambda:False,idle_seconds=0)
        with patch.object(api,'_history_activity',activity),patch.object(api.repository,'load',side_effect=api.IBTFormatError('inert malformed source')):
            result=self.client.post('/api/experiments/compare',json={'baseline_file':'baseline.ibt','candidate_file':'candidate.ibt'})
        self.assertEqual(result.status_code,422,result.text)
        self.assertIsNone(activity.reason())
        async def cancellation():
            import httpx
            entered,release=threading.Event(),threading.Event()
            def load(path):
                entered.set()
                if not release.wait(2.): raise TimeoutError('inert cancelled request')
                return self.fixture.sources[path.name]
            with patch.object(api,'_history_activity',activity),patch.object(api.repository,'load',side_effect=load):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app),base_url='http://testserver') as client:
                    task=asyncio.create_task(client.post('/api/experiments/compare',json={'baseline_file':'baseline.ibt','candidate_file':'candidate.ibt'}))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait,1.))
                        self.assertEqual(activity.reason(),'ANALYZING')
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError): await task
                    finally: release.set()
            self.assertIsNone(activity.reason())
        asyncio.run(cancellation())

    def test_workspace_exact_same_number_segments_preview_and_native_basis_refusal(self):
        first,second=self.repeated()
        body={'filename':'baseline.ibt','target_lap':first.lap_number,'target_sample_range':[first.start_idx,first.end_idx],
              'reference_selection':'MANUAL','reference_lap':second.lap_number,'reference_sample_range':[second.start_idx,second.end_idx],
              'preview':True}
        result=self.client.post('/api/workspace/comparison',json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertFalse(result.json()['personalReference']['same_lap'])
        self.assertEqual(result.json()['reference_sample_range'],body['reference_sample_range'])
        self.assertIs(self.fixture.state['analysis_result'],self.fixture.current)
        self.fixture.record.assert_not_called()
        result=self.client.post('/api/workspace/comparison',json={**body,'target_sample_basis':'LMU_NATIVE_LAP_DIST','range_end':'exclusive'})
        self.assertEqual(result.status_code,422,result.text)
        result=self.client.post('/api/workspace/comparison',json={**body,'persist_memory':True})
        self.assertEqual(result.status_code,422,result.text)
        self.assertIs(self.fixture.state['analysis_result'],self.fixture.current)


class ParsedReuseTests(unittest.TestCase):
    def test_populated_old_same_signature_parse_is_not_relabelled(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source.ibt';path.write_bytes(b'inert')
            from analysis_numeric import file_signature
            signature=file_signature(path)
            old=NS(path=path,signature=signature,metadata={'old':True},channels={})
            fresh=NS(path=path,signature=signature,metadata={},channels={})
            reader=Mock(return_value=NS(parse=lambda:fresh))
            repository=TelemetryRepository(reader_factory=reader)
            repository._cache[signature]=old
            self.assertIs(repository.load(path),fresh)
            self.assertEqual(old.metadata,{'old':True})
            self.assertFalse(repository.retain(old))
            self.assertIs(repository.load(path),fresh)
            reader.assert_called_once()

    def test_actual_ibt_parse_establishes_missing_game_without_overwriting_explicit_labels(self):
        from ibt_reader import IBTReader
        from test_ingestion_reader_boundaries import simple_ibt
        from reference_conditions import external_reference_compatibility
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'same-name.ibt';simple_ibt(path)
            reader=IBTReader(path)
            parsed=reader.parse()
            self.assertEqual(parsed.metadata['game'],'iracing')
            self.assertEqual(parsed.metadata['source_provenance']['parser'],'IBTReader')
            extract=reader._extract_metadata
            for game in ('lmu','unknown'):
                with patch.object(reader,'_extract_metadata',side_effect=lambda *args,game=game:{**extract(*args),'game':game}):
                    self.assertEqual(reader.parse().metadata['game'],game)
            ref={'source':'GARAGE61_API','car_platform_id':'42','track_platform_id':'100'}
            unknown={'car_platform_id':'42','track_platform_id':'100'}
            self.assertEqual(external_reference_compatibility(ref,unknown)['reason'],'SIMULATOR_UNKNOWN')

    def test_current_lmu_parser_reuses_exact_interval_proof_but_reparses_pre_interval_object(self):
        import copy
        import test_lmu_ibt as lmu_fixture
        from lmu_ibt import LmuIbtReader
        if lmu_fixture.duckdb is None: self.skipTest('DuckDB not installed')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'native.duckdb';lmu_fixture.make_circuit(path)
            repository=TelemetryRepository(reader_factory=LmuIbtReader)
            current=repository.load(path)
            self.assertTrue(repository.current(current))
            self.assertIs(repository.load(path),current)
            old=copy.deepcopy(current)
            old.metadata.pop('lmu_pit_interval_support')
            repository._cache[old.signature]=old
            self.assertFalse(repository.current(old))
            fresh=repository.load(path)
            self.assertIsNot(fresh,old)
            self.assertTrue(repository.current(fresh))
            self.assertNotIn('lmu_pit_interval_support',old.metadata)
            import numpy as np
            np.testing.assert_equal(fresh.channels['Speed'],current.channels['Speed'])
