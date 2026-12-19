"""Compare reader gaps with two independent scheduling witnesses on Windows.

Only QPC timestamps cross the process boundary. The reader never waits on
either witness. No timer resolution, thread priority or affinity changes.
"""
import math
import mmap
import os
import struct
import subprocess
import sys
import threading
import time
from collections import deque

PERIOD_MS = 25
COUNT = 256
# Mirrored timestamps detect a torn slot. Byte zero is the lifetime flag.
SLOT = struct.Struct('=dd')
SIZE = 8 + COUNT * SLOT.size


def cpu_sample(anchor=None):
    try:
        start = time.perf_counter() if anchor is None else anchor
        sample = time.process_time(), time.thread_time()
        if 0 <= time.perf_counter() - start <= .005:
            return sample
    except Exception:
        pass
    return None


def cpu_delta(before, after):
    if before is None or after is None:
        return None
    values = [round((b-a)*1000, 3) for a, b in zip(before, after)]
    return values if all(math.isfinite(v) and v >= 0 for v in values) else None


def compare_pulses(start, end, backend, reference):
    """Longest silence clipped to the event. A trailing stall needs confirmation."""
    result = {'pattern': 'unknown'}
    if not 0 < end-start or not math.isfinite(end-start):
        return result
    inside = []
    for key, stamps in (('backend_ms', backend), ('reference_ms', reference)):
        if (not stamps or stamps[0] > start or not all(map(math.isfinite, stamps))
                or any(b <= a for a, b in zip(stamps, stamps[1:]))):
            return result
        points = [start, *(v for v in stamps if start < v < end), end]
        result[key] = round(max(b-a for a, b in zip(points, points[1:]))*1000, 3)
        if stamps[-1] < end - .060:
            # A stopped helper must never be interpreted as an OS stall.
            return result
        inside.extend(points)
    inside.sort()
    joint = max(b-a for a, b in zip(inside, inside[1:]))
    result['joint_ms'] = round(joint*1000, 3)
    a, b = result['backend_ms'], result['reference_ms']
    # Keep a grey area for timer jitter and partial overlaps. Patterns only
    # describe missing pulses; even correlated delays cannot prove causality.
    if result['joint_ms'] >= 100:
        pattern = 'both_also'
    elif max(a, b) <= 60:
        pattern = 'reader_only'
    elif a >= 100 and b <= 60:
        pattern = 'backend_also'
    elif b >= 100 and a <= 60:
        pattern = 'reference_also'
    else:
        pattern = 'mixed'
    result['pattern'] = pattern
    return result


def _heartbeat(parent_pid, name):
    import _winapi
    parent = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, parent_pid)
    try:
        with mmap.mmap(-1, SIZE, tagname=name) as page:
            n = 0
            while page[0] == 1:
                now = time.perf_counter()
                SLOT.pack_into(page, 8 + n*SLOT.size, now, now)
                n = (n+1) % COUNT
                if _winapi.WaitForSingleObject(parent, PERIOD_MS) != _winapi.WAIT_TIMEOUT:
                    break
    finally:
        _winapi.CloseHandle(parent)


class DelayProbe:
    def __init__(self):
        self.done = threading.Event()
        self.beats = deque(maxlen=COUNT)
        self.page = self.worker = self.thread = None

    def __enter__(self):
        if os.name == 'nt' and sys.version_info >= (3, 10) and not getattr(sys, 'frozen', False):
            try:
                self.thread = threading.Thread(target=self._run, name='live-delay-probe', daemon=True)
                self.thread.start()
            except Exception:
                self.thread = None
        return self

    def __exit__(self, *_):
        self.done.set()
        if self.thread:
            self.thread.join(timeout=1.)

    def _run(self):
        try:
            name = 'Local\\rc-delay-' + os.urandom(16).hex()
            with mmap.mmap(-1, SIZE, tagname=name) as page:
                page[0] = 1
                env = {k: v for k, v in os.environ.items()
                       if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')}
                self.worker = subprocess.Popen(
                    [sys.executable, '-I', '-S', '-B', os.path.abspath(__file__),
                     str(os.getpid()), name], env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    self.page = page
                    while not self.done.is_set() and self.worker.poll() is None:
                        self.beats.append(time.perf_counter())
                        self.done.wait(PERIOD_MS/1000)
                finally:
                    self.page = None
                    page[0] = 0
                    try:
                        self.worker.wait(timeout=.35)
                    except subprocess.TimeoutExpired:
                        self.worker.kill()
                        self.worker.wait(timeout=.35)
        except Exception:
            # A missing interpreter, denied mapping or failed child is optional.
            self.page = None

    def _reference(self):
        page = self.page
        if page is None:
            return []
        try:
            raw = page[8:]
            pulses = []
            for a, b in SLOT.iter_unpack(raw):
                if a != b or not math.isfinite(a) or a < 0:
                    return []
                if a:
                    pulses.append(a)
            return sorted(pulses)
        except (ValueError, OSError):
            return []

    def status(self):
        if not self.thread or not self.thread.is_alive():
            return 'unavailable'
        stamps = self._reference()
        if not stamps or not self.beats:
            return 'starting' if len(self.beats) < 40 else 'unavailable'
        return 'ready' if time.perf_counter()-min(stamps[-1], self.beats[-1]) < .150 else 'stale'

    def measure(self, start, end):
        return compare_pulses(start, end, tuple(self.beats), self._reference())


if __name__ == '__main__':
    _heartbeat(int(sys.argv[1]), sys.argv[2])
