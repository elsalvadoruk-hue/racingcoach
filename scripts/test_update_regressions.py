"""Offline update, overlay and log regressions. No app, installation or network."""
import csv
import gzip
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import launch_app
import make_patch
import make_release_assets
import read_timing_log
import read_traffic_log
import review_short_radio
import timing_log
import traffic_log


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


class LocalChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))

    def staged(self, built):
        import install_ui
        for module in (install_ui, launch_app):
            self.enterContext(patch.object(module, 'ROOT', self.root))
        self.enterContext(patch.object(launch_app, 'BUILD_DIR', self.root / 'build'))
        self.enterContext(patch('shutil.which', return_value=None))
        self.enterContext(patch('subprocess.run', side_effect=AssertionError))
        write(self.root / '.update/pending.json', json.dumps({'version': '3.0.0', 'has_build': built}))
        for name in ('iRacing_Backend/backend_api.py', 'src/view.js', 'build/index.html'):
            write(self.root / name, 'old')
            if built or not name.startswith('build/'):
                write(self.root / '.update/app' / name, 'new-3')

    def test_source_only_without_node_keeps_previous_install(self):
        self.staged(False)
        launch_app.apply_update()
        self.assertTrue((self.root / '.update/pending.json').exists())
        self.assertEqual((self.root / 'iRacing_Backend/backend_api.py').read_text(), 'old')
        self.assertEqual((self.root / 'build/index.html').read_text(), 'old')

    def installed(self):
        return [(self.root / name).read_text() for name in ('build/index.html', 'iRacing_Backend/backend_api.py', 'src/view.js')]

    def locked(self, *blocked):
        original, replaced = os.replace, []

        def replace(src, dst):
            relative = Path(dst).relative_to(self.root).as_posix()
            if relative in blocked and (relative != blocked[-1] or replaced.count(relative) or len(blocked) == 1):
                raise PermissionError('locked')
            original(src, dst)
            replaced.append(relative)
        return patch('os.replace', replace)

    def test_a_file_in_use_leaves_the_old_version_running(self):
        for name in ('build/index.html', 'src/view.js'):       # the first and the last file to be replaced
            with self.subTest(file=name):
                self.staged(True)
                with self.locked(name):
                    launch_app.apply_update()
                self.assertEqual(self.installed(), ['old'] * 3)
                self.assertFalse((self.root / '.update/applying').exists())
                self.assertTrue((self.root / '.update/pending.json').exists())
                self.assertEqual(list(self.root.rglob('*.update-tmp')), [])
                launch_app.apply_update()
                self.assertEqual(self.installed(), ['new-3'] * 3)
                self.assertEqual([p.name for p in (self.root / '.update').iterdir()], [])

    def test_a_mixed_version_that_cannot_go_back_blocks_the_start_until_retry(self):
        self.staged(True)
        with self.locked('src/view.js', 'build/index.html'), self.assertRaises(RuntimeError):
            launch_app.apply_update()                          # the new screen is in place and cannot be put back
        self.assertEqual(self.installed(), ['new-3', 'old', 'old'])
        self.assertTrue((self.root / '.update/pending.json').exists())
        launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-3'] * 3)
        self.assertFalse((self.root / '.update/pending.json').exists())

    def test_a_read_only_file_does_not_stop_the_update(self):
        self.staged(True)
        (self.root / 'src/view.js').chmod(0o444)
        launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-3'] * 3)

    def test_packages_are_installed_after_an_interrupted_update(self):
        lists = 'iRacing_Backend/requirements_core.txt'
        for marker in ('new', 'old'):                          # 'old': written by a version that kept only the number
            with self.subTest(marker=marker):
                self.staged(True)
                write(self.root / lists, 'fastapi==1')
                write(self.root / '.update/app' / lists, 'fastapi==2')
                original = os.replace

                def power_cut(src, dst):
                    if Path(dst) == self.root / 'src/view.js':
                        raise KeyboardInterrupt
                    original(src, dst)
                with patch('os.replace', power_cut), self.assertRaises(KeyboardInterrupt):
                    launch_app.apply_update()
                self.assertEqual((self.root / lists).read_text(), 'fastapi==2')
                if marker == 'old':
                    write(self.root / '.update/applying', '3.0.0')
                with patch.object(launch_app, 'install_packages') as packages:
                    launch_app.apply_update()
                packages.assert_called_once_with()

    def test_a_read_only_original_is_not_mixed_into_the_next_update(self):
        for attempt in ('new-2', 'new-3'):
            self.staged(True)
            for name in ('iRacing_Backend/backend_api.py', 'src/view.js', 'build/index.html'):
                write(self.root / '.update/app' / name, attempt)
                if attempt == 'new-3':
                    write(self.root / name, 'new-2')
            (self.root / 'iRacing_Backend/backend_api.py').chmod(0o444)
            if attempt == 'new-2':
                launch_app.apply_update()
                self.assertEqual(self.installed(), ['new-2'] * 3)
                self.assertEqual(list((self.root / '.update').iterdir()), [])
                (self.root / 'iRacing_Backend/backend_api.py').chmod(0o666)
        original = os.replace

        def power_cut(src, dst):                               # between the backup and its name
            if '.update/previous' in Path(dst).as_posix() and Path(dst).name == 'backend_api.py':
                raise KeyboardInterrupt
            original(src, dst)
        with patch('os.replace', power_cut), self.assertRaises(KeyboardInterrupt):
            launch_app.apply_update()
        with self.locked('src/view.js'):
            launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-2'] * 3)
        launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-3'] * 3)

    def test_going_back_removes_the_files_the_update_added(self):
        self.staged(True)
        added = 'releases/voice-9.9.9.json'
        write(self.root / '.update/app' / added, '{}')
        with self.locked('src/view.js'):
            launch_app.apply_update()
        self.assertEqual(self.installed(), ['old'] * 3)
        self.assertFalse((self.root / added).exists())
        self.assertFalse((self.root / '.update/applying').exists())
        with self.locked('src/view.js'), patch.object(Path, 'unlink', side_effect=PermissionError('locked')), \
                self.assertRaises((RuntimeError, PermissionError)):
            launch_app.apply_update()                          # it cannot be taken away: the old program must not start
        self.assertTrue((self.root / '.update/applying').exists())
        launch_app.apply_update()
        self.assertTrue((self.root / added).exists())

    def test_a_record_that_proves_nothing_keeps_blocking_and_reinstalls_packages(self):
        lists = 'iRacing_Backend/requirements_core.txt'
        for marker in ('3.0.0', json.dumps(dict(requirements={}, changed=[], added={}, backup='previous-1'))):
            self.staged(True)
            for name in (lists, 'iRacing_Backend/backend_api.py', 'build/index.html'):
                write(self.root / name, 'new-3')               # all replaced but the last one
                write(self.root / '.update/app' / name, 'new-3')
            write(self.root / '.update/applying', marker)
            for _ in range(2):
                with self.locked('src/view.js'), self.assertRaises(RuntimeError):
                    launch_app.apply_update()
            with patch.object(launch_app, 'install_packages') as packages:
                launch_app.apply_update()
            packages.assert_called_once_with()
            self.assertEqual(self.installed(), ['new-3'] * 3)

    def test_a_damaged_download_never_leaves_a_mixed_version(self):
        names = ('iRacing_Backend/backend_api.py', 'src/view.js', 'build/index.html')
        for damage in ('missing', 'empty'):
            for victim in names:
                for interrupted in (False, True):
                    with self.subTest(damage=damage, victim=victim, interrupted=interrupted):
                        self.staged(True)
                        write(self.root / '.update/pending.json', json.dumps({'version': '3.0.0', 'has_build': True, 'files': {
                            n: hashlib.sha256(b'new-3').hexdigest() for n in names}}))
                        original = os.replace

                        def power_cut(src, dst):
                            if Path(dst) == self.root / 'src/view.js':
                                raise KeyboardInterrupt
                            original(src, dst)
                        if interrupted:                        # screen and server are new, the last file is not
                            with patch('os.replace', power_cut), self.assertRaises(KeyboardInterrupt):
                                launch_app.apply_update()
                        file = self.root / '.update/app' / victim
                        file.unlink() if damage == 'missing' else file.write_bytes(b'')
                        launch_app.apply_update()
                        # A file that is in place already is not needed any more.
                        whole = ['new-3'] * 3 if interrupted and victim != 'src/view.js' else ['old'] * 3
                        self.assertEqual(self.installed(), whole)
                        self.assertEqual(list((self.root / '.update').iterdir()), [])
        self.staged(True)                                      # nothing proves the way back: stay blocked
        write(self.root / '.update/pending.json', json.dumps({'version': '3.0.0', 'has_build': True, 'files': {
            n: hashlib.sha256(b'new-3').hexdigest() for n in names}}))
        write(self.root / '.update/applying', '3.0.0')
        (self.root / '.update/app/src/view.js').unlink()
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                launch_app.apply_update()

    def hashed(self, built, files):
        self.staged(built)
        write(self.root / '.update/pending.json', json.dumps({'version': '3.0.0', 'has_build': built, 'files': {
            name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}}))

    def test_the_screen_is_never_built_from_a_damaged_source(self):
        files = {'iRacing_Backend/backend_api.py': 'new-3', 'src/view.js': 'new-3', 'src/same.js': 'same'}
        built_from = []

        def build(*, source_root):
            built_from.append((source_root / 'src/same.js').read_text() + (source_root / 'src/view.js').read_text())
            write(source_root / 'build/index.html', 'new-3')
            return 0
        for damage in ('', None):                              # cut off, missing
            for victim, expected in (('src/same.js', ['new-3'] * 3), ('src/view.js', ['old'] * 3)):
                with self.subTest(victim=victim, damage=damage), patch('install_ui.install', side_effect=build):
                    built_from.clear()
                    self.hashed(False, files)
                    write(self.root / 'src/same.js', 'same')   # the installed copy can stand in for this one
                    write(self.root / '.update/app/src/same.js', 'same')
                    file = self.root / '.update/app' / victim
                    file.unlink() if damage is None else file.write_text(damage)
                    launch_app.apply_update()
                    self.assertEqual(self.installed(), expected)
                    self.assertEqual(built_from, ['samenew-3'] if expected[0] == 'new-3' else [])
                    self.assertEqual((self.root / 'src/same.js').read_text(), 'same')
                    self.assertEqual(list((self.root / '.update').iterdir()), [])

    def test_a_failed_build_after_an_interruption_goes_back(self):
        files = {'iRacing_Backend/backend_api.py': 'new-3', 'src/view.js': 'new-3'}
        original = os.replace

        def power_cut(src, dst):
            if Path(dst) == self.root / 'src/view.js':
                raise KeyboardInterrupt
            original(src, dst)

        def build(*, source_root):
            write(source_root / 'build/index.html', 'new-3')
            return 0
        self.hashed(False, files)
        with patch('install_ui.install', side_effect=build), patch('os.replace', power_cut), self.assertRaises(KeyboardInterrupt):
            launch_app.apply_update()
        with patch('install_ui.install', return_value=1):
            launch_app.apply_update()                          # no network for npm: the old version runs, the update waits
        self.assertEqual(self.installed(), ['old'] * 3)
        self.assertTrue((self.root / '.update/pending.json').exists())
        with patch('install_ui.install', side_effect=build):
            launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-3'] * 3)

    def test_a_list_that_cannot_be_read_again_is_still_checked(self):
        files = {'iRacing_Backend/backend_api.py': 'new-3', 'src/view.js': 'new-3'}
        read = launch_app.app_update.read_pending

        def build(*, source_root):
            self.assertEqual((source_root / 'src/view.js').read_text(), 'new-3')
            write(source_root / 'build/index.html', 'new-3')
            return 0
        for built in (True, False):
            for missed in (1, 2, 3):                           # another program holds the list during this reading
                with self.subTest(built=built, missed=missed):
                    self.hashed(built, files | ({'build/index.html': 'new-3'} if built else {}))
                    (self.root / '.update/app/src/view.js').unlink()
                    calls = []

                    def reading(root):
                        calls.append(root)
                        return None if len(calls) == missed else read(root)
                    with patch.object(launch_app.app_update, 'read_pending', reading), \
                            patch('install_ui.install', side_effect=build):
                        launch_app.apply_update()
                    self.assertEqual(self.installed(), ['old'] * 3)

    def test_an_undeleted_old_screen_never_joins_a_new_download(self):
        def release(files):
            def download(_url, target, *_):
                with zipfile.ZipFile(target, 'w') as out:
                    for name, text in files.items():
                        out.writestr('top/' + name, text)
            with patch.object(launch_app.app_update, 'download', download):
                return launch_app.app_update.stage_app({'version': '3.0.0', 'tag': 'v3.0.0'}, self.root)
        source = {'iRacing_Backend/backend_api.py': 'APP_VERSION = "3.0.0"\n', 'src/view.js': 'new-3'}
        app = self.root / '.update/app'
        self.assertTrue(release(source | {'Build/index.html': 'old screen'})['has_build'])
        with patch('shutil.rmtree'):                           # nothing can be deleted
            pending = release(source)
        self.assertFalse(pending['has_build'])
        self.assertFalse((app / 'build').exists())
        with patch('shutil.rmtree'), patch('os.replace', side_effect=PermissionError('locked')), self.assertRaises(OSError):
            release(source)
        self.assertIsNone(launch_app.app_update.read_pending(self.root))
        release(source)
        self.assertEqual(sorted(p.name for p in (self.root / '.update').iterdir()), ['app', 'pending.json'])

    @unittest.skipUnless(os.name == 'nt', 'one folder for both spellings')
    def test_the_spelling_of_a_folder_is_no_damage(self):
        for victim in (None, 'src/WIDGETS/Same.js'):
            self.hashed(True, {'iRacing_Backend/backend_api.py': 'new-3', 'src/view.js': 'new-3', 'build/index.html': 'new-3',
                               'src/widgets/V.js': 'v', 'src/WIDGETS/Same.js': 'same'})
            for name, text in (('src/Widgets/V.js', 'v'), ('src/Widgets/Same.js', 'same')):
                write(self.root / '.update/app' / name, text)
            write(self.root / 'src/widgets/Same.js', 'same')
            if victim:
                write(self.root / '.update/app' / victim, '')
            launch_app.apply_update()
            self.assertEqual(self.installed(), ['new-3'] * 3)
            self.assertEqual([(self.root / 'src/widgets' / n).read_text() for n in ('V.js', 'Same.js')], ['v', 'same'])

    def test_a_server_without_its_packages_is_not_started(self):
        lists = 'iRacing_Backend/requirements_core.txt'
        for satisfied in (False, True):                        # whether the installed packages meet the new lists anyway
            self.staged(True)
            write(self.root / lists, 'fastapi==1')
            write(self.root / '.update/app' / lists, 'fastapi==2')
            offline = lambda command, **_: SimpleNamespace(returncode=0 if satisfied and '--no-index' in command else 1)
            for _ in range(2):
                with patch('subprocess.run', side_effect=offline):
                    launch_app.apply_update() if satisfied else self.assertRaises(RuntimeError, launch_app.apply_update)
                self.assertTrue(launch_app.packages_needed().exists())
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0)):
                launch_app.apply_update()
            self.assertEqual(list((self.root / '.update').iterdir()), [])

    def test_packages_are_never_forgotten(self):
        lists = 'iRacing_Backend/requirements_core.txt'

        def ready():
            self.staged(True)
            write(self.root / lists, 'fastapi==1')
            write(self.root / '.update/app' / lists, 'fastapi==2')
        ready()
        with patch.object(launch_app, 'install_packages', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            launch_app.apply_update()
        with patch.object(launch_app, 'install_packages') as packages, \
                patch.object(launch_app.app_update, 'clear_staged', side_effect=PermissionError('locked')):
            launch_app.apply_update()                          # the clean-up fails after the installation
        packages.assert_called_once_with()
        with patch.object(launch_app, 'install_packages') as packages:
            launch_app.apply_update()
        packages.assert_not_called()
        self.assertEqual(list((self.root / '.update').iterdir()), [])
        ready()
        codes = iter((1, 0, 0))                                # pip without a network, the check, then with one
        with patch('subprocess.run', side_effect=lambda *_, **__: SimpleNamespace(returncode=next(codes))):
            launch_app.apply_update()
            self.assertEqual([p.name for p in (self.root / '.update').iterdir()], ['packages-needed'])
            launch_app.apply_update()
        self.assertEqual(list((self.root / '.update').iterdir()), [])
        launch_app.apply_update()

    def test_a_build_lock_left_by_a_closed_window_is_cleared(self):
        self.staged(False)
        lock = self.root / '.update/app' / launch_app.BUILD_LOCK
        write(lock, 'token of a closed window')

        def build(*, source_root):
            self.assertFalse(lock.exists())
            write(source_root / 'build/index.html', 'new-3')
            return 0
        with patch('install_ui.install', side_effect=build) as install:
            launch_app.apply_update()
        self.assertEqual(self.installed(), ['new-3'] * 3)
        self.assertEqual(install.call_count, 1)                # no development tools here: the staged build is enough

    def test_a_source_installation_builds_its_own_screen_after_the_update(self):
        self.staged(False)
        (self.root / 'node_modules/react-scripts').mkdir(parents=True)
        with patch('install_ui.install', return_value=0) as install:
            launch_app.apply_update()
        self.assertEqual([c.kwargs['source_root'] for c in install.call_args_list], [self.root / '.update/app', self.root])

    def test_missing_retry_manifest_must_not_resume_a_partial_install(self):
        self.staged(True)
        write(self.root / '.update/applying', '3.0.0')
        (self.root / '.update/pending.json').unlink()
        with self.assertRaises(RuntimeError):
            launch_app.apply_update()

    def test_public_patch_delta(self):
        def files(version):
            return json.loads((make_patch.ROOT / 'releases' / f'voice-{version}.json').read_bytes())['files']
        for a, b in [('2.4.3', '2.5.0'), ('2.5.3', '2.5.6')]:
            with self.subTest(version=b):
                old, new = files(a), files(b)
                changed = {k: v for k, v in new.items() if v != old.get(k)}
                extra = {'data/reviewed_radio/review-selection.json': 'private',
                         'data/short_radio/notes.txt': 'private', 'data/reviewed_radio/clips/private.ogg': 'personal'}
                chosen = set(make_patch.choose(old, {**changed, **extra}, new))
                self.assertEqual(len(chosen & changed.keys()), len(changed))
                self.assertFalse(chosen & extra.keys())

    def test_manual_patch_excludes_unpublished_and_existing_personal_selection(self):
        manifest = 'data/reviewed_radio/manifest.json'
        old = {manifest: 'original'}
        files = {manifest: 'new', 'data/short_radio/pack/manifest.json': 'public',
                 'data/radio_audio/personal.mp3': 'private', 'data/spotter_audio/unlisted.mp3': 'private'}
        public = {manifest: 'new', 'data/short_radio/pack/manifest.json': 'public',
                  'data/radio_audio/personal.mp3': 'different'}
        self.assertEqual(make_patch.choose(old, files, public), ['data/short_radio/pack/manifest.json'])
        self.assertEqual(make_patch.choose(old, files, {}), [])

    def test_preview_creates_parent(self):
        write(self.root / 'scripts/short-radio-review.html', '__REVIEW_BOOTSTRAP__')
        store = SimpleNamespace(state=lambda: {}, _path=lambda name: self.root / name)
        with patch.object(review_short_radio, 'ROOT', self.root):
            review_short_radio.write_preview(store)
        self.assertTrue((self.root / 'output/radio-variation-rebuild-20261114/index.html').is_file())

    def test_preview_warning_does_not_report_selection_failure(self):
        store = Mock(directory=self.root / 'data/reviewed_radio')
        store.apply.return_value = {'selectedFiles': 1}
        with patch.object(review_short_radio, 'ROOT', self.root), patch.object(review_short_radio, 'write_preview', side_effect=PermissionError('locked')):
            result = review_short_radio.apply_selection(store, {})
        self.assertEqual(result, {'selectedFiles': 1, 'previewWarning': 'locked'})

    def test_click_through_error(self):
        from overlay_sample import OverlaySample
        class Var:
            def __init__(self, value=False):
                self.value = value
            def set(self, value):
                self.value = value
            def get(self):
                return self.value
        hud = OverlaySample.__new__(OverlaySample)
        hud.settings_fixed, hud.locked, hud.status = Var(), Var(), Var()
        hud.goal_key, hud.scene = Var('abs'), Var('during')
        hud.root, hud.background, hud.preferences, hud.native = Mock(), Mock(), Mock(), Mock()
        hud.appearance = lambda: {'fixed': hud.settings_fixed.get()}
        hud.refresh_fixed_controls, hud.draw, hud.sync_background = Mock(), Mock(), Mock()
        hud.managed, hud.hud_visible, hud.live_view = True, True, {}
        for mode in ('preview', 'live'):
            with self.subTest(mode=mode):
                hud.display_mode = mode
                hud.native.click_through.side_effect = [None, OSError('style failure'), None, None]
                hud.set_fixed(True) if mode == 'preview' else hud.toggle_lock()
                with redirect_stdout(io.StringIO()) as output:
                    hud.publish_state(1)
                packet = json.loads(output.getvalue())
                self.assertIn('style failure', hud.status.get())
                self.assertFalse(packet['state']['click_through'])
                self.assertTrue(packet['error'])

    def test_waiting_change_repaints(self):
        from overlay_presentation import CoachingPresentation
        from overlay_studio import defaults
        from overlay_studio_view import draw_coaching
        model, config = CoachingPresentation(), defaults()
        hud = SimpleNamespace(display_mode='live', scale_x=1, scale_y=1,
                              canvas=Mock(), background_canvas=Mock(), x=int, y=int,
                              font_at_pixels=lambda *args: SimpleNamespace(measure=len),
                              draw_footer_notice=Mock())
        for pit in (True, False):
            sample = dict(session_state=4, session_time=100+int(not pit)*.1, on_track=True, on_pit_road=pit,
                          is_replay=False, speed_mps=18, throttle=.9, steering_rad=.01,
                          brake=0, car_left_right=1, session_flags=0x10040000)
            packet = model.build(dict(connected=True, snapshot=sample), {}, config, 'practice')
            hud.live_view = dict(studio=config, studio_session='practice', dashboard={'presentation': packet})
            draw_coaching(hud)
        self.assertEqual(hud.canvas.delete.call_count, 2)

    def test_pit_and_missing_rows_break_even_short_interpolation(self):
        for gap in ('pit', 'missing', 'unknown'):
            with self.subTest(gap=gap):
                rows = []
                for t in range(3):
                    front = dict(idx=1, class_id=1, class_position=1, lap_completed=4,
                                 distance_pct=.1+.01*t, on_pit_road=t==1 and gap=='pit')
                    own = dict(idx=2, class_id=1, class_position=2, lap_completed=4,
                               distance_pct=.09+.01*t, on_pit_road=False)
                    if t == 1 and gap == 'unknown':
                        front['distance_pct'] = None
                    rows.append(dict(t=t, own=2, state=4, c=[own] if t==1 and gap=='missing' else [own, front]))
                output = self.root/'out.csv'
                source = self.log(timing_log.FORMAT, 2)
                with patch.object(timing_log, 'read', return_value=({}, rows)):
                    self.assertEqual(read_timing_log.main([str(source), '--csv', str(output)]), 0)
                with output.open(encoding='utf8', newline='') as handle:
                    self.assertEqual(list(csv.DictReader(handle))[-1]['measured'], '')

    def test_gap_across_missing_samples(self):
        self.assertIsNone(read_timing_log.time_at([(1, .1), (49.2, .5)], .35))
        self.assertAlmostEqual(read_timing_log.time_at([(1, .1), (2, .12)], .11), 1.5)

    def log(self, fmt, own):
        path = self.root / 'timing-1.jsonl.gz'
        with gzip.open(path, 'wt', encoding='utf8') as f:
            for row in [{'format': fmt}, {'state': 4, 't': 0, 'c': [], 'own': own}]:
                print(json.dumps(row), file=f)
        return path

    def test_log_directory(self):
        self.log(timing_log.FORMAT, 0)
        with patch.dict(os.environ, IRACING_TIMING_LOG_DIR=str(self.root)), patch.object(read_timing_log, 'ROOT', self.root):
            self.assertEqual(read_timing_log.main([]), 0)

    def test_csv_alias(self):
        for module, fmt, own in ((read_timing_log, timing_log.FORMAT, 0), (read_traffic_log, traffic_log.FORMAT, [])):
            with self.subTest(module=module):
                path = self.log(fmt, own)
                before = path.read_bytes()
                alias = self.root / (module.__name__ + '.csv')
                alias.hardlink_to(path)
                self.assertNotEqual(module.main([str(path), '--csv', str(alias)]), 0)
                self.assertEqual(before, path.read_bytes())

    def test_public_repack_reaches_audio_before_reading_real_clips(self):
        files = json.loads((make_patch.ROOT / 'releases/voice-2.8.0.json').read_bytes())['files']
        class ReadRequested(Exception):
            pass
        with self.assertRaises(ReadRequested):
            make_release_assets.make_voice('2.8.0', files, Mock(side_effect=ReadRequested), self.root, None)

    def test_repack_matching_legacy_alias_only(self):
        name = 'data/spotter_audio/test.mp3'
        legacy = name.replace('data/', 'iRacing_Backend/')
        digest = hashlib.sha256(b'fixture').hexdigest()
        info = make_release_assets.make_voice('2.8.0', {name: digest, legacy: digest}, lambda _: b'fixture', self.root, None)
        self.assertEqual((info['new_clips'], info['reused_clips']), (1, 0))
        with self.assertRaises(ValueError):
            make_release_assets.make_voice('2.8.0', {name: digest, legacy: 'different'}, Mock(), self.root, None)

    def test_empty_native_gate(self):
        from measure_corner_events import phase_summary, phase_gate
        files = [dict(file='fixture', sample_basis='NATIVE', phase_measurement=phase_summary([{'phases': None}]))]
        self.assertTrue(phase_gate(files)['stop'])
