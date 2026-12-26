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
from analysis_support import OBSERVATION_CONTRACT_VERSION, _native_clean_interval_support


PARSER_SUPPORT_VERSION = 'parsed-source-native-pit-intervals-v1'


class _SemanticRepository:
    @property
    def namespace(self):
        return (OBSERVATION_CONTRACT_VERSION, PARSER_SUPPORT_VERSION, id(self.reader_factory))

    @property
    def _cache(self):
        # The outer key namespaces the entire signature-keyed partition. Keep
        # the long-standing signature-keyed inspection API within that space.
        namespace = self.namespace
        if namespace not in self._cache_spaces:
            self._cache_spaces.clear()
            self._cache_spaces[namespace] = OrderedDict()
        return self._cache_spaces[namespace]

    def current(self, parsed):
        if getattr(parsed, '_repository_namespace', None) != self.namespace:
            return False
        metadata = getattr(parsed, 'metadata', {}) or {}
        if metadata.get('game') == 'lmu':
            provenance = metadata.get('source_provenance') or {}
            return (metadata.get('observation_contract_version') == OBSERVATION_CONTRACT_VERSION
                    and bool(metadata.get('lmu_channel_support'))
                    and provenance.get('parser') == 'LmuIbtReader'
                    and provenance.get('sample_basis') == 'LMU_SHARED_60HZ'
                    and provenance.get('range_end') == 'inclusive'
                    and provenance.get('signature') == list(parsed.signature)
                    and _native_clean_interval_support(metadata) is not None)
        return True


class TelemetryFileChanged(ValueError):
    def __init__(self,path):
        self.path=Path(path)
        super().__init__('주행 파일이 읽는 동안 변경되었습니다. 기록을 마친 뒤 다시 열어 주세요.')


def _load_once(repository, path, signature):
    """Coalesce one file version without holding the cache lock during parsing."""
    with repository._lock:
        cached = repository._cache.get(signature)
        if cached is not None and repository.current(cached):
            repository._cache.move_to_end(signature)
            return cached
        if cached is not None: repository._cache.pop(signature, None)
        namespace = repository.namespace
        pending_key = (namespace, signature)
        pending = repository._pending.get(pending_key)
        owner = pending is None
        if owner:
            pending = repository._pending[pending_key] = Future()
    if not owner:
        return pending.result()
    try:
        reader = repository.reader_factory(path)
        parsed = reader.parse()
        if file_signature(path) != signature or getattr(parsed, 'signature', signature) != signature:
            raise TelemetryFileChanged(path)
        with repository._lock:
            if repository.namespace != namespace:
                raise TelemetryFileChanged(path)
            # Mark only this freshly produced object. A retained old object is
            # never given a new measurement/version label to manufacture a hit.
            parsed._repository_namespace = namespace
            if reader.__class__.__module__ == 'lmu_ibt':
                from lmu_ibt import LmuIbtReader
                if isinstance(reader, LmuIbtReader):
                    parsed.metadata['source_provenance'] = {'parser': 'LmuIbtReader', 'game': parsed.metadata.get('game'),
                        'sample_basis': 'LMU_SHARED_60HZ', 'range_end': 'inclusive', 'signature': list(signature)}
            repository._cache[signature] = parsed
            repository._cache.move_to_end(signature)
            repository._trim_loaded(signature)
            pending.set_result(parsed)
            del repository._pending[pending_key]
        return parsed
    except BaseException as error:
        with repository._lock:
            # Wake every waiter on failure; a later request may retry the file.
            pending.set_exception(error)
            repository._pending.pop(pending_key, None)
        raise


class ExternalReferenceRepository(_SemanticRepository):
    def __init__(self, max_files: int = 12, *, reader_factory):
        self.reader_factory = reader_factory
        self.max_files = max(3, int(max_files))
        self._lock = threading.RLock()
        self._cache_spaces = {}
        self._pending = {}

    def _trim_loaded(self, signature):
        while len(self._cache) > self.max_files:
            self._cache.popitem(last=False)

    def load(self, path: Path) -> ExternalReferenceLap:
        signature = file_signature(path)
        return _load_once(self, path, signature)


class TelemetryRepository(_SemanticRepository):
    def __init__(self, max_files: int = 3, *, reader_factory, max_bytes: int | None = None):
        self.reader_factory = reader_factory
        self.max_files = max_files
        self.max_bytes = max_bytes
        self._lock = threading.RLock()
        self._cache_spaces = {}
        self._pending = {}
        self._selected = ()

    def _trim_loaded(self, signature):
        # Active requests hold their own references if the cache is full.
        self._trim(keep=(signature,) if not self._selected else ())

    @staticmethod
    def _array_bytes(parsed):
        """Count shared NumPy backing arrays once, including derived lap grids."""
        seen = set()
        pending = [getattr(parsed, 'channels', {}), vars(parsed).get('_analysis_cache', {})]
        total = 0
        array = np.ndarray
        while pending:
            value = pending.pop()
            if id(value) in seen:
                continue
            if isinstance(value, array):
                seen.add(id(value))
                if isinstance(value.base, array):
                    pending.append(value.base)
                else:
                    total += value.nbytes
            elif isinstance(value, (dict, tuple, list)):
                seen.add(id(value))
                # A different request may be adding computed lap grids. Take
                # a snapshot and skip plain scalars in the large metric maps.
                items = tuple(value.values()) if isinstance(value, dict) else value
                for item in items:
                    kind = type(item)
                    if kind is not float and kind is not int and kind is not str and item is not None and kind is not bool:
                        pending.append(item)
        return total

    def _trim(self, keep=()):
        if self.max_bytes is None:
            while len(self._cache) > self.max_files:
                self._cache.popitem(last=False)
            return
        protected = {*self._selected, *((self.namespace,key) for key in keep)}
        if len(self._cache) <= 1 or all((self.namespace, key) in protected for key in self._cache):
            return
        sizes = {key: self._array_bytes(parsed) for key, parsed in self._cache.items()}
        total = sum(sizes.values())
        for key in sizes:
            if len(self._cache) <= self.max_files and total <= self.max_bytes:
                break
            if (self.namespace,key) not in protected:
                total -= sizes[key]
                del self._cache[key]

    def set_byte_budget(self, max_bytes):
        with self._lock:
            if self.max_bytes != max_bytes:
                self.max_bytes = max_bytes
                self._trim()

    def select(self, *recordings, accept=None):
        """Pin the displayed recordings. A cancelled view can decline the selection after trimming."""
        with self._lock:
            recordings = tuple(parsed for parsed in recordings if self.current(parsed))
            previous = self._selected
            cache = self._cache
            # Only copy references. The recordings and their arrays are immutable here.
            before = cache.copy() if self.max_bytes is not None else None
            accepted = False
            try:
                self._selected = tuple((self.namespace, parsed.signature) for parsed in recordings)
                if self.max_bytes is not None:
                    for parsed in recordings:
                        cache[parsed.signature] = parsed
                        cache.move_to_end(parsed.signature)
                    self._trim()
                accepted = accept is None or accept()
            finally:
                if not accepted:
                    self._selected = previous
                    if before is not None:
                        cache.clear()
                        cache.update(before)

    def retain(self, parsed: ParsedTelemetry) -> bool:
        """Reinsert an active request's parsed file when the cache has room."""
        if file_signature(parsed.path) != parsed.signature or not self.current(parsed):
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
