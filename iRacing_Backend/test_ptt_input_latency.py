"""A native queue must catch up without delaying PTT or monopolizing ASGI."""
from test_radio_button_budget import InlineReader
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from radio_buttons import ButtonRadio
from speech_shortcuts import SpeechShortcuts
from test_radio_button_budget import NativeQueue

CODE = 'hid:'+'a'*24+':b3'
PRESS_AT, RELEASE_AT, STOP_AT = 12., 12.5, 28.


class TimedNativeQueue(NativeQueue):
    """Explicit synthetic 2kHz source and 0.2ms/report processing cost."""
    def __init__(self):
        super().__init__()
        # Match the descriptor used by the native device filter to CODE.
        self.native.devices[1] = (None, CODE.split(':')[1], 1, None)
        self.now = 0.
        self.next_report = 0
        self.native.foreground_game = lambda: 'iracing'
        self.native.shortcuts_down = lambda _: set()
        self.native.close = lambda: None

    def peek(self, pointer, *args):
        if self.next_report/2000. > self.now:
            return 0
        at = self.next_report/2000.
        self.messages.append(bytes([int(PRESS_AT <= at < RELEASE_AT)]))
        self.next_report += 1
        return super().peek(pointer, *args)

    def report(self, device, payload):
        self.now += .0002
        return [('buttons', {CODE} if payload[0] else set())]


class PttInputLatencyTests(unittest.TestCase):
    def test_busy_native_queue_does_not_add_seconds_before_ptt(self):
        async def scenario(game):
            source = TimedNativeQueue()
            service = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game=game)))
            speech = SpeechShortcuts(service)
            speech.rows = {'local': {'code':CODE, 'label':'synthetic'}, 'cloud':None}
            service.speech_inputs = speech
            events = asyncio.Queue(maxsize=16)
            speech.listeners[events] = 'local'
            service.clients[events] = False
            sent = []
            real_emit = speech.emit
            def emit(channel, down):
                sent.append((down, source.now))
                real_emit(channel, down)
            speech.emit = emit
            async def wait(delay):
                source.now += delay
                if source.now >= STOP_AT:
                    service.clients.clear()
            with patch('radio_button_input.WindowsButtons', lambda:source.native), \
                 patch('radio_button_input.time', SimpleNamespace(monotonic=lambda:source.now)), \
                 patch('radio_buttons.asyncio.sleep', wait):
                await service.pump(InlineReader(service))
            self.assertEqual([down for down,_ in sent], [True,False])
            self.assertLess(sent[0][1]-PRESS_AT, .1, 'PTT waited behind synthetic axis reports')
            self.assertLess(sent[1][1]-RELEASE_AT, .1, 'PTT release waited behind synthetic axis reports')
        for game in ('iracing','lmu'):
            with self.subTest(game=game):
                asyncio.run(scenario(game))

    def test_idle_native_queue_retains_the_normal_sleep(self):
        async def scenario():
            source = NativeQueue()
            service = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game='iracing')))
            service.clients[asyncio.Queue()] = False
            native = source.native
            native.foreground_game = lambda:None
            native.shortcuts_down = lambda _:set()
            native.close = lambda:None
            sleeps = []
            async def wait(delay):
                sleeps.append(delay)
                service.clients.clear()
            with patch('radio_button_input.WindowsButtons', lambda:native), \
                 patch('radio_buttons.asyncio.sleep', wait):
                await service.pump(InlineReader(service))
            self.assertEqual(sleeps, [.016])
        asyncio.run(scenario())


if __name__ == '__main__':
    unittest.main()
