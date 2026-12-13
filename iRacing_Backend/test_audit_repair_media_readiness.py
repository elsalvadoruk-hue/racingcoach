"""Metadata census, selected wording and lifecycle controls; no real services."""
import base64
from collections import Counter
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import wave

from audio_preparation_readiness import ReadinessScanner, Dependency, default_items, selection_key
from radio_audio import RadioAudioCache
from voice_coach import AudioPreparation
from custom_voice_packs import CustomVoicePacks
from custom_voice_pack_format import FORMAT


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, IRACING_RADIO_AUDIO_DIR='', IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir')
        env.start(); self.addCleanup(env.stop)
        self.speech = Mock()
        self.speech.synthesize.side_effect = AssertionError('No synthesis')
        self.cache = RadioAudioCache(self.speech, self.root)

    def scanner(self, items, **kw):
        scanner = ReadinessScanner(self.cache, lambda: iter(items), **kw)
        self.addCleanup(scanner.close)
        return scanner

    def drive_plan(self, scanner):
        key, generation = scanner._capture()
        iterator = scanner._epoch(key, generation)
        while scanner.summary['building']:
            next(iterator)
        return iterator

    def until(self, scanner, iterator, predicate, limit=2000000):
        for _ in range(limit):
            if predicate(scanner.status()):
                return scanner.status()
            next(iterator)
        self.fail('Census did not reach the expected state')

    def test_inert_status_never_builds_stats_or_starts_a_worker(self):
        scanner = self.scanner([('spotter', '검사 문장')])
        with patch.object(scanner, 'metadata', side_effect=AssertionError('stat')), patch.object(scanner, 'items', side_effect=AssertionError('catalog')):
            for _ in range(20):
                self.assertEqual(scanner.status()['state'], 'CHECKING')
        self.assertIsNone(scanner.thread)
        self.speech.synthesize.assert_not_called()

    def test_metadata_error_is_checking_and_cannot_trigger_preparation(self):
        entered=threading.Event()
        def refused(dep):
            entered.set();raise PermissionError('synthetic metadata refusal')
        scanner=self.scanner([('spotter','읽기 거절 검사')],metadata=refused)
        scanner.start()
        self.assertTrue(entered.wait(5))
        self.assertEqual(scanner.status()['state'],'CHECKING')
        self.assertTrue(scanner.status()['scan_running'])
        self.speech.synthesize.assert_not_called()

    def test_actual_catalog_all_descriptors_equivalent_to_cached(self):
        # Full finite default/prepared catalog, without custom/reviewed packs.
        scanner = ReadinessScanner(self.cache)
        self.addCleanup(scanner.close)
        iterator = self.drive_plan(scanner)
        descriptors = scanner.descriptors
        expected = AudioPreparation(self.cache).items()
        self.assertEqual([item for item, _ in descriptors], expected)
        self.assertGreater(len(descriptors), 50000)
        dependencies = {dep for _, groups in descriptors for group in groups for dep in group}
        for dep in dependencies:
            dep.path.parent.mkdir(parents=True, exist_ok=True)
            dep.path.write_bytes(b'x' * max(100, dep.minimum))
        expected_ready = 0
        for item, groups in descriptors:
            present = all(any(scanner._metadata(d) for d in group) for group in groups)
            self.assertEqual(present, self.cache.cached(*item), item)
            expected_ready += int(present)
        self.assertLess(len(dependencies), len(descriptors))
        result = self.until(scanner, iterator, lambda s: s['unchecked'] == 0 and s['ready'] == expected_ready)
        self.assertEqual(result['ready'], expected_ready)
        self.assertEqual(result['missing'], len(descriptors)-expected_ready)
        self.speech.synthesize.assert_not_called()

    def test_delete_truncate_restore_and_selection_epoch(self):
        item = ('spotter', '고유 준비 검사 문장입니다.')
        path = self.cache.path(*item); path.write_bytes(b'x' * 100)
        scanner = self.scanner([item])
        iterator = self.drive_plan(scanner)
        self.until(scanner, iterator, lambda s: s['state'] == 'COMPLETE')
        path.unlink()
        self.until(scanner, iterator, lambda s: s['missing'] == 1)
        path.write_bytes(b'x' * 99)
        for _ in range(10): next(iterator)
        self.assertEqual(scanner.status()['missing'], 1)
        path.write_bytes(b'x' * 100)
        self.until(scanner, iterator, lambda s: s['state'] == 'COMPLETE')
        old = scanner.status()['selection_generation']
        os.environ['IRACING_TTS_SPOTTER_VOICE'] = 'ko-KR-Chirp3-HD-Aoede'
        self.assertGreater(scanner.status()['selection_generation'], old)
        for _ in range(10): next(iterator)
        self.assertEqual(scanner.status()['state'], 'CHECKING')
        self.assertEqual(scanner.status()['ready'], 0)
        self.assertEqual(scanner.status()['required_scope'], 'prepared-default')

    def test_oldest_rolling_lease_and_high_fanout_dirty(self):
        clock = [10.]
        import radio_phrases
        items = [('spotter', radio_phrases.build('lap_time_read', 0, lap=90+n/10)['text']) for n in range(1, 70)]
        scanner = self.scanner(items, clock=lambda: clock[0])
        iterator = self.drive_plan(scanner)
        for _, groups in scanner.descriptors:
            for group in groups:
                for dep in group:
                    dep.path.parent.mkdir(parents=True, exist_ok=True); dep.path.write_bytes(b'x'*100)
        self.until(scanner, iterator, lambda s: s['state'] == 'COMPLETE')
        oldest = scanner.status()['oldest_verified_at']
        clock[0] = 20.
        for _ in range(20): next(iterator)
        self.assertGreaterEqual(scanner.status()['oldest_verified_at'], oldest)
        clock[0] = 36.
        self.assertEqual(scanner.status()['state'], 'CHECKING')
        self.until(scanner, iterator, lambda s: s['state'] == 'COMPLETE')
        shared = Counter(dep for _, groups in scanner.descriptors for group in groups for dep in group).most_common(1)[0]
        self.assertGreater(shared[1], 1)
        shared[0].path.unlink()
        # Numeric ANY fallback remains ready while its older WAV exists.
        for _ in range(1000): next(iterator)
        self.assertEqual(scanner.status()['missing'], 0)
        shared[0].path.with_suffix('.wav').unlink()
        for _ in range(10000):
            next(iterator)
            if scanner.summary['dirty']:
                self.assertEqual(scanner.status()['state'], 'CHECKING')
                break
        else: self.fail('No dirty fanout observed')
        self.until(scanner, iterator, lambda s: s['missing'] > 0 and not scanner.summary['dirty'])

    def test_blocked_stat_status_expiry_retained_handle_and_close(self):
        entered, release = threading.Event(), threading.Event()
        clock = [1.]
        item = ('spotter', '파일 정지 검사 문장')
        self.cache.path(*item).write_bytes(b'x'*100)
        scanner = self.scanner([item], clock=lambda: clock[0])
        iterator = self.drive_plan(scanner)
        self.until(scanner, iterator, lambda s: s['state'] == 'COMPLETE')
        def block(dep):
            entered.set(); release.wait(5)
            return True
        scanner.metadata = block
        # Exercise the actual owned worker after a separately driven census.
        scanner._epoch = lambda *args: iterator
        scanner.start(); self.assertTrue(entered.wait(3))
        try:
            clock[0] = 17.
            before = time.perf_counter()
            self.assertEqual(scanner.status()['state'], 'CHECKING')
            self.assertLess(time.perf_counter()-before, .05)
            thread = scanner.thread
            self.assertEqual(scanner.close(.01)['shutdown_debt'], ['readiness_scanner'])
            self.assertIs(scanner.thread, thread)
            self.assertFalse(scanner.start())
        finally:
            release.set()
            self.assertTrue(scanner.close(3)['closed'])

    def test_owned_worker_discards_blocked_old_voice_then_new_voice_recovers(self):
        entered,release=threading.Event(),threading.Event()
        item=('spotter','세대 전환 검사 문장입니다.')
        self.cache.path(*item).write_bytes(b'x'*100)
        scanner=self.scanner([item])
        original=scanner.metadata
        blocked=[False]
        def metadata(dep):
            if not blocked[0]:
                blocked[0]=True;entered.set();release.wait(5)
                return True
            return original(dep)
        scanner.metadata=metadata;scanner.start()
        try:
            self.assertTrue(entered.wait(5))
            generation=scanner.status()['selection_generation']
            os.environ['IRACING_TTS_SPOTTER_VOICE']='ko-KR-Chirp3-HD-Aoede'
            self.assertGreater(scanner.status()['selection_generation'],generation)
            release.set()
            deadline=time.monotonic()+5
            while scanner.status()['missing']!=1 and time.monotonic()<deadline:
                scanner.stop_event.wait(.01)
            self.assertEqual(scanner.status()['missing'],1)
            self.assertEqual(scanner.status()['ready'],0)
            self.cache.path(*item).write_bytes(b'x'*100)
            deadline=time.monotonic()+3
            while scanner.status()['state']!='COMPLETE' and time.monotonic()<deadline:
                scanner.stop_event.wait(.01)
            self.assertEqual(scanner.status()['state'],'COMPLETE')
        finally:
            release.set();scanner.close(3)

    def test_explicit_paid_worker_is_distinct_owned_and_mocked(self):
        job = AudioPreparation(self.cache)
        self.addCleanup(job.close)
        job._items = [('spotter', '유료 작업 모의 문장')]
        self.cache.phrase = Mock()
        self.cache.cached = Mock(return_value=False)
        self.assertIsNone(job.readiness.thread)
        job.status(); self.cache.phrase.assert_not_called()
        job.start(); job.join(3)
        self.cache.phrase.assert_called_once_with(*job._items[0])
        self.assertIsNone(job.readiness.thread)
        self.assertTrue(job.close()['closed'])

    def test_cleanup_attempts_independent_workers_and_preserves_primary(self):
        job=AudioPreparation(self.cache)
        first, second=Mock(),Mock()
        for worker in (first,second):
            worker.ident=1;worker.is_alive.return_value=False
        first.join.side_effect=OSError('first join')
        job.threads=[first,second]
        with patch.object(job.readiness,'close',side_effect=OSError('scanner close')):
            with self.assertRaises(BaseExceptionGroup) as grouped:
                job.close(.01)
        self.assertEqual(len(grouped.exception.exceptions),2)
        second.join.assert_called_once()
        with patch.object(job.readiness,'close',side_effect=OSError('scanner close')):
            with self.assertRaisesRegex(ValueError,'primary') as primary:
                try:
                    raise ValueError('primary')
                finally:
                    job.close(.01)
        self.assertTrue(any('scanner close' in note for note in primary.exception.__notes__))

    def test_scanner_start_and_failed_join_never_hold_status_lock_or_lose_debt(self):
        scanner=self.scanner([('spotter','시작 소유권 검사')])
        entered,release=threading.Event(),threading.Event()
        fake=Mock();fake.ident=None;fake.is_alive.return_value=False
        fake.start.side_effect=lambda:(entered.set(),release.wait(5))
        starter=threading.Thread(target=scanner.start)
        with patch('audio_preparation_readiness.threading.Thread',return_value=fake):
            starter.start()
            try:
                self.assertTrue(entered.wait(2))
                before=time.perf_counter();scanner.status()
                self.assertLess(time.perf_counter()-before,.05)
                self.assertEqual(scanner.close(.01)['shutdown_debt'],['readiness_scanner_start'])
                self.assertFalse(scanner.start())
            finally:
                release.set();starter.join(2)
        fake.ident=1;fake.is_alive.return_value=True;fake.join.side_effect=OSError('join refusal')
        with self.assertRaises(OSError):scanner.close(.01)
        self.assertEqual(scanner.shutdown_debt,['readiness_scanner'])
        self.assertIs(scanner.thread,fake)
        fake.is_alive.return_value=False;fake.join.side_effect=None
        self.assertTrue(scanner.close(.01)['closed'])


class SelectedWordingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = CustomVoicePacks(self.root/'packs')
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as audio:
            audio.setparams((1, 2, 24000, 0, 'NONE', '')); audio.writeframes(b'\1\0'*24000)
        self.data = stream.getvalue()
        import hashlib
        self.sha = hashlib.sha256(self.data).hexdigest()

    def install(self, role='spotter', source='원래 문장입니다.', spoken='실제 발화.'):
        folder = self.root/'input'; folder.mkdir(exist_ok=True)
        (folder/'clips').mkdir(exist_ok=True)
        name='clips/'+self.sha+'.wav'
        (folder/name).write_bytes(self.data)
        manifest = dict(format=FORMAT,schemaVersion=2,packId='wording',version='1',name='Wording',targets=[role],
            entries=[dict(id='take',role=role,sourceText=source,text=source,spoken=spoken,
                          audio=name,sha256=self.sha,duration=1.)])
        (folder/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False),encoding='utf-8')
        self.manager.install(folder); self.manager.configure({role:'wording@1'})
        return source, spoken

    def test_exact_selected_bytes_wording_and_missing_never_other_role(self):
        source, spoken = self.install()
        rendition = self.manager.rendition('spotter',source)
        self.assertEqual(rendition['spoken_text'],spoken)
        self.assertEqual(base64.b64decode(rendition['audio_base64'].split(',')[1]),self.data)
        self.assertEqual(rendition['sha256'],self.sha)
        self.assertEqual(rendition['pack'],'wording@1')
        with self.assertRaises(ValueError): self.manager.rendition('race',source)
        key=('spotter',source)
        row=self.manager.loaded['wording@1'][1][key]
        self.manager.loaded['wording@1'][1][key]={**row,'sha256':'0'*64}
        with self.assertRaises(ValueError): self.manager.rendition('spotter',source)
        self.manager.loaded['wording@1'][1][key]=row
        self.assertEqual(self.manager.rendition('spotter',source)['sha256'],self.sha)
        path = self.manager.root/('wording@1/clips/'+self.sha+'.wav')
        path.write_bytes(b'broken')
        with self.assertRaises(ValueError): self.manager.rendition('spotter',source)
        path.unlink()
        with self.assertRaises(OSError): self.manager.rendition('spotter',source)
        with patch.dict(os.environ,IRACING_RADIO_AUDIO_DIR=''):
            cache=RadioAudioCache(Mock(),self.root/'radio');cache.custom_packs=self.manager
            public=cache.path('spotter',source);public.parent.mkdir();public.write_bytes(b'other voice'*30)
            with self.assertRaises(OSError):cache.rendition('spotter',source,prepared_only=True)
            with self.assertRaises(OSError):cache.read_prepared('spotter',source)

    def test_cache_rendition_rejects_async_selection_switch_and_keeps_positive(self):
        source, spoken = self.install()
        with patch.dict(os.environ,IRACING_RADIO_AUDIO_DIR=''):
            cache = RadioAudioCache(Mock(),self.root/'radio'); cache.custom_packs=self.manager
        original = self.manager.rendition
        def changed(*args):
            result=original(*args); self.manager.generation+=1; return result
        with patch.object(self.manager,'rendition',side_effect=changed):
            with self.assertRaises(ValueError): cache.rendition('spotter',source,prepared_only=True)
        self.assertEqual(cache.rendition('spotter',source,prepared_only=True)['spoken_text'],spoken)
        def voice_changed(*args):
            result=original(*args);os.environ['IRACING_TTS_SPOTTER_VOICE']='ko-KR-Chirp3-HD-Aoede';return result
        with patch.dict(os.environ,IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir'):
            with patch.object(self.manager,'rendition',side_effect=voice_changed):
                with self.assertRaises(ValueError):cache.rendition('spotter',source,prepared_only=True)
            self.assertEqual(cache.rendition('spotter',source,prepared_only=True)['spoken_text'],spoken)

    def test_optional_and_repair_fallback_bind_actual_take_words(self):
        words={'left':('겹침 원문.','왼쪽.'),'repair':('정비 원문.','수리 준비.'),
               'mandatory_repair':('필수 원문.','필수 수리.'),'oval_test':('오벌 안내 원문.','오벌 실제.')}
        folder=self.root/'input';(folder/'clips').mkdir(parents=True)
        name='clips/'+self.sha+'.wav';(folder/name).write_bytes(self.data)
        entries=[dict(id=key,role='spotter',sourceText=source,text=source,spoken=spoken,
                      audio=name,sha256=self.sha,duration=1.) for key,(source,spoken) in words.items()]
        manifest=dict(format=FORMAT,schemaVersion=2,packId='wording',version='1',name='Wording',targets=['spotter'],entries=entries)
        (folder/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False),encoding='utf-8')
        self.manager.install(folder);self.manager.configure({'spotter':'wording@1'})
        variants={k:(words[k][0],) for k in ('left','mandatory_repair')}
        variants['repair']=(words['repair'][0],'피트 중립 수리.')
        with patch('spotter.VARIANTS',variants),patch('oval_spotter.OPTIONAL_CLIPS',{'oval_test':words['oval_test'][0]}):
            result=self.manager.spotter()
        for key in words:
            take=result['clips'][key]['variants'][0]
            self.assertEqual(take['spoken_text'],words[key][1])
            self.assertEqual(take['source_text'],words[key][0])
            self.assertEqual(take['sha256'],self.sha)
            self.assertEqual(base64.b64decode(take['audio_base64'].split(',')[-1]),self.data)
        self.assertEqual(result['clips']['repair']['variants'][1]['spoken_text'],words['mandatory_repair'][1])


if __name__ == '__main__':
    unittest.main()
