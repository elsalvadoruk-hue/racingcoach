"""A stalled ASGI loop must leave bounded evidence without waiting on it."""
import asyncio
import threading
import time
import unittest
from unittest.mock import patch

from asgi_watchdog import AsgiWatchdog


class AsgiWatchdogTests(unittest.IsolatedAsyncioTestCase):
    async def test_stack_capture_never_reads_source_text_or_unknown_context(self):
        events = []
        observer = AsgiWatchdog(lambda: {'run_id': 'synthetic', 'game': 'iracing',
                                         'private_value': 'must not be retained'}, emit=events.append)
        observer.owner = threading.get_ident()
        now = time.monotonic()
        with patch('linecache.getline', side_effect=AssertionError('source text was read')):
            observer._report('asgi_stalled', now, now-1.)
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]['stack'])
        self.assertNotIn('private_value', events[0])

    async def test_other_thread_records_blocked_loop_and_one_recovery(self):
        events = []
        seen = threading.Event()

        def emit(event):
            events.append(event)
            if event['kind'] == 'asgi_stalled':
                seen.set()

        observer = AsgiWatchdog(lambda: {'run_id': 'synthetic', 'game': 'lmu'},
                                emit=emit, threshold=.08, interval=.01)
        await observer.start()
        await asyncio.sleep(.02)
        try:
            # The watchdog must continue while this loop cannot run a callback.
            self.assertTrue(seen.wait(.4), 'no diagnostic while ASGI was blocked')
            await asyncio.sleep(.04)
        finally:
            await observer.close()
        stalled = [event for event in events if event['kind'] == 'asgi_stalled']
        recovered = [event for event in events if event['kind'] == 'asgi_recovered']
        self.assertEqual(len(stalled), 1)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(stalled[0]['run_id'], 'synthetic')
        self.assertEqual(stalled[0]['game'], 'lmu')
        self.assertLessEqual(len(stalled[0]['stack']), 16)
        self.assertTrue(all(set(frame) == {'file', 'line', 'function'} for frame in stalled[0]['stack']))
        self.assertFalse(observer.thread.is_alive())

    async def test_normal_pulses_and_shutdown_do_not_report_an_outage(self):
        events = []
        observer = AsgiWatchdog(lambda: {}, emit=events.append, threshold=.1, interval=.01)
        await observer.start()
        await asyncio.sleep(.05)
        await observer.close()
        self.assertEqual(events, [])

    async def test_optional_diagnostic_failure_does_not_terminate_observer(self):
        called = threading.Event()

        def broken(event):
            called.set()
            raise OSError('synthetic log unavailable')

        observer = AsgiWatchdog(lambda: {}, emit=broken, threshold=.05, interval=.01)
        await observer.start()
        try:
            self.assertTrue(called.wait(.3))
            self.assertTrue(observer.thread.is_alive())
        finally:
            await observer.close()


if __name__ == '__main__':
    unittest.main()
