"""Release files for the in-app updater, made from temporary clips and a temporary repository."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import struct
import tempfile
import tarfile
import unittest
from unittest.mock import patch
import zipfile

import make_release_assets


class VoicePieceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        (self.base / "clips").mkdir()

    def clips(self, contents):
        for name, data in contents.items():
            (self.base / "clips" / name).write_bytes(data)
        return {f"data/radio_audio/{name}": hashlib.sha256(data).hexdigest() for name, data in contents.items()}

    def read(self, path):
        return (self.base / "clips" / path.rsplit("/", 1)[1]).read_bytes()

    def test_pieces_are_named_by_content_and_reused_by_the_next_version(self):
        first = self.clips({"a.mp3": b"a" * 60, "b.mp3": b"b" * 60, "c.mp3": b"c" * 60})
        summary = make_release_assets.make_voice("1.4.0", first, self.read, self.base / "v1", None, chunk_bytes=100)
        self.assertEqual((summary["new_clips"], len(summary["new_pieces"])), (3, 3))
        listing = json.loads((self.base / "v1" / "voice-chunks-1.4.0.json").read_text(encoding="utf-8"))
        self.assertEqual(listing, json.loads((self.base / "v1" / "voice-chunks-latest.json").read_text(encoding="utf-8")))
        for path, (sha, size, piece) in listing["files"].items():
            self.assertRegex(piece, r"^voice-1\.4\.0-[0-9a-f]{12}\.zip$")
            with zipfile.ZipFile(self.base / "v1" / piece) as archive:
                self.assertEqual(hashlib.sha256(archive.read(path)).hexdigest(), sha)
            self.assertEqual(listing["chunks"][piece]["sha256"][:12], piece[len("voice-1.4.0-"):-len(".zip")])

        second = {**first, **self.clips({"b.mp3": b"B" * 60, "d.mp3": b"d" * 10})}
        summary = make_release_assets.make_voice("1.5.0", second, self.read, self.base / "v2", listing, chunk_bytes=100)
        self.assertEqual((summary["new_clips"], summary["reused_clips"], len(summary["new_pieces"])), (2, 2, 1))
        updated = json.loads((self.base / "v2" / "voice-chunks-1.5.0.json").read_text(encoding="utf-8"))
        self.assertEqual(updated["files"]["data/radio_audio/a.mp3"], listing["files"]["data/radio_audio/a.mp3"])
        self.assertEqual(updated["files"]["data/radio_audio/b.mp3"][2], updated["files"]["data/radio_audio/d.mp3"][2])
        self.assertEqual(set(updated["chunks"]), {entry[2] for entry in updated["files"].values()})

    def test_a_clip_that_differs_from_the_list_stops_the_build(self):
        files = self.clips({"a.mp3": b"a"})
        (self.base / "clips" / "a.mp3").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "a.mp3"):
            make_release_assets.make_voice("1.4.0", files, self.read, self.base / "out", None)

    def test_new_voice_paths_must_match_the_app_download_folders(self):
        for path in ('iRacing_Backend/spotter_audio/blue.mp3', 'data/unknown/blue.mp3',
                     'data/radio_audio/model.onnx', 'data/short_radio/engineer-models/profile.json'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, '음성 경로'):
                make_release_assets.make_voice('2.6.4', {path: 'x'}, self.read, self.base / 'out', None)
        self.assertFalse((self.base / 'out').exists())

    def test_already_published_263_entries_are_preserved_without_repacking(self):
        path = 'iRacing_Backend/spotter_audio/blue.mp3'
        previous = {'format': make_release_assets.app_update.VOICE_FORMAT,
                    'files': {path: ['hash', 123, 'published.zip']},
                    'chunks': {'published.zip': {'sha256': 'chunkhash', 'bytes': 321}}}
        result = make_release_assets.make_voice('2.6.4', {path: 'hash'}, self.read, self.base / 'out', previous)
        self.assertEqual(result['new_clips'], 0)
        listing = json.loads((self.base / 'out/voice-chunks-2.6.4.json').read_bytes())
        self.assertEqual(listing['files'], previous['files'])
        self.assertEqual(listing['chunks'], previous['chunks'])


class AppAssetTests(unittest.TestCase):
    def test_missing_local_modules_and_package_initializers_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backend = root / 'iRacing_Backend'
            package = backend / 'recovery'
            package.mkdir(parents=True)
            (backend / 'main.py').write_text('import json\nfrom recovery import clip\n', encoding='utf8')
            (package / '__init__.py').write_text('', encoding='utf8')
            (package / 'clip.py').write_text('from .helper import text\n', encoding='utf8')
            (package / 'helper.py').write_text('text = "prepared"\n', encoding='utf8')
            names = ['iRacing_Backend/main.py', 'iRacing_Backend/recovery/clip.py']
            with self.assertRaisesRegex(ValueError, '__init__.py.*helper.py'):
                make_release_assets.check_local_python_dependencies(root, names)
            names += ['iRacing_Backend/recovery/__init__.py', 'iRacing_Backend/recovery/helper.py']
            make_release_assets.check_local_python_dependencies(root, names)

    def test_untracked_import_stops_even_dirty_build_without_replacing_existing_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'iRacing_Backend').mkdir()
            main = root / 'iRacing_Backend/backend_api.py'
            main.write_text('APP_VERSION = "1.5.0"\n', encoding='utf8')
            (root / 'package.json').write_text('{"version":"1.5.0"}', encoding='utf8')
            (root / 'build').mkdir()
            (root / 'build/index.html').write_text('<html>', encoding='utf8')
            run = lambda *args: subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)
            run('init', '-q'); run('add', 'iRacing_Backend/backend_api.py', 'package.json')
            with patch('launch_app.build_is_current', return_value=True):
                target = make_release_assets.make_app(root, root / 'out', allow_dirty=True)
                original = target.read_bytes()
                main.write_text('APP_VERSION = "1.5.0"\nimport recovery\n', encoding='utf8')
                (root / 'iRacing_Backend/recovery.py').write_text('TEXT = "ready"\n', encoding='utf8')
                with self.assertRaisesRegex(ValueError, 'recovery.py'):
                    make_release_assets.make_app(root, root / 'out', allow_dirty=True)
                self.assertEqual(target.read_bytes(), original)
                run('add', 'iRacing_Backend/recovery.py')
                target = make_release_assets.make_app(root, root / 'out', allow_dirty=True)
                with zipfile.ZipFile(target) as archive:
                    self.assertIn('racingcoach-1.5.0/iRacing_Backend/recovery.py', archive.namelist())

    def test_app_zip_validates_and_includes_the_prebuilt_bridge(self):
        import lmu_shared_memory
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backend = root / "iRacing_Backend"
            backend.mkdir()
            (backend / "backend_api.py").write_text('APP_VERSION = "2.0.1"\n', encoding="utf-8")
            (backend / "lmu_shared_memory.py").write_text("# bundle support\n", encoding="utf-8")
            from test_make_patch import lock_fixture
            lock_fixture(root)
            source = lmu_shared_memory.bridge_source_bytes()
            (backend / "lmu_native_bridge.cpp").write_bytes(source)
            fingerprint = "a" * 64
            identity = hashlib.sha256(source + fingerprint.encode("ascii")).hexdigest()[:24]
            bundle = backend / "lmu_bridges" / ("bridge-" + identity)
            bundle.mkdir(parents=True)
            dll = bytearray(128)
            dll[:2] = b"MZ"
            struct.pack_into("<I", dll, 0x3c, 64)
            dll[64:68] = b"PE\0\0"
            struct.pack_into("<H", dll, 68, 0x8664)
            (bundle / "lmu_native_bridge.dll").write_bytes(dll)
            (bundle / "manifest.json").write_text(json.dumps({
                "header_fingerprint": fingerprint, "source_sha256": hashlib.sha256(source).hexdigest(),
                "dll_sha256": hashlib.sha256(dll).hexdigest(), "bridge_version": 1, "runtime": "STATIC_MSVC",
            }), encoding="utf-8")
            (root / "package.json").write_text('{"version":"2.0.1"}', encoding="utf-8")
            (root / "build").mkdir()
            (root / "build" / "index.html").write_text("<html>", encoding="utf-8")
            run = lambda *args: subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
            run("init", "-q")
            run("add", "iRacing_Backend", "package.json")
            run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
            with patch("launch_app.build_is_current", return_value=True):
                target = make_release_assets.make_app(root, root / "out")
                with zipfile.ZipFile(target) as archive:
                    member = "racingcoach-2.0.1/" + (bundle / "lmu_native_bridge.dll").relative_to(root).as_posix()
                    self.assertEqual(archive.read(member), dll)
                    self.assertIn('racingcoach-2.0.1/iRacing_Backend/lmu_lock/lmu_lock.dll', archive.namelist())
                (bundle / "lmu_native_bridge.dll").write_bytes(b"damaged")
                with self.assertRaisesRegex(ValueError, "LMU"):
                    make_release_assets.make_app(root, root / "bad", allow_dirty=True)
                self.assertFalse((root / "bad").exists())

    def test_app_zip_holds_committed_files_and_the_built_screen(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "iRacing_Backend").mkdir()
            (root / "iRacing_Backend" / "backend_api.py").write_text('APP_VERSION = "1.5.0"\n', encoding="utf-8")
            (root / "package.json").write_text('{"version": "1.5.0"}', encoding="utf-8")
            (root / "notes.txt").write_text("not committed", encoding="utf-8")
            (root / "build").mkdir()
            (root / "build" / "index.html").write_text("<html>", encoding="utf-8")
            run = lambda *args: subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
            run("init", "-q")
            run("add", "iRacing_Backend/backend_api.py", "package.json")
            run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
            with patch("launch_app.build_is_current", return_value=True):
                target = make_release_assets.make_app(root, root / "out")
                self.assertEqual(target.name, "racingcoach-app-1.5.0.zip")
                with zipfile.ZipFile(target) as archive:
                    self.assertEqual(sorted(archive.namelist()), ["racingcoach-1.5.0/build/index.html",
                                                                  "racingcoach-1.5.0/iRacing_Backend/backend_api.py",
                                                                  "racingcoach-1.5.0/package.json"])
                (root / "package.json").write_text('{"version": "1.4.1"}', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "1.4.1"):
                    make_release_assets.make_app(root, root / "out")
                (root / "package.json").write_text('{"version": "1.5.0" }', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "커밋"):
                    make_release_assets.make_app(root, root / "out")


class RuntimeAssetTests(unittest.TestCase):
    def test_app_and_setup_exclude_retired_files_and_reject_replaced_stock_audio(self):
        import audit_git
        from test_make_patch import write
        root = self.root
        stock = next(iter(audit_git.BUNDLED_RADIO))
        normal = {'iRacing_Backend/backend_api.py': 'APP_VERSION = "3.0.0"\n',
                  'iRacing_Backend/race_engineer.py': '# race radio\n',
                  'iRacing_Backend/test_engineer_variation.py': 'laps = []\n',
                  'iRacing_Backend/test_control_recommendations.py': 'from test_engineer_variation import laps\n',
                  'src/components/RadioButtonSettings.jsx': '// radio controls\n',
                  'scripts/drive_audit/races.py': '# race audit\n',
                  'package.json': '{"version":"3.0.0"}', stock: (audit_git.ROOT / stock).read_bytes()}
        stale = ['iRacing_Backend/engineer_service.py', 'iRacing_Backend/requirements_engineer.txt',
                 'iRacing_Backend/test_corner_mark_button.py', 'scripts/drive_audit/engineer.py',
                 'src/lib/radioOnset.js', 'src/lib/radioUsage.js', 'src/lib/radioOnset.test.js', 'src/lib/radioUsage.test.js',
                 'src/components/RadioButtonSettings.mark.test.jsx', 'manual/개인-엔지니어.md', 'manual/개인-무전-확장-기획.md',
                 'scripts/engineer_previews.py', 'public/engineer-demo/A-short.mp3',
                 'data/personal-engineer.json', 'public/engineer-models/profile.json']
        write(root, {**normal, **dict.fromkeys(stale, b'private'), 'build/index.html': 'screen',
                     'build/engineer-demo/LICENSE.txt': 'old', 'build/engineer-demo/extra.wav': b'private',
                     'build/personal-engineer/history.jsonl': 'private', 'build/model.onnx': b'private'})
        runtime = self.archive(), {'extracted_bytes': len(self.names)}
        with patch('launch_app.build_is_current', return_value=True), \
                patch.object(make_release_assets, 'git_files', return_value=[*normal, *stale]), \
                patch.object(make_release_assets, 'runtime_archive', return_value=runtime), \
                patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='')):
            setup = make_release_assets.make_setup(root, root / 'out')
            for path in (setup, root / 'out/racingcoach-app-3.0.0.zip'):
                with zipfile.ZipFile(path) as archive:
                    self.assertEqual({n for n in archive.namelist() if '/runtime/' not in n},
                                     {'racingcoach-3.0.0/' + name for name in (*normal, 'build/index.html')})
            (root / stock).write_bytes(b'private')
            with self.assertRaisesRegex(ValueError, '내장 안내'):
                make_release_assets.make_app(root, root / 'bad')
            self.assertFalse((root / 'bad').exists())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.names = ['python/python.exe', 'python/DLLs/_tkinter.pyd', 'python/DLLs/_ssl.pyd',
                      'python/DLLs/_sqlite3.pyd', 'python/DLLs/_ctypes.pyd', 'python/LICENSE.txt',
                      'python/Lib/site-packages/pip/__init__.py', 'python/tcl/tk8.6/license.terms']

    def archive(self, extra=()):
        path = self.root / 'test.tar.gz'
        with tarfile.open(path, 'w:gz') as archive:
            for name in self.names:
                entry = tarfile.TarInfo(name)
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b'x'))
            for entry in extra:
                archive.addfile(entry, io.BytesIO(b''))
        return path

    def test_runtime_paths_links_windows_aliases_and_case_collisions_are_rejected_before_writing(self):
        for name in ('../escape', '/absolute', 'python/../escape', 'python/C:/escape',
                     'python\\escape', 'python/NUL.txt', 'python/name.', 'python//empty', 'Python/python.exe',
                     'python/PYTHON.exe'):
            with self.subTest(name=name):
                entry = tarfile.TarInfo(name)
                packed = self.archive([entry])
                with self.assertRaises(ValueError):
                    make_release_assets.extract_runtime(packed, self.root/'out', {'extracted_bytes': len(self.names)})
                self.assertFalse((self.root/'out').exists())
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            entry = tarfile.TarInfo('python/link')
            entry.type, entry.linkname = kind, '../escape'
            with self.assertRaises(ValueError):
                make_release_assets.extract_runtime(self.archive([entry]), self.root/'out', {'extracted_bytes': len(self.names)})

    def test_setup_includes_entire_runtime_and_licenses_but_app_zip_omits_runtime(self):
        archive = self.archive()
        spec = {'extracted_bytes': len(self.names)}
        (self.root/'iRacing_Backend').mkdir()
        (self.root/'iRacing_Backend/backend_api.py').write_text('APP_VERSION = "2.0.3"\n')
        (self.root/'package.json').write_text('{"version":"2.0.3"}')
        (self.root/'build').mkdir()
        (self.root/'build/index.html').write_text('<html>')
        for prefix in ('public', 'build'):
            review = self.root / prefix / 'race-radio'
            review.mkdir(parents=True)
            (review/'index.html').write_text('<html>')
            (review/'stale.MP3').write_bytes(b'stale preview')
            (review/'candidate.ogg').write_bytes(b'separate voice clip')
        (self.root/'runtime').mkdir()
        (self.root/'runtime/local.exe').write_bytes(b'never update this')
        for args in (('init','-q'), ('add','.'), ('-c','user.name=test','-c','user.email=test@example.com','commit','-qm','fixture')):
            subprocess.run(['git',*args],cwd=self.root,capture_output=True,check=True)
        with patch('launch_app.build_is_current', return_value=True), \
                patch.object(make_release_assets,'runtime_archive',return_value=(archive,spec)):
            setup = make_release_assets.make_setup(self.root,self.root/'out')
        with zipfile.ZipFile(self.root/'out/racingcoach-app-2.0.3.zip') as app:
            self.assertFalse(any('/runtime/' in n.lower() for n in app.namelist()))
            app_names = app.namelist()
            self.assertEqual(sum(n.endswith('/race-radio/index.html') for n in app_names), 2)
            self.assertFalse(any(n.lower().endswith(('.mp3', '.ogg')) for n in app_names))
        with zipfile.ZipFile(setup) as packed:
            self.assertFalse(any(n.lower().endswith(('.mp3', '.ogg')) for n in packed.namelist()))
            for name in self.names:
                self.assertEqual(packed.read('racingcoach-2.0.3/runtime/'+name), b'x')
            self.assertTrue(set(app_names) <= set(packed.namelist()))

    def test_cached_runtime_is_size_and_hash_checked_on_every_use(self):
        version, release = '3.12.15','20261021'
        name = f'cpython-{version}+{release}-x86_64-pc-windows-msvc-install_only.tar.gz'
        spec = {'version': version, 'release': release,
                'url': 'https://github.com/astral-sh/python-build-standalone/releases/download/'+release+'/'+name,
                'bytes': 4, 'sha256': hashlib.sha256(b'good').hexdigest()}
        (self.root/'scripts').mkdir()
        (self.root/'scripts/python_runtime.json').write_text(json.dumps(spec))
        cache = self.root/'share/python-runtime'
        cache.mkdir(parents=True)
        path = cache/name
        path.write_bytes(b'good')
        with patch('urllib.request.urlopen',side_effect=AssertionError('must use cache')):
            self.assertEqual(make_release_assets.runtime_archive(self.root)[0],path)
            path.write_bytes(b'evil')
            with self.assertRaisesRegex(ValueError,'hash/size'):
                make_release_assets.runtime_archive(self.root)


if __name__ == "__main__":
    unittest.main()
