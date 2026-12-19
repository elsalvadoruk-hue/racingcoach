"""A continuously supplied native queue must yield without losing button edges."""
import asyncio
from collections import deque
import ctypes as c
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from radio_button_input import Header, WindowsButtons
from radio_buttons import ButtonRadio


class InlineReader:
    """Use the production state reducer with scripted, single-step clocks."""
    def __init__(self, buttons):
        from radio_button_input import WindowsButtons
        from wheel_input import InputState
        self.buttons = buttons
        self.native = WindowsButtons()
        self.state = InputState()
        self.started = False

    async def read(self, policy):
        if self.started:
            await asyncio.sleep(0 if getattr(self.native, 'backlogged', False) else .016)
        self.started = True
        if not self.buttons.clients:
            return None
        game = self.native.foreground_game()
        return self.state.sample(self.native, game, self.buttons.input_policy())

    async def close(self):
        self.native.close()


class NativeQueue:
    """Only raw-input bytes are simulated; production decoding/polling is used."""
    def __init__(self, reports=(), *, continuous=False):
        self.native = WindowsButtons.__new__(WindowsButtons)
        self.native.window = None
        self.native.devices = {1: (None, 'device', 1, None)}
        self.messages = deque(reports)
        self.continuous = continuous
        self.current = None
        self.peek_calls = self.dispatched = 0
        self.reported = []
        self.thread_ids = []
        self.elapsed = 0.
        self.report_cost = 0.
        self.native.peek = self.peek
        self.native.raw = self.raw
        self.native.report = self.report
        self.native.dispatch = self.dispatch

    def peek(self, pointer, *_):
        self.peek_calls += 1
        # Prevent an old, unbounded implementation from hanging the test runner.
        if self.continuous and self.peek_calls > 4096:
            raise AssertionError('The continuously replenished native queue never yielded')
        if not self.messages and not self.continuous:
            return 0
        self.current = self.messages.popleft() if self.messages else bytes([self.peek_calls % 2])
        if isinstance(self.current, tuple):
            pointer._obj.message = 0xfe
            pointer._obj.wParam = 2
            pointer._obj.lParam = self.current[1]
        else:
            pointer._obj.message = 0xff
            pointer._obj.lParam = self.peek_calls
        return 1

    def raw(self, handle, command, data, size, header_size):
        header = Header(kind=2, size=header_size + 8 + len(self.current), device=1, param=0)
        packet = bytes(header) + bytes((c.c_uint32 * 2)(1, len(self.current))) + self.current
        size._obj.value = len(packet)
        if data is None:
            return 0
        c.memmove(data, packet, len(packet))
        return len(packet)

    def report(self, device, payload):
        self.reported.append(payload[0])
        self.thread_ids.append(threading.get_ident())
        self.elapsed += self.report_cost
        return [('buttons', {'pressed'} if payload[0] else set())]

    def dispatch(self, *_):
        self.dispatched += 1
        self.thread_ids.append(threading.get_ident())


class NativeBudgetTests(unittest.TestCase):
    def test_unwatched_device_skips_payload_copy_but_still_dispatches(self):
        queue = NativeQueue([bytes([1, 0]), bytes([1])])
        queue.native.watched = frozenset()
        with patch('radio_button_input.c.string_at', side_effect=AssertionError('unneeded copy')):
            self.assertEqual(queue.native.changes(), [])
        self.assertEqual(queue.dispatched, 2)
        queue.native.watched = None
        queue.messages.append(bytes([1, 0]))
        self.assertEqual(len(queue.native.changes()), 2)

    def test_a_continual_native_queue_yields_to_an_asgi_get(self):
        async def scenario(game):
            queue = NativeQueue(continuous=True)
            native = SimpleNamespace(foreground_game=lambda: None, changes=queue.native.changes,
                                     shortcuts_down=lambda _: set(), close=lambda: None)
            service = ButtonRadio.__new__(ButtonRadio)
            service.clients = {asyncio.Queue(maxsize=1): False}
            service.shortcuts = {'iracing': [], 'lmu': []}
            service.maps = {'iracing': {}, 'lmu': {}}
            service.coach = SimpleNamespace(live=SimpleNamespace(game=game))
            app = FastAPI()
            @app.get('/heartbeat')
            async def heartbeat():
                return {'active': True}
            with patch('radio_button_input.WindowsButtons', lambda: native):
                task = asyncio.create_task(service.pump())
                try:
                    for _ in range(100):
                        if queue.dispatched or task.done():
                            break
                        await asyncio.sleep(.005)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                        response = await client.get('/heartbeat')
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.json()['active'])
                    self.assertGreater(queue.dispatched, 0)
                    self.assertFalse(task.done(), 'Native input monopolized or aborted the shared ASGI loop')
                finally:
                    service.clients.clear()
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                asyncio.run(scenario(game))

    def test_time_budget_retains_the_rest_of_a_multi_report_packet_in_order(self):
        reports = [bytes([0, 1, 0, 1, 0, 1]), bytes([1, 0])]
        queue = NativeQueue(reports)
        queue.report_cost = .003
        clock = SimpleNamespace(monotonic=lambda: queue.elapsed)
        with patch('radio_button_input.time', clock, create=True):
            first = queue.native.changes()
            self.assertGreater(len(first), 0)
            self.assertLess(len(first), 6, 'A single HID packet ignored the native polling time budget')
            changes = list(first)
            for _ in range(20):
                changes.extend(queue.native.changes())
        self.assertEqual(queue.reported, [0, 1, 0, 1, 0, 1, 1, 0])
        self.assertEqual([bool(state) for _, state in changes], [False, True, False, True, False, True, True, False])
        self.assertEqual(queue.dispatched, 2, 'A native message must be dispatched exactly once')
        self.assertEqual(set(queue.thread_ids), {threading.get_ident()})

    def test_report_count_is_bounded_even_before_the_clock_advances(self):
        reports = bytes(index % 2 for index in range(512))
        queue = NativeQueue([reports])
        with patch('radio_button_input.time', SimpleNamespace(monotonic=lambda: 0.), create=True):
            first = queue.native.changes()
            self.assertGreater(len(first), 0)
            self.assertLess(len(first), len(reports), 'One multi-report packet drained without yielding')
            changes = list(first)
            for _ in range(512):
                changes.extend(queue.native.changes())
        self.assertEqual(queue.reported, list(reports))
        self.assertEqual(len(changes), len(reports))
        self.assertEqual(queue.dispatched, 1)

    def test_device_removal_stays_after_the_deferred_packet_before_later_edges(self):
        queue = NativeQueue([bytes([0, 1, 0, 1]), ('removed', 1), bytes([1, 0])])
        queue.report_cost = .003
        with patch('radio_button_input.time', SimpleNamespace(monotonic=lambda: queue.elapsed), create=True):
            changes = queue.native.changes()
            self.assertEqual(len(changes), 2)
            self.assertEqual(len(queue.messages), 2, 'Later native messages were removed before the deferred packet')
            for _ in range(20):
                changes.extend(queue.native.changes())
        self.assertEqual(changes, [('buttons', set()), ('buttons', {'pressed'}),
                                   ('buttons', set()), ('buttons', {'pressed'}),
                                   ('removed', 'hid:device:'), ('buttons', {'pressed'}), ('buttons', set())])
        self.assertEqual(queue.dispatched, 3)


if __name__ == '__main__':
    unittest.main()
