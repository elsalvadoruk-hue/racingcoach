"""Retained native rollback remains usable only for its exact reviewed SDK."""
import ctypes
import hashlib
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import lmu_shared_memory as sm


class RetainedBridgeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.sdk=self.root/'sdk';self.sdk.mkdir()
        for name in sm.HEADERS: (self.sdk/name).write_bytes(b'reviewed synthetic SDK')
        self.source=self.root/'reader.cpp';self.source.write_bytes(b'new reader')
        self.bundles=self.root/'bundles';self.cache=self.root/'cache'
        for name,value in (('BRIDGE_SOURCE',self.source),('BUNDLED_DIR',self.bundles),('BUILD_DIR',self.cache)):
            item=patch.object(sm,name,value);item.start();self.addCleanup(item.stop)
        self.fingerprint=sm.header_fingerprint(self.sdk)
        previous=b'released reader'
        identity=hashlib.sha256(previous+self.fingerprint.encode('ascii')).hexdigest()[:24]
        self.legacy=self.bundles/('bridge-'+identity);self.legacy.mkdir(parents=True)
        dll=bytearray(128);dll[:2]=b'MZ';struct.pack_into('<I',dll,0x3c,64)
        dll[64:68]=b'PE\0\0';struct.pack_into('<H',dll,68,0x8664)
        (self.legacy/'lmu_native_bridge.dll').write_bytes(dll)
        self.manifest=dict(bridge_version=1,header_fingerprint=self.fingerprint,
            source_sha256=hashlib.sha256(previous).hexdigest(),dll_sha256=hashlib.sha256(dll).hexdigest(),runtime='STATIC_MSVC')
        self.write_manifest()
        trusted={self.legacy.name:(self.fingerprint,self.manifest['source_sha256'],self.manifest['dll_sha256'])}
        item=patch.object(sm,'_RETAINED_BUNDLES',trusted);item.start();self.addCleanup(item.stop)

    def write_manifest(self):
        (self.legacy/'manifest.json').write_text(json.dumps(self.manifest),encoding='utf-8')

    def fake_dll(self):
        dll=Mock()
        def abi(buffer,size):
            buffer.value=json.dumps(dict(pointer_size=8,bridge_version=1,header_fingerprint=self.fingerprint)).encode()
            return 1
        dll.lmu_abi.side_effect=abi
        return dll

    def test_reviewed_previous_bundle_prepares_without_download_compile_or_game(self):
        dll=self.fake_dll()
        with patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL',return_value=dll), \
             patch('lmu_bridge_downloads.downloads.request',side_effect=AssertionError('no download')) as download, \
             patch.object(sm.subprocess,'run',side_effect=AssertionError('no compiler')) as compiler:
            source=sm.SharedMemorySource(sdk_dir=self.sdk)
            status=source.prepare()
            self.assertEqual(status['state'],'READY');self.assertFalse(status['attached'])
            self.assertEqual(source.build_dir,self.legacy)
        download.assert_not_called();compiler.assert_not_called();dll.lmu_open.assert_not_called()

    def test_current_source_bundle_still_takes_precedence(self):
        current=self.bundles/sm.build_artifact_dir(self.sdk).name;current.mkdir()
        manifest={**self.manifest,'source_sha256':hashlib.sha256(sm.bridge_source_bytes()).hexdigest()}
        for name in ('manifest.json','lmu_native_bridge.dll'):
            (current/name).write_bytes((self.legacy/name).read_bytes())
        (current/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
        self.assertEqual(sm.SharedMemorySource(sdk_dir=self.sdk).build_dir,current)

    def test_other_sdk_cannot_select_the_retained_bundle(self):
        (self.sdk/sm.HEADERS[0]).write_bytes(b'unreviewed later SDK')
        source=sm.SharedMemorySource(sdk_dir=self.sdk)
        self.assertEqual(source.build_dir,sm.build_artifact_dir(self.sdk))
        with patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL') as load:
            with self.assertRaises(sm.LmuLiveUnavailable): source.probe()
        load.assert_not_called()

    def test_tampered_reviewed_artifact_is_never_loaded(self):
        for key in ('header_fingerprint','source_sha256','dll_sha256','runtime','bridge_version'):
            original=dict(self.manifest)
            with self.subTest(key=key),patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL') as load:
                self.manifest[key]='changed';self.write_manifest()
                with self.assertRaises(sm.LmuLiveUnavailable): sm.SharedMemorySource(sdk_dir=self.sdk).probe()
                load.assert_not_called()
            self.manifest=original;self.write_manifest()
        (self.legacy/'lmu_native_bridge.dll').write_bytes(b'changed DLL')
        with patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL') as load:
            with self.assertRaises(sm.LmuLiveUnavailable): sm.SharedMemorySource(sdk_dir=self.sdk).probe()
            load.assert_not_called()

    def test_an_unregistered_previous_source_is_not_trusted(self):
        with patch.object(sm,'_RETAINED_BUNDLES',{}),patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL') as load:
            with self.assertRaises(sm.LmuLiveUnavailable): sm.SharedMemorySource(sdk_dir=self.sdk).probe()
        load.assert_not_called()

    def test_explicit_old_source_copy_does_not_bypass_source_validation(self):
        manual=self.root/'manual';manual.mkdir()
        for name in ('manifest.json','lmu_native_bridge.dll'):
            (manual/name).write_bytes((self.legacy/name).read_bytes())
        with patch.object(sm,'_platform_check'),patch.object(ctypes,'CDLL') as load:
            with self.assertRaises(sm.LmuLiveUnavailable) as error:
                sm.SharedMemorySource(sdk_dir=self.sdk,build_dir=manual).probe()
        self.assertEqual(error.exception.code,'ABI_MISMATCH');load.assert_not_called()

    def test_explicit_build_prepares_current_source_without_editing_previous_bundle(self):
        vs=self.root/'VS';(vs/'VC/Auxiliary/Build').mkdir(parents=True)
        (vs/'VC/Auxiliary/Build/vcvars64.bat').write_text('synthetic')
        local=sm.build_artifact_dir(self.sdk)
        before=(self.legacy/'lmu_native_bridge.dll').read_bytes()
        def run(command,**kwargs):
            if command[0]=='cmd.exe':
                (local/'lmu_native_bridge.dll').write_bytes(b'newly compiled DLL')
                return SimpleNamespace(returncode=0,stdout=b'built',stderr=b'')
            return SimpleNamespace(stdout=str(vs))
        with patch.object(sm,'_platform_check'),patch.object(sm.subprocess,'run',side_effect=run) as compiler, \
             patch.object(sm.SharedMemorySource,'probe',return_value={'state':'READY'}):
            self.assertEqual(sm.build_native_bridge(sdk_dir=self.sdk)['state'],'READY')
        self.assertEqual(compiler.call_count,2)
        self.assertEqual((self.legacy/'lmu_native_bridge.dll').read_bytes(),before)
        manifest=json.loads((local/'manifest.json').read_text())
        self.assertEqual(manifest['source_sha256'],hashlib.sha256(sm.bridge_source_bytes()).hexdigest())
