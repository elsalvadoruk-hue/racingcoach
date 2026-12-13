"""High-rate synthetic HID reports. No native window, device or audio I/O."""
from test_radio_button_budget import InlineReader
import asyncio
import ctypes as c
from ctypes import wintypes as w
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from radio_button_input import Header, WindowsButtons
from radio_buttons import ButtonRadio
from speech_shortcuts import SpeechShortcuts


DEVICE = 'a'*24
KEY = 'hid:' + DEVICE + ':b1'


class InputSource:
    """One mapped wheel plus three unrelated 1 kHz devices on the same queue."""
    def __init__(self):
        self.at = 0.
        self.index = self.decoded = self.dispatched = self.queries = self.calls = 0
        self.native = WindowsButtons.__new__(WindowsButtons)
        n = self.native
        n.window = None
        n.devices = {i:(i, chr(97+i)*24, 1, None) for i in range(4)}
        n.peek, n.raw, n.dispatch = self.peek, self.raw, self.dispatch
        n.get_usages = self.usages
        n.foreground_game = lambda:'iracing'
        n.shortcuts_down = lambda _:set()
        n.close = lambda:None
        n.tick_count = lambda: int(self.at*1000)&0xffffffff

    def peek(self, message, *_):
        if self.index/4000 > min(4., self.at):
            return 0
        self.i = self.index
        self.index += 1
        message._obj.message = 0xff
        message._obj.time = self.i//4
        message._obj.lParam = self.index
        return 1

    def raw(self, handle, command, data, size, header_size):
        self.calls += 1
        payload = bytes([1, int(12000 <= self.i < 12800), self.i%251])
        header = Header(kind=2, size=header_size+8+len(payload), device=self.i%4 or 4, param=0)
        packet = bytes(header)+bytes((w.DWORD*2)(len(payload),1))+payload
        if data is not None:
            if size._obj.value < len(packet):
                size._obj.value = len(packet)
                return 0xffffffff
            c.memmove(data, packet, len(packet))
        else:
            self.queries += 1
        size._obj.value = len(packet)
        return len(packet) if data is not None else 0

    def dispatch(self, *_):
        self.dispatched += 1
        self.at += .00003

    def usages(self, _, page, link, usages, count, descriptor, payload, length):
        self.decoded += 1
        self.at += .00025
        count._obj.value = payload[1]
        if payload[1]:
            usages[0] = 1
        return 0


def simulate():
    source = InputSource()
    source.native.devices[4] = source.native.devices.pop(0)
    radio = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game='iracing')))
    speech = radio.speech_inputs = SpeechShortcuts(radio)
    speech.rows['local'] = {'code':KEY, 'label':'synthetic'}
    events = asyncio.Queue(maxsize=16)
    speech.listeners[events] = 'local'
    radio.clients[events] = False
    sent = []
    async def wait(delay):
        while not events.empty():
            sent.append((events.get_nowait()['down'], source.at))
        source.at += delay
        if source.at >= 6 or source.dispatched >= 16001:
            radio.clients.clear()
    with patch('radio_button_input.WindowsButtons', lambda:source.native), \
            patch('radio_button_input.time', SimpleNamespace(monotonic=lambda: source.at)), \
            patch('radio_buttons.asyncio.sleep', wait):
        asyncio.run(radio.pump(InlineReader(radio)))
    return dict(edges=sent, reports=source.dispatched, decoded=source.decoded,
                queries=source.queries, calls=source.calls)


