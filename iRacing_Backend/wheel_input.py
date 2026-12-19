"""Single-owner Windows input reader. Only immutable snapshots cross threads."""
import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
import logging
import threading
import time


# A late microphone start cannot recover speech from a missed press. Never
# expire an active recording's release. This also bounds queued radio starts.
MAX_PRESS_AGE = 1.0


@dataclass(frozen=True)
class Timing:
    os_ms: int
    decoded_at: float
    read_at: float | None


@dataclass(frozen=True)
class Policy:
    generation: tuple
    devices: frozenset | None
    hats: frozenset | None
    iracing: tuple
    lmu: tuple
    speech: tuple


@dataclass(frozen=True)
class Batch:
    policy: Policy
    foreground: str | None
    before: frozenset
    keys: frozenset
    held: frozenset
    edges: tuple
    states: tuple
    waits: tuple
    reset: bool = False
    sampled_at: float = field(default_factory=time.perf_counter)
    messages: int = 0
    reports: int = 0
    backlogged: bool = False

    def oldest(self):
        start = self.sampled_at
        for stamp in self.waits:
            if stamp is not None:
                start = min(start, stamp.decoded_at - stamp.os_ms / 1000)
        return start

    def delay_ms(self, now):
        """Estimate stages for the same oldest edge. -1 means no timestamp."""
        oldest = min((s for s in self.waits if s is not None),
                     key=lambda s: s.decoded_at - s.os_ms / 1000, default=None)
        if oldest is None or self.sampled_at < oldest.decoded_at - oldest.os_ms / 1000:
            return -1., -1., (now - self.sampled_at) * 1000
        handoff = (now - oldest.decoded_at) * 1000
        if oldest.read_at is None:
            return -1., -1., handoff
        decode = max(0., (oldest.decoded_at - oldest.read_at) * 1000)
        # MSG.time has coarser resolution than perf_counter.
        return max(0., oldest.os_ms - decode), decode, handoff


class InputState:
    """Fold each HID report separately. Identical axis repeats need no wakeup."""
    def __init__(self):
        self.previous = {}
        self.keys = self.held = frozenset()
        self.game = self.policy = None

    def sample(self, native, game, policy):
        native.watched, native.hats = policy.devices, policy.hats
        if native.watched is not None:
            for code in self.held:
                if code.startswith('hid:'):
                    _, device, kind = code.split(':')
                    native.watched = native.watched | {device}
                    if kind.startswith('h'):
                        native.hats = native.hats | {device}
        changes = native.changes()
        stamps = getattr(native, 'change_times', ())
        previous = self.previous
        before = self.keys | self.held
        edges, states, waits = [], [], []
        for index, (group, values) in enumerate(changes):
            if group == 'removed':
                removed = [key for key in previous if key.startswith(values)]
                if not removed:
                    continue
                for key in removed:
                    del previous[key]
            else:
                old = previous.get(group, frozenset())
                if old == values:
                    continue
                edges.extend(sorted(values - old))
                if values:
                    previous[group] = frozenset(values)
                else:
                    previous.pop(group, None)
            self.held = frozenset().union(*previous.values())
            states.append(self.keys | self.held)
            stamp = stamps[index] if index < len(stamps) else None
            age = native.message_age(stamp) if stamp is not None else None
            read_times = getattr(native, 'read_times', ())
            read_at = read_times[index] if index < len(read_times) else None
            waits.append(Timing(age, time.perf_counter(), read_at) if age is not None else None)
        radio = policy.iracing if game == 'iracing' else policy.lmu if game == 'lmu' else ()
        keys = frozenset(native.shortcuts_down(radio + policy.speech))
        if not states and keys == self.keys and game == self.game and policy == self.policy:
            return None
        self.keys, self.game, self.policy = keys, game, policy
        return Batch(policy, game, before, keys, self.held | keys, tuple(edges),
                     tuple(states), tuple(waits), messages=getattr(native, 'slice_messages', 0),
                     reports=getattr(native, 'slice_reports', 0), backlogged=getattr(native, 'backlogged', False))


class InputThread:
    """Coalesce notifications, never wait on ASGI to drain the Windows queue."""
    capacity = 128
    _owner = threading.Lock()
    _debt = None

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.pending = deque()
        self.thread = self.policy = self.failure = self.wake = None
        self.burst = 0

    def _offer(self, batch):
        with self.lock:
            notify = not self.pending
            if len(self.pending) >= self.capacity:
                # On exceptional overload do not replay stale button commands.
                # Reconcile to the most recent held state, blocking it until up.
                self.pending.clear()
                batch = replace(batch, reset=True, states=(), waits=(), edges=())
            self.pending.append(batch)
        if notify:
            self.loop.call_soon_threadsafe(self.ready.set)

    def _run(self):
        try:
            from radio_button_input import WindowsButtons
            if not self._owner.acquire(blocking=False):
                raise OSError('이전 입력 처리가 아직 종료되지 않았습니다.')
            try:
                try:
                    native = WindowsButtons()
                except OSError as exc:
                    # Partial construction may also leave a registered window.
                    InputThread._debt = getattr(exc, 'unclosed_input', None)
                    raise
                try:
                    with self.lock:
                        self.wake = getattr(native, 'wake', None)
                    state = InputState()
                    while not self.stop.is_set():
                        with self.lock:
                            policy = self.policy
                        batch = state.sample(native, native.foreground_game(), policy)
                        if batch is not None:
                            self._offer(batch)
                        if not getattr(native, 'backlogged', False):
                            if hasattr(native, 'wait_for_input'):
                                native.wait_for_input()
                            else:
                                self.stop.wait(.016)
                finally:
                    with self.lock:
                        self.wake = None
                    try:
                        native.close()
                    except Exception:
                        # Fence the process until restart. Destruction cannot be
                        # retried safely on a different thread.
                        InputThread._debt = native
                        logging.getLogger(__name__).error('Wheel input cleanup failed')
                        raise
            finally:
                if InputThread._debt is None:
                    self._owner.release()
        except Exception as exc:
            if not self.stop.is_set():
                with self.lock:
                    self.failure = type(exc).__name__
                if not self.loop.is_closed():
                    self.loop.call_soon_threadsafe(self.ready.set)

    def configure(self, policy):
        with self.lock:
            if policy != self.policy:
                self.policy = policy
                if self.wake:
                    self.wake()

    async def read(self, policy):
        self.configure(policy)
        if self.burst >= 8:
            await asyncio.sleep(0)
            self.burst = 0
        if self.thread is None:
            thread = threading.Thread(target=self._run, name='wheel-input', daemon=True)
            thread.start()
            self.thread = thread
        # A single wakeup covers all queued transitions. Refresh settings and
        # listener lifetime periodically even if there are no controller edges.
        self.ready.clear()
        with self.lock:
            if self.failure:
                raise OSError(self.failure)
            if self.pending:
                self.burst += 1
                return self.pending.popleft()
            self.burst = 0
        try:
            await asyncio.wait_for(self.ready.wait(), .025)
        except asyncio.TimeoutError:
            pass
        return None

    async def close(self):
        self.stop.set()
        with self.lock:
            if self.wake:
                self.wake()
        if self.thread:
            await asyncio.to_thread(self.thread.join, .25)
            if self.thread.is_alive():
                logging.getLogger(__name__).warning('Wheel input owner still stopping')
