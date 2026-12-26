"""Security checks use synthetic data and temporary repositories only."""
import json
import base64
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import audit_git


class BundledRadioTests(unittest.TestCase):
    def test_only_known_bytes_at_the_bundled_clip_paths_are_allowed(self):
        self.assertEqual(len(audit_git.BUNDLED_RADIO), 18)
        for path in audit_git.BUNDLED_RADIO:
            with self.subTest(path=path):
                clip = (audit_git.ROOT / path).read_bytes()
                self.assertEqual(audit_git.findings(path, clip), [])
                self.assertIn('forbidden path', audit_git.findings(path, clip + b'replaced'))
                self.assertIn('forbidden path', audit_git.findings('data/driver.ogg', clip))


class GitAuditTests(unittest.TestCase):
    def test_retired_media_and_private_files_are_blocked_in_git(self):
        paths = ['public/engineer-demo/A-short.mp3', 'public/engineer-demo/LICENSE.txt',
                 'public/personal-engineer.json', 'src/.personal-engineer-tmp',
                 'src/personal-engineer/history.jsonl', 'public/engineer-models/cpu/test.bin',
                 'public/model.onnx', 'public/private.opus']
        ignored = subprocess.run(['git', 'check-ignore', '--no-index', *paths], cwd=audit_git.ROOT,
                                 check=True, capture_output=True, text=True)
        self.assertEqual(set(ignored.stdout.splitlines()), set(paths))
        for path in paths:
            self.assertIn('forbidden path', audit_git.findings(path, b'private'), path)

    def test_historical_media_exception_requires_exact_bytes_and_keeps_identifier_checks(self):
        name = 'public/engineer-demo/A-short.mp3'
        clip = b'ExamplePrivateUser'
        manifest = f'{name} {hashlib.sha256(clip).hexdigest()}\n'
        with patch.object(audit_git, 'HISTORICAL_MEDIA', hashlib.sha256(manifest.encode()).hexdigest()), \
                patch.object(audit_git, 'local_markers', return_value=[clip]):
            for history, data in ((True, clip), (True, clip + b'changed'), (False, clip)):
                tree = f'100644 blob abc\t{name}\0' if history else f'100644 abc 0\t{name}\0'
                with patch.object(audit_git, 'git', side_effect=([b'commit\n'] if history else []) + [tree.encode()]), \
                        patch.object(subprocess, 'Popen') as process:
                    process.return_value.stdout = io.BytesIO(f'abc blob {len(data)}\n'.encode() + data + b'\n')
                    issues = audit_git.audit(history=history)['findings']
                rules = {item['rule'] for item in issues}
                self.assertIn('local private identifier', rules)
                self.assertEqual('forbidden path' in rules, not history or data != clip)

    def test_private_files_and_audio_are_rejected(self):
        for name in ['data/settings.json', 'a/gcp-key.json', 'a/garage61_api_token.txt',
                     'x.mp3', 'a.sqlite3', 'session.duckdb', 'session.duckdb.wal',
                     '.env.production', 'artifacts/a.py', 'notes.log']:
            with self.subTest(name=name):
                self.assertIn('forbidden path', audit_git.findings(name, b'harmless'))

    def test_local_identifier_is_checked_even_inside_binary(self):
        self.assertEqual(audit_git.findings('manual/image.png', b'\x00ExamplePrivateUser\x00',
                         [b'ExamplePrivateUser']), ['local private identifier'])

    def test_the_public_repository_slug_is_not_a_private_identifier(self):
        # A Windows user name can be part of the public GitHub owner name.
        self.assertEqual(audit_git.findings('README.md', b'https://github.com/elsalvadoruk-hue/racingcoach', [b'Salvador']), [])
        self.assertEqual(audit_git.findings('README.md', b'C:/Temp/Salvador/notes', [b'Salvador']), ['local private identifier'])

    def test_secret_signatures_are_rejected_without_returning_their_value(self):
        value = ('AIza' + 'A' * 35).encode()
        result = audit_git.findings('src/example.js', b'const key="'+value+b'";')
        self.assertIn('Google API key', result)
        self.assertNotIn(value.decode(), json.dumps(result))

    def test_public_manual_url_allows_only_the_known_address(self):
        public = b'https://' + audit_git.PUBLIC_REPOSITORY.split(b'/')[0] + b'.github.io/racingcoach/'
        self.assertEqual(audit_git.findings('README.md', public, [b'Salvador']), [])
        self.assertEqual(audit_git.findings('README.md', public + b'Salvador/private', [b'Salvador']), ['local private identifier'])
        self.assertEqual(audit_git.findings('README.md', public.replace(b'/racingcoach/', b'/other/'), [b'Salvador']), ['local private identifier'])
        self.assertEqual(audit_git.findings('README.md', public + b' C:/Temp/Salvador/notes', [b'Salvador']), ['local private identifier'])
        self.assertIn('Google API key', audit_git.findings('README.md', public + b'?key=' + ('AIza' + 'A' * 35).encode()))

    def test_inline_raster_data_is_not_mistaken_for_a_token_but_metadata_is_checked(self):
        raster = base64.b64encode(b'ExamplePrivateUser')
        content = b'<image href="data:image/png;base64,'+raster+b'"/>'
        self.assertIn('local private identifier in embedded image',
                      audit_git.findings('public/map.svg', content, [b'ExamplePrivateUser']))
        self.assertFalse(audit_git.findings('public/map.svg', content))

    def test_private_key_placeholder_is_allowed_but_actual_key_header_is_blocked(self):
        header = b'-----BEGIN ' + b'PRIVATE KEY-----'
        self.assertTrue(audit_git.findings('example.py', header+b'\\n'+b'A'*100))
        placeholder = header+b'\\nSECRET\\n-----END '+b'PRIVATE KEY-----'
        self.assertFalse(audit_git.findings('example.py', placeholder))

    def test_examples_and_environment_lookups_are_allowed(self):
        self.assertFalse(audit_git.forbidden_path('src/data/officialTrackMaps.json'))
        self.assertFalse(audit_git.findings('iRacing_Backend/example.py',
                         b'key = os.getenv("GOOGLE_API_KEY")\npath="C:\\Users\\Driver\\Documents"'))

    def test_history_finds_a_secret_deleted_from_the_latest_commit(self):
        with tempfile.TemporaryDirectory(prefix='git-audit-') as folder:
            root = Path(folder)
            def run(*args):
                subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)
            run('init', '-b', 'main')
            run('config', 'user.name', 'Test')
            run('config', 'user.email', 'test@example.invalid')
            file = root / 'example.py'
            file.write_text('secret="' + 'ghp_' + 'A' * 36 + '"\n', encoding='utf-8')
            run('add', '--', 'example.py'); run('commit', '-m', 'Synthetic fixture')
            file.write_text('secret = None\n', encoding='utf-8')
            run('add', '--', 'example.py'); run('commit', '-m', 'Remove fixture')
            with patch.object(audit_git, 'local_markers', return_value=[]):
                self.assertFalse(audit_git.audit(root)['findings'])
                self.assertTrue(audit_git.audit(root, history=True)['findings'])


if __name__ == '__main__':
    unittest.main()
