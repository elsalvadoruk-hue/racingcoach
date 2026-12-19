"""Off-device regression tests for the window owner and loop handoff."""
import asyncio
from queue import Empty, Queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from radio_buttons import ButtonRadio
from speech_shortcuts import SpeechShortcuts

KEY = 'hid:' + 'a' * 24 + ':b1'


def service():
    buttons = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game='iracing')))
    speech = buttons.speech_inputs = SpeechShortcuts(buttons)
    speech.rows['local'] = {'code': KEY, 'label': 'wheel'}
    queue = asyncio.Queue(maxsize=16)
    speech.listeners[queue] = 'local'
    buttons.clients[queue] = False
    return buttons, speech, queue


class Controller:
    def __init__(self):
        self.calls = []
        self.incoming = Queue()
        self.idle = threading.Event()
        self.drained = threading.Event()
        self.closed = threading.Event()

    def open(self):
        self.calls.append(threading.get_ident())
        return self

    def foreground_game(self):
        self.calls.append(threading.get_ident())
        return 'iracing'

    def changes(self):
        self.calls.append(threading.get_ident())
        try:
            frame = self.incoming.get_nowait()
        except Empty:
            self.idle.set()
            return []
        if isinstance(frame, Exception):
            raise frame
        if self.incoming.empty():
            self.drained.set()
        return [('wheel', {KEY} if down else set()) for down in frame]

    def shortcuts_down(self, bindings):
        self.calls.append(threading.get_ident())
        return set()

    def close(self):
        self.calls.append(threading.get_ident())
        self.closed.set()


