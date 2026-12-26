"""ASGI responsiveness under bounded synthetic lock and worker contention."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import anyio
from fastapi import FastAPI, WebSocketDisconnect
import httpx

from voice_coach import register_voice_routes


class FakeSocket:
    query_params = {}

    async def accept(self):
        pass

    async def send_json(self, value):
        if value['type'] == 'spotter':
            raise WebSocketDisconnect()


class SpotterAsyncResponsivenessTests(unittest.IsolatedAsyncioTestCase):
    async def test_fast_stream_does_not_wait_for_heartbeat_to_publish_a_new_or_withdrawn_cue(self):
        sequence = []
        changes = iter([(1, None), (1, None), (2, 2), (2, 2), (2, None), (2, None)])
        ticks = []

        def snapshot(**kwargs):
            view = original()
            if 'should_publish' not in kwargs:
                return view
            try:
                serial, cue = next(changes)
            except StopIteration:
                raise WebSocketDisconnect()
            view['drill'] = {'active': True, 'serial': serial, 'cue_serial': cue}
            ticks.append(serial)
            return view if kwargs['should_publish'](view) else None

        class Collect(FakeSocket):
            async def send_json(self, value):
                if value['type'] == 'spotter':
                    sequence.append((len(ticks), value['drill']['cue_serial']))

        app, stream, original = self.app(snapshot)
        with patch('voice_coach.time', SimpleNamespace(monotonic=lambda: 1.0)):
            await stream(Collect())
        self.assertEqual(sequence, [(1, None), (3, 2), (5, None)])

    async def test_stream_and_health_survive_busy_background_and_http_workers(self):
        app, stream, _ = self.app()
        # Use a private event loop's only default worker, as a long file read would.
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        limiter = anyio.to_thread.current_default_thread_limiter()
        original = limiter.total_tokens
        limiter.total_tokens = 1
        release = threading.Event()
        busy = [threading.Event(), threading.Event()]

        def occupy(slot):
            busy[slot].set()
            release.wait(3)

        workers = [asyncio.create_task(asyncio.to_thread(occupy, 0)),
                   asyncio.create_task(anyio.to_thread.run_sync(occupy, 1))]
        sent = []

        class Stream(FakeSocket):
            async def send_json(self, value):
                sent.append(value['type'])
                await super().send_json(value)

        try:
            for _ in range(200):
                if all(event.is_set() for event in busy):
                    break
                await asyncio.sleep(.005)
            self.assertTrue(all(event.is_set() for event in busy))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                reads = asyncio.gather(stream(Stream()), client.get('/api/live-coach/spotter/link-health'))
                _, response = await asyncio.wait_for(reads, .5)
            self.assertEqual(sent, ['ready', 'spotter'])
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['connected'])
            self.assertFalse(any(worker.done() for worker in workers))
        finally:
            release.set()
            limiter.total_tokens = original
            await asyncio.gather(*workers)

    def app(self, status=None, lock=None):
        def view(**kwargs):
            return dict(serial=0, active=True, state=1, raw_state=1, run_id='synthetic',
                        events=[], radio={}, settings={}, sent_at=time.time())

        live = SimpleNamespace(lock=lock or threading.RLock(), clock=time.time,
            radio=SimpleNamespace(welcome=lambda now: None), spotter_status=status or view,
            spotter_link_health=lambda: dict(version=1, state='CONNECTED', connected=True,
                link_state='DRIVING', sample_age_s=.01, game='lmu', run_id='synthetic'))
        app = FastAPI()
        with patch('voice_coach.SpotterAudio'), patch.object(app, 'include_router', wraps=app.include_router) as included:
            register_voice_routes(app, SimpleNamespace(live=live, speech=None, store=SimpleNamespace(record_radio=lambda items: None)), None, None, None, None)
        voice_router = included.call_args.args[0]

        @app.get('/synthetic-control')
        async def control():
            return {'ok': True}

        stream = next(route.endpoint for route in voice_router.routes if route.path == '/api/live-coach/spotter/events')
        self.routes = {route.path:route.endpoint for route in voice_router.routes if getattr(route, 'methods', None) != {'GET'}}
        self.live = live
        return app, stream, view

    async def assert_control_responsive(self, stream, app, release):
        # The fallback timer releases a broken implementation without hanging
        # the test. The passing implementation releases through a real ASGI GET.
        timer = threading.Timer(.4, release.set)
        timer.start()
        start = time.perf_counter()
        task = asyncio.create_task(stream(FakeSocket()))
        try:
            await asyncio.sleep(.01)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                response = await client.get('/synthetic-control')
            elapsed = time.perf_counter() - start
            self.assertEqual(response.status_code, 200)
            self.assertLess(elapsed, .2, f'ASGI event loop was blocked for {elapsed:.3f}s')
        finally:
            release.set(); timer.cancel()
            await asyncio.wait_for(task, 2)

    async def test_snapshot_wait_does_not_block_unrelated_asgi_control_request(self):
        release = threading.Event()
        calls = 0
        app, _, view = self.app()

        def slow_status(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                release.wait(1)
            return view()

        app, stream, _ = self.app(status=slow_status)
        await self.assert_control_responsive(stream, app, release)

    async def test_initial_welcome_lock_wait_does_not_block_asgi_control_request(self):
        release, acquired = threading.Event(), threading.Event()
        lock = threading.RLock()

        def lock_owner():
            with lock:
                acquired.set()
                release.wait(2)

        owner = threading.Thread(target=lock_owner)
        owner.start()
        self.assertTrue(acquired.wait(1))
        app, stream, _ = self.app(lock=lock)
        try:
            await self.assert_control_responsive(stream, app, release)
        finally:
            release.set(); owner.join(2)

    async def test_hotkey_feedback_and_render_do_not_hold_the_event_loop(self):
        from fastapi import WebSocketDisconnect
        from voice_coach import RadioDeliveryBatch
        for operation in ('hotkey', 'feedback', 'render'):
            with self.subTest(operation=operation):
                app, _, _ = self.app()
                loop_thread = threading.get_ident()
                seen = []
                class Probe:
                    def __enter__(self):
                        seen.append(threading.get_ident())
                    def __exit__(self, *args):
                        pass
                self.live.lock = Probe()
                def state(**kwargs):
                    with self.live.lock:
                        if kwargs:
                            raise WebSocketDisconnect()
                        return {'hotkey_serial': 0}
                self.live.hotkey_state = state
                self.live.radio.get = lambda *_: None
                self.live.run_id = 'synthetic'
                self.live.identity = {}
                self.live.pit_wall = SimpleNamespace(race={})
                prefix = '/api/live-coach/'
                if operation == 'hotkey':
                    await self.routes[prefix+'events'](FakeSocket())
                elif operation == 'render':
                    self.assertEqual(await self.routes[prefix+'spotter/radio/{identifier}/render']('old'), {'event':None})
                else:
                    result = await self.routes[prefix+'radio-delivery'](RadioDeliveryBatch(events=[]))
                    self.assertEqual(result, {'recorded': 0})
                self.assertTrue(seen)
                self.assertNotIn(loop_thread, seen)

    async def test_disabled_report_settings_and_snapshot_do_not_hold_event_loop(self):
        from voice_coach import VoiceCoach, ReportRequest
        seen = []
        class Monitor:
            def __enter__(self):
                seen.append(threading.get_ident())
            def __exit__(self, *args):
                pass
        live = SimpleNamespace(lock=Monitor(), context=lambda: {'connected': False}, race_view=lambda **kw: {})
        coach = SimpleNamespace(live=live, lock=threading.RLock(), prepared_reports=[])
        result = await VoiceCoach.report(coach, ReportRequest(level='off'))
        self.assertIsNone(result['report'])
        self.assertTrue(seen)
        self.assertNotIn(threading.get_ident(), seen)

    async def test_source_health_not_queued_behind_unrelated_sync_route_workers(self):
        app, _, _ = self.app()
        release, acquired = threading.Event(), threading.Event()
        limiter = anyio.to_thread.current_default_thread_limiter()
        original = limiter.total_tokens
        limiter.total_tokens = 1

        def occupied_worker():
            acquired.set(); release.wait(2)

        worker = asyncio.create_task(anyio.to_thread.run_sync(occupied_worker))
        timer = threading.Timer(.4, release.set)
        timer.start()
        try:
            for _ in range(100):
                if acquired.is_set():
                    break
                await asyncio.sleep(.002)
            self.assertTrue(acquired.is_set())
            start = time.perf_counter()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                response = await client.get('/api/live-coach/spotter/link-health')
            elapsed = time.perf_counter() - start
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['connected'])
            self.assertLess(elapsed, .2, f'Health GET waited {elapsed:.3f}s for unrelated workers')
        finally:
            release.set(); timer.cancel(); await worker; limiter.total_tokens = original


if __name__ == '__main__':
    unittest.main()
