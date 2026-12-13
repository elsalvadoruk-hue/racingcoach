"""Owned, metadata-only census of the prepared-default scope.

Construction/status are inert. Runtime must call start() once and close() before
closing stores. COMPLETE is leased sampled presence, never a decode certificate.
Every yielded plan/metadata/aggregate operation shares the cooperative budget;
an individual OS stat is uncancellable and may exceed that soft budget.
"""
from dataclasses import dataclass
from array import array
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
import time


SCHEMA = 'prepared-default-v1'
ROLES = ('coach', 'race', 'strategy', 'spotter')


def selection_key(cache):
    from race_engineer import role_voice
    return (SCHEMA, str(cache.directory), tuple((role, role_voice(role)) for role in ROLES))


@dataclass(frozen=True, slots=True)
class Dependency:
    filename: str
    kind: str = 'file'
    minimum: int = 0

    def __post_init__(self):
        object.__setattr__(self, 'filename', str(self.filename))

    @property
    def path(self):
        return Path(self.filename)


class DescriptorPlan:
    """Immutable-after-build flat ALL/ANY plan; expand only on explicit inspection.

    Flat integer buffers avoid hundreds of thousands of retained Python object
    graphs and their long cyclic-GC pauses on the live interpreter.
    """
    def __init__(self, items, item_groups, group_paths, paths, dependencies):
        self._items, self._item_groups = items, item_groups
        self._group_paths, self._paths, self._dependencies = group_paths, paths, dependencies

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        for index in range(len(self)):
            yield self[index]

    def __getitem__(self, index):
        start, end = self._item_groups[index:index+2]
        return self._items[index], tuple(tuple(self._dependencies[self._paths[p]]
            for p in range(self._group_paths[g], self._group_paths[g+1])) for g in range(start, end))


def _strategy_sentences():
    # Stream the exact finite catalog without its list/dictionary materialization.
    import race_strategy_clips as s
    for pair in s.REENTRY_WORDS.values():
        yield 'spotter', pair
    for rank in range(1, 129):
        for side in s.PIT_WORDS:
            yield 'strategy', s.pit_cycle_words(side, rank)
        if rank >= 2:
            yield 'spotter', s.rival_words(rank)
    for pair in s.PIT_WORDS.values():
        yield 'strategy', pair
    for met in (False, True):
        for closing in (False, True):
            yield 'strategy', s.feedback_words(met, closing)
    for target in range(1, 3001):
        yield 'strategy', s.defence_words(target, None)
    for gap in range(1, 321):
        yield 'strategy', s.defence_words(None, gap)


def default_items():
    import radio_phrases
    from radio_audio import fixed_catalog_entries
    from public_audio_recovery import replacement
    from slip_audio import is_fixed
    from local_question_audio import UNAVAILABLE
    import itertools
    seen = set()
    for _, role, text in itertools.chain(radio_phrases.catalog_entries(radio_phrases.PHRASES), fixed_catalog_entries()):
        if not is_fixed(role, text) and (role, text) != UNAVAILABLE:
            item = role, replacement(role, text)
            if item not in seen:
                seen.add(item)
                yield item
                continue
        yield None  # duplicates/filtering also consume the construction budget


def descriptor(role, text, directory, voices, pit, strategy):
    """Yield dependency groups (ALL groups, ANY alternatives), matching cached()."""
    from radio_audio import spoken_form
    from public_audio_recovery import replacement
    from pit_command_audio import path_for
    from race_strategy_clips import clip_path
    from race_call_audio import BY_WORDING, RACE_AUDIO_DIR
    import number_splice
    if replacement(role, text) != text:
        yield ()
    elif role == 'strategy' and text in pit:
        yield (Dependency(path_for(directory, text)),)
    elif (role, text) in strategy:
        for clause in strategy[role, text]:
            yield (Dependency(clip_path(directory, voices[role], clause)),)
    elif (role, text) in BY_WORDING:
        stem = BY_WORDING[role, text][0]
        yield (Dependency(directory / RACE_AUDIO_DIR / f'{stem}-default.ogg'),) if stem else ()
    elif number_splice.spliceable(text):
        found = number_splice.plan(text)
        if not found:
            yield ()
        else:
            for piece in found[0]:
                digest = hashlib.sha256(json.dumps([number_splice.VERSION, voices[role], *piece.key], ensure_ascii=False).encode()).hexdigest()
                path = directory / 'pieces' / (digest + '.ogg')
                yield (Dependency(path, 'exists'), Dependency(path.with_suffix('.wav'), 'exists'))
    else:
        digest = hashlib.sha256(json.dumps([voices[role], spoken_form(text)], ensure_ascii=False).encode()).hexdigest()
        yield (Dependency(directory / (digest + '.mp3'), 'size', 100),)


