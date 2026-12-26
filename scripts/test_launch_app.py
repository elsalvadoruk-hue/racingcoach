"""Launcher lifecycle checks without starting the real API or accessing personal data."""
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import launch_app


class ScreenCacheTests(unittest.TestCase):
    def test_rollback_always_serves_current_document_but_assets_still_revalidate(self):
        from functools import partial
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from serve_ui import ScreenHandler
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / 'index.html'
            index.write_bytes(b'newer-screen')
            (root / 'main.12345678.js').write_bytes(b'script')
            server = ThreadingHTTPServer(('127.0.0.1', 0), partial(ScreenHandler, directory=folder))
            self.addCleanup(server.server_close)
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(server.shutdown)

            def request(path, headers=None):
                client = HTTPConnection(*server.server_address, timeout=2)
                try:
                    client.request('GET', path, headers=headers or {})
                    response = client.getresponse()
                    return response.status, response.headers, response.read()
                finally:
                    client.close()

            _, cached, _ = request('/')
            index.write_bytes(b'restored-screen')
            os.utime(index, (1000, 1000))
            conditional = {'If-Modified-Since': cached['Last-Modified']}
            for path in ('/', '/?launch=123', '/index.html?v=2', '/history?x=3'):
                with self.subTest(path=path):
                    status, headers, data = request(path, conditional)
                    self.assertEqual((status, data), (200, b'restored-screen'))
                    self.assertIn('no-store', headers['Cache-Control'])
            _, asset, _ = request('/main.12345678.js')
            self.assertEqual(request('/main.12345678.js', {'If-Modified-Since': asset['Last-Modified']})[0], 304)
            with patch.object(ScreenHandler, 'log_message'):
                self.assertEqual(request('/main.missing.js')[0], 404)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        log_dir = patch.object(launch_app, 'LOG_DIR', Path(temporary.name))
        log_dir.start()
        self.addCleanup(log_dir.stop)

    def test_existing_app_is_reused_without_launching_or_stopping_processes(self):
        with patch.object(launch_app, "port_busy", return_value=True), \
             patch.object(launch_app, "api_ready", return_value=True), \
             patch.object(launch_app, "require_current_api"), \
             patch.object(launch_app, "ui_ready", return_value=True), \
             patch.object(launch_app.subprocess, "Popen") as spawn, \
             patch.object(launch_app, "stop_process") as stop, \
             patch.object(launch_app.webbrowser, "open", return_value=True) as browser:
            self.assertEqual(launch_app.run(1, True), 0)
            spawn.assert_not_called()
            stop.assert_not_called()
            browser.assert_called_once()
            self.assertTrue(browser.call_args.args[0].startswith(launch_app.UI_URL + '/?launch='))
            first = browser.call_args.args[0]
            self.assertEqual(launch_app.run(1, True), 0)
            self.assertNotEqual(first, browser.call_args.args[0])

    def test_unrelated_occupied_port_is_reported_without_starting_services(self):
        with patch.object(launch_app, "api_ready", return_value=False), \
             patch.object(launch_app, "ui_ready", return_value=False), \
             patch.object(launch_app, "port_busy", return_value=True), \
             patch.object(launch_app, "apply_update") as update, \
             patch.object(launch_app.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(RuntimeError, "24158"):
                launch_app.run(1, False)
            spawn.assert_not_called()
            update.assert_not_called()

    def test_interrupt_stops_only_the_new_service_and_closes_its_log(self):
        process = Mock()
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(launch_app, "LOG_DIR", Path(temp)), \
             patch.object(launch_app, "api_ready", return_value=True), \
             patch.object(launch_app, "require_current_api"), \
             patch.object(launch_app, "ui_ready", return_value=True), \
             patch.object(launch_app, "port_busy", side_effect=lambda port: port == launch_app.API_PORT), \
             patch.object(launch_app, "commands", return_value={"frontend": ["node", "app.js"]}) as commands, \
             patch.object(launch_app.subprocess, "Popen", return_value=process) as spawn, \
             patch.object(launch_app.time, "sleep", side_effect=KeyboardInterrupt), \
             patch.object(launch_app, "stop_process") as stop:
            self.assertEqual(launch_app.run(1, False), 0)
            commands.assert_called_once_with(False, True)
            stop.assert_called_once_with(process)
            self.assertTrue(spawn.call_args.kwargs["stdout"].closed)
            env = spawn.call_args.kwargs["env"]
            self.assertEqual((env["PORT"], env["BROWSER"]), ("24157", "none"))

    @unittest.skipUnless(os.name == 'nt', 'Windows console signals')
    def test_interrupt_waits_for_owned_backend_before_forced_cleanup(self):
        for outcome in (0, subprocess.TimeoutExpired('backend', 5), KeyboardInterrupt()):
            with self.subTest(outcome=outcome):
                process = Mock()
                process.poll.return_value = None
                process.wait.side_effect = [outcome]
                with patch.object(launch_app, 'port_busy', return_value=False), \
                     patch.object(launch_app, 'apply_update'), \
                     patch.object(launch_app, 'commands', return_value={'backend': ['python', 'api.py']}), \
                     patch.object(launch_app.subprocess, 'Popen', return_value=process), \
                     patch.object(launch_app, 'api_ready', return_value=True), \
                     patch.object(launch_app, 'ui_ready', return_value=True), \
                     patch.object(launch_app.time, 'sleep', side_effect=KeyboardInterrupt), \
                     patch.object(launch_app, 'stop_process') as stop:
                    stop.side_effect = lambda child: child.wait.assert_called_once_with(timeout=5)
                    self.assertEqual(launch_app.run(1, False), 0)
                    stop.assert_called_once_with(process)

    @unittest.skipUnless(os.name == 'nt', 'Windows console status')
    def test_console_close_of_frontend_allows_backend_cleanup_before_taskkill(self):
        for ready in (True, False):
            with self.subTest(ready=ready):
                backend, frontend = Mock(), Mock()
                backend.poll.return_value = None
                frontend.poll.return_value = 0xC000013A
                with patch.object(launch_app, 'port_busy', return_value=False), \
                     patch.object(launch_app, 'apply_update'), \
                     patch.object(launch_app, 'commands', return_value={'backend': ['api'], 'frontend': ['ui']}), \
                     patch.object(launch_app.subprocess, 'Popen', side_effect=[backend, frontend]), \
                     patch.object(launch_app, 'api_ready', return_value=ready), \
                     patch.object(launch_app, 'ui_ready', return_value=ready), \
                     patch.object(launch_app, 'stop_process') as stop:
                    stop.side_effect = lambda child: backend.wait.assert_called_once_with(timeout=5)
                    self.assertEqual(launch_app.run(1, False), 0)
                frontend.wait.assert_not_called()
                self.assertEqual([call.args[0] for call in stop.call_args_list], [backend, frontend])

    def test_startup_failure_closes_started_processes_before_reporting_error(self):
        process = Mock()
        process.poll.return_value = 1
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(launch_app, "LOG_DIR", Path(temp)), \
             patch.object(launch_app, "api_ready", return_value=False), \
             patch.object(launch_app, "ui_ready", return_value=False), \
             patch.object(launch_app, "port_busy", return_value=False), \
             patch.object(launch_app, "commands", return_value={"backend": ["python", "api.py"]}), \
             patch.object(launch_app.subprocess, "Popen", return_value=process), \
             patch.object(launch_app, "stop_process") as stop:
            with self.assertRaisesRegex(RuntimeError, "backend.log"):
                launch_app.run(1, False)
            stop.assert_called_once_with(process)


class ApiCompatibilityTests(unittest.TestCase):
    def test_old_running_backend_is_not_silently_reused_or_stopped(self):
        with patch.object(launch_app, 'port_busy', return_value=True), \
             patch.object(launch_app, 'api_ready', return_value=True), \
             patch.object(launch_app, 'ui_ready', return_value=True), \
             patch.object(launch_app, 'read_http', return_value=b'{"paths":{"/api/lmu/workspace/{route}":{"post":{}}}}'), \
             patch.object(launch_app.subprocess, 'Popen') as spawn, \
             patch.object(launch_app, 'stop_process') as stop:
            with self.assertRaisesRegex(RuntimeError, '이전 분석 서버'):
                launch_app.run(1, False)
            spawn.assert_not_called()
            stop.assert_not_called()

    def test_current_import_api_is_accepted_but_missing_or_malformed_contract_is_rejected(self):
        paths = {'/api/lmu/telemetry/import': {'post': {}}, '/api/session-logs/auto': {'put': {}},
                 '/api/driver-history/refresh': {'get': {}, 'post': {}},
                 '/api/driver-history/library': {'get': {}, 'post': {}},
                 '/api/driver-history/library/pause': {'post': {}},
                 '/api/driver-journal': {'get': {}},
                 '/api/driver-journal/feelings/{drive_id}': {'put': {}, 'delete': {}},
                 '/api/driver-journal/challenges': {'post': {}},
                 '/api/driver-journal/reconcile': {'post': {}},
                 '/api/driver-results': {'get': {}}, '/api/tire-overlay': {'get': {}},
                 '/api/tire-overlay/settings': {'put': {}}}
        with patch.object(launch_app, 'read_http', return_value=json.dumps({'paths': paths}).encode()):
            launch_app.require_current_api()
        for missing in ('/api/driver-history/library', '/api/driver-history/library/pause',
                        '/api/driver-journal', '/api/driver-journal/feelings/{drive_id}',
                        '/api/driver-journal/challenges', '/api/driver-journal/reconcile', '/api/driver-results',
                        '/api/tire-overlay', '/api/tire-overlay/settings'):
            with self.subTest(missing=missing), patch.object(launch_app, 'read_http', return_value=json.dumps({'paths': {key: value for key, value in paths.items() if key != missing}}).encode()):
                with self.assertRaises(RuntimeError):
                    launch_app.require_current_api()
        for response in (None, b'not json', b'{"paths":null}', b'{"paths":{"/api/lmu/telemetry/import":{"get":{}}}}', b'{"paths":{"/api/lmu/telemetry/import":{"post":{}}}}', b'{"paths":{"/api/lmu/telemetry/import":{"post":{}},"/api/session-logs/auto":{"put":{}}}}'):
            with self.subTest(response=response), patch.object(launch_app, 'read_http', return_value=response):
                with self.assertRaises(RuntimeError):
                    launch_app.require_current_api()


class ScreenSelectionTests(unittest.TestCase):
    def test_parallel_verification_rechecks_contents_even_with_same_size_and_mtime(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for folder in ('src', 'public', 'build'):
                (root / folder).mkdir()
            for n in range(72):
                (root / 'src' / f'{n}.js').write_bytes(b'original')
                (root / 'build' / f'{n}.js').write_bytes(b'original')

            def build(*args, **kwargs):
                (root / 'build/index.html').write_bytes(b'fixture')
                return Mock(returncode=0)

            self.assertEqual(launch_app.build_production(['fixture'], root, runner=build), 0)
            self.assertTrue(launch_app.build_is_current(root))
            for folder in ('src', 'build'):
                path = root / folder / '71.js'
                stamp = path.stat()
                path.write_bytes(b'modified')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assertFalse(launch_app.build_is_current(root))
                path.write_bytes(b'original')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                # Reissue a real fixture receipt before the next case (ctime may change).
                if folder == 'src':
                    self.assertEqual(launch_app.build_production(['fixture'], root, runner=build), 0)
                    self.assertTrue(launch_app.build_is_current(root))

    def layout(self, temp, built_after_source, dev_tools=True):
        root = Path(temp)
        (root / "src").mkdir(); (root / "public").mkdir(); (root / "build").mkdir()
        if dev_tools:
            (root / "node_modules" / "react-scripts").mkdir(parents=True)
        source, built = root / "src" / "App.js", root / "build" / "index.html"
        source.write_text("x"); built.write_text("x")
        import os
        os.utime(source, (1000, 1000)); os.utime(built, (2000, 2000) if built_after_source else (500, 500))
        for directory in (root / 'src', root / 'public'):
            os.utime(directory, (1000, 1000))
        if built_after_source:
            def build(command, cwd, check):
                built.write_text('inert rebuilt screen')
                return Mock(returncode=0)
            self.assertEqual(launch_app.build_production(['inert-fixture-build'], root, runner=build), 0)
        return root

    def frontend(self, root, node, dev=False):
        with patch.object(launch_app, "ROOT", root), patch.object(launch_app, "BUILD_DIR", root / "build"),              patch.object(launch_app, "USE_DEV_SERVER", dev), patch.object(launch_app.shutil, "which", return_value=node),              patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path.name == "start.js" or path.exists() and not path.is_dir()):
            return launch_app.commands(False, True)["frontend"]

    def test_current_build_is_served_without_node(self):
        with tempfile.TemporaryDirectory() as temp:
            command = self.frontend(self.layout(temp, True), None)
            self.assertTrue(command[1].endswith("serve_ui.py"))

    def test_stale_build_or_dev_flag_uses_the_dev_server(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.frontend(self.layout(temp, False), "node")[0], "node")
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.frontend(self.layout(temp, True), "node", dev=True)[0], "node")

    def test_stale_build_is_still_used_when_node_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertTrue(self.frontend(self.layout(temp, False), None)[1].endswith("serve_ui.py"))

    def test_a_shared_copy_serves_its_build_even_with_node_installed(self):
        # Unzipping a patch with a tool that drops file times can make src/ look newer than build/.
        with tempfile.TemporaryDirectory() as temp:
            command = self.frontend(self.layout(temp, False, dev_tools=False), "node")
            self.assertTrue(command[1].endswith("serve_ui.py"))


