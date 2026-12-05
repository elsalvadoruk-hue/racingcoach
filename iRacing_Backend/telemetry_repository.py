"""Bounded parsed-file caches with explicitly supplied reader factories."""
from __future__ import annotations
from collections import OrderedDict
from concurrent.futures import Future
import threading
from pathlib import Path
import numpy as np
from analysis_numeric import file_signature
from telemetry_types import ParsedTelemetry, ExternalReferenceLap
from ibt_reader import TelemetryFileBusy


class TelemetryFileChanged(ValueError):
    def __init__(self,path):
        self.path=Path(path)
        super().__init__('주행 파일이 읽는 동안 변경되었습니다. 기록을 마친 뒤 다시 열어 주세요.')


def _load_once(repository, path, signature):
    """Coalesce one file version without holding the cache lock during parsing."""
    with repository._lock:
        cached = repository._cache.get(signature)
        if cached is not None:
            repository._cache.move_to_end(signature)
            return cached
        pending = repository._pending.get(signature)
        owner = pending is None
        if owner:
            pending = repository._pending[signature] = Future()
    if not owner:
        return pending.result()
    try:
        parsed = repository.reader_factory(path).parse()
        if file_signature(path) != signature or getattr(parsed, 'signature', signature) != signature:
            raise TelemetryFileChanged(path)
        with repository._lock:
            repository._cache[signature] = parsed
            repository._cache.move_to_end(signature)
            repository._trim_loaded(signature)
            pending.set_result(parsed)
            del repository._pending[signature]
        return parsed
    except BaseException as error:
        with repository._lock:
            # Wake every waiter on failure; a later request may retry the file.
            pending.set_exception(error)
            repository._pending.pop(signature, None)
        raise


class ExternalReferenceRepository:
    def __init__(self, max_files: int = 12, *, reader_factory):
        self.reader_factory = reader_factory
        self.max_files = max(3, int(max_files))
        self._lock = threading.RLock()
        self._cache: OrderedDict[tuple[str, int, int], ExternalReferenceLap] = OrderedDict()
        self._pending = {}

    def _trim_loaded(self, signature):
        while len(self._cache) > self.max_files:
            self._cache.popitem(last=False)

    def load(self, path: Path) -> ExternalReferenceLap:
        signature = file_signature(path)
        return _load_once(self, path, signature)


class TelemetryRepository:
    def __init__(self, max_files: int = 3, *, reader_factory, max_bytes: int | None = None):
        self.reader_factory = reader_factory
        self.max_files = max_files
        self.max_bytes = max_bytes
        self._lock = threading.RLock()
        self._cache: OrderedDict[tuple[str, int, int], ParsedTelemetry] = OrderedDict()
        self._pending = {}
        self._selected = ()

    def _trim_loaded(self, signature):
        # Active requests hold their own references if the cache is full.
        self._trim(keep=(signature,) if not self._selected else ())

    @staticmethod
    def _array_bytes(parsed):
        """Count shared NumPy backing arrays once, including derived lap grids."""
        seen = set()

        def size(value):
            if id(value) in seen:
                return 0
            if isinstance(value, np.ndarray):
                seen.add(id(value))
                return size(value.base) if isinstance(value.base, np.ndarray) else value.nbytes
            if isinstance(value, (dict, tuple, list)):
                seen.add(id(value))
                items = tuple(value.values()) if isinstance(value, dict) else value
                return sum(map(size, items))
            return 0

        return size((getattr(parsed, 'channels', {}), vars(parsed).get('_analysis_cache', {})))

    def _trim(self, keep=()):
        if self.max_bytes is None:
            while len(self._cache) > self.max_files:
                self._cache.popitem(last=False)
            return
        protected = {*self._selected, *keep}
        if len(self._cache) <= 1:
            return
        sizes = {key: self._array_bytes(parsed) for key, parsed in self._cache.items()}
        total = sum(sizes.values())
        for key in sizes:
            if len(self._cache) <= self.max_files and total <= self.max_bytes:
                break
            if key not in protected:
                total -= sizes[key]
                del self._cache[key]

    def set_byte_budget(self, max_bytes):
        with self._lock:
            if self.max_bytes != max_bytes:
                self.max_bytes = max_bytes
                self._trim()

    def select(self, *recordings):
        """Keep the last displayed target and local reference, even if they exceed the budget."""
        with self._lock:
            self._selected = tuple(parsed.signature for parsed in recordings)
            if self.max_bytes is not None:
                for parsed in recordings:
                    self._cache[parsed.signature] = parsed
                    self._cache.move_to_end(parsed.signature)
                self._trim()

    def retain(self, parsed: ParsedTelemetry) -> bool:
        """Reinsert an active request's parsed file when the cache has room."""
        if file_signature(parsed.path) != parsed.signature:
            return False
        with self._lock:
            self._cache[parsed.signature] = parsed
            self._cache.move_to_end(parsed.signature)
            self._trim(keep=(parsed.signature,) if not self._selected else ())
            return parsed.signature in self._cache

    def load(self, path: Path) -> ParsedTelemetry:
        try:
            signature = file_signature(path)
            return _load_once(self, path, signature)
        except PermissionError as exc:
            raise TelemetryFileBusy(path) from exc
