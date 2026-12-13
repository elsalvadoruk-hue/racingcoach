"""Synthetic pit wall emission, cancellation and event loop boundaries."""
import asyncio
import threading
import unittest
from unittest.mock import patch

import test_race_engineer as fixture
from voice_coach import ReportRequest


class ReportPublishRaceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixture.PitWallIntegrationTests.setUp

    async def paused_report(self, change, boundary='publish_report', *, after=False):
        # Suspend dispatch, leaving the real selection, binding and ACK logic intact.
        dispatch = asyncio.to_thread
        paused = False

        async def intercept(fn, *args, **kwargs):
            nonlocal paused
            if not paused and getattr(fn, '__name__', '') == boundary:
                paused = True
                if after:
                    response = await dispatch(fn, *args, **kwargs)
                if change == 'off':
                    await self.coach.report(ReportRequest(level='off', reserve_laps=2, pit_lap=8))
                else:
                    for second in range(101, change.get('until', 101) + 1):
                        sample = dict(self.sample, session_time=second,
                                      fuel_l=change.get('fuel_l', 10.), brake=change.get('brake', 0.))
                        self.live.ingest(self.live.identity, sample, self.race)
                if after:
                    return response
            return await dispatch(fn, *args, **kwargs)

        with patch.object(asyncio, 'to_thread', intercept):
            result = await self.coach.report(ReportRequest())
        self.assertTrue(paused)
        if change != 'off' and change.get('fuel_l') == 30.:
            latest = self.live.race_view(**self.live.race_options)
            for field in ('fuel_laps', 'fuel_to_add_l'):
                self.assertEqual(result['pit_wall'][field], latest[field])
        return result['report']

    async def assert_withdrawn(self, change, boundary='publish_report'):
        report = await self.paused_report(change, boundary)
        self.assertIsNone(report)
        self.assertIsNone(self.coach.pending_report)
        self.assertFalse(self.coach.prepared_reports)

    async def test_refuel_before_publish(self):
        await self.assert_withdrawn({'fuel_l': 30.})

    async def test_braking_before_publish(self):
        await self.assert_withdrawn({'brake': .8})

    async def test_continuous_frames_past_deadline(self):
        await self.assert_withdrawn({'until': 116})

    async def test_disable_before_publish(self):
        await self.assert_withdrawn('off')
        self.assertIsNotNone((await self.coach.report(ReportRequest()))['report'])

    async def test_disable_before_older_configuration_runs(self):
        await self.assert_withdrawn('off', 'configure_and_read')
        self.assertEqual(self.live.race_options['reserve_laps'], 2)
        self.assertEqual(self.live.plan_options['pit_lap'], 8)

    async def test_disable_while_new_or_reused_response_returns(self):
        for boundary in ('publish_report', 'select_report'):
            with self.subTest(boundary=boundary):
                if boundary == 'select_report':
                    self.assertIsNotNone((await self.coach.report(ReportRequest()))['report'])
                self.assertIsNone(await self.paused_report('off', boundary, after=True))
                self.assertIsNone(self.coach.pending_report)

    async def test_unchanged_report_can_be_reused_and_acknowledged(self):
        report = await self.paused_report({})
        self.assertTrue(report['audio_base64'])
        self.assertEqual(self.coach.pending_report['decision']['key'], 'pit_soon')
        again = (await self.coach.report(ReportRequest()))['report']
        self.assertEqual(again['note']['id'], report['note']['id'])
        self.assertTrue(self.coach.acknowledge_report(report['note']['id'], audio_completed=True)['accepted'])

    async def test_overlapping_settings_return_a_consistent_view(self):
        dispatch = asyncio.to_thread
        responses = []
        async def reorder(fn, *args, **kwargs):
            if not responses and fn.__name__ == 'configure_and_read':
                responses.append(None)
                responses[0] = await self.coach.report(ReportRequest(level='off', plan_run=self.live.run_id,
                                                                     reserve_laps=2, pit_lap=12, minimum_stops=2))
            return await dispatch(fn, *args, **kwargs)
        with patch.object(asyncio, 'to_thread', reorder):
            earlier = await self.coach.report(ReportRequest(level='off', plan_run=self.live.run_id,
                                                           reserve_laps=.25, pit_lap=6, minimum_stops=1))
        self.assertEqual(earlier['pit_wall'], responses[0]['pit_wall'])

    async def test_refuel_after_worker_returns_withdraws_audio_and_pending(self):
        self.assertIsNone(await self.paused_report({'fuel_l': 30.}, 'publish_report', after=True))
        self.assertIsNone(self.coach.pending_report)

    async def test_refuel_after_reuse_selection_withdraws_audio_and_pending(self):
        self.assertIsNotNone((await self.coach.report(ReportRequest()))['report'])
        self.assertIsNone(await self.paused_report({'fuel_l': 30.}, 'select_report', after=True))
        self.assertIsNone(self.coach.pending_report)

    async def test_new_unchanged_sample_while_response_returns_preserves_call(self):
        report = await self.paused_report({}, 'publish_report', after=True)
        self.assertTrue(report['audio_base64'])
        self.assertEqual(self.coach.pending_report['response']['note']['id'], report['note']['id'])

    async def test_settings_change_only_inside_live_lock(self):
        live, coach = self.live, self.coach
        original = live.lock
        observed = []

        class ObserveSettings:
            def __enter__(self):
                original.acquire()
                observed.append((coach.race_options['reserve_laps'], live.race_options['reserve_laps']))

            def __exit__(self, *args):
                original.release()

        with patch.object(live, 'lock', ObserveSettings()):
            await asyncio.gather(*(coach.report(ReportRequest(level='off', reserve_laps=r, pit_lap=p))
                                   for r, p in ((.25, 6), (2, 8))))
        self.assertTrue(observed)
        self.assertTrue(all(a == b for a, b in observed), observed)
        self.assertIn((live.race_options['reserve_laps'], live.plan_options['pit_lap']), ((.25, 6), (2, 8)))

    async def test_off_and_cache_reads_do_not_block_loop(self):
        original, cached = self.coach.lock, self.coach.fixed_audio.cached
        locks, reads = [], []

        class ObserveLock:
            def __enter__(self):
                locks.append(threading.get_ident())
                original.acquire()

            def __exit__(self, *args):
                original.release()

        def observe_cache(*args, **kwargs):
            reads.append(threading.get_ident())
            return cached(*args, **kwargs)

        with patch.object(self.coach, 'lock', ObserveLock()):
            await self.coach.report(ReportRequest(level='off'))
        with patch.object(self.coach.fixed_audio, 'cached', observe_cache):
            self.assertIsNotNone((await self.coach.report(ReportRequest()))['report'])
        self.assertTrue(locks and reads)
        for operation, threads in [('cache', reads), ('off', locks)]:
            with self.subTest(operation=operation):
                self.assertNotIn(threading.get_ident(), threads)
