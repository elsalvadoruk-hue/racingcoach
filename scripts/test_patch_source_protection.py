"""Patch outputs cannot replace their source program or immutable release records."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import make_patch
import make_release_assets


class PatchSourceProtectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.new = self.root/'new'
        (self.new/'iRacing_Backend').mkdir(parents=True)
        (self.new/'iRacing_Backend/backend_api.py').write_text('APP_VERSION = "1.0.1"\n',encoding='utf-8')
        (self.new/'README.md').write_text('original program',encoding='utf-8')
        (self.new/'패치 노트.txt').write_text('■ 1.0.1\n\nSynthetic change.\n',encoding='utf-8')
        self.releases = self.root/'releases'
        self.releases.mkdir()
        self.baseline = self.releases/'1.0.0.json'
        self.baseline.write_text(json.dumps({'version':'1.0.0','files':{}}),encoding='utf-8')

    def run_patch(self,out):
        with patch.object(make_patch,'ROOT',self.root),patch.object(make_patch,'RELEASES',self.releases), \
             patch('sys.argv',['make_patch.py','--from','1.0.0','--new',str(self.new),'--out',str(out)]):
            return make_patch.main()

    def test_output_inside_source_is_refused_before_replacing_a_program_file(self):
        source = self.new/'README.md'
        with self.subTest(existing=True):
            self.assertEqual(self.run_patch(source),1)
            self.assertEqual(source.read_text(encoding='utf-8'),'original program')
        target = self.new/'nested/patch.zip'
        with self.subTest(existing=False):
            self.assertEqual(self.run_patch(target),1)
            self.assertFalse(target.parent.exists())
        self.assertFalse(list(self.new.glob('패치 방법*')))

    def test_output_cannot_replace_either_release_manifest(self):
        before = self.baseline.read_bytes()
        for output in (self.baseline,self.releases/'1.0.1.json'):
            with self.subTest(output=output):
                self.assertEqual(self.run_patch(output),1)
                self.assertEqual(self.baseline.read_bytes(),before)
        self.assertFalse((self.releases/'1.0.1.json').exists())

    def test_patch_rejects_source_file_aliases_without_creating_an_archive(self):
        outside = self.root/'private.txt'
        outside.write_text('synthetic private bytes',encoding='utf-8')
        try:
            (self.new/'future.py').symlink_to(outside)
        except OSError:
            self.skipTest('File symlink creation is unavailable')
        output = self.root/'export/patch.zip'
        self.assertEqual(self.run_patch(output),1)
        self.assertFalse(output.parent.exists())
        self.assertEqual(outside.read_text(encoding='utf-8'),'synthetic private bytes')

    def test_release_zip_rejects_a_tracked_alias_before_creating_output(self):
        outside = self.root/'private.txt'
        outside.write_text('synthetic private bytes',encoding='utf-8')
        (self.new/'README.md').unlink()
        try:
            (self.new/'README.md').symlink_to(outside)
        except OSError:
            self.skipTest('File symlink creation is unavailable')
        (self.new/'package.json').write_text('{"version":"1.0.1"}',encoding='utf-8')
        (self.new/'build').mkdir()
        (self.new/'build/index.html').write_text('screen',encoding='utf-8')
        out = self.root/'release'
        with patch('launch_app.build_is_current',return_value=True), \
             patch.object(make_release_assets,'git_files',return_value=['iRacing_Backend/backend_api.py','package.json','README.md']), \
             patch.object(make_release_assets.subprocess,'run',return_value=SimpleNamespace(stdout='')):
            with self.assertRaisesRegex(ValueError,'원본'):
                make_release_assets.make_app(self.new,out)
        self.assertFalse(out.exists())


if __name__ == '__main__':
    unittest.main()