class WheelOverloadTests(unittest.TestCase):
    def test_high_rate_axes_do_not_block_the_assigned_wheel(self):
        result = simulate()
        self.assertEqual(result['reports'], 16001)
        self.assertEqual([down for down, at in result['edges']], [True,False])
        for (_,at), expected in zip(result['edges'], (3.,3.2)):
            self.assertLess(at-expected,.1, result)
        self.assertEqual(result['decoded'],4001)
        self.assertLessEqual(result['queries'],1)

    def test_all_games_channels_capture_and_held_release(self):
        radio = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game=None)))
        speech = SpeechShortcuts(radio)
        local, cloud, ir, lmu, held = (x*24 for x in 'abcde')
        speech.rows = {'local':{'code':KEY}, 'cloud':{'code':f'hid:{cloud}:h1'}}
        radio.rows = [dict(scope=game, enabled=True, items=['last'], keys=[dict(code=code)])
                      for game, code in [('iracing', f'hid:{ir}:b2'), ('lmu', f'hid:{lmu}:b3')]]
        radio.reindex()
        previous = {'foo':{f'hid:{held}:h1'}}
        self.assertEqual(radio._hid_interest(speech, previous, True), (None, None))
        self.assertEqual(radio._hid_interest(speech, previous, False),
                         ({local, cloud, ir, lmu, held}, {cloud, held}))
        speech.rows['local'] = None
        self.assertEqual(radio._hid_interest(speech, {}, False), ({cloud, ir, lmu}, {cloud}))

    def test_capture_sees_unbound_device_and_direction_then_release(self):
        src = InputSource()
        n = src.native
        n.devices[4] = (4, DEVICE, 1, (0,7))
        def hat(*args):
            args[4]._obj.value = 2
            return 0
        n.get_hat = hat
        n.watched, n.hats = set(), set()
        self.assertEqual(n.report(4,bytes([1,1])), [])
        n.watched = None
        states = n.report(4,bytes([1,1]))
        self.assertEqual([v for _,v in states], [{KEY},{'hid:'+DEVICE+':h2'}])
        n.watched = {DEVICE}
        self.assertEqual(n.report(4,bytes([1,0])), [(states[0][0],set())])
        n.hats.add(DEVICE)
        self.assertEqual(n.report(4,bytes([2,1]))[1], states[1])

    def test_oversized_then_small_packet_owns_its_bytes_and_rejects_invalid_data(self):
        n = InputSource().native
        packet = b''
        def raw(handle, command, data, size, header):
            if data is None:
                size._obj.value = len(packet)
                return 0
            if size._obj.value < len(packet):
                return 0xffffffff
            c.memmove(data, packet, len(packet))
            return len(packet)
        n.raw = raw
        def make(payload, count):
            header = Header(kind=2, size=c.sizeof(Header)+8+len(payload), device=1, param=0)
            return bytes(header)+bytes((w.DWORD*2)(1,count))+payload
        packet = make(b'z'*5000,5000)
        pending = n._packet(1)
        self.assertEqual(pending,(1,b'z'*5000,1,0))
        scratch = n._buffer
        packet = make(b'b',1)
        self.assertEqual(n._packet(1),(1,b'b',1,0))
        self.assertIs(n._buffer,scratch)
        self.assertEqual(pending[1],b'z'*5000)
        for packet in (make(b'a',3), make(b'a',0), b'bad', make(b'a',1)[:-1]):
            self.assertIsNone(n._packet(1))

    def test_os_timestamp_wrap_and_delayed_packet_resume(self):
        from test_radio_button_budget import NativeQueue
        supply = NativeQueue([bytes([0,1,0,1]),bytes([0])])
        supply.report_cost = .003
        n = supply.native
        n.tick_count = lambda: 12
        self.assertEqual(n.message_age(0xfffffff8),20)
        self.assertIsNone(n.message_age(None))
        self.assertIsNone(n.message_age(99))
        def peek(message,*args):
            found = supply.peek(message,*args)
            message._obj.time = 5 if supply.peek_calls==1 else 8
            return found
        n.peek = peek
        stamps = []
        with patch('radio_button_input.time', SimpleNamespace(monotonic=lambda:supply.elapsed)):
            for _ in range(5):
                n.changes()
                stamps.extend(n.change_times)
        self.assertEqual(stamps,[5,5,5,5,8])
        self.assertEqual(supply.reported,[0,1,0,1,0])

    def test_native_wait_is_private_per_edge_and_not_reused_for_keyboard(self):
        from fastapi import WebSocketDisconnect
        service = SpeechShortcuts(SimpleNamespace(path=None, clients={}, task=SimpleNamespace(done=lambda:False)))
        service.rows = {'local':{'code':KEY},'cloud':None}
        sent = []
        class Socket:
            async def accept(self): pass
            async def receive(self): await asyncio.Event().wait()
            async def send_json(self, event):
                sent.append(event)
                if event['type']=='ready':
                    service.poll(set(),'iracing')
                    service.poll_batch([{KEY},set()],set(),'iracing',waits=[345,287])
                    service.poll({KEY},'iracing')
                elif len(sent)==4:
                    raise WebSocketDisconnect()
        with self.assertLogs('speech_shortcuts',level='INFO') as logs:
            asyncio.run(service.listen(Socket(),'local'))
        self.assertEqual(len(logs.output),2)
        self.assertIn('down os_to_poll_ms=345',logs.output[0])
        self.assertIn('up os_to_poll_ms=287',logs.output[1])
        self.assertNotIn(DEVICE,str(logs.output)+str(sent))
        self.assertNotIn('_os_wait',str(sent))

    def test_enabling_a_held_saved_button_or_hat_requires_a_new_press(self):
        from radio_buttons import validate
        for kind in ('b1', 'h2'):
            with self.subTest(kind=kind):
                code = 'hid:' + DEVICE + ':' + kind
                radio = ButtonRadio(SimpleNamespace(live=SimpleNamespace(game='iracing')))
                radio.rows = validate([dict(id='one', name='one', scope='both', enabled=False,
                                            items=['last'], keys=[dict(code=code, label='wheel')])])
                radio.reindex()
                radio.clients[asyncio.Queue()] = False
                n = InputSource().native
                n.devices[4] = (4, DEVICE, 1, (0,7))
                states = iter([False, True, True, False, True])
                sent = []
                frame = 0
                radio.emit = lambda row, game: sent.append(frame)
                def hat(*args):
                    args[4]._obj.value = 2 if args[-2][1] else 8
                    return 0
                n.get_hat = hat
                n.changes = lambda: n.report(4, bytes([1, int(next(states))]))
                async def step(delay):
                    nonlocal frame
                    frame += 1
                    if frame == 2:
                        radio.rows[0]['enabled'] = True
                        radio.reindex()
                    if frame == 5:
                        radio.clients.clear()
                with patch('radio_button_input.WindowsButtons', lambda:n), patch('radio_buttons.asyncio.sleep', step):
                    asyncio.run(radio.pump(InlineReader(radio)))
                self.assertEqual(sent, [4])

    def test_capture_policy_release_has_no_unrelated_packet_time(self):
        service = SpeechShortcuts(SimpleNamespace(path=None))
        service.rows['local'] = {'code': KEY}
        q = asyncio.Queue()
        service.listeners[q] = 'local'
        service.poll(set(), 'iracing')
        service.poll({KEY}, 'iracing')
        self.assertTrue(q.get_nowait()['down'])
        service.poll_batch([{KEY, 'hid:' + DEVICE + ':b2'}], {KEY}, 'iracing', True, waits=[500])
        release = q.get_nowait()
        self.assertFalse(release['down'])
        self.assertNotIn('_os_wait', release)
