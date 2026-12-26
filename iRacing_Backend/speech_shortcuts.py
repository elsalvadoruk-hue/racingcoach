"""Independent microphone shortcuts sharing the existing native input pump."""
import asyncio
import logging
import json
import time

from wheel_input import MAX_PRESS_AGE, Timing

from fastapi import HTTPException, WebSocketDisconnect
from radio_buttons import HID, keyboard


class SpeechShortcuts:
    def __init__(self, buttons):
        self.buttons = buttons
        self.path = buttons.path.with_name('speech-shortcuts.json') if buttons.path else None
        self.loaded = False
        self.rows = {'local': None, 'cloud': None}
        self.revision = 0
        self.error = ''
        self.listeners = {}
        self.down = {'local': False, 'cloud': False}
        self.blocked, self.game = set(), None
        self.primed = False

    def settings(self):
        if not self.loaded:
            self.loaded = True
            if self.path and self.path.is_file():
                try:
                    value = json.loads(self.path.read_text(encoding='utf8'))
                    self.rows = self.validate(value['bindings'])
                    self.revision = int(value['revision'])
                except (OSError, ValueError, TypeError, KeyError):
                    self.error = '음성 단축키 설정을 읽지 못했습니다.'
        if self.error:
            raise HTTPException(409, self.error)
        return {'bindings': self.rows, 'revision': self.revision}

    @staticmethod
    def validate(rows):
        if not isinstance(rows, dict) or set(rows) != {'local', 'cloud'}:
            raise ValueError('로컬·Google 단축키를 확인하세요.')
        codes = []
        for binding in rows.values():
            if binding is None:
                continue
            if not isinstance(binding, dict):
                raise ValueError('단축키를 다시 지정하세요.')
            code, label = binding.get('code'), binding.get('label')
            if not isinstance(code, str) or not (keyboard(code) or HID.fullmatch(code)) or not isinstance(label, str) or not 1 <= len(label) <= 100:
                raise ValueError('지원하는 키나 휠 버튼을 눌러 주세요.')
            codes.append(code)
        if len(set(codes)) != len(codes):
            raise ValueError('로컬과 Google 질문에는 서로 다른 단축키를 지정하세요.')
        return rows

    def check_radio(self, rows, bindings=None):
        values = self.settings()['bindings'] if bindings is None else bindings
        reserved = {keyboard(b['code']) or b['code'] for b in values.values() if b}
        if any(r['enabled'] and r['items'] and any((keyboard(k['code']) or k['code']) in reserved
                                                  for k in r['keys']) for r in rows):
            raise ValueError('무전 버튼과 음성 질문에 같은 단축키를 사용할 수 없습니다.')

    def save(self, body):
        self.settings()
        if not self.path:
            raise ValueError('설정 저장소를 사용할 수 없습니다.')
        if body.get('revision') != self.revision:
            raise ValueError('다른 창에서 설정이 바뀌었습니다. 다시 열어 주세요.')
        rows = self.validate(body.get('bindings'))
        self.check_radio(self.buttons.rows, rows)
        value = {'bindings': rows, 'revision': self.revision+1}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
        temporary.replace(self.path)
        self.release()
        self.game = None
        self.primed = False
        self.rows, self.revision = rows, value['revision']
        self.refresh_input()
        return value

    def shortcuts(self):
        if not self.listeners:
            return []
        return [(value['code'], *binding) for value in self.rows.values() if value
                for binding in [keyboard(value['code'])] if binding]

    def refresh_input(self):
        refresh = getattr(self.buttons, 'refresh_input', None)
        if refresh:
            refresh()

    def reset_overflow(self):
        # Cancel even a queued release whose preceding down may be on the wire.
        for queue, channel in self.listeners.items():
            active = self.down[channel] or not queue.empty()
            while not queue.empty():
                queue.get_nowait()
            if active:
                queue.put_nowait({'type': 'ptt', 'down': False, '_queued_mono': time.monotonic()})
        self.down = {'local': False, 'cloud': False}

    def release(self):
        for channel in self.down:
            if self.down[channel]:
                self.emit(channel, False)
        self.down = {'local': False, 'cloud': False}

    def emit(self, channel, down):
        for q, kind in list(self.listeners.items()):
            if kind == channel:
                # A slow listener must retain the newest state, especially a
                # release. Keep the bounded recent edges in their original order.
                if q.full():
                    q.get_nowait()
                item = {'type': 'ptt', 'down': down, '_queued_mono': time.monotonic()}
                if down:
                    item['_pressed'] = getattr(self, '_began', None)
                    if item['_pressed'] is None:
                        item['_pressed'] = time.perf_counter()
                if getattr(self, '_os_wait', None) is not None:
                    stamp = self._os_wait
                    if isinstance(stamp, Timing):
                        item['_handoff_ms'] = max(0., (time.perf_counter() - stamp.decoded_at) * 1000)
                        if stamp.read_at is not None:
                            item['_decode_ms'] = max(0., (stamp.decoded_at - stamp.read_at) * 1000)
                        stamp = stamp.os_ms
                    item['_os_wait'] = stamp
                q.put_nowait(item)

    def poll_batch(self, states, held, game, capturing=False, *, waits=(), began=None):
        self._began = began
        try:
            self._poll_states(states, held, game, capturing, waits)
        finally:
            self._began = None

    def _poll_states(self, states, held, game, capturing, waits):
        # Initial attachment and game changes still prime from the final held
        # state. Old reports must not start a microphone already held on attach.
        if self.primed and game == self.game:
            for index, state in enumerate(states):
                self._os_wait = waits[index] if not capturing and index < len(waits) else None
                try:
                    self.poll(state, game, capturing)
                finally:
                    self._os_wait = None
        self.poll(held, game, capturing)

    def poll(self, held, game, capturing=False):
        # Game identifies the live context, not the foreground window. None is
        # also usable; prime separately so a held button cannot start on attach.
        if not self.primed or game != self.game:
            self.release()
            self.blocked = set(held)
            self.game = game
            self.primed = True
        if capturing:
            self.blocked.update(held)
        self.blocked.intersection_update(held)
        for channel, binding in self.rows.items():
            pressed = bool(not capturing and binding and binding['code'] in held - self.blocked)
            if pressed != self.down[channel]:
                self.down[channel] = pressed
                self.emit(channel, pressed)

    async def listen(self, socket, channel):
        self.settings()
        await socket.accept()
        if getattr(self.buttons, '_closing', False):
            await socket.close(code=1012)
            return
        q = asyncio.Queue(maxsize=16)
        if not self.listeners:
            self.game = None
            self.primed = False
        self.listeners[q] = channel
        self.buttons.clients[q] = False
        self.refresh_input()
        if self.buttons.task is None or self.buttons.task.done():
            self.buttons.task = asyncio.create_task(self.buttons.pump())
        closed = asyncio.create_task(socket.receive())
        try:
            await socket.send_json({'type':'ready'})
            while True:
                item = asyncio.create_task(q.get())
                try:
                    done, _ = await asyncio.wait((closed,item), return_when=asyncio.FIRST_COMPLETED)
                    if closed in done:
                        break
                    event = item.result()
                    if event.get('type') == 'ptt' or 'error' in event:
                        pressed = event.pop('_pressed', None)
                        if pressed is not None and time.perf_counter() - pressed >= MAX_PRESS_AGE:
                            logging.getLogger(__name__).warning('Stale PTT start discarded before send')
                            continue
                        queued = event.pop('_queued_mono', None)
                        if queued is not None:
                            event['queue_ms'] = round(min(120000., max(0., (time.monotonic() - queued) * 1000)), 3)
                            event['sent_at'] = time.time()
                        os_wait = event.pop('_os_wait', None)
                        handoff = event.pop('_handoff_ms', None)
                        decode = event.pop('_decode_ms', None)
                        await socket.send_json(event)
                        if 'error' in event:
                            break
                        if os_wait is not None and queued is not None:
                            logging.getLogger(__name__).info(
                                'PTT edge=%s os_to_poll_ms=%d queue_ms=%.1f sent_at=%.3f'
                                ' decode_ms=%s handoff_ms=%s',
                                'down' if event['down'] else 'up', os_wait,
                                event['queue_ms'], event['sent_at'],
                                round(decode, 2) if decode is not None else None,
                                round(handoff, 2) if handoff is not None else None)
                finally:
                    item.cancel()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            closed.cancel()
            self.listeners.pop(q,None)
            self.buttons.clients.pop(q,None)
            self.refresh_input()


def register(router, coach, buttons):
    service = SpeechShortcuts(buttons)
    buttons.speech_inputs = service
    coach.live.button_input = buttons
    coach.live.speech_shortcuts_managed = True

    @router.get('/speech-shortcuts')
    async def settings():
        return service.settings()

    @router.post('/speech-shortcuts')
    async def save(body: dict):
        try:
            return service.save(body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    from fastapi import WebSocket
    @router.websocket('/speech-shortcuts/events/{channel}')
    async def events(socket: WebSocket, channel: str):
        if channel not in ('local', 'cloud'):
            await socket.close(code=1008)
            return
        await service.listen(socket, channel)

    return service
