"""The update patch: the program always, large parts only when new, the receiver's data never."""
import io
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import make_patch
import make_share_copy


def write(folder, files):
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


def lock_fixture(root):
    """Synthetic PE used only to exercise packaging, never loaded as code."""
    dll = bytearray(128)
    dll[:2] = b'MZ'
    struct.pack_into('<I', dll, 0x3c, 64)
    dll[64:68] = b'PE\0\0'
    struct.pack_into('<H', dll, 68, 0x8664)
    source = b'/* synthetic lock source */\n'
    write(root, {'iRacing_Backend/lmu_lock.c': source,
                 'iRacing_Backend/lmu_lock/lmu_lock.dll': bytes(dll),
                 'iRacing_Backend/lmu_lock/manifest.json': json.dumps({
                     'lock_version': 1, 'runtime': 'STATIC_MSVC',
                     'source_sha256': hashlib.sha256(source).hexdigest(),
                     'dll_sha256': hashlib.sha256(dll).hexdigest()})})


def copy(version, **changes):
    files = {
        "iRacing_Backend/backend_api.py": f'APP_VERSION = "{version}"\n',
        "iRacing_Backend/requirements_core.txt": "fastapi\n",
        "실행.bat": "@echo off\n",
        "build/index.html": "<html>one</html>",
        "build/track-maps/official/1/active.svg": "<svg>spa</svg>",
        "data/radio_audio/aaa.mp3": b"old clip",
        "data/spotter_audio/bbb.mp3": b"left",
        "data/corner-definitions.json": '{"shipped": true}',
        "data/pit-knowledge.json": '{"shipped": true}',
    }
    files.update(changes)
    return {name: text for name, text in files.items() if text is not None}