FAKE_PYTHON = """import sys
sys.version_info = (3, {minor}, 0, 'final', 0)
if sys.argv[1:2] == ['-c']:
    exec(sys.argv[2])
"""

# A stand-in for the Windows py launcher: "py -3.12 ..." runs as 3.12 when that version is listed,
# "py -3 ..." runs as the newest listed one, anything else fails like a missing version.
FAKE_LAUNCHER = """import sys
installed = {minors!r}
wanted = sys.argv[1] if len(sys.argv) > 1 else ''
if wanted == '-3' and installed:
    minor = max(installed)
elif wanted.startswith('-3.') and wanted[3:].isdigit() and int(wanted[3:]) in installed:
    minor = int(wanted[3:])
else:
    sys.exit(103)
sys.version_info = (3, minor, 0, 'final', 0)
if sys.argv[2:3] == ['-c']:
    exec(sys.argv[3])
"""


@unittest.skipUnless(sys.platform == "win32", "the bat files run only on Windows")
class FindPythonTests(unittest.TestCase):
    """find_python.bat picks the Python that 설치.bat installs into and 실행.bat starts."""

    def probe(self, *minors, launcher=()):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "한글 폴더 (1)"
            (root / "scripts").mkdir(parents=True)
            shutil.copy2(Path(__file__).with_name("find_python.bat"), root / "scripts" / "find_python.bat")
            (root / "probe.bat").write_bytes(
                b'@echo off\r\nsetlocal DisableDelayedExpansion\r\npushd "%~dp0"\r\ncall "scripts\\find_python.bat"\r\n'
                b'echo [%COACH_PYTHON%][%COACH_PY_VERSION%][%COACH_PY_NEW%]\r\npopd\r\n')
            path = []
            for index, minor in enumerate(minors):
                fake = Path(folder) / f"python{index}"
                fake.mkdir()
                (fake / "fake.py").write_text(FAKE_PYTHON.format(minor=minor), encoding="utf-8")
                (fake / "python.cmd").write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n', encoding="ascii")
                path.append(str(fake))
            if launcher:
                fake = Path(folder) / "launcher"
                fake.mkdir()
                (fake / "fakepy.py").write_text(FAKE_LAUNCHER.format(minors=list(launcher)), encoding="utf-8")
                (fake / "py.cmd").write_text(f'@"{sys.executable}" "%~dp0fakepy.py" %*\r\n', encoding="ascii")
                path.append(str(fake))
            # Only the fakes and cmd's own folder: no real py launcher, no real Python on the path.
            path.append(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"))
            env = dict(os.environ, PATH=os.pathsep.join(path))
            result = subprocess.run(["cmd", "/c", str(root / "probe.bat")], capture_output=True, env=env,
                                    stdin=subprocess.DEVNULL, timeout=60)
            return result.stdout.decode("utf-8", "replace").strip()

    def test_a_tested_version_is_used(self):
        self.assertEqual(self.probe(12), "[python][3.12.0][]")

    def test_an_older_supported_version_is_still_used(self):
        self.assertEqual(self.probe(11), "[python][3.11.0][]")

    def test_a_newer_python_is_tried_when_it_is_the_only_one(self):
        self.assertEqual(self.probe(15), "[python][3.15.0][1]")
        self.assertEqual(self.probe(launcher=(15,)), "[py -3][3.15.0][1]")

    def test_a_tested_version_wins_over_a_newer_default(self):
        # The reported case: "python" is 3.15, and 3.12 was added beside it.
        self.assertEqual(self.probe(15, launcher=(15, 12)), "[py -3.12][3.12.0][]")
        self.assertEqual(self.probe(15, 11), "[python][3.15.0][1]")

    def test_too_old_or_nothing_found(self):
        self.assertEqual(self.probe(9), "[][][]")
        self.assertEqual(self.probe(), "[][][]")

# Answers the version probe like FAKE_PYTHON; "-m pip ..." writes what it was given and succeeds or fails.
FAKE_PIP_PYTHON = """import os, sys
sys.version_info = (3, {minor}, 0, 'final', 0)
if sys.argv[1:2] == ['-c']:
    exec(sys.argv[2])
elif sys.argv[1:3] == ['-m', 'pip']:
    with open(os.path.join(os.path.dirname(__file__), 'pip-call.txt'), 'w') as log:
        log.write(' '.join(sys.argv[3:]) + '\\n' + os.environ.get('PYYAML_FORCE_LIBYAML', '<unset>'))
    sys.exit({pip_exit})
elif len(sys.argv) > 1 and sys.argv[1].replace(chr(92), '/') == 'scripts/install_ui.py':
    if '--check' in sys.argv:
        print('MOCK_SCREEN_CHECK')
        sys.exit({preflight_exit})
    print('MOCK_SCREEN_SETUP')
    sys.exit({ui_exit})
"""


@unittest.skipUnless(sys.platform == "win32", "the bat files run only on Windows")
class InstallerTests(unittest.TestCase):
    """설치.bat installs with the picked Python and explains a failure on a new one."""

    def install(self, minor, pip_exit, ui_exit=0, preflight_exit=0):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "한글 폴더 (1)"
            (root / "scripts").mkdir(parents=True)
            project = Path(__file__).resolve().parents[1]
            shutil.copy2(project / "설치.bat", root / "설치.bat")
            shutil.copy2(project / "scripts" / "find_python.bat", root / "scripts" / "find_python.bat")
            fake = Path(folder) / "python"
            fake.mkdir()
            (fake / "fake.py").write_text(FAKE_PIP_PYTHON.format(minor=minor, pip_exit=pip_exit, ui_exit=ui_exit, preflight_exit=preflight_exit), encoding="utf-8")
            (fake / "python.cmd").write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n', encoding="ascii")
            path = os.pathsep.join([str(fake), os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")])
            env = dict(os.environ, PATH=path)
            env.pop("PYYAML_FORCE_LIBYAML", None)
            result = subprocess.run(["cmd", "/c", str(root / "설치.bat")], capture_output=True, env=env,
                                    input=b"\r\n", timeout=60)
            call = (fake / "pip-call.txt").read_text() if (fake / "pip-call.txt").exists() else ""
            return result.returncode, result.stdout.decode("utf-8", "replace"), call

    def test_pyyaml_is_installed_without_compiling_its_optional_part(self):
        code, output, call = self.install(12, 0)
        self.assertEqual(code, 0, output)
        self.assertIn("MOCK_SCREEN_SETUP", output)
        arguments, pyyaml_setting = call.splitlines()
        self.assertIn("--prefer-binary", arguments)
        self.assertIn("requirements_core.txt", arguments)
        self.assertEqual(pyyaml_setting, "0")
        self.assertNotIn("newer than the tested", output)

    def test_missing_screen_tools_stop_before_any_pip_installation(self):
        code, output, pip_call = self.install(12, 0, preflight_exit=1)
        self.assertEqual(code, 1, output)
        self.assertIn('MOCK_SCREEN_CHECK', output)
        self.assertEqual(pip_call, '')
        self.assertNotIn('MOCK_SCREEN_SETUP', output)
        self.assertNotIn('Done. Start the app', output)

    def test_screen_is_checked_before_package_installation(self):
        code, output, _ = self.install(12, 0)
        self.assertEqual(code, 0, output)
        self.assertLess(output.index('MOCK_SCREEN_CHECK'), output.index('Installing the analysis'))

    def test_missing_python_points_to_first_install_zip_without_old_version(self):
        code, output, pip_call = self.install(9, 0)
        self.assertEqual(code, 1, output)
        self.assertEqual(pip_call, '')
        self.assertIn('racingcoach-setup-*.zip', output)
        self.assertIn('https://github.com/elsalvadoruk-hue/racingcoach/releases/latest', output)
        self.assertNotIn('setup-2.0.3.zip', output)

    def test_screen_failure_is_not_reported_as_success(self):
        code, output, _ = self.install(12, 0, ui_exit=1)
        self.assertEqual(code, 1)
        self.assertIn("Screen setup failed", output)
        self.assertNotIn("Done. Start the app", output)

    def test_a_failure_on_a_new_python_points_to_3_12(self):
        code, output, _ = self.install(15, 1)
        self.assertEqual(code, 1)
        self.assertIn("newer than the tested", output)
        self.assertIn("py install 3.12", output)

    def test_a_failure_on_a_tested_python_points_to_the_messages(self):
        code, output, _ = self.install(12, 1)
        self.assertEqual(code, 1)
        self.assertIn("Check the internet connection", output)
        self.assertNotIn("py install 3.12", output)


class SourceBuildProducerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ('src', 'public', 'node_modules/react-scripts'):
            (self.root / name).mkdir(parents=True)
        (self.root / 'src/App.js').write_text('inert source')
        (self.root / 'public/index.html').write_text('inert public template')
        (self.root / 'package.json').write_text('{}')

    def builder(self, command, cwd, check):
        (self.root / 'build').mkdir(exist_ok=True)
        (self.root / 'build/index.html').write_text('inert produced screen')
        return Mock(returncode=0)

    def test_installer_build_captures_after_ci_and_uses_npm_cmd(self):
        import install_ui
        calls = []
        def subprocess_run(command, cwd, check):
            calls.append(command)
            self.assertEqual(cwd, self.root)
            self.assertFalse(check)
            if command[1:] == ['ci']:
                (self.root / '.env.production.local').write_text('CONTROLLED_AFTER_CI=example')
                return Mock(returncode=0)
            return self.builder(command, cwd, check)
        tools = {'npm.cmd': 'fixture-npm.cmd', 'node': 'fixture-node.exe'}
        with patch.object(install_ui, 'ROOT', self.root), patch.object(sys, 'platform', 'win32'), \
                patch.object(install_ui.shutil, 'which', side_effect=tools.get), \
                patch.object(install_ui.subprocess, 'run', side_effect=subprocess_run), \
                patch.object(install_ui, 'build_production', wraps=launch_app.build_production) as producer:
            self.assertEqual(install_ui.install(), 0)
        self.assertEqual(calls, [['fixture-npm.cmd', 'ci'], ['fixture-npm.cmd', 'run', 'build']])
        producer.assert_called_once_with(['fixture-npm.cmd', 'run', 'build'], self.root)
        self.assertTrue(launch_app.build_is_current(self.root))
        receipt = json.loads((self.root / 'build' / launch_app.BUILD_RECEIPT).read_text())
        self.assertIsNotNone(receipt['inputs']['.env.production.local'])

    def test_failed_ci_never_calls_build_wrapper(self):
        import install_ui
        with patch.object(install_ui, 'ROOT', self.root), \
                patch.object(install_ui.shutil, 'which', return_value='fixture-tool'), \
                patch.object(install_ui.subprocess, 'run', return_value=Mock(returncode=1)) as process, \
                patch.object(install_ui, 'build_production') as producer:
            self.assertEqual(install_ui.install(), 1)
        producer.assert_not_called()
        self.assertEqual(process.call_count, 1)
        self.assertFalse((self.root / 'build' / launch_app.BUILD_RECEIPT).exists())

    def test_failed_and_changed_builds_have_no_success_receipt(self):
        import install_ui
        for kind in ('failed', 'changed'):
            with self.subTest(kind=kind):
                def process(command, cwd, check):
                    if command[1:] == ['ci']:
                        return Mock(returncode=0)
                    self.builder(command, cwd, check)
                    if kind == 'changed':
                        (self.root / 'public/during-build.json').write_text('{}')
                    return Mock(returncode=4 if kind == 'failed' else 0)
                with patch.object(install_ui, 'ROOT', self.root), \
                        patch.object(install_ui.shutil, 'which', return_value='fixture-tool'), \
                        patch.object(install_ui.subprocess, 'run', side_effect=process):
                    self.assertEqual(install_ui.install(), 1)
                self.assertFalse((self.root / 'build' / launch_app.BUILD_RECEIPT).exists())
                self.assertFalse(launch_app.build_is_current(self.root))

    def test_check_only_current_and_extracted_receiver_paths_are_passive(self):
        import install_ui
        self.assertEqual(launch_app.build_production(['inert'], self.root, runner=self.builder), 0)
        receipt = self.root / 'build' / launch_app.BUILD_RECEIPT
        current_bytes = receipt.read_bytes()
        with patch.object(install_ui, 'ROOT', self.root), \
                patch.object(install_ui.shutil, 'which') as which, \
                patch.object(install_ui.subprocess, 'run') as process, \
                patch.object(install_ui, 'build_production') as producer:
            self.assertEqual(install_ui.install(), 0)
            which.assert_not_called()
            process.assert_not_called()
            producer.assert_not_called()
        (self.root / 'src/App.js').write_text('changed source')
        with patch.object(install_ui, 'ROOT', self.root), \
                patch.object(install_ui.shutil, 'which', return_value='fixture-tool'), \
                patch.object(install_ui.subprocess, 'run') as process, \
                patch.object(install_ui, 'build_production') as producer:
            self.assertEqual(install_ui.install(check_only=True), 0)
            process.assert_not_called()
            producer.assert_not_called()
        self.assertEqual(receipt.read_bytes(), current_bytes)
        self.assertFalse((self.root / launch_app.BUILD_LOCK).exists())
        shutil.rmtree(self.root / 'node_modules')
        with patch.object(install_ui, 'ROOT', self.root), \
                patch.object(install_ui.shutil, 'which') as which, \
                patch.object(install_ui.subprocess, 'run') as process, \
                patch.object(install_ui, 'build_production') as producer:
            self.assertEqual(install_ui.install(), 0)
            self.assertEqual(install_ui.install(check_only=True), 0)
            which.assert_not_called()
            process.assert_not_called()
            producer.assert_not_called()

    def test_root_build_recipe_does_not_enter_launcher_runtime(self):
        with patch.object(sys, 'argv', ['launch_app.py', '--build-production']), \
                patch.object(launch_app.shutil, 'which', return_value='fixture-npm.cmd'), \
                patch.object(launch_app, 'build_production', return_value=0) as producer, \
                patch.object(launch_app, 'run') as runtime:
            self.assertEqual(launch_app.main(), 0)
        producer.assert_called_once_with(['fixture-npm.cmd', 'run', 'build'])
        runtime.assert_not_called()


class BuildBackupTests(unittest.TestCase):
    def test_independent_directory_allocation_is_not_a_file_difference(self):
        # NTFS may allocate a different amount of space to a copied index.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            folder = root / 'build' / 'static' / 'media'
            folder.mkdir(parents=True)
            (folder / 'asset.svg').write_bytes(b'<svg/>')
            capture = launch_app._tree_state

            def read_tree(path):
                state = capture(path)
                if path == root / 'build':
                    state['static/media']['bytes'] = 65536
                elif path.name == 'output':
                    state['static/media']['bytes'] = 81920
                return state

            with patch.object(launch_app, '_tree_state', side_effect=read_tree):
                backup = launch_app.backup_active_build(root, root / 'backups')
                self.assertEqual(backup['active'], read_tree(root / 'build'))
                self.assertEqual(backup['outputs'], read_tree(Path(backup['output'])))
            self.assertNotEqual(backup['outputs']['static/media']['bytes'], backup['active']['static/media']['bytes'])
            self.assertEqual(launch_app._content_state(backup['outputs']), launch_app._content_state(backup['active']))

    def test_copy_verification_preserves_file_size_hash_mtime_and_directory_structure(self):
        state = {'sub': dict(kind='directory', bytes=4096, mtime_ns=1),
                 'sub/data': dict(kind='file', bytes=32, sha256='a', mtime_ns=1)}
        expected = launch_app._content_state(state)
        for target, change in (('sub', dict(kind='file', sha256='a')), ('sub', dict(mtime_ns=2)),
                               ('sub/data', dict(bytes=64)), ('sub/data', dict(sha256='b')),
                               ('sub/data', dict(mtime_ns=2))):
            with self.subTest(target=target, change=change):
                different = {**state, target: {**state[target], **change}}
                self.assertNotEqual(launch_app._content_state(different), expected)
        self.assertNotEqual(launch_app._content_state({'other': state['sub'], 'sub/data': state['sub/data']}), expected)
        self.assertNotEqual(launch_app._content_state({'sub': state['sub']}), expected)

    def test_a_corrupted_copy_with_restored_size_and_time_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            active = root / 'build' / 'index.html'
            active.parent.mkdir()
            active.write_bytes(b'good')
            copy = shutil.copytree

            def corrupt(src, dst, *args, **kwargs):
                copy(src, dst, *args, **kwargs)
                path = dst / 'index.html'
                stamp = path.stat()
                path.write_bytes(b'oops')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                return dst

            with patch.object(launch_app.shutil, 'copytree', side_effect=corrupt):
                with self.assertRaisesRegex(ValueError, 'backup verification failed'):
                    launch_app.backup_active_build(root, root / 'backups')
            self.assertEqual(active.read_bytes(), b'good')
            self.assertFalse(list((root / 'backups').iterdir()))


class ProducerCleanupTests(unittest.TestCase):
    def test_explicit_stage_cli_never_promotes_or_starts_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp);workspace = root / 'stages';ticket = root / 'logs/stage.json'
            with patch.object(launch_app, 'ROOT', root), \
                    patch.object(sys, 'argv', ['launch_app.py', '--build-production', '--stage-parent', str(workspace), '--ticket-out', str(ticket)]), \
                    patch.object(launch_app.shutil, 'which', return_value='fixture-npm.cmd'), \
                    patch.object(launch_app, 'stage_production_build', return_value={'inert': True}) as staged, \
                    patch.object(launch_app, 'promote_staged_build') as promoted, patch.object(launch_app, 'run') as runtime:
                self.assertEqual(launch_app.main(), 0)
            staged.assert_called_once_with(['fixture-npm.cmd', 'run', 'build'], root, workspace, None)
            promoted.assert_not_called();runtime.assert_not_called()
            self.assertEqual(json.loads(ticket.read_text()), {'inert': True})

    def test_independent_receipt_close_release_failures_preserve_primary_and_retry(self):
        for faults in (('receipt',), ('close',), ('release',), ('receipt', 'close', 'release')):
            with self.subTest(faults=faults), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                for name in ('src', 'public', 'build'):
                    (root / name).mkdir()
                (root / 'src/App.js').write_text('inert')
                receipt, lock = root / 'build' / launch_app.BUILD_RECEIPT, root / launch_app.BUILD_LOCK
                real_open, real_unlink = Path.open, Path.unlink
                seen = [];streams = [];primary = ValueError('original build primary')
                class Stream:
                    def __init__(self, raw):
                        self.raw = raw
                    def __getattr__(self, name):
                        return getattr(self.raw, name)
                    def close(self):
                        seen.append('close')
                        self.raw.close()
                        if 'close' in faults:
                            raise PermissionError('injected close failure')
                def opened(path, *args, **kwargs):
                    value = real_open(path, *args, **kwargs)
                    if path == lock and args and args[0] == 'x':
                        value = Stream(value);streams.append(value)
                    return value
                receipt_calls = []
                def unlink(path, *args, **kwargs):
                    if path == receipt:
                        receipt_calls.append(True)
                        if len(receipt_calls) == 2 and 'receipt' in faults:
                            seen.append('receipt');raise PermissionError('injected receipt cleanup failure')
                    if path.name.startswith('.build-lock-cleanup-'):
                        seen.append('release')
                        if 'release' in faults:
                            raise PermissionError('injected lock release failure')
                    return real_unlink(path, *args, **kwargs)
                def builder(*args, **kwargs):
                    raise primary
                with patch.object(Path, 'open', opened), patch.object(Path, 'unlink', unlink), self.assertRaises(ValueError) as caught:
                    launch_app.build_production(['inert-builder'], root, builder)
                self.assertIs(caught.exception, primary)
                self.assertTrue(streams[0].raw.closed)
                self.assertIn('close', seen)
                self.assertIn('release', seen)
                self.assertEqual(len(primary.build_cleanup_debt), len(faults))
                if lock.exists():
                    real_unlink(lock)
                def success(*args, **kwargs):
                    (root / 'build/index.html').write_text('inert successful retry')
                    return Mock(returncode=0)
                self.assertEqual(launch_app.build_production(['inert-builder'], root, success), 0)
                self.assertTrue(launch_app.build_is_current(root))

    def test_foreign_lock_token_is_preserved_and_never_released(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('src', 'public', 'build'):
                (root / name).mkdir()
            lock = root / launch_app.BUILD_LOCK
            def builder(*args, **kwargs):
                lock.write_text('foreign replacement token')
                raise ValueError('primary with substituted lock')
            with self.assertRaisesRegex(ValueError, 'primary with substituted lock') as caught:
                launch_app.build_production(['inert'], root, builder)
            self.assertEqual(lock.read_text(), 'foreign replacement token')
            self.assertEqual(caught.exception.build_cleanup_debt[-1]['operation'], 'owned_lock_release')
            with self.assertRaises(FileExistsError):
                launch_app.build_production(['inert'], root, builder)
            self.assertEqual(lock.read_text(), 'foreign replacement token')


class UpdateLaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        log_dir = patch.object(launch_app, 'LOG_DIR', Path(temporary.name))
        log_dir.start()
        self.addCleanup(log_dir.stop)

    """A downloaded update is applied before the servers start, and a restart request starts the launcher again."""

    def test_backend_asking_for_restart_stops_the_servers_and_returns_the_restart_code(self):
        backend, frontend = Mock(), Mock()
        backend.poll.side_effect = [None, launch_app.app_update.RESTART_EXIT]
        frontend.poll.return_value = None
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(launch_app, "LOG_DIR", Path(temp)), \
             patch.object(launch_app, "api_ready", return_value=True) as api_ready, \
             patch.object(launch_app, "ui_ready", return_value=True) as ui_ready, \
             patch.object(launch_app, "port_busy", return_value=False), \
             patch.object(launch_app, "apply_update") as apply, \
             patch.object(launch_app, "commands", return_value={"backend": ["python", "api.py"], "frontend": ["node", "app.js"]}), \
             patch.object(launch_app.subprocess, "Popen", side_effect=[backend, frontend]) as spawn, \
             patch.object(launch_app.time, "sleep"), \
             patch.object(launch_app, "stop_process") as stop:
            self.assertEqual(launch_app.run(1, False), launch_app.app_update.RESTART_EXIT)
            apply.assert_called_once_with()
            api_ready.assert_called_once_with()
            ui_ready.assert_called_once_with()
            self.assertEqual(spawn.call_args_list[0].kwargs["env"][launch_app.app_update.RESTART_ENV], "1")
            self.assertNotIn(launch_app.app_update.RESTART_ENV, spawn.call_args_list[1].kwargs["env"])
            self.assertEqual(stop.call_count, 2)

    def test_an_update_is_not_applied_under_a_running_app(self):
        with patch.object(launch_app, "port_busy", return_value=True), \
             patch.object(launch_app, "api_ready", return_value=True), \
             patch.object(launch_app, "require_current_api"), \
             patch.object(launch_app, "ui_ready", return_value=True), \
             patch.object(launch_app, "apply_update") as apply, \
             patch.object(launch_app.webbrowser, "open", return_value=True):
            self.assertEqual(launch_app.run(1, False), 0)
            apply.assert_not_called()

    def test_restart_runs_the_launcher_again_without_a_new_browser_tab(self):
        child = Mock()
        child.wait.side_effect = [KeyboardInterrupt, 0]
        with patch.object(launch_app, "run", return_value=launch_app.app_update.RESTART_EXIT), \
             patch.object(launch_app.sys, "argv", ["launch_app.py", "--dev"]), \
             patch.object(launch_app.subprocess, "Popen", return_value=child) as spawn:
            self.assertEqual(launch_app.main(), 0)
            command = spawn.call_args.args[0]
            self.assertTrue(command[1].endswith("launch_app.py"))
            self.assertEqual(command[2:], ["--dev", "--no-browser"])

    def test_applied_update_installs_changed_packages_and_builds_a_source_only_screen(self):
        result = {"version": "1.5.0", "files": 3, "has_build": False, "requirements_changed": True}
        # A folder without .git, like an installed copy. A developer checkout never builds here.
        with tempfile.TemporaryDirectory() as folder, patch.object(launch_app, "ROOT", Path(folder)), \
             patch.object(launch_app.app_update, "read_pending", return_value=result), \
             patch.object(launch_app.app_update, "apply_staged", return_value=result), \
             patch.object(launch_app.app_update, "check_staged", return_value=True), \
             patch.object(launch_app, "install_packages") as packages, \
             patch.object(launch_app, "build_is_current", return_value=False), \
             patch("install_ui.install", return_value=0) as build:
            launch_app.apply_update()
            packages.assert_called_once_with()
            build.assert_called_once_with(source_root=launch_app.ROOT / ".update/app")

    def test_prebuilt_update_without_package_changes_only_copies(self):
        result = {"version": "1.5.0", "files": 3, "has_build": True, "requirements_changed": False}
        with patch.object(launch_app.app_update, "read_pending", return_value=result), \
             patch.object(launch_app.app_update, "apply_staged", return_value=result), \
             patch.object(launch_app.app_update, "finish_staged"), \
             patch.object(launch_app, "packages_needed", return_value=Path("nowhere")), \
             patch.object(launch_app, "install_packages") as packages, \
             patch("install_ui.install") as build:
            launch_app.apply_update()
            packages.assert_not_called()
            build.assert_not_called()

    def test_a_failed_copy_blocks_only_a_mixed_version(self):
        for mixed in (True, False):
            with tempfile.TemporaryDirectory() as folder, patch.object(launch_app, "ROOT", Path(folder)), \
                 patch.object(launch_app.app_update, "read_pending", return_value={"version": "1.5.0", "has_build": True}), \
                 patch.object(launch_app.app_update, "apply_staged", side_effect=PermissionError("locked")), \
                 patch.object(launch_app, "install_packages") as packages:
                (Path(folder) / ".update").mkdir()
                if mixed:
                    (Path(folder) / ".update/applying").write_text("{}", encoding="utf-8")
                    self.assertRaises(RuntimeError, launch_app.apply_update)
                else:
                    launch_app.apply_update()
                packages.assert_not_called()


if __name__ == "__main__":
    unittest.main()