class ReadinessScanner:
    COUNT = 64
    BUDGET_S = .002
    YIELD_S = .010
    LEASE_S = 15.

    def __init__(self, cache, items=None, *, clock=time.monotonic, metadata=None):
        self.cache, self.items = cache, items or default_items
        self.clock = clock
        self.metadata = metadata or self._metadata
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.starting = False
        self.closed = False
        self.generation = 0
        self.key = None
        self.shutdown_debt = []
        self.metrics = dict(slices=0, max_operations=0, max_slice_s=0.)
        self.summary = self._empty()

    @staticmethod
    def _empty():
        return dict(required_scope='prepared-default', total=0, ready=0, missing=0,
                    unchecked=0, characters_missing=0, oldest_verified_at=None,
                    completed_at=None, dirty=True, building=True, message='')

    @staticmethod
    def _metadata(dep):
        try:
            info = os.stat(dep.filename)
            return (info.st_size >= dep.minimum if dep.kind == 'size' else
                    True if dep.kind == 'exists' else stat.S_ISREG(info.st_mode))
        except (FileNotFoundError, NotADirectoryError):
            return False

    def invalidate(self):
        with self.lock:
            self.key = None
            self.generation += 1
            self.summary = self._empty()

    def _capture(self):
        key = selection_key(self.cache)  # four role strings; no catalog/filesystem
        with self.lock:
            if key != self.key:
                self.key = key
                self.generation += 1
                self.summary = self._empty()
            return key, self.generation

    def status(self):
        key, generation = self._capture()
        with self.lock:
            result = dict(self.summary)
            running = bool(self.thread and self.thread.is_alive())
            debt = list(self.shutdown_debt)
        oldest = result['oldest_verified_at']
        age = None if oldest is None else self.clock() - oldest
        checking = result.pop('dirty') or result.pop('building', False)
        complete = (not checking
                    and result['unchecked'] == 0 and result['missing'] == 0
                    and result['ready'] == result['total'] and age is not None and 0 <= age <= self.LEASE_S)
        result.pop('building', None)
        result.update(state='COMPLETE' if complete else 'CHECKING' if checking or result['unchecked'] or oldest is None or age is None or age > self.LEASE_S else 'IDLE',
                      epoch=generation, selection_generation=generation, evidence_age_s=age,
                      scan_running=running, shutdown_debt=debt,
                      spotter_voice=dict(key[2])['spotter'].rsplit('-', 1)[-1])
        return result

    def start(self):
        with self.lock:
            if self.closed or self.starting or self.thread and self.thread.is_alive():
                return False
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._run, name='radio-audio-readiness', daemon=True)
            thread = self.thread
            self.starting = True
        try:
            if self.closed:
                return False
            thread.start()  # no summary lock spans OS thread acquisition
            return True
        finally:
            with self.lock:
                self.starting = False

    def close(self, timeout=1.):
        with self.lock:
            self.closed = True
            self.stop_event.set()
            thread = self.thread
        try:
            if thread and thread.ident is not None and thread is not threading.current_thread():
                thread.join(max(0., timeout))
        finally:
            with self.lock:
                self.shutdown_debt = (['readiness_scanner'] if thread and thread.is_alive() else
                                      ['readiness_scanner_start'] if self.starting else [])
        with self.lock:
            return dict(closed=not self.shutdown_debt, shutdown_debt=list(self.shutdown_debt))

    def _publish(self, generation, values):
        with self.lock:
            if generation == self.generation:
                self.summary.update(values)

    def _epoch(self, key, generation):
        directory, voices = Path(key[1]), dict(key[2])
        import pit_command_audio
        pit, strategy = set(), {}
        for row in pit_command_audio.catalog():
            pit.add(row['text'])
            yield
        for role, pair in _strategy_sentences():
            for text in pair:
                strategy[role, text] = (text,)
                yield
        # Structural records are worker-owned and never changed after building.
        dependencies, lookup, values, checked = [], {}, [], []
        heads, edge_groups, edge_next = array('q'), array('q'), array('q')
        groups, logical = array('q'), array('q')
        plan_items, item_groups, group_paths, plan_paths = [], array('q', [0]), array('q', [0]), array('q')
        counts = dict(total=0, ready=0, missing=0, unchecked=0, characters_missing=0)
        for item in self.items():
            yield
            if item is None:
                continue
            role, text = item
            li = len(logical)
            logical.extend((0, 0, len(text), -1))  # missing/unknown groups, chars, state
            for alternatives in descriptor(role, text, directory, voices, pit, strategy):
                ids = []
                for dep in alternatives:
                    if dep not in lookup:
                        lookup[dep] = len(dependencies)
                        dependencies.append(dep); heads.append(-1); values.append(None); checked.append(None)
                    ids.append(lookup[dep])
                    plan_paths.append(lookup[dep])
                    yield
                gi = len(groups)
                groups.extend((0, len(ids), -1 if ids else 0, li))
                group_paths.append(len(plan_paths))
                logical[li+int(bool(ids))] += 1
                for di in ids:
                    edge_groups.append(gi); edge_next.append(heads[di]); heads[di] = len(edge_groups)-1
                    yield
            plan_items.append(item)
            item_groups.append(len(group_paths)-1)
            logical[li+3] = -1 if logical[li+1] else 0 if logical[li] else 1
            counts['total'] += 1
            counts['unchecked' if logical[li+3] == -1 else 'missing' if logical[li+3] == 0 else 'ready'] += 1
            counts['characters_missing'] += len(text) if logical[li+3] != 1 else 0
            self._publish(generation, counts)
            yield
        self.descriptors = DescriptorPlan(plan_items,item_groups,group_paths,plan_paths,dependencies)
        cursor = 0
        self._publish(generation, dict(building=False))
        if not dependencies:
            self._publish(generation, dict(dirty=False, oldest_verified_at=self.clock(), completed_at=self.clock()))
            while True:
                yield
        while True:
            dep = dependencies[cursor]
            at = self.clock()  # conservative sample start; blocked I/O cannot renew a lease
            present = self.metadata(dep)  # no summary/live lock spans OS I/O
            previous = values[cursor]
            checked[cursor] = at
            if previous != present:
                self._publish(generation, dict(dirty=True))
                values[cursor] = present
                yield
                edge = heads[cursor]
                while edge != -1:
                    gi = edge_groups[edge]
                    before = None if groups[gi+2] == -1 else bool(groups[gi+2])
                    groups[gi] += int(present is True) - int(previous is True)
                    groups[gi+1] += int(present is None) - int(previous is None)
                    after = True if groups[gi] else None if groups[gi+1] else False
                    groups[gi+2] = -1 if after is None else int(after)
                    if before != after:
                        li = groups[gi+3]
                        old = None if logical[li+3] == -1 else bool(logical[li+3])
                        logical[li] += int(after is False) - int(before is False)
                        logical[li+1] += int(after is None) - int(before is None)
                        new = None if logical[li+1] else False if logical[li] else True
                        logical[li+3] = -1 if new is None else int(new)
                        if old != new:
                            for state, name in ((True, 'ready'), (False, 'missing'), (None, 'unchecked')):
                                counts[name] += int(new is state) - int(old is state)
                            counts['characters_missing'] += logical[li+2] * (int(new is not True) - int(old is not True))
                    edge = edge_next[edge]
                    yield
            cursor = (cursor + 1) % len(dependencies)
            oldest = checked[cursor]
            self._publish(generation, {**counts, 'dirty': False, 'oldest_verified_at': oldest,
                                       **({'completed_at': self.clock()} if cursor == 0 else {})})
            yield

    def _run(self):
        key, generation = self._capture()
        work = self._epoch(key, generation)
        while not self.stop_event.is_set():
            current_key, current_generation = self._capture()
            if current_generation != generation:
                key, generation = current_key, current_generation
                work = self._epoch(key, generation)
            started = time.perf_counter()
            operations = 0
            try:
                for _ in range(self.COUNT):
                    next(work)
                    operations += 1
                    if self.stop_event.is_set() or time.perf_counter() - started >= self.BUDGET_S:
                        break
            except Exception as exc:
                self._publish(generation, dict(dirty=True, message='기본 음성 파일을 확인하지 못했습니다.'))
                work = self._epoch(key, generation)
            elapsed = time.perf_counter() - started
            self.metrics['slices'] += 1
            self.metrics['max_operations'] = max(self.metrics['max_operations'], operations)
            self.metrics['max_slice_s'] = max(self.metrics['max_slice_s'], elapsed)
            self.stop_event.wait(self.YIELD_S)
