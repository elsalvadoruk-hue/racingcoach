"""Bad shared folders fail before creating patch outputs or release records."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import make_patch


class PatchVersionValidationTests(unittest.TestCase):
    def test_missing_unreadable_or_malformed_version_is_a_normal_cli_error(self):
        for kind in ('missing', 'directory', 'invalid_utf8', 'missing_version'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                releases = root / 'releases'
                releases.mkdir()
                baseline = releases / '1.0.0.json'
                baseline.write_text(json.dumps({'version': '1.0.0', 'files': {}}), encoding='utf-8')
                before = baseline.read_bytes()
                new = root / 'new'
                (new / 'iRacing_Backend').mkdir(parents=True)
                source = new / 'iRacing_Backend' / 'backend_api.py'
                if kind == 'directory':
                    source.mkdir()
                elif kind == 'invalid_utf8':
                    source.write_bytes(b'\xff\xfe')
                elif kind == 'missing_version':
                    source.write_text('OTHER_VERSION = "1.0.1"\n', encoding='utf-8')
                output = root / 'uncreated' / 'patch.zip'
                arguments = ['make_patch.py', '--from', '1.0.0', '--new', str(new), '--out', str(output)]
                printed = io.StringIO()
                with patch.object(make_patch, 'RELEASES', releases), \
                     patch('sys.argv', arguments), redirect_stdout(printed):
                    self.assertEqual(make_patch.main(), 1)
                self.assertIn('패치를 만들 수 없습니다', printed.getvalue())
                self.assertIn('backend_api.py', printed.getvalue())
                self.assertFalse(output.parent.exists())
                self.assertEqual(list(releases.iterdir()), [baseline])
                self.assertEqual(baseline.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