class PatchTests(unittest.TestCase):
    def test_optional_recognizer_manifest_ships_without_personal_json(self):
        with tempfile.TemporaryDirectory() as folder:
            root,out=Path(folder)/'source',Path(folder)/'share'
            manifest='[{"file":"model.int8.onnx","size":123,"sha256":"public-model-digest"}]'
            write(root,{'iRacing_Backend/local_speech_worker.py':'# worker',
                        'iRacing_Backend/sensevoice_model.json':manifest,
                        'iRacing_Backend/settings.json':'private',
                        'iRacing_Backend/gcp-key.json':'private'})
            with patch.object(make_share_copy,'bundled_bridge_files',return_value=[]):
                make_share_copy.copy_backend(root,out)
            self.assertEqual((out/'iRacing_Backend/sensevoice_model.json').read_text(),manifest)
            self.assertEqual(len(list((out/'iRacing_Backend').iterdir())),2)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        releases = patch.object(make_patch, "RELEASES", self.root / "releases")
        releases.start()
        self.addCleanup(releases.stop)
        self.old = self.root / "old"
        write(self.old, copy("1.0.0"))
        self.assertIsNotNone(make_patch.record(self.old))

    def make(self, **changes):
        new = self.root / "new"
        write(new, copy("1.0.1", **changes))
        if "data/radio_audio/ccc.mp3" in changes:
            public = {"data/radio_audio/ccc.mp3": hashlib.sha256(b"new clip").hexdigest()}
            write(new, {"releases/voice-1.0.1.json": json.dumps({"files": public})})
        (new / "패치 노트.txt").write_text("■ 1.0.1 (테스트)\n\n테스트 변경\n", encoding="utf-8")
        out, printed = self.root / "patch.zip", io.StringIO()
        with patch.object(sys, "argv", ["make_patch.py", "--from", "1.0.0", "--new", str(new), "--out", str(out)]), redirect_stdout(printed):
            code = make_patch.main()
        return code, (zipfile.ZipFile(out) if out.exists() else None), printed.getvalue()

    def test_the_program_always_goes_in_and_large_parts_only_when_new(self):
        code, archive, _ = self.make(**{
            "build/index.html": "<html>two</html>",
            "build/track-maps/official/2/active.svg": "<svg>monza</svg>",       # a new track map
            "data/radio_audio/ccc.mp3": b"new clip",                             # a new wording
            "data/corner-definitions.json": '{"shipped": "newer"}',              # ours changed too: still not sent
        })
        self.assertEqual(code, 0)
        names = set(archive.namelist())
        self.assertEqual(names, {"업데이트 안내.txt", "패치 노트.txt", "iRacing_Backend/backend_api.py", "iRacing_Backend/requirements_core.txt", "실행.bat",
                                 "build/index.html", "build/track-maps/official/2/active.svg", "data/radio_audio/ccc.mp3",
                                 "releases/voice-1.0.1.json"})
        self.assertEqual(archive.read("data/radio_audio/ccc.mp3"), b"new clip")
        note = archive.read("업데이트 안내.txt").decode("utf-8-sig")
        self.assertIn("1.0.0 → 1.0.1", note)
        self.assertIn("새로 추가된 음성 1개", note)
        self.assertIn("테스트 변경", note)
        self.assertNotIn("설치.bat을 한 번 더", note)

    def test_unzipping_it_over_a_used_copy_leaves_what_the_receiver_made(self):
        _, archive, _ = self.make(**{"data/radio_audio/ccc.mp3": b"new clip", "data/pit-knowledge.json": '{"shipped": "newer"}'})
        used = self.root / "used"
        write(used, copy("1.0.0", **{"data/corner-definitions.json": '{"mine": "confirmed turns"}', "data/pit-knowledge.json": '{"mine": "my stops"}',
                                    "data/settings.json": '{"telemetry_dirs": ["D:/laps"]}', "data/gcp-key.json": "{}", "data/iracing_tuner.sqlite3": b"records"}))
        archive.extractall(used)
        self.assertEqual(make_patch.version_of(used), "1.0.1")
        for name, kept in (("data/corner-definitions.json", '{"mine": "confirmed turns"}'), ("data/pit-knowledge.json", '{"mine": "my stops"}'),
                           ("data/settings.json", '{"telemetry_dirs": ["D:/laps"]}'), ("data/gcp-key.json", "{}"), ("data/iracing_tuner.sqlite3", "records")):
            self.assertEqual((used / name).read_text(encoding="utf-8"), kept, name)
        self.assertEqual((used / "data/radio_audio/aaa.mp3").read_bytes(), b"old clip")
        self.assertEqual((used / "data/radio_audio/ccc.mp3").read_bytes(), b"new clip")

    def test_private_corner_notes_are_excluded_from_patch_and_share_data(self):
        self.assertNotIn('corner-notes.json', make_share_copy.DATA_FILES)
        code, archive, _ = self.make(**{'data/corner-notes.json': '{"text": "private corner note"}'})
        self.assertEqual(code, 0)
        self.assertNotIn('data/corner-notes.json', archive.namelist())

    def test_contaminated_copy_cannot_publish_private_paths_or_hashes_in_release_records(self):
        name = 'data/personal-engineer/diagnostics/private-name.jsonl'
        code, archive, printed = self.make(**{name: 'private'})
        self.assertEqual(code, 1)
        self.assertIsNone(archive)
        self.assertNotIn('private-name', printed)
        self.assertFalse((make_patch.RELEASES / '1.0.1.json').exists())
        self.assertEqual((self.root / 'new' / name).read_bytes(), b'private')
        with self.assertRaisesRegex(ValueError, '개인 파일'):
            make_share_copy.zip_share(self.root / 'new')
        self.assertFalse((self.root / 'new.zip').exists())

    def test_changed_packages_and_removed_files_are_pointed_out(self):
        code, archive, printed = self.make(**{"iRacing_Backend/requirements_core.txt": "fastapi\nnewpackage\n", "실행.bat": None})
        self.assertEqual(code, 0)
        self.assertIn("설치.bat을 한 번 더 실행하세요", archive.read("업데이트 안내.txt").decode("utf-8-sig"))
        self.assertIn("없어진 파일 1개", printed)

    def test_the_same_version_or_an_unknown_one_is_refused(self):
        same = self.root / "same"
        write(same, copy("1.0.0"))
        for arguments in (["--from", "1.0.0", "--new", str(same)], ["--from", "0.9.0", "--new", str(same)]):
            with patch.object(sys, "argv", ["make_patch.py", *arguments, "--out", str(self.root / "no.zip")]), redirect_stdout(io.StringIO()):
                self.assertEqual(make_patch.main(), 1)
        self.assertFalse((self.root / "no.zip").exists())
        # The first record of a version is what people received: a later copy of the same version does not replace it.
        self.assertIsNone(make_patch.record(same))

    def test_a_new_version_without_a_patch_note_block_is_refused(self):
        new = self.root / "new-without-notes"
        write(new, copy("1.0.1"))
        (new / "패치 노트.txt").write_text("■ 1.0.0\n\n옛 변경\n", encoding="utf-8")
        out = self.root / "missing-notes.zip"
        with patch.object(sys, "argv", ["make_patch.py", "--from", "1.0.0", "--new", str(new), "--out", str(out)]), redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(make_patch.main(), 1)
        self.assertIn("패치 노트.txt에 1.0.1 블록이 없습니다", printed.getvalue())
        self.assertFalse(out.exists())


