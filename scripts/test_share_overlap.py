"""Resolved paths and source aliases must not turn export into an input write/leak."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import make_share_copy as share


def junction(link, target):
    result = subprocess.run(f'cmd.exe /d /c mklink /J "{link}" "{target}"',capture_output=True,timeout=10)
    if result.returncode:
        raise unittest.SkipTest('Windows directory junction creation is unavailable')


class ShareOverlapTests(unittest.TestCase):
    def test_parent_destination_cannot_overwrite_a_source_with_a_nested_namesake(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            source = parent/'source'
            (source/'source').mkdir(parents=True)
            (source/'keep.txt').write_text('outer input',encoding='utf-8')
            (source/'source/keep.txt').write_text('inner input',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'복사 원본'):
                share.copy_tree(source,parent)
            self.assertEqual((source/'keep.txt').read_text(encoding='utf-8'),'outer input')
            self.assertFalse((parent/'keep.txt').exists())

    def test_source_file_symlink_outside_tree_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source,target = base/'source',base/'target'
            source.mkdir()
            (source/'first.txt').write_text('ordinary',encoding='utf-8')
            secret = base/'not-shared.txt'
            secret.write_text('synthetic private marker',encoding='utf-8')
            try:
                (source/'last.txt').symlink_to(secret)
            except OSError:
                self.skipTest('File symlink creation is unavailable')
            with self.assertRaisesRegex(ValueError,'원본'):
                share.copy_tree(source,target)
            self.assertFalse(target.exists())
            self.assertEqual(secret.read_text(encoding='utf-8'),'synthetic private marker')

    def test_main_source_junction_is_rejected_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)/'project'
            (root/'build').mkdir(parents=True)
            (root/'build/index.html').write_text('screen',encoding='utf-8')
            (root/'src').mkdir()
            external = Path(directory)/'private'
            external.mkdir()
            (external/'private.txt').write_text('synthetic private marker',encoding='utf-8')
            junction(root/'src/alias',external)
            target = root/'share/export'
            with patch.object(share,'ROOT',root),patch.object(share,'validate_share_inputs'), \
                 patch.object(share,'bundled_bridge_files',return_value=[]), \
                 patch.object(share,'copy_backend',side_effect=AssertionError('Output began before alias validation')), \
                 patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(target)]):
                self.assertEqual(share.main(),1)
            self.assertFalse(target.exists())
            self.assertEqual((external/'private.txt').read_text(encoding='utf-8'),'synthetic private marker')

    def test_existing_output_file_is_refused_without_a_traceback_or_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root/'export'
            target.write_bytes(b'existing output')
            with patch.object(share,'ROOT',root),patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(target)]):
                self.assertEqual(share.main(),1)
            self.assertEqual(target.read_bytes(),b'existing output')

    def test_resolved_destination_junction_and_dot_segments_into_source_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base/'source'
            source.mkdir()
            alias = base/'alias'
            junction(alias,source)
            for target in (alias/'export',source/'missing/../export'):
                with self.subTest(target=target),self.assertRaises(ValueError):
                    share.copy_tree(source,target)
            self.assertFalse((source/'export').exists())

    def test_existing_nonempty_share_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root/'share'
            target.mkdir()
            (target/'keep.txt').write_bytes(b'existing')
            with patch.object(share,'ROOT',root),patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(target)]):
                self.assertEqual(share.main(),1)
            self.assertEqual((target/'keep.txt').read_bytes(),b'existing')

    def test_selected_backend_and_explicit_resource_aliases_are_rejected_before_writing(self):
        for name,kind in (('future.py','top'),('requirements_future.txt','top'),
                          ('bundle/resource.dll','bundle'),('tire_reader/resource.py','tire')):
            with self.subTest(name=name),tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root,out = base/'project',base/'share'
                backend = root/'iRacing_Backend'
                backend.mkdir(parents=True)
                outside = base/'private.txt'
                outside.write_text('synthetic private bytes',encoding='utf-8')
                link = backend/name
                link.parent.mkdir(parents=True,exist_ok=True)
                try:
                    link.symlink_to(outside)
                except OSError:
                    self.skipTest('File symlink creation is unavailable')
                relative = link.relative_to(root).as_posix()
                with patch.object(share,'bundled_bridge_files',return_value=[relative] if kind=='bundle' else []), \
                     patch.object(share,'tire_reader_files',return_value=[relative] if kind=='tire' else []):
                    with self.assertRaisesRegex(ValueError,'원본'):
                        share.copy_backend(root,out)
                self.assertFalse(out.exists())

    def test_main_root_file_alias_is_rejected_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)/'project'
            (root/'build').mkdir(parents=True)
            (root/'build/index.html').write_text('screen',encoding='utf-8')
            outside = Path(directory)/'private.txt'
            outside.write_text('synthetic private bytes',encoding='utf-8')
            try:
                (root/'README.md').symlink_to(outside)
            except OSError:
                self.skipTest('File symlink creation is unavailable')
            out = root/'share/export'
            with patch.object(share,'ROOT',root),patch.object(share,'validate_share_inputs'), \
                 patch.object(share,'bundled_bridge_files',return_value=[]), \
                 patch.object(share,'copy_backend',side_effect=AssertionError('Root files copied before alias preflight')), \
                 patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(out)]):
                self.assertEqual(share.main(),1)
            self.assertFalse(out.exists())

    def test_internal_junction_cycle_is_rejected_before_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            source,out = Path(directory)/'source',Path(directory)/'share'
            source.mkdir()
            (source/'file.txt').write_text('ordinary',encoding='utf-8')
            junction(source/'cycle',source)
            with self.assertRaisesRegex(ValueError,'원본'):
                share.copy_tree(source,out)
            self.assertFalse(out.exists())

    def test_full_share_zip_rejects_file_alias_before_creating_partial_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'share'
            source.mkdir()
            outside = Path(directory)/'private.txt'
            outside.write_text('synthetic private bytes',encoding='utf-8')
            try:
                (source/'file.txt').symlink_to(outside)
            except OSError:
                self.skipTest('File symlink creation is unavailable')
            with self.assertRaisesRegex(ValueError,'원본'):
                share.zip_share(source)
            self.assertFalse(source.with_name('share.zip').exists())
            self.assertFalse(source.with_name('share.zip.part').exists())

    def test_main_scripts_directory_junction_cannot_supply_an_external_runtime_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)/'project'
            (root/'build').mkdir(parents=True)
            (root/'build/index.html').write_text('screen',encoding='utf-8')
            outside = Path(directory)/'external-scripts'
            outside.mkdir()
            (outside/'launch_app.py').write_text('synthetic private bytes',encoding='utf-8')
            junction(root/'scripts',outside)
            out = root/'share/export'
            with patch.object(share,'ROOT',root),patch.object(share,'SCRIPTS',('launch_app.py',)), \
                 patch.object(share,'validate_share_inputs'),patch.object(share,'bundled_bridge_files',return_value=[]), \
                 patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(out)]):
                self.assertEqual(share.main(),1)
            self.assertFalse(out.exists())


if __name__ == '__main__':
    unittest.main()
