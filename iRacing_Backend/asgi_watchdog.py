"""Bounded loop-stall evidence, captured by a thread that does not need ASGI.

This is diagnostic only. It never enters live/SDK locks, restarts a service,
changes collection, or retains locals, source text, credentials or audio.
"""
import asyncio
import contextlib
import json
import logging
from pathlib import Path
import sys
import threading
import time

logger = logging.getLogger(__name__)


class AsgiWatchdog:
    def __init__(self, context, *, emit=None, threshold=1., interval=.1):
        self.context = context
        self.emit = emit or self._log
        self.threshold, self.interval = threshold, interval
        self.stop = threading.Event()
        self.thread = self.task = None
        self.owner = None
        self.pulse = time.monotonic()
        self._episode = None
        self._window = time.monotonic()
        self._emitted = 0

    @staticmethod
    def _log(event):
        logger.warning('Realtime server diagnostic %s', json.dumps(event, ensure_ascii=True))

    async def start(self):
        if self.stop.is_set():
            raise RuntimeError('Watchdog is closed')
        if self.task is not None:
            return
        self.owner = threading.get_ident()
        self.pulse = time.monotonic()
        self.task = asyncio.create_task(self._heartbeat(), name='asgi-heartbeat')
        self.thread = threading.Thread(target=self._watch, name='asgi-watchdog', daemon=True)
        self.thread.start()

    async def _heartbeat(self):
        while not self.stop.is_set():
            self.pulse = time.monotonic()
            await asyncio.sleep(self.interval)

    def _report(self, kind, now, since):
        if now - self._window >= 3600.:
            self._window, self._emitted = now, 0
        if self._emitted >= 8:
            return
        self._emitted += 1
        event = dict(kind=kind, scope='LATEST_AT_WATCHDOG', at=time.time(),
                     delay_ms=round(min(604800., max(0., now-since))*1000., 3))
        try:
            context = self.context()
            run = context.get('run_id')
            if isinstance(run, str) and 0 < len(run) <= 100:
                event['run_id'] = run
            if context.get('game') in ('iracing', 'lmu'):
                event['game'] = context['game']
        except Exception:
            pass
        if kind == 'asgi_stalled':
            frame = sys._current_frames().get(self.owner)
            stack = []
            try:
                while frame is not None and len(stack) < 16:
                    stack.append(dict(file=Path(frame.f_code.co_filename).name[:96],
                                      line=frame.f_lineno, function=frame.f_code.co_name[:96]))
                    frame = frame.f_back
            finally:
                del frame
            event['stack'] = stack[::-1]
        try:
            self.emit(event)
        except Exception:
            # An unavailable logger must never stop runtime recovery or the SDK.
            pass

    def _watch(self):
        while not self.stop.wait(self.interval):
            now, pulse = time.monotonic(), self.pulse
            if now-pulse >= self.threshold:
                if self._episode is None:
                    self._episode = pulse
                    self._report('asgi_stalled', now, pulse)
            elif self._episode is not None:
                since, self._episode = self._episode, None
                self._report('asgi_recovered', now, since)

    async def close(self):
        self.stop.set()
        errors = []
        try:
            if self.task is not None:
                self.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.task
        except BaseException as error:
            errors.append(error)
        try:
            if self.thread is not None and self.thread.ident is not None:
                await asyncio.to_thread(self.thread.join, 1.)
        except BaseException as error:
            errors.append(error)
        debt = ['asgi_watchdog'] if self.thread is not None and self.thread.is_alive() else []
        self.shutdown_debt = debt
        if errors:
            raise BaseExceptionGroup('Watchdog cleanup failed', errors)
        return {'closed': not debt, 'shutdown_debt': debt}
