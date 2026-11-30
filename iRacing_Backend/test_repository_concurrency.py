"""Concurrent API views share one parse, while independent recordings stay independent."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from analysis_numeric import file_signature
from telemetry_repository import ExternalReferenceRepository, TelemetryRepository


class RepositoryConcurrencyTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.path=self.root/'recording.ibt'
        self.path.write_bytes(b'closed recording')

    def simultaneous(self, repository, release, entered, count=6):
        gate=threading.Barrier(count+1)
        def load():
            gate.wait(timeout=3)
            return repository.load(self.path)
        pool=ThreadPoolExecutor(max_workers=count)
        futures=[pool.submit(load) for _ in range(count)]
        gate.wait(timeout=3)
        self.assertTrue(entered.wait(2))
        # Keep the first read outstanding while every caller reaches the repository.
        time.sleep(.08)
        release.set()
        pool.shutdown(wait=True)
        return futures

    def test_simultaneous_requests_parse_same_signature_once_for_each_repository(self):
        for cls in (TelemetryRepository,ExternalReferenceRepository):
            with self.subTest(repository=cls.__name__):
                calls=[];entered=threading.Event();release=threading.Event()
                def parse(path):
                    calls.append(path);entered.set()
                    if not release.wait(3):raise TimeoutError('test writer blocked')
                    return SimpleNamespace(path=path,signature=file_signature(path),channels={})
                repository=cls(reader_factory=lambda p:SimpleNamespace(parse=lambda:parse(p)))
                values=[f.result() for f in self.simultaneous(repository,release,entered)]
                self.assertEqual(len(calls),1)
                self.assertTrue(all(value is values[0] for value in values))
                self.assertIs(repository.load(self.path),values[0])

    def test_failure_reaches_waiters_then_allows_retry_without_stale_cache(self):
        for cls in (TelemetryRepository,ExternalReferenceRepository):
            with self.subTest(repository=cls.__name__):
                calls=[];entered=threading.Event();release=threading.Event()
                def fail():
                    calls.append(1);entered.set()
                    if not release.wait(3):raise TimeoutError('test writer blocked')
                    raise ValueError('invalid recording')
                repository=cls(reader_factory=lambda p:SimpleNamespace(parse=fail))
                futures=self.simultaneous(repository,release,entered)
                for future in futures:
                    with self.assertRaisesRegex(ValueError,'invalid recording'):future.result()
                self.assertEqual(len(calls),1)
                value=SimpleNamespace(path=self.path,signature=file_signature(self.path),channels={})
                repository.reader_factory=lambda p:SimpleNamespace(parse=lambda:value)
                self.assertIs(repository.load(self.path),value)

    def test_independent_files_can_parse_while_another_file_is_slow(self):
        for cls in (TelemetryRepository,ExternalReferenceRepository):
            with self.subTest(repository=cls.__name__):
                slow=threading.Event();release=threading.Event()
                other=self.root/'other.ibt';other.write_bytes(b'other')
                def parse(path):
                    if path==self.path:
                        slow.set()
                        if not release.wait(3):raise TimeoutError('test writer blocked')
                    return SimpleNamespace(path=path,signature=file_signature(path),channels={})
                repository=cls(reader_factory=lambda p:SimpleNamespace(parse=lambda:parse(p)))
                with ThreadPoolExecutor(max_workers=2) as pool:
                    pending=pool.submit(repository.load,self.path)
                    self.assertTrue(slow.wait(2))
                    try:
                        result=pool.submit(repository.load,other).result(timeout=1)
                        self.assertEqual(result.path,other)
                    finally:release.set()
                    pending.result(timeout=2)

    def test_recording_changed_during_parse_is_never_cached_or_returned(self):
        for cls in (TelemetryRepository,ExternalReferenceRepository):
            with self.subTest(repository=cls.__name__):
                self.path.write_bytes(b'closed recording')
                def parse():
                    old=file_signature(self.path)
                    self.path.write_bytes(b'recording continued to grow')
                    return SimpleNamespace(path=self.path,signature=old,channels={})
                repository=cls(reader_factory=lambda p:SimpleNamespace(parse=parse))
                with self.assertRaisesRegex((ValueError,PermissionError),'변경|기록'):
                    repository.load(self.path)
                self.assertFalse(repository._cache)


if __name__=='__main__':unittest.main()
