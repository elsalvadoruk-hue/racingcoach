"""Analysis and A/B API regressions with synthetic telemetry and isolated storage."""
from contextlib import ExitStack
import asyncio
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

# This fixture sets temporary persistence paths before importing backend_api.
from test_rolling_best import BackToBackLaps, api
from test_practice import FOCUS, run
from practice import PracticeStore


class AnalysisStateTests(BackToBackLaps, unittest.TestCase):
    def setUp(self):
        super().setUp()
        source = self.telemetry([(50, 50), (50, 50), (49, 50)])
        self.sources = {}
        for name in ("baseline.ibt", "candidate.ibt"):
            path = Path(self.work.name) / name
            path.write_bytes(name.encode("ascii"))
            self.sources[name] = replace(source, path=path, signature=api.file_signature(path))
        self.current = run("displayed.ibt")
        self.current["closed_loop_coach"] = {"ranked_focuses": [FOCUS]}
        self.state = {"analysis_result": self.current, "last_analysis_time": 123.0,
                      "file_signature": ("displayed.ibt", 1, 1)}
        self.store = PracticeStore(Path(self.work.name) / "practice.json")
        patches = self.enterContext(ExitStack())
        patches.enter_context(patch.object(api, "shared_sync_state", self.state))
        patches.enter_context(patch.object(api, "memory_store", None))
        patches.enter_context(patch.object(api, "practice_store", self.store))
        self.record = patches.enter_context(patch.object(self.store, "record", wraps=self.store.record))
        self.refresh = patches.enter_context(patch.object(api, "refresh_live_practice"))
        patches.enter_context(patch.object(api, "resolve_telemetry_file",
                                          side_effect=lambda name: self.sources[name].path))
        patches.enter_context(patch.object(api.repository, "load",
                                          side_effect=lambda path: self.sources[path.name]))
        patches.enter_context(patch.object(api, "review_notes", return_value={"notes": [], "pending": []}))
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)

    def test_ab_keeps_the_displayed_analysis_and_practice_start_available(self):
        before = dict(self.state)
        response = self.client.post("/api/experiments/compare", json={
            "baseline_file": "baseline.ibt", "candidate_file": "candidate.ibt"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["comparison"]["lap_distribution"]["baseline"]), 3)
        self.assertEqual(self.state, before)
        self.assertIs(self.state["analysis_result"], self.current)
        self.record.assert_not_called()
        self.refresh.assert_not_called()

        # A/B results leave the main analysis on screen, so its practice action must still work.
        start = self.client.post("/api/practice/start", json={"filename": "displayed.ibt", "focus_index": 0})
        self.assertEqual(start.status_code, 200, start.text)
        self.assertEqual(start.json()["task"]["source_file"], "displayed.ibt")

    def test_normal_analysis_still_updates_the_current_file_and_practice(self):
        response = self.client.post("/api/analyze", json={
            "filename": "baseline.ibt", "include_ai": False, "persist_memory": False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.state["analysis_result"]["file"]["name"], "baseline.ibt")
        self.assertEqual(self.state["file_signature"], self.sources["baseline.ibt"].signature)
        self.assertGreater(self.state["last_analysis_time"], 123.0)
        self.record.assert_called_once()
        self.refresh.assert_called_once()
        self.assertIn("practice", response.json())

    def test_cache_limits_and_source_signature_do_not_block_async_routes(self):
        import threading

        async def exercise():
            caller = threading.get_ident()
            observed = []

            def traced(label, function):
                def call(*args, **kwargs):
                    observed.append((label, threading.get_ident() == caller))
                    return function(*args, **kwargs)
                return call
            with patch.object(api, 'file_signature', traced('stat', api.file_signature)), \
                    patch.object(api.repository, 'select', traced('selection', api.repository.select)):
                await api.load_analysis(api.AnalyzeRequest(filename='baseline.ibt', persist_memory=False, include_ai=False))
            self.assertEqual({field for field, _ in observed}, {'stat', 'selection'})
            self.assertFalse([field for field, blocked in observed if blocked])

        asyncio.run(exercise())

    def test_late_analysis_cannot_displace_a_newer_successful_request(self):
        async def exercise():
            ready = asyncio.Event()
            finish = asyncio.Event()

            async def pause_first(result, request):
                if request.filename == 'baseline.ibt':
                    ready.set()
                    await finish.wait()
                return result

            def request(filename):
                return api.AnalyzeRequest(filename=filename, persist_memory=False, include_ai=False)

            with patch.object(api, 'add_ai_briefing', pause_first), \
                    patch.object(api.repository, 'select', wraps=api.repository.select) as selection:
                older = asyncio.create_task(api.load_analysis(request('baseline.ibt')))
                try:
                    await asyncio.wait_for(ready.wait(), 8)
                    newer = await api.load_analysis(request('candidate.ibt'))
                finally:
                    finish.set()
                self.assertEqual((await older)['file']['name'], 'baseline.ibt')
                self.assertIs(self.state['analysis_result'], newer)
                self.assertEqual(self.state['file_signature'], self.sources['candidate.ibt'].signature)
                self.assertIs(selection.call_args.args[0], self.sources['candidate.ibt'])
                self.record.assert_called_once()
                self.assertEqual(self.record.call_args.args[0]['file']['name'], 'candidate.ibt')
                self.refresh.assert_called_once()

        asyncio.run(exercise())

    def test_practice_start_rechecks_the_displayed_analysis_in_the_worker(self):
        # A request can be waiting in the pool when a different analysis is accepted.
        to_thread = asyncio.to_thread

        async def switch_on_submit(fn, *args, **kwargs):
            self.state['analysis_result'] = run('candidate.ibt')
            return await to_thread(fn, *args, **kwargs)

        with patch.object(asyncio, 'to_thread', switch_on_submit):
            result = self.client.post('/api/practice/start', json={'filename': 'displayed.ibt', 'focus_index': 0})
        self.assertEqual(result.status_code, 409)
        self.record.assert_not_called()
        self.refresh.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_change_during_cache_trim_rejects_the_display_and_skips_grading(self):
        from telemetry_repository import TelemetryRepository, TelemetryFileChanged
        from types import SimpleNamespace
        repo = TelemetryRepository(reader_factory=lambda path: SimpleNamespace(parse=lambda: self.sources[path.name]),
                                   max_bytes=1)
        previous = repo.load(self.sources['baseline.ibt'].path)
        repo.select(previous)
        following = repo.load(self.sources['candidate.ibt'].path)
        selected = repo._selected
        trim = repo._trim

        def replace_while_trimming():
            trim()
            following.path.write_bytes(b'new recording while trimming')

        result = {'file': {'name': 'candidate.ibt'}}
        with patch.object(api, 'repository', repo), patch.object(repo, '_trim', replace_while_trimming):
            with self.assertRaises(TelemetryFileChanged):
                asyncio.run(api.begin_display()(result, following, practice_result=result))
        self.assertIs(self.state['analysis_result'], self.current)
        self.assertEqual(repo._selected, selected)
        self.assertEqual(list(repo._cache), [previous.signature])
        self.record.assert_not_called()
        self.refresh.assert_not_called()

    def test_practice_grading_is_outside_the_cache_lock(self):
        import threading
        free = threading.Event()
        observed = []

        def check(_result):
            def probe():
                with api.repository._lock:
                    free.set()
            worker = threading.Thread(target=probe)
            worker.start()
            observed.append(free.wait(2))
            worker.join(.5)
            return {'active': None, 'history': {}}

        self.record.side_effect = check
        result = {'file': {'name': 'baseline.ibt'}}
        asyncio.run(api.begin_display()(result, self.sources['baseline.ibt'], practice_result=result))
        self.assertEqual(observed, [True])
        self.assertEqual(result['practice'], {'active': None, 'history': {}})

    def test_cancel_during_cache_trim_restores_both_file_and_pinned_arrays(self):
        from telemetry_repository import TelemetryRepository
        from types import SimpleNamespace
        import threading
        repo = TelemetryRepository(reader_factory=lambda path: SimpleNamespace(parse=lambda: self.sources[path.name]),
                                   max_bytes=1)
        previous = repo.load(self.sources['baseline.ibt'].path)
        repo.select(previous)
        following = repo.load(self.sources['candidate.ibt'].path)
        selected = repo._selected
        entered, release, returned = threading.Event(), threading.Event(), threading.Event()
        trim, select = repo._trim, repo.select

        def slow_trim(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            trim(*args, **kwargs)

        def wait_for_select(*args, **kwargs):
            try:
                return select(*args, **kwargs)
            finally:
                returned.set()

        async def exercise():
            result = {'file': {'name': 'candidate.ibt'}}
            pending = asyncio.create_task(api.begin_display()(result, following, practice_result=result))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(returned.wait, 3))
            self.assertIs(self.state['analysis_result'], self.current)
            self.assertEqual(repo._selected, selected)
            self.assertEqual(list(repo._cache), [previous.signature])
            self.record.assert_not_called()
            self.refresh.assert_not_called()

        with patch.object(api, 'repository', repo), patch.object(repo, '_trim', slow_trim), \
                patch.object(repo, 'select', wait_for_select):
            asyncio.run(exercise())

    def test_request_keeps_parsed_recording_after_repository_eviction(self):
        from telemetry_repository import TelemetryRepository
        from types import SimpleNamespace
        source = self.sources['baseline.ibt']
        scoped_repository = TelemetryRepository(max_files=1, reader_factory=lambda path:
            SimpleNamespace(parse=lambda: self.sources[path.name]))
        source = scoped_repository.load(source.path)
        self.assertTrue(scoped_repository.current(source))
        scoped_repository.load(self.sources['candidate.ibt'].path)
        self.assertNotIn(source.signature, scoped_repository._cache)
        self.assertTrue(scoped_repository.current(source))
        with patch.object(api, 'repository', scoped_repository), \
                patch.object(scoped_repository, 'load', side_effect=AssertionError('recording was already read')):
            result = asyncio.run(api.load_analysis(api.AnalyzeRequest(filename=source.path.name),
                                                   parsed_telemetry=source, update_current_analysis=False))
        self.assertIs(scoped_repository._cache[source.signature], source)
        self.assertEqual(result['file']['name'], source.path.name)
        self.assertIs(self.state['analysis_result'], self.current)

    def test_changed_or_different_recording_never_reuses_request_cache(self):
        source = self.sources['baseline.ibt']
        for supplied in (replace(source, signature=('stale', 0, 0)),
                         replace(source, path=self.sources['candidate.ibt'].path)):
            with self.subTest(path=supplied.path, signature=supplied.signature):
                with patch.object(api.repository, 'load', return_value=source) as load:
                    result = asyncio.run(api.load_analysis(api.AnalyzeRequest(filename=source.path.name),
                                                           parsed_telemetry=supplied, update_current_analysis=False))
                load.assert_called_once_with(source.path)
                self.assertEqual(result['file']['name'], source.path.name)


class SessionBestTests(BackToBackLaps, unittest.TestCase):
    def test_late_improvement_is_the_session_best_and_has_zero_gap(self):
        source = self.telemetry([(50, 50), (50, 50), (49, 50)])
        source.channels["LapBestLapTime"] = np.full(source.record_count, 100.0)
        source.channels["LapBestLapTime"][-1] = 99.0
        result = api.TelemetryAnalyzer(source).analyze(api.AnalyzeRequest(target_lap=4, include_ai=False))
        self.assertEqual(result["session"]["session_best_time_s"], 99.0)
        self.assertEqual(result["comparison"]["session_best_time_s"], 99.0)
        self.assertEqual(result["comparison"]["gap_to_session_best_s"], 0.0)

    def test_session_best_ignores_unpublished_or_nonfinite_samples(self):
        source = self.telemetry([(50, 50)])
        for values, expected in (([0, -1, np.nan, np.inf, 100, 99], 99.0),
                                 ([0, -1, np.nan, np.inf], None)):
            with self.subTest(values=values):
                source.channels["LapBestLapTime"] = np.asarray(values)
                self.assertEqual(api.TelemetryAnalyzer(source)._session_best_time(), expected)
        source.channels.pop("LapBestLapTime")
        self.assertIsNone(api.TelemetryAnalyzer(source)._session_best_time())


if __name__ == "__main__":
    unittest.main()
