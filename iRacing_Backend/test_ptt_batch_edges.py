"""Native batch PTT edges survive batching without bypassing microphone guards."""
from test_radio_button_budget import InlineReader
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from radio_buttons import ButtonRadio
from speech_shortcuts import SpeechShortcuts
from test_radio_button_budget import NativeQueue


LOCAL = 'hid:' + 'a' * 24 + ':b3'
CLOUD = 'hid:' + 'b' * 24 + ':b2'
LOCAL_GROUP = 'hid:' + 'a' * 24 + ':buttons:0'
CLOUD_GROUP = 'hid:' + 'b' * 24 + ':buttons:0'
KEYBOARD = 'key:118:1'


def local(down):
    return LOCAL_GROUP, {LOCAL} if down else set()


def cloud(down):
    return CLOUD_GROUP, {CLOUD} if down else set()


class PttBatchTests(unittest.TestCase):
    def run_pump(self, frames, *, game='iracing', prime=None, keyboard=False, raw_packet=False):
        with tempfile.TemporaryDirectory() as folder:
            live = SimpleNamespace(game=game)
            buttons = ButtonRadio(SimpleNamespace(live=live, store=SimpleNamespace(path=Path(folder) / 'voice.db')))
            speech = SpeechShortcuts(buttons)
            speech.rows = {'local': {'code': LOCAL, 'label': 'synthetic local'},
                           'cloud': {'code': KEYBOARD if keyboard else CLOUD, 'label': 'synthetic cloud'}}
            buttons.speech_inputs = speech
            queues = {name: asyncio.Queue(maxsize=16) for name in ('local', 'cloud')}
            speech.listeners = {queue: name for name, queue in queues.items()}
            buttons.clients = {queue: False for queue in queues.values()}
            if prime is not None:
                speech.poll(prime, game)
            capture = asyncio.Queue(maxsize=1)
            state = {'index': 0, 'closed': False, 'assigned': []}
            raw = NativeQueue() if raw_packet else None
            if raw is not None:
                raw.native.report = lambda device, payload: [local(bool(payload[0]))]

            class Native:
                def foreground_game(self):
                    frame = frames[state['index']]
                    live.game = frame.get('game', live.game)
                    if frame.get('capture'):
                        buttons.clients[capture] = True
                    else:
                        buttons.clients.pop(capture, None)
                    return frame.get('foreground')

                def changes(self):
                    frame = frames[state['index']]
                    if raw is None:
                        return frame.get('changes', [])
                    raw.messages.extend(frame.get('packets', []))
                    return raw.native.changes()

                def shortcuts_down(self, bindings):
                    state['assigned'].append([code for code, *_ in bindings])
                    return frames[state['index']].get('keys', set())

                def close(self):
                    state['closed'] = True

            async def wait(delay):
                state['index'] += 1
                if state['index'] == len(frames):
                    buttons.clients.clear()

            async def scenario():
                with patch('radio_button_input.WindowsButtons', Native), patch('radio_buttons.asyncio.sleep', wait):
                    await buttons.pump(InlineReader(buttons))

            asyncio.run(scenario())
            received = {name: [queue.get_nowait()['down'] for _ in range(queue.qsize())]
                        for name, queue in queues.items()}
            self.assertTrue(state['closed'])
            self.assertEqual(speech.down, {'local': False, 'cloud': False})
            return received, state

    def test_short_hid_press_release_in_one_native_packet_keeps_both_edges(self):
        for game in ('iracing', 'lmu', None):
            with self.subTest(game=game):
                received, _ = self.run_pump([{'packets': [bytes([1, 0])]}],
                                            game=game, prime=set(), raw_packet=True)
                self.assertEqual(received, {'local': [True, False], 'cloud': []})

    def test_initially_held_button_and_initial_batch_never_start_the_microphone(self):
        received, _ = self.run_pump([
            {'changes': [local(True)]}, {'changes': [local(True)]},
            {'changes': [local(False)]}, {'changes': [local(True), local(False)]},
        ])
        self.assertEqual(received['local'], [True, False])
        received, _ = self.run_pump([{'changes': [local(True), local(False)]}])
        self.assertEqual(received['local'], [])

    def test_actual_game_change_releases_old_ptt_and_blocks_a_held_button(self):
        received, _ = self.run_pump([
            {'changes': [local(True)]},
            {'game': 'lmu', 'changes': [local(True)]},
            {'changes': [local(True)]}, {'changes': [local(False)]},
            {'changes': [local(True), local(False)]},
        ], prime=set())
        self.assertEqual(received['local'], [True, False, True, False])

    def test_binding_capture_blocks_whole_batch_and_held_exit_until_release(self):
        received, _ = self.run_pump([
            {'capture': True, 'changes': [local(True), local(False), local(True)]},
            {'changes': [local(True)]}, {'changes': [local(False)]},
            {'changes': [local(True), local(False)]},
        ], prime=set())
        self.assertEqual(received['local'], [True, False])

    def test_capture_entry_releases_active_ptt_even_without_a_new_hid_report(self):
        received, _ = self.run_pump([
            {'changes': [local(True)]}, {'capture': True},
            {'changes': [local(True)]}, {'changes': [local(False)]},
            {'changes': [local(True), local(False)]},
        ], prime=set())
        self.assertEqual(received['local'], [True, False, True, False])

    def test_independent_local_cloud_edges_survive_an_interleaved_batch(self):
        received, _ = self.run_pump([{'changes': [local(True), cloud(True), local(False), cloud(False)]}],
                                     prime=set())
        self.assertEqual(received, {'local': [True, False], 'cloud': [True, False]})

    def test_duplicate_held_reports_do_not_repeat_and_removal_releases(self):
        received, _ = self.run_pump([
            {'changes': [local(True), local(True), local(True)]},
            {'changes': [local(True)]},
            {'changes': [('removed', 'hid:' + 'a' * 24 + ':')]},
        ], prime=set())
        self.assertEqual(received['local'], [True, False])
        received, _ = self.run_pump([{'changes': [local(True), ('removed', 'hid:' + 'a' * 24 + ':')]}],
                                     prime=set())
        self.assertEqual(received['local'], [True, False])

    def test_keyboard_sampling_and_non_game_focus_remain_independent(self):
        received, state = self.run_pump([
            {'foreground': None, 'changes': [local(True), local(False)], 'keys': {KEYBOARD}},
            {'foreground': 'lmu', 'keys': set()},
        ], prime=set(), keyboard=True)
        self.assertEqual(received, {'local': [True, False], 'cloud': [True, False]})
        self.assertTrue(all(KEYBOARD in assigned for assigned in state['assigned']))

    def test_native_shutdown_releases_a_started_long_hold(self):
        received, _ = self.run_pump([{'changes': [local(True)]}], prime=set())
        self.assertEqual(received['local'], [True, False])

    def test_saturated_listener_queue_keeps_the_latest_release(self):
        speech = SpeechShortcuts(SimpleNamespace(path=None))
        queue = asyncio.Queue(maxsize=16)
        speech.listeners[queue] = 'local'
        # An already-active receiver can have a queued release followed by
        # further complete presses; its last queued edge is then another down.
        for index in range(16):
            queue.put_nowait({'type': 'ptt', 'down': bool(index % 2)})
        speech.emit('local', False)
        received = [queue.get_nowait()['down'] for _ in range(queue.qsize())]
        self.assertFalse(received[-1], 'Dropping a full-queue release can leave capture stuck down')
        self.assertLessEqual(len(received), 16)

    def test_rapid_batch_overflow_remains_bounded_and_finishes_released(self):
        received, _ = self.run_pump([{'changes': [local(down) for _ in range(20) for down in (True, False)]}],
                                     prime=set())
        self.assertEqual(received['local'], [True, False] * 8)

    def test_listener_disconnect_removes_only_its_client_and_keeps_the_other_channel(self):
        async def scenario():
            buttons = SimpleNamespace(path=None, clients={}, task=SimpleNamespace(done=lambda: False))
            speech = SpeechShortcuts(buttons)
            speech.rows = {'local': {'code': LOCAL, 'label': 'synthetic local'},
                           'cloud': {'code': CLOUD, 'label': 'synthetic cloud'}}
            cloud_queue = asyncio.Queue(maxsize=16)
            speech.listeners[cloud_queue] = 'cloud'
            buttons.clients[cloud_queue] = False
            closed = asyncio.Event()
            sent = []

            class Socket:
                async def accept(self):
                    pass
                async def send_json(self, event):
                    sent.append(event)
                async def receive(self):
                    await closed.wait()
                    return {'type': 'websocket.disconnect'}

            task = asyncio.create_task(speech.listen(Socket(), 'local'))
            try:
                for _ in range(10):
                    if sent:
                        break
                    await asyncio.sleep(0)
                self.assertTrue(sent)
                speech.poll(set(), 'iracing')
                speech.poll({LOCAL, CLOUD}, 'iracing')
                for _ in range(10):
                    if any(event.get('down') is True for event in sent):
                        break
                    await asyncio.sleep(0)
                self.assertTrue(any(event.get('down') is True for event in sent))
                closed.set()
                await asyncio.wait_for(task, 1.)
                self.assertEqual(speech.listeners, {cloud_queue: 'cloud'})
                self.assertEqual(buttons.clients, {cloud_queue: False})
                speech.poll(set(), 'iracing')
                self.assertEqual([cloud_queue.get_nowait()['down'] for _ in range(cloud_queue.qsize())],
                                 [True, False])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        asyncio.run(scenario())


if __name__ == '__main__':
    unittest.main()