class OwnerTests(unittest.TestCase):
    def test_delay_split_uses_one_oldest_transition_and_no_identifiers(self):
        from wheel_input import Batch, Timing
        batch = Batch(None, None, frozenset(), frozenset(), frozenset(), (KEY,), (),
                      (Timing(100, 12., 11.98), Timing(1500, 11., 10.75)), sampled_at=12.)
        self.assertEqual(batch.oldest(), 9.5)
        self.assertEqual(batch.delay_ms(12.25), (1250., 250., 1250.))
        from dataclasses import replace
        self.assertEqual(replace(batch, waits=(None,)).delay_ms(13.), (-1., -1., 1000.))
        self.assertEqual(replace(batch, waits=(Timing(0, 11., 10.99),)).delay_ms(12.)[0], 0)

    def test_only_short_win64_calls_hold_the_interpreter_lock(self):
        import ctypes
        from radio_button_input import WindowsButtons
        from unittest.mock import MagicMock
        blocking, quick = MagicMock(), MagicMock()
        blocking.CreateWindowExW.return_value = 1
        blocking.CreateEventW.return_value = 2
        with patch.object(ctypes, 'WinDLL', return_value=blocking, create=True), \
                patch.object(ctypes, 'PyDLL', return_value=quick):
            native = WindowsButtons()
            expected = quick if ctypes.sizeof(ctypes.c_void_p) == 8 else blocking
            for fn, name in ((native.raw, 'GetRawInputData'), (native.tick_count, 'GetTickCount'),
                             (native.keys, 'GetAsyncKeyState'), (native.get_usages, 'HidP_GetUsages'),
                             (native.get_hat, 'HidP_GetUsageValue')):
                self.assertIs(fn, getattr(expected, name))
            self.assertIs(native.wait_messages, blocking.MsgWaitForMultipleObjectsEx)
            self.assertIs(native.dispatch, blocking.DispatchMessageW)
            self.assertIs(native.peek, blocking.PeekMessageW)
            native.close()

    def test_input_drains_during_a_blocked_web_loop_and_replays_ordered_edges(self):
        async def scenario():
            buttons, speech, queue = service()
            native = Controller()
            owner = threading.get_ident()
            with patch('radio_button_input.WindowsButtons', native.open):
                task = asyncio.create_task(buttons.pump())
                try:
                    for _ in range(100):
                        if speech.primed:
                            break
                        await asyncio.sleep(.005)
                    self.assertTrue(speech.primed)
                    native.incoming.put([True, False, True, False])
                    # Simulate ASGI being unavailable. The window must still drain.
                    self.assertTrue(native.drained.wait(.5), 'native reports were blocked by ASGI')
                    events = [await asyncio.wait_for(queue.get(), 1) for _ in range(4)]
                    self.assertEqual([x['down'] for x in events], [True, False, True, False])
                finally:
                    buttons.clients.clear()
                    await asyncio.wait_for(task, 1)
            self.assertTrue(native.closed.is_set())
            self.assertNotIn(owner, native.calls)
            self.assertEqual(len(set(native.calls)), 1)
        asyncio.run(scenario())

    def test_cancel_while_held_closes_owner_and_releases(self):
        async def scenario():
            buttons, speech, queue = service()
            native = Controller()
            with patch('radio_button_input.WindowsButtons', native.open):
                task = asyncio.create_task(buttons.pump())
                try:
                    for _ in range(100):
                        if speech.primed:
                            break
                        await asyncio.sleep(.005)
                    self.assertTrue(speech.primed)
                    native.incoming.put([True])
                    self.assertTrue((await asyncio.wait_for(queue.get(), 1))['down'])
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(native.closed.is_set())
            self.assertFalse(queue.get_nowait()['down'])
        asyncio.run(scenario())

    def test_native_error_releases_and_subsequent_reader_can_open(self):
        async def scenario():
            for _ in range(2):
                buttons, speech, queue = service()
                native = Controller()
                with patch('radio_button_input.WindowsButtons', native.open):
                    task = asyncio.create_task(buttons.pump())
                    for _ in range(100):
                        if speech.primed:
                            break
                        await asyncio.sleep(.005)
                    native.incoming.put([True])
                    self.assertTrue((await asyncio.wait_for(queue.get(), 1))['down'])
                    native.incoming.put(OSError('private device details'))
                    await asyncio.wait_for(task, 1)
                self.assertTrue(native.closed.is_set())
                self.assertFalse(queue.get_nowait()['down'])
                error = queue.get_nowait()['error']
                self.assertNotIn('private device details', error)
        asyncio.run(scenario())

    def test_handoff_overflow_discards_commands_and_reconciles_until_release(self):
        from wheel_input import InputThread, InputState
        async def scenario():
            buttons, speech, queue = service()
            policy = buttons.input_policy()
            reader, state, native = InputThread(), InputState(), Controller()
            speech.poll(set(), 'iracing')
            speech.poll({KEY}, 'iracing')
            self.assertTrue(queue.get_nowait()['down'])
            for i in range(reader.capacity + 1):
                native.incoming.put([i % 2 == 0])
                reader._offer(state.sample(native, 'iracing', policy))
            self.assertEqual(len(reader.pending), 1)
            self.assertTrue(reader.pending[0].reset)
            for down in [True, False, True, False]:
                native.incoming.put([down])
                batch = state.sample(native, 'iracing', policy)
                if batch:
                    reader._offer(batch)
            async def read(_):
                if reader.pending:
                    return reader.pending.popleft()
                buttons.clients.clear()
            reader.read = read
            with self.assertLogs('radio_buttons', level='WARNING'):
                await buttons.pump(reader)
            self.assertEqual([queue.get_nowait()['down'] for _ in range(queue.qsize())], [False, True, False])
        asyncio.run(scenario())

    def test_old_press_cannot_enter_a_new_capture_dialog(self):
        from wheel_input import InputState
        async def scenario():
            buttons, speech, queue = service()
            state, native = InputState(), Controller()
            capture = asyncio.Queue()
            speech.poll(set(), 'iracing')
            native.incoming.put([True])
            old = state.sample(native, 'iracing', buttons.input_policy())
            buttons.clients[capture] = True
            native.incoming.put([True])
            current = state.sample(native, 'iracing', buttons.input_policy())
            frames = [old, current]
            async def read(_):
                if frames:
                    return frames.pop(0)
                buttons.clients.clear()
            await buttons.pump(SimpleNamespace(read=read, close=lambda:asyncio.sleep(0)))
            self.assertTrue(capture.empty())
            self.assertTrue(queue.empty())
        asyncio.run(scenario())

    def test_wait_binds_only_raw_input_and_has_a_finite_timeout(self):
        from radio_button_input import WindowsButtons
        from unittest.mock import Mock
        n = WindowsButtons.__new__(WindowsButtons)
        n.wait_handles = object()
        n.wait_messages = Mock(return_value=258)
        n.wait_for_input()
        n.wait_messages.assert_called_once_with(1, n.wait_handles, 16, 0x0400, 4)

    def test_stale_press_is_blocked_until_release_then_a_new_press(self):
        from wheel_input import InputState, Timing
        from dataclasses import replace
        import time
        async def scenario():
            buttons, speech, queue = service()
            speech.poll(set(), 'iracing')
            state, native = InputState(), Controller()
            frames = []
            for held in [True, False, True, False]:
                native.incoming.put([held])
                frames.append(state.sample(native, 'iracing', buttons.input_policy()))
            frames[0] = replace(frames[0], waits=(Timing(0, time.perf_counter()-60, None),))
            async def read(_):
                if frames:
                    return frames.pop(0)
                buttons.clients.clear()
            await buttons.pump(SimpleNamespace(read=read, close=lambda:asyncio.sleep(0)))
            self.assertEqual([queue.get_nowait()['down'] for _ in range(queue.qsize())], [True,False])
        asyncio.run(scenario())

    def test_shutdown_during_join_cannot_restart_for_new_client(self):
        async def scenario():
            buttons, speech, queue = service()
            joining, finish = asyncio.Event(), asyncio.Event()
            async def read(_):
                buttons.clients.clear()
            async def close():
                joining.set()
                await finish.wait()
            with patch('radio_button_input.WindowsButtons', Controller().open):
                old = buttons.task = asyncio.create_task(buttons.pump(SimpleNamespace(read=read, close=close)))
                await asyncio.wait_for(joining.wait(), 1)
                buttons.clients[queue] = False
                shutdown = asyncio.create_task(buttons.shutdown())
                await asyncio.sleep(0)
                finish.set()
                result = await asyncio.wait_for(shutdown, 1)
                try:
                    self.assertIs(buttons.task, old)
                    self.assertTrue(result['closed'])
                finally:
                    buttons.clients.clear()
                    await asyncio.wait_for(buttons.task, 1)
        asyncio.run(scenario())

    def test_failed_native_cleanup_is_retained_and_blocks_registration(self):
        from wheel_input import InputThread
        async def scenario():
            native = Controller()
            def fail():
                raise OSError('failed teardown')
            native.close = fail
            with patch.object(InputThread, '_owner', threading.Lock()), \
                    patch.object(InputThread, '_debt', None, create=True), \
                    patch('radio_button_input.WindowsButtons', native.open), \
                    self.assertLogs('wheel_input', level='ERROR'):
                buttons, speech, queue = service()
                buttons.task = asyncio.create_task(buttons.pump())
                for _ in range(100):
                    if speech.primed:
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(speech.primed)
                result = await buttons.shutdown()
                self.assertFalse(result['closed'])
                self.assertIn('wheel-input', result['shutdown_debt'])
                self.assertFalse(InputThread._owner.acquire(blocking=False))
                self.assertIs(InputThread._debt, native)
        asyncio.run(scenario())

    def test_stale_keyboard_press_cannot_start_but_old_release_still_stops(self):
        import time
        from dataclasses import replace
        from wheel_input import InputState
        async def scenario():
            buttons, speech, queue = service()
            keyboard = 'key:118:1'
            speech.rows['local'] = dict(code=keyboard)
            speech.poll(set(), 'iracing')
            state, native = InputState(), Controller()
            frames = []
            for i, held in enumerate([True,False,True,False]):
                native.shortcuts_down = lambda bindings: {keyboard} if held else set()
                frame = state.sample(native, 'iracing', buttons.input_policy())
                frames.append(replace(frame, sampled_at=time.perf_counter()-5) if i in (0,3) else frame)
            async def read(_):
                if frames:
                    return frames.pop(0)
                self.assertFalse(speech.down['local'])
                buttons.clients.clear()
            with self.assertLogs('radio_buttons', level='WARNING'):
                await buttons.pump(SimpleNamespace(read=read, close=lambda:asyncio.sleep(0)))
            self.assertEqual([queue.get_nowait()['down'] for _ in range(queue.qsize())], [True,False])
        asyncio.run(scenario())

    def test_listener_drops_expired_down_preserves_up_and_keeps_timing_private(self):
        from fastapi import WebSocketDisconnect
        from wheel_input import Timing
        import time
        buttons, speech, _ = service()
        speech.listeners.clear()
        buttons.clients.clear()
        buttons.task = SimpleNamespace(done=lambda:False)
        sent = []
        class Socket:
            async def accept(self): pass
            async def receive(self): await asyncio.Event().wait()
            async def send_json(self, item):
                sent.append(dict(item))
                if item.get('type')=='ready':
                    speech.poll(set(), 'iracing')
                    speech.poll_batch([{KEY},set()], set(), 'iracing', began=time.perf_counter()-2)
                    now = time.perf_counter()
                    speech.poll_batch([{KEY},set()], set(), 'iracing',
                                      waits=[Timing(25, now-.010, now-.015), Timing(5, now, now-.001)])
                elif len(sent)==4:
                    raise WebSocketDisconnect()
        with self.assertLogs('speech_shortcuts', level='INFO') as logs:
            asyncio.run(asyncio.wait_for(speech.listen(Socket(), 'local'), 2))
        self.assertEqual([e['down'] for e in sent[1:]], [False,True,False])
        for e in sent[1:]:
            self.assertEqual(set(e), {'type','down','queue_ms','sent_at'})
        self.assertIn('discarded', logs.output[0])
        self.assertIn('decode_ms=5.0 handoff_ms=', logs.output[1])
        self.assertNotIn(KEY, str(logs.output))

    def test_timed_out_owner_survives_reconnect_until_it_really_exits(self):
        async def scenario():
            buttons, speech, queue = service()
            native = Controller()
            blocked, resume = threading.Event(), threading.Event()
            def wait():
                blocked.set()
                resume.wait(4)
            native.wait_for_input = wait
            native.wake = lambda: None
            with patch('radio_button_input.WindowsButtons', native.open):
                old = buttons.task = asyncio.create_task(buttons.pump())
                thread = None
                try:
                    for _ in range(100):
                        if blocked.is_set():
                            break
                        await asyncio.sleep(.005)
                    self.assertTrue(blocked.is_set())
                    thread = buttons._reader.thread
                    buttons.clients.clear()
                    for _ in range(100):
                        if buttons._joining:
                            break
                        await asyncio.sleep(.005)
                    self.assertTrue(buttons._joining)
                    buttons.clients[queue] = False
                    await asyncio.wait_for(old, 1)
                    await asyncio.wait_for(buttons.task, 1)
                    # Also simulate the start path of a later socket attachment.
                    late = buttons.task = asyncio.create_task(buttons.pump())
                    await asyncio.wait_for(late, 1)
                    self.assertTrue(thread.is_alive())
                    self.assertIs(buttons._stopping, thread)
                    result = await buttons.shutdown()
                    self.assertFalse(result['closed'])
                    self.assertIn('wheel-input', result['shutdown_debt'])
                finally:
                    resume.set()
                    buttons.clients.clear()
                    if thread:
                        thread.join(1)
            self.assertTrue(native.closed.is_set())
            self.assertTrue((await buttons.shutdown())['closed'])
        asyncio.run(scenario())