class ShareManifestTests(unittest.TestCase):
    def test_every_built_in_fallback_clip_is_approved_and_shared(self):
        import audit_git
        from live_damage import DAMAGE_AUDIO_FALLBACKS
        from builtin_radio import VOICES
        from radio_audio import _RANGE_CLIPS
        folder = 'iRacing_Backend/radio_fallbacks/'
        used = {f'{folder}{key}.ogg' for key in (*DAMAGE_AUDIO_FALLBACKS, *_RANGE_CLIPS.values(),
                                                 *('less_minute_' + voice.lower() for voice in VOICES['spotter'][1:]))}
        self.assertEqual(len(used), 18)
        root = make_share_copy.ROOT
        self.assertEqual({p for p in audit_git.BUNDLED_RADIO if p.startswith(folder)}, used)
        self.assertEqual({p for p in make_share_copy.backend_files(root) if p.startswith(folder)}, used)
        self.assertEqual({p.relative_to(root).as_posix() for p in (root / folder).iterdir()}, used)
        self.assertTrue(used <= set((root / '.gitignore').read_text('utf8').replace('!/', '').split()))
        self.assertEqual(set(make_patch.choose({}, {p: audit_git.BUNDLED_RADIO[p] for p in used})), used)
        for path in (*used, folder + 'private.ogg', folder + 'private.opus'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                make_patch.choose({}, {path: 'changed'})
            self.assertIn('forbidden path', audit_git.findings(path, b'changed'))
        ignored = subprocess.run(['git', 'check-ignore', '--no-index', folder + 'private.opus', folder + 'fill_zero.ogg'],
                                 cwd=root, capture_output=True, text=True)
        self.assertEqual(ignored.stdout.split(), [folder + 'private.opus'])

    def test_a_replaced_fallback_clip_stops_the_share(self):
        import audit_git
        folder = 'iRacing_Backend/radio_fallbacks/'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clips = {p: (make_share_copy.ROOT / p).read_bytes() for p in audit_git.BUNDLED_RADIO if p.startswith(folder)}
            write(root, {**clips, folder + 'private.ogg': b'x', 'iRacing_Backend/live_damage.py': b''})
            with patch.object(make_share_copy, 'bundled_bridge_files', lambda *_: []), \
                    patch.object(make_share_copy, 'tire_reader_files', lambda *_: []):
                self.assertEqual({p for p in make_share_copy.backend_files(root) if p.startswith(folder)}, set(clips))
                (root / folder / 'fill_zero.ogg').write_bytes(clips[folder + 'fill_zero.ogg'] + b'x')
                with self.assertRaises(ValueError):
                    make_share_copy.backend_files(root)

    def test_old_installation_files_and_private_data_cannot_enter_share_or_patch(self):
        stale = {'public/engineer-demo/A-short.mp3', 'build/ENGINEER-DEMO/LICENSE.txt',
                 'public/engineer-demo/notes.txt', 'build/engineer-models/cpu/test.bin',
                 'public/personal-engineer.json', 'src/personal-engineer/history.jsonl',
                 'src/components/PersonalEngineer.jsx', 'src/components/engineer/CornerMark.jsx',
                 'src/lib/engineerPlayer.js', 'src/usePersonalEngineer.js', 'scripts/engineer_previews.py',
                 'src/lib/radioOnset.js', 'src/lib/radioUsage.js', 'src/lib/radioOnset.test.js', 'src/lib/radioUsage.test.js',
                 'src/components/RadioButtonSettings.mark.test.jsx', 'scripts/drive_audit/engineer.py',
                 'iRacing_Backend/test_corner_mark_button.py', 'manual/개인-엔지니어.md', 'manual/개인-무전-확장-기획.md',
                 'iRacing_Backend/engineer_service.py', 'iRacing_Backend/test_engineer_service.py',
                 'iRacing_Backend/requirements_engineer.txt', 'data/personal-engineer.json',
                 'data/engineer-models/test.bin', 'data/personal-engineer/diagnostics/user.jsonl',
                 'public/race-radio/unpublished.ogg', 'build/private.opus', 'public/model.onnx'}
        valid = {'iRacing_Backend/race_engineer.py', 'iRacing_Backend/requirements_voice.txt',
                 'iRacing_Backend/test_engineer_variation.py', 'src/components/RadioButtonSettings.jsx',
                 'manual/개발-안내.md',
                 'src/data/officialTrackMaps.json', 'build/index.html', 'public/race-radio/index.html',
                 'scripts/audit_git.py', 'scripts/assets/podium-trophies.png'}
        self.assertIn('audit_git.py', make_share_copy.SCRIPTS)
        self.assertNotIn('engineer_previews.py', make_share_copy.SCRIPTS)
        self.assertEqual(set(make_patch.choose({}, dict.fromkeys(stale | valid, 'asset'), {})), valid)
        bad_manifest = {'data/radio_audio/engineer-models/profile.json': 'private'}
        self.assertEqual(make_patch.choose({}, bad_manifest, bad_manifest), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'
            out = Path(directory) / 'share'
            write(root, {**dict.fromkeys(stale, b'private'), **dict.fromkeys(valid, b'normal'),
                         'iRacing_Backend/backend_api.py': 'APP_VERSION = "3.0.0"\n'})
            with patch.object(make_share_copy, 'ROOT', root), \
                    patch.object(make_share_copy, 'SCRIPTS', ('audit_git.py',)), \
                    patch.object(make_share_copy, 'validate_share_inputs'), \
                    patch.object(make_share_copy, 'personal_markers', return_value={}), \
                    patch.object(make_share_copy.app_settings, 'data_dir', return_value=root / 'data'), \
                    patch('launch_app.build_is_current', return_value=True), \
                    patch.object(sys, 'argv', ['make_share_copy.py', '--no-audio', '--zip', '--out', str(out)]):
                self.assertEqual(make_share_copy.main(), 0)
            names = set(make_patch.listing(out))
            self.assertTrue(valid <= names)
            self.assertFalse(names & stale)
            with zipfile.ZipFile(out.with_suffix('.zip')) as archive:
                self.assertEqual(set(archive.namelist()), {'share/' + name for name in names})
            self.assertTrue(all((root / name).read_bytes() == b'private' for name in stale))

    def test_existing_share_with_retired_manual_cannot_be_zipped_or_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'old'
            write(folder, {'manual/개인-엔지니어.md': 'retired'})
            for operation in (make_share_copy.zip_share, make_patch.listing):
                with self.assertRaisesRegex(ValueError, '이전 버전'):
                    operation(folder)
            self.assertFalse(folder.with_suffix('.zip').exists())

    def test_install_instructions_retain_stock_radio_and_local_questions(self):
        guide = make_share_copy.FIRST_RUN
        installer = (make_share_copy.ROOT / '설치.bat').read_text(encoding='utf-8')
        self.assertNotIn('개인 엔지니어', guide)
        self.assertNotIn('personal engineer', installer.casefold())
        self.assertIn('엔지니어 자동 안내', guide)
        self.assertIn('한국어 로컬 질문', guide)
        self.assertIn('requirements_core.txt', installer)
        self.assertIn('requirements_voice.txt', installer)

    def test_lock_files_are_required_and_each_hash_is_checked_before_copy(self):
        for name in ('lmu_lock.c', 'lmu_lock/lmu_lock.dll', 'lmu_lock/manifest.json'):
            for missing in (True, False):
                with self.subTest(name=name, missing=missing), tempfile.TemporaryDirectory() as folder:
                    root = Path(folder)
                    write(root, {'iRacing_Backend/lmu_shared_memory.py': '# source'})
                    lock_fixture(root)
                    path = root / 'iRacing_Backend' / name
                    if missing:
                        path.unlink()
                    else:
                        path.write_bytes(b'changed')
                    with self.assertRaisesRegex(ValueError, 'LMU'), patch('lmu_shared_memory.validate_bundled_bridges') as old:
                        make_share_copy.copy_backend(root, root / 'out')
                    old.assert_not_called()
                    self.assertFalse((root / 'out').exists())

    def test_backend_share_holds_bridge_source_and_only_verified_bundle_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root, out = Path(folder) / "source", Path(folder) / "share"
            bundle = root / "iRacing_Backend" / "lmu_bridges" / ("bridge-" + "a" * 24)
            relative = bundle.relative_to(root).as_posix()
            write(root, {
                "iRacing_Backend/lmu_native_bridge.cpp": "// redistributable source",
                "iRacing_Backend/lmu_shared_memory.py": "# transport",
                "iRacing_Backend/gcp-key.json": "private key",
                relative + "/manifest.json": "{}",
                relative + "/lmu_native_bridge.dll": b"MZprebuilt",
                "logs/lmu-native/build.log": "private compiler paths",
            })
            lock_fixture(root)
            with patch("lmu_shared_memory.validate_bundled_bridges", return_value=[bundle]):
                make_share_copy.copy_backend(root, out)
            self.assertEqual(sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()), sorted([
                "iRacing_Backend/lmu_native_bridge.cpp", "iRacing_Backend/lmu_shared_memory.py",
                relative + "/manifest.json", relative + "/lmu_native_bridge.dll",
                "iRacing_Backend/lmu_lock.c", "iRacing_Backend/lmu_lock/lmu_lock.dll", "iRacing_Backend/lmu_lock/manifest.json",
            ]))
            with patch("lmu_shared_memory.validate_bundled_bridges", side_effect=ValueError("invalid bundle")):
                with self.assertRaisesRegex(ValueError, "invalid bundle"):
                    make_share_copy.copy_backend(root, Path(folder) / "invalid")
            self.assertFalse((Path(folder) / "invalid").exists())

    def test_a_new_overlay_import_cannot_be_left_out_of_the_share(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in make_share_copy.REQUIRED_OVERLAY_SCRIPTS:
                write(root, {"scripts/" + name: ""})
            write(root, {"scripts/overlay_sample.py": "from overlay_future import FutureRenderer\n",
                         "scripts/overlay_future.py": "class FutureRenderer: pass\n",
                         "iRacing_Backend/requirements_core.txt": "Pillow>=11,<13\n"})
            with patch.object(make_share_copy, "ROOT", root):
                with self.assertRaisesRegex(RuntimeError, "overlay_future.py"):
                    make_share_copy.validate_share_inputs()

    def test_overlay_runtime_scripts_are_in_the_share_allowlist(self):
        make_share_copy.validate_share_inputs()
        expected = {"overlay_sample.py", "overlay_trace.py", "overlay_celebration.py", "overlay_demo_data.py"}
        self.assertTrue(expected.issubset(set(make_share_copy.SCRIPTS)))
        for name in expected:
            self.assertTrue((make_share_copy.ROOT / "scripts" / name).is_file(), name)

    def test_result_renderer_and_trophies_survive_sharing_and_update_selection(self):
        self.assertIn('overlay_race_result.py',make_share_copy.SCRIPTS)
        asset='scripts/assets/podium-trophies.png'
        self.assertTrue((make_share_copy.ROOT/asset).is_file())
        self.assertIn(asset,make_patch.choose({}, {asset:'synthetic-hash'}))
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(make_share_copy,'ROOT',Path(directory)), \
                patch.object(make_share_copy,'overlay_runtime_scripts',return_value=set()), \
                patch.object(make_share_copy,'root_bat_scripts',return_value=set()):
            with self.assertRaisesRegex(RuntimeError,'트로피 이미지'):
                make_share_copy.validate_share_inputs()

    def test_overlay_dependency_is_installed_by_the_normal_installer(self):
        requirements = (make_share_copy.ROOT / "iRacing_Backend" / "requirements_core.txt").read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(line.strip().lower().startswith("pillow") for line in requirements))

    def test_additional_tire_overlay_modules_and_verified_references_survive_sharing(self):
        root=make_share_copy.ROOT
        files=make_share_copy.tire_reader_files(root)
        self.assertIn('iRacing_Backend/tire_reader/positions.py',files)
        self.assertIn('iRacing_Backend/tire_reader/coaching.py',files)
        for module in ('glyphs','digit_model','pressure_floor','pressure_jump','recent_observations'):
            self.assertIn(f'iRacing_Backend/tire_reader/{module}.py',files)
        self.assertEqual(len([name for name in files if name.endswith(('.png','.jpg'))]),13)
        self.assertIn('tire_overlay.py',make_share_copy.SCRIPTS)
        self.assertNotIn('ensure_ocr_language.py',make_share_copy.root_bat_scripts())
        with tempfile.TemporaryDirectory() as directory:
            out=Path(directory)
            make_share_copy.copy_backend(root,out)
            for name in files:
                self.assertEqual((out/name).read_bytes(),(root/name).read_bytes())
            self.assertFalse(list(out.rglob('__pycache__')))
        requirements=(root/'iRacing_Backend/requirements_core.txt').read_text(encoding='utf-8')
        self.assertIn('-r requirements_tire_ocr.txt',requirements)

    def test_tire_reference_image_corruption_prevents_packaging(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            package=root/'iRacing_Backend/tire_reader/samples/gt3_dash'
            package.mkdir(parents=True)
            (root/'iRacing_Backend/tire_overlay_control.py').write_text('')
            (package/'sources.json').write_text(json.dumps({'vehicles':[
                {'reference':'sample.png','image_sha256':'0'*64} for _ in range(13)]}))
            (package/'sample.png').write_bytes(b'synthetic-damaged')
            with self.assertRaisesRegex(ValueError,'해시'):
                make_share_copy.tire_reader_files(root)


    def test_the_python_picker_the_bat_files_call_is_in_the_share(self):
        self.assertIn("find_python.bat", make_share_copy.root_bat_scripts())
        self.assertIn("find_python.bat", make_share_copy.SCRIPTS)
        installer = (make_share_copy.ROOT / "설치.bat").read_text(encoding="utf-8")
        self.assertIn("py install 3.12", installer)

    def test_a_script_a_bat_file_calls_cannot_be_left_out_of_the_share(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write(root, {"실행.bat": 'call "scripts\\pick_future.bat"\r\n', "scripts/pick_future.bat": "@echo off\r\n"})
            with patch.object(make_share_copy, "ROOT", root):
                with self.assertRaisesRegex(RuntimeError, "pick_future.bat"):
                    make_share_copy.validate_share_inputs()


    def test_the_full_installer_zip_holds_the_folder_and_stores_clips(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "iracing-coach-9.9.9"
            write(out, {"실행.bat": "@echo off", "data/radio_audio/a.mp3": b"ID3clip", "README.md": "x" * 2000})
            archive = make_share_copy.zip_share(out)
            self.assertEqual(archive.name, "iracing-coach-9.9.9.zip")
            with zipfile.ZipFile(archive) as opened:
                self.assertEqual(sorted(opened.namelist()), ["iracing-coach-9.9.9/README.md", "iracing-coach-9.9.9/data/radio_audio/a.mp3",
                                                             "iracing-coach-9.9.9/실행.bat"])
                self.assertEqual(opened.getinfo("iracing-coach-9.9.9/data/radio_audio/a.mp3").compress_type, zipfile.ZIP_STORED)
                self.assertEqual(opened.read("iracing-coach-9.9.9/data/radio_audio/a.mp3"), b"ID3clip")
            self.assertFalse(archive.with_name(archive.name + ".part").exists())

if __name__ == "__main__":
    unittest.main()
